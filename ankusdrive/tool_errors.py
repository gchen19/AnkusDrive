"""One structured error for every failed tool call (review item 11).

A failed call used to reach the agent as one line of text: ``Error executing tool
<name>: <Type>: <message>``. The message was usually good, but the agent had to guess
from its wording whether the call could be repeated, whether anything had changed in
the model, and what to do next. A worker that timed out, a typo in an argument, a
stale handle and a fillet the kernel refused all looked alike.

Now the error text keeps that first line exactly as it was, and adds one more line:
a JSON object that says the same thing in fields an agent can act on::

    Error executing tool fillet_edges: RuntimeError: BlendCheckFailed: ...
    {"error": {"code": "geometry_failed", "message": "...", "retryable": false,
               "hint": "...", "tool": "fillet_edges", "type": "BlendCheckFailed",
               "rolled_back": true}}

* ``code`` — one of :data:`CODES`. Stable: an agent or a script may branch on it.
* ``message`` — the failure in its own words, without the ``Error executing tool``
  prefix or the host-side ``RuntimeError:`` wrapper.
* ``retryable`` — true only when the same call, unchanged, may succeed if it is sent
  again. Most failures need a change first, so most are false.
* ``hint`` — what to do next, naming AnkusDrive's own tools.
* ``tool`` — the tool that failed. ``type`` — the exception type that failed it
  (the worker's, for a failure inside FreeCAD).
* ``rolled_back`` — present when the worker reported what it undid: the model is as
  it was before the call. ``failed_objects`` — the objects whose recompute failed.

The JSON is always the **last line** of the text, so :func:`parse` (or any client)
can read it back without knowing the message. Nothing else about a failure changes:
the call still comes back as an MCP error result (``isError``), on both SDK lines.

The session journal records the same ``code`` on a failed call's entry as
``error_code``, so a transcript or a release ledger says why each call failed.

Stdlib only, like journal.py, which imports it. Exceptions are recognised by their
class name and marker attributes, not by importing the classes, so this module loads
without the mcp SDK, pydantic or FreeCAD.
"""
from __future__ import annotations

import json
from typing import Any

# code -> (retryable, hint). The hint is what the agent should do next.
CODES: dict[str, tuple[bool, str]] = {
    "invalid_arguments": (False, "The arguments do not match the tool's input schema. "
                                 "Fix the named fields and call again."),
    "invalid_value": (False, "The tool rejected a value. Change it as the message says "
                             "and call again."),
    "unknown_tool": (False, "No tool by that name is loaded. setup_status lists the "
                            "enabled toolsets (ANKUSDRIVE_TOOLSETS)."),
    "unknown_handle": (False, "Handles belong to one workspace and die with its worker. "
                              "list_objects shows the current ones."),
    "not_found": (False, "Something the call names does not exist. Check the name "
                         "against list_objects, list_faces or list_edges."),
    "no_document": (False, "There is no active document. Call new_document or "
                           "open_document first."),
    "file_error": (False, "A file could not be read or written. Check the path and "
                          "its permissions."),
    "geometry_failed": (False, "FreeCAD could not build valid geometry. Change the "
                               "dimensions or references and call again."),
    "solver_failed": (False, "The solver did not produce a result. setup_status shows "
                             "which solvers are installed."),
    "unsupported": (False, "This combination is not supported. Try another option."),
    "workspace_pool_full": (False, "Every workspace slot is in use. Close an idle one "
                                   "with close_workspace, or raise "
                                   "ANKUSDRIVE_MAX_WORKSPACES."),
    "worker_unavailable": (True, "The FreeCAD worker could not start. Call again; if it "
                                 "keeps failing, run setup_status."),
    "outcome_unknown": (False, "The worker stopped answering and was restarted. The call "
                               "may or may not have run, and every open document in "
                               "this workspace is gone. Check session_transcript, reopen "
                               "your files, then decide whether to repeat it."),
    "journal_unavailable": (False, "The formal journal cannot be written, so the call was "
                                   "not run. Fix the journal directory (setup_status "
                                   "reports it) and call again."),
    "journal_unrecorded": (False, "The call ran but is not in the formal journal. Do not "
                                  "repeat it; fix the journal directory first."),
    "operation_failed": (False, "The call failed. Read the message, change what it names "
                                "and call again."),
}

_MAX_DEPTH = 8
_FILE_TYPES = {"FileNotFoundError", "PermissionError", "IsADirectoryError",
               "NotADirectoryError", "FileExistsError", "OSError", "IOError"}
_GEOMETRY_TYPES = {"RecomputeFailed", "BlendCheckFailed", "OCCError", "FreeCADError"}
_GEOMETRY_WORDS = ("invalid solid", "invalid shape", "invalid shell", "empty solid",
                   "null shape", "null/invalid", "invalid/empty", "no valid",
                   "produced no", "not a valid solid", "brep_api",
                   "[strict=true]")


def _chain(exc: BaseException | None):
    """``exc`` and what it was raised from, outermost first (explicit causes, then
    implicit context), at most _MAX_DEPTH links."""
    seen = 0
    while exc is not None and seen < _MAX_DEPTH:
        yield exc
        seen += 1
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def _is_worker_error(exc: BaseException) -> bool:
    return hasattr(exc, "remote_message") and hasattr(exc, "rolled_back")


def _is_validation_error(exc: BaseException) -> bool:
    cls = type(exc)
    return cls.__name__ == "ValidationError" and cls.__module__.startswith("pydantic")


def _clean(text: str, kind: str) -> str:
    text = text.strip()
    # str(KeyError("x")) is "'x'": the quotes are repr noise, not part of the message
    if kind == "KeyError" and len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return text


def _origin(exc: BaseException) -> BaseException:
    """The exception that says what actually went wrong: the worker's error, a
    pydantic ValidationError, or the deepest explicit cause."""
    last = exc
    for link in _chain(exc):
        if _is_worker_error(link) or _is_validation_error(link):
            return link
        if link.__cause__ is None:
            return link
        last = link
    return last


def _code_for(kind: str, message: str) -> str:
    low = message.lower()
    if "unknown handle" in low or low.startswith("no handle "):
        return "unknown_handle"
    if "no active document" in low:
        return "no_document"
    if kind in _FILE_TYPES:
        return "file_error"
    if kind in _GEOMETRY_TYPES:
        return "geometry_failed"
    if kind == "_ModalSolveIncomplete":
        return "solver_failed"
    if kind == "NotImplementedError":
        return "unsupported"
    if kind == "KeyError":
        return "not_found"
    if kind in ("ValueError", "TypeError"):
        return "invalid_value"
    if any(w in low for w in _GEOMETRY_WORDS):
        return "geometry_failed"
    if "workspace pool full" in low:
        return "workspace_pool_full"
    return "operation_failed"


def classify(exc: BaseException, tool: str | None = None) -> dict:
    """The structured error for ``exc``, a failed call's exception as the MCP layer or
    a tool body raised it. Never raises."""
    try:
        return _classify(exc, tool)
    except Exception:                                   # noqa: BLE001 - never break a failure
        retryable, hint = CODES["operation_failed"]
        try:
            message = str(exc)
        except Exception:                               # noqa: BLE001
            message = type(exc).__name__
        out = {"code": "operation_failed", "message": message, "retryable": retryable,
               "hint": hint}
        if tool:
            out["tool"] = tool
        return out


def _classify(exc: BaseException, tool: str | None) -> dict:
    links = list(_chain(exc))
    names = {type(e).__name__ for e in links}
    origin = _origin(exc)
    extra: dict[str, Any] = {}
    if any(getattr(e, "outcome_unknown", False) is True for e in links):
        lost = next(e for e in links if getattr(e, "outcome_unknown", False) is True)
        code, kind, message = "outcome_unknown", type(lost).__name__, str(lost)
    elif "JournalUnavailable" in names:
        code, kind, message = "journal_unavailable", "JournalUnavailable", str(origin)
    elif "JournalWriteError" in names:
        code, kind, message = "journal_unrecorded", "JournalWriteError", str(origin)
    elif _is_validation_error(origin):
        code, kind, message = "invalid_arguments", "ValidationError", str(origin)
    elif "UnknownArgument" in names:
        code, kind, message = "invalid_arguments", "UnknownArgument", str(origin)
    elif _is_worker_error(origin):
        kind = str(origin.type)
        message = _clean(str(origin.remote_message), kind)
        code = _code_for(kind, message)
        if origin.rolled_back:
            extra["rolled_back"] = True
        if origin.failed_objects:
            extra["failed_objects"] = origin.failed_objects
    elif "WorkerDied" in {c.__name__ for e in links for c in type(e).__mro__}:
        code, kind, message = "worker_unavailable", type(origin).__name__, str(origin)
    else:
        kind = type(origin).__name__
        message = str(origin)
        if kind == "ToolError" and message.startswith("Unknown tool: "):
            code = "unknown_tool"
        else:
            message = _clean(message, kind)
            code = _code_for(kind, message)
    retryable, hint = CODES[code]
    out = {"code": code, "message": message, "retryable": retryable, "hint": hint}
    if tool:
        out["tool"] = tool
    out["type"] = kind
    out.update(extra)
    return out


def render(text: str, error: dict) -> str:
    """``text`` (the error line the client already got) with the structured error
    appended as its last line."""
    return f"{text}\n{json.dumps({'error': error}, ensure_ascii=False, default=str)}"


def parse(text: str) -> dict | None:
    """The structured error from a failed call's text, or None when it has none."""
    if not isinstance(text, str):
        return None
    last = text.rstrip().rsplit("\n", 1)[-1]
    try:
        body = json.loads(last)
    except ValueError:
        return None
    err = body.get("error") if isinstance(body, dict) else None
    return err if isinstance(err, dict) and "code" in err else None


def code_of(exc: BaseException | None) -> str | None:
    """Just the code, for the journal. None when there is no exception."""
    if exc is None:
        return None
    return classify(exc).get("code")
