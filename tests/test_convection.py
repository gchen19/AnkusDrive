"""Convection-coefficient screening toys — two-sided oracles for
ankusdrive.analysis.convection.

Pure-Python, no FreeCAD. Pins the Churchill–Chu / flat-plate / Hilpert
correlations against independent handbook anchors and exact scaling
identities, plus the SIMULATION_NEXT.md fidelity contract
(fidelity='correlation', band_pct, escalate_to).

Run:  python3 tests/test_convection.py
"""
import importlib.util
import math
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import convection as cv  # noqa: E402


def test_air_film_properties_match_table_air():
    # table air at 300 K: k=0.0263 W/m·K, nu=1.589e-5 m^2/s, Pr=0.707 — the
    # Sutherland fits must land within ~2% (far inside every correlation band)
    p = cv._air_film_properties(300.0)
    assert abs(p["k_w_mk"] / 0.0263 - 1) < 0.02, p["k_w_mk"]
    assert abs(p["nu_m2_s"] / 1.589e-5 - 1) < 0.02, p["nu_m2_s"]
    assert abs(p["pr"] / 0.707 - 1) < 0.02, p["pr"]
    assert abs(p["beta_per_k"] - 1 / 300.0) < 1e-12, p["beta_per_k"]


def test_natural_vertical_plate_handbook_band():
    # independent anchor: the engineering simplified law for laminar air on a
    # vertical plate, h ~= 1.42*(dT/L)^(1/4) -> 6.35 W/m^2K at dT=40 K, L=0.1 m.
    # Churchill-Chu must agree within its own +-20% band.
    r = cv.h_estimate("vertical_plate", 100, t_surface_c=65, t_ambient_c=25)
    simplified = 1.42 * (40 / 0.1) ** 0.25
    assert abs(r["h_conv_w_m2k"] / simplified - 1) < 0.20, (r["h_conv_w_m2k"], simplified)
    assert r["mode"] == "natural" and r["correlation"] == "churchill_chu_vertical_plate"
    assert r["valid_range_ok"] is True, r["warnings"]


def test_natural_cylinder_handbook_band():
    # same independent cross-check for a horizontal cylinder: h ~= 1.32*(dT/D)^(1/4)
    # (simplified laminar air law) at dT=50 K, D=25 mm -> 8.83 W/m^2K.
    r = cv.h_estimate("horizontal_cylinder", 25, t_surface_c=75, t_ambient_c=25)
    simplified = 1.32 * (50 / 0.025) ** 0.25
    assert abs(r["h_conv_w_m2k"] / simplified - 1) < 0.20, (r["h_conv_w_m2k"], simplified)
    assert r["correlation"] == "churchill_chu_horizontal_cylinder"


def test_natural_zero_dt_is_conduction_limit():
    # dT=0 -> Ra=0 -> Churchill-Chu collapses to its exact conduction-limit
    # constant: Nu = 0.825^2 (plate) / 0.60^2 (cylinder); flagged, not silent
    p = cv.h_estimate("vertical_plate", 100, t_surface_c=25, t_ambient_c=25)
    assert abs(p["nusselt"] - 0.825 ** 2) < 1e-4, p["nusselt"]  # 4-decimal rounding
    assert p["valid_range_ok"] is False and p["warnings"], p
    c = cv.h_estimate("horizontal_cylinder", 25, t_surface_c=25, t_ambient_c=25)
    assert abs(c["nusselt"] - 0.60 ** 2) < 1e-4, c["nusselt"]


def test_forced_plate_sqrt_velocity_identity():
    # exact identity: laminar flat-plate Nu = 0.664*Re^(1/2)*Pr^(1/3), so at a
    # fixed film temperature h(2V)/h(V) == sqrt(2) exactly
    lo = cv.h_estimate("flat_plate", 100, 60, 20, velocity_m_s=2.0)
    hi = cv.h_estimate("flat_plate", 100, 60, 20, velocity_m_s=4.0)
    assert lo["correlation"] == hi["correlation"] == "flat_plate_laminar"
    ratio = hi["h_conv_w_m2k"] / lo["h_conv_w_m2k"]
    assert abs(ratio - math.sqrt(2)) < 1e-3, ratio


def test_forced_plate_magnitude_and_transition():
    # air at 5 m/s over a 100 mm plate: forced h must land in the handbook
    # 20-60 W/m^2K window and far exceed the natural-convection value
    f = cv.h_estimate("flat_plate", 100, 60, 20, velocity_m_s=5.0)
    assert 20 < f["h_conv_w_m2k"] < 60, f["h_conv_w_m2k"]
    n = cv.h_estimate("vertical_plate", 100, 60, 20)
    assert f["h_conv_w_m2k"] > 3 * n["h_conv_w_m2k"], (f["h_conv_w_m2k"], n["h_conv_w_m2k"])
    # past Re_c = 5e5 the mixed correlation takes over and h jumps above the
    # laminar extrapolation (turbulence enhances transport)
    m = cv.h_estimate("flat_plate", 1000, 60, 20, velocity_m_s=15.0)
    assert m["correlation"] == "flat_plate_mixed", m
    laminar_extrap = 0.664 * math.sqrt(m["reynolds"]) * m["prandtl"] ** (1 / 3)
    assert m["nusselt"] > laminar_extrap, (m["nusselt"], laminar_extrap)


def test_hilpert_crossflow_band_and_row_identity():
    # air at 5 m/s across a 25 mm cylinder (Re ~ 7e3): handbook h ~ 40-50 W/m^2K
    r = cv.h_estimate("cylinder_crossflow", 25, 75, 25, velocity_m_s=5.0)
    assert r["correlation"] == "hilpert_crossflow", r
    assert 30 < r["h_conv_w_m2k"] < 60, r["h_conv_w_m2k"]
    # exact identity within one Hilpert row (4e3-4e4: m=0.618): h(2V)/h(V) = 2^m
    hi = cv.h_estimate("cylinder_crossflow", 25, 75, 25, velocity_m_s=10.0)
    assert 4000 < r["reynolds"] and hi["reynolds"] < 40000, (r["reynolds"], hi["reynolds"])
    ratio = hi["h_conv_w_m2k"] / r["h_conv_w_m2k"]
    assert abs(ratio - 2 ** 0.618) < 1e-3, ratio


def test_hilpert_out_of_range_is_flagged_not_silent():
    # Re below the 0.4 table floor: still answers (nearest row) but flags it
    r = cv.h_estimate("cylinder_crossflow", 1, 75, 25, velocity_m_s=1e-6)
    assert r["reynolds"] < 0.4, r["reynolds"]
    assert r["valid_range_ok"] is False and r["warnings"], r


def test_radiation_combination_mirrors_lumped_screen():
    # emissivity=0 -> pure convection; emissivity>0 adds the linearized screen
    # h_rad ~= 4*eps*sigma*T^3 (= 5.51 W/m^2K for eps=0.9 near 300 K)
    base = cv.h_estimate("vertical_plate", 100, 30, 25)
    assert base["h_rad_w_m2k"] == 0.0, base
    assert base["h_total_w_m2k"] == base["h_conv_w_m2k"], base
    r = cv.h_estimate("vertical_plate", 100, 30, 25, emissivity=0.9)
    assert abs(r["h_rad_w_m2k"] - 5.51) < 0.15, r["h_rad_w_m2k"]
    assert abs(r["h_total_w_m2k"] - (r["h_conv_w_m2k"] + r["h_rad_w_m2k"])) < 1e-6, r
    assert r["h_conv_w_m2k"] == base["h_conv_w_m2k"], (r, base)


def test_fidelity_contract_fields():
    # every return carries the SIMULATION_NEXT.md screening contract
    for r in (
        cv.h_estimate("vertical_plate", 100, 65, 25),
        cv.h_estimate("flat_plate", 100, 65, 25, velocity_m_s=3.0),
        cv.h_estimate("cylinder_crossflow", 25, 65, 25, velocity_m_s=5.0),
    ):
        assert r["fidelity"] == "correlation", r
        assert 0 < r["band_pct"] <= 20, r["band_pct"]
        assert r["escalate_to"] == "cht_channel_submit", r


def test_outside_the_data_is_disowned():
    plate = dict(geometry="flat_plate", characteristic_mm=100, t_surface_c=60, t_ambient_c=20)
    water = dict(fluid="water", k_w_mk=0.6, pr=7.0, velocity_m_s=1)
    for ok in ({**plate, "velocity_m_s": 100}, {**plate, **water, "nu_m2_s": 1e-6},
               dict(geometry="horizontal_cylinder", characteristic_mm=0.1, t_surface_c=65),
               dict(geometry="vertical_plate", characteristic_mm=3, t_surface_c=65),
               dict(geometry="vertical_plate", characteristic_mm=100, t_surface_c=-150, t_ambient_c=-160),
               {**plate, "velocity_m_s": 0.7}, {**plate, "velocity_m_s": 5, "k_w_mk": 0.026, "nu_m2_s": 1.6e-3, "pr": 0.71},      # air at 10 mbar
               dict(geometry="vertical_plate", characteristic_mm=100, t_surface_c=40, **{**water, "velocity_m_s": 0}, nu_m2_s=1e-6, beta_per_k=2.1e-4),
               dict(geometry="fin_channel", characteristic_mm=2, length_mm=100, t_surface_c=65),
               dict(geometry="duct", characteristic_mm=0.1, length_mm=20, t_surface_c=60, **water, nu_m2_s=1e-6)):
        r = cv.h_estimate(**ok)
        assert r["valid_range_ok"] is True, (ok, r["warnings"])
    mixed = cv.h_estimate(**plate, velocity_m_s=0.4)                # buoyancy is worth 21 % of h there
    assert mixed["valid_range_ok"] is None and "Gr / Re^2 = 0.78" in mixed["warnings"][-1], mixed
    # a turbulent 10 m wall at the same ratio: 4 %; and air given by its numbers buoys as air by name
    assert cv.h_estimate("flat_plate", 10000, 60, 20, velocity_m_s=4.0)["valid_range_ok"] is True
    typed = cv.h_estimate("flat_plate", 300, 60, 20, velocity_m_s=0.4, k_w_mk=0.027, nu_m2_s=1.7e-5, pr=0.71)
    assert typed["valid_range_ok"] is False and "Gr / Re^2" in typed["warnings"][-1], typed
    # a liquid by its numbers, with nothing said about how it expands
    liquid = dict(k_w_mk=0.63, nu_m2_s=6.6e-7, pr=4.3)
    slow = cv.h_estimate("flat_plate", 300, 60, 20, velocity_m_s=0.02, **liquid)
    assert slow["valid_range_ok"] is None and "beta_per_k" in slow["warnings"][-1], slow
    assert cv.h_estimate("flat_plate", 300, 60, 20, velocity_m_s=1.0, **liquid)["valid_range_ok"] is True
    assert cv.h_estimate("flat_plate", 300, 60, 20, velocity_m_s=0.02, beta_per_k=0.0, **liquid)["valid_range_ok"] is True
    acetone = cv.h_estimate("flat_plate", 300, 40, 20, velocity_m_s=0.4, fluid="acetone", k_w_mk=0.16, nu_m2_s=4e-7, pr=4.3)
    assert acetone["valid_range_ok"] is None, acetone
    small = cv.h_estimate("flat_plate", 300, 80, 20, velocity_m_s=0.05, beta_per_k=3e-6)
    assert small["valid_range_ok"] is False and "beta_per_k" in " ".join(small["warnings"]), small
    for words, bad in (("nu_m2_s", {**plate, **water, "nu_m2_s": 1.0}), ("k_w_mk", {**plate, **water, "nu_m2_s": 1e-6, "k_w_mk": 6e3}),
                       ("Mach 0.7", {**plate, "velocity_m_s": 250}), ("Re = ", {**plate, "characteristic_mm": 0.1, "velocity_m_s": 1}),
                       ("Ra = ", dict(geometry="vertical_plate", characteristic_mm=0.1, t_surface_c=65)),
                       ("Mach 0.7", {**plate, "velocity_m_s": 250, "k_w_mk": 0.026, "nu_m2_s": 1.6e-5, "pr": 0.71}),
                       ("Gr / Re^2", {**plate, "velocity_m_s": 0.05}), ("k_w_mk x pr", {**plate, **water, "nu_m2_s": 1e-6, "k_w_mk": 600}),
                       ("k_w_mk x pr", {**plate, **water, "nu_m2_s": 1e-3}),
                       ("beta_per_k", dict(geometry="vertical_plate", characteristic_mm=100, t_surface_c=40, **{**water, "velocity_m_s": 0},
                                           nu_m2_s=1e-6, beta_per_k=0.21)),
                       ("so narrow a gap", dict(geometry="fin_channel", characteristic_mm=0.008, length_mm=100, t_surface_c=65)),
                       ("J/kg", dict(geometry="duct", characteristic_mm=0.01, length_mm=1000, t_surface_c=60, **water, nu_m2_s=1e-6)),
                       ("less than the bore", dict(geometry="duct", characteristic_mm=100, length_mm=10, t_surface_c=60, velocity_m_s=1)),
                       ("liquid", dict(geometry="vertical_plate", characteristic_mm=100, t_surface_c=-220, t_ambient_c=-200))):
        r = cv.h_estimate(**bad)
        assert r["valid_range_ok"] is False and any(words in w for w in r["warnings"]), (words, r["warnings"])


def test_the_prandtl_number_of_another_fluid():
    def duct(**a):
        return cv.h_estimate("duct", 20, 60, 40, velocity_m_s=2, length_mm=2000, **{"fluid": "water", "k_w_mk": 0.63, "nu_m2_s": 0.66e-6, "pr": 4.3, **a})
    assert duct()["valid_range_ok"] is True and duct(pr=7.0)["valid_range_ok"] is True      # 20 C's, for 40
    air = duct(pr=0.71)
    assert air["valid_range_ok"] is False and "a gas has" in air["warnings"][0], air
    assert duct(pr=0.71, fluid="my refrigerant")["valid_range_ok"] is True                  # some have 1, and nobody knows this one


def test_an_untouched_default_is_no_name():
    def h(ok, words="", **a):
        r = cv.h_estimate(**a)
        assert r["valid_range_ok"] is ok and re.search(words, " ".join(r["warnings"])), (a, r["warnings"])
    duct = dict(geometry="duct", characteristic_mm=20, t_surface_c=210, t_ambient_c=200, velocity_m_s=2, length_mm=2000)
    # pressurised water from 145 to 320 C has a gas's Prandtl number; air's own properties in other units stay air's
    for k, nu, pr in ((0.684, 1.99e-7, 1.15), (0.665, 1.56e-7, 0.91), (0.54, 1.2e-7, 0.92)):
        h(True, k_w_mk=k, nu_m2_s=nu, pr=pr, **duct)
    for k, nu in ((25.7, 1.5e-5), (0.0257, 1.5e-11), (0.0257, 1.4e-8), (665, 1.56e-7)):
        h(False, "k_w_mk|nu_m2_s", k_w_mk=k, nu_m2_s=nu, pr=0.7, **duct)
    # hydrogen at 180 m/s is at Mach 0.13, helium at 150 at 0.15: the properties say they are light, the caller did not
    plate = dict(geometry="flat_plate", characteristic_mm=500, t_surface_c=90, t_ambient_c=45, pr=0.7)
    h(True, k_w_mk=0.19, nu_m2_s=2.9e-5, velocity_m_s=180, **plate)
    h(True, k_w_mk=0.155, nu_m2_s=1.22e-4, velocity_m_s=250, **plate)
    h(False, "Mach.*helium", k_w_mk=0.155, nu_m2_s=1.22e-4, velocity_m_s=400, **plate)
    h(False, "Mach.*name the gas.*air", k_w_mk=0.028, nu_m2_s=1.7e-5, velocity_m_s=180, **plate)
    # near its critical point a liquid expands as a gas does; water's 2.1e-4 slipped by 1000 is nobody's
    still = dict(geometry="vertical_plate", characteristic_mm=50)
    h(True, t_surface_c=-268.9, t_ambient_c=-268.95, beta_per_k=0.1, fluid="helium-liquid", k_w_mk=0.0187, nu_m2_s=2.6e-8, pr=0.85, **still)
    h(True, t_surface_c=40, t_ambient_c=32, beta_per_k=0.08, fluid="scCO2", k_w_mk=0.06, nu_m2_s=6.5e-8, pr=5, **still)
    for fluid in ("air", "water", "sea water", "ethanol"):
        h(False, "beta_per_k.*critical", t_surface_c=40, t_ambient_c=20, beta_per_k=0.21, fluid=fluid, k_w_mk=0.6, nu_m2_s=1e-6, pr=7, **still)


def test_not_a_number_is_refused():
    for bad in ({"characteristic_mm": math.nan}, {"t_surface_c": math.nan}, {"velocity_m_s": math.inf}, {"nu_m2_s": math.nan}):
        try:
            cv.h_estimate(**{**dict(geometry="flat_plate", characteristic_mm=100, t_surface_c=60, velocity_m_s=5), **bad})
        except ValueError:
            continue
        raise AssertionError(bad)


def test_the_wall_has_its_own_phase():
    if importlib.util.find_spec("CoolProp") is None:
        print("    SKIP: no CoolProp")
        return
    duct = dict(geometry="duct", characteristic_mm=10, length_mm=500, t_ambient_c=20, velocity_m_s=1, fluid="water")
    assert all(cv.h_estimate(t_surface_c=t, **duct)["valid_range_ok"] is True for t in (80, 103))
    for t, words in ((170, "boils"), (-15, "solid")):
        r = cv.h_estimate(t_surface_c=t, **duct)
        assert r["valid_range_ok"] is False and any(words in w for w in r["warnings"]), (t, r["warnings"])


def test_non_air_fluid_never_gets_air_properties():
    # an unknown fluid needs its properties given...
    try:
        cv.h_estimate("flat_plate", 100, 60, 20, velocity_m_s=1.0, fluid="unobtainium")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for fluid without properties")
    # ...and with explicit film properties (water ~40C: k=0.631, nu=6.58e-7,
    # Pr=4.34) the laminar plate h lands in the handbook hundreds-of-W/m^2K range
    r = cv.h_estimate("flat_plate", 100, 60, 20, velocity_m_s=0.5, fluid="water",
                      k_w_mk=0.631, nu_m2_s=6.58e-7, pr=4.34)
    assert 500 < r["h_conv_w_m2k"] < 3000, r["h_conv_w_m2k"]
    # water by name: those same steam-table properties, or a refusal without CoolProp
    from ankusdrive.analysis import fluids
    if fluids.available():
        named = cv.h_estimate("flat_plate", 100, 60, 20, velocity_m_s=0.5, fluid="water")
        assert abs(named["h_conv_w_m2k"] / r["h_conv_w_m2k"] - 1) < 0.02, (named, r)


def test_duct_horizontal_plate_and_fin_channel():
    """Three more everyday geometries, each against a published worked value."""
    # water, Re = 1e5, Pr = 5, by hand from Petukhov's equation (Incropera Eq. 8.61):
    # (f/8 Re Pr) / (1.07 + 12.7 (f/8)^0.5 (Pr^2/3 - 1)) = 505
    r = cv.h_estimate("duct", 20, 60, 40, velocity_m_s=1.0, fluid="x",
                      k_w_mk=0.6, nu_m2_s=2e-7, pr=5.0)
    assert r["correlation"] == "duct_gnielinski" and abs(r["nusselt"] / 505.0 - 1) < 0.05, r
    # developed laminar flow at constant wall temperature: Nu = 3.66 whatever the Re
    slow = cv.h_estimate("duct", 10, 60, 40, velocity_m_s=0.001, fluid="x", length_mm=1e6,
                         k_w_mk=0.6, nu_m2_s=6e-7, pr=4.0)
    assert abs(slow["nusselt"] - 3.66) < 0.01 and slow["valid_range_ok"], slow
    # hot side up sheds heat better than hot side down (0.54 Ra^(1/4) against 0.52 Ra^(1/5)), and a
    # cold plate facing down is the mirror image of a hot one facing up
    up = cv.h_estimate("horizontal_plate_up", 50, 60, 20)
    down = cv.h_estimate("horizontal_plate_down", 50, 60, 20)
    assert abs(up["nusselt"] / down["nusselt"] / (0.54 / 0.52 * up["rayleigh"] ** 0.05) - 1) < 1e-3, (up, down)
    cold = cv.h_estimate("horizontal_plate_down", 50, 20, 60)
    assert abs(cold["nusselt"] - up["nusselt"]) < 1e-9, (cold, up)
    # a wide gap is two isolated plates, a narrow one is choked: Nu -> Ra S/L / 24
    wide = cv.h_estimate("fin_channel", 60, 60, 20, length_mm=100)
    alone = cv.h_estimate("vertical_plate", 100, 60, 20)
    assert abs(wide["h_conv_w_m2k"] / alone["h_conv_w_m2k"] - 1) < 0.15, (wide, alone)
    tight = cv.h_estimate("fin_channel", 1.5, 60, 20, length_mm=100)
    assert abs(tight["nusselt"] / (tight["rayleigh"] * 1.5 / 100 / 24) - 1) < 0.01, tight


def test_water_near_freezing_steam_and_duct_entry():
    # below 4 C water contracts on heating: warm water sinks, so "up" and "down" swap, and
    # Ra must stay positive (a negative one raised a complex-number error, or gave h = 0)
    kw = dict(fluid="x", k_w_mk=0.56, nu_m2_s=1.7e-6, pr=12.6)
    for g in ("vertical_plate", "horizontal_cylinder"):
        cold = cv.h_estimate(g, 100, 3, 1, beta_per_k=-4e-5, **kw)
        warm = cv.h_estimate(g, 100, 3, 1, beta_per_k=4e-5, **kw)
        assert cold["h_conv_w_m2k"] == warm["h_conv_w_m2k"] > 0, (cold, warm)
        assert warm["valid_range_ok"] and not cold["valid_range_ok"], cold
    assert (cv.h_estimate("horizontal_plate_up", 100, 3, 1, beta_per_k=-4e-5, **kw)["nusselt"]
            == cv.h_estimate("horizontal_plate_down", 100, 3, 1, beta_per_k=4e-5, **kw)["nusselt"])
    from ankusdrive.analysis import fluids
    if fluids._HAVE_COOLPROP:                        # at 1 atm this film is steam, not water
        boil = cv.h_estimate("horizontal_cylinder", 20, 150, 90, fluid="water")
        assert not boil["valid_range_ok"] and "steam" in boil["warnings"][0], boil
    # turbulent entry length: 1 + (D/L)^(2/3) = 1.25 at L = 8 D
    duct = dict(velocity_m_s=1.0, fluid="x", k_w_mk=0.6, nu_m2_s=2e-7, pr=5.0)
    ratio = (cv.h_estimate("duct", 20, 60, 40, length_mm=160, **duct)["nusselt"]
             / cv.h_estimate("duct", 20, 60, 40, **duct)["nusselt"])
    assert abs(ratio - 1.25) < 1e-3, ratio


def test_geometry_velocity_mismatch_raises():
    for bad in (
        lambda: cv.h_estimate("vertical_plate", 100, 60, 20, velocity_m_s=2.0),
        lambda: cv.h_estimate("flat_plate", 100, 60, 20),          # forced, V=0
        lambda: cv.h_estimate("sphere", 100, 60, 20),              # unknown geometry
        lambda: cv.h_estimate("vertical_plate", 0, 60, 20),        # zero length
        lambda: cv.h_estimate("vertical_plate", 100, -300, 20),    # below absolute zero
        lambda: cv.h_estimate("vertical_plate", 100, 60, 20, emissivity=1.5),
        lambda: cv.h_estimate("vertical_plate", 100, 60, 20, length_mm=50),  # not used there
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


def test_each_correlation_ends_where_its_book_ends_it():
    # Cengel Example 7-1, hot oil along a 5 m plate at 2 m/s: Nu = 0.664 Re^0.5 Pr^(1/3) = 1913, h = 55.2
    oil = dict(geometry="flat_plate", characteristic_mm=5000, t_surface_c=20, t_ambient_c=60, velocity_m_s=2.0, fluid="engine oil",
               k_w_mk=0.1444, nu_m2_s=2.485e-4, pr=2962)
    r = cv.h_estimate(**oil)
    assert r["valid_range_ok"] is True and abs(r["h_conv_w_m2k"] / 55.2 - 1) < 0.005, r
    for more in (dict(nu_m2_s=1e-5), dict(pr=0.3)):                                   # a turbulent layer; a Pr below 0.6
        r = cv.h_estimate(**{**oil, **more})
        assert r["valid_range_ok"] is False and "Pr = " in " ".join(r["warnings"]), (more, r)
    # developed laminar flow at a constant wall temperature, Incropera eq. 8.55; its note does not take the answer away
    duct = cv.h_estimate("duct", 5, 60, 20, velocity_m_s=0.05, fluid="water", k_w_mk=0.63, nu_m2_s=6.6e-7, pr=4.3)
    assert duct["valid_range_ok"] is True and abs(duct["nusselt"] - 3.66) < 0.01 and "pass length_mm" in duct["warnings"][0], duct
    # the length it names is where Hausen's entry term adds the band; oil needs 90 m of its tube, and no one has that
    settled = float(re.search(r"past ([\d.e+]+) diameters", duct["warnings"][0])[1])
    assert abs(cv.h_estimate("duct", 5, 60, 20, velocity_m_s=0.05, fluid="water", k_w_mk=0.63, nu_m2_s=6.6e-7, pr=4.3,
                             length_mm=5 * settled)["nusselt"] / 3.66 - 1.20) < 0.005
    oil_tube = dict(geometry="duct", characteristic_mm=10, t_surface_c=20, t_ambient_c=60, velocity_m_s=1.0, fluid="engine oil", k_w_mk=0.14,
                    nu_m2_s=5e-5, pr=600)
    for more, ok in (({}, False), ({"length_mm": 1000}, True)):
        r = cv.h_estimate(**oil_tube, **more)
        assert r["valid_range_ok"] is ok and ("pass length_mm" in " ".join(r["warnings"])) is not ok, r
    slip = cv.h_estimate("duct", 0.005, 60, 20, velocity_m_s=0.05, fluid="water", k_w_mk=0.63, nu_m2_s=6.6e-7, pr=4.3)      # 5 mm in metres
    assert slip["valid_range_ok"] is False and "is in mm" in " ".join(slip["warnings"]), slip
    # both plate relations are for Pr from about 0.7 up
    for side in ("up", "down"):
        r = cv.h_estimate(f"horizontal_plate_{side}", 20, 60, 20, fluid="mercury", k_w_mk=8.5, nu_m2_s=1.1e-7, pr=0.025, beta_per_k=1.8e-4)
        assert r["valid_range_ok"] is False and "liquid metal" in " ".join(r["warnings"]), r
    # Incropera 7th ed., eq. 9.32: 0.52 Ra^(1/5) for 1e4 <= Ra <= 1e9
    for size, ok in ((25, True), (12, False), (600, True), (800, False)):
        r = cv.h_estimate("horizontal_plate_down", size, 65, 25)
        assert r["valid_range_ok"] is ok is (1e4 <= r["rayleigh"] <= 1e9), r
        assert abs(r["nusselt"] / (0.52 * r["rayleigh"] ** 0.2) - 1) < 1e-4, r


# --- runner -------------------------------------------------------------------

def test_fast_air_and_a_viscosity_not_the_fluids():
    def h(v, **a):
        return cv.h_estimate("flat_plate", 300, 80, 20, velocity_m_s=v, **a)
    assert h(100)["valid_range_ok"] is True
    fast = h(250)
    assert fast["valid_range_ok"] is False and "compressible" in fast["warnings"][0], fast
    # a liquid's numbers beside the default fluid name are no Mach number
    assert not any("Mach" in w for w in h(120, k_w_mk=0.6, nu_m2_s=1e-6, pr=7.0)["warnings"])
    duct = dict(geometry="duct", characteristic_mm=10, t_surface_c=30, t_ambient_c=20, velocity_m_s=1.0, length_mm=1000,
                fluid="water", k_w_mk=0.6, pr=7.0)
    assert cv.h_estimate(**duct, nu_m2_s=1e-6)["valid_range_ok"] is True
    slip = cv.h_estimate(**duct, nu_m2_s=1.0)
    assert slip["valid_range_ok"] is False and "nu_m2_s" in " ".join(slip["warnings"]), slip
    for more, word in ((dict(k_w_mk=600.0), "k_w_mk"), (dict(pr=0.007), "pr ="), (dict(length_mm=1.0), "less than the bore"),
                       (dict(characteristic_mm=1e-4, length_mm=100.0), "characteristic_mm")):
        r = cv.h_estimate(**{**duct, "nu_m2_s": 1e-6, **more})
        assert r["valid_range_ok"] is False and word in " ".join(r["warnings"]), (more, r["warnings"])
    plate = dict(geometry="vertical_plate", characteristic_mm=300, t_surface_c=80, k_w_mk=0.027, nu_m2_s=1.7e-5, pr=0.71, beta_per_k=3e-3)
    assert cv.h_estimate(**plate)["valid_range_ok"] and cv.h_estimate(**{**plate, "nu_m2_s": 1.7e-6})["valid_range_ok"]   # and at 10 bar
    for more, word in ((dict(k_w_mk=27.0), "k_w_mk"), (dict(nu_m2_s=17.0), "nu_m2_s"), (dict(beta_per_k=5.0), "beta_per_k")):
        r = cv.h_estimate(**{**plate, **more})
        assert r["valid_range_ok"] is False and word in " ".join(r["warnings"]), (more, r["warnings"])
    for name in ("characteristic_mm", "t_surface_c", "t_ambient_c", "velocity_m_s", "length_mm", "k_w_mk", "nu_m2_s", "pr"):
        for bad in (float("nan"), float("inf"), -300.0):
            try:
                cv.h_estimate(**{**duct, "nu_m2_s": 1e-6, name: bad})
            except ValueError as e:
                assert name in str(e), (name, bad, e)
            else:
                raise AssertionError((name, bad))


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
