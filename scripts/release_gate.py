#!/usr/bin/env python3
"""Refuse a release unless the slow lanes are green (the gate in release-tag.yml).

Merging the release PR is the release (release-tag.yml tags and publishes). The
per-push lanes gate that merge, but two lanes never run on a pull request: the
live external-solver suite (heavy-solves.yml) and the paid agent evals
(paid-evals.yml). Without this gate a release could ship while either was red.

The workflow fetches, with its own GITHUB_TOKEN (``actions: read``), the latest
COMPLETED run of each on main:

    gh api "repos/$REPO/actions/workflows/heavy-solves.yml/runs?branch=main&status=completed&per_page=1"

and hands the two JSON bodies here. The gate passes only when both runs concluded
``success``. No completed run at all is a refusal too: the gate cannot vouch for a
lane that has never reported. ``failure``, ``cancelled``, ``timed_out`` and the
rest are all refusals: a cancelled run proves nothing either way.

The override is for emergencies (a security fix while a solver image is broken,
say): ``--skip-reason`` with a non-empty reason passes the gate anyway and writes
the reason, the lanes' state and a warning annotation into the run's log and
summary, so the skip is on record. An empty reason is refused, so the override
cannot be used by accident.

Stdlib only; no network (the workflow does the fetching), so the decision logic is
tested offline in tests/test_prepare_release.py.

Usage:
    python3 scripts/release_gate.py --heavy heavy.json --paid paid.json \\
        [--skip-reason "why"] [--summary "$GITHUB_STEP_SUMMARY"]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# label -> workflow file; the order the summary lists them in
LANES = {"heavy": "heavy-solves.yml", "paid": "paid-evals.yml"}


def latest_verdict(workflow: str, body: dict) -> tuple[bool, str]:
    """(green, one line saying why) for one workflow's ``/runs`` response body."""
    runs = body.get("workflow_runs") or []
    if not runs:
        return False, f"{workflow}: no completed run on main"
    run = runs[0]
    concl = run.get("conclusion")
    where = (f"run {run.get('run_number', '?')} on {str(run.get('head_sha') or '')[:7]} "
             f"({run.get('event', '?')}, {run.get('updated_at') or run.get('created_at') or '?'})"
             f" {run.get('html_url', '')}").rstrip()
    if concl == "success":
        return True, f"{workflow}: success, {where}"
    return False, f"{workflow}: {concl or run.get('status') or 'unknown'}, {where}"


def decide(bodies: dict, skip_reason: str | None = None) -> tuple[int, list[str]]:
    """Exit code and the lines to print. 0 = tag, 1 = refused, 2 = bad override."""
    verdicts = [latest_verdict(LANES[k], bodies.get(k) or {}) for k in LANES]
    lines = [("ok      " if ok else "NOT OK  ") + text for ok, text in verdicts]
    if all(ok for ok, _ in verdicts):
        return 0, lines + ["Release gate: both lanes green."]
    if skip_reason is not None:
        # one line: a newline in the reason must not start a new workflow command
        reason = " ".join(skip_reason.split())
        if not reason:
            return 2, lines + ["::error::skip_release_gate needs a non-empty skip_reason; "
                               "nothing was tagged."]
        return 0, lines + [f"::warning::Release gate SKIPPED with lanes not green. Reason: {reason}"]
    return 1, lines + [
        "::error::Release refused: the latest heavy-solves and paid-evals runs on main must "
        "both have succeeded. Fix or re-run the red lane, then re-run this workflow from the "
        "Actions tab (workflow_dispatch on main). In an emergency, dispatch it with "
        "skip_release_gate and a skip_reason; the reason is logged."]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--heavy", type=Path, required=True, help="heavy-solves.yml /runs JSON")
    ap.add_argument("--paid", type=Path, required=True, help="paid-evals.yml /runs JSON")
    ap.add_argument("--skip-reason", default=None,
                    help="override the gate; the reason is logged (must not be empty)")
    ap.add_argument("--summary", type=Path, help="append the verdict here (GITHUB_STEP_SUMMARY)")
    a = ap.parse_args(argv)
    bodies = {"heavy": json.loads(a.heavy.read_text(encoding="utf-8")),
              "paid": json.loads(a.paid.read_text(encoding="utf-8"))}
    code, lines = decide(bodies, a.skip_reason)
    print("\n".join(lines))
    if a.summary:
        with a.summary.open("a", encoding="utf-8") as f:
            f.write("## Release gate\n\n" + "\n".join(
                f"- {ln.split('::', 2)[-1] if ln.startswith('::') else ln}" for ln in lines) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
