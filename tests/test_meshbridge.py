"""Geometry-bridge toys (P3 M4) — case generation + the solver-backed relative gates.

Two tiers, both runnable on the no-FreeCAD lane:
  * **structure** (always): the bridged-body .sif binds the convective BC to the
    given FreeCAD face tags with mm→m Coordinate Scaling; the snappy case's
    background box strictly contains the solid; the multi-region STL is closed and
    its signed volume is the cylinder's; command builders and parsers behave. Pure
    string/geometry checks, no solver.
  * **solver-backed** (when the binaries resolve, else SKIP):
      - Elmer path: the committed Gmsh box UNV (tests/fixtures/box20_coarse.unv —
        a 20 mm cube meshed by FreeCAD's GmshTools, face groups intact) through
        ElmerGrid + ElmerSolver as a plane wall (convection on faces 1+2 = x=0 and
        x=20 mm) must match `thermal_transient_1d` (Heisler) — the kickoff's
        relative gate "mesh-from-FreeCAD == parametric/analytic".
      - OpenFOAM path: the pure-Python closed cylinder STL through blockMesh +
        snappyHexMesh + simpleFoam must reproduce Hagen–Poiseuille within 10 %
        on the developed-profile estimator (measured 0.6 % at Re=50).

Run:  python3 tests/test_meshbridge.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from re import search

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.analysis import cfd  # noqa: E402
from ankusdrive.analysis import meshbridge as mb  # noqa: E402
from ankusdrive.analysis import openfoam  # noqa: E402
from ankusdrive.analysis import thermal  # noqa: E402
from tests.heavy_solve import skip_heavy  # noqa: E402

_FIXTURE_UNV = Path(__file__).resolve().parent / "fixtures" / "box20_coarse.unv"


# --- structure: Elmer half ------------------------------------------------------

def test_body_sif_binds_face_tags_and_scales_mm():
    sif = mb.body_transient_sif(
        k=200.0, rho=2700.0, cp=900.0, h_conv=10000.0,
        t_initial_c=100.0, t_ambient_c=25.0, dt=0.005, n_steps=120,
        convection_tags=[1, 2])
    for token in ("Coordinate System = Cartesian 3D",
                  "Coordinate Scaling = 0.001",
                  "Target Boundaries(2) = 1 2",
                  "Heat Transfer Coefficient = 10000",
                  "External Temperature = 25",
                  "Heat Conductivity = 200",
                  "Operator 1 = max", "Operator 2 = min",
                  "Timestep Intervals = 120"):
        assert token in sif, f"missing {token!r}"


def test_body_case_writes_sif_and_elmergrid_argv():
    with tempfile.TemporaryDirectory() as d:
        built = mb.write_body_transient_case(
            d, k=200, rho=2700, cp=900, h_conv=10000, duration_s=0.6,
            convection_tags=[1, 2])
        assert os.path.isfile(os.path.join(d, "case.sif"))
        assert open(os.path.join(d, "ELMERSOLVER_STARTINFO"), encoding="utf-8").read().strip() == "case.sif"
        assert built["elmergrid_argv"] == [
            "ElmerGrid", "8", "2", "body.unv", "-out", "bodymesh", "-autoclean"]
        assert abs(built["dt"] - 0.005) < 1e-12 and built["n_steps"] == 120


def test_parse_minmax_scalars_reads_last_row():
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "scalars.dat"), "w", encoding="utf-8").write(
            "9.9e1 9.0e1\n9.058932393949E+001 7.653637074115E+001\n")
        r = mb.parse_minmax_scalars(d)
        assert abs(r["t_max_c"] - 90.58932393949) < 1e-9
        assert abs(r["t_min_c"] - 76.53637074115) < 1e-9
        assert r["n_steps_written"] == 2
        assert mb.parse_minmax_scalars(d, "missing.dat") is None


def test_mesh_boundary_count_guards_zero():
    with tempfile.TemporaryDirectory() as d:
        mdir = os.path.join(d, "case")
        os.makedirs(mdir)
        # mesh.header line 1 = "n_nodes n_bulk n_boundary"
        open(os.path.join(mdir, "mesh.header"), "w", encoding="utf-8").write("729 384 104\n3\n")
        assert mb.mesh_boundary_count(d, "case") == 104        # healthy mesh
        open(os.path.join(mdir, "mesh.header"), "w", encoding="utf-8").write("729 384 0\n3\n")
        assert mb.mesh_boundary_count(d, "case") == 0          # the silent-zero failure
        assert mb.mesh_boundary_count(d, "absent") == 0        # missing header -> 0


def test_sif_validation():
    ok = dict(k=1, rho=1, cp=1, h_conv=1, t_initial_c=1, t_ambient_c=0,
              dt=0.1, n_steps=2, convection_tags=[1])
    for bad in (dict(ok, k=0), dict(ok, dt=0), dict(ok, n_steps=0),
                dict(ok, convection_tags=[]), dict(ok, convection_tags=[0])):
        try:
            mb.body_transient_sif(**bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")


def test_schedule_keeps_the_heat_of_a_pulse():
    """A table reaches the deck as each step's mean, so the heat put in is the pulse's own
    even when its edge falls inside a step."""
    text = mb._scaled(10.0, [[0, 1], [12, 1], [12, 0]], dt=5.0, n_steps=6)
    rows = [tuple(map(float, ln.split())) for ln in text.splitlines()[2:-1]]
    assert [t for t, _q in rows] == [0, 5, 10, 15, 20, 25, 30], text
    # steps 5 and 10 whole up to 12 s: 10 W over 7.5..12 is 90 % of the step round 10 s
    assert [q for _t, q in rows[1:]] == [10, 9, 0, 0, 0, 0], rows
    ramp = mb._scaled(1.0, [[0, 0], [100, 1]], dt=10.0, n_steps=10)
    assert abs(float(ramp.splitlines()[7].split()[1]) - 0.5) < 1e-12, ramp   # t = 50 s


def test_body_conditions_are_checked():
    ok = [{"faces": [1], "flux_w": 5}, {"faces": [2], "h": 10, "t_ambient_c": 25}]
    mb.check_conditions("thermal", ok)
    for physics, bad in (
        ("thermal", []), ("thermal", ok[:1]),                                 # no way out
        ("thermal", [{"faces": [1], "h": 10}]),                                # no ambient
        ("thermal", [{"faces": [1], "hc": 10, "h": 1, "t_ambient_c": 1}]),    # a typo
        ("thermal", [{"faces": [1], "power_w": 5}, ok[1]]),
        ("thermal", [dict(ok[0], area_m2=1e-4), ok[1]]),                      # keys that did nothing
        ("thermal", [dict(ok[0], t_ambient_c=90), ok[1]]),
        ("thermal", [dict(ok[0], solids=[1]), ok[1]]),
        ("thermal", [ok[0], {"faces": [2], "temperature_c": "300 K"}]),
        ("thermal", [{"faces": [1], "temperature_c": -300}]),
        ("thermal", [ok[1], {"power_w": 1, "schedule": [[0, 1]]}]),           # steady
        ("current", [{"faces": [1], "voltage_v": 1}]),
        ("electrostatic", [{"faces": [1], "voltage_v": 1}, {"faces": [2], "voltage_v": 1}]),
        ("magnetic", ok),
    ):
        try:
            mb.check_conditions(physics, bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {physics} {bad}")


def test_what_no_solid_has_is_doubted():
    film, held = {"h": 500, "t_ambient_c": 25}, {"temperature_c": 100}
    al = {"k": 167, "rho": 2700, "cp": 896}
    assert mb.input_doubts("thermal", [("AL6061-T6", al), (None, {"k": 25})], [film, held]) == []
    assert mb.input_doubts("current", [("ABS", {"sigma": 100}), (None, {"sigma": 1e6}), ("sea water", {"sigma": 4}), (None, {"sigma": 6e9})], []) == []
    assert "sigma = 6e+09" in mb.unsettled("current", [(None, {"sigma": 1e6}), (None, {"sigma": 6e9})])
    assert "'rail'" in mb.unsettled("current", [("rail", {"sigma": 5.8})])
    assert mb.unsettled("current", [("copper", {"sigma": 5.8e7})]) is None is mb.unsettled("thermal", [(None, {"k": 6e9})])
    assert mb.input_doubts("electrostatic", [(None, {"eps_r": 3.9})], []) == []
    for words, args in (("Copper", ("thermal", [("Copper", {"k": 3.98})], [])), ("rho", ("thermal", [(None, {**al, "rho": 2.7})], [])),
                        ("condition 2: h = .*temperature_c", ("thermal", [(None, al)], [held, {**film, "h": 1e6}])),
                        ("sigma", ("current", [(None, {"sigma": 5.8})], [])), ("eps_r", ("electrostatic", [(None, {"eps_r": 1e6})], []))):
        why = mb.input_doubts(*args)
        assert len(why) == 1 and search(words, why[0]), (words, why)
    assert mb.result_doubts("thermal", {"t_max_c": 90.0, "t_min_c": 25.0}, [], ["AL6061-T6"]) == []
    assert "t_max_c" in mb.result_doubts("thermal", {"t_max_c": 5e5, "t_min_c": 25.0}, [], [None])[0]
    assert "t_initial_c" in mb.input_doubts("thermal", [(None, al)], [film], 9000.0)[0]
    # 1 mm of eps_r 3 at 10 kV, then at 10 GV
    energy = [0.5 * 8.854e-12 * 3 * 1e-6 * (v / 1e-3) ** 2 for v in (1e4, 1e10)]
    assert mb.result_doubts("electrostatic", {"energy_j": energy[0]}, [], [None], 3e-6) == []
    assert "V/m" in mb.result_doubts("electrostatic", {"energy_j": energy[1]}, [], [None], 3e-6)[0]
    volt = [{"voltage_v": 1, "area_m2": 1e-5}, {"voltage_v": 0, "area_m2": 1e-5}]
    assert mb.driven_note({"current_a": 100.0}, volt) is None and "resistance_ohm holds" in mb.driven_note({"current_a": 1.4e5}, volt)
    bar = {"current_a": 100, "area_m2": 1e-5}
    assert mb.result_doubts("current", {}, [bar, {"voltage_v": 48, "area_m2": 1e-5}], [None]) == []
    assert "A/mm2" in mb.result_doubts("current", {}, [{**bar, "current_a": 1e5}], [None])[0]


def test_overshoot_is_measured_against_the_possible_range():
    cool = [{"h": 5, "t_ambient_c": 25}]
    assert mb.temperature_overshoot({"t_max_c": 199, "t_min_c": 60}, cool, 200) == 0
    assert abs(mb.temperature_overshoot({"t_max_c": 235, "t_min_c": 60}, cool, 200) - 0.2) < 1e-12
    heated = cool + [{"power_w": 10}]
    assert mb.temperature_overshoot({"t_max_c": 235, "t_min_c": 60}, heated, 200) == 0


# --- structure: OpenFOAM half ----------------------------------------------------

def test_cylinder_stl_is_closed_and_has_the_right_volume():
    import math
    D, L = 0.01, 0.1
    regions = mb.cylinder_stl_regions(D, L, n_segments=64)
    assert set(regions) == {"walls", "inlet", "outlet"}
    tris = [t for tris in regions.values() for t in tris]
    # closed 2-manifold: every directed edge appears exactly once (its reverse on
    # the neighbouring facet)
    edges = {}
    for a, b, c in tris:
        for p, q in ((a, b), (b, c), (c, a)):
            edges[(p, q)] = edges.get((p, q), 0) + 1
    assert all(n == 1 for n in edges.values()), "directed edge repeated"
    assert all((q, p) in edges for (p, q) in edges), "open (boundary) edge"
    # divergence theorem: signed volume == cylinder volume (outward normals)
    vol = 0.0
    for a, b, c in tris:
        vol += (a[0] * (b[1] * c[2] - b[2] * c[1])
                - a[1] * (b[0] * c[2] - b[2] * c[0])
                + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    exact = math.pi * (D / 2) ** 2 * L
    # the inscribed polygon underestimates the circle by sin(x)/x, ~0.16% at 64 seg
    assert 0.99 * exact < vol < 1.001 * exact, (vol, exact)
    stl_lines = mb.ascii_stl_regions(regions).splitlines()
    assert stl_lines.count("solid walls") == 1, "one named solid per region"
    assert stl_lines.count("endsolid outlet") == 1
    assert sum(1 for ln in stl_lines if ln.startswith("  facet normal")) == len(tris)


def test_snappy_case_box_contains_solid_and_names_regions():
    files = mb.snappy_internal_case_files(
        bbox_min_m=(-0.005, -0.005, 0.0), bbox_max_m=(0.005, 0.005, 0.1),
        inlet_velocity_m_s=(0, 0, 0.005), nu_m2_s=1e-6)
    assert set(files) >= {"system/blockMeshDict", "system/snappyHexMeshDict",
                          "0/U", "0/p", "system/controlDict", "system/fvSchemes",
                          "system/fvSolution", "constant/transportProperties",
                          "constant/turbulenceProperties"}
    bm = files["system/blockMeshDict"]
    # the background box is grown by the margin on every side
    assert "(-0.0075 -0.0075 -0.025)" in bm, bm
    assert "(0.0075 0.0075 0.125)" in bm, bm
    sn = files["system/snappyHexMeshDict"]
    for token in ("name walls;", "name inlet;", "name outlet;",
                  "patchInfo { type wall; }", "patchInfo { type patch; }",
                  "implicitFeatureSnap true"):
        assert token in sn, f"missing {token!r}"
    # the seed is the solid's centre NUDGED off the background grid: the exact centre
    # of a symmetric solid lands on a cell vertex, which snappyHexMesh v2512 rejects
    # outright ("Point (...) is not inside the mesh or on a face or edge")
    seed = [float(v) for v in sn.split("locationInMesh (")[1].split(")")[0].split()]
    cell = 0.01 / 8.0                                   # min bbox dim / 8
    assert all(0 < abs(s - c) < cell for s, c in zip(seed, (0.0, 0.0, 0.05))), seed
    assert "fixedValue; value uniform (0 0 0.005)" in files["0/U"]
    assert mb.snappy_mesh_cmds() == [["blockMesh"], ["snappyHexMesh", "-overwrite"],
                                     ["simpleFoam"]]


def test_a_seed_on_a_bore_axis_leaves_the_cell_faces():
    """The solver_bench air bore: 15 mm across in six cells, so the axis is a line of cell edges.
    snappyHexMesh found that seed on amd64 and stopped on arm64."""
    def seed_of(point):
        files = mb.snappy_internal_case_files(
            bbox_min_m=(-0.005, -0.005, 0.0), bbox_max_m=(0.005, 0.005, 0.04), base_cell_m=0.0025,
            inlet_velocity_m_s=(0, 0, 80.0), nu_m2_s=1.5e-5, location_in_mesh_m=point)
        text = files["system/snappyHexMeshDict"].split("locationInMesh (")[1].split(")")[0]
        return [float(v) for v in text.split()]

    fine = 0.0025 / 4                                   # the walls are refined twice
    for point in ((0.0, 0.0, 0.001525), (1e-12, -1e-12, 0.02), (0.00125, 0.000625, 0.0)):
        got = seed_of(point)
        for value, was, low in zip(got, point, (-0.0075, -0.0075, -0.01)):
            at = (value - low) / fine
            assert abs(at - round(at)) > 0.099, (point, got)
            assert abs(value - was) <= 0.11 * fine, (point, got)
    clear = (0.0002, -0.0003, 0.00153)                  # off every plane: used as given
    assert seed_of(clear) == list(clear)


def test_snappy_case_validation():
    ok = dict(bbox_min_m=(0, 0, 0), bbox_max_m=(1, 1, 1),
              inlet_velocity_m_s=(1, 0, 0), nu_m2_s=1e-6)
    for bad in (dict(ok, bbox_max_m=(0, 1, 1)),
                dict(ok, inlet_velocity_m_s=(0, 0, 0)),
                dict(ok, nu_m2_s=0),
                dict(ok, margin_frac=0)):
        try:
            mb.snappy_internal_case_files(**bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")
    for bad_regions in ({}, {"walls": []}, {"bad name": [((0,) * 3,) * 3]}):
        try:
            mb.ascii_stl_regions(bad_regions)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad_regions}")


# --- structure: the external half (the virtual wind tunnel, issue #223) ----------

def test_internal_case_takes_turbulence_and_several_outlets():
    kw = dict(bbox_min_m=(0, 0, 0), bbox_max_m=(0.1, 0.02, 0.02), nu_m2_s=1e-6,
              inlet_velocity_m_s=(2.0, 0, 0), outlets=("outlet_3", "outlet_7"))
    files = mb.snappy_internal_case_files(turbulence="kOmegaSST", hydraulic_diameter_m=0.02, **kw)
    assert "kOmegaSST" in files["constant/turbulenceProperties"]
    for name in ("0/U", "0/p", "0/k", "0/omega", "0/nut", "system/snappyHexMeshDict"):
        assert "outlet_3" in files[name] and "outlet_7" in files[name], name
    for port in ("inlet", "outlet_3", "outlet_7"):
        assert f"p_{port}" in files["system/controlDict"], port
    # k = 1.5 (5 % of 2 m/s)^2
    assert "internalField uniform 0.015;" in files["0/k"], files["0/k"]
    laminar = mb.snappy_internal_case_files(**kw)
    assert "laminar" in laminar["constant/turbulenceProperties"] and "0/k" not in laminar
    try:
        mb.snappy_internal_case_files(base_cell_m=1e-4, **dict(kw, bbox_max_m=(1, 1, 1)))
    except ValueError as e:
        assert "base_cell_mm" in str(e), e
    else:
        raise AssertionError("a 1e12-cell background should be refused")


def test_slender_body_is_refined_before_its_surface_is_looked_for():
    """A cell of half the LENGTH steps over a 4:1 body: a first snappy pass must bring the
    cell near it under 0.7 of its width, the spacing at which some grid node always falls
    inside a circle of that diameter."""
    kw = dict(freestream_velocity_m_s=(1, 0, 0), nu_m2_s=1e-5, rho_kg_m3=1.0)
    with tempfile.TemporaryDirectory() as d:
        built = mb.write_snappy_external_case(
            d, stl_text="solid walls\nendsolid walls\n", bbox_min_m=(-0.1, -0.025, -0.025),
            bbox_max_m=(0.1, 0.025, 0.025), **kw)
        near = built["domain"]["body_refine"]
        assert built["domain"]["base_cell_m"] / 2 ** near <= 0.7 * 0.05, built
        assert [c[0] for c in built["cmds"]] == ["blockMesh", "snappyHexMesh", "snappyHexMesh", "simpleFoam"]
        first = Path(d, "system", "snappyHexMeshDict.near").read_text(encoding="utf-8")
        # every cell the body touches has its centre in the box, however thin the body
        reach = float(first.split("min (")[1].split()[0])
        assert reach <= -0.1 - 0.5 * built["domain"]["base_cell_m"], first
        assert "triSurfaceMesh" not in first and f"(1e15 {near})" in first and "snap false" in first
    # a compact body needs neither the pass nor finer levels
    cube = mb.snappy_external_case_files(bbox_min_m=(0, 0, 0), bbox_max_m=(0.1, 0.1, 0.1), **kw)
    assert cube["domain"]["body_refine"] == 0
    assert "system/snappyHexMeshDict.near" not in cube["files"]


def test_projected_area_is_exact_for_convex_bodies():
    sph = mb.sphere_stl_triangles(0.01, n_lat=64, n_lon=128)
    exact = 3.141592653589793 * 0.005 ** 2
    got = mb.projected_area(sph, (1, 0, 0))
    assert abs(got / exact - 1.0) < 2e-3, (got, exact)   # faceting undershoots
    # direction-independence for a sphere, and no dependence on |direction|
    for d in ((0, 1, 0), (0, 0, 1), (1, 1, 1), (7, 0, 0)):
        assert abs(mb.projected_area(sph, d) / got - 1.0) < 5e-3, d
    # a box's silhouette is exactly the face it presents
    box = _box_triangles((0, 0, 0), (0.02, 0.01, 0.03))
    assert abs(mb.projected_area(box, (1, 0, 0)) - 0.01 * 0.03) < 1e-12
    assert abs(mb.projected_area(box, (0, 0, 1)) - 0.02 * 0.01) < 1e-12
    for bad in (([], (1, 0, 0)), (box, (0, 0, 0))):
        try:
            mb.projected_area(*bad)
        except ValueError:
            pass
        else:
            raise AssertionError("projected_area should have raised")


def _box_triangles(lo, hi):
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
             (2, 3, 7, 6), (0, 4, 7, 3), (1, 2, 6, 5)]
    out = []
    for a, b, c, d in quads:
        out.append((v[a], v[b], v[c]))
        out.append((v[a], v[c], v[d]))
    return out


def test_external_domain_follows_the_flow_direction():
    lo, hi = (-0.005,) * 3, (0.005,) * 3               # 10 mm cube of body
    x = mb.external_domain_box(lo, hi)                  # default +x
    assert abs(x["lo"][0] - (-0.055)) < 1e-12           # 5 L upstream
    assert abs(x["hi"][0] - 0.105) < 1e-12              # 10 L downstream
    assert abs(x["lo"][1] - (-0.055)) < 1e-12           # 5 L lateral
    back = mb.external_domain_box(lo, hi, flow_direction=(-1, 0, 0))
    assert abs(back["hi"][0] - 0.055) < 1e-12           # upstream is now +x
    assert abs(back["lo"][0] - (-0.105)) < 1e-12
    up = mb.external_domain_box(lo, hi, flow_direction=(0, 0, 3))
    assert abs(up["hi"][2] - 0.105) < 1e-12 and abs(up["lo"][2] - (-0.055)) < 1e-12
    # blockage: tight lateral padding trips the 5 % practice limit, roomy does not
    tight = mb.external_domain_box(lo, hi, lateral_factor=1.0)
    assert tight["blockage_ratio"] > 0.05 and tight["warnings"], tight
    assert not x["warnings"] and x["blockage_ratio"] < 0.05, x


def test_external_case_rejects_a_cell_that_would_mesh_an_empty_tunnel():
    """The load-bearing guard: snappyHexMesh finds a surface by background-cell EDGE
    intersection, so a cell as big as the body marks zero cells for refinement and the
    run completes rc=0 around an EMPTY tunnel, reporting ~1e-14 N as a converged drag.
    Verified live at cell = L. The builder must refuse, not produce that case."""
    lo, hi = (-0.005,) * 3, (0.005,) * 3               # L = 0.01 m
    assert mb.external_domain_box(lo, hi)["base_cell_m"] == 0.005      # default L/2
    assert mb.external_domain_box(lo, hi, base_cell_m=0.005)["n_cells"][0] > 4
    for bad_cell in (0.01, 0.02, -1.0):
        try:
            mb.external_domain_box(lo, hi, base_cell_m=bad_cell)
        except ValueError as e:
            if bad_cell > 0:
                assert "EMPTY tunnel" in str(e), e
        else:
            raise AssertionError(f"base_cell_m={bad_cell} should have raised")
    # a body thinner than the finest surface cell is warned about, not meshed away quietly
    thin = mb.snappy_external_case_files(
        bbox_min_m=(0, 0, 0), bbox_max_m=(0.1, 0.1, 0.0005),
        freestream_velocity_m_s=(10, 0, 0), nu_m2_s=1.5e-5, rho_kg_m3=1.2)
    assert any("thinnest dimension" in w for w in thin["domain"]["warnings"]), thin


def test_external_case_carves_the_body_out_and_measures_it():
    built = mb.snappy_external_case_files(
        bbox_min_m=(-0.005,) * 3, bbox_max_m=(0.005,) * 3,
        freestream_velocity_m_s=(12.0, 0.0, 0.0), nu_m2_s=1.5e-5, rho_kg_m3=1.204)
    files, dom = built["files"], built["domain"]
    for rel in ("system/blockMeshDict", "system/snappyHexMeshDict", "system/controlDict",
                "system/fvSchemes", "system/fvSolution", "0/U", "0/p",
                "constant/transportProperties", "constant/turbulenceProperties"):
        assert rel in files, rel
    snappy = files["system/snappyHexMeshDict"]
    # the seed point must sit OUTSIDE the body — that is what makes this external
    seed = [float(v) for v in
            snappy.split("locationInMesh (")[1].split(")")[0].split()]
    assert all(s < -0.005 for s in seed), seed
    assert all(abs(s - lo) < dom["base_cell_m"] for s, lo in zip(seed, dom["lo"]))
    assert "patchInfo { type wall; }" in snappy and "searchableBox" in snappy
    # one farfield patch, freestream pair, no-slip body
    assert "freestream;" in files["0/U"] and "freestreamValue" in files["0/U"]
    assert "walls    { type noSlip; }" in files["0/U"]
    assert "freestreamPressure" in files["0/p"]
    assert files["system/blockMeshDict"].count("farfield") == 1
    # the forces function object is what makes a force readable at all
    cd_text = files["system/controlDict"]
    assert "type            forces;" in cd_text and "rhoInf          1.204" in cd_text
    assert "patches         (walls);" in cd_text
    assert "writeInterval   1;" in cd_text      # never miss the converged sample
    assert "simulationType  laminar" in files["constant/turbulenceProperties"]
    # RANS overlay swaps the model in and adds the turbulence fields
    rans = mb.snappy_external_case_files(
        bbox_min_m=(-0.005,) * 3, bbox_max_m=(0.005,) * 3,
        freestream_velocity_m_s=(12.0, 0.0, 0.0), nu_m2_s=1.5e-5, rho_kg_m3=1.204,
        turbulence="kOmegaSST")["files"]
    assert "kOmegaSST" in rans["constant/turbulenceProperties"]
    for f in ("0/k", "0/omega", "0/nut"):
        assert f in rans and "walls" in rans[f], f
    assert "nutkWallFunction" in rans["0/nut"]


def test_external_case_validation_and_writer():
    good = dict(bbox_min_m=(-0.005,) * 3, bbox_max_m=(0.005,) * 3,
                freestream_velocity_m_s=(12.0, 0.0, 0.0), nu_m2_s=1.5e-5,
                rho_kg_m3=1.204)
    for bad in ({"freestream_velocity_m_s": (0, 0, 0)}, {"nu_m2_s": 0},
                {"rho_kg_m3": -1}, {"surface_refine": (3, 1)},
                {"bbox_max_m": (-0.01,) * 3}):
        try:
            mb.snappy_external_case_files(**{**good, **bad})
        except ValueError:
            pass
        else:
            raise AssertionError(f"snappy_external_case_files({bad}) should have raised")
    with tempfile.TemporaryDirectory() as d:
        tris = mb.sphere_stl_triangles(0.01)
        out = mb.write_snappy_external_case(
            d, stl_text=mb.ascii_stl_regions({"walls": tris}), **good)
        assert os.path.isfile(os.path.join(d, "constant", "triSurface", "body.stl"))
        assert os.path.isfile(os.path.join(d, "system", "snappyHexMeshDict"))
        assert out["cmds"] == [["blockMesh"], ["snappyHexMesh", "-overwrite"],
                               ["simpleFoam"]]
        assert abs(out["flow_direction"][0] - 1.0) < 1e-12
        assert abs(out["velocity_magnitude_m_s"] - 12.0) < 1e-12
    # the sphere twin itself must be a closed, correctly-sized surface
    for bad in ((0.0, 24, 48), (0.01, 2, 48), (0.01, 24, 3)):
        try:
            mb.sphere_stl_triangles(*bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"sphere_stl_triangles{bad} should have raised")


def test_forces_object_and_parser_resolve_drag_and_lift():
    text = openfoam.forces_function_object(patches=("walls", "tail"), rho_kg_m3=998.0,
                                           centre_of_rotation=(0.1, 0, 0))
    assert "patches         (walls tail);" in text and "rhoInf          998" in text
    assert "CofR            (0.1 0 0);" in text
    for bad in (dict(patches=(), rho_kg_m3=1.0), dict(patches=("a b",), rho_kg_m3=1.0),
                dict(patches=("a",), rho_kg_m3=0.0)):
        try:
            openfoam.forces_function_object(**bad)
        except ValueError:
            pass
        else:
            raise AssertionError("forces_function_object should have raised")

    with tempfile.TemporaryDirectory() as d:
        fdir = os.path.join(d, "postProcessing", "forces", "0")
        os.makedirs(fdir)
        # total = pressure + viscous; drag along +x = 3.0 N, lift along +z = 4.0 N
        with open(os.path.join(fdir, "force.dat"), "w", encoding="utf-8") as f:
            f.write("# Force\n# Time total_x total_y total_z ...\n")
            f.write("1\t2.5 0 4.0\t2.0 0 4.0\t0.5 0 0\n")
            f.write("2\t3.0 0 4.0\t2.4 0 4.0\t0.6 0 0\n")
        with open(os.path.join(fdir, "moment.dat"), "w", encoding="utf-8") as f:
            f.write("# Moment\n2\t0 1.5 0\t0 1.2 0\t0 0.3 0\n")
        r = openfoam.parse_forces(d, velocity_m_s=10.0, rho_kg_m3=2.0,
                                  reference_area_m2=0.1, reference_length_m=0.5)
        assert abs(r["drag_force_n"] - 3.0) < 1e-12, r
        assert abs(r["lift_force_n"] - 4.0) < 1e-12, r
        assert abs(r["drag_pressure_n"] - 2.4) < 1e-12
        assert abs(r["drag_viscous_n"] - 0.6) < 1e-12
        # q = 0.5*2*100 = 100, A = 0.1 -> denom = 10
        assert abs(r["cd"] - 0.3) < 1e-12 and abs(r["cl"] - 0.4) < 1e-12, r
        # drift: |2.5 - 3.0| / 3.0 = 16.7 %
        assert abs(r["force_drift_pct"] - 100.0 / 6.0) < 1e-9, r
        assert r["n_samples"] == 2
        # flow along -x flips the sign of drag
        back = openfoam.parse_forces(d, flow_direction=(-1, 0, 0))
        assert abs(back["drag_force_n"] + 3.0) < 1e-12
        assert back["cd"] is None                       # no reference state given
    assert openfoam.parse_forces(tempfile.mkdtemp()) is None


_LOG_CONVERGED = """\
Time = 144

smoothSolver:  Solving for Ux, Initial residual = 1.17e-08, Final residual = 7.8e-10, No Iterations 2
GAMG:  Solving for p, Initial residual = 2.72e-08, Final residual = 1.7e-10, No Iterations 2
ExecutionTime = 4.7 s

Time = 145

smoothSolver:  Solving for Ux, Initial residual = 9.1e-09, Final residual = 6.0e-10, No Iterations 2
smoothSolver:  Solving for Uy, Initial residual = 4.3e-09, Final residual = 2.0e-10, No Iterations 2
GAMG:  Solving for p, Initial residual = 3.0e-10, Final residual = 3.0e-10, No Iterations 0
SIMPLE solution converged in 145 iterations

End
"""

_LOG_RAN_OUT = """\
Time = 3000

smoothSolver:  Solving for Ux, Initial residual = 4.2e-03, Final residual = 8.8e-05, No Iterations 4
GAMG:  Solving for p, Initial residual = 7.7e-02, Final residual = 9.1e-04, No Iterations 11
ExecutionTime = 91 s

End
"""

_LOG_CHECKMESH_OK = """\
Mesh stats
    points:           23883
    faces:            63424
    cells:            19932
Checking geometry...
    Max aspect ratio = 2.83 OK.
    Mesh non-orthogonality Max: 30.03786958 average: 7.763974904
    Non-orthogonality check OK.
    Max skewness = 0.5930602261 OK.
Mesh OK.

End
"""

_LOG_CHECKMESH_BAD = """\
Mesh stats
    points:           900
    faces:            2100
    cells:            700
Checking geometry...
    Max aspect ratio = 812.4 OK.
    Mesh non-orthogonality Max: 88.71 average: 41.2
 ***Number of non-orthogonality errors: 214.
    Max skewness = 12.44 FAILED. 31 highly skew faces detected
 ***Max skewness check failed.
Failed 2 mesh checks.

End
"""


def test_parse_residuals_separates_converged_from_out_of_iterations():
    ok = openfoam.parse_residuals("", log_text=_LOG_CONVERGED)
    assert ok["converged"] is True and ok["iterations"] == 145, ok
    # the LAST initial residual per field is the level the solution settled at
    assert abs(ok["final_residuals"]["Ux"] - 9.1e-09) < 1e-20, ok["final_residuals"]
    assert abs(ok["final_residuals"]["p"] - 3.0e-10) < 1e-20, ok["final_residuals"]
    assert ok["fields"] == ["Ux", "Uy", "p"] and ok["max_residual"] == 9.1e-09

    # the case this whole layer exists for: a run that hit endTime looks identical in
    # its result fields and is NOT a converged steady solution
    ran_out = openfoam.parse_residuals("", log_text=_LOG_RAN_OUT)
    assert ran_out["converged"] is False and ran_out["iterations"] == 3000, ran_out
    assert ran_out["max_residual"] > 1e-3, ran_out          # visibly unconverged
    # a log that says neither must not claim either
    assert openfoam.parse_residuals("", log_text="Time = 12\n")["converged"] is None
    assert openfoam.parse_residuals("", log_text="") is None
    assert openfoam.parse_residuals(tempfile.mkdtemp()) is None


def test_parse_checkmesh_reads_the_verdict_from_the_text():
    ok = openfoam.parse_checkmesh("", log_text=_LOG_CHECKMESH_OK)
    assert ok["ok"] is True and ok["failed_checks"] == 0
    assert abs(ok["max_non_orthogonality_deg"] - 30.03786958) < 1e-9
    assert abs(ok["avg_non_orthogonality_deg"] - 7.763974904) < 1e-9
    assert abs(ok["max_skewness"] - 0.5930602261) < 1e-9
    assert ok["n_cells"] == 19932 and ok["n_points"] == 23883
    assert not ok["severe_warnings"]

    bad = openfoam.parse_checkmesh("", log_text=_LOG_CHECKMESH_BAD)
    assert bad["ok"] is False and bad["failed_checks"] == 2, bad
    assert bad["max_non_orthogonality_deg"] > 85 and bad["max_skewness"] > 4
    assert len(bad["severe_warnings"]) == 2, bad["severe_warnings"]
    assert openfoam.parse_checkmesh(tempfile.mkdtemp()) is None


def test_parse_yplus_measures_and_judges_against_the_wall_treatment():
    with tempfile.TemporaryDirectory() as d:
        ydir = os.path.join(d, "postProcessing", "yPlus", "0")
        os.makedirs(ydir)
        with open(os.path.join(ydir, "yPlus.dat"), "w", encoding="utf-8") as f:
            f.write("# y+ ()\n# Time\tpatch\tmin\tmax\taverage\n")
            f.write("145\twalls\t7.0998e-02\t1.5838e+00\t6.4476e-01\n")
            f.write("145\thub\t2.0e-01\t9.0e-01\t5.0e-01\n")
        raw = openfoam.parse_yplus(d)
        assert set(raw["patches"]) == {"walls", "hub"} and raw["time"] == "145"
        assert abs(raw["y_plus_max"] - 1.5838) < 1e-4
        assert raw["in_band"] is None and not raw["warnings"]   # no intent declared
        # y+ ~ 1.6 is a RESOLVED mesh: fine for low-Re, wrong for wall functions
        assert openfoam.parse_yplus(d, wall_treatment="resolved")["in_band"] is True
        wf = openfoam.parse_yplus(d, wall_treatment="wall_function")
        assert wf["in_band"] is False and wf["warnings"], wf
        assert "wall-function band" in wf["warnings"][0]
    assert openfoam.parse_yplus(tempfile.mkdtemp()) is None


def test_solve_converged_distinguishes_converged_from_out_of_iterations():
    assert openfoam.solve_converged(
        "Time = 219\nSIMPLE solution converged in 219 iterations\nEnd\n") is True
    assert openfoam.solve_converged("Time = 3000\nExecutionTime = 9 s\nEnd\n") is False
    assert openfoam.solve_converged("Time = 1200\nsmoothSolver: ...") is None
    assert openfoam.solve_converged("") is None


# --- solver-backed: the relative gates -------------------------------------------

def _run(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True)


def _run_foam_case(case_dir, cmds):
    """blockMesh/snappy/simpleFoam in ``case_dir`` through the platform substrate
    (``bash`` on Linux, ``wsl`` on Windows, ``multipass exec`` on macOS — which needs
    the case dir passed so it can cd into the VM-mounted path). Returns the proc."""
    bashrc = solvers.openfoam_bashrc()
    chain = " && ".join(" ".join(a) for a in cmds)
    script = (f"source '{bashrc}' >/dev/null 2>&1\n" if bashrc else "") + chain
    return subprocess.run(solvers.bash_argv(script, case_dir), cwd=case_dir,
                          stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)


def test_bridged_box_matches_heisler_oracle():
    """The kickoff's Elmer-path relative gate: a FreeCAD-meshed 20 mm cube (the
    committed UNV fixture, face groups intact) through ElmerGrid + ElmerSolver as a
    plane wall — convection on faces 1+2 (x=0, x=20 mm), the four lateral faces
    natural — must match the Heisler one-term oracle at Bi=0.5, Fo≈0.49 (measured
    0.2–0.9 % live; gate 3 %)."""
    if skip_heavy("Elmer/OpenFOAM mesh bridge"):
        return
    if not solvers.is_available("elmer") or not solvers.solver_file_exists(
            "elmer", solvers.sibling_bin(
                solvers.find_solver("elmer")["path"], "ElmerGrid", "elmer")):
        print("    SKIP — ElmerSolver/ElmerGrid not installed")
        return
    assert _FIXTURE_UNV.is_file(), f"missing fixture {_FIXTURE_UNV}"
    with tempfile.TemporaryDirectory() as d:
        shutil.copy(_FIXTURE_UNV, os.path.join(d, "body.unv"))
        built = mb.write_body_transient_case(
            d, k=200.0, rho=2700.0, cp=900.0, h_conv=10000.0, duration_s=0.6,
            convection_tags=[1, 2], t_initial_c=100.0, t_ambient_c=25.0)
        grid_argv = [solvers.sibling_bin(          # bare "ElmerGrid" isn't on PATH
            solvers.find_solver("elmer")["path"], "ElmerGrid", "elmer")] \
            + built["elmergrid_argv"][1:]
        grid = _run(solvers.solver_argv("elmer", grid_argv, d), d)
        assert grid.returncode == 0, grid.stdout[-800:] + grid.stderr[-800:]
        solve = _run(solvers.solver_argv(
            "elmer", [solvers.find_solver("elmer")["path"], built["sif"]], d), d)
        assert solve.returncode == 0, solve.stdout[-800:] + solve.stderr[-800:]
        parsed = mb.parse_minmax_scalars(d, built["scalars"])
        assert parsed, "no scalars written"

        oracle = thermal.thermal_transient_1d(
            half_thickness_mm=10.0, h_conv=10000.0, duration_s=0.6,
            k=200.0, rho=2700.0, cp=900.0, t_initial_c=100.0, t_ambient_c=25.0)
        assert oracle["one_term_valid"], oracle
        # compare excursions above ambient (offset-free)
        for solved, key in ((parsed["t_max_c"], "t_center_c"),
                            (parsed["t_min_c"], "t_surface_c")):
            ratio = (solved - 25.0) / (oracle[key] - 25.0)
            assert 0.97 < ratio < 1.03, (key, solved, oracle[key], ratio)
        print(f"    bridged box vs Heisler: center {parsed['t_max_c']:.2f} vs "
              f"{oracle['t_center_c']:.2f} C, surface {parsed['t_min_c']:.2f} vs "
              f"{oracle['t_surface_c']:.2f} C")


def test_bridged_cylinder_matches_hagen_poiseuille():
    """The kickoff's OpenFOAM-path relative gate: the closed cylinder STL (D=10 mm,
    L=100 mm) through blockMesh + snappyHexMesh + simpleFoam at Re=50 must land the
    developed-profile pressure drop on Hagen–Poiseuille (measured 0.6 %; gate 10 %)."""
    if skip_heavy("Elmer/OpenFOAM mesh bridge"):
        return
    if not solvers.is_available("openfoam"):
        print("    SKIP — OpenFOAM not installed")
        return
    D, L, U, nu, rho = 0.01, 0.1, 0.005, 1e-6, 1000.0
    with tempfile.TemporaryDirectory() as d:
        mb.write_snappy_internal_case(
            d, stl_text=mb.ascii_stl_regions(mb.cylinder_stl_regions(D, L)),
            bbox_min_m=(-D / 2, -D / 2, 0.0), bbox_max_m=(D / 2, D / 2, L),
            inlet_velocity_m_s=(0.0, 0.0, U), nu_m2_s=nu)
        proc = _run_foam_case(d, mb.snappy_mesh_cmds())
        assert proc.returncode == 0, (proc.stdout + proc.stderr)[-1200:]

        parsed = openfoam.parse_pressure_drop(d, rho_kg_m3=rho)
        assert parsed, "no converged p field"
        hp = cfd.pipe_pressure_drop(diameter_mm=D * 1000, length_mm=L * 1000,
                                    velocity_m_s=U, mu_pa_s=nu * rho, rho_kg_m3=rho)
        ratio = parsed["dp_developed_pa"] / hp["hagen_poiseuille_pa"]
        assert 0.9 < ratio < 1.1, (parsed, hp["hagen_poiseuille_pa"], ratio)
        print(f"    bridged cylinder vs Hagen-Poiseuille: "
              f"{parsed['dp_developed_pa']:.4g} vs {hp['hagen_poiseuille_pa']:.4g} Pa "
              f"(ratio {ratio:.3f}, {parsed['n_cells']} cells)")


def _tunnel_solve(case_dir, *, tris, bbox_min_m, bbox_max_m, velocity, direction,
                  nu, rho, **kwargs):
    """Write + run one wind-tunnel case and return the resolved force result."""
    area = mb.projected_area(tris, direction)
    mb.write_snappy_external_case(
        case_dir, stl_text=mb.ascii_stl_regions({"walls": tris}),
        bbox_min_m=bbox_min_m, bbox_max_m=bbox_max_m,
        freestream_velocity_m_s=tuple(v * velocity for v in direction),
        nu_m2_s=nu, rho_kg_m3=rho, frontal_area_m2=area, **kwargs)
    proc = _run_foam_case(case_dir, mb.snappy_mesh_cmds())
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-1500:]
    out = openfoam.parse_forces(case_dir, velocity_m_s=velocity, rho_kg_m3=rho,
                                reference_area_m2=area, flow_direction=direction)
    assert out, "the forces function object wrote nothing"
    assert openfoam.solve_converged(proc.stdout + proc.stderr) is not False, \
        "the solve ran out of iterations instead of converging"
    out["frontal_area_m2"] = area
    return out


def test_wind_tunnel_sphere_matches_the_drag_curve():
    """The wind tunnel's headline gate (#223/#224): a sphere STL through blockMesh +
    snappyHexMesh + simpleFoam, with the force integrated by the `forces` function
    object, must land on the standard sphere drag curve across two Reynolds decades.
    BANDED (10 %) — Clift-Gauvin is a correlation, not an exact law. Measured live on
    OpenFOAM v2512: 0.8 % at Re=1, 1.8 % at Re=100."""
    if skip_heavy("OpenFOAM wind tunnel"):
        return
    if not solvers.is_available("openfoam"):
        print("    SKIP — OpenFOAM not installed")
        return
    D, rho = 0.01, 998.2
    mu, _ = cfd._fluid_props("water-20c", None, None)
    nu = mu / rho
    tris = mb.sphere_stl_triangles(D)
    for re in (1.0, 100.0):
        U = re * nu / D
        with tempfile.TemporaryDirectory() as d:
            got = _tunnel_solve(d, tris=tris, bbox_min_m=(-D / 2,) * 3,
                                bbox_max_m=(D / 2,) * 3, velocity=U,
                                direction=(1.0, 0.0, 0.0), nu=nu, rho=rho)
        oracle = cfd.sphere_drag(D * 1000, U, mu_pa_s=mu, rho_kg_m3=rho)
        ratio = got["cd"] / oracle["cd"]
        assert abs(ratio - 1.0) < oracle["band_pct"] / 100.0, \
            (re, got["cd"], oracle["cd"], ratio)
        # a symmetric body in axial flow makes no lift, and the force must have BOTH
        # a pressure and a viscous part (all-pressure means the BL was never resolved)
        assert abs(got["lift_force_n"]) < 1e-3 * abs(got["drag_force_n"]), got
        assert got["drag_pressure_n"] > 0 and got["drag_viscous_n"] > 0, got
        assert got["force_drift_pct"] < 0.1, got
        print(f"    sphere Re={re:g}: Cd {got['cd']:.4g} vs curve {oracle['cd']:.4g} "
              f"(ratio {ratio:.3f}, drift {got['force_drift_pct']:.1e} %)")


def test_wind_tunnel_orders_broadside_above_edge_on():
    """The two-sided physical gate: the SAME plate, turned into the flow, must drag
    far more broadside than edge-on, and its drag must become form-dominated when it
    does. Also exercises `flow_direction` (the body never moves; only the freestream
    vector does), which the sphere's symmetry cannot test.

    The comparison is on FORCE, not Cd: each orientation normalizes by its own frontal
    area, and at Re=100 the edge-on plate's small silhouette carries a viscous drag that
    makes its Cd the LARGER of the two (measured 2.97 vs 1.27) — true and unsurprising,
    but not the quantity "streamlining reduces drag" is about."""
    if skip_heavy("OpenFOAM wind tunnel"):
        return
    if not solvers.is_available("openfoam"):
        print("    SKIP — OpenFOAM not installed")
        return
    rho = 998.2
    mu, _ = cfd._fluid_props("water-20c", None, None)
    nu = mu / rho
    lo, hi = (-0.01, -0.01, -0.002), (0.01, 0.01, 0.002)     # 20 x 20 x 4 mm plate
    tris = _box_triangles(lo, hi)
    U = 100.0 * nu / 0.02                                     # Re = 100 on the 20 mm
    got = {}
    for label, direction in (("broadside", (0.0, 0.0, 1.0)),
                             ("edge_on", (1.0, 0.0, 0.0))):
        with tempfile.TemporaryDirectory() as d:
            got[label] = _tunnel_solve(
                d, tris=tris, bbox_min_m=lo, bbox_max_m=hi, velocity=U,
                direction=direction, nu=nu, rho=rho, surface_refine=(3, 4))
    b, e = got["broadside"], got["edge_on"]
    assert b["frontal_area_m2"] > 4 * e["frontal_area_m2"], (b, e)   # 400 vs 80 mm^2
    assert b["drag_force_n"] > 2.0 * e["drag_force_n"], (b, e)
    # broadside is form-drag dominated; edge-on is not
    assert b["drag_pressure_n"] / b["drag_force_n"] > 0.5, b
    assert (b["drag_pressure_n"] / b["drag_force_n"]
            > e["drag_pressure_n"] / e["drag_force_n"]), (b, e)
    print(f"    plate broadside Cd {b['cd']:.3g} ({b['drag_force_n']:.3g} N) vs "
          f"edge-on Cd {e['cd']:.3g} ({e['drag_force_n']:.3g} N)")


# --- runner -------------------------------------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    if not solvers.is_available("elmer") or not solvers.is_available("openfoam"):
        print("  (a solver is absent — structure tests run, its live gate SKIPs)")
    tests = _discover()
    failures = []
    t_suite = time.time()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, e, traceback.format_exc()))
            print(f"  FAIL {name:54s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:54s} ({time.time() - t0:.2f}s)")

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
