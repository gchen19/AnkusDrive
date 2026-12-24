"""Internal flow through FreeCAD solids, end to end: the worker's cfd_internal_flow_submit.

Every reference is a hand calculation written here: Hagen-Poiseuille and the square-duct
friction constant at Re = 0.15, Colebrook and Borda-Carnot at Re = 4e4. Live OpenFOAM solves,
so the file runs behind RUN_HEAVY_SOLVES.

Run:  RUN_HEAVY_SOLVES=1 python3 tests/test_cfd_body.py
"""
import math
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker  # noqa: E402
from ankusdrive import solvers  # noqa: E402
from tests.heavy_solve import scaled_timeout, skip_heavy  # noqa: E402

OIL = {"mu_pa_s": 2.9, "rho_kg_m3": 890.0}           # Re = 0.15 in a 10 mm passage at 50 mm/s


def _skip():
    if skip_heavy("OpenFOAM internal flow through CAD bodies"):
        return True
    if not solvers.is_available("openfoam"):
        print("    SKIP — OpenFOAM not installed")
        return True
    return False


def _body(w, *parts):
    w.call("new_document", name="cfd_body")
    made = [w.call("add_primitive", kind=kind, **a)["handle"] for kind, a in parts]
    for tool in made[1:]:
        made[0] = w.call("boolean_op", op="fuse", base=made[0], tool=tool)["handle"]
    return made[0]


def _box(x, y, w, d):
    return "box", {"w": w, "d": d, "h": 10, "placement": [x, y, 0]}


def _bore(d, h, z=0):
    return "cylinder", {"r": d / 2, "h": h, "placement": [0, 0, z]}


def _face(w, body, *at):
    flat = [f for f in w.call("list_faces", handle=body) if f["kind"] == "planar"]
    return int(min(flat, key=lambda f: math.dist(f["centroid"], at))["index"].removeprefix("Face"))


def _solve(w, **a):
    sub = w.call("cfd_internal_flow_submit", **a)
    deadline = time.monotonic() + scaled_timeout(600)
    while w.call("job_status", job_id=sub["job_id"])["status"] not in ("done", "failed"):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.5)
    return w.call("job_result", job_id=sub["job_id"])["result"]


def test_stepped_bore_drops_the_same_both_ways():
    """D10x40 into D20x40 in creeping flow: the two Hagen-Poiseuille drops, 1972 Pa, plus a
    few % at the entry and the step, and the same reversed. The old answers, twice the volume
    mean, were 537 and 3496 Pa."""
    if _skip():
        return
    flow = math.pi * 0.01 ** 2 / 4 * 0.05
    ref = sum(128 * 2.9 * 0.04 * flow / (math.pi * d ** 4) for d in (0.01, 0.02))
    with Worker() as w:
        body = _body(w, _bore(10, 40), _bore(20, 40, 40))
        small, large = _face(w, body, 0, 0, 0), _face(w, body, 0, 0, 80)
        a = _solve(w, body=body, inlet_face=small, outlet_face=large, velocity_m_s=0.05,
                   base_cell_mm=2.5, **OIL)
        b = _solve(w, body=body, inlet_face=large, outlet_face=small, velocity_m_s=0.0125,
                   base_cell_mm=2.5, **OIL)
    for r in (a, b):
        assert r["ok"] and r["trust"]["trusted"], r
        assert abs(r["pressure_drop_pa"] / ref - 1.05) < 0.08, (r["pressure_drop_pa"], ref)
    assert abs(a["pressure_drop_pa"] / b["pressure_drop_pa"] - 1) < 0.08, (a, b)


def test_bend_is_meshed_inside_and_splits_by_length():
    """The centre of an L's bounding box is outside it, and the box around it used to be
    meshed and solved. A square duct has f Re = 56.908, so dp = 28.45 mu U L / a^2. With a
    second branch the flow divides inversely to the path lengths, 35 and 60 mm."""
    if _skip():
        return
    with Worker() as w:
        bend = _body(w, _box(0, 0, 60, 10), _box(50, 0, 10, 60))
        ports = dict(body=bend, inlet_face=_face(w, bend, 0, 5, 5),
                     outlet_face=_face(w, bend, 55, 60, 5), velocity_m_s=0.05, **OIL)
        r = _solve(w, base_cell_mm=2.5, **ports)
        ref = 56.908 / 2 * 2.9 * 0.05 * 0.110 / 0.01 ** 2
        assert r["ok"] and abs(r["pressure_drop_pa"] / ref - 1) < 0.08, (r, ref)
        # a mesh too coarse to find the passage is refused, one of a cell or two disowned
        lost = _solve(w, base_cell_mm=40, **ports)
        assert lost["ok"] is False and lost["reason"] and "pressure_drop_pa" not in lost, lost
        coarse = _solve(w, base_cell_mm=14, **ports)
        assert "base_cell_mm" in " ".join(coarse["trust"]["reasons"]), coarse
        for bad in (dict(location_in_mesh_mm=[20, 40, 5]), dict(velocity_m_s=-1.0),
                    dict(outlet_face=[ports["inlet_face"]])):
            try:
                w.call("cfd_internal_flow_submit", **{**ports, **bad})
            except Exception as e:                   # noqa: BLE001 - the worker's own error
                assert "inside" in str(e) or "outside" in str(e) or "distinct" in str(e) or "> 0" in str(e), e
            else:
                raise AssertionError(f"{bad} should be refused")

        fork = _body(w, _box(0, 0, 60, 10), _box(15, 0, 10, 40), _box(40, 0, 10, 40))
        near, far = _face(w, fork, 20, 40, 5), _face(w, fork, 45, 40, 5)
        r = _solve(w, body=fork, inlet_face=_face(w, fork, 0, 5, 5), outlet_face=[near, far],
                   velocity_m_s=0.05, base_cell_mm=2.5, **OIL)
        share = {o["face"]: o["flow_fraction"] for o in r["outlets"]}
        assert abs(share[near] - 60 / 95) < 0.02 and abs(sum(share.values()) - 1) < 1e-4, share


def test_turbulent_expansion_loses_borda_carnot():
    """Water at 2 m/s from D20 into D40: K = (1 - (d/D)^2)^2 = 0.5625, plus Colebrook friction
    over 4 and 5 diameters. The static pressure rises. kOmegaSST used to be ignored here and
    the laminar solve returned 1.7 MPa."""
    if _skip():
        return
    rho, u, re = 998.2, 2.0, 998.2 * 2.0 * 0.02 / 1.002e-3

    def colebrook(re_d):
        f = 0.02
        for _ in range(60):
            f = (-2 * math.log10(2.51 / (re_d * math.sqrt(f)))) ** -2
        return f

    q = 0.5 * rho * u * u
    k = 0.5625 + 4 * colebrook(re) + 5 / 16 * colebrook(re / 2)
    with Worker() as w:
        body = _body(w, _bore(20, 80), _bore(40, 200, 80))
        ports = dict(body=body, inlet_face=_face(w, body, 0, 0, 0), velocity_m_s=u,
                     outlet_face=_face(w, body, 0, 0, 280), base_cell_mm=6)
        r = _solve(w, turbulence="kOmegaSST", **ports)
        assert r["turbulence"] == "kOmegaSST" and abs(r["reynolds"] / re - 1) < 0.01, r
        assert abs(r["total_pressure_loss_pa"] / (k * q) - 1) < 0.15, (r, k * q)
        assert abs(r["pressure_drop_pa"] - (k - 1 + 1 / 16) * q) < 0.1 * q, r
        # left laminar, it must say why it is not to be believed
        r = _solve(w, end_time=20, **ports)
        assert not r["trust"]["trusted"] and "kOmegaSST" in " ".join(r["trust"]["reasons"]), r


def test_throat_between_wide_openings_is_judged_by_its_own_reynolds_number():
    """D20 openings at Re = 1000 and a D5 throat between them, so Re = 4000 in there: the
    laminar solve used to be trusted on the strength of its openings."""
    if _skip():
        return
    with Worker() as w:
        body = _body(w, _bore(20, 20), _bore(5, 20, 20), _bore(20, 20, 40))
        ports = dict(body=body, inlet_face=_face(w, body, 0, 0, 0),
                     outlet_face=_face(w, body, 0, 0, 60), base_cell_mm=2)
        r = _solve(w, velocity_m_s=0.05, end_time=60, **ports)
        why = " ".join(r["trust"]["reasons"])
        assert r["reynolds"] > 2300 and "kOmegaSST" in why, r
        assert "cells across" not in why, r


def test_prepared_case_is_meshed_first_or_refused():
    """`application` given and no mesh yet: blockMesh still runs. A snappyHexMesh case without
    its mesh is refused, since blockMesh alone would solve an empty box."""
    if _skip():
        return
    from ankusdrive.analysis import openfoam as of
    with tempfile.TemporaryDirectory() as tmp, Worker() as w:
        of.write_pipe_case(tmp, diameter_m=0.012, length_m=0.15, velocity_m_s=0.07,
                           nu_m2_s=3e-5, n_axial=60, n_radial=12, end_time=1500)
        r = _solve(w, case_dir=tmp, application="simpleFoam")
        drop = of.parse_pressure_drop(tmp, rho_kg_m3=1000.0)["dp_developed_pa"]
        assert r["ok"] and abs(drop / 70.0 - 1) < 0.01, (r, drop)     # 32 mu L U / D^2
        shutil.rmtree(Path(tmp) / "constant" / "polyMesh")
        (Path(tmp) / "system" / "snappyHexMeshDict").write_text("x", encoding="utf-8")
        try:
            w.call("cfd_internal_flow_submit", case_dir=tmp)
        except Exception as e:                       # noqa: BLE001 - the worker's own error
            assert "snappyHexMeshDict" in str(e), e
        else:
            raise AssertionError("a snappyHexMesh case without a mesh should be refused")


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failures = []
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
            print(f"  PASS {name:56s} ({time.time() - t0:.1f}s)")
        except Exception as e:                       # noqa: BLE001
            failures.append(name)
            print(f"  FAIL {name:56s} ({time.time() - t0:.1f}s)  {type(e).__name__}: {e}")
            traceback.print_exc()
    print(f"\n== {len(tests) - len(failures)}/{len(tests)} passed ==")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
