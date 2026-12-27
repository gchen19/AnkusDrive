"""Topology-optimization toys — oracles for ankusdrive.analysis.topology (SIMP).

Needs NumPy (a base dependency), so this runs under the venv lane like the render
tests. The grids are kept small because a dense FE solve runs every iteration (the
reason topology_optimize is async); the invariants checked are grid-independent:
the Optimality-Criteria update holds the volume fraction at keep_fraction exactly,
compliance falls from the uniform-density start, and more material yields a stiffer
(lower-compliance) result — the geometric gate from docs/SIMULATION_EXAMPLES.md §5.

Run:  .venv/bin/python3 tests/test_topology.py
"""
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import topology as topo  # noqa: E402


def test_holds_volume_and_reduces_compliance():
    # small grid: a dense FE solve runs every iteration (why it's async); the
    # invariants are grid-independent.
    r = topo.simp_topology_2d(nelx=10, nely=5, keep_fraction=0.4, max_iter=12)
    # OC enforces the volume constraint exactly each iteration
    assert abs(r["mass_fraction"] - 0.4) < 1e-2, r["mass_fraction"]
    # optimization makes the structure much stiffer than uniform gray
    assert r["compliance"] < 0.7 * r["compliance_initial"], r
    # well-formed density field in [0,1], shape (nely, nelx)
    assert len(r["density"]) == 5 and len(r["density"][0]) == 10, "grid shape"
    flat = [v for row in r["density"] for v in row]
    assert all(0.0 <= v <= 1.0 for v in flat), "densities out of [0,1]"


def test_keep_fraction_is_respected():
    for kf in (0.3, 0.5):
        r = topo.simp_topology_2d(nelx=8, nely=4, keep_fraction=kf, max_iter=10)
        assert abs(r["mass_fraction"] - kf) < 1e-2, (kf, r["mass_fraction"])


def test_more_material_is_stiffer():
    lean = topo.simp_topology_2d(nelx=10, nely=5, keep_fraction=0.3, max_iter=12)
    rich = topo.simp_topology_2d(nelx=10, nely=5, keep_fraction=0.5, max_iter=12)
    # more material -> lower compliance (stiffer) for the same load/domain
    assert rich["compliance"] < lean["compliance"], (lean["compliance"], rich["compliance"])


def test_input_validation():
    for bad in (
        lambda: topo.simp_topology_2d(nelx=1, nely=8, keep_fraction=0.4),
        lambda: topo.simp_topology_2d(nelx=8, nely=8, keep_fraction=0.0),
        lambda: topo.simp_topology_2d(nelx=8, nely=8, keep_fraction=1.0),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- against an independent code and the linearity of the problem --------------

def test_half_mbb_beam_matches_the_published_88_line_result():
    """Compliance 216.8 for the 60x20 half MBB beam (volume 0.5, penal 3, rmin 2.4): the
    Andreassen et al. example, and 216.789 in 103 iterations from a separate sparse code."""
    r = topo.simp_topology_2d(
        60, 20, 0.5, 3.0, 2.4, max_iter=200, loads=[[0, 20, "y", -1.0]],
        fixed_nodes=[[0, j, "x"] for j in range(21)] + [[60, 0, "y"]])
    assert r["converged"] and abs(r["compliance"] - 216.79) < 0.5, r["compliance"]


def test_the_layout_does_not_depend_on_the_size_of_the_load():
    """Linear elasticity: a load k times bigger gives k^2 the compliance and the same best
    layout. At 1e5 the volume constraint used to be lost and the design filled up."""
    for solve, kw in ((topo.simp_topology_2d, {"nelx": 16, "nely": 8}),
                      (topo.simp_topology_3d, {"nelx": 8, "nely": 4, "nelz": 2})):
        end = [kw["nelx"], 4, 0, "y"]
        one, big = (solve(**kw, keep_fraction=0.4, max_iter=15, loads=[[*end, -f]])
                    for f in (1.0, 1e6))
        assert big["density"] == one["density"], solve.__name__
        assert abs(big["mass_fraction"] - 0.4) < 1e-3, big["mass_fraction"]
        assert abs(big["compliance"] / one["compliance"] / 1e12 - 1) < 1e-6


def test_alternative_load_cases_are_not_added_together():
    """The two-load cantilever: a separate two-case code gives 37.5 for each load. As one
    case the loads cancel and the best design does not touch the wall."""
    up, down = [[20, 20, "y", 1.0]], [[20, 0, "y", -1.0]]
    kw = {"nelx": 20, "nely": 20, "keep_fraction": 0.4, "max_iter": 100}
    r = topo.simp_topology_2d(**kw, load_cases=[{"loads": up}, {"loads": down}])
    assert all(abs(c - 37.5) < 0.8 for c in r["compliance_per_case"]), r["compliance_per_case"]
    both = topo.simp_topology_2d(**kw, loads=up + down)
    assert any("load_cases" in w for w in both["warnings"]), both["warnings"]


def test_2d_takes_the_same_terms_as_3d():
    import numpy as np
    r = topo.simp_topology_2d(30, 10, 0.4, max_iter=10, keep_out=[[10, 20, 0, 4]],
                              keep_in=[[28, 30, 0, 2, 0, 1]], loads=[[30, 0, "y", -1.0]])
    d = np.array(r["density"])[::-1]                 # row 0 is the top: flip to j up
    assert d[:4, 10:20].max() == 0.0 and d[:2, 28:].min() == 1.0
    assert d[4:, 10:20].min() > 0.0, "0 is kept for cells that may not hold material"


def test_problems_without_an_answer_are_refused():
    box3 = {"nelx": 10, "nely": 5, "nelz": 2, "max_iter": 2}
    box2 = {"nelx": 20, "nely": 8, "max_iter": 2}
    for solve, kw, why in (
        (topo.simp_topology_3d, {**box3, "fixed_nodes": [[0, 0, 0]]}, "rotate"),
        (topo.simp_topology_2d, {**box2, "fixed_dofs": [0, 1]}, "rotate"),
        (topo.simp_topology_2d, {**box2, "fixed_nodes": [[0, 0, "y"], [20, 0, "y"]]}, "rigid"),
        (topo.simp_topology_3d, {**box3, "keep_out": [[8, 10, 0, 5, 0, 2]]}, "no material"),
        (topo.simp_topology_3d, {**box3, "keep_out": [[4, 5, 0, 5, 0, 2]]}, "no material"),
        (topo.simp_topology_2d, {**box2, "rmin": 0.0}, "rmin"),
        (topo.simp_topology_2d, {**box2, "load": [5, 0.0]}, "no load"),
        (topo.simp_topology_2d, {**box2, "load": [99999, 1.0]}, "outside"),
        (topo.simp_topology_2d, {**box2, "loads": [[20, 4, "z", 1.0]]}, "axis"),
    ):
        try:
            got = solve(**kw)
        except ValueError as e:
            assert why in str(e), (why, e)
        else:
            raise AssertionError(f"{kw} should have been refused, got {got['compliance']}")


def test_a_voxelized_bar_stretches_by_FL_over_EA():
    """A 40 x 10 x 20 mm steel bar pulled by 1000 N spread over its end: F L / (E A). Uniform
    material at penal 1 scales E by the density; bricks of unequal edges check the element."""
    import numpy as np
    inside = np.ones((4, 5, 4), dtype=bool)          # k, i, j: cells of 8 x 2.5 x 5 mm
    end = [[5, j, k, "x", 1000.0 * (0.5 if j in (0, 4) else 1) * (0.5 if k in (0, 4) else 1) / 16]
           for j in range(5) for k in range(5)]
    held = [[0, j, k, "x"] for j in range(5) for k in range(5)] + [[0, 0, 0], [0, 4, 0, "z"]]
    r = topo.simp_topology_part(inside, (8.0, 2.5, 5.0), held, [{"loads": end}],
                                keep_fraction=0.999, penal=1.0, max_iter=1, youngs_mpa=210e3)
    # deflection_mm is the work over the summed node loads, here the end's displacement
    exact = 1000.0 * 40.0 / (210e3 * 0.999 * 10.0 * 20.0)
    assert abs(r["deflection_mm"][0] / exact - 1) < 1e-3, (r["deflection_mm"], exact)


# --- density -> solid reconstruction (the modeller-side follow-on) ------------

def _bar(newtons, size=(60, 10, 20), n=(24, 4, 8), keep=0.3, **kw):
    """30 % of a bar clamped at x = 0 with a force down spread over its far face."""
    import numpy as np
    share = [[1 + (0 < q < m) for q in range(m + 1)] for m in n]
    loads = [[n[0], j, k, "z", -newtons * share[1][j] * share[2][k] / (4 * n[1] * n[2])]
             for j in range(n[1] + 1) for k in range(n[2] + 1)]
    return topo.simp_topology_part(
        np.ones((n[2], n[0], n[1]), bool), tuple(s / m for s, m in zip(size, n)),
        [[0, j, k] for j in range(n[1] + 1) for k in range(n[2] + 1)], [{"loads": loads}],
        **{"keep_fraction": keep, "max_iter": 12, **kw})


def test_stress_of_a_nearly_full_bar_is_the_beam_formula():
    """95 % of a 10 x 20 bar under 1000 N at 60 mm: 6 F L / (b h^2) = 90 MPa at the skin; the
    outermost Gauss point of 8 cells sits at 0.95 of the depth."""
    r = _bar(1000, keep=0.95, youngs_mpa=210e3, yield_mpa=355)
    assert 75 < r["max_von_mises_mpa"] < 105, r["max_von_mises_mpa"]
    assert abs(_bar(2000, keep=0.95)["max_von_mises_mpa"] / r["max_von_mises_mpa"] - 2) < 1e-3


def test_a_layout_past_yield_is_disowned():
    steel = {"youngs_mpa": 210e3}
    fine = _bar(500, **steel, yield_mpa=355)
    assert fine["valid_range_ok"] and "not checked" not in fine["strength"] and fine["safety_factor"] > 1.5, fine["strength"]
    for kw, word in (({"newtons": 3000, "yield_mpa": 235}, "past yield"), ({"newtons": 60000}, "every solid of 210 GPa"),
                     ({"newtons": 1e6, "youngs_mpa": None}, "every solid (at most about 10000 MPa)"),
                     # one iteration leaves every cell at 0.25, where no cell counted as stressed
                     ({"newtons": 2000, "keep": 0.25, "max_iter": 1, "yield_mpa": 355}, "past yield"),
                     # the caller's strength does not make 1200 MPa a small strain of a plastic
                     ({"newtons": 5000, "youngs_mpa": 2100, "yield_mpa": 2500}, "small-strain")):
        r = _bar(**{**steel, **kw})
        assert r["valid_range_ok"] is False and any(word in w for w in r["warnings"]), (kw, r["warnings"])
    # the layout does not depend on a strength, so not knowing one is said and no more
    unknown = _bar(3000, **steel)
    assert unknown["valid_range_ok"] and unknown["strength"].startswith("not checked"), unknown["strength"]
    assert any("yield_mpa or material" in w for w in unknown["warnings"]), unknown["warnings"]


def test_a_part_that_bends_out_of_shape_is_disowned():
    """A 100 x 20 x 5 strip of nylon: 40 N sag it by F L^3 / (3 E I) = 24 mm when full, 4 N by 2.4."""
    strip = dict(size=(100, 20, 5), n=(40, 8, 2), keep=0.6, youngs_mpa=2700, yield_mpa=70)
    r = _bar(40, **strip)
    assert not r["valid_range_ok"] and any("small-deflection" in w for w in r["warnings"]), (r["deflection_mm"], r["warnings"])
    assert _bar(4, **strip)["valid_range_ok"]


def test_the_material_of_a_part():
    e, sy, doubts = topo.part_material("Steel-A36")
    assert 190e3 < e < 215e3 and 240 < sy < 260 and not doubts
    assert topo.part_material("Steel-A36", None, 355) == (e, 355.0, [])
    assert topo.part_material() == (None, None, [])
    for args, word in ((("Steel-A36", 210.0), "Steel-A36"), ((None, 2.1e8), "youngs_mpa"), ((None, None, 2.5e8), "yield_mpa")):
        doubts = topo.part_material(*args)[2]
        assert len(doubts) == 1 and word in doubts[0], (args, doubts)
    # the pair can be wrong where each could be right: GPa into MPa, or a slipped digit
    for e, sy in ((210, 355), (2100, 355)):
        assert "of the modulus" in topo.part_material(None, e, sy)[2][0], (e, sy)
    for e, sy in ((200e3, 2400), (96e3, 1900), (70e3, 4000), (2700, 70), (1100, 60), (200, 12), (5, 20), (30e3, 3)):
        assert not topo.part_material(None, e, sy)[2], (e, sy)


def test_a_rubber_part_has_no_yield_strain():
    r = {"max_von_mises_mpa": 0.4, "deflection_mm": [3.0], "warnings": []}
    assert topo._part_limits(r, (60, 60, 60), 5.0, None) == []         # 8 % strain
    assert "small-strain" in topo._part_limits({**r, "max_von_mises_mpa": 0.8}, (60, 60, 60), 5.0, 20.0)[0]


def test_solid_voxels_close_edge_contacts_and_hold_the_volume():
    import numpy as np
    ring = np.array([[[1, 1, 1], [1, 0, 1], [1, 1, 0.2]]])
    got = topo.solid_voxels(ring, 0.5)               # (1,2) and (2,1) meet along one edge
    assert got["filled"] == 1 and got["solid"][0, 2, 2] and not got["solid"][0, 1, 1]
    barred = np.zeros(ring.shape, dtype=bool)
    barred[0, 1, 1] = barred[0, 2, 2] = True         # both empty cells are off limits
    got = topo.solid_voxels(ring, 0.5, forbidden=barred)
    assert got["dropped"] and not (got["solid"] & barred).any()
    field = np.linspace(0.01, 0.99, 60).reshape(3, 4, 5)
    for n in (6, 20, 45):
        assert abs(int(topo.solid_voxels(field, cells=n)["solid"].sum()) - n) <= 1


def test_a_volume_target_with_no_freedom_left_is_solved():
    """keep_in that uses all the material, or keep_out that leaves only what is needed: the
    volume multiplier went to zero and the job died on a division."""
    kept = topo.simp_topology_2d(nelx=20, nely=10, keep_fraction=0.5, keep_in=[[0, 20, 0, 5]],
                                 max_iter=5)
    assert kept["mass_fraction"] == 0.5, kept["mass_fraction"]
    left = topo.simp_topology_2d(nelx=20, nely=10, keep_fraction=0.5, keep_out=[[0, 20, 5, 10]],
                                 loads=[[20, 2, "y", -1.0]], max_iter=5)
    beam = 20 ** 3 / 3 / (5 ** 3 / 12) + 1.2 * 20 / (5 / 2.6)      # Timoshenko, 20 x 5, E = 1
    assert abs(left["compliance"] / beam - 1) < 0.04, (left["compliance"], beam)


def test_a_fractional_grid_index_is_refused():
    try:
        topo.simp_topology_2d(nelx=20, nely=10, loads=[[19.7, 5, "y", -1.0]])
    except ValueError as e:
        assert "whole" in str(e), e
    else:
        raise AssertionError("19.7 was taken as node 19")


def test_density_to_rects_run_length_merges_rows():
    grid = [
        [0.9, 0.9, 0.1, 0.8],   # cols 0-1 solid (run w2), col 2 void, col 3 solid (w1)
        [0.2, 0.6, 0.6, 0.6],   # col 0 void, cols 1-3 solid (run w3)
    ]
    dec = topo.density_to_rects(grid, threshold=0.5)
    assert dec["nelx"] == 4 and dec["nely"] == 2, dec
    # rects emitted row-major, left-to-right; gaps split runs
    assert dec["rects"] == [(0, 0, 2), (3, 0, 1), (1, 1, 3)], dec["rects"]
    # solid_cells counts thresholded cells == realized mass fraction numerator
    assert dec["solid_cells"] == 6, dec["solid_cells"]


def test_density_to_rects_full_grid_is_one_run_per_row():
    grid = [[1.0, 1.0, 1.0]] * 4          # 4 rows x 3 cols, all solid
    dec = topo.density_to_rects(grid, threshold=0.5)
    assert dec["rects"] == [(0, j, 3) for j in range(4)], dec["rects"]
    assert dec["solid_cells"] == 12, dec["solid_cells"]


def test_density_to_rects_threshold_excludes_gray():
    grid = [[0.49, 0.5, 0.51]]            # >= threshold is solid (cols 1,2)
    dec = topo.density_to_rects(grid, threshold=0.5)
    assert dec["rects"] == [(1, 0, 2)], dec["rects"]
    # a higher threshold drops the 0.5 cell, leaving only col 2
    assert topo.density_to_rects(grid, threshold=0.51)["rects"] == [(2, 0, 1)]


def test_density_to_rects_validation():
    for bad in (
        lambda: topo.density_to_rects([], threshold=0.5),
        lambda: topo.density_to_rects([[]], threshold=0.5),
        lambda: topo.density_to_rects([[1.0, 1.0], [1.0]], threshold=0.5),  # ragged
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- 3-D SIMP (P3 M5) -----------------------------------------------------------

def test_hex8_element_is_sound():
    import numpy as np
    KE = topo._hex8_stiffness(0.3)
    # symmetric, positive semi-definite, exactly 6 rigid-body zero modes
    assert np.allclose(KE, KE.T), "KE not symmetric"
    w = np.linalg.eigvalsh(KE)
    assert np.sum(np.abs(w) < 1e-9) == 6, f"expected 6 rigid-body modes, eigs {w[:8]}"
    assert w[0] > -1e-9, "KE not positive semi-definite"


def test_3d_holds_volume_and_reduces_compliance():
    r = topo.simp_topology_3d(nelx=8, nely=4, nelz=2, keep_fraction=0.35, max_iter=8)
    assert abs(r["mass_fraction"] - 0.35) < 1e-2, r["mass_fraction"]
    assert r["compliance"] < 0.7 * r["compliance_initial"], r
    # density[k][j][i] voxel field, values in [0,1]
    assert len(r["density"]) == 2 and len(r["density"][0]) == 4 \
        and len(r["density"][0][0]) == 8, "voxel field shape"
    flat = [v for layer in r["density"] for row in layer for v in row]
    assert all(0.0 <= v <= 1.0 for v in flat), "densities out of [0,1]"


def test_3d_more_material_is_stiffer():
    lean = topo.simp_topology_3d(nelx=8, nely=4, nelz=2, keep_fraction=0.25, max_iter=8)
    rich = topo.simp_topology_3d(nelx=8, nely=4, nelz=2, keep_fraction=0.5, max_iter=8)
    assert rich["compliance"] < lean["compliance"], (lean["compliance"], rich["compliance"])


def test_3d_mid_plane_load_gives_z_symmetric_design():
    import numpy as np
    # default load sits on the z mid-plane when nelz is even -> the optimized
    # density field must mirror about it (assembly, filter and OC are all
    # deterministic, so the symmetry is exact)
    r = topo.simp_topology_3d(nelx=8, nely=4, nelz=4, keep_fraction=0.3, max_iter=8)
    d = np.array(r["density"])
    assert float(np.abs(d - d[::-1]).max()) < 1e-6, "design not z-symmetric"


def test_3d_keep_out_stays_void_and_keep_in_stays_solid():
    import numpy as np
    ko = [2, 4, 1, 3, 0, 2]          # x 2..4, y 1..3, z 0..2 forced void
    ki = [6, 8, 0, 2, 0, 1]          # forced solid
    r = topo.simp_topology_3d(nelx=8, nely=4, nelz=2, keep_fraction=0.4,
                              max_iter=6, keep_out=[ko], keep_in=[ki])
    d = np.array(r["density"])       # (nelz, nely, nelx) = d[k][j][i]
    assert float(d[0:2, 1:3, 2:4].max()) == 0.0, "keep_out cell got material"
    assert float(d[0:1, 0:2, 6:8].min()) == 1.0, "keep_in cell lost material"
    # an infeasible keep_in (more cells than the volume budget) is rejected
    try:
        topo.simp_topology_3d(nelx=4, nely=4, nelz=2, keep_fraction=0.1,
                              max_iter=2, keep_in=[[0, 4, 0, 4, 0, 2]])
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for infeasible keep_in")


def test_3d_infeasible_keep_out_and_overlap_rejected():
    # keep_out that voids more than (1-keep_fraction)·N can't meet the volume target
    # — reject it (don't silently report converged below keep_fraction).
    try:
        topo.simp_topology_3d(nelx=10, nely=10, nelz=2, keep_fraction=0.6,
                              max_iter=2, keep_out=[[0, 7, 0, 10, 0, 2]])  # voids 70%
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for infeasible keep_out")
    # keep_out and keep_in cannot claim the same cell (forced void vs forced solid)
    try:
        topo.simp_topology_3d(nelx=10, nely=10, nelz=2, keep_fraction=0.5, max_iter=2,
                              keep_out=[[0, 3, 0, 3, 0, 2]], keep_in=[[0, 3, 0, 3, 0, 2]])
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for keep_out/keep_in overlap")
    # a feasible keep_out still hits the volume target
    r = topo.simp_topology_3d(nelx=10, nely=10, nelz=2, keep_fraction=0.4, max_iter=5,
                              keep_out=[[0, 2, 0, 2, 0, 1]])
    assert abs(r["mass_fraction"] - 0.4) < 0.02, r["mass_fraction"]


def test_3d_uniform_cantilever_matches_beam_theory():
    # The relative physics gate: a (near-)uniform-density cantilever's FE
    # compliance vs Euler-Bernoulli + Timoshenko shear, F·δ = F²L³/3EI + κF²L/GA.
    # Coarse trilinear hexes + a point load put the ratio near 1.08 on this grid;
    # the band documents the H8 discretization envelope (locking vs point-load
    # softening), not an exact identity.
    nelx, nely, nelz = 12, 4, 4
    r = topo.simp_topology_3d(nelx=nelx, nely=nely, nelz=nelz,
                              keep_fraction=0.95, penal=1.0, max_iter=1)
    c_fe = r["compliance_initial"] / 0.95          # E scales linearly at penal=1
    L, h, b, E, nu, F = float(nelx), float(nely), float(nelz), 1.0, 0.3, 1.0
    inertia = b * h ** 3 / 12.0
    shear = 1.2 * F * F * L / ((E / (2 * (1 + nu))) * b * h)
    c_beam = F * F * L ** 3 / (3 * E * inertia) + shear
    ratio = c_fe / c_beam
    assert 0.85 < ratio < 1.35, (c_fe, c_beam, ratio)


def test_3d_solver_backends_agree():
    import sys
    import importlib
    ref = topo.simp_topology_3d(nelx=6, nely=3, nelz=2, keep_fraction=0.4, max_iter=4)
    # hide scipy -> dense; then cap dense -> matrix-free Jacobi-PCG
    saved = {m: sys.modules.pop(m) for m in list(sys.modules)
             if m == "scipy" or m.startswith("scipy.")}
    sys.modules["scipy"] = None
    cap = topo._DENSE_DOF_CAP
    try:
        dense = topo.simp_topology_3d(nelx=6, nely=3, nelz=2, keep_fraction=0.4, max_iter=4)
        topo._DENSE_DOF_CAP = 0
        cg = topo.simp_topology_3d(nelx=6, nely=3, nelz=2, keep_fraction=0.4, max_iter=4)
    finally:
        topo._DENSE_DOF_CAP = cap
        del sys.modules["scipy"]
        sys.modules.update(saved)
        importlib.invalidate_caches()
    assert dense["solver"] == "dense" and cg["solver"] == "cg", (dense["solver"], cg["solver"])
    assert ref["solver"] in ("scipy", "dense"), ref["solver"]
    for other in (dense, cg):
        assert abs(other["compliance"] - ref["compliance"]) < 1e-4 * ref["compliance"], \
            (ref["compliance"], other["compliance"], other["solver"])


def test_3d_input_validation():
    for bad in (
        lambda: topo.simp_topology_3d(nelx=1, nely=4, nelz=2),
        lambda: topo.simp_topology_3d(nelx=4, nely=4, nelz=0),
        lambda: topo.simp_topology_3d(nelx=4, nely=4, nelz=2, keep_fraction=1.0),
        lambda: topo.simp_topology_3d(nelx=4, nely=4, nelz=2, max_iter=2,
                                      loads=[[99, 0, 0, "y", -1.0]]),
        lambda: topo.simp_topology_3d(nelx=4, nely=4, nelz=2, max_iter=2,
                                      loads=[[4, 2, 1, "q", -1.0]]),
        lambda: topo.simp_topology_3d(nelx=4, nely=4, nelz=2, max_iter=2,
                                      keep_out=[[0, 1, 0, 1]]),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- 3-D density -> boxes (the voxel analogue of density_to_rects) -------------

def test_density_to_boxes_merges_full_grid_to_one_box():
    full = [[[1.0] * 3] * 2] * 2                     # nelz=2, nely=2, nelx=3
    dec = topo.density_to_boxes(full, threshold=0.5)
    assert dec["boxes"] == [(0, 0, 0, 3, 2, 2)], dec["boxes"]
    assert dec["solid_cells"] == 12, dec["solid_cells"]


def test_density_to_boxes_l_shape_exact_cover():
    g = [[[1, 1, 0], [1, 1, 0]],                     # layer 0: 2x2 block
         [[1, 1, 0], [1, 1, 1]]]                     # layer 1: block + 1 extra run
    dec = topo.density_to_boxes(g, threshold=0.5)
    assert dec["solid_cells"] == 9, dec
    # boxes are disjoint and cover exactly the solid voxels
    covered = set()
    for (i0, j0, k0, w, h, d) in dec["boxes"]:
        for k in range(k0, k0 + d):
            for j in range(j0, j0 + h):
                for i in range(i0, i0 + w):
                    assert (i, j, k) not in covered, "boxes overlap"
                    covered.add((i, j, k))
    solid = {(i, j, k) for k in range(2) for j in range(2) for i in range(3)
             if g[k][j][i] >= 0.5}
    assert covered == solid, (covered, solid)


def test_density_to_boxes_validation():
    for bad in (
        lambda: topo.density_to_boxes([], threshold=0.5),
        lambda: topo.density_to_boxes([[]], threshold=0.5),
        lambda: topo.density_to_boxes([[[]]], threshold=0.5),
        lambda: topo.density_to_boxes([[[1, 1], [1, 1]], [[1, 1]]]),       # ragged layer
        lambda: topo.density_to_boxes([[[1, 1], [1]]]),                    # ragged row
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- runner -------------------------------------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    tests = _discover()
    failures = []
    t_suite = time.time()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, e, traceback.format_exc()))
            print(f"  FAIL {name:48s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:48s} ({time.time() - t0:.2f}s)")

    print()
    total = time.time() - t_suite
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, _, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(tests)}/{len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
