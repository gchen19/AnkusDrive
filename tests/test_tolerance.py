"""Tolerance & GD&T toys — two-sided oracles for ankusdrive.analysis.tolerance.

Pure-Python, no FreeCAD. Each check pins a closed-form result against a hand
calculation AND verifies a deliberately-bad input is caught, mirroring
tests/TOYS.md and docs/SIMULATION_EXAMPLES.md (family 1).

Run:  python3 tests/test_tolerance.py
"""
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import tolerance as tol  # noqa: E402


def test_worstcase_three_links():
    # three identical 10.00 ±0.10 links -> nominal 30, worst-case ±0.30
    chain = [{"name": f"l{i}", "nominal": 10.0, "tol": 0.10} for i in range(3)]
    r = tol.stackup(chain, method="worstcase")
    assert r["nominal"] == 30.0, r["nominal"]
    assert abs(r["worstcase"]["min"] - 29.70) < 1e-6, r["worstcase"]
    assert abs(r["worstcase"]["max"] - 30.30) < 1e-6, r["worstcase"]
    assert "rss" not in r  # worstcase method stops before the rss block


def test_rss_three_links():
    # RSS half-band = sqrt(0.10^2 * 3) = 0.1732 -> [29.83, 30.17]
    # sigma (plus/minus read as 3-sigma) = 0.1732/3 = 0.05774
    chain = [{"name": f"l{i}", "nominal": 10.0, "tol": 0.10} for i in range(3)]
    r = tol.stackup(chain, method="rss")
    assert abs(r["rss"]["sigma"] - 0.057735) < 1e-4, r["rss"]["sigma"]
    assert abs(r["rss"]["min_3s"] - 29.8268) < 1e-3, r["rss"]["min_3s"]
    assert abs(r["rss"]["max_3s"] - 30.1732) < 1e-3, r["rss"]["max_3s"]


def test_doc_example_with_directions():
    # SIMULATION_EXAMPLES.md §1: bore 50 - shoulder 30 - shim 2 = gap 18.0
    chain = [
        {"name": "housing_bore_depth", "nominal": 50.0, "tol": 0.10, "direction": 1},
        {"name": "shoulder", "nominal": 30.0, "tol": 0.05, "direction": -1},
        {"name": "shim", "nominal": 2.0, "tol": 0.02, "direction": -1},
    ]
    r = tol.stackup(chain, method="montecarlo", samples=20000)
    assert r["nominal"] == 18.0, r["nominal"]
    assert abs(r["worstcase"]["min"] - 17.83) < 1e-6, r["worstcase"]
    assert abs(r["worstcase"]["max"] - 18.17) < 1e-6, r["worstcase"]
    assert abs(r["rss"]["sigma"] - 0.037859) < 1e-4, r["rss"]["sigma"]
    # Cpk vs the worst-case envelope: 0.17 / (3*0.0379) ~ 1.49 (the doc's number)
    assert abs(r["montecarlo"]["cpk"] - 1.49) < 0.06, r["montecarlo"]["cpk"]


def test_montecarlo_converges_to_rss():
    # MC std must track the analytical RSS sigma; pct_in_spec against an explicit
    # ±2.6-sigma spec must match the normal-model prediction within ±0.3%.
    import math
    chain = [{"name": f"l{i}", "nominal": 10.0, "tol": 0.10} for i in range(3)]
    rss = tol.stackup(chain, method="rss")["rss"]["sigma"]
    spec = 0.15  # ±0.15 about nominal 30 -> 0.15 / 0.057735 = 2.598 sigma
    r = tol.stackup(chain, method="montecarlo", samples=20000,
                    spec_min=30 - spec, spec_max=30 + spec)
    assert abs(r["montecarlo"]["std"] - rss) / rss < 0.05, (r["montecarlo"]["std"], rss)
    analytic_pct = 100.0 * math.erf((spec / rss) / math.sqrt(2.0))
    assert abs(r["montecarlo"]["pct_in_spec"] - analytic_pct) < 0.3, \
        (r["montecarlo"]["pct_in_spec"], analytic_pct)


def test_fit_check_clearance():
    # ISO H7/g6 on Ø20: hole +0.021/0, shaft -0.007/-0.020
    r = tol.fit_check(hole={"nominal": 20.0, "plus": 0.021, "minus": 0.0},
                      shaft={"nominal": 20.0, "plus": -0.007, "minus": -0.020})
    assert r["fit_class"] == "clearance", r["fit_class"]
    assert abs(r["min_clearance"] - 0.007) < 1e-6, r["min_clearance"]
    assert abs(r["max_clearance"] - 0.041) < 1e-6, r["max_clearance"]
    assert r["prob_interference"] < 1e-4, r["prob_interference"]


def test_fit_check_interference_is_caught():
    # shaft entirely larger than the hole -> always interference, prob ~ 1
    r = tol.fit_check(hole={"nominal": 20.0, "plus": 0.013, "minus": 0.0},
                      shaft={"nominal": 20.0, "plus": 0.035, "minus": 0.022})
    assert r["fit_class"] == "interference", r["fit_class"]
    assert r["max_clearance"] <= 0, r["max_clearance"]
    assert r["prob_interference"] > 0.99, r["prob_interference"]


def test_fit_check_transition_straddles_zero():
    r = tol.fit_check(hole={"nominal": 20.0, "plus": 0.021, "minus": 0.0},
                      shaft={"nominal": 20.0, "plus": 0.015, "minus": 0.002})
    assert r["fit_class"] == "transition", r["fit_class"]
    assert r["min_clearance"] < 0 < r["max_clearance"], r


def test_iso286_h7g6():
    # the handbook spot-check: Ø20 H7/g6
    r = tol.fit_class(20.0, "H7/g6")
    assert abs(r["hole"]["upper_dev"] - 0.021) < 1e-9, r["hole"]
    assert abs(r["hole"]["lower_dev"] - 0.0) < 1e-9, r["hole"]
    assert abs(r["shaft"]["upper_dev"] - (-0.007)) < 1e-9, r["shaft"]
    assert abs(r["shaft"]["lower_dev"] - (-0.020)) < 1e-9, r["shaft"]
    assert r["fit_class"] == "clearance", r["fit_class"]


def test_iso286_other_bands_and_h_shaft():
    # H7/h6 is line-to-line: shaft 0/-IT6. Ø50 band: IT7=25, IT6=16 µm.
    r = tol.fit_class(50.0, "H7/h6")
    assert abs(r["hole"]["upper_dev"] - 0.025) < 1e-9, r["hole"]
    assert abs(r["shaft"]["upper_dev"] - 0.0) < 1e-9, r["shaft"]
    assert abs(r["shaft"]["lower_dev"] - (-0.016)) < 1e-9, r["shaft"]


def _dev(r, side, um):
    # helper: assert a hole/shaft deviation (mm) matches an ISO µm table value
    assert abs(r[side[0]][side[1]] - um / 1000.0) < 1e-9, (side, r[side[0]])


# --- ISO 286-2 shaft-limit goldens (transition/interference), H7 hole ---------
# es/ei in µm from ISO 286-2 Tables (hole-basis fits). Each row spans a size
# band; H7/k6 & H7/n6 are transition, H7/p6 & H7/s6 interference.
#   H7  upper es = +IT7   (Ø10 +15, Ø25 +21, Ø50 +25, Ø100 +35)
_H7_ES = {10.0: 15, 25.0: 21, 50.0: 25, 100.0: 35}
# shaft (es, ei) µm per diameter, from ISO 286-2:
_GOLDEN = {
    "H7/k6": ({10.0: (10, 1), 25.0: (15, 2), 50.0: (18, 2), 100.0: (25, 3)},
              "transition"),
    "H7/n6": ({10.0: (19, 10), 25.0: (28, 15), 50.0: (33, 17), 100.0: (45, 23)},
              "transition"),
    "H7/p6": ({10.0: (24, 15), 25.0: (35, 22), 50.0: (42, 26), 100.0: (59, 37)},
              "interference"),
    "H7/s6": ({10.0: (32, 23), 25.0: (48, 35), 50.0: (59, 43), 100.0: (93, 71)},
              "interference"),
}


def test_iso286_transition_interference_goldens():
    for fit, (table, expected_class) in _GOLDEN.items():
        for dia, (es, ei) in table.items():
            r = tol.fit_class(dia, fit)
            _dev(r, ("hole", "upper_dev"), _H7_ES[dia])
            _dev(r, ("hole", "lower_dev"), 0)
            _dev(r, ("shaft", "upper_dev"), es)
            _dev(r, ("shaft", "lower_dev"), ei)
            assert r["fit_class"] == expected_class, (fit, dia, r["fit_class"])


def test_iso286_interference_handoff_to_press_fit():
    # H7/p6 Ø50: shaft +0.042/+0.026, hole +0.025/0 -> interference band.
    r = tol.fit_class(50.0, "H7/p6")
    assert r["fit_class"] == "interference", r["fit_class"]
    # tightest fit = hole_min - shaft_max = -0.042 -> max interference 0.042;
    # loosest fit = hole_max - shaft_min = 0.025-0.026 = -0.001 -> min 0.001.
    assert abs(r["interference"]["max_mm"] - 0.042) < 1e-9, r["interference"]
    assert abs(r["interference"]["min_mm"] - 0.001) < 1e-9, r["interference"]
    assert r["interference"]["next"] == "press_fit_stress", r["interference"]


def test_iso286_transition_interference_band_signs():
    # a transition fit (H7/n6 Ø25) exposes a negative min interference (some
    # assemblies clear), while max interference is positive.
    r = tol.fit_class(25.0, "H7/n6")
    assert r["fit_class"] == "transition", r["fit_class"]
    assert r["interference"]["min_mm"] < 0 < r["interference"]["max_mm"], r["interference"]
    # js is transition and symmetric about the shaft basic size
    rjs = tol.fit_class(25.0, "H7/js6")
    assert abs(rjs["shaft"]["upper_dev"] + rjs["shaft"]["lower_dev"]) < 1e-9, rjs["shaft"]


def test_iso286_unsupported_is_explicit():
    # non-H hole basis (shaft-basis) is refused with the supported set named
    try:
        tol.fit_class(20.0, "G7/h6")
    except NotImplementedError:
        pass
    else:
        raise AssertionError("expected NotImplementedError for non-H hole")
    # unknown shaft letter refused
    try:
        tol.fit_class(20.0, "H7/z6")
    except NotImplementedError:
        pass
    else:
        raise AssertionError("expected NotImplementedError for unknown shaft letter")
    # out-of-table size
    try:
        tol.fit_class(800.0, "H7/g6")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for >500 mm")


def test_gdt_position_and_bonus():
    # true position: 0.1 mm offset in x -> diametral 0.2; zone 0.25 -> pass
    r = tol.gdt_check("position", zone=0.25, offset={"x": 0.1, "y": 0.0})
    assert abs(r["actual"] - 0.2) < 1e-9, r["actual"]
    assert r["pass"] is True and abs(r["margin"] - 0.05) < 1e-9, r
    # tighter zone fails...
    assert tol.gdt_check("position", zone=0.15, offset={"x": 0.1})["pass"] is False
    # ...but MMC bonus restores it
    bonus = tol.gdt_check("position", zone=0.15, offset={"x": 0.1}, mmc_bonus=0.10)
    assert bonus["pass"] is True, bonus


def _refused(words, fn, *a, **k):
    try:
        fn(*a, **k)
    except ValueError as e:
        assert words in str(e), e
    else:
        raise AssertionError(f"{fn.__name__} answered {a} {k}")


def test_gdt_takes_only_what_was_measured():
    nan, inf = float("nan"), float("inf")
    for offset in ({"dx": 0.5, "dy": 0.5}, {"X": 0.5, "Y": 0.5}, {}, {"x": 0.1, "z": 0.1}):
        _refused("x and y", tol.gdt_check, "position", 0.2, offset=offset)
    for bad in ({"zone": -0.2, "mmc_bonus": 50}, {"zone": nan}, {"mmc_bonus": inf}, {"mmc_bonus": -0.1}, {"actual": nan}, {"actual": -0.1}):
        _refused("finite", tol.gdt_check, **{"control": "position", "zone": 0.2, "actual": 0.0, **bad})
    # the radial distance typed beside the offset it came from: 0.15 fits the zone, 0.3 across does not
    _refused("0.3 mm across", tol.gdt_check, "position", 0.2, actual=0.15, offset={"x": 0.09, "y": 0.12})
    assert tol.gdt_check("position", 0.4, actual=0.3, offset={"x": 0.09, "y": 0.12})["pass"] is True
    um = tol.gdt_check("position", zone=200, actual=0.5)
    assert um["pass"] is False and um["valid_range_ok"] is False and "um" in um["warnings"][0], um
    # both in um; a weldment out by millimetres; zero tolerance at MMC
    for zone, actual, bonus in ((200, 50, 0), (12, 8, 0), (0, 0.1, 0.15)):
        r = tol.gdt_check("position", zone=zone, actual=actual, mmc_bonus=bonus)
        assert r["pass"] is True and r["valid_range_ok"] is True, r


def test_a_wide_zone_may_be_um():
    panel = tol.gdt_check("profile_surface", 12, actual=0.5)
    assert panel["pass"] is None and panel["valid_range_ok"] is None and "not um" in panel["warnings"][0], panel
    for zone, actual in ((200, 0.5), (50, 0.02), (100, 9)):
        um = tol.gdt_check("position", zone, actual=actual)
        assert um["pass"] is False and um["valid_range_ok"] is False, um


def test_no_bonus_where_y14_5_gives_none():
    for control in ("runout", "total_runout", "circularity", "cylindricity", "concentricity", "profile_line", "profile_surface"):
        _refused("no mmc_bonus", tol.gdt_check, control, 0.05, actual=0.08, mmc_bonus=0.05)
        assert tol.gdt_check(control, 0.05, actual=0.04)["pass"] is True
        assert tol.gdt_check(control, 0.05, actual=0.08)["pass"] is False
    for control in ("position", "perpendicularity", "parallelism", "angularity"):
        r = tol.gdt_check(control, 0.05, actual=0.08, mmc_bonus=0.05)
        assert r["pass"] is True and r["valid_range_ok"] is True and r["warnings"] == [], r
    # a surface has no bonus and a feature of size has one: open only where the bonus decides
    for control in ("flatness", "straightness"):
        for actual, passed, stands in ((0.05, True, True), (0.06, None, None), (0.1, None, None), (0.11, False, True)):
            r = tol.gdt_check(control, 0.05, actual=actual, mmc_bonus=0.05)
            assert r["pass"] is passed and r["valid_range_ok"] is stands and len(r["warnings"]) == (passed is None), r
    um = tol.gdt_check("flatness", 0.05, actual=0.06, mmc_bonus=50)
    assert um["pass"] is None and um["valid_range_ok"] is False, um


def test_deviations_are_not_limits_of_size():
    def link(nominal, plus, minus):
        return {"name": "a", "nominal": nominal, "plus": plus, "minus": minus}
    # limits of size, from a shim to a frame; g6 and f7 in um; a negative nominal
    for bad in ((50, 50.1, 49.9), (0.1, 0.11, 0.09), (3000, 3001, 2999), (20, 19.993, 19.98), (20, -7, -20), (20, -20, -41), (50, -9, -25),
                (-20, -19.9, -20.1)):
        r = tol.stackup([link(*bad), {"nominal": 10, "tol": 0.1}])
        assert r["valid_range_ok"] is False and "limits of size" in r["warnings"][0] and len(r["warnings"]) == 1, (bad, r)
        assert tol.fit_check(link(*bad), link(bad[0], 0, -0.01))["valid_range_ok"] is False, bad
    # a11 on 1.5 mm, a forging and a casting left over size, a shrink fit, a gap with no nominal, an exact size
    for good in ((1.5, -0.27, -0.33), (30, 11, 5), (100, 6, 3), (500, 0.6, 0.55), (0, 0.3, 0.1), (20, 0, 0), (20, 0.021, 0)):
        r = tol.stackup([link(*good)])
        assert r["valid_range_ok"] is True and r["warnings"] == [], (good, r)
    assert tol.fit_check({"nominal": 1.5, "plus": 0.06, "minus": 0}, link(1.5, -0.27, -0.33))["valid_range_ok"] is True


def test_fit_check_reads_millimetres():
    def fit(hole, shaft):
        return tol.fit_check(dict(zip(("nominal", "plus", "minus"), hole)), dict(zip(("nominal", "plus", "minus"), shaft)))
    for hole, shaft, words in (((20, 21, 0), (20, -7, -20), "not um"), ((50, 25, 0), (50, -9, -25), "not um"),
                               ((300, 23, 0), (300, 0, -16), "not um"), ((20, 0.021, 0), (0.02, -7e-6, -2e-5), "both in mm"),
                               ((0.787, 0.001, 0), (20, 0, -0.01), "both in mm")):
        r = fit(hole, shaft)
        assert r["valid_range_ok"] is False and words in r["warnings"][0], r
    # a tight fit, a pin in a loose hole, a cored hole
    for hole, shaft in (((20, 0.021, 0), (20, -0.007, -0.02)), ((8, 0.1, -0.1), (5, 0.1, -0.1)), ((20, 2, -2), (16, 0.5, -0.5))):
        r = fit(hole, shaft)
        assert r["valid_range_ok"] is True and r["warnings"] == [], r


def test_cpk_needs_limits_and_samples():
    chain = [{"nominal": 30, "tol": 0.05}]
    for bad, words in (({"spec_min": float("nan"), "spec_max": 30.1}, "spec_min"), ({"spec_max": float("inf")}, "spec_max"),
                       ({"spec_min": 30.1, "spec_max": 29.9}, "below")):
        _refused(words, tol.stackup, chain, method="montecarlo", **bad)
    # one limit alone may lie past the other end of the chain: none of it is in
    above = tol.stackup(chain, method="montecarlo", spec_min=31)
    assert above["montecarlo"]["pct_in_spec"] == 0.0 and above["montecarlo"]["cpk"] < -15 and above["valid_range_ok"] is True, above
    assert tol.stackup([{"nominal": 30, "tol": 0}], method="montecarlo")["montecarlo"]["cpk"] is None
    few = tol.stackup(chain, method="montecarlo", samples=999)
    assert few["valid_range_ok"] is False and "samples" in few["warnings"][0], few
    assert tol.stackup(chain, method="montecarlo", samples=1000)["valid_range_ok"] is True
    _refused("samples", tol.stackup, chain, method="montecarlo", samples=0)


def test_gdt_form_and_bad_control():
    assert tol.gdt_check("flatness", zone=0.05, actual=0.03)["pass"] is True
    assert tol.gdt_check("flatness", zone=0.05, actual=0.06)["pass"] is False
    try:
        tol.gdt_check("teleportation", zone=0.1, actual=0.0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for unknown control")


def test_sign_convention_and_empty_chain():
    # plus < minus is a sign-convention error (caught, not silently swapped)
    try:
        tol.stackup([{"nominal": 10.0, "plus": -0.1, "minus": 0.1}])
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError when plus < minus")
    # empty chain and unknown method both raise
    for bad in (lambda: tol.stackup([]),
                lambda: tol.stackup([{"nominal": 1, "tol": 0.1}], method="bogus")):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


def test_iso2768_general_tolerances():
    # ISO 2768-1 Table 1 spot checks: the ± a bare "ISO 2768-<class>" drawing
    # note assigns. These feed the handle-derived stackup chain (issue #175).
    assert tol.general_tolerance_mm(20, "m") == 0.2       # 6-30 band, medium
    assert tol.general_tolerance_mm(20, "f") == 0.1
    assert tol.general_tolerance_mm(100, "m") == 0.3      # 30-120 band
    assert tol.general_tolerance_mm(2.0, "c") == 0.2      # 0.5-3 band, coarse
    assert tol.general_tolerance_mm(350, "v") == 2.5      # 120-400, very coarse
    assert tol.general_tolerance_mm(4000, "m") == 2.0     # top band inclusive
    assert tol.general_tolerance_mm(30, "m") == 0.2       # band bound inclusive
    assert tol.general_tolerance_mm(30.001, "m") == 0.3   # just past the bound


def test_iso2768_refuses_uncovered_inputs():
    for bad in (lambda: tol.general_tolerance_mm(0.4),          # under 0.5 mm
                lambda: tol.general_tolerance_mm(4001),         # over 4000 mm
                lambda: tol.general_tolerance_mm(10, "x"),      # unknown class
                lambda: tol.general_tolerance_mm(3000, "f"),    # f untabulated
                lambda: tol.general_tolerance_mm(2.0, "v")):    # v untabulated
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
