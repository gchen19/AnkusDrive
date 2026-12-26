"""Machine-element rating toys — two-sided oracles for
ankusdrive.analysis.machine_elements.

Pure-Python, no FreeCAD. Each check pins a closed-form result against a hand
calculation AND verifies a deliberately-bad input is caught, mirroring
tests/TOYS.md and docs/SIMULATION_EXAMPLES.md (family 10).

Run:  python3 tests/test_machine_elements.py
"""
import ast
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _tooldefs  # noqa: E402  (tools from mcp_server.py and the analysis package, #573)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import durability, machine_elements as me, standards  # noqa: E402


# --- the MCP-visible signature (issue #271) -----------------------------------
#
# These overrides existed on the analysis functions and were forwarded by the
# handlers, but the MCP tools never OFFERED them — the #238/#264 shape, in the
# `**params` wrapper form that #268's contract test originally skipped. Same
# binding trick as tests/test_cost.py and tests/test_slicing.py: parse the tool's
# parameter list from where it is written (tests/_tooldefs.py) so the check crosses the layer the bug lives
# in, while staying pure-Python.



def _mcp_params(tool_name):
    """Parameter names the named MCP tool accepts, parsed from where it is written
    (mcp_server.py, or the analysis package's mcp_tools.py since #573)."""
    fn = _tooldefs.tool_defs()[tool_name]
    return [a.arg for a in fn.args.args + fn.args.kwonlyargs]


def _via_mcp(tool_name, fn, **kwargs):
    """Call `fn` only with kwargs the MCP tool would actually accept."""
    accepted = _mcp_params(tool_name)
    for key in kwargs:
        if key not in accepted:
            raise AssertionError(
                f"MCP {tool_name} does not accept {key!r}; accepts {accepted}")
    return fn(**kwargs)


def test_tensile_stress_area_M10():
    # M10 coarse (p=1.5): standard At = 58.0 mm^2
    at = me.tensile_stress_area_mm2(10.0)
    assert abs(at - 58.0) < 0.2, at


def test_bolted_joint_preload_from_torque():
    # M10, K=0.2, T=50 N*m -> F = T/(K d) = 50/(0.2*0.010) = 25000 N
    r = me.bolted_joint_check(bolt_dia_mm=10.0, torque_nm=50.0, k_factor=0.2)
    assert abs(r["preload_n"] - 25000) < 5, r["preload_n"]
    # stress = 25000 / 58.0 = 431 MPa
    assert abs(r["bolt_stress_mpa"] - 431) < 3, r["bolt_stress_mpa"]
    assert r["pass"] is True


def test_bolted_joint_overload_is_caught():
    # 200 N*m on an M10 -> 100 kN preload, well past proof -> must fail
    r = me.bolted_joint_check(bolt_dia_mm=10.0, torque_nm=200.0)
    assert r["pass"] is False
    assert "proof" in r["governing"]
    # and a missing drive input must raise, not assume zero
    try:
        me.bolted_joint_check(bolt_dia_mm=10.0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without torque/preload")


def test_bolted_joint_separation():
    # preload 20 kN, C=0.3 -> P_sep = 20000/0.7 = 28571 N; load 10 kN -> margin 2.86
    r = me.bolted_joint_check(bolt_dia_mm=12.0, preload_n=20000.0,
                              external_load_n=10000.0, joint_stiffness_ratio=0.3)
    assert abs(r["separation_load_n"] - 28571) < 5, r["separation_load_n"]
    assert abs(r["separation_margin"] - 2.86) < 0.02, r["separation_margin"]


def test_bearing_life_l10():
    # C/P = 10, ball p=3 -> 1000 Mrev; at 1500 rpm -> 11111 h
    r = me.bearing_life(dynamic_load_c_n=30000, equivalent_load_p_n=3000,
                        speed_rpm=1500, kind="ball")
    assert abs(r["l10_million_rev"] - 1000) < 1, r["l10_million_rev"]
    assert abs(r["l10_hours"] - 11111) < 5, r["l10_hours"]
    # roller exponent 10/3 gives MORE life at the same ratio
    roller = me.bearing_life(30000, 3000, 1500, kind="roller")
    assert roller["l10_million_rev"] > r["l10_million_rev"]
    # target gating + bad load
    assert me.bearing_life(30000, 3000, 1500, target_hours=20000)["pass"] is False
    try:
        me.bearing_life(30000, 0, 1500)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for zero load")


def test_spring_rate_and_stress():
    # d=2, D=16 (C=8), Na=10, G=79300 -> k = G d^4/(8 D^3 Na) = 3.872 N/mm
    # Wahl Kw(C=8)=1.184; F=50 -> tau = Kw*8FD/(pi d^3) = 301.5 MPa
    r = me.spring_check(wire_dia_mm=2.0, coil_mean_dia_mm=16.0, active_coils=10,
                        force_n=50.0, shear_modulus_mpa=79300.0)
    assert r["spring_index"] == 8.0
    assert abs(r["wahl_factor"] - 1.184) < 0.001, r["wahl_factor"]
    assert abs(r["rate_n_mm"] - 3.872) < 0.01, r["rate_n_mm"]
    assert abs(r["shear_stress_mpa"] - 301.5) < 1.0, r["shear_stress_mpa"]
    assert abs(r["deflection_mm"] - 12.91) < 0.1, r["deflection_mm"]


def test_spring_buckling_and_material_G():
    # Shigley Table 10-2: with both ends pivoted a spring is stable to 2.63 D, 42 mm here
    r = me.spring_check(2.0, 16.0, 10, force_n=50.0, free_length_mm=60.0, end_condition="pinned_pinned")
    assert r["slenderness"] is not None and r["buckling_flag"] is True
    # material-derived G (Steel-1045: E=205000, nu=0.29 -> G=79457) ~ default band
    assert abs(r["rate_n_mm"] - 3.88) < 0.05, r["rate_n_mm"]
    # neither force nor deflection -> raise
    try:
        me.spring_check(2.0, 16.0, 10)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without force/deflection")


def test_gear_bending_lewis():
    # m=4, z=20, b=40, Ft=3000; Y=0.322 (Shigley Table 14-2)
    # sigma = Ft/(b m Y) = 3000/(40*4*0.322) = 58.2 MPa
    r = me.gear_rating(module_mm=4.0, teeth=20, face_width_mm=40.0,
                       tangential_force_n=3000.0)
    assert abs(r["lewis_form_factor"] - 0.322) < 1e-4, r["lewis_form_factor"]
    assert abs(r["bending_stress_mpa"] - 58.2) < 0.5, r["bending_stress_mpa"]
    assert r["pitch_dia_mm"] == 80.0
    assert r["bending_sf"] > 1.0 and r["pass"] is True


def test_gear_power_path():
    # pitch dia 80 mm at 1000 rpm -> V = pi*0.08*1000/60 = 4.189 m/s
    # P=10000 W -> Ft = P/V = 2387 N
    r = me.gear_rating(4.0, 20, 40.0, power_w=10000.0, pinion_speed_rpm=1000.0)
    assert abs(r["pitch_line_velocity_m_s"] - 4.189) < 0.01, r["pitch_line_velocity_m_s"]
    assert abs(r["tangential_force_n"] - 2387) < 5, r["tangential_force_n"]
    try:
        me.gear_rating(4.0, 20, 40.0)  # no force, no power
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError without Ft/power")


def test_belt_drive_eytelwein():
    # d=100, D=300, C=500 -> theta = pi-2asin(0.2) = 156.9 deg
    # V = pi*0.1*1450/60 = 7.592 m/s; Fe = 5000/V = 658.6 N
    # R = e^(0.3*2.739) = 2.274; T1 = Fe*R/(R-1)=1175, T2 = Fe/(R-1)=517
    r = me.belt_drive(power_w=5000, small_pulley_dia_mm=100, large_pulley_dia_mm=300,
                      center_distance_mm=500, small_pulley_rpm=1450, friction_coef=0.3)
    assert abs(r["wrap_angle_deg"] - 156.9) < 0.2, r["wrap_angle_deg"]
    assert abs(r["belt_speed_m_s"] - 7.592) < 0.01, r["belt_speed_m_s"]
    assert abs(r["effective_force_n"] - 658.6) < 1.0, r["effective_force_n"]
    assert abs(r["tension_ratio"] - 2.274) < 0.005, r["tension_ratio"]
    assert abs(r["tight_side_n"] - 1175) < 2, r["tight_side_n"]
    assert abs((r["tight_side_n"] - r["slack_side_n"]) - r["effective_force_n"]) < 1.0
    # V-belt groove raises effective friction -> ratio climbs, slack tension drops
    vb = me.belt_drive(5000, 100, 300, 500, 1450, friction_coef=0.3, vbelt_groove_deg=38)
    assert vb["tension_ratio"] > r["tension_ratio"]
    # tight-side limit below requirement -> fail
    lim = me.belt_drive(5000, 100, 300, 500, 1450, tight_side_limit_n=1000)
    assert lim["pass"] is False


def test_press_fit_lame():
    # shaft 50 (rc=25), hub OD 100 (ro=50), interference 0.05 diametral, L=40, A36
    # p = 0.025*200000*(2500-625)/(2*25*2500) = 75 MPa
    # hoop = 75*(3125/1875) = 125 MPa; torque = 2pi*0.15*75*625*40 = 1767 N*m
    r = me.press_fit_stress(shaft_dia_mm=50, hub_outer_dia_mm=100,
                            interference_mm=0.05, engagement_length_mm=40,
                            material="Steel-A36")
    assert abs(r["contact_pressure_mpa"] - 75.0) < 0.5, r["contact_pressure_mpa"]
    assert abs(r["hub_hoop_stress_mpa"] - 125.0) < 0.5, r["hub_hoop_stress_mpa"]
    assert abs(r["torque_capacity_nm"] - 1767) < 3, r["torque_capacity_nm"]
    assert abs(r["axial_force_n"] - 70686) < 50, r["axial_force_n"]
    assert abs(r["hub_yield_sf"] - 2.0) < 0.02, r["hub_yield_sf"]  # A36 250/125
    # double the interference -> double the pressure (linear)
    r2 = me.press_fit_stress(50, 100, 0.10, 40, material="Steel-A36")
    assert abs(r2["contact_pressure_mpa"] - 2 * r["contact_pressure_mpa"]) < 0.5
    # invalid geometry raises
    try:
        me.press_fit_stress(50, 40, 0.05, 40)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError when hub <= shaft")
    # a resolved E says where it came from, and a full yield check decides `pass`
    assert r["youngs_modulus_mpa"] == 200000.0, r["youngs_modulus_mpa"]
    assert r["youngs_basis"] == "material", r["youngs_basis"]
    assert r["hub_yield_basis"] == "material", r["hub_yield_basis"]
    assert r["pass"] is True and r["warnings"] == [], r


def test_hidden_overrides_are_reachable_over_mcp(): # issue #271
    # Each of these changes the VERDICT, not just a reported number, and none was
    # reachable through the MCP tool before #271 — the wrapper's `**params` splat
    # forwards only what its own signature accepted.
    base = dict(wire_dia_mm=2, coil_mean_dia_mm=16, active_coils=8,
                deflection_mm=10, material="Fused-Silica")
    # no UTS on that card, so the allowable silently falls back to 700 MPa
    loose = _via_mcp("spring_check", me.spring_check, **base)
    assert loose["allowable_shear_mpa"] == 700.0, loose["allowable_shear_mpa"]
    assert loose["pass"] is True, loose
    tight = _via_mcp("spring_check", me.spring_check, allowable_shear_mpa=200.0,
                     **base)
    assert tight["allowable_shear_mpa"] == 200.0, tight["allowable_shear_mpa"]
    assert tight["pass"] is False, tight      # the override FLIPS the verdict
    # G is the other half of the same wrapper's blind spot
    stiff = _via_mcp("spring_check", me.spring_check, shear_modulus_mpa=100000.0,
                     **base)
    assert stiff["rate_n_mm"] > loose["rate_n_mm"], (stiff["rate_n_mm"],
                                                     loose["rate_n_mm"])
    # aluminium has no endurance knee at 1e6; the S-N line's far end must be settable
    al = dict(stress_range_mpa=200, material="AL6061-T6")
    steel_knee = _via_mcp("fatigue_check", durability.fatigue_check, **al)
    al_knee = _via_mcp("fatigue_check", durability.fatigue_check,
                       endurance_cycles=5e8, **al)
    assert al_knee["life_cycles"] > 100 * steel_knee["life_cycles"], (
        al_knee["life_cycles"], steel_knee["life_cycles"])


def test_unknown_modulus_raises_instead_of_assuming_steel(): # issue #269
    # Every output is linear in E, so the old `or 200000.0` tail rated an aluminium
    # or glass hub with STEEL's modulus and said nothing — ~2.9x unsafe. It must
    # refuse, and the message must name both exits.
    try:
        me.press_fit_stress(20, 40, 0.05, 30, material="Fused-Silica")
    except ValueError as e:
        msg = str(e)
    else:
        raise AssertionError("expected ValueError for a material with no modulus")
    assert "youngs_modulus_mpa" in msg, msg      # exit 1: the override
    assert "Fused-Silica" in msg, msg            # ...and that the card DOES exist
    assert "youngs_mpa" in msg, msg              # ...but lacks this property
    # an entirely unknown material refuses too, rather than silently steel
    try:
        me.press_fit_stress(20, 40, 0.05, 30, material="Unobtainium-7")
    except ValueError as e:
        assert "material_list" in str(e), str(e)
    else:
        raise AssertionError("expected ValueError for an unknown material")
    # the override is the documented way through, and it is reported as explicit
    r = me.press_fit_stress(20, 40, 0.05, 30, material="Fused-Silica",
                            youngs_modulus_mpa=73000.0)
    assert r["youngs_basis"] == "explicit", r["youngs_basis"]
    assert abs(r["youngs_modulus_mpa"] - 73000.0) < 1e-6, r["youngs_modulus_mpa"]
    # steel's E would have been 2.74x this one — the size of the old silent error
    steel = me.press_fit_stress(20, 40, 0.05, 30, youngs_modulus_mpa=200000.0)
    ratio = steel["contact_pressure_mpa"] / r["contact_pressure_mpa"]
    assert abs(ratio - 200000.0 / 73000.0) < 0.01, ratio


def test_unperformed_yield_check_is_not_a_pass(): # issue #269
    # A card with no yield_mpa leaves the hub check UNRUN. The old code returned
    # pass:True for that — the silent pass #248/#261 exist to prevent. It must be
    # neither True nor False, and it must say why.
    r = me.press_fit_stress(20, 40, 0.05, 30, material="Fused-Silica",
                            youngs_modulus_mpa=73000.0)
    assert r["pass"] is None, r["pass"]
    assert r["hub_yield_sf"] is None, r["hub_yield_sf"]
    assert r["hub_yield_basis"] == "unavailable", r["hub_yield_basis"]
    assert any("not performed" in w for w in r["warnings"]), r["warnings"]
    # and it must not be mistaken for a pass by a truthiness test either
    assert not (r["pass"] is True), r["pass"]
    # a material that CAN be checked still decides normally, both ways
    ok = me.press_fit_stress(50, 100, 0.05, 40, material="Steel-A36")
    assert ok["pass"] is True and ok["warnings"] == [], ok
    bad = me.press_fit_stress(50, 100, 0.30, 40, material="Steel-A36")
    assert bad["pass"] is False, bad["hub_yield_sf"]


def test_seal_check_squeeze_and_fill():
    # W=3.0, depth=2.4, width=3.9 -> squeeze 20%, fill 75.5%
    r = me.seal_check(cross_section_dia_mm=3.0, groove_depth_mm=2.4, groove_width_mm=3.9)
    assert abs(r["squeeze_pct"] - 20.0) < 0.1, r["squeeze_pct"]
    assert abs(r["gland_fill_pct"] - 75.5) < 0.3, r["gland_fill_pct"]
    assert r["pass"] is True
    # over-squeeze (shallow groove) caught
    over = me.seal_check(3.0, 2.0, 3.9)  # squeeze 33% > 30%
    assert over["within_squeeze"] is False and over["pass"] is False
    # over-fill (narrow groove) caught
    tight = me.seal_check(3.0, 2.4, 2.5)  # fill ~118% > 90%
    assert tight["within_fill"] is False and tight["pass"] is False


def test_chain_drive_ansi_rating():
    # #40 chain (P=0.5"), 17-tooth small sprocket at 100 rpm.
    # Type I (link-plate fatigue): HP1 = 0.004*17^1.08*100^0.9*0.5^(3-0.035)
    #   17^1.08=21.30, 100^0.9=63.10, 0.5^2.965=0.1280 -> HP1 = 0.688 HP
    #   -> 0.688*745.7 = 513 W. Manufacturer #40/17T/100rpm catalog ~0.69 HP.
    r = me.chain_drive(teeth_small=17, speed_rpm=100.0, chain_number="40")
    hp1 = 0.004 * 17 ** 1.08 * 100 ** 0.9 * 0.5 ** (3.0 - 0.07 * 0.5)
    assert abs(r["type1_power_w"] - hp1 * 745.699872) < 1.0, r["type1_power_w"]
    assert abs(r["type1_power_w"] - 513.0) < 3.0, r["type1_power_w"]
    # at 100 rpm the link-plate envelope is far below the roller-impact one,
    # so it governs and sets the rating.
    assert r["governing"] == "link_plate_fatigue"
    assert r["rated_power_w"] == r["type1_power_w"]
    assert abs(r["chain_pitch_mm"] - 12.7) < 1e-6
    # metric pitch and the named chain must agree (same source of geometry)
    r_mm = me.chain_drive(17, 100.0, chain_pitch_mm=12.7)
    assert abs(r_mm["rated_power_w"] - r["rated_power_w"]) < 0.5


def test_chain_drive_speed_crossover_and_strands():
    # Type II (roller impact) falls as n^-1.5 while Type I rises as n^0.9, so at
    # high speed the roller-impact envelope governs and rating drops.
    fast = me.chain_drive(17, 3000.0, chain_number="40")
    assert fast["governing"] == "roller_impact"
    assert fast["rated_power_w"] == fast["type2_power_w"]
    # multi-strand scales by the B29.1 factor (2 strands -> 1.7x, not 2x)
    single = me.chain_drive(17, 500.0, chain_number="40")
    double = me.chain_drive(17, 500.0, chain_number="40", strands=2)
    assert abs(double["rated_power_w"] / single["rated_power_w"] - 1.7) < 1e-6
    # required-power gating: a demand above the rating fails
    loaded = me.chain_drive(17, 500.0, chain_number="40",
                            power_w=single["rated_power_w"] * 2.0)
    assert loaded["pass"] is False and loaded["power_sf"] < 1.0
    # bad inputs raise
    for bad in (lambda: me.chain_drive(2, 100, chain_number="40"),
                lambda: me.chain_drive(17, 0, chain_number="40"),
                lambda: me.chain_drive(17, 100, chain_number="99")):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError on bad chain input")


def test_chain_constants():
    """Shigley eq. 17-32 and 17-33: 17 teeth of No. 40 at 3000 rpm, where the rollers govern, carry
    1000 x 17 x 17^1.5 x 0.5^0.8 / 3000^1.5 = 4.16 hp."""
    hp = 745.699872
    assert abs(me.chain_drive(17, 3000, chain_number="40")["rated_power_w"] / hp - 4.16) < 0.02
    by_pitch, named = me.chain_drive(17, 3000, chain_pitch_mm=12.7), me.chain_drive(17, 3000, chain_number="40")
    assert "No. 41" in by_pitch.pop("warnings")[0] and not named.pop("warnings") and by_pitch == named
    for number, k_r in (("25", 29.0), ("35", 29.0), ("41", 3.4), ("60", 17.0), ("240", 17.0)):
        r = me.chain_drive(20, 200, chain_number=number)
        want = 1000 * k_r * 20 ** 1.5 * (r["chain_pitch_mm"] / 25.4) ** 0.8 / 200 ** 1.5 * hp
        assert abs(r["type2_power_w"] / want - 1) < 1e-4, (number, r["type2_power_w"], want)
    light, full = (me.chain_drive(17, 100, chain_number=n)["type1_power_w"] for n in ("41", "40"))
    assert abs(light / full - 0.55) < 1e-3


def test_a_half_inch_chain_without_a_number():
    """17 teeth at 3000 rpm: 3106 W on No. 40, a fifth of that on No. 41, which has the same pitch."""
    light = me.chain_drive(17, 3000, chain_number="41")["rated_power_w"]
    assert abs(light - 621.2) < 0.1, light
    for power, ok, passes in ((600, True, True), (1500, None, None), (3500, True, False)):
        r = me.chain_drive(17, 3000, chain_pitch_mm=12.7, power_w=power)
        assert r["valid_range_ok"] is ok and r["pass"] is passes and "621 W" in " ".join(r["warnings"]), r
    for other in ({"chain_number": "40"}, {"chain_pitch_mm": 12.7, "k_r": 17.0}, {"chain_pitch_mm": 15.875}):
        assert not me.chain_drive(17, 3000, **other)["warnings"], other
    assert me.chain_drive(8, 3000, chain_pitch_mm=12.7, power_w=300)["valid_range_ok"] is False


def test_bolt_loose_or_twisted_fails():
    """M10 8.8 (At 58 mm2, proof 580 MPa). 3.4 Nm gives 1700 N, 5% of proof: loose. And the
    torsion of tightening counts: 16 T_thread / (pi d_s^3) beside the tension."""
    loose = me.bolted_joint_check(bolt_size="M10", property_class="8.8", torque_nm=3.4)
    assert not loose["pass"] and abs(loose["preload_n"] - 1700) < 1, loose
    right = me.bolted_joint_check(bolt_size="M10", property_class="8.8", torque_nm=50)
    assert right["pass"] and right["tightening_stress_mpa"] > 1.1 * right["bolt_stress_mpa"], right
    for bad in ({"joint_stiffness_ratio": 1.0}, {"joint_stiffness_ratio": -0.1}, {"preload_target_pct": 75},
                {"torque_nm": -5}):
        try:
            me.bolted_joint_check(**{"bolt_size": "M10", "torque_nm": 50, **bad})
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_weld_group_out_of_plane_load():
    """A C weld 80/150/80 with 30 kN over its centroid, 100 mm in front of the plate: direct
    P/L and bending M c / Ix at right angles, Ix = 150^3/12 + 2 x 80 x 75^2 = 1181250 mm3."""
    c = [[[0, 0], [80, 0]], [[0, 0], [0, 150]], [[0, 150], [80, 150]]]
    r = me.weld_group(c, [0, -30000, 0], [80 * 80 / 310, 75, 100], leg_mm=6)
    want = math.hypot(30000 / 310, 30000 * 100 * 75 / 1181250) / (0.7071 * 6)
    assert abs(r["throat_stress_mpa"] - want) < 0.002 * want, (r, want)
    # one straight weld cannot carry a moment about its own line
    try:
        me.weld_group([[[0, 0], [100, 0]]], [0, -1000, 0], [50, 0, 50], leg_mm=6)
    except ValueError:
        return
    raise AssertionError("a line weld took a moment about itself")


def test_weld_group_line_properties_rectangle():
    # Rectangle 100x100 welded on all 4 sides, treat-as-a-line. Blodgett's closed
    # form for a box b x d: J_w = (b+d)^3/6 = 200^3/6 = 1.3333e6 mm^3 (unit throat),
    # Ix = Iy = J/2 = 6.6667e5 by symmetry.
    seg = [((0, 0), (100, 0)), ((100, 0), (100, 100)),
           ((100, 100), (0, 100)), ((0, 100), (0, 0))]
    r = me.weld_group(seg, force_n=[0, 0], load_point_mm=[50, 50])
    assert abs(r["weld_length_mm"] - 400.0) < 1e-6
    assert r["centroid_mm"] == [50.0, 50.0]
    assert abs(r["J_mm3"] - (200.0 ** 3 / 6.0)) < 1.0, r["J_mm3"]
    assert abs(r["Ix_mm3"] - r["J_mm3"] / 2.0) < 1.0, r["Ix_mm3"]
    assert abs(r["Iy_mm3"] - r["J_mm3"] / 2.0) < 1.0


def test_weld_group_direct_and_torsional_shear():
    # Two vertical 200 mm welds 100 mm apart, load 50 kN downward on the centroid
    # line but offset 150 mm horizontally -> direct + torsional shear.
    # Group: centroid at (50,100). L=400. Ix (about x) = 2*(200^3/12)=1.333e6;
    # Iy = 2*(200*50^2)=1.0e6; J=2.333e6.
    seg = [((0, 0), (0, 200)), ((100, 0), (100, 200))]
    r = me.weld_group(seg, force_n=[0, -50000.0], load_point_mm=[200, 100],
                      leg_mm=8.0, allowable_shear_mpa=96.0)
    assert abs(r["weld_length_mm"] - 400.0) < 1e-6
    assert r["centroid_mm"] == [50.0, 100.0]
    assert abs(r["J_mm3"] - (1.0e6 + 1.0e6 / 3.0 * 4.0)) < 5.0, r["J_mm3"]
    # direct shear = 50000/400 = 125 N/mm
    assert abs(r["direct_shear_n_per_mm"] - 125.0) < 1e-3, r["direct_shear_n_per_mm"]
    # eccentric moment T = (200-50)*(-50000) = -7.5e6 N*mm; worst corner is a top
    # or bottom outer end where torsion adds to direct shear.
    # f_tx = -T*(y-yc)/J, f_ty = T*(x-xc)/J at (100,200):
    T = (200 - 50) * (-50000.0)
    J = r["J_mm3"]
    ftx = -T * (200 - 100) / J
    fty = T * (100 - 50) / J
    fr = ((0 + ftx) ** 2 + (-125.0 + fty) ** 2) ** 0.5
    assert abs(r["max_shear_n_per_mm"] - fr) < 0.5, (r["max_shear_n_per_mm"], fr)
    # throat stress = f_r/(0.707*leg); SF vs allowable
    throat = fr / (0.707 * 8.0)
    assert abs(r["throat_stress_mpa"] - throat) < 0.1, r["throat_stress_mpa"]
    assert abs(r["shear_sf"] - 96.0 / throat) < 0.01
    # required leg with no leg given
    r2 = me.weld_group(seg, force_n=[0, -50000.0], load_point_mm=[200, 100])
    assert abs(r2["required_leg_mm"] - fr / (0.707 * 96.0)) < 1e-3
    # empty geometry raises
    try:
        me.weld_group([], force_n=[0, -1], load_point_mm=[0, 0])
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for empty weld group")


# --- questions the hand calculation cannot answer -----------------------------

def _stands(r, **near):
    """The tool stands behind r, and its numbers are these to 1 %."""
    assert r["valid_range_ok"] is True and r["pass"] is True, r
    for k, v in near.items():
        assert abs(r[k] / v - 1) < 0.01, (k, r[k], v)


def _disowned(r, words, passed=False):
    assert r["valid_range_ok"] is False and r["pass"] is passed, r
    assert any(words in w for w in r["warnings"]), (words, r["warnings"])


def _refused(words, fn, *a, **k):
    try:
        r = fn(*a, **k)
    except ValueError as e:
        assert words in str(e), (words, str(e))
        return
    raise AssertionError(f"accepted {a} {k}: {r}")


def test_bearing_life_ends_where_fatigue_does():
    def rate(p, n=1500, **k):
        return me.bearing_life(equivalent_load_p_n=p, speed_rpm=n, **{"designation": "6205", **k})
    _stands(rate(6990), l10_million_rev=8.03)               # 0.499 C, s0 = 1.12
    _disowned(rate(7010), "0.5 C")
    _disowned(rate(12000), "static safety factor 0.65")
    # a 6000 has C0 = 0.41 C, so C0 comes first
    _stands(rate(1950, designation="6000"))
    _disowned(rate(1970, designation="6000"), "C0 = 1960")
    _stands(rate(7000, designation=None, dynamic_load_c_n=14000), load_ratio=2.0)
    _disowned(rate(3000, designation=None, dynamic_load_c_n=14), "kN")
    # light: a word under 0.01 C, distrust under C/1000
    light = rate(100)
    _stands(light)
    assert "skid" in light["warnings"][0]
    assert rate(200)["warnings"] == []
    _disowned(rate(3), "kN")
    # n dm: 38.5 mm at 25000 rpm is 0.96e6
    _stands(rate(500, 25000))
    _disowned(rate(500, 27000), "speed")
    # a rating that is not this bearing's, and an exponent that is not a ball's
    _stands(rate(1000, dynamic_load_c_n=17800))
    _disowned(rate(1000, dynamic_load_c_n=140000), "a 6205")
    _disowned(rate(1000, kind="roller"), "ball bearing")
    assert me.bearing_life(30000, 3000, 1500, kind="tapered_roller")["exponent"] > 3.3
    _refused("kind", me.bearing_life, 30000, 3000, 1500, kind="bush")
    for bad in (0, -1, float("nan"), float("inf")):
        _refused("equivalent_load_p_n must be > 0", rate, bad)
        _refused("speed_rpm must be > 0", rate, 1000, bad)


def test_gear_teeth_and_form_factor():
    def rate(z, **k):
        return me.gear_rating(2.0, z, 20.0, tangential_force_n=500.0, **k)
    assert rate(17)["warnings"] == []
    few = rate(12)
    _stands(few, lewis_form_factor=0.2448)
    assert "undercut" in few["warnings"][0]
    _disowned(rate(11), "undercut")
    _stands(rate(8, lewis_form_factor=0.25), bending_stress_mpa=50)      # a shifted tooth, rated by the caller
    _refused("form factor", rate, 5)
    _disowned(rate(20, lewis_form_factor=2.8), "ISO 6336")
    _disowned(rate(20, lewis_form_factor=0.1), "Y/pi")
    _refused("must be > 0", rate, 20, lewis_form_factor=0)
    _disowned(me.gear_rating(0.003, 20, 30, tangential_force_n=500), "module")


def test_gear_dynamic_factor():
    """Barth, hobbed: Kv = (3.56 + sqrt(V)) / 3.56."""
    def rate(n, p=15000.0, **k):
        return me.gear_rating(3.0, 20, 30.0, power_w=p, pinion_speed_rpm=n, **k)
    below, above = rate(3150), rate(3250)                   # 9.9 and 10.2 m/s
    _stands(below, dynamic_factor_estimate=1.88)
    assert below["dynamic_factor"] == 1.0 and below["warnings"] == []
    _disowned(above, "dynamic")
    _stands(rate(6000, dynamic_factor=2.2), bending_stress_mpa=2.2 * rate(6000)["bending_stress_mpa"])
    _refused("dynamic_factor", rate, 6000, dynamic_factor=0.45)
    # a verdict that hangs on the static stress says so
    close = rate(1500, 60000.0)
    _stands(close, bending_sf=1.07)
    assert "0.66" in close["warnings"][0], close["warnings"]


def test_gear_load_in_the_wrong_unit():
    _disowned(me.gear_rating(3.0, 20, 30.0, power_w=15, pinion_speed_rpm=1500), "kW")
    _disowned(me.gear_rating(3.0, 20, 30.0, tangential_force_n=3.2), "kN")
    _stands(me.gear_rating(3.0, 20, 30.0, power_w=150, pinion_speed_rpm=1500))
    _stands(me.gear_rating(3.0, 20, 30.0, power_w=15, pinion_speed_rpm=10))      # a slow small drive
    _disowned(me.gear_rating(3.0, 20, 30.0, tangential_force_n=30, power_w=15000, pinion_speed_rpm=1500), "power_w")
    _stands(me.gear_rating(3.0, 20, 30.0, tangential_force_n=3000, power_w=15000, pinion_speed_rpm=1500))
    _refused("allowable_bending_mpa", me.gear_rating, 3.0, 20, 30.0, tangential_force_n=500, allowable_bending_mpa=2e8)
    _disowned(me.gear_rating(3.0, 20, 30.0, tangential_force_n=500, material="Unobtanium"), "material_list")


def test_belt_centrifugal_tension():
    """80 mm at 15000 rpm is 62.8 m/s; 0.1 kg/m of belt adds m V^2 = 395 N to both sides."""
    def rate(n, **k):
        return me.belt_drive(5000, 80, 160, 300, n, **k)
    _stands(rate(7100))                                     # 29.7 m/s
    bare = rate(15000)
    _disowned(bare, "centrifugal")
    heavy = rate(15000, belt_mass_kg_m=0.1)
    _stands(heavy, centrifugal_tension_n=394.8, tight_side_n=bare["tight_side_n"] + 394.8, slack_side_n=bare["slack_side_n"] + 394.8)
    assert rate(15000, belt_mass_kg_m=0.1, tight_side_limit_n=500)["pass"] is False
    limited = rate(15000, belt_mass_kg_m=0.1, tight_side_limit_n=700)
    r = limited["tension_ratio"]
    _stands(limited, transmissible_power_w=(700 - 394.8) * (r - 1) / r * 62.83)
    assert rate(15000, belt_mass_kg_m=0.2, tight_side_limit_n=700)["transmissible_power_w"] == 0
    _disowned(rate(15000, belt_mass_kg_m=0.1, vbelt_groove_deg=38), "V-belts")


def test_belt_geometry_and_units():
    _refused("overlap", me.belt_drive, 5000, 100, 300, 199, 1450)
    _stands(me.belt_drive(5000, 100, 300, 201, 1450))
    _refused("radians", me.belt_drive, 5000, 100, 300, 500, 1450, vbelt_groove_deg=0.663)
    _stands(me.belt_drive(5000, 100, 300, 500, 1450, vbelt_groove_deg=34))
    _refused("friction_coef", me.belt_drive, 5000, 100, 300, 500, 1450, friction_coef=30)
    _disowned(me.belt_drive(5000, 300, 100, 500, 1450), "larger")
    _disowned(me.belt_drive(5, 100, 200, 400, 1450, tight_side_limit_n=1500), "kW")
    _stands(me.belt_drive(50, 100, 200, 400, 1450, tight_side_limit_n=1500))
    _refused("power_w must be > 0", me.belt_drive, 0, 100, 200, 400, 1450)


def test_spring_index_and_modulus():
    def rate(d=2.0, dm=16.0, n=10, **k):
        return me.spring_check(d, dm, n, **{"force_n": 20.0, "allowable_shear_mpa": 700.0, **k})
    assert rate()["warnings"] == [] and rate()["valid_range_ok"] is True
    for c, word in ((3.0, "hard to wind"), (20.0, "buckle")):
        edge = rate(dm=2.0 * c)
        _stands(edge, spring_index=c)
        assert word in edge["warnings"][0]
    _disowned(rate(dm=5.8), "index")
    _disowned(rate(dm=41.0), "index")
    _refused("index", rate, dm=2.0)
    _disowned(rate(n=1.5), "active coils")
    _refused("shear_modulus_mpa", rate, shear_modulus_mpa=79.3e9)
    _disowned(rate(shear_modulus_mpa=79.3), "GPa")
    _stands(rate(shear_modulus_mpa=1100.0, force_n=5.0, allowable_shear_mpa=40.0))    # acetal, and nothing of the default steel is used
    _disowned(rate(shear_modulus_mpa=1100.0, force_n=5.0, allowable_shear_mpa=None), "Steel-1045")    # held to 1045's strength
    for g in (41400.0, 48300.0, 79300.0, 83000.0):          # phosphor bronze, beryllium copper, music wire, tungsten steel
        _stands(rate(shear_modulus_mpa=g, allowable_shear_mpa=None, force_n=20.0))
    for g in (7700.0, 11500.0, 193000.0):                   # a digit lost, ksi, E for G
        _disowned(rate(shear_modulus_mpa=g, material="SS304"), "of SS304: is it in GPa or ksi, or is it E")
    for g, laid in ((4500.0, "GFRP-EGlass-Epoxy-UD"), (5000.0, "CFRP-Carbon-Epoxy-UD"), (30000.0, "CFRP-Carbon-Epoxy-UD")):
        _stands(rate(shear_modulus_mpa=g, material=laid, force_n=5.0))    # along the fibre, and wound at 45 degrees
    _stands(rate(shear_modulus_mpa=4000.0, material="POM-Homopolymer-Generic", force_n=5.0, allowable_shear_mpa=40.0))    # with glass in it
    _disowned(rate(0.002, 0.016, force_n=1e-6), "wire_dia_mm")
    # 40 mm free with 20 mm of wire in it
    _stands(rate(force_n=None, deflection_mm=19.9, free_length_mm=40.0))
    _disowned(rate(force_n=None, deflection_mm=20.1, free_length_mm=40.0), "solid")
    _refused("force_n must be > 0", rate, force_n=0)


def test_a_gear_wider_than_its_load_spreads():
    def rate(face, m=2, z=20):
        return me.gear_rating(m, z, face, power_w=1500 * face / 20, pinion_speed_rpm=1450)
    _stands(rate(20))
    _stands(rate(80))                                       # 40 modules, two pitch diameters
    _stands(rate(48, z=12))
    for r in (rate(81), rate(200), rate(50, z=12), rate(90, z=60)):
        assert r["valid_range_ok"] is None and "evenly" in r["warnings"][-1], r
    _disowned(me.gear_rating(2, 20, 500, power_w=1e5, pinion_speed_rpm=1450), "no gear")


def test_press_fit_outside_elastic_theory():
    def rate(i, **k):
        return me.press_fit_stress(50, 100, i, 40, **k)
    _stands(rate(0.099))                                    # 248 of 250 MPa
    _disowned(rate(0.101), "hub yields")
    _stands(rate(0.001))
    _disowned(rate(5e-5), "rough")
    _disowned(rate(0.0), "rough")
    _disowned(rate(50, material="Fused-Silica", youngs_modulus_mpa=73000), "strain")
    # no yield on the card: open until the hub breaks
    def iron(i, material="CastIron-GrayClass40"):
        return me.press_fit_stress(40, 80, i, 50, material=material)
    held = iron(0.15)                                       # 291 of 293 MPa
    assert held["valid_range_ok"] is True and held["pass"] is None and "not performed" in held["warnings"][0], held
    _disowned(iron(0.152), "hub bursts")
    assert me.press_fit_stress(20, 40, 0.05, 30, material="Steel-Generic")["pass"] is None
    _disowned(iron(1.2, "Steel-Generic"), "hub bursts")
    _refused("clearance", rate, -0.02)
    _disowned(rate(0.05, youngs_modulus_mpa=200), "youngs_modulus_mpa")
    _refused("youngs_modulus_mpa", rate, 0.05, youngs_modulus_mpa=2e11)
    _disowned(rate(0.05, friction_coef=15), "friction_coef")


def test_each_run_of_weld_is_long_enough():
    two = [((0, 0), (15, 0)), ((0, 50), (15, 50))]                          # 30 mm in all, and each under 4 x 6
    _disowned(me.weld_group(two, [0, -500], [30, 50], leg_mm=6), "15 mm in one run")
    ring = [((40 * math.cos(a), 40 * math.sin(a)), (40 * math.cos(b), 40 * math.sin(b)))
            for a, b in ((math.radians(10 * i), math.radians(10 * i + 10)) for i in range(36))]
    tee = [((0, 0), (100, 0)), ((50, 0), (50, 10))]                         # the stub starts on the other weld
    cross = [((0, 0), (100, 0)), ((50, -10), (50, 10))]
    dot = [((0, 0), (30, 0)), ((0, 50), (30, 50)), ((0, 20), (0, 20))]
    for seg in (ring, tee, cross, dot):
        _stands(me.weld_group(seg, [0, -500], [30, 50], leg_mm=6))


def test_ribbed_belts_and_large_tapping_screws():
    pj = dict(power_w=5000, small_pulley_dia_mm=100, large_pulley_dia_mm=200, center_distance_mm=400, vbelt_groove_deg=40,
              belt_mass_kg_m=0.08, tight_side_limit_n=2000)
    _stands(me.belt_drive(small_pulley_rpm=10504, **pj))                    # 55 m/s
    _disowned(me.belt_drive(small_pulley_rpm=12000, **pj), "ribbed belts")
    _disowned(me.belt_drive(small_pulley_rpm=10504, **{**pj, "vbelt_groove_deg": 34}), "V-belts run at (50 m/s)")
    assert me.bolted_joint_check(bolt_dia_mm=8, pitch_mm=3, torque_nm=10, proof_strength_mpa=400)["warnings"]
    _refused("pitch_mm", me.bolted_joint_check, bolt_dia_mm=12, pitch_mm=5, torque_nm=10, proof_strength_mpa=400)


def test_chain_speed_teeth_and_units():
    _stands(me.chain_drive(17, 2700, chain_number="80"))
    fast = me.chain_drive(17, 3400, chain_number="80")      # 1.25 times the limit, which newer tables raise
    assert fast["valid_range_ok"] is True and "gall" in fast["warnings"][0], fast
    _disowned(me.chain_drive(17, 4200, chain_number="80"), "gall")
    # a maker (Tsubaki RS240) rates these at 300 and 557 kW: the pull of four strands is not one's
    for rpm, strands, watts in ((300, 1, 220e3), (100, 4, 200e3), (300, 4, 250e3)):
        big = me.chain_drive(17, rpm, chain_number="240" if watts != 250e3 else "160", strands=strands, power_w=watts)
        assert big["valid_range_ok"] is True, big
    _disowned(me.chain_drive(17, 5000, chain_number="100", power_w=2000), "40 m/s")
    _disowned(me.chain_drive(17, 2600, chain_number="160", power_w=5000), "gall")
    _disowned(me.chain_drive(17, 1700, chain_number="60", k_r=29000), "k_r")
    _stands(me.chain_drive(17, 1700, chain_number="41", k_r=3.4))
    _refused("teeth_small", me.chain_drive, 10**7, 500, chain_number="60")
    _stands(me.chain_drive(17, 900, chain_number="160"))    # the last speed in makers' tables
    _disowned(me.chain_drive(17, 500, chain_number="60", power_w=7.5), "kW")
    _stands(me.chain_drive(17, 500, chain_number="60", power_w=75))
    _disowned(me.chain_drive(8, 500, chain_number="60"), "teeth")
    _stands(me.chain_drive(9, 500, chain_number="60"))
    _disowned(me.chain_drive(17, 500, chain_pitch_mm=0.5), "chain_pitch_mm")
    _disowned(me.chain_drive(17, 500, chain_pitch_mm=19.05, chain_number="40"), "No. 40")


def test_weld_and_bolt_and_seal_units():
    seg = [((0, 0), (0, 100)), ((60, 0), (60, 100))]
    ok = me.weld_group(seg, [0, -20000], [30, 50], leg_mm=6)
    _stands(ok, throat_stress_mpa=23.57)
    assert ok["warnings"] == []
    small = [((0, 0), (0, 0.1)), ((0.06, 0), (0.06, 0.1))]
    _disowned(me.weld_group(small, [0, -20], [0.03, 0.05], leg_mm=6), "4 times its leg")
    _disowned(me.weld_group(small, [0, -20000], [0.03, 0.05]), "4 times its leg", passed=None)     # no leg given
    assert me.weld_group(seg, [0, -20000], [30, 50])["pass"] is None
    _refused("allowable_shear_mpa", me.weld_group, seg, [0, -20000], [30, 50], allowable_shear_mpa=96e6)
    assert "kN" in me.weld_group(seg, [0, -20], [30, 50], leg_mm=6)["warnings"][0]
    assert me.weld_group(seg, [0, 0], [30, 50], leg_mm=6)["shear_sf"] is None

    _refused("pitch_mm", me.bolted_joint_check, bolt_dia_mm=8, pitch_mm=20, preload_n=15000)
    m10 = {"bolt_size": "M10", "property_class": "8.8"}
    _stands(me.bolted_joint_check(**m10, torque_nm=50))
    _disowned(me.bolted_joint_check(**m10, torque_nm=50000), "N.mm")
    _disowned(me.bolted_joint_check(**m10, preload_n=25), "kN")
    _disowned(me.bolted_joint_check(**m10, torque_nm=4.5, k_factor=0.02), "k_factor")
    _disowned(me.bolted_joint_check(**m10, bolt_dia_mm=8, preload_n=25000), "bolt_dia_mm")
    _refused("proof_strength_mpa", me.bolted_joint_check, bolt_dia_mm=10, preload_n=25000, proof_strength_mpa=5.8e8)

    _stands(me.seal_check(0.5, 0.385, 0.68))
    _disowned(me.seal_check(0.139, 0.108, 0.187), "0.139 in")
    _refused("max_gland_fill_pct", me.seal_check, 3.0, 2.4, 3.9, max_gland_fill_pct=0.9)


def test_not_a_number_is_no_answer():
    nan, seg = math.nan, [((0, 0), (0, 100)), ((60, 0), (60, 100))]
    m10 = {"bolt_size": "M10", "property_class": "8.8"}
    _refused("torque_nm", me.bolted_joint_check, **m10, torque_nm=nan)
    _refused("finite", me.bolted_joint_check, **m10, preload_n=nan)
    _refused("finite", me.bolted_joint_check, **m10, preload_n=25000, external_load_n=nan)
    for force, point, where in (([0, nan], [30, 50], seg), ([0, -9], [nan, 50], seg), ([0, -9], [30, 50], [((0, nan), (0, 100))])):
        _refused("finite", me.weld_group, where, force, point, leg_mm=6)
    _refused("groove_width_mm", me.seal_check, 3.53, 2.75, math.inf)
    _refused("hub_outer_dia_mm", me.press_fit_stress, 50, nan, 0.05, 40)


def test_slips_through_the_other_arguments():
    m10 = {"bolt_size": "M10", "property_class": "8.8"}
    _refused("finer than any thread", me.bolted_joint_check, bolt_dia_mm=10, pitch_mm=0.0015, preload_n=30000)
    _stands(me.bolted_joint_check(bolt_dia_mm=12, pitch_mm=0.25, preload_n=45000))          # a micrometer's thread
    _disowned(me.bolted_joint_check(**m10, preload_n=25000, torque_nm=500), "torque_nm")
    _stands(me.bolted_joint_check(**m10, preload_n=25000, torque_nm=40))
    light = me.bolted_joint_check(**m10, torque_nm=50, external_load_n=8)
    _stands(light)
    assert "kN" in light["warnings"][0]

    bearing = {"dynamic_load_c_n": 14000, "equivalent_load_p_n": 1500}
    _disowned(me.bearing_life(**bearing, speed_rpm=1e7), "speed_rpm")
    _stands(me.bearing_life(**bearing, speed_rpm=400000))

    drive = {"large_pulley_dia_mm": 200, "center_distance_mm": 400, "small_pulley_rpm": 1450}
    _disowned(me.belt_drive(5e6, 100, **drive), "more than any belt")
    _stands(me.belt_drive(4e5, 100, **drive))               # 91 kN; the limit is 100
    fast = {"large_pulley_dia_mm": 160, "center_distance_mm": 300, "small_pulley_rpm": 15000}
    _disowned(me.belt_drive(5000, 80, belt_mass_kg_m=1e-4, **fast), "belt_mass_kg_m")
    _stands(me.belt_drive(5000, 80, belt_mass_kg_m=0.01, **fast))

    fit = {"shaft_dia_mm": 50, "hub_outer_dia_mm": 100, "interference_mm": 0.05}
    _disowned(me.press_fit_stress(**fit, engagement_length_mm=0.04), "engagement_length_mm")
    _stands(me.press_fit_stress(**fit, engagement_length_mm=0.5))

    ring = {"cross_section_dia_mm": 3.53, "groove_depth_mm": 2.75}
    _disowned(me.seal_check(**ring, groove_width_mm=4750), "groove_width_mm")
    _stands(me.seal_check(**ring, groove_width_mm=8.7))     # with two back-up rings
    _disowned(me.seal_check(3.53, 0.00275, 4.75), "groove_depth_mm")

    wire = {"wire_dia_mm": 2, "coil_mean_dia_mm": 16, "active_coils": 10, "allowable_shear_mpa": 700}
    _disowned(me.spring_check(**wire, force_n=50, free_length_mm=40000), "height per coil")
    _disowned(me.spring_check(**{**wire, "active_coils": 1e6}, force_n=50), "active coils")
    _disowned(me.spring_check(**{**wire, "allowable_shear_mpa": 0.5}, force_n=50), "allowable_shear_mpa")
    unit = me.spring_check(**wire, force_n=0.05)
    _stands(unit, rate_n_mm=3.88)
    assert "kN" in unit["warnings"][0]


def test_gear_far_from_its_load():
    big = {"module_mm": 3, "teeth": 20, "face_width_mm": 30}
    _disowned(me.gear_rating(**big, tangential_force_n=5000, allowable_bending_mpa=0.2), "the tooth carries")
    _disowned(me.gear_rating(**big, tangential_force_n=5000, allowable_bending_mpa=2000), "past any gear steel")
    # overloaded tenfold is a design that fails, and is answered as one
    r = me.gear_rating(**big, tangential_force_n=61000, allowable_bending_mpa=200)
    assert r["valid_range_ok"] is True and r["pass"] is False, r
    # an encoder's gear is sized by the cutter
    small = me.gear_rating(0.5, 20, 5, tangential_force_n=0.2)
    _stands(small)
    assert "not kN" in small["warnings"][0]
    # AGMA's fine pitch ends at module 1.27; the next module up is sized by its load
    dial = {"teeth": 40, "face_width_mm": 10, "tangential_force_n": 3}
    _stands(me.gear_rating(1, **dial))
    _stands(me.gear_rating(1.25, **dial))
    _disowned(me.gear_rating(1.5, **dial), "the tooth carries")
    _stands(me.chain_drive(15, 60, chain_number="25", power_w=0.05))
    _disowned(me.chain_drive(15, 60, chain_number="35", power_w=0.05), "the chain carries")
    _disowned(me.chain_drive(15, 60, chain_number="25", power_w=50000), "the chain carries")


def test_stress_past_any_solid():
    big = {"module_mm": 3, "teeth": 20, "face_width_mm": 30}
    _disowned(me.gear_rating(**big, power_w=5.5e6, pinion_speed_rpm=1450), "bending stress")
    fast = {**big, "power_w": 20000, "pinion_speed_rpm": 6000}
    _disowned(me.gear_rating(**fast), "a safety factor of 5.8")
    _disowned(me.gear_rating(**fast, dynamic_factor=22), "dynamic_factor")
    _stands(me.gear_rating(**fast, dynamic_factor=5))       # cast teeth
    seg = [((0, 0), (0, 100)), ((60, 0), (60, 100))]
    _disowned(me.weld_group(seg, [0, -20e6], [30, 50], leg_mm=6), "throat stress")
    r = me.weld_group(seg, [0, -200000], [30, 50], leg_mm=6)                # overloaded, and answered as that
    assert r["valid_range_ok"] is True and r["pass"] is False, r
    m10 = {"bolt_size": "M10", "property_class": "8.8", "torque_nm": 50}
    _disowned(me.bolted_joint_check(**m10, external_load_n=5e6), "bolt stress")
    _disowned(me.bolted_joint_check(**m10, external_load_n=-5e6), "bolt stress")
    for load in (50000, -5000):
        assert me.bolted_joint_check(**m10, external_load_n=load)["valid_range_ok"] is True
    _disowned(me.spring_check(2, 16, 10, force_n=5000), "shear stress")


def test_threads_that_are_not_iso_metric():
    for d, p in ((4.2, 1.4), (2.9, 1.1), (4, 1.79)):        # ISO 1478, and a screw for plastics
        r = me.bolted_joint_check(bolt_dia_mm=d, pitch_mm=p, preload_n=1200, proof_strength_mpa=400, preload_target_pct=0.5)
        assert r["valid_range_ok"] is True and "tapping screw" in r["warnings"][0], r
    assert me.bolted_joint_check(bolt_dia_mm=3, pitch_mm=0.5, preload_n=2000)["warnings"] == []
    # threads per inch: 1/4-20, 3/4-10, 1-8; and a threadbar, whose area is not this formula's
    for d, p in ((6.35, 20), (19.05, 10), (25.4, 8), (26.5, 13)):
        _refused("pitch_mm", me.bolted_joint_check, bolt_dia_mm=d, pitch_mm=p, preload_n=50000)


def test_a_chain_number_has_its_own_impact_constant():
    _disowned(me.chain_drive(17, 3000, chain_number="41", power_w=600, k_r=17), "No. 41")
    _disowned(me.chain_drive(17, 2000, chain_number="60", k_r=29), "No. 60")
    _stands(me.chain_drive(17, 2000, chain_number="60", k_r=17))
    _stands(me.chain_drive(17, 1000, chain_pitch_mm=12.7, k_r=20))


def test_heavy_belts_pull():
    conveyor = {"large_pulley_dia_mm": 1600, "center_distance_mm": 2e6, "small_pulley_rpm": 60}
    _stands(me.belt_drive(1.5e6, 1600, belt_mass_kg_m=100, tight_side_limit_n=1.2e6, **conveyor))
    _disowned(me.belt_drive(5000, 1600, belt_mass_kg_m=100, **conveyor), "belt_mass_kg_m")     # grams
    _disowned(me.belt_drive(1.5e6, 1600, belt_mass_kg_m=400, **conveyor), "belt_mass_kg_m")


def test_an_extension_spring_has_no_solid_length():
    pull = {"wire_dia_mm": 1.0, "coil_mean_dia_mm": 10, "active_coils": 40, "deflection_mm": 40, "allowable_shear_mpa": 900}
    _disowned(me.spring_check(**pull, free_length_mm=60), "extension spring leave free_length_mm out")
    _stands(me.spring_check(**pull))


def test_a_fine_thread_by_name_has_its_own_stress_area():
    """ISO 898-1 Table 5 / Shigley Table 8-1, mm2."""
    def area(**a):
        return me.bolted_joint_check(preload_n=1000, proof_strength_mpa=970, **a)["tensile_stress_area_mm2"]
    for name, want in (("M8x1.0", 39.2), ("M10x1.25", 61.2), ("M12x1.25", 92.1), ("M12x1.5", 88.1), ("M16x1.5", 167), ("M20x1.5", 272),
                       ("M24x2.0", 384), ("M8", 36.6), ("M8x1.25", 36.6)):
        assert abs(area(bolt_size=name) / want - 1) < 0.004 and abs(standards.tensile_stress_area(name) / want - 1) < 0.004, (name, want)
    assert area(bolt_size="M8", pitch_mm=1.0) == area(bolt_dia_mm=8, pitch_mm=1.0) == area(bolt_size="M8x1.0")
    fine = me.bolted_joint_check(bolt_size="M8x1.0", proof_strength_mpa=970, torque_nm=45)
    _stands(fine, tightening_stress_mpa=916.7)
    assert me.bolted_joint_check(bolt_size="M8", proof_strength_mpa=970, torque_nm=45)["pass"] is False
    try:
        standards.tensile_stress_area("M8x2.0")
    except standards.StandardNotFound as e:
        assert "no pitch of an M8" in str(e), e
    else:
        raise AssertionError("an M8 with a pitch of 2 mm")


def test_a_pitch_no_thread_of_that_size_has():
    """The finest: ISO 261 Table 1, 0.5 mm up to 22 mm, 1 mm up to 80. The coarsest: the coarse thread."""
    def bolt(**a):
        return me.bolted_joint_check(**{"proof_strength_mpa": 970, "preload_n": 25000, **a})
    for name in ("M8x0.1", "M8x0.125"):
        _disowned(bolt(bolt_size=name), "finer than any M8")
    _disowned(bolt(bolt_size="M8", pitch_mm=0.1), "finer than any M8")
    _disowned(bolt(bolt_size="M8x2.0"), "no M8 has a pitch of 2 mm")
    _disowned(bolt(bolt_size="M8x1.0", pitch_mm=1.25), "not the pitch of M8x1.0")
    _refused("pitch", bolt, bolt_size="M8x30")
    for a in ({"bolt_size": "M8x0.75"}, {"bolt_size": "M8x0.5"}, {"bolt_size": "M8x1.25", "pitch_mm": 1.25}, {"bolt_size": "M10", "pitch_mm": 1.0, "preload_n": 45000}):
        _stands(bolt(**a))
    for d, p in ((22, 0.5), (33, 0.75), (80, 1.0), (150, 1.5), (300, 3.0)):
        assert not me.too_fine_a_pitch(d, p) and me.too_fine_a_pitch(10 * d, p), (d, p)


def test_spring_buckling_by_how_it_is_seated():
    """Shigley eq. 10-10, L0 < 2.63 D / alpha: 5.26 D between flat parallel seats, 2.63 D pivoted at both ends."""
    spring = {"wire_dia_mm": 2.5, "coil_mean_dia_mm": 20, "active_coils": 8, "force_n": 90, "shear_modulus_mpa": 79300,
              "allowable_shear_mpa": 900}
    r = me.spring_check(**spring, free_length_mm=64)
    _stands(r, slenderness=3.2, shear_sf=2.59)
    assert r["buckling_flag"] is False and r["warnings"] == [], r
    for ends, limit in (("fixed_fixed", 5.26), ("fixed_pinned", 3.72), ("pinned_pinned", 2.63), ("fixed_free", 1.315)):
        for k, buckles in ((0.98, False), (1.02, True)):
            r = me.spring_check(**{**spring, "force_n": 5}, free_length_mm=20 * limit * k, end_condition=ends)
            assert r["buckling_flag"] is buckles and r["pass"] is not buckles and r["valid_range_ok"] is True, (ends, r)
            assert ("can buckle" in " ".join(r["warnings"]) and ends in " ".join(r["warnings"])) is buckles, r
    _refused("end_condition", me.spring_check, **spring, end_condition="welded")


def test_lewis_form_factor_is_the_table():
    """Shigley Table 14-2, linear in the teeth between its rows, and a rack's 0.485 at the end."""
    y = {z: me.gear_rating(2.0, z, 20.0, tangential_force_n=500.0)["lewis_form_factor"] for z in range(12, 1200)}
    for z, want in {12: 0.245, 17: 0.303, 18: 0.309, 20: 0.322, 24: 0.337, 30: 0.359, 32: 0.365, 50: 0.409, 100: 0.447, 300: 0.472, 400: 0.480}.items():
        assert abs(y[z] - want) < 1e-6, (z, y[z], want)
    assert all(y[z] < y[z + 1] < 0.485 for z in range(12, 1199))
    assert abs(me._lewis_form_factor(11.999) - 0.245) < 5e-4


def test_seal_names_the_band_it_misses():
    """Parker ORD 5700, reciprocating: a 0.070 in ring in a groove 0.055 to 0.057 in deep, 15 to 25 %."""
    def seal(w, depth, width, application="dynamic"):
        return me.seal_check(w, depth, width, application=application)
    for depth in (1.40, 1.42, 1.45):
        r = seal(1.78, depth, 2.43)
        _stands(r)
        assert r["squeeze_range_pct"] == [10.0, 25.0] and r["warnings"] == [], r
    for r, words in ((seal(1.78, 1.30, 2.8), "10% to 25%"), (seal(3.53, 2.75, 4.75), "10% to 20%"),
                     (seal(3.0, 2.0, 3.9, "static_radial"), "15% to 30%"), (seal(3.0, 2.9, 3.9), "it leaks"),
                     (seal(3.0, 2.4, 2.5, "static_radial"), "over the 90 %")):
        assert r["pass"] is False and r["valid_range_ok"] is True and words in " ".join(r["warnings"]), (words, r)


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
