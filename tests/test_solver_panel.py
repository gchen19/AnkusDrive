"""The free half of the two solver evaluations: is the marking honest? No model, solver or FreeCAD.

  panel   tests/solver_panel: reference answers pass, near misses fail, no prompt names an arm (PyYAML)
  bench   tests/solver_bench: every case is complete, and the runner calls a wrong answer wrong

Run:  python3 tests/test_solver_panel.py
"""
import importlib.util
import os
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


def test_panel_survives_its_grader():
    """A paid trial is never lost to the grader: a design that kills it fails, a broken grader is asked again, unpaid."""
    if importlib.util.find_spec("yaml") is None or not hasattr(os, "getuid"):
        print("    SKIP: no PyYAML, or Windows")
        return
    import contextlib
    import io
    import tempfile
    from types import SimpleNamespace as Reply
    a = _agents()
    hard, plain = "H9-bracket-over-pipe", "H8-rod-through-window"
    old = {k: getattr(a, k) for k in ("RUNS", "start_box", "claude_args")}
    old_ab = {k: getattr(a.ab, k) for k in ("docker", "read_trace", "outcome", "RUNS")}
    ends, asked, agents_run = {}, [], []

    def docker(*args, **_):
        if "timeout" not in args:
            return Reply(returncode=0, stdout="", stderr="")
        asked.append(args[-2])
        code, out = ends[args[-2]]
        return Reply(returncode=code, stdout=out, stderr="")

    def results():
        return {r["task"]: r for r in a.load_results("t")}
    try:
        a.ab.docker = docker
        for code in (124, 134, 139):
            ends[hard] = code, "some words from the mesher\n"
            r = a.grade(hard, "/x")
            assert r["pass"] is False and "cannot be analysed" in r["failures"][0], r
        for task, end in ((hard, (125, "")), (hard, (1, "Traceback\n")), (hard, (137, "")), (hard, (1, "7\n")), (plain, (124, ""))):
            ends[task] = end
            try:
                a.grade(task, "/x")
            except a.GraderDown:
                continue
            raise AssertionError(f"{task} {end}: the grader's own trouble was marked as an answer")
        # a whole run, with a stand-in for the agent: one design hangs the grader, one trial meets a broken one
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out:
            a.RUNS = Path(d)
            a.start_box = lambda *_: agents_run.append(1)
            a.claude_args = lambda *_: [sys.executable, "-c", ""]
            a.ab.read_trace = lambda _: ({}, {}, {"total_cost_usd": 1.0, "num_turns": 3})
            a.ab.outcome = lambda *_: "done"
            ends.update({hard: (124, ""), plain: (125, "")})
            run = ["run", "t", "--models", "m", "--tasks", "H8,H9", "--arms", "solvers", "--max-usd", "20"]
            assert a.main(run), "a run with an ungraded trial is not finished"
            r = results()
            assert r[hard]["pass"] is False and r[plain]["pass"] is None and r[plain]["charged_usd"] == 1, r
            assert "1 not graded" in out.getvalue(), out.getvalue()
            asked.clear()
            ends[plain] = 0, '{"pass": true, "failures": []}\n'
            assert not a.main(run)
            assert results()[plain]["pass"] is True and asked == [plain] and len(agents_run) == 2, "the agent was paid twice"
            assert "spent $2.00" in out.getvalue().splitlines()[-1]
    finally:
        for k, v in old.items():
            setattr(a, k, v)
        for k, v in old_ab.items():
            setattr(a.ab, k, v)


def test_panel_design_checks():
    """The parts of the design graders that need only numpy."""
    if importlib.util.find_spec("yaml") is None or importlib.util.find_spec("numpy") is None:
        print("    SKIP: no PyYAML or numpy")
        return
    import numpy as np
    _agents()
    import designs
    # H12: solid elements give a 42/33 tube 0.578 and a 42/32 one 0.581; a solid bar has 0.93
    for bore, want in ((33, .5779), (32, .5812), (0, .925)):
        assert abs(designs.tube_shear(42, bore) - want) < 1e-3, (bore, designs.tube_shear(42, bore))
    # H9: only what is within 6 of a hole is let off, not all that lies along its axis
    a = np.radians(np.arange(0, 360, 10))
    holes = [np.array([[x, y + 4.5 * np.cos(t), z + 4.5 * np.sin(t)] for x in (0, 10) for t in a]) for y, z in designs.BRACKET["holes"]]
    points = np.array([[5, 25 + 4.5 + 5.9, 25], [5, 25 + 4.5 + 6.1, 25], [40, 34.7, 25], [15.8, 25 + 4.5, 25], [16.2, 25 + 4.5, 25], [14, 25 + 4.5 + 5, 25]])
    assert designs.far_from_holes(points, holes).tolist() == [False, True, True, False, True, True]
    import grade
    assert not grade.is_num(10 ** 400) and not grade.is_num(True) and grade.is_num(3)


def test_bench_cases_are_complete():
    import re
    n, b = 0, _bench()
    for family, cases in b.load().items():
        ids = [c["id"] for c in cases]
        assert len(ids) == len(set(ids)), f"{family}: repeated id"
        for c in cases:
            n += 1
            assert c["family"] == family and c["problem"] and c["reference"] and callable(c["run"]), c["id"]
            assert c.get("kind") in (None, *b.KINDS) and c.get("known_gap") != "", c["id"]
            assert not c.get("fast") or not c.get("needs"), f"{c['id']}: --fast has no solvers"
            if "not_trusted" in c["want"]:
                assert "kind" in c and len(c["want"]) == 1, c["id"]
                assert not re.search(c["want"]["not_trusted"], "", re.I), f"{c['id']}: matches any words"
            elif c["want"] != "refuse":
                assert c["want"], c["id"]
                for value, tol in c["want"].values():
                    width = float(tol.rstrip("% ")) if isinstance(tol, str) else tol
                    # a count or a yes/no is wanted exactly; a measured number needs a band
                    assert width > 0 or (width == 0 and isinstance(value, (int, bool))), (c["id"], value, tol)
    print(f"    {n} cases")


def test_bench_refuses_a_repeated_id():
    b = _bench()
    b.refuse_repeats(["a", "b"])
    try:
        b.refuse_repeats(["a", "b", "a"])
    except ValueError as e:
        assert "share an id: a" in str(e), e
    else:
        raise AssertionError("a repeated id was let through")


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


def test_bench_marks_distrust():
    """What must not be trusted passes only when the tool says no, or disowns its answer, for the right reason."""
    import contextlib
    import io
    import types

    sys.path.insert(0, str(HERE.parent))
    from ankusdrive.analysis import _unknown_args
    b = _bench()

    def verdict(reply, **extra):
        def run(_):
            if isinstance(reply, Exception):
                raise reply
            return reply
        return b.run_case(None, {"id": "c", "family": "f", "run": run, "want": {"not_trusted": "mach|compressib"}, **extra})["verdict"]

    why = ["Mach 0.6: compressible"]
    for refusal in ({"__error__": why[0]}, {"ok": False, "reason": why[0]}, RuntimeError(why[0]),
                    {"status": "failed", "error": why[0]}, {"status": "done", "result": {"ok": False, "error": why[0]}}):
        assert verdict(refusal) == "right", refusal
    for disowned in ({"gated": False, "warnings": why}, {"valid_range_ok": False, "warnings": why[0]},
                     {"trust": {"trusted": False, "reasons": why}}, {"in_band": False, "warnings": why},
                     {"valid_range_ok": False, "pass": False, "warnings": why},
                     {"status": "done", "result": {"ok": True, "gated": False, "trust": {"trusted": False, "reasons": why}}}):
        assert verdict(disowned) == "right", disowned
    for confident in ({"x": 1}, {"x": 1, "warnings": why}, {"gated": True, "warnings": why}, {"pass": False, "warnings": why},
                      {"valid_range_ok": False, "pass": True, "warnings": why},
                      {"gated": True, "trust": {"trusted": False, "reasons": why}},
                      {"gated": False, "warnings": ["the mesh is coarse"]}, {"gated": False},
                      {"ok": False, "gated": True, "reason": why[0]}, {"status": "failed", "error": why[0], "result": {"pass": True}}):
        assert verdict(confident) == "WRONG", confident
    for beside in ({"__error__": "no argument 'velocty'"}, KeyError("mach"), {"available": False, "reason": why[0]}):
        assert verdict(beside) == "no answer", beside
        assert verdict(beside, known_gap="a reason") == "no answer", beside            # a gap is an answer, not a crash
    # the real refusal of a misspelt argument lists every argument's name
    tool = types.SimpleNamespace(parameters={"properties": {"n_spheres": {}, "friction_deg": {}, "steps": {}}})
    try:
        _unknown_args.refuse(tool, "dem_pack_submit", {"stepsx": 1})
        raise AssertionError("took an unknown argument")
    except _unknown_args.UnknownArgument as e:
        misspelt = {"__error__": f"Error executing tool dem_pack_submit: {e}"}
    schema = {"__error__": '{"code": "invalid_arguments", "message": "friction_deg: Input should be a valid number"}'}
    gone = {"__error__": 'Unknown tool: friction\n{"error": {"code": "unknown_tool", "message": "Unknown tool: friction"}}'}
    for reply in (misspelt, schema, gone, {"__error__": "still running after 600 s: friction"}, {"ok": False, "available": False, "reason": "no friction"}):
        assert b.judge_distrust(reply, "friction")[0] == "no answer", reply
        assert b.run_case(None, {"id": "c", "family": "f", "run": lambda _, r=reply: r, "want": "refuse"})["verdict"] == "no answer", reply
    assert b.judge_distrust({"__error__": "friction_deg = 80 is no friction"}, "friction")[0] == "right"
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert verdict({"gated": True}, known_gap="a reason") == "known gap" and not out.getvalue()
        assert verdict({"gated": False, "warnings": why}, known_gap="a reason") == "right" and "drop its known_gap" in out.getvalue()


def test_bench_names_who_runs_a_missing_solver():
    """--no-skips fails on a solver that is not there, unless --elsewhere names it. CI's two lanes
    between them run every case that needs SU2."""
    run = _bench()

    class NoSolvers:
        def __init__(self):
            self.p = self

        def call(self, *a, **k):
            return {}

        def poll(self):
            return None

        close = poll

    run.MCP = NoSolvers
    case = {"id": "x", "family": "cfd", "want": {}, "needs": ["su2"]}
    assert [r["excluded"] for r in run.run_family([case])] == [False]
    assert [r["excluded"] for r in run.run_family([case], ["su2"])] == [True]
    assert [r["excluded"] for r in run.run_family([dict(case, needs=["su2", "cfd"])], ["su2"])] == [False]
    lanes = (HERE.parent / ".github" / "workflows" / "heavy-solves.yml").read_text(encoding="utf-8")
    assert "--no-skips --elsewhere su2" in lanes and "--needs su2 --no-skips" in lanes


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
