"""``ankusdrive-analysis mcp``: the analysis package's own MCP server (issue #573).

It serves, with no FreeCAD and no worker process:

* the hand calculations and pure manufacturing checks in :mod:`.mcp_tools`, which
  have the same names, parameters and docstrings as the ``ankusdrive`` tools they
  copy, and give the same answers;
* ``sidecar_check`` and ``sidecar_requirements``, which read an
  ``ankusdrive.sidecar/1`` file (see docs/SIDECAR.md);
* ``geometry_backends``, which lists the geometry backends installed (see
  :mod:`.backends`), and ``step_check``, which opens a sidecar's STEP file with one
  and checks what geometry alone answers (see :mod:`.step_geometry`).

The server speaks MCP over stdio, on either line of the ``mcp`` SDK (1.10 and up, or
2.x), like ``ankusdrive mcp`` does.
"""
from __future__ import annotations

import argparse
import functools
import math
import sys
from pathlib import Path

from . import __version__
from . import _unknown_args
from . import backends as _backends
from . import mcp_tools
from . import sidecar as _sidecar

SERVER_NAME = "ankusdrive-analysis"

INSTRUCTIONS = (
    "Engineering hand calculations, manufacturing checks and analysis-sidecar checks, "
    "run in-process with no CAD program. Lengths are millimetres unless a parameter "
    "name says otherwise. Each result says how far to trust it (fidelity, band_pct) "
    "and, where a calculation is only a screen, which solver to escalate to.")


# --- sidecar tools -------------------------------------------------------------------

def sidecar_check(sidecar_path: str, check_step: bool = True) -> dict:
    """Check an ankusdrive.sidecar/1 file (the JSON beside a STEP export that names
    materials, face regions, loads, constraints and requirements). Validates it
    against the schema and its cross-references, and with check_step (default true)
    that the STEP file it names has the SHA-256 it was written for. Faces are NOT
    bound to the geometry here: that needs a geometry backend.

    Args: sidecar_path (a relative path is from the server's working directory),
    check_step.

    Returns {ok, sidecar, step_file, step_checked, problems:[{path, message}]}, and
    when the file validates also {bodies, regions, load_cases, requirements}."""
    path = Path(sidecar_path).expanduser()
    out: dict = {"ok": False, "sidecar": str(path), "step_file": None,
                 "step_checked": False, "problems": []}
    try:
        doc = _sidecar.load(path)
    except _sidecar.SidecarError as exc:
        out["problems"] = [{"path": p.get("path") or "/", "message": p["message"]}
                           for p in exc.problems]
        return out
    step = _sidecar.step_path(doc, path)
    out["step_file"] = str(step)
    if check_step:
        out["problems"] = _sidecar.check_step_file(doc, step)
        out["step_checked"] = True
    cases = {load.get("load_case", "default") for load in doc.get("loads", [])}
    out.update(
        ok=not out["problems"],
        bodies=[b["id"] for b in doc["geometry"]["bodies"]],
        regions=sorted(doc["regions"]),
        load_cases=sorted(cases),
        requirements=[r["id"] for r in doc.get("requirements", [])])
    return out


def sidecar_requirements(sidecar_path: str, results: list[dict],
                         check_step: bool = True) -> dict:
    """Judge results against an ankusdrive.sidecar/1 file's requirements. Each
    result is {quantity, value, region?, body?, load_case?} in the units the
    sidecar spec gives each quantity (max_von_mises MPa, max_displacement mm, mass kg, ...).
    A requirement takes the results with its quantity, region, body and load case;
    with several, the worst one is checked. A requirement no result answers is
    reported as unanswered, never as a pass. With check_step (default true) the
    STEP file must still have the hash the sidecar was written for; if it does not,
    the sidecar may describe other geometry, and passed is null unless a
    requirement fails, which still gives false.

    Args: sidecar_path, results, check_step.

    Returns {ok, passed (false when any requirement fails; otherwise null when any
    is unanswered, the sidecar has no requirements, or the STEP check fails; else
    true), failed:[id], unanswered:[id],
    step_problems:[{path, message}], requirements:[{id, quantity, unit, comparison,
    limit, value, passed, margin, region?, body?, load_case?, results?}]}."""
    path = Path(sidecar_path).expanduser()
    doc = _sidecar.load(path)
    for i, row in enumerate(results):
        if not isinstance(row, dict) or "quantity" not in row or "value" not in row:
            raise ValueError(f"results[{i}] needs a quantity and a value, got {row!r}")
        value = row["value"]
        # A NaN would make the worst-of-several check depend on row order, a string
        # fails deep inside the comparison, and True would count as 1.
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)):
            raise ValueError(f"results[{i}].value must be a finite number in the "
                             f"quantity's unit, got {value!r}")
    step_problems = (_sidecar.check_step_file(doc, _sidecar.step_path(doc, path))
                     if check_step else [])
    return {"ok": True, **_verdict(doc, results, step_problems)}


def _verdict(doc: dict, results: list[dict], step_problems: list) -> dict:
    """sidecar_requirements' judgement, which step_check gives too."""
    rows = _sidecar.check_requirements(doc, results)
    failed = [r["id"] for r in rows if r["passed"] is False]
    unanswered = [r["id"] for r in rows if r["passed"] is None]
    if failed:
        passed = False
    elif unanswered or not rows or step_problems:
        passed = None                     # nothing checked is never a pass
    else:
        passed = True
    return {"passed": passed, "failed": failed, "unanswered": unanswered,
            "step_problems": step_problems, "requirements": rows}


def step_check(sidecar_path: str, check_step: bool = True) -> dict:
    """Open the STEP file an ankusdrive.sidecar/1 file names, with a geometry backend
    (see geometry_backends), and check it against the sidecar: every body binds to
    one solid and every region to its faces, then each body's volume and mass (from
    its material's density) and the clearances are measured and the requirements
    those answer are judged. A body's min_clearance is how close any other body
    comes; a region's, how close any body other than its own comes; neither, any
    two bodies. FEM quantities stay unanswered: pass this call's results with the
    FEM results to sidecar_requirements. Any binding problem refuses the whole
    check: {ok: false, stage (sidecar, step_file, bodies or regions), problems}.

    Args: sidecar_path, check_step (the STEP file must have the sidecar's SHA-256).

    Returns {ok, backend, sidecar, step_file, bodies:{id: {solid, volume_mm3, mass_kg?,
    density_kg_m3?, centroid, material}}, regions:{name: {faces, bound_by}},
    pairs:[{a, b, status, clearance_mm, overlap_volume_mm3?}], interfering:[[a, b]],
    results:[{quantity, value, body?, region?}], notes, and sidecar_requirements'
    passed, failed, unanswered, requirements}."""
    from . import step_geometry as _geo

    result, state = _geo.bind(_geo.pick_backend(), sidecar_path, check_step)
    if state is None:
        return result
    try:
        measured = _geo.measure(state)
    finally:
        _geo.close(state)
    bodies = {bid: measured["bodies"][bid] for bid in result["bodies"]}
    return {**result, **measured, "bodies": bodies,
            **_verdict(state["doc"], measured["results"], [])}


def geometry_backends() -> dict:
    """List the geometry backends installed for the analysis server: packages that
    open STEP files for it, registered under the 'ankusdrive_analysis.backends'
    entry point. A backend that fails to load or cannot run here is listed with the
    reason.

    Returns {group, backends:[{name, entry_point, ok, version?, reason?}]}."""
    return {"group": _backends.ENTRY_POINT_GROUP,
            "backends": _backends.describe(_backends.discover())}


# name -> (function, display title). Read-only and closed-world, like mcp_tools.TOOLS.
OWN_TOOLS = {
    "sidecar_check": (sidecar_check, "Sidecar Check"),
    "sidecar_requirements": (sidecar_requirements, "Sidecar Requirements"),
    "geometry_backends": (geometry_backends, "Geometry Backends"),
    "step_check": (step_check, "STEP Check"),
}


def all_tools() -> dict:
    """Every tool this server serves: name -> (function, title)."""
    dup = set(mcp_tools.TOOLS) & set(OWN_TOOLS)
    if dup:
        raise RuntimeError(f"tool defined twice: {sorted(dup)}")
    return {**mcp_tools.TOOLS, **OWN_TOOLS}


# --- the server ----------------------------------------------------------------------

def _sdk():
    """The server class and ToolError of whichever ``mcp`` SDK line is installed.

    mcp 2.0 renamed ``mcp.server.fastmcp.FastMCP`` to ``mcp.server.mcpserver.MCPServer``
    and left the old module raising ModuleNotFoundError (the ankusdrive #516 notes)."""
    try:
        from mcp.server.mcpserver import MCPServer as Server
        from mcp.server.mcpserver.exceptions import ToolError
    except ModuleNotFoundError:
        from mcp.server.fastmcp import FastMCP as Server
        from mcp.server.fastmcp.exceptions import ToolError
    return Server, ToolError


def _messages_reach_the_client(server, tool_error) -> None:
    """Send a failed call's own message to the client on both SDK lines.

    mcp 1.x reports any exception as ``Error executing tool <name>: <message>``; 2.x
    does that only for a ToolError and sends the bare ``Error executing tool <name>``
    for anything else, which leaves an agent nothing to fix. The tools here fail by
    raising ValueError and the like, so the message is rebuilt as a ToolError."""
    manager = server._tool_manager
    original = manager.call_tool

    @functools.wraps(original)
    async def call_tool(name, arguments, context=None, *a, **kw):
        try:
            _unknown_args.refuse(manager._tools.get(name), name, arguments)
            return await original(name, arguments, context, *a, **kw)
        except Exception as exc:
            if isinstance(exc, tool_error) and exc.__cause__ is None:
                raise
            if any(c.__name__ in ("MCPError", "McpError") for c in type(exc).__mro__):
                raise
            cause = exc.__cause__ if exc.__cause__ is not None else exc
            if isinstance(cause, tool_error):
                raise
            text = str(cause) or type(cause).__name__
            raise tool_error(f"Error executing tool {name}: {text}") from cause

    manager.call_tool = call_tool


def _untitled(schema):
    """A JSON schema with the ``title`` keys pydantic makes from parameter names removed, so
    this server's ``tools/list`` matches ankusdrive mcp's (which drops them, #609)."""
    if not isinstance(schema, dict):
        return schema
    out = {k: v for k, v in schema.items() if k != "title"}
    for key in ("properties", "$defs"):            # names of parameters, one of which may be `title`
        if isinstance(out.get(key), dict):
            out[key] = {name: _untitled(s) for name, s in out[key].items()}
    for key in ("anyOf", "oneOf", "allOf"):
        if isinstance(out.get(key), list):
            out[key] = [_untitled(s) for s in out[key]]
    for key in ("items", "additionalProperties"):
        if key in out:
            out[key] = _untitled(out[key])
    return out


def build_server():
    """The MCP server, with every tool registered and annotated."""
    from mcp.types import ToolAnnotations

    Server, ToolError = _sdk()
    server = Server(SERVER_NAME, instructions=INSTRUCTIONS)
    for name, (fn, title) in all_tools().items():
        server.tool(name=name)(fn)
        tool = server._tool_manager._tools[name]
        tool.title = title
        tool.annotations = ToolAnnotations(title=title, readOnlyHint=True,
                                           openWorldHint=False)
    _messages_reach_the_client(server, ToolError)
    for tool in server._tool_manager._tools.values():
        tool.parameters = _untitled(tool.parameters)
    return server


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="ankusdrive-analysis",
        description="AnkusDrive's CAD-neutral engineering analysis (issue #573).")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("mcp", help="serve the analysis tools over MCP (stdio)")
    sub.add_parser("version", help="print the package version")
    sub.add_parser("tools", help="list the tools the MCP server serves")
    args = ap.parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "tools":
        for name, (_fn, title) in sorted(all_tools().items()):
            print(f"{name:28} {title}")
        return 0
    build_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
