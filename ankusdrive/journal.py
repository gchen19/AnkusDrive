"""The session journal — every MCP tool call, in order, for export (#407, epic #309).

The ``.FCStd`` records where a session ended, not how it got there, and the agent's
reasoning is in no file at all. The journal is the missing record: tool name, the
arguments as FastMCP validated them, whether the call succeeded, and what it returned.
The exporter (#408) turns it into a Python script that regenerates the model and its
simulations through the same tools.

Recorded at the **MCP tool layer**, not in ``mcp_server._call``. Tool names and
arguments are the public surface a script can replay; ``_call`` sees worker methods,
and some tools call the worker several times (``render_view``) or never
(``use_workspace``). :func:`apply` wraps every registered tool's ``fn`` once, after
the server has registered and filtered them, so a new ``@mcp.tool()`` is recorded
without anyone remembering to add it.

Each entry:

* ``seq`` — **execution** order across the whole server, from 1. A call that reaches a
  worker is numbered at the moment its first request takes that worker's call lock
  (``client.on_execute``), which is the order the worker actually runs requests in;
  a call that never reaches a worker (``use_workspace``, ``session_transcript``, one
  that fails before its RPC) is numbered when it finishes. Numbering at call START,
  as the journal once did, let two concurrent calls on one workspace be journaled in
  the opposite order to the one they ran in, and :func:`snapshot`, ``journal_store.load``
  and the exporter all sort by ``seq`` — so a replay ran them backwards. Sequential
  sessions number exactly as before.
* ``tool``, ``args`` — the name and the full validated keyword arguments, defaults
  included, as a JSON-safe copy. Arguments are kept whole: replay needs them exactly
  (a sketch's geometry, ``run_script``'s code).
* ``ok``: ``True``, ``False``, or ``None`` with ``outcome: "unknown"`` — the request
  reached the worker and no trustworthy reply came back (a timeout, a reply out of
  turn, the worker dying mid-call: ``client.WorkerLost``). The worker was killed, so
  the call may or may not have taken effect, and nothing before it in that workspace
  survives. ``outcome`` is written only for that case, so a journal with no such call
  is byte-for-byte the old schema; readers that test ``ok`` for truth treat it as not
  successful, and the exporter flags it as a gap rather than a harmless failure.
* ``result`` or ``error`` (``"Type: message"``), and with an error its
  ``error_code`` (``tool_errors.CODES``: the same code the client was sent). The result is a
  **compacted** copy (:func:`compact`): long strings such as base64 renders and long
  lists are replaced by a marker with their size, since the exporter needs the handles
  and scalars a result carries, not its payloads. The client still gets the real value.
* ``workspace`` — the workspace current when the call started.
* ``worker_pid`` — that workspace's worker process after the call, or ``None``. A
  change of pid within one workspace means a fresh worker (restart, close and reuse,
  idle reap, a crash): handles and documents from before it are gone, and the exporter
  starts a new section there. For an ``outcome: "unknown"`` call it is the pid of the
  worker the call ran on — the one that was then killed — so the call stays in the
  section it belongs to.
* ``txn_depth`` — open ``transaction_open`` brackets in this workspace when the call
  started, so the exporter can tell which calls an abort undid. Resets with the worker.
* ``elapsed_s``.
* ``solvers`` — for a call whose result names an external solver, where that solver
  resolved **at the moment it ran**: ``[{name, path|module, via, available}]``
  (:func:`provenance.resolve`, pure path arithmetic, no subprocess). A solve is not
  evidence until you can say which binary produced it, and the answer moves during a
  session: a substrate change relocates every solver under it (#433). The version is
  not probed here — that costs a subprocess, and the exporter fills it in later.
* ``result_digest`` — ``sha256:`` over the canonical JSON of the **full** result
  (``journal_store.digest``), so a record that keeps only the compacted copy still
  pins the real value (#433, #462).
* ``code_sha256`` — for ``run_script``, the content hash of the submitted code. The
  code itself is in ``args`` verbatim; the digest is what a report cites (#433).
* ``input_files`` — for a call that reads a file the user supplied (``open_document``
  of a .FCStd / STEP / IGES / BREP, ``add_part`` linking a part file, an ``stl_path``,
  a prepared ``sif`` / manifest …; :data:`INPUT_ARGS`): ``[{arg, path, sha256,
  bytes}]``, hashed **before** the tool runs, streamed (``provenance.file_digest``).
  A path says which file was opened; the hash says what was in it, so a review can
  show the model came from *this* revision of a supplier's STEP. A directory
  (``case_dir``) is not hashed here — a solve records its deck manifest (#437).
* ``rationale`` — why the call was made and which requirements it serves, from the
  agent's ``note_rationale`` (``ankusdrive.rationale``): on the note's own entry
  ``{text, req_ids[, handle]}``, and on the next successful model change in that
  workspace ``{text, req_ids, noted_at}``.
* ``rejected`` — ``True`` on a call refused **before the tool ran**: its arguments
  failed FastMCP/pydantic validation, or it named no registered tool (#457). Such a
  call never reaches the wrapped ``fn``, so :func:`apply` also wraps the tool
  manager's ``call_tool``, the layer that validates, and records it there as
  ``ok: False`` with the validation error and the **raw** arguments as sent. It
  changed nothing in the model, so the exporter skips it; it is in the journal because
  an audit wants to see the agent get an input wrong and retry.

In memory by default. The journal lives in the server process and ends with it; this
module itself never touches the disk (PRIVACY.md). It is capped at
:data:`MAX_ENTRIES`; past the cap new calls are counted but not stored, and
:func:`snapshot` says so. The start of a session is what replay needs, so the oldest
entries are never the ones dropped.

On disk only when asked (#433). With ``ANKUSDRIVE_JOURNAL_DIR`` (or ``journal_dir`` in
config.toml) set, :func:`record` also hands each finished entry — plus the full result,
for its digest, and the worker's FreeCAD identity — to ``journal_store.append``, which
appends it as one JSONL line to a per-session file with a provenance header, under a
stated retention and optional redaction; ``journal_export`` / ``ankusdrive journal
export`` turn that file back into what ``session_transcript`` returns, after the
server is gone. Unset (the default), nothing is written anywhere. The disk path is
best-effort in exactly the way the memory path is, and it is not subject to
:data:`MAX_ENTRIES`: a call past the memory cap is still written.

Journaling never changes what a tool returns or raises. A failure inside the journal
itself is swallowed, never the tool's — **except in formal mode**
(``ANKUSDRIVE_JOURNAL_FORMAL``, ``journal_store``), where an unrecorded call is the
failure that matters: a call is refused before it runs (:class:`JournalUnavailable`)
when the session's journal file cannot be opened, and a call that ran but could not be
written returns its result with a ``journal_error`` key added (a non-dict result:
:class:`JournalWriteError` is raised instead, saying the call ran). ``setup_status``
is exempt from the refusal, so an agent can still diagnose why.
"""
from __future__ import annotations

import functools
import hashlib
import json
import threading
import time
from contextvars import ContextVar
from typing import Any, Callable

MAX_ENTRIES = 20_000
MAX_STR = 512          # longer result strings are elided
MAX_LIST = 256         # longer result lists keep this many items
MAX_DEPTH = 16

_OPEN, _CLOSE = "transaction_open", ("transaction_commit", "transaction_abort")

# Arguments naming a file the call READS, whose content is hashed into the entry.
# ``open_document``'s ``path`` is its input; for every other tool ``path`` is where it
# writes, so only these keys count (the same read-side names replay.py lists under
# Prerequisites). ``add_part``'s ``source`` is a dict whose ``path`` is the part file.
INPUT_ARGS = {"open_document": ("path",), "add_part": ("source.path",),
              "step_open": ("sidecar_path",)}
INPUT_KEYS = ("stl_path", "sif", "manifest", "manifest_path", "registry", "lockfile",
              "input", "src", "file")
# Diagnostics a formal-mode refusal must not block: how else would an agent find out
# why the journal is down and relay the fix?
FORMAL_EXEMPT = frozenset({"setup_status"})


class JournalUnavailable(RuntimeError):
    """Formal mode: the journal cannot be written, so the call was not run."""


class JournalWriteError(RuntimeError):
    """Formal mode: the call ran, but its journal entry could not be written."""

_lock = threading.Lock()
_entries: list[dict] = []
_state = {"seq": 0, "dropped": 0}
_txn: dict[str, list] = {}         # workspace -> [worker_pid, depth]
_pending: dict[str, dict] = {}     # workspace -> note_rationale waiting for a change
# Set by the tool-manager wrapper around each call: a one-item list the journaled fn
# flips to True, so the manager knows whether a failure happened before the tool ran
# (#457). A mutable holder, so a sync tool run in a worker thread (a copied context)
# still reports back.
_reached: ContextVar = ContextVar("ankusdrive_journal_reached", default=None)


def compact(value: Any, _depth: int = 0) -> Any:
    """A JSON-safe copy of ``value`` with bulky payloads replaced by size markers.

    Strings over :data:`MAX_STR` become ``{"__elided__": "str", "len", "sha1"}``;
    lists and tuples over :data:`MAX_LIST` keep their first :data:`MAX_LIST` items
    followed by ``{"__elided__": "items", "count": <how many were dropped>}``.
    Anything that is not JSON becomes its ``str()``."""
    if _depth > MAX_DEPTH:
        return {"__elided__": "depth"}
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) <= MAX_STR:
            return value
        return {"__elided__": "str", "len": len(value),
                "sha1": hashlib.sha1(value.encode("utf-8", "replace")).hexdigest()}
    if isinstance(value, (bytes, bytearray)):
        return {"__elided__": "bytes", "len": len(value)}
    if isinstance(value, dict):
        return {str(k): compact(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        out = [compact(v, _depth + 1) for v in value[:MAX_LIST]]
        if len(value) > MAX_LIST:
            out.append({"__elided__": "items", "count": len(value) - MAX_LIST})
        return out
    return str(value)


def _copy_args(kwargs: dict) -> dict:
    """A detached JSON-safe copy of the arguments, kept whole."""
    return json.loads(json.dumps(kwargs, default=str))


def _txn_depth_locked(workspace: str, pid) -> int:
    rec = _txn.get(workspace)
    if rec is None or rec[0] != pid:
        return 0
    return rec[1]


def _after_locked(entry: dict) -> None:
    """Advance the per-workspace transaction depth once a call has finished."""
    ws, pid = entry["workspace"], entry["worker_pid"]
    rec = _txn.get(ws)
    if rec is None or rec[0] != pid:
        rec = _txn[ws] = [pid, 0]
    if not entry["ok"]:
        return
    if entry["tool"] == _OPEN:
        rec[1] += 1
    elif entry["tool"] in _CLOSE:
        rec[1] = max(0, rec[1] - 1)


def _solver_names(value: Any, _depth: int = 0) -> list:
    """Solver names a result mentions: the value of any ``solver`` key, within four
    levels. Every family reports the solver it reached under that key — in the tool's
    own result, in a degradation dict, or inside a job's ``result``."""
    out = []
    if _depth > 4:
        return out
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "solver" and isinstance(v, str) and v:
                out.append(v)
            else:
                out.extend(_solver_names(v, _depth + 1))
    elif isinstance(value, (list, tuple)):
        for v in value:
            out.extend(_solver_names(v, _depth + 1))
    return out


def _solvers_named(result: Any) -> list:
    """Where each solver a result names resolves right now. Unknown names (a solver
    the registry does not carry — ``elmergrid``, a bare app name) are kept with just
    their name, so the record still says what ran. Best-effort: never raises."""
    names, seen, out = _solver_names(result), set(), []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        try:
            from ankusdrive import provenance
            info = provenance.resolve(name)
        except Exception:
            info = {"name": name}
        out.append({"name": name} if info.get("error") else info)
    return out


def _inputs_of(tool: str, kwargs: dict) -> list:
    """``[(arg, path)]`` the call reads (:data:`INPUT_ARGS`, :data:`INPUT_KEYS`)."""
    out = []
    for spec in INPUT_ARGS.get(tool, ()):
        value: Any = kwargs
        for part in spec.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(value, str) and value:
            out.append((spec, value))
    for key in INPUT_KEYS:
        value = kwargs.get(key)
        if isinstance(value, str) and value:
            out.append((key, value))
    if tool == "step_open":
        # the STEP file the sidecar names: with check_step=false the sidecar alone
        # doesn't pin the geometry, so it is hashed too, and replay lists it
        try:
            from ankusdrive import provenance
            step = provenance.sidecar_step_file(kwargs.get("sidecar_path"))
        except Exception:
            step = None
        if step:
            out.append(("geometry.file", step))
    return out



def input_files(tool: str, kwargs: dict) -> list:
    """The ``input_files`` record for a call about to run: each existing regular file
    it reads, with its content hash. A path that is not a file (yet) is left out — the
    tool reports that itself. Never raises."""
    out = []
    try:
        import os
        from ankusdrive import provenance
        for arg, path in _inputs_of(tool, kwargs):
            full = os.path.abspath(os.path.expanduser(path))
            if not os.path.isfile(full):
                continue
            out.append({"arg": arg, "path": path, **provenance.file_digest(full)})
    except Exception:
        pass
    return out


def _digest(result: Any):
    """``sha256:`` over the full result's canonical JSON (``journal_store.digest``) —
    the value the durable journal and an attached .FCStd record (#462) cite."""
    try:
        from ankusdrive import journal_store
        return journal_store.digest(result)
    except Exception:
        return None


def record(tool: str, args: dict, started: float, *, ok: bool | None,
           result: Any = None, error: BaseException | None = None, workspace: str,
           worker_pid, seq: int, txn_depth: int, freecad: Any = None,
           rejected: bool = False, inputs: list | None = None,
           geometry: dict | None = None) -> str | None:
    """Store one finished call. Called by the wrapper; public for tests. ``freecad`` is
    the worker's FreeCAD identity, used only by the durable journal. ``rejected`` marks
    a call refused before the tool ran (#457). ``ok=None`` records a call whose outcome
    is unknown (module docstring); it carries ``error`` like a failure. ``inputs`` is
    :func:`input_files`, taken before the call ran; ``geometry`` the fingerprints of the
    shapes a successful call built or changed (geometry_fp). Returns ``None``, or — formal mode
    only — why the entry could not be written to disk."""
    entry = {"seq": seq, "tool": tool, "args": args, "ok": ok,
             "workspace": workspace, "worker_pid": worker_pid, "txn_depth": txn_depth,
             "elapsed_s": round(time.monotonic() - started, 3)}
    if ok is None:
        entry["outcome"] = "unknown"
    if rejected:
        entry["rejected"] = True
    if inputs:
        entry["input_files"] = inputs
    if ok:
        entry["result"] = compact(result)
        entry["result_digest"] = _digest(result)
        if geometry:
            entry["geometry"] = geometry
    else:
        entry["error"] = f"{type(error).__name__}: {error}"
        from ankusdrive import tool_errors
        code = tool_errors.code_of(error)
        if code:
            entry["error_code"] = code
    if tool == "run_script" and isinstance(args.get("code"), str):
        entry["code_sha256"] = "sha256:" + hashlib.sha256(
            args["code"].encode("utf-8", "replace")).hexdigest()
    used = _solvers_named(entry.get("result"))
    if used:
        entry["solvers"] = used
    with _lock:
        _after_locked(entry)
        _rationale_locked(entry, result if ok else None)
        if len(_entries) >= MAX_ENTRIES:
            _state["dropped"] += 1
        else:
            _entries.append(entry)
    return _persist(entry, result if ok else None, freecad)


def _rationale_locked(entry: dict, result: Any) -> None:
    """``note_rationale`` (``ankusdrive.rationale``): a successful note is kept on its
    own entry and, unless it names a handle, becomes the workspace's pending note; the
    next successful model change in that workspace takes it as its ``rationale``,
    ``{text, req_ids, noted_at}``. Failures, reads and plumbing leave it waiting.
    Never raises."""
    try:
        if not entry["ok"]:
            return
        from ankusdrive import rationale
        ws = entry["workspace"]
        if entry["tool"] == rationale.TOOL:
            if not isinstance(result, dict) or not isinstance(result.get("rationale"), str):
                return
            note = {"text": result["rationale"], "req_ids": list(result.get("req_ids") or [])}
            if result.get("handle"):
                note["handle"] = result["handle"]
            else:
                _pending[ws] = {**note, "noted_at": entry["seq"]}
            entry["rationale"] = note
        elif rationale.explains(entry["tool"]) and ws in _pending:
            entry["rationale"] = _pending.pop(ws)
    except Exception:
        pass


def pending(workspace: str) -> dict | None:
    """The note waiting for ``workspace``'s next model change, or ``None`` (a copy)."""
    with _lock:
        note = _pending.get(workspace)
        return dict(note) if note else None


def _persist(entry: dict, result: Any, freecad: Any) -> str | None:
    """Hand the entry to the durable journal (#433) when it is on. The check is one
    env/config lookup; the module is imported only once a directory (or formal mode)
    is set. Never raises — ``journal_store.append`` logs its own failures. Returns
    ``None``, or in formal mode the reason the entry is not on disk."""
    try:
        from ankusdrive import config
        if not (config.get("ANKUSDRIVE_JOURNAL_DIR")
                or config.get("ANKUSDRIVE_JOURNAL_FORMAL")):
            return None
        from ankusdrive import journal_store
        if journal_store.append(entry, result, freecad=freecad):
            return None
        if journal_store.formal():
            return journal_store.last_error() or "the journal line was not written"
        return None
    except Exception as e:
        return _formal_failure(e)


def _formal_failure(e: BaseException) -> str | None:
    """``"Type: message"`` when formal mode is on (so the failure is surfaced), else
    ``None`` (the default journal swallows its own failures)."""
    try:
        from ankusdrive import journal_store
        return f"{type(e).__name__}: {e}" if journal_store.formal() else None
    except Exception:
        return None


def _preflight(name: str) -> str | None:
    """Formal mode: why ``name`` must not run (the journal cannot be written), else
    ``None``. Outside formal mode this is one env/config lookup. Never raises."""
    if name in FORMAL_EXEMPT:
        return None
    try:
        from ankusdrive import config
        if not config.get("ANKUSDRIVE_JOURNAL_FORMAL"):
            return None
        from ankusdrive import journal_store
        return journal_store.preflight()
    except Exception as e:
        return _formal_failure(e)


def _refusal(name: str, reason: str) -> str:
    return (f"{name} was NOT run: the formal design journal (ANKUSDRIVE_JOURNAL_FORMAL) "
            f"cannot record it — {reason}. Fix the journal directory (setup_status "
            f"reports it) and retry; nothing changed in the model.")


def _unrecorded(name: str, reason: str) -> str:
    return (f"{name} RAN and its effect is in the model, but it is NOT in the formal "
            f"design journal: {reason}. The entry is held in memory and written first "
            f"once the journal is writable again; until then every further call is "
            f"refused. Do not repeat this call.")


def start_session() -> dict:
    """At server start: ``{journal_mode}``, and in formal mode open this session's
    journal file now (header written, fsync'd) so a misconfigured directory is found
    before the first tool call, not by it — ``{journal_mode, journal_error}`` when it
    cannot be opened (logged too; tool calls are then refused until it can)."""
    try:
        from ankusdrive import journal_store
        out: dict = {"journal_mode": journal_store.mode()}
        if journal_store.formal():
            err = journal_store.preflight()
            if err:
                out["journal_error"] = err
                journal_store.log.error("AnkusDrive formal journal: %s — every tool call "
                                        "will be refused until it can be written", err)
        return out
    except Exception as e:
        return {"journal_mode": "unknown", "journal_error": f"{type(e).__name__}: {e}"}


def outcome_unknown(error: BaseException) -> bool:
    """Whether ``error`` (or anything it was raised from) is a ``client.WorkerLost``:
    the request reached a worker and its outcome is unknown. Duck-typed on the class's
    ``outcome_unknown`` marker so this module stays stdlib-only, and walks the cause
    chain because a tool may re-raise it wrapped."""
    seen = 0
    while error is not None and seen < 8:
        if getattr(error, "outcome_unknown", False) is True:
            return True
        error = error.__cause__ or error.__context__
        seen += 1
    return False


def _execute_hook():
    """``client.on_execute``, the ContextVar ``Worker.call`` invokes inside its call
    lock; ``None`` if the client cannot be imported (a stub-only test)."""
    try:
        from ankusdrive import client
        return client.on_execute
    except Exception:
        return None


def _geometry_hook():
    """``client.on_geometry`` (geometry_fp); ``None`` if the client cannot be imported."""
    try:
        from ankusdrive import client
        return client.on_geometry
    except Exception:
        return None


def wrap(name: str, fn: Callable, workspace_of: Callable[[], str],
         worker_pid_of: Callable[[str], Any],
         freecad_of: Callable[[str], Any] | None = None) -> Callable:
    """Return ``fn`` wrapped to journal each call. Idempotent. ``freecad_of(workspace)``
    returns that workspace's worker's FreeCAD identity ``{version, build, python}``, or
    ``None`` (durable journal)."""
    if getattr(fn, "__ankusdrive_journaled__", False):
        return fn
    # The per-call `workspace` routing argument added to every tool by mcp_server
    # is not a model input: the entry's own `workspace` field records where the
    # call ran, and a replay must not hard-code the original session's names.
    routing = getattr(fn, "__ankusdrive_workspace_pin__", False)
    hook_var = _execute_hook()
    geo_var = _geometry_hook()

    @functools.wraps(fn)
    def journaled(*a, **kwargs):
        try:
            reached = _reached.get()
            if reached is not None:
                reached[0] = True
        except Exception:
            pass
        refused = _preflight(name)
        try:
            inputs = [] if refused else input_files(name, kwargs)
            started = time.monotonic()
            workspace = workspace_of()
            args = _copy_args(kwargs)
            if routing:
                args.pop("workspace", None)
            with _lock:
                depth = _txn_depth_locked(workspace, worker_pid_of(workspace))
            # seq is taken when the call's first worker request holds that worker's
            # call lock (see the module docstring's ``seq``), so it is the order the
            # worker ran things in, not the order threads happened to enter tools.
            ran: dict = {}

            def on_execute(worker):
                if "seq" in ran:
                    return                     # a tool making several RPCs: the first
                pid = worker.proc.pid
                with _lock:
                    _state["seq"] += 1
                    ran.update(seq=_state["seq"], pid=pid,
                               depth=_txn_depth_locked(workspace, pid))

            token = hook_var.set(on_execute) if hook_var is not None else None
            # Fingerprints of the shapes the call built (geometry_fp), kept on its
            # entry. An outer observer (a nested tool, a replay) still gets them.
            geo: dict = {}
            outer = geo_var.get() if geo_var is not None else None

            def on_geometry(g):
                from ankusdrive import geometry_fp
                geometry_fp.merge(geo, g)
                if outer is not None:
                    outer(g)

            gtoken = geo_var.set(on_geometry) if geo_var is not None else None
        except Exception:                      # the journal must never break a tool
            if refused:
                raise JournalUnavailable(_refusal(name, refused)) from None
            return fn(*a, **kwargs)
        if refused:
            # in memory as a call refused before it ran; its line waits with the rest
            # and lands once the journal can be written again
            _reset(hook_var, token)
            _reset(geo_var, gtoken)
            err = JournalUnavailable(_refusal(name, refused))
            _safe_record(name, args, started, ok=False, error=err, workspace=workspace,
                         worker_pid_of=worker_pid_of, freecad_of=freecad_of,
                         txn_depth=depth, rejected=True)
            raise err
        try:
            result = fn(*a, **kwargs)
        except BaseException as e:
            _reset(hook_var, token)
            _reset(geo_var, gtoken)
            unknown = outcome_unknown(e)
            _safe_record(name, args, started, ok=None if unknown else False, error=e,
                         workspace=workspace, worker_pid_of=worker_pid_of,
                         freecad_of=freecad_of, ran=ran, txn_depth=depth,
                         ran_on=ran.get("pid") if unknown else None, inputs=inputs)
            raise
        _reset(hook_var, token)
        _reset(geo_var, gtoken)
        unwritten = _safe_record(name, args, started, ok=True, result=result,
                                 workspace=workspace, worker_pid_of=worker_pid_of,
                                 freecad_of=freecad_of, ran=ran, txn_depth=depth,
                                 inputs=inputs, geometry=geo or None)
        if unwritten:                          # formal mode only (_persist)
            msg = _unrecorded(name, unwritten)
            if isinstance(result, dict):
                return {**result, "journal_error": msg}
            raise JournalWriteError(msg)
        return result

    journaled.__ankusdrive_journaled__ = True
    return journaled


def _reset(var, token) -> None:
    try:
        if token is not None:
            var.reset(token)
    except Exception:
        pass


def _safe_record(name, args, started, *, worker_pid_of, workspace, freecad_of=None,
                 ran: dict | None = None, ran_on=None, **kw) -> str | None:
    """:func:`record`, never raising; returns its formal-mode write failure. ``ran``
    is the execution hook's record: its ``seq`` and transaction depth (taken under the
    worker's call lock) win; a call that never
    reached a worker is numbered now. ``ran_on`` overrides the worker pid (an
    outcome-unknown call keeps the pid of the worker it killed)."""
    try:
        if ran and "seq" in ran:
            kw["seq"], kw["txn_depth"] = ran["seq"], ran["depth"]
        elif "seq" not in kw:
            with _lock:
                _state["seq"] += 1
                kw["seq"] = _state["seq"]
        freecad = None
        if freecad_of is not None and ran_on is None:
            try:
                freecad = freecad_of(workspace)
            except Exception:
                freecad = None
        pid = ran_on if ran_on is not None else worker_pid_of(workspace)
        return record(name, args, started, workspace=workspace, worker_pid=pid,
                      freecad=freecad, **kw)
    except Exception as e:
        return _formal_failure(e)


def _record_rejected(name, arguments, started, error, *, workspace_of, worker_pid_of,
                     freecad_of) -> None:
    """Record a call refused before its tool ran (#457). FastMCP raises
    ``ToolError(...) from ValidationError``; the cause is the error worth keeping.
    Never raises."""
    try:
        workspace = workspace_of()
        args = _copy_args(dict(arguments or {}))
        with _lock:
            _state["seq"] += 1
            seq = _state["seq"]
            depth = _txn_depth_locked(workspace, worker_pid_of(workspace))
        cause = error.__cause__ if isinstance(error.__cause__, Exception) else error
        _safe_record(str(name), args, started, ok=False, error=cause, workspace=workspace,
                     worker_pid_of=worker_pid_of, freecad_of=freecad_of, seq=seq,
                     txn_depth=depth, rejected=True)
    except Exception:
        pass


def wrap_manager(manager, workspace_of: Callable[[], str],
                 worker_pid_of: Callable[[str], Any],
                 freecad_of: Callable[[str], Any] | None = None) -> None:
    """Wrap ``manager.call_tool`` (a FastMCP ``ToolManager``) so a call that fails
    before reaching its tool's ``fn`` — argument validation, an unknown name — is
    journaled too (#457). A call that reached ``fn`` is left to :func:`wrap`, which
    records it: nothing is recorded twice. Idempotent."""
    original = getattr(manager, "call_tool", None)
    if original is None or getattr(original, "__ankusdrive_journaled__", False):
        return

    @functools.wraps(original)
    async def call_tool(name, arguments, *a, **kw):
        reached = [False]
        started = time.monotonic()
        token = _reached.set(reached)
        try:
            return await original(name, arguments, *a, **kw)
        except Exception as e:
            if not reached[0]:
                _record_rejected(name, arguments, started, e, workspace_of=workspace_of,
                                 worker_pid_of=worker_pid_of, freecad_of=freecad_of)
            raise
        finally:
            _reached.reset(token)

    call_tool.__ankusdrive_journaled__ = True
    manager.call_tool = call_tool


def apply(mcp, workspace_of: Callable[[], str],
          worker_pid_of: Callable[[str], Any],
          freecad_of: Callable[[str], Any] | None = None) -> dict:
    """Wrap every tool registered on ``mcp`` (a FastMCP), and the tool manager's call
    path for calls rejected before a tool runs (#457). Run after the server has
    registered and filtered its tools. Returns ``{recorded_tools, max_entries}``.
    ``freecad_of(workspace)`` feeds the durable journal's worker records (#433)."""
    manager = mcp._tool_manager
    tools = manager._tools
    for name, tool in tools.items():
        tool.fn = wrap(name, tool.fn, workspace_of, worker_pid_of, freecad_of)
    wrap_manager(manager, workspace_of, worker_pid_of, freecad_of)
    return {"recorded_tools": len(tools), "max_entries": MAX_ENTRIES}


def snapshot(workspace: str | None = None) -> dict:
    """The journal so far, oldest first: ``{entries, count, dropped, truncated}``.
    ``workspace`` keeps only the calls started in that workspace. Entries are copies."""
    with _lock:
        entries = [e for e in _entries if workspace is None or e["workspace"] == workspace]
        entries = json.loads(json.dumps(sorted(entries, key=lambda e: e["seq"])))
        dropped = _state["dropped"]
    return {"entries": entries, "count": len(entries), "dropped": dropped,
            "truncated": dropped > 0}


def clear() -> None:
    """Forget every entry (tests, and a future explicit reset)."""
    with _lock:
        _entries.clear()
        _txn.clear()
        _pending.clear()
        _state["seq"] = 0
        _state["dropped"] = 0
