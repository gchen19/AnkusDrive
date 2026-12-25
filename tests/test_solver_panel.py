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
                    width = float(tol.rstrip("% ")) if isinstance(tol, str) else tol
                    # a count or a yes/no is wanted exactly; a measured number needs a band
                    assert width > 0 or (width == 0 and isinstance(value, (int, bool))), (c["id"], value, tol)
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
