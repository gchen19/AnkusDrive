"""A small part's answer keeps its digits: every closed form that prints rounded numbers, on parts small enough that a
fixed number of decimals used to print 0.0 or be per cents off, against the formula worked out here. Pure Python.

Run:  python3 tests/test_digits.py
"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "ankusdrive-analysis" / "src"))
from ankusdrive_analysis import (  # noqa: E402
    buckling, cfd, cht, cost, dfx, durability, em, fsi, impact, laminate,
    machine_elements as me, nonlinear, plates, thermal, vibration)
from ankusdrive_analysis._digits import sig  # noqa: E402


def _near(r, **want):
    for key, value in want.items():
        assert abs(r[key] / value - 1) < 1e-3, (key, r[key], value)


def test_six_digits_or_the_decimals_asked_for():
    assert sig(0.020308642, 1) == 0.0203086 and sig(-1.6666666e-11, 10) == -1.66667e-11
    assert sig(123456.789, 1) == 123456.8 and sig(39.4181, 1) == 39.4181
    assert sig(0.0, 3) == 0.0 and sig(None, 3) is None and sig(math.inf, 3) == math.inf


def test_machine_elements_of_a_watch():
    # Lame, one material: p = E d/2 (1 - (1/3)^2) / d, and T = mu p pi d L d / 2
    p = 97000 * 0.002 * (1 - 1 / 9) / 2
    fit = me.press_fit_stress(1.0, 3.0, 0.002, 1.0, youngs_modulus_mpa=97000, friction_coef=0.15)
    _near(fit, contact_pressure_mpa=p, torque_capacity_nm=0.15 * p * math.pi / 2000, axial_force_n=0.15 * p * math.pi)
    assert fit["valid_range_ok"] is True, fit
    belt = me.belt_drive(power_w=0.05, small_pulley_dia_mm=10, large_pulley_dia_mm=10, center_distance_mm=50, small_pulley_rpm=1000)
    _near(belt, effective_force_n=0.05 / (math.pi * 0.010 * 1000 / 60))
    spring = me.spring_check(0.05, 0.5, 5, force_n=0.004, shear_modulus_mpa=79300, allowable_shear_mpa=900.25)
    assert spring["force_n"] == 0.004 and spring["allowable_shear_mpa"] == 900.25, spring
    _near(spring, deflection_mm=0.004 * 8 * 0.5 ** 3 * 5 / (79300 * 0.05 ** 4))
    gear = me.gear_rating(0.1, 20, 0.5, tangential_force_n=0.02)
    assert gear["tangential_force_n"] == 0.02, gear
    _near(gear, bending_stress_mpa=0.02 / (0.5 * 0.1 * 0.322))
    bolt = me.bolted_joint_check(bolt_dia_mm=1.0, pitch_mm=0.25, preload_n=123.456, proof_strength_mpa=600)
    assert bolt["preload_n"] == 123.456, bolt


def test_flow_and_heat_in_small():
    pipe = cfd.pipe_pressure_drop(0.1, 10, flow_rate_lpm=1e-6)              # a microlitre a minute
    v = 1e-9 / 60 / (math.pi * 0.05e-3 ** 2)
    _near(pipe, flow_rate_m3_s=1e-9 / 60, velocity_m_s=v, pressure_drop_pa=32 * 1.002e-3 * v * 0.01 / 0.1e-3 ** 2)
    lump = thermal.thermal_lumped(1e-5, 1e-6, 50.0, 0.04, c_p=400.0)                    # a thermocouple bead
    _near(lump, time_constant_s=1e-8 * 400 / (50 * 0.04e-6))
    _near(cht.composite_wall([{"thickness_mm": 1000, "k": 0.02}], 20.0001, 20.0, area_m2=1e-4), q_w=0.02 * 1e-4 * 1e-4)
    _near(em.skin_depth(1e12, conductivity_s_m=5.8e7), skin_depth_mm=1000 / math.sqrt(math.pi * 1e12 * 4e-7 * math.pi * 5.8e7))


def test_structures_in_small():
    _near(plates.plate_check("circular", 0.025, 10.0, diameter_mm=1.0, youngs_gpa=170, poisson=0.28, support="clamped"),
          deflection_max_mm=0.01 * 0.5 ** 4 * 12 * (1 - 0.28 ** 2) / (64 * 170e3 * 0.025 ** 3))
    i = math.pi * 0.025 ** 4 / 64                                                       # a bond wire
    _near(buckling.beam_buckling(10, diameter_mm=0.025, youngs_gpa=78, yield_mpa=200), i_min_mm4=i,
          area_mm2=math.pi * 0.025 ** 2 / 4, p_cr_n=math.pi ** 2 * 78000 * i / 100)
    lever = {"width_mm": 0.03, "height_mm": 0.004}
    _near(vibration.beam_natural_frequencies(length_mm=0.125, **lever, youngs_gpa=169, density_kg_m3=2330), area_mm2=1.2e-4, I_mm4=0.03 * 0.004 ** 3 / 12)
    _near(nonlinear.elastica_deflection(1e-6, 0.125, **lever, youngs_gpa=169), I_mm4=1.6e-10,
          linear_tip_mm=1e-6 * 0.125 ** 3 / (3 * 169000 * 1.6e-10))
    _near(fsi.plate_deflection(1.0, 0.125, 0.03, 0.004, youngs_gpa=169), I_mm4=1.6e-10,
          tip_disp_mm=3e-8 * 0.125 ** 4 / (8 * 169000 * 1.6e-10))
    film = laminate.laminate_properties([{"E": 200e3, "nu": 0.3, "thickness": 1e-4}])
    assert film["layers"][0]["thickness_mm"] == 1e-4 and abs(film["EI_eff_nmm2"] / (200e3 * 1e-12 / 12) - 1) < 1e-3, film
    assert film["B_matrix"] == [[0.0] * 3] * 3, film


def test_cost_and_weight_in_small():
    pin = cost.cost_estimate(1.0, "Steel-1045", process="cnc", quantity=1000)                  # a pin of 1 mm3
    _near(pin, mass_kg=pin["breakdown"]["density_kg_m3"] * 1e-9, material_cost=pin["breakdown"]["density_kg_m3"] * 1e-9 * pin["breakdown"]["price_usd_kg"])
    slip = cost.cost_estimate(1.0, "Steel-1045", density_kg_m3=790)
    assert "0.1 times the" in slip["warnings"][0] and slip["valid_range_ok"] is False, slip
    assert pin["valid_range_ok"] is True and cost.cost_estimate(1.0, "Steel-1045", density_kg_m3=8100)["valid_range_ok"] is True
    box = dfx.pack_check([1, 1, 1], [5, 5, 5], mass_g=0.00785, dim_factor=5000)
    _near(box, actual_mass_kg=7.85e-6, dim_weight_kg=0.125 / 5000, billable_weight_kg=2.5e-5)


def test_wear_and_a_drop_in_small():
    worn = durability.wear_estimate(0.01, 10.0, ("Steel-1045", "Steel-1045"), 1e-6, hardness_mpa=700.0, apparent_area_mm2=0.01)
    _near(worn, volume_loss_mm3=1e-6 * 0.01 * 1e4 / 700, depth_loss_mm=1e-6 * 0.01 * 1e4 / 700 / 0.01)
    _near(impact.drop_impact(5.0, crush_distance_mm=0.5, mass_g=1e-3), energy_j=1e-6 * 9.80665 * 0.005)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
