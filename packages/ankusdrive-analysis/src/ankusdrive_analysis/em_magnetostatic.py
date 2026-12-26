"""Nonlinear magnetostatics on NGSolve: coils, saturating iron, permanent magnets, in open space.

Vector potential A in curved second- or third-order Nedelec elements, B = curl A.
Units inside are mm, A and tesla, so forces come out in mN and energies in uJ.

* **Open space is exact.** The solids sit in an air ball. A second ball stands for everything
  outside it, mapped by the Kelvin transform r -> R^2/r, and shares its surface field, so no
  boundary cuts the field off.
* **Coils** are stranded: |J| = turns * I / cross-section. The direction comes from the solid
  itself: the harmonic field that runs round its opening, made uniform, then divergence-free
  again. The current is scaled by the exact flux through every cross-section.
* **Iron** is Newton's method on the convex field energy with a line search, so it cannot run away.
* **Force** is virtual work spread over all the air between a body and its neighbours (an eggshell
  with the harmonic weight), not a stress integral on one layer of faces. Weighting the half
  near the body and the half away from it gives two answers that agree only if the field in
  between is resolved. For a coil the integral of J x B is a third.
"""
from __future__ import annotations

import math

import numpy as np

from . import bh_curves as _bh
from . import ngs_geometry as _geo
from . import plausibility as _pl

NU_0 = 1.0 / (4.0e-7 * math.pi * 1e3)       # A/(mm T)
_MAX_DOF = 600_000
_FINE = 9000            # elements up to which third order is affordable; beyond, second
_SHAPE = 0.05           # flattest element allowed; the poor ones get refined anyway
_FEW = 1200             # a first mesh has more than this: it costs a second
_SATURATED = 0.05       # share of an iron body that may be past saturation: a sharp corner is, a limb is not
_SAFETY = 2.0           # error left over last move: between 0.4 and 2.3 on the problems with a known answer


def _dx(order, where=None):
    """The volume integral, with one quadrature rule for every term. J is divergence-free, and
    Newton's residual zero, only to the rule they were made with; what is left over is a gradient
    that the gauge term blows up into the flux linkage."""
    import ngsolve as ng
    return ng.dx(definedon=where, intrules=_rules(2 * order + 2))


def _rules(order):
    """One quadrature rule per element shape: tetrahedra, and what the layers at sharp edges are made of."""
    import ngsolve as ng
    return {t: ng.IntegrationRule(t, order) for t in (ng.TET, ng.PRISM, ng.HEX, ng.PYRAMID)}


class _Material:
    """H(B) of one body, as NGSolve expressions of the flux density."""

    def __init__(self, body):
        import ngsolve as ng
        self.kind = body["kind"]
        self.nu = NU_0 / body.get("mu_r", 1.0)
        self.br = ng.CF(tuple(body["br_t"])) if self.kind == "magnet" else None
        self.curve = None
        if body.get("bh"):
            pts = body["bh"]
            h, b = [p[0] / 1e3 for p in pts], [p[1] for p in pts]
            h.append(h[-1] + 1e3 * NU_0)              # saturated: dB/dH = mu0 for the next 1000 T
            b.append(b[-1] + 1e3)
            self.curve = ng.BSpline(2, [0.0] + b, h)
            self.slope, self.energy = self.curve.Differentiate(), self.curve.Integrate()

    def field(self, b, size):
        """H at flux density ``b`` of magnitude ``size``."""
        if self.curve is not None:
            return self.curve(size) / size * b
        return self.nu * (b - self.br if self.br is not None else b)

    def tangent(self, b, size):
        """(nu across B, extra nu along B): dH = nu dB + extra (b.dB) b / size^2."""
        if self.curve is None:
            return self.nu, 0.0
        across = self.curve(size) / size
        return across, self.slope(size) - across

    def density(self, b, size):
        """Energy to magnetise from H-free: integral of H dB (uJ/mm3)."""
        import ngsolve as ng
        if self.curve is not None:
            return self.energy(size)
        d = b - self.br if self.br is not None else b
        return 0.5 * self.nu * ng.InnerProduct(d, d)


def _filament(coil):
    """The field of a closed line threading the coil's opening, times 2 pi: curl-free in the coil
    and with circulation 2 pi round the line. A straight axis for a wound ring; for a toroidal
    winding a polygon inside it."""
    import ngsolve as ng
    from ngsolve import x, y, z
    r = ng.CF((x, y, z))

    def cross(a, b):
        return ng.CF((a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]))
    if not coil.get("polygon"):
        axis, at = coil["axis"], ng.CF(tuple(coil["center"]))
        t = cross(axis, r - at)
        return t / ng.InnerProduct(t, t)
    total = ng.CF((0, 0, 0))
    pts = coil["polygon"]
    for p, q in zip(pts, pts[1:] + pts[:1]):          # Biot-Savart of a straight segment
        a, b = r - ng.CF(tuple(p)), r - ng.CF(tuple(q))
        la, lb = ng.Norm(a), ng.Norm(b)
        total += 0.5 * (la + lb) / (la * lb * (la * lb + ng.InnerProduct(a, b))) * cross(a, b)
    return total.Compile()


def _winding(mesh, coil, order):
    """Current density of the coil at one ampere-turn (1/mm2), and its cross-section in mm2."""
    import ngsolve as ng
    name = coil["name"]
    region = mesh.Materials(name)
    dx = _dx(order, name)
    t0 = _filament(coil)
    h1 = ng.H1(mesh, order=order + 1, definedon=region)
    u, v = h1.TnT()
    k = ng.BilinearForm(ng.grad(u) * ng.grad(v) * dx + 1e-9 / _volume(mesh, name) ** (2 / 3) * u * v * dx,
                        symmetric=True).Assemble()
    inv = k.mat.Inverse(h1.FreeDofs(), inverse="sparsecholesky")

    def solenoidal(w):
        gf = ng.GridFunction(h1)
        f = ng.LinearForm(-ng.InnerProduct(w, ng.grad(v)) * dx).Assemble()
        gf.vec.data = inv * f.vec
        return w + ng.grad(gf)
    j0 = solenoidal(t0)
    size2 = ng.InnerProduct(j0, j0)
    whole = ng.Integrate(ng.InnerProduct(t0, t0) * dx, mesh)
    if ng.Integrate(size2 * dx, mesh) < 1e-2 * whole:
        raise ValueError(f"coil {name!r}: the current has no closed path round "
                         + ("the ring" if coil.get("polygon") else "the axis")
                         + ". A coil is a solid with an opening (a ring, a racetrack), its axis passing through it")
    j = solenoidal(j0 / ng.sqrt(size2 + 1e-30))
    # the flux of j through each cross-section, averaged round the loop: exact for div j = 0
    turns = ng.Integrate(ng.InnerProduct(j, t0) * dx, mesh) / (2 * math.pi)
    return j / turns, abs(turns)


def _volume(mesh, name):
    import ngsolve as ng
    return ng.Integrate(ng.CF(1), mesh, definedon=mesh.Materials(name))


def _world(shape, spec, base, factor, radius):
    """The solids in their air ball, and beside it the ball that stands for everything outside."""
    from netgen.meshing import IdentificationType
    from netgen.occ import Compound, Glue, Pnt, Sphere, gp_Trsf, gp_Vec
    c = spec["center"]
    for s in shape.solids:
        s.maxh = base[s.name] / factor
    ball = Sphere(Pnt(*c), radius)
    air = ball - shape
    air.solids.name = "air"
    inner = Glue([air, *shape.solids])
    outer = Sphere(Pnt(c[0] + 3 * radius, c[1], c[2]), radius)
    outer.solids.name = "far"
    skin = [f for f in inner.faces if abs(f.mass / (4 * math.pi * radius ** 2) - 1) < 1e-6]
    if len(skin) != 1:
        raise RuntimeError("the air ball lost its surface")
    skin[0].name = "skin"
    skin[0].Identify(outer.faces[0], "kelvin", IdentificationType.PERIODIC, gp_Trsf.Translation(gp_Vec(3 * radius, 0, 0)))
    # coarser than this Netgen often fails to pair the two spheres ("unused hash-value")
    return Compound([inner, outer]), radius / 3.0 / math.sqrt(factor), 0.4, [(p, h / factor) for p, h in spec["_gaps"]]


def _open_field(mesh, mats, j, b_now, size, names, order, points):
    """What the bodies make at ``points`` in endless empty space (T), summed over their magnetisation
    and current; and True where a point is clear of every element, so that the sum holds.

    Uses the field inside the bodies only, so it is a second answer beside the field at the point
    itself, better far away and worse where strong sources cancel."""
    import ngsolve as ng
    region = mesh.Materials("|".join(names))
    jac = ng.Det(ng.specialcf.JacobianMatrix(3))
    m = mesh.MaterialCF({n: NU_0 * b_now - k.field(b_now, size) for n, k in mats.items()}, default=ng.CF((0, 0, 0)))
    all_ = ng.CF((ng.x, ng.y, ng.z, jac, *(m[i] for i in range(3)), *(j[i] for i in range(3)))).Compile()

    def sources(rows, rule):
        vol = rows[..., 3] * np.array(rule.weights)
        return rows[..., :3], rows[..., 4:7] * vol[..., None], rows[..., 7:10] * vol[..., None], vol.sum(axis=-1)

    def field(p, at, mom, cur):
        r = p - at
        d = np.linalg.norm(r, axis=-1)[..., None]
        return (3.0 * (mom * r).sum(axis=-1)[..., None] * r / d ** 5 - mom / d ** 3 + np.cross(cur, r) / d ** 3).sum(axis=-2)
    coarse, fine = ng.IntegrationRule(ng.TET, 2 * order), ng.IntegrationRule(ng.TET, 20)
    rows = np.asarray(all_(mesh.MapToAllElements({ng.TET: coarse}, region)))
    at, mom, cur, vol = sources(rows.reshape(-1, len(coarse.weights), 10), coarse)
    middle, h = at.mean(axis=1), (8.5 * vol) ** (1 / 3)
    numbers = [e for e in mesh.Elements(ng.VOL) if e.mat in names]
    close, out, clear = {}, [], []
    for p in np.asarray(points, dtype=float):
        near = np.nonzero(np.linalg.norm(p - middle, axis=1) < 3.0 * h)[0]
        far = np.ones(len(h), dtype=bool)
        far[near] = False
        total, ok = field(p, at[far].reshape(-1, 3), mom[far].reshape(-1, 3), cur[far].reshape(-1, 3)), True
        for i in near:                  # the kernel is steep there: many more points
            if i not in close:
                close[i] = sources(np.asarray(all_(mesh.GetTrafo(numbers[i])(fine))), fine)
            q, mq, cq, _v = close[i]
            ok = ok and np.linalg.norm(p - q, axis=1).min() > 0.1 * h[i]
            total = total + field(p, q, mq, cq)
        out.append(total / (4.0 * math.pi * NU_0))
        clear.append(bool(ok))
    return np.array(out), np.array(clear)


def _boundary_field(points, miss):
    """The uniform field and gradient that best explain ``miss``, seen on a ball's surface: what a
    boundary in the wrong place would add to the field inside. The rest is the coarse mesh there,
    which averages out."""
    n = np.asarray(points)
    fit, *_ = np.linalg.lstsq(np.hstack([np.ones((len(n), 1)), n]), miss, rcond=None)
    return float(np.linalg.norm(fit[0]) + np.linalg.norm(fit[1:], 2))


def _solve(mesh, spec, radius, order, start=None):
    """One nonlinear solve on ``mesh``; the numbers it gives. ``start``: the last mesh's solution."""
    import ngsolve as ng
    from ngsolve import x, y, z
    from ngsolve.krylovspace import CGSolver
    c, bodies = spec["center"], spec["bodies"]
    names = {b["name"] for b in bodies}
    fes = ng.Periodic(ng.HCurl(mesh, order=order, nograds=True))
    info = {"elements": mesh.ne, "dof": fes.ndof, "order": order}
    if fes.ndof > _MAX_DOF:
        return None, info
    u, v = fes.TnT()
    gf, dw = ng.GridFunction(fes), ng.GridFunction(fes)
    b0 = ng.CF(tuple(spec.get("applied_field_t") or (0.0, 0.0, 0.0)))
    applied = any(spec.get("applied_field_t") or ())
    r2 = ((x - c[0] - 3 * radius) ** 2 + (y - c[1]) ** 2 + (z - c[2]) ** 2) / radius ** 2
    mats = {b["name"]: _Material(b) for b in bodies if b["kind"] != "coil"}
    b_now = b0 + ng.curl(gf)
    size = ng.sqrt(ng.InnerProduct(b_now, b_now) + 1e-20)

    def per_body(make, default, far):
        return mesh.MaterialCF({**{n: make(m) for n, m in mats.items()}, "far": far}, default=default)
    # H less the applied field's, which the open space outside carries unchanged
    zero = ng.CF((0, 0, 0))
    h_now = per_body(lambda m: m.field(b_now, size), NU_0 * b_now, zero)
    h_cut = h_now - mesh.MaterialCF({"far": zero}, default=NU_0 * b0) + mesh.MaterialCF(
        {"far": NU_0 * r2 * ng.curl(gf)}, default=zero)
    density = per_body(lambda m: m.density(b_now, size), 0.5 * NU_0 * ng.InnerProduct(b_now, b_now),
                       0.5 * NU_0 * r2 * ng.InnerProduct(ng.curl(gf), ng.curl(gf)))
    across = per_body(lambda m: m.tangent(b_now, size)[0], NU_0, NU_0 * r2).Compile()
    along = per_body(lambda m: ng.CF(m.tangent(b_now, size)[1]), 0.0, 0.0).Compile()
    unit = (b_now / size).Compile()
    coils = [b for b in bodies if b["kind"] == "coil"]
    wind = {b["name"]: _winding(mesh, b, order) for b in coils}
    j = mesh.MaterialCF({b["name"]: b["turns"] * b["current_a"] * wind[b["name"]][0] for b in coils}, default=zero) \
        if coils else zero
    dx = _dx(order)
    per_amp = {b["name"]: ng.LinearForm(b["turns"] * ng.InnerProduct(wind[b["name"]][0], v)
                                        * _dx(order, b["name"])).Assemble().vec for b in coils}
    load = gf.vec.CreateVector()
    load[:] = 0.0
    for b in coils:
        load.data += b["current_a"] * per_amp[b["name"]]

    def potential():
        """The convex functional Newton descends."""
        total = ng.Integrate(density * dx, mesh)
        if applied:
            total -= NU_0 * ng.Integrate(ng.InnerProduct(b0, ng.curl(gf)) * _dx(order, "|".join(names | {"air"})), mesh)
        return total - ng.InnerProduct(load, gf.vec)

    a = ng.BilinearForm(fes, symmetric=True, condense=True)
    a += across * ng.curl(u) * ng.curl(v) * dx
    for n, m in mats.items():
        if m.curve is not None:
            a += along * (unit * ng.curl(u)) * (unit * ng.curl(v)) * _dx(order, n)
    gauge = 1e-7 * NU_0 / radius ** 2                 # fixes the gradient part of A, which B does not see
    a += gauge * u * v * dx
    pre = ng.Preconditioner(a, "bddc")
    residual = ng.LinearForm(ng.InnerProduct(h_cut, ng.curl(v)) * dx + gauge * gf * v * dx)
    free = ng.Projector(fes.FreeDofs(True), True)

    def solve(rhs, sol, tol=1e-8, a=a, pre=pre):
        r = rhs.CreateVector()
        r.data = rhs + a.harmonic_extension_trans * rhs
        cg = CGSolver(a.mat, pre.mat, tol=tol, maxiter=600, printrates=False)
        r1 = rhs.CreateVector()
        r1.data = free * r
        sol.data = cg * r1
        sol.data += a.harmonic_extension * sol
        sol.data += a.inner_solve * r
        return cg.iterations

    curves = [n for n, m in mats.items() if m.curve is not None]
    if start is not None and curves:
        # From the permeability of the last mesh's field: one linear solve. The potential itself does not
        # carry over, since it holds gradients that this space leaves out.
        was = ng.GridFunction(ng.VectorL2(mesh, order=order - 1, definedon=mesh.Materials("|".join(curves))))
        was.Set(b0 + ng.curl(start), definedon=mesh.Materials("|".join(curves)))
        b_was = ng.sqrt(ng.InnerProduct(was, was) + 1e-20)
        secant = per_body(lambda m: m.tangent(was, b_was)[0], NU_0, NU_0 * r2).Compile()
        a_1 = ng.BilinearForm(fes, symmetric=True, condense=True)
        a_1 += secant * ng.curl(u) * ng.curl(v) * dx + gauge * u * v * dx
        pre_1 = ng.Preconditioner(a_1, "bddc")
        a_1.Assemble()
        rhs = gf.vec.CreateVector()
        rhs.data = load
        if applied or any(m.br is not None for m in mats.values()):
            own = per_body(lambda m: secant * (b0 - m.br if m.br is not None else b0), NU_0 * b0, zero) - mesh.MaterialCF(
                {"far": zero}, default=NU_0 * b0)
            rhs.data -= ng.LinearForm(ng.InnerProduct(own, ng.curl(v)) * dx).Assemble().vec
        solve(rhs, gf.vec, 1e-3, a_1, pre_1)
        first = max(ng.InnerProduct(rhs, gf.vec), 1e-300)
    else:
        first = None
    linear = not any(b.get("bh") for b in bodies)
    left, before, its = 1.0, math.inf, 0
    for steps in range(60):
        a.Assemble()
        residual.Assemble()
        rhs = gf.vec.CreateVector()
        rhs.data = load - residual.vec
        its = max(its, solve(rhs, dw.vec, 1e-9 if linear else min(1e-3, 1e-8 / max(left, 1e-8))))
        drop = ng.InnerProduct(rhs, dw.vec)
        if first is None:
            first = max(drop, 1e-300)
        old = potential()
        left = math.sqrt(max(drop, 0.0) / first)
        if left < 1e-6 or (left < 1e-5 and drop > 0.3 * before):
            break
        before = drop
        t, start = 1.0, gf.vec.CreateVector()
        start.data = gf.vec
        while True:
            gf.vec.data = start + t * dw.vec
            if potential() <= old - 1e-4 * t * drop + 1e-12 * abs(old) or t < 1e-6:
                break
            t *= 0.5
    info.update(newton_steps=steps, cg_iterations=its)

    # --- answers --------------------------------------------------------------------------
    out = {"residual": left, "bodies": {}, "coils": {}}
    inner = "|".join(sorted(names | {"air"}))
    h_all = per_body(lambda m: m.field(b_now, size), NU_0 * b_now, NU_0 * r2 * ng.curl(gf))
    b_all = mesh.MaterialCF({"far": ng.curl(gf)}, default=b_now)
    if not applied:
        w = ng.Integrate(density * dx, mesh)
        hb = ng.Integrate(ng.InnerProduct(h_all, b_all) * dx, mesh)
        out.update(energy_j=1e-6 * w, coenergy_j=1e-6 * (hb - w), hb_j=1e-6 * hb)
    # where the field is poor: H as it comes against H made tangentially continuous
    smooth = ng.GridFunction(ng.HCurl(mesh, order=order - 1))
    smooth.Set(h_all)
    miss = h_all - smooth
    info["_poor"] = _geo.worst_elements(mesh, ng.Integrate(
        ng.InnerProduct(miss, miss) / across, mesh, order=2 * order, element_wise=True).NumPy())
    a_all = gf + 0.5 * ng.CF((b0[1] * (z - c[2]) - b0[2] * (y - c[1]), b0[2] * (x - c[0]) - b0[0] * (z - c[2]),
                              b0[0] * (y - c[1]) - b0[1] * (x - c[0])))
    linkage, matrix = {}, {}
    for b in coils:
        n = b["name"]
        linkage[n] = 1e-6 * b["turns"] * ng.Integrate(ng.InnerProduct(wind[n][0], a_all) * _dx(order, n), mesh)
        solve(per_amp[n], dw.vec)
        matrix[n] = {m["name"]: 1e-6 * ng.InnerProduct(per_amp[m["name"]], dw.vec) for m in coils}
        push = ng.CF((j[1] * b_now[2] - j[2] * b_now[1], j[2] * b_now[0] - j[0] * b_now[2], j[0] * b_now[1] - j[1] * b_now[0]))
        out["coils"][n] = {"flux_linkage_wb": linkage[n], "copper_area_mm2": wind[n][1], "jxb_force_n": [
            1e-3 * f for f in ng.Integrate(push, mesh, definedon=mesh.Materials(n), order=2 * order + 2)]}
    out["inductance_h"] = matrix
    for b in bodies:
        n, where = b["name"], mesh.Materials(b["name"])
        vol = _volume(mesh, n)
        mean = [v / vol for v in ng.Integrate(b_now, mesh, definedon=where)]
        pts = mesh.MapToAllElements(_rules(2), where)
        mags = np.sort(size(pts).flatten())
        out["bodies"][n] = {"b_mean_t": mean, "b_peak_t": float(mags[int(0.995 * (len(mags) - 1))]),
                            "b_mean_abs_t": ng.Integrate(size, mesh, definedon=where) / vol}
        if b["kind"] == "iron" and not b.get("bh"):
            over = ng.IfPos(size - min(_bh.saturation_t(b["mu_r"]), 1e6), 1.0, 0.0)
            out["bodies"][n]["saturated_share"] = ng.Integrate(over, mesh, definedon=where, order=2 * order) / vol
        if b["kind"] == "magnet":
            br = math.sqrt(sum(t * t for t in b["br_t"]))
            d = ng.CF(tuple(t / br for t in b["br_t"]))
            hd = 1e3 * (ng.InnerProduct(h_all, d))(pts).flatten()
            out["bodies"][n]["h_demag_a_m"] = float(-np.sort(hd)[int(0.005 * (len(hd) - 1))])

    # --- force: virtual work with a harmonic weight -------------------------------------------
    stress = NU_0 * (ng.OuterProduct(b_now, b_now) - 0.5 * ng.InnerProduct(b_now, b_now) * ng.Id(3))
    air = mesh.Materials("air")
    h1 = ng.H1(mesh, order=order, definedon=mesh.Materials(inner))
    p, q = h1.TnT()
    in_air = h1.GetDofs(air)
    fixed = h1.GetDofs(mesh.Materials("|".join(sorted(names)))) | h1.GetDofs(mesh.Boundaries("skin"))
    k = ng.BilinearForm(ng.grad(p) * ng.grad(q) * ng.dx("air")).Assemble()
    inv = k.mat.Inverse(in_air & ~fixed, inverse="sparsecholesky") if spec["groups"] else None
    out["forces"] = []
    for g in spec["groups"]:
        th = ng.GridFunction(h1)
        th.vec[:] = 0.0
        on = h1.GetDofs(mesh.Materials("|".join(g["bodies"])))
        one = ng.GridFunction(h1)
        one.Set(ng.CF(1), definedon=mesh.Materials("|".join(g["bodies"])))
        th.vec.data = ng.Projector(on, True) * one.vec
        th.vec.data -= inv @ k.mat * th.vec
        pull = -stress * ng.grad(th)
        arm = ng.CF((x, y, z)) - ng.CF(tuple(g["about"]))
        turn = ng.CF((arm[1] * pull[2] - arm[2] * pull[1], arm[2] * pull[0] - arm[0] * pull[2],
                      arm[0] * pull[1] - arm[1] * pull[0]))
        both = [pull[i] for i in range(3)] + [turn[i] for i in range(3)]
        cf = ng.CF(tuple(2 * th * f for f in both) + tuple(2 * (1 - th) * f for f in both) + (ng.Norm(pull), ng.Norm(turn))).Compile()
        val = np.array(ng.Integrate(cf, mesh, definedon=air, order=2 * order))
        near, far, gross = val[:6], val[6:12], float(val[12])
        mean, half = 0.5e-3 * (near + far), 0.5e-3 * np.abs(near - far)
        row = {"force_n": mean[:3].tolist(), "torque": (1e-3 * mean[3:]).tolist(), "gross_n": 1e-3 * gross,
               "spread_n": float(np.linalg.norm(half[:3])), "spread_nm": float(1e-3 * np.linalg.norm(half[3:])),
               "gross_nm": 1e-6 * float(val[13])}
        if all(b in out["coils"] for b in g["bodies"]):
            row["lorentz_n"] = [sum(out["coils"][b]["jxb_force_n"][i] for b in g["bodies"]) for i in range(3)]
        out["forces"].append(row)

    pts = spec.get("probes") or []
    out["cell_mm"] = []
    if pts:
        val = np.array(b_now(mesh(*(np.array(c, dtype=float) for c in zip(*pts))))).reshape(len(pts), 3)
        out["probes"] = val.tolist()
        cells = [mesh[ng.ElementId(ng.VOL, mesh(*p).nr)] for p in pts]
        out["cell_mm"] = [float(np.linalg.norm(np.ptp([mesh[k].point for k in e.vertices], axis=0))) / 1.7 for e in cells]
    # The same field from its sources: at the probes that stand clear, and round the ball's surface
    k = np.arange(100) + 0.5
    up, turn = 1 - k / 50, math.pi * (1 + math.sqrt(5)) * k
    ball = np.stack([np.sqrt(1 - up ** 2) * np.cos(turn), np.sqrt(1 - up ** 2) * np.sin(turn), up], axis=1)
    edge = np.array(c) + 0.97 * radius * ball
    far, clear = _open_field(mesh, mats, j, b_now, size, names, order, [*pts, *edge])
    out["summed"] = [(v + np.array(spec.get("applied_field_t") or (0, 0, 0))).tolist() if ok else None
                     for v, ok in zip(far[:len(pts)], clear)]
    here = np.array(b_all(mesh(*edge.T))).reshape(-1, 3) - np.array(spec.get("applied_field_t") or (0, 0, 0))
    out["boundary_t"] = _boundary_field(ball, here - far[len(pts):])
    out["b_ref_t"] = max(b["b_mean_abs_t"] for b in out["bodies"].values())
    out["fluxes"] = []
    for loop in spec.get("loops") or []:              # Stokes: the flux of curl A is A round the edge
        at, dl = np.array(loop["points"]), np.array(loop["dl"])
        val = np.array(a_all(mesh(at[:, 0], at[:, 1], at[:, 2]))).reshape(-1, 3)
        out["fluxes"].append(1e-6 * float((val * dl).sum()))
        out.setdefault("flux_gross", []).append(1e-6 * float(np.abs((val * dl).sum(axis=1)).sum()))
    info["_field"] = gf
    return out, info


def _narrow_gaps(shape, bodies, base):
    """[(point, element size)] where a body faces another across a narrow gap. Between iron or
    magnets the field in the gap decides the force: elements of about the gap's width, down to
    a third of the body's own. At a coil the field is smooth, and only the facets of two close
    curved walls must not touch."""
    from netgen.meshing import MeshingStep
    from netgen.occ import Compound, OCCGeometry, Pnt, Vertex
    coils = {b["name"] for b in bodies if b["kind"] == "coil"}
    parts = {}
    for s in shape.solids:
        parts.setdefault(s.name, []).append(s)
    out = []
    for name, solids in parts.items():
        for wound in (False, True):
            others = [s for n, ss in parts.items() if n != name and (n in coils) == wound for s in ss]
            if not others:
                continue
            rest, smooth = Compound(others), wound or name in coils
            for s in solids:
                own = base[name]
                if s.Distance(rest) > own:
                    continue
                skin = OCCGeometry(s).GenerateMesh(maxh=own / 2, perfstepsend=MeshingStep.MESHSURFACE)
                for p in skin.Points():
                    p = tuple(p)
                    gap = Vertex(Pnt(*p)).Distance(rest)
                    h = max(2.0 * gap, 2.0 * math.sqrt(gap * own) if smooth else own / 3.0)
                    if gap > 1e-6 and h < 0.9 * own:
                        out.append((p, h))
    return out


def _probe(i, now, last):
    """(field at probe ``i``, its last move, how far it may be off). Of the field at the point and
    the sum over the sources, the one that moved less counts; where they differ by more than the
    other's own move explains, that difference is the error."""
    ways = [(d["probes"][i], e["probes"][i]) for d, e in [(now, last)]]
    if now["summed"][i] is not None and last["summed"][i] is not None:
        ways.append((now["summed"][i], last["summed"][i]))
    ways.sort(key=lambda w: math.dist(*w))
    move = [math.dist(*w) for w in ways]
    err = max(_SAFETY * move[0], 1e-4 * math.hypot(*ways[0][0]))
    if len(ways) > 1:
        err = max(err, math.dist(ways[0][0], ways[1][0]) - _SAFETY * move[1])
    return ways[0][0], move[0], err


def _verdict(value, err, limit, scale):
    """'ok'; 'zero' for a value lost in an error that is itself small on the model's ``scale``
    (between two like poles the field is nothing, and no mesh gives it to 1 %); else 'bad'."""
    if err <= limit * value:
        return "ok"
    return "zero" if err >= 0.3 * value and err <= 0.05 * limit * scale else "bad"


def _loose(name):
    """Force and torque come from the square of the field: they are held to twice the tolerance."""
    return 2.0 if name.startswith(("force", "torque")) else 1.0


def run(spec: dict) -> dict:
    """Solve ``spec``: {brep, solids (ngs_geometry.load), center, radius (of a ball round the solids
    and probes), bodies [{name, kind coil|iron|magnet, ...}], groups [{bodies, about}], forces_asked
    (False: every body, unasked), probes, loops [{points, dl}], applied_field_t, tolerance, mesh_mm}.
    Material laws: iron bh [[H A/m, B T]] or mu_r; magnet br_t (vector), mu_r; coil turns,
    current_a, axis + center or polygon."""
    import ngsolve as ng
    ng.SetNumThreads(_geo.threads())
    shape = _geo.load(spec["brep"], spec["solids"])
    base = {}
    coils = {b["name"] for b in spec["bodies"] if b["kind"] == "coil"}
    for s in shape.solids:              # a coil is as smooth as the air round it: larger elements do
        h = _geo.size_of(s, 0.35 if s.name in coils else 0.6)
        # a sheet does with flat elements: about a thousand on it, not one across its thickness
        h = max(h, math.sqrt(sum(f.mass for f in s.faces)) / 20)
        base[s.name] = spec.get("mesh_mm") or min(base.get(s.name, 1e300), h)
    spec["_gaps"] = _narrow_gaps(shape, spec["bodies"], base)

    r1 = 1.4 * spec["radius"]
    mesher = _geo.Mesher(lambda factor: _world(shape, spec, base, factor, r1), _SHAPE)
    field = None

    def solve(mesh, f, form):
        nonlocal field
        with ng.TaskManager():
            out, info = _solve(mesh, spec, r1, order, field)
        info.update(element_shape=form, refinement=f)
        field = info.pop("_field", None)
        mesher.focus += [q for q in info.pop("_poor", []) if math.dist(q[0], spec["center"]) < r1]
        return out, info
    order = 3
    mesh, f, form = mesher.mesh(order + 1, 1.0, _FEW)
    if mesh.ne > _FINE:
        order = 2
        mesh.Curve(order + 1)
        form = _geo.element_shape(mesh, _SHAPE)[0]
        if form < _SHAPE:
            mesh, f, form = mesher.mesh(order + 1, f, 0)
    now, info = solve(mesh, f, form)
    if now is None:
        raise ValueError(f"the coarsest mesh already needs {info['dof']} unknowns; give a larger mesh_mm or leave out "
                         "small features that carry no flux")
    history, out = [info], None
    for level in range(6):              # each mesh is finer where the one before did badly
        if level > 2 and info["dof"] > _MAX_DOF / 4:
            break
        mesh, f, form = mesher.mesh(order + 1, 1.1 * f, history[-1]["elements"])
        nxt, info = solve(mesh, f, form)
        if nxt is None:
            break
        history.append(info)
        out = _report(spec, nxt, now, history, r1)
        now = nxt
        if all(g["pass"] for g in out["gates"].values()):
            break
        # the energy's error decides where the mesh gets finer; a probe it leaves out asks for itself
        mesher.focus += [(p, 0.5 * h) for p, h, q in zip(spec["probes"], now["cell_mm"], out.get("probes", []))
                         if q["uncertainty_t"] > spec["tolerance"] * q["b_abs_t"]]
    if out is None:
        raise ValueError(f"a second, finer mesh needs {info['dof']} unknowns, more than {_MAX_DOF}: nothing would check "
                         "the answer. Give a larger mesh_mm or leave out small features that carry no flux")
    return out


def _report(spec, now, last, history, radius):
    """The answers of the finest solve ``now``, judged against the one before it."""
    tol, bodies, notes = spec["tolerance"], spec["bodies"], []
    checks = []                         # (name, size, last move, possible error, scale it is zero on)
    for key in ("energy_j", "coenergy_j"):
        if key in now and abs(now[key]) > 1e-15:
            move = abs(now[key] - last[key])
            checks.append((key, abs(now[key]), move, _SAFETY * move, 0.0))
    link = {n: c["flux_linkage_wb"] for n, c in now["coils"].items()}
    for n, v in link.items():
        move = abs(v - last["coils"][n]["flux_linkage_wb"])
        checks.append((f"flux_linkage {n}", abs(v), move, _SAFETY * move, max(map(abs, link.values()))))
    probes = [_probe(i, now, last) for i in range(len(spec["probes"]))]
    top_b = max([now["b_ref_t"], *(math.hypot(*b) for b, _m, _e in probes)])
    for i, (b, move, err) in enumerate(probes):
        checks.append((f"probe {i + 1}", math.hypot(*b), move, err, top_b))
    for i, v in enumerate(now["fluxes"]):
        move = abs(v - last["fluxes"][i])
        checks.append((f"flux {i + 1}", abs(v), move, _SAFETY * move, now["flux_gross"][i]))

    # Forces nobody asked for by name count only when they are of a size to matter
    asked, forces, two_ways, unsettled = spec["forces_asked"], [], [], []
    top_f = max((math.hypot(*f["force_n"]) for f in now["forces"]), default=0.0)
    top_g = max((f["gross_n"] for f in now["forces"]), default=0.0)     # the pull at work anywhere, before it cancels
    alone = len(spec["groups"]) == 1 and len(spec["groups"][0]["bodies"]) == len(bodies) and not any(spec.get("applied_field_t") or ())
    minor = {f"{k} {i + 1}" for k in ("force", "torque") for i in range(len(forces) + 1) if alone}      # nothing to pull on it: zero
    for i, (g, f, old) in enumerate(zip(spec["groups"], now["forces"], last["forces"])):
        names = ", ".join(g["bodies"])
        size, turn = math.hypot(*f["force_n"]), math.hypot(*f["torque"])
        move, spin = math.dist(f["force_n"], old["force_n"]), math.dist(f["torque"], old["torque"])
        ways = max(f["spread_n"], math.dist(f["lorentz_n"], f["force_n"]) if "lorentz_n" in f else 0.0)
        err, err_t = max(ways, _SAFETY * move), max(f["spread_nm"], _SAFETY * spin)
        forces.append({"bodies": g["bodies"], "force_n": f["force_n"], "torque_nm": f["torque"], "about_mm": g["about"],
                       "uncertainty_n": err, "uncertainty_nm": err_t})
        checks.append((f"force {i + 1}", size, move, _SAFETY * move, 2 * f["gross_n"]))
        checks.append((f"torque {i + 1}", turn, spin, _SAFETY * spin, 2 * f["gross_nm"]))
        if alone or (not asked and size < 0.05 * max(top_f, top_g)):
            minor.add(f"force {i + 1}")
        elif _verdict(size, ways, 2 * tol, f["gross_n"]) == "bad":
            two_ways.append(names)
        seen = _verdict(size, err, 2 * tol, f["gross_n"])
        if not alone and (seen == "zero" or (seen == "bad" and f"force {i + 1}" in minor)):     # else a gate says it
            unsettled.append(f"the force on {names} is only good to {err:.2g} N ({100 * err / max(size, 1e-300):.2g} %)"
                             if err < 0.3 * size else f"the force on {names} cannot be told from zero: {size:.2g} N, give or take {err:.2g}")
        # a small torque left of large ones is common beside a pull; say so, but do not fail the pull for it
        if turn < 0.05 * f["gross_nm"]:
            minor.add(f"torque {i + 1}")
            if 2 * tol * turn < err_t < 0.3 * turn:
                unsettled.append(f"the torque on {names} is only good to {err_t:.2g} Nm ({100 * err_t / turn:.2g} %)")
        elif err_t > 2 * tol * turn:
            two_ways.append(f"torque on {names}")
    if unsettled:
        notes.append("; ".join(unsettled) + ". These do not count in gated. Lower tolerance_pct for a better figure"
                     + ("" if asked else ", or name the bodies whose force matters in forces_on"))

    bad, share = [], {}
    for name, size, move, err, scale in checks:
        if err < 0.3 * size or name not in minor:
            share[name] = 100 * move / size if size else 0.0
        verdict = "ok" if name in minor else _verdict(size, err, tol * _loose(name), scale)
        if verdict == "bad":
            bad.append((err / max(size, 1e-300) / _loose(name), name))
        elif verdict == "zero" and not name.startswith(("force", "torque")):
            unit = " T" if name.startswith("probe") else " Wb"
            notes.append(f"{name} cannot be told from zero: {size:.2g}{unit}, give or take {err:.2g}")
    worst = max(bad) if bad else max(((e / max(s, 1e-300) / _loose(n), n) for n, s, _m, e, k in checks
                                      if n not in minor and _verdict(s, e, tol * _loose(n), k) == "ok"), default=(0.0, None))
    loose = _loose(worst[1] or "")
    edge = now["boundary_t"] / max(now["b_ref_t"], 1e-300)
    gates = {
        "nonlinear_residual": {"pass": now["residual"] < 1e-5, "relative": now["residual"], "limit": 1e-5,
                               "newton_steps": history[-1]["newton_steps"]},
        "mesh_converged": {"pass": not bad, "error_estimate_pct": 100 * worst[0] * loose, "worst": worst[1],
                           "limit_pct": 100 * tol * loose},
        "open_boundary": {"pass": edge <= 0.5 * tol, "stray_field_t": now["boundary_t"], "of_body_field_pct": 100 * edge,
                          "limit_pct": 50 * tol, "air_radius_mm": radius},
        "element_shape": {"pass": history[-1]["element_shape"] >= _SHAPE, "worst": history[-1]["element_shape"],
                          "limit": _SHAPE}}
    material = _material_notes(spec, now)            # before what only it reads is dropped
    if "hb_j" in now:
        work = sum(b["current_a"] * now["coils"][b["name"]]["flux_linkage_wb"] for b in bodies if b["kind"] == "coil")
        scale = max(abs(work), abs(now["energy_j"]), abs(now["coenergy_j"]), 1e-300)
        off = abs(now["hb_j"] - work) / scale
        gates["energy_balance"] = {"pass": off < 1e-3, "error_pct": 100 * off, "limit_pct": 0.1}
    if forces:
        gates["force_two_ways"] = {"pass": not two_ways, "failed": two_ways}
        # nothing pulls on a closed system; that says something only when every body is in the sum
        counted = sorted(b for g in spec["groups"] for b in g["bodies"])
        if counted == sorted(b["name"] for b in bodies) and not any(spec.get("applied_field_t") or ()):
            total = [sum(f["force_n"][i] for f in forces) for i in range(3)]
            limit = max(2 * tol * top_f, 0.1 * tol * max(f["gross_n"] for f in now["forces"]),
                        math.hypot(*(f["uncertainty_n"] for f in forces)))
            gates["forces_balance"] = {"pass": math.hypot(*total) <= limit, "sum_n": total, "limit_n": limit}
    coils, (doubts, open_) = {}, _saturation_doubts(spec, now)
    for b in bodies:
        if b["kind"] == "coil":
            c = now["coils"][b["name"]]
            density = abs(b["turns"] * b["current_a"]) / c["copper_area_mm2"]
            coils[b["name"]] = {"ampere_turns": b["turns"] * b["current_a"], **c, "current_density_a_mm2": density,
                                "inductance_h": now["inductance_h"][b["name"]]}
            why = _pl.outside("current_density_a_mm2", density, f"the current density in {b['name']}")
            doubts += [f"{why}. current_a is the current of one turn, in A"] if why else []
            if density > 100 and not why:
                notes.append(f"{b['name']} carries {density:.3g} A/mm2, which copper stands for moments at most (about 5 for "
                             "long); check current_a, turns and the coil's size")
    for b in now["bodies"].values():
        b.pop("b_mean_abs_t", None)
        b.pop("saturated_share", None)
    out = {"forces": forces, "coils": coils, "bodies": now["bodies"], "gates": gates, "meshes": list(history),
           "change_pct": share}
    out["notes"], out["doubts"], out["open"] = material + notes, doubts, open_
    if "energy_j" in now:
        out.update(energy_j=now["energy_j"], coenergy_j=now["coenergy_j"])
    if probes:
        out["probes"] = [{"at_mm": list(p), "b_t": list(b), "b_abs_t": math.hypot(*b), "uncertainty_t": err}
                         for p, (b, _m, err) in zip(spec["probes"], probes)]
    if now["fluxes"]:
        out["fluxes_wb"] = now["fluxes"]
    return out


def _saturation_doubts(spec: dict, result: dict) -> tuple:
    """(the linear iron bodies that carry more flux than iron does at that permeability, those that only
    grain-oriented steel could be)."""
    doubts, open_ = [], []
    for b in spec["bodies"]:
        got = result["bodies"][b["name"]]
        if got.get("saturated_share", 0.0) > _SATURATED and _bh.oriented(b["mu_r"], got["b_peak_t"] / 1.05):      # a corner's peak
            open_.append(f"{b['name']} is past {_bh.saturation_t(b['mu_r']):.3g} T in {100 * got['saturated_share']:.3g} % of it, where only "
                         f"grain-oriented steel along its rolling direction keeps the constant mu_r of {b['mu_r']:g}. For any other steel the "
                         f"field and the forces are too high: give a steel ({', '.join(sorted(_bh.STEELS))}) or a bh table instead")
        elif got.get("saturated_share", 0.0) > _SATURATED:
            doubts.append(f"{b['name']} is saturated: {100 * got['saturated_share']:.3g} % of it is above {_bh.saturation_t(b['mu_r']):.3g} T "
                          f"(peak {got['b_peak_t']:.3g} T), where no steel keeps a third of its constant mu_r of {b['mu_r']:g}. The field "
                          f"and the forces are too high: give a steel ({', '.join(sorted(_bh.STEELS))}) or a bh table instead")
    return doubts, open_


def _material_notes(spec: dict, result: dict) -> list:
    """What the material data could not cover."""
    notes = []
    for b in spec["bodies"]:
        got = result["bodies"][b["name"]]
        if b.get("bh") and got["b_peak_t"] > b["bh"][-1][1]:
            notes.append(f"{b['name']} reaches {got['b_peak_t']:.2f} T, past the last point of its B-H curve "
                         f"({b['bh'][-1][1]:g} T); beyond it B rises as in air")
        if b["kind"] == "iron" and not b.get("bh") and got["b_peak_t"] > 1.2 and got.get("saturated_share", 0.0) <= _SATURATED:
            notes.append(f"{b['name']} has a constant mu_r and reaches {got['b_peak_t']:.2f} T, where real iron "
                         f"saturates; give a steel ({', '.join(sorted(_bh.STEELS))}) or a bh table")
    return notes
