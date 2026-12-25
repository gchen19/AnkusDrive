"""Rigid-body dynamics of real mechanisms on MuJoCo: closed loops, springs, limits,
friction, time-varying drives, joint reactions, contact between moving parts.

Pure Python + numpy + the ``mujoco`` wheel (Apache-2.0; Linux, macOS, Windows), and
FreeCAD-free: this is the body of a background job. ``mujoco`` is imported lazily, so
the module loads without it.

Why not PyBullet, which this replaced: it runs the link
TREE only, so a four-bar or slider-crank could not be closed; it starts a driven joint
from rest, so its "peak torque" was the start-up jerk; and it has no macOS wheel.

What makes the numbers usable rather than game-physics:

* **Reference accelerations are exact.** MuJoCo holds an equality constraint with a
  spring-damper that assumes a fixed target and drops the J-dot*v term. For a moving
  drive or a turning linkage that lags the torque by two steps. Each step here
  overwrites ``efc_aref`` with the true target acceleration (drive law + J-dot*v +
  Baumgarte), which takes a slider-crank's torque error from 3 % RMS to 0.03 % at
  0.1 ms.
* **The mechanism is assembled first.** Closure points are brought together by
  Gauss-Newton from the given pose; a loop that cannot close is an error that says how
  far apart the points stay. Velocities are then made consistent with the drives, so
  peak torque is the running torque. Give a drive a ramp to size the start-up.
* **Every run checks itself**: closure gap, energy balance, how far a link turns in one
  step, and (``check_dt``) a second solve at half the step. ``gates`` says which passed.
* **An impossible question is disowned** (``doubts``): gravity in mm/s2, lengths in metres,
  a part at 6 km/s. The numbers come back, ``gated`` false.
"""
from __future__ import annotations

import math

import numpy as np

from . import plausibility

_HARD = "0.9999 0.9999 0.001 0.5 2"      # solimp: as close to rigid as the solver allows
_STIFFEN = 1e-3                          # and equality rows closer still, once they are built
_MAX_STEPS = 400_000
_MAX_RETRY = 40_000                      # steps a self-chosen finer step may cost
_COARSE_DEG = 20.0                       # a sine sampled every 20 degrees can miss 1.5 % of its peak
_FINE_DEG = 3.0                          # per step a slider-crank's torque is right within 2 %, by comparison with fine steps
_MAX_G = 5000.0                          # m/s2: the 500 g shock test of equipment (IEC 60068-2-27); Earth's in mm/s2 is 9810
_MIN_SIZE = 1e-3                         # m: below it adhesion outweighs gravity (Fearing 1995), and air damps more than any joint
_MAX_PACKED = 1e7                        # kg/m3: 400 times osmium, room for a mass on a token box; metres for mm is 1e9 times
_MAX_SPEED = 1000.0                      # m/s: about what the rims of the best carbon flywheels reach
_MAX_STRETCH = 10.0                      # rubber's elongation at break; a steel extension spring stands 2 to 3
_MAX_FRICTION = 5.0                      # a drag tyre on a glued track reaches 4
_MAX_CONTACT_S = 0.1                     # a basketball bounces in 0.02 s
_JT = {"revolute": "hinge", "prismatic": "slide", "ball": "ball", "free": "free",
       "fixed": None}


# --- drive laws -----------------------------------------------------------------------

def _spline(ts, ys, still=(False, False)):
    """Second derivatives of the cubic spline through (ts, ys): an end has zero slope where
    ``still``, else zero curvature."""
    n, h = len(ts), np.diff(ts)
    slope = np.diff(ys) / h
    a, rhs = np.eye(n), np.zeros(n)
    for i in range(1, n - 1):
        a[i, i - 1:i + 2] = h[i - 1], 2.0 * (h[i - 1] + h[i]), h[i]
        rhs[i] = 6.0 * (slope[i] - slope[i - 1])
    if still[0]:
        a[0, :2], rhs[0] = (2.0 * h[0], h[0]), 6.0 * slope[0]
    if still[1]:
        a[-1, -2:], rhs[-1] = (h[-1], 2.0 * h[-1]), -6.0 * slope[-1]
    return np.linalg.solve(a, rhs)


def _curvature(ts, ys):
    """Second derivative at the start and end of each segment. A part that rests is held still,
    not splined through: two equal rows at either end of the table, or three within it (two
    could be the samples either side of a crest)."""
    n = len(ts) - 1
    flat = [ys[i] == ys[i + 1] for i in range(n)]
    rest = [flat[i] and (i in (0, n - 1) or flat[i - 1] or flat[i + 1]) for i in range(n)]
    m0, m1, i = np.zeros(n), np.zeros(n), 0
    while i < n:
        j = i
        while j < n and not rest[j]:
            j += 1
        if j > i:
            m = _spline(ts[i:j + 1], ys[i:j + 1], (i > 0, j < n))
            m0[i:j], m1[i:j] = m[:-1], m[1:]
        i = j + 1
    return m0, m1


def make_law(law) -> "callable":
    """``law`` -> f(t) = (value, d/dt, d2/dt2). A number is constant; ``{"table":
    [[t, y], ...], "smooth": bool}`` interpolates (a cubic spline that keeps rests when
    smooth, else straight lines) and holds its end values; ``{"amplitude", "freq_hz",
    "phase_deg", "offset"}`` is offset + A*sin(2*pi*f*t + phase)."""
    if isinstance(law, (int, float)):
        c = float(law)
        return lambda t: (c, 0.0, 0.0)
    if "freq_hz" in law:
        a, w = float(law.get("amplitude", 0.0)), 2 * math.pi * float(law["freq_hz"])
        ph, off = math.radians(float(law.get("phase_deg", 0.0))), float(law.get("offset", 0.0))
        return lambda t: (off + a * math.sin(w * t + ph), a * w * math.cos(w * t + ph),
                          -a * w * w * math.sin(w * t + ph))
    ts = np.array([float(p[0]) for p in law["table"]])
    ys = np.array([float(p[1]) for p in law["table"]])
    if len(ts) < 2 or np.any(np.diff(ts) <= 0):
        raise ValueError("a drive table needs at least two [t, value] rows with t increasing")
    m0, m1 = _curvature(ts, ys) if law.get("smooth") else np.zeros((2, len(ts) - 1))

    def f(t):
        # at an end row itself the slope is the table's; only outside it is the value held
        if t < ts[0] - 1e-9:
            return float(ys[0]), 0.0, 0.0
        if t > ts[-1] + 1e-9:
            return float(ys[-1]), 0.0, 0.0
        i = min(max(int(np.searchsorted(ts, t, side="right")) - 1, 0), len(ts) - 2)
        h = ts[i + 1] - ts[i]
        a, b = (ts[i + 1] - t) / h, (t - ts[i]) / h
        y = a * ys[i] + b * ys[i + 1] + ((a**3 - a) * m0[i] + (b**3 - b) * m1[i]) * h * h / 6
        dy = (ys[i + 1] - ys[i]) / h + ((1 - 3 * a * a) * m0[i] + (3 * b * b - 1) * m1[i]) * h / 6
        return float(y), float(dy), float(a * m0[i] + b * m1[i])
    return f


# --- model ----------------------------------------------------------------------------

def _v(x):
    return " ".join(f"{float(c):.12g}" for c in x)


def _box_inertia(mass, half):
    x, y, z = (2 * float(h) for h in half)
    return [mass / 12 * (y * y + z * z), mass / 12 * (x * x + z * z), mass / 12 * (x * x + y * y)]


def _geom_xml(name, item, center, dt, friction, contact_tau):
    con = (f'friction="{friction:.6g} 0.005 0.0001" condim="3" '
           f'solref="{max(contact_tau, 2.5 * dt):.9g} 1" solimp="0.95 0.99 0.0001 0.5 2"')
    if item.get("hulls_m"):
        return "".join(f'<geom name="{name}_{h}" type="mesh" mesh="{name}_{h}" {con} mass="0"/>'
                       for h in range(len(item["hulls_m"])))
    if item.get("half_extents_m"):
        return (f'<geom name="{name}_0" type="box" size="{_v(item["half_extents_m"])}" '
                f'pos="{_v(center)}" {con} mass="0"/>')
    return ""


def _mesh_xml(name, item):
    return [f'<mesh name="{name}_{h}" vertex="{" ".join(_v(p) for p in pts)}"/>'
            for h, pts in enumerate(item.get("hulls_m") or [])]


def model_xml(spec: dict, dt: float, gravity) -> str:
    """The MJCF of ``spec`` (see :func:`run`). Bodies carry explicit inertials, so geoms
    are massless and only make contact."""
    links = spec["links"]
    kids: dict = {}
    for i, lk in enumerate(links):
        kids.setdefault(int(lk.get("parent", -1)), []).append(i)
    contact = bool(spec.get("self_collision")) or bool(spec.get("obstacles"))
    mu = float(spec.get("friction", 0.3))
    ctau = float(spec.get("contact_time_s", 0.002))
    meshes, excl = [], []
    base = spec.get("base") or {}

    def body(i):
        lk = links[i]
        m = float(lk["mass_kg"])
        com = lk.get("com_m", [0, 0, 0])
        name = f"L{i}"
        jt = lk.get("joint_type", "revolute")
        if jt not in _JT:
            raise ValueError(f"link {i}: unknown joint_type {jt!r}; use {sorted(_JT)}")
        pos = [float(c) for c in lk.get("joint_pos_m", [0, 0, 0])]
        if jt == "free":                       # MuJoCo keeps these at the top level, not in the base
            pos = [p + float(b) for p, b in zip(pos, base.get("pos_m", [0, 0, 0]))]
        out = [f'<body name="{name}" pos="{_v(pos)}" '
               f'quat="{_v(_wxyz(lk.get("link_orn_quat", [0, 0, 0, 1])))}">']
        if jt == "free":
            out.append(f'<freejoint name="J{i}"/>')
        elif _JT[jt]:
            at = [f'name="J{i}" type="{_JT[jt]}" damping="{float(lk.get("damping", 0)):.9g}" '
                  f'frictionloss="{float(lk.get("dry_friction", 0)):.9g}" '
                  f'solreffriction="{2.5 * dt:.9g} 1" solimpfriction="{_HARD}" solreflimit="{4 * dt:.9g} 1"']
            if jt != "ball":
                at.append(f'axis="{_v(lk.get("joint_axis", [0, 0, 1]))}" '
                          f'stiffness="{float(lk.get("stiffness", 0)):.9g}" '
                          f'springref="{float(lk.get("spring_rest", 0)):.9g}"')
                if lk.get("limits") is not None:
                    lo, hi = lk["limits"]
                    at.append(f'limited="true" range="{float(lo):.9g} {float(hi):.9g}"')
            out.append(f"<joint {' '.join(at)}/>")
        if lk.get("inertia_kg_m2"):
            xx, yy, zz, xy, xz, yz = lk["inertia_kg_m2"]
            inert = f'fullinertia="{_v([xx, yy, zz, xy, xz, yz])}"'
        else:
            inert = f'diaginertia="{_v([max(v, 1e-15) for v in _box_inertia(m, lk["half_extents_m"])])}"'
        out.append(f'<inertial pos="{_v(com)}" mass="{m:.12g}" {inert}/>')
        if contact:
            meshes.extend(_mesh_xml(f"G{i}", lk))
            out.append(_geom_xml(f"G{i}", lk, com, dt, mu, ctau))
        out += [body(k) for k in kids.get(i, [])]
        return "\n".join(out) + "</body>"

    root = [f'<body name="base" pos="{_v(base.get("pos_m", [0, 0, 0]))}">']
    if base.get("mass_kg", 0) > 0:
        root.append('<freejoint name="Jbase"/>')
        root.append(f'<inertial pos="0 0 0" mass="{base["mass_kg"]:.12g}" '
                    f'diaginertia="{_v(_box_inertia(base["mass_kg"], base["half_extents_m"]))}"/>')
    tops = {k: links[k].get("joint_type") == "free" for k in kids.get(-1, [])}
    root += [body(k) for k, free in tops.items() if not free] + ["</body>"]
    world = [body(k) for k, free in tops.items() if free]
    for j, ob in enumerate(spec.get("obstacles") or []):
        meshes.extend(_mesh_xml(f"O{j}", ob))
        world.append(f'<body name="OB{j}" pos="{_v(ob.get("pos_m", [0, 0, 0]))}">'
                     + _geom_xml(f"O{j}", ob, [0, 0, 0], dt, mu, ctau) + "</body>")

    eq = []
    for k, lc in enumerate(spec.get("loop_closures") or []):
        a, b = _bname(lc["link_a"]), _bname(lc["link_b"])
        if a == b:
            raise ValueError(f"loop_closures[{k}] joins a link to itself")
        for s in ("", "x") if lc.get("axis") else ("",):
            eq.append(f'<connect name="C{k}{s}" body1="{a}" body2="{b}" anchor="0 0 0" '
                      f'solref="{2 * dt:.9g} 1" solimp="{_HARD}"/>')
        excl.append((a, b))
    for k, g in enumerate(spec.get("gears") or []):
        eq.append(f'<joint name="K{k}" joint1="J{g["link_b"]}" joint2="J{g["link_a"]}" '
                  f'polycoef="0 {-1.0 / float(g["ratio"]):.12g} 0 0 0" solref="{2 * dt:.9g} 1" '
                  f'solimp="{_HARD}"/>')
        excl.append((_bname(g["link_a"]), _bname(g["link_b"])))
    for k, d in enumerate(spec.get("drivers") or []):
        if d["mode"] != "torque":
            eq.append(f'<joint name="D{k}" joint1="J{d["link"]}" polycoef="0 0 0 0 0" '
                      f'solref="{2 * dt:.9g} 1" solimp="{_HARD}"/>')
    pairs = "".join(f'<exclude body1="{a}" body2="{b}"/>' for a, b in dict.fromkeys(excl)
                    if "world" not in (a, b))
    if not spec.get("self_collision"):
        # obstacles only: no contact between the mechanism's own links
        n = len(links)
        pairs = "".join(f'<exclude body1="L{a}" body2="L{b}"/>' for a in range(n) for b in range(a))
    return (f'<mujoco><compiler angle="radian" inertiafromgeom="false" balanceinertia="false"/>'
            f'<option timestep="{dt:.12g}" gravity="{_v(gravity)}" integrator="Euler" '
            f'solver="Newton" iterations="200" tolerance="1e-14" jacobian="dense" cone="elliptic" impratio="100">'
            f'<flag energy="enable" eulerdamp="disable"/></option>'
            f'<asset>{"".join(meshes)}</asset><worldbody>{"".join(world)}{"".join(root)}</worldbody>'
            f'<contact>{pairs}</contact><equality>{"".join(eq)}</equality></mujoco>')


def _wxyz(q):
    return [q[3], q[0], q[1], q[2]]


def _bname(i):
    return "base" if int(i) < 0 else f"L{int(i)}"


class _Sim:
    """One model at one time step."""

    def __init__(self, spec, dt, gravity):
        import mujoco
        self.mj, self.spec, self.dt, self.end = mujoco, spec, dt, math.inf
        self.m = m = mujoco.MjModel.from_xml_string(model_xml(spec, dt, gravity))
        self.d = mujoco.MjData(m)
        self.links, self.n = spec["links"], len(spec["links"])
        self.body = [m.body(f"L{i}").id for i in range(self.n)]
        self.joint = [m.joint(f"J{i}").id if self.links[i].get("joint_type", "revolute") != "fixed"
                      else None for i in range(self.n)]
        # qpos/dof address for one-dof joints only
        self.qa = [int(m.jnt_qposadr[j]) if j is not None and m.jnt_type[j] >= 2 else None for j in self.joint]
        self.va = [int(m.jnt_dofadr[j]) if j is not None and m.jnt_type[j] >= 2 else None for j in self.joint]
        self.points = []                       # one entry per <connect>: (eq id, bodyA, pA, bodyB, pB)
        for k, lc in enumerate(spec.get("loop_closures") or []):
            ax = lc.get("axis")
            for s in ("", "x") if ax else ("",):
                off = np.zeros(3)
                if s:
                    off = np.array(ax, float) / np.linalg.norm(ax) * float(lc.get("axis_span_m", 0.01))
                a, b = m.body(_bname(lc["link_a"])).id, m.body(_bname(lc["link_b"])).id
                self.points.append((m.equality(f"C{k}{s}").id, a, np.array(lc["at_a_m"], float) + off,
                                    b, np.array(lc["at_b_m"], float) + off, k))
                # where the pin pushes on each part, for the bending moments of mj_rnePostConstraint
                m.eq_data[self.points[-1][0], :3], m.eq_data[self.points[-1][0], 3:6] = self.points[-1][2], self.points[-1][4]
        self.drives = []
        for k, dr in enumerate(spec.get("drivers") or []):
            i = dr["link"]
            if self.va[i] is None:
                raise ValueError(f"drivers[{k}]: link {i} has no one-axis joint to drive")
            self.drives.append({**dr, "f": make_law(dr["law"]), "q": self.qa[i], "v": self.va[i],
                                "eq": m.equality(f"D{k}").id if dr["mode"] != "torque" else None,
                                "cap": dr.get("max_force"), "saturated": 0})
        self.springs = [dict(s, a=m.body(_bname(s["link_a"])).id, b=m.body(_bname(s["link_b"])).id)
                        for s in spec.get("springs") or []]
        # a body free to tumble gains energy under the one-stage step: its spin axis moves
        self.tumbles = bool((m.jnt_type < 2).any())
        self.jp, self.jr = np.zeros((3, m.nv)), np.zeros((3, m.nv))

    # -- geometry helpers
    def _pt(self, b, p):
        return self.d.xpos[b] + self.d.xmat[b].reshape(3, 3) @ p

    def _jac(self, b, x):
        self.mj.mj_jac(self.m, self.d, self.jp, self.jr, x, b)
        return self.jp.copy()

    def _jacdot(self, b, x):
        self.mj.mj_jacDot(self.m, self.d, self.jp, self.jr, x, b)
        return self.jp.copy()

    def closure(self):
        """Stacked closure error (m) and its Jacobian at the current pose."""
        if not self.points:
            return np.zeros(0), np.zeros((0, self.m.nv))
        c, J = [], []
        for _, a, pa, b, pb, _k in self.points:
            xa, xb = self._pt(a, pa), self._pt(b, pb)
            c.append(xa - xb)
            J.append(self._jac(a, xa) - self._jac(b, xb))
        return np.concatenate(c), np.vstack(J)

    # -- initial state
    def assemble(self):
        """Close the loops from the given pose with the driven joints held, then make the
        velocities consistent. Raises ValueError when a loop cannot close."""
        mj, m, d = self.mj, self.m, self.d
        for i, lk in enumerate(self.links):
            if self.qa[i] is not None:
                d.qpos[self.qa[i]] = float(lk.get("initial", 0.0))
        held = set()
        for dr in self.drives:
            if dr["mode"] == "position":
                d.qpos[dr["q"]] = dr["f"](0.0)[0]
            if dr["mode"] != "torque":
                held.add(dr["v"])
        free = np.array([v for v in range(m.nv) if v not in held], int)
        scale = max([np.linalg.norm(p) for pt in self.points for p in (pt[2], pt[4])] + [1e-3])
        lam = 1e-6
        mj.mj_fwdPosition(m, d)
        mj.mj_fwdVelocity(m, d)
        c, J = self.closure()
        for _ in range(300):
            if not len(c) or np.linalg.norm(c) < 1e-12 * scale:
                break
            Jf = J[:, free]
            dq = np.zeros(m.nv)
            dq[free] = -Jf.T @ np.linalg.solve(Jf @ Jf.T + lam * np.trace(Jf @ Jf.T) / len(c) * np.eye(len(c)), c)
            big = max(np.abs(dq).max(), 1e-30)
            old = d.qpos.copy()
            mj.mj_integratePos(m, d.qpos, dq, min(1.0, 0.3 / big))
            mj.mj_fwdPosition(m, d)
            c2, J2 = self.closure()
            if np.linalg.norm(c2) < np.linalg.norm(c):
                c, J, lam = c2, J2, max(lam / 10, 1e-14)
            else:
                d.qpos[:] = old
                mj.mj_fwdPosition(m, d)
                lam *= 10
                if lam > 1e8:
                    break
        gap = float(np.linalg.norm(c)) if len(c) else 0.0
        if gap > 1e-6 * scale + 1e-9:
            k = max(self.points, key=lambda pt: np.linalg.norm(self._pt(pt[1], pt[2]) - self._pt(pt[3], pt[4])))[5]
            raise ValueError(
                f"loop_closures[{k}] cannot close: with the driven joints where they start, its two "
                f"points stay {gap * 1000:.3f} mm apart. Check the link lengths, at_a_mm/at_b_mm, and "
                f"initial_deg (the pose the closing starts from picks the branch).")
        # gears hold the ratio from the assembled pose, not from zero
        for k, g in enumerate(self.spec.get("gears") or []):
            r = -1.0 / float(g["ratio"])
            e = m.equality(f"K{k}").id
            m.eq_data[e, 0] = d.qpos[self.qa[g["link_b"]]] - r * d.qpos[self.qa[g["link_a"]]]
        # velocities: closest (in the mass metric) to the given rates that satisfy every constraint
        v = np.zeros(m.nv)
        for i, lk in enumerate(self.links):
            if self.va[i] is not None:
                v[self.va[i]] = float(lk.get("initial_rate", 0.0))
            elif self.joint[i] is not None:                # free or ball: vectors, link axes
                w, at = np.array(lk.get("initial_spin", [0, 0, 0]), float), int(m.jnt_dofadr[self.joint[i]])
                if lk.get("joint_type") == "free":         # given for the centre, kept at the origin
                    R = d.xmat[self.body[i]].reshape(3, 3)
                    v[at:at + 3] = R @ (np.array(lk.get("initial_velocity", [0, 0, 0]), float)
                                        - np.cross(w, lk.get("com_m", [0, 0, 0])))
                    at += 3
                v[at:at + 3] = w
        A, rhs = self._velocity_constraints(0.0)
        if len(A):
            M = np.zeros((m.nv, m.nv))
            mj.mj_fullM(m, d, M) if _fullm_takes_data(mj) else mj.mj_fullM(m, M, d.qM)
            Mi = _pinv(M, 1e-14)
            v = v + Mi @ A.T @ _pinv(A @ Mi @ A.T, 1e-9) @ (rhs - A @ v)
            miss = float(np.abs(A @ v - rhs).max())
            self.locked = miss > 1e-6 * max(1.0, float(np.abs(rhs).max(initial=0.0)))
        else:
            self.locked = False
        d.qvel[:] = v
        self.gap0, self.mobility = gap, self._mobility()

    def _velocity_constraints(self, t):
        m = self.m
        _, Jc = self.closure()
        rows, rhs = [*Jc], [0.0] * len(Jc)
        for g in self.spec.get("gears") or []:
            r = np.zeros(m.nv)
            r[self.va[g["link_b"]]] = 1.0
            r[self.va[g["link_a"]]] += 1.0 / float(g["ratio"])
            rows.append(r)
            rhs.append(0.0)
        for dr in self.drives:
            if dr["mode"] != "torque":
                r = np.zeros(m.nv)
                r[dr["v"]] = 1.0
                rows.append(r)
                rhs.append(self.target(dr, t)[0 if dr["mode"] == "velocity" else 1])
        return np.array(rows).reshape(-1, m.nv), np.array(rhs)

    def _mobility(self):
        """Degrees of freedom left by the closures and gears, from the rank of their
        Jacobian at the assembled pose. Right for planar, spatial and special-geometry
        linkages alike, where counting joints (Gruebler) is not."""
        n = len(self.drives)
        A, _ = self._velocity_constraints(0.0)
        A = A[:len(A) - sum(dr["mode"] != "torque" for dr in self.drives)] if n else A
        if not len(A):
            return int(self.m.nv)
        s = np.linalg.svd(A / max(np.abs(A).max(), 1e-30), compute_uv=False)
        return int(self.m.nv - (s > 1e-7).sum())

    # -- stepping
    def _external(self, t):
        d = self.d
        d.xfrc_applied[:] = 0.0
        power = 0.0

        def push(b, x, f, tq=None):
            nonlocal power
            if b == 0:
                return
            r = x - d.xipos[b]
            d.xfrc_applied[b, :3] += f
            d.xfrc_applied[b, 3:] += np.cross(r, f) + (0 if tq is None else tq)
        self.spring_state = []
        self.spring_pe = self.spring_loss = 0.0
        for s in self.springs:
            xa, xb = self._pt(s["a"], np.array(s["at_a_m"])), self._pt(s["b"], np.array(s["at_b_m"]))
            u = xb - xa
            L = float(np.linalg.norm(u))
            u = u / max(L, 1e-12)
            rate = float(u @ (self._vel(s["b"], xb) - self._vel(s["a"], xa)))
            x = L - s["free_length_m"]
            slack = s.get("tension_only") and x < 0            # a slack cable has no damper either
            k, c = (0.0, 0.0) if slack else (s["stiffness_n_m"], s.get("damping_n_s_m", 0.0))
            f = k * x + c * rate
            push(s["a"], xa, f * u)
            push(s["b"], xb, -f * u)
            self.spring_state.append((L, f))
            self.spring_pe += 0.5 * k * x * x
            self.spring_loss += c * rate * rate
        self.load_power = 0.0
        for ld in self.spec.get("loads") or []:
            if ld.get("t_start_s", 0.0) <= t < ld.get("t_end_s", math.inf):
                b = self.body[ld["link"]]
                x = self._pt(b, np.array(ld.get("at_m", [0, 0, 0]), float))
                f, tq = np.array(ld.get("force_n", [0, 0, 0]), float), np.array(ld.get("torque_nm", [0, 0, 0]), float)
                if ld.get("follower"):
                    R = d.xmat[b].reshape(3, 3)
                    f, tq = R @ f, R @ tq
                push(b, x, f, tq)
                self.load_power += float(f @ self._vel(b, x) + tq @ d.cvel[b, :3])

    def _vel(self, b, x):
        if b == 0:
            return np.zeros(3)
        cv = self.d.cvel[b]
        return cv[3:] + np.cross(cv[:3], x - self.d.subtree_com[self.m.body_rootid[b]])

    def target(self, dr, t):
        """(value, rate, acceleration) a drive aims at. A position drive takes the differences the
        stepper itself makes, and a velocity table the slope over the step: with the law's own
        derivatives every corner of a table left a kick in the torque, whatever the step."""
        y, dy, ddy = dr["f"](t)
        dt = self.dt
        if self.tumbles or dr["mode"] == "torque" or dr["mode"] == "velocity" and t > self.end - dt / 2:
            return y, dy, ddy
        if dr["mode"] == "velocity":
            return y, (dr["f"](t + dt)[0] - y) / dt if isinstance(dr["law"], dict) and "table" in dr["law"] else dy, 0.0
        before = dr["f"](t - dt)[0] if t > dt / 2 else y - dt * dy + dt * dt / 2 * ddy
        after = dr["f"](t + dt)[0] if t < self.end - dt / 2 else y + dt * dy + dt * dt / 2 * ddy
        return y, (y - before) / dt, (after - 2 * y + before) / (dt * dt)

    def solve(self, t):
        """:meth:`_solve` with the drives re-engaged and any driving torque set."""
        d = self.d
        d.qfrc_applied[:] = 0.0
        for dr in self.drives:
            if dr["eq"] is not None:
                d.eq_active[dr["eq"]] = 1
                continue
            f = dr["f"](t)[0]
            if dr["cap"] is not None and abs(f) > dr["cap"]:
                f = math.copysign(dr["cap"], f)
                dr["saturated"] += 1
            d.qfrc_applied[dr["v"]] = f
        self._solve(t)

    def midpoint(self, t):
        """One step with the accelerations of its middle."""
        mj, m, d, dt = self.mj, self.m, self.d, self.dt
        q, v, sat = d.qpos.copy(), d.qvel.copy(), [dr["saturated"] for dr in self.drives]
        d.qacc_warmstart[:] = d.qacc
        d.qvel[:] = v + dt / 2 * d.qacc
        mj.mj_integratePos(m, d.qpos, v, dt / 2)
        half = d.qvel.copy()
        self.solve(t + dt / 2)
        for dr, s in zip(self.drives, sat):
            dr["saturated"] = s
        d.qacc_warmstart[:] = d.qacc
        d.qvel[:] = v + dt * d.qacc
        d.qpos[:] = q
        mj.mj_integratePos(m, d.qpos, half, dt)
        d.time += dt

    def _solve(self, t):
        """Accelerations and constraint forces at the current state."""
        mj, m, d, dt = self.mj, self.m, self.d, self.dt
        a = 1.0 / (4 * dt)
        while True:
            mj.mj_fwdPosition(m, d)
            mj.mj_sensorPos(m, d)
            mj.mj_energyPos(m, d)
            mj.mj_fwdVelocity(m, d)
            mj.mj_energyVel(m, d)
            self._external(t)
            first = {}
            for r in range(d.nefc):
                if d.efc_type[r] == mj.mjtConstraint.mjCNSTR_FRICTION_DOF:
                    d.efc_R[r] *= _STIFFEN                 # a brake that holds must not creep
                    d.efc_D[r] /= _STIFFEN
                elif d.efc_type[r] == mj.mjtConstraint.mjCNSTR_EQUALITY:
                    first.setdefault(int(d.efc_id[r]), r)
                    # MuJoCo caps solimp at 0.9999 and scales the give to the lightest part: a
                    # small pinion turning a heavy arm would run 2 % off its drive's speed.
                    d.efc_R[r] *= _STIFFEN
                    d.efc_D[r] /= _STIFFEN
            self.rows = first
            for e, ba, pa, bb, pb, _k in self.points:
                r = first[e]
                xa, xb = self._pt(ba, pa), self._pt(bb, pb)
                jd = self._jacdot(ba, xa) - self._jacdot(bb, xb)
                # MuJoCo writes the connect residual as body1 - body2 about ITS anchors; ours differ
                # per pose, so residual, Jacobian and target are all set from the same two points.
                c = xa - xb
                J = self._jac(ba, xa) - self._jac(bb, xb)
                self._set_rows(r, J)
                d.efc_aref[r:r + 3] = -jd @ d.qvel - 2 * a * (J @ d.qvel) - a * a * c
            for dr in self.drives:
                if dr["mode"] == "torque":
                    continue
                y, dy, ddy = self.target(dr, t)
                if dr["eq"] not in first:                     # released: at its force limit
                    continue
                r = first[dr["eq"]]
                v = d.qvel[dr["v"]]
                if dr["mode"] == "velocity":
                    d.efc_aref[r] = dy - (v - y) * a
                else:
                    b = a / 5 if dr["cap"] else a               # gentler when it may saturate
                    d.efc_aref[r] = ddy - 2 * b * (v - dy) - b * b * (d.qpos[dr["q"]] - y)
            mj.mj_fwdActuation(m, d)
            mj.mj_fwdAcceleration(m, d)
            mj.mj_fwdConstraint(m, d)
            over = False
            for dr in self.drives:
                if dr["cap"] is None or dr["mode"] == "torque" or dr["eq"] not in first:
                    continue
                f = d.efc_force[first[dr["eq"]]]
                if abs(f) > dr["cap"]:
                    d.eq_active[dr["eq"]] = 0
                    d.qfrc_applied[dr["v"]] = math.copysign(dr["cap"], f)
                    dr["saturated"] += 1
                    over = True
            if not over:
                return

    def _set_rows(self, r, J):
        self.d.efc_J.reshape(-1, self.m.nv)[r:r + 3] = J

    def torque(self, dr):
        e = dr["eq"]
        return float(self.d.efc_force[self.rows[e]]) if e in self.rows else float(self.d.qfrc_applied[dr["v"]])


def _fullm_takes_data(mj):
    """mj_fullM(m, dst, qM) became mj_fullM(m, d, dst) in newer wheels."""
    return "MjData" in (mj.mj_fullM.__doc__ or "")


def _pinv(s, rcond):
    """Generalised inverse of a symmetric matrix scaled to a unit diagonal: a 1 g part on a
    1 t one is not a rank deficiency."""
    q = 1.0 / np.sqrt(np.maximum(np.diag(s), 1e-300))
    q[np.diag(s) <= 0] = 0.0
    return q[:, None] * np.linalg.pinv(q[:, None] * s * q, rcond=rcond, hermitian=True) * q


def _periods(spec) -> list:
    """The swing of the lighter end of each spring, and of each link on its own sprung joint, s."""
    links, out = spec["links"], []
    for s in spec.get("springs") or []:
        m = min([links[i]["mass_kg"] for i in (s["link_a"], s["link_b"]) if i >= 0] or [1.0])
        if s["stiffness_n_m"] > 0:
            out.append(2 * math.pi * math.sqrt(m / s["stiffness_n_m"]))
    for lk in links:
        jt, k = lk.get("joint_type", "revolute"), float(lk.get("stiffness", 0))
        if k > 0 and jt in ("revolute", "prismatic"):
            m = lk["mass_kg"]
            if jt == "revolute":                               # its own inertia about the joint
                ax = np.array(lk.get("joint_axis", [0, 0, 1]), float) / np.linalg.norm(lk.get("joint_axis", [0, 0, 1]))
                xx, yy, zz, xy, xz, yz = lk.get("inertia_kg_m2") or [*_box_inertia(m, lk["half_extents_m"]), 0, 0, 0]
                m = (ax @ np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]]) @ ax
                     + m * float(np.sum(np.cross(ax, lk.get("com_m", [0, 0, 0])) ** 2)))
            out.append(2 * math.pi * math.sqrt(max(m, 1e-15) / k))
    return out


def auto_dt(spec, duration_s) -> float:
    """A step fine enough for the fastest thing prescribed: 0.35 degree of the fastest
    turning drive, 1/500 of the stiffest spring's period, 1/1000 of the run, at most 1 ms,
    and short enough to meet every row of a drive's table and every load."""
    dt = min(1e-3, duration_s / 1000)
    links = spec["links"]
    for dr in spec.get("drivers") or []:
        if dr["mode"] == "torque":
            continue
        f = make_law(dr["law"])
        ts = np.linspace(0, duration_s, 400)
        w = max(abs(f(t)[0 if dr["mode"] == "velocity" else 1]) for t in ts)
        if links[dr["link"]].get("joint_type", "revolute") == "revolute" and w > 0:
            dt = min(dt, math.radians(0.35) / w)
        if isinstance(dr["law"], dict) and dr["law"].get("freq_hz"):
            dt = min(dt, 1 / (1000 * dr["law"]["freq_hz"]))
    dt = min([dt, *(period / 500 for period in _periods(spec))])
    if spec.get("self_collision") or spec.get("obstacles"):
        dt = min(dt, 5e-4)
    dt = max(dt, duration_s / _MAX_STEPS, 1e-7)
    while duration_s / dt < _MAX_RETRY and overlooked(spec, dt, math.ceil(duration_s / dt), 0.1):
        dt /= 2
    return dt


def doubts(spec: dict, gravity=(0.0, 0.0, -9.81)) -> list:
    """What in ``spec`` no real mechanism has, or this kind of model does not describe: reasons to disown the
    answer, most of them wrong units. Those the caller found with more in hand (a material's card) are in
    ``spec["doubts"]`` and come first."""
    links, out = spec["links"], list(spec.get("doubts") or [])
    names = [lk.get("name") or f"link_{i}" for i, lk in enumerate(links)]
    g = float(np.linalg.norm(gravity))
    if g > _MAX_G:
        out.append(f"gravity is {g:.4g} m/s2, {g / 9.81:.3g} times Earth's: it takes m/s2, and 9810 is Earth's in mm/s2. Give [0, 0, -9.81]; "
                   "if so hard a shock is meant, the numbers are those of it held steady")
    # how far each link reaches from its own joint: its centre, where that is a lever, and where other things hold it
    reach = [float(np.linalg.norm(lk.get("com_m", [0, 0, 0]))) if lk.get("joint_type", "revolute") in ("revolute", "ball") else 0.0 for lk in links]
    for i, lk in enumerate(links):
        if int(lk.get("parent", -1)) >= 0:
            p = int(lk["parent"])
            reach[p] = max(reach[p], float(np.linalg.norm(lk.get("joint_pos_m", [0, 0, 0]))))
    for key in ("loop_closures", "springs"):
        for it in spec.get(key) or []:
            for e in "ab":
                if int(it[f"link_{e}"]) >= 0:
                    reach[int(it[f"link_{e}"])] = max(reach[int(it[f"link_{e}"])], float(np.linalg.norm(it[f"at_{e}_m"])))
    for ld in spec.get("loads") or []:
        reach[int(ld["link"])] = max(reach[int(ld["link"])], float(np.linalg.norm(ld.get("at_m") or [0, 0, 0])))
    sides = [sorted(2 * float(h) for h in lk["half_extents_m"]) if lk.get("half_extents_m")
             else sorted(np.ptp(np.concatenate([np.asarray(h, float) for h in lk["hulls_m"]]), axis=0).tolist()) if lk.get("hulls_m") else None
             for lk in links]
    for i, lk in enumerate(links):
        if not lk.get("half_extents_m") or lk.get("flex") or not reach[i] > 300 * sides[i][2]:
            continue
        # a small cube is how one writes a point mass or a bob on a string; a bar, or a speck with a solid's density, is a part
        solid = sides[i][2] < _MIN_SIZE and 10 <= lk["mass_kg"] / max(math.prod(sides[i]), 1e-300) <= 23000
        if solid or sides[i][2] >= 3 * sides[i][1]:
            out.append(f"{names[i]} is a box {1000 * sides[i][2]:.3g} mm long, held or centred {1000 * reach[i]:.4g} mm from its joint: "
                       "box_mm and the points must be in one unit, mm, not metres")
    roots = [np.array(lk.get("joint_pos_m", [0, 0, 0]), float) for lk in links if int(lk.get("parent", -1)) < 0]
    roots += [np.array(it[f"at_{e}_m"], float) for key in ("loop_closures", "springs") for it in spec.get(key) or [] for e in "ab"
              if int(it[f"link_{e}"]) < 0]
    span = max([*reach, *(s[2] for s in sides if s), *(float(np.linalg.norm(r - roots[0])) for r in roots)])
    if 0 < span < _MIN_SIZE:
        out.append(f"the whole mechanism is {1000 * span:.3g} mm across: lengths are in mm, so check they were not typed in metres. In a real one "
                   "under 1 mm, air and adhesion, which are not in this model, outweigh weight and inertia")
    mass, bar = sum(float(lk["mass_kg"]) for lk in links), any(s and s[2] >= 3 * s[0] for s in sides)
    if (bar or max(reach) > 0) and span > 0 and mass / span ** 3 > _MAX_PACKED:
        out.append(f"the links weigh {1000 * mass:.3g} g together in a mechanism {1000 * span:.3g} mm across: denser than any solid. "
                   "Check that the lengths are in mm, not metres, and the masses in g")
    boxes = [math.prod(s) for s in sides if s]
    if len(boxes) == len(links) and mass < 1.2 * sum(boxes):
        out.append(f"the links together are lighter than the air they displace ({1000 * mass:.3g} g in {1e6 * sum(boxes):.3g} cm3): "
                   "mass_g is in g and density_g_cm3 in g/cm3 (steel is 7.85)")
    if spec.get("obstacles") or spec.get("self_collision"):
        mu, tau = float(spec.get("friction", 0.3)), float(spec.get("contact_time_s", 0.002))
        if mu > _MAX_FRICTION:
            out.append(f"friction is {mu:.3g}: it is a coefficient, force over load, not a percentage or an angle. Steel on steel is 0.2 to 0.6, rubber about 1")
        if tau > _MAX_CONTACT_S:
            out.append(f"contact_time_s is {tau:.3g}: it is in seconds, and parts sink into each other for that long. Hard parts touch for 0.002 or less")
    return out


def overstretched(name: str, lengths, free_m: float, tension_only=False) -> str | None:
    """Why a spring cannot have the ``lengths`` (shortest, longest, m) a run gives it, or None. One of no
    free length, which pulls in proportion to its length, may have any."""
    low, high = (float(v) for v in lengths)
    if not free_m > 0:
        return None
    if high > _MAX_STRETCH * free_m:
        return (f"{name}, a spring, is drawn out to {high / free_m:.3g} times its free length of {1000 * free_m:.4g} mm; even rubber breaks near {_MAX_STRETCH:g}. "
                "Check free_length_mm, stiffness_n_mm and where it is hung")
    if low < free_m / _MAX_STRETCH and not tension_only:
        return (f"{name}, a spring, is squashed to {low / free_m:.2g} times its free length of {1000 * free_m:.4g} mm, where its coils have long met. "
                "Check free_length_mm and stiffness_n_mm (N/mm)")
    return None


def too_fast(name: str, speed_m_s: float) -> str | None:
    """Why no part moves at this speed, or None."""
    if not speed_m_s > _MAX_SPEED:
        return None
    return (f"{name} reaches {speed_m_s:.3g} m/s: the strongest rotors burst near {_MAX_SPEED:g} m/s and air drag, not in this model, would hold it far below. "
            "Check the units of what drives it: torque_nm is N.m, force_n N, rate_dps degrees per second, rate_mm_s mm/s, mass_g g")


def _corners(lk) -> np.ndarray:
    """The corners of a link's box from its centre of mass, or of the box round its hulls. A turning wheel's box
    reaches 1.4 times too far."""
    if lk.get("hulls_m"):
        pts = np.concatenate([np.asarray(h, float) for h in lk["hulls_m"]]) - np.asarray(lk.get("com_m", [0, 0, 0]), float)
        low, high = pts.min(axis=0), pts.max(axis=0)
    else:
        high = np.asarray(lk.get("half_extents_m") or [0, 0, 0], float)
        low = -high
    return np.array([[(low, high)[(k >> j) & 1][j] for j in range(3)] for k in range(8)])


def _integrate(spec, duration_s, dt, gravity, samples):
    sim = _Sim(spec, dt, gravity)
    mj, m, d = sim.mj, sim.m, sim.d
    sim.end = duration_s                         # what a drive's table does later is not this run's load
    sim.assemble()
    n = max(int(math.ceil(duration_s / dt - 1e-9)), 1)
    if n > _MAX_STEPS:
        raise ValueError(f"{n} steps is over the {_MAX_STEPS} limit: raise dt_s or shorten duration_s")
    k = max(min(int(samples), n), 1)
    marks = {round(i * n / k) for i in range(k + 1)}            # the last sample is the end of the run
    nl = sim.n
    start_pose = [float(d.qpos[q]) if q is not None else None for q in sim.qa]
    peak = {k: 0.0 for k in range(len(sim.drives))}
    at = {k: 0.0 for k in peak}
    sq = {k: 0.0 for k in peak}
    react = np.zeros(nl)
    moment = np.zeros(nl)
    creact = np.zeros(len(spec.get("loop_closures") or []))
    lo, hi = np.full((nl, 3), np.inf), np.full((nl, 3), -np.inf)
    qlo, qhi = np.full(nl, np.inf), np.full(nl, -np.inf)
    vpk = np.zeros(nl)
    tail = np.zeros(nl)
    ntail = 0
    gap = 0.0
    hits: dict = {}
    limit_hit: dict = {}
    series, traj, orn = [], [[] for _ in range(nl)], [[] for _ in range(nl)]
    work = loss = 0.0
    e0 = escale = None
    contact_seen = False
    names = [lk.get("name") or f"link_{i}" for i, lk in enumerate(sim.links)]
    spring_pk = [0.0] * len(sim.springs)
    spring_len = [(math.inf, 0.0)] * len(sim.springs)
    corners = np.array([_corners(lk) for lk in sim.links])          # from each link's centre, in its own axes
    tip = np.linalg.norm(corners, axis=2).max(axis=1)
    speed, turn = np.zeros(nl), 0.0
    roots = m.body_rootid[sim.body]
    gear_miss = 0.0
    owner = {f"G{i}": nm for i, nm in enumerate(names)}
    owner.update({f"O{j}": ob.get("name") or "obstacle" for j, ob in enumerate(spec.get("obstacles") or [])})
    geom_owner = {g: owner[m.geom(g).name.split("_")[0]] for g in range(m.ngeom)}
    wrench = np.zeros(6)
    for step in range(n + 1):
        t = step * dt
        sim.solve(t)
        if not np.all(np.isfinite(d.qacc)):
            raise RuntimeError(f"the motion diverged at t={t:.5g} s: "
                               + ("a drive moves a loop past where it can reach" if sim.points and sim.drives
                                  else "use a smaller dt_s"))
        # --- loads
        mj.mj_rnePostConstraint(m, d)
        p_drive = 0.0
        tq = []
        for k, dr in enumerate(sim.drives):
            f = sim.torque(dr)
            tq.append(f)
            sq[k] += f * f
            if abs(f) > peak[k]:
                peak[k], at[k] = abs(f), t
            p_drive += f * d.qvel[dr["v"]]
        F = d.cfrc_int[sim.body, 3:]
        T = d.cfrc_int[sim.body, :3]
        for i, b in enumerate(sim.body):
            react[i] = max(react[i], float(np.linalg.norm(F[i])))
            anchor = d.xanchor[sim.joint[i]] if sim.joint[i] is not None else d.xpos[b]
            Ta = T[i] + np.cross(d.subtree_com[m.body_rootid[b]] - anchor, F[i])
            if sim.va[i] is not None and m.jnt_type[sim.joint[i]] == 3:
                ax = d.xaxis[sim.joint[i]]
                Ta = Ta - ax * (ax @ Ta)
            moment[i] = max(moment[i], float(np.linalg.norm(Ta)))
        cl = np.zeros((len(creact), 3))
        for e, _a, _pa, _b, _pb, k in sim.points:
            r = sim.rows[e]
            cl[k] += d.efc_force[r:r + 3]
        creact = np.maximum(creact, np.linalg.norm(cl, axis=1)) if len(creact) else creact
        c = max([float(np.linalg.norm(sim._pt(a, pa) - sim._pt(b, pb))) for _, a, pa, b, pb, _k in sim.points] or [0.0])
        gap = max(gap, c)
        for s, (length, f) in enumerate(sim.spring_state):
            spring_pk[s] = max(spring_pk[s], abs(f))
            spring_len[s] = min(spring_len[s][0], length), max(spring_len[s][1], length)
        for g in spec.get("gears") or []:
            wb, wa = d.qvel[sim.va[g["link_b"]]], d.qvel[sim.va[g["link_a"]]]
            gear_miss = max(gear_miss, abs(wb + wa / float(g["ratio"])))
        # --- motion
        com = d.xipos[sim.body]
        lo, hi = np.minimum(lo, com), np.maximum(hi, com)
        cv = d.cvel[sim.body]
        spin = np.linalg.norm(cv[:, :3], axis=1)
        v_com = cv[:, 3:] + np.cross(cv[:, :3], com - d.subtree_com[roots])
        fast = np.linalg.norm(v_com, axis=1) + spin * tip
        for i in np.flatnonzero(fast > _MAX_SPEED):              # a long shaft turning about itself is slow at its ends
            at_corner = corners[i] @ d.xmat[sim.body[i]].reshape(3, 3).T
            fast[i] = np.linalg.norm(v_com[i] + np.cross(cv[i, :3], at_corner), axis=1).max()
        speed = np.maximum(speed, fast)
        turn = max(turn, float(spin.max()))
        for i in range(nl):
            if sim.qa[i] is not None:
                q = d.qpos[sim.qa[i]]
                qlo[i], qhi[i] = min(qlo[i], q), max(qhi[i], q)
                vpk[i] = max(vpk[i], abs(d.qvel[sim.va[i]]))
                if step >= 0.8 * n:
                    tail[i] += d.qvel[sim.va[i]]
        ntail += step >= 0.8 * n
        # --- contact and stops
        for c_i in range(d.ncon):
            con = d.contact[c_i]
            if con.dist > 0 or con.efc_address < 0:
                continue
            contact_seen = True
            pair = (geom_owner.get(int(con.geom1), "?"), geom_owner.get(int(con.geom2), "?"))
            if pair[0] not in names:
                pair = pair[::-1]
            mj.mj_contactForce(m, d, c_i, wrench)
            h = hits.get(pair)
            if h is None or t - h[-1]["t_end_s"] > max(5 * dt, 1e-3):
                hits.setdefault(pair, []).append(
                    {"t_s": round(t, 6), "t_end_s": t, "step": step, "between": list(pair),
                     "max_depth_m": 0.0, "peak_force_n": 0.0, "_f": 0.0, "_s": -1})
            h = hits[pair][-1]
            h["_f"] = float(np.linalg.norm(wrench[:3])) + (h["_f"] if h["_s"] == step else 0.0)
            h["_s"], h["t_end_s"] = step, t
            h["max_depth_m"] = max(h["max_depth_m"], float(-con.dist))
            h["peak_force_n"] = max(h["peak_force_n"], h["_f"])
        for r in range(d.nefc):
            if d.efc_type[r] == mj.mjtConstraint.mjCNSTR_LIMIT_JOINT and d.efc_force[r] > 0:
                i = next((i for i, j in enumerate(sim.joint) if j == d.efc_id[r]), None)
                if i is not None:
                    lh = limit_hit.setdefault(names[i], {"t_s": round(t, 6), "peak_load": 0.0})
                    lh["peak_load"] = max(lh["peak_load"], float(d.efc_force[r]))
        # --- energy
        E = float(d.energy[0] + d.energy[1]) + sim.spring_pe
        p_loss = sim.spring_loss - float(d.qfrc_damper @ d.qvel)
        for r in range(d.nefc):
            if d.efc_type[r] == mj.mjtConstraint.mjCNSTR_FRICTION_DOF:
                p_loss -= float(d.efc_force[r] * d.efc_vel[r])
        p_in = p_drive + sim.load_power
        if e0 is None:
            e0, escale, p_prev, eflow = E, [E, E, 0.0], (p_in, p_loss), 0.0
        else:
            work += 0.5 * (p_in + p_prev[0]) * dt
            loss += 0.5 * (p_loss + p_prev[1]) * dt
            eflow += 0.5 * (abs(p_in) + abs(p_prev[0])) * dt
            p_prev = (p_in, p_loss)
            escale = [min(escale[0], E), max(escale[1], E), max(escale[2], float(d.energy[1]))]
        if step in marks:
            row = [t]
            for i in range(nl):
                row += [float(d.qpos[sim.qa[i]]), float(d.qvel[sim.va[i]])] if sim.qa[i] is not None else [None, None]
                traj[i].append([round(float(x), 6) for x in com[i]])
                w, x, y, z = d.xquat[sim.body[i]]
                orn[i].append([round(float(q), 6) for q in (x, y, z, w)])
            series.append(row + tq)
        if step < n and sim.tumbles:
            sim.midpoint(t)
        elif step < n:
            mj.mj_Euler(m, d)
    miss = (E - e0) - (work - loss)
    scale = max(escale[1] - escale[0], escale[2], eflow, 1e-12)
    return {"sim": sim, "names": names, "n": n, "dt": dt, "peak": peak, "at": at,
            "rms": {k: math.sqrt(v / (n + 1)) for k, v in sq.items()}, "react": react, "moment": moment,
            "creact": creact, "lo": lo, "hi": hi, "qlo": qlo, "qhi": qhi, "vpk": vpk,
            "tail": tail / max(ntail, 1), "gap": gap, "start_pose": start_pose,
            "hits": [h for v in hits.values() for h in v], "limits": limit_hit, "series": series,
            "traj": traj, "orn": orn, "energy_pct": 100 * abs(miss) / scale, "work": work, "loss": loss, "kinetic": escale[2],
            "contact": contact_seen or bool(limit_hit), "spring_pk": spring_pk, "spring_len": spring_len, "speed": speed, "turn": math.degrees(turn) * dt, "gear_miss": gear_miss,
            "final": [float(d.qvel[v]) if v is not None else None for v in sim.va],
            "final_q": np.array([d.qpos[q] if q is not None else 0.0 for q in sim.qa]),
            "final_com": d.xipos[sim.body].copy()}


def validate(spec: dict) -> None:
    """Raise ValueError naming the first thing in ``spec`` that cannot be simulated."""
    links = spec.get("links") or []
    if not links:
        raise ValueError("links is empty")
    n = len(links)
    for i, lk in enumerate(links):
        if not float(lk.get("mass_kg", 0)) > 0:
            raise ValueError(f"link {i} ({lk.get('name') or 'unnamed'}): mass must be > 0")
        if min(float(lk.get(k) or 0) for k in ("damping", "dry_friction")) < 0:
            raise ValueError(f"link {i}: damping and dry_friction must be >= 0; below it a joint would drive itself")
        if not (lk.get("half_extents_m") or lk.get("inertia_kg_m2")):
            raise ValueError(f"link {i}: give box_mm, a CAD handle, or an inertia")
        if not -1 <= int(lk.get("parent", -1)) < n or int(lk.get("parent", -1)) == i:
            raise ValueError(f"link {i}: parent {lk.get('parent')} is not another link's index (or -1)")
        if lk.get("limits") is not None:
            (a, b), q = lk["limits"], float(lk.get("initial", 0.0))
            if not a < b:
                raise ValueError(f"link {i}: limits must be [low, high] with low < high")
            if not a - 1e-9 <= q <= b + 1e-9:
                raise ValueError(f"link {i} starts outside its limits; set its initial position within them")
        if lk.get("joint_type") == "free" and int(lk.get("parent", -1)) != -1:
            raise ValueError(f"link {i}: a free part has no parent; use parent -1")
        j, seen = i, set()
        while j >= 0:
            if j in seen:
                raise ValueError(f"link {i}: its parents form a cycle; close loops with loop_closures")
            seen.add(j)
            j = int(links[j].get("parent", -1))
    if (all(lk.get("joint_type") == "fixed" for lk in links) and not (spec.get("base") or {}).get("mass_kg")
            and not any(lk.get("flex") for lk in links)):
        # a flexible link bends under fixed joints (a clamped cantilever), so it is not nothing moving
        raise ValueError("every joint is fixed: nothing can move")
    named = [lk["name"] for lk in links if lk.get("name")]
    if len(named) != len(set(named)):
        raise ValueError("two links have the same name; results are reported by name")
    for key, fields in (("loop_closures", ("link_a", "link_b")), ("gears", ("link_a", "link_b")),
                        ("springs", ("link_a", "link_b")), ("drivers", ("link",)), ("loads", ("link",))):
        for k, it in enumerate(spec.get(key) or []):
            for f in fields:
                low = 0 if key in ("gears", "drivers", "loads") else -1
                if not low <= int(it[f]) < n:
                    raise ValueError(f"{key}[{k}].{f} = {it[f]} is not a link index")
    driven = [d["link"] for d in spec.get("drivers") or []]
    one_axis = ("revolute", "prismatic")
    for k in driven:
        if links[k].get("joint_type", "revolute") not in one_axis:
            raise ValueError(f"link {k} has a {links[k]['joint_type']} joint: only a revolute or prismatic one takes a drive")
    for k, g in enumerate(spec.get("gears") or []):
        if any(links[int(g[f])].get("joint_type", "revolute") not in one_axis for f in ("link_a", "link_b")):
            raise ValueError(f"gears[{k}] joins two revolute or prismatic joints")
        if float(g["ratio"]) == 0:
            raise ValueError(f"gears[{k}].ratio is 0")
    for k, s in enumerate(spec.get("springs") or []):
        if min(float(s.get(f) or 0) for f in ("stiffness_n_m", "free_length_m", "damping_n_s_m")) < 0:
            raise ValueError(f"springs[{k}]: stiffness, free length and damping must be >= 0")
    for k, ld in enumerate(spec.get("loads") or []):
        if not ld.get("t_end_s", math.inf) > max(ld.get("t_start_s", 0.0), 0.0):
            raise ValueError(f"loads[{k}] is never on: t_end_s must be after t_start_s and after 0")
    for k, dr in enumerate(spec.get("drivers") or []):
        if dr.get("max_force") is not None and not dr["max_force"] > 0:
            raise ValueError(f"drivers[{k}]: max_force must be > 0")
        if isinstance(dr["law"], dict) and float(dr["law"].get("freq_hz", 0)) < 0:
            raise ValueError(f"drivers[{k}]: freq_hz must be >= 0; turn a sine round with phase_deg or a negative amplitude")
    if not float(spec.get("friction", 0.3)) >= 0 or not float(spec.get("contact_time_s", 0.002)) > 0:
        raise ValueError("friction must be >= 0 and contact_time_s > 0")
    if len(driven) != len(set(driven)):
        raise ValueError("two drivers on one link")


def explain(e: Exception, why: list) -> Exception:
    """The error ``e`` of a run that ``doubts`` had reasons against, which are likelier the cause."""
    return ValueError(f"{'. '.join(why)}. It stopped with: {e}") if why else e


def never_on(spec, duration_s: float) -> list:
    """The loads that start after the run is over, which the answer therefore leaves out."""
    return [f"loads[{k}] starts at t = {ld['t_start_s']:.4g} s and the run ends at {duration_s:.4g} s, so it does nothing: t_start_s is in seconds, "
            "not ms, or give a longer duration_s" for k, ld in enumerate(spec.get("loads") or []) if ld.get("t_start_s", 0.0) >= duration_s > 0]


def overlooked(spec, dt: float, steps: int, most: float) -> str | None:
    """What a run of ``steps`` steps of ``dt`` jumps over, or None: a row of a drive's table or a crest of its sine further
    than ``most`` of its range from its values at the steps on either side, or a load that is on for less than a step.
    Halving the step need not show it: both runs may miss it."""
    end, name = dt * steps, lambda i: spec["links"][int(i)].get("name") or f"link_{i}"
    for dr in spec.get("drivers") or []:
        law = dr["law"]
        if not isinstance(law, dict):
            continue
        f = make_law(law)
        if "table" not in law:                                   # the first hundred crests and troughs
            if not float(law["freq_hz"]) > 0:
                continue
            half, phase = 0.5 / float(law["freq_hz"]), math.radians(float(law.get("phase_deg", 0.0))) / math.pi - 0.5
            at, span = [(k - phase) * half for k in range(math.ceil(phase), math.ceil(phase) + 100)], 2 * abs(float(law["amplitude"]))
        else:
            at = [float(t) for t, _y in law["table"]]
            seen = [f(t)[0] for t in at if 0 <= t <= end] or [0.0]
            span = max(seen) - min(seen)
        for t in at:
            if not 0 <= t <= end:
                continue
            i, y = int(t / dt), f(t)[0]
            near = [f(min(max(k * dt, 0.0), end))[0] for k in range(i - 1, i + 3)]
            if max(y - max(near), min(near) - y) > most * span:
                return (f"Steps of {1000 * dt:.3g} ms jump over what drives {name(dr['link'])} at t = {t:.4g} s: use a smaller dt_s, or a shorter run")
    for ld in spec.get("loads") or []:
        on, off = max(ld.get("t_start_s", 0.0), 0.0), min(ld.get("t_end_s", math.inf), end)
        if 0 < off - on < dt:
            return (f"Steps of {1000 * dt:.3g} ms jump over the load on {name(ld['link'])}, which lasts {1000 * (off - on):.3g} ms: use a smaller dt_s, "
                    "or a shorter run")
    return None


def _slow_dt(spec) -> float:
    """The longest step that follows what is given of the motion's pace, but for its turning: a sine drive, a
    spring's or sprung joint's swing in 50 steps, a blow in 8."""
    dt = math.inf
    for dr in spec.get("drivers") or []:
        if isinstance(dr["law"], dict) and dr["law"].get("freq_hz"):
            dt = min(dt, 1 / (120 * dr["law"]["freq_hz"]))
    for ld in spec.get("loads") or []:
        dt = min(dt, max(ld.get("t_end_s", math.inf) - max(ld.get("t_start_s", 0.0), 0.0), 0.0) / 8 or math.inf)
    return min([dt, *(period / 50 for period in _periods(spec))])


def _judge_step(spec, r, checked: bool) -> str | None:
    """Why the step of run ``r`` is too long, or None: from how far the fastest link turns in one. That is all there is to go
    by without a second solve, and halving the step proves nothing when both runs see the same few angles of a turn."""
    turn, most = r["turn"], _COARSE_DEG if checked else _FINE_DEG
    if turn > most:
        return (f"The fastest link turns {turn:.3g} degrees in one step of {1000 * r['dt']:.3g} ms, too far to see its peaks ({most:g} degrees at most"
                + ("" if checked else " unless check_dt is on") + "): use a smaller dt_s, or leave it out")
    if missed := overlooked(spec, r["dt"], r["n"], 0.1 if checked else 0.02):
        return missed
    if checked:
        return None
    if r["contact"]:
        return "The step was not checked (check_dt is false), and through a contact or a stop only a second solve can judge it: leave check_dt on"
    need = _slow_dt(spec)
    if r["dt"] > need * (1 + 1e-9):
        return f"A step of {1000 * r['dt']:.3g} ms is too long for a spring, a sine drive or a short load here, which needs {1000 * need:.3g} ms: use a smaller dt_s"
    return None


def _check_step(spec, duration_s, dt, gravity, r) -> dict:
    """The same run at half the step (at twice the step when half would be too many)."""
    other = dt / 2 if 2 * r["n"] <= _MAX_STEPS else 2 * dt
    f = _integrate(spec, duration_s, other, gravity, 1)
    size = max(float((f["hi"] - f["lo"]).max()), 1e-6)
    idle = 1e-6 * r["kinetic"] + 1e-12                    # a drive with nothing to push has only noise
    out = {"dt_s": other,
           "drive_peak_change_pct": round(max([100 * abs(f["peak"][k] - r["peak"][k]) / max(f["peak"][k], idle)
                                               for k in f["peak"]] or [0.0]), 3),
           "end_position_change_pct": round(100 * float(np.abs(f["final_com"] - r["final_com"]).max()) / size, 3)}
    return {**out, "pass": out["drive_peak_change_pct"] <= 2 and out["end_position_change_pct"] <= 2}


def _drive_stops(spec, names, duration_s) -> list:
    """Warnings for position tables that end, or begin after a wait, at speed."""
    out = []
    for dr in spec.get("drivers") or []:
        if dr["mode"] != "position" or "table" not in (dr["law"] if isinstance(dr["law"], dict) else {}):
            continue
        f, ts = make_law(dr["law"]), [float(p[0]) for p in dr["law"]["table"]]
        top = max(abs(f(t)[1]) for t in np.linspace(ts[0], ts[-1], 200))
        for t, inside in ((ts[0], ts[0] > 1e-9), (ts[-1], ts[-1] < duration_s - 1e-9)):
            if inside and t < duration_s and abs(f(t)[1]) > 0.01 * max(top, 1e-12):
                out.append(f"The table of {names[dr['link']]} jumps between rest and full speed at t={t:g} s: the drive "
                           "load there is a shock with no real size. Repeat that row a moment later or earlier to ease it")
    return out


def run(spec: dict, duration_s: float = 1.0, dt_s: float | None = None,
        gravity=(0.0, 0.0, -9.81), samples: int = 60, check_dt: bool = True, poses: bool = False) -> dict:
    """Simulate a mechanism. ``spec`` is SI (m, kg, rad, N):

    * ``links``: [{name, mass_kg, half_extents_m and/or inertia_kg_m2 [xx,yy,zz,xy,xz,yz]
      about the COM, hulls_m (lists of points, link frame; the convex hull of each makes contact), parent
      (-1 = base), joint_type revolute|prismatic|ball|free|fixed, joint_axis, joint_pos_m
      (parent frame), com_m, initial, initial_rate, limits [lo, hi], damping, dry_friction,
      stiffness, spring_rest; free and ball: initial_spin, initial_velocity of the COM, link axes}]
    * ``loop_closures``: [{link_a, link_b, at_a_m, at_b_m, axis?}]. A pin through both
      points; ``axis`` also keeps the two parts' pin lines aligned (a spatial hinge).
    * ``drivers``: [{link, mode velocity|position|torque, law (see make_law), max_force}]
    * ``gears`` {link_a, link_b, ratio}: w_b = -w_a / ratio.
    * ``springs`` {link_a, link_b, at_a_m, at_b_m, stiffness_n_m, free_length_m,
      damping_n_s_m, tension_only}; ``loads`` {link, at_m, force_n, torque_nm, t_start_s,
      t_end_s, follower}.
    * ``obstacles`` [{name, half_extents_m | hulls_m, pos_m}], ``self_collision``,
      ``friction``, ``contact_time_s``.

    Returns the payload documented on the ``mechanism_simulate_submit`` tool."""
    validate(spec)
    if dt_s is not None and not dt_s > 0:
        raise ValueError("dt_s must be > 0")
    names = [lk.get("name") or f"link_{i}" for i, lk in enumerate(spec["links"])]
    stops, why = _drive_stops(spec, names, duration_s), doubts(spec, gravity) + never_on(spec, duration_s)
    dt = float(dt_s) if dt_s else auto_dt(spec, duration_s)
    while True:
        dt = duration_s / max(1, math.ceil(duration_s / dt - 1e-9))      # end exactly on duration_s
        finer = dt_s is None and 4 * duration_s / dt <= _MAX_RETRY
        try:
            r = _integrate(spec, duration_s, dt, gravity, samples)
            dt_check = _check_step(spec, duration_s, dt, gravity, r) if check_dt else None
        except ValueError as e:
            raise explain(e, why) from None
        except RuntimeError as e:                                        # diverged
            if not finer:
                raise explain(e, why) from None
            dt /= 4
            continue
        coarse = _judge_step(spec, r, check_dt)
        good = r["energy_pct"] <= 1.0 and (dt_check is None or dt_check["pass"]) and not coarse
        # what sets the pace is not always visible beforehand: a spin that builds up, a light rod
        if good or not finer or r["contact"] or r["sim"].locked or stops:
            break
        dt /= 4
    links = spec["links"]
    warnings = list(stops) + ([coarse] if coarse else [])
    if dt_check and not dt_check["pass"]:
        warnings.append("Halving the time step changes the answer by more than 2 %"
                        + (" (normal after an impact: read contact results as indicative)" if r["contact"]
                           else "" if stops else ": use a smaller dt_s"))
    sim = r["sim"]
    nd = sum(dr["mode"] != "torque" for dr in sim.drives)
    if sim.locked:
        warnings.append("The drives and gears cannot all be met: the mechanism is locked, over-constrained, or "
                        "starts at a dead centre (give the driven joint its initial position)")
    if r["gear_miss"] > 1e-3 * max(float(r["vpk"].max()), 1e-9):
        warnings.append("A gear ratio was not held: conflicting gears or drives fight each other")
    for k, g in enumerate(spec.get("gears") or []):
        a, b = int(g["link_a"]), int(g["link_b"])
        pa, pb = int(links[a].get("parent", -1)), int(links[b].get("parent", -1))
        if pa != pb and pa != b and pb != a:
            warnings.append(f"gears[{k}] ties {names[a]} and {names[b]} by their joint angles, but they are hung on "
                            "different links. For gears on a turning carrier hang both on the carrier")
    for dr in sim.drives:
        lk, law0 = links[dr["link"]], dr["f"](0.0)[0]
        given = {"position": lk.get("initial"), "velocity": lk.get("initial_rate")}.get(dr["mode"])
        if given and abs(given - law0) > 1e-9 * max(1.0, abs(given)):
            warnings.append(f"{names[dr['link']]} starts where its drive says, not at the initial value given")
    if sim.mobility > nd and spec.get("drivers"):
        warnings.append(f"{sim.mobility} degrees of freedom and {nd} prescribed: the rest move under "
                        "gravity and inertia alone")
    if r["limits"]:
        warnings.append("A stop is rigid and does not bounce: the load as it is hit depends on the time step")
    if r["hits"]:
        warnings.append("Contact forces come from a rigid-body penalty model (contact_time_s): use them to see "
                        "what touches and when. For impact stress use impact_dynamics_submit")
    for k, dr in enumerate(sim.drives):
        if dr["saturated"]:
            warnings.append(f"Drive {k} ({names[dr['link']]}) hit its max_force for "
                            f"{100 * dr['saturated'] / (r['n'] + 1):.0f} % of the run and did not follow its law")
    rev = [lk.get("joint_type", "revolute") == "revolute" for lk in links]

    def jv(i, x, nd_=4):          # rad -> deg, m -> mm
        return None if x is None or not math.isfinite(x) else round(math.degrees(x) if rev[i] else x * 1000, nd_)
    loop = max([np.linalg.norm(p) for pt in sim.points for p in (pt[2], pt[4])] + [1e-3])
    energy_ok = None if r["contact"] else bool(r["energy_pct"] <= 1.0)
    if energy_ok is False:
        warnings.append(f"Energy balance is off by {r['energy_pct']:.2g} %"
                        + ("" if stops or sim.locked else ": use a smaller dt_s"))
    gates = {"loops_closed": bool(r["gap"] <= 1e-3 * loop), "energy_balance": energy_ok,
             "time_step": not coarse and (dt_check is None or dt_check["pass"]), "not_locked": not sim.locked}
    if not gates["loops_closed"]:
        warnings.append(f"A loop opened by {r['gap'] * 1000:.3g} mm: use a smaller dt_s")
    pts_lo, pts_hi = r["lo"].min(axis=0), r["hi"].max(axis=0)
    drive_of = {dr["link"]: k for k, dr in enumerate(sim.drives)}
    joints = []
    for i, nm in enumerate(names):
        j = {"link": nm, "type": links[i].get("joint_type", "revolute"),
             "peak_reaction_n": round(float(r["react"][i]), 4),
             "peak_bending_moment_nm": round(float(r["moment"][i]), 6)}
        if sim.qa[i] is not None:
            u = "deg" if rev[i] else "mm"
            j.update({f"start_{u}": jv(i, r["start_pose"][i]), f"min_{u}": jv(i, r["qlo"][i]),
                      f"max_{u}": jv(i, r["qhi"][i]), f"peak_rate_{u}_s": jv(i, r["vpk"][i])})
        joints.append(j)
    cols = ["t_s"]
    for i, nm in enumerate(names):
        cols += [f"{nm}.{'deg' if rev[i] else 'mm'}", f"{nm}.{'deg' if rev[i] else 'mm'}_s"]
    cols += [f"{names[dr['link']]}.drive_{'nm' if rev[dr['link']] else 'n'}" for dr in sim.drives]
    rows = [[round(row[0], 6)] + [jv(i // 2, x) if i < 2 * len(names) else round(x, 6)
                                  for i, x in enumerate(row[1:])] for row in r["series"]]
    keep = [0] + [c for c in range(1, len(cols)) if any(row[c] is not None for row in rows)]
    bbox = (pts_hi - pts_lo).tolist()
    out = {
        "engine": "mujoco", "ok": True, "steps": r["n"], "duration_s": duration_s, "dt_s": dt,
        "mobility_dof": sim.mobility,
        "gates": gates, "gated": all(v is not False for v in gates.values()), "warnings": warnings,
        "drives": [{"link": names[dr["link"]], "mode": dr["mode"], "unit": "N*m" if rev[dr["link"]] else "N",
                    "peak": round(r["peak"][k], 6), "peak_at_s": round(r["at"][k], 6), "rms": round(r["rms"][k], 6),
                    "saturated_pct": round(100 * dr["saturated"] / (r["n"] + 1), 1)}
                   for k, dr in enumerate(sim.drives)],
        "joints": joints,
        "closures": [{"between": [("ground" if c[x] < 0 else names[c[x]]) for x in ("link_a", "link_b")],
                      "peak_force_n": round(float(r["creact"][k]), 4)}
                     for k, c in enumerate(spec.get("loop_closures") or [])],
        "springs": [{"peak_force_n": round(f, 4)} for f in r["spring_pk"]],
        "limits_hit": r["limits"],
        "max_closure_gap_mm": round(r["gap"] * 1000, 6),
        "energy_balance_pct": round(r["energy_pct"], 4), "drive_work_j": round(r["work"], 6),
        "dissipated_j": round(r["loss"], 6), "dt_check": dt_check,
        "max_torques": {f"joint_{i}": round(r["peak"][drive_of[i]], 6) if i in drive_of else 0.0
                        for i in range(len(names))},
        "joint_velocity": {nm: (round(r["final"][i], 6) if r["final"][i] is not None else 0.0) for i, nm in enumerate(names)},
        "mean_joint_velocity": {nm: round(float(r["tail"][i]), 6) for i, nm in enumerate(names)},
        "reachable_envelope": {"bbox_m": [round(x, 6) for x in bbox], "bbox_mm": [round(1000 * x, 3) for x in bbox]},
        "collisions_through_motion": [
            {**{k: v for k, v in h.items() if not k.startswith("_")}, "t_end_s": round(h["t_end_s"], 6),
             "max_depth_m": round(h["max_depth_m"], 7), "peak_force_n": round(h["peak_force_n"], 3)}
            for h in sorted(r["hits"], key=lambda h: h["t_s"])],
        "series": {"columns": [cols[c] for c in keep], "rows": [[row[c] for c in keep] for row in rows]},
    }
    if poses:
        out["trajectories"], out["orientations"] = dict(zip(names, r["traj"])), dict(zip(names, r["orn"]))
    fast = int(np.argmax(r["speed"]))
    return plausibility.disown(out, [
        *why, too_fast(names[fast], r["speed"][fast]),
        *(overstretched(f"springs[{k}]", r["spring_len"][k], s["free_length_m"], s.get("tension_only")) for k, s in enumerate(spec.get("springs") or []))])
