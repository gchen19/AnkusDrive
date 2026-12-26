"""Topology optimization — in-house SIMP, no external solver.

Pure-Python + NumPy (a base dependency), FreeCAD-free. The structural member of P2
family 5/§2 that the kickoff (docs/archive/SIMULATION_P2_KICKOFF.md) earmarked for a pip
wheel (`solidspy`/`topopt`/FEniCS) — but the classic density-based SIMP optimizer
(Sigmund's "99-line" / Andreassen's "88-line") is a self-contained NumPy routine, so
this ships with no new dependency (the FEniCS/solidspy upgrade stays an option, and
the `topology` solver still registers for it).

Method — minimum-compliance SIMP on a regular 2-D grid of bilinear quad elements:
each element carries a density x∈[0,1]; its stiffness is penalized E = Emin +
xᵖ·(E0−Emin) (p≈3) so intermediate densities are uneconomical and the design drives
toward black/white. Each iteration solves K(x)·U = F, takes the compliance c = UᵀKU
and its sensitivity, applies a cone (radius rmin) sensitivity filter to kill
checkerboarding, and updates x by the Optimality-Criteria rule under a hard volume
constraint Σx = volfrac·N. It converges to a truss-like load path whose volume
fraction equals ``keep_fraction`` by construction.

The result is a density field (geometry) — the one P2 family that closes the loop
back into the modeller; turning it into a FreeCAD solid (threshold → voxels →
boolean) is the worker-side follow-on. See ``docs/SIMULATION_EXAMPLES.md`` §5.
"""
from __future__ import annotations

import math

import numpy as np

from . import materials, plausibility


def _element_stiffness(nu: float = 0.3) -> np.ndarray:
    """8×8 stiffness of a unit bilinear quad (plane stress, E=1) — the standard
    top88 element matrix."""
    k = np.array([
        0.5 - nu / 6.0, 0.125 + nu / 8.0, -0.25 - nu / 12.0, -0.125 + 3.0 * nu / 8.0,
        -0.25 + nu / 12.0, -0.125 - nu / 8.0, nu / 6.0, 0.125 - 3.0 * nu / 8.0,
    ])
    KE = (1.0 / (1.0 - nu * nu)) * np.array([
        [k[0], k[1], k[2], k[3], k[4], k[5], k[6], k[7]],
        [k[1], k[0], k[7], k[6], k[5], k[4], k[3], k[2]],
        [k[2], k[7], k[0], k[5], k[6], k[3], k[4], k[1]],
        [k[3], k[6], k[5], k[0], k[7], k[2], k[1], k[4]],
        [k[4], k[5], k[6], k[7], k[0], k[1], k[2], k[3]],
        [k[5], k[4], k[3], k[2], k[1], k[0], k[7], k[6]],
        [k[6], k[3], k[4], k[1], k[2], k[7], k[0], k[5]],
        [k[7], k[2], k[1], k[4], k[3], k[6], k[5], k[0]],
    ])
    return KE


def _edof_matrix(nelx: int, nely: int) -> np.ndarray:
    """Element→DOF map (nelx·nely × 8); node n has dofs (2n, 2n+1). Column-major
    node numbering, matching _element_stiffness."""
    edof = np.zeros((nelx * nely, 8), dtype=int)
    for elx in range(nelx):
        for ely in range(nely):
            el = ely + elx * nely
            n1 = (nely + 1) * elx + ely
            n2 = (nely + 1) * (elx + 1) + ely
            edof[el] = [2 * n1 + 2, 2 * n1 + 3, 2 * n2 + 2, 2 * n2 + 3,
                        2 * n2, 2 * n2 + 1, 2 * n1, 2 * n1 + 1]
    return edof


def _elasticity(nu: float = 0.3) -> np.ndarray:
    """6×6 isotropic stiffness for E = 1; engineering shear strains xy, yz, zx."""
    c = 1.0 / ((1.0 + nu) * (1.0 - 2.0 * nu))
    C = np.zeros((6, 6))
    C[:3, :3] = nu * c
    np.fill_diagonal(C[:3, :3], (1.0 - nu) * c)
    C[3:, 3:] = np.eye(3) * ((1.0 - 2.0 * nu) / 2.0 * c)
    return C


def _hex8_strains(size=(1.0, 1.0, 1.0)) -> np.ndarray:
    """Strain-displacement matrices (8, 6, 24) of a trilinear hexahedron of edges ``size`` at
    its 2×2×2 Gauss points. Node order: the z=0 quad counter-clockwise from the origin
    (000, 100, 110, 010), then the z=1 quad in the same order; dofs (ux, uy, uz) per node."""
    signs = np.array([
        [-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
        [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]], dtype=float)
    g = 1.0 / math.sqrt(3.0)
    out = np.zeros((8, 6, 24))
    for B, (gx, gy, gz) in zip(out, ((x, y, z) for x in (-g, g) for y in (-g, g) for z in (-g, g))):
        # dN/dx = 2/size · dN/dξ on the brick
        for a in range(8):
            sx, sy, sz = signs[a]
            bx = 0.25 * sx * (1 + sy * gy) * (1 + sz * gz) / size[0]
            by = 0.25 * sy * (1 + sx * gx) * (1 + sz * gz) / size[1]
            bz = 0.25 * sz * (1 + sx * gx) * (1 + sy * gy) / size[2]
            B[0, 3 * a] = bx
            B[1, 3 * a + 1] = by
            B[2, 3 * a + 2] = bz
            B[3, 3 * a] = by
            B[3, 3 * a + 1] = bx
            B[4, 3 * a + 1] = bz
            B[4, 3 * a + 2] = by
            B[5, 3 * a] = bz
            B[5, 3 * a + 2] = bx
    return out


def _hex8_stiffness(nu: float = 0.3, size=(1.0, 1.0, 1.0)) -> np.ndarray:
    """24×24 stiffness of a trilinear hexahedron of edges ``size`` (E=1, isotropic ``nu``),
    integrated with 2×2×2 Gauss points — exact for the trilinear element (the
    integrand is at most quadratic per direction). Nodes and dofs as :func:`_hex8_strains`."""
    C, KE = _elasticity(nu), np.zeros((24, 24))
    for B in _hex8_strains(size):
        KE += (B.T @ C @ B) * 0.125 * size[0] * size[1] * size[2]   # detJ = volume/8
    return KE


def _von_mises(Ue, size) -> np.ndarray:
    """(cells, cases) von Mises stress of solid material in each hexahedron, the largest of its
    Gauss points, from element displacements ``Ue`` (cells, 24, cases) solved with E = 1."""
    s = np.einsum("gab,ebq->geaq", _elasticity() @ _hex8_strains(size), Ue)
    x, y, z, xy, yz, zx = (s[:, :, a] for a in range(6))
    return np.sqrt(0.5 * ((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2)
                   + 3.0 * (xy ** 2 + yz ** 2 + zx ** 2)).max(axis=0)


def _edof_matrix_3d(nelx: int, nely: int, nelz: int) -> np.ndarray:
    """Element→DOF map (nelx·nely·nelz × 24). Node (i,j,k) has id
    k·(nelx+1)(nely+1) + i·(nely+1) + j (the 2-D column-major numbering per
    z-layer) and dofs (3n, 3n+1, 3n+2); element (i,j,k) index is
    k·nelx·nely + i·nely + j. Node order matches :func:`_hex8_stiffness`."""
    npx, npy = nelx + 1, nely + 1

    def nid(i, j, k):
        return k * npx * npy + i * npy + j

    edof = np.zeros((nelx * nely * nelz, 24), dtype=int)
    for ek in range(nelz):
        for ei in range(nelx):
            for ej in range(nely):
                el = ek * nelx * nely + ei * nely + ej
                ns = (nid(ei, ej, ek), nid(ei + 1, ej, ek),
                      nid(ei + 1, ej + 1, ek), nid(ei, ej + 1, ek),
                      nid(ei, ej, ek + 1), nid(ei + 1, ej, ek + 1),
                      nid(ei + 1, ej + 1, ek + 1), nid(ei, ej + 1, ek + 1))
                edof[el] = [3 * n + d for n in ns for d in range(3)]
    return edof


def _filter_offsets_3d(rmin: float):
    """Cone-filter neighbor offsets [(dz, dx, dy, weight)] with weight
    rmin − distance > 0, applied by array shifts instead of an n×n matrix (a 2-D grid
    is one layer: the dz ≠ 0 shifts are empty)."""
    r = int(math.ceil(rmin)) - 1
    offs = []
    for dz in range(-r, r + 1):
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                fac = rmin - math.sqrt(dx * dx + dy * dy + dz * dz)
                if fac > 0:
                    offs.append((dz, dx, dy, fac))
    return offs


def _shift_slices(shape, off):
    """(src, dst) slice tuples that add a field shifted by ``off`` onto itself,
    truncated at the boundaries (the cone filter's boundary handling)."""
    src, dst = [], []
    for d, s in zip(off, shape):
        src.append(slice(max(0, -d), s - max(0, d)))
        dst.append(slice(max(0, d), s - max(0, -d)))
    return tuple(src), tuple(dst)


_DENSE_DOF_CAP = 4500  # biggest system the dense no-scipy fallback will assemble


def _solve_elastic(Evec, KE, edof, ndof, free, F):
    """Solve K(x)·U = F on the free dofs for every column of F. Backend order:
    scipy.sparse, dense NumPy (small systems), matrix-free Jacobi-PCG (no scipy AND too
    big for dense). Returns (U, backend_name)."""
    U = np.zeros(F.shape)
    m = edof.shape[1]
    try:
        import scipy.sparse as sp
        import scipy.sparse.linalg as spla
    except ImportError:
        sp = None
    if sp is not None or ndof <= _DENSE_DOF_CAP:
        iK = np.repeat(edof, m, axis=1).reshape(-1)
        jK = np.tile(edof, (1, m)).reshape(-1)
        sK = (Evec[:, None, None] * KE[None, :, :]).reshape(-1)
        if sp is not None:
            K = sp.coo_matrix((sK, (iK, jK)), shape=(ndof, ndof)).tocsc()[free][:, free]
            # K is symmetric positive definite: the symmetric ordering halves the fill
            lu = spla.splu(K, permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0,
                           options={"SymmetricMode": True})
            U[free] = lu.solve(F[free])
            return U, "scipy"
        K = np.zeros((ndof, ndof))                     # dense: ≤ ~160 MB
        np.add.at(K, (iK, jK), sK)
        U[free] = np.linalg.solve(K[np.ix_(free, free)], F[free])
        return U, "dense"
    # matrix-free Jacobi-preconditioned conjugate gradients (pure NumPy)
    fixed_mask = np.ones(ndof, dtype=bool)
    fixed_mask[free] = False
    diag = np.zeros(ndof)
    np.add.at(diag, edof.reshape(-1),
              (Evec[:, None] * np.diag(KE)[None, :]).reshape(-1))

    def matvec(u):
        y = np.zeros(ndof)
        np.add.at(y, edof.reshape(-1),
                  (Evec[:, None] * (u[edof] @ KE)).reshape(-1))
        y[fixed_mask] = 0.0
        return y

    minv = np.where(diag > 0, 1.0 / np.maximum(diag, 1e-300), 0.0)
    minv[fixed_mask] = 0.0
    for q in range(F.shape[1]):
        r = F[:, q].copy()
        r[fixed_mask] = 0.0
        bnorm = math.sqrt(float(r @ r)) or 1.0
        u = np.zeros(ndof)
        z = minv * r
        p = z.copy()
        rz = float(r @ z)
        for _ in range(min(20000, 30 * ndof)):
            if math.sqrt(float(r @ r)) <= 1e-9 * bnorm:
                break
            Ap = matvec(p)
            alpha = rz / float(p @ Ap)
            u += alpha * p
            r -= alpha * Ap
            z = minv * r
            rz_new = float(r @ z)
            p = z + (rz_new / rz) * p
            rz = rz_new
        U[:, q] = u
    return U, "cg"


def _whole(v) -> int:
    """A grid index; 29.7 is a length in the wrong unit, not cell 29."""
    if int(v) != v:
        raise ValueError(f"grid indices must be whole numbers, got {v!r}")
    return int(v)


class _Grid:
    """The structured design grid, in one set of indices for 2-D and 3-D: node (i, j, k)
    and element (i, j, k) count along +x, +y (up) and +z from the lower corner."""

    def __init__(self, nelx, nely, nelz, cell=(1.0, 1.0, 1.0)):
        self.nelx, self.nely, self.nelz = nelx, nely, nelz
        self.d = 3 if nelz else 2
        self.shape = (nelz or 1, nelx, nely)           # flat element order: k, i, j
        self.n = nelx * nely * (nelz or 1)
        if nelz:
            self.KE, self.edof = _hex8_stiffness(0.3, cell), _edof_matrix_3d(nelx, nely, nelz)
        else:
            self.KE, self.edof = _element_stiffness(0.3), _edof_matrix(nelx, nely)
        self.ndof = self.d * (nelx + 1) * (nely + 1) * ((nelz + 1) if nelz else 1)

    def node(self, idx):
        i, j, k = (_whole(v) for v in (*idx, 0)[:3])
        if not (0 <= i <= self.nelx and 0 <= j <= self.nely and 0 <= k <= self.nelz):
            raise ValueError(f"node {tuple(idx)} is outside the {self.nelx}x{self.nely}"
                             f"{f'x{self.nelz}' if self.nelz else ''} grid")
        if self.d == 2:                                # 2-D columns are numbered top-down
            return i * (self.nely + 1) + self.nely - j
        return k * (self.nelx + 1) * (self.nely + 1) + i * (self.nely + 1) + j

    def axis(self, axis):
        a = {"x": 0, "y": 1, "z": 2, 0: 0, 1: 1, 2: 2}.get(axis)
        if a is None or a >= self.d:
            raise ValueError(f"load axis must be {'x|y|z' if self.d == 3 else 'x|y in 2-D'}, "
                             f"got {axis!r}")
        return a

    def coords(self):
        """(n_nodes, d) node coordinates in cells."""
        ij = np.stack(np.meshgrid(np.arange(self.nelx + 1), np.arange(self.nely + 1),
                                  indexing="ij"), -1).reshape(-1, 2).astype(float)
        if self.d == 2:
            ij[:, 1] = self.nely - ij[:, 1]
            return ij
        nz = self.nelz + 1
        return np.column_stack([np.tile(ij, (nz, 1)), np.repeat(np.arange(nz), len(ij))])

    def cells(self, boxes):
        """Element mask of half-open index boxes [i0, i1, j0, j1(, k0, k1)]."""
        mask = np.zeros(self.shape, dtype=bool)
        for box in boxes or []:
            if len(box) != 6 and not (self.d == 2 and len(box) == 4):
                raise ValueError("keep_out/keep_in boxes must be [i0, i1, j0, j1, k0, k1]"
                                 " ([i0, i1, j0, j1] in 2-D)")
            i0, i1, j0, j1, k0, k1 = (max(_whole(v), 0) for v in (*box, 0, 1)[:6])
            if self.d == 2:
                j0, j1 = max(self.nely - j1, 0), max(self.nely - j0, 0)
            if not mask[k0:k1, i0:i1, j0:j1].size:
                raise ValueError(f"box {list(box)} covers no cell of the grid")
            mask[k0:k1, i0:i1, j0:j1] = True
        return mask.reshape(-1)


def _reached(grid, mask, seeds):
    """The cells of ``mask`` joined face to face to a cell of ``seeds``."""
    m, got = mask.reshape(grid.shape), (seeds & mask).reshape(grid.shape)
    while True:
        new = got.copy()
        for ax in range(3):
            lo = [slice(None)] * 3
            hi = [slice(None)] * 3
            lo[ax], hi[ax] = slice(None, -1), slice(1, None)
            new[tuple(hi)] |= got[tuple(lo)]
            new[tuple(lo)] |= got[tuple(hi)]
        new &= m
        if (new == got).all():
            return got.reshape(-1)
        got = new


def _touching(grid, dofs):
    """Mask of the elements that have one of ``dofs``."""
    flag = np.zeros(grid.ndof, dtype=bool)
    flag[dofs] = True
    return flag[grid.edof].any(axis=1)


def _check_supports(grid, fixed, F, allowed):
    """Refuse a problem whose answer is meaningless: no load, a body free to move, or a
    load no material can carry to the supports. Each used to come back as a design, with
    a negative compliance, NaN mass or 1e9 as the only sign."""
    if not np.isfinite(F).all() or not F.any(axis=0).all():
        raise ValueError("a load case applies no load: every case needs a non-zero force")
    on_part = np.zeros(grid.ndof, dtype=bool)
    on_part[grid.edof[allowed].reshape(-1)] = True
    held = fixed[on_part[fixed]]
    x = grid.coords()
    d, nn = grid.d, len(x)
    rigid = np.zeros((nn, d, 3 if d == 2 else 6))
    for a in range(d):
        rigid[:, a, a] = 1.0
    for q, (a, b) in enumerate([(0, 1)] if d == 2 else [(0, 1), (1, 2), (2, 0)]):
        rigid[:, a, d + q], rigid[:, b, d + q] = -x[:, b], x[:, a]
    rigid = rigid.reshape(nn * d, -1)
    if not len(held) or np.linalg.matrix_rank(rigid[held]) < rigid.shape[1]:
        raise ValueError(
            "the supports do not stop the part from moving as a rigid body (one fixed node "
            "leaves it free to rotate): fix more nodes, on cells that are not kept out")
    joined = _reached(grid, allowed, _touching(grid, held))
    carried = np.zeros(grid.ndof, dtype=bool)
    carried[grid.edof[joined].reshape(-1)] = True
    if (F.any(axis=1) & ~carried).any():
        raise ValueError(
            "a load acts where there is no material joined to the supports (inside keep_out, "
            "or on a separate region): move it or open a path to the supports")


def _simp(grid, fixed, cases, weights, keep_fraction, penal, rmin, max_iter, tol,
          passive=None, active=None, outside=None, cell_mm=None):
    """Minimum-compliance SIMP on ``grid``. ``cases`` is (ndof × load cases); the objective
    is the weighted sum of their compliances. ``outside`` marks cells that are not part of
    the design domain: void, and not counted in ``keep_fraction``. With ``cell_mm``, the edges
    of a 3-D cell, and loads in newtons, the result has ``max_von_mises_mpa``."""
    if not 0.0 < keep_fraction < 1.0:
        raise ValueError("keep_fraction must be in (0, 1)")
    if rmin < 1.0:
        raise ValueError("rmin is the filter radius in cells and must be >= 1 "
                         "(1 = no filter; 1.5 or more avoids checkerboards)")
    if penal < 1.0 or max_iter < 1:
        raise ValueError("penal and max_iter must each be >= 1")
    E0, Emin, n = 1.0, 1e-9, grid.n
    none = np.zeros(n, dtype=bool)
    outside = none if outside is None else outside
    void = outside | (none if passive is None else passive)
    solid = none if active is None else active & ~outside
    domain = n - int(outside.sum())
    target = keep_fraction * domain
    if solid.sum() > target:
        raise ValueError(
            f"keep_in covers {solid.sum()} cells > keep_fraction·N = {target:.1f}; "
            "raise keep_fraction or shrink keep_in")
    if n - void.sum() < target - 1e-9:
        raise ValueError(
            f"keep_out leaves {n - void.sum()} cells < keep_fraction·N = {target:.1f}; the "
            "volume target can't be met — lower keep_fraction or shrink keep_out")
    if (void & solid).any():
        raise ValueError(
            "keep_out and keep_in overlap — a cell cannot be both forced void and solid")
    fixed = np.unique(np.asarray(fixed, dtype=int))
    if len(fixed) and not 0 <= fixed[0] <= fixed[-1] < grid.ndof:
        raise ValueError(f"fixed dof outside 0..{grid.ndof - 1}")
    _check_supports(grid, fixed, cases, ~void)

    # The layout does not depend on the size of the load: solve for unit loads and scale
    # the compliance back, so newtons cannot overflow the update below.
    scale = float(np.abs(cases).max())
    F = cases / scale
    free = np.setdiff1d(np.arange(grid.ndof), fixed)
    F[fixed] = 0.0
    if not F.any(axis=0).all():
        raise ValueError("a load case acts only on fixed nodes, so it does no work")
    offs = _filter_offsets_3d(rmin)
    den = np.zeros(grid.shape)
    for off in offs:
        src, dst = _shift_slices(grid.shape, off[:3])
        den[dst] += off[3]

    # start at the volume target, uniform over the cells the optimizer may change
    x = np.zeros(n)
    x[solid] = 1.0
    free_cells = ~(void | solid)
    if free_cells.any():
        x[free_cells] = (target - solid.sum()) / free_cells.sum()
    start = x[free_cells].min(initial=1.0)
    first = backend = None
    change, it, solved = 1.0, 0, x
    while it < max_iter and change > tol:
        it += 1
        solved = x
        Evec = Emin + x ** penal * (E0 - Emin)
        U, backend = _solve_elastic(Evec, grid.KE, grid.edof, grid.ndof, free, F)
        Ue = U[grid.edof]                              # (n, element dofs, cases)
        ce = np.einsum("ijq,jk,ikq->iq", Ue, grid.KE, Ue)
        per_case = Evec @ ce
        c = float(per_case @ weights)
        if not (math.isfinite(c) and (per_case > 0).all()):
            raise ValueError("the stiffness matrix is singular for these supports: the "
                             "compliance came out negative or not finite")
        if first is None:
            first = c
        dc = -penal * x ** (penal - 1) * (E0 - Emin) * (ce @ weights)
        xd = (x * dc).reshape(grid.shape)
        num = np.zeros(grid.shape)
        for off in offs:                               # cone sensitivity filter
            src, dst = _shift_slices(grid.shape, off[:3])
            num[dst] += off[3] * xd[src]
        dc = (num / den).reshape(-1) / np.maximum(1e-3, x)
        # Optimality-Criteria update: bisection on the volume multiplier, which cannot
        # exceed the largest sensitivity (there every cell loses material)
        dc = np.maximum(-dc, 0.0)
        top, move = max(float(dc[free_cells].max(initial=0.0)), 1e-200), 0.2
        l1, l2, xnew = 0.0, top, x
        # the floor ends it when even every free cell full does not exceed the target
        while l2 > 1e-30 * top and (l2 - l1) / (l1 + l2) > 1e-4:
            lmid = 0.5 * (l1 + l2)
            xnew = np.maximum(0.0, np.maximum(x - move, np.minimum(1.0, np.minimum(
                x + move, x * np.sqrt(dc / lmid)))))
            xnew[void], xnew[solid] = 0.0, 1.0
            if xnew.sum() > target:
                l1 = lmid
            else:
                l2 = lmid
        change = float(np.max(np.abs(xnew - x)))
        x = xnew

    mass = float(x.sum()) / domain
    if abs(mass - keep_fraction) > 1e-3:
        raise ValueError(f"the volume target was lost: mass fraction {mass:.4f} against "
                         f"keep_fraction {keep_fraction:g}")
    warnings = []
    if change > tol:
        warnings.append(f"not converged in max_iter={max_iter} iterations (largest density "
                        f"change {change:.3g} > tol {tol:g}); raise max_iter")
    # does the material that is there join each load case to the supports?
    reached = _reached(grid, x >= 0.3, _touching(grid, fixed))
    if not F[np.unique(grid.edof[reached])].any(axis=0).all():
        warnings.append(
            "no clear material path from the loads to the supports. `loads` act together: "
            "loads that balance each other need no support. Give alternatives as load_cases")
    # exactly 0 is kept for cells that may not hold material; topology_to_solid reads it
    shown = np.where(void, 0.0, np.maximum(np.round(x, 4), 1e-4))
    x3 = shown.reshape(grid.shape).transpose(0, 2, 1)  # -> (nelz, nely, nelx)
    if grid.d == 2:
        x3 = x3[0]                                     # row 0 is the top row
    s2 = scale * scale
    stress = {}
    if cell_mm is not None:
        # a cell of density x carries its load in a fraction x of its volume, so the material
        # there is at x^p·E0·strain / x. This holds still when the grid is refined (180, 234 and
        # 224 MPa on 4, 8 and 12 cells of depth); the bare E0·strain does not (686, 355, 261).
        on = solved >= min(0.3, start)                 # before the layout forms, all of it is gray
        peak = (_von_mises(Ue[on], cell_mm) * solved[on, None] ** (penal - 1)).max(initial=0.0)
        stress = {"max_von_mises_mpa": float(f"{peak * scale:.4g}")}
    return {
        "nelx": grid.nelx, "nely": grid.nely,
        **({"nelz": grid.nelz} if grid.d == 3 else {}),
        "keep_fraction": keep_fraction,
        "iterations": it, "converged": change <= tol,
        "compliance": float(f"{c * s2:.9g}"),
        "compliance_initial": float(f"{first * s2:.9g}"),
        "compliance_per_case": [float(f"{v * s2:.9g}") for v in per_case],
        "mass_fraction": round(mass, 6),
        "change": round(change, 6),
        "gray_fraction": round(float(np.mean((x[~outside] > 0.1) & (x[~outside] < 0.9))), 4),
        "solver": backend,
        **stress,
        "strength": "not checked: a box of unit cells has no stress; give the part as `body`",
        "warnings": warnings,
        "density": x3.tolist(),
    }


def _problem(grid, load, fixed_dofs, loads, fixed_nodes, load_cases):
    """(fixed dofs, load matrix, case weights) from the caller's terms, with the default
    cantilever for whichever of supports and loads was not given."""
    if load is not None and loads is not None or fixed_dofs is not None and fixed_nodes is not None:
        raise ValueError("give load or loads, and fixed_dofs or fixed_nodes, not both")
    if load_cases is not None and (load is not None or loads is not None):
        raise ValueError("give the loads inside load_cases, not beside it")
    if load_cases is None:
        load_cases = [{"loads": loads if loads is not None else
                       [[grid.nelx, grid.nely - grid.nely // 2 if grid.d == 2 else grid.nely // 2,
                         grid.nelz // 2, "y", -1.0]]}]
    if not load_cases:
        raise ValueError("load_cases is empty")
    F = np.zeros((grid.ndof, len(load_cases)))
    for q, case in enumerate(load_cases):
        extra = set(case) - {"loads", "weight"} if isinstance(case, dict) else {"?"}
        if extra or not case.get("loads"):
            raise ValueError("each load case is {'loads': [[i,j,k,axis,value], ...], 'weight': 1}")
        for entry in case["loads"]:
            if len(entry) != 5 and not (grid.d == 2 and len(entry) == 4):
                raise ValueError("a load is [i, j, k, axis, value] ([i, j, axis, value] in 2-D), "
                                 f"got {entry!r}")
            F[grid.d * grid.node(entry[:-2]) + grid.axis(entry[-2]), q] += float(entry[-1])
    if load is not None:
        if not 0 <= int(load[0]) < grid.ndof:
            raise ValueError(f"load dof {load[0]} is outside 0..{grid.ndof - 1}")
        F[:] = 0.0
        F[int(load[0]), 0] = float(load[1])
    weights = np.array([float(case.get("weight", 1.0)) for case in load_cases])
    if (weights <= 0).any():
        raise ValueError("load case weights must be > 0")
    if fixed_dofs is None:
        if fixed_nodes is None:
            fixed_nodes = [[0, j, k] for k in range(grid.nelz + 1) for j in range(grid.nely + 1)]
        fixed_dofs = []
        for entry in fixed_nodes:
            held = range(grid.d)
            if isinstance(entry[-1], str):             # a roller: only these axes are held
                entry, held = entry[:-1], [grid.axis(a) for a in entry[-1]]
            fixed_dofs += [grid.d * grid.node(entry) + a for a in held]
    return fixed_dofs, F, weights


def simp_topology_2d(
    nelx: int = 60,
    nely: int = 20,
    keep_fraction: float = 0.4,
    penal: float = 3.0,
    rmin: float = 1.5,
    max_iter: int = 60,
    tol: float = 0.01,
    load=None,
    fixed_dofs=None,
    loads=None,
    fixed_nodes=None,
    keep_out=None,
    keep_in=None,
    load_cases=None,
) -> dict:
    """Minimum-compliance SIMP on a 2-D plane-stress grid.

    Same terms as :func:`simp_topology_3d` with the k index left out (or 0): node and
    element indices count from the lower-left corner, y up. ``load`` = [dof, value] and
    ``fixed_dofs`` give raw dofs instead: node n = i·(nely+1) + row (row 0 at the TOP) has
    dofs 2n (x) and 2n+1 (y up).

    Returns what the 3-D version does, with ``density`` a nely×nelx grid whose row 0 is
    the TOP row."""
    if nelx < 2 or nely < 2:
        raise ValueError("nelx and nely must each be >= 2")
    grid = _Grid(nelx, nely, 0)
    fixed, F, w = _problem(grid, load, fixed_dofs, loads, fixed_nodes, load_cases)
    return _simp(grid, fixed, F, w, keep_fraction, penal, rmin, max_iter, tol,
                 grid.cells(keep_out), grid.cells(keep_in))


def simp_topology_3d(
    nelx: int = 16,
    nely: int = 8,
    nelz: int = 4,
    keep_fraction: float = 0.3,
    penal: float = 3.0,
    rmin: float = 1.5,
    max_iter: int = 40,
    tol: float = 0.01,
    loads=None,
    fixed_nodes=None,
    keep_out=None,
    keep_in=None,
    load_cases=None,
) -> dict:
    """Minimum-compliance SIMP on a 3-D grid of trilinear hexahedra (top3d).

    Default boundary conditions are the 3-D cantilever: the whole x=0 face is
    clamped and a unit −y load is applied at the right-face centre node
    (nelx, nely//2, nelz//2). Override with:

    * ``loads`` — list of [i, j, k, axis, value] point loads at node (i, j, k)
      along axis 'x'|'y'|'z' (or 0|1|2), all acting at once.
    * ``load_cases`` — list of {loads, weight}: alternatives that never act together. The
      design minimizes the weighted sum of their compliances.
    * ``fixed_nodes`` — list of [i, j, k] nodes clamped in all dofs, or [i, j, k, 'x'] /
      'xy' ... to hold only those axes (default: every node of the x=0 face).
    * ``keep_out`` / ``keep_in`` — lists of half-open element-index boxes
      [i0, i1, j0, j1, k0, k1] forced void / forced solid.

    Unit cells and E = 1, so for a real part the deflection at the load is
    compliance / (F · E · cell size). The volume constraint Σx = keep_fraction·N is over
    the whole domain (keep-in cells count toward it).

    Returns {nelx, nely, nelz, keep_fraction, iterations, converged, compliance,
    compliance_initial, compliance_per_case, mass_fraction, change, gray_fraction, solver,
    warnings, density (nelz×nely×nelx nested list — density[k][j][i], j=0 at the BOTTOM)}.
    Raises ValueError on a problem without a meaningful answer: loose supports, no load, a
    load on void, an infeasible keep_in or keep_out."""
    if nelx < 2 or nely < 2 or nelz < 1:
        raise ValueError("need nelx >= 2, nely >= 2, nelz >= 1")
    grid = _Grid(nelx, nely, nelz)
    fixed, F, w = _problem(grid, None, None, loads, fixed_nodes, load_cases)
    return _simp(grid, fixed, F, w, keep_fraction, penal, rmin, max_iter, tol,
                 grid.cells(keep_out), grid.cells(keep_in))


def surface_facets(inside):
    """The exposed cell faces of a voxel part, each as its 4 nodes (i, j, k).
    ``inside`` is indexed [k, i, j] like the solver's cells."""
    pad = np.pad(inside, 1)
    core = (slice(1, -1),) * 3
    out = []
    # (axis of `inside`, i/j/k position of that axis in a node, the two in-face axes)
    for ax, a, (b, c) in ((1, 0, (1, 2)), (2, 1, (0, 2)), (0, 2, (0, 1))):
        for side in (0, 1):
            bare = inside & ~np.roll(pad, 1 - 2 * side, axis=ax)[core]
            k, i, j = np.nonzero(bare)
            corner = np.stack([i, j, k], -1)
            corner[:, a] += side
            quad = np.repeat(corner[:, None, :], 4, axis=1)
            quad[:, 1, b] += 1
            quad[:, 2, b] += 1
            quad[:, 2, c] += 1
            quad[:, 3, c] += 1
            out.append(quad)
    return np.concatenate(out)


def part_material(material=None, youngs_mpa=None, yield_mpa=None):
    """(E, strength, doubts) of a part in MPa: what the caller gave, else the card of
    ``material``. ``doubts`` are the values, or the pair, that no material, or not that one,
    can have."""
    card = materials.get(material) if material else None
    doubts = []
    out = []
    for name, given, band, keys in (("youngs_mpa", youngs_mpa, "youngs_mpa", ("youngs_mpa",)),
                                    ("yield_mpa", yield_mpa, "strength_mpa", ("yield_mpa", "uts_mpa"))):
        ref = next((v for k in keys if card and (v := materials.numeric(card, k))), None)
        doubts += [plausibility.outside(band, given, name)
                   or plausibility.far_from(name, given, ref, material, "MPa", plausibility.lost_digit(name, ref))]
        out.append(ref if given is None else float(given))
    e, sy = out
    # damp nylon and LDPE yield at 6 % of their modulus; under 200 MPa it may be a rubber
    if e and sy and e >= 200 and sy > 0.1 * e and not any(doubts):
        doubts.append(f"yield_mpa = {sy:g} is {100 * sy / e:.2g} % of the modulus, {e:g} MPa: no solid but rubber is that "
                      "springy (steel 0.1 to 1 %, plastics 2 to 6 %). Check the units: steel is 210 GPa and 250 MPa")
    return (*out, [w for w in doubts if w])


def _part_limits(r, size, youngs_mpa, yield_mpa):
    """Why linear elasticity does not hold for this layout under its real loads; also puts
    the comparison with the strength in ``r``."""
    why, peak = [], r["max_von_mises_mpa"]
    if yield_mpa:
        r["safety_factor"] = float(f"{yield_mpa / peak:.3g}") if peak else None
        r["strength"] = f"{peak:g} MPa in the most stressed cell against a strength of {yield_mpa:g} MPa"
        if peak > yield_mpa:
            why.append(f"the layout is stressed past yield: {r['strength']}. Minimum compliance does not see "
                       "strength: raise keep_fraction, enlarge the body or take a stronger material")
    else:
        r["strength"] = (f"not checked: {peak:g} MPa in the most stressed cell; give yield_mpa or material "
                         "to compare it")
        r["warnings"].append("strength was " + r["strength"])
        # carbon fibre breaks at 7000 MPa; in bulk, metals and glasses stay elastic to 2 % strain
        # at most (bulk metallic glass; the best steel 1.3 %)
        top = plausibility.BANDS["strength_mpa"][1]
        if youngs_mpa and youngs_mpa >= 20e3:
            top = min(top, 0.02 * youngs_mpa)
        if peak > top:
            why.append(f"{peak:g} MPa in the most stressed cell is past the strength of every solid"
                       + (f" of {youngs_mpa / 1000:g} GPa" if youngs_mpa else "") + f" (at most about {top:.0f} MPa): "
                       "the part breaks. Check force_n, in newtons, or give the part more material")
    if youngs_mpa and peak > 0.1 * youngs_mpa:         # linear and true stress differ by a tenth
        why.append(f"the most stressed cell strains by {100 * peak / youngs_mpa:.2g} %: small-strain theory holds to about "
                   "10 %. Check force_n and youngs_gpa, or give the part more material")
    sag = max(r.get("deflection_mm") or [0.0])
    if sag > 0.2 * max(size):                          # a cantilever's linear sag is then 4 % off
        why.append(f"it deflects {sag:g} mm, over a fifth of the part's {max(size):g} mm: small-deflection theory "
                   "does not hold. Check force_n and youngs_gpa, or stiffen the part")
    return why


def simp_topology_part(inside, cell_mm, fixed_nodes, load_cases, *, keep_fraction,
                       penal=3.0, rmin=1.5, max_iter=40, tol=0.01, keep_out=None,
                       keep_in=None, youngs_mpa=None, yield_mpa=None, doubts=()) -> dict:
    """SIMP over a voxelized part instead of a full box.

    ``inside``, ``keep_out`` and ``keep_in`` are cell masks indexed [k, i, j]; cells are
    ``cell_mm`` = (cx, cy, cz) bricks. Loads are in newtons. ``keep_fraction`` is of the
    part, not of its bounding box. With ``youngs_mpa`` the compliance is in N·mm and
    ``deflection_mm`` gives, per load case, the mean deflection under the loads.
    ``valid_range_ok`` is false past ``yield_mpa``, past any strength such a material can have,
    past small strains and deflections, and for the ``doubts`` of :func:`part_material`. Without
    a strength the layout stands, since it does not depend on one, and ``strength`` says so."""
    nelz, nelx, nely = inside.shape
    grid = _Grid(nelx, nely, nelz, cell_mm)
    fixed, F, w = _problem(grid, None, None, None, fixed_nodes, load_cases)
    r = _simp(grid, fixed, F, w, keep_fraction, penal, rmin, max_iter, tol,
              None if keep_out is None else (keep_out & inside).reshape(-1),
              None if keep_in is None else keep_in.reshape(-1), ~inside.reshape(-1), cell_mm)
    if youngs_mpa:
        for k in ("compliance", "compliance_initial"):
            r[k] /= youngs_mpa
        r["compliance_per_case"] = [c / youngs_mpa for c in r["compliance_per_case"]]
        r["deflection_mm"] = [
            float(f"{c / np.linalg.norm(f.reshape(-1, 3), axis=1).sum():.6g}")
            for c, f in zip(r["compliance_per_case"], F.T)]
    size = [n * c for n, c in zip((nelx, nely, nelz), cell_mm)]
    return plausibility.disown(r, [*doubts, *_part_limits(r, size, youngs_mpa, yield_mpa)])


def solid_voxels(density, threshold=None, cells=None, forbidden=None):
    """The cells to make solid: a mask shaped like ``density`` ([k][j][i]) that a CAD kernel
    can turn into a valid body, as {solid, threshold, filled, dropped}.

    Take ``threshold``, or ``cells`` to choose the threshold that keeps that many cells (a
    fixed 0.5 does not hold the optimized volume). Two cells that meet only along an edge
    make a non-manifold body, so one of the two empty cells beside the edge is filled, or,
    when both are ``forbidden``, the lighter solid cell is dropped."""
    d = np.asarray(density, dtype=float)
    forbidden = np.zeros(d.shape, dtype=bool) if forbidden is None else forbidden

    def repaired(t):
        s = (d >= t) & ~forbidden
        start = s.copy()
        for _ in range(100):
            clean = True
            for ax, bx in ((0, 1), (0, 2), (1, 2)):
                m = np.moveaxis(s, (ax, bx), (0, 1))   # views: writes land in s
                dv, fv = np.moveaxis(d, (ax, bx), (0, 1)), np.moveaxis(forbidden, (ax, bx), (0, 1))
                a, b, c, e = m[:-1, :-1], m[1:, 1:], m[:-1, 1:], m[1:, :-1]
                for on, (o1, o2) in (((a & b & ~c & ~e), ((0, 1), (1, 0))),
                                     ((c & e & ~a & ~b), ((0, 0), (1, 1)))):
                    for u, v, z in np.argwhere(on):
                        void = [(u + p, v + q, z) for p, q in (o1, o2)]
                        full = [(u + p, v + q, z) for p in (0, 1) for q in (0, 1)
                                if (p, q) not in (o1, o2)]
                        if any(m[q] for q in void) or not all(m[q] for q in full):
                            continue                   # already settled in this pass
                        clean = False
                        free = [q for q in void if not fv[q]]
                        if free:
                            m[max(free, key=lambda q: dv[q])] = True
                        else:
                            m[min(full, key=lambda q: dv[q])] = False
            if clean:
                return s, int((s & ~start).sum()), int((start & ~s).sum())
        raise ValueError("the thresholded field has edge-only contacts that cannot be closed; "
                         "use another threshold or a finer grid")

    if cells is None:
        s, filled, dropped = repaired(threshold)
    else:
        levels = np.unique(d[(d > 0) & ~forbidden])[::-1]
        if not levels.size:
            raise ValueError("the density field is empty")
        counts = np.array([int(((d >= t) & ~forbidden).sum()) for t in levels])
        near = levels[np.argsort(np.abs(counts - cells), kind="stable")[:6]]
        tried = [(t, *repaired(t)) for t in near]
        threshold, s, filled, dropped = min(tried, key=lambda r: abs(int(r[1].sum()) - cells))
    return {"solid": s, "threshold": float(threshold), "filled": filled, "dropped": dropped}


def density_to_rects(density, threshold: float = 0.5) -> dict:
    """Decompose a thresholded density field into axis-aligned solid rectangles.

    The modeller-side half of the topology follow-on: ``simp_topology_2d`` returns a
    ``density`` grid (geometry, not a solid); to hand it to the FreeCAD kernel as a
    real body each above-threshold cell must become a box. Tiling one box *per cell*
    would fuse thousands of coincident faces; instead this run-length-merges each row
    into maximal horizontal spans of solid cells, so the worker fuses O(runs) boxes
    rather than O(cells). Vertically-stacked runs still share faces, which a single
    ``removeSplitter`` cleans up after the fuse.

    ``density`` is the nely×nelx row-major grid from ``simp_topology_2d`` (values
    0..1, ``density[j][i]`` = column i of row j). A cell is solid when its value is
    ``>= threshold``. Returns ``{nelx, nely, threshold, solid_cells, rects}`` where
    each rect is ``(col0, row, width)`` — row ``row`` is solid across columns
    ``col0 .. col0+width-1``. ``solid_cells`` (= Σ width) over ``nelx*nely`` is the
    realized mass fraction at this threshold. Raises ValueError on an empty or ragged
    grid."""
    if not density or not density[0]:
        raise ValueError("density must be a non-empty 2-D grid")
    nely = len(density)
    nelx = len(density[0])
    rects = []
    for j, row in enumerate(density):
        if len(row) != nelx:
            raise ValueError(
                f"density rows must all be length {nelx}; row {j} has {len(row)}")
        i = 0
        while i < nelx:
            if row[i] >= threshold:
                i0 = i
                while i < nelx and row[i] >= threshold:
                    i += 1
                rects.append((i0, j, i - i0))
            else:
                i += 1
    return {
        "nelx": nelx, "nely": nely, "threshold": threshold,
        "solid_cells": sum(w for _, _, w in rects),
        "rects": rects,
    }


def density_to_boxes(density, threshold: float = 0.5) -> dict:
    """Decompose a thresholded 3-D density field into maximal axis-aligned boxes.

    The 3-D analogue of :func:`density_to_rects` for ``simp_topology_3d``'s
    ``density[k][j][i]`` voxel field: greedy run-length merge along x within each
    (k, j) row, then identical x-runs on consecutive rows merge into y-rects, and
    identical rects on consecutive layers merge into z-boxes — so the worker
    fuses O(boxes), not O(voxels). A voxel is solid when value >= ``threshold``.

    Returns {nelx, nely, nelz, threshold, solid_cells, boxes} where each box is
    (i0, j0, k0, w, h, d): solid over x ∈ [i0, i0+w), y ∈ [j0, j0+h),
    z ∈ [k0, k0+d). ``solid_cells`` = Σ w·h·d. Raises ValueError on an empty or
    ragged grid."""
    if not density or not density[0] or not density[0][0]:
        raise ValueError("density must be a non-empty 3-D grid")
    nelz = len(density)
    nely = len(density[0])
    nelx = len(density[0][0])

    def row_runs(row):
        runs, i = [], 0
        while i < nelx:
            if row[i] >= threshold:
                i0 = i
                while i < nelx and row[i] >= threshold:
                    i += 1
                runs.append((i0, i - i0))
            else:
                i += 1
        return runs

    layer_rects = []                                   # per k: [(i0, j0, w, h)]
    for k, layer in enumerate(density):
        if len(layer) != nely:
            raise ValueError(
                f"density layers must all be {nely} rows; layer {k} has {len(layer)}")
        open_rects: dict = {}                          # (i0, w) -> j_start
        rects = []
        for j, row in enumerate(layer):
            if len(row) != nelx:
                raise ValueError(
                    f"density rows must all be length {nelx}; "
                    f"layer {k} row {j} has {len(row)}")
            runs = set(row_runs(row))
            for key in list(open_rects):
                if key not in runs:                    # x-run ended -> emit rect
                    i0, w = key
                    j0 = open_rects.pop(key)
                    rects.append((i0, j0, w, j - j0))
            for key in runs:                           # new x-runs open here
                open_rects.setdefault(key, j)
        for (i0, w), j0 in open_rects.items():
            rects.append((i0, j0, w, nely - j0))
        layer_rects.append(rects)

    boxes = []                                         # (i0, j0, k0, w, h, d)
    open_boxes: dict = {}                              # (i0, j0, w, h) -> k_start
    for k, rects in enumerate(layer_rects):
        rect_set = set(rects)
        for key in list(open_boxes):
            if key not in rect_set:                    # rect ended -> emit box
                i0, j0, w, h = key
                k0 = open_boxes.pop(key)
                boxes.append((i0, j0, k0, w, h, k - k0))
        for key in rect_set:
            open_boxes.setdefault(key, k)
    for (i0, j0, w, h), k0 in open_boxes.items():
        boxes.append((i0, j0, k0, w, h, nelz - k0))
    return {
        "nelx": nelx, "nely": nely, "nelz": nelz, "threshold": threshold,
        "solid_cells": sum(w * h * d for _, _, _, w, h, d in boxes),
        "boxes": sorted(boxes, key=lambda b: (b[2], b[1], b[0])),
    }
