"""Drop/impact screening toys — two-sided oracles for ankusdrive.analysis.impact.

Pure-Python, no FreeCAD. Pins the energy-balance identities: G = h/d, the
exact pulse-shape factors, v = sqrt(2gh), mass independence of G, and the
round-trip between the stroke and fragility forms.

Run:  python3 tests/test_impact.py
"""
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import impact as im  # noqa: E402


def test_energy_balance_identity():
    # it falls h + d against the crush force: 1 m onto 10 mm is 1010/10 = 101 weights
    r = im.drop_impact(1000, crush_distance_mm=10)
    assert abs(r["g_avg"] - 101.0) < 1e-9, r["g_avg"]
    assert r["fidelity"] == "exact" and r["band_pct"] is None, r


def test_impact_velocity_closed_form():
    # v = sqrt(2*g*h): 1 m -> 4.429 m/s, and v ~ sqrt(h) (4x height -> 2x v)
    one = im.drop_impact(1000, crush_distance_mm=10)
    four = im.drop_impact(4000, crush_distance_mm=10)
    assert abs(one["impact_velocity_m_s"] - math.sqrt(2 * 9.80665)) < 1e-3
    assert abs(four["impact_velocity_m_s"] / one["impact_velocity_m_s"] - 2.0) < 1e-3


def test_pulse_factors_exact():
    # same stroke, three pulse idealizations: peak/avg = 1, 2, pi/2 exactly
    kw = dict(drop_height_mm=1000, crush_distance_mm=10)
    const = im.drop_impact(pulse="constant", **kw)
    spring = im.drop_impact(pulse="linear_spring", **kw)
    sine = im.drop_impact(pulse="half_sine", **kw)
    assert const["g_peak"] == const["g_avg"], const
    assert abs(spring["g_peak"] / spring["g_avg"] - 2.0) < 1e-9, spring
    assert abs(sine["g_peak"] / sine["g_avg"] - math.pi / 2) < 1e-3, sine


def test_fragility_round_trip():
    # invert for the required crush at a 50 g limit, then run forward with that
    # stroke: the peak must land exactly back on the limit
    inv = im.drop_impact(1000, deceleration_limit_g=50, pulse="linear_spring")
    assert abs(inv["required_crush_mm"] - 1000 / 24) < 1e-3, inv  # 2*(1000 + d)/d = 50
    fwd = im.drop_impact(1000, crush_distance_mm=inv["required_crush_mm"],
                         pulse="linear_spring")
    assert abs(fwd["g_peak"] - 50.0) < 2e-3, fwd["g_peak"]
    # a constant force needs about half the stroke of the spring for the same limit
    crumple = im.drop_impact(1000, deceleration_limit_g=50, pulse="constant")
    assert abs(crumple["required_crush_mm"] - 1000 / 49) < 1e-3, crumple


def test_soft_landing_matches_a_spring_integrated_in_time():
    # 50 mm drop on an elastic pad that gives 25 mm: the h/d rule reads 4 g, the truth is 6
    h, d, g = 0.05, 0.025, 9.80665
    k = 2 * g * (h + d) / d ** 2                                   # per kg, bottoms at d
    x, v, dt, peak = 0.0, math.sqrt(2 * g * h), 1e-6, 0.0
    while v > 0:
        v += (g - k * x) * dt
        x += v * dt
        peak = max(peak, k * x / g)
    r = im.drop_impact(50, crush_distance_mm=25)
    assert abs(peak - 6.0) < 1e-2 and abs(r["g_peak"] - peak) < 1e-2, (r["g_peak"], peak)


def test_mass_cancels_from_g_but_not_force():
    # G is mass-independent (energy AND force scale together); force is linear in m
    light = im.drop_impact(1000, crush_distance_mm=10, mass_g=100)
    heavy = im.drop_impact(1000, crush_distance_mm=10, mass_g=1000)
    assert light["g_peak"] == heavy["g_peak"], (light, heavy)
    assert abs(heavy["peak_force_n"] / light["peak_force_n"] - 10.0) < 1e-3
    assert abs(heavy["energy_j"] - 1.0 * 9.80665 * 1.0) < 1e-3, heavy["energy_j"]
    # without a mass the force/energy fields stay None (not zero)
    nomass = im.drop_impact(1000, crush_distance_mm=10)
    assert nomass["peak_force_n"] is None and nomass["energy_j"] is None


def test_pulse_duration_and_soft_landing_flag():
    # constant-force stroke time t = 2d/v: 10 mm at 4.429 m/s = 4.52 ms
    r = im.drop_impact(1000, crush_distance_mm=10)
    assert abs(r["pulse_duration_ms"] - 2 * 0.010 / r["impact_velocity_m_s"] * 1e3) < 1e-3
    # a crush stroke longer than the drop is suspicious — flagged, not silent
    soft = im.drop_impact(100, crush_distance_mm=200)
    assert soft["valid_range_ok"] is False, soft


def test_a_fall_through_air_and_a_strike_past_small_strain():
    r = im.drop_impact(99e3, crush_distance_mm=500)
    assert r["valid_range_ok"] and not r["warnings"], r["warnings"]
    r = im.drop_impact(101e3, crush_distance_mm=500)
    assert r["valid_range_ok"] is False and "air drag" in r["warnings"][0], r["warnings"]
    steel, rubber = (210e3, 7850), (10, 1100)               # 5172 and 95 m/s
    past = im.past_small_strain
    assert past(25, *steel) is None and "no yield_mpa" in past(27, *steel) and past(100, *steel, 2000) is None
    assert past(9, *rubber) is None and "10 %" in past(10, *rubber) and "10 %" in past(600, *steel, 2000)


def test_a_drop_given_in_metres_or_with_no_cushion():
    for fair in (dict(drop_height_mm=25, crush_distance_mm=1), dict(drop_height_mm=1000, crush_distance_mm=0.2),
                 dict(drop_height_mm=1500, deceleration_limit_g=2e4), dict(drop_height_mm=100, deceleration_limit_g=5000)):
        r = im.drop_impact(**fair)
        assert r["valid_range_ok"] and not r["warnings"], (fair, r["warnings"])
    for odd, word in ((dict(drop_height_mm=1.5, deceleration_limit_g=50), "not metres"), (dict(drop_height_mm=1000, crush_distance_mm=0.025), "cushions nothing"),
                      (dict(drop_height_mm=1000, deceleration_limit_g=9.81e5), "not m/s2")):
        r = im.drop_impact(**odd)
        assert r["valid_range_ok"] is False and word in r["warnings"][0], (odd, r["warnings"])


def test_the_bar_takes_real_solids_only():
    good = dict(velocity_m_s=5, length_mm=100, youngs_gpa=210, density_kg_m3=7850)
    assert im.bar_impact(**good)["valid_range_ok"] and im.bar_impact(**good, yield_mpa=350)["valid_range_ok"]
    r = im.bar_impact(**dict(good, velocity_m_s=2000))
    assert r["valid_range_ok"] is False and "39 %" in r["warnings"][0], r["warnings"]
    for bad in (dict(youngs_gpa=210e3), dict(density_kg_m3=7.85), dict(yield_mpa=3.5e8)):
        try:
            im.bar_impact(**{**good, **bad})
        except ValueError as e:
            assert "is not physical" in str(e), e
        else:
            raise AssertionError(f"accepted {bad}")


def test_the_bar_hears_a_second_opinion():
    """The named material, the density beside the modulus, the thickness beside the length."""
    bar = dict(velocity_m_s=5, length_mm=100)
    for fair in (dict(material="Steel-A36"), dict(material="Steel-A36", youngs_gpa=205, yield_mpa=355), dict(youngs_gpa=0.02, density_kg_m3=3700),
                 dict(youngs_gpa=0.5, density_kg_m3=2200), dict(youngs_gpa=210, density_kg_m3=7850, area_mm2=1e4), dict(material="no such name", youngs_gpa=70, density_kg_m3=2700),
                 dict(youngs_gpa=210, density_kg_m3=7850, velocity_m_s=40, yield_mpa=2000)):
        r = im.bar_impact(**{**bar, **fair})
        assert r["valid_range_ok"] and not r["warnings"], (fair, r["warnings"])
    for odd, word in ((dict(material="Steel-A36", youngs_gpa=2.1), "of Steel-A36"), (dict(material="Steel-A36", yield_mpa=5000), "of Steel-A36"),
                      (dict(youngs_gpa=0.21, density_kg_m3=7850), "nothing as dense"), (dict(youngs_gpa=210, density_kg_m3=7850, length_mm=0.1, area_mm2=100), "is no bar"),
                      (dict(youngs_gpa=210, density_kg_m3=7850, area_mm2=1e-4), "is no bar"), (dict(youngs_gpa=210, density_kg_m3=7850, velocity_m_s=40), "no yield_mpa")):
        r = im.bar_impact(**{**bar, **odd})
        assert r["valid_range_ok"] is False and any(word in w for w in r["warnings"]), (odd, r["warnings"])


def test_the_bar_past_yield():
    a36 = dict(velocity_m_s=20, length_mm=100, material="Steel-A36")
    r = im.bar_impact(**a36, tangent_mpa=2000)
    assert r["valid_range_ok"] is True and abs(r["stress_mpa"] - 304.25) < 0.1 and "bilinear" in r["warnings"][0], r
    # no hardening given, a tangent in GPa, a strike that strains it past 10 %, a brittle bar
    for odd, word in ((dict(a36), "bilinear"), (dict(a36, tangent_mpa=0), "bilinear"), (dict(a36, tangent_mpa=2), "tangent_mpa is in MPa"),
                      (dict(a36, tangent_mpa=2000, velocity_m_s=60), "past 10 %"),
                      (dict(a36, material="PMMA", velocity_m_s=60, tangent_mpa=300), "PMMA breaks at 70 MPa")):
        r = im.bar_impact(**odd)
        assert r["valid_range_ok"] is False and any(word in w for w in r["warnings"]), (odd, r["warnings"])
    assert im.bar_impact(**dict(a36, tangent_mpa=2000, velocity_m_s=55))["valid_range_ok"] is True      # 9.6 %


def test_input_validation():
    nan = float("nan")
    for bad in (
        lambda: im.drop_impact(nan, crush_distance_mm=10),
        lambda: im.drop_impact(1000, crush_distance_mm=nan),
        lambda: im.drop_impact(1000, deceleration_limit_g=nan),
        lambda: im.drop_impact(1000, crush_distance_mm=10, mass_g=math.inf),
        lambda: im.bar_impact(nan, 100, material="Steel-A36"),
        lambda: im.bar_impact(5, nan, material="Steel-A36"),
        lambda: im.bar_impact(5, 100, material="Steel-A36", area_mm2=nan),
        lambda: im.drop_impact(0, crush_distance_mm=10),
        lambda: im.drop_impact(1000),                              # neither mode
        lambda: im.drop_impact(1000, crush_distance_mm=10,
                               deceleration_limit_g=50),           # both modes
        lambda: im.drop_impact(1000, crush_distance_mm=0),
        lambda: im.drop_impact(1000, deceleration_limit_g=-5),
        lambda: im.drop_impact(1000, deceleration_limit_g=1.5),    # under the spring's own 2
        lambda: im.drop_impact(1000, crush_distance_mm=10, pulse="square_wave"),
        lambda: im.drop_impact(1000, crush_distance_mm=10, mass_g=0),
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
