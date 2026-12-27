"""Injection-molding screening toys — two-sided oracles for
ankusdrive.analysis.molding.

Pure-Python, no FreeCAD. Pins the one-term cooling solution against the hand
formula and its exact s^2 scaling, the spiral-flow fill check two-sided, and
the data-dependent fidelity labeling.

Run:  python3 tests/test_molding.py
"""
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import molding as mo  # noqa: E402


def test_cooling_hand_anchor_abs():
    # ABS defaults (melt 240, mold 60, eject 95, alpha 0.09), s = 2 mm:
    # t = s^2/(pi^2 a) * ln(8*180/(pi^2*35)) = 6.43 s — recomputed by hand here
    r = mo.molding_screen(2.0, material="ABS")
    expected = 4.0 / (math.pi ** 2 * 0.09) * math.log(
        8 * 180 / (math.pi ** 2 * 35))
    assert abs(r["cooling_time_s"] / expected - 1) < 1e-3, r["cooling_time_s"]
    assert r["fidelity"] == "exact" and r["band_pct"] is None, r


def test_cooling_scales_with_thickness_squared():
    # exact identity: t_cool ~ s^2 — doubling the wall quadruples the cooling
    thin = mo.molding_screen(1.5, material="ABS")
    thick = mo.molding_screen(3.0, material="ABS")
    assert abs(thick["cooling_time_s"] / thin["cooling_time_s"] - 4.0) < 1e-3


def test_cooling_monotone_in_eject_temperature():
    # ejecting hotter (riskier) must shorten the cooling time
    cold = mo.molding_screen(2.0, material="ABS", t_eject_c=80)
    hot = mo.molding_screen(2.0, material="ABS", t_eject_c=110)
    assert hot["cooling_time_s"] < cold["cooling_time_s"], (hot, cold)


def test_fill_check_two_sided():
    # 2 mm ABS wall (L/t limit 175): a 300 mm path fills (ratio 150)...
    ok = mo.molding_screen(2.0, material="ABS", flow_length_mm=300)
    assert ok["fill_ok"] is True and ok["flow_ratio"] == 150.0, ok
    assert ok["fidelity"] == "correlation" and ok["band_pct"] == 30.0, ok
    # ...a 400 mm path does not (ratio 200), and says so loudly
    short_shot = mo.molding_screen(2.0, material="ABS", flow_length_mm=400)
    assert short_shot["fill_ok"] is False and short_shot["warnings"], short_shot
    # cooling time itself is unchanged by the fill check (it stays exact)
    assert ok["cooling_time_s"] == mo.molding_screen(2.0, material="ABS")["cooling_time_s"]


def test_easy_flow_pp_outreaches_stiff_pc():
    # chart ordering identity: PP (L/t 280) fills a path PC (L/t 130) cannot
    path = 2.0 * 200  # ratio 200 in a 2 mm wall
    pp = mo.molding_screen(2.0, material="PP", flow_length_mm=path)
    pc = mo.molding_screen(2.0, material="PC", flow_length_mm=path)
    assert pp["fill_ok"] is True and pc["fill_ok"] is False, (pp, pc)


def test_explicit_properties_and_thick_wall_flag():
    # no material needed when everything is explicit
    r = mo.molding_screen(2.0, t_melt_c=240, t_mold_c=60, t_eject_c=95,
                          alpha_mm2_s=0.09)
    assert abs(r["cooling_time_s"] - mo.molding_screen(2.0, material="ABS")
               ["cooling_time_s"]) < 1e-9
    # a 6 mm wall is flagged as cycle-dominating; that is advice, and its time holds
    thick = mo.molding_screen(6.0, material="ABS")
    assert thick["valid_range_ok"] is True and "coring" in thick["warnings"][0], thick


def test_a_short_shot_is_a_verdict_and_not_a_doubt():
    r = mo.molding_screen(1.5, material="PA66", flow_length_mm=400)
    assert r["fill_ok"] is False and r["valid_range_ok"] is True and "short shot" in r["warnings"][0], r


def test_cooling_time_needs_a_melt_well_above_ejection():
    any_resin = dict(wall_thickness_mm=2.0, t_melt_c=240, t_mold_c=60, alpha_mm2_s=0.09)
    for kw, word in ((dict(wall_thickness_mm=2, material="ABS", t_melt_c=100), "not molten"),
                     (dict(wall_thickness_mm=2, material="PA66", t_melt_c=200), "not molten"),
                     (dict(wall_thickness_mm=2, material="ABS", t_eject_c=203), "Fahrenheit"),
                     (dict(wall_thickness_mm=2, material="HDPE", t_eject_c=176), "Fahrenheit"),
                     (dict(any_resin, t_eject_c=200), "one term"), (dict(any_resin, t_eject_c=230), "no cooling time")):
        r = mo.molding_screen(**kw)
        assert r["valid_range_ok"] is False and word in " ".join(r["warnings"]), (kw, r)
        assert r["cooling_time_s"] is None or r["cooling_time_s"] > 0, r
    assert mo.molding_screen(**any_resin, t_eject_c=230)["cooling_time_s"] is None
    # every resin as its card has it, a cool melt, a hot mould, a hot ejection
    for kw in (*(dict(material=k) for k in mo._POLYMERS), dict(material="ABS", t_melt_c=195), dict(material="PP", t_melt_c=190),
               dict(material="PA66", t_mold_c=120, t_eject_c=200), dict(material="PC", t_eject_c=150)):
        r = mo.molding_screen(wall_thickness_mm=2.0, **kw)
        assert r["valid_range_ok"] is True and not r["warnings"], (kw, r)


def test_cooling_time_of_a_film_keeps_its_digits():
    whole, film = (mo.molding_screen(s, material="ABS")["cooling_time_s"] for s in (2.0, 0.06))
    assert abs(whole / film / (2.0 / 0.06) ** 2 - 1) < 1e-4, (whole, film)


def test_input_validation():
    for bad in (
        lambda: mo.molding_screen(0, material="ABS"),
        lambda: mo.molding_screen(2.0, material="unobtanium"),
        lambda: mo.molding_screen(2.0),                          # no properties
        lambda: mo.molding_screen(2.0, material="ABS", t_eject_c=300),  # > melt
        lambda: mo.molding_screen(2.0, material="ABS", t_mold_c=100),   # > eject
        lambda: mo.molding_screen(2.0, material="ABS", flow_length_mm=0),
        lambda: mo.molding_screen(2.0, t_melt_c=240, t_mold_c=60, t_eject_c=95,
                                  alpha_mm2_s=0.09, flow_length_mm=100),  # no L/t
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- moldability DFx screen (issue #104) --------------------------------------
# thickness_screen (range / uniformity / sink), shrinkage_estimate (CTE-driven),
# and the moldability_screen combiner — all pure-Python, no FreeCAD.


def test_shrinkage_scales_linearly_with_alpha_and_dt():
    # S_linear = alpha * dT — exact linearity in both factors.
    base = mo.shrinkage_estimate(alpha_per_k=50e-6, t_solidify_c=100, t_ambient_c=20)
    twice_alpha = mo.shrinkage_estimate(alpha_per_k=100e-6, t_solidify_c=100, t_ambient_c=20)
    twice_dt = mo.shrinkage_estimate(alpha_per_k=50e-6, t_solidify_c=180, t_ambient_c=20)
    assert abs(twice_alpha["linear_shrinkage_pct"] / base["linear_shrinkage_pct"] - 2.0) < 1e-9
    assert abs(twice_dt["linear_shrinkage_pct"] / base["linear_shrinkage_pct"] - 2.0) < 1e-9
    # S_volumetric ~= 3*S_linear
    assert abs(base["volumetric_shrinkage_pct"] - 3 * base["linear_shrinkage_pct"]) < 1e-9


def test_cavity_scale_factor_inverts_shrink():
    # cavity_scale_factor * (1 - S_linear) ~= 1, by construction csf = 1/(1-S).
    r = mo.shrinkage_estimate(alpha_per_k=80e-6, t_solidify_c=120, t_ambient_c=23)
    S = r["linear_shrinkage_pct"] / 100.0
    assert abs(r["cavity_scale_factor"] * (1.0 - S) - 1.0) < 1e-6
    # predicted final dim shrinks: L_final = L*(1-S)
    d = mo.shrinkage_estimate(material="ABS", nominal_mm=100.0)
    assert d["predicted_final_mm"] < 100.0


def test_semicrystalline_underprediction_flag():
    # model_underpredicts fires for a semicrystalline resin (PP), not amorphous.
    pp = mo.shrinkage_estimate(material="PP")
    abs_ = mo.shrinkage_estimate(material="ABS")
    pc = mo.shrinkage_estimate(material="PC")
    assert pp["model_underpredicts"] is True and pp["escalate_to"] == "molding_fill_submit", pp
    assert abs_["model_underpredicts"] is False and abs_["escalate_to"] is None, abs_
    assert pc["model_underpredicts"] is False, pc
    # a published linear mold-shrinkage rides alongside the CTE estimate.
    assert pp["published_shrinkage_pct"] is not None, pp
    assert pp["fidelity"] == "correlation" and pp["band_pct"] == 50.0, pp


def test_thickness_uniformity_and_sink():
    # uniformity_ratio = max/min, exact.
    r = mo.thickness_screen(wall_samples=[2.0, 2.0, 4.0], nominal_mm=2.0, material="ABS")
    assert r["uniformity_ratio"] == 2.0, r
    # a uniform box in-band passes.
    uniform = mo.thickness_screen(wall_samples=[2.0, 2.05, 1.95, 2.0], material="ABS")
    assert uniform["pass"] is True and uniform["in_range"] is True, uniform
    # a thick lobe flags sink_risk and fails (6 mm > 1.5*2 mm, uniformity 3:1).
    lobe = mo.thickness_screen(wall_samples=[2.0, 2.0, 6.0], nominal_mm=2.0, material="ABS")
    assert lobe["sink_risk_samples"] == [6.0] and lobe["pass"] is False, lobe
    # cooling tied to the thickest wall (t_max=6) — matches molding_screen(6).
    assert lobe["cooling_time_s"] == mo.molding_screen(6.0, material="ABS")["cooling_time_s"]


def test_thickness_out_of_band_nominal():
    # an out-of-band nominal flags in_range=False (6 mm too thick for ABS).
    r = mo.thickness_screen(nominal_mm=6.0, material="ABS")
    assert r["in_range"] is False and r["pass"] is False, r
    # graceful fallback: unknown resin still screens against the global default band.
    g = mo.thickness_screen(nominal_mm=2.0, material="unobtanium")
    assert g["wall_band_source"] == "default" and g["in_range"] is True, g


def test_moldability_screen_combined():
    # combined pass true only when both sub-tests pass.
    good = mo.moldability_screen(wall_samples=[2.0, 2.05, 1.95], nominal_mm=2.0, material="ABS")
    assert good["pass"] is True, good
    # carries the house verdict shape.
    assert good["fidelity"] == "correlation" and good["band_pct"] == 50.0
    assert good["escalate_to"] == "molding_fill_submit"
    assert "thickness" in good and "shrinkage" in good and isinstance(good["warnings"], list)
    # thickness failure (thick lobe) sinks the combined pass.
    bad_wall = mo.moldability_screen(wall_samples=[2.0, 2.0, 6.0], nominal_mm=2.0, material="ABS")
    assert bad_wall["pass"] is False, bad_wall
    # a uniform in-band PP part is mouldable: that the CTE underpredicts its shrink is a
    # limit of the model, so a warning (it used to fail every PP, PE, PA and POM part)
    pp = mo.moldability_screen(wall_samples=[2.0, 2.0, 2.0], nominal_mm=2.0, material="PP")
    assert pp["pass"] is True and pp["shrinkage"]["model_underpredicts"], pp
    assert any("semicrystalline" in w for w in pp["warnings"]), pp


def test_cavity_is_cut_to_the_published_shrinkage():
    # A 100 mm HDPE part at 1.5-4 % handbook shrink: the CTE alone (0.7 %) would leave it
    # 2 mm small.
    r = mo.shrinkage_estimate(material="HDPE", nominal_mm=100.0)
    s = r["published_shrinkage_pct"] / 100.0
    assert 0.015 <= s <= 0.04, r
    assert abs(r["cavity_scale_factor"] - 1.0 / (1.0 - s)) < 1e-6, r
    assert abs(r["predicted_final_mm"] - 100.0 * (1.0 - s)) < 1e-3, r
    # your own CTE outranks the table
    own = mo.shrinkage_estimate(material="HDPE", alpha_per_k=1e-4)
    assert own["cavity_scale_basis"] == "cte", own


def test_moldability_input_validation():
    for bad in (
        lambda: mo.thickness_screen(),                                  # no samples/nominal
        lambda: mo.thickness_screen(wall_samples=[2.0, -1.0]),          # bad sample
        lambda: mo.shrinkage_estimate(t_solidify_c=100),               # no alpha resolvable
        lambda: mo.shrinkage_estimate(alpha_per_k=80e-6, t_solidify_c=10, t_ambient_c=23),  # dT<=0
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


def test_screen_disowns_unit_slips():
    ok = dict(wall_thickness_mm=2.0, material="ABS")
    for kw in (ok, dict(ok, t_melt_c=300.0), dict(ok, wall_thickness_mm=0.3), dict(ok, alpha_mm2_s=0.12), dict(ok, flow_length_mm=200.0)):
        assert mo.molding_screen(**kw)["valid_range_ok"] is True, (kw, mo.molding_screen(**kw)["warnings"])
    for kw, word in ((dict(ok, t_melt_c=513.0), "kelvin"), (dict(ok, wall_thickness_mm=0.002), "wall_thickness_mm"),
                     (dict(ok, alpha_mm2_s=9e-8), "alpha_mm2_s"), (dict(ok, flow_length_mm=0.4), "flow_length_mm")):
        out = mo.molding_screen(**kw)
        assert out["valid_range_ok"] is False and word in " ".join(out["warnings"]), (kw, out)


def test_moldability_refuses_and_disowns():
    ok = dict(nominal_mm=2.0, material="ABS")
    for kw in (ok, dict(ok, alpha_per_k=1.0e-4), dict(ok, t_solidify_c=120.0)):
        out = mo.moldability_screen(**kw)
        assert out["valid_range_ok"] is True and out["pass"] is True, (kw, out)
    for kw, word in ((dict(ok, t_solidify_c=368.0), "t_solidify_c"), (dict(ok, alpha_per_k=9e-6), "alpha_per_k")):
        out = mo.moldability_screen(**kw)
        assert out["valid_range_ok"] is False and out["pass"] is False and word in " ".join(out["warnings"]), (kw, out)
    try:
        mo.moldability_screen(nominal_mm=2.0, material="ABS", alpha_per_k=90.0)
    except ValueError as e:
        assert "alpha_per_k" in str(e)
    else:
        raise AssertionError("90 per kelvin was let through")


def test_screens_refuse_what_is_no_number():
    nan = float("nan")
    for bad in (dict(t_ambient_c=nan), dict(t_solidify_c=nan), dict(warn_ratio=nan), dict(fail_ratio=0.0), dict(sink_factor=-1.5), dict(t_ambient_c=-300.0)):
        try:
            mo.moldability_screen(**{"nominal_mm": 2.0, "material": "ABS", **bad})
        except ValueError:
            continue
        raise AssertionError(f"{bad} was let through")
    for mold, ok in ((-20.0, True), (-196.0, False)):                             # chilled glycol, liquid nitrogen
        out = mo.molding_screen(wall_thickness_mm=2.0, material="ABS", t_mold_c=mold)
        assert out["valid_range_ok"] is ok and ok != ("t_mold_c" in " ".join(out["warnings"])), out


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
