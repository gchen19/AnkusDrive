"""
Toy problems for the AnkusDrive MCP server. Each test spins up the server as a
subprocess via the MCP client SDK, exercises one tool, verifies the response.

Needs an interpreter carrying the `mcp` client SDK AND a working FreeCAD: these
tools drive the real worker — documents, primitives, a restart that must clear
state, a CalculiX cantilever solve. The FreeCAD-free "can this interpreter serve
MCP at all" check is a different file, tests/test_mcp_boot.py, which is what the
hosted Windows core-install lane runs on a machine with no FreeCAD. Two files, two
questions; neither replaces the other.

INTERPRETER RESOLUTION (#288). This used to hardcode ``.venv/bin/python3``, which
was wrong three ways: POSIX-only, so Windows could not run the file at all even
though the MCP surface is fully supported there; dependent on a ``.venv`` existing
inside the repo, which is false for a pip/pipx install and for any git worktree;
and free to disagree with the interpreter actually running the test. It now uses
``tests/_mcp_python.py`` (shared with test_mcp_boot.py since #317): this
interpreter if it has ``mcp``, else re-exec into the first probed candidate that
does, else SKIP listing every interpreter it asked.

Run:  python3 tests/test_mcp.py        (any interpreter with `mcp` importable)
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper

from _mcp_python import ensure_mcp_interpreter, is_error as _is_error  # noqa: E402

_tried = ensure_mcp_interpreter(__file__)
if _tried is not None:
    print("SKIP tests/test_mcp.py — the `mcp` client SDK is not importable in any "
          "interpreter here. Tried: " + ", ".join(str(c) for c in _tried) +
          ". Install the host deps (pip install -e .) to run this suite.")
    raise SystemExit(0)

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import get_default_environment, stdio_client  # noqa: E402


# Whatever interpreter got here has `mcp`, so it can serve as well as call.
SERVER_PYTHON = sys.executable

SERVER_PARAMS = StdioServerParameters(
    command=SERVER_PYTHON,
    args=["-m", "ankusdrive", "mcp"],
    cwd=str(REPO),
    # env=None makes stdio_client spawn the server with a SCRUBBED default
    # environment, not the caller's — so every ANKUSDRIVE_* override (a hosted
    # runner's freecadcmd, a runner .env's solver paths) silently vanished and
    # the suite tested a server with amnesia about the machine's wiring. It
    # passed anyway wherever FreeCAD was findable by PATH or glob luck; hosted
    # Windows, where the wiring exists ONLY as env vars, was the first machine
    # honest enough to fail. Forward them the way a real MCP host's config does.
    env={**get_default_environment(),
         **{k: v for k, v in os.environ.items() if k.startswith("ANKUSDRIVE_")},
         # run_script is off by default since 0.6.0; this suite lists and calls it, so
         # it opts in the way a user would. tests/test_run_script_gate.py covers off.
         "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "true"},
)


def _text_payload(result):
    """Pull the JSON / text out of a CallToolResult."""
    assert not _is_error(result), f"tool error: {result}"
    parts = []
    for c in result.content:
        if hasattr(c, "text"):
            parts.append(c.text)
    return "".join(parts)


async def _with_session(fn, params=SERVER_PARAMS):
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


# --- tests --------------------------------------------------------------------

async def _test_list_tools(session):
    tools = await session.list_tools()
    names = {t.name for t in tools.tools}
    expected = {
        "ping", "version", "new_document", "open_document", "save_document",
        "list_objects", "add_primitive", "boolean_op", "export_shape",
        "run_script", "fem_cantilever_demo",
    }
    assert expected <= names, f"missing tools: {expected - names}"


async def _test_ping(session):
    r = await session.call_tool("ping", {})
    assert "pong" in _text_payload(r)


async def _test_version(session):
    r = await session.call_tool("version", {})
    payload = _text_payload(r)
    assert "1.1" in payload, payload
    assert "3.11" in payload, payload


async def _test_session_state_persists(session):
    """Two tool calls in one session must see the same ActiveDocument."""
    await session.call_tool("new_document", {"name": "mcpstate"})
    await session.call_tool("add_primitive", {"kind": "box", "w": 10, "d": 10, "h": 10})
    r = await session.call_tool("list_objects", {})
    payload = _text_payload(r)
    assert "Part::Box" in payload, payload


async def _test_cad_chain(session):
    """Make a box, make a cylinder, cut — all through MCP."""
    await session.call_tool("new_document", {"name": "mcpchain"})
    box_r = await session.call_tool(
        "add_primitive",
        {"kind": "box", "w": 20, "d": 20, "h": 20},
    )
    box = json.loads(_text_payload(box_r))
    cyl_r = await session.call_tool(
        "add_primitive",
        {"kind": "cylinder", "r": 5, "h": 20, "placement": [10, 10, 0]},
    )
    cyl = json.loads(_text_payload(cyl_r))
    cut_r = await session.call_tool(
        "boolean_op",
        {"op": "cut", "base": box["handle"], "tool": cyl["handle"]},
    )
    cut = json.loads(_text_payload(cut_r))
    expected = 20 * 20 * 20 - 3.14159 * 25 * 20
    assert abs(cut["volume"] - expected) / expected < 0.01


async def _test_export_roundtrip(session):
    with tempfile.TemporaryDirectory() as tmp:
        fcstd = os.path.join(tmp, "r.FCStd")
        step = os.path.join(tmp, "r.step")
        await session.call_tool("new_document", {"name": "roundtrip"})
        await session.call_tool("add_primitive", {"kind": "box", "w": 10, "d": 10, "h": 10})
        await session.call_tool("save_document", {"path": fcstd})
        assert os.path.isfile(fcstd)
        await session.call_tool("export_shape", {"path": step})
        assert os.path.getsize(step) > 0
        with open(step, encoding="utf-8") as f:
            assert "ISO-10303" in f.read(100)


async def _test_run_script_tool(session):
    r = await session.call_tool("run_script", {
        "code": (
            "doc = App.newDocument('mcpscript')\n"
            "b = doc.addObject('Part::Box', 'B')\n"
            "b.Length = 3; b.Width = 4; b.Height = 5\n"
            "doc.recompute()\n"
            "__result__ = {'volume': b.Shape.Volume}\n"
        ),
    })
    payload = _text_payload(r)
    assert "60" in payload, payload


async def _test_tool_error_returns_cleanly(session):
    """A failing tool call must not crash the session; subsequent calls still work."""
    r = await session.call_tool("boolean_op", {"op": "cut", "base": "nope_1", "tool": "nope_2"})
    assert _is_error(r), "expected error result, got success"
    r2 = await session.call_tool("ping", {})
    assert "pong" in _text_payload(r2)


async def _test_restart_worker_clears_state(session):
    """restart_worker must drop all in-process state: an open document and
    handle from before the restart should be gone after."""
    await session.call_tool("new_document", {"name": "before_restart"})
    box_r = await session.call_tool(
        "add_primitive", {"kind": "box", "w": 5, "d": 5, "h": 5},
    )
    box = json.loads(_text_payload(box_r))
    assert box["handle"], box

    rr = await session.call_tool("restart_worker", {})
    payload = json.loads(_text_payload(rr))
    assert payload["restarted"] is True, payload
    assert payload["freecad"], payload

    docs_r = await session.call_tool("list_documents", {})
    docs_text = _text_payload(docs_r)
    docs = json.loads(docs_text) if docs_text else []
    assert all(d["name"] != "before_restart" for d in docs), docs

    # Stale handle should now be unknown.
    bad = await session.call_tool("get_object", {"handle": box["handle"]})
    assert _is_error(bad), f"expected stale handle to fail, got: {bad}"

    # Worker is healthy: ping responds, can create a fresh doc.
    pong = await session.call_tool("ping", {})
    assert "pong" in _text_payload(pong)


async def _test_fem_cantilever_tool(session):
    with tempfile.TemporaryDirectory() as tmp:
        r = await session.call_tool(
            "fem_cantilever_demo",
            {"mesh_size": 500.0, "workdir": tmp},
        )
        payload = _text_payload(r)
        data = json.loads(payload)
        assert data["nodes"] > 0
        assert data["max_displacement_mm"] > 0
        assert data["max_vonmises_mpa"] > 0
        print(f"    FEM via MCP: nodes={data['nodes']} "
              f"|u|max={data['max_displacement_mm']:.4f}mm "
              f"vM_max={data['max_vonmises_mpa']:.2f}MPa")


async def _test_setup_surface(session):
    # issue #202: the agent-guided setup surface — a status tool, a canned prompt,
    # and a resource, all read-only.
    status = json.loads(_text_payload(
        await session.call_tool("setup_status", {})))
    assert status["platform"]["system"], status
    assert "freecad" in status and "path" in status["freecad"], status
    fams = status["solvers"]["families"]
    assert fams, status
    for fam, info in fams.items():
        assert "any_available" in info, (fam, info)
        if not info["any_available"]:
            # every unavailable family must carry an actionable fix on its solvers
            states = [status["solvers"]["solvers"][s] for s in info["solvers"]]
            assert any(st.get("install_hint") or st.get("wire_hint")
                       for st in states), (fam, states)
    prompts = await session.list_prompts()
    assert "diagnose_setup" in {p.name for p in prompts.prompts}, prompts
    got = await session.get_prompt("diagnose_setup", {})
    text = "".join(m.content.text for m in got.messages
                   if hasattr(m.content, "text"))
    assert "setup_status" in text, text
    resources = await session.list_resources()
    assert any(str(r.uri) == "ankusdrive://setup" for r in resources.resources), resources
    read = await session.read_resource("ankusdrive://setup")
    body = "".join(c.text for c in read.contents if hasattr(c, "text"))
    assert "Solver families:" in body and "platform:" in body, body[:400]


async def _test_a_study_checks_the_conditions_of_a_disabled_tool(_):
    """A study may measure with a tool whose family is off; it is not registered then, and
    a misspelled condition went through unread."""
    params = SERVER_PARAMS.model_copy(update={
        "env": {**SERVER_PARAMS.env, "ANKUSDRIVE_TOOLSETS": "core,simulation"}})

    async def study(session):
        assert "beam_buckling" not in {t.name for t in (await session.list_tools()).tools}
        return await session.call_tool("study_submit", {
            "variables": [{"name": "b", "values": [10, 20]}],
            "responses": [{"name": "a", "tool": "beam_buckling", "metric": "area_mm2", "conditions": {
                "length_mm": 500, "width_mm": "$b", "height_mm": 80, "youngs_gpa": 210,
                "lod_n": 3000}}]})

    r = await _with_session(study, params)
    assert _is_error(r) and "lod_n" in str(r), r


# --- runner -------------------------------------------------------------------

ASYNC_TESTS = [
    ("test_list_tools", _test_list_tools),
    ("test_setup_surface", _test_setup_surface),
    ("test_study_checks_disabled_tools", _test_a_study_checks_the_conditions_of_a_disabled_tool),
    ("test_ping", _test_ping),
    ("test_version", _test_version),
    ("test_session_state_persists", _test_session_state_persists),
    ("test_cad_chain", _test_cad_chain),
    ("test_export_roundtrip", _test_export_roundtrip),
    ("test_run_script_tool", _test_run_script_tool),
    ("test_tool_error_returns_cleanly", _test_tool_error_returns_cleanly),
    ("test_restart_worker_clears_state", _test_restart_worker_clears_state),
    ("test_fem_cantilever_tool", _test_fem_cantilever_tool),
]


async def _run_one(name, fn):
    t0 = time.time()
    try:
        await _with_session(fn)
    except Exception as e:
        return (name, time.time() - t0, e, traceback.format_exc())
    return (name, time.time() - t0, None, None)


async def _amain():
    results = []
    for name, fn in ASYNC_TESTS:
        results.append(await _run_one(name, fn))
    return results


def main():
    t_suite = time.time()
    results = asyncio.run(_amain())
    failures = [(n, e, tb) for n, _, e, tb in results if e]
    for name, dt, err, _ in results:
        status = "FAIL" if err else "PASS"
        msg = f"  {type(err).__name__}: {err}" if err else ""
        print(f"  {status} {name:40s} ({dt:.2f}s){msg}")

    print()
    if failures:
        print(f"== {len(failures)}/{len(results)} failed  ({time.time() - t_suite:.1f}s) ==")
        for name, _, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(results)}/{len(results)} passed  ({time.time() - t_suite:.1f}s) ==")


if __name__ == "__main__":
    main()
