"""One structured error for every failed tool call (review item 11).

``ankusdrive/tool_errors.py`` gives a failed call a second line after its usual
``Error executing tool <name>: <message>`` text: a JSON object
``{"error": {code, message, retryable, hint, tool, type, rolled_back?, failed_objects?}}``.
The session journal records the same code as ``error_code``. Three tiers, each
skipping (and saying so) when its prerequisite is missing:

  * **static** (stdlib, fast lane) — every way a call fails maps to the right code:
    a worker's KeyError/ValueError/geometry/file errors behind the host's
    RuntimeError, a lost worker, a worker that cannot start, a full pool, a schema
    validation error, an unknown tool, a refused formal journal; the first line is
    left as it was and parse() reads the JSON back from the last line; classify never
    raises; every hint names only tools that exist; the server wires it in; the
    journal and its ledger carry error_code.
  * **server** (needs ``mcp``, no FreeCAD) — the real server module with the worker
    stubbed: each failure above goes through the MCP call path and comes back with the
    old first line and the structured line, and the journal entry has the same code.
  * **freecad** (needs ``mcp`` + FreeCAD) — over real stdio against a real worker: a
    stale handle, a missing file, a call with no document, a fillet FreeCAD cannot
    build and a strict boolean that is rolled back each come back with their code,
    and after the rollback the model is as it was.

Run:  .venv/bin/python3 tests/test_structured_errors.py
"""
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _tooldefs  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "ankusdrive"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper
from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402


def _load(name="tool_errors_under_test"):
    spec = importlib.util.spec_from_file_location(name, PKG / "tool_errors.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Stand-ins for the real classes, recognised the same way (name / marker attributes).
class WorkerError(Exception):
    def __init__(self, type_, message, rolled_back=None, failed_objects=None):
        self.type, self.remote_message = type_, message
        self.rolled_back, self.failed_objects = rolled_back, failed_objects
        super().__init__(f"{type_}: {message}")


class WorkerDied(RuntimeError):
    pass


class WorkerLost(WorkerDied):
    outcome_unknown = True


class JournalUnavailable(RuntimeError):
    pass


class ToolError(Exception):
    pass


ValidationError = type("ValidationError", (ValueError,), {"__module__": "pydantic_core._pydantic_core"})


def _from_worker(type_, message, **kw):
    """What mcp_server._call raises for a worker failure, wrapped as the SDK wraps it."""
    try:
        try:
            raise WorkerError(type_, message, **kw)
        except WorkerError as e:
            raise RuntimeError(f"{e.type}: {e.remote_message}") from e
    except RuntimeError as e:
        try:
            raise ToolError(f"Error executing tool t: {e}") from e
        except ToolError as wrapped:
            return wrapped


def _wrapped(exc):
    try:
        try:
            raise exc
        except Exception as e:
            raise ToolError(f"Error executing tool t: {e}") from e
    except ToolError as wrapped:
        return wrapped


# --- static ---------------------------------------------------------------------

def test_worker_failures_map_to_codes():
    te = _load()
    cases = [
        (("KeyError", "'unknown handle: \\'Box9\\''"), "unknown_handle"),
        (("KeyError", "\"tag 'Face9' not found on 'Box'\""), "not_found"),
        (("ValueError", "radius must be > 0"), "invalid_value"),
        (("TypeError", "teeth must be an int"), "invalid_value"),
        (("RuntimeError", "no active document; call new_document first"), "no_document"),
        (("FileNotFoundError", "open_document: no such file '/x.FCStd'"), "file_error"),
        (("BlendCheckFailed", "fillet produced a corrupt solid"), "geometry_failed"),
        (("RuntimeError", "O-ring groove cut produced an invalid solid"), "geometry_failed"),
        (("RuntimeError", "cut removed the whole base [strict=True]"), "geometry_failed"),
        (("_ModalSolveIncomplete", "no frequency came back"), "solver_failed"),
        (("NotImplementedError", "not for this kind"), "unsupported"),
        (("RuntimeError", "something else went wrong"), "operation_failed"),
    ]
    for (kind, msg), want in cases:
        err = te.classify(_from_worker(kind, msg), "t")
        assert err["code"] == want, (kind, msg, err)
        assert err["type"] == kind and err["tool"] == "t", err
        assert err["retryable"] is False and err["hint"] == te.CODES[want][1], err
        assert not err["message"].startswith(("Error executing", "RuntimeError:")), err
    err = te.classify(_from_worker("KeyError", "'unknown handle: \\'Box9\\''"))
    assert err["message"] == "unknown handle: \\'Box9\\'", err   # the repr quotes are gone
    err = te.classify(_from_worker("RecomputeFailed", "Fillet failed to recompute",
                                   rolled_back={"removed_objects": ["Fillet"]},
                                   failed_objects=["Fillet"]))
    assert err["code"] == "geometry_failed" and err["rolled_back"] is True, err
    assert err["failed_objects"] == ["Fillet"], err
    assert "rolled_back" not in te.classify(_from_worker("ValueError", "bad")), "no rollback reported"


def test_host_failures_map_to_codes():
    te = _load()
    lost = te.classify(_wrapped(WorkerLost("timed out after 30s; outcome unknown")), "t")
    assert lost["code"] == "outcome_unknown" and lost["retryable"] is False, lost
    assert "session_transcript" in lost["hint"], lost
    dead = te.classify(_wrapped(WorkerDied("the FreeCAD worker could not start: [Errno 2]")))
    assert dead["code"] == "worker_unavailable" and dead["retryable"] is True, dead
    full = te.classify(_wrapped(RuntimeError("workspace pool full (4/4); close an idle workspace")))
    assert full["code"] == "workspace_pool_full", full
    try:
        raise ToolError("Error executing tool t: 1 validation error") from ValidationError("1 validation error")
    except ToolError as e:
        bad = te.classify(e)
    assert bad["code"] == "invalid_arguments" and bad["type"] == "ValidationError", bad
    assert te.classify(ToolError("Unknown tool: nope"))["code"] == "unknown_tool"
    jr = te.classify(_wrapped(JournalUnavailable("x was NOT run")))
    assert jr["code"] == "journal_unavailable", jr
    assert te.classify(_wrapped(ValueError("workspace name must be a non-empty string")))["code"] \
        == "invalid_value"
    assert te.classify(_wrapped(RuntimeError("no handle 'Box9' in this workspace")))["code"] \
        == "unknown_handle"


def test_first_line_is_kept_and_parse_reads_the_last():
    te = _load()
    first = "Error executing tool t: 2 validation errors\n  name: field required\n  x: bad"
    err = te.classify(_wrapped(ValueError("bad")), "t")
    text = te.render(first, err)
    assert text.startswith(first + "\n"), text
    assert te.parse(text) == err, (te.parse(text), err)
    assert te.parse(first) is None and te.parse("") is None and te.parse(None) is None
    assert te.parse('x\n{"error": "no code"}') is None


def test_classify_never_raises():
    te = _load()

    class Nasty(Exception):
        def __str__(self):
            raise RuntimeError("cannot even print myself")
    err = te.classify(Nasty(), "t")
    assert err["code"] == "operation_failed" and err["tool"] == "t", err
    looped = RuntimeError("a")
    looped.__cause__ = looped                    # a cycle must not hang the server
    assert te.classify(looped)["code"] == "operation_failed"


def test_every_hint_names_real_tools():
    te = _load()
    tools = set(_tooldefs.tool_defs())       # mcp_server.py's and the analysis package's (#573)
    for code, (retryable, hint) in te.CODES.items():
        assert re.fullmatch(r"[a-z_]+", code), code
        assert isinstance(retryable, bool) and hint.endswith("."), (code, hint)
        named = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", hint))
        missing = named - tools
        assert not missing, f"hint for {code} names tools that do not exist: {sorted(missing)}"


def test_server_wiring():
    src = (PKG / "mcp_server.py").read_text(encoding="utf-8")
    start = src.find("def _pin_call_workspace(")
    end = src.find("\ndef ", start + 1)
    body = src[start:end]
    assert "_tool_errors.classify(" in body and "_tool_errors.render(" in body, \
        "every failed call must leave through the structured error"
    assert src.find("JOURNAL = _journal.apply(") < src.rfind("_pin_call_workspace(mcp._tool_manager)"), \
        "the error wrapper must be outermost, after the journal"


def test_journal_records_the_code():
    from ankusdrive import journal, journal_store
    journal.clear()
    started = time.monotonic()
    journal.record("ping", {}, started, ok=False, error=_from_worker("KeyError", "'unknown handle: \\'B\\''"),
                   workspace="default", worker_pid=1, seq=1, txn_depth=0)
    journal.record("ping", {}, started, ok=None, error=WorkerLost("timed out"),
                   workspace="default", worker_pid=1, seq=2, txn_depth=0)
    journal.record("ping", {}, started, ok=True, result="pong",
                   workspace="default", worker_pid=1, seq=3, txn_depth=0)
    entries = journal.snapshot()["entries"]
    assert [e.get("error_code") for e in entries] == ["unknown_handle", "outcome_unknown", None], entries
    src = (PKG / "journal_store.py").read_text(encoding="utf-8")
    assert '"error_code"' in src, "the release ledger must carry error_code"
    assert journal_store is not None
    journal.clear()


# --- server (needs mcp; the worker is stubbed) ------------------------------------------

_INPROCESS = r'''
import asyncio, json, os, sys
sys.path.insert(0, os.environ["AD_REPO"])
from ankusdrive import mcp_server as ms, journal, client

class FakeWorker:
    def __init__(self, exc):
        self.exc = exc
    def call(self, method, **params):
        raise self.exc

def worker_raising(exc):
    ms._ensure_worker = lambda name: FakeWorker(exc)

async def call(name, args):
    try:
        r = await ms.mcp.call_tool(name, args)
    except Exception as e:                       # the SDK turns this into isError text
        entries = journal.snapshot()["entries"]
        return {"text": str(e), "journal": entries[-1] if entries else None}
    return {"ok": True, "result": repr(r)[:300]}

async def main():
    out = {}
    real_ensure = ms._ensure_worker
    worker_raising(client.WorkerError({"type": "KeyError", "message": "'unknown handle: \\'Box9\\''"}))
    out["unknown_handle"] = await call("mass_properties", {"handle": "Box9"})
    worker_raising(client.WorkerError({"type": "RecomputeFailed", "message": "Fillet failed",
                                       "rolled_back": {"removed_objects": ["Fillet"]},
                                       "failed_objects": ["Fillet"]}))
    out["geometry"] = await call("ping", {})
    worker_raising(client.WorkerTimeout("no reply within 5s; the call's outcome is unknown"))
    out["lost"] = await call("ping", {})
    def no_freecad(name):
        raise FileNotFoundError(2, "No such file or directory", "freecadcmd")
    ms._ensure_worker = no_freecad
    out["no_freecad"] = await call("ping", {})
    ms._ensure_worker = real_ensure
    ms._MAX_WORKSPACES = 0
    out["pool_full"] = await call("ping", {})
    out["validation"] = await call("use_workspace", {"name": 5})
    out["unknown_argument"] = await call("beam_modal", {"length_mm": 200, "width_mm": 20,
                                                        "height_mm": 10, "tip_mass_kg": 5})
    out["unknown_tool"] = await call("no_such_tool", {})
    out["host_value"] = await call("use_workspace", {"name": ""})
    print("RESULT " + json.dumps(out, default=str))

asyncio.run(main())
'''


def _inprocess():
    env = {**os.environ, "ANKUSDRIVE_TOOLSETS": "all", "AD_REPO": str(REPO),
           "ANKUSDRIVE_CONFIG": os.path.join(tempfile.mkdtemp(prefix="tool_err_"), "absent.toml")}
    for k in ("ANKUSDRIVE_JOURNAL_DIR", "ANKUSDRIVE_JOURNAL_FORMAL"):
        env.pop(k, None)
    p = subprocess.run([sys.executable, "-c", _INPROCESS], cwd=REPO, env=env, text=True,
                       capture_output=True, timeout=180)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert p.returncode == 0 and line, f"in-process server run failed:\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}"
    return json.loads(line[len("RESULT "):])


def server_test_every_failure_carries_its_code():
    te = _load()
    out = _inprocess()
    want = {"unknown_handle": ("mass_properties", "unknown_handle", "KeyError: 'unknown handle: \\'Box9\\''"),
            "geometry": ("ping", "geometry_failed", "RecomputeFailed: Fillet failed"),
            "lost": ("ping", "outcome_unknown", "no reply within 5s"),
            "no_freecad": ("ping", "worker_unavailable", "could not start"),
            "pool_full": ("ping", "workspace_pool_full", "workspace pool full (0/0)"),
            "validation": ("use_workspace", "invalid_arguments", "validation error"),
            "unknown_argument": ("beam_modal", "invalid_arguments", "no argument 'tip_mass_kg'"),
            "unknown_tool": ("no_such_tool", "unknown_tool", "Unknown tool: no_such_tool"),
            "host_value": ("use_workspace", "invalid_value", "workspace name must be a non-empty string")}
    for case, (tool, code, words) in want.items():
        r = out[case]
        assert "text" in r, f"{case}: the call did not fail: {r}"
        first = r["text"].split("\n", 1)[0]
        assert words in r["text"].rsplit("\n", 1)[0], f"{case}: the message lost its words: {r['text'][:400]}"
        err = te.parse(r["text"])
        assert err, f"{case}: no structured line: {r['text'][-400:]}"
        assert err["code"] == code, f"{case}: {err}"
        if case != "unknown_tool":
            assert first.startswith(f"Error executing tool {tool}"), f"{case}: first line changed: {first}"
            assert err["tool"] == tool, err
        assert err["retryable"] is (code == "worker_unavailable"), err
        if case not in ("unknown_tool",) and r["journal"] is not None and r["journal"]["tool"] == tool:
            assert r["journal"].get("error_code") == code, f"{case}: journal says {r['journal']}"
    # the worker's own words, as the old text had them
    assert out["unknown_handle"]["text"].startswith(
        "Error executing tool mass_properties: KeyError: 'unknown handle: \\'Box9\\''"), out["unknown_handle"]
    geo = te.parse(out["geometry"]["text"])
    assert geo["rolled_back"] is True and geo["failed_objects"] == ["Fillet"], geo
    assert out["lost"]["journal"]["ok"] is None and out["lost"]["journal"]["error_code"] == "outcome_unknown"
    assert out["validation"]["journal"].get("rejected") is True, out["validation"]["journal"]
    assert out["validation"]["journal"]["error_code"] == "invalid_arguments", out["validation"]["journal"]


# --- freecad (needs mcp + a real worker) ----------------------------------------------

def _stdio(calls):
    env = {**os.environ, "ANKUSDRIVE_TOOLSETS": "all",
           "ANKUSDRIVE_CONFIG": os.path.join(tempfile.mkdtemp(prefix="tool_err_fc_"), "absent.toml")}
    p = subprocess.Popen([sys.executable, "-m", "ankusdrive", "mcp"], cwd=REPO, env=env, text=True, bufsize=1,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    ids = iter(range(1, 1000))

    def rpc(method, params):
        i = next(ids)
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        while True:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError(f"server exited before {method}")
            msg = json.loads(line)
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg["result"]

    def tool(_tool, **args):
        r = rpc("tools/call", {"name": _tool, "arguments": args})
        assert not r.get("isError"), f"{_tool} failed: {r['content'][0].get('text', '')[:500]}"
        # mcp 1.x sends a list result as one text block per item, 2.x as one JSON list
        parts = [json.loads(b["text"]) for b in r["content"] if b.get("type") == "text"]
        return parts[0] if len(parts) == 1 else parts

    def fails(_tool, **args):
        r = rpc("tools/call", {"name": _tool, "arguments": args})
        assert r.get("isError"), f"{_tool} should have failed: {str(r)[:400]}"
        return r["content"][0]["text"]
    try:
        rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "t", "version": "1"}})
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        p.stdin.flush()
        return calls(tool, fails)
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()


def freecad_test_real_failures_carry_their_codes():
    te = _load()

    def calls(tool, fails):
        out = {"no_document": fails("add_primitive", kind="box", w=10, d=10, h=10)}
        tool("new_document", name="errs")
        out["missing_file"] = fails("open_document", path=str(REPO / "no_such_part.FCStd"))
        tool("new_document", name="errs2")
        cube = tool("add_primitive", kind="box", w=20, d=20, h=20)
        out["stale_handle"] = fails("mass_properties", handle="NoSuchBox9")
        edges = tool("list_edges", handle=cube["handle"])
        assert isinstance(edges, list) and len(edges) == 12, edges
        out["bad_fillet"] = fails("fillet_edges", handle=cube["handle"],
                                  edges=[e["tag"] for e in edges], radius=11.0)
        cutter = tool("add_primitive", kind="box", w=40, d=40, h=40, placement=[-10, -10, -10])
        out["strict_cut"] = fails("boolean_op", op="cut", base=cube["handle"], tool=cutter["handle"],
                                  strict=True)
        # rolled back: both inputs are still there, whole
        out["after"] = [tool("mass_properties", handle=h)["volume_mm3"]
                        for h in (cube["handle"], cutter["handle"])]
        out["bad_value"] = fails("add_primitive", kind="no_such_kind")
        return out
    out = _stdio(calls)
    want = {"no_document": "no_document", "missing_file": "file_error", "stale_handle": "unknown_handle",
            "bad_fillet": "geometry_failed", "strict_cut": "geometry_failed"}
    for case, code in want.items():
        err = te.parse(out[case])
        assert err, f"{case}: no structured line: {out[case][-400:]}"
        assert err["code"] == code, f"{case}: {err}"
        assert out[case].startswith("Error executing tool "), out[case][:200]
        assert err["retryable"] is False and err["hint"], err
    assert te.parse(out["bad_value"])["code"] in ("invalid_value", "unsupported"), out["bad_value"][-400:]
    cut = te.parse(out["strict_cut"])
    assert cut.get("rolled_back") is True, cut
    cube, cutter = out["after"]
    assert abs(cube - 8000.0) < 1e-6 and abs(cutter - 64000.0) < 1e-6, \
        f"the rolled-back cut left the model changed: volumes {out['after']}"


def _freecad_available() -> bool:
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
        print(f"  SKIP server tier — {mcp_skip_reason()}")
    else:
        out.append(("server_test_every_failure_carries_its_code", server_test_every_failure_carries_its_code))
    if not have_mcp or not _freecad_available():
        print("  SKIP freecad tier — needs mcp and a resolvable freecadcmd")
    else:
        out.append(("freecad_test_real_failures_carry_their_codes", freecad_test_real_failures_carry_their_codes))
    return out


def main():
    # An interpreter with `mcp` (and the rest of the host deps), found by probing —
    # not assumed to be the one run_all.sh started (#449). Re-execs, or returns.
    ensure_mcp_interpreter(__file__, needs=HOST_DEPS)
    failures = []
    t_suite = time.time()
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
