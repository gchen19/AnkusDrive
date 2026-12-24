"""The free half of the two solver evaluations: is the marking honest? No model, solver or FreeCAD.

  panel   tests/solver_panel: reference answers pass, near misses fail, no prompt names an arm (PyYAML)
  bench   tests/solver_bench: every case is complete, and the runner calls a wrong answer wrong

Run:  python3 tests/test_solver_panel.py
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _bench():
    spec = importlib.util.spec_from_file_location("solver_bench_run", HERE / "solver_bench" / "run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_panel_grader():
    if importlib.util.find_spec("yaml") is None:
        print("    SKIP: no PyYAML")
        return
    r = subprocess.run([sys.executable, str(HERE / "solver_panel" / "selftest.py")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    print("    " + r.stdout.strip())


def _agents():
    sys.path.insert(0, str(HERE / "solver_panel"))
    import agents
    return agents


def test_panel_task_sets():
    if importlib.util.find_spec("yaml") is None:
        print("    SKIP: no PyYAML")
        return
    a = _agents()
    hard = [t for t in a.TASKS if t.startswith("H")]
    assert len(hard) == 12 and a.pick_tasks("H") == hard
    assert a.pick_tasks("") == a.pick_tasks("all") == a.pick_tasks("H,S") == list(a.TASKS)
    assert a.pick_tasks("H12,H1") == ["H1-prying-bolts", "H12-grinding-spindle"], "H1 is not a prefix of H12"
    assert a.pick_tasks("S2-shoulder-shaft") == ["S2-shoulder-shaft"]
    for wrong in ("Z", "H13", "H1,nope"):
        try:
            a.pick_tasks(wrong)
        except SystemExit:
            continue
        raise AssertionError(f"{wrong} was accepted")


def test_panel_report():
    """Rates, intervals and cost per correct answer, per set, model and arm, on made-up results."""
    if importlib.util.find_spec("yaml") is None:
        print("    SKIP: no PyYAML")
        return
    import contextlib
    import io
    a = _agents()

    def row(task, model, arm, ok, usd):
        return {"task": task, "model": model, "arm": arm, "pass": ok, "charged_usd": usd}
    hard = a.pick_tasks("H")
    rs = [row(t, "m1", "solvers", i < 6, .5) for i, t in enumerate(hard)] + [row(t, "m2", "solvers", False, .25) for t in hard]
    rs += [row(hard[0], "m1", "ankusdrive-only", None, 9.0), row(a.pick_tasks("S1")[0], "m1", "solvers", True, .1)]
    p, lo, hi = a.rate(rs[:12])
    assert p == .5 and abs(lo - .2538) < 1e-3 and abs(hi - .7462) < 1e-3, (p, lo, hi)          # Wilson, 6 of 12
    assert a.rate([dict(r) for r in rs[:12] for _ in range(5)]) == (p, lo, hi), "repeating a task is not more tasks"
    p, lo, hi = a.rate(rs[12:24])
    assert p == lo == 0 and .2 < hi < .3
    with contextlib.redirect_stdout(io.StringIO()) as out:
        a.summary(rs)
    text = out.getvalue()
    assert "| H, 12 | m1 | solvers | 6/12 | 50%, 25% to 75% | $1.00 |" in text, text          # 12 x $0.50 over 6
    assert "| H, 12 | m2 | solvers | 0/12 | 0%, 0% to 24% | none correct |" in text, text
    assert "| S, 1 | m1 |" in text and "ankusdrive-only" not in text, text


def test_bench_cases_are_complete():
    n = 0
    for family, cases in _bench().load().items():
        ids = [c["id"] for c in cases]
        assert len(ids) == len(set(ids)), f"{family}: repeated id"
        for c in cases:
            n += 1
            assert c["family"] == family and c["problem"] and c["reference"] and callable(c["run"]), c["id"]
            if c["want"] != "refuse":
                assert c["want"], c["id"]
                for value, tol in c["want"].values():
                    width = float(tol.rstrip("% ")) if isinstance(tol, str) else tol / (abs(value) or 1) * 100
                    assert 0 < width or value == 0 or tol >= 0, c["id"]
    print(f"    {n} cases")


def test_bench_marks_answers():
    b = _bench()
    want = {"x": [10.0, "5%"]}

    def verdict(reply, w=want):
        def run(_):
            if isinstance(reply, Exception):
                raise reply
            return reply
        return b.run_case(None, {"id": "c", "family": "f", "run": run, "want": w})["verdict"]

    assert verdict({"x": 10.4}) == "right" and verdict({"x": 10.6}) == "WRONG"
    assert verdict({"x": None}) == verdict({}) == verdict(KeyError("x")) == "no answer"
    assert verdict({"__error__": "no"}) == verdict({"x": 10, "ok": False}) == "no answer"
    assert verdict({"x": True}) == verdict({"x": "10"}) == "WRONG"
    assert verdict({"__error__": "no"}, "refuse") == "right"
    assert verdict({"status": "done", "result": {"ok": False}}, "refuse") == "right"
    assert verdict({"status": "done", "result": {"ok": True, "x": 1}}, "refuse") == "WRONG"


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:                      # noqa: BLE001 - report each test
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(bool(failed))
