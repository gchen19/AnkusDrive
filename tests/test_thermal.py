"""Lumped transient thermal toys — two-sided oracles for
ankusdrive.analysis.thermal.

Pure-Python, no FreeCAD. Pins the first-order RC response against the exact
exponential AND checks the degenerate/limit cases, mirroring tests/TOYS.md and
docs/SIMULATION_EXAMPLES.md (family 4).

Run:  python3 tests/test_thermal.py
"""
import math
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import materials, thermal as th  # noqa: E402


def test_rc_warmup_matches_exact_exponential():
    # §4 toy: m=120 g, c_p=900, P=15 W, h=12, A=20000 mm^2, T_amb=25, t=300 s
    # dT_ss=62.5 K -> t_steady=87.5; tau=450 s; T(300)=55.4; reached 48.7%
    r = th.thermal_lumped(mass_g=120, power_w=15, h_conv=12, area_mm2=20000,
                          c_p="900 J/kg/K", t_ambient_c=25, duration_s=300)
    assert abs(r["delta_t_steady_k"] - 62.5) < 0.1, r["delta_t_steady_k"]
    assert abs(r["t_steady_c"] - 87.5) < 0.1, r["t_steady_c"]
    assert abs(r["time_constant_s"] - 450.0) < 0.01, r["time_constant_s"]
    assert abs(r["t_final_c"] - 55.4) < 0.1, r["t_final_c"]
    assert abs(r["reached_steady_pct"] - 48.7) < 0.2, r["reached_steady_pct"]


def test_one_time_constant_is_63_percent():
    # at t = tau the body must reach T_amb + 0.632*dT_ss (the RC signature)
    r = th.thermal_lumped(mass_g=120, power_w=15, h_conv=12, area_mm2=20000,
                          c_p=900, t_ambient_c=25, duration_s=450)
    expected = 25 + 0.63212 * 62.5
    assert abs(r["t_final_c"] - expected) < 0.05, (r["t_final_c"], expected)
    assert abs(r["reached_steady_pct"] - 63.2) < 0.2, r["reached_steady_pct"]


def test_limits_zero_power_and_long_time():
    # zero power -> stays at ambient, no spurious rise
    z = th.thermal_lumped(mass_g=120, power_w=0, h_conv=12, area_mm2=20000,
                          c_p=900, t_ambient_c=25, duration_s=1000)
    assert abs(z["t_steady_c"] - 25.0) < 1e-9, z["t_steady_c"]
    assert abs(z["t_final_c"] - 25.0) < 1e-9, z["t_final_c"]
    # duration >> 5*tau -> converges to steady (no numerical overshoot)
    long = th.thermal_lumped(mass_g=120, power_w=15, h_conv=12, area_mm2=20000,
                             c_p=900, t_ambient_c=25, duration_s=10 * 450)
    assert abs(long["t_final_c"] - long["t_steady_c"]) < 0.05, long


def test_radiation_screen_two_sided():
    # forced air (h=150) over a barely warm body must NOT flag radiation as significant...
    cool = th.thermal_lumped(mass_g=120, power_w=15, h_conv=150, area_mm2=20000,
                             c_p=900, t_ambient_c=25)
    assert cool["radiation_significant"] is False, cool["h_rad_w_m2k"]
    # ...but at 87.5 C and h=12 it carries a third of the heat (this test used to call that
    # insignificant): h_rad ~6 W/m2K against 12
    warm = th.thermal_lumped(mass_g=120, power_w=15, h_conv=12, area_mm2=20000,
                             c_p=900, t_ambient_c=25)
    assert warm["radiation_significant"] is True, warm["h_rad_w_m2k"]
    # ...but a hot body with weak convection (T_steady>150 C, low h) must flip it
    hot = th.thermal_lumped(mass_g=120, power_w=80, h_conv=5, area_mm2=20000,
                            c_p=900, t_ambient_c=25)
    assert hot["t_steady_c"] > 150, hot["t_steady_c"]
    assert hot["radiation_significant"] is True, hot["h_rad_w_m2k"]


def test_specific_heat_from_material_and_errors():
    # c_p can come from the Materials DB (AL6061-T6 specific_heat = 896 J/kg/K)
    r = th.thermal_lumped(mass_g=100, power_w=10, h_conv=10, area_mm2=10000,
                          material="AL6061-T6", duration_s=100)
    # tau = m*cp/(h*A) = 0.1*896/(10*0.01) = 896 s
    assert abs(r["time_constant_s"] - 896.0) < 1.0, r["time_constant_s"]
    # neither c_p nor a usable material -> raise
    try:
        th.thermal_lumped(mass_g=100, power_w=10, h_conv=10, area_mm2=10000)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without c_p or material")
    # zero area -> raise (no divide-by-zero)
    try:
        th.thermal_lumped(mass_g=100, power_w=10, h_conv=10, area_mm2=0, c_p=900)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for zero area")


def test_transient_1d_matches_heisler_one_term():
    # Bi=1, Fo=1 (L=0.1 m, k=10, h=100, alpha=1e-4, t=100 s): center 65.0 C
    r = th.thermal_transient_1d(half_thickness_mm=100, h_conv=100, duration_s=100,
                                k=10, alpha_m2_s=1e-4, t_initial_c=100, t_ambient_c=25)
    assert abs(r["biot"] - 1.0) < 1e-6 and abs(r["fourier"] - 1.0) < 1e-6, r
    assert abs(r["eigenvalue_1"] - 0.8603) < 1e-3, r["eigenvalue_1"]
    assert abs(r["t_center_c"] - 65.0) < 0.2, r["t_center_c"]
    assert r["t_surface_c"] < r["t_center_c"], r       # surface leads the center
    assert r["one_term_valid"] is True, r


def test_transient_1d_agrees_with_lumped_at_small_biot():
    # thin, high-conductivity slab -> isothermal -> the lumped exponential
    s = th.thermal_transient_1d(half_thickness_mm=5, h_conv=20, duration_s=200,
                                material="AL6061-T6", t_initial_c=100, t_ambient_c=25)
    assert s["biot"] < 0.01, s["biot"]
    assert abs(s["t_center_c"] - s["t_center_lumped_c"]) < 0.5, s
    assert s["lumped_agrees"] is True, s


def _trust(r, words=None):
    assert (r["valid_range_ok"], bool(r["warnings"])) == ((True, False) if words is None else (False, True)), r
    assert words is None or any(re.search(words, w) for w in r["warnings"]), (words, r["warnings"])


def test_lumped_biot():
    # 100 x 100 x 50 mm of 304: V/A = 12.5 mm, Bi = h x 0.0125 x (4 / 0.04 / 0.0125 / 8000 = 1) / 16.2
    block = dict(mass_g=4000, power_w=200, area_mm2=4e4)
    high = th.thermal_lumped(material="SS304", h_conv=500, **block)
    _trust(high, r"Biot.*body_conduction_submit")
    assert abs(high["biot"] / 0.39 - 1) < 0.05, high["biot"]
    _trust(th.thermal_lumped(material="SS304", h_conv=100, **block))
    _trust(th.thermal_lumped(c_p=500, k_w_mk=16, density_kg_m3=8000, h_conv=500, **block), "Biot")
    _trust(th.thermal_lumped(c_p=385, k_w_mk=398, density_kg_m3=8960, h_conv=500, **block))
    # no metal has a c_p of 1300, so even the best plastic decides it; 500 could be steel or copper
    _trust(th.thermal_lumped(c_p=1300, h_conv=500, **block), "Biot.*at least")
    unsaid = th.thermal_lumped(c_p=500, h_conv=500, **block)
    assert unsaid["valid_range_ok"] is None and unsaid["biot"] is None and "not checked" in unsaid["warnings"][0], unsaid
    # light enough to pass in any solid
    _trust(th.thermal_lumped(c_p=900, mass_g=30, power_w=1, area_mm2=3e4, h_conv=3))
    # a doubt that stands outranks a check that could not be made
    assert th.thermal_lumped(c_p=0.5, h_conv=500, **block)["valid_range_ok"] is False


def test_lumped_impossible_numbers():
    box = dict(material="AL6061-T6", mass_g=120, area_mm2=2e4)
    _trust(th.thermal_lumped(power_w=15, h_conv=12, **box))
    _trust(th.thermal_lumped(power_w=15000, h_conv=12, **box), "not physical|melted")
    _trust(th.thermal_lumped(power_w=-100, h_conv=12, **box), "absolute zero")
    _trust(th.thermal_lumped(power_w=15, h_conv=1e6, **box), "h_conv = ")
    _trust(th.thermal_lumped(power_w=15, h_conv=12, k_w_mk=1.67, **box), "k_w_mk = 1.67.*AL6061")
    _trust(th.thermal_lumped(power_w=15, h_conv=12, **{**box, "mass_g": 1.2e-7}), "mean thickness")
    # a short pulse of the same power does not get that far
    _trust(th.thermal_lumped(power_w=15000, h_conv=12, duration_s=1, **box))


def test_property_and_temperature_doubts():
    doubts = th.property_doubts
    assert doubts("Copper", k=350, rho=8900, cp=385) == [] == doubts(None, k=3.98) == doubts("Copper", k=None)
    assert not doubts(None, k=0.035, rho=9, cp=1400) and doubts(None, k=0.5, rho=9, cp=1400)          # melamine foam
    assert "Copper" in doubts("Copper", k=3.98)[0] and "kg/m3" in doubts(None, rho=7.9)[0]
    al, abs_, steel = (materials.get(n) for n in ("AL6061-T6", "ABS", "SS304"))
    assert th.temperature_doubts({"t": 600.0}, [al]) == [] and "melted" in th.temperature_doubts({"t": 700.0}, [al])[0]
    assert "ABS" in th.temperature_doubts({"t": 600.0}, [abs_])[0]
    # the hotter-melting of two decides, and an unnamed one is anything up to 4000 C
    assert th.temperature_doubts({"t": 700.0}, [al, steel]) == [] == th.temperature_doubts({"t": 3000.0}, [al, {}])
    assert th.temperature_doubts({"t": 4500.0}, [{}]) and th.temperature_doubts({"t": -300.0})


def test_properties_together():
    doubts = th.property_doubts
    # each value alone is some material's
    assert "rho x cp" in doubts(None, k=16, rho=7900, cp=4800)[0] and "a gas's" in doubts(None, k=16, rho=10, cp=400)[0]
    for ok in (dict(k=28, rho=7600, cp=650), dict(k=0.026, rho=1.2, cp=1005), dict(k=0.035, rho=15, cp=1400), dict(k=0.6, rho=1000, cp=4180)):
        assert doubts(None, **ok) == [], (ok, doubts(None, **ok))
    assert doubts(None, k=0.045, rho=0.12, cp=840) and doubts(None, k=0.1, rho=0.4, cp=1000)      # a foam and a concrete in g/cm3 are no air
    cold = dict(rho=8960, cp=7)
    assert doubts("Copper", t_c=-269, k=2000, **cold) == [] and doubts("Copper", k=2000, **cold)
    for slip in (dict(k=16200), dict(cp=0.48), dict(rho=7.9)):
        assert doubts(None, t_c=-196, **{**dict(k=16.2, rho=7900, cp=480), **slip}), slip
    fluid = lambda k, heat, pr: th.fluid_doubts(k, heat, pr, "rho x cp")
    for ok in ((0.6, 4.2e6, 7.0), (0.026, 1200.0, 0.71), (71.0, 1.1e6, 0.005), (0.06, 2e3, 0.23), (0.48, 2.9e6, 1.4)):
        assert fluid(*ok) == [], (ok, fluid(*ok))
    for bad in ((600.0, 4.2e9, 7.0), (0.6, 4.2e3, 7.0), (0.6, 4.2e4, 0.007)):
        assert fluid(*bad), bad


def test_not_a_number_is_refused():
    nan, inf = math.nan, math.inf
    lump = dict(mass_g=120, power_w=15, h_conv=12, area_mm2=2e4, material="AL6061-T6")
    plate = dict(half_thickness_mm=20, h_conv=500, duration_s=60, k=16, rho=7900, cp=480)
    for run, args, names in ((th.thermal_lumped, lump, ("mass_g", "power_w", "h_conv", "area_mm2", "t_ambient_c", "duration_s")),
                             (th.thermal_transient_1d, plate, ("half_thickness_mm", "duration_s", "k", "rho", "cp", "t_initial_c"))):
        for name in names:
            for value in (nan, inf) if name not in ("t_ambient_c", "t_initial_c") else (nan,):
                try:
                    run(**{**args, name: value})
                except ValueError:
                    continue
                raise AssertionError((name, value))


def test_transient_1d_trust():
    plate = dict(half_thickness_mm=20, h_conv=500, duration_s=60)
    _trust(th.thermal_transient_1d(material="SS304", **plate))
    _trust(th.thermal_transient_1d(k=16, alpha_m2_s=4.1e-6, **plate))
    _trust(th.thermal_transient_1d(k=16, alpha_m2_s=4.1, **plate), "alpha_m2_s")
    _trust(th.thermal_transient_1d(material="SS304", alpha_m2_s=4.1e-4, **plate), "alpha_m2_s.*SS304")
    _trust(th.thermal_transient_1d(material="SS304", rho=8.0, **plate), "rho")
    _trust(th.thermal_transient_1d(material="SS304", **{**plate, "h_conv": 1e6}), "h_conv")
    _trust(th.thermal_transient_1d(material="SS304", **{**plate, "half_thickness_mm": 1e8}), "half_thickness_mm")
    _trust(th.thermal_transient_1d(material="SS304", **{**plate, "half_thickness_mm": 1e5}))         # 100 m of rock is a question
    _trust(th.thermal_transient_1d(k=16, alpha_m2_s=4.1e-3, **plate), "k / alpha_m2_s")
    for cold in ({"t_ambient_c": -400}, {"t_initial_c": -273.15}):
        try:
            th.thermal_transient_1d(material="SS304", **plate, **cold)
        except ValueError as e:
            assert "absolute zero" in str(e)
        else:
            raise AssertionError(cold)


def test_transient_1d_melts_or_is_a_foil():
    plate = dict(half_thickness_mm=10, h_conv=100, duration_s=10)
    _trust(th.thermal_transient_1d(material="ABS", t_initial_c=1500, **plate), "t_initial_c.*ABS has melted")
    _trust(th.thermal_transient_1d(material="Copper", t_initial_c=20, t_ambient_c=1400, **plate))    # 60 C at its surface
    _trust(th.thermal_transient_1d(material="Copper", t_initial_c=20, t_ambient_c=1400, **{**plate, "duration_s": 1e4}), "t_surface_c.*melted")
    _trust(th.thermal_transient_1d(material="Steel-A36", t_initial_c=900, **plate))
    _trust(th.thermal_transient_1d(k=16, alpha_m2_s=4.1e-6, t_initial_c=1500, **plate))
    steel = dict(material="Steel-A36", h_conv=500, t_initial_c=800)
    for half, seconds, holds in ((0.01, 20, False), (0.1, 100, False), (0.01, 0.1, True), (1.0, 100, True), (10.0, 20, True), (1.0, 1e5, True)):
        _trust(th.thermal_transient_1d(half_thickness_mm=half, duration_s=seconds, **steel), *[] if holds else ["half_thickness_mm.*foil"])
    # the same question to the solve
    assert th.slab_doubts(10, 10, 280, 1500, 900, materials.get("ABS")) and th.slab_doubts(10, 10, 280, 20, None, {}) == []


def test_transient_1d_errors():
    # no properties resolvable
    try:
        th.thermal_transient_1d(half_thickness_mm=10, h_conv=10, duration_s=10)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without k/rho/cp or alpha")
    # non-positive geometry
    try:
        th.thermal_transient_1d(half_thickness_mm=0, h_conv=10, duration_s=10,
                                k=10, alpha_m2_s=1e-4)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for zero thickness")


def test_lumped_long_after_steady_and_radiation_alone():
    # a month at tau = 30 s overflowed; 2 W off 100 cm2 of black surface with next to no convection
    r = th.thermal_lumped(mass_g=0.1, power_w=0.05, h_conv=10, area_mm2=300, c_p=900, duration_s=2.6e6)
    assert r["t_final_with_radiation_c"] == r["t_steady_with_radiation_c"], r
    r = th.thermal_lumped(mass_g=20, power_w=2, h_conv=1e-3, area_mm2=1e4, c_p=900, emissivity=1,
                          duration_s=1e7)
    want = (2 / (5.670374419e-8 * 0.01) + 298.15 ** 4) ** 0.25 - 273.15
    assert abs(r["t_final_with_radiation_c"] - want) < 0.05, (r, want)


def test_lumped_with_radiation_closes_the_energy_balance():
    # 5 W painted enclosure, 300 cm2, h=8, eps 0.9: Q = A[h dT + eps sigma (T^4 - Ta^4)]
    r = th.thermal_lumped(mass_g=100, power_w=5, h_conv=8, area_mm2=30000, c_p=900,
                          t_ambient_c=25, emissivity=0.9, duration_s=1e5)
    t = r["t_steady_with_radiation_c"] + 273.15
    q = 0.03 * (8 * (t - 298.15) + 0.9 * 5.670374419e-8 * (t ** 4 - 298.15 ** 4))
    assert abs(q - 5.0) < 0.01, (q, r)
    assert abs(r["t_final_with_radiation_c"] - r["t_steady_with_radiation_c"]) < 0.02, r
    for bad in (dict(mass_g=-5), dict(emissivity=3), dict(t_ambient_c=-300)):
        try:
            th.thermal_lumped(**{**dict(mass_g=1, power_w=1, h_conv=1, area_mm2=1, c_p=1), **bad})
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_transient_1d_is_exact_at_early_times():
    # Fo = 0.002: the centre has not felt the surface, the surface follows the
    # semi-infinite solid: theta = exp(h^2 a t/k^2) erfc(h sqrt(a t)/k)
    L, k, a, h = 0.05, 0.2, 1e-7, 100.0
    t = 0.002 * L * L / a
    r = th.thermal_transient_1d(half_thickness_mm=50, h_conv=h, duration_s=t, k=k,
                                alpha_m2_s=a, t_initial_c=200, t_ambient_c=25)
    x = h * math.sqrt(a * t) / k
    surface = 25 + 175 * math.exp(x * x) * math.erfc(x)
    assert abs(r["t_center_c"] - 200.0) < 0.01, r
    assert abs(r["t_surface_c"] - surface) < 0.05, (r, surface)


def test_strip_exchange_limits():
    s = 5.670374419e-8
    # black strips see F of each other: 100 mm wide, 100 mm apart, F = sqrt(2) - 1
    r = th.strip_exchange(400, 25, 1.0, 1.0, 0.1, 0.1, 25)
    assert abs(r["flux_w_m2"] - s * (673.15 ** 4 - 298.15 ** 4) * (2 ** 0.5 - 1)) < 1e-6, r
    # a vanishing gap is the infinite-plate formula, both ways round
    near = th.strip_exchange(400, 25, 0.8, 0.5, 1.0, 1e-7, 25)
    flat = th.radiation_exchange(400, 25, 0.8, 0.5)["two_plate_flux_w_m2"]
    assert abs(near["flux_w_m2"] / flat - 1) < 1e-5 and abs(near["flux_out_1_w_m2"] / flat - 1) < 1e-5


# --- radiation exchange (P3 M2 oracle) ----------------------------------------

_SIGMA = 5.670374419e-8


def test_gap_doubts():
    # black bodies at 400 and 25 C exchange 11196 W/m2; at 400 C the waves are 4.3 um long
    assert th.gap_doubts(400, 25, 25, 1e-5, 11100.0) == [] == th.gap_doubts(20, -196, 20, 2e-5)
    assert "tunnels" in th.gap_doubts(400, 25, 25, 1e-6, 100.0)[0] and "tunnels" in th.gap_doubts(-100, -196, -196, 1e-5)[0]
    assert "black bodies" in th.gap_doubts(400, 25, 25, 0.01, -2.8e6)[0]


def test_radiation_two_plate_closed_form():
    # §M2 anchor: T1=500C, T2=100C, eps1=eps2=0.8 -> q = sigma*dT4/(1/e1+1/e2-1).
    r = th.radiation_exchange(500, 100, 0.8, 0.8)
    expected = _SIGMA * (773.15 ** 4 - 373.15 ** 4) / (1 / 0.8 + 1 / 0.8 - 1)
    assert abs(r["flux_w_m2"] - expected) < 1e-3, (r["flux_w_m2"], expected)
    # with F=1 and equal areas the general network IS the two-plate limit
    assert abs(r["flux_w_m2"] - r["two_plate_flux_w_m2"]) < 1e-6, r


def test_radiation_black_surroundings_is_emissive_power():
    # eps2 = 1 (black surround) collapses to q = eps1*sigma*(T1^4 - T2^4).
    r = th.radiation_exchange(500, 100, 0.7, 1.0)
    expected = 0.7 * _SIGMA * (773.15 ** 4 - 373.15 ** 4)
    assert abs(r["flux_w_m2"] - expected) < 1e-3, (r["flux_w_m2"], expected)


def test_radiation_lower_emissivity_lowers_flux():
    hi = th.radiation_exchange(500, 100, 0.9, 0.9)["flux_w_m2"]
    lo = th.radiation_exchange(500, 100, 0.3, 0.3)["flux_w_m2"]
    assert lo < hi, (lo, hi)
    # zero net exchange at equal temperatures
    assert abs(th.radiation_exchange(200, 200, 0.8, 0.5)["flux_w_m2"]) < 1e-9


def test_radiation_general_enclosure_area_ratio():
    # general two-surface network: a larger surface 2 raises the exchange toward the
    # black-cavity limit; with A2=A1 it is the two-plate form.
    eq = th.radiation_exchange(400, 25, 0.6, 0.6, area_1_m2=1.0, area_2_m2=1.0)
    big = th.radiation_exchange(400, 25, 0.6, 0.6, area_1_m2=1.0, area_2_m2=100.0)
    assert abs(eq["flux_w_m2"] - eq["two_plate_flux_w_m2"]) < 1e-6, eq
    assert big["flux_w_m2"] > eq["flux_w_m2"], (big["flux_w_m2"], eq["flux_w_m2"])


def test_a_conductivity_beside_the_heat_a_solid_holds():
    def plate(**a):
        return th.thermal_transient_1d(20, 500, 120, t_initial_c=200, **a)
    slip = plate(k=0.0162, rho=8000, cp=500)                # W/mm/K
    assert slip["valid_range_ok"] is False and "k / (rho x cp)" in slip["warnings"][0] and "W/mm/K" in slip["warnings"][0], slip
    for a in (dict(k=16.2, alpha_m2_s=4e-4), dict(k=400, alpha_m2_s=1.2e-3), dict(k=16.2, rho=80, cp=500)):
        r = plate(**a)
        assert r["valid_range_ok"] is False and "graphite" in r["warnings"][0], r
    # steel, an evacuated panel, a bed of steel powder, a melting wax, foams of aluminium and graphite, silver, graphite film, diamond, foam rubber, the soil
    # of the Moon, the slowest coolant (FC-72)
    for k, rho, cp in ((16.2, 8000, 500), (0.0045, 200, 800), (0.2, 4300, 500), (0.2, 900, 10000), (8, 270, 900), (40, 270, 710), (150, 500, 700),
                       (429, 10490, 235), (700, 850, 850), (2000, 3515, 510), (0.06, 500, 1500), (0.01, 1700, 750), (0.057, 1680, 1100)):
        assert th.property_doubts(k=k, rho=rho, cp=cp) == [], (k, rho, cp, th.property_doubts(k=k, rho=rho, cp=cp))
    assert th.property_doubts(k=30, rho=2700, cp=9, t_c=-253) == []        # an aluminium alloy at 20 K


def test_radiation_hrad_is_small_dt_limit():
    # as ΔT→0 the net flux linearizes to h_rad·ΔT (the thermal_lumped screen form).
    r = th.radiation_exchange(100.5, 99.5, 0.9, 0.9)   # ΔT = 1 K
    assert abs(r["flux_w_m2"] - r["h_rad_w_m2k"] * 1.0) < 1e-3, r


def test_radiation_input_validation():
    for bad in (
        lambda: th.radiation_exchange(500, 100, 1.5, 0.8),     # emissivity > 1
        lambda: th.radiation_exchange(500, 100, 0.0, 0.8),     # emissivity 0
        lambda: th.radiation_exchange(500, 100, 0.8, 0.8, view_factor=1.5),
        lambda: th.radiation_exchange(500, 100, 0.8, 0.8, area_1_m2=0),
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
