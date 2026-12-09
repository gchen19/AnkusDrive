"""The scheduled paid-eval summary (#517) goes red only for a crash, a real drop, a
must-pass miss or the spend cap.

`scripts/paid_eval_report.py` is the only gate on `.github/workflows/paid-evals.yml`:
the workflow ignores the harnesses' own exit codes. So it must fail when an expected
report is missing, fail on a drop past the margin, fail on any miss in tool
selection's `controls`, fail when the spend cap stopped a suite, and stay green for
noise, a missing baseline, a new model, or a panel that changed. Fixtures are shaped
like the real reports each harness writes; the margin tests run on the committed
baseline numbers, so a change to those numbers or margins shows up here.

Stdlib only. No FreeCAD, no API key, no network.

Run:  python3 tests/test_paid_eval_report.py
"""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import traceback

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import paid_eval_report as per  # noqa: E402

H = "claude-haiku-5-5"
USAGE = {"in_tokens": 10_000, "out_tokens": 2_000, "cache_read": 0, "cache_write": 0}


def layer_a(correct=9, total=10, grader="judge"):
    results = [{"shape": f"s{i}", "grade": {"pass": i < correct + 1},
                "judge": {"status": "graded", "pass": i < correct, "cached": False,
                          "usage": USAGE},
                "pass": i < correct} for i in range(total)]
    return {"model": H, "grader": grader, "judge_model": "claude-opus-5-5",
            "total": total, "correct": correct, "accuracy": correct / total,
            "results": results, "usage": USAGE, "cost_usd": 0.002}


def layer_b(correct=6, total=7):
    return {"model": H, "total": total, "correct": correct, "accuracy": correct / total,
            "results": [], "cost_usd": 0.001}


def layer_c(correct=9, total=10):
    return {"model": H, "total": total, "correct": correct, "accuracy": correct / total,
            "false_positives": 1, "false_negatives": 0, "rows": [], "cost_usd": 0.001}


def layer_d(passes=(5, 5, 4, 3)):
    cells = {f"{H}/t{i}": {"pass": p, "n": 5, "rate": p / 5, "avg_cost": 0.01, "tier": i}
             for i, p in enumerate(passes)}
    return {"trials": 5, "models": [H], "cells": cells, "failures": []}


def tool_sel(passed=55, n=63):
    return {"model": H, "toolsets": "bundle", "n": n, "accuracy": passed / n,
            "outcomes": {"pass": passed, "wrong": n - passed},
            "billed_this_run_usd": 0.09, "cache_savings_usd": 0.2}


def m2(passes=((5, 5), (4, 3)), trials=5, neg=True):
    rows = []
    for toy, (pp, ps) in zip(("peg", "twopin"), passes):
        rows.append({"toy": toy, "condition": "partition", "trials": trials, "passed": pp,
                     "built": trials, "pass_rate": pp / trials, "mean_cost_usd": 0.01})
        rows.append({"toy": toy, "condition": "single", "trials": trials, "passed": ps,
                     "built": trials, "pass_rate": ps / trials, "mean_cost_usd": 0.01})
    if neg:  # a negative-control row must never count toward the agents' pass rate
        rows.append({"toy": "peg", "condition": "neg/oversize", "trials": 3, "built": 3,
                     "caught": 3, "caught_rate": 1.0, "mean_cost_usd": 0.01})
    return {"model": H, "trials": trials, "rows": rows, "total_cost_usd": 0.2}


def scenarios(passes=(5, 4, 3, 5, 5, 2), toolsets="bundle"):
    ids = ("plate", "flange", "bracket", "box", "drawing", "fem")[:len(passes)]
    cells = {f"{H}/{sid}": {"pass": p, "n": 5, "rate": p / 5, "avg_turns": 12.0, "avg_cost": 0.004}
             for sid, p in zip(ids, passes)}
    return {"suite": "scenarios", "trials": 5, "models": [H], "toolsets": toolsets,
            "panel": f"toolsets={toolsets};scenarios=" + ",".join(sorted(ids)),
            "cells": cells, "failures": []}


ALL = {"layer_a": layer_a(), "layer_b": layer_b(), "layer_c": layer_c(),
       "layer_d": layer_d(), "scenarios": scenarios(), "tool_selection": tool_sel(), "m2": m2()}


def _run(reports, baseline=None, expect=None):
    with tempfile.TemporaryDirectory() as td:
        d = pathlib.Path(td)
        for suite, rep in reports.items():
            (d / per.SUITES[suite][0]).write_text(json.dumps(rep), encoding="utf-8")
        (d / "baseline.json").write_text(json.dumps(baseline or {}), encoding="utf-8")
        out = d / "out.json"
        summary = d / "summary.md"
        with contextlib.redirect_stdout(io.StringIO()):
            code = per.main([str(d), "--baseline", str(d / "baseline.json"),
                             "--expect", ",".join(expect or per.SUITES),
                             "--summary", str(summary), "--out", str(out)])
        return code, json.loads(out.read_text(encoding="utf-8")), summary.read_text(encoding="utf-8")


def _baseline_from(reports):
    _, out, _ = _run(reports)
    return {"margin": 0.15, "suites": out["baseline_candidate"]}


def test_first_run_no_baseline_is_green_and_offers_one():
    code, out, md = _run(ALL)
    assert code == 0, md
    assert {r["status"] for r in out["rows"]} == {"no_baseline"}
    cand = out["baseline_candidate"]
    assert set(cand) == set(per.SUITES)
    assert cand["layer_a"][H] == {"rate": 0.9, "n": 10}
    assert "Baseline from this run" in md and "none yet" in md


def test_rates_and_costs_are_read_from_each_report_shape():
    _, out, md = _run(ALL)
    rows = {r["suite"]: r for r in out["rows"]}
    assert (rows["layer_d"]["passed"], rows["layer_d"]["n"]) == (17, 20)
    assert abs(rows["layer_d"]["cost_usd"] - 0.2) < 1e-9
    assert (rows["tool_selection"]["passed"], rows["tool_selection"]["n"]) == (55, 63)
    assert (rows["scenarios"]["passed"], rows["scenarios"]["n"]) == (24, 30), rows["scenarios"]
    assert abs(rows["scenarios"]["cost_usd"] - 0.12) < 1e-9
    assert "fem 2/5" in rows["scenarios"]["extra"] and "bundle surface" in rows["scenarios"]["extra"]
    # M2 pools agent rows only; the neg/ row's 3 trials are not in n
    assert (rows["m2"]["passed"], rows["m2"]["n"]) == (17, 20), rows["m2"]
    assert "partition 9/10" in rows["m2"]["extra"] and "single 8/10" in rows["m2"]["extra"]
    # Layer A adds what its judge billed (10 fresh Opus verdicts) to its own cost
    judge = 10 * per.cost_of(USAGE, "claude-opus-5-5")
    assert abs(rows["layer_a"]["cost_usd"] - (0.002 + judge)) < 1e-9
    assert "Billed this run" in md


def test_cached_judge_verdicts_cost_nothing():
    rep = layer_a()
    for r in rep["results"]:
        r["judge"]["cached"] = True
    _, out, _ = _run({"layer_a": rep}, expect=["layer_a"])
    assert out["rows"][0]["cost_usd"] == 0.002


def test_missing_report_fails():
    reports = {k: v for k, v in ALL.items() if k != "m2"}
    code, out, md = _run(reports)
    assert code == 1 and out["missing"] == ["m2"]
    assert "left no report" in md


def test_unselected_suite_is_not_missing():
    code, out, _ = _run({"m2": m2()}, expect=["m2"])
    assert code == 0 and out["missing"] == []


def test_drop_past_margin_fails():
    base = _baseline_from({"tool_selection": tool_sel(60, 63)})
    code, out, md = _run({"tool_selection": tool_sel(45, 63)}, base, ["tool_selection"])
    assert code == 1, out
    assert out["rows"][0]["status"] == "regressed" and "REGRESSED" in md


def test_drop_within_margin_passes():
    base = _baseline_from({"tool_selection": tool_sel(60, 63)})
    code, out, _ = _run({"tool_selection": tool_sel(54, 63)}, base, ["tool_selection"])
    assert code == 0 and out["rows"][0]["status"] == "ok"


def test_improvement_passes():
    base = _baseline_from({"layer_c": layer_c(7, 10)})
    code, out, _ = _run({"layer_c": layer_c(10, 10)}, base, ["layer_c"])
    assert code == 0 and out["rows"][0]["status"] == "ok"


def test_small_suite_gets_noise_allowance():
    # Layer B: 7 pairs, baseline 6/7. One item is 14 points; 2 x SE is about 26.
    base = _baseline_from({"layer_b": layer_b(6, 7)})
    assert per.allowed_drop(base["suites"]["layer_b"][H], 0.15) > 0.25
    code, _, _ = _run({"layer_b": layer_b(5, 7)}, base, ["layer_b"])
    assert code == 0, "one item lost on a 7-item suite is noise"
    code, _, _ = _run({"layer_b": layer_b(3, 7)}, base, ["layer_b"])
    assert code == 1, "three items lost is a regression"


def test_per_entry_margin_overrides_default():
    base = _baseline_from({"tool_selection": tool_sel(60, 63)})
    base["suites"]["tool_selection"][H]["margin"] = 0.30
    code, _, _ = _run({"tool_selection": tool_sel(45, 63)}, base, ["tool_selection"])
    assert code == 0


def test_another_model_is_not_compared():
    base = _baseline_from({"layer_c": layer_c(10, 10)})
    rep = layer_c(2, 10)
    rep["model"] = "claude-sonnet-5-5"
    code, out, _ = _run({"layer_c": rep}, base, ["layer_c"])
    assert code == 0 and out["rows"][0]["status"] == "no_baseline"


def test_changed_m2_panel_is_not_compared():
    base = _baseline_from({"m2": m2()})
    code, out, md = _run({"m2": m2(((0, 0), (0, 0)), trials=3)}, base, ["m2"])
    assert code == 0 and out["rows"][0]["status"] == "panel_changed"
    assert "other panel" in md
    code, out, _ = _run({"m2": m2(((1, 0), (0, 0)))}, base, ["m2"])
    assert code == 1 and out["rows"][0]["status"] == "regressed"


def test_m2_by_toy_table_skips_negatives():
    _, _, md = _run({"m2": m2()}, expect=["m2"])
    assert "| twopin | single | 3/5 |" in md
    assert "neg/oversize" not in md


def test_unknown_suite_is_an_error():
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            per.main([".", "--expect", "layer_z"])
        except SystemExit as e:
            assert e.code == 2
            return
    raise AssertionError("an unknown suite name must not pass silently")


def test_committed_baseline_parses():
    data = json.loads((REPO / "tests" / "paid_eval_baseline.json").read_text(encoding="utf-8"))
    assert isinstance(data.get("suites"), dict) and 0 < data["margin"] < 1
    for suite, models in data["suites"].items():
        assert suite in per.SUITES, suite
        for model, entry in models.items():
            assert model.startswith("claude-") and 0 <= entry["rate"] <= 1 and entry["n"] > 0


# --- the gate arithmetic on the COMMITTED baseline numbers ----------------------------

COMMITTED = json.loads((REPO / "tests" / "paid_eval_baseline.json").read_text(encoding="utf-8"))
TS_PANEL = "toolsets=bundle;loading=eager"


def _row(suite, rate, n, model=H, **extra):
    """A metric row as extract() makes it, at an exact rate (not only k/n)."""
    row = {"suite": suite, "model": model, "rate": rate, "n": n,
           "passed": round(rate * n), "cost_usd": 0.0, **extra}
    if suite == "tool_selection":
        row.setdefault("panel", TS_PANEL)
        row.setdefault("clusters", {"controls": {"pass": 4, "n": 4}})   # controls all pass
    if suite == "m2":
        row.setdefault("panel", COMMITTED["suites"]["m2"][H]["panel"])
    return row


def _status(suite, rate, n, baseline=COMMITTED, **extra):
    return per.compare(_row(suite, rate, n, **extra), baseline)["status"]


def test_committed_tool_selection_fails_at_90_percent():
    # 0.968 on 63 cases. The flat 0.15 margin let it fall to ~0.82 (eight more
    # misses) before going red; at 0.05 four more misses are red, two are not.
    assert COMMITTED["suites"]["tool_selection"][H]["rate"] == 0.9683
    assert _status("tool_selection", 0.90, 63) == "regressed"
    assert _status("tool_selection", 57 / 63, 63) == "regressed"
    assert _status("tool_selection", 59 / 63, 63) == "ok"
    allowed = per.compare(_row("tool_selection", 0.95, 63), COMMITTED)["allowed"]
    assert abs(allowed - 0.05) < 1e-9, allowed
    # the same 0.90 under the old flat margin was green: this is the tightening
    old = {**COMMITTED, "suite_margins": {}}
    assert _status("tool_selection", 0.90, 63, old) == "ok"


def test_committed_m2_margin_is_set_by_its_noise_term():
    # 0.90 over 90 trials: 2 x SE = 6.3 points, above the 5-point margin.
    allowed = per.compare(_row("m2", 0.9, 90), COMMITTED)["allowed"]
    assert abs(allowed - 2 * (0.9 * 0.1 / 90) ** 0.5) < 1e-9
    assert _status("m2", 0.85, 90) == "ok"
    assert _status("m2", 0.80, 90) == "regressed"


def test_committed_vision_layers_and_layer_d_keep_the_wide_allowance():
    # Layer A, 0.7 on 10 shapes: 2 x SE = 29 points, as before this change.
    assert _status("layer_a", 0.5, 10) == "ok"
    assert _status("layer_a", 0.4, 10) == "regressed"
    assert _status("layer_b", 2 / 7, 7) == "regressed" and _status("layer_b", 3 / 7, 7) == "ok"
    # Layer D sits at 1.0 on 20 runs: three misses are inside the 0.15 margin, four are not.
    assert _status("layer_d", 0.85, 20) == "ok"
    assert _status("layer_d", 0.80, 20) == "regressed"


def test_se_is_taken_at_the_runs_size_and_never_zero():
    base = COMMITTED["suites"]["tool_selection"][H]
    # three trials a case (189 items): the noise term shrinks below the margin
    assert per.allowed_drop(base, 0.05, 189) == 0.05
    assert _status("tool_selection", 0.92, 189) == "ok"
    assert _status("tool_selection", 0.91, 189) == "regressed"
    # a 20-case subset is noisier, so it is allowed more
    assert per.allowed_drop(base, 0.05, 20) > 0.07
    # a 100% baseline is clipped to 1 - 0.5/n, so its noise term is not zero
    d = COMMITTED["suites"]["layer_d"][H]
    assert d["rate"] == 1.0 and per.allowed_drop(d, 0.0, 20) > 0.05


def test_margin_precedence_entry_then_suite_then_default():
    base = {"rate": 0.9, "n": 1000}
    cfg = {"margin": 0.15, "suite_margins": {"m2": 0.05}}
    assert per.margin_for("m2", base, cfg) == 0.05
    assert per.margin_for("layer_a", base, cfg) == 0.15
    assert per.margin_for("m2", {**base, "margin": 0.2}, cfg) == 0.2
    assert per.margin_for("m2", base, {}) == per.DEFAULT_MARGIN


# --- must-pass controls ---------------------------------------------------------------

def tool_sel_clusters(control_miss=None, passed_other=59, toolsets="bundle", controls=True):
    """A tool-selection report with per-cluster counts and per-case outcomes: four
    controls (all pass unless ``control_miss`` names the tool picked for ctl_gear)
    and 59 other cases of which ``passed_other`` pass."""
    cases = []
    if controls:
        for cid, tool in (("ctl_newdoc", "new_document"), ("ctl_step", "export_shape"),
                          ("ctl_gear", "add_gear"), ("ctl_bearing", "bearing_life")):
            picked = control_miss if (control_miss and cid == "ctl_gear") else tool
            cases.append({"id": cid, "cluster": "controls", "accept": [tool], "picked": picked,
                          "outcome": "pass" if picked == tool else "wrong"})
    for i in range(59):
        ok = i < passed_other
        cases.append({"id": f"m{i}", "cluster": "modal", "accept": ["beam_modal"],
                      "picked": "beam_modal" if ok else "fem_modal",
                      "outcome": "pass" if ok else "wrong"})
    per_cluster = {}
    for c in cases:
        v = per_cluster.setdefault(c["cluster"], {"n": 0, "pass": 0})
        v["n"] += 1
        v["pass"] += c["outcome"] == "pass"
    n = len(cases)
    passed = sum(c["outcome"] == "pass" for c in cases)
    return {"model": H, "toolsets": toolsets, "loading": "eager", "trials": 1, "n": n,
            "accuracy": passed / n, "outcomes": {"pass": passed, "wrong": n - passed},
            "per_cluster": per_cluster, "cases": cases,
            "billed_this_run_usd": 0.09, "cache_savings_usd": 0.2}


def test_a_controls_miss_fails_even_at_the_baseline_rate():
    # 61/63, exactly the committed rate, but one of the misses is a control.
    rep = tool_sel_clusters(control_miss="add_fastener", passed_other=58)
    assert rep["outcomes"]["pass"] == 61
    with tempfile.TemporaryDirectory() as td:
        bpath = pathlib.Path(td) / "b.json"
        bpath.write_text(json.dumps(COMMITTED), encoding="utf-8")
        d = pathlib.Path(td)
        (d / "tool_selection.json").write_text(json.dumps(rep), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = per.main([str(d), "--baseline", str(bpath), "--expect", "tool_selection",
                             "--out", str(d / "o.json")])
        out = json.loads((d / "o.json").read_text(encoding="utf-8"))
    row = out["rows"][0]
    assert code == 1 and row["status"] == "control_missed" and row["rate_status"] == "ok", row
    assert row["control_misses"] == ["controls 3/4 (ctl_gear -> add_fastener)"]


def test_a_controls_miss_fails_with_no_baseline_and_on_another_toolset():
    for kw in ({"toolsets": "all"},):
        rep = tool_sel_clusters(control_miss="add_fastener", **kw)
        code, out, md = _run({"tool_selection": rep}, COMMITTED, ["tool_selection"])
        assert code == 1 and "must-pass" in md and "ctl_gear -> add_fastener" in md, md
        assert out["rows"][0]["rate_status"] == "panel_changed"
    rep = tool_sel_clusters(control_miss="add_fastener")
    rep["model"] = "claude-sonnet-5-5"
    code, out, _ = _run({"tool_selection": rep}, COMMITTED, ["tool_selection"])
    assert code == 1 and out["rows"][0]["rate_status"] == "no_baseline"


def test_clean_controls_and_a_dropped_controls_cluster():
    code, out, _ = _run({"tool_selection": tool_sel_clusters()}, COMMITTED, ["tool_selection"])
    assert code == 0 and out["rows"][0]["status"] == "ok", out["rows"][0]
    # a corpus that lost its controls cluster must not switch the rule off quietly
    code, out, _ = _run({"tool_selection": tool_sel_clusters(controls=False)}, COMMITTED,
                        ["tool_selection"])
    assert code == 1 and "was not in the run" in out["rows"][0]["control_misses"][0]


def test_a_scenario_run_on_another_panel_is_not_compared():
    """A scenario baseline holds only for the same surface and the same scenarios: an
    `all`-surface run, or a run with a scenario added, is reported against no baseline
    rather than going red (or green) on a harder or easier panel."""
    base = _baseline_from({"scenarios": scenarios()})
    code, out, _ = _run({"scenarios": scenarios(passes=(1, 1, 1, 1, 1, 1))}, base, ["scenarios"])
    assert code == 1 and out["rows"][0]["status"] == "regressed", out["rows"]
    for other in (scenarios(passes=(1, 1, 1, 1, 1, 1), toolsets="all"), scenarios(passes=(1, 1, 1, 1, 1))):
        code, out, _ = _run({"scenarios": other}, base, ["scenarios"])
        assert code == 0 and out["rows"][0]["status"] == "panel_changed", out["rows"]


def test_an_all_toolsets_run_is_not_compared_to_the_bundle_baseline():
    code, out, _ = _run({"tool_selection": tool_sel_clusters(passed_other=40, toolsets="all")},
                        COMMITTED, ["tool_selection"])
    assert code == 0 and out["rows"][0]["status"] == "panel_changed"


def test_committed_must_pass_clusters_exist_in_the_corpus():
    sys.path.insert(0, str(REPO / "tests"))
    from tool_selection_cases import CASES, CLUSTERS
    for suite, clusters in COMMITTED["must_pass_clusters"].items():
        assert suite in per.SUITES, suite
        for c in clusters:
            assert c in CLUSTERS, f"must-pass cluster {c!r} is not in the corpus"
            assert sum(k["cluster"] == c for k in CASES) >= 2, c


# --- the spend cap's stub reports -----------------------------------------------------

def test_a_suite_the_spend_cap_stopped_fails_the_run():
    stub_mid = {"spend_capped": True, "stage": "stopped", "spent_usd": 5.04, "cap_usd": 5.0}
    stub_skip = {"spend_capped": True, "stage": "not_started", "spent_usd": 5.04, "cap_usd": 5.0}
    reports = {"tool_selection": tool_sel(), "layer_d": stub_mid, "m2": stub_skip}
    with tempfile.TemporaryDirectory() as td:
        d = pathlib.Path(td)
        for suite, rep in reports.items():
            (d / per.SUITES[suite][0]).write_text(json.dumps(rep), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            code = per.main([str(d), "--baseline", str(d / "none.json"),
                             "--expect", "tool_selection,layer_d,m2", "--spend-cap", "5",
                             "--out", str(d / "o.json")])
        out = json.loads((d / "o.json").read_text(encoding="utf-8"))
    md = buf.getvalue()
    assert code == 1 and out["missing"] == [] and len(out["capped"]) == 2
    assert "Layer D: agent drives the tools was stopped mid-suite" in md, md
    assert "M2: multi-agent partition vs single was not started" in md
    assert "Spend cap $5.00" in md and "$5.04" in md


def main():
    g = globals()
    tests = [(n, f) for n, f in sorted(g.items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS {name}")
        except Exception:
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"\n== {len(tests) - failed}/{len(tests)} passed ==")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
