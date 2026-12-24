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


def _eigen(mesh, order, pec, eps, inv_mu, n_want, scale):
    """The lowest ``n_want`` eigenvalues k^2 (1/mm^2) above zero and their fields, and the space."""
    import ngsolve as ng
    fes = ng.HCurl(mesh, order=order, dirichlet=pec)
    if fes.ndof > _MAX_DOF:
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
        for _ in range(2):
            if basis is not None:
                rows = rows - (rows @ m_basis.T) @ basis
            w, c = np.linalg.eigh(rows @ on(m.mat, rows).T)
            good = w > 1e-14 * w[-1]
            rows = (c[:, good] / np.sqrt(w[good])).T @ rows
        return rows, on(m.mat, rows)

    block = 8                          # at least as many as modes that can share a frequency
    rng = np.random.default_rng(1)
    basis, m_basis = orthonormal(project(rng.standard_normal((block, fes.ndof)) * free_u))
    fresh, old = m_basis, None
    for _sweep in range(60):
        new, m_new = orthonormal(project(on(solve, fresh)), basis, m_basis)
        basis, m_basis = np.vstack([basis, new]), np.vstack([m_basis, m_new])
        lam, c = np.linalg.eigh(basis @ on(k.mat, basis).T)
        first = int((lam <= 1e-6 * scale).sum())       # static fields, k = 0
        now = lam[first:first + n_want]
        if len(now) == n_want and old is not None and np.all(np.abs(now - old) < 1e-8 * now):
            return now, c[:, first:first + n_want].T @ basis, fes
        old, fresh = now if len(now) == n_want else None, m_new
        if len(basis) >= max(64, 3 * n_want + block):  # restart from the best vectors
            keep = c[:, :first + n_want + block].T
            basis, m_basis = keep @ basis, keep @ m_basis
            fresh = m_basis
    raise RuntimeError("the eigenvalue iteration did not settle in 60 sweeps")


def _clusters(freqs, tol):
    """Indices grouped into sets whose neighbours are closer than ``tol`` (relative)."""
    out = [[0]]
    for i in range(1, len(freqs)):
        if freqs[i] - freqs[i - 1] <= tol * freqs[i]:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def _solve(mesh, spec, order, deg_tol):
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
    lam, vecs, fes = _eigen(mesh, order, pec, eps, 1 / mu, n + 3, scale)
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
            qw = float(c @ wall @ c) / stored
            qd = float(c @ diel @ c) / stored
            modes.append({
                "f_hz": f, "set": len(modes) - col, "degeneracy": size,
                "spread": float((freqs[g[-1]] - freqs[g[0]]) / f),
                "inv_q_wall": qw, "inv_q_diel": qd,
                "e_xyz": [round(float(v) / sum(part), 4) for v in part],
                "h_xyz": [round(float(v) / sum(curl), 4) for v in curl],
                "e_in": dict(zip(mesh.GetMaterials(), (float(v) for v in inside)))})
    return modes, info


def _q_change(old, new):
    """How far 1/Q may still be off. The frequency's error is the square of the field's, and wall loss
    follows the field on the wall: a coax whose Q moved 0.3 % between meshes was 1.4 % off, and the
    root of its frequency change said 1.1 %."""
    a, b = (m["inv_q_wall"] + m["inv_q_diel"] for m in (old, new))
    return max(_geo.change(a, b), math.sqrt(_geo.change(old["f_hz"], new["f_hz"]))) if b > 1e-15 else 0.0


def run(spec: dict) -> dict:
    """Solve ``spec``: {brep, solids, faces (ngs_geometry.load), bodies [{name, eps_r, mu_r,
    loss_tangent, volume}], walls [{name, kind conductor|electric|magnetic, sigma, mu_r}],
    n_modes, tolerance, mesh_mm, order}."""
    import ngsolve as ng
    ng.SetNumThreads(_geo.threads())
    shape = _geo.load(spec["brep"], spec["solids"], spec["faces"])
    n, tol, order = spec["n_modes"], spec["tolerance"], spec.get("order") or 3
    sizes = {b["name"]: b for b in spec["bodies"]}
    volume = sum(b["volume"] for b in spec["bodies"])
    # coarser than this (37 and 95 elements in a can) two meshes agreed on a TE111 whose Q was 5 % off
    h = spec.get("mesh_mm") or 0.3 * volume ** (1 / 3) / max(1.0, (n / 8.0) ** (1 / 3))
    for s in shape.solids:              # a denser body holds a shorter wave
        b = sizes[s.name]
        s.maxh = min(h, h / math.sqrt(b["eps_r"] * b["mu_r"]) * 1.5,
                     1e9 if spec.get("mesh_mm") else _geo.size_of(s, 1.0))
    base = {s.name: s.maxh for s in shape.solids}
    history, modes, last, shift, q_shift = [], None, None, None, None

    def sized(factor):
        for s in shape.solids:
            s.maxh = base[s.name] / factor
        return shape, h / factor, 0.5, []

    # Wall loss is read off the curved wall itself, so that must get finer too: left alone, two
    # meshes agreed to 0.02 % on a coax's Q that was 1.6 % off.
    mesher = _geo.Mesher(sized, _SHAPE, 1.5, walls_follow=True)
    f, elements = 1.0, 0
    for _level in range(4):
        mesh, f, form = mesher.mesh(order + 1, f, elements)
        with ng.TaskManager():
            now, info = _solve(mesh, spec, order, min(1e-3, max(1e-5, 2 * shift)) if shift else 1e-3)
        if now is None:
            break
        elements, last, modes = mesh.ne, modes, now
        info.update(mesh_mm=h / f, element_shape=form, f_ghz=[round(m["f_hz"] * 1e-9, 7) for m in now[:n]])
        history.append(info)
        if last is not None:
            both = list(zip(last, modes))
            shift = max(_geo.change(a["f_hz"], b["f_hz"]) for a, b in both)
            q_shift = max(_q_change(a, b) for a, b in both)
            if shift <= tol and q_shift <= max(20 * tol, 0.02):
                break
        f *= 1.3
    if last is None:
        raise ValueError(f"the mesh needs more than {_MAX_DOF} unknowns before two meshes can be compared; give a "
                         "larger mesh_mm, or remove small features that do not matter to the field")
    out = []
    for i, m in enumerate(modes):
        q = {k: (1.0 / m[f"inv_q_{k}"] if m[f"inv_q_{k}"] > 1e-15 else None) for k in ("wall", "diel")}
        total = m["inv_q_wall"] + m["inv_q_diel"]
        before = last[i] if i < len(last) else None
        out.append({
            "mode": i + 1, "f_ghz": m["f_hz"] * 1e-9,
            "f_change_pct": None if before is None else 100 * _geo.change(before["f_hz"], m["f_hz"]),
            "q_unloaded": 1.0 / total if total > 1e-15 else None,
            "q_change_pct": None if before is None or total <= 1e-15 else 100 * _q_change(before, m),
            "q_wall": q["wall"], "q_dielectric": q["diel"], "degenerate_with": [
                j + 1 for j in range(m["set"], m["set"] + m["degeneracy"]) if j != i],
            "e_energy_xyz": m["e_xyz"], "h_energy_xyz": m["h_xyz"],
            "e_energy_in": {k: round(v, 5) for k, v in m["e_in"].items()} if len(m["e_in"]) > 1 else None})
    vol, form = history[-1]["volume_error"], history[-1]["element_shape"]
    gates = {"frequency_converged": {"pass": bool(shift <= tol), "change_pct": 100 * shift, "limit_pct": 100 * tol},
             "q_converged": {"pass": bool(q_shift <= max(20 * tol, 0.02)), "change_pct": 100 * q_shift,
                             "limit_pct": 100 * max(20 * tol, 0.02)},
             "curved_geometry": {"pass": bool(vol <= max(0.3 * tol, 1e-6)), "volume_error_pct": 100 * vol,
                                 "limit_pct": 100 * max(0.3 * tol, 1e-6)},
             "element_shape": {"pass": bool(form >= _SHAPE), "worst": form, "limit": _SHAPE}}
    return {"modes": out, "gates": gates, "meshes": history}
