"""The MCP server boots over stdio and advertises its tools — WITHOUT FreeCAD (#279).

This is the step where #279's reporter got stuck: `pip install` succeeded, but
"the MCP step" never came up, and nothing in the install path proved the server
could speak stdio at all. That failure has two shapes, and both pass `ankusdrive
ping`/`doctor`:

  * a bad dependency resolve — mcp 2.0.0 dropped ``mcp.server.fastmcp`` (#277), so
    a server that imported only it died at start while ping/doctor kept working
    (the server now serves on both SDK lines, #516);
  * a Python the resolved dep set doesn't actually support, which is only visible
    once something imports it.

So this test spawns the REAL server (``<this python> -m ankusdrive mcp``) with
FreeCAD deliberately pointed at a nonexistent path, completes the MCP
``initialize`` handshake, and lists tools. Everything up to and including
``tools/list`` is host-side only — the worker boots lazily on the first tool
CALL — so a green result here means "this interpreter can serve MCP", which is
exactly what the Windows core-install lane needs to assert on a runner with no
FreeCAD installed.

INTERPRETER RESOLUTION (#317). The interpreter that starts this file is not
necessarily one that can import ``mcp``: on the self-hosted Linux runner
``run_all.sh`` hands it ``.venv/bin/python3``, which ``tests/setup_local.sh`` makes a
symlink to FreeCAD's bundled python — numpy and Pillow, never ``mcp`` — so this
test used to SKIP there on every run while the lane reported green. It now uses
``tests/_mcp_python.py``, shared with test_mcp.py: this interpreter if it has
``mcp``, else re-exec into the first probed candidate that does (repo venv, then
``python3``/``python`` from PATH). It SKIPs, naming every interpreter it asked, only
when ``mcp`` is importable in none of them.

Run:  python3 tests/test_mcp_boot.py     (any interpreter; it finds one with `mcp`)
"""
import asyncio
import os
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper

from _mcp_python import ensure_mcp_interpreter  # noqa: E402

# None = this interpreter has `mcp`; else the list asked (the re-exec, when one
# qualifies, happens inside and never returns here).
_TRIED = ensure_mcp_interpreter(__file__)
if _TRIED is None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
else:
    ClientSession = None

# A path that cannot exist, so the server has to boot with FreeCAD unresolved. The
# whole point is that stdio serving does NOT depend on the CAD backend.
_NO_FREECAD = str(REPO / "_no_such_freecadcmd_for_test")

# Tools every build advertises; a subset check keeps this from being a churn magnet
# while still failing if the registry didn't load.
_EXPECT = {"ping", "version", "new_document", "add_primitive", "export_shape",
           "fem_cantilever_demo"}


def _server_params():
    # sys.executable, not a hardcoded .venv/bin/python3: this must run from the venv
    # on Linux/macOS AND from .venv\Scripts\python.exe on Windows, and in CI from
    # whatever interpreter the matrix picked.
    env = dict(os.environ)
    env["ANKUSDRIVE_FREECADCMD"] = _NO_FREECAD
    return StdioServerParameters(
        command=sys.executable, args=["-m", "ankusdrive", "mcp"],
        cwd=str(REPO), env=env,
    )


async def _handshake():
    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            return init, {t.name for t in tools.tools}


def test_stdio_initialize_and_list_tools_without_freecad():
    """`python -m ankusdrive mcp` completes the MCP handshake and lists its tools on a
    box with no FreeCAD — the check the Windows core-install CI lane runs."""
    assert not os.path.exists(_NO_FREECAD), "fixture path must not exist"
    init, names = asyncio.run(asyncio.wait_for(_handshake(), timeout=120))
    # serverInfo on mcp 1.x, server_info on mcp 2.x (#516).
    info = getattr(init, "server_info", None) or getattr(init, "serverInfo", None)
    assert info is not None and info.name, init
    missing = _EXPECT - names
    assert not missing, f"MCP server advertised no {sorted(missing)} (got {len(names)} tools)"
    # The registry is large; a handful of tools would mean a half-loaded module.
    assert len(names) >= 200, f"only {len(names)} tools advertised — registry did not load"


def test_server_class_matches_installed_sdk_major():
    """The server class comes from ankusdrive/_mcp_compat.py: MCPServer on mcp 2.x,
    FastMCP on 1.x (#516). Fail here, naming the resolved version, if the installed
    SDK is a major the compat layer does not know (the #277 shape) rather than at a
    user's MCP host."""
    from importlib.metadata import version
    from ankusdrive import _mcp_compat
    installed = int(version("mcp").split(".")[0])
    assert installed in (1, 2), (
        f"mcp {version('mcp')} is a major AnkusDrive has not been ported to; "
        "pyproject pins mcp<3 (#516), so this resolve is wrong"
    )
    assert _mcp_compat.MAJOR == installed, (_mcp_compat.MAJOR, version("mcp"))
    expected = "MCPServer" if installed >= 2 else "FastMCP"
    assert _mcp_compat.Server.__name__ == expected, _mcp_compat.Server


async def _calls(calls):
    async with stdio_client(_server_params()) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return [await session.call_tool(name, args) for name, args in calls]


def test_tool_error_text_and_workspace_pin_reach_the_client():
    """Two call-path properties that must hold on both SDK lines (#516), checked over
    stdio with tools that need no FreeCAD:

      * a tool that raises reports its own message, then one line of structured
        error (ankusdrive.tool_errors). mcp 2.x sends only
        "Error executing tool <name>" for an exception that is not a ToolError;
        _mcp_compat.as_tool_error restores the 1.x text the agent needs to recover.
      * a per-call `workspace` pin reaches the tool body. On mcp 2.x the body runs
        in an anyio worker thread, so this is the contextvar crossing the thread."""
    import json

    from _mcp_python import is_error
    bad, pinned = asyncio.run(asyncio.wait_for(_calls([
        ("use_workspace", {"name": ""}),
        ("list_workspaces", {"workspace": "boot_pin"}),
    ]), timeout=120))
    assert is_error(bad), bad
    text = bad.content[0].text
    first, structured = text.split("\n", 1)
    assert first == ("Error executing tool use_workspace: "
                     "workspace name must be a non-empty string"), text
    # ... and the structured error line after it, the same on both SDK lines
    err = json.loads(structured)["error"]
    assert err["code"] == "invalid_value" and err["tool"] == "use_workspace", err
    assert err["message"] == "workspace name must be a non-empty string", err
    assert err["retryable"] is False and err["hint"], err
    assert not is_error(pinned), pinned
    body = json.loads(pinned.content[0].text)
    assert body["current"] == "boot_pin" and body["selected"] == "default", body


# --- runner -------------------------------------------------------------------

def _discover():
    g = globals()
    return [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]


def main():
    if ClientSession is None:
        print("  SKIP test_mcp_boot — the `mcp` package is not importable in any "
              "interpreter here. Tried: " + ", ".join(str(c) for c in _TRIED) +
              ". Install the host deps (pip install -e .) to run this test.")
        return
    failures = []
    t_suite = time.time()
    for name, fn in _discover():
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:60s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:60s} ({time.time() - t0:.2f}s)")
    print()
    if failures:
        print(f"== {len(failures)}/{len(_discover())} failed  ({time.time() - t_suite:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(_discover())}/{len(_discover())} passed  ({time.time() - t_suite:.1f}s) ==")


if __name__ == "__main__":
    main()
