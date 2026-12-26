"""Wear / fatigue / fracture toys — two-sided oracles for
ankusdrive.analysis.durability.

Pure-Python, no FreeCAD. Each check pins a closed-form result against a hand
calculation AND verifies a deliberately-bad input is caught, mirroring
tests/TOYS.md and docs/SIMULATION_EXAMPLES.md (family 3).

Run:  python3 tests/test_durability.py
"""
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import durability as dur  # noqa: E402


def test_fatigue_goodman_fails():
    # AL6061-T6 (σ_e=96, σ_uts=310); range 180 -> σ_a=90, σ_m=40
    # Goodman SF = 1/(90/96 + 40/310) = 1/1.0665 = 0.938 -> fail
    r = dur.fatigue_check(stress_range_mpa=180, mean_stress_mpa=40,
                          cycles=1_000_000, material="AL6061-T6")
    assert abs(r["safety_factor"] - 0.938) < 0.01, r["safety_factor"]
    assert r["pass"] is False
    assert r["governing_mode"] == "goodman_mean_stress", r["governing_mode"]
    # finite life in the expected band (S-N to ~6e5 cycles)
    assert 4e5 < r["life_cycles"] < 9e5, r["life_cycles"]


def test_fatigue_crosses_to_pass_when_load_drops():
    # drop the load 20% -> σ_ar falls below the endurance limit -> infinite life
    r = dur.fatigue_check(stress_range_mpa=144, mean_stress_mpa=32,
                          cycles=1_000_000, material="AL6061-T6")
    assert r["safety_factor"] > 1.0, r["safety_factor"]
    assert r["pass"] is True
    assert r["governing_mode"] == "infinite_life", r["governing_mode"]
    assert r["life_cycles"] is None  # infinite life reports no finite N


def test_fatigue_static_overload_is_caught():
    # tensile mean above UTS must fail regardless of cycle count
    r = dur.fatigue_check(stress_range_mpa=10, mean_stress_mpa=320,
                          cycles=1, material="AL6061-T6")
    assert r["pass"] is False
    assert r["governing_mode"] == "static_overload", r["governing_mode"]
    # missing strength data with no override raises (no silent default)
    try:
        dur.fatigue_check(stress_range_mpa=100, material="NoSuchAlloy")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without a usable UTS")


def test_fatigue_endurance_estimated_when_absent():
    # AL1100-O has no fatigue_endurance -> 0.4*UTS fallback, flagged in basis
    r = dur.fatigue_check(stress_range_mpa=20, mean_stress_mpa=0, material="AL1100-O")
    assert r["endurance_basis"] == "estimated_0.4_uts", r["endurance_basis"]
    assert abs(r["endurance_mpa"] - 0.4 * 90) < 0.5, r["endurance_mpa"]


def test_fracture_lefm_pass():
    # σ=150 MPa, a=2 mm, Y=1.12 -> K = 1.12*150*sqrt(pi*0.002) = 13.32 MPa*sqrt(m)
    # AL6061 K_IC=29 -> SF=2.18; a_c = (29/(1.12*150))^2/pi = 9.48 mm
    r = dur.fracture_check(stress_mpa=150, crack_len_mm=2.0, material="AL6061-T6")
    assert abs(r["k_applied_mpa_sqrt_m"] - 13.32) < 0.1, r["k_applied_mpa_sqrt_m"]
    assert abs(r["safety_factor"] - 2.18) < 0.03, r["safety_factor"]
    assert abs(r["critical_crack_mm"] - 9.48) < 0.1, r["critical_crack_mm"]
    assert r["pass"] is True and r["margin"] > 0


def test_fracture_past_critical_crack_is_caught():
    # a crack longer than a_c (9.48 mm) must report SF<1 and a negative margin
    r = dur.fracture_check(stress_mpa=150, crack_len_mm=12.0, material="AL6061-T6")
    assert r["pass"] is False
    assert r["safety_factor"] < 1.0, r["safety_factor"]
    assert r["margin"] < 0, r["margin"]
    # crack past a_c is consistent: K_applied > K_IC
    assert r["k_applied_mpa_sqrt_m"] > r["k_ic_mpa_sqrt_m"]
    # no toughness data and no override -> raise
    try:
        dur.fracture_check(stress_mpa=50, crack_len_mm=1.0, material="ABS")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without K_IC")


def test_wear_archard_closed_form():
    # V = k*F*s/H = 1e-4 * 200 * 5000 / 2.2e9 m^3 = 45.45 mm^3
    r = dur.wear_estimate(load_n=200, sliding_dist_m=5000,
                          wear_coef=1e-4, hardness_mpa=2200)
    assert abs(r["volume_loss_mm3"] - 45.45) < 0.5, r["volume_loss_mm3"]
    assert r["coef_basis"] == "explicit"
    # depth from apparent area, gated against a limit
    r2 = dur.wear_estimate(200, 5000, wear_coef=1e-4, hardness_mpa=2200,
                           apparent_area_mm2=500, max_depth_mm=0.05)
    assert abs(r2["depth_loss_mm"] - 0.0909) < 1e-3, r2["depth_loss_mm"]
    assert r2["pass"] is False  # 0.091 mm > 0.05 mm limit


def test_wear_is_linear_and_pair_resolves():
    # Archard is linear in load: double F -> double V (loads sized so 4-dp
    # rounding is negligible against ~40 mm^3 volumes)
    a = dur.wear_estimate(1000, 1000, material_pair=["Steel-1045", "Nylon-6/6"])
    b = dur.wear_estimate(2000, 1000, material_pair=["Steel-1045", "Nylon-6/6"])
    assert abs(b["volume_loss_mm3"] - 2 * a["volume_loss_mm3"]) < 0.01
    # hardness from Tabor 3*min(yield) = 3*82 = 246 MPa; k from steel+polymer table
    assert abs(a["hardness_mpa"] - 246.0) < 0.5, a["hardness_mpa"]
    assert a["hardness_basis"] == "tabor_3x_yield"
    assert a["coef_basis"].startswith("category_pair")


def test_creep_screen_two_sided():
    # AL6061-T6 service limit 170 C: below passes, above flags
    ok = dur.creep_flag(stress_mpa=50, temp_c=150, material="AL6061-T6")
    assert ok["pass"] is True and ok["creep_risk"] is False
    assert abs(ok["margin_c"] - 20.0) < 1e-6, ok["margin_c"]
    hot = dur.creep_flag(stress_mpa=50, temp_c=200, material="AL6061-T6")
    assert hot["pass"] is False and hot["creep_risk"] is True
    # no service-temp data, no override -> raise
    try:
        dur.creep_flag(stress_mpa=10, temp_c=100, material="NoSuchAlloy")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without a service temperature")


# --- questions the method cannot answer ----------------------------------------

def _stands(r):
    assert r["valid_range_ok"] is True and r["pass"] is True, r


def _disowned(r, words):
    assert r["valid_range_ok"] is False and r["pass"] is False, r
    assert any(words in w for w in r["warnings"]), (words, r["warnings"])


def _refused(words, fn, *a, **k):
    try:
        r = fn(*a, **k)
    except ValueError as e:
        assert words in str(e), (words, str(e))
        return
    raise AssertionError(f"accepted {a} {k}: {r}")


def test_fatigue_needs_elastic_stress():
    # 1045 yields at 310 MPa
    _stands(dur.fatigue_check(300, 155))
    _disowned(dur.fatigue_check(300, 165), "yield")
    _disowned(dur.fatigue_check(300, -165), "yield")
    # 6061 at +/- 270: under its 276 of yield, and under 0.9 UTS = 279
    _stands(dur.fatigue_check(540, cycles=100, material="AL6061-T6"))
    _disowned(dur.fatigue_check(285, uts_mpa=310, endurance_mpa=96, cycles=100, mean_stress_mpa=160), "1000 cycles")
    for bad, words in (({"stress_range_mpa": -100}, "stress_range_mpa"), ({"cycles": 0}, "cycles"), ({"endurance_cycles": 1000}, "endurance_cycles"),
                       ({"s1000_fraction": 90}, "s1000_fraction"), ({"uts_mpa": 5.65e8}, "uts_mpa"), ({"endurance_mpa": 2.75e8}, "endurance_mpa")):
        _refused(words, dur.fatigue_check, **{"stress_range_mpa": 100, **bad})


def test_fatigue_strengths_are_of_one_material():
    _disowned(dur.fatigue_check(200, uts_mpa=310), "Steel-1045")
    _stands(dur.fatigue_check(200, uts_mpa=310, endurance_mpa=124))
    _stands(dur.fatigue_check(200, uts_mpa=620))            # a stronger temper of the same steel
    _disowned(dur.fatigue_check(200, uts_mpa=310, endurance_mpa=290), "not of one material")


def test_naming_the_strength_does_not_hide_the_yield():
    al = {"stress_range_mpa": 60, "cycles": 1000, "material": "AL6061-T6"}
    _disowned(dur.fatigue_check(mean_stress_mpa=255, uts_mpa=310, **al), "yield")
    _stands(dur.fatigue_check(mean_stress_mpa=240, uts_mpa=310, **al))
    # a strength on its own is of some other alloy: no yield is borrowed, and the endurance is said to be
    r = dur.fatigue_check(200, mean_stress_mpa=230, cycles=1000, uts_mpa=572)
    _stands(r)
    assert "Steel-1045's, the default" in r["warnings"][0], r


def test_stress_in_the_wrong_unit():
    _disowned(dur.fatigue_check(4e8, uts_mpa=565, endurance_mpa=275), "MPa, not GPa or Pa")
    _disowned(dur.creep_flag(50e6, 100, max_service_temp_c=400), "stress_mpa")
    _disowned(dur.creep_flag(50, 300, max_service_temp_c=40000), "melting point")
    _refused("max_service_temp_c", dur.creep_flag, 50, 300, max_service_temp_c=float("nan"))
    _stands(dur.creep_flag(50, 1500, max_service_temp_c=2500))              # tungsten
    for r in (dur.fatigue_check(0.4), dur.fracture_check(0.05, 1)):
        _stands(r)
        assert "GPa" in r["warnings"][0], r


def test_fracture_where_k_does_not_decide():
    a36 = {"crack_len_mm": 0.5, "material": "Steel-A36"}
    _stands(dur.fracture_check(199, **a36))                 # 0.8 of 250 MPa is 200
    _disowned(dur.fracture_check(201, **a36), "yield")
    _disowned(dur.fracture_check(-100, **a36), "compressive")
    _disowned(dur.fracture_check(100, 0.01), "crack_len_mm")
    _stands(dur.fracture_check(100, 0.02))
    _stands(dur.fracture_check(40, 0.005, fracture_toughness_mpa_sqrt_m=0.85))      # a scratch in glass
    _stands(dur.fracture_check(1500, 0.01, fracture_toughness_mpa_sqrt_m=12))       # a pore in cemented carbide
    _disowned(dur.fracture_check(1500, 0.01, fracture_toughness_mpa_sqrt_m=50), "crack_len_mm")
    _disowned(dur.fracture_check(100, 0.01, "AL6061-T6", fracture_toughness_mpa_sqrt_m=20), "crack_len_mm")
    _disowned(dur.fracture_check(40000, 1, "CastIron-GrayClass40"), "stress_mpa")
    # a toughness on its own does not borrow the default steel's yield
    _stands(dur.fracture_check(500, 0.5, fracture_toughness_mpa_sqrt_m=100))
    _refused("fracture_toughness", dur.fracture_check, 100, 1, fracture_toughness_mpa_sqrt_m=29e6)
    _disowned(dur.fracture_check(100, 1, geometry_factor=112), "geometry_factor")
    _disowned(dur.fracture_check(100, 1, "AL6061-T6", fracture_toughness_mpa_sqrt_m=1.0), "fracture_toughness")


def test_wear_where_archard_does_not_hold():
    bush = {"sliding_dist_m": 1000, "wear_coef": 1e-6, "hardness_mpa": 300}
    _stands(dur.wear_estimate(990, apparent_area_mm2=10, **bush))       # 99 MPa of 100
    _disowned(dur.wear_estimate(1010, apparent_area_mm2=10, **bush), "pressure")
    _disowned(dur.wear_estimate(100, max_depth_mm=0.1, **bush), "apparent_area_mm2")
    _stands(dur.wear_estimate(100, max_depth_mm=0.1, apparent_area_mm2=10, **bush))
    _disowned(dur.wear_estimate(100, 1000, material_pair=["Steel-1045", "Unobtanium"]), "Unobtanium")
    _disowned(dur.wear_estimate(100, 1000, wear_coef=0.5), "wear_coef")
    _refused("hardness_mpa", dur.wear_estimate, 100, 1000, hardness_mpa=2.2e9)
    _refused("apparent_area_mm2", dur.wear_estimate, 100, 1000, apparent_area_mm2=0, max_depth_mm=1)
    pair = {"material_pair": ["Steel-A36", "Steel-1045"]}
    _disowned(dur.wear_estimate(100, 1000, hardness_mpa=2.2, **pair), "hardness_mpa")       # GPa
    _stands(dur.wear_estimate(100, 1000, hardness_mpa=7500, **pair))                        # case hardened
    _disowned(dur.wear_estimate(100, 1000, wear_coef=4.5e-14, hardness_mpa=2200), "m2/N")
    _stands(dur.wear_estimate(100, 1000, wear_coef=1e-10, hardness_mpa=2200))               # full lubrication
    _refused("two names", dur.wear_estimate, 100, 1000, material_pair=["Steel-1045"])
    # hard anodising, chrome on copper and diamond-like carbon: the face that rubs is the coat's
    for base, h in (("AL1100-O", 3900), ("Copper Generic", 9000), ("AL6061-T6", 20000)):
        r = dur.wear_estimate(50, 1e4, [base, "Steel-1045"], 1e-5, h, 200)
        _stands(r)
        assert "coat" in r["warnings"][0], r
    _disowned(dur.wear_estimate(50, 1e4, ["AL1100-O", "Steel-1045"], 1e-5, 102000), "hardness_mpa")
    _disowned(dur.wear_estimate(50, 1e4, ["AL1100-O", "Steel-1045"], 1e-5, 3.9), "hardness_mpa")
    soft = dur._mat_value("AL1100-O", "yield_mpa")          # the coat cracks when the metal under it yields
    _stands(dur.wear_estimate(190 * soft, 1e4, ["AL1100-O", "Steel-1045"], 1e-5, 3900, 200))
    _disowned(dur.wear_estimate(210 * soft, 1e4, ["AL1100-O", "Steel-1045"], 1e-5, 3900, 200), "pressure")


def test_creep_screen_reads_the_stress_too():
    _disowned(dur.creep_flag(260, 100, "Steel-A36"), "yield")
    _stands(dur.creep_flag(240, 100, "Steel-A36"))
    y = dur._mat_value("PP", "yield_mpa")
    _stands(dur.creep_flag(0.24 * y, 23, "PP"))
    _disowned(dur.creep_flag(0.26 * y, 23, "PP"), "creep-rupture")
    _disowned(dur.creep_flag(50, 300, "AL6061-T6", max_service_temp_c=443), "kelvin")
    _stands(dur.creep_flag(50, 190, "AL6061-T6", max_service_temp_c=200))
    alloy718 = dur.creep_flag(200, 600, max_service_temp_c=677)                     # no steel was named
    _stands(alloy718)
    assert "kelvin" in alloy718["warnings"][0], alloy718
    _refused("-273.15", dur.creep_flag, 50, -300)


def test_a_metal_creeps_under_load_below_its_service_temperature():
    for load, temp, card in ((100, 750, "SS304"), (80, 600, "SS304"), (200, 165, "AL6061-T6"), (200, 395, "Steel-A36"), (150, 395, "Steel-A36"), (500, 390, "Ti-6Al-4V"),
                             (200, 390, "CastIron-GrayClass40"), (90, 115, "Mg-AZ31B")):
        r = dur.creep_flag(load, temp, card)
        _disowned(r, "metals creep from")
        assert r["creep_risk"] is True and "creep analysis" in r["reason"], r
    # what ASME II-D allows 304, a light load near its limit, and steel and aluminium where neither creeps
    for load, temp, card in ((100, 450, "SS304"), (60, 600, "SS304"), (5, 750, "SS304"), (10, 790, "SS304"), (150, 200, "Steel-A36"), (240, 350, "Steel-A36"),
                             (150, 80, "AL6061-T6"), (270, 95, "AL6061-T6"), (50, 150, "AL6061-T6"), (110, 395, "Steel-A36")):
        r = dur.creep_flag(load, temp, card)
        _stands(r)
        assert r["creep_risk"] is False and not r["warnings"], r
    # the EN card of the same steel is austenite too, though it carries a ferrite's expansion
    _stands(dur.creep_flag(95, 500, "X5CrNi18-10", max_service_temp_c=800))
    _disowned(dur.creep_flag(100, 750, "X5CrNi18-10", max_service_temp_c=800), "metals creep from")
    # P265GH, near S235, breaks after 100 000 h under 141, 77 and 32 MPa at 400, 450 and 500 C (EN 10216-2)
    for load, temp, stands in ((110, 400, True), (60, 450, True), (100, 500, False), (120, 450, False), (40, 500, False)):
        r = dur.creep_flag(load, temp, "S235JR", max_service_temp_c=540)
        assert r["valid_range_ok"] is stands and r["creep_risk"] is not stands, r
    # past its limit the screen has its answer, and it stands
    hot = dur.creep_flag(100, 820, "SS304")
    assert hot["valid_range_ok"] is True and hot["pass"] is False and hot["creep_risk"] is True, hot


def test_wear_hardness_in_another_scale():
    pair = {"load_n": 100, "sliding_dist_m": 1000, "wear_coef": 1e-4, "material_pair": ["Steel-1045", "Steel-1045"]}
    for h in (60, 180, 400, 560):                               # HRC, HB
        _disowned(dur.wear_estimate(**pair, hardness_mpa=h), "9.81")
    for h in (570, 1667, 7000):                                 # just over what the card breaks at, its 170 HB, 60 HRC
        _stands(dur.wear_estimate(**pair, hardness_mpa=h))
    _disowned(dur.wear_estimate(100, 1000, ["Nylon-6/6", "Steel-1045"], 1e-5, 14), "9.81")     # HB
    # plastics are dented at one to three times their yield, less once damp, a fibre composite far under its strength along them
    for a, b, h in (("PTFE", "Steel-1045", 27), ("Nylon-6/6", "Steel-1045", 95), ("Polyamide 6", "Steel-1045", 65), ("CFRP-Carbon-Epoxy-UD", "CFRP-Carbon-Epoxy-UD", 600)):
        _stands(dur.wear_estimate(100, 1000, [a, b], 1e-5, h))


def test_wear_deeper_than_the_part():
    face = {"load_n": 100, "wear_coef": 1e-4, "hardness_mpa": 930, "apparent_area_mm2": 100}
    _disowned(dur.wear_estimate(sliding_dist_m=1e6, **face), "in metres")
    _disowned(dur.wear_estimate(sliding_dist_m=9.4e5, **face), "in metres")     # 101 mm on 10 x 10
    _stands(dur.wear_estimate(sliding_dist_m=9.2e5, **face))                    # 98.9, a stick of chalk
    _stands(dur.wear_estimate(sliding_dist_m=1000, **face))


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
