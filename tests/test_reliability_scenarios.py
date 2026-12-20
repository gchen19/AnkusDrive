"""
The scenario panel: can an agent build harder parts with the REAL tool surface?

Layer D (tests/test_reliability_tasks.py) asks for four easy parts with a
hand-written list of nine tools dispatched straight to the worker, and sits at
100%. This panel (review item 9) asks for six parts a user would actually ask for:
holes on a pattern with corner fillets, a flange with a bolt circle, an L-bracket,
a shelled enclosure, a part with a drawing exported to DXF, and a cantilever whose
FEM answer has to agree with beam theory. The scenarios themselves, their correct
and wrong reference builds, and their geometry checkers are in
tests/reliability_scenarios.py.

What is different from Layer D:
  - the model gets the server's own ``tools/list`` (the Claude Desktop bundle's
    core + drawings + fem families, 116 tools, by default), and every call goes
    through ``python -m ankusdrive mcp`` over stdio. A change to a tool's
    description, schema, validation or error text moves the score here.
  - each trial gets a fresh server, so one trial's geometry can't leak into the next.
  - the checker grades the part through the server's inspection tools, never which
    tools were called.

Tiers (each SKIPs, saying why, when its prerequisite is missing):
  static   no mcp, no FreeCAD: the panel is well formed, every tool a reference
           build calls is on the bundle surface, every prompt names its numbers.
  server   needs mcp: the live tools/list serves every tool the references and
           checkers call, with the argument names they use.
  freecad  needs mcp + FreeCAD: each correct reference build, replayed through the
           same agent loop the paid run uses, PASSES its checker, and each wrong one
           FAILS it (the negative control). Free: no model is called.
  paid     RUN_RELIABILITY=1 + ANTHROPIC_API_KEY: the agent builds each scenario
           ANKUSDRIVE_TRIALS times (default 5) per model in ANKUSDRIVE_MODELS
           (default haiku). Writes tests/reliability_cache/report_scenarios.json.

Usage:
    python tests/test_reliability_scenarios.py                       # free tiers

    ANTHROPIC_API_KEY=sk-... RUN_RELIABILITY=1 \\
        ANKUSDRIVE_MODELS=haiku ANKUSDRIVE_TRIALS=5 \\
        python tests/test_reliability_scenarios.py                   # paid

    SCENARIOS=flange_bolt_circle,cantilever_fem   only these scenarios
    SCENARIOS=step_in_bracket_fem                 the on-request STEP-in bracket (#573):
                                                  replayed free, paid only when named
    SCENARIO_TOOLSETS=all                         every family, not the bundle's
"""
import importlib.util
import inspect
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402
import reliability_scenarios as rs  # noqa: E402
from ankusdrive import toolsets  # noqa: E402
from orchestration import agentkit  # noqa: E402

CACHE_DIR = REPO / "tests" / "reliability_cache"
REPORT = CACHE_DIR / "report_scenarios.json"
MAX_TURNS = 40
BAR = 0.50   # the harness's own floor; the paid-evals gate compares against the baseline

SURFACES = {"bundle": ",".join(toolsets.BUNDLE_DEFAULT), "all": "all"}

SYSTEM = (
    "You are a mechanical design agent driving FreeCAD through the AnkusDrive tools. "
    "Build what the user describes, in millimetres, in one new document. Check the "
    "result with the inspection tools before you finish. Do not ask questions. When "
    "everything asked for is done, stop calling tools and reply with one line saying "
    "what you built."
)


def _selected(default=None):
    """The scenarios SCENARIOS names, else ``default`` (the paid panel, rs.SCENARIOS).
    SCENARIOS may name an on-request scenario; the default panel never holds one."""
    want = [s.strip() for s in os.environ.get("SCENARIOS", "").split(",") if s.strip()]
    unknown = [s for s in want if s not in rs.BY_ID]
    if unknown:
        raise SystemExit(f"unknown scenario(s) {unknown}; known: {sorted(rs.BY_ID)}")
    return [rs.BY_ID[s] for s in want] if want else list(rs.SCENARIOS if default is None else default)


def _surface():
    s = os.environ.get("SCENARIO_TOOLSETS", "bundle").strip() or "bundle"
    if s not in SURFACES:
        raise SystemExit(f"SCENARIO_TOOLSETS must be one of {sorted(SURFACES)}, not {s!r}")
    return s


def _session(surface, tmp):
    """A fresh server for one trial. No user config, run_script off, journal kept
    in the trial's own directory."""
    from orchestration.mcp_stdio import McpStdio
    return McpStdio(env={
        "ANKUSDRIVE_TOOLSETS": SURFACES[surface],
        "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "false",
        "ANKUSDRIVE_CONFIG": os.path.join(tmp, "absent.toml"),
        "ANKUSDRIVE_JOURNAL_DIR": os.path.join(tmp, "journal"),
    })


def _prompt(sc, out_dir):
    return sc.prompt.replace("{out}", Path(out_dir).as_posix())


# --- a client that replays a reference build -----------------------------------------

class ReplayClient:
    """Stands in for anthropic.Anthropic and answers with a scenario's reference
    build, one tool call per turn, so the free tier runs the exact loop, dispatch
    and checker the paid tier runs. Each call's result (what the server returned, as
    the model would see it) is sent into the reference generator, which may use it
    (a handle, an edge tag). A tool error stops the replay: a reference must not
    rely on one."""

    def __init__(self, reference, ctx, wrong=False):
        self._gen = reference(ctx, wrong=wrong)
        self._started = False
        self.messages = self
        self.calls = 0

    def create(self, model, max_tokens, system, tools, messages, **kwargs):
        try:
            if not self._started:
                self._started = True
                name, args = next(self._gen)
            else:
                last = messages[-1]["content"][-1]
                if last.get("is_error"):
                    raise AssertionError(f"reference call failed: {last['content'][:600]}")
                name, args = self._gen.send(json.loads(last["content"]))
        except StopIteration:
            return _Resp([agentkit.text_block("done")])
        self.calls += 1
        return _Resp([agentkit.tool_use(f"r{self.calls}", name, args)])


class _Resp:
    def __init__(self, content):
        self.content = content
        self.usage = agentkit._Usage()


# --- one trial -----------------------------------------------------------------------

def run_trial(client, model, sc, surface, tools=None):
    """One build of ``sc`` on a fresh server, graded live. ``tools`` defaults to the
    server's own tools/list. ``client`` is an Anthropic client, or a function of the
    trial's ctx that makes one (the replay client needs the trial's output directory).
    Returns passed/detail/turns/cost/trace."""
    trace = []
    from orchestration.mcp_stdio import dispatcher, to_anthropic_tools
    with tempfile.TemporaryDirectory(prefix=f"scenario_{sc.id}_") as tmp:
        out = os.path.join(tmp, "out")
        os.makedirs(out)
        ctx = {"out": out}
        if not hasattr(client, "messages"):
            client = client(ctx)
        with _session(surface, tmp) as s:
            if sc.setup is not None:   # the scenario's inputs, made before the agent starts
                sc.setup(s, ctx)
            offered = tools if tools is not None else to_anthropic_tools(s.tools_list())
            result = agentkit.tool_loop(s, client, model, _prompt(sc, out), None, system=SYSTEM,
                                        tools=offered, dispatch=dispatcher(s), max_turns=MAX_TURNS,
                                        trace=trace)
            try:
                passed, detail = sc.checker(s, ctx)
            except Exception as e:
                passed, detail = False, f"checker raised {type(e).__name__}: {e}"
    return {
        "passed": bool(passed), "detail": detail, "turns": result["turns"],
        "hit_max_turns": result["turns"] >= MAX_TURNS,
        "cost_usd": agentkit.cost_of(result, model) if model in agentkit.PRICING else 0.0,
        "tools_offered": len(offered),
        "trace": [{"name": t["name"], "error": t["error"],
                   **({"result": str(t["result"])[:300]} if t["error"] else {})} for t in trace],
    }


# --- static tier ---------------------------------------------------------------------

def _bundle():
    return set().union(*(toolsets.FAMILIES[f] for f in toolsets.BUNDLE_DEFAULT))


def test_panel_is_well_formed():
    ids = [sc.id for sc in rs.ALL]
    assert len(ids) == len(set(ids)) >= 7, ids
    assert len(rs.SCENARIOS) == 6, "the paid panel (and its baseline) is the six scenarios"
    assert not {sc.id for sc in rs.ON_REQUEST} & {sc.id for sc in rs.SCENARIOS}
    for sc in rs.ALL:
        assert inspect.isgeneratorfunction(sc.reference), f"{sc.id}: reference must be a generator"
        assert "wrong" in inspect.signature(sc.reference).parameters, f"{sc.id}: reference needs wrong="
        assert len(sc.prompt) > 80, f"{sc.id}: prompt too thin to be a real ask"


def test_references_only_use_bundle_tools():
    """A paid run on the bundle surface can only pass if every tool a correct build
    needs is on it; and the checkers' own tools must be served too."""
    bundle = _bundle()
    assert rs.REFERENCE_TOOLS <= bundle, f"not on the bundle surface: {sorted(rs.REFERENCE_TOOLS - bundle)}"
    assert rs.CHECKER_TOOLS <= bundle, f"checker tools not served: {sorted(rs.CHECKER_TOOLS - bundle)}"
    assert rs.SETUP_TOOLS <= bundle, f"setup tools not served: {sorted(rs.SETUP_TOOLS - bundle)}"


def test_reference_tools_list_is_complete():
    """REFERENCE_TOOLS names every tool the reference generators call (read from
    their source), so the bundle check above can't miss one."""
    import re
    called = set()
    for sc in rs.ALL:
        called |= set(re.findall(r'yield\s+"([a-z_0-9]+)"', inspect.getsource(sc.reference)))
    assert called == set(rs.REFERENCE_TOOLS), (sorted(called - rs.REFERENCE_TOOLS),
                                                sorted(rs.REFERENCE_TOOLS - called))


def test_prompts_name_no_tools():
    """The prompts are a user's words: naming a tool would turn a selection test into
    a copying test. One-word names (hole, pad, pocket) are ordinary English and stay
    allowed; a snake_case name in a prompt is a tool's name."""
    bundle = {t for t in _bundle() if "_" in t}
    for sc in rs.ALL:
        words = set(sc.prompt.replace(".", " ").replace(",", " ").split())
        assert not (words & bundle), f"{sc.id} names tool(s) {sorted(words & bundle)}"


def test_expected_values_are_consistent():
    """The checkers' expected volumes, worked by hand in the module, against an
    independent working here."""
    import math
    assert abs(rs.PLATE_VOLUME - 37133.5) < 1, rs.PLATE_VOLUME
    assert abs(rs.FLANGE_VOLUME - 74587.0) < 2, rs.FLANGE_VOLUME
    assert abs(rs.BRACKET_VOLUME - (14400 + 15840 - 2 * math.pi * 16 * 6)) < 1e-6
    assert abs(rs.BOX_VOLUME - 15394.9) < 1, rs.BOX_VOLUME
    assert abs(rs.BAR_DELTA - 0.2679) < 1e-3, rs.BAR_DELTA


# --- server tier (needs mcp) ---------------------------------------------------------

def server_test_live_surface_serves_the_panel():
    with tempfile.TemporaryDirectory() as tmp, _session("bundle", tmp) as s:
        tools = {t["name"]: t for t in s.tools_list()}
    missing = (rs.REFERENCE_TOOLS | rs.CHECKER_TOOLS | rs.SETUP_TOOLS) - set(tools)
    assert not missing, f"the bundle server does not list {sorted(missing)}"
    assert "run_script" not in tools, "run_script is served with the switch off"
    # Every argument a reference passes is one the tool's schema declares.
    used = {
        "add_primitive": {"kind", "w", "d", "h", "r", "placement"}, "boolean_op": {"op", "base", "tool"},
        "fillet_edges": {"handle", "edges", "radius"}, "query_faces": {"handle", "predicate"},
        "shell_solid": {"handle", "faces", "thickness"}, "make_drawing_page": {"name"},
        "add_projection_group": {"page", "body", "views"}, "add_dimension": {"page", "auto"},
        "export_drawing": {"page", "path"}, "fem_set_solver": {"analysis", "kind"},
        "fem_set_material": {"analysis", "body", "material"},
        "fem_add_constraint": {"analysis", "kind", "refs", "force", "direction", "reversed"},
        "fem_mesh": {"analysis", "body", "char_length", "element_order"},
        "register_handle": {"object", "prefix"}, "fem_results": {"analysis"},
        "step_open": {"sidecar_path"}, "export_shape": {"path"}, "mass_properties": {"handle"},
        "list_faces": {"handle"}, "close_document": {"name"}, "fem_run": {"analysis"},
        "fem_new_analysis": {"name"},
    }
    for name, args in used.items():
        props = set((tools[name].get("inputSchema") or {}).get("properties") or {})
        assert args <= props, f"{name}: schema has no {sorted(args - props)}"
    print(f"    bundle surface: {len(tools)} tools")


# --- freecad tier (needs mcp + FreeCAD) ----------------------------------------------

def _freecad_case(sc):
    def case():
        timings = []
        for wrong in (False, True):
            t0 = time.time()
            r = run_trial(lambda ctx, w=wrong: ReplayClient(sc.reference, ctx, wrong=w),
                          "claude-replay", sc, "bundle")
            timings.append(time.time() - t0)
            errs = [t for t in r["trace"] if t["error"]]
            if not wrong:
                assert not errs, f"reference build hit a tool error: {errs}"
                assert r["passed"], f"the correct build FAILED its checker: {r['detail']}"
            else:
                assert not r["passed"], f"GRADER BUG: the wrong build PASSED: {r['detail']}"
            print(f"    {'wrong' if wrong else 'right'}: {'pass' if r['passed'] else 'fail'} — "
                  f"{r['detail']}  ({len(r['trace'])} calls, {timings[-1]:.1f}s)")
    case.__name__ = f"freecad_test_{sc.id}"
    return case


# --- paid tier -----------------------------------------------------------------------

def panel_string(surface, scenarios):
    """What a rate was measured on, so a baseline only compares with a run of the same
    panel. Trials are left out: more trials measure the same rate more precisely."""
    return f"toolsets={surface};scenarios=" + ",".join(sorted(sc.id for sc in scenarios))


def run_suite(client, models, trials, scenarios, surface):
    CACHE_DIR.mkdir(exist_ok=True, parents=True)
    report = {"suite": "scenarios", "trials": trials, "models": models, "toolsets": surface,
              "panel": panel_string(surface, scenarios), "scenarios": [sc.id for sc in scenarios],
              "cells": {}, "failures": []}
    tools = None
    for model in models:
        for sc in scenarios:
            results = []
            for i in range(trials):
                r = run_trial(client, model, sc, surface, tools=tools)
                report.setdefault("tools_offered", r["tools_offered"])
                results.append(r)
                print(f"  {model}/{sc.id}#{i}: {'PASS' if r['passed'] else 'fail'} in {r['turns']} turns, "
                      f"${r['cost_usd']:.3f} — {r['detail']}", flush=True)
                if not r["passed"]:
                    report["failures"].append({"model": model, "scenario": sc.id, "trial": i,
                                               "detail": r["detail"], "turns": r["turns"],
                                               "hit_max_turns": r["hit_max_turns"], "trace": r["trace"]})
                # Written after every trial, so a run the spend cap stops keeps what it paid for.
                REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
            npass = sum(r["passed"] for r in results)
            report["cells"][f"{model}/{sc.id}"] = {
                "pass": npass, "n": trials, "rate": npass / trials,
                "avg_turns": sum(r["turns"] for r in results) / trials,
                "avg_cost": sum(r["cost_usd"] for r in results) / trials,
            }
            REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def print_report(report):
    print("\n" + "=" * 78)
    print(f"Scenario panel ({report['toolsets']} surface, {report.get('tools_offered', '?')} tools, "
          f"{report['trials']} trials/cell)")
    print("=" * 78)
    for m in report["models"]:
        cells = {k.split("/", 1)[1]: c for k, c in report["cells"].items() if k.startswith(m + "/")}
        for sid, c in cells.items():
            print(f"  {m:<24} {sid:<22} {c['pass']}/{c['n']}  avg {c['avg_turns']:.1f} turns  "
                  f"${c['avg_cost'] * c['n']:.3f}")
        p, n = sum(c["pass"] for c in cells.values()), sum(c["n"] for c in cells.values())
        cost = sum(c["avg_cost"] * c["n"] for c in cells.values())
        print(f"  {m:<24} {'TOTAL':<22} {p}/{n} = {p / n:.0%}  ${cost:.3f}")


def paid_main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ERROR: RUN_RELIABILITY=1 but ANTHROPIC_API_KEY not set", file=sys.stderr)
        sys.exit(1)
    import anthropic
    models = [agentkit.resolve_model(m.strip()) for m in
              os.environ.get("ANKUSDRIVE_MODELS", "haiku").split(",") if m.strip()]
    trials = int(os.environ.get("ANKUSDRIVE_TRIALS", "5"))
    report = run_suite(anthropic.Anthropic(), models, trials, _selected(), _surface())
    print_report(report)
    worst = min(sum(c["pass"] for k, c in report["cells"].items() if k.startswith(m + "/"))
                / sum(c["n"] for k, c in report["cells"].items() if k.startswith(m + "/"))
                for m in models)
    if worst < BAR:
        print(f"\nFAIL: weakest model {worst:.0%} < bar {BAR:.0%}")
        sys.exit(1)
    print(f"\nOK: every model >= {BAR:.0%}")


# --- runner --------------------------------------------------------------------------

def _freecad_available():
    try:
        from ankusdrive import client
        path = client._resolve_freecadcmd()
    except Exception:
        return False
    return bool(path and Path(path).exists())


def _tests():
    g = globals()
    out = [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]
    have_mcp = importlib.util.find_spec("mcp") is not None
    if not have_mcp:
        print(f"  SKIP server + freecad tiers — {mcp_skip_reason()}")
        return out
    out.append(("server_test_live_surface_serves_the_panel", server_test_live_surface_serves_the_panel))
    if not _freecad_available():
        print("  SKIP freecad tier — freecadcmd not resolvable")
        return out
    # The free tier replays the on-request scenarios too: their builds and checkers
    # must work before anyone pays to run one.
    out += [(f"freecad_test_{sc.id}", _freecad_case(sc)) for sc in _selected(rs.ALL)]
    return out


def main():
    ensure_mcp_interpreter(__file__, needs=HOST_DEPS)
    if os.environ.get("RUN_RELIABILITY"):
        return paid_main()
    failures, t_suite = [], time.time()
    tests = _tests()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:52s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:52s} ({time.time() - t0:.2f}s)")
    print()
    total = time.time() - t_suite
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(tests)}/{len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
