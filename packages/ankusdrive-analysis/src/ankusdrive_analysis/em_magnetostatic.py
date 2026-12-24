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

NU_0 = 1.0 / (4.0e-7 * math.pi * 1e3)       # A/(mm T)
_MAX_DOF = 600_000
_FINE = 9000            # elements up to which third order is affordable; beyond, second
_SHAPE = 0.05           # flattest element allowed; the poor ones get refined anyway
_FEW = 1200             # a first mesh has more than this: it costs a second


def _dx(order, where=None):
    """The volume integral, with one quadrature rule for every term. J is divergence-free, and
    Newton's residual zero, only to the rule they were made with; what is left over is a gradient
    that the gauge term blows up into the flux linkage."""
    import ngsolve as ng
    return ng.dx(definedon=where, intrules={ng.TET: ng.IntegrationRule(ng.TET, 2 * order + 2)})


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


def _solve(mesh, spec, radius, order):
    """One nonlinear solve on ``mesh``; the numbers it gives."""
    import ngsolve as ng
    from ngsolve import x, y, z
    from ngsolve.krylovspace import CGSolver
    c, bodies = spec["center"], spec["bodies"]
    names = {b["name"] for b in bodies}
    fes = ng.Periodic(ng.HCurl(mesh, order=order, nograds=True))
    info = {"elements": mesh.ne, "dof": fes.ndof, "order": order, "air_radius_mm": radius}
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

    def solve(rhs, sol, tol=1e-9):
        r = rhs.CreateVector()
        r.data = rhs + a.harmonic_extension_trans * rhs
        cg = CGSolver(a.mat, pre.mat, tol=tol, maxiter=600, printrates=False)
        r1 = rhs.CreateVector()
        r1.data = free * r
        sol.data = cg * r1
        sol.data += a.harmonic_extension * sol
        sol.data += a.inner_solve * r
        return cg.iterations

    linear = not any(b.get("bh") for b in bodies)
    left, before, its = 1.0, math.inf, 0
    for steps in range(60):
        a.Assemble()
        residual.Assemble()
        rhs = gf.vec.CreateVector()
        rhs.data = load - residual.vec
        its = max(its, solve(rhs, dw.vec, 1e-9 if left < 3e-3 or linear else 1e-3))
        drop = ng.InnerProduct(rhs, dw.vec)
        if steps == 0:
            first = max(drop, 1e-300)
        old = potential()
        left = math.sqrt(max(drop, 0.0) / first)
        if left < 1e-7 or (left < 1e-5 and drop > 0.3 * before):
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
        pts = mesh.MapToAllElements({ng.TET: ng.IntegrationRule(ng.TET, 2)}, where)
        mags = np.sort(size(pts).flatten())
        out["bodies"][n] = {"b_mean_t": mean, "b_peak_t": float(mags[int(0.995 * (len(mags) - 1))])}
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
        cf = ng.CF(tuple(2 * th * f for f in both) + tuple(2 * (1 - th) * f for f in both) + (ng.Norm(pull),)).Compile()
        val = np.array(ng.Integrate(cf, mesh, definedon=air, order=2 * order))
        near, far, gross = val[:6], val[6:12], float(val[12])
        mean, half = 0.5e-3 * (near + far), 0.5e-3 * np.abs(near - far)
        row = {"force_n": mean[:3].tolist(), "torque": (1e-3 * mean[3:]).tolist(), "gross_n": 1e-3 * gross,
               "spread_n": float(np.linalg.norm(half[:3])), "spread_nm": float(1e-3 * np.linalg.norm(half[3:]))}
        if all(b in out["coils"] for b in g["bodies"]):
            row["lorentz_n"] = [sum(out["coils"][b]["jxb_force_n"][i] for b in g["bodies"]) for i in range(3)]
        out["forces"].append(row)

    pts = spec.get("probes") or []
    if pts:
        val = np.array(b_now(mesh(*(np.array(c, dtype=float) for c in zip(*pts))))).reshape(len(pts), 3)
        out["probes"] = val.tolist()
    out["fluxes"] = []
    for loop in spec.get("loops") or []:              # Stokes: the flux of curl A is A round the edge
        at, dl = np.array(loop["points"]), np.array(loop["dl"])
        val = np.array(a_all(mesh(at[:, 0], at[:, 1], at[:, 2]))).reshape(-1, 3)
        out["fluxes"].append(1e-6 * float((val * dl).sum()))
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


def _compare(old, new):
    """Relative change of every answer between two solves, by name."""
    out = {}
    for key in ("energy_j", "coenergy_j"):
        if key in new:
            out[key] = _geo.change(old[key], new[key]) if abs(new[key]) > 1e-15 else 0.0
    for n, c in new["coils"].items():
        ref = max(abs(c["flux_linkage_wb"]), 1e-3 * max(abs(d["flux_linkage_wb"]) for d in new["coils"].values()), 1e-300)
        out[f"flux_linkage {n}"] = abs(c["flux_linkage_wb"] - old["coils"][n]["flux_linkage_wb"]) / ref
    for i, row in enumerate(new.get("probes") or []):
        top = max(math.hypot(*p) for p in new["probes"])
        out[f"probe {i + 1}"] = math.dist(row, old["probes"][i]) / max(math.hypot(*row), 0.05 * top, 1e-300)
    for i, f in enumerate(new["fluxes"]):
        top = max(abs(v) for v in new["fluxes"])
        out[f"flux {i + 1}"] = abs(f - old["fluxes"][i]) / max(abs(f), 0.01 * top, 1e-300)
    for i, f in enumerate(new["forces"]):
        out[f"force {i + 1}"] = math.dist(f["force_n"], old["forces"][i]["force_n"]) / max(
            math.hypot(*f["force_n"]), 0.05 * f["gross_n"], 1e-300)
    return out


def run(spec: dict) -> dict:
    """Solve ``spec``: {brep, solids (ngs_geometry.load), center, radius (of a ball round the solids
    and probes), bodies [{name, kind coil|iron|magnet, ...}], groups [{bodies, about}], probes,
    loops [{points, dl}], applied_field_t, tolerance, mesh_mm}. Material laws: iron bh [[H A/m,
    B T]] or mu_r; magnet br_t (vector), mu_r; coil turns, current_a, axis + center or polygon."""
    import ngsolve as ng
    ng.SetNumThreads(_geo.threads())
    shape = _geo.load(spec["brep"], spec["solids"])
    base = {}
    coils = {b["name"] for b in spec["bodies"] if b["kind"] == "coil"}
    for s in shape.solids:              # a coil is as smooth as the air round it: larger elements do
        h = _geo.size_of(s, 0.35 if s.name in coils else 0.6)
        base[s.name] = min(base.get(s.name, 1e300), h, spec.get("mesh_mm") or 1e300)
    spec["_gaps"] = _narrow_gaps(shape, spec["bodies"], base)

    r1 = 1.4 * spec["radius"]

    mesher = _geo.Mesher(lambda factor, radius: _world(shape, spec, base, factor, radius), _SHAPE)

    poor = []

    def solve(radius, mesh, f, form):
        with ng.TaskManager():
            out, info = _solve(mesh, spec, radius, order)
        info.update(element_shape=form, refinement=f)
        poor[:] = info.pop("_poor", [])
        return out, info
    order = 3
    mesh, f, form = mesher.mesh(order + 1, 1.0, _FEW, r1)
    if mesh.ne > _FINE:
        order = 2
        mesh.Curve(order + 1)
        form = _geo.element_shape(mesh, _SHAPE)[0]
        if form < _SHAPE:
            mesh, f, form = mesher.mesh(order + 1, f, 0, r1)
    wide, info_w = solve(1.5 * r1, *mesher.mesh(order + 1, f, 0, 1.5 * r1))
    first, info = solve(r1, mesh, f, form)
    if first is None:
        raise ValueError(f"the coarsest mesh already needs {info['dof']} unknowns; give a larger mesh_mm or leave out "
                         "thin solids and small features that carry no flux")
    history, now, out = [info], first, None
    for _level in range(3):             # each mesh is finer where the one before did badly
        mesher.focus += [q for q in poor if math.dist(q[0], spec["center"]) < r1]
        mesh, f, form = mesher.mesh(order + 1, 1.1 * f, history[-1]["elements"], r1)
        nxt, info = solve(r1, mesh, f, form)
        if nxt is None:
            break
        history.append(info)
        moved = _compare(now, nxt)
        out = _report(spec, nxt, now, moved, _compare(wide, nxt), _compare(first, nxt), history, info_w)
        failed = [k for k, g in out["gates"].items() if not g["pass"]]
        if failed == ["open_boundary"]:     # the boundary, or only that coarse mesh? Ask again on one like this
            again, info_w = solve(1.5 * r1, *mesher.mesh(order + 1, f, 0, 1.5 * r1))
            if again is not None:
                wide = again
                out = _report(spec, nxt, now, moved, _compare(wide, nxt), moved, history, info_w)
                failed = [k for k, g in out["gates"].items() if not g["pass"]]
        now = nxt
        if not failed:
            break
    if out is None:
        raise ValueError(f"a second, finer mesh needs {info['dof']} unknowns, more than {_MAX_DOF}: nothing would check "
                         "the answer. Give a larger mesh_mm or leave out thin solids and small features")
    return out


def _report(spec, now, last, changes, boundary, coarse, history, info_w):
    """``boundary``: how far the wide air ball is from the final answer; ``coarse``: how far the
    usual ball was on a mesh like the wide one's."""
    tol = spec["tolerance"]
    worst = max(changes, key=changes.get) if changes else None
    # the wide ball may be on a coarser mesh: what that alone moves is not the boundary's
    edge = max(boundary, key=lambda k: boundary[k] / max(tol, 2 * coarse[k])) if boundary else None
    edge_limit = max(tol, 2 * coarse[edge]) if edge else 0.0
    gates = {
        "nonlinear_residual": {"pass": now["residual"] < 1e-5, "relative": now["residual"], "limit": 1e-5,
                               "newton_steps": history[-1]["newton_steps"]},
        "mesh_converged": {"pass": not worst or changes[worst] <= tol, "change_pct": 100 * changes[worst] if worst else 0.0,
                           "worst": worst, "limit_pct": 100 * tol},
        "open_boundary": {"pass": not edge or boundary[edge] <= edge_limit, "change_pct": 100 * boundary[edge] if edge else 0.0,
                          "worst": edge, "limit_pct": 100 * edge_limit, "air_radii_mm": [history[0]["air_radius_mm"], info_w["air_radius_mm"]]},
        "element_shape": {"pass": history[-1]["element_shape"] >= _SHAPE, "worst": history[-1]["element_shape"],
                          "limit": _SHAPE}}
    if "hb_j" in now:
        work = sum(b["current_a"] * now["coils"][b["name"]]["flux_linkage_wb"] for b in spec["bodies"] if b["kind"] == "coil")
        scale = max(abs(work), abs(now["energy_j"]), abs(now["coenergy_j"]), 1e-300)
        off = abs(now["hb_j"] - work) / scale
        gates["energy_balance"] = {"pass": off < 1e-3, "error_pct": 100 * off, "limit_pct": 0.1}
    forces, bad = [], []
    for g, f, old in zip(spec["groups"], now["forces"], last["forces"]):
        err = max(f["spread_n"], math.dist(f["force_n"], old["force_n"]))
        row = {"bodies": g["bodies"], "force_n": f["force_n"], "torque_nm": f["torque"], "about_mm": g["about"],
               "uncertainty_n": err, "uncertainty_nm": max(f["spread_nm"], math.dist(f["torque"], old["torque"]))}
        if "lorentz_n" in f:
            row["uncertainty_n"] = err = max(err, math.dist(f["lorentz_n"], f["force_n"]))
        limit = max(2 * tol * math.hypot(*f["force_n"]), 0.1 * tol * f["gross_n"])
        if err > limit:
            bad.append(", ".join(g["bodies"]))
        forces.append(row)
    if forces:
        gates["force_two_ways"] = {"pass": not bad, "failed": bad}
        # nothing pulls on a closed system; that says something only when every body is in the sum
        counted = sorted(b for g in spec["groups"] for b in g["bodies"])
        if counted == sorted(b["name"] for b in spec["bodies"]) and not any(spec.get("applied_field_t") or ()):
            total = [sum(f["force_n"][i] for f in forces) for i in range(3)]
            top = max(math.hypot(*f["force_n"]) for f in forces)
            limit = max(2 * tol * top, 0.1 * tol * max(f["gross_n"] for f in now["forces"]))
            gates["forces_balance"] = {"pass": math.hypot(*total) <= limit, "sum_n": total, "limit_n": limit}
    coils = {}
    for b in spec["bodies"]:
        if b["kind"] == "coil":
            c = now["coils"][b["name"]]
            coils[b["name"]] = {"ampere_turns": b["turns"] * b["current_a"], **c,
                                "current_density_a_mm2": b["turns"] * b["current_a"] / c["copper_area_mm2"],
                                "inductance_h": now["inductance_h"][b["name"]]}
    out = {"forces": forces, "coils": coils, "bodies": now["bodies"], "gates": gates, "meshes": list(history),
           "change_pct": {k: 100 * v for k, v in changes.items()}}
    out["notes"] = _material_notes(spec, now)
    if "energy_j" in now:
        out.update(energy_j=now["energy_j"], coenergy_j=now["coenergy_j"])
    if "probes" in now:
        out["probes"] = [{"at_mm": list(p), "b_t": b, "b_abs_t": math.hypot(*b)} for p, b in zip(spec["probes"], now["probes"])]
    if now["fluxes"]:
        out["fluxes_wb"] = now["fluxes"]
    return out


def _material_notes(spec: dict, result: dict) -> list:
    """What the material data could not cover."""
    notes = []
    for b in spec["bodies"]:
        got = result["bodies"][b["name"]]
        if b.get("bh") and got["b_peak_t"] > b["bh"][-1][1]:
            notes.append(f"{b['name']} reaches {got['b_peak_t']:.2f} T, past the last point of its B-H curve "
                         f"({b['bh'][-1][1]:g} T); beyond it B rises as in air")
        if b["kind"] == "iron" and not b.get("bh") and got["b_peak_t"] > 1.2:
            notes.append(f"{b['name']} has a constant mu_r and reaches {got['b_peak_t']:.2f} T, where real iron "
                         f"saturates; give a steel ({', '.join(sorted(_bh.STEELS))}) or a bh table")
    return notes
