"""Heat, current and electrostatics in CAD solids, through the worker: the Elmer body tool
(body_conduction_submit, thermal_transient_submit) and the CalculiX heat chain (fem_*).
References are hand calculations written beside each case.

Run:  python3 tests/test_body_conduction.py
"""
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ankusdrive import Worker, WorkerError, solvers  # noqa: E402
from fem_scratch import fem_workdir  # noqa: E402
from heavy_solve import scaled_timeout, skip_heavy  # noqa: E402

AL = {"k": 167, "rho": 2700, "cp": 896}
AL_CARD = {"Name": "6061", "YoungsModulus": "69000 MPa", "PoissonRatio": "0.33",
           "Density": "2700 kg/m^3", "ThermalConductivity": "167 W/m/K",
           "SpecificHeat": "896 J/kg/K", "ThermalExpansionCoefficient": "23.6e-6 1/K"}
SIGMA = 5.670374419e-8


def _box(wk, w, d, h, at=(0, 0, 0)):
    return wk.call("add_primitive", kind="box", w=w, d=d, h=h, placement=list(at))["handle"]


def _faces(wk, handle, axis, value):
    """1-based numbers of the faces whose centroid sits at ``value`` on ``axis``."""
    return [int(f["index"][4:]) for f in wk.call("list_faces", handle=handle)
            if abs(f["centroid"][axis] - value) < 1e-6]


def _elmer():
    if skip_heavy("Elmer body conduction"):
        return False
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return False
    return True


def _solve(w, method="body_conduction_submit", **p):
    sub = w.call(method, **p, _timeout=scaled_timeout(120))
    assert "job_id" in sub, sub
    end = time.time() + scaled_timeout(120)
    while w.call("job_status", job_id=sub["job_id"])["status"] == "running":
        assert time.time() < end, "the solve did not finish"
        time.sleep(0.1)
    return w.call("job_result", job_id=sub["job_id"])["result"], sub


def _refusal(w, method, **p):
    try:
        r = w.call(method, **p)
    except WorkerError as e:
        return e.remote_message
    raise AssertionError(f"{method} accepted {p}: {r}")


# --- the Elmer body tool ------------------------------------------------------------

def test_bad_body_requests_are_refused_by_name():
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    with Worker() as w:
        w.call("new_document", name="refuse")
        b = _box(w, 20, 20, 20)
        cool = {"faces": [2], "h": 10, "t_ambient_c": 25}
        for conditions, materials, needle in (
            ([{"faces": [1], "flux_w": 5}], AL, "temperature"),              # nowhere for the heat to go
            ([{"faces": [1], "hc": 5}, cool], AL, "hc"),
            ([{"faces": [1, 2], "flux_w": 5}, cool], AL, "share a face"),     # one face, two conditions
            ([{"faces": [1], "flux_w": 5}, cool], {}, "k"),
            ([{"faces": [9], "flux_w": 5}, cool], AL, "9"),
        ):
            msg = _refusal(w, "body_conduction_submit", bodies=b, conditions=conditions, materials=materials)
            assert needle in msg, (needle, msg)


def test_busbar_resistance_both_drives():
    """200 x 40 x 5 mm copper: R = L/(sigma A) = 0.2/(5.8e7 * 2e-4) = 17.24 uohm."""
    if not _elmer():
        return
    want = 0.2 / (5.8e7 * 2e-4)
    with Worker() as w:
        w.call("new_document", name="busbar")
        b = _box(w, 200, 40, 5)
        near, far = _faces(w, b, 0, 0), _faces(w, b, 0, 200)
        for drive in ({"voltage_v": 1e-3}, {"current_a": 100}):
            r, _ = _solve(w, bodies=b, physics="current", materials="copper",
                          conditions=[{"faces": near, **drive}, {"faces": far, "voltage_v": 0}])
            assert abs(r["resistance_ohm"] / want - 1) < 1e-3, (drive, r)
            assert abs(r["joule_w"] / (r["current_a"] ** 2 * want) - 1) < 2e-3, (drive, r)


def test_plate_capacitor_and_its_dielectric():
    """C = eps0 eps A/d over 40 x 40 x 2 mm with insulated edges; a new eps_r is a new solve."""
    if not _elmer():
        return
    with Worker() as w:
        w.call("new_document", name="cap")
        b = _box(w, 40, 40, 2)
        ends = _faces(w, b, 2, 0), _faces(w, b, 2, 2)
        for eps in (1, 3):
            r, sub = _solve(w, bodies=b, physics="electrostatic", materials={"eps_r": eps}, conditions=[
                {"faces": ends[0], "voltage_v": 0}, {"faces": ends[1], "voltage_v": 5}])
            want = 8.8541878128e-12 * eps * 1.6e-3 / 2e-3
            assert abs(abs(r["capacitance_f"]) / want - 1) < 1e-3, (eps, r, want)
            assert not sub.get("cache_hit"), sub


def test_two_solids_in_either_order():
    """50 W through 2 mm of k = 2 on 6 mm of copper into h = 500 at 25 C, 40 x 40 mm: series
    resistances give 25 + 31250 (2e-3/2 + 6e-3/398 + 1/500) = 119.221 C."""
    if not _elmer():
        return
    with Worker() as w:
        w.call("new_document", name="stack")
        cu, board = _box(w, 40, 40, 6), _box(w, 40, 40, 2, (0, 0, 6))
        conditions = [
            {"faces": [{"handle": board, "face": _faces(w, board, 2, 8)[0]}], "flux_w": 50},
            {"faces": [{"handle": cu, "face": _faces(w, cu, 2, 0)[0]}], "h": 500, "t_ambient_c": 25}]
        for bodies, materials in (([cu, board], [{"k": 398}, {"k": 2}]), ([board, cu], [{"k": 2}, {"k": 398}])):
            r, _ = _solve(w, bodies=bodies, materials=materials, conditions=conditions)
            assert abs(r["t_max_c"] - 119.221) < 0.05, r


def test_block_radiation_and_pulse():
    """50 x 50 x 20 mm aluminium. Steady: 10 W = A [8 dT + 0.85 sigma (T^4 - Ta^4)].
    A 150 s pulse of 10 W, h = 25: two lumped exponentials, tau = rho V c/(h A) (Bi = 0.003)."""
    if not _elmer():
        return
    area = 6500e-6                                   # all but the heated face
    with Worker() as w:
        w.call("new_document", name="block")
        b = _box(w, 50, 50, 20)
        heated = _faces(w, b, 2, 0)
        r, _ = _solve(w, bodies=b, materials=AL, conditions=[
            {"faces": heated, "flux_w": 10}, {"faces": "rest", "h": 8, "emissivity": 0.85, "t_ambient_c": 25}])
        t = r["t_mean_c"] + 273.15
        out = area * (8 * (t - 298.15) + 0.85 * SIGMA * (t ** 4 - 298.15 ** 4))
        assert abs(out - 10) < 0.05, (out, r)

        wet = [i for i in range(1, 7) if i not in heated]
        r, _ = _solve(w, bodies=b, materials=AL, duration_s=300, conditions=[
            {"power_w": 10, "schedule": [[0, 1], [150, 1], [150, 0]]},
            {"faces": wet, "h": 25, "t_ambient_c": 25}])
        tau = 2700 * 5e-5 * 896 / (25 * area)
        want = 25 + 10 / (25 * area) * (1 - math.exp(-150 / tau)) * math.exp(-150 / tau)
        assert abs(r["t_mean_c"] - want) < 0.1, (r, want)
        assert len(r["history"]) > 10, r


def test_quench_answers_for_the_design_in_hand():
    """A stem moved along a bar keeps volume, area and box, and a second run may only change
    the element order or the duration: each is a new solve, never the last one's answer."""
    if not _elmer():
        return
    with Worker() as w:
        got = []
        base = dict(h_conv=2000, duration_s=300, k=16, rho=7900, cp=500, t_initial_c=200,
                    t_ambient_c=25, char_length_mm=10, n_steps=20)
        for x in (20, 50):
            w.call("new_document", name=f"stem{x}")
            b = w.call("boolean_op", op="fuse", base=_box(w, 120, 20, 20),
                       tool=_box(w, 20, 20, 40, (x, 0, 20)))["handle"]
            base.update(body=b, convection_faces=_faces(w, b, 2, 60))
            r, sub = _solve(w, "thermal_transient_submit", **base, element_order="2nd")
            assert not sub.get("cache_hit"), sub
            got.append(r)
        assert got[0]["t_min_c"] != got[1]["t_min_c"], got
        coarse, sub = _solve(w, "thermal_transient_submit", **base, element_order="1st")
        assert not sub.get("cache_hit") and coarse["nodes"] < got[1]["nodes"] / 3, (coarse, got)


# --- the CalculiX heat chain ---------------------------------------------------------

def _fem_heat(w, body, materials, fluxes, workdir, mesh_mm=10, **transient):
    an = w.call("fem_new_analysis")["handle"]
    w.call("fem_set_solver", analysis=an, tunables={
        "AnalysisType": "thermomech", "ThermoMechType": "pure heat transfer", **transient})
    for m in materials:
        w.call("fem_set_material", analysis=an, body=body, **m)
    tags = {int(f["index"][4:]): f["tag"] for f in w.call("list_faces", handle=body)}
    for faces, c in fluxes:
        w.call("fem_add_constraint", analysis=an, kind="heatflux",
               refs=[{"handle": body, "tag": tags[i]} for i in faces], **c)
    w.call("fem_add_constraint", analysis=an, kind="initial_temperature", refs=[], temperature=25)
    w.call("fem_mesh", analysis=an, body=body, char_length=mesh_mm, element_order="2nd", _timeout=120.0)
    w.call("fem_run", analysis=an, workdir=fem_workdir(workdir), _timeout=300.0)
    return w.call("fem_thermal_results", analysis=an)


def test_fem_temperatures_are_celsius_and_the_last_step():
    """The block again through CalculiX: a radiating face takes its ambient in C (25 used to
    be read as 25 K), and a transient reports its end (45.41 C at 300 s), not its first step."""
    if not solvers.is_available("calculix"):
        print("    SKIP — CalculiX not installed")
        return
    area = 6500e-6
    with Worker() as w:
        w.call("new_document", name="ccxblock")
        b = _box(w, 50, 50, 20)
        heated = _faces(w, b, 2, 0)
        wet = [i for i in range(1, 7) if i not in heated]
        flux = (heated, {"flux_type": "DFlux", "flux": 4000})
        r = _fem_heat(w, b, [{"material": AL_CARD}], [
            flux, (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 8}),
            (wet, {"flux_type": "Radiation", "ambient_temp": 25, "emissivity": 0.85})], "tem_rad")
        t = sum(r["temperatures_c"][k] for k in ("min", "max")) / 2 + 273.15
        out = area * (8 * (t - 298.15) + 0.85 * SIGMA * (t ** 4 - 298.15 ** 4))
        assert abs(out - 10) < 0.1, (out, r)

        r = _fem_heat(w, b, [{"material": AL_CARD}], [
            flux, (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 25})], "tem_warm",
            ThermoMechSteadyState=False, TimePeriod=300.0, TimeInitialIncrement=10.0, TimeMaximumIncrement=20.0)
        tau = 2700 * 5e-5 * 896 / (25 * area)
        want = 25 + 10 / (25 * area) * (1 - math.exp(-300 / tau))
        assert abs(r["temperatures_c"]["max"] - want) < 0.5 and r["time_s"] == 300, (r, want)


def test_fem_material_per_solid():
    if not solvers.is_available("calculix"):
        print("    SKIP — CalculiX not installed")
        return
    with Worker() as w:
        w.call("new_document", name="ccxstack")
        b = w.call("boolean_op", op="fragments", base=_box(w, 40, 40, 6),
                   tool=_box(w, 40, 40, 2, (0, 0, 6)))["handle"]
        card = lambda k: {**AL_CARD, "ThermalConductivity": f"{k} W/m/K"}  # noqa: E731
        fluxes = [(_faces(w, b, 2, 8), {"flux_type": "DFlux", "flux": 31250}),
                  (_faces(w, b, 2, 0), {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 500})]
        r = _fem_heat(w, b, [{"material": card(398), "solids": [1]}, {"material": card(2), "solids": [2]}],
                      fluxes, "tem_stack")
        assert abs(r["temperatures_c"]["max"] - 119.221) < 0.05, r          # as for Elmer above
        try:
            _fem_heat(w, b, [{"material": card(398), "solids": [1]}], fluxes, "tem_half")
        except WorkerError as e:
            assert "olid" in e.remote_message, e.remote_message
        else:
            raise AssertionError("solved with a solid that has no material")
        an = w.call("fem_new_analysis")["handle"]
        assert "body_conduction_submit" in _refusal(w, "fem_set_solver", analysis=an, kind="elmer")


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
