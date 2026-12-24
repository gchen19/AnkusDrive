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
* **Every run checks itself**: closure gap, energy balance, and (``check_dt``) a second
  solve at half the step. ``gates`` says which passed.
"""
from __future__ import annotations

import math

import numpy as np

_HARD = "0.9999 0.9999 0.001 0.5 2"      # solimp: as close to rigid as the solver allows
_STIFFEN = 1e-3                          # and equality rows closer still, once they are built
_MAX_STEPS = 400_000
_JT = {"revolute": "hinge", "prismatic": "slide", "ball": "ball", "free": "free",
       "fixed": None}


# --- drive laws -----------------------------------------------------------------------

def _natural_spline(ts, ys):
    """Second derivatives of the natural cubic spline through (ts, ys)."""
    n = len(ts)
    m2 = np.zeros(n)
    if n < 3:
        return m2
    h = np.diff(ts)
    a = np.zeros((n - 2, n - 2))
    rhs = 6.0 * np.diff(np.diff(ys) / h)
    for i in range(n - 2):
        a[i, i] = 2.0 * (h[i] + h[i + 1])
        if i:
            a[i, i - 1] = a[i - 1, i] = h[i]
    m2[1:-1] = np.linalg.solve(a, rhs)
    return m2


def make_law(law) -> "callable":
    """``law`` -> f(t) = (value, d/dt, d2/dt2). A number is constant; ``{"table":
    [[t, y], ...], "smooth": bool}`` interpolates (a natural cubic spline when smooth,
    else straight lines) and holds its end values; ``{"amplitude", "freq_hz",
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
    m2 = _natural_spline(ts, ys) if law.get("smooth") else np.zeros(len(ts))

    def f(t):
        if t <= ts[0]:
            return float(ys[0]), 0.0, 0.0
        if t >= ts[-1]:
            return float(ys[-1]), 0.0, 0.0
        i = int(np.searchsorted(ts, t, side="right")) - 1
        h = ts[i + 1] - ts[i]
        a, b = (ts[i + 1] - t) / h, (t - ts[i]) / h
        y = a * ys[i] + b * ys[i + 1] + ((a**3 - a) * m2[i] + (b**3 - b) * m2[i + 1]) * h * h / 6
        dy = (ys[i + 1] - ys[i]) / h + ((1 - 3 * a * a) * m2[i] + (3 * b * b - 1) * m2[i + 1]) * h / 6
        return float(y), float(dy), float(a * m2[i] + b * m2[i + 1])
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
                  f'solreffriction="{2.5 * dt:.9g} 1" solreflimit="{4 * dt:.9g} 1"']
            if jt != "ball":
                at.append(f'axis="{_v(lk.get("joint_axis", [0, 0, 1]))}" '
                          f'stiffness="{float(lk.get("stiffness", 0)):.9g}" '
                          f'springref="{float(lk.get("spring_rest", 0)):.9g}"')
                if lk.get("limits") is not None:
                    lo, hi = lk["limits"]
                    if not lo < hi:
                        raise ValueError(f"link {i}: limits must be [low, high] with low < high")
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
        self.mj, self.spec, self.dt = mujoco, spec, dt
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
        A, rhs = self._velocity_constraints(0.0)
        if len(A):
            M = np.zeros((m.nv, m.nv))
            mj.mj_fullM(m, d, M) if _fullm_takes_data(mj) else mj.mj_fullM(m, M, d.qM)
            Mi = np.linalg.pinv(M, hermitian=True)
            v = v + Mi @ A.T @ np.linalg.pinv(A @ Mi @ A.T, rcond=1e-9, hermitian=True) @ (rhs - A @ v)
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
                f = dr["f"](t)
                rhs.append(f[0] if dr["mode"] == "velocity" else f[1])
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
            k = s["stiffness_n_m"] if not (s.get("tension_only") and x < 0) else 0.0
            f = k * x + s.get("damping_n_s_m", 0.0) * rate
            push(s["a"], xa, f * u)
            push(s["b"], xb, -f * u)
            self.spring_state.append((L, f))
            self.spring_pe += 0.5 * k * x * x
            self.spring_loss += s.get("damping_n_s_m", 0.0) * rate * rate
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
                if d.efc_type[r] == mj.mjtConstraint.mjCNSTR_EQUALITY:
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
                y, dy, ddy = dr["f"](t)
                if dr["mode"] == "torque":
                    continue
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


def auto_dt(spec, duration_s) -> float:
    """A step fine enough for the fastest thing prescribed: 0.35 degree of the fastest
    turning drive, 1/250 of the stiffest spring's period, at most 1 ms."""
    dt = 1e-3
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
    for s in spec.get("springs") or []:
        m = min([links[i]["mass_kg"] for i in (s["link_a"], s["link_b"]) if i >= 0] or [1.0])
        if s["stiffness_n_m"] > 0:
            dt = min(dt, 2 * math.pi * math.sqrt(m / s["stiffness_n_m"]) / 250)
    if spec.get("self_collision") or spec.get("obstacles"):
        dt = min(dt, 5e-4)
    return max(dt, duration_s / _MAX_STEPS, 1e-7)


def _integrate(spec, duration_s, dt, gravity, samples):
    sim = _Sim(spec, dt, gravity)
    mj, m, d = sim.mj, sim.m, sim.d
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
    gear_miss = 0.0
    owner = {f"G{i}": nm for i, nm in enumerate(names)}
    owner.update({f"O{j}": ob.get("name") or "obstacle" for j, ob in enumerate(spec.get("obstacles") or [])})
    geom_owner = {g: owner[m.geom(g).name.split("_")[0]] for g in range(m.ngeom)}
    wrench = np.zeros(6)
    for step in range(n + 1):
        t = step * dt
        d.qfrc_applied[:] = 0.0
        for dr in sim.drives:
            if dr["eq"] is not None:
                d.eq_active[dr["eq"]] = 1
            else:
                d.qfrc_applied[dr["v"]] = dr["f"](t)[0]
        sim._solve(t)
        if not np.all(np.isfinite(d.qacc)):
            raise RuntimeError(f"the motion diverged at t={t:.5g} s; use a smaller dt_s")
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
        for s, (_L, f) in enumerate(sim.spring_state):
            spring_pk[s] = max(spring_pk[s], abs(f))
        for g in spec.get("gears") or []:
            wb, wa = d.qvel[sim.va[g["link_b"]]], d.qvel[sim.va[g["link_a"]]]
            gear_miss = max(gear_miss, abs(wb + wa / float(g["ratio"])))
        # --- motion
        com = d.xipos[sim.body]
        lo, hi = np.minimum(lo, com), np.maximum(hi, com)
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
        if step < n:
            mj.mj_Euler(m, d)
    miss = (E - e0) - (work - loss)
    scale = max(escale[1] - escale[0], escale[2], eflow, 1e-12)
    return {"sim": sim, "names": names, "n": n, "dt": dt, "peak": peak, "at": at,
            "rms": {k: math.sqrt(v / (n + 1)) for k, v in sq.items()}, "react": react, "moment": moment,
            "creact": creact, "lo": lo, "hi": hi, "qlo": qlo, "qhi": qhi, "vpk": vpk,
            "tail": tail / max(ntail, 1), "gap": gap, "start_pose": start_pose,
            "hits": [h for v in hits.values() for h in v], "limits": limit_hit, "series": series,
            "traj": traj, "orn": orn, "energy_pct": 100 * abs(miss) / scale, "work": work, "loss": loss,
            "contact": contact_seen or bool(limit_hit), "spring_pk": spring_pk, "gear_miss": gear_miss,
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
        if not (lk.get("half_extents_m") or lk.get("inertia_kg_m2")):
            raise ValueError(f"link {i}: give box_mm, a CAD handle, or an inertia")
        if not -1 <= int(lk.get("parent", -1)) < n or int(lk.get("parent", -1)) == i:
            raise ValueError(f"link {i}: parent {lk.get('parent')} is not another link's index (or -1)")
        if lk.get("joint_type") == "free" and int(lk.get("parent", -1)) != -1:
            raise ValueError(f"link {i}: a free part has no parent; use parent -1")
        j, seen = i, set()
        while j >= 0:
            if j in seen:
                raise ValueError(f"link {i}: its parents form a cycle; close loops with loop_closures")
            seen.add(j)
            j = int(links[j].get("parent", -1))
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
    if len(driven) != len(set(driven)):
        raise ValueError("two drivers on one link")


def run(spec: dict, duration_s: float = 1.0, dt_s: float | None = None,
        gravity=(0.0, 0.0, -9.81), samples: int = 60, check_dt: bool = True, poses: bool = False) -> dict:
    """Simulate a mechanism. ``spec`` is SI (m, kg, rad, N):

    * ``links``: [{name, mass_kg, half_extents_m and/or inertia_kg_m2 [xx,yy,zz,xy,xz,yz]
      about the COM, hulls_m (lists of points, link frame; the convex hull of each makes contact), parent
      (-1 = base), joint_type revolute|prismatic|ball|free|fixed, joint_axis, joint_pos_m
      (parent frame), com_m, initial, initial_rate, limits [lo, hi], damping, dry_friction,
      stiffness, spring_rest}]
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
    dt = float(dt_s) if dt_s else auto_dt(spec, duration_s)
    dt = duration_s / max(1, math.ceil(duration_s / dt - 1e-9))      # end exactly on duration_s
    r = _integrate(spec, duration_s, dt, gravity, samples)
    names, links = r["names"], spec["links"]
    warnings = []
    dt_check = None
    if check_dt and 2 * r["n"] <= _MAX_STEPS:
        f = _integrate(spec, duration_s, dt / 2, gravity, 1)
        size = max(float((f["hi"] - f["lo"]).max()), 1e-6)
        dt_check = {"dt_s": dt / 2,
                    "drive_peak_change_pct": round(max([100 * abs(f["peak"][k] - r["peak"][k]) / max(f["peak"][k], 1e-12)
                                                        for k in f["peak"]] or [0.0]), 3),
                    "end_position_change_pct": round(100 * float(np.abs(f["final_com"] - r["final_com"]).max()) / size, 3)}
        dt_check["pass"] = dt_check["drive_peak_change_pct"] <= 2 and dt_check["end_position_change_pct"] <= 2
        if not dt_check["pass"]:
            warnings.append("Halving the time step changes the answer by more than 2 %"
                            + (" (normal after an impact: read contact results as indicative)" if r["contact"]
                               else ": use a smaller dt_s"))
    sim = r["sim"]
    nd = sum(dr["mode"] != "torque" for dr in sim.drives)
    if sim.locked:
        warnings.append("The drives and gears cannot all be met: the mechanism is locked or over-constrained")
    if r["gear_miss"] > 1e-3 * max(float(r["vpk"].max()), 1e-9):
        warnings.append("A gear ratio was not held: conflicting gears or drives fight each other")
    if sim.mobility > nd and spec.get("drivers"):
        warnings.append(f"{sim.mobility} degrees of freedom and {nd} prescribed: the rest move under "
                        "gravity and inertia alone")
    if r["contact"]:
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
        warnings.append(f"Energy balance is off by {r['energy_pct']:.2g} %: use a smaller dt_s")
    gates = {"loops_closed": bool(r["gap"] <= 1e-3 * loop), "energy_balance": energy_ok,
             "time_step": None if dt_check is None else dt_check["pass"], "not_locked": not sim.locked}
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
    return out
