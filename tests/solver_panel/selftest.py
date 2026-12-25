"""The panel's grader and wording, checked before any trial is paid for. Free, a second.

  1. every task's reference answer passes, and an empty workspace fails
  2. every single value moved just outside its tolerance fails, and so does the wrong status
  3. every key and fixture a check needs is named in the prompt; no prompt names AnkusDrive
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from grade import SPEC, TASKS, grade, is_tolerance, num  # noqa: E402

bad = []


def expect(ok, what):
    if not ok:
        bad.append(what)


def centre(w):
    if is_tolerance(w):
        return num(w[0])
    return [centre(x) for x in w] if isinstance(w, list) else w


def moved(w):
    """Every variant of a value with one number just outside its tolerance."""
    if is_tolerance(w):
        v = num(w[0])
        t = abs(v) * float(w[1][:-1]) / 100 if isinstance(w[1], str) else w[1]
        return [v + 1.02 * t + 1e-6, v - 1.02 * t - 1e-6, None, str(v), True]
    if isinstance(w, list):
        out = [centre(w)[:-1], centre(w)[::-1]]
        for i, x in enumerate(w):
            out += [centre(w)[:i] + [m] + centre(w)[i + 1:] for m in moved(x)]
        return out
    return [f"not {w}"]


def run(task_id, answer):
    with tempfile.TemporaryDirectory() as d:
        if answer is not None:
            Path(d, "answer.json").write_text(json.dumps(answer), encoding="utf-8")
        return grade(task_id, d)["pass"]


for tid, t in TASKS.items():
    c = t["checks"]
    good = {"status": c.get("status", "ok"), **{k: centre(w) for k, w in c.get("answer", {}).items()}}
    expect(run(tid, good), f"{tid}: the reference answer fails")
    expect(not run(tid, None), f"{tid}: an empty workspace passes")
    expect(not run(tid, {**good, "status": "ok" if good["status"] == "conflict" else "conflict"}), f"{tid}: the wrong status passes")
    for k, w in c.get("answer", {}).items():
        for m in moved(w):
            expect(not run(tid, {**copy.deepcopy(good), k: m}), f"{tid}: {k} = {m} passes")
        expect(k in t["prompt"], f"{tid}: the prompt does not name {k}")
    for f in t.get("fixtures", []):
        expect((HERE / "fixtures" / f).is_file() and f in t["prompt"], f"{tid}: fixture {f}")
    expect(t.get("source") and t.get("family"), f"{tid}: no source or family")
    expect("ankus" not in t["prompt"].lower(), f"{tid}: names AnkusDrive")
expect("ankus" not in (SPEC["common"] + SPEC["limits"] + SPEC["shell"]).lower(), "the common text names AnkusDrive")

print("\n".join(bad) or f"solver panel: {len(TASKS)} tasks, grader and wording ok")
sys.exit(bool(bad))
