"""The tests' handle on ankusdrive/tool_sources.py: every tool ``ankusdrive mcp``
registers, parsed with ``ast`` from mcp_server.py and from the analysis package's
mcp_tools.py (#573).

Loaded by path, so a test that imports neither the server nor the package (and needs
no FreeCAD, no mcp) can use it: tool_sources imports only the standard library.
"""
import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "ankusdrive" / "tool_sources.py"
_spec = importlib.util.spec_from_file_location("_ankusdrive_tool_sources", _PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

SERVER = _mod.SERVER
analysis_tools_path = _mod.analysis_tools_path
server_defs = _mod.server_defs
analysis_names = _mod.analysis_names
analysis_defs = _mod.analysis_defs
tool_defs = _mod.tool_defs
tool_segments = _mod.tool_segments

# What a tool body calls to reach the worker handler of the name it passes first:
# _call in mcp_server.py, _run in mcp_tools.py (which ankusdrive binds to _call).
DISPATCH = ("_call", "_run")
