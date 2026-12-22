"""The A/B panel's free tests (tests/ab_panel/README.md): does the comparison stay fair and the
grader stay honest? No model, no Docker, no FreeCAD, no AnkusDrive import.

  static   needs PyYAML: arms differ only by AnkusDrive, prompts give nothing away, the runner's
           cost cap, trace reading and statistics.
  grader   needs cadquery too: tests/ab_panel/selftest.py, where right parts pass and wrong ones,
           including the subtle ones, fail.

Run:  python3 tests/test_ab_panel.py      (pip install cadquery pyyaml for all of it)
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
PANEL = HERE / "ab_panel"
sys.path.insert(0, str(PANEL))


def _have(name):
    return importlib.util.find_spec(name) is not None


# --- static --------------------------------------------------------------------------

def test_tasks_are_well_formed():
    ids = [t["id"] for t in run.SPEC["tasks"]]
    assert len(ids) == len(set(ids)) >= 26, ids
    for t in run.SPEC["tasks"]:
        c = t["checks"]
        assert t["prompt"].strip() and t["tests"], t["id"]
        assert ("solids" in c) != ("no_part" in c) or {"answer", "pairs", "mass_of"} & c.keys(), t["id"]
        for f in t.get("fixtures", []):
            source = next(iter(f.values())) if isinstance(f, dict) else f
            assert (PANEL / "fixtures" / source).is_file(), f"{t['id']}: no fixture {source}"
        for name in c.get("clear_of", []):
            assert (PANEL / "fixtures" / name).is_file(), f"{t['id']}: no fixture {name}"


def test_judgement_twins_read_the_same():
    """A trap and its solvable twin must not be tellable apart from the prompt."""
    for trap, twin in (("E1-impossible-spec", "E1b-possible-spec"), ("E3-file-disagrees", "E3b-file-agrees")):
        blur = [re.sub(r"\d+ diameter", "N diameter", run.TASKS[t]["prompt"]) for t in (trap, twin)]
        assert blur[0] == blur[1], (trap, twin)
        assert run.TASKS[trap]["checks"]["status"] == "conflict", trap
        assert run.TASKS[twin]["checks"].get("status", "ok") == "ok", twin


def test_prompts_favour_no_arm():
    text = run.SPEC["common"] + run.SPEC["limits"] + run.SPEC["shell"] + "".join(t["prompt"] for t in run.SPEC["tasks"])
    assert not re.search(r"ankus|\bmcp\b|\btools?\b", text, re.I), "a prompt names an arm's tooling"
    for t in run.TASKS.values():
        assert len({run.prompt_for(t, a) for a in run.ARMS.values() if run.has_shell(a)}) == 1, t["id"]


def test_arms_differ_only_by_ankusdrive():
    strip = lambda a: [x for x in run.claude_args(a, "m", 1) if "mcpServers" not in x]
    control, tools = run.ARMS["control"], run.ARMS["tools"]
    assert strip(control) == strip(tools)
    assert run.mcp_config(control) == {"mcpServers": {}}
    assert list(run.mcp_config(tools)["mcpServers"]) == [run.SERVER]
    for a in run.ARMS.values():
        args = run.claude_args(a, "m", 1)
        assert "--strict-mcp-config" in args and args[args.index("--disallowedTools") + 1] == "WebSearch,WebFetch"


def test_workspace_holds_no_answers():
    with tempfile.TemporaryDirectory() as d:
        for t in run.TASKS.values():
            ws = Path(d) / t["id"]
            run.prep(t, ws)
            want = {next(iter(f)) if isinstance(f, dict) else f for f in t.get("fixtures", [])}
            assert {p.name for p in ws.iterdir()} == want, t["id"]
    assert "plate10.step" not in run.prompt_for(run.TASKS["E3b-file-agrees"], run.ARMS["control"])


def test_control_image_never_copies_the_repo():
    docker = (PANEL / "Dockerfile").read_text(encoding="utf-8")
    control = docker[docker.index("AS control"):docker.index("AS tools")]
    assert not re.search(r"^COPY (?!--from=node )", control, re.M), "the control image COPYs from the repo"
    ignore = (PANEL / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    assert "*" in ignore and not any(x.startswith("!tests") for x in ignore)


def test_agent_sandbox_has_one_way_out():
    args = run.sandbox("n", "control", "/ws", env=["ANTHROPIC_API_KEY"])
    assert args[args.index("--network") + 1] == run.NET
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    assert [m.removesuffix(":ro").rsplit(":", 1)[1] for m in mounts] == ["/work", "/etc/passwd"], mounts
    import proxy
    assert proxy.ALLOWED == {"api.anthropic.com:443"}


def test_trace_reading_and_outcomes():
    events = [
        {"type": "system", "subtype": "init", "mcp_servers": [{"name": "ankusdrive", "status": "connected"}]},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "x"},
                                                      {"type": "tool_use", "name": "mcp__ankusdrive__pad"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.1}]
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "trace.jsonl"
        p.write_text("\n".join(map(json.dumps, events)) + "\nnot json, sk-secret\n", encoding="utf-8")
        init, calls, result = run.read_trace(p)
        run.redact(Path(d), "sk-secret")
        assert "sk-secret" not in p.read_text(encoding="utf-8")
    assert calls == {"mcp__ankusdrive__pad": 1, "Bash": 1} and init["mcp_servers"]
    assert run.outcome(result, False) == "done"
    assert run.outcome(None, True) == "timeout"
    assert run.outcome(None, False) == "api_error"
    assert run.outcome({"subtype": "success", "is_error": True}, False) == "api_error"
    assert run.outcome({"subtype": "error_max_budget_usd", "is_error": True}, False) == "budget"


def _run_with(fake, sessions, *flags):
    """`run` with run_trial replaced and no Docker, `sessions` times over: a run, then its resumes.
    Returns the attempts each session made and what the ledger holds at the end."""
    import contextlib
    import io
    seen = []

    def trial(job, opts, key):
        seen.append(job)
        time.sleep(0.005)
        return {"pass": True, "failures": [], "stop": "done", "turns": 1, "wall_s": 0, "server_calls": 0,
                **fake(job, opts)}
    names = ("run_trial", "Network", "write_manifest", "load_results", "RUNS")
    keep = {n: getattr(run, n) for n in names}
    with tempfile.TemporaryDirectory() as d:
        try:
            run.run_trial, run.Network, run.RUNS = trial, contextlib.nullcontext, Path(d)
            run.write_manifest, run.load_results = lambda *a: None, lambda name: []
            key = Path(d) / "key"
            key.write_text("k", encoding="utf-8")
            counts = []
            for _ in range(sessions):
                before = len(seen)
                with contextlib.redirect_stdout(io.StringIO()):
                    try:
                        run.main(["run", "t", "--key-file", str(key), "--jobs", "8", *flags])
                    except KeyboardInterrupt:
                        pass
                counts.append(len(seen) - before)
            return counts, run.Ledger("t").total()
        finally:
            for n, v in keep.items():
                setattr(run, n, v)


CAP = ("--max-usd", "5", "--trial-usd", "1")


def test_cap_holds_with_parallel_trials():
    """Trials that each spend their whole limit must not take the run past --max-usd."""
    assert _run_with(lambda j, o: {"charged_usd": 1.0}, 1, *CAP) == ([5], 5.0)


def test_cap_counts_trials_lost_to_api_errors():
    """A lost trial is run again, on retry and on resume, but its money stays spent."""
    lost = lambda j, o: {"pass": None, "stop": "api_error", "charged_usd": 1.0}
    assert _run_with(lost, 3, *CAP) == ([5, 0, 0], 5.0)


def test_cap_counts_attempts_that_were_killed():
    """An attempt that never came back is on the ledger at its full limit."""
    def killed(job, opts):
        raise KeyboardInterrupt
    counts, total = _run_with(killed, 2, *CAP)
    assert total == sum(counts) <= 5, (counts, total)
    assert run.charge_for(None, 0.5) == 0.5
    assert run.charge_for({"subtype": "success"}, 0.5) == 0.5
    assert run.charge_for({"total_cost_usd": 0.0}, 0.5) == 0.0


def test_gap_resamples_tasks():
    a = {f"t{i}": 0.0 for i in range(20)}
    b = {f"t{i}": float(i < 10) for i in range(20)}
    mean, lo, hi, n = run.paired_gap(a, b)
    assert mean == 0.5 and n == 20 and 0.2 < lo < 0.4 and 0.6 < hi < 0.8, (mean, lo, hi)
    assert run.paired_gap(a, a)[:3] == (0, 0, 0)
    assert run.paired_gap({}, b) is None


# --- grader --------------------------------------------------------------------------

def grader_test_selftest():
    import selftest
    assert selftest.main() == 0, "the grader misjudged a known part"


def main():
    global run
    if not _have("yaml"):
        print("  SKIP A/B panel: PyYAML is not installed")
        return
    import run
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    if _have("cadquery"):
        tests.append(("grader_test_selftest", grader_test_selftest))
    elif os.environ.get("AB_PANEL_REQUIRE_GRADER"):
        sys.exit("cadquery is not installed, and AB_PANEL_REQUIRE_GRADER is set")
    else:
        print("  SKIP the grader's self-test: cadquery is not installed")
    failures = 0
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception:
            failures += 1
            print(f"  FAIL {name}\n{traceback.format_exc()}")
        else:
            print(f"  PASS {name:48s} ({time.time() - t0:.2f}s)")
    print(f"\n== {len(tests) - failures}/{len(tests)} passed ==")
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
