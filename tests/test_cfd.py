"""Internal-flow toys — exact oracles for ankusdrive.analysis.cfd.

Pure-Python, no FreeCAD, no CFD solver. The straight circular pipe is the kickoff's
unambiguous CFD gate: laminar flow obeys Hagen–Poiseuille Δp = 128·μ·L·Q/(π·D⁴)
exactly, with a sharp D⁴ scaling (halve the bore → 16× Δp) that catches a mis-scaled
solver. Also pins the Reynolds-number regime classification.

Run:  python3 tests/test_cfd.py
"""
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import cfd  # noqa: E402


def test_laminar_matches_hagen_poiseuille():
    r = cfd.pipe_pressure_drop(diameter_mm=10, length_mm=1000, flow_rate_lpm=0.5,
                               fluid="water-20c")
    assert r["regime"] == "laminar" and r["reynolds"] < 2300, r
    # f = 64/Re makes the Darcy drop identical to Hagen–Poiseuille
    assert abs(r["pressure_drop_pa"] - r["hagen_poiseuille_pa"]) < 1e-6, r
    assert r["laminar"] is True


def test_d4_scaling_law():
    # halving the diameter at fixed flow rate -> ~16x pressure drop (laminar)
    a = cfd.pipe_pressure_drop(diameter_mm=10, length_mm=1000, flow_rate_lpm=0.3)
    b = cfd.pipe_pressure_drop(diameter_mm=5, length_mm=1000, flow_rate_lpm=0.3)
    assert a["regime"] == "laminar" and b["regime"] == "laminar", (a["regime"], b["regime"])
    assert abs(b["pressure_drop_pa"] / a["pressure_drop_pa"] - 16.0) < 0.05, \
        (a["pressure_drop_pa"], b["pressure_drop_pa"])


def test_reynolds_regime_classification():
    lam = cfd.pipe_pressure_drop(diameter_mm=10, length_mm=500, flow_rate_lpm=0.2)
    turb = cfd.pipe_pressure_drop(diameter_mm=50, length_mm=1000, velocity_m_s=2.0)
    assert lam["regime"] == "laminar", lam["reynolds"]
    assert turb["regime"] == "turbulent" and turb["reynolds"] > 4000, turb["reynolds"]
    # Blasius turbulent friction factor is in a sane range
    assert 0.01 < turb["friction_factor"] < 0.05, turb["friction_factor"]


def test_explicit_fluid_and_errors():
    # explicit mu/rho overrides the table
    r = cfd.pipe_pressure_drop(diameter_mm=20, length_mm=1000, velocity_m_s=0.1,
                               mu_pa_s=1.0e-3, rho_kg_m3=1000.0)
    assert r["pressure_drop_pa"] > 0 and r["wall_shear_pa"] > 0, r
    for bad in (
        lambda: cfd.pipe_pressure_drop(diameter_mm=10, length_mm=1000),          # no flow
        lambda: cfd.pipe_pressure_drop(diameter_mm=0, length_mm=1000, velocity_m_s=1),
        lambda: cfd.pipe_pressure_drop(diameter_mm=10, length_mm=1000, velocity_m_s=1,
                                       fluid="unobtainium"),                      # unknown fluid
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- external-flow oracles (P3 M3): Stokes sphere + Blasius flat plate ---------

def test_stokes_sphere_cd_is_24_over_re():
    # creeping flow: a 2 mm sphere in glycerin at 1 mm/s -> Re << 1, Cd = 24/Re,
    # F = 6 pi mu U R exactly.
    r = cfd.stokes_sphere_drag(diameter_mm=2.0, velocity_m_s=0.001, fluid="glycerin-20c")
    assert r["reynolds"] < 1.0 and r["stokes_valid"] is True, r
    assert abs(r["cd"] * r["reynolds"] - 24.0) < 0.05, r       # Cd·Re ≡ 24 (Stokes)
    assert abs(r["cd"] - r["cd_stokes"]) < 1e-9, r
    # F = 6 pi mu U R (mu_glycerin = 1.41, R = 1e-3, U = 1e-3)
    import math
    assert abs(r["drag_force_n"] - 6 * math.pi * 1.41 * 0.001 * 0.001) < 1e-12, r


def test_stokes_high_re_flags_invalid():
    # a fast sphere in water is far past creeping flow: stokes_valid is False
    r = cfd.stokes_sphere_drag(diameter_mm=20.0, velocity_m_s=1.0, fluid="water-20c")
    assert r["reynolds"] > 1.0 and r["stokes_valid"] is False, r["reynolds"]


def test_blasius_flat_plate_cf():
    # air over a 0.1 m plate at 5 m/s -> Re_L ~ 3.3e4 (laminar), Cf = 1.328/sqrt(Re_L)
    import math
    r = cfd.flat_plate_drag(length_mm=100, velocity_m_s=5.0, fluid="air-20c")
    assert r["laminar"] is True, r["reynolds_l"]
    assert abs(r["cf_avg"] - 1.328 / math.sqrt(r["reynolds_l"])) < 1e-6, r
    # drag per unit width = Cf * 0.5 rho U^2 * L (returned values are display-rounded,
    # so compare with a relative tolerance)
    recomputed = r["cf_avg"] * r["dynamic_pressure_pa"] * 0.1
    assert abs(r["drag_per_width_n_m"] - recomputed) < 1e-4 * r["drag_per_width_n_m"], r


def test_blasius_u_to_the_1p5_scaling():
    # Blasius friction drag ∝ U^1.5 (F = 1.328/sqrt(Re_L) * 0.5 rho U^2 L ∝ U^1.5)
    a = cfd.flat_plate_drag(length_mm=100, velocity_m_s=1.0, fluid="air-20c")
    b = cfd.flat_plate_drag(length_mm=100, velocity_m_s=4.0, fluid="air-20c")
    assert abs(b["drag_force_n"] / a["drag_force_n"] - 4.0 ** 1.5) < 1e-6, (a, b)


def test_external_input_validation():
    for bad in (
        lambda: cfd.stokes_sphere_drag(diameter_mm=0, velocity_m_s=1),
        lambda: cfd.stokes_sphere_drag(diameter_mm=1, velocity_m_s=0),
        lambda: cfd.flat_plate_drag(length_mm=0, velocity_m_s=1),
        lambda: cfd.flat_plate_drag(length_mm=10, velocity_m_s=1, fluid="unobtainium"),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")



# --- B3 turbulent oracles (Colebrook + 1/7-power plate) -------------------------

def test_colebrook_tracks_blasius_when_smooth():
    # smooth pipe: Colebrook and Blasius agree within ~2 % below Re ~ 1e5
    import math
    for re_d in (5e3, 2e4, 1e5):
        cole = cfd.colebrook_friction_factor(re_d)
        blas = 0.316 * re_d ** -0.25
        assert abs(cole / blas - 1) < 0.03, (re_d, cole, blas)
    # fully-rough limit: f -> von Karman (2*log10(3.7/(eps/D)))^-2, Re-independent
    vk = (2 * math.log10(3.7 / 0.002)) ** -2
    assert abs(cfd.colebrook_friction_factor(1e9, 0.002) / vk - 1) < 1e-3
    hi = cfd.colebrook_friction_factor(1e8, 0.002)
    lo = cfd.colebrook_friction_factor(1e9, 0.002)
    assert abs(hi / lo - 1) < 0.01      # Re no longer matters when fully rough
    # laminar Re refused (it is a turbulent correlation)
    try:
        cfd.colebrook_friction_factor(1000)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError below Re=4000")


def test_roughness_raises_pressure_drop_monotonically():
    smooth = cfd.pipe_pressure_drop(50, 1000, velocity_m_s=2.0)
    rough = cfd.pipe_pressure_drop(50, 1000, velocity_m_s=2.0, roughness_mm=0.1)
    rougher = cfd.pipe_pressure_drop(50, 1000, velocity_m_s=2.0, roughness_mm=0.5)
    assert smooth["friction_factor"] < rough["friction_factor"] < rougher["friction_factor"]
    # smooth default keeps the historical Blasius factor; Colebrook rides along
    assert abs(smooth["friction_factor"] - 0.316 * smooth["reynolds"] ** -0.25) < 1e-5
    assert smooth["colebrook_friction_factor"] is not None
    # fidelity contract: laminar exact, turbulent banded correlation
    lam = cfd.pipe_pressure_drop(50, 1000, velocity_m_s=0.01)
    assert lam["fidelity"] == "exact" and lam["band_pct"] is None, lam
    assert smooth["fidelity"] == "correlation" and smooth["band_pct"] == 10.0
    assert smooth["escalate_to"] == "cfd_internal_flow_submit"


def test_turbulent_plate_correlations():
    import math
    # air, 30 m/s over 1 m: Re_L = 2e6 — turbulent regime
    t = cfd.flat_plate_drag_turbulent(1000, 30, fluid="air-20c")
    assert t["valid_range_ok"] is True, t["warnings"]
    # exact identity of the form: cf_turbulent * Re^(1/5) == 0.074
    assert abs(t["cf_turbulent"] * t["reynolds_l"] ** 0.2 - 0.074) < 1e-6
    # the mixed (laminar leading-run) form is below fully-turbulent, above laminar
    assert t["cf_laminar_blasius"] < t["cf_mixed"] < t["cf_turbulent"], t
    # mixed -> fully-turbulent as Re grows (the laminar run stops mattering)
    big = cfd.flat_plate_drag_turbulent(10000, 150, fluid="air-20c")  # Re = 1e8
    assert big["cf_mixed"] / big["cf_turbulent"] > 0.97
    assert big["valid_range_ok"] is False        # above the 1e7 envelope — flagged
    # below transition the tool says so rather than answering quietly
    lam = cfd.flat_plate_drag_turbulent(100, 1, fluid="air-20c")
    assert lam["valid_range_ok"] is False and lam["warnings"], lam
    assert t["fidelity"] == "correlation" and t["band_pct"] == 15.0
    assert t["escalate_to"] == "cfd_external_flow_submit"


# --- external-flow drag screens (issue #223's oracle tier) ---------------------

def _u_for_re(re, diameter_mm, fluid="air-20c"):
    """The velocity giving Reynolds number ``re`` on ``diameter_mm``."""
    mu, rho = cfd._fluid_props(fluid, None, None)
    return re * mu / (rho * diameter_mm / 1000.0)


def test_sphere_drag_collapses_to_stokes_at_low_re():
    # Clift-Gauvin must reduce to the EXACT 24/Re as inertia vanishes
    for re, tol in ((0.01, 0.01), (0.1, 0.04)):
        r = cfd.sphere_drag(50, _u_for_re(re, 50))
        assert abs(r["cd"] / r["cd_stokes"] - 1.0) < tol, (re, r["cd"], r["cd_stokes"])
    creep = cfd.sphere_drag(50, _u_for_re(0.01, 50))
    assert creep["regime"] == "stokes" and creep["fidelity"] == "exact"
    assert creep["band_pct"] is None, creep
    # and it must agree with the independent exact Stokes tool at the same state
    exact = cfd.stokes_sphere_drag(50, _u_for_re(0.01, 50), fluid="air-20c")
    assert abs(creep["cd_stokes"] - exact["cd"]) / exact["cd"] < 1e-6, (creep, exact)


def test_sphere_drag_tracks_the_published_curve():
    # standard drag-curve landmarks (Schlichting/Clift), 5 % of the published value
    for re, cd_published in ((1.0, 27.0), (100.0, 1.09), (1000.0, 0.47)):
        r = cfd.sphere_drag(50, _u_for_re(re, 50))
        assert abs(r["cd"] / cd_published - 1.0) < 0.05, (re, r["cd"], cd_published)
    # Cd falls monotonically with Re right through the Newton plateau
    cds = [cfd.sphere_drag(50, _u_for_re(re, 50))["cd"]
           for re in (1, 10, 100, 1000, 1e4)]
    assert all(a > b for a, b in zip(cds, cds[1:])), cds
    # drag itself still RISES with velocity even though Cd falls
    slow = cfd.sphere_drag(50, 1.0)
    fast = cfd.sphere_drag(50, 10.0)
    assert fast["drag_force_n"] > slow["drag_force_n"] * 50, (slow, fast)


def test_sphere_drag_flags_the_drag_crisis_and_bad_input():
    ok = cfd.sphere_drag(50, _u_for_re(1e4, 50))
    assert ok["valid_range_ok"] is True and ok["band_pct"] == 10.0
    crisis = cfd.sphere_drag(50, _u_for_re(1e6, 50))
    assert crisis["valid_range_ok"] is False and crisis["warnings"], crisis
    assert "drag crisis" in crisis["warnings"][0]
    for bad in ((0, 10), (50, 0), (-1, 10)):
        try:
            cfd.sphere_drag(*bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"sphere_drag{bad} should have raised")


def test_cylinder_crossflow_tracks_the_published_curve():
    for re, cd_published in ((1.0, 10.0), (100.0, 1.45), (1e5, 1.2)):
        r = cfd.cylinder_crossflow_drag(50, _u_for_re(re, 50), length_mm=5000)
        assert abs(r["cd"] / cd_published - 1.0) < 0.05, (re, r["cd"], cd_published)
    # a cylinder is bluffer than a sphere at the same Re, all the way down
    for re in (1.0, 100.0, 1e4):
        u = _u_for_re(re, 50)
        assert (cfd.cylinder_crossflow_drag(50, u, length_mm=5000)["cd"]
                > cfd.sphere_drag(50, u)["cd"] * 0.3), re
    # short cylinders get the end-relief warning rather than a silent answer
    short = cfd.cylinder_crossflow_drag(50, 10, length_mm=100)
    assert short["valid_range_ok"] is False and any(
        "end relief" in w for w in short["warnings"]), short
    assert cfd.cylinder_crossflow_drag(50, 10, length_mm=5000)["valid_range_ok"] is True
    assert cfd.cylinder_crossflow_drag(50, 10)["band_pct"] == 15.0


def test_bluff_body_table_orders_and_overrides():
    tbl = cfd.bluff_body_drag("list")["shapes"]
    assert tbl["streamlined_body"] < tbl["car_modern"] < tbl["cube_face_on"], tbl
    # same frontal area, same speed: the bluff shape must drag far more
    area, u = 10000.0, 30.0
    bluff = cfd.bluff_body_drag("cube_face_on", area, u)
    slick = cfd.bluff_body_drag("streamlined_body", area, u)
    assert bluff["drag_force_n"] / slick["drag_force_n"] > 20, (bluff, slick)
    assert bluff["cd_source"] == "table" and bluff["band_pct"] == 20.0
    # F = Cd*q*A (q is reported rounded, hence the 1e-6 N slack)
    assert abs(bluff["drag_force_n"]
               - bluff["cd"] * bluff["dynamic_pressure_pa"] * area / 1e6) < 1e-6
    over = cfd.bluff_body_drag("whatever", area, u, cd=0.9)
    assert over["cd"] == 0.9 and over["cd_source"] == "override"
    for bad in (lambda: cfd.bluff_body_drag("no_such_shape", area, u),
                lambda: cfd.bluff_body_drag("cube_face_on"),
                lambda: cfd.bluff_body_drag("cube_face_on", 0, u),
                lambda: cfd.bluff_body_drag("cube_face_on", area, u, cd=-1)):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("bluff_body_drag should have raised")


def test_screens_refuse_or_flag_what_they_cannot_answer():
    # a smooth D1000 main at Re = 1e7: Colebrook by hand 0.00811; Blasius reads 0.0056
    f = 0.01
    for _ in range(50):
        f = (-2.0 * math.log10(2.51 / (9.96e6 * math.sqrt(f)))) ** -2
    main = cfd.pipe_pressure_drop(1000, 1e5, velocity_m_s=10)
    assert abs(main["friction_factor"] / f - 1) < 0.002, (main, f)
    # transitional: both bounds, 64/Re and 0.316 Re^-0.25
    mid = cfd.pipe_pressure_drop(10, 1000, velocity_m_s=0.3)
    assert mid["regime"] == "transitional" and mid["warnings"], mid
    assert abs(mid["pressure_drop_turbulent_pa"] / mid["pressure_drop_pa"]
               - 0.316 * mid["reynolds"] ** 0.75 / 64) < 1e-3, mid
    # in a rough pipe the upper bound is rough too: fully rough, eps/D = 0.05, f = 0.0716
    rough = cfd.pipe_pressure_drop(10, 1000, velocity_m_s=0.3, roughness_mm=0.5)
    f_up = 64 / rough["reynolds"] * rough["pressure_drop_turbulent_pa"] / rough["pressure_drop_pa"]
    assert 0.0716 < f_up < 0.0716 * 1.15, (rough, f_up)
    assert cfd.pipe_pressure_drop(10, 1000, velocity_m_s=200, fluid="air-20c")["warnings"]
    for bad in (-2.0, 0.0):
        try:
            cfd.pipe_pressure_drop(10, 100, velocity_m_s=bad)
        except ValueError:
            continue
        raise AssertionError(f"velocity {bad} should be refused")
    slow = cfd.bluff_body_drag("cube_face_on", 100, 0.1, fluid="glycerin-20c")
    assert slow["valid_range_ok"] is False and slow["reynolds"] < 1, slow
    assert cfd.bluff_body_drag("cube_face_on", 1e4, 20)["valid_range_ok"] is True
    assert "Mach" in cfd.bluff_body_drag("cube_face_on", 1e4, 600)["warnings"][0]


def _stands(r, *words):
    """The result is stood behind; or, given words, disowned with a warning that has each of them."""
    if not words:
        assert r["valid_range_ok"] is True, r["warnings"]
        return
    assert r["valid_range_ok"] is False and r.get("fidelity") != "exact", r
    assert any(all(w in why for w in words) for why in r["warnings"]), (words, r["warnings"])


def test_fluid_that_contradicts_its_name():
    pipe = dict(diameter_mm=25, length_mm=1200, velocity_m_s=2.0)
    for given in (dict(mu_pa_s=1.0, rho_kg_m3=998.2), dict(mu_pa_s=1.0), dict(mu_pa_s=1.0, rho_kg_m3=1000.0),
                  dict(mu_pa_s=1.0, rho_kg_m3=998.2, fluid="water"), dict(mu_pa_s=0.354, rho_kg_m3=971.8, fluid="Water 80C"),
                  dict(mu_pa_s=1.41e-3, fluid="glycerin-20c"), dict(mu_pa_s=1410.0, rho_kg_m3=1261.0, fluid="glycerol"), dict(mu_pa_s=290.0, rho_kg_m3=880.0, fluid="oil-sae30-20c")):
        _stands(cfd.pipe_pressure_drop(**pipe, **given), "mu_pa_s", "unit", "fluid")
    _stands(cfd.pipe_pressure_drop(**pipe, fluid="glycerin-20c", mu_pa_s=1.41, rho_kg_m3=12610.0), "rho_kg_m3", "unit")
    for given in (dict(rho_kg_m3=1.0), dict(mu_pa_s=1.002e-3, rho_kg_m3=62.4), dict(mu_pa_s=1.002e-3, rho_kg_m3=998200.0)):
        _stands(cfd.pipe_pressure_drop(**pipe, **given), "rho_kg_m3", "unit")
    for shape in (lambda **a: cfd.sphere_drag(50, 1.0, **a), lambda **a: cfd.cylinder_crossflow_drag(50, 1.0, **a),
                  lambda **a: cfd.bluff_body_drag("cube_face_on", 2500, 1.0, cd=1.1, **a),
                  lambda **a: cfd.flat_plate_drag(50, 1.0, **a), lambda **a: cfd.stokes_sphere_drag(0.1, 1e-3, **a)):
        _stands(shape(mu_pa_s=1.0, rho_kg_m3=998.2), "mu_pa_s", "unit")
        _stands(shape(mu_pa_s=1.002e-3, rho_kg_m3=998.2))
    _stands(cfd.pipe_pressure_drop(**pipe, mu_pa_s=1.08e-3, rho_kg_m3=1025.0, fluid="sea water"))
    slow = dict(pipe, velocity_m_s=0.1)
    # thick on purpose: another density, another name, or under 100 times water
    for given in (dict(mu_pa_s=2.9, rho_kg_m3=890.0), dict(mu_pa_s=0.97, rho_kg_m3=970.0), dict(mu_pa_s=0.09, rho_kg_m3=998.2),
                  dict(mu_pa_s=1.0, rho_kg_m3=998.2, fluid="xanthan solution"), dict(fluid="glycerin-20c", mu_pa_s=12.0),
                  dict(mu_pa_s=3e-6, rho_kg_m3=125.0, fluid="liquid helium"), dict(mu_pa_s=1.3e-5, rho_kg_m3=71.0),
                  dict(mu_pa_s=2.7e-5, rho_kg_m3=344.0, fluid="argon"),
                  dict(mu_pa_s=0.05, rho_kg_m3=100.0, fluid="fire-fighting foam")):
        _stands(cfd.pipe_pressure_drop(**slow, **given))


def test_gas_speed_and_pressure_drop():
    def pipe(v, length=1000, d=100, **a):
        return cfd.pipe_pressure_drop(d, length, velocity_m_s=v, **{"fluid": "air-20c", **a})
    _stands(pipe(102))
    _stands(pipe(104), "Mach 0.30", "compressible")
    _stands(cfd.pipe_pressure_drop(25, 40000, velocity_m_s=20.0, fluid="air-20c"))                  # 9 % of an atmosphere
    _stands(cfd.pipe_pressure_drop(25, 60000, velocity_m_s=20.0, fluid="air-20c"), "tenth", "compressible")
    # the limit follows the absolute pressure: 33 kPa is nothing at 10 bar and all there is in a vacuum line
    _stands(pipe(10, 1e6, 200, mu_pa_s=1.81e-5, rho_kg_m3=12.04))
    _stands(pipe(20, 1e5, 25, mu_pa_s=1.81e-5, rho_kg_m3=0.12), "tenth")
    # other gases: hydrogen is fast, SF6 slow, exhaust at 600 C faster than air
    _stands(pipe(200, fluid="hydrogen", mu_pa_s=8.8e-6, rho_kg_m3=0.084))
    _stands(pipe(45, fluid="SF6", mu_pa_s=1.5e-5, rho_kg_m3=6.1), "Mach 0.34")
    _stands(pipe(150, mu_pa_s=3.9e-5, rho_kg_m3=0.40))
    _stands(pipe(250, fluid="H2", mu_pa_s=8.8e-6, rho_kg_m3=0.084))
    _stands(pipe(100, fluid="ammonia", mu_pa_s=1.0e-5, rho_kg_m3=0.73))
    # a gas at 100 bar is as heavy as a foam and still a gas
    _stands(pipe(20, fluid="nitrogen", mu_pa_s=2.0e-5, rho_kg_m3=115.0))
    _stands(pipe(150, fluid="nitrogen", mu_pa_s=2.0e-5, rho_kg_m3=115.0), "Mach 0.43")
    assert abs(cfd.sound_speed("air-20c", 1.81e-5) - 343) < 3 and abs(cfd.sound_speed("", 1.46e-5) - 300) < 5
    assert not any("Mach" in w for w in cfd.pipe_pressure_drop(10, 1000, velocity_m_s=200)["warnings"])    # a liquid


def test_no_pipe_has_that_bore_or_pressure():
    _stands(cfd.pipe_pressure_drop(0.1, 50, velocity_m_s=5e-3))                                    # glass capillary
    _stands(cfd.pipe_pressure_drop(0.025, 1.2, velocity_m_s=2.0))                                  # odd, not wrong
    assert "25 um" in cfd.pipe_pressure_drop(0.025, 1.2, velocity_m_s=2.0)["warnings"][0]
    _stands(cfd.pipe_pressure_drop(1.0, 1000, velocity_m_s=300))                                   # 6 kbar
    _stands(cfd.pipe_pressure_drop(50, 300, velocity_m_s=49))                                      # past a fire monitor's 45 m/s
    for how in (dict(velocity_m_s=200), dict(flow_rate_lpm=5890), dict(velocity_m_s=51)):          # cm/s, or m3/h as L/s
        fast = cfd.pipe_pressure_drop(25, 1000, **how)
        assert fast["valid_range_ok"] is None and "cm/s" in fast["warnings"][-1], fast
    _stands(cfd.pipe_pressure_drop(0.025, 1200, flow_rate_lpm=59), "diameter_mm", "unit")
    _stands(cfd.pipe_pressure_drop(25000, 1e6, velocity_m_s=1.0), "diameter_mm", "unit")
    _stands(cfd.pipe_pressure_drop(0.02, 10, velocity_m_s=0.1, fluid="air-20c"))                   # 3 % of slip
    _stands(cfd.pipe_pressure_drop(0.005, 10, velocity_m_s=0.1, fluid="air-20c"), "mean free path")
    # an orifice, a pipe that never develops, and their neighbours
    _stands(cfd.pipe_pressure_drop(1200, 25, velocity_m_s=2.0), "length_mm", "diameter_mm")
    _stands(cfd.pipe_pressure_drop(1200, 1300, velocity_m_s=2.0))
    _stands(cfd.pipe_pressure_drop(25, 100, velocity_m_s=0.08), "develops")
    _stands(cfd.pipe_pressure_drop(25, 1100, velocity_m_s=0.08))
    _stands(cfd.pipe_pressure_drop(25, 1200, velocity_m_s=2.0, roughness_mm=45), "roughness_mm", "unit")
    _stands(cfd.pipe_pressure_drop(25, 1200, velocity_m_s=2.0, roughness_mm=1.2))
    _stands(cfd.pipe_pressure_drop(10, 1000, velocity_m_s=0.3), "transitional")


def test_flow_given_twice_too_slow_or_in_a_short_pipe():
    for bad in (dict(velocity_m_s=2.0, flow_rate_lpm=1.0), {}, dict(velocity_m_s=-1.0), dict(flow_rate_lpm=0.0)):
        try:
            cfd.pipe_pressure_drop(25, 1200, **bad)
        except ValueError as e:
            assert "velocity_m_s" in str(e) or "flow_rate_lpm" in str(e), e
        else:
            raise AssertionError(bad)
    both = cfd.pipe_pressure_drop(25, 1200, velocity_m_s=2.0, flow_rate_lpm=58.9)
    assert abs(both["velocity_m_s"] - 2.0) < 1e-3
    _stands(cfd.pipe_pressure_drop(25, 1200, flow_rate_lpm=59 / 6e4), "flow_rate_lpm", "unit")       # m3/s
    _stands(cfd.pipe_pressure_drop(25, 1200, flow_rate_lpm=0.01))                                  # a dosing pump
    _stands(cfd.pipe_pressure_drop(0.1, 20, velocity_m_s=2e-6))                                    # 1 nL/min on a chip
    _stands(cfd.pipe_pressure_drop(25, 200, velocity_m_s=1e-6, fluid="glycerin-20c"))
    short = cfd.pipe_pressure_drop(25, 1200, velocity_m_s=0.08)
    _stands(short)
    assert "at the entry" in short["warnings"][0], short
    assert not cfd.pipe_pressure_drop(25, 1200, velocity_m_s=2.0)["warnings"]


def test_what_is_no_number_is_refused():
    calls = ((cfd.pipe_pressure_drop, dict(diameter_mm=25, length_mm=1200, velocity_m_s=2.0, roughness_mm=0.1, mu_pa_s=1e-3, rho_kg_m3=998.0)),
             (cfd.sphere_drag, dict(diameter_mm=5, velocity_m_s=1.0, mu_pa_s=1e-3, rho_kg_m3=998.0)),
             (cfd.stokes_sphere_drag, dict(diameter_mm=0.01, velocity_m_s=1e-3)),
             (cfd.cylinder_crossflow_drag, dict(diameter_mm=5, velocity_m_s=1.0, length_mm=500)),
             (cfd.bluff_body_drag, dict(shape="car_modern", frontal_area_mm2=2.2e6, velocity_m_s=30.0, cd=0.3)),
             (cfd.flat_plate_drag, dict(length_mm=100, velocity_m_s=0.5, width_mm=50)),
             (cfd.flat_plate_drag_turbulent, dict(length_mm=1000, velocity_m_s=2.0, width_mm=50)))
    for fn, args in calls:
        _stands(fn(**args))
        for name in (k for k in args if k != "shape"):
            for bad in (float("nan"), float("inf"), -1.0) + ((0.0,) if name != "roughness_mm" else ()):
                try:
                    fn(**{**args, name: bad})
                except ValueError as e:
                    assert name in str(e), (fn.__name__, name, bad, e)
                else:
                    raise AssertionError((fn.__name__, name, bad))


def test_body_out_of_the_drag_curves_reach():
    _stands(cfd.sphere_drag(0.05, 0.2))                                                            # dust, settling
    _stands(cfd.sphere_drag(0.05, 30.0))                                                           # a spray droplet
    _stands(cfd.sphere_drag(0.004, 1e-3))
    _stands(cfd.sphere_drag(0.0005, 1e-3), "mean free path", "unit")
    _stands(cfd.sphere_drag(1e-4, 1e-4, fluid="water-20c"))                                        # a 100 nm colloid
    _stands(cfd.sphere_drag(5e-8, 1e-3, fluid="water-20c"), "molecule", "unit")
    _stands(cfd.cylinder_crossflow_drag(50, 1e-9), "Sucker-Brauer", "unit")
    _stands(cfd.sphere_drag(5, 102.0))
    _stands(cfd.sphere_drag(5, 110.0), "compressible")
    _stands(cfd.sphere_drag(1, 40.0, fluid="water-20c"))
    _stands(cfd.sphere_drag(1, 60.0, fluid="water-20c"), "cavitates")
    car = dict(shape="car_modern", frontal_area_mm2=2.2e6, velocity_m_s=30.0)
    _stands(cfd.bluff_body_drag(**car, cd=300), "cd = 300", "counts")
    _stands(cfd.bluff_body_drag(**car, cd=0.02))
    _stands(cfd.bluff_body_drag(**car, cd=3e-5), "cd = 3e-05", "unit")
    for area in (2.2, 2.2e12):                                                                     # m2, um2
        _stands(cfd.bluff_body_drag("car_modern", area, 30.0, cd=0.3), "frontal_area_mm2", "unit")
    _stands(cfd.bluff_body_drag("car_modern", 540.0, 25.0, cd=0.35))                               # 1:64
    _stands(cfd.bluff_body_drag("tower", 5e9, 30.0, cd=1.3))
    _stands(cfd.bluff_body_drag("tower", 5e15, 30.0, cd=1.3), "frontal_area_mm2", "unit")
    _stands(cfd.bluff_body_drag("wing", 1.6e7, 50.0, cd=0.006))                                    # on its planform
    _stands(cfd.bluff_body_drag("parachute", 5e6, 6.0, cd=2.3))
    _stands(cfd.bluff_body_drag("bead", 1e-4, 1.0, cd=0.47), "creeping")                            # 100 mm2 in m2
    _stands(cfd.flat_plate_drag(1000, 7.0, fluid="air-20c"))
    _stands(cfd.flat_plate_drag(6, 3.0, fluid="air-20c"))
    short = cfd.flat_plate_drag(1, 3.0, fluid="air-20c")            # Re 200: the next term of the series is 28 %
    assert short["valid_range_ok"] is None and "28% higher" in short["warnings"][0], short
    _stands(cfd.flat_plate_drag(1e-3, 3.0, fluid="air-20c"), "Blasius", "unit")
    _stands(cfd.flat_plate_drag(1000, 30.0, fluid="air-20c"), "turbulent")
    _stands(cfd.flat_plate_drag_turbulent(1000, 30.0, fluid="air-20c"))
    _stands(cfd.flat_plate_drag_turbulent(500, 200.0, fluid="air-20c"), "compressible")


def test_a_gas_near_vacuum_is_named():
    line = dict(length_mm=1000, mu_pa_s=1.82e-5)
    for fluid, bore, v, rho in (("air at 1 mbar", 100, 1.0, 1.19e-3), ("air, 5 mbar", 50, 5.0, 5.9e-3), ("nitrogen 0.75 torr", 100, 1.0, 1.15e-3),
                                ("air in a 5 m vessel, 0.017 psia", 100, 1.0, 1.19e-3), ("air at 130,000 ft", 100, 1.0, 3.5e-3)):
        _stands(cfd.pipe_pressure_drop(bore, velocity_m_s=v, fluid=fluid, rho_kg_m3=rho, **line))
    _stands(cfd.sphere_drag(1e5, 5.0, fluid="air 40 km", mu_pa_s=1.6e-5, rho_kg_m3=0.004))         # a balloon
    # air in g/cm3, with nothing or the wrong thing said of its state; and one so thin that it slips
    for fluid in ("air-20c", "air", "nitrogen", "air at 1 atm", "air at 1 km"):
        _stands(cfd.pipe_pressure_drop(100, velocity_m_s=1.0, fluid=fluid, rho_kg_m3=1.2e-3, **line), "rho_kg_m3", "near vacuum")
    _stands(cfd.pipe_pressure_drop(1, velocity_m_s=1.0, fluid="air at 1 mbar", rho_kg_m3=1.19e-3, **line), "mean free path")
    _stands(cfd.pipe_pressure_drop(100, velocity_m_s=1.0, fluid="oil vacuum pump", length_mm=1000, mu_pa_s=0.1, rho_kg_m3=1e-3), "unit")


def test_stokes_law_is_not_valid_where_the_answer_is_not():
    for drag in (cfd.sphere_drag, cfd.stokes_sphere_drag):
        assert drag(2e-4, 1e-3, fluid="air-20c")["stokes_valid"] is False and drag(0.05, 1e-3, fluid="air-20c")["stokes_valid"] is True


def test_a_solve_that_misses_its_law():
    assert cfd.oracle_doubt(1.09, "hp_ratio", 0.1, "") is None and cfd.oracle_doubt(None, "hp_ratio", 0.1, "") is None
    for off in (0.8, 1.2, float("nan")):
        assert "hp_ratio" in cfd.oracle_doubt(off, "hp_ratio", 0.1, "raise n_radial")


def test_reference_sizes_belong_to_the_body():
    cube, wing = (0.05, 0.05, 0.05), (0.2, 1.0, 0.024)
    ok = ((0.0025, 0.0025, 0.05, cube), (0.015, 0.0025, 0.05, cube),                    # its frontal and its wetted area
          (0.2, 0.024, 0.2, wing), (0.4, 0.024, 0.024, wing), (0.024, 0.024, 1.0, wing))  # planform, wetted, thickness, span
    for case in ok:
        assert cfd.reference_doubts(*case) == [], case
    assert "frontal_area_mm2" in cfd.reference_doubts(2.5e-9, 0.0025, 0.05, cube)[0]     # m2 given as mm2
    assert "frontal_area_mm2" in cfd.reference_doubts(0.25, 0.0025, 0.05, cube)[0]
    for wrong in (5e-5, 50.0):
        why = cfd.reference_doubts(0.0025, 0.0025, wrong, cube)
        assert len(why) == 1 and "reference_length_mm" in why[0] and "unit" in why[0], why


def test_solve_gate_stops_at_what_was_checked():
    for turb, family, inside, outside in (("laminar", "internal_pipe", 2000, 5e4), ("kOmegaSST", "internal_pipe", 5e4, 1500),
                                          ("laminar", "external_flat_plate", 1e5, 2e6), ("kOmegaSST", "external_flat_plate", 2e6, 1e5)):
        assert cfd.solve_gate(turb, family, reynolds=inside)["gated"] is True, (turb, family)
        assert cfd.solve_gate(turb, family, reynolds=outside)["gated"] is False, (turb, family)
    fast = cfd.solve_gate("kOmegaSST", "external_body", reynolds=1.3e5, doubts=cfd.body_doubts(5, 400, 1.81e-5, 1.204))
    assert fast["gated"] is False and "Mach" in fast["reason"], fast
    assert cfd.solve_gate("laminar", "external_body", reynolds=100)["gated"] is True
    for re_out in (0.01, 1e5):
        assert cfd.solve_gate("laminar", "external_body", reynolds=re_out)["gated"] is False
    rans = dict(turbulence="kOmegaSST", family="external_body", reynolds=1e5)
    assert cfd.solve_gate(**rans, viscous_share=0.02, lift_to_drag=0.01)["gated"] is True
    # a wing: friction matters, or it lifts
    for force in (dict(viscous_share=0.4), dict(viscous_share=0.05, lift_to_drag=3.3)):
        got = cfd.solve_gate(**rans, **force)
        assert got["gated"] is False and "bluff" in got["reason"], got


def test_solve_gate_is_per_turbulence_model_and_case_family():
    """#262: `gated` used to be `turbulence == 'laminar'`, so every turbulent
    external-flow solve shipped gated:false and a requirement demanding
    trust:{gated:true} was unsatisfiable at a realistic Reynolds number. The verdict is
    now a property of the PAIR — and an unverified pair still has to say so."""
    # the verdicts that predate #262 are unchanged
    for turb, family in (("laminar", "external_body"),
                         ("laminar", "external_flat_plate"),
                         ("kOmegaSST", "external_flat_plate"),
                         ("laminar", "internal_pipe"),
                         ("kOmegaSST", "internal_pipe")):
        g = cfd.solve_gate(turb, family)
        assert g["gated"] is True and g["oracle"] and g["reason"] is None, g

    # the #262 gate itself: RANS on an arbitrary body, inside the envelope it was
    # verified over (cube face-on vs the Cd table, live at Re = 1e4 and 1e5)
    rans = cfd.solve_gate("kOmegaSST", "external_body", reynolds=1e4)
    assert rans["gated"] is True and "cube face-on" in rans["oracle"], rans
    assert rans["reynolds_range"] == (1e4, 2e5), rans
    # ... and the same call with no Reynolds skips the envelope check rather than
    # guessing (a caller who cannot say where they are gets the pair's verdict)
    assert cfd.solve_gate("rans", "external_body")["gated"] is True

    # outside that envelope nothing has checked it: below, steady RANS is the wrong
    # model; above Re = 2e5 the drag crisis is past every correlation in the module
    for re_out in (500.0, 1e6):
        out = cfd.solve_gate("kOmegaSST", "external_body", reynolds=re_out)
        assert out["gated"] is False and "envelope" in out["reason"], out
    # the aliases the handlers accept resolve to the same verdict
    assert all(cfd.solve_gate(a, "external_body", reynolds=5e4)["gated"] is True
               for a in ("kOmegaSST", "k-omega-sst", "RANS", "turbulent"))

    # an unverified pair inherits nobody's credibility
    unknown = cfd.solve_gate("spalartAllmaras", "external_body", reynolds=1e4)
    assert unknown["gated"] is False and unknown["oracle"] is None, unknown
    assert "no verified oracle" in unknown["reason"], unknown
    assert cfd.solve_gate("laminar", "external_body_but_typoed")["gated"] is False


def test_the_open_side_of_a_hollow_hemisphere():
    """White Table 7.3, Hoerner: 1.42 with the open side facing the flow, 0.38 with the dome facing it. A cup anemometer turns by the
    difference, and a cup holds the air no better than a disk's 1.17 turned round."""
    cup, dome = (cfd.bluff_body_drag(f"hemisphere_open_{way}", 5000, 10) for way in ("front", "back"))
    assert abs(dome["drag_force_n"] - 0.114) < 0.001 and abs(cup["drag_force_n"] - 0.427) < 0.002, (cup, dome)
    table = cfd.bluff_body_drag("list")["shapes"]
    assert table["hemisphere_open_back"] <= table["hemisphere_closed"] < table["disk_normal"] < table["hemisphere_open_front"]
    # the name used to give the other one's number: say so, without doubting the answer
    assert dome["valid_range_ok"] is True and "hemisphere_open_front" in " ".join(dome["warnings"]), dome
    assert not cup["warnings"] and not cfd.bluff_body_drag("hemisphere_open_back", 5000, 10, cd=0.4)["warnings"], cup


def test_each_shape_has_its_own_reynolds_range():
    for shape, area, v in (("car_modern", 2.2e6, 27.8), ("car_modern", 2.2e6, 13.9), ("hemisphere_open_front", 38.5e6, 5),
                           ("flat_plate_normal", 1e6, 25), ("flat_plate_normal", 12e6, 30), ("cube_face_on", 5.76e6, 20),
                           ("cone_60deg", 1e6, 30), ("streamlined_body", 1e5, 30)):
        _stands(cfd.bluff_body_drag(shape, area, v))
    assert abs(cfd.bluff_body_drag("car_modern", 2.2e6, 27.8)["drag_force_n"] / 307 - 1) < 0.005
    # a model car in the garage, a dome past a sphere's drag crisis, a slender body in creeping water, a small wing
    for shape, area, v in (("car_modern", 2200, 5), ("hemisphere_closed", 4e6, 30), ("streamlined_body", 100, 1),
                           ("airfoil_symmetric", 1e4, 10), ("cube_face_on", 100, 1)):
        _stands(cfd.bluff_body_drag(shape, area, v), "was measured in", shape)


def test_an_argument_the_shape_has_no_use_for_is_refused():
    ball, tube, cube = ({"shape": "sphere", "diameter_mm": 20}, {"shape": "cylinder", "diameter_mm": 20, "length_mm": 500},
                        {"shape": "cube_face_on", "frontal_area_mm2": 2500})
    assert cfd.body_drag(**ball, velocity_m_s=5.0, model=None, flow_direction=None) == cfd.sphere_drag(20, 5.0)
    assert cfd.body_drag(**tube, velocity_m_s=5.0) == cfd.cylinder_crossflow_drag(20, 5.0, 500)
    assert cfd.body_drag(**cube, velocity_m_s=5.0, cd=0.9, model=None) == cfd.bluff_body_drag("cube_face_on", 2500, 5.0, cd=0.9)
    assert cfd.body_drag("list", diameter_mm=20) == cfd.bluff_body_drag("list")
    for name, words in (({"shape": "sphre", "diameter_mm": 20}, "unknown shape 'sphre'"), ({"shape": "sphere"}, "needs diameter_mm"),
                        ({"shape": "cube_face_on"}, "needs frontal_area_mm2")):
        try:
            cfd.body_drag(**name, velocity_m_s=5.0)
        except ValueError as e:
            assert words in str(e), e
        else:
            raise AssertionError(name)
    assert cfd.body_drag("my part", velocity_m_s=5.0, cd=0.7, frontal_area_mm2=500)["cd_source"] == "override"
    for body, stray in ((ball, {"cd": 0.1}), (ball, {"cd": float("nan")}), (ball, {"frontal_area_mm2": 314}), (ball, {"model": "b1"}),
                        (ball, {"length_mm": 5}), (tube, {"cd": 1.2}), (tube, {"flow_direction": [1, 0, 0]}), (cube, {"diameter_mm": 20}),
                        (cube, {"model": "b1"})):
        try:
            cfd.body_drag(**body, velocity_m_s=5.0, **stray)
        except ValueError as e:
            assert str(e).startswith(f"{next(iter(stray))}: not used for shape"), e
        else:
            raise AssertionError((body, stray))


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
