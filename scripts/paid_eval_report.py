#!/usr/bin/env python3
"""Summarise and gate the scheduled paid eval run (#517).

``.github/workflows/paid-evals.yml`` runs the paid reliability layers (A-D), the
tool-selection eval and a fixed M2 panel, and copies each harness's report into
one directory under a fixed name (``SUITES`` below). This script reads them,
writes the pass rates and cost to the job summary, and decides the run's colour.

It fails (exit 1) for these reasons only:

* a suite that was expected to run left no report, so its harness crashed before
  grading anything;
* a suite was stopped, or never started, because the run reached its dollar cap
  (``orchestration/spend_cap.py``; the workflow writes a ``spend_capped`` stub in
  place of that suite's report);
* a suite's pass rate fell below its committed baseline by more than the allowed
  margin; and
* a case in a must-pass cluster missed (tool selection's ``controls``: requests so
  plain that a miss means the harness or the system prompt is broken, whatever the
  model and whether or not a baseline exists).

A harness's own accuracy bar (Layer A's 70% and so on) does not fail the run:
the workflow ignores harness exit codes, so a suite that is merely below its
historical bar is a number to read, and only a *drop* against the baseline is
red.

The allowed drop for a suite is ``max(margin, 2 * SE)``. SE is the binomial
standard error of a run of THIS run's size drawn at the baseline rate: the question
is whether this run's count is consistent with the committed rate, and its noise is
set by how many items this run graded (three tool-selection trials per case shrink
it, a subset widens it). The rate is clipped to ``[0.5/n, 1 - 0.5/n]`` first, so a
baseline at 100% (Layer D) still has a noise term instead of a zero one. Ten
shapes or seven diff pairs move 10-14 points per item, so the SE term keeps
ordinary sampling noise there from going red; on the 63-case tool-selection and
90-trial M2 suites it is a few points, so their margin decides.

The margin is, most specific first: the baseline entry's own ``margin``, the
suite's entry in ``suite_margins``, then the file's ``margin`` (0.15). Tool
selection and M2 carry 0.05: with the old flat 0.15, tool selection at 96.8% only
went red below ~82%, eight more misses than its baseline. The vision layers (A-C)
and Layer D keep the wide default, which their SE term exceeds anyway.

A suite with no baseline for the model that ran is reported and passes. The
summary ends with a baseline block, built from this run, that can be pasted into
that file once the numbers look right.

Stdlib plus ``orchestration/claude_models.py`` (itself dependency-free), so it
runs on a bare runner with no FreeCAD and no ``anthropic``.

Usage:
    python3 scripts/paid_eval_report.py REPORT_DIR \\
        [--baseline tests/paid_eval_baseline.json] [--expect layer_a,m2,...] \\
        [--summary "$GITHUB_STEP_SUMMARY"] [--out combined.json] [--spend-cap 5]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from orchestration.claude_models import PRICING, cost_of  # noqa: E402

# suite key -> (file the workflow copies the harness report to, display name)
SUITES = {
    "layer_a": ("layer_a.json", "Layer A: shape classification"),
    "layer_b": ("layer_b.json", "Layer B: diff detection"),
    "layer_c": ("layer_c.json", "Layer C: spec match/violate"),
    "layer_d": ("layer_d.json", "Layer D: agent drives the tools"),
    "scenarios": ("scenarios.json", "Scenario panel: harder parts, real tools"),
    "tool_selection": ("tool_selection.json", "Tool selection"),
    "m2": ("m2.json", "M2: multi-agent partition vs single"),
}
DEFAULT_MARGIN = 0.15

# Suites whose rate is only comparable to a baseline taken on the same panel, and
# the panel a baseline entry recorded before panels were stored is taken to be.
# Tool selection under every toolset family (`all`) is a harder test than
# `bundle`, so an `all` run is reported against no baseline rather than going red.
# A scenario run on another surface or another set of scenarios is another panel too.
PANEL_DEFAULTS = {"m2": None, "tool_selection": "toolsets=bundle;loading=eager", "scenarios": None}


# --- per-suite extraction -----------------------------------------------------

def _judge_cost(report: dict) -> float:
    """What Layer A's judge calls billed this run (cached verdicts cost nothing)."""
    judge = report.get("judge_model")
    if not judge or judge not in PRICING:
        return 0.0
    total = 0.0
    for r in report.get("results", []):
        v = r.get("judge") or {}
        if v.get("usage") and not v.get("cached"):
            total += cost_of(v["usage"], judge)
    return total


def _simple(report: dict) -> dict:
    """Layers A/B/C: ``correct`` of ``total``, one model."""
    return {"model": report.get("model"), "passed": report.get("correct", 0),
            "n": report.get("total", 0), "cost_usd": report.get("cost_usd")}


def extract(suite: str, report: dict) -> list[dict]:
    """One metric row per (suite, model): model, passed, n, rate, cost_usd, extra."""
    if suite in ("layer_a", "layer_b", "layer_c"):
        row = _simple(report)
        if suite == "layer_a":
            jc = _judge_cost(report)
            if jc:
                row["cost_usd"] = (row["cost_usd"] or 0.0) + jc
            row["extra"] = f"grader={report.get('grader', 'keyword')}"
            if report.get("grader") in ("judge", "both"):
                kw = sum(1 for r in report.get("results", []) if r.get("grade", {}).get("pass"))
                row["extra"] += f", keyword {kw}/{row['n']}, judge {report.get('judge_model')}"
        if suite == "layer_c":
            row["extra"] = (f"false pass {report.get('false_positives', 0)}, "
                            f"false reject {report.get('false_negatives', 0)}")
        rows = [row]
    elif suite == "layer_d":
        rows = []
        for model in report.get("models", []):
            cells = [c for k, c in report.get("cells", {}).items() if k.startswith(model + "/")]
            rows.append({"model": model, "passed": sum(c["pass"] for c in cells),
                         "n": sum(c["n"] for c in cells),
                         "cost_usd": sum(c.get("avg_cost", 0.0) * c["n"] for c in cells),
                         "extra": f"{report.get('trials')} trials x {len(cells)} tasks"})
    elif suite == "scenarios":
        rows = []
        for model in report.get("models", []):
            cells = {k.split("/", 1)[1]: c for k, c in report.get("cells", {}).items()
                     if k.startswith(model + "/")}
            per_sc = ", ".join(f"{sid} {c['pass']}/{c['n']}" for sid, c in cells.items())
            rows.append({"model": model, "passed": sum(c["pass"] for c in cells.values()),
                         "n": sum(c["n"] for c in cells.values()),
                         "cost_usd": sum(c.get("avg_cost", 0.0) * c["n"] for c in cells.values()),
                         "panel": report.get("panel"),
                         "extra": f"{report.get('toolsets')} surface, {report.get('trials')} trials: {per_sc}"})
    elif suite == "tool_selection":
        oc = report.get("outcomes", {})
        trials = report.get("trials", 1)
        rows = [{"model": report.get("model"), "passed": oc.get("pass", 0),
                 "n": report.get("n", 0), "cost_usd": report.get("billed_this_run_usd"),
                 "panel": tool_selection_panel(report),
                 "clusters": {c: {"pass": v.get("pass", 0), "n": v.get("n", 0)}
                              for c, v in (report.get("per_cluster") or {}).items()},
                 "misses": [{"id": c.get("id"), "cluster": c.get("cluster"),
                             "picked": c.get("picked"), "outcome": c.get("outcome")}
                            for c in report.get("cases") or [] if c.get("outcome") != "pass"],
                 "extra": f"toolsets={report.get('toolsets')}, {trials} trial(s)/case, "
                          f"saved ${report.get('cache_savings_usd', 0):.2f} by caching"}]
    elif suite == "m2":
        # Negative-control rows ("neg/...") measure the gate, not the agents.
        agent_rows = [r for r in report.get("rows", []) if "passed" in r]
        rows = [{"model": report.get("model"),
                 "passed": sum(r["passed"] for r in agent_rows),
                 "n": sum(r["trials"] for r in agent_rows),
                 "cost_usd": report.get("total_cost_usd"),
                 "panel": m2_panel(report),
                 "extra": _m2_conditions(agent_rows)}]
    else:
        raise KeyError(suite)
    for r in rows:
        r["suite"] = suite
        r["rate"] = r["passed"] / r["n"] if r["n"] else 0.0
    return rows


def tool_selection_panel(report: dict) -> str:
    """Which tool exposure the rate was measured under. Trials are left out: more
    trials per case measure the same rate more precisely, they don't change it."""
    return f"toolsets={report.get('toolsets', 'bundle')};loading={report.get('loading', 'eager')}"


def m2_panel(report: dict) -> str:
    """Which toys, conditions and trial count the pooled M2 rate was taken over.

    A baseline only compares against a run of the same panel: pooling a harder
    toy into the rate would move it with no regression behind the move.
    """
    keys = sorted({f"{r['toy']}/{r['condition']}" for r in report.get("rows", []) if "passed" in r})
    return f"trials={report.get('trials')};" + ",".join(keys)


def _m2_conditions(rows: list[dict]) -> str:
    by = {}
    for r in rows:
        cond = r["condition"].split("_")[0]
        p, n = by.get(cond, (0, 0))
        by[cond] = (p + r["passed"], n + r["trials"])
    return ", ".join(f"{c} {p}/{n}" for c, (p, n) in sorted(by.items()))


# --- baseline comparison ------------------------------------------------------

def allowed_drop(base: dict, margin: float, n_run: int | None = None) -> float:
    """``max(margin, 2 * SE)``; see the module docstring for why SE is taken at the
    run's sample size (``n_run``, else the baseline's) and the rate is clipped."""
    n = n_run or base.get("n") or 0
    if not n:
        return margin
    p = min(max(base["rate"], 0.5 / n), 1 - 0.5 / n)
    return max(margin, 2 * math.sqrt(p * (1 - p) / n))


def margin_for(suite: str, base: dict, baseline: dict) -> float:
    """Entry ``margin``, else ``suite_margins[suite]``, else the file's ``margin``."""
    if "margin" in base:
        return float(base["margin"])
    per_suite = baseline.get("suite_margins") or {}
    if suite in per_suite:
        return float(per_suite[suite])
    return float(baseline.get("margin", DEFAULT_MARGIN))


def control_misses(row: dict, baseline: dict) -> list[str] | None:
    """What failed in this suite's must-pass clusters, or None when nothing did.

    ``must_pass_clusters`` in the baseline file maps a suite to cluster names. A
    listed cluster absent from the report counts as failed: a renamed or dropped
    controls cluster would otherwise switch the rule off without a word.
    """
    want = (baseline.get("must_pass_clusters") or {}).get(row["suite"]) or []
    if not want:
        return None
    clusters = row.get("clusters") or {}
    out = []
    for c in want:
        if c not in clusters:
            out.append(f"cluster '{c}' was not in the run")
            continue
        if clusters[c]["pass"] < clusters[c]["n"]:
            ids = [f"{m['id']} -> {m['picked'] or '<' + str(m['outcome']) + '>'}"
                   for m in row.get("misses") or [] if m.get("cluster") == c]
            out.append(f"{c} {clusters[c]['pass']}/{clusters[c]['n']}"
                       + (f" ({', '.join(ids)})" if ids else ""))
    return out or None


def compare(row: dict, baseline: dict) -> dict:
    """Attach ``base`` / ``allowed`` / ``status`` to a metric row.

    status: ``ok``, ``regressed``, ``no_baseline``, ``panel_changed`` or
    ``control_missed``. A must-pass miss wins over every other status, the
    missing-baseline ones included: it is a broken harness on any model.
    """
    out = _compare_rate(row, baseline)
    missed = control_misses(row, baseline)
    if missed:
        out = {**out, "status": "control_missed", "control_misses": missed,
               "rate_status": out["status"]}
    return out


def _compare_rate(row: dict, baseline: dict) -> dict:
    suite = row["suite"]
    base = (baseline.get("suites", {}).get(suite) or {}).get(row["model"])
    if not base:
        return {**row, "status": "no_baseline"}
    if suite in PANEL_DEFAULTS and base.get("panel", PANEL_DEFAULTS[suite]) != row.get("panel"):
        return {**row, "base": base, "status": "panel_changed"}
    allowed = allowed_drop(base, margin_for(suite, base, baseline), row.get("n"))
    drop = base["rate"] - row["rate"]
    status = "regressed" if drop > allowed + 1e-9 else "ok"
    return {**row, "base": base, "allowed": allowed, "status": status}


def baseline_candidate(rows: list[dict]) -> dict:
    out: dict = {}
    for r in rows:
        entry = {"rate": round(r["rate"], 4), "n": r["n"]}
        if r.get("panel"):
            entry["panel"] = r["panel"]
        out.setdefault(r["suite"], {})[r["model"]] = entry
    return out


# --- rendering ----------------------------------------------------------------

def _money(x) -> str:
    if x is None:
        return "n/a"
    return f"${x:.2f}" if x >= 0.01 or x == 0 else f"${x:.4f}"


def _capped_text(c: dict) -> str:
    what = ("was stopped mid-suite" if c.get("stage") == "stopped"
            else "was not started")
    return (f"{SUITES[c['suite']][1]} {what}: the run reached its "
            f"{_money(c.get('cap_usd'))} spend cap ({_money(c.get('spent_usd'))} billed by then)")


def _rate_regressed(r: dict) -> bool:
    return r["status"] == "regressed" or r.get("rate_status") == "regressed"


def failed(rows: list[dict], missing: list[str], capped: list[dict]) -> bool:
    return bool(missing or capped
                or any(r["status"] in ("regressed", "control_missed") for r in rows))


def render(rows: list[dict], missing: list[str], m2_report: dict | None,
           capped: list[dict] | None = None, spend_cap: float | None = None) -> str:
    capped = capped or []
    lines = ["## Paid evals (#517)", ""]
    regressed = [r for r in rows if _rate_regressed(r)]
    controls = [r for r in rows if r["status"] == "control_missed"]
    if failed(rows, missing, capped):
        lines.append("**Failed:** " + "; ".join(
            [f"{SUITES[s][1]} left no report" for s in missing]
            + [_capped_text(c) for c in capped]
            + [f"{SUITES[r['suite']][1]} missed a must-pass case: {'; '.join(r['control_misses'])}"
               for r in controls]
            + [f"{SUITES[r['suite']][1]} fell from {r['base']['rate']:.1%} to {r['rate']:.1%} "
               f"(allowed drop {r['allowed']:.1%})" for r in regressed]))
    else:
        lines.append("No suite fell past its margin.")
    lines += ["", "| Suite | Model | Pass | Rate | Baseline | Cost | Notes |",
              "|---|---|---|---|---|---|---|"]
    for r in rows:
        status = r.get("rate_status", r["status"])
        if status == "no_baseline":
            base = "none yet"
        elif status == "panel_changed":
            base = "other panel"
        else:
            mark = "REGRESSED" if status == "regressed" else "ok"
            base = f"{r['base']['rate']:.0%} ({mark}, allowed -{r['allowed']:.1%})"
        if r["status"] == "control_missed":
            base += "; MUST-PASS MISSED"
        lines.append(f"| {SUITES[r['suite']][1]} | `{r['model']}` | {r['passed']}/{r['n']} | "
                     f"{r['rate']:.0%} | {base} | {_money(r.get('cost_usd'))} | {r.get('extra', '')} |")
    for s in missing:
        lines.append(f"| {SUITES[s][1]} | | | | | | no report: harness crashed |")
    for c in capped:
        lines.append(f"| {SUITES[c['suite']][1]} | | | | | | stopped by the spend cap |")
    total = sum(r["cost_usd"] or 0.0 for r in rows)
    lines += ["", f"**Billed this run: {_money(total)}** at list prices "
              "(`orchestration/claude_models.PRICING`)"
              + (", not counting the suites the spend cap stopped." if capped else ".")]
    if spend_cap is not None:
        spent = max([c.get("spent_usd") or 0.0 for c in capped], default=None)
        lines.append(f"Spend cap {_money(spend_cap)} (`spend_cap_usd`)"
                     + (f"; the ledger stood at {_money(spent)} when it stopped the run."
                        if spent is not None else "; not reached."))
    if m2_report and m2_report.get("rows"):
        lines += ["", "<details><summary>M2 by toy (read only, the gate uses the pooled rate)</summary>",
                  "", "| Toy | Condition | Pass | Built | Cost/trial |", "|---|---|---|---|---|"]
        for r in m2_report["rows"]:
            if "passed" not in r:
                continue
            lines.append(f"| {r['toy']} | {r['condition']} | {r['passed']}/{r['trials']} | "
                         f"{r['built']}/{r['trials']} | ${r['mean_cost_usd']:.4f} |")
        lines += ["", "</details>"]
    lines += ["", "<details><summary>Baseline from this run</summary>", "",
              "Paste into `suites` in `tests/paid_eval_baseline.json` to compare later runs "
              "against this one.", "", "```json",
              json.dumps(baseline_candidate(rows), indent=2), "```", "", "</details>", ""]
    return "\n".join(lines)


# --- main ---------------------------------------------------------------------

def run(report_dir: Path, baseline: dict, expect: list[str]):
    """-> (rows, missing suites, M2 report or None, capped stubs)."""
    rows, missing, m2, capped = [], [], None, []
    for suite in expect:
        path = report_dir / SUITES[suite][0]
        if not path.exists():
            missing.append(suite)
            continue
        report = json.loads(path.read_text(encoding="utf-8"))
        if report.get("spend_capped"):
            capped.append({**report, "suite": suite})
            continue
        if suite == "m2":
            m2 = report
        rows += [compare(r, baseline) for r in extract(suite, report)]
    return rows, missing, m2, capped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("report_dir", type=Path)
    ap.add_argument("--baseline", type=Path, default=REPO / "tests" / "paid_eval_baseline.json")
    ap.add_argument("--expect", default=",".join(SUITES),
                    help="comma list of suites that must have reported")
    ap.add_argument("--summary", type=Path, help="append the markdown here (GITHUB_STEP_SUMMARY)")
    ap.add_argument("--out", type=Path, help="write rows + baseline candidate as JSON")
    ap.add_argument("--spend-cap", type=float, help="the run's USD cap, for the summary line")
    a = ap.parse_args(argv)

    expect = [s.strip() for s in a.expect.split(",") if s.strip()]
    unknown = [s for s in expect if s not in SUITES]
    if unknown:
        ap.error(f"unknown suite(s) {unknown}; known: {sorted(SUITES)}")
    baseline = json.loads(a.baseline.read_text(encoding="utf-8")) if a.baseline.exists() else {}
    rows, missing, m2, capped = run(a.report_dir, baseline, expect)
    md = render(rows, missing, m2, capped, a.spend_cap)
    print(md)
    if a.summary:
        with a.summary.open("a", encoding="utf-8") as f:
            f.write(md)
    if a.out:
        a.out.write_text(json.dumps({"rows": rows, "missing": missing, "capped": capped,
                                     "baseline_candidate": baseline_candidate(rows)}, indent=2),
                         encoding="utf-8")
    return 1 if failed(rows, missing, capped) else 0


if __name__ == "__main__":
    sys.exit(main())
