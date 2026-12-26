"""Resonances of a closed cavity on NGSolve: frequencies, wall and dielectric Q.

Curl-curl eigenproblem in curved high-order Nedelec elements. Lengths are mm throughout, so an
eigenvalue is k^2 in 1/mm^2.

* **No spurious modes.** Every gradient field solves the discrete problem at k = 0, thousands of
  them. The iteration is projected on the complement of the discrete gradients, so they never
  enter; fields that are static for another reason (a conductor floating in the cavity) come out
  at k = 0 and are dropped by that.
* **Degenerate modes are kept.** A block of vectors is iterated, not one: a single vector sees
  one mode of each degenerate set.
* **Q of a degenerate set** needs the right combinations. Wall loss couples the modes of a set
  (TE111 and TM111 of a box share a frequency, not a Q), so the loss matrix is diagonalised
  within it.
* **Sharp edges** of metal that stick into the cavity (a post's rim, a ridge, an iris) make the
  field infinite. Layers of ever thinner prisms are laid round them; without, the Q of an
  L-shaped cavity came out 9 % high while two meshes agreed to 1 %.
"""
from __future__ import annotations

import math

import numpy as np

from . import ngs_geometry as _geo

C0 = 299_792_458.0
MU_0 = 4.0e-7 * math.pi
EPS_0 = 1.0 / (MU_0 * C0 * C0)
_MAX_DOF = 350_000
_SHAPE = 0.2            # flattest element allowed; at 0.13 a can's Q was 5 % off
_SAFETY = 3.0           # error over last move: a post close to its lid was off by 2.7 times the move


def _eigen(mesh, order, pec, eps, inv_mu, n_want, scale, most):
    """The lowest ``n_want`` eigenvalues k^2 (1/mm^2) above zero and their fields, and the space."""
    import ngsolve as ng
    fes = ng.HCurl(mesh, order=order, dirichlet=pec)
    if fes.ndof > most:
        return None, None, fes
    u, v = fes.TnT()
    m = ng.BilinearForm(eps * u * v * ng.dx, symmetric=True).Assemble()
    k = ng.BilinearForm(inv_mu * ng.curl(u) * ng.curl(v) * ng.dx, symmetric=True).Assemble()
    shift = 0.3 * scale
    a = ng.BilinearForm((inv_mu * ng.curl(u) * ng.curl(v) + shift * eps * u * v) * ng.dx, symmetric=True).Assemble()
    solve = a.mat.Inverse(fes.FreeDofs(), inverse="sparsecholesky")
    grad, h1 = fes.CreateGradient()
    p, q = h1.TnT()
    free = ng.BitArray(h1.FreeDofs())
    lap = ng.BilinearForm(eps * ng.grad(p) * ng.grad(q) * ng.dx, symmetric=True)
    if not pec:                         # nothing fixes the potential's constant
        lap += 1e-8 * scale * p * q * ng.dx
    lap_inv = lap.Assemble().mat.Inverse(free, inverse="sparsecholesky")
    x, y, z = (k.mat.CreateColVector() for _ in range(3))
    s, t = lap.mat.CreateColVector(), lap.mat.CreateColVector()
    free_u = np.array(list(fes.FreeDofs()), dtype=bool)

    def on(op, rows):
        out = np.empty_like(rows)
        for i, row in enumerate(rows):
            x.FV().NumPy()[:] = row
            y.data = op * x
            out[i] = y.FV().NumPy()
        return out

    def project(rows):
        for row in rows:
            x.FV().NumPy()[:] = row
            y.data = m.mat * x
            s.data = grad.T * y
            t.data = lap_inv * s
            z.data = x - grad * t
            row[:] = z.FV().NumPy()
        return rows

    def orthonormal(rows, basis=None, m_basis=None):
        """``rows`` M-orthonormal among themselves and to ``basis``; dependent ones are left out."""
        for _ in range(2):              # afresh each time: scaling up a small remainder scales its rounding
            m_rows = on(m.mat, rows)
            if basis is not None:
                c = rows @ m_basis.T
                rows, m_rows = rows - c @ basis, m_rows - c @ m_basis
            w, c = np.linalg.eigh(rows @ m_rows.T)
            good = w > 1e-14 * w[-1]
            c = (c[:, good] / np.sqrt(w[good])).T
            rows, m_rows = c @ rows, c @ m_rows
        return rows, m_rows

    block = 12                         # at least as many as modes that can share a frequency
    rng = np.random.default_rng(1)
    basis, m_basis = orthonormal(project(rng.standard_normal((block, fes.ndof)) * free_u))
    k_basis = on(k.mat, basis)
    fresh = m_basis
    for _sweep in range(200):
        new, m_new = orthonormal(project(on(solve, fresh)), basis, m_basis)
        basis, m_basis = np.vstack([basis, new]), np.vstack([m_basis, m_new])
        k_basis = np.vstack([k_basis, on(k.mat, new)])
        lam, c = np.linalg.eigh(basis @ k_basis.T)
        if len(basis) >= max(64, 3 * n_want + block):  # restart from the best vectors
            keep = c[:, :min(2 * n_want, len(lam) // 2) + block].T
            basis, m_basis, k_basis = keep @ basis, keep @ m_basis, keep @ k_basis
            lam, c = lam[:len(keep)], np.eye(len(keep))
        first = int((lam <= 1e-6 * scale).sum())       # static fields, k = 0
        rest = c[:, :first + n_want].T @ k_basis - lam[:first + n_want, None] * (c[:, :first + n_want].T @ m_basis)
        rest *= free_u
        off = np.linalg.norm(rest, axis=1)
        if _sweep == 0:
            size = off.max()
        open_ = np.nonzero(off > 1e-6 * size)[0]
        if not len(open_) and len(lam) >= first + n_want:
            return lam[first:first + n_want], c[:, first:first + n_want].T @ basis, fes
        fresh = rest[open_[:block]] if len(open_) else m_new
    raise RuntimeError("the eigenvalue iteration did not settle in 200 sweeps")


def _clusters(freqs, tol):
    """Indices grouped into sets whose neighbours are closer than ``tol`` (relative)."""
    out = [[0]]
    for i in range(1, len(freqs)):
        if freqs[i] - freqs[i - 1] <= tol * freqs[i]:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def _solve(mesh, spec, order, deg_tol, most=_MAX_DOF):
    import ngsolve as ng
    bodies = {b["name"]: b for b in spec["bodies"]}
    eps = mesh.MaterialCF({n: b["eps_r"] for n, b in bodies.items()})
    mu = mesh.MaterialCF({n: b["mu_r"] for n, b in bodies.items()})
    pec = "|".join(w["name"] for w in spec["walls"] if w["kind"] != "magnetic")
    volume = sum(b["volume"] for b in spec["bodies"])
    top = max(b["eps_r"] * b["mu_r"] for b in spec["bodies"])
    # a lower bound of the right size for the first k^2: a sphere of this volume filled with the densest body
    scale = (2.0 / (0.62 * volume ** (1 / 3))) ** 2 / top
    n = spec["n_modes"]
    lam, vecs, fes = _eigen(mesh, order, pec, eps, 1 / mu, n + 3, scale, most)
    info = {"elements": mesh.ne, "dof": fes.ndof, "order": order,
            "volume_error": abs(ng.Integrate(ng.CF(1), mesh, order=2 * order + 4) / volume - 1.0)}
    if lam is None:
        return None, info
    freqs = C0 * 1e3 * np.sqrt(lam) / (2 * math.pi)
    groups = _clusters(freqs, deg_tol)
    # a set that runs into the end of the list may be cut: only whole sets are reported
    cut = next((g[-1] + 1 for g in groups if g[-1] + 1 >= n), len(freqs))
    groups = [g for g in groups if g[-1] < cut]
    gfs = []
    for row in vecs[:cut]:
        gf = ng.GridFunction(fes)
        gf.vec.FV().NumPy()[:] = row
        gfs.append(gf)
    iorder = 2 * order + 2
    # Where the field is poor: what the highest order carries, element by element. (Averaging it across
    # elements says nothing in the thin prisms at a sharp edge.)
    poor = 0.0
    h, d = ng.GridFunction(ng.VectorL2(mesh, order=order - 2)), ng.GridFunction(ng.VectorL2(mesh, order=order - 1))
    for i, gf in enumerate(gfs):
        h.Set(ng.curl(gf) / mu)
        d.Set(eps * gf)
        dh, dd = ng.curl(gf) / mu - h, eps * gf - d
        poor = poor + ng.Integrate(mu * dh * dh / float(lam[i]) + dd * dd / eps, mesh, order=2 * order,
                                   element_wise=True).NumPy()
    info["_poor"] = _geo.worst_elements(mesh, poor)
    modes = []
    for g in groups:
        f = float(np.mean(freqs[g]))
        w = 2 * math.pi * f
        lossy = [x for x in spec["walls"] if x["kind"] == "conductor"]
        size = len(g)
        wall = np.zeros((size, size))
        fields = [ng.BoundaryFromVolumeCF(ng.curl(gfs[i]) / mu) for i in g]
        for x in lossy:
            rs = math.sqrt(w * MU_0 * x["mu_r"] / (2 * x["sigma"]))
            where = mesh.Boundaries(x["name"])
            for i in range(size):
                for j in range(i, size):
                    # |H tangential|^2 = |curl E|^2 / (w mu0)^2; mm cancel between curl and dS
                    val = ng.Integrate(fields[i] * fields[j], mesh, ng.BND, definedon=where, order=iorder)
                    wall[i, j] += rs * val / (w * MU_0) ** 2
                    wall[j, i] = wall[i, j]
        tand = mesh.MaterialCF({b["name"]: b["eps_r"] * b["loss_tangent"] for b in spec["bodies"]})
        diel = np.zeros((size, size))
        if any(b["loss_tangent"] for b in spec["bodies"]):
            for i in range(size):
                for j in range(i, size):
                    diel[i, j] = diel[j, i] = w * EPS_0 * 1e-9 * ng.Integrate(tand * gfs[g[i]] * gfs[g[j]], mesh, order=iorder)
        # the fields are orthonormal in eps_r E.E, so every stored energy is eps0/2 mm^3
        stored = w * EPS_0 * 1e-9
        _loss, mix = np.linalg.eigh((wall + diel) / stored)
        for col in range(size):
            c = mix[:, col]
            e = sum((float(ci) * gfs[i] for ci, i in zip(c[1:], g[1:])), float(c[0]) * gfs[g[0]])
            b = sum((float(ci) * ng.curl(gfs[i]) for ci, i in zip(c[1:], g[1:])), float(c[0]) * ng.curl(gfs[g[0]]))
            part = ng.Integrate(ng.CF(tuple(eps * e[k] * e[k] for k in range(3))), mesh, order=iorder)
            curl = ng.Integrate(ng.CF(tuple(b[k] * b[k] / mu for k in range(3))), mesh, order=iorder)
            inside = ng.Integrate(eps * e * e, mesh, order=iorder, region_wise=True)
            # GetMaterials() repeats a name once per solid and region_wise gives one value
            # per solid, so a body made of several solids appears several times. Sum the
            # energy per name, or dict() would keep only the last solid's value and the
            # shares would stop adding up to 1 (and collapse to one key -> no split at all).
            e_in = {}
            for _name, _v in zip(mesh.GetMaterials(), inside):
                e_in[_name] = e_in.get(_name, 0.0) + float(_v)
            qw = float(c @ wall @ c) / stored
            qd = float(c @ diel @ c) / stored
            modes.append({
                "f_hz": f, "set": len(modes) - col, "degeneracy": size,
                "spread": float((freqs[g[-1]] - freqs[g[0]]) / f),
                "inv_q_wall": qw, "inv_q_diel": qd,
                "e_xyz": [round(float(v) / sum(part), 4) for v in part],
                "h_xyz": [round(float(v) / sum(curl), 4) for v in curl],
                "e_in": e_in})
    return modes, info


def _q_change(old, new, edge=0.0):
    """How far 1/Q may still be off. The frequency's error is the square of the field's, and wall loss
    follows the field on the wall: a coax whose Q moved 0.3 % between meshes was 1.4 % off, and the
    root of its frequency change said 1.1 %. ``edge``: what is still to come at a sharp edge, as a
    share of the last move."""
    a, b = (m["inv_q_wall"] + m["inv_q_diel"] for m in (old, new))
    return max(max(1.0, edge) * _geo.change(a, b), math.sqrt(_geo.change(old["f_hz"], new["f_hz"]))) if b > 1e-15 else 0.0


def _reach(volume, area):
    """The length that sets the lowest waves of a body: a cube's side, or most of a thin plate's."""
    return max(volume ** (1 / 3), 0.4 * math.sqrt(area))


def run(spec: dict) -> dict:
    """Solve ``spec``: {brep, solids, faces, sharp (ngs_geometry.load), bodies [{name, eps_r, mu_r,
    loss_tangent, volume}], walls [{name, kind conductor|electric|magnetic, sigma, mu_r}],
    edge_rate, n_modes, tolerance, mesh_mm, order}. Wall loss next to a ``sharp`` edge, one that sticks
    into the cavity, converges as element size to the power ``edge_rate``."""
    import ngsolve as ng
    ng.SetNumThreads(_geo.threads())
    shape = _geo.load(spec["brep"], spec["solids"], spec["faces"], spec["sharp"])
    n, tol, order = spec["n_modes"], spec["tolerance"], spec.get("order") or 3
    dense = {b["name"]: math.sqrt(b["eps_r"] * b["mu_r"]) for b in spec["bodies"]}
    # The lowest waves live where the optical path is longest; a denser body holds a shorter one.
    # Coarser than this (37 and 95 elements in a can) two meshes agreed on a TE111 whose Q was 5 % off.
    path = max(_reach(s.mass, sum(f.mass for f in s.faces)) * dense[s.name] for s in shape.solids)
    whole = _reach(sum(s.mass for s in shape.solids), sum(f.mass for f in shape.faces if f.name != "inside"))
    more = max(1.0, (n / 8.0) ** (1 / 3))
    base = {}
    for name, index in dense.items():
        base[name] = spec["mesh_mm"] * min(dense.values()) / index if spec.get("mesh_mm") else \
            0.3 * min(whole, path / index) / more
    h = max(base.values())
    edges = [(e, e.maxh) for e in shape.edges if e.hpref > 0]
    history, modes, last, shift, q_shift = [], None, None, None, None

    def sized(factor):
        for s in shape.solids:
            s.maxh = base[s.name] / factor
        for e, size in edges:
            e.maxh = min(size, h) / factor
        return shape, h / factor, 0.5, []

    # Wall loss is read off the curved wall itself, so that must get finer too: left alone, two
    # meshes agreed to 0.02 % on a coax's Q that was 1.6 % off.
    mesher = _geo.Mesher(sized, _SHAPE, 1.5, walls_follow=True)
    lossy = any(w["kind"] == "conductor" for w in spec["walls"])
    layers = (1, 3, 4, 5) if lossy else (1, 2, 3, 4)
    f, elements, edge = 1.0, 0, 0.0
    q_tol = max(20 * tol, 0.02)
    level = 0
    while level < 4:
        if edges:
            mesher.levels = layers[level]
            if level:                   # layers added shrink the last element 8 times each
                edge = 1.0 / (8.0 ** (spec["edge_rate"] * (layers[level] - layers[level - 1])) - 1.0)
        mesh, f, form = mesher.mesh(order + 1, f, elements)
        with ng.TaskManager():
            now, info = _solve(mesh, spec, order, min(1e-3, max(1e-5, 2 * shift)) if shift else 1e-3,
                               _MAX_DOF if history else _MAX_DOF // 2)      # a second, finer one must fit too
        if now is None:
            if last is not None or order == 2:
                break
            # no two meshes to compare: small fillets or many edges hold most elements, so start again with simpler ones
            order, level, f, elements, modes = 2, 0, 1.0, 0, None
            history.clear()
            mesher.focus.clear()
            continue
        elements, last, modes = mesher.elements, modes, now
        mesher.focus += info.pop("_poor")
        info.update(mesh_mm=h / f, element_shape=form, f_ghz=[round(m["f_hz"] * 1e-9, 7) for m in now[:n]])
        history.append(info)
        if last is not None:
            both = list(zip(last, modes))
            shift = _SAFETY * max(_geo.change(a["f_hz"], b["f_hz"]) for a, b in both)
            q_shift = max(_q_change(a, b, edge) for a, b in both)
            if shift <= tol and q_shift <= q_tol:
                break
        f *= 1.2
        level += 1
    if last is None:
        raise ValueError(f"two meshes to compare need more than {_MAX_DOF} unknowns; cut the model at its planes of "
                         "symmetry (walls with symmetry), take a shorter piece of a long uniform line, leave out small "
                         "features that do not matter to the field, or give a larger mesh_mm")
    out = []
    for i, m in enumerate(modes):
        q = {k: (1.0 / m[f"inv_q_{k}"] if m[f"inv_q_{k}"] > 1e-15 else None) for k in ("wall", "diel")}
        total = m["inv_q_wall"] + m["inv_q_diel"]
        before = last[i] if i < len(last) else None
        out.append({
            "mode": i + 1, "f_ghz": m["f_hz"] * 1e-9,
            "f_change_pct": None if before is None else 100 * _geo.change(before["f_hz"], m["f_hz"]),
            "q_unloaded": 1.0 / total if total > 1e-15 else None,
            "q_change_pct": None if before is None or total <= 1e-15 else 100 * _q_change(before, m, edge),
            "q_wall": q["wall"], "q_dielectric": q["diel"], "degenerate_with": [
                j + 1 for j in range(m["set"], m["set"] + m["degeneracy"]) if j != i],
            "e_energy_xyz": m["e_xyz"], "h_energy_xyz": m["h_xyz"],
            "e_energy_in": {k: round(v, 5) for k, v in m["e_in"].items()} if len(m["e_in"]) > 1 else None})
    vol, form = history[-1]["volume_error"], history[-1]["element_shape"]
    gates = {"frequency_converged": {"pass": bool(shift <= tol), "error_estimate_pct": 100 * shift, "limit_pct": 100 * tol},
             "q_converged": {"pass": bool(q_shift <= q_tol), "error_estimate_pct": 100 * q_shift, "limit_pct": 100 * q_tol},
             "curved_geometry": {"pass": bool(vol <= max(0.3 * tol, 1e-6)), "volume_error_pct": 100 * vol,
                                 "limit_pct": 100 * max(0.3 * tol, 1e-6)},
             "element_shape": {"pass": bool(form >= _SHAPE), "worst": form, "limit": _SHAPE}}
    notes = []
    low = [i + 1 for i, m in enumerate(modes) if m["inv_q_wall"] > 1 / 200]
    if low:
        notes.append(f"mode{'s' * (len(low) > 1)} {', '.join(map(str, low))}: wall Q below 200. The walls are taken as good "
                     "conductors that hardly disturb the field, which they are not here")
    return {"modes": out, "gates": gates, "meshes": history, "notes": notes}
