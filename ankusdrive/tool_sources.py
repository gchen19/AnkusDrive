"""Where ``ankusdrive mcp``'s tools are written, for code that reads them with ``ast``.

Most tools are ``@mcp.tool()`` functions in ``ankusdrive/mcp_server.py``. The hand
calculations and pure manufacturing checks are written once, in
``ankusdrive_analysis/mcp_tools.py`` (the functions its ``TOOLS`` table names), and
``mcp_server.py`` registers them from there (issue #573), so they run through the
FreeCAD worker like every other tool.

Code that parses the tools instead of importing the server (the replay exporter and
the static tests) takes them from :func:`tool_defs`, so it sees both files. This
module imports only the standard library, so a test can load it by path.
"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

SERVER = Path(__file__).with_name("mcp_server.py")

# A checkout's copy of the analysis package, used when it is not installed (the same
# fallback ankusdrive/_workspace.py gives the import system).
_CHECKOUT_TOOLS = (Path(__file__).resolve().parents[1] / "packages" / "ankusdrive-analysis"
                   / "src" / "ankusdrive_analysis" / "mcp_tools.py")


def analysis_tools_path() -> Path:
    """``ankusdrive_analysis/mcp_tools.py``: the installed package's, or the checkout's.
    Finding the package does not import it."""
    try:
        spec = importlib.util.find_spec("ankusdrive_analysis")
    except (ImportError, ValueError):
        spec = None
    for loc in (spec.submodule_search_locations or []) if spec else []:
        path = Path(loc) / "mcp_tools.py"
        if path.is_file():
            return path
    if _CHECKOUT_TOOLS.is_file():
        return _CHECKOUT_TOOLS
    raise FileNotFoundError("ankusdrive_analysis/mcp_tools.py: the ankusdrive-analysis "
                            "package is neither installed nor in this checkout")


def _is_mcp_tool(dec: ast.expr) -> bool:
    # @mcp.tool() (a call on an attribute named "tool") or a bare @mcp.tool
    target = dec.func if isinstance(dec, ast.Call) else dec
    return isinstance(target, ast.Attribute) and target.attr == "tool"


def server_defs(path: Path = SERVER) -> dict:
    """``{name: FunctionDef}`` for every ``@mcp.tool()`` written in mcp_server.py."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.name: n for n in tree.body
            if isinstance(n, ast.FunctionDef) and any(_is_mcp_tool(d) for d in n.decorator_list)}


def analysis_names(path: Path | None = None) -> list:
    """The tool names ``mcp_tools.TOOLS`` lists, in order."""
    tree = ast.parse((path or analysis_tools_path()).read_text(encoding="utf-8"))
    for node in tree.body:
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
                and any(getattr(t, "id", None) == "TOOLS" for t in node.targets)):
            return [k.value for k in node.value.keys]
    raise AssertionError(f"{path or analysis_tools_path()} has no TOOLS = {{...}}")


def analysis_defs(path: Path | None = None) -> dict:
    """``{name: FunctionDef}`` for the tools ``mcp_tools.TOOLS`` lists."""
    path = path or analysis_tools_path()
    funcs = {n.name: n for n in ast.parse(path.read_text(encoding="utf-8")).body
             if isinstance(n, ast.FunctionDef)}
    names = analysis_names(path)
    missing = [n for n in names if n not in funcs]
    if missing:
        raise AssertionError(f"{path.name}: TOOLS names {missing}, which it does not define")
    return {n: funcs[n] for n in names}


def tool_defs() -> dict:
    """``{name: FunctionDef}`` for every tool ``ankusdrive mcp`` registers, from both
    files. A name written in both is an error: the server would register it twice."""
    server, analysis = server_defs(), analysis_defs()
    both = sorted(set(server) & set(analysis))
    if both:
        raise AssertionError(f"tools written both in mcp_server.py and in "
                             f"ankusdrive_analysis/mcp_tools.py: {both}")
    return {**server, **analysis}


def tool_segments() -> dict:
    """``{name: source text}`` of every tool :func:`tool_defs` returns, comments and
    all, from whichever file it is written in."""
    out = {}
    for path, defs in ((SERVER, server_defs()), (analysis_tools_path(), analysis_defs())):
        src = path.read_text(encoding="utf-8")
        out.update({name: ast.get_source_segment(src, n) for name, n in defs.items()})
    return out
