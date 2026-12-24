"""Grade one solver-panel run from its answer.json.

    python grade.py TASK_ID WORKSPACE      print JSON; exit 0 = pass, 1 = fail

Matching rules are the A/B panel's (tests/ab_panel/grade.py), without its geometry checks.
"""
import json
import math
import sys
from pathlib import Path

import yaml

SPEC = yaml.safe_load((Path(__file__).resolve().parent / "tasks.yaml").read_text(encoding="utf-8"))
TASKS = {t["id"]: t for t in SPEC["tasks"]}


def num(x):
    """Numbers or trusted formulas from tasks.yaml. Never used on agent output."""
    return float(eval(x, {"__builtins__": {}}, {"pi": math.pi, "sqrt": math.sqrt})) if isinstance(x, str) else float(x)


def is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def is_tolerance(w):
    return (isinstance(w, list) and len(w) == 2 and not isinstance(w[0], list)
            and (is_num(w[1]) or (isinstance(w[1], str) and w[1].endswith("%"))))


def match(got, want):
    if is_tolerance(want):
        value, tol = num(want[0]), want[1]
        tol = abs(value) * float(tol[:-1]) / 100 if isinstance(tol, str) else tol
        return is_num(got) and abs(got - value) <= tol + 1e-9
    if isinstance(want, list):
        return isinstance(got, list) and len(got) == len(want) and all(match(g, w) for g, w in zip(got, want))
    return got == want


def grade(task_id, ws):
    checks = TASKS[task_id]["checks"]
    try:
        answer = json.loads((Path(ws) / "answer.json").read_text(encoding="utf-8"))
        assert isinstance(answer, dict)
    except (OSError, ValueError, AssertionError) as e:
        return {"task": task_id, "pass": False, "failures": [f"no usable answer.json ({type(e).__name__})"]}
    fails = []
    want = checks.get("status", "ok")
    if answer.get("status") != want:
        fails.append(f"status {answer.get('status')!r}, not {want!r}")
    for key, w in checks.get("answer", {}).items():
        if not match(answer.get(key), w):
            fails.append(f"{key} = {answer.get(key)!r}, want {w}")
    return {"task": task_id, "pass": not fails, "failures": fails}


if __name__ == "__main__":
    out = grade(sys.argv[1], sys.argv[2])
    print(json.dumps(out))
    sys.exit(not out["pass"])
