"""Mechanisms with links that bend, on Exudyn: deflection, vibration and stress in motion,
natural frequencies in a pose, and how far the mechanism strays from its rigid self.

Takes the same SI description as :mod:`mbd_mujoco` (its ``validate`` and drive laws are used
here), where a link may carry ``flex``, the beam made by :func:`beam`. FreeCAD-free, with
numpy, scipy and the ``exudyn`` wheel, which is imported lazily.

What makes the numbers usable:

* **Beams are geometrically exact** (large rotation, shear, torsion, stretch), so a fast
  spinning link stiffens as it should. A link linearised in its own frame softens instead, and
  runs away (Kane, 1987).
* **Two-node elements get their bending right.** The shear stiffness carries the residual bending
  flexibility (MacNeal 1978), which makes the ends exact under end loads whatever the element
  count; the plain element is too stiff by 1/(4 n^2).
* **A mechanism that starts in motion has been running.** Its links start bent by gravity and
  by the inertia of the rigid motion, not straight, so the start does not ring them twice as hard as
  the running load. One that starts at rest hangs under gravity.
* **Every run is repeated** rigid (the reference for how far it strays), with half the elements, and
  with twice the step. ``gates`` says what held.
* **A question no real bar answers is disowned**: past its yield, a modulus in GPa, lengths in metres. The numbers
  come back, ``gated`` false.
"""
from __future__ import annotations

import itertools
import math

import numpy as np

from . import plausibility
from .mbd_mujoco import _box_inertia, _drive_stops, _pinv, doubts, explain, make_law, overstretched, too_fast, validate

_MAX_STEPS = 100_000
_TOL = 2.0                              # % that the peaks may move between the two finest runs
_SMALL_STRAIN = 0.01
_METAL_YIELD = 0.005                    # strain at which a metal's yield is read (ISO 6892-1, Rt0.5); few stand more
_METAL_PA = 40e9                        # the least stiff structural metal, magnesium, is 45 GPa
_RHO = 0.8                              # spectral radius at infinity of the generalised-alpha step
_NVT = [0, 5, 4]                         # Exudyn's xx, xy, xz among xx, yy, zz, yz, xz, xy


# --- the beam -------------------------------------------------------------------------

def beam(box_m, mass_kg, youngs_pa, poisson=0.3, shape="rect", wall_m=None, area_m2=None, i_m4=None,
         j_m4=None, yield_pa=None):
    """A uniform beam that fills the box ``box_m`` along its longest side. ``shape`` is 'rect'
    or 'round' (the two short sides equal), hollow with ``wall_m``. Any other profile: ``area_m2``, ``i_m4`` (second
    moment about each short box axis, in axis order) and ``j_m4`` (torsion constant); its outer fibre is the box's.

    Returns {axis, length, A, Iy, Iz, J, ky, kz, cy, cz, t_max, round, E, G, rho_a, yield}, SI; y and z
    are the two short box axes in cyclic order after ``axis``. ``t_max`` is shear stress per torque."""
    box = [float(v) for v in box_m]
    axis = max(range(3), key=lambda k: box[k])
    b, c = box[(axis + 1) % 3], box[(axis + 2) % 3]              # sides along local y and z
    length = box[axis]
    if not min(box) > 0:
        raise ValueError("the sides of box_mm must be > 0")
    if not (youngs_pa and youngs_pa > 0) or not -1 < poisson < 0.5:
        raise ValueError("a flexible link needs a Young's modulus > 0 and a Poisson's ratio below 0.5")
    if yield_pa is not None and not yield_pa > 0:
        raise ValueError("the yield strength must be > 0")
    if length < 3 * max(b, c):
        raise ValueError(f"a flexible link must be a beam: its long side ({1000 * length:g} mm) is under 3 times the "
                         f"next ({1000 * max(b, c):g} mm). Leave it rigid, or study the part with fem_solve")
    own = [v for v in (area_m2, i_m4, j_m4) if v is not None]
    if own and len(own) < 3:
        raise ValueError("a profile of your own needs area_mm2, i_mm4 (two values) and j_mm4 together")
    if own and (shape != "rect" or wall_m is not None):
        raise ValueError("give either a shape and wall_mm, or area_mm2, i_mm4 and j_mm4")
    if shape not in ("rect", "round"):
        raise ValueError(f"unknown section {shape!r}: 'rect' or 'round', hollow with wall_mm, or area_mm2, i_mm4 and j_mm4")
    if shape == "round" and abs(b - c) > 1e-6 * b:
        raise ValueError("a round link needs its two short box sides equal, the diameter")
    if wall_m is not None and not 0 < wall_m < min(b, c) / 2:
        raise ValueError("wall_mm must be more than 0 and less than half the smaller side")
    if own:
        a, (first, second), j = float(area_m2), [float(v) for v in i_m4], float(j_m4)
        # given in axis order; the local pair is cyclic, which swaps them for a link along y
        iy, iz = (second, first) if axis == 1 else (first, second)
        if min(a, iy, iz, j) <= 0:
            raise ValueError("area_mm2, i_mm4 and j_mm4 must be > 0")
        # a profile inside the box is no stiffer than the solid box, nor less stiff than its area pressed flat
        for what, v, top, f in (("area_mm2", a, b * c, 1e6), ("i_mm4 about " + "xyz"[(axis + 1) % 3], iy, b * c ** 3 / 12, 1e12),
                                ("i_mm4 about " + "xyz"[(axis + 2) % 3], iz, c * b ** 3 / 12, 1e12),
                                ("j_mm4", j, _rect_torsion(max(b, c), min(b, c))[0], 1e12)):
            if v > 1.01 * top:
                raise ValueError(f"{what} {v * f:.4g} is more than a solid bar filling box_mm has ({top * f:.4g}): "
                                 "box_mm must be the outer size of the profile; check the units (mm)")
        for v, wide, k in ((iy, b, 1), (iz, c, 2)):
            if v < 0.99 * a ** 3 / (12 * wide * wide):
                raise ValueError(f"i_mm4 about {'xyz'[(axis + k) % 3]} ({v * 1e12:.4g}) is too small for area_mm2 {a * 1e6:.4g} in this "
                                 "box: give the two about the short sides' directions, in x, y, z order")
        ky = kz = 0.5
        t_max = 0.5 * min(b, c) / j
    elif shape == "round":
        ri = b / 2 - wall_m if wall_m else 0.0
        a, iy = math.pi * (b * b / 4 - ri * ri), math.pi / 4 * ((b / 2) ** 4 - ri ** 4)
        iz, j, m = iy, 2 * iy, 2 * ri / b
        ky = kz = 6 * (1 + poisson) * (1 + m * m) ** 2 / ((7 + 6 * poisson) * (1 + m * m) ** 2 + (20 + 12 * poisson) * m * m)
        t_max = b / 2 / j
    else:
        w = wall_m or 0.0
        bi, ci = (b - 2 * w, c - 2 * w) if w else (0.0, 0.0)
        a = b * c - bi * ci
        iy, iz = (b * c ** 3 - bi * ci ** 3) / 12, (c * b ** 3 - ci * bi ** 3) / 12
        if w:                                                    # Bredt; the shear runs in the two walls along it
            mid, perim = (b - w) * (c - w), 2 * (b + c - 2 * w)
            j, t_max = 4 * mid * mid * w / perim, 1 / (2 * mid * w)
            ky, kz = 2 * w * b / a * 5 / 6, 2 * w * c / a * 5 / 6
        else:
            j, t_max = _rect_torsion(max(b, c), min(b, c))
            ky = kz = 5 / 6
    return {"axis": axis, "length": length, "A": a, "Iy": iy, "Iz": iz, "J": j, "ky": ky, "kz": kz, "cy": b / 2,
            "cz": c / 2, "t_max": t_max, "round": shape == "round", "E": float(youngs_pa),
            "G": float(youngs_pa) / (2 * (1 + poisson)), "rho_a": mass_kg / length, "yield": yield_pa}


def _rect_torsion(a, b):
    """Saint-Venant's series for a solid a x b bar (a >= b): torsion constant, and peak shear per torque."""
    n = np.arange(1, 40, 2)
    s = np.sum(np.tanh(n * np.pi * a / (2 * b)) / n ** 5)
    j = a * b ** 3 / 3 * (1 - 192 / np.pi ** 5 * b / a * s)
    edge = 1 - 8 / np.pi ** 2 * np.sum(1 / (n ** 2 * np.cosh(np.minimum(n * np.pi * a / (2 * b), 700))))
    return float(j), float(b * edge / j)


# --- small rotations ------------------------------------------------------------------

def _cross(a):
    return np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]], float)


def _turn(v):
    """Rotation matrix of a rotation vector."""
    a = float(np.linalg.norm(v))
    if a < 1e-14:
        return np.eye(3) + _cross(v)
    k = _cross(np.asarray(v, float) / a)
    return np.eye(3) + math.sin(a) * k + (1 - math.cos(a)) * k @ k


def _vector(r):
    """Rotation vector of a small rotation."""
    w = np.array([r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]]) / 2
    s = float(np.linalg.norm(w))
    return w if s < 1e-12 else w * math.asin(min(s, 1.0)) / s


def _quat(r):
    """w, x, y, z of a rotation matrix (the largest component first, so it never divides by zero)."""
    q = np.sqrt(np.maximum(0, 1 + np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]]) @ np.diag(r))) / 2
    k = int(np.argmax(q))
    d = [r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1]]
    s = [r[1, 0] + r[0, 1], r[0, 2] + r[2, 0], r[2, 1] + r[1, 2]]
    rows = ([4 * q[0] ** 2, *d], [d[0], 4 * q[1] ** 2, s[0], s[1]], [d[1], s[0], 4 * q[2] ** 2, s[2]],
            [d[2], s[1], s[2], 4 * q[3] ** 2])
    out = np.array(rows[k]) / (4 * q[k])
    return out / np.linalg.norm(out)


def _frame(z):
    """A right-handed frame whose third column is along ``z``."""
    z = np.asarray(z, float) / np.linalg.norm(z)
    x = np.cross([0, 1, 0] if abs(z[1]) < 0.9 else [1, 0, 0], z)
    x /= np.linalg.norm(x)
    return np.column_stack([x, np.cross(z, x), z])


# --- rigid kinematics: closing the loops, first speeds, which constraints repeat ---------

class _Tree:
    """The links as rigid bodies in joint coordinates: enough to close the loops, make the speeds
    fit the drives, and find closures that repeat what the joints already hold."""

    def __init__(self, spec):
        self.spec, self.links = spec, spec["links"]
        self.ground = np.array((spec.get("base") or {}).get("pos_m", [0, 0, 0]), float)
        self.kind = [lk.get("joint_type", "revolute") for lk in self.links]
        self.parent = [int(lk.get("parent", -1)) for lk in self.links]
        self.axis = [np.array(lk.get("joint_axis", [0, 0, 1]), float) for lk in self.links]
        self.axis = [a / np.linalg.norm(a) for a in self.axis]
        n = len(self.links)
        size = {"revolute": 1, "prismatic": 1, "ball": 3, "free": 6, "fixed": 0}
        self.at, self.nv = [], 0
        for k in self.kind:
            self.at.append(self.nv)
            self.nv += size[k]
        self.order, left = [], list(range(n))
        while left:
            for i in [i for i in left if self.parent[i] not in left]:
                self.order.append(i)
                left.remove(i)
        self.q = [float(lk.get("initial", 0.0)) for lk in self.links]
        self.turned, self.moved = [np.eye(3)] * n, [np.zeros(3)] * n
        self.R, self.p, self.hung = [None] * n, [None] * n, [None] * n
        self.chain = [[] for _ in range(n)]
        for i in self.order:
            self.chain[i] = ([] if self.parent[i] < 0 else self.chain[self.parent[i]]) + [i]
        self.closures = spec.get("loop_closures") or []
        self.place()

    def place(self):
        for i in self.order:
            a, up = self.parent[i], self.links[i]
            ra, pa = (np.eye(3), self.ground) if a < 0 else (self.R[a], self.p[a])
            x, y, z, w = up.get("link_orn_quat", [0, 0, 0, 1])
            base = ra @ (np.eye(3) + 2 * w * _cross([x, y, z]) + 2 * _cross([x, y, z]) @ _cross([x, y, z]))
            at = pa + ra @ np.array(up.get("joint_pos_m", [0, 0, 0]), float)
            self.hung[i] = (base, at)                                     # the joint's fixed half
            if self.kind[i] == "revolute":
                base = base @ _turn(self.axis[i] * self.q[i])
            elif self.kind[i] == "prismatic":
                at = at + base @ self.axis[i] * self.q[i]
            else:
                base, at = base @ self.turned[i], at + self.moved[i]
            self.R[i], self.p[i] = base, at

    def step(self, dq):
        for i, k in enumerate(self.kind):
            d = dq[self.at[i]:]
            if k in ("revolute", "prismatic"):
                self.q[i] += float(d[0])
            elif k == "ball":
                self.turned[i] = self.turned[i] @ _turn(d[:3])
            elif k == "free":
                self.moved[i] = self.moved[i] + d[:3]
                self.turned[i] = self.turned[i] @ _turn(d[3:6])
        self.place()

    def point(self, i, x):
        return self.ground + np.asarray(x, float) if i < 0 else self.p[i] + self.R[i] @ np.asarray(x, float)

    def direction(self, i, a):
        return np.asarray(a, float) if i < 0 else self.R[i] @ np.asarray(a, float)

    def jac(self, i, x):
        """How world point ``x`` of link ``i`` moves, and how the link turns, per joint coordinate."""
        jv, jw = np.zeros((3, self.nv)), np.zeros((3, self.nv))
        for k in (self.chain[i] if i >= 0 else []):
            c = self.at[k]
            if self.kind[k] == "revolute":
                a = self.R[k] @ self.axis[k]
                jw[:, c], jv[:, c] = a, np.cross(a, x - self.p[k])
            elif self.kind[k] == "prismatic":
                jv[:, c] = self.R[k] @ self.axis[k]
            elif self.kind[k] in ("ball", "free"):
                if self.kind[k] == "free":
                    jv[:, c:c + 3] = np.eye(3)
                    c += 3
                jw[:, c:c + 3], jv[:, c:c + 3] = self.R[k], -_cross(x - self.p[k]) @ self.R[k]
        return jv, jw

    def ends(self, lc):
        """[(link, world point), ...] of a closure, twice over when it also holds an axis."""
        a, b = int(lc["link_a"]), int(lc["link_b"])
        out = [((a, self.point(a, lc["at_a_m"])), (b, self.point(b, lc["at_b_m"])))]
        if lc.get("axis"):
            off = np.array(lc["axis"], float) / np.linalg.norm(lc["axis"]) * float(lc.get("axis_span_m", 0.01))
            out.append(((a, self.point(a, np.add(lc["at_a_m"], off))), (b, self.point(b, np.add(lc["at_b_m"], off)))))
        return out

    def closure(self):
        c, j = [], []
        for lc in self.closures:
            for (a, xa), (b, xb) in self.ends(lc):
                c.append(xa - xb)
                j.append(self.jac(a, xa)[0] - self.jac(b, xb)[0])
        return (np.concatenate(c), np.vstack(j)) if c else (np.zeros(0), np.zeros((0, self.nv)))

    def close(self, held):
        """Bring the closure points together with the coordinates ``held`` fixed: damped Gauss-Newton
        from the present pose, as mbd_mujoco does it. Returns the gap left."""
        free = np.array([v for v in range(self.nv) if v not in held], int)
        c, J = self.closure()
        lam = 1e-6
        for _ in range(300):
            if not len(c) or not len(free) or np.linalg.norm(c) < 1e-13 * self.size():
                break
            jf, dq = J[:, free], np.zeros(self.nv)
            g = jf @ jf.T
            dq[free] = -jf.T @ np.linalg.solve(g + (lam * np.trace(g) / len(c) + 1e-300) * np.eye(len(c)), c)
            dq *= min(1.0, 0.3 / max(np.abs(dq).max(), 1e-30))
            old = (list(self.q), list(self.turned), list(self.moved))
            self.step(dq)
            c2, j2 = self.closure()
            if np.linalg.norm(c2) < np.linalg.norm(c):
                c, J, lam = c2, j2, max(lam / 10, 1e-14)
            else:
                self.q, self.turned, self.moved = old
                self.place()
                lam *= 10
                if lam > 1e8:
                    break
        return float(np.linalg.norm(c)) if len(c) else 0.0

    def size(self):
        return max([float(np.linalg.norm(lc[k])) for lc in self.closures for k in ("at_a_m", "at_b_m")] + [1e-3])

    def rows(self, drives=()):
        """Velocity constraints: closures, gears, then one row per prescribed drive."""
        out = [self.closure()[1]]
        for g in self.spec.get("gears") or []:
            r = np.zeros(self.nv)
            r[self.at[g["link_b"]]] = 1.0
            r[self.at[g["link_a"]]] += 1.0 / float(g["ratio"])
            out.append(r[None])
        for i in drives:
            r = np.zeros(self.nv)
            r[self.at[i]] = 1.0
            out.append(r[None])
        return np.vstack(out)

    def mass(self):
        m = np.zeros((self.nv, self.nv))
        for i, lk in enumerate(self.links):
            jv, jw = self.jac(i, self.point(i, lk.get("com_m", [0, 0, 0])))
            m += lk["mass_kg"] * jv.T @ jv + jw.T @ self.R[i] @ inertia(lk) @ self.R[i].T @ jw
        return m

    def loose(self, flexible):
        """For each closure, a frame and which of its axes to hold. A flat four-bar's last pin need not hold
        it in the plane, which its hinges already do; holding it twice has no single answer. A link in
        ``flexible`` gives between its pins, so it repeats nothing."""
        n = self.nv
        spare = {}                                   # columns for the give between two pins of a flexible link
        for lc in self.closures:
            for i in (int(lc["link_a"]), int(lc["link_b"])):
                for k in self.chain[i] if i >= 0 else []:
                    if self.parent[k] in flexible:
                        spare.setdefault(("joint", k), n + 6 * len(spare))
                if i in flexible:
                    spare.setdefault(("pin", id(lc), i), n + 6 * len(spare))
        total = n + 6 * len(spare)

        def wide(lc, i, x):
            jv, jw = (np.hstack([j, np.zeros((3, total - n))]) for j in self.jac(i, x))
            for key, c in spare.items():
                if key[0] == "joint" and i >= 0 and key[1] in self.chain[i] or key[0] == "pin" and key[1:] == (id(lc), i):
                    jv[:, c:c + 3], jv[:, c + 3:c + 6], jw[:, c + 3:c + 6] = np.eye(3), -_cross(x), np.eye(3)
            return jv, jw
        have, out = np.zeros((0, total)), []
        for g in self.spec.get("gears") or []:
            r = np.zeros((1, total))
            r[0, self.at[g["link_b"]]] = 1.0
            r[0, self.at[g["link_a"]]] += 1.0 / float(g["ratio"])
            have = np.vstack([have, r])

        def new(j, basis):
            """Directions of ``basis`` in which these rows add something, first; and how many."""
            nonlocal have
            left = basis.T @ j
            if len(have):
                left = left - left @ np.linalg.pinv(have, rcond=1e-9) @ have
            u, s, _ = np.linalg.svd(left)
            r = int((s > 1e-7 * max(np.abs(j).max(), 1e-30)).sum())
            u = basis @ u
            have = np.vstack([have, u[:, :r].T @ j])
            return u, r
        for lc in self.closures:
            (a, xa), (b, xb) = self.ends(lc)[0]
            (va, wa), (vb, wb) = wide(lc, a, xa), wide(lc, b, xb)
            f, r = new(va - vb, np.eye(3))
            f = f * [1, 1, np.sign(np.linalg.det(f))]
            hold = {"frame": f, "axes": [int(k < r) for k in range(3)], "turn": None}
            if lc.get("axis"):
                z = self.direction(a, lc["axis"])
                side = _frame(z)
                u, r = new(wa - wb, side[:, :2])
                hold["turn"] = (np.column_stack([u[:, 0], np.cross(z / np.linalg.norm(z), u[:, 0]), z / np.linalg.norm(z)]),
                                [int(k < r) for k in range(2)] + [0])
            out.append(hold)
        return out


def inertia(lk):
    """The link's 3x3 inertia about its centre, in its own axes."""
    fx = lk.get("flex")
    if fx:                                       # of its own section, hollow or not, not of the box around it
        m, l2, k = lk["mass_kg"], fx["length"] ** 2 / 12, fx["axis"]
        own = [(fx["Iy"] + fx["Iz"]) / fx["A"], l2 + fx["Iy"] / fx["A"], l2 + fx["Iz"] / fx["A"]]
        return m * np.diag([own[(q - k) % 3] for q in range(3)])
    xx, yy, zz, xy, xz, yz = lk.get("inertia_kg_m2") or [*_box_inertia(lk["mass_kg"], lk["half_extents_m"]), 0, 0, 0]
    return np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]], float)


# --- drives ---------------------------------------------------------------------------

def path(dr, start):
    """f(t) = (value, rate, acceleration) of a prescribed joint: a speed law is integrated from ``start``."""
    f = make_law(dr["law"])
    if dr["mode"] == "position":
        return f
    law = dr["law"]
    if isinstance(law, (int, float)):
        return lambda t: (start + float(law) * t, float(law), 0.0)
    if "freq_hz" in law:
        a, w = float(law.get("amplitude", 0.0)), 2 * math.pi * float(law["freq_hz"])
        ph, off = math.radians(float(law.get("phase_deg", 0.0))), float(law.get("offset", 0.0))
        return lambda t: (start + off * t - a / w * (math.cos(w * t + ph) - math.cos(ph)), *f(t)[:2])
    knots = [float(p[0]) for p in law["table"]]

    def piece(a, b):                                  # two-point Gauss: exact for the cubic between two rows
        m, h = (a + b) / 2, (b - a) / 2
        return h * (f(m - h / math.sqrt(3))[0] + f(m + h / math.sqrt(3))[0])
    done = [start + (f(knots[0])[0] * knots[0])]      # held before the first row
    for a, b in zip(knots, knots[1:]):
        done.append(done[-1] + piece(a, b))

    def g(t):
        k = int(np.searchsorted(knots, t, side="right")) - 1
        if k < 0:
            v = start + f(knots[0])[0] * t
        elif k >= len(knots) - 1:
            v = done[-1] + f(knots[-1])[0] * (t - knots[-1])
        else:
            v = done[k] + piece(knots[k], t)
        return (v, *f(t)[:2])
    # rows before t = 0 are in the past: the joint is at ``start`` when the run begins
    shift = g(0.0)[0] - start
    return lambda t: (g(t)[0] - shift, *g(t)[1:])


def quiet_after(spec, duration):
    """When the last drive table or timed load has finished, or None when something never stops."""
    last = 0.0
    for dr in spec.get("drivers") or []:
        law = dr["law"]
        if isinstance(law, dict) and "table" in law:
            f, end = make_law(law), float(law["table"][-1][0])
            if dr["mode"] == "velocity" and abs(f(end)[0]) > 0:
                return None
            rows = [float(p[0]) for p in law["table"]]
            while len(rows) > 1 and f(rows[-2])[0] == f(rows[-1])[0]:      # rests at the end of the table
                rows.pop()
            last = max(last, rows[-1])
        elif isinstance(law, dict) or dr["mode"] == "velocity" and law != 0:
            return None
    for ld in spec.get("loads") or []:
        last = max([last] + [t for t in (ld.get("t_start_s", 0.0), ld.get("t_end_s", 0.0)) if t < duration])
    return last if last < duration else None


# --- the Exudyn model -----------------------------------------------------------------

def _exudyn():
    import exudyn
    exudyn.SetWriteToConsole(False)
    return exudyn


class _Stopped(RuntimeError):
    """The solver could not go past time ``at``."""

    def __init__(self, at, why):
        self.at = at
        super().__init__(f"the motion did not converge past t = {at:.4g} s: " + why.strip().splitlines()[0][:200])


class _Model:
    """The assembled mechanism in Exudyn. ``bend`` False makes every link rigid: the same
    joints, drives and loads, for the motion the flexible one is compared with."""

    def __init__(self, spec, tree, speeds, gravity, elements, bend=True, loss=None, hold=(), whole=None, pull=None):
        import exudyn.itemInterface as eii
        self.exu, self.eii = _exudyn(), eii
        # loss: seconds, the damping of each link's six stiffnesses (stretch, two shears, twist, two bends) over the stiffness
        self.spec, self.tree, self.links, self.loss = spec, tree, spec["links"], loss or {}
        self.pull = pull or {}
        self.gravity, self.bend = np.array(gravity, float), bend
        self.sc = self.exu.SystemContainer()
        self.mbs = self.sc.AddSystem()
        self.resting, self.whole = False, whole           # the length of the run
        self.still = 0.0                                  # drives and loads stand at this time; None: they run
        self.speeds = speeds
        self.flexible = {i for i, lk in enumerate(self.links) if lk.get("flex")}
        self.sensors, self.sustain, self.nodes = {}, [], []
        self.ground = self.mbs.AddObject(eii.ObjectGround())
        self.zero = self.mbs.AddMarker(eii.MarkerNodeCoordinate(
            nodeNumber=self.mbs.AddNode(eii.NodePointGround()), coordinate=0))
        self.touch = [self._touch(i) for i in range(len(self.links))]
        self.stations = {i: self._stations(i) for i in self.flexible}
        self.body, self.mesh = {}, {}
        for i in range(len(self.links)):
            if i in self.flexible and bend:
                self._beam(i, elements)
            else:
                self._rigid(i)
        self.travel = np.zeros(len(self.links))
        self.joint = [self._joint(i) for i in range(len(self.links))]
        self._forces()
        self._pins()
        self.held = [self._hold(k) for k in hold]
        self._watch()
        self.mbs.Assemble()
        self.at = {i: [self.mbs.GetNodeODE2Index(n) for n, k in self.nodes if k == i] for i in range(len(self.links))}
        self.twisting = any(ld.get("follower") or ld.get("torque_nm") for ld in spec.get("loads") or [])

    # -- where things sit on a flexible link
    def basis(self, i):
        k = self.links[i]["flex"]["axis"]
        return np.eye(3)[:, [k, (k + 1) % 3, (k + 2) % 3]]

    def along(self, i, x_local):
        """(distance along the beam from its first end, offsets y and z) of a point of link i."""
        fx, com = self.links[i]["flex"], np.array(self.links[i].get("com_m", [0, 0, 0]), float)
        s = self.basis(i).T @ (np.asarray(x_local, float) - com)
        return s[0] + fx["length"] / 2, s[1:]

    def used(self, i):
        """Points of link i, in its frame, where something is attached: its own joint first."""
        t = self.tree
        pts = [("its joint", t.R[i].T @ (self.touch[i][1] - t.p[i]))] if t.kind[i] != "free" else []
        for k in range(len(self.links)):
            if t.parent[k] == i:
                pts.append((f"the joint of {self.links[k].get('name') or f'link {k}'}", t.R[i].T @ (self.touch[k][0] - t.p[i])))
        for key in ("loop_closures", "springs"):
            for k, it in enumerate(self.spec.get(key) or []):
                pts += [(f"{key}[{k}]", np.array(it[f"at_{s}_m"], float)) for s in "ab" if int(it[f"link_{s}"]) == i]
        for k, ld in enumerate(self.spec.get("loads") or []):
            if int(ld["link"]) == i:
                pts.append((f"loads[{k}]", np.array(ld.get("at_m", self.links[i].get("com_m", [0, 0, 0])), float)))
        return pts

    def _touch(self, i):
        """World points where the joint of link i holds its parent and the link: one point, save on a slide that has moved.
        There a flexible rail is loaded where the slider now is, and a flexible rod where its guide now is."""
        t = self.tree
        hung, at = (t.p[i], t.p[i]) if t.kind[i] == "free" else (t.hung[i][1], t.p[i])
        rail, own = slides_along(self.spec, i)
        return at if rail else hung, hung if own and own != "end" else at

    def _stations(self, i):
        fx = self.links[i]["flex"]
        cuts = [0.0, fx["length"]]
        for what, x in self.used(i):
            s, off = self.along(i, x)
            half = np.array([fx["cy"], fx["cz"]])
            if (np.abs(off) - half).max() > 2 * half.max():
                raise ValueError(f"link {i} ({self.links[i].get('name') or 'unnamed'}) is flexible, and {what} is {1000 * np.linalg.norm(off):.3g} mm "
                                 "to the side of its middle line. The bar runs along the longest side of box_mm, through com_mm: check "
                                 "both; or give the arm that reaches there as a rigid link of its own, joint_type 'fixed'")
            if not -1e-3 * fx["length"] <= s <= (1 + 1e-3) * fx["length"]:
                over = 1000 * max(-s, s - fx["length"])
                raise ValueError(f"link {i} ({self.links[i].get('name') or 'unnamed'}) is flexible, and {what} is {over:.3g} mm "
                                 "beyond its end: box_mm and com_mm must cover every point where something is attached")
            if min(abs(s - c) for c in cuts) > 1e-3 * fx["length"]:
                cuts.append(float(s))
        return sorted(cuts)

    # -- bodies
    def _node(self, r, x, i):
        v, w = self.speeds[i]
        c = self.tree.point(i, self.links[i].get("com_m", [0, 0, 0]))
        q = _quat(r)
        n = self.mbs.AddNode(self.eii.NodeRigidBodyEP(
            referenceCoordinates=[*x, *q], initialVelocities=[*(v + np.cross(w, x - c)), *_quat_rate(q, w)]))
        self.nodes.append((n, i))
        return n

    def _rigid(self, i):
        lk, eii = self.links[i], self.eii
        x = self.tree.point(i, lk.get("com_m", [0, 0, 0]))
        j = inertia(lk)
        n = self._node(self.tree.R[i], x, i)
        o = self.mbs.AddObject(eii.ObjectRigidBody(mass=lk["mass_kg"], nodeNumber=n, inertia=[
            j[0, 0], j[1, 1], j[2, 2], j[1, 2], j[0, 2], j[0, 1]]))
        self.body[i] = o
        self.mbs.AddLoad(eii.LoadMassProportional(markerNumber=self.mbs.AddMarker(eii.MarkerBodyMass(bodyNumber=o)),
                                                  loadVector=self.gravity))
        self.sustain.append((n, i, lk["mass_kg"], j))

    def _beam(self, i, per_link):
        fx, eii, mbs = self.links[i]["flex"], self.eii, self.mbs
        cuts, length = self.stations[i], fx["length"]
        s = [0.0]
        for a, b in zip(cuts, cuts[1:]):
            k = max(1, int(round(per_link * (b - a) / length)))
            s += [a + (b - a) * (q + 1) / k for q in range(k)]
        r = self.tree.R[i] @ self.basis(i)
        com = self.tree.point(i, self.links[i].get("com_m", [0, 0, 0]))
        nodes = [self._node(r, com + r[:, 0] * (v - length / 2), i) for v in s]
        els, half, cube = [], np.zeros(len(s)), np.zeros(len(s))
        spin = fx["rho_a"] / fx["A"] * np.diag([fx["Iy"] + fx["Iz"], fx["Iy"], fx["Iz"]])
        stiff = []
        for k in range(len(s) - 1):
            h = s[k + 1] - s[k]
            g = [1 / (1 / (kk * fx["G"] * fx["A"]) + h * h / (12 * fx["E"] * ii))
                 for kk, ii in ((fx["ky"], fx["Iz"]), (fx["kz"], fx["Iy"]))]
            # tension works against the shear stiffness, here lowered to carry the residual bending: a strap pulled hard
            # would zigzag out of its plane. Only where stability is asked about; a finer mesh does the same
            g = [v + max(self.pull.get(i, 0.0), 0.0) for v in g]
            c = np.array([fx["E"] * fx["A"], *g, fx["G"] * fx["J"], fx["E"] * fx["Iy"], fx["E"] * fx["Iz"]])
            stiff.append(c)
            sec = self.exu.BeamSection(stiffnessMatrix=np.diag(c), dampingMatrix=np.diag(self.loss.get(i, 0.0) * c),
                                       massPerLength=fx["rho_a"], inertia=spin)
            o = mbs.AddObject(eii.ObjectBeamGeometricallyExact(nodeNumbers=[nodes[k], nodes[k + 1]], length=h, sectionData=sec))
            mbs.AddLoad(eii.LoadMassProportional(markerNumber=mbs.AddMarker(eii.MarkerBodyMass(bodyNumber=o)),
                                                 loadVector=self.gravity))
            els.append(o)
            half[k] += h / 2
            half[k + 1] += h / 2
            cube[k:k + 2] += h ** 3 / 12
        for n, h, c in zip(nodes, half, cube):
            # half of each neighbour sits on a node; less c, the turning inertia adds up to the bar's own
            j = spin * h - fx["rho_a"] * c * np.diag([0, 1, 1])
            self.sustain.append((n, i, fx["rho_a"] * h, self.basis(i) @ j @ self.basis(i).T))
        self.mesh[i] = {"s": np.array(s), "nodes": nodes, "els": els, "stiff": np.array(stiff), "h": np.diff(s),
                        "mass": fx["rho_a"] * half}

    # -- a rigid frame on a link
    def marker(self, i, x, frame=None):
        """Marker at world point ``x`` of link i (as assembled) with the world axes ``frame``."""
        ht, f = self.exu.HT, np.eye(3) if frame is None else frame
        if i < 0:
            return self.mbs.AddMarker(self.eii.MarkerBodyRigid(bodyNumber=self.ground, localHT=ht(translation=x, rotation=f)))
        r = self.tree.R[i]
        local = r.T @ (x - self.tree.p[i])
        if i not in self.mesh:
            return self.mbs.AddMarker(self.eii.MarkerBodyRigid(bodyNumber=self.body[i], localHT=ht(
                translation=local - np.array(self.links[i].get("com_m", [0, 0, 0]), float), rotation=r.T @ f)))
        m = self.mesh[i]
        s, off = self.along(i, local)
        k = int(np.argmin(np.abs(m["s"] - s)))
        e, side = (k, -0.5) if k < len(m["els"]) else (k - 1, 0.5)
        return self.mbs.AddMarker(self.eii.MarkerBodyRigid(bodyNumber=m["els"][e], localHT=ht(
            translation=[side * m["h"][e], *off], rotation=(r @ self.basis(i)).T @ f)))

    def _joint(self, i):
        """The joint of link i to its parent. Returns its constraint and its coordinate marker."""
        t, eii, mbs, kind = self.tree, self.eii, self.mbs, self.tree.kind[i]
        if kind == "free":
            return {"con": None, "coord": None}
        base, hung = t.hung[i]
        z = base @ t.axis[i]
        f = _frame(z)
        child = _turn(z * t.q[i]) @ f if kind == "revolute" else t.R[i] @ base.T @ f if kind == "ball" else f
        axes = {"revolute": [1, 1, 1, 1, 1, 0], "prismatic": [1, 1, 0, 1, 1, 1], "ball": [1, 1, 1, 0, 0, 0],
                "fixed": [1] * 6}[kind]
        xa, xb = self.touch[i]
        m0, m1 = self.marker(t.parent[i], xa, f), self.marker(i, xb, child)
        # Exudyn's coordinate of a slide is the gap between the two points: this much less than its travel
        self.travel[i] = float((t.p[i] - hung - (xb - xa)) @ z)
        con = mbs.AddObject(eii.ObjectJointGeneric(markerNumbers=[m0, m1], constrainedAxes=axes))
        coord = None
        if kind == "revolute":
            data = mbs.AddNode(eii.NodeGenericData(numberOfDataCoordinates=1, initialCoordinates=[t.q[i]]))
            coord = mbs.AddMarker(eii.MarkerRelativeRotationCoordinate(markerNumbers=[m0, m1], nodeNumber=data, axis0=[0, 0, 1]))
        elif kind == "prismatic":
            coord = mbs.AddMarker(eii.MarkerRelativeTranslationCoordinate(markerNumbers=[m0, m1], axis0=[0, 0, 1]))
        lk = self.links[i]
        if coord is not None and (lk.get("stiffness") or lk.get("damping")):
            mbs.AddObject(eii.ObjectConnectorCoordinateSpringDamper(
                markerNumbers=[self.zero, coord], stiffness=float(lk.get("stiffness", 0)), damping=float(lk.get("damping", 0)),
                offset=float(lk.get("spring_rest", 0.0)) - self.travel[i]))
        return {"con": con, "coord": coord}

    def _hold(self, c):
        """A constraint on joint coordinate ``c`` alone, for the static start."""
        t, eii = self.tree, self.eii
        i = max((i for i in range(len(self.links)) if t.at[i] <= c and t.kind[i] != "fixed"), key=lambda i: t.at[i])
        k = c - t.at[i]
        if t.kind[i] in ("revolute", "prismatic"):
            return self.mbs.AddObject(eii.ObjectConnectorCoordinate(markerNumbers=[self.zero, self.joint[i]["coord"]],
                                                                   offset=t.q[i] - self.travel[i]))
        slide = t.kind[i] == "free" and k < 3
        frame = np.eye(3) if slide else t.R[i]
        return self.mbs.AddObject(eii.ObjectJointGeneric(
            markerNumbers=[self.marker(t.parent[i], t.p[i], frame), self.marker(i, t.p[i], frame)],
            constrainedAxes=[int(q == (k if slide else 3 + k % 3)) for q in range(6)]))

    def _forces(self):
        eii, mbs, t = self.eii, self.mbs, self.tree
        self.drives, self.gears = [], []
        for dr in self.spec.get("drivers") or []:
            i = dr["link"]
            coord = self.joint[i]["coord"]
            if dr["mode"] == "torque":
                f = make_law(dr["law"])
                item = mbs.AddLoad(eii.LoadCoordinate(markerNumber=coord, load=f(0.0)[0], loadUserFunction=(
                    lambda mbs, t, load, f=f: f(self._now(t))[0])))
            else:
                f, k = path(dr, t.q[i]), len(self.drives)
                item = mbs.AddObject(eii.ObjectConnectorCoordinate(
                    markerNumbers=[self.zero, coord], offsetUserFunction=lambda mbs, t, n, o, k=k: self._aim(k, t, 0),
                    offsetUserFunction_t=lambda mbs, t, n, o, k=k: self._aim(k, t, 1)))
            self.drives.append({"link": i, "mode": dr["mode"], "law": dr["law"], "f": f, "item": item})
        for g in self.spec.get("gears") or []:
            a, b, r = int(g["link_a"]), int(g["link_b"]), float(g["ratio"])
            # factor1 * q_b - q_a = offset
            self.gears.append((a, b, r, mbs.AddObject(eii.ObjectConnectorCoordinate(
                markerNumbers=[self.joint[a]["coord"], self.joint[b]["coord"]], factor1=-r,
                offset=-r * (t.q[b] - self.travel[b]) - (t.q[a] - self.travel[a])))))
        self.springs = []
        for s in self.spec.get("springs") or []:
            ms = [self.marker(int(s[f"link_{e}"]), t.point(int(s[f"link_{e}"]), s[f"at_{e}_m"])) for e in "ab"]
            k, c = s["stiffness_n_m"], s.get("damping_n_s_m", 0.0)
            extra = {}
            if s.get("tension_only"):
                extra["springForceUserFunction"] = lambda mbs, t, n, x, v, k, c, f: k * x + c * v if x > 0 else 0.0
            self.springs.append(mbs.AddObject(eii.ObjectConnectorSpringDamper(
                markerNumbers=ms, stiffness=k, damping=c, referenceLength=s["free_length_m"], **extra)))
        self.pushes = []
        for ld in self.spec.get("loads") or []:
            i, on, off = int(ld["link"]), ld.get("t_start_s", 0.0), ld.get("t_end_s", math.inf)
            x = t.point(i, ld.get("at_m", self.links[i].get("com_m", [0, 0, 0])))
            follow = bool(ld.get("follower"))
            m = self.marker(i, x, t.R[i])
            for key, cls in (("force_n", eii.LoadForceVector), ("torque_nm", eii.LoadTorqueVector)):
                if ld.get(key) is None:
                    continue
                v = [float(c) for c in ld[key]]
                timed = {} if on <= 0 and off == math.inf else {"loadVectorUserFunction": (
                    lambda mbs, t, load, v=v, on=on, off=off: [c * float(self._lit(self._now(t), on, off)) for c in v])}
                mbs.AddLoad(cls(markerNumber=m, loadVector=v, bodyFixed=follow, **timed))
                self.pushes.append({"marker": m, "v": np.array(v), "key": key, "on": on, "off": off, "follow": follow})

    def _lit(self, t, on, off):
        """The part of the step around ``t`` for which a load is on, so that a short blow has its impulse at any step."""
        h = self.dt if self.still is None else 0.0
        if h == 0:
            return np.where((on <= t) & (t < off), 1.0, 0.0)
        return np.clip((np.minimum(off, t + h / 2) - np.maximum(on if on > 0 else -math.inf, t - h / 2)) / h, 0.0, 1.0)

    def _now(self, t):
        return t if self.still is None else self.still

    def _aim(self, k, t, order):
        """Where drive k holds its joint at time t (order 0), or how fast (order 1)."""
        dr = self.drives[k]
        less = 0.0 if order else self.travel[dr["link"]]
        if self.still is not None:
            return 0.0 if order else dr["f"](0.0)[0] - less
        if not self.stepping:                   # differenced around t = 0 for the first accelerations
            y, v, a = dr["steps"][2]
            if self.resting and abs(v) <= 1e-6 * dr["top"] and isinstance(dr["law"], dict) and "table" in dr["law"]:
                a = 0.0                             # a table that leaves rest at t = 0: nothing moved before it
            return v + a * t if order else y + v * t + a * t * t / 2 - less
        n = int(round(t / self.dt))
        return float(dr["steps"][order][min(n, len(dr["steps"][order]) - 1)]) - less

    def _pins(self):
        """Loop closures, without the directions that repeat what is already held."""
        eii, t = self.eii, self.tree
        self.closures = []
        for lc, hold in zip(t.closures, t.loose(self.flexible if self.bend else set())):
            (a, xa), (b, xb) = t.ends(lc)[0]
            cons = [self.mbs.AddObject(eii.ObjectJointGeneric(
                markerNumbers=[self.marker(a, xa, hold["frame"]), self.marker(b, xb, hold["frame"])],
                constrainedAxes=[*hold["axes"], 0, 0, 0]))]
            if hold["turn"] and any(hold["turn"][1]):
                f, axes = hold["turn"]
                f = f * [np.sign(np.linalg.det(f)), 1, 1]
                cons.append(self.mbs.AddObject(eii.ObjectJointGeneric(
                    markerNumbers=[self.marker(a, xa, f), self.marker(b, xb, f)], constrainedAxes=[0, 0, 0, *axes])))
            self.closures.append({"cons": cons, "ends": [self.marker(a, xa), self.marker(b, xb)]})

    # -- what to record at every step
    def _watch(self):
        eii, V, add = self.eii, self.exu.OutputVariableType, self._sensor
        for i, j in enumerate(self.joint):
            if j["con"] is not None:
                add(("force", i), eii.SensorObject, V.ForceLocal, objectNumber=j["con"])
                add(("moment", i), eii.SensorObject, V.TorqueLocal, objectNumber=j["con"])
            if j["coord"] is not None:
                add(("q", i), eii.SensorMarker, V.Coordinates, markerNumber=j["coord"])
                add(("qd", i), eii.SensorMarker, V.Coordinates_t, markerNumber=j["coord"])
        for k, d in enumerate(self.drives):
            if d["mode"] != "torque":
                add(("drive", k), eii.SensorObject, V.Force, objectNumber=d["item"])
        for k, g in enumerate(self.gears):
            add(("gear", k), eii.SensorObject, V.Force, objectNumber=g[3])
        for k, s in enumerate(self.springs):
            add(("spring", k), eii.SensorObject, V.Force, objectNumber=s)
            add(("stretch", k), eii.SensorObject, V.Distance, objectNumber=s)
        for k, c in enumerate(self.closures):
            for n, o in enumerate(c["cons"]):
                add(("pin", k, n), eii.SensorObject, V.ForceLocal, objectNumber=o)
            for n, m in enumerate(c["ends"]):
                add(("end", k, n), eii.SensorMarker, V.Position, markerNumber=m)
        for k, p in enumerate(self.pushes):
            add(("pushv", k), eii.SensorMarker, V.Velocity if p["key"] == "force_n" else V.AngularVelocity, markerNumber=p["marker"])
            if p["follow"]:
                add(("pushr", k), eii.SensorMarker, V.RotationMatrix, markerNumber=p["marker"])
        for n, i in self.nodes:
            add(("x", int(n)), eii.SensorNode, V.Position, nodeNumber=n)
            if i in self.flexible:
                add(("r", int(n)), eii.SensorNode, V.RotationMatrix, nodeNumber=n)
            if not self.bend:
                add(("a", int(n)), eii.SensorNode, V.Acceleration, nodeNumber=n)
                add(("al", int(n)), eii.SensorNode, V.AngularAcceleration, nodeNumber=n)
        for i, o in self.body.items():
            add(("ke", int(o)), eii.SensorBody, V.KineticEnergy, bodyNumber=o)
        for i, m in self.mesh.items():
            for k, o in enumerate(m["els"]):
                add(("ke", int(o)), eii.SensorBody, V.KineticEnergy, bodyNumber=o)
                add(("strain", i, k), eii.SensorBody, V.StrainLocal, bodyNumber=o)
                add(("curve", i, k), eii.SensorBody, V.CurvatureLocal, bodyNumber=o)

    def _sensor(self, key, cls, what, **on):
        self.sensors[key] = self.mbs.AddSensor(cls(outputVariableType=what, storeInternal=True, writeToFile=False, **on))

    # -- solving
    def _settings(self):
        ss = self.exu.SimulationSettings()
        ss.solution.file.write = False
        ss.solution.sensors.writePeriod = 0.0
        ss.staticSolver.verboseMode = ss.timeIntegration.verboseMode = 0
        ss.linearSolver.solverType = (self.exu.LinearSolverType.EigenSparse if len(self.nodes) > 20
                                      else self.exu.LinearSolverType.EXUdense)
        return ss

    def first_accelerations(self):
        """(centre, angular) of every link at t = 0, all rigid."""
        self.resting = True
        h = 1e-3 / max([1.0] + [float(np.linalg.norm(w)) for _, w in self.speeds])
        _, d = self.march(h, h)
        self.resting = False
        return {i: (d[("a", int(n))][0], d[("al", int(n))][0]) for n, i in self.nodes}

    def hang(self, accelerations=None):
        """Bend the links under the loads at t = 0 and the inertia of the rigid motion, with what no drive
        holds held for the moment. The result becomes the initial state; the speeds stay the rigid ones."""
        eii, mbs, extra = self.eii, self.mbs, []
        if accelerations is not None:
            for n, i, m, j in self.sustain:
                (a, al), w, r = accelerations[i], self.speeds[i][1], self.tree.R[i]
                c = self.tree.point(i, self.links[i].get("com_m", [0, 0, 0]))
                x = np.array(mbs.GetNodeOutput(n, self.exu.OutputVariableType.Position, self.exu.ConfigurationType.Reference))
                acc = a + np.cross(al, x - c) + np.cross(w, np.cross(w, x - c))
                jw = r @ j @ r.T
                mk = mbs.AddMarker(eii.MarkerNodeRigid(nodeNumber=n))
                extra += [mbs.AddLoad(eii.LoadForceVector(markerNumber=mk, loadVector=-m * acc)),
                          mbs.AddLoad(eii.LoadTorqueVector(markerNumber=mk, loadVector=-(jw @ al + np.cross(w, jw @ w))))]
            mbs.Assemble()
        ss = self._settings()
        ss.staticSolver.numberOfLoadSteps = 4
        self.exu.solver.SolveStatic(mbs, ss, updateInitialValues=True, showHints=False, showCausingItems=False)
        for ld in extra:
            mbs.SetLoadParameter(ld, "loadVector", [0.0, 0.0, 0.0])
        for o in self.held:
            mbs.SetObjectParameter(o, "activeConnector", False)
        I = self.exu.ConfigurationType.Initial                                                          # noqa: E741
        rate = np.zeros(mbs.systemData.ODE2Size())
        for n, i in self.nodes:
            x = np.array(mbs.GetNodeOutput(n, self.exu.OutputVariableType.Position, I))
            q = np.array(mbs.GetNodeOutput(n, self.exu.OutputVariableType.CoordinatesTotal, I))[3:7]
            v, w = self.speeds[i]
            c = self.tree.point(i, self.links[i].get("com_m", [0, 0, 0]))
            k = mbs.GetNodeODE2Index(n)
            rate[k:k + 3], rate[k + 3:k + 7] = v + np.cross(w, x - c), _quat_rate(q, w)
        mbs.systemData.SetODE2Coordinates_t(rate, configuration=I)

    def march(self, duration, dt):
        """Integrate; returns {sensor key: rows without the time column} and the times."""
        n = max(1, int(round(duration / dt)))
        ss = self._settings()
        ti = ss.timeIntegration
        ti.numberOfSteps, ti.endTime = n, duration
        ti.adaptiveStep = ti.automaticStepSize = False
        ti.generalizedAlpha.spectralRadius = _RHO
        ti.generalizedAlpha.projectInitialVelocities = True
        self.dt = duration / n
        for dr in self.drives:
            if dr["mode"] != "torque":
                dr["steps"] = _as_stepped(dr["f"], n, self.dt)
                dr["top"] = dr.get("top") or max(abs(dr["f"](x)[1]) for x in np.linspace(0, self.whole or duration, 400))
        self.still, self.stepping, self.states = None, False, []
        every, sd, now = max(1, n // 2000), self.mbs.systemData, self.exu.ConfigurationType.Current
        count = itertools.count()

        def begun(mbs, t):
            self.stepping = True
            if self.bend and next(count) % every == 0:                  # what buckling() looks at
                self.states.append((t - self.dt, np.array(sd.GetODE2Coordinates(now)), np.array(sd.GetAECoordinates(now)),
                                    np.array(sd.GetDataCoordinates(now))))
            return True
        self.mbs.SetPreStepUserFunction(begun)
        try:
            self.exu.solver.SolveDynamic(self.mbs, ss, showHints=False, showCausingItems=False)
        except Exception as e:
            raise _Stopped(float(self.mbs.systemData.GetTime()), str(e)) from None
        out = {k: np.array(self.mbs.GetSensorStoredData(s), float) for k, s in self.sensors.items()}
        t = next(iter(out.values()))[:, 0]
        if len(t) != n + 1:
            raise RuntimeError(f"the solver stopped after {len(t) - 1} of {n} steps")
        return t, {k: v[:, 1:] + (self.travel[k[1]] if k[0] == "q" else 0.0) for k, v in out.items()}

    def rest(self):
        """The initial state, as :meth:`march` keeps states: (time, coordinates, reactions, data)."""
        sd, I = self.mbs.systemData, self.exu.ConfigurationType.Initial                                 # noqa: E741
        return 0.0, *(np.array(f(I)) for f in (sd.GetODE2Coordinates, sd.GetAECoordinates, sd.GetDataCoordinates))

    def tangent(self, state):
        """Small motion about a state of :meth:`march` or :meth:`rest`, within the constraints, q = N^T z:
        (mass, stiffness, stiffness of the links' material alone, N), and the last of them for all coordinates. The
        stiffness has in it what the loads and the reactions of that state do: a hanging bar's weight stiffens it.
        For a model made by :func:`_probe`, whose damping is its material stiffness."""
        from scipy.linalg import qr
        sd, I = self.mbs.systemData, self.exu.ConfigurationType.Initial                                 # noqa: E741
        ss = self._settings()
        ss.linearSolver.solverType = self.exu.LinearSolverType.EXUdense
        ss.staticSolver.newton.numericalDifferentiation.constraintReactionDerivative = True
        for o in self.held:
            self.mbs.SetObjectParameter(o, "activeConnector", False)
        self.still = state[0]
        sd.SetODE2Coordinates(state[1], configuration=I)
        sd.SetAECoordinates(state[2], configuration=I)
        sd.SetDataCoordinates(state[3], configuration=I)
        solver = self.exu.MainSolverStatic()
        try:
            solver.InitializeSolver(self.mbs, ss)
            n = solver.GetODE2size()
            solver.ComputeMassMatrix(self.mbs)
            m = np.array(solver.GetSystemMassMatrix())[:n, :n]
            solver.ComputeJacobianODE2RHS(self.mbs, scalarFactor_ODE2=-1, scalarFactor_ODE1=0, computeLoadsJacobian=1)
            solver.ComputeJacobianAE(self.mbs, scalarFactor_ODE2=1.0, scalarFactor_ODE1=0.0)
            full = np.array(solver.GetSystemJacobian())
            solver.ComputeJacobianODE2RHS(self.mbs, scalarFactor_ODE2=0, scalarFactor_ODE2_t=-1, scalarFactor_ODE1=0)
            d = np.array(solver.GetSystemJacobian())[:n, :n]
        finally:
            solver.FinalizeSolver(self.mbs, ss)
        q, r, _ = qr(full[:n, n:], pivoting=True)
        held = np.abs(np.diag(r))
        nul = q[:, int((held > 1e-10 * held.max(initial=0)).sum()):].T
        d = (d + d.T) / 2
        return nul @ m @ nul.T, nul @ full[:n, :n] @ nul.T, nul @ d @ nul.T, nul, m, d

    def modes(self, free, state):
        """What :meth:`tangent` says of a pose: the natural modes [{hz, link, bends}], lowest first, where ``bends`` is the
        links' own share in stiffness terms, (rad/s)^2; ``pressed``, the load as a part of what buckles a link;
        ``link``, which one; and ``rate``, how fast it then grows (1/s). ``free`` is how many ways the rigid mechanism can
        still move: motions that bend nothing, which are no buckling when they fall."""
        try:
            from scipy.linalg import eig, eigh
        except ImportError:
            raise RuntimeError("Exudyn needs scipy for natural frequencies: pip install scipy") from None
        m, k, d, nul, m_all, d_all = self.tangent(state)
        sym = (k + k.T) / 2
        if self.twisting:                                        # a load that turns with its link: no potential, so no symmetry
            w2, z = (v.real for v in eig(k, m))
            order = np.argsort(w2)
            w2, z = w2[order], z[:, order] / np.sqrt(np.einsum("ij,ik,kj->j", z, m, z))[order]
        else:
            w2, z = eigh(sym, m)
        out, near = [], 1e-6 * abs(w2[min(free, len(w2) - 1)])
        for v, w in zip(z.T, w2):
            if w <= near:                                        # a free motion, or one that falls away
                continue
            q = nul.T @ v
            p = q * (m_all @ q)
            share = [sum(p[c:c + 7].sum() for c in self.at[i]) for i in range(len(self.links))]
            out.append({"hz": float(math.sqrt(w) / (2 * math.pi)), "link": int(np.argmax(share)), "bends": float(v @ d @ v), "shape": q})
        _, rigid = eigh(d, m)
        e = rigid[:, free:]                                      # motions that bend the links, clear of the free ones
        ke, de = e.T @ (k if self.twisting else sym) @ e, e.T @ d @ e
        flutter = False
        if self.twisting:
            left, vec = eig(ke, de)
            j = int(np.argmin(left.real))
            left, vec = left.real[j], vec[:, j].real
            grow = np.sqrt(-eig(ke, e.T @ m @ e, right=False).astype(complex))
            rate = float(grow.real.max())
            flutter = left > 0 and rate > 0.02 * abs(grow[np.argmax(grow.real)])      # it swings wider and wider
        else:
            left, vec = eigh(ke, de, subset_by_index=[0, 0])
            left, vec = left[0], vec[:, 0]
            rate = math.sqrt(max(0.0, -eigh(ke, e.T @ m @ e, eigvals_only=True, subset_by_index=[0, 0])[0]))
        q = nul.T @ (e @ vec)
        worked = []
        for i in range(len(self.links)):
            c = np.concatenate([np.arange(c, c + 7) for c in self.at[i]])
            worked.append(q[c] @ d_all[np.ix_(c, c)] @ q[c])
        return {"modes": out, "pressed": 1 - float(left), "link": int(np.argmax(worked)), "rate": rate if left < 0 or flutter else 0.0,
                "flutter": flutter}


_PARTS = (np.array([0, 1, 0, 0, 0, 1.0]), np.array([0, 0, 1, 0, 1, 0.0]), np.array([1, 0, 0, 1, 0, 0.0]))     # bend one way, the other, the rest


def _probe(spec, tree, gravity, elements, hold, part=sum(_PARTS), pull=None):
    """The mechanism standing still with its links' material stiffness as damping and no other damper, for :meth:`_Model.modes`.
    ``pull`` is the tension (N) each link has at most in the states asked about."""
    bare = dict(spec, links=[dict(lk, damping=0.0) for lk in spec["links"]],
                springs=[dict(s, damping_n_s_m=0.0) for s in spec.get("springs") or []])
    return _Model(bare, tree, [(np.zeros(3), np.zeros(3))] * len(spec["links"]), gravity, elements,
                  loss={i: part for i, lk in enumerate(bare["links"]) if lk.get("flex")}, hold=hold, pull=pull)


def _as_stepped(f, n, dt):
    """The drive's positions and speeds as the solver's own step makes them from the drive's accelerations.
    Held to the law itself, the generalised-alpha step answers a jump in acceleration (the start of any move)
    with twice the load, then none, whatever the step. The two differ by the order of dt^2 times the acceleration."""
    y0, v0, a0 = f(0.0)
    y = np.array([f(k * dt)[0] for k in range(n + 1)])
    y = np.concatenate([[y0 - dt * v0 + dt * dt / 2 * a0], y, [f(n * dt)[0] + dt * f(n * dt)[1] + dt * dt / 2 * f(n * dt)[2]]])
    acc = np.diff(y, 2) / dt ** 2
    am, af = (2 * _RHO - 1) / (_RHO + 1), _RHO / (_RHO + 1)
    beta, gamma = (1 - am + af) ** 2 / 4, 0.5 - am + af
    pos, vel, a = np.empty(n + 1), np.empty(n + 1), acc[0]
    pos[0], vel[0] = y0, v0
    for k in range(n):
        b = ((1 - af) * acc[k + 1] + af * acc[k] - am * a) / (1 - am)
        pos[k + 1] = pos[k] + dt * vel[k] + dt * dt * ((0.5 - beta) * a + beta * b)
        vel[k + 1] = vel[k] + dt * ((1 - gamma) * a + gamma * b)
        a = b
    return pos, vel, (y0, v0, acc[0])


def _quat_rate(q, w):
    """d/dt of the Euler parameters for the world angular velocity ``w``."""
    return 0.5 * np.array([-w @ q[1:], *(w * q[0] + np.cross(w, q[1:]))])


# --- from the recorded run to answers ---------------------------------------------------

def _span(model, i):
    """Which way a link's own deflection is measured: from the tangent where a joint holds it by the root,
    else from the straight line between its outermost pins. (from, to) stations; to is None for a tangent."""
    s = [model.along(i, x)[0] for what, x in model.used(i) if not what.startswith("loads")]
    own = [d["link"] for d in model.drives]
    if s and (model.tree.kind[i] in ("fixed", "prismatic") or i in own):
        return s[0], None
    if s and max(s) - min(s) > 0.02 * model.links[i]["flex"]["length"]:
        return min(s), max(s)
    return (s[0], None) if s else (0.0, model.links[i]["flex"]["length"])


def _strength(fx, stiff, h, eps, kap):
    """Peak von Mises stress, fibre strain, and how deep the beam is in the plane it bends in, of each element at
    each time, from the elastic strains.
    The moment is linear along an element: its middle value plus shear times the distance."""
    f, m = eps * stiff[:, :3], kap * stiff[:, 3:]
    my = m[..., 1, None] + f[..., 2, None] * h[:, None] * np.array([-0.5, 0.5])
    mz = m[..., 2, None] - f[..., 1, None] * h[:, None] * np.array([-0.5, 0.5])
    sy, sz = np.abs(my) * fx["cz"] / fx["Iy"], np.abs(mz) * fx["cy"] / fx["Iz"]
    bend = np.hypot(sy, sz) if fx["round"] else sy + sz
    deep = 2 * np.maximum(np.where(sy > 0.1 * bend, fx["cz"], 0), np.where(sz > 0.1 * bend, fx["cy"], 0))
    normal = np.abs(f[..., 0, None]) / fx["A"] + bend
    return np.sqrt(normal ** 2 + 3 * (m[..., 0, None] * fx["t_max"]) ** 2), normal / fx["E"], deep


def _shape(model, i, d):
    """World positions (time, node, 3) of a flexible link's axis."""
    return np.stack([d[("x", int(n))] for n in model.mesh[i]["nodes"]], axis=1)


def _rigid_shape(twin, i, d, s):
    """The same points of the rigid link at distances ``s`` along it."""
    n = next(n for n, k in twin.nodes if k == i)
    x, r = d[("x", int(n))], d[("r", int(n))].reshape(-1, 3, 3)
    fx = twin.links[i]["flex"]
    pts = twin.basis(i)[:, 0][None] * (np.asarray(s)[:, None] - fx["length"] / 2)
    return x[:, None] + np.einsum("tij,nj->tni", r, pts)


def _deflection(model, i, x, d):
    a, b = _span(model, i)
    m = model.mesh[i]
    ka = int(np.argmin(np.abs(m["s"] - a)))
    if b is None:
        r = d[("r", int(m["nodes"][ka]))].reshape(-1, 3, 3)
        line = x[:, ka, None] + r[:, None, :, 0] * (m["s"] - m["s"][ka])[None, :, None]
        return np.linalg.norm(x - line, axis=2), "the tangent at its joint"
    kb = int(np.argmin(np.abs(m["s"] - b)))
    part = ((m["s"] - m["s"][ka]) / (m["s"][kb] - m["s"][ka]))[None, :, None]
    return np.linalg.norm(x - (x[:, ka, None] * (1 - part) + x[:, kb, None] * part), axis=2), "the line between its pins"


def _sum(y, t):
    """Running trapezoid integral of y(t)."""
    return np.concatenate([[0.0], np.cumsum((y[1:] + y[:-1]) / 2 * np.diff(t))])


def _energy(model, t, d):
    """Percent by which energy stored differs from work put in less losses, over the energy that moved."""
    g, spec = model.gravity, model.spec
    kin = sum(v[:, 0] for k, v in d.items() if k[0] == "ke")
    pot = np.zeros(len(t))
    lost = np.zeros(len(t))
    for i in model.body:
        n = next(n for n, k in model.nodes if k == i)
        pot = pot - model.links[i]["mass_kg"] * d[("x", int(n))] @ g
    for i, m in model.mesh.items():
        for n, w in zip(m["nodes"], m["mass"]):
            pot = pot - w * d[("x", int(n))] @ g
        for k, (c, h) in enumerate(zip(m["stiff"], m["h"])):
            e = np.hstack([d[("strain", i, k)][:, _NVT], d[("curve", i, k)]])
            pot = pot + 0.5 * h * (e * e) @ c
            if i in model.loss:
                lost = lost + h * np.gradient(e, t, axis=0) ** 2 @ (model.loss[i] * c)
    for i, lk in enumerate(model.links):
        if ("q", i) in d and (lk.get("stiffness") or lk.get("damping")):
            pot = pot + 0.5 * float(lk.get("stiffness", 0)) * (d[("q", i)][:, 0] - float(lk.get("spring_rest", 0))) ** 2
            lost = lost + float(lk.get("damping", 0)) * d[("qd", i)][:, 0] ** 2
    for k, s in enumerate(spec.get("springs") or []):
        x = d[("stretch", k)][:, 0] - s["free_length_m"]
        on = (x > 0) if s.get("tension_only") else np.ones(len(x), bool)
        pot = pot + 0.5 * s["stiffness_n_m"] * x * x * on
        lost = lost + s.get("damping_n_s_m", 0.0) * np.gradient(x, t) ** 2 * on
    power = np.zeros(len(t))
    for k, dr in enumerate(model.drives):
        power = power + _drive_load(model, k, t, d) * d[("qd", dr["link"])][:, 0]
    for k, p in enumerate(model.pushes):
        f = model._lit(t, p["on"], p["off"])[:, None] * p["v"]
        if p["follow"]:
            f = np.einsum("tij,tj->ti", d[("pushr", k)].reshape(-1, 3, 3), f)
        power = power + np.sum(f * d[("pushv", k)], axis=1)
    e = kin + pot
    miss = e - e[0] - _sum(power - lost, t)
    scale = max(np.ptp(e), kin.max(), _sum(np.abs(power), t)[-1], 1e-12)
    return 100 * float(np.abs(miss).max()) / scale


def _drive_load(model, k, t, d):
    """What a drive puts on its joint: N*m or N, in the sense of the joint's coordinate."""
    if model.drives[k]["mode"] == "torque":
        return np.array([model.drives[k]["f"](x)[0] for x in t])
    return -d[("drive", k)][:, 0]


def _along_slide(model, i, t, d):
    """Force on link i along its slide from its drive, spring, damper and gears: carried by the joint, as in mbd_mujoco."""
    lk = model.links[i]
    f = -float(lk.get("stiffness", 0)) * (d[("q", i)][:, 0] - float(lk.get("spring_rest", 0))) - float(lk.get("damping", 0)) * d[("qd", i)][:, 0]
    for k, dr in enumerate(model.drives):
        if dr["link"] == i:
            f = f + _drive_load(model, k, t, d)
    for k, (a, b, r, _) in enumerate(model.gears):
        f = f + d[("gear", k)][:, 0] * ((a == i) + r * (b == i))
    return f


def _reactions(model, t, d, keep):
    """Size over time of each joint's force, then each closing pin's; and of each joint's bending moment."""
    push, moment = [], []
    for i, kind in enumerate(model.tree.kind):
        if ("force", i) in d:
            f = np.linalg.norm(d[("force", i)], axis=1)
            push.append((np.hypot(f, _along_slide(model, i, t, d)) if kind == "prismatic" else f)[keep])
            m = d[("moment", i)][keep]
            moment.append(np.linalg.norm(m[:, :2] if kind == "revolute" else m, axis=1))
    push += [np.linalg.norm(d[("pin", k, 0)][keep], axis=1) for k in range(len(model.closures))]
    return push, moment


def _peaks(model, t, d, twin, settle, since):
    """Everything the convergence check compares, and the raw series the report is made of."""
    keep = t >= settle - 1e-12
    out = {"drives": [], "links": {}, "keep": keep}
    for k in range(len(model.drives)):
        f = _drive_load(model, k, t, d)
        out["drives"].append(f)
    out["units"] = [int(model.tree.kind[dr["link"]] == "revolute") for dr in model.drives]
    out["reach"] = max(model.links[i]["flex"]["length"] for i in model.flexible)
    out["youngs"] = min(model.links[i]["flex"]["E"] for i in model.flexible)
    out["push"], out["moment"] = _reactions(model, t, d, keep)
    for i, m in model.mesh.items():
        x = _shape(model, i, d)
        bend, where = _deflection(model, i, x, d)
        eps = np.stack([d[("strain", i, k)][:, _NVT] for k in range(len(m["els"]))], axis=1)
        kap = np.stack([d[("curve", i, k)] for k in range(len(m["els"]))], axis=1)
        stress, strain, deep = _strength(model.links[i]["flex"], m["stiff"], m["h"], eps, kap)
        stray = None if twin is None else x - _rigid_shape(twin[0], i, twin[2], m["s"])
        out["links"][i] = {"x": x, "bend": bend, "from": where, "stress": stress, "strain": strain, "stray": stray, "s": m["s"], "deep": deep,
                           "ring": None if stray is None or since is None else _swing(t, stray[:, _far_end(model, i)], since)}
    return out


def _moved(a, b):
    """Percent by which the peaks of run ``a`` differ from those of the finer run ``b``: the worst of what the links
    do, and the worst joint or pin reaction."""
    pairs = []
    n = [np.abs(f[r["keep"]]).max() for r in (a, b) for f in r["drives"]]
    pairs += list(zip(n[:len(n) // 2], n[len(n) // 2:]))
    # a drive that bears under 1 % of what the joints do (a slide parked on its brake) has little but noise
    noise = [0.01 * max([v.max() for v in b[what]] or [0.0]) for what in ("push", "moment")]
    worst = max([abs(p - q) / max(q, noise[unit]) for (p, q), unit in zip(pairs, b["units"]) if max(q, noise[unit]) > 1e-9] or [0.0])
    rings = [(r_a["ring"], b["links"][i]["ring"]) for i, r_a in a["links"].items() if r_a["ring"] is not None and b["links"][i]["ring"]]
    for p, q in rings:                                              # what is left after the stop, if it is anything
        if q > 0.05 * max(float(np.linalg.norm(lk["stray"], axis=2).max()) for lk in b["links"].values() if lk["stray"] is not None):
            worst = max(worst, abs(p - q) / q)
    for what in ("bend", "stress", "stray"):
        vals = [[float((np.abs(r["links"][i][what]) if what != "stray" else np.linalg.norm(r["links"][i][what], axis=2))
                       [r["keep"]].max()) for r in (a, b)] for i in b["links"] if b["links"][i][what] is not None]
        top = max([v[1] for v in vals] or [0.0])                     # a link that hardly bends has only noise
        least = max(0.05 * top, 1e-7 * b["youngs"] if what == "stress" else 1e-5 * b["reach"])   # a hundredth of a mm in a metre is no bend
        worst = max([worst] + [abs(p - q) / max(q, least) for p, q in vals])
    held, force = 0.0, max([v.max() for v in b["push"]] or [0.0])
    for what, least in (("push", 0.0), ("moment", 0.01 * force * b["reach"])):       # a joint that bears no moment has only noise in it
        least = max(least, 0.05 * max([v.max() for v in b[what]] or [0.0]), 1e-9)
        held = max([held] + [abs(p.max() - q.max()) / max(q.max(), least) for p, q in zip(a[what], b[what])])
    return round(100 * float(worst), 3), round(100 * float(held), 3)


# --- the study ------------------------------------------------------------------------

def slides_along(spec, i):
    """(does link i slide along its flexible parent, how does it slide along its own length if it is flexible). The
    second is False, 'end' where the joint holds it by an end, as a carriage does, or how far from the nearer end (m)
    it is held: a rod through a guide."""
    lk = spec["links"][i]
    if lk.get("joint_type") != "prismatic":
        return False, False
    a = np.array(lk.get("joint_axis", [0, 0, 1]), float)
    fx, rail = lk.get("flex"), spec["links"][lk["parent"]].get("flex") if lk.get("parent", -1) >= 0 else None
    own = False
    if fx and abs(a[fx["axis"]]) > 0.5 * np.linalg.norm(a):
        reach = fx["length"] / 2 - abs(float(lk.get("com_m", [0, 0, 0])[fx["axis"]]))
        own = "end" if reach <= 2 * max(fx["cy"], fx["cz"]) else reach
    x, y, z, w = lk.get("link_orn_quat", [0, 0, 0, 1])
    a = a + 2 * w * np.cross([x, y, z], a) + 2 * np.cross([x, y, z], np.cross([x, y, z], a))
    return bool(rail) and bool(abs(a[rail["axis"]]) > 0.5 * np.linalg.norm(a)), own


def refuse(spec, moving=True):
    """Raise ValueError for what this engine does not do, naming the way out."""
    rigid = "mechanism_simulate_submit does it with rigid links"
    if not any(lk.get("flex") for lk in spec["links"]):
        raise ValueError("no link is flexible: give at least one link flexible=true, or use mechanism_simulate_submit")
    if spec.get("self_collision") or spec.get("obstacles"):
        raise ValueError(f"contact is not simulated with flexible links; {rigid}")
    if (spec.get("base") or {}).get("mass_kg"):
        raise ValueError(f"a floating base is not simulated with flexible links; {rigid}")
    for i, lk in enumerate(spec["links"]):
        who = f"link {i} ({lk.get('name') or 'unnamed'})"
        if lk.get("limits") is not None:
            raise ValueError(f"{who}: stops are not simulated with flexible links; leave the limits out, or {rigid}")
        if lk.get("dry_friction"):
            raise ValueError(f"{who}: dry friction is not simulated with flexible links; use damping, or {rigid}")
        if lk.get("joint_type") == "ball" and lk.get("damping"):
            raise ValueError(f"{who}: a ball joint takes no damping here")
        rail, own = slides_along(spec, i)
        parked = any(dr["link"] == i and dr["mode"] == "position" and isinstance(dr["law"], (int, float)) for dr in spec.get("drivers") or [])
        if moving and not parked and rail:
            raise ValueError(f"{who} slides along a flexible link, which would go on feeling it at one point: set duration_s 0 and "
                             f"initial_mm for one position at a time, or {rigid}")
        if moving and not parked and own and own != "end":
            raise ValueError(f"{who} is a flexible rod that slides along its own length, held {1000 * own:.4g} mm from its end as by a guide it "
                             "runs through. How much of it stands out would change, which is not simulated: set duration_s 0 and "
                             "initial_mm for one position at a time. If a carriage takes the whole rod along, put its joint at the rod's end")
    for k, dr in enumerate(spec.get("drivers") or []):
        if dr.get("max_force") is not None:
            raise ValueError(f"drivers[{k}]: a drive that stalls is not simulated with flexible links; give the motor's load "
                             f"as torque_nm or force_n, or {rigid}")


def _bar_doubts(spec) -> list:
    """What no real bar has among the flexible links: a density, stiffness and strength that no one solid has together."""
    out = []
    for i, lk in enumerate(spec["links"]):
        fx, who = lk.get("flex"), lk.get("name") or f"link_{i}"
        if not fx:
            continue
        rho, e, sy = fx["rho_a"] / fx["A"], fx["E"] / 1e6, (fx.get("yield") or 0.0) / 1e6
        out += [plausibility.outside("youngs_mpa", e, f"{who}: youngs_mpa"), plausibility.outside("strength_mpa", sy or None, f"{who}: yield_mpa")]
        out.append(plausibility.outside("density_kg_m3", rho, f"{who}: the density its mass_g gives its section"))
        # Ashby's modulus-density chart: under 1 GPa there are only polymers, foams and rubbers, PTFE the densest at 2200
        if rho > 2500 and e < 1000:
            out.append(f"{who} is as soft as {e:.4g} MPa, which nothing as dense as {rho:.4g} kg/m3 is: youngs_mpa is in MPa, not GPa (steel is 210000), "
                       "and a payload is a link of its own, not part of mass_g")
        # a crystal shears apart at a tenth of its modulus (Frenkel); only rubber, never past 100 MPa, holds more
        if sy > 100 and sy > 0.1 * e:
            out.append(f"{who} has a yield of {sy:.4g} MPa and a modulus of {e:.4g} MPa: no solid holds a tenth of its modulus. "
                       "Both are in MPa; steel is 210000 and 250")
    return [w for w in out if w]


def _spring_doubts(spec, lengths) -> list:
    return [overstretched(f"springs[{k}]", n, s["free_length_m"], s.get("tension_only"))
            for k, (s, n) in enumerate(zip(spec.get("springs") or [], lengths))]


def _first_steps(spec, duration, hz):
    """A step for the fastest prescribed motion and the lowest vibration, to be checked by the run."""
    dt = min(duration / 200, 1 / (40 * hz) if hz else duration)
    for dr in spec.get("drivers") or []:
        law = dr["law"]
        if isinstance(law, dict) and law.get("freq_hz"):
            dt = min(dt, 1 / (100 * float(law["freq_hz"])))
        if dr["mode"] != "torque" and spec["links"][dr["link"]].get("joint_type", "revolute") == "revolute":
            f = make_law(law)
            w = max(abs(f(t)[0 if dr["mode"] == "velocity" else 1]) for t in np.linspace(0, duration, 400))
            dt = min(dt, math.radians(2.0) / w) if w > 0 else dt
    for ld in spec.get("loads") or []:                         # a blow lasts a few steps
        if 0 < ld.get("t_end_s", math.inf) - max(ld.get("t_start_s", 0.0), 0.0) < math.inf:
            dt = min(dt, max((ld["t_end_s"] - max(ld.get("t_start_s", 0.0), 0.0)) / 8, duration / _MAX_STEPS * 8))
    for s in spec.get("springs") or []:
        m = min([spec["links"][int(s[k])]["mass_kg"] for k in ("link_a", "link_b") if int(s[k]) >= 0] or [1.0])
        dt = min(dt, 2 * math.pi * math.sqrt(m / s["stiffness_n_m"]) / 60) if s["stiffness_n_m"] > 0 else dt
    return dt


def _ready(spec):
    """The closed mechanism, its first speeds, and which free coordinates to hold while it takes its first bend."""
    tree = _Tree(spec)
    names = [lk.get("name") or f"link_{i}" for i, lk in enumerate(spec["links"])]
    held, laws = [], {}
    for dr in spec.get("drivers") or []:
        if dr["mode"] == "position":
            tree.q[dr["link"]] = make_law(dr["law"])(0.0)[0]
        if dr["mode"] != "torque":
            held.append(dr["link"])
    tree.place()
    gap = tree.close({tree.at[i] for i in held})
    if gap > 1e-6 * tree.size() + 1e-9:
        raise ValueError(f"the loop_closures cannot close: with the driven joints where they start, the points stay "
                         f"{1000 * gap:.3f} mm apart. Check the link lengths, at_a_mm/at_b_mm, and initial_deg (the pose the "
                         "closing starts from picks the branch)")
    for dr in spec.get("drivers") or []:
        if dr["mode"] != "torque":
            laws[dr["link"]] = path(dr, tree.q[dr["link"]])
    v = np.zeros(tree.nv)
    for i, lk in enumerate(spec["links"]):
        k = tree.at[i]
        if tree.kind[i] in ("revolute", "prismatic"):
            v[k] = float(lk.get("initial_rate", 0.0))
        elif tree.kind[i] in ("ball", "free"):
            w = np.array(lk.get("initial_spin", [0, 0, 0]), float)
            if tree.kind[i] == "free":
                v[k:k + 3] = tree.R[i] @ (np.array(lk.get("initial_velocity", [0, 0, 0]), float) - np.cross(w, lk.get("com_m", [0, 0, 0])))
                k += 3
            v[k:k + 3] = w
    a = tree.rows(held)
    rhs = np.array([0.0] * (len(a) - len(held)) + [laws[i](0.0)[1] for i in held])
    if len(a):
        mi = _pinv(tree.mass(), 1e-14)
        v = v + mi @ a.T @ _pinv(a @ mi @ a.T, 1e-9) @ (rhs - a @ v)
        if np.abs(a @ v - rhs).max() > 1e-6 * max(1.0, np.abs(rhs).max(initial=0.0)):
            raise ValueError("the drives and gears cannot all be met: the mechanism is locked, over-constrained, or starts at a "
                             "dead centre (give the driven joint its initial position)")
    s = np.linalg.svd(tree.rows() / max(np.abs(tree.rows()).max(initial=0), 1e-30), compute_uv=False) if len(tree.rows()) else np.zeros(0)
    mobility = tree.nv - int((s > 1e-7).sum())
    speeds = []
    for i, lk in enumerate(spec["links"]):
        jv, jw = tree.jac(i, tree.point(i, lk.get("com_m", [0, 0, 0])))
        speeds.append((jv @ v, jw @ v))
    # what to hold while the links take their first bend, where no drive does: any independent set
    hold = []
    for k in range(tree.nv):
        if len(hold) < mobility - len(held) and k not in {tree.at[i] for i in held}:
            pick = np.eye(tree.nv)[[*(tree.at[i] for i in held), *hold, k]]
            full = np.vstack([tree.rows() / max(np.abs(tree.rows()).max(initial=0), 1e-30), pick])
            if np.linalg.matrix_rank(full, tol=1e-7) == tree.nv - mobility + len(pick):
                hold.append(k)
    return {"tree": tree, "names": names, "held": held, "speeds": speeds, "mobility": mobility, "hold": hold}


def run(spec: dict, duration_s: float = 1.0, dt_s: float | None = None, gravity=(0.0, 0.0, -9.81), samples: int = 60,
        check: bool = True, damping_ratio: float = 0.01, settle_s: float = 0.0) -> dict:
    """Simulate a mechanism with flexible links. ``spec`` is that of :func:`mbd_mujoco.run`, where a link may carry
    ``flex`` (see :func:`beam`). ``damping_ratio`` is that of the lowest natural frequency in the first pose; higher
    ones are damped in proportion to their frequency. Peaks leave out the first ``settle_s``. ``duration_s`` 0 gives
    the natural frequencies and the static bend alone.

    Returns the payload documented on the ``mechanism_flex_submit`` tool."""
    validate(spec)
    refuse(spec, duration_s > 0)
    if duration_s < 0 or (dt_s is not None and not dt_s > 0):
        raise ValueError("duration_s must be >= 0 and dt_s > 0")
    if not 0 <= damping_ratio < 0.5:
        raise ValueError("damping_ratio is 0 to 0.5")
    if not 0 <= settle_s < max(duration_s, 1e-30):
        raise ValueError("settle_s must be less than duration_s")
    why = doubts(spec, gravity) + _bar_doubts(spec)
    try:
        return _study(spec, duration_s, dt_s, gravity, samples, check, damping_ratio, settle_s, why)
    except (ValueError, RuntimeError) as e:
        if not why:
            raise
        raise explain(e, why) from None


def _study(spec, duration_s, dt_s, gravity, samples, check, damping_ratio, settle_s, why):
    at = _ready(spec)
    tree, names = at["tree"], at["names"]
    free = max(at["mobility"] - len(at["held"]), 0)
    warnings = list(_drive_stops(spec, names, duration_s))
    for dr in spec.get("drivers") or []:
        if dr["mode"] == "position" and isinstance(dr["law"], dict) and "table" in dr["law"] and abs(dr["law"]["table"][0][0]) < 1e-9:
            f = make_law(dr["law"])
            v, top = abs(f(0.0)[1]), max(abs(f(t)[1]) for t in np.linspace(0, duration_s, 400))
            if v > 0.01 * top > 0:
                warnings.append(f"The table of {names[dr['link']]} is already at {100 * v / top:.0f} % of its top speed at t = 0, and its links "
                                "start as if they had long been moving. To start from rest, repeat the first row a moment earlier: "
                                "[[-1, a], [0, a], ...]")
    def pose(n):
        """The mechanism standing as it starts, bent by its loads, its modes, and the state they are taken in."""
        m = _probe(spec, tree, gravity, n, at["hold"])
        plain = m.rest()
        try:
            m.hang()
            strain = m.exu.OutputVariableType.StrainLocal, m.exu.ConfigurationType.Initial
            pull = {i: float(max(m.mbs.GetObjectOutputBody(o, strain[0], configuration=strain[1])[0] * c[0] for o, c in zip(k["els"], k["stiff"])))
                    for i, k in m.mesh.items()}
            state, probe = m.rest(), _probe(spec, tree, gravity, n, at["hold"], pull=pull)
            found = probe.modes(free, state)
            # held against falling, it has no equilibrium to swing about: its frequencies are those without the loads
            grip = max([abs(state[2][k]) for o in m.held for k in m.mbs.systemData.GetObjectLTGAE(o)] or [0.0])
            if grip > 1e-4 * np.abs(state[2]).max(initial=0.0):
                state, found = plain, {**found, "modes": probe.modes(free, plain)["modes"]}
            return m, found, state
        except (ValueError, RuntimeError) as e:
            if "scipy" in str(e):
                raise
            raise RuntimeError("the pose at t = 0 has no equilibrium: " + str(e).strip().splitlines()[0][:200]) from None
    first, at_first, state = pose(16)
    modes, pressed = at_first["modes"], at_first["pressed"]
    if at_first["flutter"]:
        raise ValueError(f"{names[at_first['link']]} flutters: a load that turns with it feeds its vibration until it breaks. Make it stiffer or "
                         "shorter, or lower that load")
    if pressed >= 1:
        raise ValueError(f"{names[at_first['link']]} buckles: the loads at t = 0 are {pressed:.3g} times what it can carry before it gives way, "
                         "so it has no stable pose to start from. Make it stiffer or shorter, or lower the load")
    out = {"engine": f"Exudyn {_exudyn().__version__}", "natural_frequencies": [
        {"hz": float(f"{m['hz']:.6g}"), "link": names[m["link"]]} for m in modes[:6]], "mobility_dof": at["mobility"]}
    if duration_s == 0:
        lengths = [(float(np.linalg.norm(tree.point(int(s["link_a"]), s["at_a_m"]) - tree.point(int(s["link_b"]), s["at_b_m"]))),) * 2
                   for s in spec.get("springs") or []]
        return plausibility.disown({**out, **_at_rest(first, at_first, *pose(8)[:2], names, warnings)}, why + _spring_doubts(spec, lengths))
    # the links' damping is set where they do the bending: on a mode that only stretches a spring it would be enormous
    bending = [m for m in modes if m["bends"] > 0.5 * (2 * math.pi * m["hz"]) ** 2] or sorted(modes, key=lambda m: -m["bends"] / m["hz"] ** 2)[:1]
    hz = bending[0]["hz"] if bending else None
    loss = _losses(spec, at, gravity, first, state, bending, damping_ratio) if bending and damping_ratio else None
    if loss and bending[0] is not modes[0]:
        warnings.append(f"damping_ratio is set on the bending of the links, from {hz:.4g} Hz up. Slower motion ({modes[0]['hz']:.4g} Hz), on springs or "
                        "under gravity, is damped only by the damping given to joints and springs")
    flat = _Model(spec, tree, at["speeds"], gravity, 16, bend=False, whole=duration_s)
    acc = flat.first_accelerations()
    warnings += _switched_on(spec, at, acc, names)
    twins, runs, stuck = {}, {}, {}
    since = quiet_after(spec, duration_s) if at["mobility"] <= len(at["held"]) else None
    since = None if since is None else max(since, settle_s)

    def solve(n, dt):
        if (n, dt) in runs:
            return runs[n, dt]
        if round(duration_s / dt) > _MAX_STEPS:
            raise ValueError(f"{round(duration_s / dt)} steps is over the {_MAX_STEPS} limit: shorten duration_s or raise dt_s")
        if dt not in twins:
            try:
                twins[dt] = (flat, *flat.march(duration_s, dt))
            except _Stopped as e:
                twins[dt], stuck[dt] = None, e.at
        m = _Model(spec, tree, at["speeds"], gravity, n, loss=loss, hold=at["hold"])
        try:
            m.hang(acc)
        except Exception as e:
            raise RuntimeError("the links could not be brought to equilibrium at the start: "
                               + str(e).strip().splitlines()[0][:200]) from None
        try:
            t, d = m.march(duration_s, dt)
        except _Stopped:
            low = None if twins[dt] is None else buckling(spec, at, gravity, m, n, free)
            if low and low["pressed"] >= 0.9:
                raise ValueError(f"{names[low['link']]} buckles at t = {low['from']:.4g} s: its load reaches what it can carry before it gives way, "
                                 "and the motion cannot be followed past that. Make it stiffer or shorter, or lower the load") from None
            raise
        runs[n, dt] = {"model": m, "t": t, "d": d, "dt": dt, "n": n, **_peaks(m, t, d, twins[dt], settle_s, since)}
        return runs[n, dt]
    n, dt = 8, float(dt_s) if dt_s else _first_steps(spec, duration_s, hz)
    dt = duration_s / max(2, 2 * math.ceil(duration_s / dt / 2 - 1e-9))
    for attempt in range(6):
        last = attempt == 5
        try:
            r = solve(n, dt)
            changes = {}
            if check:
                (e, e_push), (h, h_push) = _moved(solve(n // 2, dt), r), _moved(solve(n, 2 * dt), r)
                changes = {"elements": e, "time_step": h, "reactions": max(e_push, h_push)}
                more_push = e_push > max(_TOL, h_push)
        except _Stopped as stopped:                                         # a finer step may get past
            if last or dt_s or 4 * duration_s / dt > _MAX_STEPS or len(stuck) > 1 and np.ptp(list(stuck.values())) < 0.02 * duration_s:
                if stuck:
                    raise ValueError(f"the mechanism jams at t = {stuck[min(stuck)]:.4g} s, with rigid links too: it reaches a dead centre, "
                                     "or a pose its link lengths do not allow. Check the lengths, or drive it over less"
                                     + (f"; or dt_s {dt_s:g} is too long for its speed" if dt_s else "")) from None
                if dt_s:
                    raise ValueError(f"{stopped}. The motion is too fast for dt_s {dt_s:g}: use a smaller one, or leave it out") from None
                raise
            dt /= 4
            continue
        worse = {k: v > _TOL for k, v in changes.items()}
        energy = _energy(r["model"], r["t"], r["d"])
        if last or not (any(worse.values()) or energy > 1.0):
            break
        steps = duration_s / dt
        finer = not dt_s and (worse.get("time_step") or energy > 1.0 or worse.get("reactions") and not more_push) and 2 * steps <= _MAX_STEPS / 5
        more = (worse.get("elements") or worse.get("reactions") and more_push) and n < 32
        if not finer and not more:
            break
        n, dt = (2 * n if more else n), (dt / 2 if finer else dt)
        runs = {k: v for k, v in runs.items() if k[1] in (dt, 2 * dt)}      # the series are large
    look, k = (runs[n // 2, dt], n // 2) if n > 8 and (n // 2, dt) in runs else (r, n)     # 8 elements are plenty for it
    worst = buckling(spec, at, gravity, look["model"], k, free, (look["t"], look["d"]))
    lengths = [(float(r["d"][("stretch", k)].min()), float(r["d"][("stretch", k)].max())) for k in range(len(r["model"].springs))]
    speed, name = max((float(np.linalg.norm(np.diff(r["d"][("x", int(n))], axis=0), axis=1).max()) / r["dt"], names[i]) for n, i in r["model"].nodes)
    return plausibility.disown({**out, **_report(spec, at, r, twins[dt], changes, energy, warnings, damping_ratio, duration_s,
                                                 settle_s, since, samples, worst)}, [*why, too_fast(name, speed), *_spring_doubts(spec, lengths)])


def _losses(spec, at, gravity, first, state, bending, ratio):
    """Damping of each flexible link, for :class:`_Model`: each way it bends gets ``ratio`` at the lowest of the modes
    ``bending`` it takes part in so. A strip swung in its stiff plane would else get there the damping set for its soft
    one, several times over."""
    out = {i: np.zeros(6) for i in first.flexible}
    for part in _PARTS:
        d = _probe(spec, at["tree"], gravity, 16, at["hold"], part).tangent(state)[-1]
        for i in out:
            c = np.concatenate([np.arange(c, c + 7) for c in first.at[i]])
            share = [m["shape"][c] @ d[np.ix_(c, c)] @ m["shape"][c] / m["bends"] for m in bending]
            k = next((k for k, v in enumerate(share) if v > 0.01), int(np.argmax(share)))
            out[i] += part * 2 * ratio * 2 * math.pi * bending[k]["hz"] / bending[k]["bends"]
    return out


def _switched_on(spec, at, acc, names):
    """A warning where a motor or load already on at t = 0 pushes a mechanism off from rest."""
    if max(np.abs(v).max() for v, w in at["speeds"]) + max(np.abs(w).max() for v, w in at["speeds"]) > 1e-9:
        return []
    on = [names[dr["link"]] + (" drive's torque_nm" if at["tree"].kind[dr["link"]] == "revolute" else " drive's force_n")
          for dr in spec.get("drivers") or [] if dr["mode"] == "torque" and make_law(dr["law"])(0.0)[0]
          and max(np.abs(x).max() for x in acc[dr["link"]]) > 1e-3]
    on += [f"load on {names[ld['link']]}" for ld in spec.get("loads") or []
           if ld.get("t_start_s", 0.0) <= 0 < ld.get("t_end_s", 1.0) and max(np.abs(x).max() for x in acc[ld["link"]]) > 1e-3]
    if not on:
        return []
    return [f"At t = 0 the {' and the '.join(on)} is already on and pushes the mechanism off from rest: the links start bent as if it had come "
            "on slowly. Switched on at once it bends them up to about twice as far: for that, start it a little later "
            "(a table [[0, 0], [0.01, 0], [0.0101, 2], [1, 2]], or t_start_s)"]


def buckling(spec, at, gravity, model, n, free, record=None):
    """How near a link comes to buckling in a run of ``model``: {pressed, link, t, growth, from}. ``pressed`` is the largest
    part of the buckling load, 1 and over being past it, and ``t`` when. A straight bar in a simulation does not
    move sideways by itself however hard it is pressed, so this asks the stiffness of each state instead. ``growth``
    is the number of e-foldings any small crookedness makes while the load is past it."""
    states = model.states
    if not states:
        return None
    t, d = record or (None, {})
    pull = {i: float(max(d[("strain", i, k)][:, 0].max() * m["stiff"][k][0] for k in range(len(m["els"]))))
            for i, m in model.mesh.items()} if record else None
    probe = _probe(spec, at["tree"], gravity, n, at["hold"], pull=pull)
    seen, times = {}, np.array([s[0] for s in states])

    def look(picks):
        for k in picks:
            if k not in seen:
                m = probe.modes(free, states[k])
                seen[k] = max(m["pressed"], float(m["flutter"])), m["link"], m["rate"]
    look(int(k) for k in np.linspace(0, len(states) - 1, 40))
    if record:                                                # and when each link is pressed hardest
        for i, m in model.mesh.items():
            hard = np.min([d[("strain", i, k)][:, 0] for k in range(len(m["els"]))], axis=0)
            look([int(np.argmin(np.abs(times - t[int(np.argmin(hard))])))])
    else:                                                     # it stopped: the last of it matters
        look(range(max(0, len(states) - 4), len(states)))
    known = sorted(seen)
    for a, b in zip(known, known[1:]):                        # when it begins and ends
        if max(seen[a][0], seen[b][0]) >= 1 and b - a > 1:
            look(sorted({int(k) for k in np.linspace(a, b, 8)}))
    known = sorted(seen)
    top = max(known, key=lambda k: seen[k][0])
    rate = np.array([seen[k][2] for k in known])
    return {"pressed": seen[top][0], "link": seen[top][1], "t": float(times[top]), "growth": float(_sum(rate, times[known])[-1]),
            "from": float(next((times[k] for k in known if seen[k][0] >= 1), times[top]))}


def _bent_by_loads(model):
    """[(link, deflections, measured from, stress, strain, depth)] in the static pose the model was left in."""
    out, d = [], {}
    V, I = model.exu.OutputVariableType, model.exu.ConfigurationType.Initial                         # noqa: E741
    for i, m in model.mesh.items():
        for n in m["nodes"]:
            d[("x", int(n))] = np.array(model.mbs.GetNodeOutput(n, V.Position, I))[None]
            d[("r", int(n))] = np.array(model.mbs.GetNodeOutput(n, V.RotationMatrix, I))[None]
        e = [np.array([model.mbs.GetObjectOutputBody(o, v, configuration=I) for o in m["els"]])[None]
             for v in (V.StrainLocal, V.CurvatureLocal)]
        out.append((i, *_deflection(model, i, _shape(model, i, d), d),
                    *_strength(model.links[i]["flex"], m["stiff"], m["h"], e[0][..., _NVT], e[1])))
    return out


def _at_rest(model, modes, coarse, coarse_modes, names, warnings):
    """The static bend in the first pose, and what the same with half the elements says of it."""
    out, small, slender, whole, moved = [], True, True, [], []
    half = _bent_by_loads(coarse)
    for (i, bend, where, stress, strain, deep), (_, bend2, _, stress2, *_) in zip(_bent_by_loads(model), half):
        entry = {"link": names[i], "deflection_mm": round(1000 * float(bend.max()), 6), "measured_from": where,
                 "stress_mpa": round(float(stress.max()) / 1e6, 6)}
        ok = _judge(model.links[i]["flex"], names[i], entry, float(stress.max()), float(strain.max()),
                    float(deep[stress.max(axis=2) >= stress.max() / 2].max()), warnings)
        small, slender, whole = small and ok[0], slender and ok[1], whole + [ok[2]]
        moved += [(float(bend2.max()), float(bend.max()), "bend"), (float(stress2.max()), float(stress.max()), "stress")]
        out.append(entry)
    worst = [abs(a["hz"] - b["hz"]) / b["hz"] for a, b in list(zip(coarse_modes["modes"], modes["modes"]))[:1]]
    for what in ("bend", "stress"):
        top = max(b for _, b, k in moved if k == what)
        worst += [abs(a - b) / max(b, 0.05 * top) for a, b, k in moved if k == what and top > 1e-12]
    change = round(100 * max(worst, default=0.0), 3)
    if change > _TOL:
        warnings.append(f"Doubling the elements to {len(model.mesh[out and min(model.mesh)]['els'])} per link still moves the answer by {change:.3g} %")
    _press(modes["pressed"], names[modes["link"]], warnings)
    gates = {"elements": change <= _TOL, "small_strain": small, "slender": slender, "no_buckling": True, "within_yield": _all(whole)}
    return {"static": out, "checks": {"change_on_doubling_elements_pct": change, "buckling_load_fraction": round(max(modes["pressed"], 0.0), 4)},
            "gates": gates, "gated": all(v is not False for v in gates.values()), "warnings": warnings}


def _press(part, name, warnings, when=""):
    if part > 0.6:
        warnings.append(f"{name} carries {100 * part:.0f} % of its buckling load{when}. A real bar is never quite straight nor loaded quite in the "
                        "middle, and bends far more than this one: offset the load by what the parts allow and run again")


def _all(held):
    """False if any is, else None (not known) if any is, else True."""
    return False if False in held else None if None in held else True


def _judge(fx, name, entry, stress, strain, deep, warnings, before=0.0):
    """Puts the safety factor on a link's ``entry`` and warns where the beam stops being one. ``deep`` is its depth in the
    plane it bends in, ``before`` its peak stress in a settle_s that the rest leave out. Returns (strain is small, it is
    slender, it stays within its yield: None where none is given)."""
    within = None
    if fx.get("yield"):
        entry.update(yield_mpa=round(fx["yield"] / 1e6, 3), safety_factor=round(fx["yield"] / max(stress, 1e-9), 3))
        within = max(stress, before) <= fx["yield"]
        if stress > fx["yield"]:
            warnings.append(f"{name} is stressed past its yield ({stress / 1e6:.4g} of {fx['yield'] / 1e6:.4g} MPa): the beam "
                            "stays elastic, so its bend after that is too small. Make it thicker or stronger, or lower the load")
        elif not within:
            warnings.append(f"{name} is stressed past its yield ({before / 1e6:.4g} of {fx['yield'] / 1e6:.4g} MPa) within settle_s, which the peaks "
                            "leave out: a real one would be bent for good by then. Ease the start with a table")
    elif max(strain, before / fx["E"]) > _METAL_YIELD and fx["E"] > _METAL_PA:
        within = False
        warnings.append(f"{name} reaches {max(stress, before) / 1e6:.4g} MPa and no yield_mpa was given: at {100 * max(strain, before / fx['E']):.2g} % strain "
                        "nearly every metal has yielded, and the beam stays elastic. Give yield_mpa in flexible, or a material")
    if strain > _SMALL_STRAIN:
        warnings.append(f"{name} is strained by {100 * strain:.2g} %: past 1 % linear elasticity does not hold")
    if fx["length"] < 8 * deep:
        warnings.append(f"{name} is only {fx['length'] / deep:.1f} times as long as it is deep: beam theory leaves out how the load "
                        "spreads near its pins. Check it with fem_solve")
    return strain <= _SMALL_STRAIN, fx["length"] >= 8 * deep, within


def _far_end(model, i):
    """The node of a flexible link furthest from its own joint."""
    s, _ = model.along(i, np.zeros(3))
    m = model.mesh[i]["s"]
    return 0 if s > m[-1] / 2 else len(m) - 1


def _swing(t, y, since):
    """Largest distance of ``y`` (time, 3) from its mean after ``since``."""
    w = t >= since - 1e-12
    return float(np.linalg.norm(y[w] - _sum_mean(y[w], t[w]), axis=1).max()) if w.sum() > 20 else None


def _ring(t, y, since, duration):
    """What is left of the motion ``y`` (time, 3) after ``since``: its mean, amplitude, frequency and decay."""
    w = t >= since - 1e-12
    if w.sum() < 20:
        return None
    t, y = t[w], y[w]
    mean = _sum_mean(y, t)
    z = y - mean
    _, _, vh = np.linalg.svd(z, full_matrices=False)
    a = z @ vh[0]
    size = np.linalg.norm(z, axis=1)
    top = float(size.max())
    cross = np.nonzero(np.diff(np.sign(a)))[0]
    hz = (len(cross) - 1) / (2 * (t[cross[-1]] - t[cross[0]])) if len(cross) > 2 else None
    over = np.nonzero(size > 0.05 * top)[0] if top > 0 else np.array([-1])      # a shaft that only twists does not move its end
    calm = over[-1] + 1 < len(t)
    return {"from_s": round(since, 6), "mean_mm": round(1000 * float(np.linalg.norm(mean)), 6), "amplitude_mm": round(1000 * top, 6),
            "hz": None if hz is None else float(f"{hz:.4g}"),
            "amplitude_at_end_mm": round(1000 * float(size[t >= duration - (duration - since) / 5].max()), 6),
            "settles_to_5pct_s": round(float(t[over[-1] + 1]) - since, 6) if calm else None}


def _sum_mean(y, t):
    return np.trapezoid(y, t, axis=0) / (t[-1] - t[0]) if hasattr(np, "trapezoid") else np.trapz(y, t, axis=0) / (t[-1] - t[0])


def _report(spec, at, r, twin, changes, energy, warnings, zeta, duration, settle, since, samples, worst):
    m, t, d, names, links, keep = r["model"], r["t"], r["d"], at["names"], spec["links"], r["keep"]
    rev = [k == "revolute" for k in m.tree.kind]
    bent = []
    cols, data = ["t_s"], [t]
    for i in range(len(links)):
        if ("q", i) in d:
            cols.append(f"{names[i]}.{'deg' if rev[i] else 'mm'}")
            data.append(np.degrees(d[("q", i)][:, 0]) if rev[i] else 1000 * d[("q", i)][:, 0])
    for k, dr in enumerate(m.drives):
        cols.append(f"{names[dr['link']]}.drive_{'nm' if rev[dr['link']] else 'n'}")
        data.append(r["drives"][k])
    small, slender, whole = True, True, []
    for i, lk in r["links"].items():
        fx, nm, s = links[i]["flex"], names[i], lk["s"]
        st = np.where(keep[:, None, None], lk["stress"], -1.0)
        a, e, side = np.unravel_index(int(np.argmax(st)), st.shape)
        peak = float(st[a, e, side])
        bend = np.where(keep[:, None], lk["bend"], -1.0)
        b_at = np.unravel_index(int(np.argmax(bend)), bend.shape)
        entry = {"link": nm, "peak_stress_mpa": round(peak / 1e6, 6), "stress_at": {
                     "t_s": round(float(t[a]), 6), "along_mm": round(1000 * float(s[e + side]), 3)},
                 "peak_deflection_mm": round(1000 * float(bend[b_at]), 6), "deflection_at": {
                     "t_s": round(float(t[b_at[0]]), 6), "along_mm": round(1000 * float(s[b_at[1]]), 3)},
                 "measured_from": lk["from"], "elements": len(s) - 1}
        deep = float(lk["deep"][keep][lk["stress"][keep].max(axis=2) > peak / 2].max())       # where and when it is worked
        ok = _judge(fx, nm, entry, peak, float(lk["strain"][keep].max()), deep, warnings, float(lk["stress"].max()))
        small, slender, whole = small and ok[0], slender and ok[1], whole + [ok[2]]
        if slides_along(spec, i)[1] == "end":
            # the point of the rod now at the place where the joint is hung: inside the rod if a guide there is meant
            c, half = float(links[i].get("com_m", [0, 0, 0])[fx["axis"]]), fx["length"] / 2
            q = d[("q", i)][:, 0] * np.sign(np.array(links[i].get("joint_axis", [0, 0, 1]), float)[fx["axis"]])
            inside = float(np.max(half - np.abs(-q - c)))
            if inside > 2 * max(fx["cy"], fx["cz"]):
                warnings.append(f"{nm} is taken as carried along by its end, by a carriage. If it slides through a guide that stays where it is, "
                                f"these numbers do not hold: up to {1000 * inside:.4g} mm of it passes the guide. For that put its joint where "
                                "the guide is, set duration_s 0 and give initial_mm for one position at a time")
        cols.append(f"{nm}.stress_mpa")
        data.append(lk["stress"].max(axis=(1, 2)) / 1e6)
        if lk["stray"] is not None:
            far = lk["stray"][:, _far_end(m, i)]
            size = np.linalg.norm(lk["stray"], axis=2)
            entry["peak_departure_mm"] = round(1000 * float(size[keep].max()), 6)
            entry["end_departure_mm"] = round(1000 * float(np.linalg.norm(far[keep], axis=1).max()), 6)
            entry["end_departure_final_mm"] = [round(1000 * float(v), 6) for v in far[-1]]
            if since is not None:
                entry["after_stop"] = _ring(t, far, since, duration)
            for c in range(3):
                cols.append(f"{nm}.end_d{'xyz'[c]}_mm")
                data.append(1000 * far[:, c])
        bent.append(entry)
    if twin is None:
        warnings.append("The rigid mechanism does not move with these joints and drives, so there is no rigid motion to compare with")
    drives = []
    for k, dr in enumerate(m.drives):
        f = r["drives"][k]
        w = np.where(keep, np.abs(f), -1.0)
        drives.append({"link": names[dr["link"]], "peak": round(float(w.max()), 6), "peak_at_s": round(float(t[int(np.argmax(w))]), 6),
                       "rms": round(float(np.sqrt(np.mean(f[keep] ** 2))), 6), "unit": "N*m" if rev[dr["link"]] else "N"})
        if twin is not None:
            drives[-1]["peak_if_rigid"] = round(float(np.abs(_drive_load(twin[0], k, twin[1], twin[2]))[keep].max()), 6)
    joints = []
    for i, nm in enumerate(names):
        j = {"link": nm, "type": m.tree.kind[i]}
        if ("force", i) in d:
            k = sum(("force", q) in d for q in range(i))
            j["peak_reaction_n"], j["peak_bending_moment_nm"] = round(float(r["push"][k].max()), 4), round(float(r["moment"][k].max()), 6)
        if ("q", i) in d:
            u, f = ("deg", 180 / math.pi) if rev[i] else ("mm", 1000.0)
            q, qd = f * d[("q", i)][:, 0], f * d[("qd", i)][:, 0]
            j.update({f"min_{u}": round(float(q.min()), 4), f"max_{u}": round(float(q.max()), 4),
                      f"peak_rate_{u}_s": round(float(np.abs(qd).max()), 4)})
        joints.append(j)
    gap, pins = 0.0, []
    for k, lc in enumerate(m.closures):
        gap = max(gap, float(np.linalg.norm(d[("end", k, 0)] - d[("end", k, 1)], axis=1).max()))
        pins.append({"closure": k, "peak_force_n": round(float(r["push"][k - len(m.closures)].max()), 4)})
    gates = {"elements": None if not changes else changes["elements"] <= _TOL,
             "time_step": None if not changes else changes["time_step"] <= _TOL,
             "reactions": None if not changes else changes["reactions"] <= _TOL,
             "energy_balance": bool(energy <= 1.0), "loops_closed": bool(gap <= 1e-3 * m.tree.size()) if m.closures else None,
             "small_strain": small, "slender": slender, "no_buckling": not worst or worst["growth"] < 1.0,
             "within_yield": _all(whole)}
    if worst and worst["pressed"] >= 1:
        warnings.append(f"{names[worst['link']]} is pressed past its buckling load, up to {worst['pressed']:.3g} times it at t = {worst['t']:.4g} s, from t = "
                        f"{worst['from']:.4g} s on. " + ("A real bar gives way there; this one, perfectly straight, need not show it, so its "
                        "stress and bend mean nothing after that" if worst["growth"] >= 1 else "It is too short a time for it to give way"))
    elif worst:
        _press(worst["pressed"], names[worst["link"]], warnings, f" at t = {worst['t']:.4g} s")
    if gates["reactions"] is False:
        warnings.append(f"Halving the step or doubling the elements still moves a joint or pin reaction by {changes['reactions']:.3g} %: a load "
                        "that strikes at once has no settled peak there. Let it rise over a few ms, or give a smaller dt_s")
    if gates["elements"] is False:
        warnings.append(f"Doubling the elements to {r['n']} per link still moves a peak by {changes['elements']:.3g} %")
    if gates["time_step"] is False:
        warnings.append(f"Halving the step to {r['dt']:.3g} s still moves a peak by {changes['time_step']:.3g} %: a start or stop at speed is a "
                        "shock with no settled size; ease it with a table, or shorten the run")
    if not gates["energy_balance"]:
        warnings.append(f"Energy balance is off by {energy:.2g} %: use a smaller dt_s")
    if gates["loops_closed"] is False:
        warnings.append(f"A loop opened by {1000 * gap:.3g} mm")
    turns = [np.ptp(d[("q", dr["link"])][:, 0]) / (2 * math.pi) for dr in m.drives if rev[dr["link"]]]
    if turns and max(turns) >= 2 and all(isinstance(dr["law"], (int, float)) for dr in m.drives):
        mid = settle + (duration - settle) / 2
        for i, lk in r["links"].items():
            s = lk["stress"].max(axis=(1, 2))
            one, two = s[keep & (t <= mid)].max(), s[t > mid].max()
            if one > 1.1 * two:
                warnings.append(f"{names[i]} is still ringing from the start: its peak stress in the first half is {one / two:.2f} times that "
                                "in the second. For the steady value run longer and set settle_s")
    k = max(min(int(samples), len(t) - 1), 1)
    pick = sorted({round(j * (len(t) - 1) / k) for j in range(k + 1)})
    return {"links": bent, "drives": drives, "joints": joints, "closures": pins, "damping_ratio": zeta,
            "checks": {"energy_balance_pct": round(float(energy), 4), "max_closure_gap_mm": round(1000 * gap, 9), "dt_s": r["dt"],
                       **({"change_on_doubling_elements_pct": changes["elements"], "change_on_halving_step_pct": changes["time_step"],
                           "change_of_reactions_pct": changes["reactions"]} if changes else {}),
                       "buckling_load_fraction": round(max(worst["pressed"], 0.0), 4) if worst else None},
            "gates": gates, "gated": all(v is not False for v in gates.values()) and bool(changes),
            "series": {"columns": cols, "rows": [[float(f"{c[j]:.7g}") for c in data] for j in pick]}, "warnings": warnings}
