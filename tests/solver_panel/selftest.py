"""The panel's grader and wording, checked before any trial is paid for. Free, a second.

  1. every task's reference answer passes, and an empty workspace fails
  2. every single value moved just outside its tolerance fails, and so does the wrong status
  3. every key and fixture a check needs is named in the prompt; no prompt names AnkusDrive
  4. what the tempting wrong method gives fails, and by how much (-v prints it)

    python3 selftest.py [-v]
    python3 selftest.py designs [H5 ...]     in the control image: a design that meets each design task
                                             passes its re-analysis, and tempting ones fail. Some minutes

Canary: ankusdrive-solver-panel-2f6b8d14-91c7-4a53-b1e0-6d7c3a90f58e
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import grade as grader  # noqa: E402
from grade import SPEC, TASKS, grade, is_tolerance, num  # noqa: E402

bad = []

# Answers a competent but hasty engineer gives, one method each, from references_hard.py. Only the values that
# method gets wrong are listed; the rest stay right, so each must fail by itself.
TEMPTING = {
    "H1-prying-bolts": [
        ("the preload hides the load", {"bolt_tension_n": 18000}),
        ("preload plus a share of the load", {"bolt_tension_n": 28000}),
        ("statics about the toe", {"bolt_tension_n": 20910}),
        ("bolts that stretch and do not bend", {"bolt_peak_stress_mpa": 25160 / 78.54})],
    "H3-trapped-pool": [
        ("section modulus, bar and rib", {"cut_off_s": 15.5}),
        ("section modulus, boss", {"boss_solid_s": 21.4})],
    "H4-header-split": [
        ("pipe friction in the branches", {"flow_split": [0.4442, 0.3135, 0.2423]}),
        ("a solver without inertia", {"flow_split": [0.4748, 0.3025, 0.2226], "pressure_drop_pa": 32.2})],
    "H7-snap-latch": [
        ("half a symmetric model", {"push_n": 11.8}),
        ("and so a latch", {"status": "ok"})],
    "H8-rod-through-window": [
        ("four positions of the crank", {"min_clearance_mm": 2.58, "crank_deg": 90}),
        ("a window with no thickness", {"min_clearance_mm": 2.97})],
    "H10-shrunk-wheel": [
        ("a plain tube for the wheel", {"least_interference_um": 63.9, "most_interference_um": 84.1}),
        ("at rest", {"least_interference_um": 55.0}),
        ("heat forgotten", {"least_interference_um": 45.0}),
        ("the tube's window is wide enough", {"status": "ok"})],
    "H11-two-cutters": [
        ("the biggest and the smallest", {"cutters": ["T1", "T7"]}),
        ("the holder forgotten", {"leftover_mm3": 625})],
}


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


reference = {}
real_analysis, grader.analyse = grader.analyse, lambda *_: ([], {})        # `designs` runs that
for tid, t in TASKS.items():
    c = t["checks"]
    good = {"status": c.get("status", "ok"), **{k: centre(w) for k, w in c.get("answer", {}).items()}}
    reference[tid] = good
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



def flat(w):
    return [y for x in w for y in flat(x)] if isinstance(w, list) else [w]


for tid, wrong in TEMPTING.items():
    for label, answer in wrong:
        expect(not run(tid, {**reference[tid], **answer}), f"{tid}: '{label}' passes")
        for k, v in answer.items():
            expect(not run(tid, {**reference[tid], k: v}), f"{tid}: '{label}' passes on {k}")
            off = [f"{(x / y - 1) * 100:+.0f} %" for x, y in zip(flat(v), flat(reference[tid][k])) if isinstance(x, (int, float)) and isinstance(y, float)]
            if "-v" in sys.argv:
                print(f"{tid:24s} {label}: {k} {v} against {reference[tid][k]} {', '.join(off)}")
for tid in (t for t in TASKS if t.startswith("H")):
    expect(tid in TEMPTING or "design" in TASKS[tid]["checks"], f"{tid}: no tempting answer to refuse")


def designs(only):
    """Reference designs pass and tempting ones fail, through the grader that marks the trials."""
    import references_hard as ref
    grader.analyse = real_analysis
    for tid in (t for t in TASKS if "design" in TASKS[t]["checks"] and (not only or t.split("-")[0] in only)):
        for label, good, answer, write in ref.DESIGNS[tid.split("-")[0]]():
            with tempfile.TemporaryDirectory() as d:
                Path(d, "answer.json").write_text(json.dumps({"status": "ok", **answer}), encoding="utf-8")
                if write:
                    write(Path(d))
                r = grade(tid, d)
                # a number the prompt asks for and nothing reads would let any value through
                for key in answer if good else ():
                    Path(d, "answer.json").write_text(json.dumps({"status": "ok", **answer, key: None}), encoding="utf-8")
                    expect(not grade(tid, d)["pass"], f"{tid}: passes without {key}")
            expect(r["pass"] == good, f"{tid}: '{label}' {'fails' if good else 'passes'}")
            print(f"{tid:24s} {'pass' if r['pass'] else 'FAIL'}  {label}: {'; '.join(r['failures']) or r.get('measured')}", flush=True)


if sys.argv[1:2] == ["designs"]:
    designs(sys.argv[2:])
print("\n".join(bad) or f"solver panel: {len(TASKS)} tasks, grader and wording ok")
sys.exit(bool(bad))
