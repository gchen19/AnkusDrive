"""
AnkusDrive MCP server — exposes the worker handlers as MCP tools over stdio.

A Worker (a freecadcmd process with its own App.ActiveDocument + handle
registry) is spawned lazily and reused across tool calls, so document state
persists across an MCP session (the whole point).

**SDK lines (issue #516).** The server object comes from ``_mcp_compat``: mcp
2.x's ``MCPServer`` or mcp 1.x's ``FastMCP``, which register tools the same way.
See that module for the two behaviors it reconciles (crash text, field names).

**Concurrency (issue #167).** On mcp 2.x, ``MCPServer`` runs every sync tool in
an anyio worker thread, so a client can have several tool calls executing at
once. (mcp 1.x's FastMCP calls a sync tool directly on the event-loop thread,
so there calls run one at a time, except the two that wait for a job, which
``_mcp_compat.run_in_threads`` moves off it; the safeguards below cost nothing there.)
The per-call ``workspace`` pin is a contextvar set in ``_pin_call_workspace``'s
async wrapper; ``anyio.to_thread.run_sync`` copies the context into the worker
thread, so the pin reaches the tool body. Two safeguards keep concurrent calls
from corrupting the single-worker protocol:

  * Worker.call() is internally serialized (see client.py), so two threads can
    never interleave stdin writes / stdout reads on one process.
  * The server keeps a *pool* of named workspaces — `dict[str, Worker]`. Each
    concurrent agent passes its own `workspace=<name>` on every tool call (a
    per-call pin; `use_workspace` is server-wide) and gets an isolated
    freecadcmd process; handles and documents do NOT cross
    workspaces. A client that never calls `use_workspace` sees exactly the old
    single-worker behavior (everything routes to the "default" workspace).

The pool is capped (ANKUSDRIVE_MAX_WORKSPACES, default 4) and idle-reaped
(ANKUSDRIVE_WORKSPACE_IDLE_S, default 900s) so abandoned workspaces don't leak
freecadcmd processes. See `use_workspace` / `list_workspaces` / `close_workspace`
and docs/MULTI_AGENT.md.

Run:   .venv/bin/python3 -m ankusdrive mcp
"""
import atexit
import base64
import contextvars
import functools
import inspect
import math
import os
import threading
import time
from typing import Annotated, Any

from pydantic import Field

from .client import Worker, WorkerDied, WorkerError, WorkerLost
from ._mcp_compat import Server as _Server, ToolError as _ToolError, as_tool_error as _as_tool_error
from ._mcp_compat import drop_schema_titles as _drop_schema_titles, run_in_threads as _run_in_threads
from . import tool_errors as _tool_errors
from . import render as _render
from . import fcstd_provenance as _fcstd_prov
from . import toolsets as _toolsets
from .analysis import mcp_tools as _analysis_tools   # tools written once (#573)


mcp = _Server("ankusdrive", instructions=_toolsets.instructions())

# --- workspace pool -----------------------------------------------------------
#
# Each workspace name maps to its own Worker (freecadcmd process). The default
# workspace preserves the historical single-agent behavior byte-for-byte: a
# client that never touches use_workspace only ever hits "default".

DEFAULT_WORKSPACE = "default"

# Explicit, env-overridable knobs (issue #167 scoping) — no silent magic number.
# Cap: how many concurrent workspaces (freecadcmd processes) may be live at once.
# Idle reap: a workspace untouched for this many seconds is shut down on the next
# pool access (0 disables reaping). The default workspace is never reaped.
_MAX_WORKSPACES = max(1, int(os.environ.get("ANKUSDRIVE_MAX_WORKSPACES", "4")))
_IDLE_REAP_S = float(os.environ.get("ANKUSDRIVE_WORKSPACE_IDLE_S", "900"))

_workers: dict[str, Worker] = {}
_last_used: dict[str, float] = {}
_pool_lock = threading.Lock()
# Worker calls currently running per workspace. The idle reaper never touches a
# workspace with one in flight: _last_used is stamped when a call STARTS, so without
# this a single long call (open_document allows 7200 s, a solve longer than the
# 900 s idle limit) looked idle and was killed mid-call when another workspace
# spawned. Own lock, never held while taking _pool_lock (the reaper takes it inside
# _pool_lock), so a worker spawn holding the pool lock never blocks a call's
# bookkeeping.
_inflight: dict[str, int] = {}
_inflight_lock = threading.Lock()

# The workspace subsequent tool calls route to. Process-global and mutated by
# use_workspace(); the single-client MCP model is "an agent claims its workspace,
# then works in it". Concurrent calls to the *same* workspace are made safe by
# Worker.call()'s internal lock.
_current_workspace = DEFAULT_WORKSPACE

# Per-call override. Several agents behind one MCP client (e.g. subagents of one
# Claude Code session) share this server process, so a global use_workspace()
# from one agent silently retargets every other agent's calls. Every tool
# therefore also takes an optional `workspace` argument; when given it pins that
# one call to the named workspace without touching _current_workspace.
_call_workspace: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "ankusdrive_call_workspace", default=None)


def _active_workspace() -> str:
    return _call_workspace.get() or _current_workspace


# Kept deliberately small: this schema is repeated on every tool, so it counts
# against the tools/list budget (#377) once per tool. use_workspace's docstring
# and docs/MULTI_AGENT.md §7 carry the full explanation. "" means unpinned.
_WORKSPACE_PARAM = inspect.Parameter(
    "workspace", inspect.Parameter.KEYWORD_ONLY, default="",
    annotation=Annotated[str, Field(description="Run this call in this named workspace")])


def _with_workspace_param(fn):
    """Add the optional per-call `workspace` argument to a tool function."""
    # eval_str: the SDK reads the wrapper's __signature__ as it stands, so a tool
    # written under `from __future__ import annotations` (the analysis package's)
    # must have real types here, or `-> dict` would read as a structured-output class.
    sig = inspect.signature(fn, eval_str=True)
    if "workspace" in sig.parameters:
        return fn
    if inspect.iscoroutinefunction(fn):
        raise TypeError(f"async tool {fn.__name__} needs a workspace-aware wrapper")

    @functools.wraps(fn)
    def wrapper(*args, workspace: str = "", **kwargs):
        token = _call_workspace.set(workspace or None)
        try:
            return fn(*args, **kwargs)
        finally:
            _call_workspace.reset(token)

    params = list(sig.parameters.values())
    tail = [i for i, q in enumerate(params) if q.kind == inspect.Parameter.VAR_KEYWORD]
    params.insert(tail[0] if tail else len(params), _WORKSPACE_PARAM)
    wrapper.__signature__ = sig.replace(parameters=params)
    wrapper.__ankusdrive_workspace_pin__ = True
    return wrapper


def _pin_call_workspace(manager) -> None:
    """Set the per-call workspace before *any* tool-level wrapper runs, so the
    journal (which wraps tool.fn from outside) attributes a pinned call to the
    workspace it actually ran in. Applied after the journal so it is outermost.

    Also the one seam both SDK lines share for the call path (#516): ``context``
    defaults to None here because mcp 2.x made it a required argument of
    ``ToolManager.call_tool`` and no AnkusDrive tool takes a Context, and a 2.x
    crash is turned back into a ToolError carrying the tool's own message
    (``_mcp_compat.as_tool_error``), which is what mcp 1.x sent the client.

    Every failure leaves here as a ToolError whose text is that message plus one
    line of structured error (``tool_errors``): a code, whether to retry, a hint."""
    original = manager.call_tool

    @functools.wraps(original)
    async def call_tool(name, arguments, context=None, *a, **kw):
        tool = manager._tools.get(name)
        ws = arguments.get("workspace") if isinstance(arguments, dict) else None
        pinned = (isinstance(ws, str) and ws
                  and getattr(getattr(tool, "fn", None), "__ankusdrive_workspace_pin__", False))
        token = _call_workspace.set(ws) if pinned else None
        try:
            return await original(name, arguments, context, *a, **kw)
        except Exception as e:
            if any(c.__name__ in ("MCPError", "McpError") for c in type(e).__mro__):
                raise                    # a protocol error, not a failed call
            err = _as_tool_error(e)
            structured = _tool_errors.classify(err, str(name))
            out = _ToolError(_tool_errors.render(str(err), structured))
            raise out from (err.__cause__ if err.__cause__ is not None else err)
        finally:
            if token is not None:
                _call_workspace.reset(token)

    manager.call_tool = call_tool


_fastmcp_tool = mcp.tool


def _tool(*dargs, **dkwargs):
    register = _fastmcp_tool(*dargs, **dkwargs)
    return lambda fn: register(_with_workspace_param(fn))


mcp.tool = _tool


def _drop_locked(name: str) -> bool:
    """Shut down and forget one workspace's worker. Caller holds _pool_lock.
    Returns True if a worker existed."""
    w = _workers.pop(name, None)
    _last_used.pop(name, None)
    if w is None:
        return False
    try:
        w.shutdown(timeout=3.0)
    except Exception:
        pass
    if w.proc.poll() is None:
        try:
            w.proc.kill()
            w.proc.wait(timeout=2.0)
        except Exception:
            pass
    return True


def _reap_idle_locked(now: float, protect: str) -> None:
    """Reap workspaces idle longer than _IDLE_REAP_S. Never reaps the default
    workspace or `protect` (the one about to be used). Caller holds _pool_lock."""
    if _IDLE_REAP_S <= 0:
        return
    for name in list(_workers):
        if name in (DEFAULT_WORKSPACE, protect):
            continue
        with _inflight_lock:
            busy = _inflight.get(name, 0) > 0
        if busy:
            continue                    # mid-call is not idle, however long the call
        if now - _last_used.get(name, now) > _IDLE_REAP_S:
            _drop_locked(name)


def _ensure_worker(name: str | None = None) -> Worker:
    """Return the live Worker for `name` (default: the current workspace),
    spawning it if needed. Double-checked locking: the common hit path takes no
    lock; creation / dead-worker replacement is serialized under _pool_lock and
    enforces the pool cap (after first reaping anything idle)."""
    name = name or _active_workspace()
    w = _workers.get(name)
    if w is not None and w.proc.poll() is None and not getattr(w, "poisoned", False):
        _last_used[name] = time.monotonic()
        return w
    with _pool_lock:
        now = time.monotonic()
        _reap_idle_locked(now, protect=name)
        w = _workers.get(name)
        if w is not None and (w.proc.poll() is not None or getattr(w, "poisoned", False)):
            _drop_locked(name)          # worker died or lost sync — respawn the slot
            w = None
        if w is None:
            if name not in _workers and len(_workers) >= _MAX_WORKSPACES:
                raise RuntimeError(
                    f"workspace pool full ({len(_workers)}/{_MAX_WORKSPACES}); "
                    f"close an idle workspace with close_workspace, or raise "
                    f"ANKUSDRIVE_MAX_WORKSPACES")
            w = _workers[name] = Worker()
        _last_used[name] = now
        return w


def _forget_lost(name: str, worker: Worker) -> None:
    """Drop a worker that lost sync (WorkerLost) from the pool, so the next call in
    its workspace spawns a fresh one instead of reusing a poisoned Worker. Only if
    the slot still holds THAT worker: a concurrent call may already have replaced it,
    and the replacement must survive."""
    with _pool_lock:
        if _workers.get(name) is worker:
            _drop_locked(name)


def _call(_method: str, _timeout: float | None = None, **params: Any) -> Any:
    # _method is underscored so a tool param named `method` (e.g. tolerance_stackup)
    # passes through **params instead of colliding with this positional argument.
    name = _active_workspace()
    try:
        worker = _ensure_worker(name)
    except WorkerError as e:
        raise RuntimeError(f"{e.type}: {e.remote_message}") from e
    except OSError as e:
        # FreeCAD could not be launched at all (a missing or broken freecadcmd):
        # a WorkerDied, so the error reads as worker_unavailable, not a file error
        raise WorkerDied(f"the FreeCAD worker could not start: {e}") from e
    with _inflight_lock:
        _inflight[name] = _inflight.get(name, 0) + 1
    try:
        if _timeout is not None:
            return worker.call(_method, _timeout=_timeout, **params)
        return worker.call(_method, **params)
    except WorkerLost:
        # Timed out or desynced: the Worker killed itself and its documents are gone.
        # Raised as-is — its message tells the agent the outcome is unknown, and the
        # journal keys on its outcome_unknown marker (journal.record, ok: None).
        _forget_lost(name, worker)
        raise
    except WorkerError as e:
        raise RuntimeError(f"{e.type}: {e.remote_message}") from e
    finally:
        with _inflight_lock:
            _inflight[name] -= 1
            if not _inflight[name]:
                del _inflight[name]
        # Stamp the END of the call too: idle means "nothing since the last call
        # finished", not "since the last call started". Only for a live slot, so a
        # dropped workspace is not resurrected in _last_used.
        if name in _workers:
            _last_used[name] = time.monotonic()


@atexit.register
def _cleanup():
    with _pool_lock:
        for name in list(_workers):
            _drop_locked(name)


# --- tools --------------------------------------------------------------------

@mcp.tool()
def ping() -> str:
    """Check that the FreeCAD worker is alive. Returns 'pong' on success."""
    return _call("ping")


@mcp.tool()
def restart_worker() -> dict:
    """Kill the current workspace's FreeCAD worker process and spawn a fresh one.
    Use when the worker is wedged (e.g. App.ActiveDocument desynced from internal
    state). All open documents, unsaved changes, and handles in THIS workspace are
    lost — save first if needed. Other workspaces are untouched.
    Returns {restarted: True, workspace: <name>, freecad: [...]}."""
    name = _active_workspace()
    with _pool_lock:
        _drop_locked(name)
    w = _ensure_worker(name)
    return {"restarted": True, "workspace": name, "freecad": w.freecad_version}


@mcp.tool()
def use_workspace(name: str) -> dict:
    """Claim (creating if needed) an isolated workspace and make it the target of
    subsequent tool calls. Each is its own freecadcmd process with its own ActiveDocument
    and handles, which do NOT cross workspaces.

    The selection is SERVER-WIDE: it retargets every client sharing this server,
    including other subagents of the same session. Concurrent agents must instead
    pass `workspace=<unique name>` on every tool call, which pins just that call
    and leaves this selection alone.

    The pool is capped (ANKUSDRIVE_MAX_WORKSPACES, default 4): claiming beyond it raises, so
    close an idle one first. Idle ones are reaped (ANKUSDRIVE_WORKSPACE_IDLE_S, default 900s).
    "default" returns to the baseline single-agent workspace.
    Returns {workspace: <name>, freecad: [...], workspaces: [names]}."""
    if not name or not isinstance(name, str):
        raise ValueError("workspace name must be a non-empty string")
    global _current_workspace
    w = _ensure_worker(name)          # spawn now so a full-pool error surfaces here
    if _call_workspace.get() is None:  # a pinned call must not move the global
        _current_workspace = name
    return {"workspace": name, "freecad": w.freecad_version,
            "workspaces": sorted(_workers)}


@mcp.tool()
def list_workspaces() -> dict:
    """List the live workspaces (freecadcmd processes) and the pool limits. Each
    entry is {name, alive, idle_s, current}. Use to see who is holding a slot
    before claiming or closing one.

    `current` is the workspace THIS call runs in: the `workspace` you passed, else
    the use_workspace selection. `selected` is that server-wide selection, which a
    pinned call neither follows nor moves.
    Returns {current, selected, max, idle_reap_s, workspaces: [...]}."""
    now = time.monotonic()
    current = _active_workspace()
    with _pool_lock:
        entries = [
            {"name": n, "alive": w.proc.poll() is None,
             "idle_s": round(now - _last_used.get(n, now), 1),
             "current": n == current}
            for n, w in sorted(_workers.items())
        ]
    return {"current": current, "selected": _current_workspace, "max": _MAX_WORKSPACES,
            "idle_reap_s": _IDLE_REAP_S, "workspaces": entries}


@mcp.tool()
def close_workspace(name: str) -> dict:
    """Shut down a workspace's worker and free its pool slot. All its documents, unsaved
    changes and handles are lost. The default workspace can be closed too (its worker
    respawns clean on next use).

    If `name` is the use_workspace selection, the selection returns to "default", whoever
    closes it; otherwise it does not move. Closing your own pinned workspace leaves the pin,
    so your next call pinned to that name gets a fresh, empty worker (old handles fail).
    Returns {closed: <bool>, workspace: <name>, current: <the workspace this call ran in, as in
    list_workspaces>, selected: <the server-wide selection after the close>}."""
    global _current_workspace
    with _pool_lock:
        existed = _drop_locked(name)
        if _current_workspace == name:
            _current_workspace = DEFAULT_WORKSPACE
    return {"closed": existed, "workspace": name, "current": _active_workspace(),
            "selected": _current_workspace}


@mcp.tool()
def session_transcript(workspace: str | None = None, include_read_only: bool = False,
                       checkpoints: bool = True, prune_aborted: bool = False,
                       provenance: bool = True) -> dict:
    """Export this session as a Python script that regenerates it (model, drawings,
    simulations) through these same tools in a fresh worker: the record of what
    computed each number. Read-only, writes nothing: returns the script.

    One workspace (default: the current). Handles become variables, job polls one
    s.wait(job); inspection calls no later call used are dropped; paths are
    WORKDIR-relative. The header lists failed calls, run_script use and input files.

    THE AUDIT SURFACE. Analysis calls are never dropped: each number becomes an s.check()
    and each verdict field (fidelity, correlation, solver, gate) an s.expect(), so a replay
    that reached another solver stops there. run_script code is carried verbatim with its
    SHA-256. With provenance (default) the script opens with a PROVENANCE record (versions,
    platform, each solver's path) and prints what differs on the replaying machine.

    include_read_only: keep every inspection call. checkpoints: emit s.check()/s.expect().
    prune_aborted: drop calls a transaction_abort undid. provenance=False skips the
    environment record (and its solver probes, ~0.1-3 s each).

    Returns {workspace, script, calls, exported, skipped: {reason: count}, warnings,
    prerequisites, outcome_unknown, truncated, provenance}. Run: `python transcript.py [WORKDIR]`."""
    from . import journal as _j, replay as _replay
    ws = workspace or _current_workspace
    snap = _j.snapshot(ws)
    prov = _session_provenance(ws, snap["entries"]) if provenance else None
    out = _replay.export(snap["entries"], workspace=ws, include_read_only=include_read_only,
                         checkpoints=checkpoints, prune_aborted=prune_aborted,
                         truncated=snap["truncated"], provenance=prov)
    skipped: dict = {}
    for s in out["skipped"]:
        skipped[s["reason"]] = skipped.get(s["reason"], 0) + 1
    result = {"workspace": ws, **out, "skipped": skipped, "truncated": snap["truncated"]}
    if prov is not None:
        result["provenance"] = prov
    if not snap["entries"]:
        result["note"] = f"no tool calls recorded in workspace {ws!r} yet"
    return result


@mcp.tool()
def journal_export(session: str | None = None, workspace: str | None = None,
                   provenance: bool = True) -> dict:
    """Export a past session from the on-disk journal (off by default; on with
    ANKUSDRIVE_JOURNAL_DIR) as session_transcript would have: the replay script, the
    recorded environment, and the ordered call ledger with each result's SHA-256.
    Read-only. session: an id or "latest"; omit to list sessions. workspace: default
    is the one current when the session ended. provenance=False skips solver version
    probes. A redacted journal (ANKUSDRIVE_JOURNAL_REDACT) exports an audit record,
    not a runnable script. More options: `ankusdrive journal export`.

    Returns {enabled, dir, live_session, sessions} when listing, else {session,
    workspace, env, script, ledger, warnings, prerequisites, truncated, redacted,
    integrity, provenance, ...}."""
    from . import journal_store as _js
    if session is None:
        where = _js.journal_dir()
        listed = _js.sessions(where) if where else []
        return {"enabled": where is not None, "dir": where,
                "live_session": _js.status()["session"],
                "sessions": [{k: v for k, v in s.items() if k != "file"} for s in listed]}
    out = _js.export(session, workspace=workspace, provenance=provenance)
    out.pop("file", None)
    return out


@mcp.tool()
def note_rationale(rationale: str, req_ids: list[str] | None = None,
                   handle: str | None = None) -> dict:
    """Record WHY you are about to change the model, and which requirements it serves.
    Call it right before the change: the session journal attaches the note to the next
    successful model change in this workspace, and it travels with that step into
    session_transcript (a comment above the call), the on-disk journal ledger and a
    saved .FCStd's provenance. A failed or read-only call leaves the note waiting; a
    second note before any change replaces it. handle: a note about an existing object
    instead (attached to nothing). Changes nothing in the model.

    rationale: one or two sentences. req_ids: requirement ids, e.g. ["REQ-12"].
    Returns {rationale, req_ids, applies_to: "next model change" | handle, replaced}."""
    from . import journal as _j, rationale as _r
    try:
        note = _r.validate(rationale, req_ids, handle)
    except ValueError as e:
        raise ValueError(str(e)) from None
    if "handle" in note:
        known = _call("list_handles") or {}
        if note["handle"] not in known:
            raise RuntimeError(f"no handle {note['handle']!r} in this workspace "
                               f"(known: {', '.join(sorted(known)[:12]) or 'none'})")
    replaced = "handle" not in note and _j.pending(_active_workspace()) is not None
    return {"rationale": note["text"], "req_ids": note["req_ids"],
            **({"handle": note["handle"]} if "handle" in note else {}),
            "applies_to": note.get("handle", "next model change"), "replaced": replaced}


def _session_provenance(ws: str, entries: list) -> dict | None:
    """The environment record for a transcript: the session's own versions plus every
    solver its entries reached. FreeCAD's version comes from the worker, and only if
    one is already running — a read-only export must not boot a worker to answer."""
    from . import provenance as _prov
    freecad = None
    try:
        if ws == _active_workspace() and _workers.get(ws) is not None:
            freecad = _call("version")
    except Exception:
        freecad = None
    try:
        return _prov.from_entries(entries, freecad=freecad if isinstance(freecad, dict) else None)
    except Exception:
        return None


@mcp.tool()
def version() -> dict:
    """Return the worker's {freecad, python, occt} versions."""
    return _call("version")


@mcp.tool()
def new_document(name: str = "part") -> dict:
    """Create a new FreeCAD document and make it active. Returns {doc: <name>}."""
    return _call("new_document", name=name)


@mcp.tool()
def open_document(path: str, max_objects: int = 200) -> dict:
    """Open a .FCStd, or IMPORT a STEP/IGES/BREP file as a new document; make it
    active. Returns {doc, objects: [{name, type, handle}]}; other tools take the
    handle, not the name. An import keeps the assembly tree, adds `imported` {counts,
    parts, solids, roots} and caps `objects` at max_objects; a root's handle works in
    the assembly tools."""
    if os.path.splitext(path)[1].lower() in (".step", ".stp", ".iges", ".igs",
                                             ".brep", ".brp"):
        # OCC's STEP translator is single-threaded and superlinear: 4 MB reads in
        # seconds, the 200 MB Evenstar assembly took 40 minutes (#498).
        return _call("open_document", _timeout=7200.0, path=path,
                     max_objects=max_objects)
    return _call("open_document", path=path)


@mcp.tool()
def step_open(sidecar_path: str, check_step: bool = True) -> dict:
    """Only for a STEP file that came with an ankusdrive.sidecar/1 JSON file; open any
    other STEP file with open_document. Opens the STEP file the sidecar names in a new
    document, binding its bodies and regions or refusing (check_step: refuse a changed
    file). Returns
    {ok, doc, bodies: {id: {handle, ...}}, regions: {name: {faces}}, loads,
    constraints, requirements}; or {ok: false, stage, problems}, nothing opened. FEM
    ref: {"region": name}."""
    return _call("step_open", _timeout=7200.0, sidecar=sidecar_path,
                 check_step=check_step)


@mcp.tool()
def save_document(path: str, visibility_hygiene: bool = True,
                  attach_provenance: bool = False) -> dict:
    """Save the active document to the given .FCStd path.

    visibility_hygiene (default True): first hide objects consumed as producer
    inputs (a Cut's Base/Tool, a Body's features); otherwise the reopened doc
    double-renders them, which looks like broken geometry. False keeps explicit
    set_visibility overrides.
    attach_provenance: embed this document's journal_export record (PRIVACY.md)."""
    if not attach_provenance:
        return _call("save_document", path=path, visibility_hygiene=visibility_hygiene)
    if os.path.splitext(path)[1].lower() not in ("", ".fcstd"):
        raise ValueError("attach_provenance needs a .FCStd path: an interchange "
                         "format has nowhere to keep the record")
    record = _provenance_record()
    out = _call("save_document", path=path, visibility_hygiene=visibility_hygiene,
                provenance=_fcstd_prov.dumps(record))
    out["provenance"] = {"calls": record["scope"]["calls"], "anchor": record["scope"]["anchor"],
                         "redacted": record["redacted"], "warnings": record["warnings"]}
    return out


def _provenance_record() -> dict:
    """The #462 record for the active document of the current workspace (read back
    with `ankusdrive journal export file.FCStd`)."""
    from . import journal as _j
    ws = _active_workspace()
    docs = _call("list_documents")
    active = next((d["name"] for d in docs if d.get("active")), None)
    if active is None:
        raise RuntimeError("no active document")
    return _fcstd_prov.build(
        _j.snapshot(ws)["entries"], doc=active, workspace=ws, worker_pid=_worker_pid(ws),
        provenance_of=lambda entries: _session_provenance(ws, entries))


@mcp.tool()
def list_objects() -> list:
    """List objects in the active document. Returns [{name, type, label}, ...]."""
    return _call("list_objects")


@mcp.tool()
def add_primitive(
    kind: str,
    w: float = 10.0,
    d: float = 10.0,
    h: float = 10.0,
    r: float = 5.0,
    placement: list | None = None,
    name: str | None = None,
) -> dict:
    """Add a primitive to the active document.

    kind: 'box' (uses w, d, h), 'cylinder' (uses r, h), or 'sphere' (uses r).
    placement: optional [x, y, z] mm translation.
    name: optional human-facing name. It sets the object's LABEL — what
      list_objects, bom_extract and the drawing/manifest layers display — and
      leaves the internal FreeCAD Name alone, since handles and register_handle
      key off Name and it must stay unique and stable. Omit it and the label
      stays the type default ('Box' / 'Cylinder' / 'Sphere'), which BOM and
      designation checks read as an unnamed generic solid.
    Returns {handle, name, label, volume}: `name` is FreeCAD's internal id and
    `label` is the display name (equal to `name` when you passed none). The
    handle (e.g. 'box_1') is how you reference this object in subsequent
    boolean_op calls.
    """
    params = {"kind": kind, "w": w, "d": d, "h": h, "r": r}
    if placement is not None:
        params["placement"] = placement
    if name is not None:
        params["name"] = name
    return _call("add_primitive", **params)


@mcp.tool()
def add_gear(
    teeth: int,
    module: float,
    height: float = 6.0,
    pressure_angle: float = 20.0,
    external: bool = True,
    placement: list | None = None,
    name: str = "Gear",
) -> dict:
    """Add an involute spur gear (FreeCAD's core involute generator), extruded to a solid.

    teeth: tooth count (>= 3). module: mm (pitch diameter = module * teeth).
    height: extrusion thickness mm. pressure_angle: deg (default 20).
    external: True for an external gear; False for an internal/ring tooth profile.
    placement: optional [x, y, z] mm translation.
    Returns {handle, name, volume, pitch_radius, tip_radius, root_radius, teeth,
    module, external}. Two external gears MESH when their axes are spaced
    (pitch_radius_a + pitch_radius_b) apart; phase one by half a tooth to avoid
    tooth-on-tooth interference.
    """
    params = {"teeth": teeth, "module": module, "height": height,
              "pressure_angle": pressure_angle, "external": external, "name": name}
    if placement is not None:
        params["placement"] = placement
    return _call("add_gear", **params)


@mcp.tool()
def add_rack(
    teeth: int,
    module: float,
    height: float = 6.0,
    width: float = 10.0,
    pressure_angle: float = 20.0,
    placement: list | None = None,
    name: str = "Rack",
) -> dict:
    """Add a linear gear rack (a spur gear's straight counterpart) as a solid.

    A rack is a gear of infinite radius: straight-flanked teeth on a rail.
    Standard full-depth tooth form (addendum = module, dedendum = 1.25*module,
    tooth height = 2.25*module, flanks at pressure_angle from vertical).

    teeth: number of teeth (>= 1).
    module: mm (sets tooth size; circular pitch = module * pi).
    height: extrusion thickness mm along +Y (the rack's face width; default 6).
    width: mm, rail base-band thickness below the tooth root line (default 10).
    pressure_angle: deg, flank angle from vertical (default 20; 0 < pa < 45).
    placement: optional [x, y, z] mm translation of the rack origin.
    name: object label (default "Rack").

    The profile lies in the XZ plane: root line at z=0, base band from z=-width
    to z=0, teeth from z=0 to z=2.25*module, extruded along +Y by height.

    Returns {handle, name, volume (mm^3), pitch (mm/tooth = module*pi),
    module, teeth, tooth_height (2.25*module mm), length (teeth*module*pi mm)}.
    A spur gear MESHES with this rack when their `pitch` values match
    (gear module*pi == rack pitch); `length` sizes the rail for the travel.
    """
    params = {"teeth": teeth, "module": module, "height": height,
              "width": width, "pressure_angle": pressure_angle, "name": name}
    if placement is not None:
        params["placement"] = placement
    return _call("add_rack", **params)


@mcp.tool()
def add_sprocket(
    teeth: int,
    chain_pitch: float,
    roller_diameter: float,
    height: float = 6.0,
    placement: list | None = None,
    name: str = "Sprocket",
) -> dict:
    """Add a roller-chain sprocket (ISO 606 / ANSI), built as a static solid plate.

    teeth: tooth count (>= 3). chain_pitch: chain link pitch in mm (e.g. 12.7 for
    #40 / ANSI 40 chain). roller_diameter: chain roller diameter in mm.
    height: plate thickness in mm (default 6.0).
    placement: optional [x, y, z] mm translation.

    Build: a disc of tip radius ~= pitch_radius + chain_pitch*0.3 with `teeth`
    roller seats (circular pockets, radius roller_diameter/2 * 1.05) cut on the
    pitch circle, one per tooth. This is a fit/visualisation approximation of the
    true ISO 606 tooth form, not a load-rated profile.

    Returns {handle, name, volume, pitch_diameter, chain_pitch, teeth, tip_radius,
    bore}. pitch_diameter (mm) = chain_pitch / sin(pi/teeth) and chain_pitch are
    the MATING numbers: a chain of the same chain_pitch wraps the sprocket, and the
    centre distance between two sprockets derives from their pitch_diameters. bore
    is 0 (no shaft hole cut yet — drill one with the `hole` command).
    """
    params = {"teeth": teeth, "chain_pitch": chain_pitch,
              "roller_diameter": roller_diameter, "height": height, "name": name}
    if placement is not None:
        params["placement"] = placement
    return _call("add_sprocket", **params)


@mcp.tool()
def add_pulley(
    teeth: int,
    belt_pitch: float,
    width: float,
    flanged: bool = True,
    height: float | None = None,
    placement: list | None = None,
    name: str = "Pulley",
) -> dict:
    """Add a timing-belt (or V) pulley as a static solid. Axis is +Z; toothed
    belt face spans z in [0, width].

    teeth: tooth count (>= 6). belt_pitch: belt tooth pitch mm/tooth (e.g. 2.0
    for GT2, 3.0 for GT3/HTD-3M); pitch diameter PD = belt_pitch * teeth / pi.
    width: belt-face length mm. flanged: True adds two thin guide discs (radius
    PD/2 + 2*belt_pitch) at each end to retain the belt. height: optional mm;
    OVERRIDES width when given (default height = width). placement: optional
    [x, y, z] mm translation of the axis base. name: object label.

    Returns {handle, name, volume, pitch_diameter, belt_pitch, teeth, width,
    flanged}. pitch_diameter (mm) is the mating number: the centre distance to a
    mating pulley plus the required belt length derive from the two pitch
    diameters and the same belt_pitch.
    """
    params = {"teeth": teeth, "belt_pitch": belt_pitch, "width": width,
              "flanged": flanged, "name": name}
    if height is not None:
        params["height"] = height
    if placement is not None:
        params["placement"] = placement
    return _call("add_pulley", **params)


@mcp.tool()
def add_spring(
    wire_diameter: float,
    outer_diameter: float,
    free_length: float,
    coils: float,
    kind: str = "compression",
    placement: list | None = None,
    name: str = "Spring",
) -> dict:
    """Add a helical compression spring: a round wire swept along a cylindrical helix.

    All lengths in mm; angles n/a.
    wire_diameter: wire (stock) diameter d, mm.
    outer_diameter: spring outer diameter OD, mm (must be > wire_diameter).
    free_length: uncompressed overall length along the axis, mm.
    coils: number of turns (active coils), may be fractional.
    kind: 'compression' (only supported mode in v1; end coils are not squared yet).
    placement: optional [x, y, z] mm translation of the spring's base.

    Geometry: mean coil diameter D = outer_diameter - wire_diameter; coil pitch =
    free_length / coils. Spring rate is computed for STEEL (shear modulus
    G = 79.3 GPa) as k = G*d^4 / (8*D^3*coils), reported in N/mm.

    Returns {handle, name, volume (mm^3), mean_diameter (mm), free_length (mm),
    coils, kind, solid_height (mm, = coils*wire_diameter, the fully-compressed
    block height), spring_rate_n_per_mm (N/mm)}. Use free_length, solid_height
    and spring_rate_n_per_mm to spec the spring into a mechanism (available travel
    = free_length - solid_height; force = spring_rate_n_per_mm * deflection).
    """
    params = {"wire_diameter": wire_diameter, "outer_diameter": outer_diameter,
              "free_length": free_length, "coils": coils, "kind": kind, "name": name}
    if placement is not None:
        params["placement"] = placement
    return _call("add_spring", **params)


@mcp.tool()
def add_fastener(
    kind: str,
    size: str,
    length: float | None = None,
    grade: str | None = None,
    placement: list | None = None,
    name: str | None = None,
) -> dict:
    """Add a standard ISO metric fastener (screw / bolt / nut / washer) as a solid.

    kind: one of "socket_head_cap_screw", "hex_bolt", "hex_nut", "washer".
      - socket_head_cap_screw: cylindrical head with a cosmetic hex socket + plain
        shank (threads not modeled).
      - hex_bolt: hex head (across-flats) + plain shank.
      - hex_nut: hex prism with an axial clearance hole.
      - washer: flat annular ring.
    size: ISO designation, one of "M3","M4","M5","M6","M8","M10","M12".
    length: shank length in mm. REQUIRED for socket_head_cap_screw and hex_bolt;
      ignored for nut/washer.
    grade: optional material / property class AS ORDERED — ISO 898-1 for steel
      screws ("8.8", "12.9"), ISO 898-2 for nuts ("8", "10"), ISO 3506 for
      stainless ("A2", "A4-80"). It changes no geometry. What it changes is the
      ORDERABLE designation stamped on the part: with it you get
      "ISO 4762 M4×12 A2", which a buyer can quote; without it the designation
      comes back complete=False saying nobody has chosen between class 8.8 steel
      and A2 stainless yet. An unrecognised grade is a loud error, never a guess.
    placement: optional [x, y, z] mm translation of the fastener origin (head top
      sits at z=0, shank runs in -z for screws/bolts).
    name: optional object name (default derived from kind).

    All dimensions are in mm. Threads are cosmetic (the shank is a plain cylinder
    of the major diameter).

    Returns {handle, name, kind, size, major_diameter, pitch, volume,
    designation, orderable} plus, by kind:
    screws/bolts add {length, head_diameter, head_height, model_thread:false};
    nut adds {head_diameter (wrench across-flats), head_height};
    washer adds {head_diameter (outer diameter), head_height (thickness)}.
    Mating numbers: drill a through-hole of major_diameter (+ clearance) for the
    shank; head_diameter sizes a counterbore. `designation` is the canonical
    orderable identity ("ISO 4762 M4×12 A2") and `orderable` its full card.
    `catalog` is the off-the-shelf verdict computed at creation time — code
    `stocked`, or `not_stocked` naming the lengths either side. A length nobody
    stocks is a FINDING, not a refusal: the solid is still built, so you can decide
    whether to move the stack-up or accept a special.
    """
    params = {"kind": kind, "size": size}
    if length is not None:
        params["length"] = length
    if grade is not None:
        params["grade"] = grade
    if placement is not None:
        params["placement"] = placement
    if name is not None:
        params["name"] = name
    return _call("add_fastener", **params)


@mcp.tool()
def add_bearing(
    designation: str | None = None,
    bore: float | None = None,
    outer_diameter: float | None = None,
    width: float | None = None,
    seals: str = "open",
    placement: list | None = None,
    name: str = "Bearing",
) -> dict:
    """Add a deep-groove ball bearing as an assembly *envelope* solid: an annular
    ring (outer-diameter cylinder minus bore cylinder) of the given width, axis
    along +Z. Balls/races are not modeled — this is the fit envelope a coordinator
    needs to size the shaft, the housing bore, and the shoulder spacing.

    Specify dimensions ONE of two ways:
    - designation: a standard metric series code, looked up in a built-in table.
      Known: "608", "623", "624", "625", "626", "688", "6000", "6200", "6800",
      "6900". (e.g. "608" -> bore 8, OD 22, width 7 mm.)
    - bore + outer_diameter + width: explicit dims in mm (all three required).
      Explicit values override a designation's table values when both are given.

    bore: inner-bore diameter mm (sizes the shaft). outer_diameter: OD mm (sizes
    the housing bore). width: axial length mm (shoulder spacing). placement:
    optional [x, y, z] mm translation of the bearing's near face.

    seals: open (default) | RS | 2RS | RZ | 2RZ | Z | 2Z. It changes no geometry —
    the envelope is identical — but it IS part of the orderable identity: 608,
    608-2Z and 608-2RS are three different purchases with different drag, speed
    limits and prices. It is folded into the canonical designation stamped on the
    part ("608-2RS").

    A bearing built from raw bore/OD/width with NO designation is a dimensional
    envelope, not a purchasable part, and is deliberately left undesignated rather
    than given a made-up catalog number.

    Raises ValueError if the designation is unknown and dims are incomplete, or if
    outer_diameter <= bore.

    Returns {handle, name, designation, bore, outer_diameter, width, volume,
    orderable, catalog}. handle starts "bearing_". designation is None when built
    from explicit dims; `orderable` is the designation card, whose own `designation`
    carries the seal suffix; `catalog` is the off-the-shelf verdict (stocked or not,
    None for an undesignated envelope).
    """
    params = {"name": name, "seals": seals}
    if designation is not None:
        params["designation"] = designation
    if bore is not None:
        params["bore"] = bore
    if outer_diameter is not None:
        params["outer_diameter"] = outer_diameter
    if width is not None:
        params["width"] = width
    if placement is not None:
        params["placement"] = placement
    return _call("add_bearing", **params)


@mcp.tool()
def oring_groove(
    cross_section: float,
    inner_diameter: float = 0.0,
    handle: str | None = None,
    face: str | None = None,
    gland_type: str = "static_radial",
    compound: str | None = None,
    cut: bool = True,
    name: str = "ORingGroove",
) -> dict:
    """Compute a static O-ring gland (groove) and optionally cut it into a face.

    This is the gland calc designers always fumble, plus an optional cut. Given
    the O-ring cross-section it returns standard static-seal gland dimensions;
    with cut=True it also machines the annular groove into a flat face.

    cross_section: O-ring wire cross-section diameter in mm (e.g. 1.78, 2.62). Required, > 0.
    inner_diameter: groove inner diameter in mm (the O-ring's nominal seal ID).
        Required when cut=True; used to size the returned diameters either way.
    handle: host solid to cut into (required only when cut=True).
    face: the flat face to cut the groove into — a stable f_* tag (preferred),
        a 'FaceN' index string, or an int. Required when cut=True. Must be planar.
    gland_type: seal-geometry label, default 'static_radial' (informational).
    compound: optional elastomer + durometer the RING is ordered in ("NBR70",
        "FKM75", "EPDM70"). Changes no geometry; it completes the AS568 designation
        of the ring itself — the purchased part this groove exists to hold, which
        no BOM would otherwise contain because the ring is never a modelled object.
    cut: True (default) cuts the groove and returns a new solid; False makes this
        a pure calculator (no geometry, no handle).
    name: name for the resulting solid when cut=True.

    Gland rule (static seal): groove_depth = cross_section*0.75 (~25% squeeze,
    clamped to a 20-30% band), groove_width = cross_section*1.30. The groove's
    inner diameter equals inner_diameter and it spans outward by groove_width.

    Returns {groove_depth, groove_width, groove_inner_diameter,
    groove_outer_diameter, squeeze_pct, cross_section, gland_type, oring} (all mm
    except squeeze_pct in percent). When cut=True it ALSO returns {handle, name,
    volume} for the grooved solid; the host input is hidden. mating numbers: cut a
    groove of inner_diameter to seat an O-ring of that ID; groove_outer_diameter
    sizes the radial space the groove occupies. `oring` is the RING's designation
    card ("AS568-214 NBR70"), or ok=False naming the nearest tabulated sizes when
    the gland is not an AS568 standard size — an off-table ring is a custom tooled
    part, and saying so beats naming a dash number that will not seal.
    `oring_catalog` is the ring's off-the-shelf verdict.
    """
    params = {"cross_section": cross_section, "inner_diameter": inner_diameter,
              "gland_type": gland_type, "cut": cut, "name": name}
    if compound is not None:
        params["compound"] = compound
    if handle is not None:
        params["handle"] = handle
    if face is not None:
        params["face"] = face
    return _call("oring_groove", **params)


@mcp.tool()
def chamfer_edges(
    handle: str, edges: list, size: float = 1.0, name: str = "Chamfer",
    per_edge: bool = False, allow_partial: bool = False,
) -> dict:
    """Chamfer (bevel) edges of a shaped Part object — fillet_edges' counterpart.

    edges: e_* tags (preferred), 'EdgeN' strings, or 1-based ints.
    size: symmetric leg distance mm (> 0).
    per_edge / allow_partial: as fillet_edges.
    The base object is hidden. Validated exactly like fillet_edges (#283).

    Returns {handle, name, volume (mm^3), edges (indices chamfered), checks {valid,
    solids, envelope_ok, envelope_growth_mm, envelope_tol_mm}, mode, partial};
    when partial, also skipped_edges and a warning. On a failed check the feature
    is removed and BlendCheckFailed names the offending edges.
    """
    params = {"handle": handle, "edges": edges, "size": size, "name": name,
              "per_edge": per_edge, "allow_partial": allow_partial}
    return _call("chamfer_edges", **params)


@mcp.tool()
def shell_solid(
    handle: str,
    faces: list,
    thickness: float,
    name: str = "Shell",
) -> dict:
    """Hollow a raw Part solid into a thin-walled shell (`thickness` does the same
    for PartDesign bodies).

    faces: NON-EMPTY list of faces to REMOVE (the openings) — f_* tags
        (preferred), 'FaceN', or 1-based ints.
    thickness: wall mm (> 0), grown INWARD so outer dimensions are kept.

    The input is hidden. Returns {handle (starts 'shell_'), name, volume (mm^3),
    wall_thickness, removed_faces}. Raises on empty faces, thickness <= 0, a bad
    index, or an offset too large for a valid shell.
    """
    params = {
        "handle": handle,
        "faces": faces,
        "thickness": thickness,
        "name": name,
    }
    return _call("shell_solid", **params)


@mcp.tool()
def add_thread(
    diameter: float,
    pitch: float,
    length: float,
    internal: bool = False,
    starts: int = 1,
    grade: str | None = None,
    placement: list | None = None,
    name: str = "Thread",
) -> dict:
    """Generate a REAL helical ISO-style 60-degree thread as a static solid.

    Unlike `hole`/`list_thread_options` (which only flag a thread as metadata),
    this cuts actual helical geometry: a truncated triangular rib swept along a
    helix and fused to a core cylinder.

    All lengths in mm, angles in degrees.
    diameter: nominal MAJOR (crest) diameter, mm. For internal=True this is the
      bore the tap fits.
    pitch: thread pitch, mm per turn (e.g. M8 coarse = 1.25).
    length: threaded length along +Z from z=0, mm.
    internal: False (default) -> a finished externally-threaded stud. True -> a
      TAP/insert cutting-tool solid sized to the bore; fuse it into (or cut it
      from) a bored hole in your part to produce a threaded bore.
    starts: number of thread starts, >=1. Multi-start repeats the helix rotated
      by 360/starts and uses lead = pitch*starts.
    grade: optional material / property class as ordered ("8.8", "A2"). Changes no
      geometry; it completes the DIN 976-1 threaded-rod designation stamped on an
      EXTERNAL single-start thread — that solid is studding, a thing you buy by the
      metre. An internal thread is a tap-shaped cutting tool and a multi-start is
      not a stock item, so neither is designated at all.
    placement: optional [x, y, z] mm translation of the solid's base (default at
      the origin, axis along +Z).
    name: optional object name.

    Geometry note: the modeled minor (root) uses the ISO 5H/8 truncation; the
    reported minor_diameter uses the standard ISO formula
    diameter - 1.0825*pitch. Fallback behaviour: if the helical sweep cannot
    produce a valid solid the tool returns a plain cylinder tagged with the
    thread spec and modeled=False (this is rare for sane M-series inputs); always
    check the modeled flag.

    Returns {handle, name, volume (mm^3), major_diameter (mm), minor_diameter
    (mm), pitch (mm), length (mm), starts (int), internal (bool), modeled (bool),
    designation, orderable, catalog}. Studding is bought by the bar and cut, so any
    length up to the longest stock bar reads as `stocked` with a note that it is a
    cut.
    Mating numbers: drill/bore minor_diameter to tap an internal thread; clear a
    major_diameter (+clearance) hole to pass an external stud.
    """
    params = {"diameter": diameter, "pitch": pitch, "length": length,
              "internal": internal, "starts": starts, "name": name}
    if grade is not None:
        params["grade"] = grade
    if placement is not None:
        params["placement"] = placement
    return _call("add_thread", **params)


@mcp.tool()
def engrave_text(
    handle: str,
    face: str,
    text: str,
    size: float = 5.0,
    depth: float = 0.5,
    mode: str = "engrave",
    position: list | None = None,
    font: str | None = None,
    name: str = "Text",
) -> dict:
    """Engrave (cut) or emboss (add) extruded text on a planar face of a solid,
    centred on the face centroid. The host is replaced by the returned handle.

    face: planar face — f_* tag (preferred), 'FaceN', or int.
    size: cap height mm. depth: engrave/emboss depth mm.
    mode: 'engrave' (removes material) | 'emboss' (adds).
    position: optional [u, v] mm offset from the centroid along the text's X/Y.
    font: absolute path to a .ttf/.ttc. Omitted: only macOS Arial/Helvetica are
        probed, so elsewhere it raises — pass a path.

    Returns {handle, name, volume (mm^3 of the result), text, mode, depth}.
    """
    params = {"handle": handle, "face": face, "text": text, "size": size,
              "depth": depth, "mode": mode, "name": name}
    if position is not None:
        params["position"] = position
    if font is not None:
        params["font"] = font
    return _call("engrave_text", **params)


@mcp.tool()
def add_rib(
    body: str,
    sketch: str,
    thickness: float,
    midplane: bool = True,
    reversed: bool = False,
    name: str = "Rib",
) -> dict:
    """Add a reinforcing rib/web inside a PartDesign Body by thickening an OPEN
    sketch spine (line, arc, or connected polyline; NOT a closed loop) into a wall
    that fuses with the surrounding material. The sketch plane sets orientation.

    thickness: wall thickness mm (> 0).
    midplane: centre the wall on the spine (default) or grow one side.
    reversed: flip if the rib lands on the wrong side of its sketch plane.

    Returns {handle (starts 'rib_'), name, volume (the Body's mm^3 after — always
    greater), thickness}. Headless FreeCAD lacks PartDesign::Rib, so it is built
    as an equivalent midplane Pad of the offset spine; very intricate spines may
    differ. Raises ValueError on a closed/degenerate profile or thickness <= 0,
    RuntimeError if the rib adds nothing (spine does not span between walls).
    """
    params = {
        "body": body,
        "sketch": sketch,
        "thickness": thickness,
        "midplane": midplane,
        "reversed": reversed,
        "name": name,
    }
    return _call("add_rib", **params)


@mcp.tool()
def transform(
    handle: str,
    translate: list | None = None,
    rotate_axis: list | None = None,
    angle: float = 0.0,
    relative: bool = True,
) -> dict:
    """Move and/or rotate an object in place (no new handle) — use instead of
    editing Placement via set_property.

    translate: [x, y, z] mm.
    rotate_axis: [x, y, z], any length (default Z); angle: DEGREES about it,
        around the object's local origin.
    relative: True composes onto the current placement; False sets it absolutely.

    Returns {handle, name, placement: {base [x,y,z] mm, axis, angle_deg}}.
    """
    params = {"handle": handle, "angle": angle, "relative": relative}
    if translate is not None:
        params["translate"] = translate
    if rotate_axis is not None:
        params["rotate_axis"] = rotate_axis
    return _call("transform", **params)


@mcp.tool()
def scale_shape(
    handle: str,
    factor: float | list,
    center: list | None = None,
    name: str = "Scaled",
) -> dict:
    """Scale a shape uniformly or per-axis, baking a fresh static solid.

    Scaling breaks parametric history, so this produces a standalone
    Part::Feature (not a linked/parametric feature); the source object is hidden
    since its geometry is consumed into the scaled copy.

    handle: source shape handle.
    factor: scalar for uniform scale, or [sx, sy, sz] for per-axis scale. All
        factors must be > 0.
    center: optional [x, y, z] mm pivot to scale about; when omitted the scale is
        about the world origin (so the shape also moves away from/toward origin).
    name: object label (default 'Scaled').

    Lengths in mm. Returns {handle, name, volume, factor} where `factor` is the
    normalized [sx, sy, sz] applied and `volume` (mm^3) equals the source volume
    times sx*sy*sz.
    """
    params = {"handle": handle, "factor": factor, "name": name}
    if center is not None:
        params["center"] = center
    return _call("scale_shape", **params)


@mcp.tool()
def copy_shape(
    handle: str,
    placement: list | None = None,
    name: str | None = None,
) -> dict:
    """Duplicate a shaped object as an INDEPENDENT static solid: later edits to the original
    do NOT reach the copy (add_part makes a link that does track it). Use it to seed a
    mirror/pattern, or for a standalone instance in an assembly.

    handle: the source object (must have a Shape); it is unchanged and stays visible.
    placement: absolute [x, y, z] mm for the copy's base (default: coincident with the source).
    name: default '<SourceName>_copy'.

    Returns {handle: a new 'copy_N' handle, name: the FreeCAD object name, volume (mm^3)}.
    """
    params = {"handle": handle}
    if placement is not None:
        params["placement"] = placement
    if name is not None:
        params["name"] = name
    return _call("copy_shape", **params)


@mcp.tool()
def measure_distance(
    a: str,
    b: str,
    a_ref: str | None = None,
    b_ref: str | None = None,
) -> dict:
    """Minimum (closest-approach) distance between two entities, mm — verify gaps,
    clearances, and contact. 0 means touching or interpenetrating; for overlap
    volume use min_clearance / interference_check.

    a, b: object handles.
    a_ref, b_ref: optional sub-shape to measure from instead of the whole solid —
        an f_* / e_* tag or "FaceN"/"EdgeN" (1-based).

    Returns {distance_mm, point_on_a ([x,y,z] mm), point_on_b, touching
    (distance_mm < 1e-7)}. A measurement: no handle.
    """
    params = {"a": a, "b": b}
    if a_ref is not None:
        params["a_ref"] = a_ref
    if b_ref is not None:
        params["b_ref"] = b_ref
    return _call("measure_distance", **params)


@mcp.tool()
def measure_angle(a: str, a_ref: str, b: str, b_ref: str) -> dict:
    """Angle (degrees) between two planar faces or two straight edges. Read-only.

    a, b: object handles. a_ref, b_ref: REQUIRED, one sub-shape of each, both of the SAME kind:
      - faces ('f_*' from list_faces/query_faces, 'FaceN', or 1-based int): the angle between
        their outward normals. Planar only.
      - edges ('e_*' from list_edges, 'EdgeN', or 1-based int): between their tangent
        directions. Straight only.
    A face with an edge, a non-planar face or a curved edge raises.

    Returns {angle_deg: 0..180, supplement_deg: 180 - angle_deg (the acute reading when
    angle_deg is obtuse), kind: "face"|"edge"}. Two adjacent box faces: 90; two opposite
    ones: 180, supplement 0.
    """
    return _call("measure_angle", a=a, a_ref=a_ref, b=b, b_ref=b_ref)


@mcp.tool()
def bounding_box(handle: str, oriented: bool = False, tight: bool = False,
                 deflection: float | None = None) -> dict:
    """Axis-aligned bounding box (AABB) of a shaped object, mm, world coordinates.
    Creates nothing.

    QUIRK: min/max/size are OCC's ANALYTIC box, an UPPER bound. A trimmed
    face is boxed by its untrimmed carrier surface, so cuts through fillets,
    chamfers, lofts or spheres can report mm of material that isn't there. Before
    calling a part wrong-sized, check `verified` and pass tight=True.

    oriented: also return the minimum-volume box at any orientation (OBB) under
    "oriented" (null if unsupported). Same analytic over-estimate.
    tight: also tessellate and return the mesh-derived box under "tight" — the
    trustworthy numbers. Opt-in: ~1.4s on a plate with 60 filleted holes.
    deflection: mesh chord tolerance mm for tight (default diagonal/2000, floor
    0.001).

    Returns {min, max, size, center ([x,y,z] mm, analytic), diagonal (mm),
    oriented (null | {size, center, diagonal}), verified, tight (null |
    {min, max, size, center, diagonal, deflection, triangles}), warnings (which
    face over-estimates, by how many mm)}.
    verified: "exact" (vertices touch all six faces) | "mesh_agrees" (tight found
    no disagreement) | "unverified" (usual on curved parts: upper bound only,
    re-run tight=True) | "over_estimate" (use "tight"; min/max/size wrong-big).
    The true box lies between "tight" and the analytic box.
    """
    params = {"handle": handle}
    if oriented:
        params["oriented"] = True
    if tight:
        params["tight"] = True
    if deflection is not None:
        params["deflection"] = float(deflection)
    return _call("bounding_box", **params)


@mcp.tool()
def min_clearance(a: str, b: str) -> dict:
    """Closest approach between two solids — the measured gap, richer than the
    binary interference_check. `a` and `b` are object handles. All lengths mm,
    volumes mm³.

    Returns a dict:
      status: "clear" (a positive gap separates them),
              "contact" (faces/edges touch, gap ~ 0), or
              "interference" (the solids interpenetrate / share material).
      clearance_mm: minimum distance between the two solids (mm). 0.0 when they
        are touching or interfering.
      overlap_volume_mm3: volume of interpenetration (mm³). Present ONLY when
        status == "interference".
      point_on_a: [x,y,z] of the closest point on `a`. Present when status is
        "clear" or "contact" (omitted for "interference").
      point_on_b: [x,y,z] of the closest point on `b`. Present when status is
        "clear" or "contact" (omitted for "interference").
    """
    return _call("min_clearance", a=a, b=b)


@mcp.tool()
def check_shape(handle: str) -> dict:
    """Check a shaped object's validity and topology before building on it — a
    guard after booleans/sweeps/imports. Inspection only; does NOT auto-repair.
    Watertight does not mean an internal channel is unobstructed: for ducts and
    manifolds use check_airtight_path.

    Returns {valid (OCC topology/geometry sound), watertight_solid (one solid AND
    valid AND closed — the 'safe to keep building' verdict), shape_type ('Solid',
    'Shell', 'Compound'; a Body wrapping one solid is 'Solid' with wrapped_in),
    closed (no free edges), solids (want 1), shells, faces, edges, volume_mm3,
    is_null, check (only when invalid; diagnostics in the worker log), check_error
    (only if diagnostics raised)}.
    """
    return _call("check_shape", handle=handle)


@mcp.tool()
def check_airtight_path(
    handle: str,
    inlet: str | int,
    outlet: str | int,
    min_aperture_mm2: float | None = None,
    pad_mm: float | None = None,
) -> dict:
    """Functional check for an enclosed-flow part (a vacuum adapter, manifold,
    duct): is there a single connected void joining the inlet to the outlet,
    bounded by solid everywhere else? This catches what `check_shape` cannot — a
    watertight solid can still have a blocked flow path or a hidden leak.
    Inspection only: measures, returns no handle, mutates nothing.

    handle: the part to inspect.
    inlet / outlet: a face reference naming each port OPENING (the rim face around
      the hole) — an f_* tag, 'FaceN', int index, or a role/name declared with
      annotate_face (e.g. "inlet"). Both ports are sealed with cap solids and the
      negative-space void is analysed.
    min_aperture_mm2: optional minimum acceptable bottleneck cross-section; a
      connected-but-pinched path (a near-zero 'almond slit') then fails.
    pad_mm: optional bounding-box margin (default max(2.0, 0.05*diagonal)).

    Returns a dict (lengths mm, areas mm², volumes mm³):
      ok                   (bool)  connected AND not leaky AND aperture >= threshold
      status               (str)   'airtight' | 'bottleneck' | 'blocked' | 'leaky'
      connected            (bool)  one void joins inlet and outlet
      leaky                (bool)  with both ports capped the cavity still reaches
                                   ambient, so an unintended opening exists
      min_aperture_mm2     (float|null) narrowest section of the flow void
      bottleneck_point     ([x,y,z]|null) a point on the narrowest section plane
      flow_void_volume_mm3 (float|null) volume of the connecting void
      void_components      (int)   number of void solids (ambient + enclosed)
      inlet / outlet       (str)   the resolved 'FaceN' references
      pad_mm               (float) the margin used
    """
    params = {"handle": handle, "inlet": inlet, "outlet": outlet}
    if min_aperture_mm2 is not None:
        params["min_aperture_mm2"] = min_aperture_mm2
    if pad_mm is not None:
        params["pad_mm"] = pad_mm
    return _call("check_airtight_path", **params)


@mcp.tool()
def classify_face_sides(handle: str, seal_ports: bool = True) -> list:
    """Inside-vs-outside topology: for every face, decide whether its outward side
    opens into an enclosed cavity (wetted) or ambient (exterior). Answers the
    "which faces are inside the airflow path" question from issue #19 and suggests
    a role per face. Inspection only; returns no handle, mutates nothing.

    With seal_ports=True (default) any declared inlet/outlet roles (annotate_face)
    are capped first, so an OPEN duct's bore reads as the enclosed flow cavity
    rather than as ambient.

    handle: the part. seal_ports: cap declared inlet/outlet before classifying.

    Returns a list (one per face) of dicts:
      tag / index    (str)  stable f_* tag and 'FaceN'
      kind           (str)  surface kind (planar/cylindrical/…)
      side           (str)  'interior' | 'ambient' | 'ambiguous'
      suggested_role (str)  'wetted' for interior, 'ambient' for exterior, else null
      declared_role  (str)  the role already annotated on this face, if any
    """
    return _call("classify_face_sides", handle=handle, seal_ports=seal_ports)


@mcp.tool()
def section_view(
    handle: str,
    plane: str = "XY",
    offset: float = 0.0,
    emit_profile: bool = False,
    name: str = "Section",
) -> dict:
    """Cut a solid with a plane and measure the exposed cross-section: the way to "see
    inside" a part blind. Does not modify the input. mm / mm^2.

    plane: "XY", "XZ", "YZ" (normals +Z, -Y, +X, as FreeCAD) or a datum-plane handle (its
    local +Z). offset: plane shift along its normal, mm (plane="XY", offset=10 cuts z=10).
    emit_profile: also add the section wires as a new registered object called `name` and
    return its handle (raises if the plane misses). Default: measure only.

    Returns {plane, offset_mm, normal, section_area_mm2 (closed wires), wire_count (0 = plane
    misses), closed_wire_count, bbox ({min, max, size} or None), handle?, name? (only with
    emit_profile)}.
    """
    params = {
        "handle": handle,
        "plane": plane,
        "offset": offset,
        "emit_profile": emit_profile,
        "name": name,
    }
    return _call("section_view", **params)


@mcp.tool()
def list_faces(handle: str) -> list:
    """List all faces of a shaped object with stable tags + geometric descriptors.

    Returns [{tag, index, kind, area, centroid, normal?, axis?, radius?}, ...].
    Tags survive geometry edits as long as the face's surface kind, area,
    centroid, and (where meaningful) normal/axis/radius do not change.
    Use the tag in subsequent calls instead of the FaceN index.
    """
    return _call("list_faces", handle=handle)


@mcp.tool()
def list_edges(handle: str) -> list:
    """List all edges of a shaped object with stable tags + descriptors.

    Returns [{tag, index, kind, length, centroid, axis?, radius?}, ...].
    Same stability story as list_faces.
    """
    return _call("list_edges", handle=handle)


@mcp.tool()
def query_faces(handle: str, predicate: dict) -> list:
    """Filter faces by a structured predicate. Returns matching descriptors.

    Predicate fields (all optional, ANDed):
      - kind / type: 'planar' | 'cylindrical' | 'conical' | 'spherical' | 'toroidal' | 'spline'
      - normal_dir: [x, y, z] unit vector for planar faces (with normal_tol)
      - radius_eq: float, matches cylindrical/conical/spherical (with radius_tol)
      - area_min / area_max: bounds in mm^2
    Optional ordering:
      - centroid_max / centroid_min: 'x' | 'y' | 'z' (sorts result)
      - order: 'area_desc' | 'area_asc'

    Example: {"type": "planar", "normal_dir": [0, 0, 1], "centroid_max": "z"}
    finds the topmost +Z-facing face.
    """
    return _call("query_faces", handle=handle, predicate=predicate)


@mcp.tool()
def resolve_face(handle: str, tag: str) -> dict:
    """Resolve a face tag to the current FaceN index. Errors on miss or ambiguity.

    Use this when you need to pass a (object, 'FaceN') reference into a tool
    that doesn't accept tags directly (e.g. legacy FEM constraints).
    """
    return _call("resolve_face", handle=handle, tag=tag)


@mcp.tool()
def resolve_edge(handle: str, tag: str) -> dict:
    """Resolve an edge tag to the current EdgeN index. Errors on miss or ambiguity."""
    return _call("resolve_edge", handle=handle, tag=tag)


@mcp.tool()
def make_body(name: str = "Body") -> dict:
    """Create a PartDesign Body. Subsequent sketches/features go inside it.

    Returns {handle, name}.
    """
    return _call("make_body", name=name)


@mcp.tool()
def make_datum_plane(
    body: str,
    base: str = "XY",
    offset: float = 0.0,
    name: str = "DatumPlane",
) -> dict:
    """Create a Datum Plane in a Body.

    base: 'XY' | 'XZ' | 'YZ' for body origin planes. Pass a face_tag dict
    {handle, tag} for attachment to a face on another shape.
    offset: shift along the plane normal in mm.
    """
    return _call(
        "make_datum_plane", body=body, base=base, offset=offset, name=name,
    )


@mcp.tool()
def make_sketch(body: str, plane: str = "XY", name: str = "Sketch") -> dict:
    """Create a sketch in a Body, attached to a plane.

    plane: 'XY' | 'XZ' | 'YZ' for origin planes, or a datum-plane handle.
    Returns {handle, name}.
    """
    return _call("make_sketch", body=body, plane=plane, name=name)


@mcp.tool()
def add_sketch_geometry(sketch: str, items: list) -> dict:
    """Append geometric primitives to a sketch.

    items is a list of dicts:
      - {type: 'line', start: [x,y], end: [x,y], construction?: bool}
      - {type: 'circle', center: [x,y], radius: float}
      - {type: 'arc', center: [x,y], radius, start_angle, end_angle}  (radians)
      - {type: 'point', pos: [x,y]}
    Returns {indices: [...]} — Sketcher-assigned indices for use in constraints.
    """
    return _call("add_sketch_geometry", sketch=sketch, items=items)


@mcp.tool()
def add_sketch_constraint(
    sketch: str,
    type: str,
    refs: list,
    value: float | None = None,
) -> dict:
    """Add a constraint to a sketch.

    type: Coincident, Horizontal, Vertical, Distance, DistanceX, DistanceY,
          Radius, Diameter, Equal, Parallel, Perpendicular, Tangent, Block,
          Symmetric, Angle.
    refs: list of [geom_idx, vertex_role] pairs. vertex_role: 0=edge, 1=start,
          2=end, 3=center.
    value: numeric value (mm or radians) for dimensional constraints.
    """
    params = {"sketch": sketch, "type": type, "refs": refs}
    if value is not None:
        params["value"] = value
    return _call("add_sketch_constraint", **params)


@mcp.tool()
def close_sketch(sketch: str) -> dict:
    """Recompute and report DOF status. Returns {geometry_count, constraint_count,
    open_vertices, fully_constrained}."""
    return _call("close_sketch", sketch=sketch)


@mcp.tool()
def pad(
    sketch: str,
    length: float = 10.0,
    symmetric: bool = False,
    reversed: bool = False,
    name: str = "Pad",
) -> dict:
    """Pad a sketch by `length` mm. symmetric=True extrudes both directions."""
    return _call(
        "pad", sketch=sketch, length=length,
        symmetric=symmetric, reversed=reversed, name=name,
    )


@mcp.tool()
def pocket(
    sketch: str,
    length: float = 10.0,
    through_all: bool = False,
    through: str | None = None,
    direction: str | None = None,
    reversed: bool = False,
    name: str = "Pocket",
    strict: bool = False,
) -> dict:
    """Subtract a pad of `length` mm from the body. through_all ignores length.

    through ('wall'|'body'): preferred over through_all. 'wall' ray-casts to the
      first exit and cuts exactly one wall — right for solids AND shelled bodies;
      'body' (legacy ThroughAll) punches every wall of a shell. Implies
      direction='into_body'; result carries wall_depth_mm.
    direction ('into_body'|'away_from_body', preferred over the legacy raw
      `reversed`, honoured only when neither is set): the tool probes both
      Reversed values and picks the one that does / does not remove material.
    strict: raise instead of warn on a degenerate pocket.

    Returns {handle, name, volume, removed_volume, volume_ratio}, plus `warnings`
    ONLY when the pocket removed the whole body or nothing (strict=True makes
    those errors). direction='away_from_body' never warns.
    """
    params = {
        "sketch": sketch, "length": length,
        "through_all": through_all, "reversed": reversed, "name": name,
        "strict": strict,
    }
    if direction is not None:
        params["direction"] = direction
    if through is not None:
        params["through"] = through
    return _call("pocket", **params)


@mcp.tool()
def revolve(
    sketch: str,
    axis: str = "Y",
    angle: float = 360.0,
    reversed: bool = False,
    name: str = "Revolution",
) -> dict:
    """Revolve a sketch around a body origin axis ('X'|'Y'|'Z') by `angle` deg."""
    return _call(
        "revolve", sketch=sketch, axis=axis, angle=angle,
        reversed=reversed, name=name,
    )


@mcp.tool()
def partdesign_fillet(
    feature: str, edges: list, radius: float = 1.0, name: str = "PdFillet",
    per_edge: bool = False, allow_partial: bool = False,
) -> dict:
    """PartDesign Fillet on edges of a feature in a Body. `edges`: e_* tags or 'EdgeN'
    strings; `radius` mm (> 0).

    Validated before a handle is issued, like fillet_edges (#283): Shape.isValid(),
    unchanged solid count, no growth of the tight bounding box. PartDesign needs it too:
    r=0.6 on a 40x40x1 pad returns an 'Up-to-date' single solid 15% LARGER than the pad.

    per_edge: add the edges one at a time, validating after each.
    allow_partial: accept a partial result instead of aborting (off by default).

    Returns {handle, name, volume (mm^3), edges (the 'EdgeN' names filleted), checks {valid,
    solids, envelope_ok, envelope_growth_mm, envelope_tol_mm}, mode ('batch' | 'per_edge'),
    partial}; when partial, also skipped_edges and a warnings entry. On a failed check the
    feature is removed, the Body's Tip is restored, and BlendCheckFailed is raised naming the
    offending edges and the subset that fillets cleanly.
    """
    return _call(
        "partdesign_fillet", feature=feature, edges=edges,
        radius=radius, name=name, per_edge=per_edge, allow_partial=allow_partial,
    )


@mcp.tool()
def partdesign_chamfer(
    feature: str, edges: list, size: float = 1.0, name: str = "PdChamfer",
    per_edge: bool = False, allow_partial: bool = False,
) -> dict:
    """PartDesign Chamfer on edges of a feature in a Body. `edges` accepts e_*
    tags or 'EdgeN' index strings; `size` is the chamfer leg in mm (> 0).

    Validated and rolled back on failure exactly like partdesign_fillet (issue
    #283), with the same per_edge / allow_partial opt-ins.

    Returns {handle, name, volume (mm^3), edges (the 'EdgeN' names actually
    chamfered), checks {valid, solids, envelope_ok, envelope_growth_mm,
    envelope_tol_mm}, mode, partial}; when partial is True, also skipped_edges
    and a warnings entry. On a failed check the feature is removed, the Body's
    Tip is restored, and BlendCheckFailed is raised naming the offending edges.
    """
    return _call(
        "partdesign_chamfer", feature=feature, edges=edges,
        size=size, name=name, per_edge=per_edge, allow_partial=allow_partial,
    )


@mcp.tool()
def hole(
    sketch: str,
    diameter: float = 5.0,
    depth_type: str = "ThroughAll",
    depth: float = 10.0,
    cut_type: str = "None",
    cut_diameter: float | None = None,
    cut_depth: float | None = None,
    threaded: bool = False,
    thread_type: str | None = None,
    thread_size: str | None = None,
    model_thread: bool | None = None,
    intended_for: str | None = None,
    through: str | None = None,
    direction: str | None = None,
    reversed: bool = False,
    name: str = "Hole",
    strict: bool = False,
) -> dict:
    """Drill a parametric Hole from a sketch (one or more circles) placed on a face
    of an existing body feature. Lengths mm.

    depth_type: 'Dimension' (use `depth`) or 'ThroughAll'.
    cut_type: 'None' | 'Counterbore' | 'Countersink' | 'Counterdrill'; when not
      'None', cut_diameter (head clearance) and cut_depth apply.
    threaded=True taps it. thread_type / thread_size are COUPLED enums ('M4' fits
      'ISOMetricProfile', not 'UNC') — discover them with list_thread_options().
    intended_for ('print'|'machine'|'drawing'): sets the ModelThread default when
      threaded. print → modelled thread (a printed pilot won't self-tap);
      machine/drawing → cosmetic thread (modelled threads bloat files and fight
      patterns/fillets). model_thread overrides it.
    through ('wall'|'body'): preferred over depth_type. 'wall' ray-casts to the
      first exit and drills exactly one wall — use it on shelled bodies, where
      'body' (ThroughAll) destroys the cavity. Implies direction='into_body';
      result carries wall_depth_mm.
    direction ('into_body'|'away_from_body', preferred over the legacy raw
      `reversed`, honoured only when neither is set; Hole and Pocket read it
      differently): picks the Reversed value that does / does not remove material.
    strict: raise instead of warn on a degenerate hole.

    Returns {handle, name, volume, removed_volume, volume_ratio}, plus `warnings`
    ONLY when the hole consumed the whole body or removed nothing (strict=True
    makes those errors). direction='away_from_body' never warns.
    """
    params = {
        "sketch": sketch, "diameter": diameter, "depth_type": depth_type,
        "depth": depth, "cut_type": cut_type, "threaded": threaded,
        "reversed": reversed, "name": name, "strict": strict,
    }
    if model_thread is not None:
        params["model_thread"] = model_thread
    if intended_for is not None:
        params["intended_for"] = intended_for
    if cut_diameter is not None:
        params["cut_diameter"] = cut_diameter
    if cut_depth is not None:
        params["cut_depth"] = cut_depth
    if thread_type is not None:
        params["thread_type"] = thread_type
    if thread_size is not None:
        params["thread_size"] = thread_size
    if direction is not None:
        params["direction"] = direction
    if through is not None:
        params["through"] = through
    return _call("hole", **params)


@mcp.tool()
def list_thread_options(thread_type: str | None = None) -> dict:
    """Discover the COUPLED ThreadType / ThreadSize enums on the hole tool.

    Call with no args to list valid thread_type values. Call with
    thread_type=... to list the valid thread_size values for that type
    (the coupling: thread_size='M4' is valid for 'ISOMetricProfile' but not
    for 'UNC'). Use this BEFORE calling hole(threaded=True, thread_type=...,
    thread_size=...) to avoid a failed enum-value call.

    Returns either {thread_types: [...]} or {thread_type, thread_sizes: [...]}.
    """
    params = {}
    if thread_type is not None:
        params["thread_type"] = thread_type
    return _call("list_thread_options", **params)


@mcp.tool()
def linear_pattern(
    feature: str,
    direction: str | dict = "X",
    length: float = 10.0,
    occurrences: int = 2,
    reversed: bool = False,
    name: str = "LinearPattern",
) -> dict:
    """Repeat a PartDesign feature linearly along a direction.

    direction: 'X'|'Y'|'Z' for body origin axes, or {handle, edge: tag|'EdgeN'}
    for an edge-aligned direction.
    length: total span (mm) covered by the pattern.
    occurrences: number of copies (>=2). Includes the original.
    """
    return _call(
        "linear_pattern", feature=feature, direction=direction,
        length=length, occurrences=occurrences, reversed=reversed, name=name,
    )


@mcp.tool()
def polar_pattern(
    feature: str,
    axis: str | dict = "Z",
    angle_deg: float = 360.0,
    occurrences: int = 2,
    reversed: bool = False,
    name: str = "PolarPattern",
) -> dict:
    """Repeat a PartDesign feature around an axis.

    axis: 'X'|'Y'|'Z' for body origin axes, or {handle, edge: tag|'EdgeN'}.
    angle_deg: total swept angle (default 360 = full circle).
    occurrences: number of copies (>=2). Includes the original.
    """
    return _call(
        "polar_pattern", feature=feature, axis=axis,
        angle_deg=angle_deg, occurrences=occurrences,
        reversed=reversed, name=name,
    )


@mcp.tool()
def mirrored(
    feature: str,
    plane: str | dict = "YZ",
    name: str = "Mirrored",
    offset: float = 0.0,
) -> dict:
    """Mirror a solid, or a PartDesign feature, across a plane.

    feature: any solid's handle (an imported part, a primitive, a whole Body) gives a
    new solid, the opposite-hand part, and leaves the source as it is. A feature
    inside a Body gives a feature that adds its reflection to that Body.
    plane: 'XY'|'XZ'|'YZ', a datum-plane handle string, or {handle, face: tag|'FaceN'}.
    offset: mm, solids only: plane='YZ', offset=40 mirrors about X = 40.
    Returns {handle, name, volume}.
    """
    return _call("mirrored", feature=feature, plane=plane, name=name, offset=offset)


@mcp.tool()
def loft(
    sketches: list,
    closed: bool = False,
    ruled: bool = False,
    reversed: bool = False,
    name: str = "Loft",
) -> dict:
    """Loft (additively) between two or more sketches.

    sketches: ordered list of sketch handles. The first becomes the Profile,
    the rest become Sections.
    closed: True connects the last section back to the first (toroidal).
    ruled: True uses straight ruled surfaces between adjacent sections.
    """
    return _call(
        "loft", sketches=sketches, closed=closed, ruled=ruled,
        reversed=reversed, name=name,
    )


@mcp.tool()
def sweep(
    profile: str,
    spine: str,
    mode: str = "Standard",
    transition: str = "Transformed",
    name: str = "Sweep",
) -> dict:
    """Sweep a profile sketch along a spine sketch (additive pipe).

    profile: handle of the cross-section sketch.
    spine: handle of the path sketch (in the same body).
    mode: 'Standard' | 'Frenet' | 'Auxiliary' | 'Binormal'.
    transition: 'Transformed' | 'Right corner' | 'Round corner'.
    """
    return _call(
        "sweep", profile=profile, spine=spine,
        mode=mode, transition=transition, name=name,
    )


@mcp.tool()
def helix(
    radius: float = 5.0,
    pitch: float = 2.0,
    height: float = 10.0,
    angle: float = 0.0,
    name: str = "Helix",
) -> dict:
    """Generate a Part::Helix curve. radius, pitch, height in mm. angle (deg)
    is the cone angle (0 = cylindrical helix, >0 = conical).

    Returns a handle to a 1D helical curve. To get a 3D helical solid (e.g.
    for threads), use the curve as the spine of a sweep.
    """
    return _call(
        "helix", radius=radius, pitch=pitch, height=height,
        angle=angle, name=name,
    )


@mcp.tool()
def thickness(
    base: str,
    open_faces: list,
    thickness: float = 1.0,
    reversed: bool = True,
    join: str | None = None,
    mode: str | None = None,
    name: str = "Thickness",
) -> dict:
    """Hollow out a solid into a shell.

    base: handle of the body's tip feature (the solid to hollow).
    open_faces: list of {handle, face: tag|'FaceN'} that become the shell's
    openings.
    thickness: wall thickness (mm).
    reversed: True (default) grows the wall INWARD into the solid (the natural
    "hollow this part" interpretation). False grows outward.
    join: 'Arc' | 'Intersection'.
    mode: 'Skin' | 'Pipe' | 'RectoVerso'.
    """
    params = {
        "base": base, "open_faces": open_faces,
        "thickness": thickness, "reversed": reversed, "name": name,
    }
    if join is not None:
        params["join"] = join
    if mode is not None:
        params["mode"] = mode
    return _call("thickness", **params)


@mcp.tool()
def draft(
    base: str,
    faces: list,
    angle_deg: float = 1.0,
    neutral_plane: dict | None = None,
    reversed: bool = False,
    name: str = "Draft",
) -> dict:
    """Apply a draft angle to faces (for moldability).

    base: feature handle.
    faces: list of {handle, face: tag|'FaceN'}.
    angle_deg: draft angle (positive degrees).
    neutral_plane: {handle, face: tag|'FaceN'} for the plane along which the
    angle is measured (typically the parting plane).
    reversed: flip the direction of the draft.
    """
    params = {
        "base": base, "faces": faces, "angle_deg": angle_deg,
        "reversed": reversed, "name": name,
    }
    if neutral_plane is not None:
        params["neutral_plane"] = neutral_plane
    return _call("draft", **params)


@mcp.tool()
def list_documents() -> list:
    """List all open documents: [{name, label, file_path, dirty, active, object_count}, ...]."""
    return _call("list_documents")


@mcp.tool()
def set_active_document(name: str) -> dict:
    """Switch the active document by name (the value returned from new_document/open_document)."""
    return _call("set_active_document", name=name)


@mcp.tool()
def close_document(name: str = "active") -> dict:
    """Close a document by name (or 'active' for the currently active one).
    Frees its objects and invalidates any handles into the closed doc.
    Returns {closed, invalidated_handles}."""
    return _call("close_document", name=name)


@mcp.tool()
def transaction_open(label: str = "Transaction") -> dict:
    """Begin an undoable transaction on the active document. Pair with
    transaction_commit (keep the changes) or transaction_abort (roll back).
    Transactions nest — the most-recent open is committed/aborted first.
    """
    return _call("transaction_open", label=label)


@mcp.tool()
def transaction_commit() -> dict:
    """Commit the most recent open transaction; changes are kept."""
    return _call("transaction_commit")


@mcp.tool()
def transaction_abort() -> dict:
    """Roll back the most recent open transaction. Implementation note:
    FreeCAD 1.1 headless `abortTransaction` is unreliable, so the worker
    commits then undoes — net effect is a clean rollback.
    """
    return _call("transaction_abort")


@mcp.tool()
def add_sketch_external(sketch: str, ref: dict) -> dict:
    """Project an external edge/face/vertex into a sketch as construction geometry.

    ref: {handle, edge: tag|'EdgeN'} (or face/vertex variant; or {handle, tag}
    where tag is e_/f_ prefixed). The projected element gets a negative geom
    index so subsequent constraints can reference it. Use this to make a sketch
    that stays anchored to upstream geometry (e.g. a hole 5mm from a tagged
    edge that survives pad-length edits).
    """
    return _call("add_sketch_external", sketch=sketch, ref=ref)


@mcp.tool()
def get_object(handle: str) -> dict:
    """Dump a handle's properties + shape stats. Useful when no dedicated tool
    exposes what you need."""
    return _call("get_object", handle=handle)


@mcp.tool()
def set_property(handle: str, name: str, value: Any) -> dict:
    """Set a single property by name on an object. Coerces lists → Vector for
    Vector properties; other values pass through."""
    return _call("set_property", handle=handle, name=name, value=value)


@mcp.tool()
def verify_feature(
    handle: str,
    expected_delta_mm3: float,
    tolerance: float = 0.05,
    abs_tolerance: float = 0.01,
) -> dict:
    """Compare a feature's actual volume change with the signed change you expected. Run after
    each additive/subtractive operation to catch silent failures: a Pocket that under-cut on a
    curved surface, a Hole outside the body, a Cut whose Tool missed the Base.

    handle: PartDesign feature (Pad/Pocket/Hole/Revolve/etc.) or Part::Cut.
    expected_delta_mm3: SIGNED: subtractive negative, additive positive. The wrong sign is its
    own error.
    tolerance: relative (0.05 = 5%). abs_tolerance: mm³, for tiny expected changes. Passes
    if EITHER is met.

    Returns {passed, message, actual_delta_mm3, expected_delta_mm3, ratio,
    previous_volume_mm3, current_volume_mm3, handle, name}. Does NOT raise on mismatch:
    check `passed`."""
    return _call(
        "verify_feature",
        handle=handle,
        expected_delta_mm3=expected_delta_mm3,
        tolerance=tolerance,
        abs_tolerance=abs_tolerance,
    )


@mcp.tool()
def set_visibility(handle: str, visible: bool) -> dict:
    """Override an object's persistent Visibility flag. By default save_document
    auto-hides producer-inputs (the Base/Tool of a Cut, features inside a Body)
    so the re-opened doc shows just the final composition. Use this to override —
    e.g. to keep a reference primitive visible next to a derived part. Note
    that the next save_document with visibility_hygiene=True (the default) may
    re-hide it; pass visibility_hygiene=False to save_document to lock the
    override in."""
    return _call("set_visibility", handle=handle, visible=visible)


@mcp.tool()
def fillet_edges(
    handle: str, edges: list, radius: float = 1.0,
    per_edge: bool = False, allow_partial: bool = False,
) -> dict:
    """Fillet edges of a shaped Part object. `edges`: e_* tags (preferred), 'EdgeN'
    strings, or 1-based ints; `radius` mm (> 0).

    Validated before a handle is issued (#283) — this OCC fillet can silently
    return corrupt geometry (a 20 mm cube, all 12 edges at r=11, comes back one
    LARGER solid). Checks: Shape.isValid(), unchanged solid count, no growth of
    the tight bounding box.

    per_edge: add edges one at a time, validating each (slower; for blend-hostile
        geometry).
    allow_partial: accept a partial result instead of aborting (off by default).

    Returns {handle, name, volume (mm^3), edges (indices filleted), checks {valid,
    solids, envelope_ok, envelope_growth_mm, envelope_tol_mm}, mode ('batch' |
    'per_edge'), partial}; when partial, also skipped_edges and a warning that the
    solid is NOT the part asked for. On failure it retries per edge, removes the
    feature and raises BlendCheckFailed naming the offending edges and the subset
    that fillets cleanly — never a handle to corrupt geometry.
    """
    return _call("fillet_edges", handle=handle, edges=edges, radius=radius,
                 per_edge=per_edge, allow_partial=allow_partial)


@mcp.tool()
def boolean_op(op: str, base: str, tool: str, strict: bool = False) -> dict:
    """Boolean operation on two objects by handle.

    op: 'cut' (base minus tool), 'fuse' (union), 'common' (intersection), or 'fragments'
    (touching solids stay separate but mesh conformally: one material each; `solids`
    [{solid, centroid, volume}] says which number is which part).
    strict: raise instead of warning on a degenerate cut.

    Returns {handle, volume, removed_volume (base - result mm3; negative on a
    fuse), volume_ratio (result/base, None if base empty)}, plus `warnings` ONLY
    on a degenerate cut: annihilation (result ~0) or miss (result == base).
    """
    return _call("boolean_op", op=op, base=base, tool=tool, strict=strict)


@mcp.tool()
def export_shape(
    path: str, object: str | None = None
) -> dict:
    """Export a shape to STEP/IGES/BREP/STL. Format inferred from path extension.

    object: FreeCAD object name (NOT a AnkusDrive handle). If omitted, exports
    the document's single final shape: inputs consumed by another feature (a
    cut's base/tool, Body features) are skipped, and solids win over sketches.
    If more than one final shape remains, it raises and lists them. It never
    picks one for you.
    """
    return _call("export_shape", path=path, object=object)


@mcp.tool()
def run_script(code: str, auto_register: bool = True) -> Any:
    """Escape hatch: execute Python in the worker with App/Part/ObjectsFem in scope.

    Set `__result__` in the script to return a JSON-serializable value.

    auto_register (default True): any new shape-bearing object the script
    creates is automatically registered into the handle table. The result
    includes a `registered` list of {handle, name, type} entries so the next
    tool call (render_view, list_faces, fillet_edges, mass_properties, etc.)
    can address script-created objects via handle without a separate
    register_handle round-trip.

    Off by default (0.6.0): served only when the install sets ANKUSDRIVE_ALLOW_RUN_SCRIPT
    to true; otherwise this tool is not registered at all.

    Returns {result, registered}.
    """
    # origin="mcp" marks agent-supplied code: the worker refuses it when the switch is
    # off, while package-internal callers (feature templates, `ankusdrive run`) pass
    # no origin (#378).
    return _call("run_script", code=code, auto_register=auto_register, origin="mcp")


@mcp.tool()
def register_handle(object: str, prefix: str = "manual") -> dict:
    """Register an existing FreeCAD object into the AnkusDrive handle table.
    Use after run_script (when auto_register=False), or for an object that
    open_document did not list, so later tool calls accept it.

    object: the FreeCAD object's .Name (e.g. 'Helix001', 'Cut').
    prefix: handle prefix (default 'manual'). Each call returns a fresh handle;
            registering the same object twice produces two aliases.
    Returns {handle, name, type, label}."""
    return _call("register_handle", object=object, prefix=prefix)


@mcp.tool()
def mass_properties(handle: str, density: float | None = None) -> dict:
    """Mass properties of a shaped object: volume (mm³), surface area (mm²),
    centroid, bounding box, inertia tensor. If density (kg/mm³) is given,
    also returns mass (kg) and valid_range_ok (false: no material has it, so check the
    unit). Steel = 7.9e-6, aluminum = 2.7e-6, ABS = 1.05e-6.
    """
    params = {"handle": handle}
    if density is not None:
        params["density"] = density
    return _call("mass_properties", **params)


@mcp.tool()
def make_assembly(name: str = "Assembly") -> dict:
    """Create an App::Part container to hold linked parts. Returns {handle, name}."""
    return _call("make_assembly", name=name)


@mcp.tool()
def add_part(
    assembly: str,
    source: dict,
    placement: list | dict | None = None,
    name: str = "Part",
    mate: dict | None = None,
) -> dict:
    """Add a part to an assembly via App::Link.

    source is one of:
      {"handle": "<handle>"}                          — link an in-doc body
      {"path": "/path/to/part.FCStd"}                 — link first body / subassembly
      {"path": "/path/to/part.FCStd", "object": "X"}  — link named object
    placement: [x, y, z] or {position: [...], axis: [...], angle_deg: ...}.
    mate: place by aligning this part's published interface frame to an
      already-placed parent's, instead of (or after) a raw placement:
      {"child_iface": "<name>", "parent": "<link-name|handle>",
       "parent_iface": "<name>"}. Frames come from publish_interface.
    """
    params = {"assembly": assembly, "source": source, "name": name}
    if placement is not None:
        params["placement"] = placement
    if mate is not None:
        params["mate"] = mate
    return _call("add_part", **params)


@mcp.tool()
def list_assembly_parts(assembly: str) -> list:
    """List parts of an assembly: name, type, linked-target name, position, volume."""
    return _call("list_assembly_parts", assembly=assembly)


@mcp.tool()
def interference_check(assembly: str, budget_s: float | None = None) -> list | dict:
    """Volume of intersection between every pair of parts. Returns
    [{a, b, interference_mm3}, ...] descending; [] = no interference.
    budget_s: stop after ~that many seconds, returning
    {hits, complete, pairs_remaining, untested, ...} instead."""
    if budget_s is None:
        return _call("interference_check", assembly=assembly)
    return _call("interference_check", assembly=assembly, budget_s=budget_s,
                 _timeout=2.0 * budget_s + 1800.0)


@mcp.tool()
def bom_extract(
    assembly: str, density: float | None = None, recursive: bool = True,
    orderable: bool = False, check_stock: bool = True,
) -> list | dict:
    """Walk an assembly and return [{part, count, total_volume_mm3, total_mass_kg?}, ...]
    grouped by source (component file + object), NOT the bare object name, so two
    distinct components both named "Box" don't collapse into one row. density
    (kg/mm³) is optional.

    recursive (default True): descend into linked subassemblies (App::Part) so the
    BOM flattens to leaf parts. False counts each subassembly as one line.

    orderable (default False): opt in to the BUYABILITY view — is every purchased
    line on this BOM a part that actually exists off the shelf? The default return is
    unchanged — a bare list — because everything downstream consumes it. With
    orderable=True you instead get a dict:

      rows          the same BOM rows, each also carrying designation / standard /
                    part_class plus the catalog verdict (stocked, catalog_code,
                    catalog)
      consumables   purchased parts that are NOT modelled objects and would
                    otherwise never reach a BOM — today the O-ring an oring_groove
                    was cut for, counted across every part that calls for it
      undesignated  purchased rows a buyer cannot order from (no designation)
      not_stocked   rows naming a part nobody stocks, each with a reason and the
                    nearest stocked alternatives
      designation   the full designation_check verdict
      stocked_count how many purchased lines resolved to a stocked item
      ok            False when anything purchased is undesignated OR not stocked

    check_stock=False designates without checking availability. A design built out of
    fasteners that do not exist is the failure this catches, and the offending rows
    stay IN the list rather than being quietly dropped. Availability is a curated
    snapshot of a market (`captured`, `market`), not physics."""
    params: dict = {"assembly": assembly, "recursive": recursive}
    if density is not None:
        params["density"] = density
    if orderable:
        params.update({"orderable": True, "check_stock": check_stock})
    return _call("bom_extract", **params)


@mcp.tool()
def standard_part_designate(
    handle: str | None = None, designation: str | None = None,
    family: str | None = None, spec: dict | None = None,
) -> dict:
    """The canonical, orderable designation of a purchased standard part — the string
    a buyer can actually quote against: "ISO 4762 M4×12 A2", "608-2RS",
    "AS568-214 NBR70". A BOM row that reads "SocketHeadCapScrew" is not a buyable
    line; this is what turns it into one.

    Three ways in:
      handle       read the designation add_fastener / add_bearing / add_thread
                   stamped on the part when it was built. An object with no stamp
                   reports designation=None plus whether its NAME reads like a
                   purchased part. Nothing is ever inferred from geometry, so a
                   hand-modelled bracket cannot acquire a false designation.
      designation  normalise/parse a string — 'iso4762 m4x12 a2' becomes
                   'ISO 4762 M4×12 A2', so two spellings of one part can never
                   become two BOM lines.
      family+spec  build one from facts. family is fastener | bearing | oring |
                   threaded_rod, and spec is respectively
                   {kind, size, length, grade} / {designation, seals} /
                   {inner_diameter, cross_section, compound} /
                   {diameter, pitch, length, grade}.

    Offline and deterministic — no network, no supplier, no credentials.

    Returns the designation card: {ok, family, standard, designation, complete,
    reason, purchased, ...family-specific fields}. complete=False means the string is
    not yet enough to order against (typically nobody said which material grade),
    with `reason` naming the gap — a missing fact is reported, never defaulted to a
    plausible-looking lie."""
    params: dict = {}
    for k, v in (("handle", handle), ("designation", designation),
                 ("family", family), ("spec", spec)):
        if v is not None:
            params[k] = v
    return _call("standard_part_designate", **params)


@mcp.tool()
def designation_check(assembly: str | None = None, rows: list | None = None,
                      recursive: bool = True) -> dict:
    """Gate: every purchased part on this assembly must be orderable.

    Flags BOM rows a buyer cannot act on — a purchased standard part with no
    canonical designation, or one whose designation is missing a fact needed to order
    it (no material grade). Run it before quoting or releasing a package: a BOM whose
    purchased lines are geometry names silently pushes the sourcing work onto a human,
    once per revision.

    Purchased-ness is EXACT for AnkusDrive-generated parts (the object carries a stamp)
    and a documented name heuristic for everything else — so a hand-modelled
    "Bracket" is never flagged, while a hand-modelled "M6Screw" is. Pass `rows`
    instead of `assembly` to check BOM rows you already hold.

    Returns {ok, findings, purchased, designated, undesignated, incomplete, basis};
    each finding carries part / count / code (no_designation |
    incomplete_designation) / certainty (stamped | name_heuristic) / reason. ok=False
    means the BOM cannot be ordered as it stands."""
    params: dict = {"recursive": recursive}
    if assembly is not None:
        params["assembly"] = assembly
    if rows is not None:
        params["rows"] = rows
    return _call("designation_check", **params)


@mcp.tool()
def catalog_search(family: str | None = None, standard: str | None = None,
                   kind: str | None = None, size: str | None = None,
                   length: float | None = None, min_length: float | None = None,
                   max_length: float | None = None, grade: str | None = None,
                   drive: str | None = None, limit: int = 50) -> dict:
    """Browse the off-the-shelf catalog: which standard components actually EXIST, in
    which sizes, in which stocked lengths. Call it while designing, before you commit
    geometry to a number — it is the difference between a design somebody can build
    and one that needs a special.

    The dimensional corpora (threads/bearings/stock) tell you what a part measures.
    This one tells you whether it is a thing you can buy. Nothing else in AnkusDrive
    knows that an ISO 4762 M4×12 is a stocked item and an M4×13 is not.

    Every argument is an optional filter:
      family      screw | set_screw | nut | washer | retaining_ring | pin |
                  bearing | oring | threaded_rod
      standard    a product standard or alias — "ISO 4762" or "DIN 912"
      kind        the product's kind tag (socket_head_cap_screw, nyloc_nut, ...)
      size        thread designation, nominal mm, shaft/bore mm, or AS568 dash
      length      an exact stocked length, or a min_length/max_length window (mm)
      grade       property class / material ("8.8", "A2-70", "NBR70")
      drive       hex_socket | hex
      limit       max rows (default 50)

    Offline, deterministic, zero network.

    Returns {ok, count, truncated, items, standards, fidelity, captured, market,
    not_covered}. Each item is {standard, name, family, kind, drive, size, size_kind,
    lengths (the stocked ladder, narrowed to any length filter), length_count,
    grades, length_measured, designation?}. Availability is a curated snapshot of a
    MARKET (see `market` and `captured`), not physics — and read `not_covered` before
    concluding from an empty result that a part does not exist."""
    params: dict = {"limit": limit}
    for k, v in (("family", family), ("standard", standard), ("kind", kind),
                 ("size", size), ("length", length), ("min_length", min_length),
                 ("max_length", max_length), ("grade", grade), ("drive", drive)):
        if v is not None:
            params[k] = v
    return _call("catalog_search", **params)


@mcp.tool()
def catalog_nearest(standard: str, size: str, length: float | None = None,
                    grade: str | None = None) -> dict:
    """Snap a desired standard part to the nearest one that actually exists.

    This is the call that changes how you design. Ask for an ISO 4762 M4×13 and it
    tells you that 12 and 16 are stocked and 13 is not — which turns "I need a 13 mm
    screw" into "I need to adjust my stack-up to 12 or 16". Use it the moment a
    fastener length falls out of a dimension chain, before the geometry hardens
    around a size nobody sells.

    standard: a product standard or alias ("ISO 4762", "DIN 912", "ISO 7380-1").
    size: thread designation, nominal mm, or shaft/bore mm.
    length: the wanted length in mm. Omit it for a product with no length dimension
        (a nut, a washer, a circlip), or to list the whole stocked ladder.
    grade: optional property class / material, used to complete the designation the
        call hands back.

    Exact arithmetic on a DISCRETE ladder: nothing is interpolated, and nothing is
    silently rounded on your behalf. A length between two rungs is not a part, so you
    get both rungs and the signed deltas and you decide which way to move.

    Returns {ok, standard, name, size, requested_length, exact, stocked, below, above,
    nearest [{length, delta}], lengths, grades, designation, reason, fidelity,
    captured, market}. `designation` is the canonical designation of the RECOMMENDED
    part, so the answer is directly usable in a BOM. ok=True means what you asked for
    is already stocked."""
    params: dict = {"standard": standard, "size": size}
    if length is not None:
        params["length"] = length
    if grade is not None:
        params["grade"] = grade
    return _call("catalog_nearest", **params)


@mcp.tool()
def catalog_check(designation: str | None = None,
                  handle: str | None = None) -> dict:
    """Is this exact part something you can buy off the shelf?

    Pass a canonical `designation` ("ISO 4762 M4×12 A2", "608-2RS") or the `handle` of
    a part whose designation was stamped when it was generated. Offline and
    deterministic.

    Returns {ok, code, standard, size, length, stocked, grade_ok, reason, nearest,
    lengths, grades, fidelity, captured, market}, where code is:
      stocked           the size/length exists and the material is listed (for a
                        cut-to-length product like threaded rod, any length up to the
                        longest stock bar counts, with a note that it is a cut)
      not_stocked       the size exists but the LENGTH is not a stocked rung —
                        `nearest` names the rungs either side
      size_not_stocked  the standard does not cover this size at all
      grade_not_listed  the size exists, that material does not
      not_catalogued    the product standard is outside this corpus's coverage. That
                        is an absence of evidence, explicitly NOT a claim that the
                        part is unavailable — check `not_covered` from catalog_search
      undesignated      there was no designation to check
    ok is True only for `stocked`."""
    params: dict = {}
    if designation is not None:
        params["designation"] = designation
    if handle is not None:
        params["handle"] = handle
    return _call("catalog_check", **params)


@mcp.tool()
def envelope_check(assembly: str, envelopes: dict) -> list:
    """Keep-out gate: assert each named part's world bounding box stays inside its
    declared envelope. envelopes maps a part's link name (or label) to
    {"min": [x,y,z], "max": [x,y,z]} in the assembly frame. Returns violations
    [{part, axis, got, allowed}, ...]; empty means everything is within its box."""
    return _call("envelope_check", assembly=assembly, envelopes=envelopes)


@mcp.tool()
def publish_interface(handle: str, name: str, frame: dict) -> dict:
    """Record a named interface frame on a component so other parts can mate to it
    — the published "here is where you bolt to me, and how it's oriented".

    handle: the component's shaped object.
    name: interface name (e.g. "lid_seat", "bolt_circle", "bore_axis").
    frame: {origin:[x,y,z], z_axis:[...]?, x_axis:[...]?}. z_axis defaults +Z,
      x_axis +X. Extra keys (e.g. bolt-circle metadata) are stored verbatim.

    Persists in the component's .FCStd as a JSON property bag, so merge_assembly
    can mate against it later. Returns {handle, name, frame, interfaces}."""
    return _call("publish_interface", handle=handle, name=name, frame=frame)


@mcp.tool()
def annotate_face(
    handle: str,
    face: str | int,
    role: str,
    name: str | None = None,
    meta: dict | None = None,
) -> dict:
    """Declare the semantic ROLE of a face — what it is FOR — so later edits can be
    checked against intent instead of re-derived from raw geometry. The role binds
    to the face's stable f_* tag and persists in the .FCStd as a JSON property bag
    (same mechanism as publish_interface); it survives save/reopen. Once declared,
    check_airtight_path accepts the role/name directly (e.g. inlet="inlet").

    handle: the part.
    face: an f_* tag, 'FaceN', or int index of the face to annotate.
    role: one of 'inlet' | 'outlet' | 'sealing' | 'wetted' | 'ambient' | 'mating'.
    name: optional unique label for this annotation (default: the role, then
      role_2, role_3, …); re-using a name updates that annotation.
    meta: optional dict stored verbatim (e.g. {"spec": "32mm hose"}).

    Returns a dict: {handle, name (the annotation key used), role, tag (the f_*
    the role is bound to), index ('FaceN' at annotation time), roles (sorted list
    of all annotation names now on the part)}."""
    params = {"handle": handle, "face": face, "role": role}
    if name is not None:
        params["name"] = name
    if meta is not None:
        params["meta"] = meta
    return _call("annotate_face", **params)


@mcp.tool()
def list_face_roles(handle: str) -> list:
    """Read back the semantic face roles declared on a part (see annotate_face).

    Each entry re-resolves its stored tag against the CURRENT geometry, so a
    drifted or deleted face is reported rather than silently resolving wrong.

    Returns a list (sorted by name) of dicts:
      name    (str)   the annotation key
      role    (str)   inlet | outlet | sealing | wetted | ambient | mating
      tag     (str)   the f_* face tag the role is bound to
      present (bool)  whether that tag still resolves on the current shape
      index   (str)   'FaceN' on the current shape (only when present)
      meta    (dict)  the verbatim metadata (only when set)
    """
    return _call("list_face_roles", handle=handle)


@mcp.tool()
def declare_intent(handle: str, contract: dict) -> dict:
    """Record the functional invariants a part must keep satisfying, so they can
    be re-checked after every edit (see verify_intent). Persists in the .FCStd as
    a JSON property bag (AD_Intent); one contract per part — re-declaring replaces.

    handle: the part.
    contract: a dict with any of these (declare at least one):
      watertight     (bool)  require check_shape's watertight_solid verdict.
      airtight_path  (dict)  {inlet, outlet, min_aperture_mm2?}; each port is a
                             face tag / 'FaceN' / int / declared role-or-name.
      required_faces (list)  face tags / 'FaceN' / declared role-or-names that
                             must still resolve (catches a deleted/drifted face).

    Returns {handle, contract} — the stored contract."""
    return _call("declare_intent", handle=handle, contract=contract)


@mcp.tool()
def verify_intent(handle: str) -> dict:
    """Re-run every invariant declared with declare_intent — the regression gate
    to run after each edit. Composes check_shape / check_airtight_path / face-role
    resolution; never raises on a failing invariant (a failure is a passed=False
    row), so it is safe to call in a loop. Inspection only; mutates nothing.

    handle: the part (must have a declared intent contract).

    Returns a dict:
      handle   (str)
      ok       (bool)  True iff every declared invariant passed
      results  (list)  one {invariant, passed, detail} per declared invariant —
                       invariant in {watertight, airtight_path, required_faces},
                       detail a human-readable summary of what was measured
    """
    return _call("verify_intent", handle=handle)


@mcp.tool()
def verify_contract(handle: str, contract: dict) -> dict:
    """Build-time self-check of a component against its manifest slice (RFC §11.3):
    a builder calls this on its OWN part before save, so a contract violation is
    caught locally and cheaply instead of after a fan-in merge (build → merge →
    gate-fail → rebuild becomes build → self-check → fix). Never raises on a
    failing check (a failure is a passed=False row), so it is safe to call in a
    loop. Inspection only; mutates nothing.

    handle: the component's shaped object.
    contract: the component's slice — all keys optional, give at least one:
      envelope   {min:[x,y,z], max:[x,y,z]}   the part's LOCAL bbox must fit in it.
      interfaces {name: {origin:[x,y,z], z_axis?:[x,y,z], tol_mm?, angle_tol_deg?}}
                 each named frame must be PUBLISHED (publish_interface) and within
                 tolerance of the contracted origin (and axis, if z_axis given) —
                 catches "forgot to publish" / "published in the wrong place".
      features   [ {kind, ...} ]  per-feature self-checks:
                   {kind:"gear",   module_mm, teeth, internal?, tol_mm?}
                   {kind:"bore",   diameter_mm, tol_mm?}
                   {kind:"extent", axis:"x"|"y"|"z", length_mm, tol_mm?}
      intent     bool                          also run verify_intent.

    Returns {handle, ok, results:[{check, passed, detail}]} — ok True iff every
    check passed; check names are envelope / interface:<name> / feature:<name> /
    intent."""
    return _call("verify_contract", handle=handle, contract=contract)


@mcp.tool()
def component_contract_check(handle: str, brief: dict) -> dict:
    """Builder-side contract gate for one component (issue #169) — the local half of
    the gate merge_assembly re-runs at fan-in. Any MCP host builds a component with
    the full AnkusDrive tool surface, then calls this on its part BEFORE saving,
    against its `builder brief` (a ankusdrive.builder_brief/1 slice), and repairs any
    failing check. Catching a violation here turns the expensive loop (build → merge
    → gate-fail → rebuild) into a cheap local one. Never raises on a failing check.

    handle: the component's shaped object.
    brief:  a builder brief. Only three of its keys drive checks (the rest guide the
            build, not the gate):
      envelope   {min:[x,y,z], max:[x,y,z]}   the part's LOCAL bbox must fit inside.
      interfaces {name: {origin?:[x,y,z], z_axis?:[x,y,z], tol_mm?, angle_tol_deg?}}
                 each named frame must be PUBLISHED (publish_interface) with a sane
                 frame, and within tolerance of a pinned origin/axis if the brief
                 gives one.
      performance {requirements?: [{name, limit}], required?: bool}   the quantitative
                 spec (#226) the builder must DECLARE (declare_performance, no looser
                 than briefed) and PROVE (verify_performance) before fan-in.

    Checks run: watertight (check_shape's one-clean-solid verdict), envelope (local
    bbox inside the keep-out box), interface:<name> (published + sane + in tol),
    performance_spec:<name> (declared as briefed) and performance:<name> (the last
    RECORDED verify_performance verdict says it is met).

    A performance requirement the record says is NOT met fails the gate. One with no
    verdict yet — never verified, a solve still in flight, or a verdict invalidated by a
    later edit — is neither passed nor failed: it comes back in `skipped` with a reason,
    because "unverified" is not "fine" and must not be actioned as either.

    Returns {handle, ok, checks:[{check, passed, detail}], reasons:[...],
    skipped:[{check, reason}], performance?} — ok True iff every check passed (skips
    never move it); reasons is the failing checks' details. A part that declares no
    performance contract gets no performance rows, empty `skipped` and no `performance`
    key, so the geometric gate is unchanged."""
    return _call("component_contract_check", handle=handle, brief=brief)


@mcp.tool()
def interface_align_check(assembly: str, pairs: list, tol_mm: float = 1e-3) -> list:
    """Gate: verify declared interface pairs coincide in world space — the
    "do the OTHER interfaces line up?" check for multi-interface mates. After the
    primary mate seats a part, this confirms its secondary interfaces (a second
    bolt pattern, a bore axis) actually meet the parent's.

    pairs: [{child, child_iface, parent, parent_iface}, ...] (child/parent are
    link names in the assembly). Returns misaligned pairs [{..., gap_mm}], empty
    if every pair coincides within tol_mm."""
    return _call("interface_align_check", assembly=assembly, pairs=pairs,
                 tol_mm=tol_mm)


@mcp.tool()
def validate_manifest(manifest: str) -> dict:
    """Validate a manifest WITHOUT building it (the cheap front door, RFC §11.7).
    Structural + cross-reference checks a JSON shape can't enforce: every component
    has exactly one of file/manifest/library; a library carries a tool; every
    instance references a known component; every mate/check references a known
    instance; a present `schema` is the known version ("ankusdrive.manifest/1").

    manifest: path to the manifest JSON.

    Returns {ok, problems, schema, manifest_hash} — ok is True iff problems is
    empty; manifest_hash fingerprints the contract content (what the lockfile
    records so a stale contract is detectable). Run this before merge_assembly to
    reject a malformed contract before any geometry is built."""
    return _call("validate_manifest", manifest=manifest)


@mcp.tool()
def merge_assembly(manifest: str) -> dict:
    """Construct-up an assembly from a manifest JSON (the coordinator's one call):
    create the doc, link each component by file path, place it, recompute, and run
    the gates. Component files resolve relative to the manifest's directory; links
    auto-reload, so re-running picks up updated components (deterministic,
    idempotent).

    manifest shape:
      { "name": "gearbox", "root": "gearbox.FCStd",
        "components": {"<id>": {"file": "rel/part.FCStd", "object": "<name>"?,
                                "envelope": {"min":[...],"max":[...]}?}},
        "instances": [{"component":"<id>", "name":"<instance>"?,
                       "placement": [x,y,z] | {position,axis,angle_deg},
                       "mate": {"child_iface","parent","parent_iface",
                                "verify_align":{"child_iface","parent_iface"}?}?}],
        "mates": [{"child","parent","child_iface","parent_iface",
                   "verify_align":{...}?}]? }

    Placement positions anchors; mate-by-frame positions everything else by
    aligning published interface frames (see publish_interface).

    Any component carrying a PERFORMANCE contract (declare_performance, #226) is gated
    on it too, with no manifest opt-in: the merge consults the verdict
    verify_performance last RECORDED on that part and never measures, so it stays
    synchronous and deterministic. A requirement measured as NOT met fails the merge; a
    requirement with no verdict yet is neither passed nor failed and rides in
    report["performance"]["skipped"] — "unverified" is never read as "fine".

    Returns {assembly, doc, root, placed, gates:{interference, bom, envelope,
    interface_align?, typed?, requirements?, mobility?, performance?}, ok,
    requirements?, mobility?, performance?, children?, library?}. The `performance`
    gate and report block are absent entirely when no component declares a contract."""
    return _call("merge_assembly", manifest=manifest)


@mcp.tool()
def assembly_lock(manifest: str, lockfile: str | None = None) -> dict:
    """Write a lockfile recording each component's content hash, published-
    interface hash, and mate dependencies — the provenance baseline a coordinator
    uses to detect drift across a team. Call after a clean merge. lockfile
    defaults to <manifest>.lock.json. Returns {lockfile, components}."""
    return _call("assembly_lock", manifest=manifest, lockfile=lockfile)


@mcp.tool()
def assembly_lock_check(manifest: str, lockfile: str | None = None) -> dict:
    """Compare current component files to a lockfile and classify drift (change
    propagation, RFC §9):
      modified          — file changed since lock
      interface_changed — published interface frames moved (subset of modified)
      stale             — mates to an interface_changed component and was NOT
                          itself rebuilt: a neighbor that needs re-dispatch
      new / removed     — components added to / dropped from the manifest
    ok = nothing stale and no new/removed (safe to re-merge without re-dispatch).
    Returns {modified, interface_changed, stale, new, removed, ok}."""
    return _call("assembly_lock_check", manifest=manifest, lockfile=lockfile)


@mcp.tool()
def make_drawing_page(name: str = "Page", template: str | None = None) -> dict:
    """Create a TechDraw page using a built-in A4 landscape template by default.
    template: optional absolute path to a .svg template."""
    params = {"name": name}
    if template is not None:
        params["template"] = template
    return _call("make_drawing_page", **params)


@mcp.tool()
def add_projection_group(
    page: str,
    body: str,
    views: list | None = None,
    name: str = "ProjGroup",
) -> dict:
    """Add a multi-view projection group of `body` to a drawing page.
    views: list of FreeCAD view codes ('Front', 'Top', 'Right', 'Left',
    'Bottom', 'Rear', 'FrontTopLeft', etc.). Default: ['Front', 'Top', 'Right'].
    """
    params = {"page": page, "body": body, "name": name}
    if views is not None:
        params["views"] = views
    return _call("add_projection_group", **params)


@mcp.tool()
def export_drawing(page: str, path: str) -> dict:
    """Export a drawing page to PDF, SVG, or DXF (format inferred from the path
    extension), headless. PDF/SVG are composed from the template, the per-view
    geometry, and any dimensions/annotations on the page; DXF uses FreeCAD's
    native page writer. Returns {path, size, format, views, dimensions}."""
    return _call("export_drawing", page=page, path=path)


@mcp.tool()
def add_dimension(
    page: str,
    view: str | None = None,
    auto: bool = False,
    edge: str | None = None,
    face: str | None = None,
    kind: str = "aligned",
    half_angle: bool = False,
    from_point: list | None = None,
    to_point: list | None = None,
    views: list | None = None,
    tolerance: dict | None = None,
) -> dict:
    """Add dimension(s) to a drawing page. Modes (pick one):
      * auto=True: overall horizontal + vertical extents for every part-view (or
        only `views`, by name or projection code).
      * view + edge=<edge tag>: true length of a model edge (the real length, not
        the foreshortened projection).
      * view + kind='diameter'|'radius' + edge=<circular edge tag>: ⌀/R of a hole
        or arc.
      * view + kind='angle' + face=<conical face tag>: included angle (2×) of a
        cone/countersink/taper; half_angle=True for the half-angle.
      * view + from_point/to_point ([x,y,z] model points): point to point.
    view: a view handle, object name, or projection code ('Front', 'Top', ...).
    kind: 'aligned' (default) | 'horizontal' | 'vertical' | 'diameter' | 'radius'
      | 'angle'.
    tolerance: rendered next to the value: {"sym": 0.1} for ±0.1, {"plus": ..,
      "minus": ..}, or {"fit": "H7"} / {"fit": "H7/g6"} (ISO 286 hole-side limits
      at the basic size).
    Returns {dimensions: [{handle, name, type, value}, ...]}; value is the true
    measured size.
    """
    params: dict = {"page": page}
    if tolerance is not None:
        params["tolerance"] = tolerance
    if auto:
        params["auto"] = True
        if views is not None:
            params["views"] = views
    else:
        if view is None:
            raise ValueError("add_dimension requires `view` unless auto=True")
        params["view"] = view
        params["kind"] = kind
        if kind == "angle":
            if face is None:
                raise ValueError("angle add_dimension needs a conical face=<tag>")
            params["face"] = face
            if half_angle:
                params["half_angle"] = True
        elif edge is not None:
            params["edge"] = edge
        elif from_point is not None and to_point is not None:
            params["from_point"] = from_point
            params["to_point"] = to_point
        else:
            raise ValueError(
                "manual add_dimension needs edge, face (angle), or from_point/to_point")
    return _call("add_dimension", **params)


@mcp.tool()
def add_annotation(page: str, text: str, x: float = 20.0, y: float = 20.0,
                   name: str = "Note") -> dict:
    """Add a free text annotation to a drawing page at page position (x, y) in
    mm (origin bottom-left, +Y up, matching TechDraw view placement).
    Returns {handle, name, text}."""
    return _call("add_annotation", page=page, text=text, x=x, y=y, name=name)


@mcp.tool()
def add_feature_note(page: str, feature: str, text: str | None = None,
                     kind: str = "feature", x: float = 20.0, y: float = 20.0,
                     name: str = "FeatureNote") -> dict:
    """Attach an explicit manufacturing NOTE that satisfies a curved/periodic
    feature the drawing_gate enumerates (issue #108) — the 'per CAD model / profile
    table' coverage for geometry a single number can't capture (a freeform/BSpline
    wall's profile, a tooth pattern's full parameter set) or a documented cone angle.
    `feature` is the enumerated feature id (e.g. 'FREEFORM1', 'PAT1', 'CONE1', from
    drawing_gate's `enumerated_features`); `text` defaults to a sensible callout.
    The gate reads the note back as coverage. Returns {handle, name, feature, text}."""
    return _call("add_feature_note", page=page, feature=feature, text=text,
                 kind=kind, x=x, y=y, name=name)


@mcp.tool()
def set_title_block(
    page: str,
    part: str | None = None,
    material: str | None = None,
    rev: str | None = None,
    drawn_by: str | None = None,
    date: str | None = None,
    project: str | None = None,
    units: str | None = None,
) -> dict:
    """Populate the drawing's title block (composed bottom-right on SVG/PDF export;
    calling this opts the page into rendering it). Scale, sheet size, units and
    part name are auto-derived; these fields override or add to them. Returns
    {handle, name, fields}.
    """
    params: dict = {"page": page}
    for k, v in (("part", part), ("material", material), ("rev", rev),
                 ("drawn_by", drawn_by), ("date", date),
                 ("project", project), ("units", units)):
        if v is not None:
            params[k] = v
    return _call("set_title_block", **params)


@mcp.tool()
def drawing_gate(page: str, process: str = "auto",
                 datums_declared: bool = False,
                 require_ballooned: bool = False) -> dict:
    """Manufacturing-completeness gate for a drawing page: do the placed dimensions
    fully and non-redundantly reconstruct the part? Reads the real solid + placed
    dimensions and accounts degrees of freedom, process-aware: 'prismatic' needs
    each hole located X/Y from a datum and the block sized W×H×T; 'turned' needs
    only Ø + axial length per step. process='auto' infers it.

    Datum discipline (a location not measured from a datum face → no_datum) turns
    on when faces carry role='datum' (annotate_face), or with datums_declared=True.
    require_ballooned=True also fails unballooned characteristics (not_ballooned;
    see balloon_drawing), as a release flow does.

    Returns {ok, violations, slots_total, slots_covered, process, features,
    dimensions, enumerated_features, datum_faces, section_recommended ({recommended,
    reasons, feature_ids}; see add_section_view), ballooned ({ok, total, ballooned,
    missing})}. Each violation has a `code` (under = size/location missing;
    redundant = DOF dimensioned twice; conflict = twice with disagreeing values;
    extra = pins nothing; no_datum; not_ballooned) and a `reason`. ok=True means
    manufacturing-complete.
    """
    return _call("drawing_gate", page=page, process=process,
                 datums_declared=datums_declared,
                 require_ballooned=require_ballooned)


@mcp.tool()
def fit_page(page: str, margin: float = 8.0) -> dict:
    """Auto-fit a drawing to its sheet: recentre the views so the part AND its
    placed dimensions sit inside the printable border (clear of the title block).
    The projection group's Automatic scale already sizes the part; its dimensions
    extend a fixed margin beyond it which can run off an edge — call this after
    placing dimensions to slide everything inside. `margin` mm is the border inset.
    Returns {scale, fits, envelope, border}; fits=False means the part + dims are too
    large even when centred (use a larger sheet)."""
    return _call("fit_page", page=page, margin=margin)


@mcp.tool()
def drawing_legibility(page: str, min_gap: float = 0.5) -> dict:
    """Legibility gate for a drawing page: on the ACTUAL placed graphics, flag the
    ways the layout becomes unreadable — overlapping dimension labels, a dimension
    line crossing a view it does not reference, or anything past the sheet border.

    min_gap (mm) is the breathing room required between two labels. Returns {ok,
    violations, labels, segments, views}; each violation has a `code`
    (overlap/crosses_view/out_of_border) and a human `reason`. ok=True means the
    placed dimensions read cleanly on the sheet. Inspection balloons count as placed
    graphics too — a numbered circle sitting on a neighbour or off the sheet is
    flagged like any other label."""
    return _call("drawing_legibility", page=page, min_gap=min_gap)


# --- inspection: ballooned prints, plans, FAI reports (issue #232) ------------


@mcp.tool()
def add_gdt_callout(page: str, control: str, zone: float,
                    datums: list | None = None, feature: str | None = None,
                    mmc_bonus: float = 0.0, modifier: str = "",
                    view: str = "", x: float = 20.0, y: float = 40.0,
                    name: str = "Fcf") -> dict:
    """Place a GD&T feature control frame on a drawing page, so the tolerance is
    declared on the print: it renders as a compartmented symbol and
    inspection_plan / fai_report read it back as a ballooned characteristic.

    control: ASME Y14.5 characteristic, as gdt_check accepts: flatness,
        straightness, circularity, cylindricity, profile_line, profile_surface,
        perpendicularity, parallelism, angularity, position, concentricity, runout,
        total_runout.
    zone: tolerance zone mm (Ø-prefixed for position, concentricity, circularity,
        cylindricity).
    datums: ordered datum reference frame, e.g. ["A", "B", "C"]. With datums the
        plan routes it to CMM; datum-free form controls go to the surface plate.
    feature: optional enumerated feature id (drawing_gate `enumerated_features`).
    mmc_bonus: material-condition bonus tolerance, mm, for the controls gdt_check gives one.
    modifier: free text in the tolerance compartment (e.g. "Ⓜ").
    x / y: page position mm (origin bottom-left, +Y up).

    Returns {handle, name, control, zone, datums, text}.
    """
    params: dict = {"page": page, "control": control, "zone": zone,
                    "mmc_bonus": mmc_bonus, "modifier": modifier, "view": view,
                    "x": x, "y": y, "name": name}
    if datums is not None:
        params["datums"] = datums
    if feature is not None:
        params["feature"] = feature
    return _call("add_gdt_callout", **params)


@mcp.tool()
def balloon_drawing(page: str, renumber: bool = False) -> dict:
    """Number every characteristic on a drawing page (dimensions, feature control
    frames, feature notes) with an inspection balloon, rendered on SVG/PDF export;
    inspection_plan and fai_report key their rows on it.

    Numbers are a persistent IDENTITY: re-running reassigns nothing, a new
    dimension gets the next number, a deleted one RETIRES its number (never reused).
    renumber=True restarts from 1 and invalidates existing inspection records.
    Call after dimensions are placed and fit_page has run.

    Returns {count, balloons (source object name -> number), assigned, kept,
    retired, next_balloon}.
    """
    return _call("balloon_drawing", page=page, renumber=renumber)


@mcp.tool()
def inspection_plan(page: str, ratio: float = 10.0) -> dict:
    """The ballooned characteristic list for a drawing page as data (every dimension,
    feature control frame, feature note), with nominal, limits, and a suggested
    measurement method per row. The method follows the tolerance: the `ratio`:1
    gauge rule (default 10:1) walked down a per-family instrument ladder (bores
    use pin/bore gauges; datum-referenced GD&T → CMM; datum-free form → surface
    plate). Resolution is exact; instrument mapping is shop convention, hence
    fidelity='correlation'.

    Returns {ok, characteristics, count, by_method, unmeasurable, retired,
    next_balloon, fidelity, band_pct, basis}. ok=False means something cannot be
    inspected as drawn: no_tolerance (untoleranced size) or no_instrument (band
    finer than any instrument), named in `unmeasurable`.
    """
    return _call("inspection_plan", page=page, ratio=ratio)


@mcp.tool()
def fai_report(page: str, results: dict | None = None, path: str | None = None,
               part: str | None = None, rev: str | None = None,
               reference: str = "", ratio: float = 10.0) -> dict:
    """First-article inspection report for a drawing page, shaped like AS9102 Rev B
    Form 3: one row per ballooned characteristic with the Form 3 fields, limits,
    suggested method, and computed status.

    results: balloon number -> measured value; rows are accepted/rejected against
        limits. For `position` pass {"x":.., "y":..} (deviation 2·√(x²+y²), as
        gdt_check). Omit for a BLANK form: every row 'not_evaluated', never a pass.
    path: optionally write .csv (data), .svg or .pdf (printable table).
    part / rev: identity stamped in; default page part name / title-block rev.
    reference: AS9102 field 6 (Reference Location); defaults to each
        characteristic's view.

    NOT a certified AS9102 submission (every artifact says so).

    Returns {ok, columns, rows, summary, disclaimer, part, rev, plan_ok,
    unmeasurable, path?, size?, format?}; ok=False means a characteristic measured
    out of limits.
    """
    params: dict = {"page": page, "reference": reference, "ratio": ratio}
    for k, v in (("results", results), ("path", path), ("part", part), ("rev", rev)):
        if v is not None:
            params[k] = v
    return _call("fai_report", **params)


@mcp.tool()
def add_thumbnail(page: str, name: str = "IsoThumb") -> dict:
    """Place a small isometric pictorial (vector TechDraw view) in the sheet's
    top-right corner IF it fits without crowding existing views/dimensions. It is
    pinned there, never dimensioned, and ignored by drawing_gate. Call it AFTER
    views, dimensions and fit_page.

    Returns {placed, box, scale?, view?, reason?}; placed=False with a reason when
    the corner is occupied.
    """
    return _call("add_thumbnail", page=page, name=name)


@mcp.tool()
def add_section_view(page: str, auto: bool = True, process: str = "auto",
                     name: str = "Section", symbol: str = "A") -> dict:
    """Add a cross-section view when the part has internal features the outline /
    hidden-line views convey ambiguously (counterbore, blind hole/bore, pocket).
    The need is judged from the real solid; the cut runs lengthwise through such a
    feature and the view is placed in clear space.

    auto (default True): add it ONLY if hidden internal geometry exists, else
        return {added: False, recommended: False}; auto=False forces a section.
    process: 'auto' | 'prismatic' | 'turned' — how features are enumerated.

    Returns {added, recommended, reasons, feature_ids, view?, normal?, origin?}.
    drawing_gate's `section_recommended` tells you in advance.
    """
    return _call("add_section_view", page=page, auto=auto, process=process,
                 name=name, symbol=symbol)


@mcp.tool()
def render_view(
    handle: str,
    view: str = "iso",
    width: int = 512,
    height: int = 512,
    deflection: float = 0.5,
    edges: bool = True,
) -> dict:
    """Render an isometric/orthographic view of a shaped object as a PNG.

    view: 'iso' | 'top' | 'bottom' | 'front' | 'back' | 'left' | 'right' | 'side'.
    deflection: tessellation accuracy in mm (smaller = finer mesh, slower).
    edges: draw triangle edges over filled faces.

    Returns {image, width, height, view, vertices, triangles}; the PNG follows as an
    image block (`image` = its position).
    """
    mesh = _call("tessellate", handle=handle, deflection=deflection)
    png = _render.render_mesh(
        mesh["vertices"], mesh["triangles"],
        width=width, height=height, view=view, edges=edges,
    )
    return {
        "png_base64": base64.b64encode(png).decode("ascii"),
        "width": width,
        "height": height,
        "view": view,
        "vertices": len(mesh["vertices"]),
        "triangles": len(mesh["triangles"]),
    }


@mcp.tool()
def render_views(
    handle: str,
    views: list[str] | None = None,
    width: int = 384,
    height: int = 384,
    deflection: float = 0.5,
) -> dict:
    """Render multiple views of a single object. Returns {views: {view_name: {image,...}}}.
    Default views: ['iso', 'top', 'front']."""
    if views is None:
        views = ["iso", "top", "front"]
    mesh = _call("tessellate", handle=handle, deflection=deflection)
    out = {}
    for v in views:
        png = _render.render_mesh(
            mesh["vertices"], mesh["triangles"],
            width=width, height=height, view=v,
        )
        out[v] = {
            "png_base64": base64.b64encode(png).decode("ascii"),
            "width": width,
            "height": height,
        }
    return {"views": out, "vertices": len(mesh["vertices"]), "triangles": len(mesh["triangles"])}


@mcp.tool()
def visual_review(handle: str, intent: str | None = None, views: list[str] | None = None) -> dict:
    """Independent second opinion: renders views (default iso, front, top, right) and
    asks a Claude vision model whether they match the intent (the text you pass, else
    the declare_intent contract). ADVISORY: never replaces geometric gates
    (verify_intent, check_shape). Opt-in, off by default: runs only with
    ANKUSDRIVE_VISUAL_REVIEW=1, ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN) and
    ankusdrive[review] installed; then the PNGs and intent text go to the Anthropic API.

    Returns {enabled: false, reason, how_to_enable} when off; else {enabled, ok,
    verdict: {matches_intent, confidence, observed_features, discrepancies, notes},
    model, usage, request_id, views, intent_source, advisory} or {ok: false, error}.
    """
    import json as _json
    from ankusdrive import visual_review as _vr

    def _render_pngs(names, size):
        mesh = _call("tessellate", handle=handle, deflection=0.5)
        return {v: _render.render_mesh(mesh["vertices"], mesh["triangles"], width=size,
                                       height=size, view=v, edges=False, supersample=2)
                for v in names}

    def _declared_intent():
        raw = (_call("get_object", handle=handle).get("properties") or {}).get("AD_Intent")
        try:
            return _json.loads(raw) if raw else {}
        except ValueError:
            return {}

    return _vr.review(handle, intent, views, render=_render_pngs, read_intent=_declared_intent)


@mcp.tool()
def render_fem_results(
    analysis: str,
    field: str = "vonmises",
    view: str = "iso",
    deformation_scale: str | float = "auto",
    width: int = 640,
    height: int = 512,
    edges: bool = True,
) -> dict:
    """Picture of a completed FEM result: the surface colored by a field, with the deformed
    shape and a colorbar.

    field: 'vonmises' | 'displacement' | 'temperature'. view: a preset ('iso'|'top'|'front'|…)
    or a camera "azimuth,elevation", e.g. "45,35". deformation_scale: 'auto' draws the peak
    displacement as ~8% of the model diagonal; a number is used verbatim; '0' hides the
    deformed shape.

    Returns {image, width, height, field, units, min, max, view, node_count, triangle_count, trust,
    valid_range_ok?, warnings?}, the last three as in fem_run."""
    surf = _call("fem_field_surface", analysis=analysis, field=field)

    # A custom camera may arrive as "az,el"; presets stay strings.
    cam: object = view
    if isinstance(view, str) and "," in view:
        parts = view.split(",")
        cam = (float(parts[0]), float(parts[1]))

    scale: object = deformation_scale
    if isinstance(deformation_scale, str) and deformation_scale != "auto":
        scale = float(deformation_scale)

    png = _render.render_fem_results(
        surf["vertices"], surf["triangles"], surf["values"],
        displacements=surf.get("displacements"),
        view=cam, deformation_scale=scale,
        width=width, height=height,
        field_label=surf["field"], units=surf.get("units", ""),
        edges=edges,
    )
    return {
        "png_base64": base64.b64encode(png).decode("ascii"),
        "width": width,
        "height": height,
        "field": surf["field"],
        "units": surf.get("units", ""),
        "min": surf["min"],
        "max": surf["max"],
        "view": view,
        "node_count": surf["node_count"],
        "triangle_count": surf["triangle_count"],
        **{k: surf[k] for k in ("trust", "valid_range_ok", "warnings") if k in surf},
    }


@mcp.tool()
def render_photoreal(
    handle: str | None = None,
    renderer: str = "auto",
    view: str = "iso",
    material: str | None = None,
    width: int = 800,
    height: int = 600,
    parts: list[dict] | None = None,
    appearances: dict[str, Any] | None = None,
    scene: str | None = None,
    quality: str | None = None,
    device: str | None = None,
    output_dir: str | None = None,
) -> dict:
    """Photorealistic "hero image" of a part or a whole assembly — presentation
    quality, unlike render_view's fast software-rasterized preview.

    Call render_capabilities first when unsure what is installed. renderer='auto'
    (default) uses Blender (Cycles, full install, run headless) when it resolves,
    otherwise POV-Ray (or another FreeCAD Render add-on renderer). Name one to force
    it: 'Blender' | 'Povray' | 'Luxcore' | 'Appleseed' | 'Cycles' (the stripped
    standalone build, not Blender) | 'Ospray' | 'Pbrt'. Renders never modify the
    live model.

    What to render: `handle` (a part, or an assembly handle — every leaf part is
    rendered in place) or `parts`, a list of {handle, appearance?, name?} entries.
    Appearance per part: `appearances` maps an assembly's part names (as
    list_assembly_parts reports them) to an appearance; `parts[].appearance` sets it
    inline; `material` is the fallback for every unassigned part. An appearance is a
    card name ('Aluminium', 'Brass', 'Carpaint', 'Emission', 'Glass', 'GlossyPlastic',
    'Gold', 'Iron', 'Matte', 'RoughPlastic', ...) or a neutral PBR dict {base?, color
    ('#rrggbb' or linear [r,g,b]), metallic, roughness, emission, emission_strength,
    transmission, ior, coat, finish ('none'|'fdm_layers'|'brushed'),
    layer_height_mm}. Unknown cards/fields raise listing the valid ones.

    Blender-only (reported under `ignored` on an add-on renderer): per-part
    appearance, scene ('studio': seamless cyclorama, soft key/fill/rim area lights,
    contact shadows), quality ('draft' 16 | 'preview' 64 (default) | 'final' 384
    samples, OIDN-denoised), device ('auto' GPU-if-present | 'cpu' | 'gpu'), and
    output_dir (where render.png + render.blend are written; default a temp dir).
    view: 'iso' | 'top' | 'bottom' | 'front' | 'back' | 'left' | 'right' | 'side'.

    Returns {image, png_path, renderer, auto_selected, view, material, width,
    height}. The Blender backend adds {blend_path, scene, quality, samples, denoised,
    device, blender_version, elapsed_s, parts: [{name, material, triangles}]}: open
    blend_path in Blender 5.1+ (optionally with Blender's own MCP server connected) to
    art-direct the scene further — AnkusDrive does not drive that server. When 'auto'
    falls back off Blender the result carries `suggestion` {renderer, why, install}:
    relay its `install` command to the user verbatim rather than installing anything.
    Not installed: Blender/'auto' return {ok: False, renderer, status, reason,
    install}; a named add-on renderer raises with install guidance.

    Presentation-only: output is not bit-reproducible, so it is kept out of the
    reliability/golden tests. Renders can take seconds to minutes (extended worker
    timeout); prefer render_photoreal_submit for quality='final'.
    """
    return _call(
        "render_photoreal", _timeout=600.0,
        handle=handle, renderer=renderer, view=view, material=material,
        width=width, height=height, parts=parts, appearances=appearances,
        scene=scene, quality=quality, device=device, output_dir=output_dir,
    )


@mcp.tool()
def render_photoreal_submit(
    handle: str | None = None,
    renderer: str = "auto",
    view: str = "iso",
    material: str | None = None,
    width: int = 800,
    height: int = 600,
    parts: list[dict] | None = None,
    appearances: dict[str, Any] | None = None,
    scene: str | None = None,
    quality: str | None = None,
    device: str | None = None,
    output_dir: str | None = None,
) -> dict:
    """Start a photorealistic render asynchronously; returns immediately with
    {job_id, status, renderer} instead of blocking for the whole render.

    Use this (rather than render_photoreal) for renders that may take a long time —
    quality='final', large images, big assemblies — so the worker stays responsive.
    Poll render_job(job_id) until status is 'done' (then it returns the PNG and, for
    Blender, blend_path) or 'failed'. Same arguments, renderer selection and
    not-installed miss dict as render_photoreal; see render_capabilities for what
    resolves on this machine.
    """
    return _call(
        "render_photoreal_submit",
        handle=handle, renderer=renderer, view=view, material=material,
        width=width, height=height, parts=parts, appearances=appearances,
        scene=scene, quality=quality, device=device, output_dir=output_dir,
    )


@mcp.tool()
def render_job(job_id: str, discard: bool = False) -> dict:
    """Poll an async render started by render_photoreal_submit.

    Returns {job_id, status} where status is 'running', 'done', or 'failed'. When
    'done', also returns {image, png_path, renderer, view, material, width,
    height}; when 'failed', {error}. The result remains available for repeat polls.

    Pass discard=True once you have a terminal result to free the job immediately
    (drops the cached image and closes its temp document); ignored while running.
    Jobs are also auto-evicted oldest-first once finished jobs exceed an internal cap.
    """
    return _call("render_job", job_id=job_id, discard=discard)


@mcp.tool()
def render_capabilities() -> dict:
    """Report which photoreal renderers are usable right now — Blender (the studio
    backend) and the FreeCAD Render add-on renderers — so you can pick one for
    render_photoreal, or tell the user exactly what to install, instead of
    discovering availability by trial and error.

    Takes no arguments and renders nothing. Resolves Blender like a solver
    (ANKUSDRIVE_BLENDER_PATH -> PATH -> per-OS install dirs, incl. the versioned
    `Blender Foundation\\Blender X.Y` and /opt|~/.local/opt/blender-*) and launches it
    once (cached) to read its version and GPU; resolves each add-on renderer as
    render_photoreal would, changing no settings.

    Returns {default_renderer ('auto'), auto_selects (the renderer 'auto' would use
    now, or None), recommended ('Blender'), platform, available (ready renderer names
    for `renderer=`), renderers: {name: {available, backend ('blender' |
    'render_addon'), path or install_hint, ...}} — Blender adds version, device, gpu,
    oidn, supported, scenes, qualities, devices, finishes — materials (appearance card
    names), appearance_fields (the PBR dict keys), addon_importable, addon_error (when
    the add-on does not import), and `suggestion` {renderer, why, install} while
    Blender is missing}. When the user wants better renders, relay the Blender
    `install_hint` verbatim — never run installers yourself. setup_status reports the
    same install under the `studio_render` family.
    """
    return _call("render_capabilities", _timeout=120.0)


@mcp.tool()
def solve_capabilities() -> dict:
    """Which external solvers are usable right now, by *_submit family.

    A binary is looked for by ANKUSDRIVE_<SOLVER>_PATH, then PATH, then the usual install
    dirs; a wheel by importability. Executes and installs nothing.

    `families[*].any_available` is the gate to trust: AnkusDrive can DRIVE that family
    here. A solver no tool can build a case for is under `prepared_case_only` and does NOT
    set it: today SU2, which only runs a `case_dir` you prepared (*.cfg + *.su2).

    Returns {platform, available (sorted ready names), unwired,
    prepared_case_only, solvers: {name: {available, kind ('binary'|'wheel'), family,
    extra, and either path/module (when available) or install_hint, plus
    prepared_case_only when nothing can build it a case}}, families: {family:
    {solvers, available, unwired, prepared_case_only, any_available}}, extras:
    {extra: [solver names]} for `pip install ankusdrive[<extra>]`, toolsets: {enabled,
    disabled: {family: {label, tools, enable}}}, cases: {root, count, bytes,
    bytes_exact, keep, max_gb, grace_s, reaping}}. A family under `toolsets.disabled` exists
    but is switched off here: tell the user its `enable` instruction.

    `cases.root` is where every solver deck is written: at most `keep` dirs and `max_gb` GB,
    reaped oldest first, none younger than `grace_s` s."""
    out = _call("solve_capabilities")
    if isinstance(out, dict):
        out["toolsets"] = TOOLSETS
    return out


@mcp.tool()
def setup_status(verify_freecad_boot: bool = False, verify_image: bool = False) -> dict:
    """`ankusdrive doctor` as data: FreeCAD and every solver family, each found or missing
    with the exact fix. Call this when the user asks to set up, diagnose, or finish installing
    AnkusDrive, then walk them through the `fix`/`install_hint` commands for their `platform`.

    Read-only: nothing is executed, installed or mutated (`verify_freecad_boot=True` boots
    FreeCAD once to read its version, for a user who doubts the install runs).

    `verify_image=True` checks, OVER THE NETWORK, that this repository signed the solver
    container's image, adding `container_image.verification` = {status, reason, repo,
    workflow, allowed_by_config, self_declared}. status: `verified`; `unsigned` (no
    attestation: expected for a self-built or older image, or no network/`gh`;
    ANKUSDRIVE_ALLOW_UNVERIFIED_IMAGE=1 silences it); `mismatch` (attested by a DIFFERENT
    repository: say plainly that it is an image claiming to be ours); `unavailable` (could not
    run, see `reason`; never report it as authentic). `self_declared` is never evidence.

    Returns {platform: {system, machine}, freecad: {available, path, source,
    version?, fix?}, install: {kind, source} (venv | pipx | uv_tool | uvx | mcpb —
    the install every fix string is written for), toolsets: {enabled, disabled:
    {family: {label, tools, enable}}} (tool families switched off in this install and
    exactly how to switch each on), run_script: {allowed, enable?} (whether the
    run_script tool may execute agent-written code here), image_results: {mode},
    journal: {mode, dir, error?}, solvers: {available, unwired, prepared_case_only, solvers:
    {name: {..., install_hint | wire_hint}}, families: {family: {solvers, available,
    unwired, prepared_case_only, any_available}}, extras}}. Every unavailable item
    carries its own fix; `families[*].any_available` gates each *_submit family, and
    a `prepared_case_only` solver does not count (as in solve_capabilities)."""
    from ankusdrive import doctor
    return doctor.build_report(probe_version=verify_freecad_boot,
                               verify_image=verify_image)


@mcp.prompt()
def diagnose_setup() -> str:
    """Diagnose this AnkusDrive install and guide the user through finishing it."""
    return (
        "Diagnose my AnkusDrive setup. Call the `setup_status` tool (leave "
        "verify_freecad_boot at False unless I say FreeCAD itself seems broken), "
        "then:\n"
        "1. Summarize what is READY (freecad.available, families with "
        "any_available true) in one short list.\n"
        "2. For each family that is unwired or absent, give me the exact fix for "
        "my platform (the report's `platform.system`), copy-paste ready — use each "
        "item's `fix`/`install_hint`/`wire_hint` string verbatim; don't invent "
        "commands. The report's `install.kind` says how AnkusDrive was installed "
        "(venv, pipx, uv_tool, uvx, or the mcpb Claude Desktop extension) and every "
        "fix string is already written for it — don't translate a fix back into a "
        "plain `pip install`.\n"
        "3. Point out anything I explicitly do NOT need to install for my platform "
        "(e.g. Linux-only source builds on Windows/macOS) so I don't chase it.\n"
        "4. End with the single highest-value next step.\n"
        "Do not run installers yourself; give me the commands and stop."
    )


@mcp.resource("ankusdrive://setup")
def setup_resource() -> str:
    """The current setup/health report (the human-readable `ankusdrive doctor`
    checklist): FreeCAD + every solver family with per-item fixes. Regenerated on
    every read; side-effect-free (no FreeCAD boot)."""
    from ankusdrive import doctor
    return doctor.render(doctor.build_report(probe_version=False))


@mcp.tool()
def fem_solve(
    bodies: str | list,
    materials: str | dict | list,
    conditions: list,
    study: str = "static",
    char_length: float | list | None = None,
    n_modes: int = 3,
    probes: list | None = None,
    large_deflection: bool = False,
    contacts: list | None = None,
) -> dict:
    """Stress and deflection, natural frequencies or buckling load of a part in ONE call: it
    builds the analysis, solves on two meshes and says whether the answer has converged. Use the
    other fem_* tools for plasticity or a long solve: friction contact takes minutes.

    bodies: a handle, or several touching ones, joined unless there are contacts. contacts
    (static): [{"a": {handle, face}, "b": {handle, face}, "friction": 0.15}], faces that only
    press on each other; other joints then each need a 'tie'. materials: a material_list name or a
    fem_set_material card; one for all or one per body. conditions: supports and loads, dicts
    as fem_add_constraint takes them, with `faces` ([1, "Face3", a tag] or {handle, face}) or
    `refs`: [{"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": 100,
    "direction": [0, 0, -1]}]. study: 'static', 'modal' (loads prestress it) or 'buckling'.
    n_modes: not counting rigid ones. char_length: mm, a list coarse to fine.
    probes: list of [x, y, z] or {handle, face}, each with an optional field.

    Returns {analysis, meshes, result (as fem_results, fem_modal_results or
    fem_buckling_results), trust, valid_range_ok? (as in fem_run), probes?, change_pct between the
    last two meshes, converged (true only if every value is; warnings name those that are not), warnings?}."""
    params = {"bodies": bodies, "materials": materials, "conditions": conditions, "study": study,
              "n_modes": n_modes, "large_deflection": large_deflection}
    for key, v in (("char_length", char_length), ("probes", probes), ("contacts", contacts)):
        if v is not None:
            params[key] = v
    return _call("fem_solve", _timeout=1200.0, **params)


@mcp.tool()
def fem_new_analysis(name: str = "Analysis") -> dict:
    """Create a Fem::FemAnalysis container. Returns {handle, name}."""
    return _call("fem_new_analysis", name=name)


@mcp.tool()
def fem_set_solver(
    analysis: str,
    kind: str = "ccx",
    name: str = "Solver",
    tunables: dict | None = None,
) -> dict:
    """Give an analysis its CalculiX solver ('ccx'), set for a linear static run. Call again to
    reset it, for example from modal to static.

    tunables: solver properties, e.g. {"GeometricalNonlinearity": "nonlinear"} for large
    deflection, or for a heat transient with stress {"AnalysisType": "thermomech",
    "ThermoMechSteadyState": False, "TimePeriod", "TimeInitialIncrement",
    "TimeMaximumIncrement" (s)}. For temperatures alone use `body_conduction_submit`."""
    params = {"analysis": analysis, "kind": kind, "name": name}
    if tunables is not None:
        params["tunables"] = tunables
    return _call("fem_set_solver", **params)


@mcp.tool()
def fem_set_material(
    analysis: str,
    body: str,
    material: dict,
    name: str = "Material",
    solids: list[int] | None = None,
) -> dict:
    """Bind a material to a body in an analysis. `solids` (1-based) picks some solids of a
    multi-solid body, one call per material; default all.

    material: at least {"Name": "Steel-Generic", "YoungsModulus": "210000 MPa",
    "PoissonRatio": "0.30", "Density": "7900 kg/m^3"}, or a whole material_get card. Values
    carry their unit. Calling again for the same solids replaces it. A thermal run also needs
    "ThermalConductivity" ('167 W/m/K'), "SpecificHeat" ('896 J/kg/K') and "ThermalExpansionCoefficient" ('23.6e-6 1/K').
    "yield_strength" ('250 MPa') is what results are checked against; brittle: ultimate_strength,
    compressive_strength. A value that looks like a unit slip: valid_range_ok false and warnings."""
    params = {"analysis": analysis, "body": body, "material": material, "name": name}
    if solids is not None:
        params["solids"] = solids
    return _call("fem_set_material", **params)


@mcp.tool()
def fem_add_constraint(
    analysis: str,
    kind: str,
    refs: list,
    name: str | None = None,
    force: float | None = None,
    pressure: float | None = None,
    direction: dict | list | None = None,
    reversed: bool = False,
    x: float | None = None,
    y: float | None = None,
    z: float | None = None,
    x_free: bool | None = None,
    y_free: bool | None = None,
    z_free: bool | None = None,
    temperature: float | str | None = None,
    flux_type: str | None = None,
    flux: float | None = None,
    ambient_temp: float | str | None = None,
    film_coef: float | None = None,
    emissivity: float | None = None,
    point: list | None = None,
    moment: list | None = None,
    rpm: float | None = None,
    stiffness: float | None = None,
) -> dict:
    """Add a support or load. refs: [{handle, tag}], a face (f_...) or edge (e_...) tag;
    after step_open: {"region": name}. Temperatures are °C, or a string such as '298 K'. A
    value that looks like a unit slip comes back with valid_range_ok: false and warnings.

    kind, and what it takes:
      fixed
      displacement: x/y/z (mm) for the held axes; the others stay free
      force: total force (N) over the refs, direction [x, y, z] or {handle, edge|tag}
        (default: the face normal); returns the direction_vector used
      pressure: pressure (MPa), into the face
      remote: force (N) + direction [x, y, z] and/or moment [Mx, My, Mz] (N·mm) at
        point [x, y, z], carried rigidly to the refs (torque, offset load)
      bolt_preload: force (N) in a modelled bolt; refs: its shank face. Put on first, then
        locked, so other loads change the bolt force. Head and nut (or thread) each need
        a contact or tie to what they press; only a joint face in contact can open or slip
      bearing: a pin's push on a hole: force (N), direction across the axis; refs: all the
        hole's faces
      spring: elastic support to ground, stiffness (N/mm) of all refs together, along
        direction (default: the face normal); it pulls as well as pushes
      tie: refs [face, face] of two parts move together, where the mesh does not join them
      gravity: refs=[], direction [x, y, z] in g (default [0, 0, -1])
      centrifugal: refs=[], rpm about the axis through point along direction
      temperature; initial_temperature (stress-free, required in a thermal run)
      heatflux: flux_type 'DFlux' + flux (W/m²) | 'Convection' + ambient_temp +
        film_coef (W/m²K) | 'Radiation' + ambient_temp + emissivity (lowered, with a
        warning, on faces that see each other, such as fins)"""
    params = {"analysis": analysis, "kind": kind, "refs": refs}
    if name is not None:
        params["name"] = name
    if force is not None:
        params["force"] = force
    if pressure is not None:
        params["pressure"] = pressure
    if direction is not None:
        params["direction"] = direction
    if reversed:
        params["reversed"] = reversed
    for axis, val, free in (
        ("x", x, x_free), ("y", y, y_free), ("z", z, z_free),
    ):
        if val is not None:
            params[axis] = val
        if free is not None:
            params[f"{axis}_free"] = free
    if temperature is not None:
        params["temperature"] = temperature
    if flux_type is not None:
        params["flux_type"] = flux_type
    if flux is not None:
        params["flux"] = flux
    if ambient_temp is not None:
        params["ambient_temp"] = ambient_temp
    if film_coef is not None:
        params["film_coef"] = film_coef
    if emissivity is not None:
        params["emissivity"] = emissivity
    for k, v in (("point", point), ("moment", moment), ("rpm", rpm), ("stiffness", stiffness)):
        if v is not None:
            params[k] = v
    return _call("fem_add_constraint", **params)


@mcp.tool()
def fem_modal(
    analysis: str,
    n_modes: int = 5,
    f_low: float | None = None,
    f_high: float | None = None,
    prestress: bool = True,
) -> dict:
    """Configure analysis for modal (frequency) extraction; then fem_run and
    fem_modal_results. f_low / f_high (Hz) optionally bound the range. Loads on the
    analysis stiffen or soften the part (listed in prestressed_by) unless
    prestress=false. No supports needed: a free part's first six modes are rigid.
    """
    params = {"analysis": analysis, "n_modes": n_modes, "prestress": prestress}
    if f_low is not None:
        params["f_low"] = f_low
    if f_high is not None:
        params["f_high"] = f_high
    return _call("fem_modal", **params)


@mcp.tool()
def fem_modal_results(analysis: str | None = None, job_id: str | None = None) -> dict:
    """Natural frequencies of a completed modal run.
    Pass `analysis`, or the `job_id` of a finished fem_run_submit.
    Returns {frequencies_hz, modes: [{mode, frequency_hz, max_displacement_mm}, ...],
    prestressed, rigid_body_modes?, trust, valid_range_ok? as in fem_run};
    max_displacement_mm is the mode shape's arbitrary scale."""
    return _call("fem_modal_results", **_fem_source(analysis, job_id))


@mcp.tool()
def contact_setup(
    analysis: str,
    face_pairs: list,
    friction: float = 0.0,
    slope: str | float | None = None,
    nonlinear: bool = True,
    name: str = "Contact",
) -> dict:
    """Set up surface-to-surface contact between parts for a CalculiX solve and make the
    solver nonlinear. Call it after fem_set_solver and before fem_mesh, and mesh the parts
    together: fem_mesh(body=[handle_a, handle_b]). `face_pairs`: (slave, master) pairs
    {a:{handle, tag|face}, b:{handle, tag|face}, friction?}; `friction`: the Coulomb coefficient
    of the pairs without their own (0 = frictionless: only other supports stop the parts from
    sliding); `slope`: the penalty contact stiffness in MPa/mm (default: CalculiX's own, stiff;
    try 1e5 if the solve does not converge).

    Static runs only: then fem_run + fem_results.
    Returns {contacts:[handles], n_pairs, friction, nonlinear}."""
    params = {"analysis": analysis, "face_pairs": face_pairs, "friction": friction,
              "nonlinear": nonlinear, "name": name}
    if slope is not None:
        params["slope"] = slope
    return _call("contact_setup", **params)


@mcp.tool()
def fem_set_nonlinear_material(
    analysis: str,
    base_material: str,
    yield_mpa: float | None = None,
    yield_points: list | None = None,
    tangent_modulus_mpa: float | None = None,
    max_plastic_strain: float = 0.2,
    hardening: str = "isotropic",
    geometric_nonlinearity: bool = False,
    ramp_increments: int = 10,
    name: str = "NonlinearMaterial",
) -> dict:
    """Give a FEM material a yield curve (elastoplastic, CalculiX `*PLASTIC`).
    `base_material` is the handle from `fem_set_material`, whose modulus stays the elastic
    branch; call fem_set_solver first.

    The curve is `yield_points` ([[stress_MPa, plastic_strain], ...], the first at strain 0)
    or `yield_mpa`, capped there unless `tangent_modulus_mpa` gives a slope. `hardening`:
    'isotropic' or 'kinematic' (cyclic load). `geometric_nonlinearity` adds large deflection;
    more `ramp_increments` help convergence. Compare `plastic_collapse`.

    Returns {handle, name, hardening, yield_points, n_points,
    solver_material_nonlinear, solver_geometric_nonlinear, ramp_increments}, and
    valid_range_ok: false with warnings when the curve looks like a unit slip."""
    params = {"analysis": analysis, "base_material": base_material,
              "max_plastic_strain": max_plastic_strain, "hardening": hardening,
              "geometric_nonlinearity": geometric_nonlinearity,
              "ramp_increments": ramp_increments, "name": name}
    for k, v in (("yield_mpa", yield_mpa), ("yield_points", yield_points),
                 ("tangent_modulus_mpa", tangent_modulus_mpa)):
        if v is not None:
            params[k] = v
    return _call("fem_set_nonlinear_material", **params)


@mcp.tool()
def fem_buckling(analysis: str, n_factors: int = 1) -> dict:
    """Configure analysis for linear buckling; then fem_run and fem_buckling_results.
    The result factors multiply the loads as applied: below 1 the part has buckled.
    """
    return _call("fem_buckling", analysis=analysis, n_factors=n_factors)


@mcp.tool()
def fem_buckling_results(analysis: str | None = None, job_id: str | None = None) -> dict:
    """Buckling load multipliers of a completed buckling run.
    Pass `analysis`, or the `job_id` of a finished fem_run_submit.
    Returns {buckling_factors: lowest first, modes: [{mode, factor}, ...],
    applied_force_n, note?, trust (false: it yields first), valid_range_ok? as in fem_run};
    negative: buckles only if the load is reversed."""
    return _call("fem_buckling_results", **_fem_source(analysis, job_id))


@mcp.tool()
def fem_thermal_results(
    analysis: str | None = None, top_n: int = 5, job_id: str | None = None,
) -> dict:
    """Temperatures at the end of a completed thermal run.
    Pass `analysis`, or the `job_id` of a finished fem_run_submit.
    Returns {temperatures_c: {min, max, mean}, top_n_hot_nodes: [...], trust, valid_range_ok? as in fem_run}, plus {time_s,
    history: [{t_s, min, max, mean}]} for a transient."""
    return _call("fem_thermal_results", top_n=top_n, **_fem_source(analysis, job_id))


@mcp.tool()
def fem_mesh_refinement(
    mesh: str,
    refs: list,
    char_length: float,
    name: str = "MeshRegion",
) -> dict:
    """Refine an existing FEM mesh on some faces or edges, and mesh it again.

    refs: list of {handle, face|edge|tag} dicts to refine on.
    char_length: element length (mm) there, smaller than the mesh's own. Below the mesh's
    min_length it lowers that floor for the whole part.
    Solve again afterwards. An error leaves the mesh as it was. Returns {handle, name, nodes, tets, char_length}.
    """
    return _call(
        "fem_mesh_refinement", _timeout=900.0,
        mesh=mesh, refs=refs, char_length=char_length, name=name,
    )


@mcp.tool()
def fem_mesh(
    analysis: str,
    body: str | list,
    char_length: float = 0.0,
    name: str = "Mesh",
    element_order: str | None = None,
    min_length: float | None = None,
    bonded: bool | None = None,
) -> dict:
    """Mesh `body` with Gmsh for `analysis`. Call again to replace the mesh, with half the
    char_length to check that a result has converged.

    body: a handle, or a list of handles to solve several parts together, each with its
    own fem_set_material. bonded: parts that touch are joined (default), or with false
    kept apart (the default once there is a contact or tie), where an overlap in contact
    is a press fit.
    char_length: max element size in mm; 0 = let Gmsh pick. min_length: default
    char_length/10, so that sliver edges do not explode the mesh; 0 removes the floor.
    element_order: '1st' or '2nd' (quadratic, the default). Linear tets shear-lock:
    a slender part bends 2 to 3 times too stiff.
    Returns {handle, name, nodes, tets, min_length}.
    """
    params = {"analysis": analysis, "body": body, "char_length": char_length,
              "name": name}
    if element_order is not None:
        params["element_order"] = element_order
    if min_length is not None:
        params["min_length"] = min_length
    if bonded is not None:
        params["bonded"] = bonded
    return _call("fem_mesh", _timeout=900.0, **params)


def _fem_source(analysis: str | None, job_id: str | None) -> dict:
    """The `analysis` / `job_id` pair a FEM result reader forwards. The worker insists
    on exactly one, so both-or-neither reaches it and fails there with the reason."""
    out: dict = {}
    if analysis is not None:
        out["analysis"] = analysis
    if job_id is not None:
        out["job_id"] = job_id
    return out


@mcp.tool()
def fem_run(analysis: str, workdir: str | None = None) -> dict:
    """Run CalculiX on an analysis, BLOCKING the MCP channel until it finishes (up to
    600 s). For solves of seconds; use fem_run_submit for any that may take a minute (over
    30,000 nodes, many modes, nonlinear).

    Name a `workdir` to keep the .inp/.frd/.dat. Raises if ccx fails (with its *ERROR
    lines), if forces do not balance, or if fem_run_submit is still running on this analysis.
    Returns {workdir, status: 'ok', returncode, analysis_type, applied_force_n,
    reaction_force_n, reactions_n, result_objects, analysis, trust: {trusted, reasons,
    not_checked?}, valid_range_ok?}. trusted false: past yield, large deflection or locked
    linear tets, and what to do. valid_range_ok null: a strength nobody gave decides."""
    params = {"analysis": analysis}
    if workdir is not None:
        params["workdir"] = workdir
    return _call("fem_run", _timeout=600.0, **params)


@mcp.tool()
def fem_run_submit(analysis: str, workdir: str | None = None) -> dict:
    """fem_run OFF the MCP channel, for solves long enough to stall it.

    A missing solver, material or mesh fails here, as in fem_run. Poll job_status until
    'done': the results are imported on a poll once ccx exits, so a job nobody polls never
    finishes. A ccx error fails the job with its *ERROR lines.

    Then read fem_results, fem_result_probe or fem_*_results by `analysis` or this `job_id`. Returns {job_id, status, cache_hit}; job_result's
    `result` is fem_run's return dict."""
    params = {"analysis": analysis}
    if workdir is not None:
        params["workdir"] = workdir
    return _call("fem_run_submit", _timeout=900.0, **params)


@mcp.tool()
def fem_results(analysis: str | None = None, top_n: int = 5, job_id: str | None = None) -> dict:
    """Extract summary results from an analysis: pass `analysis`, or the `job_id` of a
    finished fem_run_submit.

    Returns {max_vonmises_mpa, max_principal_mpa, min_principal_mpa, max_plastic_strain?,
    max_displacement_mm, max_displacement_vector, top_stress_nodes: [{node, vonmises_mpa,
    displacement_mm}, ...], applied_force_n, reaction_force_n, reactions_n: {support:
    [x, y, z]}, bolts?: [{name, preload_n, force_n (with the loads), shear_n}], contacts_n?:
    {contact: pressing force}}, and `warnings` when the mesh is too coarse at the peak to
    trust the stress; trust, valid_range_ok? as in fem_run. Refused after a modal or buckling run (a mode
    shape's stress).
    """
    return _call("fem_results", top_n=top_n, **_fem_source(analysis, job_id))


@mcp.tool()
def fem_result_probe(
    analysis: str | None = None,
    point: list | None = None,
    handle: str | None = None,
    face: str | None = None,
    field: str = "auto",
    job_id: str | None = None,
) -> dict:
    """Stress, displacement or temperature at a point or on a face.

    Pick exactly one mode:
      * POINT: point=[x, y, z] (mm), interpolated in the mesh; outside it, the nearest node
        (method='nearest_node', distance_mm).
      * FACE: handle=<body handle> + face=<'f_*' tag or 'FaceN'>, over its mesh nodes.

    field: 'auto' (default: all but the components) | 'vonmises' | 'principal' (signed:
    tension positive) | 'stress' (components sxx..syz) | 'displacement' |
    'plastic_strain' | 'temperature'.
    Pass `analysis`, or the `job_id` of a finished fem_run_submit.

    Returns {mode:'point', method, distance_mm, vonmises_mpa?, principal_max_mpa?,
    displacement_mm?, displacement_vector?, temperature_c?, ...} or {mode:'face', node_count,
    vonmises_mpa?: {min, max, mean}, ...}, with trust, valid_range_ok? as in fem_run, and
    warnings? when not to trust it."""
    params: dict = {"field": field, **_fem_source(analysis, job_id)}
    if point is not None:
        params["point"] = point
    if handle is not None:
        params["handle"] = handle
    if face is not None:
        params["face"] = face
    return _call("fem_result_probe", **params)


@mcp.tool()
def fem_cantilever_demo(
    length: float = 8000.0,
    width: float = 1000.0,
    height: float = 1000.0,
    force: float = 9_000_000.0,
    mesh_size: float = 500.0,
    workdir: str | None = None,
) -> dict:
    """Run a built-in cantilever FEM demo in a new document that becomes active. mm, N. Returns {nodes, tets, max_displacement_mm,
    max_vonmises_mpa, workdir, trust, valid_range_ok? as in fem_run}.
    """
    return _call(
        "fem_cantilever_demo",
        _timeout=300.0,
        length=length,
        width=width,
        height=height,
        force=force,
        mesh_size=mesh_size,
        **({"workdir": workdir} if workdir is not None else {}),
    )


@mcp.tool()
def material_get(name: str) -> dict:
    """Look up a material by name (e.g. 'AL6061-T6'). Returns the full property
    card as SI quantity strings (YoungsModulus, PoissonRatio, Density,
    yield_strength, fracture_toughness, thermal_conductivity, cte, rough_cost,
    refractive_index where applicable, source, basis). The structural keys are
    FEM-card-compatible, so the result feeds fem_set_material directly. On a miss
    returns {ok:false, reason} with a did_you_mean suggestion."""
    return _call("material_get", name=name)


@mcp.tool()
def material_select(
    criteria: dict | None = None,
    rank_by: str = "specific_strength",
) -> dict:
    """Ashby-style selection: filter the corpus, then rank survivors.

    criteria keys are min_<accessor>/max_<accessor> (e.g. min_yield_mpa,
    max_density_g_cc, min_service_temp_c). rank_by: specific_strength |
    specific_stiffness | strength | stiffness | cost | density. Returns
    {rank_by, count, criteria, candidates:[{name, score, yield_mpa, density_g_cc,
    youngs_gpa, cost_usd_kg}, ...], warnings} best-first; an empty filter returns no
    candidates rather than the closest miss. A card value in an unreadable unit counts
    as missing, with a warning."""
    return _call("material_select", criteria=criteria or {}, rank_by=rank_by)


@mcp.tool()
def material_list(category: str | None = None) -> dict:
    """List available materials, optionally filtered to one category
    ('aluminum' | 'steel' | 'titanium' | 'magnesium' | 'polymer' | 'glass').
    Returns {count, category, materials:[{name, category}, ...], warnings} sorted by name."""
    return _call("material_list", category=category)


@mcp.tool()
def fluid_props(name: str, T_K: float, P_Pa: float = 101325.0) -> dict:
    """Thermophysical properties of a fluid at (T, P) from CoolProp's equation of
    state (issue #100). ``name`` is a fluid (e.g. 'water', 'air', 'R134a', 'CO2',
    'nitrogen'), ``T_K`` absolute temperature [K], ``P_Pa`` pressure [Pa, default
    1 atm). Returns {ok, density [kg/m³], viscosity [Pa·s], cp [J/kg·K],
    conductivity [W/m·K], prandtl, kinematic_viscosity [m²/s], expansion_per_k, phase,
    fidelity, valid_range_ok, source, warnings, coolprop_available}. This is the DEFAULT
    fluid-property source behind the convection/CFD screens; explicit caller props
    still override. Degrades cleanly when the (opt-in) CoolProp extra is absent:
    air/water return ≈20 °C constants (fidelity='constant_fallback', valid_range_ok false
    more than 10 K away); other fluids
    return {ok:false, reason, install}. CoolProp (MIT) is cited as the source."""
    return _call("fluid_props", name=name, T_K=T_K, P_Pa=P_Pa)


# The hand calculations and pure manufacturing checks are written once, in the analysis
# package (ankusdrive_analysis/mcp_tools.py), and served by both ankusdrive mcp and
# ankusdrive-analysis mcp (#573). Here each one sends its arguments to the FreeCAD
# worker, whose handler of the same name calls the same analysis function, so the
# journal, call guard and timeouts apply as for every other tool. Late-bound, so a
# test that replaces _call reaches these tools too. Each is also a name in this module,
# as a tool written here is, so replay's Session (s.bolted_joint_check(...)) finds it.
def _call_by_name(_method: str, **params: Any) -> Any:
    return _call(_method, **params)


for _name, (_fn, _title) in _analysis_tools.bound(_call_by_name).items():
    globals()[_name] = mcp.tool()(_fn)
del _name, _fn, _title


@mcp.tool()
def tolerance_stackup(
    chain: list | None = None,
    method: str = "worstcase",
    samples: int = 10000,
    spec_min: float | None = None,
    spec_max: float | None = None,
    handle: str | None = None,
    axis: str = "+z",
    default_tol: float | None = None,
    general: str = "m",
    seed: int | None = 12345,
) -> dict:
    """Stack a dimension chain. Each chain entry is {name, nominal, plus, minus}
    with plus/minus the signed upper/lower deviations (plus>=minus; symmetric
    shorthand {nominal, tol}); add direction:-1 for a subtractive/gap link.
    method: worstcase | rss | montecarlo (each adds a deeper block). Half-bands
    are read as 3-sigma; cpk/pct_in_spec use spec_min/spec_max if given, else the
    worst-case bounds. Returns {nominal, worstcase:{min,max,spread},
    rss:{sigma,min_3s,max_3s}, montecarlo:{mean,std,cpk,pct_in_spec,spec}, warnings,
    valid_range_ok (false: a tolerance as large as its dimension, limits of size
    given as deviations, or under 1000 samples)}.

    Instead of a hand-built chain, pass a live `handle` (+ `axis`, '+z'/'-x'/… or
    [x,y,z]) and the chain is derived off the solid: planar step faces
    perpendicular to the axis become consecutive station-to-station links (the
    stack a height gauge reads off a stepped part). Per-link tolerance:
    `default_tol` (± mm), else the ISO 2768-1 `general` class ('f'|'m'|'c'|'v',
    default 'm' — the drawing-note default for untoleranced dimensions). The
    result then echoes the derived chain (+ axis, n_step_faces).

    `seed` fixes the montecarlo draw (12345 default) so the same chain returns the
    same cpk/pct_in_spec run to run — that determinism is a contract, so change it
    only to check a result is not an artefact of one draw."""
    params = {"method": method, "samples": samples, "seed": seed}
    if chain is not None:
        params["chain"] = chain
    if handle is not None:
        params.update({"handle": handle, "axis": axis, "general": general})
        if default_tol is not None:
            params["default_tol"] = default_tol
    if spec_min is not None:
        params["spec_min"] = spec_min
    if spec_max is not None:
        params["spec_max"] = spec_max
    return _call("tolerance_stackup", **params)


@mcp.tool()
def fit_check(hole: dict, shaft: dict) -> dict:
    """Classify a hole/shaft pair. hole and shaft are {nominal, plus, minus}
    (signed deviations) or {nominal, tol}. Returns {fit_class:'clearance'|
    'transition'|'interference', min_clearance, max_clearance, nominal_clearance,
    prob_interference (normal model, half-band = 3-sigma), warnings, valid_range_ok
    (false: not all in mm)}."""
    return _call("fit_check", hole=hole, shaft=shaft)


@mcp.tool()
def fit_class(basic_size: float, fit: str = "H7/g6") -> dict:
    """ISO 286 limits for a fit code (e.g. 'H7/g6'), in mm. v1 covers a hole-basis
    H with shaft letters e to h (clearance), js, k, m, n (transition) and p, r, s
    (interference). Returns {basic_size, fit,
    hole:{upper_dev,lower_dev,min,max}, shaft:{...}, fit_class, min_clearance,
    max_clearance, prob_interference, warnings, valid_range_ok}. Errors on an out-of-table size (>500 mm) or
    an unsupported code (a non-H hole, or another shaft letter)."""
    return _call("fit_class", basic_size=basic_size, fit=fit)


@mcp.tool()
def acoustic_radiation_submit(
    problem: str = "radiation",
    a_m: float | None = None,
    freq_hz: float = 2000.0,
    u_amp: float = 1.0,
    r_m: float | None = None,
    rho: float = 1.204,
    c: float = 343.0,
    h: float | None = None,
    ka_list: list[float] | None = None,
    theta_deg: list[float] | None = None,
    h_per_wl: float = 10.0,
    model: str | None = None,
    scale_to_m: float = 1e-3,
) -> dict:
    """Exterior acoustics by boundary elements, asynchronous (seconds; no solver to
    install). The mesh follows the wavelength, at least 6 elements each; past 4000
    elements it is refused with the highest frequency that fits.

    `problem`='mesh_solve': sound radiated by a CAD `model` (handle) whose whole outer
    skin moves with normal velocity amplitude `u_amp` at `freq_hz`, in a fluid of `rho`,
    `c`. 'radiation' (default): the same for a sphere of radius `a_m` (0.1), the check
    against monopole_sphere. 'scattering': a rigid sphere in a unit plane wave over
    `ka_list` (to about 16), far-field form function at `theta_deg`, the check against
    rigid_sphere_scattering. `h`: element edge as a fraction of the (half) size;
    `r_m`: field point distance from the centre along +z (default 10 half sizes).

    Returns a job_id; job_result has {ok, ka, radiated_power_w, farfield_pressure_abs (at r_m),
    farfield_pressure_x_r, surface_pressure_abs_mean, n_elements,
    elements_per_wavelength, valid_range_ok, warnings, wall_s} or, for scattering, {results:[{ka,
    form_function_abs:{angle: value}, backscatter_abs, n_elements}]}."""
    params = {"problem": problem, "freq_hz": freq_hz, "u_amp": u_amp, "rho": rho, "c": c,
              "h_per_wl": h_per_wl, "scale_to_m": scale_to_m}
    for k, v in (("a_m", a_m), ("h", h), ("r_m", r_m), ("ka_list", ka_list),
                 ("theta_deg", theta_deg), ("model", model)):
        if v is not None:
            params[k] = v
    return _call("acoustic_radiation_submit", **params)


@mcp.tool()
def em_fullwave_submit(
    problem: str = "waveguide_sweep",
    a_mm: float = 22.86,
    b_mm: float | None = None,
    length_mm: float | None = None,
    f_start_ghz: float | None = None,
    f_stop_ghz: float | None = None,
    n_freq: int | None = None,
    nrts: int | None = None,
    cells_per_wl: float | None = None,
    eps_r: float = 1.0,
    gap_mm: float | None = None,
    radius_mm: float | None = None,
    mesh_res_mm: float | None = None,
    mesh_f_ghz: float | None = None,
    decay_f_ratio: float | None = None,
    end_criteria: float | None = None,
    timeout: int = 600,
) -> dict:
    """Full-wave FDTD solve (openEMS), asynchronous: the field behind `waveguide_cutoff` and
    `dipole_resonance`. openEMS is GPL and runs in its own process.

    `problem`='waveguide_sweep' (default): a rectangular guide `a_mm` x `b_mm` (default a/2),
    `length_mm` long (default 120) and filled with `eps_r`, TE10 ports at the ends, swept
    `f_start_ghz`..`f_stop_ghz` (default 0.61..1.53 of the cutoff; must straddle it) in `n_freq` points.
    `alpha_ratio` compares the solved field's decay below cutoff (at `decay_f_ratio`·f_c,
    default 0.7) with the exact value; `fc_ratio` only checks the ports. ok:false when either
    is off by more than 5%; alpha_ratio is null with a `decay_note` when the guide is too
    short. `cells_per_wl`, `nrts` and `end_criteria` set mesh, time steps and energy stop.
    `problem`='dipole_s11': a centre-fed dipole (`length_mm`, `gap_mm`, `radius_mm`), S11 in
    50 ohm. Mesh is `mesh_res_mm`, else λ(`mesh_f_ghz`, default f_stop) / `cells_per_wl`.

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without openEMS; poll
    job_result for {fc_analytic_ghz, freq_ghz[], s21_db[], alpha_fdtd, alpha_exact, alpha_ratio,
    fc_ratio, mesh_res_mm, n_cells, ...} (waveguide) or {freq_ghz[], s11_db[], resonance_ghz
    (deepest S11; null with a warning when the window holds no dip), resonance_s11_db,
    reactance_zero_ghz, zin_at_resonance_ohm} (dipole), and valid_range_ok and warnings."""
    params = {"problem": problem, "a_mm": a_mm, "eps_r": eps_r, "timeout": timeout}
    for k, v in (("b_mm", b_mm), ("length_mm", length_mm),
                 ("f_start_ghz", f_start_ghz), ("f_stop_ghz", f_stop_ghz),
                 ("n_freq", n_freq), ("nrts", nrts),
                 ("cells_per_wl", cells_per_wl), ("gap_mm", gap_mm),
                 ("radius_mm", radius_mm), ("mesh_res_mm", mesh_res_mm),
                 ("mesh_f_ghz", mesh_f_ghz), ("decay_f_ratio", decay_f_ratio),
                 ("end_criteria", end_criteria)):
        if v is not None:
            params[k] = v
    return _call("em_fullwave_submit", **params)


@mcp.tool()
def fsi_pressure_plate_submit(
    inlet_velocity_m_s: float = 10.0,
    nu_m2_s: float = 1.0,
    rho_kg_m3: float = 1.0,
    youngs_pa: float = 4.0e6,
    poisson: float = 0.3,
    density_kg_m3: float = 3000.0,
    end_time_s: float = 5.0,
    time_window_s: float = 0.01,
    max_iterations: int = 50,
    timeout: int = 900,
) -> dict:
    """A flexible flap in a channel flow, coupled both ways: OpenFOAM (pimpleFoam) and
    CalculiX through preCICE, transient. Asynchronous. For a plate under a known pressure
    use fsi_plate_deflection.

    The geometry is fixed: a flap 1 m high, 0.1 m thick and 1 m deep, clamped to the floor
    of a channel 6 m long and 4 m high (preCICE's perpendicular flap); no `model` is read.
    `inlet_velocity_m_s`, `nu_m2_s`, `rho_kg_m3`: fluid, laminar. `youngs_pa`, `poisson`,
    `density_kg_m3`: solid. Refused past Re 3000 (velocity x 4 m / nu): turbulent.
    `end_time_s`, `time_window_s`, `max_iterations`: coupling. The
    flow starts at once, so the flap swings about its steady position.

    Returns a job_id; job_result has {ok, time_windows, tip_disp_m (at the end), tip_peak_m,
    tip_history: [[t, dx, dy]], coupling_converged, unconverged_windows, force_balance:
    {fluid_force_n, solid_load_n, interface_error_pct, load_impulse_ns, clamp_impulse_ns,
    flap_moved_mm, flap_expected_mm, momentum_error_pct, momentum_settled (false: the run is too
    short to judge it), balanced}, reynolds, valid_range_ok, warnings, case_dir}."""
    return _call("fsi_pressure_plate_submit",
                 inlet_velocity_m_s=inlet_velocity_m_s, nu_m2_s=nu_m2_s,
                 rho_kg_m3=rho_kg_m3, youngs_pa=youngs_pa, poisson=poisson,
                 density_kg_m3=density_kg_m3, end_time_s=end_time_s,
                 time_window_s=time_window_s, max_iterations=max_iterations,
                 timeout=timeout)


@mcp.tool()
def impact_dynamics_submit(
    body: str,
    drop_height_mm: float | None = None,
    velocity_m_s: float | None = None,
    direction: str | list[float] = "-z",
    material: str | None = None,
    youngs_mpa: float | None = None,
    poisson: float | None = None,
    density_kg_m3: float | None = None,
    yield_mpa: float | None = None,
    plastic: bool = False,
    tangent_mpa: float | None = None,
    method: str = "auto",
    duration_s: float | None = None,
    gap_mm: float | None = None,
    char_length_mm: float | None = None,
    contact_stiffness_mpa_mm: float | None = None,
    time_step_s: float | None = None,
    max_time_step_s: float | None = None,
    samples: int | None = None,
    gravity: bool = True,
    deceleration_limit_g: float | None = None,
    contact: str | None = None,
) -> dict:
    """DROP / IMPACT of a real part on a rigid floor: peak force and g, contact time, rebound,
    and where the stress peaks. Async: poll job_result.

    `body`, one piece, is flown at `velocity_m_s`, or the free-fall speed of `drop_height_mm`
    (exactly one), along `direction`: '-z' (default), '+x', or any 3-vector; [-1,-1,-1] is a
    corner drop. Material from `material` or `youngs_mpa` + `poisson` + `density_kg_m3`.
    `yield_mpa` arms the stress check, `deceleration_limit_g` the fragility check.

    `method`: 'auto' solves an elastic part with the built-in solver, seconds to a minute, until it
    leaves the floor. CalculiX takes many minutes: `plastic=True` (+ `tangent_mpa`) to let it
    yield, 'implicit' for large bending, 'explicit' for stress waves under 100 us. `gap_mm`,
    `contact_stiffness_mpa_mm`, `time_step_s`, `max_time_step_s`, `samples` and `contact`
    ('face' | 'node') tune its deck and select it. `char_length_mm`: mesh.

    Within 10 % of Hertz and the St-Venant bar. Peak force at first touch and stress at the
    strike point depend on the mesh, so `peak_g` is filtered over 5 % of the contact; see also
    `peak_von_mises_off_contact_mpa`. No friction, no breaking.

    Returns {job_id, status}; job_result: {ok, method, nodes, peak_force_n, peak_g, impulse_n_s,
    contact_duration_s (main strike), strikes, separated,
    arrested, restitution, spin_rad_s, second_hit_expected, energy_end_ratio,
    peak_von_mises_mpa, peak_stress_location_mm, bar_stress_mpa, force_history,
    gate: {pass, score, band_pct, checks, utilisation, warnings}, valid_range_ok (false: pass
    is null), warnings}."""
    params: dict = {"body": body, "direction": direction, "method": method,
                    "plastic": plastic, "gravity": gravity}
    for k, v in (("contact", contact),
                 ("drop_height_mm", drop_height_mm), ("velocity_m_s", velocity_m_s),
                 ("material", material), ("youngs_mpa", youngs_mpa),
                 ("poisson", poisson), ("density_kg_m3", density_kg_m3),
                 ("yield_mpa", yield_mpa), ("tangent_mpa", tangent_mpa),
                 ("duration_s", duration_s), ("gap_mm", gap_mm),
                 ("char_length_mm", char_length_mm),
                 ("contact_stiffness_mpa_mm", contact_stiffness_mpa_mm),
                 ("time_step_s", time_step_s), ("max_time_step_s", max_time_step_s),
                 ("samples", samples), ("deceleration_limit_g", deceleration_limit_g)):
        if v is not None:
            params[k] = v
    return _call("impact_dynamics_submit", **params)


@mcp.tool()
def thermal_transient_submit(
    case_dir: str | None = None,
    sif: str = "case.sif",
    half_thickness_mm: float | None = None,
    body: str | None = None,
    convection_faces: list | None = None,
    char_length_mm: float | None = None,
    h_conv: float | None = None,
    duration_s: float | None = None,
    k: float | None = None,
    rho: float | None = None,
    cp: float | None = None,
    material: str | None = None,
    t_initial_c: float = 100.0,
    t_ambient_c: float = 25.0,
    n_elements: int = 40,
    n_steps: int = 120,
    element_order: str | None = None,
) -> dict:
    """Transient cooling or heating by convection (Elmer FEM), asynchronous. For power, flux,
    radiation, several materials or a steady answer use `body_conduction_submit`. Give one of:

    - `half_thickness_mm`: a plane wall, the case `thermal_transient_1d` solves exactly.
      Returns {t_center_c, t_surface_c}. `n_elements` / `n_steps` set the grid.
    - `body` + `convection_faces` (1-based face indices; other faces are insulated), with
      `char_length_mm` and `element_order` ('1st'|'2nd', the default). Returns {t_max_c, t_min_c, history, nodes, tets}; ok:false when the mesh is
      too coarse for the time step.
    - `case_dir` with its own `.sif` + mesh, run as it is. Returns {scalars_final}, valid_range_ok
      null: only a deck this tool built, unedited, is vouched for.

    The first two need `h_conv` (W/m2K), `duration_s`, and `material` or `k`+`rho`+`cp` (SI).
    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without ElmerSolver;
    poll job_result, which has valid_range_ok and warnings too."""
    params = {"sif": sif, "t_initial_c": t_initial_c, "t_ambient_c": t_ambient_c,
              "n_elements": n_elements, "n_steps": n_steps}
    for key, v in (("case_dir", case_dir), ("half_thickness_mm", half_thickness_mm),
                   ("body", body), ("convection_faces", convection_faces),
                   ("char_length_mm", char_length_mm),
                   ("element_order", element_order),
                   ("h_conv", h_conv), ("duration_s", duration_s),
                   ("k", k), ("rho", rho), ("cp", cp), ("material", material)):
        if v is not None:
            params[key] = v
    return _call("thermal_transient_submit", **params)


@mcp.tool()
def solve_deck_submit(
    solver: str,
    case_dir: str,
    input: str | None = None,
    commands: list | None = None,
    mesh: str | None = None,
    read: list | None = None,
    timeout_s: float = 3600.0,
) -> dict:
    """Run a deck YOU wrote, when no other tool covers the problem. The other solver tools each
    build one kind of case; this one runs anything the solver itself can do.

    `solver`: 'calculix' (`input`='x.inp'), 'elmer' ('x.sif'; `mesh`='part.unv' or '.msh' is first
    converted by ElmerGrid into mesh/), 'openfoam' (`commands`=['blockMesh', 'simpleFoam'], default
    blockMesh then controlDict's application) or 'su2' ('x.cfg'). `input` may be left out when
    case_dir holds just one. `read` names text outputs to return, e.g. ['x.dat'], 20 kB each —
only files the run itself wrote, never one that was already in case_dir. For
    a deck with a part's mesh in it, run fem_mesh and fem_run and edit the .inp in their workdir.

    Only the solver's own programs run, and a deck that would run code of its own (Lua, #calc,
    coded, a library it names) or read or write a file outside case_dir is refused — checked as
    the case stands when submitted — unless the install allows run_script. Nothing checks the physics:
    compare with a hand estimate and refine the mesh. Returns {job_id,
    status, cache_hit}; job_result gives {ok, returncode, errors, wall_s, written: {file: bytes},
    text: {file: content}, stdout_tail}."""
    params = {"solver": solver, "case_dir": case_dir, "timeout_s": timeout_s}
    for key, v in (("input", input), ("commands", commands), ("mesh", mesh), ("read", read)):
        if v is not None:
            params[key] = v
    return _call("solve_deck_submit", **params)


@mcp.tool()
def body_conduction_submit(
    bodies: str | list,
    conditions: list,
    materials: str | dict | list,
    physics: str = "thermal",
    duration_s: float | None = None,
    t_initial_c: float = 25.0,
    n_steps: int = 60,
    char_length_mm: float | None = None,
    element_order: str = "2nd",
) -> dict:
    """Heat, DC current or electrostatics in real CAD solids (Elmer FEM), asynchronous: how hot
    a heat sink or chip stack gets, a busbar's resistance, an electrode pair's capacitance.

    bodies: a handle, or several touching ones (a chip on a TIM on a spreader): they are
    joined with shared faces. materials: one for all, or a list, one per body (per solid of a
    multi-solid body); each a material name or {material?, k, rho, cp, sigma (S/m), eps_r} (SI).
    conditions: list of dicts, heat into the part positive; faces in none are insulated. `faces` is a list of 1-based
    indices or face tags ({handle, face} when there are several bodies), or "rest".
    - physics 'thermal': {faces, flux_w | flux_w_m2}, {faces, h (W/m2K) and/or emissivity,
      t_ambient_c}, {faces, temperature_c}, {power_w, solids?} generated inside. Steady, or
      transient from t_initial_c when duration_s is given; then a flux or power may carry
      schedule [[t_s, factor], ...], linear between points.
    - 'current': {faces, voltage_v} twice, or {faces, voltage_v: 0} and {faces, current_a}.
    - 'electrostatic': {faces, voltage_v} twice; model the dielectric or air as the solid.

    Returns {job_id, ...}, or {ok:false, reason, install} without Elmer; poll job_result for
    {t_max_c, t_min_c, t_mean_c, conditions: [{condition (nth), area_mm2, t_mean_c, t_max_c}], history} |
    {resistance_ohm, current_a, joule_w} | {capacitance_f, energy_j}, plus nodes, tets,
    valid_range_ok (false on input or temperatures no solid has, null: could not tell), warnings. Halve
    char_length_mm to check convergence."""
    params = {"bodies": bodies, "conditions": conditions, "materials": materials,
              "physics": physics, "t_initial_c": t_initial_c, "n_steps": n_steps,
              "element_order": element_order}
    for key, v in (("duration_s", duration_s), ("char_length_mm", char_length_mm)):
        if v is not None:
            params[key] = v
    return _call("body_conduction_submit", **params)


@mcp.tool()
def thermal_radiation_submit(
    t1_c: float | None = None,
    t2_c: float | None = None,
    emissivity_1: float = 0.8,
    emissivity_2: float = 0.8,
    case_dir: str | None = None,
    sif: str = "case.sif",
    width_m: float = 1.0,
    gap_m: float = 0.01,
    plate_thickness_m: float = 0.01,
    n_x: int = 80,
    k_plate: float = 400.0,
    t_surround_c: float = 25.0,
) -> dict:
    """Radiation between two parallel plates across a gap (Elmer FEM), asynchronous. For parts
    radiating to a room use `body_conduction_submit` with emissivity.

    Pass `t1_c`, `t2_c`, `emissivity_1`, `emissivity_2`, `width_m` and `gap_m`: two long strips,
    open at the sides to a black room at `t_surround_c`. Or a `case_dir` with its own `.sif` +
    mesh, run as it is (ViewFactors first when no factor file is there).

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without Elmer; poll
    job_result for {flux_w_m2 (net, reaching plate 2), flux_out_1_w_m2 (leaving plate 1),
    q_net_w, view_factor, two_plate_flux_w_m2 (infinite plates), oracle_ratio (against the
    crossed-strings network, near 1), valid_range_ok, warnings}, or {scalars_final,
    valid_range_ok null: not checked} for a case_dir."""
    params = {"emissivity_1": emissivity_1, "emissivity_2": emissivity_2, "sif": sif,
              "width_m": width_m, "gap_m": gap_m,
              "plate_thickness_m": plate_thickness_m, "n_x": n_x, "k_plate": k_plate,
              "t_surround_c": t_surround_c}
    for key, v in (("t1_c", t1_c), ("t2_c", t2_c), ("case_dir", case_dir)):
        if v is not None:
            params[key] = v
    return _call("thermal_radiation_submit", **params)


@mcp.tool()
def thermal_composite_wall(
    layers: list,
    t_in_c: float,
    t_out_c: float,
    h_in: float | None = None,
    h_out: float | None = None,
    area_m2: float = 1.0,
) -> dict:
    """Series thermal resistance of a plane composite wall, exact (NO solver). `layers` runs
    in→out, each {thickness_mm, k | material} (W/m·K, or a Materials-DB name) or a contact or
    TIM known by its resistance, {r_m2k_w}; `h_in`/`h_out` are optional film coefficients
    (W/m²K).

    Returns {u_w_m2k, r_total_m2k_w, q_w_m2, q_w, layer_resistances_m2k_w, interface_temps_c
    (inner surface → outer), t_in_c, t_out_c, area_m2, valid_range_ok, warnings}."""
    params = {"layers": layers, "t_in_c": t_in_c, "t_out_c": t_out_c,
              "area_m2": area_m2}
    for k, v in (("h_in", h_in), ("h_out", h_out)):
        if v is not None:
            params[k] = v
    return _call("thermal_composite_wall", **params)


@mcp.tool()
def cht_channel_submit(
    flux_w_m2: float = 10000.0,
    velocity_m_s: float = 0.001,
    t_in_c: float = 20.0,
    length_m: float = 0.1,
    fluid_height_m: float = 0.005,
    solid_thickness_m: float = 0.002,
    k_fluid: float = 0.6,
    rho_fluid: float = 1000.0,
    cp_fluid: float = 4180.0,
    k_solid: float = 1.0,
    nx: int = 80,
    ny_fluid: int = 20,
    ny_solid: int = 4,
    case_dir: str | None = None,
    sif: str = "case.sif",
    profile: str = "laminar",
    mu_fluid: float | None = None,
) -> dict:
    """Conjugate heat transfer via Elmer, asynchronous: a laminar fluid channel under a
    conducting solid wall in ONE solve (a cold plate or heat-sink passage, per unit width).
    Requires ElmerSolver; when absent returns {ok:false, reason, install}.

    `flux_w_m2` enters the wall's outer face, fluid enters at `t_in_c`, all else is
    adiabatic. `profile` 'laminar' is the developed parabola of mean `velocity_m_s`, 'plug'
    a uniform velocity; a Reynolds number > 2300 by `mu_fluid` is refused. The
    outlet bulk temperature and the wall's drop have exact values, and a result more than
    3 % off either comes back ok:false. Also accepts a prepared `case_dir`.

    Returns the degradation dict or {job_id, status, cache_hit}; poll job_result for {ok,
    t_interface_mean_c, t_outer_mean_c, t_outlet_mean_c (flow-weighted), t_out_exact_c,
    energy_balance_ratio, dt_solid_k, dt_solid_exact_k, solid_drop_ratio, valid_range_ok (null:
    laminar or not depends on the mu_fluid not given, or a prepared case),
    warnings, case_dir}."""
    params = {"flux_w_m2": flux_w_m2, "velocity_m_s": velocity_m_s,
              "t_in_c": t_in_c, "length_m": length_m,
              "fluid_height_m": fluid_height_m,
              "solid_thickness_m": solid_thickness_m, "k_fluid": k_fluid,
              "rho_fluid": rho_fluid, "cp_fluid": cp_fluid, "k_solid": k_solid,
              "nx": nx, "ny_fluid": ny_fluid, "ny_solid": ny_solid, "sif": sif,
              "profile": profile}
    for k, v in (("case_dir", case_dir), ("mu_fluid", mu_fluid)):
        if v is not None:
            params[k] = v
    return _call("cht_channel_submit", **params)


@mcp.tool()
def cht_graetz_submit(
    velocity_m_s: float = 0.025,
    gap_m: float = 0.01,
    length_m: float = 0.12,
    rho_fluid: float = 1000.0,
    mu_fluid: float = 0.02,
    k_fluid: float = 80.0,
    cp_fluid: float = 4000.0,
    t_in_c: float = 20.0,
    t_wall_c: float = 80.0,
    nx: int = 120,
    ny: int = 20,
    case_dir: str | None = None,
    sif: str = "case.sif",
) -> dict:
    """Flow-coupled Graetz channel via Elmer (SIMULATION_NEXT B4), asynchronous —
    the TRUE Nusselt validation that upgrades cht_channel_submit:
    FlowSolve computes the real laminar profile and HeatSolver rides on it
    (Convection = Computed) between two isothermal walls. Requires ElmerSolver;
    when absent this returns {ok:false, reason, install} rather than raising.

    Two gates: the solved parabola's u_max/u_mean ≡ 3/2 exactly, and the developed
    mixing-cup decay d ln(T_wall−T_bulk)/dx fitted over the second half of the
    channel yields Nu, gated against the Graetz eigenvalue Nu_T = 7.5407 (parallel
    plates, constant wall temperature) — a slug profile would give π² = 9.87, so
    the gate also proves the profile coupling is real. This closes the loop with
    the `h_estimate` correlation screen. The writer polices Re < 400, development
    lengths inside the first 45 %, and cell Péclet ≤ 25. Also accepts a prepared
    `case_dir`.

    Returns the degradation dict or {job_id, status, cache_hit}; poll job_result
    for {ok, u_max_over_mean (≈1.5), nu_fit, nu_exact, nu_ratio (≈1, ±10 %),
    nu_slug, reynolds, prandtl, pe_cell, valid_range_ok (null: a prepared case), warnings, case_dir}."""
    params = {}
    if case_dir is not None:
        params.update({"case_dir": case_dir, "sif": sif})
    else:
        params.update({"velocity_m_s": velocity_m_s, "gap_m": gap_m,
                       "length_m": length_m, "rho_fluid": rho_fluid,
                       "mu_fluid": mu_fluid, "k_fluid": k_fluid,
                       "cp_fluid": cp_fluid, "t_in_c": t_in_c,
                       "t_wall_c": t_wall_c, "nx": nx, "ny": ny})
    return _call("cht_graetz_submit", **params)


@mcp.tool()
def acoustic_fem_submit(
    kind: str = "duct",
    length_m: float = 1.0,
    kl: float = 2.0,
    n_elements: int = 200,
    lx_m: float = 0.5,
    ly_m: float = 0.4,
    nx: int = 50,
    ny: int = 40,
    mode_nx: int = 1,
    mode_ny: int = 0,
    span_pct: float = 8.0,
    n_steps: int = 13,
    c_m_s: float = 343.0,
    case_dir: str | None = None,
    sif: str = "case.sif",
    body: str | None = None,
    n_modes: int = 6,
    open_faces: list | None = None,
    char_length_mm: float | None = None,
) -> dict:
    """Acoustic finite elements, asynchronous.

    kind='body': the first `n_modes` eigenfrequencies of a CAD air volume (`body`: a solid
    of the AIR inside the enclosure, duct or room, not its walls). Walls are rigid;
    `open_faces` (1-based) are held at p=0, an opening without end correction. Needs no
    solver install. Returns {f_hz:[...], nodes, tets, element_mm}. Every kind has
    valid_range_ok and warnings: false for a room of kilometres or a sound speed no fluid has.

    The other kinds check Elmer (needs ElmerSolver) against closed forms. 'duct': a
    closed duct driven p=1 at x=0 at f = kl·c/(2π·length_m): {p_end_re, p_end_exact
    (1/cos kl), p_end_ratio, p_mean_ratio, frequency_hz, n_elements}. 'cavity': rigid
    lx_m x ly_m rectangle swept up to ±span_pct% about mode (mode_nx, mode_ny), narrower
    when another mode is near: {f_solved_hz, f_exact_hz, mode_ratio}. `n_elements`, `nx`,
    `ny` are minimums, raised to resolve the wave. ok is false when a ratio is off by
    over 2 % (duct) or 0.5 % (cavity). `case_dir`+`sif` runs a prepared Elmer case
    (valid_range_ok null, unless built here and unedited)."""
    params = {"kind": kind, "c_m_s": c_m_s}
    if case_dir is not None:
        params.update({"case_dir": case_dir, "sif": sif})
    elif kind == "duct":
        params.update({"length_m": length_m, "kl": kl, "n_elements": n_elements})
    elif kind == "body":
        params["n_modes"] = n_modes
    else:
        params.update({"lx_m": lx_m, "ly_m": ly_m, "nx": nx, "ny": ny,
                       "mode_nx": mode_nx, "mode_ny": mode_ny,
                       "span_pct": span_pct, "n_steps": n_steps})
    for k, v in (("body", body), ("open_faces", open_faces), ("char_length_mm", char_length_mm)):
        if v is not None:
            params[k] = v
    return _call("acoustic_fem_submit", **params)


@mcp.tool()
def harmonic_response_submit(
    length_m: float = 0.2,
    height_m: float = 0.01,
    nx: int = 80,
    ny: int = 4,
    youngs_pa: float = 200e9,
    density_kg_m3: float = 7850.0,
    poisson: float = 0.3,
    damping_ratio: float = 0.02,
    traction_pa: float = 1000.0,
    span_pct: float = 10.0,
    n_sweep: int = 21,
    case_dir: str | None = None,
    sif: str = "case.sif",
) -> dict:
    """Harmonic forced response (FRF) of a rectangular cantilever (plane stress, no CAD
    body) driven by a harmonic tip traction, via Elmer, asynchronous: one quasi-static
    point + n_sweep points across ±span_pct% (under 100) of its first resonance, with
    Rayleigh β tuned to `damping_ratio` at f₁. Without ElmerSolver returns {ok:false,
    reason, install}. Also accepts a prepared `case_dir`.

    ok is false, with the reason, when the sweep holds no resonance (`f1_ratio` against
    beam theory, within 2%) or the quasi-static point misses F·L³/(3EI) (`static_ratio`,
    within 5%); `q_ratio` is max|Re|/static vs Q/2 (within ~15%, sweep-sampled).

    Returns the degradation dict or {job_id, status, cache_hit}; poll job_result
    for {ok, f1_solved_hz, f1_eb_hz, f1_ratio, static_solved_m, static_exact_m,
    static_ratio, peak_over_static, q_factor, q_ratio, frf:[[f_hz, tip_re_m]],
    valid_range_ok (false: the tip swings past length/10, null: a prepared case), warnings, case_dir}."""
    params = {}
    if case_dir is not None:
        params.update({"case_dir": case_dir, "sif": sif})
    else:
        params.update({"length_m": length_m, "height_m": height_m, "nx": nx,
                       "ny": ny, "youngs_pa": youngs_pa,
                       "density_kg_m3": density_kg_m3, "poisson": poisson,
                       "damping_ratio": damping_ratio, "traction_pa": traction_pa,
                       "span_pct": span_pct, "n_sweep": n_sweep})
    return _call("harmonic_response_submit", **params)


@mcp.tool()
def em_skin_depth(
    frequency_hz: float,
    conductivity_s_m: float | None = None,
    conductor: str | None = None,
    mu_r: float | None = None,
) -> dict:
    """AC skin depth δ = √(2/(ω·μ₀·μ_r·σ)) and surface resistance R_s = 1/(σ·δ), exact (NO
    solver). Give `conductivity_s_m`, or a `conductor` (copper, aluminum, silver, gold, brass,
    steel-mild, stainless-304), whose μ_r is used too unless `mu_r` is given.

    Returns {skin_depth_m, skin_depth_mm, surface_resistance_ohm, angular_frequency_rad_s,
    conductivity_s_m, mu_r, valid_range_ok (null: could not tell, see warnings), warnings}."""
    params = {"frequency_hz": frequency_hz}
    for k, v in (("conductivity_s_m", conductivity_s_m), ("conductor", conductor),
                 ("mu_r", mu_r)):
        if v is not None:
            params[k] = v
    return _call("em_skin_depth", **params)


@mcp.tool()
def em_dc_resistance(
    length_mm: float,
    area_mm2: float,
    conductivity_s_m: float | None = None,
    conductor: str | None = None,
    voltage_v: float | None = None,
) -> dict:
    """DC resistance of a uniform conductor, R = L/(σ·A), exact (NO solver), with I and P when
    `voltage_v` is given. σ from `conductivity_s_m` or a `conductor` name. For holes, notches
    or bends use `body_conduction_submit` (physics='current').

    Returns {resistance_ohm, conductivity_s_m, length_m, area_m2, current_a?, joule_w?,
    valid_range_ok (null: could not tell, see warnings), warnings}."""
    params = {"length_mm": length_mm, "area_mm2": area_mm2}
    for k, v in (("conductivity_s_m", conductivity_s_m), ("conductor", conductor),
                 ("voltage_v", voltage_v)):
        if v is not None:
            params[k] = v
    return _call("em_dc_resistance", **params)


@mcp.tool()
def em_field(
    kind: str = "wire",
    current_a: float = 1.0,
    distance_mm: float | None = None,
    turns_per_m: float | None = None,
    mu_r: float = 1.0,
    length_mm: float | None = None,
    radius_mm: float | None = None,
) -> dict:
    """Magnetostatic field of two simple sources (NO solver): `kind='wire'`, a long straight
    wire at `distance_mm`; `kind='solenoid'`, the centre of a coil with `turns_per_m`, its
    `length_mm` and `radius_mm` (without them an infinitely long coil). `mu_r` > 1 fills the
    bore with a linear core, an estimate when the rod is short; refused above 1.6 T, where
    iron saturates, and valid_range_ok false from 1.3 unless steel has that mu_r there (null: only grain-oriented steel).

    Returns {b_t, b_mt, …, valid_range_ok, warnings}."""
    params = {"kind": kind, "current_a": current_a, "mu_r": mu_r}
    for k, v in (("distance_mm", distance_mm), ("turns_per_m", turns_per_m),
                 ("length_mm", length_mm), ("radius_mm", radius_mm)):
        if v is not None:
            params[k] = v
    return _call("em_field", **params)


@mcp.tool()
def em_cavity_modes_submit(
    cavity: str | None = None,
    housing: str | None = None,
    bodies: list | None = None,
    fill: dict | None = None,
    wall: str | dict = "copper",
    walls: list | None = None,
    n_modes: int = 5,
    tolerance_pct: float = 0.1,
    mesh_mm: float | None = None,
) -> dict:
    """Resonant frequencies and unloaded Q of a closed microwave cavity from CAD (NGSolve FEM),
    asynchronous. Needs the `em` extra. For a box or guide cutoff alone, waveguide_cutoff is instant.

    Give `cavity`, a solid that IS the empty space inside, or `housing`, a metal part (or pot and
    lid in one handle) with a sealed void; loose solids in that void count as metal. Cut metal posts
    out of the cavity. `bodies`: dielectrics inside [{handle, eps_r,
    loss_tangent?, mu_r?}]; do not cut them out. `fill` {eps_r, loss_tangent, mu_r}: what fills the
    rest (default vacuum). `wall`: the metal, a name ('copper', 'aluminum', 'silver'), {sigma (S/m,
    copper 5.8e7), mu_r?} or 'perfect'. `walls` changes some faces: [{faces: [index, tag or
    {handle, face}],
    conductor | sigma, or symmetry: 'electric' | 'magnetic'}]; use symmetry on a cut plane.
    Openings and ports are not modelled: the cavity is closed.

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without NGSolve. job_result:
    {modes [{mode, f_ghz, f_change_pct, q_unloaded, q_change_pct, q_wall, q_dielectric,
    degenerate_with, e_energy_xyz and h_energy_xyz (share of field energy along x, y, z: tells
    TM010 from TE111), e_energy_in (share per body)}] lowest first, whole degenerate sets,
    gates, gated, meshes, warnings}. f_change_pct is the move between the last two meshes, taken as
    a third of the error; q_change_pct estimates the error of Q. `gated` true: frequency is good to
    tolerance_pct and Q to 20 times that. `ok` only means the job ran: read `gated`, not `ok`, to
    know the result holds — a failed gate leaves `gated` false (with a warning) while `ok` stays
    true. Edges are taken as perfectly sharp. Seconds to minutes."""
    params = {"wall": wall, "n_modes": n_modes, "tolerance_pct": tolerance_pct}
    for k, v in (("cavity", cavity), ("housing", housing), ("bodies", bodies), ("fill", fill),
                 ("walls", walls), ("mesh_mm", mesh_mm)):
        if v is not None:
            params[k] = v
    return _call("em_cavity_modes_submit", **params)


@mcp.tool()
def em_magnetostatic_submit(
    coils: list | None = None,
    iron: list | None = None,
    magnets: list | None = None,
    forces_on: list | None = None,
    probes_mm: list | None = None,
    flux_faces: list | None = None,
    applied_field_t: list | None = None,
    torque_about_mm: list | None = None,
    tolerance_pct: float = 1.0,
    mesh_mm: float | None = None,
) -> dict:
    """Static magnetic field of CAD coils, saturating iron and permanent magnets (NGSolve FEM):
    solenoid and magnet pull, torque, B, flux, inductance, energy. Asynchronous. Needs the `em`
    extra. The air is made for you and reaches to infinity: pass no air box. No eddy currents.

    - coils [{handle, current_a, turns (1; the handle's total if it holds several rings), axis,
      center_mm?, toroidal?}]: a ring-like solid of any outline. axis 'z', '-x' or [x, y, z] is the
      field direction inside it (right-hand rule). The
      axis passes through the hole at the solid's centre, or at center_mm. toroidal true: a hollow
      ring wound round a ring core; current runs along the axis through the hole.
    - iron [{handle, steel | bh | mu_r}]: steel 'ss400' (structural), 'm400-50a', 'm19'
      (electrical sheet); bh [[H A/m, B T], ...] rising; mu_r never saturates (gated false past 1.5 to 2 T, null if only grain-oriented steel could be it).
    - magnets [{handle, br_t, direction (S to N), mu_r (1.05)}].
    - forces_on: handles, or lists of handles moving as one; name those that matter, or [] for none.
      Default: each group of touching bodies. A touching pair cannot be split: leave the real gap.
    - probes_mm [[x, y, z], ...]; flux_faces [{handle, face}] or a one-face sheet, along its normal.
    - applied_field_t [x, y, z]: a uniform outside field.

    Returns {job_id, ...}, or {ok:false, reason, install} without NGSolve. job_result: {forces
    [{bodies, force_n, torque_nm, about_mm, uncertainty_n, uncertainty_nm}], coils {handle:
    {ampere_turns, flux_linkage_wb, inductance_h (to each coil, at this saturation),
    current_density_a_mm2, jxb_force_n}}, bodies {handle: {b_mean_t, b_peak_t, h_demag_a_m
    (magnets)}}, energy_j, coenergy_j, probes [{b_t, b_abs_t, uncertainty_t}], fluxes
    [{flux_wb, b_mean_t}], change_pct (each answer's own move between the last two meshes), gates,
    gated, warnings, meshes}. `gated` true: the B-H iteration converged, B, flux and energy are good
    to tolerance_pct and forces to twice that, force came out the same two ways, and all forces add
    to zero. What does not count in it (a torque or an unnamed force small beside the rest, a value
    lost near zero) is in warnings. `ok` only means the job ran: read `gated`, not `ok`, to know the
    result holds — a failed gate leaves `gated` false while `ok` stays true. One to ten minutes;
    thin gaps and saturated iron are slowest."""
    params = {"tolerance_pct": tolerance_pct}
    for k, v in (("coils", coils), ("iron", iron), ("magnets", magnets), ("forces_on", forces_on),
                 ("probes_mm", probes_mm), ("flux_faces", flux_faces), ("applied_field_t", applied_field_t),
                 ("torque_about_mm", torque_about_mm), ("mesh_mm", mesh_mm)):
        if v is not None:
            params[k] = v
    return _call("em_magnetostatic_submit", **params)


@mcp.tool()
def em_induction_submit(
    frequency_hz: float = 50.0,
    conductivity_s_m: float | None = None,
    conductor: str = "copper",
    mu_r: float | None = None,
    depths: float = 5.3,
    nx: int = 100,
    ny: int = 2,
) -> dict:
    """AC skin effect in a conductor slab, Elmer's harmonic magnetodynamics, asynchronous: solves
    a slab `depths` skin depths deep at `frequency_hz` and fits how fast the field decays, in
    magnitude and phase, against the exact δ. A named `conductor` brings its own μ_r unless
    `mu_r` is given. For δ alone use `em_skin_depth`.

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without Elmer; poll
    job_result for {ok, skin_depth_exact_m, mu_r, decay_length_m, phase_length_m, decay_ratio,
    phase_ratio (both near 1), valid_range_ok, warnings, case_dir}."""
    params = {"frequency_hz": frequency_hz, "conductor": conductor,
              "depths": depths, "nx": nx, "ny": ny}
    for k, v in (("conductivity_s_m", conductivity_s_m), ("mu_r", mu_r)):
        if v is not None:
            params[k] = v
    return _call("em_induction_submit", **params)


@mcp.tool()
def em_induction_heating_submit(
    frequency_hz: float = 1.0e4,
    conductivity_s_m: float | None = None,
    conductor: str = "copper",
    mu_r: float | None = None,
    a_surface: float | None = None,
    h_surface_a_m: float | None = None,
    density_kg_m3: float | None = None,
    cp_j_kgk: float | None = None,
    k_thermal: float | None = None,
    heat_duration_s: float = 0.01,
    n_steps: int = 20,
    depths: float = 5.3,
    nx: int = 100,
    ny: int = 2,
    case_dir: str | None = None,
    sif: str = "case.sif",
) -> dict:
    """Induction heating of a thick conductor's surface (Elmer, coupled), asynchronous: the eddy
    currents at `frequency_hz` heat a slab `depths` skin depths deep for `heat_duration_s`,
    with no heat lost. The drive is `h_surface_a_m`, the peak field at the surface (for a
    close coil, peak ampere-turns per metre), or `a_surface` (Wb/m, default 1e-3). σ, μ_r,
    density, cp and k come from `conductor` unless given. Or run a prepared `case_dir`.

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without Elmer; poll
    job_result for {ok, t_mean_final_k and t_surface_final_k (rises above the start),
    eddy_power_w_m, joule_power_ratio and energy_balance_ratio (against closed forms, near 1),
    skin_depth_m, properties, valid_range_ok (false where mu_r would saturate, null: a
    prepared case), warnings,
    case_dir}."""
    params = {}
    if case_dir is not None:
        params.update({"case_dir": case_dir, "sif": sif})
    else:
        params.update({"frequency_hz": frequency_hz, "conductor": conductor,
                       "heat_duration_s": heat_duration_s, "n_steps": n_steps,
                       "depths": depths, "nx": nx, "ny": ny})
        for k, v in (("conductivity_s_m", conductivity_s_m), ("mu_r", mu_r),
                     ("a_surface", a_surface), ("h_surface_a_m", h_surface_a_m),
                     ("density_kg_m3", density_kg_m3), ("cp_j_kgk", cp_j_kgk),
                     ("k_thermal", k_thermal)):
            if v is not None:
                params[k] = v
    return _call("em_induction_heating_submit", **params)


@mcp.tool()
def cfd_internal_flow_submit(
    case_dir: str | None = None,
    application: str | None = None,
    diameter_mm: float | None = None,
    length_mm: float | None = None,
    body: str | None = None,
    inlet_face: int | None = None,
    outlet_face: int | list | None = None,
    velocity_m_s: float | None = None,
    flow_rate_lpm: float | None = None,
    fluid: str = "water-20c",
    mu_pa_s: float | None = None,
    rho_kg_m3: float | None = None,
    n_axial: int | None = None,
    n_radial: int | None = None,
    base_cell_mm: float | None = None,
    location_in_mesh_mm: list | None = None,
    stl_tolerance_mm: float = 0.2,
    end_time: int | None = None,
    channel_height_mm: float | None = None,
    channel_length_mm: float | None = None,
    max_iterations: int | None = None,
    turbulence: str = "laminar",
) -> dict:
    """Internal-flow CFD (pressure drop, flow split) via OpenFOAM or SU2, asynchronous. When
    neither resolves this returns {ok:false, reason, install}. Laminar by default: above
    Re 2300 pass `turbulence='kOmegaSST'` (wall functions), or the result is untrusted.
    The fluid is a `fluid` name or `mu_pa_s`+`rho_kg_m3`. Four modes:

    - **A real FreeCAD solid**: `body` is the FLUID volume, `inlet_face` one of its faces
      and `outlet_face` one or a list (1-based; every other face is a no-slip wall), with
      `velocity_m_s` or `flow_rate_lpm` through the inlet along its inward normal. All
      outlets sit at the same static pressure, 0. `base_cell_mm` is the background cell
      (default 1/8 of the narrowest opening or bbox side), `location_in_mesh_mm` a point
      inside the fluid (default: behind the inlet), `stl_tolerance_mm` the tessellation
      sag. A mesh that does not fill the body's volume is refused, not solved. Returns
      `pressure_drop_pa` (static, inlet mean minus outlet mean), `total_pressure_loss_pa`
      (what a pump must supply: static plus dynamic), `outlets` [{face, flow_rate_lpm,
      flow_fraction}], and `hp_ratio` against Hagen–Poiseuille if you also pass the
      equivalent `diameter_mm`+`length_mm`.
    - **A straight pipe**: `diameter_mm`, `length_mm`, `velocity_m_s` or `flow_rate_lpm`;
      mesh by `n_axial`/`n_radial`. Developed drop, next to the exact Hagen–Poiseuille
      (`hp_ratio`) or, with kOmegaSST and length ≥ 40·D, Colebrook (`colebrook_ratio`).
    - **A plane channel on SU2** (no OpenFOAM): `channel_height_mm`, optionally
      `channel_length_mm` (default 10× the height), `velocity_m_s` (default Re 50),
      `max_iterations`; next to the exact 12·μ·U·L/h² (`poiseuille_ratio`).
    - **A prepared `case_dir`**: runs `application`, default the one in controlDict (after
      blockMesh if the case has no mesh yet). An SU2 case (`*.cfg` + `*.su2`) runs too.

    Returns the degradation dict, or {job_id, status, cache_hit}; poll job_result for {ok,
    trust: {trusted, reasons, converged, mesh, y_plus}, pressure_drop_pa, reynolds, n_cells,
    case_dir, ...}. Prepared case: {ok, returncode, solver, application, case_dir, kind,
    stdout_tail}."""
    params = {"fluid": fluid, "stl_tolerance_mm": stl_tolerance_mm,
              "turbulence": turbulence}
    for k, v in (("case_dir", case_dir), ("application", application),
                 ("diameter_mm", diameter_mm), ("length_mm", length_mm),
                 ("body", body), ("inlet_face", inlet_face),
                 ("outlet_face", outlet_face), ("base_cell_mm", base_cell_mm),
                 ("location_in_mesh_mm", location_in_mesh_mm),
                 ("velocity_m_s", velocity_m_s), ("flow_rate_lpm", flow_rate_lpm),
                 ("mu_pa_s", mu_pa_s), ("rho_kg_m3", rho_kg_m3),
                 ("n_axial", n_axial), ("n_radial", n_radial),
                 ("end_time", end_time),
                 ("channel_height_mm", channel_height_mm),
                 ("channel_length_mm", channel_length_mm),
                 ("max_iterations", max_iterations)):
        if v is not None:
            params[k] = v
    return _call("cfd_internal_flow_submit", **params)


@mcp.tool()
def declare_performance(handle: str, requirements: list) -> dict:
    """Record a quantitative PERFORMANCE spec on a part so it can be re-proved after
    every edit — the performance twin of declare_intent, which only covers geometry.
    Persists in the .FCStd as a JSON property bag; one contract per part, re-declaring
    replaces it.

    Each requirement is metric-agnostic — the contract layer only orchestrates, so the
    metric is whatever the named tool already returns, and "Cd ≤ 0.30", "Δp ≤ 50 Pa",
    "first mode ≥ 200 Hz" and "ΔT ≤ 40 K" are the same machinery:

        {"name": "drag_at_cruise",
         "metric": "cd",                        # dotted path into the tool's result
         "tool": "cfd_external_flow_submit",    # what measures it at solver tier
         "conditions": {"model": "$handle", "velocity_m_s": 30, "fluid": "air-20c"},
         "limit": {"max": 0.30},                # max, min, or both (a window)
         "screen": {"tool": "cfd_body_drag", "metric": "cd",
                    "conditions": {"shape": "sphere", "diameter_mm": 50,
                                   "velocity_m_s": 30}},
         "fidelity_floor": "solver",            # "screen" if an estimate is proof enough
         "trust": {"converged": true, "band_max_pct": 5},
         "band_pct": 5}                         # the solve's error, if it reports none

    `"$handle"` anywhere in `conditions` is replaced with this part's handle at
    verification time, so a contract is portable between parts. `trust` demands are
    enforced by verify_performance against the solver's own trust block: a requirement
    asking for `converged: true` can never be satisfied by an unconverged solve.

    Returns {handle, contract: {requirements: [...]}, n_requirements}. Raises ValueError
    on a malformed requirement, naming the offending one."""
    return _call("declare_performance", handle=handle, requirements=requirements)


@mcp.tool()
def verify_performance(handle: str, tier: str = "auto") -> dict:
    """Prove (or fail to prove) every requirement declared with declare_performance —
    the step that turns "a solver printed 0.29" into a claim with a band and a
    provenance.

    A verdict has THREE states. `pass` and `fail` each require the measurement's whole
    uncertainty band to sit on one side of the limit; a band that straddles it is
    `indeterminate`, meaning "escalate", not "probably fine". A correlation reading
    Cd = 0.28 ± 10 % against a limit of 0.30 spans 0.252–0.308 and has NOT shown the
    part passes — collapsing that to a pass is how a spec silently goes unmet.

    `tier` picks the evidence:
    - `'screen'` — each requirement's cheap estimator only. Milliseconds, no solver.
    - `'solver'` — the real solve for every requirement.
    - `'auto'` (default) — screen first, escalate only what the screen could not decide
      or what declares `fidelity_floor: 'solver'`. This is the ladder that keeps a
      design loop cheap: cheap measurements eliminate candidates, solves confirm
      survivors.

    Trust is part of the measurement, not a footnote: `trust: {converged: true}` or a
    `band_max_pct` cap makes an unconverged (or insufficiently mesh-converged) solve
    come back `indeterminate` with the reason, never `pass`. So does a solve that failed, and
    a number its own tool disowns or could not check (valid_range_ok false or null).

    Solver-tier measurements are asynchronous, so this returns EITHER the finished
    verdict (screen-only, or everything already decided) or {job_id, status, pending,
    results} — poll job_result for the completed verdict. Never raises on a failing
    requirement; a failure is a row.

    Every verdict is also RECORDED on the part, stamped with a geometry signature of
    the shape it measured (#261). That record is what merge_assembly,
    substitutability_check and component_contract_check consult, since a gate has to
    answer synchronously and this may not have: an in-flight solve records rows the
    gates read as `unverified`, and editing the part invalidates the signature so they
    read `stale` — never a pass on either path.

    Returns {handle, tier, ok, n_requirements, passed, failed, indeterminate, escalate,
    results: [{name, tier, metric, state, measured, limit, band_pct, worst_case,
    best_case, margin, margin_pct, detail, trust_reasons?, valid_range_ok?, screen?, job_id?}]}."""
    return _call("verify_performance", handle=handle, tier=tier)


def _check_conditions(*blocks) -> None:
    """Refuse a condition its tool does not take. A study calls the tools' handlers past the
    server's own argument check, and a misspelled key gave the same answer at every point."""
    from .analysis import _unknown_args
    for block in blocks:
        if isinstance(block, dict):
            _unknown_args.refuse(_ALL_TOOLS.get(block.get("tool")),
                                 block.get("tool"), block.get("conditions", block.get("args")))
            _check_conditions(block.get("screen"))


@mcp.tool()
def study_submit(
    variables: list,
    responses: list,
    recipe: str | None = None,
    fixed_inputs: dict | None = None,
    handle: str | None = None,
    sampling: dict | None = None,
    objective: dict | None = None,
    max_points: int = 64,
) -> dict:
    """Sweep parameters over a design space and record every point as a table.

    `variables`: {"name": "d", "values": [8, 10, 12]} or {"name": "d", "min": 8, "max": 12,
    "levels": 3}. `sampling`: {"method": "grid"} (default, every combination) or
    {"method": "lhs", "n_samples": 20, "seed": 0} (use it past 2-3 variables). Both are
    repeatable, so a re-run or a widened grid only solves what is new (`n_cached`).

    `responses` measure each point: {"name": "dp", "tool": "cfd_pipe_flow", "metric":
    "pressure_drop_pa", "conditions": {"diameter_mm": "$d", "length_mm": 200}}. `tool` is any
    AnkusDrive tool, `metric` a dotted path into its result. In `conditions` "$d" is the
    variable, "=2*d+1" arithmetic on variables, "$handle" the part of this point. Unknown
    tokens, keys and variables nothing uses are refused.

    `recipe` (+ `fixed_inputs`) rebuilds geometry per point; or pass one fixed `handle`.
    `objective` {"response": "dp", "sense": "min", "limits": {"sf": {"min": 1.5}}} adds
    `best` among the points within `limits`. `max_points` (default 64) refuses a bigger sweep.

    Returns the finished table, or {job_id, status, points, pending}: poll job_result. A
    point that failed is a row with ok: false. Result: {ok, n_points, n_evaluated, n_cached,
    n_failed, points: [{index, params, handle?, ok, responses: {name: {ok, value, band_pct?,
    converged?, state?, detail?}}, warnings}], responses: {name: {n, n_missing, min, max, mean,
    argmin, argmax}}, best?, valid_range_ok (false: it rests on a number its own tool disowns,
    null: on one it could not check), warnings}."""
    params = {"variables": variables, "responses": responses,
              "max_points": max_points}
    _check_conditions(*(responses if isinstance(responses, list) else [responses]))
    for k, v in (("recipe", recipe), ("fixed_inputs", fixed_inputs),
                 ("handle", handle), ("sampling", sampling),
                 ("objective", objective)):
        if v is not None:
            params[k] = v
    return _call("study_submit", **params)


@mcp.tool()
def optimize_submit(
    variables: list,
    objective: dict,
    constraints: list | None = None,
    budget: dict | None = None,
    tier: str = "auto",
    recipe: str | None = None,
    fixed_inputs: dict | None = None,
    handle: str | None = None,
) -> dict:
    """Vary parameters until every constraint is met and the objective is best, then say
    whether that was PROVEN.

    `variables`: {"name": "d", "min": 5, "max": 25, "start": 10}; add "type": "integer" or
    "step"; or {"name": "d", "values": [...]} for these only. `objective`: {"tool", "metric",
    "sense": "min"|"max", "conditions"}. Each of `constraints`: {"name", "tool", "metric",
    "conditions", "limit": {"max" and/or "min"}, "band_pct"?}. In `conditions` "$d" is the
    candidate's value, "=2*d+1" arithmetic on variables, "$handle" its part. Any block may
    carry a cheaper `screen` {"tool", "metric", "conditions"}: `tier='auto'` searches on it,
    then polishes on the real tool; 'screen' or 'solver' runs one.

    `budget` {max_evals (default 40), max_wall_s}: every evaluation is a real measurement,
    revisited points are free. A discrete space that fits the budget is measured whole, else
    Nelder-Mead restarts from spread points until the budget is spent: `optimum` says
    whether the result is global or local. A feasible point always beats an infeasible one.
    A point that fails to build or measure is scored out, its cause in `warnings`.

    `proven` is true only when every constraint passes by more than its error band. A mesh
    result without a band is not proof: run grid_convergence on the winner and give its
    gci_pct as `band_pct`.

    `recipe` (+ `fixed_inputs`) is rebuilt per candidate for shape optimization; or measure one
    fixed `handle`. Geometry is built while you poll, so keep polling job_status/job_result.

    Returns {job_id, status}; job_result has {ok, proven, optimum, stop_reason, best_params,
    best_value, objective, constraints: [{name, state, measured, limit, band_pct, margin_pct,
    detail, unverified?}], phases, history: [{i, tier, params, value, violation, feasible,
    cached}], n_evals, n_cached, budget, valid_range_ok (false when the winner rests on a number
    its own tool disowns, null when on one it could not check), warnings}."""
    params = {"variables": variables, "objective": objective, "tier": tier}
    _check_conditions(objective, *(constraints if isinstance(constraints, list) else [constraints]))
    for k, v in (("constraints", constraints), ("budget", budget),
                 ("recipe", recipe), ("fixed_inputs", fixed_inputs),
                 ("handle", handle)):
        if v is not None:
            params[k] = v
    return _call("optimize_submit", **params)


@mcp.tool()
def cfd_mesh_independence_submit(
    model: str | None = None,
    body: str | None = None,
    velocity_m_s: float | None = None,
    diameter_mm: float | None = None,
    length_mm: float | None = None,
    flow_rate_lpm: float | None = None,
    levels: int = 3,
    refinement_ratio: float = 1.5,
    metric: str | None = None,
    fluid: str | None = None,
    mu_pa_s: float | None = None,
    rho_kg_m3: float | None = None,
    flow_direction: list | None = None,
    base_cell_mm: float | None = None,
    surface_refine: list | None = None,
    n_axial: int | None = None,
    n_radial: int | None = None,
    end_time: int | None = None,
    turbulence: str = "laminar",
) -> dict:
    """Solve the same CFD case at 2-3 refined meshes and report the Grid Convergence
    Index — asynchronous, one job for the whole ladder. Requires OpenFOAM; degrades to
    {ok:false, reason, install} when it does not resolve.

    Answers the question no single solve can: **is this number a property of the flow,
    or of the mesh?** On geometry with no analytic twin that band is the only error bar
    available, and it is what turns "a solver produced 0.31" into "0.31 ± 2 %".

    Two families, dispatched like their single-solve twins:
    - **the wind tunnel** — pass `model` (or `body`) + `velocity_m_s`, plus any
      cfd_external_flow_submit knob. The ladder varies the background cell; the body is
      tessellated ONCE and shared, so the study isolates mesh error instead of mixing in
      a changing STL. Default `metric` 'cd'.
    - **the straight pipe** — pass `diameter_mm`, `length_mm`, `velocity_m_s` (or
      `flow_rate_lpm`). The ladder scales `n_axial`/`n_radial`; metric 'pressure_drop_pa'.
    `fluid` defaults to air in the tunnel and water in the pipe, as in the single solves.

    The COARSEST level is the mesh a plain submit would have built and the study refines
    from there (the tunnel's default cell is already the coarsest that resolves the body
    at all). Cost therefore grows as the cube of `refinement_ratio`: 3 levels at 1.5 puts
    roughly 11x the cells in the finest mesh, so budget accordingly. `end_time` is the
    cap for the COARSEST level and is scaled up for the finer ones — a fine mesh needs
    proportionally more sweeps, and a study whose finest level quietly stopped at its cap
    is worthless.

    Returns the degradation dict, or {job_id, status, cache_hit}; poll job_result for
    {ok, family, metric, levels: [{label, value, cell_size_m, n_cells, converged,
    returncode, case_dir}], grid_convergence: {observed_order, extrapolated_value,
    gci_pct, monotonic, asymptotic_ratio, order_clamped, warnings, ...}, band_pct,
    extrapolated_value, hagen_poiseuille_pa (pipe family), valid_range_ok (as in
    grid_convergence), warnings}."""
    params = {"levels": levels, "refinement_ratio": refinement_ratio,
              "turbulence": turbulence}
    for k, v in (("fluid", fluid), ("model", model), ("body", body), ("velocity_m_s", velocity_m_s),
                 ("diameter_mm", diameter_mm), ("length_mm", length_mm),
                 ("flow_rate_lpm", flow_rate_lpm), ("metric", metric),
                 ("mu_pa_s", mu_pa_s), ("rho_kg_m3", rho_kg_m3),
                 ("flow_direction", flow_direction), ("base_cell_mm", base_cell_mm),
                 ("surface_refine", surface_refine), ("n_axial", n_axial),
                 ("n_radial", n_radial), ("end_time", end_time)):
        if v is not None:
            params[k] = v
    return _call("cfd_mesh_independence_submit", **params)


@mcp.tool()
def cfd_body_drag(
    shape: str = "sphere",
    diameter_mm: float | None = None,
    velocity_m_s: float | None = None,
    length_mm: float | None = None,
    frontal_area_mm2: float | None = None,
    model: str | None = None,
    flow_direction: list | None = None,
    cd: float | None = None,
    fluid: str = "air-20c",
    mu_pa_s: float | None = None,
    rho_kg_m3: float | None = None,
    stl_tolerance_mm: float = 0.2,
) -> dict:
    """Analytic EXTERNAL-flow drag screen (NO solver, milliseconds) — the external twin
    of cfd_pipe_flow, and the banded oracle the wind-tunnel solve
    cfd_external_flow_submit(model=…) is checked against. Use this FIRST to narrow a
    design space; escalate to the solve only for the shapes that survive.

    Three families:
    - `shape='sphere'` — Clift–Gauvin over the whole standard drag curve, Cd =
      24/Re·(1+0.15·Re^0.687) + 0.42/(1+4.25e4·Re^-1.16). Collapses to the EXACT Stokes
      24/Re as Re→0; valid to Re=2e5 (it does not model the drag crisis). Pass
      `diameter_mm` + `velocity_m_s`.
    - `shape='cylinder'` — Sucker–Brauer crossflow Cd (axis ⟂ flow), Cd ≈ 10 at Re=1,
      1.45 at Re=100, 1.2 at Re=1e5. Pass `diameter_mm`, `velocity_m_s`, optional
      `length_mm` (default 1 m, i.e. drag per unit span; L/D<10 warns about end relief).
    - a tabulated bluff/streamlined shape — 'cube_face_on', 'flat_plate_normal',
      'hemisphere_open_front' (open side facing the flow: a cup, a parachute),
      'hemisphere_open_back' (dome facing it), 'streamlined_body', 'car_modern', …
      (`shape='list'` returns the whole table). Needs `frontal_area_mm2` (or a `model` handle, whose
      silhouette along `flow_direction` is measured off the live solid) + `velocity_m_s`;
      `cd` overrides the table with a known value.

    Fidelity: sphere/cylinder are correlations with band_pct 10/15; the table is
    band_pct 20, for a shape that genuinely matches, at the Re its Cd was measured at
    (edged bodies any over 1e4, a car 8e5–2e7). An argument the shape has no use for is an error.

    Returns {cd, drag_force_n, frontal_area_m2, dynamic_pressure_pa, velocity_m_s,
    reynolds, valid_range_ok, warnings, fidelity, band_pct, escalate_to} — or {shapes: {name: cd}} for shape='list'."""
    params = {"shape": shape, "fluid": fluid, "stl_tolerance_mm": stl_tolerance_mm}
    for k, v in (("diameter_mm", diameter_mm), ("velocity_m_s", velocity_m_s),
                 ("length_mm", length_mm), ("frontal_area_mm2", frontal_area_mm2),
                 ("model", model), ("flow_direction", flow_direction), ("cd", cd),
                 ("mu_pa_s", mu_pa_s), ("rho_kg_m3", rho_kg_m3)):
        if v is not None:
            params[k] = v
    return _call("cfd_body_drag", **params)


@mcp.tool()
def cfd_external_flow_submit(
    velocity_m_s: float | None = None,
    plate_length_mm: float | None = None,
    fluid: str = "air-20c",
    mu_pa_s: float | None = None,
    rho_kg_m3: float | None = None,
    case_dir: str | None = None,
    application: str | None = None,
    model: str | None = None,
    body: str | None = None,
    flow_direction: list | None = None,
    frontal_area_mm2: float | None = None,
    reference_length_mm: float | None = None,
    base_cell_mm: float | None = None,
    surface_refine: list | None = None,
    wake_refine: int | None = None,
    upstream_factor: float | None = None,
    downstream_factor: float | None = None,
    lateral_factor: float | None = None,
    stl_tolerance_mm: float = 0.2,
    nx_plate: int | None = None,
    n_y: int | None = None,
    end_time: int | None = None,
    turbulence: str = "laminar",
) -> dict:
    """External-flow CFD (drag/lift) via OpenFOAM or SU2, asynchronous. Requires an
    OpenFOAM (apt/conda) or SU2 binary; when none resolves this returns {ok:false,
    reason, install} rather than raising. The two case-BUILDING modes below need
    OpenFOAM specifically — they emit OpenFOAM dictionaries; SU2 only ever runs a
    `case_dir` you prepared yourself, which is why solve_capabilities does not count
    it toward the cfd family's any_available (issue #237). Three modes:

    - **Put a real solid in the virtual wind tunnel** (issue #223): pass a `model` (or
      `body`) handle + `velocity_m_s`. The solid's faces tessellate into an STL, a
      farfield box is auto-sized around it by standard practice (5L upstream / 10L
      downstream / 5L lateral, overridable via `upstream_factor`/`downstream_factor`/
      `lateral_factor`; the reported `blockage_ratio` warns past 5 %), snappyHexMesh
      carves the body out, and the `forces` function object integrates pressure +
      viscous traction over it. Cd/Cl/Cm come back on the MEASURED frontal silhouette
      along `flow_direction` (default +x; exact for a convex body — override with
      `frontal_area_mm2` for a re-entrant one) and `reference_length_mm` (default: the
      largest bbox dimension). Mesh knobs: `base_cell_mm` (default L/2, halved near a
      slender body until it resolves it; coarser is refused), `surface_refine` [min,max]
      levels, `wake_refine`, `stl_tolerance_mm`, `end_time`.
      `gated` means checked against known answers: laminar for Re 0.5–300 (sphere),
      `turbulence='kOmegaSST'` for BLUFF bodies at Re 1e4–2e5 (cube). A wing or streamlined
      body comes back `gated:false`: its lift and drag can be off by a factor of two.
    - **Build the flat-plate validation case** (no `model`): pass `velocity_m_s`, with
      optional `plate_length_mm` (default 100), a `fluid` name ('air-20c','water-20c',…)
      or explicit `mu_pa_s`+`rho_kg_m3`, and mesh knobs `nx_plate`/`n_y`/`end_time`.
      THIS MODE SOLVES A FLAT PLATE, never the caller's geometry: a 2-D laminar plate
      with a clean leading edge (slip→plate→slip, far-field top), whose wall-shear drag
      is integrated from the converged U field and returned next to the Blasius
      reference Cf=1.328/√Re_L (`blasius_ratio`≈1, ~15 %). `turbulence='kOmegaSST'`
      upgrades it to RANS (default plate_length 1000 mm so Re_L > transition), gated
      BANDED against the mixed-transition Cf = 0.074·Re^(−1/5) − A/Re.
    - **Run a prepared `case_dir`**: `application`, default the one in controlDict (after
      blockMesh if the case has no mesh yet), or an SU2 case (`*.cfg` + `*.su2`).

    Returns the degradation dict, or {job_id, status, cache_hit}; poll job_result. Body
    mode: {ok, returncode, cd, cl, cm, drag_force_n, drag_pressure_n, drag_viscous_n,
    lift_force_n, force_total_n, moment_total_nm, force_settled_pct, trust,
    reynolds, reference_length_m, frontal_area_m2, frontal_area_source,
    moment_reference_m (the bbox centre moments are taken about, not the global origin),
    blockage_ratio, base_cell_m, converged, gated, warnings, case_dir}. Flat plate: {ok, returncode,
    reynolds_l, cd, cf_solved, cf_blasius, blasius_ratio, drag_force_n, drag_momentum_n,
    drag_blasius_n, n_cells, case_dir}; RANS plate swaps the gate fields for {cf_solved
    (momentum), cf_mixed_ref, cf_mixed_ratio, cf_turbulent_ref, cf_wall_corrected,
    y_plus_estimate, band_pct}. Prepared case: {ok, returncode, solver, application,
    case_dir, kind, stdout_tail}."""
    params = {"fluid": fluid, "turbulence": turbulence,
              "stl_tolerance_mm": stl_tolerance_mm}
    for k, v in (("velocity_m_s", velocity_m_s), ("plate_length_mm", plate_length_mm),
                 ("mu_pa_s", mu_pa_s), ("rho_kg_m3", rho_kg_m3), ("case_dir", case_dir),
                 ("application", application), ("model", model), ("body", body),
                 ("flow_direction", flow_direction),
                 ("frontal_area_mm2", frontal_area_mm2),
                 ("reference_length_mm", reference_length_mm),
                 ("base_cell_mm", base_cell_mm), ("surface_refine", surface_refine),
                 ("wake_refine", wake_refine), ("upstream_factor", upstream_factor),
                 ("downstream_factor", downstream_factor),
                 ("lateral_factor", lateral_factor),
                 ("nx_plate", nx_plate), ("n_y", n_y), ("end_time", end_time)):
        if v is not None:
            params[k] = v
    return _call("cfd_external_flow_submit", **params)


@mcp.tool()
def molding_fill_submit(
    length_mm: float | None = None,
    wall_thickness_mm: float | None = None,
    depth_mm: float | None = None,
    nx: int | None = None,
    ny: int | None = None,
    inject_velocity_m_s: float | None = None,
    flow_rate_cm3_s: float | None = None,
    gate_height_mm: float | None = None,
    melt_rho_kg_m3: float | None = None,
    melt_nu_m2_s: float | None = None,
    carreau: dict | None = None,
    end_time_s: float | None = None,
    machine_max_pressure_pa: float | None = None,
    fill_fraction_pass: float | None = None,
    case_dir: str | None = None,
    resin: str | None = None,
    peak_pressure_mpa: float | None = None,
    melt_temp_c: float | None = None,
    mold_temp_c: float | None = None,
    wall_h_w_m2k: float | None = None,
    fill_end: float | None = None,
    application: str | None = None,
    stages: str | None = None,
    pack_phases: int | None = None,
    cool_window_s: float | None = None,
    eject_temp_c: float | None = None,
    pack_wall_h_w_m2k: float | None = None,
    pack_wall_h_low_w_m2k: float | None = None,
    pack_wall_h_high_w_m2k: float | None = None,
    hold_pressure_pa: float | None = None,
    room_temp_c: float | None = None,
) -> dict:
    """Can this wall be filled: short shot, fill time and pressure of a plaque filled from
    one edge, and optionally how it packs, cools and shrinks. Asynchronous.

    By default (`resin`, `length_mm` 20, `wall_thickness_mm` 1, `peak_pressure_mpa` 2,
    `melt_temp_c` 220, `mold_temp_c` 60) the lubrication front equation with the resin's
    Cross-WLF viscosity answers at once: isothermal, and a short shot when the front is
    slower than `freeze_time_s`. Resins with a viscosity on file: ABS, HDPE, PP, PS.

    `application`='openInjMoldSim' (OpenFOAM-7 build), or `wall_h_w_m2k` (wall heat
    transfer) or stages='fill_pack', runs the non-isothermal two-phase solve instead:
    20 min to hours, see expected_run_min in the submit reply. Mesh `nx`/`ny`, `fill_end`,
    `end_time_s`. 'fill_pack' then seals the gate and cools: `pack_phases`,
    `cool_window_s`, `eject_temp_c` (80), `pack_wall_h_w_m2k` (1250, or
    `pack_wall_h_low_w_m2k`/`pack_wall_h_high_w_m2k` per face for uneven cooling),
    `hold_pressure_pa`, `room_temp_c`. It adds pack, pack_gate, net_shrinkage,
    shrinkage_gate and cooling_dT_through_k, the input of molding_warpage_submit.

    A velocity-driven fill, `inject_velocity_m_s` or `flow_rate_cm3_s` (+`gate_height_mm`,
    `depth_mm`), runs in interFoam with `melt_rho_kg_m3` and `melt_nu_m2_s` or `carreau`
    {nu0,nuInf,k,n}, no resin. `case_dir` runs a prepared case.

    `machine_max_pressure_pa` (180 MPa) and `fill_fraction_pass` (0.97) set the gate.
    Returns a job_id; job_result has {ok, backend, fill:{filled_fraction, front_x_frac, max_pressure_pa,
    ...}, gate:{pass, score, fidelity, short_shot, fill_time_s (null on a short shot),
    expected_fill_time_s, max_pressure_pa, pressure_ok, warnings}, flow_length_ratio, valid_range_ok
    (false: pass is null, see warnings; null: a prepared case, not checked), warnings}."""
    params: dict = {}
    for k, v in (("length_mm", length_mm), ("wall_thickness_mm", wall_thickness_mm),
                 ("depth_mm", depth_mm), ("nx", nx), ("ny", ny),
                 ("inject_velocity_m_s", inject_velocity_m_s),
                 ("flow_rate_cm3_s", flow_rate_cm3_s),
                 ("gate_height_mm", gate_height_mm),
                 ("melt_rho_kg_m3", melt_rho_kg_m3), ("melt_nu_m2_s", melt_nu_m2_s),
                 ("carreau", carreau), ("end_time_s", end_time_s),
                 ("machine_max_pressure_pa", machine_max_pressure_pa),
                 ("fill_fraction_pass", fill_fraction_pass), ("case_dir", case_dir),
                 ("resin", resin), ("peak_pressure_mpa", peak_pressure_mpa),
                 ("melt_temp_c", melt_temp_c), ("mold_temp_c", mold_temp_c),
                 ("wall_h_w_m2k", wall_h_w_m2k), ("fill_end", fill_end),
                 ("application", application), ("stages", stages),
                 ("pack_phases", pack_phases), ("cool_window_s", cool_window_s),
                 ("eject_temp_c", eject_temp_c),
                 ("pack_wall_h_w_m2k", pack_wall_h_w_m2k),
                 ("pack_wall_h_low_w_m2k", pack_wall_h_low_w_m2k),
                 ("pack_wall_h_high_w_m2k", pack_wall_h_high_w_m2k),
                 ("hold_pressure_pa", hold_pressure_pa),
                 ("room_temp_c", room_temp_c)):
        if v is not None:
            params[k] = v
    return _call("molding_fill_submit", **params)


@mcp.tool()
def molding_warpage_submit(
    body: str,
    dT_through_k: float | None = None,
    material: str | None = None,
    youngs_mpa: float | None = None,
    poisson: float | None = None,
    cte_per_k: float | None = None,
    ref_temp_c: float | None = None,
    char_length_mm: float | None = None,
    thickness_axis: str | None = None,
    flatness_tol_mm: float | None = None,
    flatness_tol_frac: float | None = None,
    cooling_case_dir: str | None = None,
    cooling_nx: int | None = None,
    cooling_ny: int | None = None,
    cooling_nz: int | None = None,
    cooling_time: str | None = None,
    hot_faces: list | None = None,
) -> dict:
    """Will a moulded part bow out of flat as it cools: free thermo-elastic distortion
    in CalculiX (`ccx`), asynchronous. Uniform shrinkage only makes a part smaller; what
    warps it is one side of the wall freezing hotter than the other.

    `dT_through_k` (K) is that difference across the LOCAL wall. The hotter side is the
    skins facing down the thickness axis (the thinnest bounding-box axis, or
    `thickness_axis` 'x'|'y'|'z'); ribs behind the wall take the cold side's temperature.
    For a part that is not a plate (bracket, box) name the faces on the hotter mould half
    in `hot_faces` (1-based); it is refused otherwise. Instead of dT_through_k,
    `cooling_case_dir` (the case_dir of molding_fill_submit(stages='fill_pack')) takes the
    difference from that solve, at `cooling_time` or its last. Its mesh is read from the case;
    `cooling_nx`/`cooling_ny`/`cooling_nz` are only for a 3-D one or one without a blockMeshDict.

    Material: `material` or `youngs_mpa`/`poisson`/`cte_per_k`; generic resin values are
    used with a warning otherwise. `ref_temp_c` only shifts the residual stress.
    `char_length_mm` is the mesh size. Tolerance: `flatness_tol_mm`, or
    `flatness_tol_frac` of the span (default 0.2 %). Linear elastic: no stress
    relaxation, fibre orientation or packing stress; read `band_pct`.

    Returns a job_id; job_result has {ok, case_dir, nodes, tets, warp_axis, span_mm, thickness_mm,
    wall_mm, dT_through_k, dT_source, gate:{pass (null when a flat plate misses its exact
    solution), score, band_pct, max_warp_mm (out of plane from the three pinned corners;
    with walls facing several ways, what is left after the best rigid fit),
    flatness_tol_mm, warp_per_span, max_disp_mm, warp_faithful, analytic_bow_mm (flat
    plates), warnings}, valid_range_ok (false: pass is null, see warnings), warnings}."""
    params: dict = {"body": body}
    for k, v in (("dT_through_k", dT_through_k),
                 ("material", material), ("youngs_mpa", youngs_mpa),
                 ("poisson", poisson), ("cte_per_k", cte_per_k),
                 ("ref_temp_c", ref_temp_c), ("char_length_mm", char_length_mm),
                 ("thickness_axis", thickness_axis),
                 ("flatness_tol_mm", flatness_tol_mm),
                 ("flatness_tol_frac", flatness_tol_frac),
                 ("cooling_case_dir", cooling_case_dir), ("cooling_nx", cooling_nx),
                 ("cooling_ny", cooling_ny), ("cooling_nz", cooling_nz),
                 ("cooling_time", cooling_time), ("hot_faces", hot_faces)):
        if v is not None:
            params[k] = v
    return _call("molding_warpage_submit", **params)


@mcp.tool()
def random_vibration(
    psd_profile: list,
    analysis: str | None = None,
    frequencies_hz: list | None = None,
    q: float = 10.0,
    modal_stress_mpa_per_g: float | None = None,
    allowable_stress_mpa: float | None = None,
    direction: str | None = None,
) -> dict:
    """Random-vibration (1-sigma) response to a base-acceleration PSD `psd_profile`
    ([{"hz":20,"g2_hz":0.01}, ...]; log-log interpolated, zero outside its band), with
    amplification `q` at resonance (default 10; rule of thumb Q≈√f_n).

    For a part: `analysis`, after fem_modal + fem_run, and the shake `direction` ('x' |
    'y' | 'z'). Modes count by their participation and shape: rms_g is the highest
    acceleration on the part, rms_stress_mpa the highest von Mises stress.
    For one SDOF resonator: `frequencies_hz` (Miles' equation; several are summed by SRSS
    as if each were fully driven) and, for stress, `modal_stress_mpa_per_g`.
    `allowable_stress_mpa` against 3-sigma gives pass.

    Returns {rms_g, first_mode_hz, dominant_mode_hz, q, psd_band_hz, miles_grms_g,
    modes: [{mode, frequency_hz, psd_g2_hz, contribution_g, in_band, participation?}],
    rms_stress_mpa, three_sigma_stress_mpa, pass, warnings, valid_range_ok (null: could not tell,
    see warnings)}, and for a part direction,
    rms_g_at_mm, rms_stress_at_mm, input_rms_g, effective_mass_fraction."""
    params = {"psd_profile": psd_profile, "q": q}
    for k, v in (("analysis", analysis), ("frequencies_hz", frequencies_hz),
                 ("modal_stress_mpa_per_g", modal_stress_mpa_per_g),
                 ("allowable_stress_mpa", allowable_stress_mpa), ("direction", direction)):
        if v is not None:
            params[k] = v
    return _call("random_vibration", **params)


@mcp.tool()
def dfm_check(
    faces: list | None = None,
    handle: str | None = None,
    pull_axis: str | list[float] = "+z",
    process: str | None = None,
    min_wall_mm: float | None = None,
    min_draft_deg: float = 1.0,
    sheet: dict | None = None,
) -> dict:
    """Screen one part for how it is made. Give a live `handle`, or hand-built
    `faces` [{name, draft_deg, wall_mm?}], which win if both are given. `process` picks the rules:

    - injection (default), casting: draft and undercut against `pull_axis`, wall
      thickness. casting needs min_wall_mm.
    - cnc: the cnc_machinability_check screen.
    - sheet (default for a part built by the sheet tools): the sheet_check screen. For a
      part AnkusDrive did not model, or on its own, `sheet` is {thickness_mm, material?,
      bends: [{id, angle_deg, inner_radius_mm, outer_length_mm}], holes?}.
    - fdm, sla, sls: `pull_axis` is the build direction (up). `printing` gives overhang
      and bridge area, support volume, sealed voids, and best_orientation, whose
      pull_axis you can pass back.

    Wall thickness is measured at the thinnest place under each face; min_wall_mm
    defaults to injection 1.0, cnc/fdm/sls 0.8, sla 0.5, sheet 0.8 or its gauge if
    thinner. An assembly is refused, naming its parts.

    Returns {process, pull_axis, min_wall_mm, draft_violations, undercut_faces,
    min_wall_violations, findings: [{code, severity, feature, value, limit, at_mm}],
    score, pass, n_faces, wall_thickness_stats, sheet?, printing?}. For cnc: no pull_axis
    or draft, but setups, setup_directions, setup_axes, warnings."""
    params = {"pull_axis": pull_axis, "min_draft_deg": min_draft_deg}
    if process is not None:
        params["process"] = process
    if faces is not None:
        params["faces"] = faces
    if handle is not None:
        params["handle"] = handle
    if min_wall_mm is not None:
        params["min_wall_mm"] = min_wall_mm
    if sheet is not None:
        params["sheet"] = sheet
    return _call("dfm_check", **params)


@mcp.tool()
def optics_raytrace(
    n_refractive: float = 1.49062,
    source_config: dict | None = None,
    n_rays: int = 64,
    model: dict | None = None,
) -> dict:
    """Ray-trace a bundle through a dielectric optical model with rayoptics
    (asynchronous-free; needs no FreeCAD geometry). Requires the rayoptics wheel
    (the `optics` extra); when it does not resolve this returns {ok:false, reason,
    install} rather than raising. The geometric refraction comes from rayoptics;
    the Fresnel/TIR energy split + the exit histogram come from the exact
    analysis/optics core, so the trace is gated against that oracle
    (`oracle_max_dev_deg` = max rayoptics−Snell exit-angle deviation, ~0).

    `n_refractive` is the medium index n2 (default PMMA 1.49062). `source_config`
    is {kind:'collimated'(angle_deg)|'cone'(half_angle_deg)|'lambertian'
    (max_angle_deg)} (default collimated at normal incidence). `model` may carry
    {n1 (incident index, default air 1.0), absorption (0..1 bulk loss),
    target_half_angle_deg (the acceptance cone counted as efficiency)}.

    Returns the degradation dict, or {ok, backend:'rayoptics', rayoptics_version,
    n_rays, n1, n2, critical_angle_deg, efficiency, leakage_fraction,
    absorbed_fraction, tir_fraction, energy_balance, oracle_max_dev_deg,
    exit_distribution:[{angle_deg,intensity}], hotspot_locations}."""
    params = {"n_refractive": n_refractive, "n_rays": n_rays}
    for k, v in (("source_config", source_config), ("model", model)):
        if v is not None:
            params[k] = v
    return _call("optics_raytrace", **params)


@mcp.tool()
def optics_lens_design(
    surfaces: list,
    epd: float | None = None,
    fno: float | None = None,
    wavelengths_um: list | None = None,
    field_angles_deg: list | None = None,
    image_solve: bool = True,
    want_spot: bool = True,
) -> dict:
    """Focal length and RMS spot of a sequential lens system, object at infinity.
    Needs the `optics` extra.

    `surfaces`: list, object to image, of {radius (left out: flat; > 0 when its centre lies
    to the right), thickness (to the next surface), material (glass name, index or 'air'),
    stop?, conic?}; exactly one has stop:true. `epd` (entrance pupil diameter, 10 mm) or
    `fno`. `wavelengths_um` (first is primary, [0.5876]), `field_angles_deg` ([0]).
    `image_solve` puts the image at the paraxial focus.

    Returns {ok, efl_mm, bfl_mm, fno, n_surfaces, rms_spot_um: [per field, all wavelengths
    together; an index has no dispersion, so name the glass], oracle_efl_mm and
    oracle_dev_pct (lensmaker, single lens), valid_range_ok, warnings}."""
    params: dict = {"surfaces": surfaces, "image_solve": image_solve,
                    "want_spot": want_spot}
    for k, v in (("epd", epd), ("fno", fno), ("wavelengths_um", wavelengths_um),
                 ("field_angles_deg", field_angles_deg)):
        if v is not None:
            params[k] = v
    return _call("optics_lens_design", **params)


@mcp.tool()
def optics_lens_optimize(
    surfaces: list,
    variables: list,
    targets: list,
    epd: float | None = None,
    wavelengths_um: list | None = None,
    field_angles_deg: list | None = None,
    maxiter: int = 200,
) -> dict:
    """Optimize a sequential lens system by least squares. Needs the `optics` extra.

    `surfaces`, `epd`, `wavelengths_um`, `field_angles_deg`: as in optics_lens_design; the
    image stays at the paraxial focus. `variables`: [{type: 'radius'|'thickness'|'conic',
    surface: 1-based, min?, max? (a radius keeps their sign)}]. `targets`: [{operand: 'f2'
    (EFL, mm)|'bfl'|'fno'|'rms_spot_size' (mm)|an optiland operand with its arguments,
    target, weight?}].

    Returns {ok, converged, n_fev, before:{efl_mm, rss}, after:{efl_mm, rss}, targets:
    [{operand, target, value}], surfaces: [optimized]}; ok is false, with a reason, when a
    target is missed by over 1 % (spot target 0: as small as it gets). Also valid_range_ok,
    warnings."""
    params: dict = {"surfaces": surfaces, "variables": variables, "targets": targets,
                    "maxiter": maxiter}
    for k, v in (("epd", epd), ("wavelengths_um", wavelengths_um),
                 ("field_angles_deg", field_angles_deg)):
        if v is not None:
            params[k] = v
    return _call("optics_lens_optimize", **params)


@mcp.tool()
def optics_solid_trace(
    rays: list,
    model: str | None = None,
    stl_path: str | None = None,
    glass: str | None = None,
    n_refractive: float | None = None,
    wavelength_um: float = 0.55,
    want_paths: bool = False,
) -> dict:
    """Trace rays through a real solid in air (light pipe, prism, lens): Snell and
    total internal reflection at every face, no split or scattered rays.

    Geometry: a `model` handle (exact faces) or an `stl_path` (facets under 30 deg
    apart are taken as one curved surface).
    Material: `n_refractive`, or a catalogue `glass` ('N-BK7') at `wavelength_um`.
    `rays`: [{origin:[x,y,z], dir:[l,m,n]}] in the model's coordinates (mm); an
    origin may lie inside the part.

    Returns {ok, n_refractive, n_launched, n_exited, n_missed, n_trapped,
    valid_fraction (exited/launched), mean_turn_deg, max_turn_deg, rays:[{status:
    'exited'|'missed'|'trapped', exit_point, exit_dir, turn_deg (input to exit bend),
    n_tir, transmission (1 minus the Fresnel losses)}]}; `want_paths` adds `paths`,
    each ray's origin and surface hits. ok and `valid_range_ok` are false when every ray missed,
    `valid_range_ok` (`warnings`) also when the part is some wavelengths across."""
    params: dict = {"rays": rays, "wavelength_um": wavelength_um}
    for k, v in (("model", model), ("stl_path", stl_path), ("glass", glass),
                 ("n_refractive", n_refractive)):
        if v is not None:
            params[k] = v
    if want_paths:
        params["want_paths"] = True
    return _call("optics_solid_trace", **params)


# --- granular / powder discrete-element mechanics (YADE DEM, GPL-3.0) ----------
# The closed-form oracle (granular_screen) gates the solver; dem_pack_submit /
# dem_flow_submit run the REAL YADE DEM solve off the MCP channel (background
# jobs.py jobs — poll with job_status / job_result). YADE is GPL-3.0 and is run
# ONLY out-of-process via the `yade` executable, so its copyleft never reaches
# AnkusDrive's permissive code; absent YADE, the *_submit tools degrade to
# {ok:false, reason, install, oracle} (the oracle band still comes back).

@mcp.tool()
def granular_screen(
    problem: str = "packing",
    regime: str = "random_close",
    coordination: float | None = None,
    outlet_m: float | None = None,
    particle_d_m: float | None = None,
    bulk_density_kg_m3: float | None = None,
    material: str | None = None,
    friction_coeff: float | None = None,
    saturation: float = 1.0,
    outlet1_m: float | None = None,
    flow1_kg_s: float | None = None,
    outlet2_m: float | None = None,
    flow2_kg_s: float | None = None,
    mu_low: float | None = None,
    repose_low_deg: float | None = None,
    mu_high: float | None = None,
    repose_high_deg: float | None = None,
) -> dict:
    """Closed-form granular/powder-mechanics oracles — banded correlations, NO
    external solver (the FreeCAD-free analytic twins the YADE DEM solve is gated
    against). These are correlations, not exact theory, so each returns
    fidelity='correlation' + an honest [low, high] band; the band IS the oracle.
    Dispatch on `problem`:

      'packing' (regime='random_close'|'random_loose'|'fcc'|'poured'[, coordination]) —
          equal-sphere solid fraction φ. RCP ≈ 0.637, FCC 0.7405; 'poured' takes
          friction_coeff and gives what such a bed settles to (0.64 to 0.55).
      'beverloo' (outlet_m, particle_d_m[, bulk_density_kg_m3 | material]) —
          flat-bottom hopper discharge W = C·ρ·√g·(D−k·d)^2.5 [kg/s]; flow ∝
          outlet to the 2.5 power, independent of fill height.
      'beverloo_exponent' (outlet1_m, flow1_kg_s, outlet2_m, flow2_kg_s
          [, particle_d_m]) — recover the log-log flow exponent from two
          (outlet, flow) points; granular 2.5 (band 2.2–2.8) vs Torricelli 2.0.
      'repose' (friction_coeff[, saturation: the share of it a pile shows, 0.8-1]) —
          poured-pile repose angle θ ≈ atan(μ) + ±25% band.
      'repose_monotone' (mu_low, repose_low_deg, mu_high, repose_high_deg) —
          the steeper-with-friction monotonicity gate.

    SI units (m, kg/m³, kg/s, degrees). dem_pack_submit / dem_flow_submit solve wall
    and friction effects, for equal spheres in a box."""
    params: dict = {"problem": problem}
    for k, v in (("regime", regime), ("coordination", coordination),
                 ("outlet_m", outlet_m), ("particle_d_m", particle_d_m),
                 ("bulk_density_kg_m3", bulk_density_kg_m3), ("material", material),
                 ("friction_coeff", friction_coeff), ("saturation", saturation),
                 ("outlet1_m", outlet1_m), ("flow1_kg_s", flow1_kg_s),
                 ("outlet2_m", outlet2_m), ("flow2_kg_s", flow2_kg_s),
                 ("mu_low", mu_low), ("repose_low_deg", repose_low_deg),
                 ("mu_high", mu_high), ("repose_high_deg", repose_high_deg)):
        if v is not None:
            params[k] = v
    return _call("granular_oracle", **params)


@mcp.tool()
def dem_pack_submit(
    n_spheres: int = 800,
    radius_m: float = 0.004,
    box_m: list | None = None,
    friction_deg: float = 26.0,
    young_pa: float = 1e7,
    density: float = 2600.0,
    steps: int = 30000,
) -> dict:
    """Pour equal spheres into a box, settle them under gravity (YADE DEM, background job)
    and measure the solid fraction. Box and equal spheres only: no size distribution, other
    shapes, cohesion or rolling resistance.

    `box_m` = [Lx, Ly] floor (default [0.06, 0.06]); the column is sized to hold n_spheres.
    `friction_deg` friction angle of a contact (glass 15, sand 30), `young_pa` contact modulus (overlaps
    over 1 % are disowned), `density` of the grain.
    Returns {job_id, status, oracle}; job_result has {packing_fraction_bulk (clear of walls
    and surface; null when the bed is too small), packing_fraction (whole bed), in_band
    (against the band grains of this friction settle in), gated_on, oracle, n_settled,
    settled_height_m, mean_coordination, positions: [[x,y,z,r]], valid_range_ok, warnings}. Without YADE:
    {ok: false, reason, install, oracle}."""
    params = {"n_spheres": n_spheres, "radius_m": radius_m,
              "box_m": box_m or [0.06, 0.06], "friction_deg": friction_deg,
              "young_pa": young_pa, "density": density, "steps": steps}
    return _call("dem_pack_submit", **params)


@mcp.tool()
def dem_flow_submit(
    n_spheres: int = 1500,
    radius_m: float = 0.003,
    box_m: list | None = None,
    outlet_m: float = 0.03,
    friction_deg: float = 26.0,
    young_pa: float = 1e7,
    density: float = 2600.0,
    settle_steps: int = 20000,
    flow_steps: int = 60000,
) -> dict:
    """Discharge equal spheres from a flat-bottomed box through a central round outlet (YADE
    DEM, background job, minutes) and measure the steady mass flow. Box only: no cone, no CAD
    hopper, no size distribution or cohesion.

    `box_m` = [Lx, Ly, Lz] (default [0.10, 0.10, 0.20]), `outlet_m` diameter. Fill at least
    1.5 outlet diameters deep. `young_pa` 1e6 is stiff enough and runs 3x faster than 1e7.
    Returns {job_id, status, oracle}; job_result has {mass_flow_kg_s (slope while 15-50 % of
    the bed drains; 0 when jammed), ratio_to_beverloo, oracle (Beverloo at the measured bulk
    density), flow_window_s, n_in_window, n_placed, bed_height_m, bulk_density_kg_m3,
    n_discharged, jammed, drained, restitution, positions, valid_range_ok, warnings}. Without YADE:
    {ok: false, reason, install, oracle}."""
    params = {"n_spheres": n_spheres, "radius_m": radius_m,
              "box_m": box_m or [0.10, 0.10, 0.20], "outlet_m": outlet_m,
              "friction_deg": friction_deg, "young_pa": young_pa,
              "density": density, "settle_steps": settle_steps,
              "flow_steps": flow_steps}
    return _call("dem_flow_submit", **params)


@mcp.tool()
def optics_moldability_check(
    model: str,
    pull_axis: str | list[float] = "+z",
    process: str = "injection",
    min_draft_deg: float = 1.0,
    min_wall_mm: float | None = None,
) -> dict:
    """dfm_check on a `model` handle, for an optic pulled from a mould along `pull_axis`
    ('+z'/'-x'/… or [x,y,z]): draft, undercut and wall thickness. Same rules;
    returns what dfm_check returns."""
    params = {"model": model, "pull_axis": pull_axis, "process": process,
              "min_draft_deg": min_draft_deg}
    if min_wall_mm is not None:
        params["min_wall_mm"] = min_wall_mm
    return _call("optics_moldability_check", **params)


@mcp.tool()
def moldability_check(
    model: str,
    material: str | None = None,
    nominal_mm: float | None = None,
    alpha_per_k: float | None = None,
    t_solidify_c: float | None = None,
    t_ambient_c: float = 23.0,
    sink_factor: float = 1.5,
    warn_ratio: float = 2.0,
    fail_ratio: float = 3.0,
) -> dict:
    """moldability_screen on a live solid: wall thickness is measured on the `model`
    handle (the typical section under each face that has a wall behind it, plus the
    thinnest and thickest place) and graded for range, uniformity, sink and cooling,
    with the resin's shrinkage. `material` drives the recommended band, shrinkage and
    cooling; `nominal_mm` anchors the range check (else the mean section).

    Returns the moldability_screen verdict plus {n_faces, n_wall_samples, thinnest,
    thickest} (each {wall_mm, at_mm})."""
    params: dict[str, Any] = {"model": model, "t_ambient_c": t_ambient_c,
                              "sink_factor": sink_factor, "warn_ratio": warn_ratio,
                              "fail_ratio": fail_ratio}
    for k, v in (("material", material), ("nominal_mm", nominal_mm),
                 ("alpha_per_k", alpha_per_k), ("t_solidify_c", t_solidify_c)):
        if v is not None:
            params[k] = v
    return _call("moldability_check", **params)


@mcp.tool()
def tolerance_cost_check(
    chain: list | None = None,
    process: str = "cnc",
    handle: str | None = None,
    axis: str = "+z",
    default_tol: float | None = None,
    general: str = "m",
) -> dict:
    """Price a tolerance scheme against the process that has to hold it — the
    missing link between tolerance_stackup ("what tolerance works") and
    cost_estimate ("what does it cost").

    Per toleranced dimension: its ISO 286 IT grade as a FLOAT (a band between IT6
    and IT7 reports 6.4, not 7), the cheapest machining operation that holds that
    grade naturally (drilling ~IT11, milling ~IT10, turning ~IT9, reaming ~IT7,
    grinding ~IT6), a relative cost index normalised to 1.0 at `process`'s natural
    capability, and a verdict: 'ok', 'in_process_tightening' (tighter but reachable
    in the same operation), or 'needs_secondary_operation' — the flag, meaning the
    part silently acquired an operation nobody costed. `pass` is false when any link
    flags. Cost roughly doubles every 1.5 IT grades tightened below natural
    capability; above it only inspection/scrap falls. `total_cost_index` is the sum,
    so two tolerance SCHEMES over the same chain compare directly.

    `chain` is the same [{name, nominal, plus, minus | tol}] tolerance_stackup
    takes; instead pass a live `handle` (+ `axis`, `default_tol`, `general`) and the
    chain is derived off the solid the same way. `process`: cnc | injection |
    casting | sheet | fdm | drilling | milling | turning | boring | reaming |
    grinding | honing | lapping.

    fidelity='correlation', band_pct=50 — the RATIOS are defensible, the absolute
    index is dimensionless and is not money. Returns {process, links:[{name,
    nominal_mm, band_mm, it_grade, cost_index, verdict, cheapest_operation,
    natural_it, note}], n_links, total_cost_index, mean_cost_index, flagged, pass,
    fidelity, band_pct, basis, escalate_to, warnings, valid_range_ok}."""
    params: dict = {"process": process}
    if chain is not None:
        params["chain"] = chain
    if handle is not None:
        params.update({"handle": handle, "axis": axis, "general": general})
        if default_tol is not None:
            params["default_tol"] = default_tol
    return _call("tolerance_cost_check", **params)


@mcp.tool()
def suggest_loosening(
    chain: list | None = None,
    spec_min: float | None = None,
    spec_max: float | None = None,
    process: str = "cnc",
    target_cpk: float = 1.33,
    samples: int = 4000,
    seed: int = 12345,
    max_steps: int = 12,
    step_grades: float = 1.0,
    coarsest_it: float = 13.0,
    handle: str | None = None,
    axis: str = "+z",
    default_tol: float | None = None,
    general: str = "m",
) -> dict:
    """The loosest tolerance that works: which links can give up tolerance for the
    biggest cost saving while the stack still passes.

    Greedy, one IT grade at a time — every trial loosening is re-verified against
    tolerance_stackup's seeded Monte-Carlo cpk before it is committed, so nothing it
    suggests can fail the spec. Candidates are ranked by the tolerance_cost_check
    curve, so the tightest (most expensive) links get opened first. Loosening
    preserves each link's MEAN, so the stack's nominal does not move.

    Two honest refusals: a chain that does not already meet `target_cpk` returns
    ok=False (there is no margin to give away — tighten or re-spec, do not loosen),
    and an already-loosest chain returns steps=[] with saving=0 rather than
    inventing a saving. `stopped` says which: 'no_further_move' | 'max_steps'
    (re-run on the returned chain to continue) | 'no_margin'.

    `chain` / `handle` / `axis` / `default_tol` / `general` as in
    tolerance_cost_check; `spec_min`/`spec_max` default to the chain's own
    worst-case bounds. Returns {ok, steps:[{link, index, from_it, to_it,
    from_band_mm, to_band_mm, cost_before, cost_after, saving, cpk}], stopped,
    chain (the loosened scheme), cost_index_before, cost_index_after, saving,
    saving_pct, cpk_before, cpk_after, target_cpk, spec, note, fidelity, band_pct,
    basis}."""
    params: dict = {"process": process, "target_cpk": target_cpk,
                    "samples": samples, "seed": seed, "max_steps": max_steps,
                    "step_grades": step_grades, "coarsest_it": coarsest_it}
    if spec_min is not None:
        params["spec_min"] = spec_min
    if spec_max is not None:
        params["spec_max"] = spec_max
    if chain is not None:
        params["chain"] = chain
    if handle is not None:
        params.update({"handle": handle, "axis": axis, "general": general})
        if default_tol is not None:
            params["default_tol"] = default_tol
    return _call("suggest_loosening", **params)


@mcp.tool()
def cnc_machinability_check(
    model: str,
    max_l_over_d: float = 8.0,
    min_tool_radius_mm: float = 0.5,
    min_wall_mm: float = 0.8,
    max_setups: int = 3,
) -> dict:
    """3-axis CNC machinability screen off a live solid: geometry only, no toolpath or
    holder collision. The part is first squared to its own flat faces, so how it sits in
    the CAD frame does not matter; `setup_axes` gives the machine axes in part
    coordinates when they differ (else null), and directions like '+z' refer to them.

    Counts SETUPS: the fewest of ±X/±Y/±Z from which a tool sees every machined face.
    Faces on the stock envelope are billet and excluded. Findings: 'undercut' (no
    approach reaches the face, a bore off the machine axes included), 'deep_pocket'
    (depth over corner diameter past max_l_over_d), 'narrow_slot' (depth over width, the
    same limit), 'small_radius' / 'sharp_internal_corner' (below the smallest cutter),
    'thin_wall'. `pass` is false when any fires; more than max_setups is a warning. An
    ordinal screen (fidelity='correlation'): rank variants with `score`.

    Returns {setups, setup_directions, setup_axes, coverage, machined_faces,
    stock_faces, machined_area_mm2, min_internal_radius_mm, max_l_over_d_seen,
    undercut_faces, min_wall_mm, findings:[{code, severity, feature, detail, at_mm?}],
    warnings, score, pass, fidelity, band_pct, basis, escalate_to='cnc_time_estimate',
    limitations, n_faces}."""
    return _call("cnc_machinability_check", model=model,
                 max_l_over_d=max_l_over_d,
                 min_tool_radius_mm=min_tool_radius_mm,
                 min_wall_mm=min_wall_mm, max_setups=max_setups)


@mcp.tool()
def access_check(
    target: str | list[str],
    fasteners: str | list[str] | None = None,
    holes: list | None = None,
    screw: dict | None = None,
    remove: list[str] | None = None,
    directions: list | None = None,
    hand_faces: list | None = None,
    tools: list[dict] | None = None,
    hand: dict | None = None,
    ignore: list[str] | None = None,
    budget_s: float = 75.0,
) -> dict:
    """Can it be assembled and serviced? Tool, screw, part and hand access on an assembly, a part
    or several handles (`target`). Give one or more of:

    - fasteners: "all" (the default if nothing else is asked) or part names. Finds screws, bolts
      and nuts by add_fastener's stamp or by shape (imported STEP). Only hexagon drives are read;
      slotted, cross and Torx screws are listed in unknown and make ok null. For each: can it
      travel in and out along its axis, and which hex keys, screwdriver, sockets on a ratchet or
      open wrench reach it and have the swing for one step.
    - holes: bare cylindrical faces, "Face7" or {part, face}, with `screw` {kind:
      socket_head_cap_screw | hex_bolt, size: "M6", length}. Both ends are tried; other_end says how
      the one not chosen did.
    - remove: parts to take out, one at a time, in a straight line, screws in place. Tries the
      axes, the part's own normals and the bores and faces next to it, or your `directions` ('+z' or
      [x,y,z]). A press fit gives ok null.
    - hand_faces: a flat face to press, or an outer cylinder to grasp. `hand` overrides
      {finger_mm, palm_mm, depth_mm}.

    `tools` replaces the catalogue with yours: [{diameter_mm, length_mm, lever_reach_mm?,
    lever_width_mm?, lever_height_mm?, swing_deg?, name?}], lengths from the screw head.
    `ignore` lists parts not fitted yet, such as a lid. Closed meshes count as parts; open meshes
    and loose surfaces go to left_out, and while there are any ok is never true. After budget_s it
    stops and names what is not_checked.

    Whole motions are checked, not positions along them, so thin obstacles count. Straight moves
    only. ok is null when it cannot tell.

    Returns {ok, parts, fasteners: [{part, kind, size, drive, axis, insert: {ok, travel_mm (null:
    unlimited), needs_travel_mm, blocked_by}, smallest_tool, tools_that_fit: [{tool, clearance_mm,
    swing_deg}], tools_that_do_not: [{tool, why, blocked_by: [{part, overlap_mm, at_mm}],
    largest_dia_mm}], seat_gap_mm (only if the head rests on nothing), ok}], holes: [the same],
    remove: [{part, ok, directions: [the best 3: {direction, ok, travel_mm, blocked_by,
    ok_after_removing, clearance_mm or overlap_mm (left out above 10)}]}], hand: [{ok,
    gap_around_mm, room_above_mm, blocked_by}], unknown, left_out, not_checked, warnings, basis}.
    With more than 8 screws, those that are fine are cut to one line each."""
    params: dict = {"target": target, "budget_s": budget_s}
    for k, v in (("fasteners", fasteners), ("holes", holes), ("screw", screw), ("remove", remove),
                 ("directions", directions), ("hand_faces", hand_faces), ("tools", tools), ("hand", hand),
                 ("ignore", ignore)):
        if v is not None:
            params[k] = v
    return _call("access_check", **params, _timeout=2.0 * budget_s + 1800.0)


@mcp.tool()
def cnc_time_estimate(
    model: str,
    material: str,
    setups: int | None = None,
    tolerance_class: str | None = None,
    stock_allowance_mm: float = 2.0,
    setup_min: float = 15.0,
    utilisation: float = 0.65,
    mrr_cm3_min: float | None = None,
    finish_cm2_min: float | None = None,
) -> dict:
    """Machining time for a live solid from a material-removal-rate model — the
    honest `cnc` machine time cost_estimate's flat volume table cannot give.

        stock         = bbox grown by stock_allowance_mm per side
        roughing_min  = (stock − part volume) / MRR(material)
        finishing_min = machined face area / finish area-rate(material)
        total         = (roughing + finishing)/utilisation · tolerance factor
                        + setups · setup_min

    MRR is per material class (aluminium 60, steel 12, stainless 6, titanium 2.5
    cm³/min …) — ratios that track the standard machinability ratings amplified by
    the depth-of-cut headroom a soft alloy allows on the same spindle. Stock-envelope
    faces are excluded from the finishing area: facing a billet is not finishing a
    pocket. `setups` defaults to the count cnc_machinability_check derives from the
    same solid, so the two tiers agree. `tolerance_class` ('IT7', 7, …) scales the
    cutting time through the shared tolerance-cost corpus, so a tolerance costs the
    same here as in tolerance_cost_check.

    fidelity='correlation', band_pct=50 — the RSS of MRR scatter (±40 %) and
    cut-time utilisation scatter (±25 %), against the flat table's ±100 %; supply a
    measured `mrr_cm3_min` and it tightens to 30. For cost_estimate pass
    machine_time_hr=cycle_time_hr (cutting only), setup_min=setup_min_total and
    stock_volume_mm3; machine_time_hr here includes setup.

    Returns {machine_time_min, machine_time_hr, cycle_time_hr, roughing_min, finishing_min,
    cutting_min, setup_min_total, removed_volume_mm3, stock_volume_mm3,
    removal_fraction, machined_area_mm2, setups, setups_basis, material_class,
    material_basis, mrr_cm3_min, finish_cm2_min, utilisation, tolerance, bbox_mm,
    part_volume_mm3, setup_axes, fidelity, band_pct, basis, warnings, valid_range_ok, next}."""
    params: dict = {"model": model, "material": material,
                    "stock_allowance_mm": stock_allowance_mm,
                    "setup_min": setup_min, "utilisation": utilisation}
    if setups is not None:
        params["setups"] = setups
    if tolerance_class is not None:
        params["tolerance_class"] = tolerance_class
    if mrr_cm3_min is not None:
        params["mrr_cm3_min"] = mrr_cm3_min
    if finish_cm2_min is not None:
        params["finish_cm2_min"] = finish_cm2_min
    return _call("cnc_time_estimate", **params)


@mcp.tool()
def slice_gcode_submit(
    body: str | None = None,
    stl_path: str | None = None,
    layer_height_mm: float = 0.2,
    infill_fraction: float = 0.2,
    supports: bool = False,
    material: str | None = None,
    density_g_cc: float | None = None,
    extra_args: list | None = None,
) -> dict:
    """Slice a real part with the PrusaSlicer CLI, asynchronous — the external-CLI
    upgrade of the analytic slice_estimate: real perimeters, infill patterns,
    `supports`, travel/acceleration, and the slicer's own print-time model.
    Requires a PrusaSlicer install ('apt install prusa-slicer' / the AppImage);
    when absent this returns {ok:false, reason, install} rather than raising.

    Pass a `body` handle (exported to STL in the modeller) or a prepared
    `stl_path`. `infill_fraction` is 0..1 (full infill auto-switches the fill
    pattern — PrusaSlicer's default refuses 100%); `material` (PLA) or `density_g_cc` sets
    the filament density used to turn the sliced volume into grams. With a `body`
    the result also carries the analytic estimate and the `deposited_ratio`
    between them (a 20 mm cube at 100% lands ~1.008 — the skirt).

    Returns the degradation dict or {job_id, status, cache_hit}; poll job_result
    for {ok, warnings (the slicer's own print warnings, and a part off the bed),
    gcode_path, filament_mm, filament_cm3, filament_g, support_cm3, print_time_s,
    print_time_text, layer_count, printer {profile, bed_mm, max_height_mm}, config (the
    slicer's echoed settings), valid_range_ok, analytic?, deposited_ratio?}. Load a printer profile with
    extra_args=["--load", "profile.ini"]."""
    params = {"layer_height_mm": layer_height_mm,
              "infill_fraction": infill_fraction, "supports": supports}
    for k, v in (("body", body), ("stl_path", stl_path), ("material", material),
                 ("density_g_cc", density_g_cc), ("extra_args", extra_args)):
        if v is not None:
            params[k] = v
    return _call("slice_gcode_submit", **params)


@mcp.tool()
def mechanism_kinematics(
    mechanism: str = "fourbar",
    crank: float | None = None,
    coupler: float | None = None,
    rocker: float | None = None,
    ground: float | None = None,
    crank_mm: float | None = None,
    conrod_mm: float | None = None,
    wrist_offset_mm: float = 0.0,
    n_links: int | None = None,
    joints: list | None = None,
    config: str = "open",
    n_steps: int | None = None,
    planar: bool = True,
    coupler_point: list | None = None,
) -> dict:
    """Closed-form planar mechanism kinematics — exact, NO external solver (the static
    pre-check / gate for mechanism_simulate_submit). Pick `mechanism`:

    - 'fourbar': link lengths crank/coupler/rocker/ground -> {mobility_dof (=1),
      grashof: {condition, type, input_crank_fully_rotates, shortest}, reachable,
      crank_range_deg [min, max angle to ground; [0, 180] = turns fully], n_reached,
      coupler_path [[x,y]...], reachable_bbox_mm}. `config` 'open'|'crossed'. `coupler_point`
      [along, across] in coupler lengths picks the traced point, default [0.5, 0].
    - 'slider_crank': crank_mm/conrod_mm (+ wrist_offset_mm) -> {stroke_mm (exactly 2·R
      in-line), x_tdc_mm, x_bdc_mm, inline_stroke_exact}. Both add valid_range_ok, false for mixed units.
    - 'gruebler': n_links (incl. ground) + joints ([{type}...], planar=False for
      spatial ones) -> {mobility_dof}.

    Returns the per-mechanism dict above. Raises on an unknown mechanism or a link set
    that cannot close."""
    params = {"mechanism": mechanism, "config": config, "planar": planar,
              "wrist_offset_mm": wrist_offset_mm}
    for k, v in (("crank", crank), ("coupler", coupler), ("rocker", rocker),
                 ("ground", ground), ("crank_mm", crank_mm), ("conrod_mm", conrod_mm),
                 ("n_links", n_links), ("joints", joints), ("n_steps", n_steps),
                 ("coupler_point", coupler_point)):
        if v is not None:
            params[k] = v
    return _call("mechanism_kinematics", **params)


@mcp.tool()
def mechanism_simulate_submit(
    links: list,
    drivers: list | None = None,
    duration_s: float = 1.0,
    dt_s: float | None = None,
    gravity: list | None = None,
    obstacles: list | None = None,
    base: dict | None = None,
    loop_closures: list | None = None,
    gears: list | None = None,
    springs: list | None = None,
    loads: list | None = None,
    coordinates: str | None = None,
    self_collision: bool = False,
    friction: float = 0.3,
    contact_time_s: float = 0.002,
    samples: int = 60,
    poses: bool = False,
    check_dt: bool = True,
) -> dict:
    """Simulate how a mechanism MOVES and what loads that puts on it: motor torque or force,
    bearing and pin reactions, speeds, range, and what touches what when. Rigid bodies in
    MuJoCo, from boxes or CAD parts. Asynchronous. Needs the `mbd` extra. For geometry alone
    (Grashof, stroke, DOF) mechanism_kinematics is exact and instant. For links that bend,
    mechanism_flex_submit takes the same input.

    `links` is a tree; close loops with `loop_closures`. Each link:
    {name, handle OR box_mm + com_mm (default the joint), mass_g | density_g_cm3 | material,
    parent (link index, -1 = ground), joint_type 'revolute'|'prismatic'|'ball'|'free'|'fixed',
    joint_axis, joint_at_mm; optional initial_deg|initial_mm, limits_deg|limits_mm [lo, hi],
    damping (N*m*s/rad | N*s/m), dry_friction (N*m | N), stiffness (N*m/rad | N/m),
    spring_rest_deg|_mm, initial_rate_dps|_mm_s ([x, y, z] for a free part, about and of its
    centre; dps for a ball)}. A handle brings its true centre and inertia tensor; model the
    parts in their assembled positions.

    `coordinates`: 'world' (default with handles): every point is where it is in the model.
    'parent' (default with boxes): joint_at_mm is in the parent's frame, com_mm and closure
    points in the link's own, whose origin is its joint. A joint starts at `initial`, or where its
    position drive does.

    `loop_closures`: [{link_a, link_b (-1 = ground), at_mm (world)  OR  at_a_mm + at_b_mm,
    axis?}] pins two links together; points that don't yet meet are brought together first,
    from the `initial` pose, which picks the branch.
    Add `axis` only for a spatial hinge. Slider-crank: crank -> conrod, a prismatic slider
    on ground, and a closure conrod-slider.

    `drivers`: [{link, one of rate_dps|rate_mm_s|angle_deg|position_mm|torque_nm|force_n,
    max_force?}]. The value is a number, a [[t_s, value], ...] table (angles and positions
    are splined; repeat the first or last row to start or stop at rest) or {amplitude, freq_hz,
    phase_deg, offset}. Drives are ideal and start at speed, so the peak is the running load:
    use a table from 0 to size the start-up, and max_force (N*m | N) for a motor that can stall.

    `gears` [{link_a, link_b, ratio}]: w_b = -w_a/ratio between joint rates (rack: rad/s to mm/s);
    hang gears on a turning carrier from the carrier. `springs` [{link_a, link_b, at_a_mm,
    at_b_mm, stiffness_n_mm, free_length_mm, damping_n_s_mm?, tension_only?}]. `loads` [{link,
    at_mm, force_n, torque_nm, t_start_s?, t_end_s?, follower?}] (world axes, or the link's
    with follower). `obstacles` [{box_mm, at_mm | handle, name}] and `self_collision` turn on
    contact, on each solid's convex hull. `gravity` m/s^2, default [0,0,-9.81]. `base` {box_mm,
    mass_g, at_mm} replaces the ground by a floating body. `dt_s`: chosen for you.

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without MuJoCo.
    job_result: {drives [{peak, peak_at_s, rms, unit, saturated_pct}], joints [{link,
    peak_reaction_n, peak_bending_moment_nm, start/min/max_deg|mm, peak_rate}], closures
    [{peak_force_n}], springs, limits_hit, collisions_through_motion [{between, t_s, t_end_s,
    max_depth_m, peak_force_n}], reachable_envelope (of link centres), mobility_dof,
    series {columns, rows} (`samples` rows; angles, speeds, drive loads), max_torques,
    gates {loops_closed, energy_balance, time_step, not_locked}, gated, warnings}. `gated` true
    means the loops stayed shut, energy balanced within 1 %, halving the step moved the
    answer under 2 % (`check_dt` false: links turn under 3 degrees a step, no contact) and no
    input is one no real mechanism has, as a wrong unit gives. `poses` adds trajectories and quaternions."""
    params = {"links": links, "duration_s": duration_s, "self_collision": self_collision,
              "friction": friction, "contact_time_s": contact_time_s, "samples": samples,
              "poses": poses, "check_dt": check_dt}
    for k, v in (("drivers", drivers), ("gravity", gravity), ("obstacles", obstacles), ("dt_s", dt_s),
                 ("base", base), ("loop_closures", loop_closures), ("gears", gears),
                 ("springs", springs), ("loads", loads), ("coordinates", coordinates)):
        if v is not None:
            params[k] = v
    return _call("mechanism_simulate_submit", **params)


@mcp.tool()
def mechanism_flex_submit(
    links: list,
    drivers: list | None = None,
    duration_s: float = 1.0,
    settle_s: float = 0.0,
    damping_ratio: float = 0.01,
    gravity: list | None = None,
    loop_closures: list | None = None,
    gears: list | None = None,
    springs: list | None = None,
    loads: list | None = None,
    coordinates: str | None = None,
    dt_s: float | None = None,
    samples: int = 60,
) -> dict:
    """Simulate a mechanism whose links BEND: how far a robot arm's tip lags and rings after a
    move, stress in a coupler or conrod at speed, how far the motion strays from the rigid one,
    natural frequencies in a pose. Geometrically exact elastic beams in Exudyn, flat or
    spatial. Asynchronous. Needs the `mbd_flex` extra. If nothing bends enough to matter,
    mechanism_simulate_submit is faster and also does contact, stops, dry friction and CAD parts.

    Takes the links, drivers, loop_closures, gears, springs, loads, gravity and coordinates of
    mechanism_simulate_submit, unchanged. Give a link `flexible` to make it a uniform beam:
    true: a solid bar filling its box_mm, the long side along the bar; stiffness, weight and yield
    from `material`. Or an object with any of {shape 'rect'|'round', wall_mm (hollow), youngs_mpa,
    poisson, yield_mpa}, or area_mm2 + i_mm4 [two, about the short sides' directions in x, y, z order]
    + j_mm4 for any other profile that fits box_mm. com_mm, which it needs, is the bar's middle: half its
    length from the joint for a bar hinged at its end. mass_g is spread evenly; give a payload or motor as its own link, joint_type
    'fixed'. Other links stay rigid, and may be CAD handles.

    `duration_s` 0 returns only natural_frequencies and `static` [{link, deflection_mm, stress_mpa,
    safety_factor}] in the first pose, drives held, with their checks and gates. For a move from rest to rest, angle_deg [[-1, 0], [0, 0], [0.3, 90], [1, 90]]: the first and last rows
    twice, and running on past the stop gives after_stop.
    For steady running, `settle_s` leaves the first swings out of the peaks. `damping_ratio` is that
    of the lowest frequency at which the links bend (default 1 %; bolted machines 1 to 3 %) and decides how
    long it rings; springs and joints have their own `damping`.
    Links start already bent by gravity, by loads and torques on at t = 0 and by the motion's own inertia:
    give a load t_start_s, or a torque a table that starts at 0, to have it strike.

    Refuses what it does not simulate: contact, limits, dry_friction, max_force, a floating base,
    flexible CAD parts, a flexible rod moving through a guide (duration_s 0 with initial_mm takes it one
    position at a time), and a link that buckles under the loads it starts with.

    Returns {job_id, status, cache_hit}, or {ok:false, reason, install} without Exudyn.
    job_result: {natural_frequencies [{hz, link}], links [{link, peak_stress_mpa, stress_at {t_s,
    along_mm}, safety_factor, peak_deflection_mm (from `measured_from`), peak_departure_mm and
    end_departure_mm (from the rigid motion), after_stop {amplitude_mm, hz, settles_to_5pct_s}}],
    drives [{peak, rms, unit, peak_if_rigid}], joints [{peak_reaction_n, peak_bending_moment_nm}],
    closures, mobility_dof, checks, gates {elements, time_step, energy_balance, loops_closed,
    reactions, small_strain, slender, no_buckling, within_yield}, gated, series {columns, rows}, warnings}. `gated` true
    means twice the elements and half the step each moved the peaks, reactions too, under 2 %, energy balanced
    within 1 %, strain stayed under 1 % and stress under a given yield, no link was held past its buckling load and all are slender enough for
    beam theory. checks.buckling_load_fraction is how near one came. Stress is that of the plain
    section: no holes, fillets or lugs."""
    params = {"links": links, "duration_s": duration_s, "settle_s": settle_s, "damping_ratio": damping_ratio,
              "samples": samples}
    for k, v in (("drivers", drivers), ("gravity", gravity), ("dt_s", dt_s), ("loop_closures", loop_closures),
                 ("gears", gears), ("springs", springs), ("loads", loads), ("coordinates", coordinates)):
        if v is not None:
            params[k] = v
    return _call("mechanism_flex_submit", **params)


@mcp.tool()
def topology_optimize_submit(
    nelx: int | None = None,
    nely: int | None = None,
    nelz: int | None = None,
    keep_fraction: float = 0.4,
    penal: float = 3.0,
    rmin: float = 1.5,
    max_iter: int = 60,
    tol: float = 0.01,
    load: list | None = None,
    fixed_dofs: list | None = None,
    loads: list | None = None,
    fixed_nodes: list | None = None,
    keep_out: list | None = None,
    keep_in: list | None = None,
    load_cases: list | None = None,
    body: str | None = None,
    cell_mm: float | None = None,
    fixed_faces: list | None = None,
    youngs_gpa: float | None = None,
    yield_mpa: float | None = None,
    material: str | None = None,
) -> dict:
    """Stiffest layout using `keep_fraction` of the design space (SIMP, in-house). Build the
    result with topology_to_solid(job_id=...).

    A real part: `body` (the design space), `fixed_faces`=[tag], `loads`=[{"face": tag,
    "force_n": [Fx,Fy,Fz]}] (the cells behind a loaded face stay solid), optional `keep_out`/`keep_in`=[body handle], `cell_mm`
    (default ~3000 cells; about a minute), `youngs_gpa` (gives deflection_mm), `yield_mpa`, or a
    `material` that has both.

    Or a box of unit cells, E=1: 2-D `nelx`×`nely` (default 60×20), 3-D with `nelz`
    (16×8). Default: x=0 face clamped, unit load down at mid far face. Indices count from
    the lower corner, y up (leave k out in 2-D): `loads`=[[i,j,k,axis,value]],
    `fixed_nodes`=[[i,j,k]] (or [i,j,k,'x'] to hold x only), `keep_out`/`keep_in`=
    [[i0,i1,j0,j1,k0,k1]] half-open cell ranges. 2-D also takes raw `load`=[dof,value] and
    `fixed_dofs` (node i*(nely+1)+row from the top; dofs 2n, 2n+1). Real deflection there =
    compliance/(F·E·cell).

    `loads` act together; alternatives go in `load_cases`=[{"loads": [...], "weight": 1}].
    `penal` SIMP penalty, `rmin` filter radius in cells (>=1). Minimizes compliance only:
    a body's stress is compared with yield afterwards.

    Returns {job_id, status}; job_result has {density (2-D rows top to bottom; 3-D
    density[k][j][i]), mass_fraction, compliance, compliance_per_case, deflection_mm,
    max_von_mises_mpa, strength, valid_range_ok (body), iterations, converged, gray_fraction,
    warnings}."""
    params = {"keep_fraction": keep_fraction,
              "penal": penal, "rmin": rmin, "max_iter": max_iter, "tol": tol}
    for k, v in (("nelx", nelx), ("nely", nely), ("nelz", nelz), ("load", load),
                 ("fixed_dofs", fixed_dofs), ("loads", loads), ("fixed_nodes", fixed_nodes),
                 ("keep_out", keep_out), ("keep_in", keep_in), ("load_cases", load_cases),
                 ("body", body), ("cell_mm", cell_mm), ("fixed_faces", fixed_faces),
                 ("youngs_gpa", youngs_gpa), ("yield_mpa", yield_mpa), ("material", material)):
        if v is not None:
            params[k] = v
    return _call("topology_optimize_submit", **params)


@mcp.tool()
def topology_to_solid(
    density: list | None = None,
    threshold: float | None = None,
    cell_mm: float | list | None = None,
    thickness_mm: float | None = None,
    name: str | None = None,
    placement: list | None = None,
    job_id: str | None = None,
    keep_fraction: float | None = None,
) -> dict:
    """Build a solid from a topology_optimize_submit result. Pass its `job_id` (cell size,
    position on the original part and volume target come with it) or a `density` grid.

    Without `threshold` it is chosen to hold `keep_fraction` (from the job, or given); with
    neither, 0.5. `cell_mm`: number or [cx, cy, cz], default 1. A 2-D grid is extruded
    `thickness_mm` (default one cell). `placement`: [x, y, z] mm origin.

    The body is stair-stepped cells: use it for stiffness and as a guide to remodel; peak
    stress on it depends on the mesh. Returns {handle, volume (mm³), solid_cells,
    total_cells, mass_fraction, n_solids (>1 = split load path), threshold, bbox_mm,
    warnings, valid_range_ok? (the job's)}."""
    params = {}
    for k, v in (("density", density), ("threshold", threshold), ("cell_mm", cell_mm),
                 ("thickness_mm", thickness_mm), ("name", name), ("placement", placement),
                 ("job_id", job_id), ("keep_fraction", keep_fraction)):
        if v is not None:
            params[k] = v
    return _call("topology_to_solid", **params)


@mcp.tool()
def async_demo_submit(duration_s: float = 0.5, value: float = 1.0) -> dict:
    """Reference async long-solve: launch a job that runs OFF the MCP channel and
    return immediately, so a multi-minute solve never blocks the worker. (This demo
    just computes for duration_s then returns a deterministic result; a real
    FEM/CFD solve plugs into the same facility — see ankusdrive/jobs.py.) Returns
    {job_id, status, cache_hit}; poll with job_status / job_result. A re-submit with
    identical (duration_s, value) is a content-hash cache hit (no recompute)."""
    return _call("async_demo_submit", duration_s=duration_s, value=value)


# An agent has no clock: told "running", it asks again at once, and one solve cost it 40 to
# 60 turns. So a poll waits. Under a minute, because some clients drop a call after 60 s.
_JOB_WAIT_S = 45.0
_JOB_WAIT_MAX_S = 55.0


def _wait_for_job(ask, wait_s):
    """Ask for a job until it has ended or `wait_s` is up. Every ask also runs what the job
    has queued for the worker's main thread; other calls get their turn in between."""
    if not math.isfinite(wait_s):
        raise ValueError(f"wait_s must be a number of seconds, not {wait_s}")
    end = time.monotonic() + min(max(float(wait_s), 0.0), _JOB_WAIT_MAX_S)
    while True:
        r = ask()
        left = end - time.monotonic()
        if r.get("status") != "running" or left <= 0:
            return r
        time.sleep(min(0.3, left))


@mcp.tool()
def job_status(job_id: str, wait_s: float = _JOB_WAIT_S) -> dict:
    """Wait for a *_submit job. Returns, without its result, {job_id, kind, status: 'running'|'done'|
    'failed', elapsed_s, meta, error?} at its end or after wait_s (at most 55; 0 = now).
    Other calls work meanwhile."""
    return _wait_for_job(lambda: _call("job_status", job_id=job_id), wait_s)


@mcp.tool()
def job_result(job_id: str, discard: bool = False, wait_s: float = _JOB_WAIT_S) -> dict:
    """Wait as job_status does. Returns the outcome: {job_id, kind, status,
    elapsed_s, result | error}; while 'running', neither: call again. discard=True frees a
    finished job and its cache entry."""
    return _wait_for_job(lambda: _call("job_result", job_id=job_id, discard=discard), wait_s)


@mcp.tool()
def job_list() -> dict:
    """List every async job this worker session. Returns {count, jobs:[{job_id,
    kind, status, elapsed_s}]} in submit order, plus main_thread_queue:{queued, ran,
    failed, drains, pending}, for a shape optimization that looks stuck: its builds run
    between requests, so `pending` high with `drains` climbing means slow work, and
    `drains` flat that nothing is polling."""
    return _call("job_list")


# --- part recipes (issue #136, append-only registration) ----------------------

@mcp.tool()
def recipe_list() -> dict:
    """List every registered part recipe — named, parameterized, declared-input
    build templates (issue #136). Returns {schema, count, recipes} where each
    recipe maps to {doc, required, optional, emits}; the cheap directory to browse
    before picking and parameterizing a recipe with recipe_schema / recipe."""
    return _call("recipe_list")


@mcp.tool()
def recipe_schema(recipe: str) -> dict:
    """Return one recipe's declared INPUT SCHEMA — its driving parameters with
    type/unit/default/range. Returns {schema, recipe, doc, inputs:[{name, type,
    unit?, default?, min?, max?, required, choices?, doc?}], emits}. `recipe` names
    a registered recipe; an unknown name fails loudly. This is the contract a
    parametric regeneration is authored against."""
    return _call("recipe_schema", recipe=recipe)


@mcp.tool()
def recipe_validate(recipe: str, inputs: dict | None = None) -> dict:
    """Validate a recipe reference {recipe, inputs} WITHOUT building it — the cheap
    front door (mirrors validate_manifest). Catches an unknown recipe, a missing
    required input, and a wrong-typed / out-of-range / bad-unit / unknown input.
    Returns {ok, problems} — ok is True iff problems is empty. Run before building
    or merging to reject a malformed parameterization before geometry is spent."""
    return _call("recipe_validate", recipe=recipe, inputs=inputs or {})


@mcp.tool()
def recipe(recipe: str, inputs: dict | None = None) -> dict:
    """Build a registered part recipe into the active document (issue #136):
    "regenerate with new parameters" = "re-run the recipe." Validates {recipe,
    inputs} against the declared schema (typed units + ranges) at the door, then
    runs the deterministic build — geometry + publish_interface + declare_intent.
    Returns {recipe, schema, inputs, handle, name, interfaces, intent, part}."""
    return _call("recipe", recipe=recipe, inputs=inputs or {})
# --- item model + part numbering (issue #140, C1) — append-only exposure ------

@mcp.tool()
def items_validate(registry: str) -> dict:
    """Validate an items.json registry (the PLM item/document/file split, #140 C1).
    Checks the schema stamp ("ankusdrive.items/1"), each item record's shape, that
    part numbers are unique, and the held reserved rev/lifecycle fields. An item is
    the logical part (part_number + rev + lifecycle + metadata), distinct from its
    file artifact(s); part numbers are non-significant + sequential, with meaning in
    queryable metadata.

    registry: path to the items.json sidecar.

    Returns {ok, problems, schema, count} — ok is True iff problems is empty."""
    return _call("items_validate", registry=registry)


@mcp.tool()
def items_resolve(registry: str, item: str) -> dict:
    """Resolve an item-reference (an item id) to its artifact file(s) against an
    items.json registry — identity, not a bare path, so renaming/moving a file
    updates the item's files[] without breaking references. Returns {ok, files}, or
    {ok:false, problems} on a dangling reference (an unknown item id)."""
    return _call("items_resolve", registry=registry, item=item)


@mcp.tool()
def items_new(registry: str, item: str, files: list | None = None,
              metadata: dict | None = None) -> dict:
    """Allocate a non-significant sequential part number and register a new item in
    an items.json sidecar (created if absent), writing it back. The reserved rev /
    lifecycle fields are seeded with held defaults (the #141 state machine, not C1).

    registry: path to the items.json sidecar (created if it does not exist).
    item: the new item's stable logical id (what manifests reference).
    files: optional list of artifact paths the item maps to.
    metadata: optional free-form, queryable attributes (where "meaning" lives).

    Returns {part_number, item, registry}."""
    return _call("items_new", registry=registry, item=item,
                 files=files, metadata=metadata)


@mcp.tool()
def items_check_manifest(manifest: str, registry: str) -> dict:
    """Reference-integrity guard (#140 C1): check every item-reference in a manifest
    ({"item":"<id>"} on a component/instance) resolves against an items.json
    registry. Returns {ok, problems} — a dangling item-ref is caught before a
    merge, removing the "a part is its filename" fragility."""
    return _call("items_check_manifest", manifest=manifest, registry=registry)
# --- feature templates (issue #139, B2) — append-only exposure ----------------

@mcp.tool()
def get_interface(handle: str, name: str) -> dict:
    """Read back a single published interface FRAME by name from a component
    (issue #139). The reference-by-name primitive feature templates ride on: an
    unpublished name fails loudly. Returns {handle, name, frame}."""
    return _call("get_interface", handle=handle, name=name)


@mcp.tool()
def feature_list() -> dict:
    """List every registered FEATURE TEMPLATE — the PowerCopy/UDF analog of a part
    recipe: a reusable feature with declared reference-geometry inputs (a frame, an
    f_/e_ tag, an axis) plus scalar parameters, stamped onto a host by name (issue
    #139). Returns {schema, count, templates} where each maps to {doc, refs,
    required, optional, emits}; the directory to browse before picking one with
    feature_schema / feature_instantiate."""
    return _call("feature_list")


@mcp.tool()
def feature_schema(template: str) -> dict:
    """Return one feature template's declared REF+INPUT SCHEMA — its reference
    geometry (name/kind) and its scalar parameters (type/unit/default/range).
    Returns {schema, template, doc, refs:[{name, kind, required, doc?}],
    inputs:[{name, type, unit?, default?, min?, max?, required, choices?, doc?}],
    emits}. An unknown name fails loudly."""
    return _call("feature_schema", template=template)


@mcp.tool()
def feature_validate(template: str, refs: dict | None = None,
                     inputs: dict | None = None) -> dict:
    """Validate a feature instantiation {template, refs, inputs} WITHOUT building it
    — the cheap structural front door (mirrors recipe_validate). Catches an unknown
    template, an unknown/missing required reference, a malformed reference value,
    and every scalar-input failure (missing required, out of range, wrong type, bad
    unit, unknown key). A tag that doesn't resolve against real geometry is caught
    at feature_instantiate time. Returns {ok, problems}."""
    return _call("feature_validate", template=template, refs=refs or {},
                 inputs=inputs or {})


@mcp.tool()
def feature_instantiate(template: str, host: str, refs: dict | None = None,
                        inputs: dict | None = None) -> dict:
    """Stamp a registered FEATURE TEMPLATE onto a host body at reference geometry
    supplied BY NAME (PowerCopy/UDF, issue #139) — e.g. a mounting_boss onto a
    published seat frame, or a bolt_pattern onto an f_ face tag. Validates {refs,
    inputs} at the door, resolves each reference against the host's CURRENT
    geometry (an f_ tag / interface name that doesn't resolve fails loudly), then
    runs the deterministic build — geometry + publish_interface + declare_intent.

    template: registered template name (feature_list to browse).
    host: the handle of the body to stamp onto.
    refs: reference inputs by name — an interface name, an f_/e_ tag, or a literal
        {origin, z_axis?, x_axis?} frame, per the template's declared ref kinds.
    inputs: scalar parameters (typed + unit-bearing + range-checked).

    Returns {template, schema, host, refs, inputs, handle, name, interfaces,
    intent}."""
    return _call("feature_instantiate", template=template, host=host,
                 refs=refs or {}, inputs=inputs or {})


# --- design tables / variant families (issue #138, B1, append-only) -----------

@mcp.tool()
def family_validate(table: str) -> dict:
    """Validate a variant-family design table (issue #138, B1) — a row x column
    table where row = a variant (keyed by a size designator) and column = a recipe
    parameter / feature-flag / material. Loads CSV or JSON and checks the recipe,
    mode, key column, duplicate/missing size keys, and every per-row recipe-door
    value; each problem names the row+column. Returns {ok, problems}.

    table: path to the family table (.csv or .json)."""
    return _call("family_validate", table=table)


@mcp.tool()
def family_materialize(table: str, registry: str | None = None,
                       mode: str | None = None) -> dict:
    """Materialize a whole variant family from ONE design table (issue #138, B1) —
    "make all the gears" becomes a table, not a loop. For each row, in table order,
    builds the part with its recipe (A1, #136) and allocates one item + one
    sequential part number (C1, #140). Subsumes standard-part catalogs: a bearing
    catalog is a family table keyed by designation, sourced from the ISO corpus.

    Two modes (both supported): "instances" (each variant its own released file +
    part number) and "configurations" (variants share one artifact). Builds into the
    active document. Returns {schema, family, recipe, mode, key, count, rows,
    registry}.

    table:    path to the family table (.csv or .json).
    registry: optional items.json path (created if absent, written back).
    mode:     optional override of the table's mode (instances|configurations)."""
    return _call("family_materialize", table=table, registry=registry, mode=mode)
# --- Liskov-substitutability gate (issue #147, T1; §7.1) — append-only exposure -

@mcp.tool()
def substitutability_check(manifest: str, slot: str, variant: dict,
                           verify_baseline: bool = True) -> dict:
    """Liskov-substitutability gate — Form/Fit/Function as code (§7.1, #147). Take
    an assembly that gates green with variant A in a slot, swap in variant B (a
    different family row, or any part claiming the same interface), and re-run
    merge_assembly + all the gates. Still green ⇒ B is interchangeable with A — by
    construction a compatible (MINOR/PATCH) change ⇒ revise the existing part
    number; a gate now fails ⇒ the swap broke Form/Fit/Function ⇒ a new part
    number. Purely deterministic (no API, no judgment); the substitutability test
    #138 (B1 families) and #146 (the interface registry) call.

    manifest: path to a manifest that gates green with variant A in `slot`.
    slot: the component id to swap (variant A → variant B).
    variant: the replacement component spec — a dict with exactly one of
      file/manifest/library (the same one-source rule merge_assembly enforces).
    verify_baseline: re-merge the base assembly first and require it green so the
      premise is honest (default True).

    Function, not just Form and Fit (#261): if the swapped-in variant declares a
    PERFORMANCE contract (#226), it is part of the comparison. A contract measured as
    NOT met breaks the `performance` gate like any other. A contract with NO recorded
    verdict yields a THIRD answer — `substitutable: null`, verdict
    'performance_unproven' — because an unverified spec is not a passed spec, and
    handing an unproven part an existing part number is the silent pass #226 prevents.

    Returns {schema, slot, variant, baseline_ok, swap_ok, substitutable (True | False |
    null), verdict ('substitutable' | 'not_substitutable' | 'baseline_not_green' |
    'performance_unproven'), broken_gates (the NAMED gate(s) the swap broke), broken
    (gate→violations), classification (compatibility/semver/decision), performance?
    (only when a component declares a contract), undecided? (what has no verdict), reports}."""
    return _call("substitutability_check", manifest=manifest, slot=slot,
                 variant=variant, verify_baseline=verify_baseline)
# --- revision + lifecycle state machine + F3 predicate (issue #141, C2) --------
# Append-only exposure of ankusdrive/lifecycle.py (built on the C1 item model).

@mcp.tool()
def lifecycle_editable(registry: str, item: str) -> dict:
    """The cheap "is this editable?" check a builder runs before writing (#141 C2).
    An item is editable only in lifecycle state in_work; in_review, released and
    obsolete are frozen (released = immutable, the API-stability guarantee).

    registry: path to the items.json sidecar.
    item: the item id to check.

    Returns {ok, editable, state}."""
    return _call("lifecycle_editable", registry=registry, item=item)


@mcp.tool()
def lifecycle_transition(registry: str, item: str, to: str,
                         actor: str | None = None, note: str | None = None) -> dict:
    """Move an item through the lifecycle state machine
    in_work -> in_review -> released -> obsolete, guarded by a transition table
    (#141 C2). An illegal edge (e.g. skipping review, or re-opening a released item
    in place) is rejected loudly; releasing stamps the item's first revision and
    freezes it.

    registry: path to the items.json sidecar (written back on success).
    item: the item id to transition.
    to: the target lifecycle state.
    actor / note: optional provenance recorded in the item's transition log.

    Returns {ok, state, rev}, or {ok:false, problems} on an illegal transition."""
    return _call("lifecycle_transition", registry=registry, item=item, to=to,
                 actor=actor, note=note)


@mcp.tool()
def lifecycle_classify_change(before: dict, after: dict,
                              extra_f3: dict | None = None) -> dict:
    """The deterministic Form/Fit/Function predicate (#141 C2): compare an item's
    before/after attributes and decide rename-vs-revise. A change touching a
    Form/Fit/Function (public, interface-defining) attribute breaks
    interchangeability => "new_part_number" (allocate a new number); a change to
    only internal/hidden attributes is interchangeable => "revise" (bump the
    revision, same part number).

    before / after: attribute objects (the item's interface-defining + internal
        attributes, before and after the proposed change).
    extra_f3: optional map of extra attribute name -> F3 leg ("form"/"fit"/
        "function") for domain-specific interface attributes.

    Returns the verdict {disposition, f3, changed, f3_changed, categories,
    reason} where disposition is "revise" / "new_part_number" / "noop"."""
    return _call("lifecycle_classify_change", before=before, after=after,
                 extra_f3=extra_f3)


@mcp.tool()
def lifecycle_apply_change(registry: str, item: str, after: dict,
                           new_item: str | None = None,
                           extra_f3: dict | None = None,
                           actor: str | None = None, note: str | None = None) -> dict:
    """Apply a change to a RELEASED item, dispatching on the F3 predicate (#141 C2)
    — the sanctioned way to change a frozen part. An F3-preserving change opens a
    new revision on the SAME part number (rev A->B, back to in_work); an
    F3-breaking change allocates a NEW part number as a new item (new_item
    required) carrying a `supersedes` back-link, leaving the released item
    untouched.

    registry: path to the items.json sidecar (written back on success).
    item: the released item id being changed.
    after: the proposed new metadata (attribute object).
    new_item: id for the new item when the change is F3-breaking.
    extra_f3 / actor / note: optional, as in lifecycle_classify_change /
        lifecycle_transition.

    Returns {ok, disposition, item, part_number, rev, ...}, or {ok:false,
    problems} (e.g. the item is not released, or an F3-break lacks new_item)."""
    return _call("lifecycle_apply_change", registry=registry, item=item,
                 after=after, new_item=new_item, extra_f3=extra_f3,
                 actor=actor, note=note)


# --- project / workspace container (issue #143, D1) — append-only exposure ----

@mcp.tool()
def scaffold_project(base_dir: str, name: str, components: dict | None = None,
                     instances: list | None = None,
                     shared_parameters: dict | None = None,
                     master: str | None = None, items: dict | None = None) -> dict:
    """Lay out a well-formed project in one call (issue #143 / D1) — promote the
    MULTI_AGENT.md §3/§7 directory convention to a primitive. Creates the convention
    directories (components/, .dp_lib/), an item registry (items.json, #140), a seed
    assembly manifest from the supplied components/instances, and the project.json
    container that ties them together. The result loads clean and merge_assembly
    consumes it unchanged once its components resolve.

    base_dir: the project root directory (created if absent).
    name: the project id (naming-convention checked).
    components/instances/shared_parameters: the assembly manifest content.
    master: optional component id to record as the master/skeleton single-source-of-
        truth slot (the lean interface-geometry skeleton children mate against).
    items: optional {item_id: {files?, metadata?}} to seed the item registry with.

    Returns the layout {project_file, manifest, registry, components_dir, lib_dir,
    lockfile, master, dirs}."""
    return _call("scaffold_project", base_dir=base_dir, name=name,
                 components=components, instances=instances,
                 shared_parameters=shared_parameters, master=master, items=items)


@mcp.tool()
def project_validate(project: str) -> dict:
    """Validate a project.json container (issue #143 / D1): the schema stamp
    ("ankusdrive.project/1"), the naming convention on the project name, the
    conventional path fields, and — relative to the project directory — that the
    referenced manifest + item registry exist, the components directory is present,
    and a named master/skeleton is a real component of the assembly manifest.

    project: path to the project.json container.

    Returns {ok, problems, schema, name} — ok is True iff problems is empty."""
    return _call("project_validate", project=project)


@mcp.tool()
def project_check_references(project: str) -> dict:
    """Reference-integrity guard (issue #143 / D1) — catch a broken cross-file
    reference *before* a merge (the chronic PDM failure mode). Loads a project's
    assembly manifest + item registry and checks every reference resolves: a moved /
    renamed / missing component file, a dangling item-ref (an unknown id, or a
    resolved file missing on disk), an instance naming an unknown component, and
    naming-convention violations.

    project: path to the project.json container.

    Returns {ok, problems} — ok is True iff every reference is live, so a broken
    reference is reported here instead of as a cryptic merge failure."""
    return _call("project_check_references", project=project)


@mcp.tool()
def project_resolve_manifest(project: str, out: str | None = None) -> dict:
    """Resolve a project's item-ref components to file components and write a merge-
    ready manifest (issue #143 / D1, the deferred #140 seam). Each component naming an
    `item` (items.json identity, not a bare path) is lowered to a `{file}` component
    with the CAD artifact resolved from the registry, so merge_assembly consumes the
    result unchanged — renaming/moving a file updates the item's files[] in one place
    without breaking any reference.

    project: path to the project.json container.
    out: output manifest path (defaults to <manifest>.resolved.json next to it).

    Returns {path, lowered} — the written path and the lowered manifest object; a
    dangling item-ref fails loudly."""
    return _call("project_resolve_manifest", project=project, out=out)


# --- change orders + where-used impact + baselines (issue #142, C3) ------------
# Append-only exposure of ankusdrive/change.py — the change-control layer over the
# C1 item model (#140) + C2 lifecycle (#141) + the §9 lockfile dependency graph.

@mcp.tool()
def where_used(lockfile: str, item: str, direct: bool = False) -> dict:
    """Where-used / impact analysis (issue #142, C3; MULTI_AGENT.md §9): traverse the
    lockfile `depends_on` graph and report every parent that CONSUMES an item — the
    blast radius, so exactly those parents re-dispatch when the item changes. The
    lockfile records edges consumer -> consumed (lid depends_on housing); where-used
    is the reverse reachability of the item (everything that reaches it).

    lockfile: path to the lockfile (the JSON assembly_lock wrote).
    item: the item / component id to query.
    direct: if true, also surface only the immediate mates separately.

    Returns {item, where_used (the full transitive blast radius), direct (the §9
    immediate-neighbour layer)} — an unknown item fails loudly, never a silent empty
    set."""
    return _call("where_used", lockfile=lockfile, item=item, direct=direct)


@mcp.tool()
def change_impact(lockfile: str, changed: list) -> dict:
    """The where-used impact report for a set of changed items over a lockfile graph
    (issue #142, C3) — surfaces the §9 `stale` set as an item-level impact report
    BEFORE a change is committed.

    lockfile: path to the lockfile (the §9 dependency graph).
    changed: the list of changed item / component ids (an ECO's affected set).

    Returns {changed, stale (the §9 immediate re-dispatch consumers), where_used
    (the full transitive blast radius), ok (true iff nothing is impacted)}."""
    return _call("change_impact", lockfile=lockfile, changed=changed)


@mcp.tool()
def eco_validate(eco: dict) -> dict:
    """Validate an ECO (engineering change order) record (issue #142, C3) — the cheap
    front door. Checks the schema stamp, a non-empty id + affected item set, a present
    disposition, and an effectivity carrying exactly one of date|serial|revision.

    eco: the ECO object.

    Returns {ok, problems} — ok is True iff problems is empty."""
    return _call("eco_validate", eco=eco)


@mcp.tool()
def eco_create(id: str, affected: list, disposition: str, effectivity: dict,
               title: str | None = None, interface_change: bool = False,
               note: str | None = None, lockfile: str | None = None,
               out: str | None = None) -> dict:
    """Build an ECO change-order record (issue #142, C3) — turn a change into a
    *record*, not a silent mutation (the diff IS the change order, mapping onto a git
    commit/PR). Optionally compute its where-used impact over a lockfile in the same
    call, so the blast radius travels with the record.

    id: the ECO id (e.g. "ECO-0001").
    affected: the list of changed item / component ids.
    disposition: the change disposition (use_as_is | rework | scrap | revise | ...).
    effectivity: a dict with exactly one of date|serial|revision (when it takes
        effect).
    title / note: optional human description recorded on the record.
    interface_change: true if a published interface moved (the §9 stale trigger).
    lockfile: optional path — when given, the result embeds an `impact` report.
    out: optional path — write the git-diffable ECO sidecar there.

    Returns the ECO object (with `impact` when a lockfile is supplied); a malformed
    ECO fails loudly."""
    return _call("eco_create", id=id, affected=affected, disposition=disposition,
                 effectivity=effectivity, title=title,
                 interface_change=interface_change, note=note,
                 lockfile=lockfile, out=out)


@mcp.tool()
def baseline_create(label: str, registry: str, items: list | None = None,
                    base_dir: str | None = None, note: str | None = None,
                    out: str | None = None) -> dict:
    """Pin a labeled, immutable BASELINE (issue #142, C3) — a {item: revision + content
    fingerprint} snapshot over an items.json registry (a git-tag / lockfile over the
    item graph) for reproducible rebuilds. The fingerprint pins the artifact BYTES, so
    a rebuild is verifiable byte-for-byte.

    label: the baseline label (e.g. "v1.0").
    registry: path to the items.json sidecar.
    items: optional subset of item ids to pin (default: every item).
    base_dir: artifact root for fingerprinting (defaults to the registry's directory).
    note: optional description.
    out: optional path — write the git-diffable baseline sidecar there.

    Returns the baseline object. Deterministic: same state -> identical bytes."""
    return _call("baseline_create", label=label, registry=registry, items=items,
                 base_dir=base_dir, note=note, out=out)


@mcp.tool()
def baseline_verify(baseline: str, registry: str,
                    base_dir: str | None = None) -> dict:
    """Verify a rebuild against a pinned baseline (issue #142, C3) — the reproducible-
    rebuild gate. Re-resolves every pinned item from the current registry + artifacts
    and checks it still matches the pinned rev AND content fingerprint; a drifted input
    (changed bytes, a bumped rev, a vanished item) is caught, never silently accepted.

    baseline: path to the baseline sidecar.
    registry: path to the current items.json sidecar.
    base_dir: artifact root for fingerprinting (defaults to the registry's directory).

    Returns {ok, label, drifted (item/field/expected/actual), missing} — ok is True
    iff the rebuild reproduces the baseline exactly."""
    return _call("baseline_verify", baseline=baseline, registry=registry,
                 base_dir=base_dir)


# --- release packages (issue #233, production-readiness epic #229) -----------

@mcp.tool()
def release_package(registry: str, item: str, out_dir: str,
                    kinds: list | None = None, draft: bool = False,
                    rfq: bool = False, eco: str | None = None,
                    pages: list | None = None, handle: str | None = None,
                    object: str | None = None, process: str = "auto",
                    density: float | None = None, recursive: bool = True,
                    quantity_breaks: list | None = None,
                    cost_process: str = "cnc",
                    material: str | None = None) -> dict:
    """Produce the vendor/RFQ deliverable bundle for one item at one revision —
    STEP + drawings + BOM + inspection package + a checksummed manifest — gated by
    the item's lifecycle state and stamped with its ECO.

    Every piece of this exists as its own tool. What this adds is the guarantee
    that ties them together: the STEP, the PDF, the BOM and the title block all
    describe the SAME revision of the SAME item. That is the whole point of a
    release, and it is enforced BEFORE a single file is written:

      * the item must be in a releasable lifecycle state (`released`), or `draft`
        must be set — which watermarks EVERY artifact PRELIMINARY (burned into the
        drawing, and carried as a format-legal comment in the STEP header, the DXF
        and the CSVs). An `obsolete` item is refused in both modes.
      * `drawing_gate` must pass for every included page — with require_ballooned
        when the inspection kind is requested.
      * the title block's part number / revision / material must MATCH the items
        registry. A mismatch is a FAILURE carrying expected-vs-actual, never a
        silent fix: quietly rewriting the print would destroy the only independent
        check that it and the model describe the same thing.

    A refused release writes NOTHING — no half-populated directory a build script
    could mistake for a package. A passing one is staged beside out_dir, verified
    against its manifest there, and only then published (manifest last), so a
    failed verification or a crash leaves out_dir as it was. An out_dir that already
    holds files the new manifest would not list (an earlier revision's, a dropped
    kind's) is refused with `unlisted_files`: release into a new or empty directory.

    registry / item: the items.json sidecar and the item id being released.
    out_dir: where the bundle is written (created if absent).
    kinds: any of "step", "drawing_pdf", "drawing_svg", "drawing_dxf", "bom_csv",
        "inspection", "manifest_json". Default step/drawing_pdf/drawing_dxf/
        bom_csv/manifest_json. `manifest_json` is always added; `inspection`
        (ballooned print + plan + blank AS9102 form) implies a drawing kind.
    draft: cut a PRELIMINARY package from an unreleased item.
    rfq: the quote flavour — adds quantity breaks and the cost_estimate rollup as a
        quote-COMPARISON baseline (fidelity "correlation", band_pct 100 — trust the
        ratios, not the dollars) and drops internal-only artifacts (the inspection
        package, which states your acceptance criteria).
    eco: the change order this release is cut under; defaults to the item's
        metadata.eco. Stamped into the manifest AND the title block's REV cell —
        in the live document, unsaved; `document_changes` lists each stamp, and
        save_document persists them.
    pages: page handles/names/labels (default: every page in the document).
    handle / object: the geometry to export (default: the first page's main view
        source — literally the solid the drawing dimensions).
    process: drawing_gate process ("auto" | "prismatic" | "turned").
    density / recursive: BOM options, as in bom_extract.
    quantity_breaks / cost_process / material: RFQ pricing inputs (default
    [1, 10, 100], "cnc", and the item's declared material).

    Determinism: the same item at the same revision produces a BYTE-IDENTICAL
    package. The exporters' wall-clock header stamps (the STEP FILE_NAME timestamp
    above all) are scrubbed to a fixed epoch, so a re-released package is diffable
    by checksum.

    Returns {ok, dir, item, part_number, rev, lifecycle, eco, material, draft,
    watermark, flavor, kinds, dropped_kinds, implied_kinds, pages,
    files:[{name, kind, bytes, blake2b}], manifest, manifest_path, committed,
    verify:{ok, checked, missing, mismatched, unlisted},
    document_changes:[{document, page, field, before, after, saved}], problems}.
    ok is True only when the gate passed AND the written package verified;
    ok=False with committed=False means out_dir was not touched. Each problem
    carries {code, where, field, expected, actual, reason}."""
    params: dict = {"registry": registry, "item": item, "out_dir": out_dir,
                    "draft": draft, "rfq": rfq, "process": process,
                    "recursive": recursive, "cost_process": cost_process}
    for k, v in (("kinds", kinds), ("eco", eco), ("pages", pages),
                 ("handle", handle), ("object", object), ("density", density),
                 ("quantity_breaks", quantity_breaks), ("material", material)):
        if v is not None:
            params[k] = v
    return _call("release_package", **params)
# --- sheet metal (issue #230) -------------------------------------------------


@mcp.tool()
def sheet_base(thickness_mm: float, profile: list | None = None,
               sketch: str | None = None, material: str | None = None,
               name: str = "SheetBase") -> dict:
    """Start a sheet-metal part: the base flange, a closed straight-sided profile
    extruded to `thickness_mm`. Everything else (flanges, tabs, hems, the flat
    pattern, the DXF) hangs off the handle this returns.

    profile: [[x, y], ...] in the XY plane, implicitly closed.
    sketch: alternatively a handle to a closed, planar, straight-sided sketch — on
        any plane. Arcs are REJECTED rather than silently faceted, because a
        faceted flat pattern is a wrong flat pattern.
    material: any Materials-DB name (e.g. "Steel-A36", "AL6061-T6", "SS304"); it
        selects the K-factor and minimum-bend-radius corpus rows.

    IMPORTANT — the profile is the flat face TANGENT TO TANGENT, not the outside
    dimension. Bends grow OUTWARD from the profile boundary, exactly as a base
    flange behaves in any sheet-metal CAD, so a U-channel of 100 mm outside width
    with R = t = 2 starts from a 92 mm profile.

    The bend model lives alongside the handle for the life of the worker session,
    like every other handle: unfolding is a property of the FEATURE TREE, not of the
    fused solid, so a part reopened from disk in a new session is a solid rather
    than a sheet part. Cutting one (boolean_op cut, e.g. to drill it) keeps it a
    sheet part; fusing arbitrary material onto it does not.

    Returns {handle, name, volume, thickness_mm, material, profile, area_mm2}."""
    params: dict = {"thickness_mm": thickness_mm, "name": name}
    for key, value in (("profile", profile), ("sketch", sketch),
                       ("material", material)):
        if value is not None:
            params[key] = value
    return _call("sheet_base", **params)


@mcp.tool()
def sheet_flange(handle: str, edge: str, length_mm: float, angle_deg: float = 90.0,
                 inner_radius_mm: float | None = None, direction: str = "up",
                 length_from: str = "outer", width_mm: float | None = None,
                 offset_mm: float = 0.0, k_factor: float | None = None,
                 feature_name: str | None = None, name: str = "SheetFlange") -> dict:
    """Bend a flange off a free edge of a sheet part.

    edge: a stable e_* tag from list_edges (or 'EdgeN'/int) on a STRAIGHT free edge
        of a flat region — a bend line is the intersection of two planes, so an arc
        cannot carry one and is rejected.
    angle_deg: the bend angle, i.e. the deviation from flat, so 90 is a right-angle
        flange. Must be in (0, 180].
    inner_radius_mm: inside bend radius; defaults to the material thickness.
    direction: 'up' (toward the region's outward normal) or 'down'.
    length_from: what `length_mm` measures — the number most often misread on a
        sheet drawing. 'outer' (default) to the outside virtual apex, which is what
        a drawing dimension normally means; 'inner' to the inside apex; 'tangent'
        for the straight leg past the end of the bend.
    width_mm / offset_mm: narrow the flange to part of the picked edge.
    k_factor: pins K for THIS bend only. Leave it unset and the choice defers to
        sheet_unfold — the folded solid does not depend on K at all, only the flat
        pattern does.

    Consumes the input handle (it is hidden, having become part of the result).

    Returns {handle, name, feature, kind, volume, angle_deg, inner_radius_mm,
    leg_tangent_mm, length_from, direction, span_mm, thickness_mm}."""
    params: dict = {"handle": handle, "edge": edge, "length_mm": length_mm,
                    "angle_deg": angle_deg, "direction": direction,
                    "length_from": length_from, "offset_mm": offset_mm,
                    "name": name}
    for key, value in (("inner_radius_mm", inner_radius_mm), ("width_mm", width_mm),
                       ("k_factor", k_factor), ("feature_name", feature_name)):
        if value is not None:
            params[key] = value
    return _call("sheet_flange", **params)


@mcp.tool()
def sheet_tab(handle: str, edge: str, length_mm: float,
              width_mm: float | None = None, offset_mm: float = 0.0,
              feature_name: str | None = None, name: str = "SheetTab") -> dict:
    """Extend a sheet part with a coplanar tab — a flat ear off a free edge with no
    bend at all (a mounting lug, a weld tab, a snap-off).

    Mechanically it is a zero-angle flange and shares that code path exactly:
    `length_mm` is how far the tab reaches past the edge, `width_mm`/`offset_mm`
    place it along the edge (default: the whole edge). It adds no bend to the bend
    report and no bend line to the DXF, but it does grow the flat pattern.

    Returns the same dict sheet_flange does (angle_deg 0, inner_radius_mm 0)."""
    params: dict = {"handle": handle, "edge": edge, "length_mm": length_mm,
                    "offset_mm": offset_mm, "name": name}
    for key, value in (("width_mm", width_mm), ("feature_name", feature_name)):
        if value is not None:
            params[key] = value
    return _call("sheet_tab", **params)


@mcp.tool()
def sheet_hem(handle: str, edge: str, length_mm: float, kind: str = "closed",
              radius_mm: float | None = None, gap_mm: float | None = None,
              direction: str = "up", width_mm: float | None = None,
              offset_mm: float = 0.0, feature_name: str | None = None,
              name: str = "SheetHem") -> dict:
    """Fold a hem back on itself — the 180-degree return that stiffens a free edge
    and buries the sharp cut line so the part is safe to handle.

    kind: 'closed' (inside radius t/2, gap t) or 'open' (radius t, gap 2t).
    radius_mm / gap_mm: override the style directly; the gap between the returned
        leg and the parent is exactly 2R, so gap wins as radius = gap/2.

    length_mm is ALWAYS the return leg measured from the end of the bend: a
    180-degree bend has no virtual apex to dimension to — the outside surfaces are
    parallel and never meet — so an 'outer' dimension would be infinite. For the
    same reason a hem reports a bend allowance but no bend deduction, and
    sheet_check screens it as a two-hit hem (bend, then flatten in a hemming die)
    exempt from the air-bend radius and flange rules. A teardrop hem wraps past 180
    degrees and is out of scope.

    Returns the same dict sheet_flange does, plus {hem_kind, gap_mm}."""
    params: dict = {"handle": handle, "edge": edge, "length_mm": length_mm,
                    "kind": kind, "direction": direction, "offset_mm": offset_mm,
                    "name": name}
    for key, value in (("radius_mm", radius_mm), ("gap_mm", gap_mm),
                       ("width_mm", width_mm), ("feature_name", feature_name)):
        if value is not None:
            params[key] = value
    return _call("sheet_hem", **params)


@mcp.tool()
def sheet_unfold(handle: str, k_factor: float | None = None,
                 bend_table: list | None = None, build: bool = True,
                 origin: list | None = None, name: str = "SheetFlat",
                 material: str | None = None,
                 thickness_mm: float | None = None) -> dict:
    """Develop a sheet part into its flat pattern — the blank the part is cut from —
    and report every bend.

    For a part built with sheet_base and friends the flat pattern is derived from
    the bend tree, so it is exact rather than fitted: each bend contributes its
    bend allowance BA = angle·(R + K·t), the arc length of the neutral fibre.

    ANY OTHER single solid — an opened FreeCAD SheetMetal-addon body, an imported
    STEP bracket — is developed from the solid itself (source=
    'recovered_from_solid'): one skin is walked plane-bend-plane and unbent by rigid
    motions, so real cut-outs, slots and mitres survive (non-circular ones in
    `cutouts`). The addon's stored thickness / K-factor are read off the document
    without the addon and compared in `declared`. `volume_gate` is the independent
    check: at K=0.5 unfolding conserves volume, so the flat must hold the solid's
    material — a missed flange or a formed feature fails it and ok=False.
    material / thickness_mm apply to such parts only (thickness is measured when
    omitted); bend_table and sheet_refold do not.

    k_factor: pins K for every bend.
    bend_table: a shop's own measured rows [{thickness_mm, inner_radius_mm,
        angle_deg, allowance_mm | deduction_mm}] — a matching row OUTRANKS the
        chart, because the shop's press is the ground truth for the shop's press.
    Without either, K comes from a press-brake corpus keyed by material and r/t.
    WHICHEVER IT IS, IT IS ECHOED BACK per bend as k_factor + k_source: a flat
    length whose K you cannot see is a number you cannot check.

    build: also create the flat blank as a real solid (holes included) at `origin`
        in the XY plane, so it can be measured, exported or nested.

    Fidelity: 'exact' only when EVERY bend's K was supplied or table-derived — BA
    given K is pure arithmetic. One corpus-defaulted bend makes the development a
    'correlation' with band_pct, and `developed_band_mm` gives the resulting
    millimetre spread of the blank across that K band.

    Returns {ok, handle?, name?, volume?, outline, holes, bend_lines, bends,
    regions, flat_size, flat_bbox, flat_area_mm2, blank_area_mm2,
    blank_volume_mm3, thickness, material, fidelity, band_pct, developed_band_mm,
    warnings} — `regions` being each flat region's polygon, which is what lets the
    whole report be handed straight back to sheet_refold. Each
    bend row carries angle_deg, direction, inner_radius_mm, leg_tangent_mm,
    outer_length_mm, bend_allowance_mm, bend_deduction_mm, outside_setback_mm,
    k_factor, k_source, and the bend_line / tangent_start / tangent_end segments in
    flat coordinates. ok=False means the blank cannot be cut as drawn — two feature
    footprints overlap — with `warnings` naming which."""
    params: dict = {"handle": handle, "build": build, "name": name}
    for key, value in (("k_factor", k_factor), ("bend_table", bend_table),
                       ("origin", origin), ("material", material),
                       ("thickness_mm", thickness_mm)):
        if value is not None:
            params[key] = value
    return _call("sheet_unfold", **params)


@mcp.tool()
def sheet_refold(handle: str | None = None, flat: dict | None = None,
                 compare: str | None = None, k_factor: float | None = None,
                 bend_table: list | None = None, volume_tol_pct: float = 0.1,
                 bbox_tol_mm: float = 0.01, name: str = "SheetRefold") -> dict:
    """Fold a flat pattern back up and check it reproduces the part — the other half
    of the unfold gate.

    This does NOT replay the feature model. It reads the flat pattern back: each leg
    length is measured off the flat outline, walking outward from the bend's
    attachment past its reported bend allowance to the far edge of that region. So a
    wrong allowance, angle or bend direction lands the refolded solid somewhere the
    original is not, and this reports the disagreement instead of hiding it.

    handle: a sheet part to unfold and then refold.
    flat: alternatively a sheet_unfold report, to refold a development produced
        elsewhere (or a deliberately corrupted one, to prove the check bites).
    compare: the handle to check against; defaults to `handle`, and is skipped when
        only `flat` is given.
    volume_tol_pct / bbox_tol_mm: agreement tolerances.

    Note the round trip that is meaningful and the one that is not: refold-vs-folded
    must match, but flat-vs-folded VOLUME must not, and does not. Bending preserves
    neutral-fibre length, not material volume — a bend sector's true volume is
    angle·t·(R + t/2)·w while its flat footprint is angle·(R + K·t)·t·w, and those
    agree only at K = 0.5.

    Returns {handle, name, volume_mm3, bbox, bends, compare?} where compare is
    {handle, matches, volume_mm3, volume_error_pct, bbox_max_error_mm, tolerance}."""
    params: dict = {"volume_tol_pct": volume_tol_pct, "bbox_tol_mm": bbox_tol_mm,
                    "name": name}
    for key, value in (("handle", handle), ("flat", flat), ("compare", compare),
                       ("k_factor", k_factor), ("bend_table", bend_table)):
        if value is not None:
            params[key] = value
    return _call("sheet_refold", **params)


@mcp.tool()
def sheet_flat_export(handle: str, path: str, k_factor: float | None = None,
                      bend_table: list | None = None,
                      material: str | None = None,
                      thickness_mm: float | None = None) -> dict:
    """Write the flat pattern as a LAYERED DXF — the file a laser, punch or
    press-brake shop actually quotes and cuts from. This is the deliverable the
    whole sheet-metal family exists to produce.

    Three layers, because a flat pattern without them is not a shop deliverable:
    CUT carries the closed outer profile and every hole; BEND_UP and BEND_DOWN carry
    one centreline per bend, so the operator reads the fold direction off the print
    rather than inferring it. DXF R12 ASCII in millimetres, written directly rather
    than through TechDraw — a flat pattern is not a drawing view and does not want a
    sheet frame, a scale or a title block around it. `path` must end in .dxf.

    Takes the same arguments as sheet_unfold, since the outline it writes IS the
    development — including a part recovered from its solid (an addon-built or
    imported one), whose non-circular cut-outs go on CUT as closed polylines.

    Returns {ok, path, size, layers, entities, source, flat_size, blank_area_mm2,
    bends (with bend_allowance_mm, bend_deduction_mm, k_factor and k_source per
    bend), fidelity, band_pct, warnings}."""
    params: dict = {"handle": handle, "path": path}
    for key, value in (("k_factor", k_factor), ("bend_table", bend_table),
                       ("material", material), ("thickness_mm", thickness_mm)):
        if value is not None:
            params[key] = value
    return _call("sheet_flat_export", **params)


@mcp.tool()
def sheet_check(handle: str, k_factor: float | None = None,
                bend_table: list | None = None, min_flange_t: float | None = None,
                hole_to_bend_t: float | None = None,
                material: str | None = None,
                thickness_mm: float | None = None) -> dict:
    """Press-brake manufacturability screen for a sheet part. Each finding carries the
    measured value and the limit it missed:

      min_bend_radius   — inside radius below the material's minimum (3t for 6061-T6,
                          1t for A36, 0.5t for annealed 1100): the outer fibre cracks.
      min_flange_length — an outer leg under 4t + R has no die shoulder to sit on.
      hole_to_bend      — a hole, slot or cut-out nearer the bend tangent than 2t + R
                          is drawn out of shape. Read off the real solid.
      hole_min_diameter, hole_to_edge, hole_to_hole — under 1t (punching).
      bend_relief       — a bend ending part-way along an edge with no notch.
      refold_collision  — two features in the same space once folded.

    A hem is screened as a two-hit hem and exempt from the air-bend radius and flange
    rules. An unrecognised material falls back to a bend-class minimum, with an info
    finding. A solid block is refused.

    min_flange_t / hole_to_bend_t: override those thresholds (multiples of thickness).
    material / thickness_mm: for a part NOT built by the sheet tools (see sheet_unfold),
    screened off its recovered bends; refold_collision does not apply there.

    These are rules of thumb for ranking and gating (fidelity='correlation').

    Returns {ok, findings:[{code, severity, message, value_mm?, limit_mm?}], fail_count,
    rules, not_checked, min_bend_radius_mm, min_bend_radius_source, flat_size,
    blank_area_mm2, k_factors, thickness_mm, material, fidelity, band_pct, source?,
    volume_gate?}."""
    params: dict = {"handle": handle}
    for key, value in (("k_factor", k_factor), ("bend_table", bend_table),
                       ("min_flange_t", min_flange_t),
                       ("hole_to_bend_t", hole_to_bend_t),
                       ("material", material), ("thickness_mm", thickness_mm)):
        if value is not None:
            params[key] = value
    return _call("sheet_check", **params)


# Every tool gets a display title and read-only / destructive hints from the one
# registry in tool_annotations.py (#368). Runs after the last @mcp.tool(); raises at
# import on a tool nobody classified, so it cannot ship unannotated.
from ankusdrive import tool_annotations as _tool_annotations  # noqa: E402

_tool_annotations.apply(mcp)

# Then drop the tool families this install did not enable (#377). Annotations run
# first so every tool is classified regardless of which families are on.

_ALL_TOOLS = dict(mcp._tool_manager._tools)      # a study may measure with any of them
TOOLSETS = _toolsets.apply(mcp)

# And run_script only when this install allows agent-written code (#378).
from ankusdrive import script_policy as _script_policy  # noqa: E402

RUN_SCRIPT = _script_policy.apply(mcp)

# Last, journal every tool still registered, so a session can be exported as a script
# that regenerates it (#407, epic #309). Memory only unless ANKUSDRIVE_JOURNAL_DIR is
# set, which also appends each call to a per-session JSONL file (#433). Never changes
# a result — except in formal mode, where a call that cannot be journaled is refused
# or flagged (journal.py).
from ankusdrive import journal as _journal  # noqa: E402


def _worker_pid(name: str):
    w = _workers.get(name)
    return w.proc.pid if w is not None else None


def _worker_freecad(name: str):
    """The FreeCAD a workspace's worker booted, as the same ``{version, build, python}``
    dict the live PROVENANCE carries (#458). Read off the worker's boot info — never
    an RPC, so the durable journal (#433) costs a tool call nothing here."""
    w = _workers.get(name)
    if w is None:
        return None
    from . import provenance as _prov
    return _prov.freecad_identity(getattr(w, "version_info", None),
                                  getattr(w, "freecad_version", None),
                                  getattr(w, "worker_python", None))


def _refuse_unknown_arguments(manager) -> None:
    """An argument the tool does not have is an error, not something to drop: the SDK
    ignores it and the caller gets a clean answer to another problem. Installed before
    the journal, which then records the refusal."""
    from .analysis import _unknown_args
    original = manager.call_tool

    @functools.wraps(original)
    async def call_tool(name, arguments, *a, **kw):
        try:
            _unknown_args.refuse(manager._tools.get(name), name, arguments)
        except _unknown_args.UnknownArgument as e:
            raise _ToolError(f"Error executing tool {name}: {e}") from e
        return await original(name, arguments, *a, **kw)

    manager.call_tool = call_tool


_refuse_unknown_arguments(mcp._tool_manager)
JOURNAL = _journal.apply(mcp, workspace_of=_active_workspace,
                         worker_pid_of=_worker_pid, freecad_of=_worker_freecad)

# Renders go to the client as MCP image content instead of base64 inside JSON (review
# item 10). After the journal, which keeps the full dict with png_base64.
from ankusdrive import image_results as _image_results  # noqa: E402

IMAGE_RESULTS = _image_results.apply(mcp)
_drop_schema_titles(mcp._tool_manager)
_run_in_threads(mcp._tool_manager, ("job_status", "job_result"))
_pin_call_workspace(mcp._tool_manager)


def run():
    # Formal mode (ANKUSDRIVE_JOURNAL_FORMAL) opens this session's journal file before
    # serving, so an unwritable directory is logged at startup instead of being found
    # by the first tool call (which is refused either way, as is every call until the
    # journal can be written). Here, not at import: `ankusdrive doctor` imports this
    # module to probe it and must not leave a session file behind.
    JOURNAL.update(_journal.start_session())
    mcp.run()


if __name__ == "__main__":
    run()
