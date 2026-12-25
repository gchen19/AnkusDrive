"""Independent answers for mechanisms with flexible links: numpy and scipy, none of Exudyn.

* ``turning_beam``: a beam turned at its root. Ritz on the linear beam plus the centrifugal
  stiffening (Kane, Ryan and Banerjee 1987), integrated by scipy.
* ``conrod``: a slider-crank's rod at constant crank speed. Sine modes about the moving
  chord, with the rod's axial force and turning speed in its stiffness.
* ``struck_lever``: a hinged lever on a spring, hit in the middle. Linear finite elements,
  integrated mode by mode.
* ``Planar``: any planar linkage of beams. Corotational Euler-Bernoulli finite elements in
  the fixed frame, Newmark in time.

Run it to print the numbers that tests/solver_bench/mbd.py quotes.
"""
import math

import numpy as np

G = 9.81


def turning_beam(length, ei, rho_a, law, t_end, beta=0.0, modes=4, points=2001, tip_mass=0.0):
    """``law(t)`` = (rate, acceleration) at the root, in the plane of bending. Returns t, how far the tip is
    ahead of the rigid beam (negative: behind), and the bending moment at the root."""
    from scipy.integrate import solve_ivp
    from scipy.linalg import eigh
    x, w = np.polynomial.legendre.leggauss(40)
    x, w = (x + 1) / 2, w / 2
    k = np.arange(2, modes + 5)[:, None]                     # powers of x / length, then the cantilever's modes of them
    p, dp, ddp = x ** k, k * x ** (k - 1) / length, k * (k - 1) * x ** (k - 2) / length ** 2
    w = w * length
    lam, z = eigh(ei * (ddp * w) @ ddp.T, rho_a * (p * w) @ p.T + tip_mass)
    lam, z = lam[:modes], z[:, :modes]
    pull = z.T @ ((dp * w * (rho_a * length ** 2 * (1 - x ** 2) / 2 + tip_mass * length)) @ dp.T) @ z
    f = z.T @ (rho_a * length * (p * w) @ x + tip_mass * length)

    def jac(t, y):
        return np.block([[np.zeros((modes, modes)), np.eye(modes)],
                         [-np.diag(lam) - law(t)[0] ** 2 * (pull - np.eye(modes)), -beta * np.diag(lam)]])

    def rhs(t, y):
        return jac(t, y) @ y - np.r_[np.zeros(modes), f * law(t)[1]]
    s = solve_ivp(rhs, (0, t_end), np.zeros(2 * modes), rtol=1e-7, atol=1e-10, method="Radau", jac=jac, max_step=t_end / 200,
                  t_eval=np.linspace(0, t_end, points))
    q = z @ s.y[:modes]
    return s.t, q.sum(axis=0), ei * 2 / length ** 2 * q[0]


def conrod(crank, rod, width, depth, w, piston, e=210e9, rho=7850.0, t_end=0.2, beta=0.0, modes=5):
    """A horizontal slider-crank at constant crank speed ``w`` with a flexible rectangular rod (``depth`` in the
    plane), started in its running shape. Returns t, the largest deflection from the line between the pins,
    and the largest stress along the rod."""
    from scipy.integrate import solve_ivp
    area, inertia = width * depth, width * depth ** 3 / 12
    ra = rho * area
    x, wt = np.polynomial.legendre.leggauss(24)
    x, wt = (x + 1) / 2 * rod, wt * rod / 2
    k = np.arange(1, modes + 1) * math.pi / rod
    s, c = np.sin(np.outer(k, x)), k[:, None] * np.cos(np.outer(k, x))
    m, k0 = ra * rod / 2, e * inertia * k ** 4 * rod / 2

    def parts(t):
        sn, cs = math.sin(w * t), math.cos(w * t)
        pin = -crank * w * w * np.array([cs, sn]) + [0, G]                        # less gravity
        sp = -crank * sn / rod
        cp = math.sqrt(1 - sp * sp)
        rate = -crank * w * cs / (rod * cp)
        turn = (crank * w * w * sn / rod + rate * rate * sp) / cp
        along, across = np.array([cp, sp]), np.array([-sp, cp])
        slide = pin[0] + rod * (turn * across[0] - rate ** 2 * along[0])
        a_n, a_e = across @ pin, along @ pin
        side = ra * (rod / 2 * a_n + rod * rod / 3 * turn)                        # pushed across at the far pin
        end = (-piston * slide - side * across[0]) / along[0]
        force = end - ra * (a_e * (rod - x) - rate ** 2 * (rod * rod - x ** 2) / 2)
        return -ra * (s * wt) @ (a_n + x * turn), np.diag(k0 - m * rate ** 2) + (c * wt * force) @ c.T, force

    def rhs(t, y):
        f, stiff, _ = parts(t)
        return np.r_[y[modes:], (f - stiff @ y[:modes] - beta * k0 * y[modes:]) / m]
    f, stiff, _ = parts(0)
    t = np.linspace(0, t_end, 2001)
    q = solve_ivp(rhs, (0, t_end), np.r_[np.linalg.solve(stiff, f), np.zeros(modes)], rtol=1e-8, atol=1e-12, method="DOP853",
                  max_step=t_end / 1000, t_eval=t).y[:modes]
    at = np.linspace(0, rod, 61)
    shape = np.sin(np.outer(at, k))
    force = np.array([np.interp(at, x, parts(v)[2]) for v in t]).T
    stress = e * depth / 2 * np.abs((shape * k ** 2) @ q) + np.abs(force) / area
    return t, np.abs(shape @ q).max(axis=0), stress.max(axis=0)


class Planar:
    """Beams in the x-y plane joined at pins. Build with ``beam``, then ``run``."""

    def __init__(self):
        self.x, self.els, self.extra, self.given, self.links = [], [], {}, {}, []

    def _dof(self, value):
        self.x.append(value)
        return len(self.x) - 1

    def beam(self, a, b, ea, ei, rho_a, n, start=None, end=None):
        """A beam from point ``a`` to ``b``. ``start`` and ``end`` are the (x, y) coordinates' numbers of an
        existing point, for a pin. Returns the numbers of its nodes' (x, y, angle)."""
        a, b = np.array(a, float), np.array(b, float)
        ang, nodes = math.atan2(*(b - a)[::-1]), []
        for k in range(n + 1):
            pin = start if k == 0 else end if k == n else None
            p = a + (b - a) * k / n
            xy = pin or (self._dof(p[0]), self._dof(p[1]))
            nodes.append((*xy, self._dof(ang)))
        h = float(np.linalg.norm(b - a)) / n
        self.els += [(*nodes[k], *nodes[k + 1], h, ea, ei, rho_a) for k in range(n)]
        self.links.append(nodes)
        return nodes

    def run(self, t_end, steps, beta=0.0, gravity=G):
        """``given`` maps a coordinate to f(t) = (value, rate, acceleration). Returns t, the coordinates and
        the force on every coordinate that the given ones need."""
        e = np.array(self.els)
        ix, (h, ea, ei, ra) = e[:, :6].astype(int), e[:, 6:].T
        n, x0 = len(self.x), np.array(self.x)
        mass, load = np.zeros((n, n)), np.zeros(n)
        for q, hh, r in zip(ix, h, ra):
            for d in (0, 1):                               # between lumped and consistent: fourth order in the length
                mass[np.ix_(q[[d, d + 3]], q[[d, d + 3]])] += r * hh / 12 * np.array([[5, 1], [1, 5]])
            mass[q[[2, 5]], q[[2, 5]]] += r * hh ** 3 / 1e4             # keeps the turning coordinates regular
            load[q[[1, 4]]] -= r * hh / 2 * gravity
        for d, m in self.extra.items():
            mass[d, d] += m
        fixed = np.array(sorted(self.given))
        free = np.setdiff1d(np.arange(n), fixed)
        c = np.zeros((len(e), 3, 3))
        c[:, 0, 0], c[:, 1, 1], c[:, 2, 2], c[:, 1, 2], c[:, 2, 1] = ea / h, 4 * ei / h, 4 * ei / h, 2 * ei / h, 2 * ei / h
        lay = np.zeros(len(e))                             # the elements' angles, followed past half a turn
        dx = x0[ix]
        lay0 = np.arctan2(dx[:, 4] - dx[:, 1], dx[:, 3] - dx[:, 0])

        def inner(u, v, gain):
            nonlocal lay
            q = u[ix]
            ex, ey = q[:, 3] - q[:, 0], q[:, 4] - q[:, 1]
            size = np.hypot(ex, ey)
            ang = np.arctan2(ey, ex)
            ang = ang + 2 * np.pi * np.round((lay0 + lay - ang) / (2 * np.pi))
            lay = ang - lay0
            cs, sn, o = ex / size, ey / size, np.zeros(len(ex))
            r = np.stack([-cs, -sn, o, cs, sn, o], 1)
            z = np.stack([sn, -cs, o, -sn, cs, o], 1)
            b = np.stack([r, -z / size[:, None] + np.eye(6)[2], -z / size[:, None] + np.eye(6)[5]], 1)
            strain = np.stack([size - h, q[:, 2] - ang, q[:, 5] - ang], 1)
            rate = np.einsum("eij,ej->ei", b, v[ix])
            s = np.einsum("eij,ej->ei", c, strain + beta * rate)
            f = np.zeros(n)
            np.add.at(f, ix, np.einsum("eij,ei->ej", b, s))
            k = np.einsum("eki,ekl,elj->eij", b, c, b) * (1 + beta * gain)
            k += (s[:, 0] / size)[:, None, None] * np.einsum("ei,ej->eij", z, z)
            k += ((s[:, 1] + s[:, 2]) / size ** 2)[:, None, None] * (np.einsum("ei,ej->eij", r, z) + np.einsum("ei,ej->eij", z, r))
            kk = np.zeros((n, n))
            np.add.at(kk, (ix[:, :, None], ix[:, None, :]), k)
            return f, kk, np.einsum("eij,ej->ei", c, strain)
        dt = t_end / steps
        u, v, a = x0.copy(), np.zeros(n), np.zeros(n)
        f, _, s = inner(u, v, 0)
        a[free] = np.linalg.solve(mass[np.ix_(free, free)], (load - f)[free])
        out, need, inside = [u.copy()], [(mass @ a + f - load)], [s]
        for k in range(1, steps + 1):
            up, vp = u + dt * v + dt * dt / 4 * a, v + dt / 2 * a
            a = a.copy()
            for d in fixed:
                g = self.given[d](k * dt)
                up[d], vp[d], a[d] = g[0] - dt * dt / 4 * g[2], g[1] - dt / 2 * g[2], g[2]
            for _ in range(30):
                u, v = up + dt * dt / 4 * a, vp + dt / 2 * a
                f, kk, s = inner(u, v, 2 / dt)
                miss = mass @ a + f - load
                step = np.linalg.solve((mass + dt * dt / 4 * kk)[np.ix_(free, free)], -miss[free])
                a[free] += step
                if np.abs(step).max() * dt * dt < 1e-10:
                    break
            u, v = up + dt * dt / 4 * a, vp + dt / 2 * a
            f, _, s = inner(u, v, 0)
            out.append(u.copy())
            need.append(mass @ a + f - load)
            inside.append(s)
        return np.linspace(0, t_end, steps + 1), np.array(out), np.array(need), np.array(inside)


def ramp(w, t0):
    """Speed eased from 0 to ``w`` over ``t0`` as the tools' smooth table does: 3 s^2 - 2 s^3. (angle, rate, acceleration)."""
    def f(t):
        s = min(t / t0, 1.0)
        return w * t0 * (s ** 3 - s ** 4 / 2) + w * max(t - t0, 0.0), w * (3 * s * s - 2 * s ** 3), w * 6 * (s - s * s) / t0
    return f


def joint_of(ground, crank, coupler, rocker, angle):
    """The coupler-rocker pin of a rigid four-bar, and nothing else: circles about the two pins, upper branch."""
    p = crank * np.array([math.cos(angle), math.sin(angle)])
    d = np.array([ground, 0.0]) - p
    size = float(np.linalg.norm(d))
    x = (coupler ** 2 - rocker ** 2 + size ** 2) / (2 * size)
    return p + d / size * x + np.array([-d[1], d[0]]) / size * math.sqrt(coupler ** 2 - x * x)


def fourbar(ground, crank, coupler, rocker, width, depth, w, t0, t_end, e=70e9, rho=2700.0, beta=0.0, n=10, steps=2000):
    """All three links flexible, the crank driven from rest to ``w`` over ``t0``. Returns t, how far the
    coupler-rocker pin strays from the rigid one, the crank torque, and the peak stress of each link."""
    law = ramp(w, t0)
    m, sec = Planar(), (e * width * depth, e * width * depth ** 3 / 12, rho * width * depth)
    c = joint_of(ground, crank, coupler, rocker, 0.0)
    one = m.beam([0, 0], [crank, 0], *sec, n)
    two = m.beam([crank, 0], c, *sec, 2 * n, start=one[-1][:2])
    three = m.beam([ground, 0], c, *sec, 2 * n, end=two[-1][:2])
    m.given = {one[0][0]: lambda t: (0, 0, 0), one[0][1]: lambda t: (0, 0, 0), one[0][2]: law,
               three[0][0]: lambda t: (ground, 0, 0), three[0][1]: lambda t: (0, 0, 0)}
    t, u, need, s = m.run(t_end, steps, beta)
    rigid = np.array([joint_of(ground, crank, coupler, rocker, law(x)[0]) for x in t])
    stray = np.linalg.norm(u[:, list(two[-1][:2])] - rigid, axis=1)
    fibre = np.abs(s[:, :, 0]) / (width * depth) + np.abs(s[:, :, 1:]).max(axis=2) * 6 / (width * depth ** 2)
    cut = np.cumsum([0, n, 2 * n, 2 * n])
    return t, stray, need[:, one[0][2]], [fibre[:, a:b].max(axis=1) for a, b in zip(cut, cut[1:])]


def tip_mass_hz(length, ei, rho_a, mass):
    """First natural frequency of a cantilever with a point mass on its end: the exact frequency equation."""
    from scipy.optimize import brentq
    k = mass / (rho_a * length)
    x = brentq(lambda b: 1 + math.cos(b) * math.cosh(b) + k * b * (math.cos(b) * math.sinh(b) - math.sin(b) * math.cosh(b)), 0.05, 1.8751041)
    return x * x / (2 * math.pi) * math.sqrt(ei / rho_a) / length ** 2


def struck_lever(length, ei, rho_a, tip_mass, tip_inertia, stiffness, blow, seconds, t_end, ratio, n=40):
    """A lever hinged at one end, a wheel and a spring at the other, pushed in the middle by ``blow`` N for ``seconds``.
    The beam's own damping is ``ratio`` at the first mode that bends it. Returns t, the bending moment at every node
    (time, node) and the frequencies."""
    from scipy.linalg import eigh
    h, dof = length / n, 2 * n + 2
    ke = ei / h ** 3 * np.array([[12, 6 * h, -12, 6 * h], [6 * h, 4 * h * h, -6 * h, 2 * h * h], [-12, -6 * h, 12, -6 * h],
                                 [6 * h, 2 * h * h, -6 * h, 4 * h * h]])
    me = rho_a * h / 420 * np.array([[156, 22 * h, 54, -13 * h], [22 * h, 4 * h * h, 13 * h, -3 * h * h], [54, 13 * h, 156, -22 * h],
                                     [-13 * h, -3 * h * h, -22 * h, 4 * h * h]])
    beam, m = np.zeros((dof, dof)), np.zeros((dof, dof))
    for e in range(n):
        beam[2 * e:2 * e + 4, 2 * e:2 * e + 4] += ke
        m[2 * e:2 * e + 4, 2 * e:2 * e + 4] += me
    m[-2, -2] += tip_mass
    m[-1, -1] += tip_inertia
    k = beam.copy()
    k[-2, -2] += stiffness
    keep = [i for i in range(dof) if i]                                          # the hinge
    w2, z = eigh(k[np.ix_(keep, keep)], m[np.ix_(keep, keep)], subset_by_index=[0, 11])
    w, own = np.sqrt(w2), np.einsum("ik,ij,jk->k", z, beam[np.ix_(keep, keep)], z)
    zeta = ratio * own / own[1] * w[1] / w                     # stiffness-proportional in the beam alone; mode 0 is the spring's
    t = np.linspace(0, t_end, 8001)
    f, wd = blow * z[keep.index(n)], w * np.sqrt(1 - zeta ** 2 + 0j)            # the highest modes creep back

    def step(x):                                               # a unit force kept on from x = 0
        x = np.maximum(x, 0)[:, None]
        a, b = -zeta * w + 1j * wd, -zeta * w - 1j * wd
        return (1 + (b * np.exp(a * x) - a * np.exp(b * x)) / (a - b)).real / w2
    q = (step(t) - step(t - seconds)) * f
    u = np.zeros((dof, len(w)))
    u[keep] = z
    return t, q @ np.stack([ke[3] @ u[2 * e:2 * e + 4] for e in range(n)], axis=1), w / (2 * math.pi)


def elastica(length, ei, load):
    """Root moment of a cantilever under a large dead load across its end: ei phi'' = -load cos(phi), shot from the root."""
    from scipy.integrate import solve_ivp
    from scipy.optimize import brentq

    def end(m):
        s = solve_ivp(lambda x, y: [y[1], -load * math.cos(y[0]) / ei], (0, length), [0.0, m / ei], rtol=1e-10, atol=1e-12)
        return s.y[1, -1]
    return brentq(end, 0.0, load * length * 1.0001)


def eased(angle, t_move):
    """A smooth table from rest to rest is one cubic: (rate, acceleration)."""
    def f(t):
        s = min(t / t_move, 1.0)
        return 6 * angle / t_move * (s - s * s), 6 * angle / t_move ** 2 * (1 - 2 * s) if t < t_move else 0.0
    return f


def bench():
    """The numbers tests/solver_bench/mbd.py quotes, for the default 1 % damping of the lowest frequency."""
    def beta(hz):
        return 2 * 0.01 / (2 * math.pi * hz)
    # 800 mm of 30 x 30 x 2 aluminium tube with 1 kg on its end, a quarter turn in 0.425 s: 7 cycles, so that the
    # ringing of the stop adds to that of the start. (Half a cycle off, they nearly cancel and 0.2 % of frequency is 10 %.)
    ei, ra = 68.9e9 * (0.03 ** 4 - 0.026 ** 4) / 12, 2700 * (0.03 ** 2 - 0.026 ** 2)
    ei /= 1 + 3 * ei / (68.9e9 / 2.66 * 2 * 0.002 * 0.03 * 5 / 6 * 0.8 ** 2)            # the tube's two webs in shear
    hz = tip_mass_hz(0.8, ei, ra, 1.0)
    t, tip, root = turning_beam(0.8, ei, ra, eased(math.pi / 2, 0.425), 1.2, beta(hz), tip_mass=1.0)
    sag = G * (ra * 0.8 ** 4 / 8 + 0.8 ** 3 / 3) / ei
    print(f"arm: {hz:.3f} Hz, tip {1e3 * math.hypot(abs(tip).max(), sag):.4f} mm, left ringing {1e3 * abs(tip[t >= 0.425]).max():.4f} mm, "
          f"root moment {abs(root).max():.3f} N*m")
    print(f"flat bar with a tip mass: {tip_mass_hz(0.3, 200e9 * 0.02 * 0.003 ** 3 / 12, 7850 * 6e-5, 0.15):.3f} Hz")
    e, w, depth = 68.9e9, 100 * math.pi, 0.004
    hz = math.pi / 2 * math.sqrt(e * depth ** 2 / 12 / 2700) / 0.16 ** 2
    _, bend, stress = conrod(0.03, 0.16, 0.012, depth, w, 0.1, e, 2700.0, 0.08, beta(hz))
    print(f"conrod: stress {stress.max() / 1e6:.3f} MPa, bend {1e3 * bend.max():.4f} mm")
    ei = 210e9 * 0.02 * 0.01 ** 3 / 12
    _, moment, hz = struck_lever(0.4, ei, 7850 * 2e-4, 1.0, (0.06 ** 2 + 0.06 ** 2) / 12, 500.0, 300.0, 0.002, 0.25, 0.01)
    print(f"struck lever: {hz[0]:.3f} and {hz[1]:.2f} Hz, stress {abs(moment).max() * 0.005 / (0.02 * 0.01 ** 3 / 12) / 1e6:.2f} MPa")
    # its own weight is one two-hundredth of the load; as a point load at the middle it adds w L^2 / 2 cos(phi), under 0.4 %
    print(f"overloaded bar: root stress {elastica(0.4, 68.9e9 * 0.01 ** 4 / 12, 500.0) * 6 / 0.01 ** 3 / 1e6:.1f} MPa without its weight")
    for n, steps in ((6, 2000), (10, 3000)):
        _, stray, torque, stress = fourbar(0.32, 0.09, 0.29, 0.25, 0.02, 0.004, 20 * math.pi, 0.1, 0.16, 68.9e9, 2700.0, n=n, steps=steps)
        print(f"four-bar, {n} elements: stray {1e3 * stray.max():.4f} mm, torque {abs(torque).max():.4f} N*m, undamped, crank {stress[0].max() / 1e6:.3f} MPa")


if __name__ == "__main__":
    bench()
