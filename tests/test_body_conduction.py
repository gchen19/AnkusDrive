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


def _cyl_tube(w, a, b, h):
    cut = w.call("boolean_op", op="cut", base=w.call("add_primitive", kind="cylinder", r=b, h=h)["handle"],
                 tool=w.call("add_primitive", kind="cylinder", r=a, h=h)["handle"])["handle"]
    side = {r: next(int(f["index"][4:]) for f in w.call("list_faces", handle=cut)
                    if abs(f["area"] / (2 * math.pi * r * h) - 1) < 1e-6) for r in (a, b)}
    return cut, side


def test_nested_bodies_and_a_gap():
    """Two dielectric tubes, one in the other: C = 2 pi eps0 L / (ln(8/4)/5 + ln(15/8)/2.2).
    Blocks 0.1 mm apart exchange nothing: refused when one is left floating."""
    if not _elmer():
        return
    with Worker() as w:
        w.call("new_document", name="coax")
        (inner, si), (outer, so) = _cyl_tube(w, 4, 8, 20), _cyl_tube(w, 8, 15, 20)
        r, _ = _solve(w, bodies=[outer, inner], physics="electrostatic", conditions=[
            {"faces": [{"handle": inner, "face": si[4]}], "voltage_v": 100},
            {"faces": [{"handle": outer, "face": so[15]}], "voltage_v": -20}],
            materials=[{"eps_r": 2.2}, {"eps_r": 5}])
        want = 2 * math.pi * 8.8541878128e-12 * 0.02 / (math.log(2) / 5 + math.log(15 / 8) / 2.2)
        assert abs(r["capacitance_f"] / want - 1) < 5e-3, (r, want)

        a, b = _box(w, 20, 20, 5), _box(w, 20, 20, 5, (0, 0, 5.1))
        msg = _refusal(w, "body_conduction_submit", bodies=[a, b], materials=AL, conditions=[
            {"power_w": 5}, {"faces": [{"handle": a, "face": 1}], "h": 100, "t_ambient_c": 25}])
        assert "share no face" in msg, msg


def test_heat_with_no_way_out():
    """2000 J (50 W: 20 s ramp, 30 s full) into insulated copper and aluminium: E / sum(m c)."""
    if not _elmer():
        return
    with Worker() as w:
        w.call("new_document", name="adiabatic")
        a, b = _box(w, 20, 20, 10), _box(w, 20, 20, 15, (0, 0, 10))
        r, _ = _solve(w, bodies=[b, a], duration_s=100, t_initial_c=-10, n_steps=50, materials=[
            {"k": 200, "rho": 2700, "cp": 900}, {"k": 400, "rho": 8960, "cp": 385}],
            conditions=[{"power_w": 50, "solids": [a], "schedule": [[0, 0], [20, 1], [50, 1], [50, 0]]}])
        want = -10 + 2000 / (8960 * 385 * 4e-6 + 2700 * 900 * 6e-6)
        assert abs(r["t_mean_c"] - want) < 0.3, (r, want)


def test_quench_on_the_default_mesh():
    """A 10 mm plate cooled on both sides, no mesh given: 96.36 / 139.84 C by the Heisler series
    (one linear element across used to say 95.7 / 150.4)."""
    if not _elmer():
        return
    with Worker() as w:
        w.call("new_document", name="plate")
        b = _box(w, 60, 60, 10)
        r, _ = _solve(w, "thermal_transient_submit", body=b, h_conv=3000, duration_s=4, k=20, rho=8000,
                      convection_faces=_faces(w, b, 2, 0) + _faces(w, b, 2, 10), cp=480,
                      t_initial_c=20, t_ambient_c=250)
        assert abs(r["t_max_c"] - 139.84) < 1.0 and abs(r["t_min_c"] - 96.36) < 1.0, r


def _pocketed_block(w):
    """A 60 mm cube with a 20 x 20 x 40 mm pocket, the pocket's faces, and the temperature at
    which 6 W leave through its 400 mm2 mouth: apparent emissivity 1/(1 + (400/3600)(1/0.8 - 1))."""
    b = w.call("boolean_op", op="cut", base=_box(w, 60, 60, 60), tool=_box(w, 20, 20, 40, (20, 20, 20)))["handle"]
    walls = [int(f["index"][4:]) for f in w.call("list_faces", handle=b)
             if all(19.9 < c < 40.1 for c in f["centroid"][:2]) and 19 < f["centroid"][2] < 59]
    apparent = 1 / (1 + 400 / 3600 * (1 / 0.8 - 1))
    return b, walls, (6 / (apparent * SIGMA * 4e-4) + 298.15 ** 4) ** 0.25 - 273.15


def test_pocket_radiates_through_its_mouth():
    """454.1 C; every wall used to see the room (186.5 C). Given in one condition or five."""
    if not _elmer():
        return
    with Worker() as w:
        w.call("new_document", name="pocket")
        b, walls, want = _pocketed_block(w)
        for groups in ([walls], [[i] for i in walls]):
            r, _ = _solve(w, bodies=b, materials={"k": 400}, conditions=[{"power_w": 6}] + [
                {"faces": g, "emissivity": 0.8, "t_ambient_c": 25} for g in groups])
            assert abs(r["t_mean_c"] - want) < 0.5 and "mm2" in r["warnings"][0], (r, want)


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


def test_fragments_say_which_solid_is_which():
    """Three layers fragmented two at a time come back in another order. 100 C on 5 mm of
    k = 50, 3 mm of 0.5 and 8 mm of 10 with 0 C behind: the joints are at 98.55 and 11.59 C."""
    if not solvers.is_available("calculix"):
        print("    SKIP — CalculiX not installed")
        return
    with Worker() as w:
        w.call("new_document", name="layers")
        ab = w.call("boolean_op", op="fragments", base=_box(w, 20, 20, 5), tool=_box(w, 20, 20, 3, (0, 0, 5)))
        r = w.call("boolean_op", op="fragments", base=ab["handle"], tool=_box(w, 20, 20, 8, (0, 0, 8)))
        b, k_at = r["handle"], {2.5: 50, 6.5: 0.5, 12: 10}
        an = w.call("fem_new_analysis")["handle"]
        w.call("fem_set_solver", analysis=an, tunables={
            "AnalysisType": "thermomech", "ThermoMechType": "pure heat transfer"})
        for s in r["solids"]:
            w.call("fem_set_material", analysis=an, body=b, solids=[s["solid"]], material={
                **AL_CARD, "ThermalConductivity": f"{k_at[s['centroid'][2]]} W/m/K"})
        for z, t in ((0, 100), (16, "273.15 K")):
            w.call("fem_add_constraint", analysis=an, kind="temperature", temperature=t,
                   refs=[{"handle": b, "face": f"Face{_faces(w, b, 2, z)[0]}"}])
        w.call("fem_add_constraint", analysis=an, kind="initial_temperature", refs=[], temperature=25)
        w.call("fem_mesh", analysis=an, body=b, char_length=5, element_order="2nd", _timeout=120.0)
        w.call("fem_run", analysis=an, workdir=fem_workdir("tem_layers"), _timeout=300.0)
        total = 5 / 50 + 3 / 0.5 + 8 / 10
        for z, r_above in ((5, 5 / 50), (8, 5 / 50 + 3 / 0.5)):
            got = w.call("fem_result_probe", analysis=an, point=[10, 10, z])["temperature_c"]
            assert abs(got - 100 * (1 - r_above / total)) < 0.1, (z, got, r["solids"])


def test_fem_pocket_faces_given_one_by_one():
    """The pocket through CalculiX, a constraint per wall: they share the one mouth."""
    if not solvers.is_available("calculix"):
        print("    SKIP — CalculiX not installed")
        return
    with Worker() as w:
        w.call("new_document", name="ccxpocket")
        b, walls, want = _pocketed_block(w)
        r = _fem_heat(w, b, [{"material": AL_CARD}], [
            (_faces(w, b, 2, 0), {"flux_type": "DFlux", "flux": 6 / 3.6e-3})] + [
            ([i], {"flux_type": "Radiation", "ambient_temp": 25, "emissivity": 0.8}) for i in walls],
            "tem_pocket", mesh_mm=12)
        assert abs(r["temperatures_c"]["mean"] - want) < 1.0, (r, want)


def test_field_source_arguments_that_do_not_apply():
    with Worker() as w:
        for given in (dict(kind="wire", distance_mm=5, mu_r=500), dict(kind="wire", distance_mm=5, length_mm=9),
                      dict(kind="solenoid", turns_per_m=1000, distance_mm=40)):
            assert "does not use" in _refusal(w, "em_field", current_a=10, **given)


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
