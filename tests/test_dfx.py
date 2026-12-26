"""Design-for-X toys — two-sided oracles for ankusdrive.analysis.dfx.

Pure-Python, no FreeCAD. Each check pins a handbook / closed-form result against
a hand calculation AND verifies a deliberately-bad input is caught (raises, or
returns pass:false / fits:false), mirroring tests/TOYS.md and
docs/SIMULATION_EXAMPLES.md (family 9).

Run:  python3 tests/test_dfx.py
"""
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import cost, dfx, machine_elements, slicing, tolerance, tolerance_cost  # noqa: E402


def test_dfm_box_no_draft_fails():
    # a box pulled along +z with 4 vertical side faces (0 deg draft) -> every
    # side face is a draft violation, pass false, score = 1 - 4/4 = 0.
    faces = [{"name": f"side_{i}", "draft_deg": 0.0} for i in range(4)]
    r = dfx.dfm_check(faces, pull_axis="+z", process="injection")
    assert sorted(r["draft_violations"]) == ["side_0", "side_1", "side_2", "side_3"]
    assert r["undercut_faces"] == []
    assert r["pass"] is False
    assert abs(r["score"] - 0.0) < 1e-9, r["score"]
    assert abs(r["min_wall_mm"] - 1.0) < 1e-9  # injection default


def test_dfm_added_draft_clears_violations():
    # the same 4 side faces at 2 deg draft (>= 1 deg default) -> no violations,
    # pass true, score 1.0. The list empties.
    faces = [{"name": f"side_{i}", "draft_deg": 2.0} for i in range(4)]
    r = dfx.dfm_check(faces, pull_axis="+z", process="injection")
    assert r["draft_violations"] == []
    assert r["pass"] is True
    assert abs(r["score"] - 1.0) < 1e-9, r["score"]


def test_dfm_undercut_and_wall_two_sided():
    # a re-entrant face (draft_deg=-1) lands in undercut_faces, NOT draft_violations;
    # a thin wall under the injection 1.0 mm default is a min-wall violation.
    faces = [
        {"name": "side_hole", "draft_deg": -1.0},
        {"name": "thin_rib", "draft_deg": 3.0, "wall_mm": 0.9},
        {"name": "good_wall", "draft_deg": 3.0, "wall_mm": 2.0},
    ]
    r = dfx.dfm_check(faces, process="injection")
    assert r["undercut_faces"] == ["side_hole"]
    assert "side_hole" not in r["draft_violations"]
    assert r["min_wall_violations"] == ["thin_rib"]
    assert r["pass"] is False
    # process default differs: cnc allows 0.8 mm, so the 0.9 mm wall now passes.
    r_cnc = dfx.dfm_check(faces[1:], process="cnc")
    assert r_cnc["min_wall_violations"] == []
    # an unknown process with no override must raise (no silent default).
    try:
        dfx.dfm_check(faces, process="laser")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for an unknown process")


def test_dfa_part_reduction_scores_better():
    # a 12-part assembly with 8 separate fasteners must score worse than the same
    # function achieved with 4 parts and no fasteners (reward part reduction).
    bad = dfx.dfa_check(12, 8)
    good = dfx.dfa_check(4, 0)
    assert bad["assembly_score"] < good["assembly_score"], (bad, good)
    # efficiency is theoretical_min(=1) / (parts + fasteners)
    assert abs(bad["assembly_efficiency"] - 1.0 / 20.0) < 1e-9, bad["assembly_efficiency"]
    assert abs(good["assembly_efficiency"] - 1.0 / 4.0) < 1e-9, good["assembly_efficiency"]


def test_dfa_monotone_in_fasteners_and_parts():
    # adding a fastener can only lower the score; adding a part too.
    base = dfx.dfa_check(6, 2)
    more_fast = dfx.dfa_check(6, 3)
    more_parts = dfx.dfa_check(7, 2)
    assert more_fast["assembly_score"] < base["assembly_score"]
    assert more_parts["assembly_score"] < base["assembly_score"]
    # handling difficulty bands from insertion axes
    assert dfx.dfa_check(4, 0, insertion_axes=1, symmetric_fraction=1.0)["handling_difficulty"] == "low"
    assert dfx.dfa_check(4, 0, insertion_axes=4, symmetric_fraction=1.0)["handling_difficulty"] == "high"
    # an absurd input (no parts) must raise, never return a bogus score.
    try:
        dfx.dfa_check(0, 0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for part_count=0")


def test_dfa_fidelity_contract_is_ordinal():
    # SIMULATION_NEXT.md contract: the grade is an ordinal ranking index —
    # fidelity 'correlation' with NO physical scatter band (band_pct None).
    r = dfx.dfa_check(6, 2)
    assert r["fidelity"] == "correlation", r
    assert r["band_pct"] is None, r["band_pct"]


def test_pack_fits_and_void_fraction():
    # part [300,200,150] in carton [310,210,160] -> fits, void = 1 - 9e6/1.0416e7.
    r = dfx.pack_check([300, 200, 150], [310, 210, 160], mass_g=1500)
    assert r["fits"] is True and r["pass"] is True
    assert abs(r["void_fraction"] - (1.0 - 9.0e6 / 1.0416e7)) < 1e-4, r["void_fraction"]
    # dim weight = (1.0416e7 mm^3 / 1000 -> cm^3) / 5000 = 2.0832 kg; it dominates
    # the 1.5 kg actual mass, so it is billable.
    assert abs(r["dim_weight_kg"] - 2.0832) < 1e-3, r["dim_weight_kg"]
    assert abs(r["actual_mass_kg"] - 1.5) < 1e-9
    assert abs(r["billable_weight_kg"] - 2.0832) < 1e-3, r["billable_weight_kg"]


def test_pack_oversized_part_does_not_fit():
    # part [400,200,150] is longer than the carton's longest dim (310) even after
    # reorientation -> fits false, pass false, void_fraction None.
    r = dfx.pack_check([400, 200, 150], [310, 210, 160], mass_g=1500)
    assert r["fits"] is False and r["pass"] is False
    assert r["void_fraction"] is None
    # a heavy part flips billable weight back to actual mass.
    heavy = dfx.pack_check([300, 200, 150], [310, 210, 160], mass_g=5000)
    assert abs(heavy["billable_weight_kg"] - 5.0) < 1e-9, heavy["billable_weight_kg"]
    # a degenerate carton (zero dim) must raise, never divide-by-zero silently.
    try:
        dfx.pack_check([10, 10, 10], [0, 100, 100], mass_g=100)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for a zero carton dimension")


# --- runner -------------------------------------------------------------------

def _raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except ValueError as e:
        return str(e)
    raise AssertionError("expected ValueError")


def test_draft_is_a_moulding_rule():
    faces = [{"name": f"side_{i}", "draft_deg": 0.0, "wall_mm": 5.0} for i in range(4)]
    for process in ("cnc", "sheet", "fdm", "sla", "sls"):
        r = dfx.dfm_check(faces, process=process)
        assert r["pass"] and r["findings"] == [], (process, r)
    # a pass that graded nothing is no pass
    assert "wall_mm" in _raises(dfx.dfm_check, [{"name": "a", "draft_deg": -3.0}], process="cnc")
    # and a casting's wall depends on the alloy and the sand: it must be given
    assert "min_wall_mm" in _raises(dfx.dfm_check, faces, process="casting")
    assert len(dfx.dfm_check(faces, process="casting", min_wall_mm=4.0)["draft_violations"]) == 4


def test_nonsense_inputs_are_refused():
    assert "theoretical minimum" in _raises(dfx.dfa_check, 2, unique_part_count=10)
    _raises(dfx.pack_check, [-10, 20, 30], [100, 100, 100], 50)
    assert "rotary" in _raises(machine_elements.seal_check, 3.53, 2.75, 4.75, application="rotary")
    _raises(machine_elements.seal_check, 3.53, 0.0, 4.75)
    # +0.1/+0.1 is a zero-width band; the caller meant +-0.1
    assert "tol=" in _raises(tolerance.stackup, [{"nominal": 10, "plus": 0.1, "minus": 0.1}])
    # a misspelt or doubled tolerance is not an exact dimension
    assert "tolerance" in _raises(tolerance.stackup, [{"nominal": 10, "tolerance": 0.1}])
    _raises(tolerance.stackup, [{"nominal": 10, "tol": 0.5, "plus": 0.1}])
    assert tolerance.stackup([{"nominal": 10, "tol": 0}])["worstcase"]["spread"] == 0.0


def test_a_limit_that_is_no_number_passes_nothing():
    nan = float("nan")
    thin = [{"name": "a", "draft_deg": 0.1, "wall_mm": 0.3}]
    assert dfx.dfm_check(thin)["pass"] is False
    for bad, words in (({"min_wall_mm": nan}, "min_wall_mm"), ({"min_draft_deg": nan}, "min_draft_deg"), ({"min_wall_mm": -1.0}, "min_wall_mm"),
                       ({"faces": [{"name": "a", "draft_deg": nan, "wall_mm": 2.0}]}, "a: draft_deg"),
                       ({"faces": [{"name": "a", "draft_deg": 2.0, "wall_mm": nan}]}, "a: wall_mm")):
        assert words in _raises(dfx.dfm_check, **{"faces": thin, **bad})
    ok = [{"name": "a", "draft_deg": 2.0, "wall_mm": 0.3}]
    assert dfx.dfm_check(ok, min_wall_mm=0)["pass"] is True             # 0 is no limit
    assert "0.0008" in _raises(dfx.dfm_check, ok, min_wall_mm=0.0008)   # 0.8 mm in metres
    assert dfx.dfm_check(ok, min_wall_mm=0.01)["pass"] is True

    def sheet(bend=(), **kw):
        return dfx.dfm_check([], process="sheet", sheet={"thickness_mm": 2, "material": "Steel-A36", "bends": [
            {"id": "b1", "angle_deg": 90, "inner_radius_mm": 2, "outer_length_mm": 25, **dict(bend)}], **kw})
    assert sheet()["pass"] is True
    for t in (0.002, 0.012):                                # 2 and 12 mm in metres
        r = sheet(thickness_mm=t)
        assert r["pass"] is False and r["sheet"]["findings"][0]["code"] == "thickness_unit", r
    assert sheet(thickness_mm=0.1)["pass"] is True
    short = {"bend": {"outer_length_mm": 5}}
    assert sheet(**short)["pass"] is False and sheet(**short, min_flange_t=0, hole_to_bend_t=0)["pass"] is True     # rule off
    for bad in ({"thickness_mm": nan}, {"thickness_mm": 0}, {"min_flange_t": nan}, {"bend": {"inner_radius_mm": nan}},
                {"bend": {"outer_length_mm": nan}}, {"bend": {"angle_deg": -90}}):
        _raises(sheet, **bad)


def test_symmetry_is_a_fraction():
    for bad in (40, -5, float("nan")):
        assert "percent" in _raises(dfx.dfa_check, 10, 4, symmetric_fraction=bad)
    assert dfx.dfa_check(10, 4, symmetric_fraction=1.0)["symmetry_score"] == 1.0


def test_billet_is_what_is_bought():
    # Ti-6Al-4V tub, 48.992 cm3 from a 458.304 cm3 billet at 4.43 g/cm3 and $30/kg
    kw = {"material": "Ti-6Al-4V", "process": "cnc", "density_kg_m3": 4430.0, "price_usd_kg": 30.0}
    r = cost.cost_estimate(48992.0, stock_volume_mm3=458304.0, **kw)
    assert abs(r["material_cost"] - 458.304 * 4.43e-3 * 30.0) < 0.01, r
    # leaving it out is allowed and said
    assert any("stock_volume_mm3" in w for w in cost.cost_estimate(48992.0, **kw)["warnings"])
    _raises(cost.cost_estimate, 48992.0, stock_volume_mm3=40000.0, **kw)


def test_units_a_screen_cannot_take():
    # 1500 g in a box of 0.012 mm3: metres; a solid lead brick is 11340 kg/m3 and stands
    slip = dfx.pack_check([0.4, 0.2, 0.15], [310, 210, 160], mass_g=1500)
    assert slip["pass"] is False and slip["valid_range_ok"] is False and "denser" in slip["warnings"][0], slip
    lead = dfx.pack_check([200, 100, 50], [310, 210, 160], mass_g=11340)
    assert lead["pass"] is True and lead["valid_range_ok"] is True and lead["warnings"] == [], lead
    inches = dfx.pack_check([200, 100, 50], [310, 210, 160], mass_g=500, dim_factor=139)
    assert inches["valid_range_ok"] is False and "dim_factor" in inches["warnings"][0], inches
    assert dfx.pack_check([200, 100, 50], [310, 210, 160], mass_g=500, dim_factor=7000)["valid_range_ok"] is True
    huge = dfx.pack_check([200, 100, 50], [300000, 210000, 160000], mass_g=500)
    assert huge["pass"] is False and "container" in huge["warnings"][0], huge
    light = dfx.pack_check([250, 180, 140], [300, 200, 150], mass_g=30)
    assert light["pass"] is True and "not kg" in light["warnings"][0], light
    assert "mass_g" in _raises(dfx.pack_check, [200, 100, 50], [310, 210, 160], mass_g=float("nan"))
    assert "dim_factor" in _raises(dfx.pack_check, [200, 100, 50], [310, 210, 160], mass_g=500, dim_factor=0)
    assert "scrap_fraction" in _raises(cost.cost_estimate, 48992.0, "AL6061-T6", scrap_fraction=10)
    assert "machine_rate_usd_hr" in _raises(cost.cost_estimate, 48992.0, "AL6061-T6", machine_rate_usd_hr=-60)
    assert any("billet" in w for w in cost.cost_estimate(49.0, "AL6061-T6", stock_volume_mm3=458304.0)["warnings"])
    # g/cm3 into kg/m3, and the reverse
    assert "density_kg_m3" in _raises(cost.cost_estimate, 48992.0, "Ti-6Al-4V", density_kg_m3=4.43)
    assert cost.cost_estimate(48992.0, "foam", density_kg_m3=30.0, price_usd_kg=5.0)["mass_kg"] > 0
    foam = cost.cost_estimate(48992.0, "foam", density_kg_m3=9.0, price_usd_kg=5.0)        # melamine foam, or a slip
    assert foam["valid_range_ok"] is None and "melamine" in foam["warnings"][0], foam
    assert dfx.pack_check([15000, 100, 50], [16150, 2590, 2900], mass_g=5e5)["valid_range_ok"] is True      # a 53 ft container
    assert "density_g_cc" in _raises(slicing.slice_estimate, 5400.0, [80, 10, 33], density_g_cc=1240)
    assert slicing.slice_estimate(5400.0, [80, 10, 33], density_g_cc=4.0)["mass_g"] == 21.6


def test_slice_inputs_of_one_print():
    ok = {"volume_mm3": 9626.0, "bbox_mm": [60, 40, 30], "area_mm2": 16168.0, "infill_fraction": 0.2}
    good = slicing.slice_estimate(**ok)
    assert good["valid_range_ok"] is True and good["warnings"] == [], good
    for bad, words in (({"volume_mm3": 9.626}, "not cm3"), ({"bbox_mm": [0.06, 0.04, 0.03]}, "bounding box"), ({"area_mm2": 161.68}, "enclose"),
                       ({"print_speed_mm_s": 3000}, "mm/min"), ({"nozzle_mm": 400}, "nozzle"), ({"layer_height_mm": 0.6}, "do not touch"),
                       ({"layer_height_mm": 2e-4}, "layers of")):
        r = slicing.slice_estimate(**{**ok, **bad})
        assert r["valid_range_ok"] is False and any(words in w for w in r["warnings"]), (bad, r)
    # a solid cube, a ball, one-wall vase, a fast printer and a pellet extruder are prints
    for real in ({"volume_mm3": 27000.0, "bbox_mm": [30, 30, 30], "area_mm2": 5400.0}, {"volume_mm3": 523.6, "bbox_mm": [10, 10, 10], "area_mm2": 314.16},
                 {"volume_mm3": 3200.0, "area_mm2": 16168.0}, {"print_speed_mm_s": 600}, {"nozzle_mm": 5, "layer_height_mm": 2}):
        r = slicing.slice_estimate(**{**ok, **real})
        assert r["valid_range_ok"] is True, (real, r)


def test_tolerance_in_micrometres():
    slip = [{"name": "a", "nominal": 20, "tol": 50}]
    for r in (tolerance.stackup(slip), tolerance.stackup(slip, method="montecarlo", samples=10), tolerance_cost.tolerance_cost_check(slip)):
        assert r["valid_range_ok"] is False and "um" in r["warnings"][0], r
    assert tolerance_cost.tolerance_cost_check(slip)["pass"] is False
    assert "um" in _raises(tolerance_cost.suggest_loosening, slip)
    assert "finite" in _raises(tolerance.stackup, [{"nominal": float("nan"), "tol": 0.1}])
    # a sand casting, a coating, an offset and a big weldment
    real = [{"nominal": 20, "tol": 5}, {"nominal": 0.02, "tol": 0.01}, {"nominal": 0, "tol": 6}, {"nominal": 4000, "tol": 16}]
    assert tolerance.stackup(real)["valid_range_ok"] is True
    # one that could leave nothing of the part, and those that could not; grout between a floor and a frame
    for n, t, ok in ((3, 5, False), (4, 4, False), (20, 10, False), (1, 1, True), (-15, 8, True), (100, 40, True)):
        assert tolerance.stackup([{"nominal": n, "tol": t}])["valid_range_ok"] is ok, (n, t)
    assert tolerance.stackup([{"nominal": 0.1, "plus": 0.2, "minus": 0}])["valid_range_ok"] is True
    assert tolerance.fit_class(0.02)["valid_range_ok"] is False
    assert tolerance.fit_class(0.2, "H6/h6")["valid_range_ok"] is True


def test_slice_estimate_against_a_slicer():
    # PrusaSlicer 2.7.2, stock profile, 20 % infill: (volume, area, bbox) -> grams, seconds
    for vol, area, box, grams, secs in (
            (64000.0, 9600.0, [40, 40, 40], 26.10, 5439),
            (5400.0, 3340.0, [80, 10, 33], 5.93, 2885)):
        r = slicing.slice_estimate(vol, box, infill_fraction=0.2, area_mm2=area)
        assert abs(r["filament_g"] / grams - 1) < 0.35, r
        assert abs(r["print_time_min"] * 60 / secs - 1) < 0.35, r
        assert r["warnings"] == []
    # without the area the shell is a guess, and the result says so
    r = slicing.slice_estimate(64000.0, [40, 40, 40], infill_fraction=0.2)
    assert r["band_pct"] == 100.0 and "area_mm2" in r["warnings"][0], r


def test_gcode_says_what_the_print_needs():
    moves = "\n".join([
        "M82", ";TYPE:Perimeter", "G1 X10 Y10 Z0.2", "G1 X20 Y10 E10", "G92 E0",
        ";TYPE:Support material", "G1 X30 Y10 E5", "G1 E3", "G1 X40 Y10", "G1 X{x} Y10 E7",
        "; filament used [mm] = 20", "; bed_shape = 0x0,200x0,200x200,0x200", "; max_print_height = 200"])
    r = slicing.parse_gcode_stats(moves.format(x=50))
    # 5 mm, then 4 mm more (a 2 mm retract is not extrusion), of 1.75 mm filament
    assert abs(r["support_cm3"] - 9 * 3.14159265 * 0.875 ** 2 / 1000) < 1e-3, r
    assert r["warnings"] == [] and r["printer"]["bed_mm"] == [200.0, 200.0], r
    assert "does not fit" in slicing.parse_gcode_stats(moves.format(x=350))["warnings"][0]
    log = "69 => Alert\nprint warning: Detected print stability issues:\n\nbody.stl\nLoose extrusions\n\n" \
          "Consider enabling supports.\n89 => Calculating\n"
    assert slicing.slicer_warnings(log) == [
        "Detected print stability issues: body.stl Loose extrusions Consider enabling supports."]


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
