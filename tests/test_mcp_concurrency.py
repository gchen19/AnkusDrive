"""
Multi-agent safety for the MCP server (issue #167), and what happens when a worker
call is lost.

Three tiers, each skipping (and saying so) when its prerequisite is missing:

  fake (stdlib only; fast lane) — a real client.Worker driving a FAKE worker: a few
  lines of plain Python speaking worker.py's protocol (a ready line, then one
  {id, method, params} -> {id, result}|{id, error} line per request), so the RPC
  failure paths run without FreeCAD:
    - fake_test_timeout_poisons_and_kills_the_worker : a call past its _timeout raises
      WorkerTimeout (outcome unknown), the process is killed, and the Worker refuses
      reuse instead of reading the late reply as the next call's answer.
    - fake_test_reply_out_of_turn_poisons_the_worker : an id mismatch is a
      WorkerDesync that kills the worker too.
    - fake_test_concurrent_calls_journaled_in_execution_order : two calls on one
      worker, the one that STARTS first runs second; the journal's seq follows the
      worker, not the threads.
    - fake_test_lost_call_journaled_as_outcome_unknown : the journal records ok: None
      / outcome "unknown" against the killed worker, the replay script flags it as a
      GAP and restarts the worker, and FCStd provenance lists it.

  server-fake (needs `mcp`) — the real mcp_server pool with Worker swapped for the
  fake one:
    - server_fake_test_timeout_respawns_a_fresh_worker : after a timed-out call the
      next call in that workspace gets a fresh worker and its own reply.
    - server_fake_test_a_waiting_poll_leaves_the_server_free : another call answers while
      job_status waits, on both SDK lines.
    - server_fake_test_reaper_spares_a_busy_workspace : a call longer than the idle
      limit is not reaped mid-call when another workspace spawns.

  worker (needs `mcp` + FreeCAD) — the REAL FastMCP tool functions + real freecadcmd:
    Part A — correctness under concurrent calls
    - worker_test_a_poll_waits_for_the_job : job_status holds until the job ends and
      lets other calls through meanwhile.
    - worker_test_concurrent_calls_no_protocol_corruption : N threads hammering
      ping / new_document / mass_properties on the shared default worker never
      produce an id-mismatch, WorkerDied, or a crossed read.
    - worker_test_timeout_on_a_real_worker_respawns_and_is_journaled_unknown : a real
      run_script past a tiny _timeout, then a normal call on a fresh worker.

    Part B — per-agent workspace isolation
    - worker_test_default_workspace_unchanged   : a client that never calls
      use_workspace sees the historical single-worker behavior.
    - worker_test_workspaces_isolate_handles    : handles/documents do not cross
      workspaces; switching back restores the other workspace intact.
    - worker_test_pool_cap_and_close            : the pool is capped; close_workspace
      frees a slot; list_workspaces reports the pool honestly.

Run:  python3 tests/test_mcp_concurrency.py   (finds an interpreter with `mcp`, #449)
"""
import asyncio
import atexit
import importlib.util
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper
from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402

from ankusdrive import client, journal  # noqa: E402  (stdlib-only modules)

srv = None    # ankusdrive.mcp_server, imported by _tests() when `mcp` is importable


# --- the fake worker ------------------------------------------------------------

# worker.py's wire protocol, nothing else: the ready line first, then one reply line
# per request line, shutdown -> "bye". `sleep` is the slow handler; `dup` answers
# twice (a stray extra reply, what a lost call's late answer looks like to the next
# call); `mark` numbers requests in the order the worker RUNS them.
_FAKE_WORKER = r"""
import json, os, sys, time

def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

out({"ready": True, "freecad": ["0", "0", "0"], "python": list(sys.version_info[:3])})
n = 0
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    mid, method, p = req.get("id"), req.get("method"), req.get("params") or {}
    if method == "shutdown":
        out({"id": mid, "result": "bye"})
        break
    if method == "ping":
        out({"id": mid, "result": "pong"})
    elif method == "pid":
        out({"id": mid, "result": os.getpid()})
    elif method == "echo":
        out({"id": mid, "result": p.get("value")})
    elif method == "sleep":
        time.sleep(float(p.get("s", 1)))
        out({"id": mid, "result": {"slept": p.get("s")}})
    elif method == "dup":
        out({"id": mid, "result": "first"})
        out({"id": mid, "result": "stale"})
    elif method == "mark":
        n += 1
        out({"id": mid, "result": {"tag": p.get("tag"), "n": n}})
    else:
        out({"id": mid, "error": {"type": "UnknownMethod", "message": str(method),
                                  "traceback": ""}})
"""
_FAKE_DIR = []


def _fake_script() -> str:
    if not _FAKE_DIR:
        d = tempfile.mkdtemp(prefix="ankusdrive_fake_worker_")
        atexit.register(shutil.rmtree, d, True)
        (Path(d) / "fake_worker.py").write_text(_FAKE_WORKER, encoding="utf-8")
        _FAKE_DIR.append(d)
    return str(Path(_FAKE_DIR[0]) / "fake_worker.py")


def _fake_worker():
    return client.Worker(freecadcmd=sys.executable, worker_script=_fake_script())


class _IsolatedWorker(client.Worker):
    """client.Worker against the fake script, constructible with no arguments — the
    signature mcp_server's pool calls Worker() with."""

    def __init__(self):
        super().__init__(freecadcmd=sys.executable, worker_script=_fake_script())


def _dead_soon(proc, within=5.0) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < within:
        if proc.poll() is not None:
            return True
        time.sleep(0.02)
    return False


# --- fake tier ------------------------------------------------------------------

def fake_test_timeout_poisons_and_kills_the_worker():
    """The reported bug: on timeout the reader thread stayed blocked on stdout and the
    worker kept computing, so the NEXT call read the late reply (id mismatch) while
    the leaked thread swallowed its own. Now the Worker is poisoned and killed, the
    error says the outcome is unknown, and a later call is refused, not mis-paired."""
    w = _fake_worker()
    try:
        assert w.call("ping") == "pong"
        t0 = time.monotonic()
        try:
            w.call("sleep", _timeout=0.5, s=30)
        except client.WorkerTimeout as e:
            msg = str(e)
            assert isinstance(e, client.WorkerLost) and isinstance(e, client.WorkerDied)
            assert isinstance(e, TimeoutError), "callers catching TimeoutError keep working"
            assert getattr(e, "outcome_unknown", False) is True
            assert "UNKNOWN" in msg and "lost" in msg and "'sleep'" in msg, msg
        else:
            raise AssertionError("a call past its _timeout must raise WorkerTimeout")
        assert time.monotonic() - t0 < 10.0, "the timeout must not wait for the call"
        assert w.poisoned, "a timed-out Worker must be marked poisoned"
        assert _dead_soon(w.proc), "the timed-out worker process must be killed"
        try:
            w.call("ping")
        except client.WorkerLost:
            raise AssertionError("a refused (unsent) call has a KNOWN outcome: not WorkerLost")
        except client.WorkerDied as e:
            assert "not sent" in str(e), e
        else:
            raise AssertionError("a poisoned Worker must refuse further calls")
    finally:
        w.shutdown(timeout=1.0)


def fake_test_reply_out_of_turn_poisons_the_worker():
    """A reply that does not answer the request (here a stray duplicate, as a lost
    call's late reply would be) is a WorkerDesync, and it kills the worker as well —
    one wrong pairing means every later pairing is suspect."""
    w = _fake_worker()
    try:
        assert w.call("dup") == "first"
        try:
            w.call("ping", _timeout=5.0)
        except client.WorkerDesync as e:
            assert "id mismatch" in str(e) and "UNKNOWN" in str(e), e
            assert isinstance(e, client.WorkerLost)
        else:
            raise AssertionError("an out-of-turn reply must raise WorkerDesync")
        assert w.poisoned and _dead_soon(w.proc)
    finally:
        w.shutdown(timeout=1.0)


def fake_test_concurrent_calls_journaled_in_execution_order():
    """Two journaled calls on one worker. A starts first but reaches the worker only
    after B has run (it waits on B, as a call queued on _call_lock would). The journal
    used to number calls at START, so it said A then B — the reverse of what the
    worker did, and snapshot()/load()/the replay all sort by seq."""
    journal.clear()
    w = _fake_worker()
    try:
        b_ran = threading.Event()
        a_started = threading.Event()

        def call_a():
            a_started.set()
            assert b_ran.wait(10)
            return w.call("mark", tag="A")

        def call_b():
            r = w.call("mark", tag="B")
            b_ran.set()
            return r

        wrap = lambda name, fn: journal.wrap(  # noqa: E731
            name, fn, lambda: "ws", lambda _ws: w.proc.pid)
        a, b = wrap("a", call_a), wrap("b", call_b)
        results = {}
        ta = threading.Thread(target=lambda: results.__setitem__("A", a()))
        ta.start()
        assert a_started.wait(10)
        time.sleep(0.05)                 # A is inside its tool, numbered at start before
        results["B"] = b()
        ta.join(10)
        assert results["B"]["n"] == 1 and results["A"]["n"] == 2, results
        entries = journal.snapshot("ws")["entries"]
        order = [e["result"]["tag"] for e in entries]
        assert order == ["B", "A"], (
            f"journal order {order} disagrees with the worker's execution order [B, A]")
        assert [e["seq"] for e in entries] == [1, 2], entries
    finally:
        w.shutdown(timeout=1.0)
        journal.clear()


def fake_test_lost_call_journaled_as_outcome_unknown():
    """A timed-out call ran (or may have) in the worker. Journaled as ok: False it was
    commented out by the replay as a harmless failure and dropped from FCStd
    provenance, so the regenerated model silently diverged. Now it is ok: None with
    outcome "unknown", filed against the worker it killed; the replay flags a GAP and
    restarts the worker after it, and FCStd provenance lists it."""
    from ankusdrive import fcstd_provenance, replay
    journal.clear()
    pool = {"ws": _fake_worker()}
    try:
        def call(method, **kw):
            try:
                return pool["ws"].call(method, **kw)
            except client.WorkerLost:
                pool["ws"] = _fake_worker()      # what mcp_server does: respawn
                raise

        pid_of = lambda _ws: pool["ws"].proc.pid  # noqa: E731
        tool = lambda name, fn: journal.wrap(name, fn, lambda: "ws", pid_of)  # noqa: E731
        new_doc = tool("new_document", lambda name: {"doc": call("echo", value=name)})
        slow = tool("add_primitive", lambda kind: call("sleep", _timeout=0.4, s=30))

        first_pid = pool["ws"].proc.pid
        new_doc(name="Part")
        try:
            slow(kind="box")
        except client.WorkerTimeout:
            pass
        else:
            raise AssertionError("expected WorkerTimeout")
        new_doc(name="Again")
        e = journal.snapshot("ws")["entries"]
        assert [x["tool"] for x in e] == ["new_document", "add_primitive", "new_document"], e
        lost = e[1]
        assert lost["ok"] is None and lost["outcome"] == "unknown", lost
        assert "WorkerTimeout" in lost["error"], lost
        assert lost["worker_pid"] == first_pid != e[2]["worker_pid"], (
            "the lost call belongs to the worker it killed, the next to a fresh one")
        assert "outcome" not in e[0] and e[0]["ok"] is True, "ordinary entries unchanged"

        out = replay.export(e, workspace="ws")
        script = out["script"]
        assert out["outcome_unknown"] == [lost["seq"]], out
        assert "GAP" in script and "OUTCOME UNKNOWN" in script, script
        assert "FAILED in the session" not in script, "an unknown outcome is not a failure"
        assert script.index("OUTCOME UNKNOWN") < script.index("s.restart_worker()") \
            < script.index("'Again'"), script
        compile(script, "<transcript>", "exec")

        # provenance for a document of the FIRST worker (as if it had been saved there)
        sel, scope = fcstd_provenance.select(e, "Part", worker_pid=first_pid)
        assert scope["gap"] is True and scope["outcome_unknown"] == [lost["seq"]], scope
        assert any(x["seq"] == lost["seq"] for x in sel), sel
        # and for the fresh worker's: the lost call is listed as earlier, not hidden
        _sel, scope2 = fcstd_provenance.select(e, "Part")
        assert scope2["outcome_unknown_earlier"] == [lost["seq"]], scope2
    finally:
        pool["ws"].shutdown(timeout=1.0)
        journal.clear()


# --- server-fake tier -------------------------------------------------------------

def _reset_pool():
    """Tear the pool back down to a clean default state between tests."""
    with srv._pool_lock:
        for name in list(srv._workers):
            srv._drop_locked(name)
    srv._current_workspace = srv.DEFAULT_WORKSPACE


class _FakePool:
    """mcp_server's pool with Worker swapped for the fake one, restored after."""

    def __init__(self, **knobs):
        self.knobs = knobs

    def __enter__(self):
        _reset_pool()
        self.saved = {"Worker": srv.Worker, **{k: getattr(srv, k) for k in self.knobs}}
        srv.Worker = _IsolatedWorker
        for k, v in self.knobs.items():
            setattr(srv, k, v)
        journal.clear()
        return self

    def __exit__(self, *exc):
        _reset_pool()
        for k, v in self.saved.items():
            setattr(srv, k, v)
        journal.clear()


def server_fake_test_timeout_respawns_a_fresh_worker():
    """After a timed-out call the pool must not hand the same Worker out again: the
    next call in that workspace gets a fresh worker and ITS OWN reply — before the
    fix it got the late reply of the call that timed out (id mismatch), or another
    thread's. The journaled path through the real tool manager records the lost call
    as outcome unknown."""
    with _FakePool():
        name = srv.DEFAULT_WORKSPACE
        assert srv._call("ping") == "pong"
        old = srv._workers[name]
        lost_tool = journal.wrap("add_primitive",
                                 lambda: srv._call("sleep", _timeout=0.5, s=3),
                                 srv._active_workspace, srv._worker_pid,
                                 srv._worker_freecad)
        try:
            lost_tool()
        except client.WorkerTimeout as e:
            assert "UNKNOWN" in str(e), e
        else:
            raise AssertionError("expected WorkerTimeout")
        assert srv._workers.get(name) is not old, "the lost worker must leave the pool"
        assert _dead_soon(old.proc), "and be killed"
        for k in range(5):
            assert srv._call("echo", value=f"after{k}") == f"after{k}"
        assert srv._workers[name] is not old and srv._call("pid") != old.proc.pid
        # a registered tool through FastMCP's tool manager, journaled for real
        asyncio.run(srv.mcp._tool_manager.call_tool("ping", {}))
        e = journal.snapshot(name)["entries"]
        assert e[0]["tool"] == "add_primitive" and e[0]["ok"] is None, e[0]
        assert e[0]["outcome"] == "unknown" and e[0]["worker_pid"] == old.proc.pid, e[0]
        assert e[-1]["tool"] == "ping" and e[-1]["ok"] is True, e[-1]
        assert e[-1]["worker_pid"] == srv._workers[name].proc.pid != old.proc.pid


def server_fake_test_a_waiting_poll_leaves_the_server_free():
    """Through the tool manager, as a client calls: while one poll waits another call answers,
    on either SDK line. mcp 1.x runs a tool on the event loop, where the wait stopped both."""
    real, asked = srv._call, []

    def fake(method, **params):
        asked.append(method)
        return {"status": "running"} if method.startswith("job_") else "pong"

    async def both(tool):
        call = srv.mcp._tool_manager.call_tool
        waiting = asyncio.create_task(call(tool, {"job_id": "job_1", "wait_s": 1.5}))
        await asyncio.sleep(0.3)
        t = time.monotonic()
        await call("ping", {})
        took, still = time.monotonic() - t, not waiting.done()
        await waiting
        return took, still

    srv._call = fake
    try:
        for tool in ("job_status", "job_result"):
            took, still = asyncio.run(both(tool))
            assert still and took < 0.8, (tool, took, still)
        for bad in (float("nan"), float("inf")):
            try:
                srv.job_status("job_1", wait_s=bad)
            except ValueError as e:
                assert "wait_s" in str(e), e
            else:
                raise AssertionError(f"wait_s={bad} was taken")
        assert srv._JOB_WAIT_S <= srv._JOB_WAIT_MAX_S < 60, "some clients drop a call after 60 s"
    finally:
        srv._call = real
        journal.clear()


def server_fake_test_reaper_spares_a_busy_workspace():
    """_last_used was stamped only when a call STARTED, and spawning another workspace
    reaped anything 'idle' past the limit — including a workspace in the middle of a
    long call (open_document allows 7200 s against a 900 s limit). With the limit at
    0.5 s, a 2 s call must survive a spawn 1 s in; once it has finished and really
    sat idle, the reaper still takes it."""
    with _FakePool(_IDLE_REAP_S=0.5):
        out, errs = {}, []

        def busy():
            srv._call_workspace.set("busy")
            try:
                out["r"] = srv._call("sleep", s=2.0)
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        t = threading.Thread(target=busy)
        t.start()
        time.sleep(1.0)                          # past the idle limit, mid-call
        assert "busy" in srv._workers, "the busy workspace did not spawn"
        srv._ensure_worker("other")              # a spawn runs the reaper
        assert "busy" in srv._workers, "a workspace was reaped in the middle of a call"
        t.join(15)
        assert not errs and out.get("r") == {"slept": 2.0}, (errs, out)
        # stamped at call END, not just start: idle is measured from the finish
        idle = next(x["idle_s"] for x in srv.list_workspaces()["workspaces"]
                    if x["name"] == "busy")
        assert idle < 0.5, f"idle_s {idle} counts from the call's start, not its end"
        time.sleep(0.8)                          # now genuinely idle
        srv._ensure_worker("third")
        assert "busy" not in srv._workers, "an idle workspace must still be reaped"


# --- Part A -------------------------------------------------------------------

def worker_test_a_poll_waits_for_the_job():
    """One job_status answers when the job ends, and other calls run while it waits. An agent
    has no clock: polls that answered at once cost it 40 to 60 turns a solve."""
    _reset_pool()
    try:
        job = srv.async_demo_submit(duration_s=3.0, value=2.0)["job_id"]
        assert srv.job_status(job, wait_s=0)["status"] == "running"
        assert srv.job_result(job, wait_s=0.5)["status"] == "running"
        got = {}
        t0 = time.monotonic()
        waiter = threading.Thread(target=lambda: got.update(srv.job_status(job), waited=time.monotonic() - t0))
        waiter.start()
        time.sleep(0.2)
        t = time.monotonic()
        srv.ping()
        assert time.monotonic() - t < 1.0, "a call waited behind the poll"
        waiter.join(20)
        assert got["status"] == "done" and 1.0 < got["waited"] < 6.0, got
        assert srv.job_result(job)["status"] == "done"
    finally:
        _reset_pool()


def worker_test_concurrent_calls_no_protocol_corruption():
    """The regression for the shared-worker hazard: without serialization, two
    threads inside one Worker.call() interleave stdin writes / stdout reads and
    the client raises `id mismatch` / WorkerDied, or returns another call's
    payload. Here N threads mix ping / new_document / mass_properties against the
    single default worker; a fixed pre-built handle gives every mass read a known
    answer, so a crossed read shows up as a wrong value, not just an exception."""
    _reset_pool()
    try:
        # Pre-build one box in the default worker; volume is a known constant that
        # every worker thread will read back concurrently.
        srv.new_document(name="shared")
        box = srv.add_primitive(kind="box", w=10, d=20, h=5)
        handle = box["handle"]
        assert abs(box["volume"] - 1000.0) < 1e-6, box

        n_threads, iters = 8, 25
        errors: list[tuple[str, str]] = []
        bad_values: list[str] = []
        barrier = threading.Barrier(n_threads)

        def worker(tid: int):
            barrier.wait()  # maximise overlap — everyone starts together
            for k in range(iters):
                try:
                    op = k % 3
                    if op == 0:
                        r = srv.ping()
                        if r != "pong":
                            bad_values.append(f"ping[{tid}.{k}] -> {r!r}")
                    elif op == 1:
                        d = srv.new_document(name=f"t{tid}_{k}")
                        if "doc" not in d:
                            bad_values.append(f"new_document[{tid}.{k}] -> {d!r}")
                    else:
                        mp = srv.mass_properties(handle=handle)
                        if abs(mp["volume_mm3"] - 1000.0) > 1e-6:
                            bad_values.append(
                                f"mass[{tid}.{k}] -> {mp['volume_mm3']} (crossed read?)")
                except Exception as e:  # noqa: BLE001 — capture every failure
                    errors.append((f"{tid}.{k}", f"{type(e).__name__}: {e}"))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
        t0 = time.time()
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120.0)
        assert not any(t.is_alive() for t in threads), "a worker thread hung"

        assert not errors, (
            f"{len(errors)} protocol errors under {n_threads}×{iters} concurrent "
            f"calls (expected zero id-mismatch/WorkerDied):\n  "
            + "\n  ".join(f"{w}: {m}" for w, m in errors[:10]))
        assert not bad_values, (
            "crossed / wrong reads under concurrency:\n  " + "\n  ".join(bad_values[:10]))
        print(f"    {n_threads}×{iters} = {n_threads * iters} concurrent calls, "
              f"0 errors ({time.time() - t0:.2f}s)")
    finally:
        _reset_pool()


def worker_test_timeout_on_a_real_worker_respawns_and_is_journaled_unknown():
    """The bug on real FreeCAD: a run_script that outlives a tiny _timeout. The worker
    that ran it must be killed and dropped, the next call must succeed on a FRESH
    worker (empty: the old documents are gone, as the error said), and the journal
    must file the lost call as outcome unknown against the killed worker — not as a
    failure the replay would quietly comment out while the model kept its effect."""
    _reset_pool()
    journal.clear()
    try:
        name = srv.DEFAULT_WORKSPACE
        srv.new_document(name="before_timeout")
        old = srv._workers[name]
        # package-internal run_script (no origin="mcp"), so the agent-code switch
        # does not matter; journaled through the real wrapper
        slow = journal.wrap("run_script",
                            lambda code: srv._call("run_script", _timeout=2.0, code=code),
                            srv._active_workspace, srv._worker_pid, srv._worker_freecad)
        t0 = time.monotonic()
        try:
            slow(code="import time\ntime.sleep(60)\n__result__ = 'late'")
        except client.WorkerTimeout as e:
            assert "UNKNOWN" in str(e), e
        else:
            raise AssertionError("a run_script past its _timeout must raise WorkerTimeout")
        assert time.monotonic() - t0 < 20.0
        assert _dead_soon(old.proc, 10.0), "the timed-out freecadcmd must be killed"
        assert srv._workers.get(name) is not old

        # the next call: a fresh worker, its own reply, none of the old state
        asyncio.run(srv.mcp._tool_manager.call_tool("ping", {}))
        assert srv.ping() == "pong"
        assert srv.list_documents() == [], "a fresh worker holds no documents"
        assert srv._workers[name].proc.pid != old.proc.pid
        srv.new_document(name="after")
        box = srv.add_primitive(kind="box", w=1, d=2, h=3)
        assert abs(box["volume"] - 6.0) < 1e-9, box

        entries = journal.snapshot(name)["entries"]
        lost = next(x for x in entries if x["tool"] == "run_script")
        assert lost["ok"] is None and lost["outcome"] == "unknown", lost
        assert lost["worker_pid"] == old.proc.pid, lost
        later = [x for x in entries if x["seq"] > lost["seq"]]
        assert later and all(x["ok"] for x in later), later
        from ankusdrive import replay
        out = replay.export(entries, workspace=name)
        assert out["outcome_unknown"] == [lost["seq"]] and "GAP" in out["script"], out
    finally:
        journal.clear()
        _reset_pool()


# --- Part B -------------------------------------------------------------------

def worker_test_default_workspace_unchanged():
    """A client that never calls use_workspace behaves exactly as before: the
    current workspace is 'default', calls route to one persistent worker, and
    document state persists across calls."""
    _reset_pool()
    try:
        assert srv._current_workspace == srv.DEFAULT_WORKSPACE
        assert srv.ping() == "pong"
        srv.new_document(name="plain")
        box = srv.add_primitive(kind="box", w=20, d=20, h=20)
        mp = srv.mass_properties(handle=box["handle"])
        assert abs(mp["volume_mm3"] - 8000.0) < 1e-6, mp
        # state persists across calls, and only the default workspace exists
        objs = srv.list_objects()
        assert any(o["name"] == "Box" for o in objs), objs
        ws = srv.list_workspaces()
        assert ws["current"] == "default"
        assert [w["name"] for w in ws["workspaces"]] == ["default"], ws
    finally:
        _reset_pool()


def worker_test_workspaces_isolate_handles():
    """Two workspaces = two freecadcmd processes with independent documents and
    handle registries. Two things prove they don't cross:

      1. Each worker mints handles from its own sequence, so the *string* "box_1"
         exists in both — but in B it resolves to B's own 27000-cube, never A's
         1000-cube. A shared registry would have leaked A's object.
      2. A handle that exists ONLY in A (its cylinder) does not resolve in B at
         all — it raises 'unknown handle'.

    Then switching back to A finds A's document + handle intact."""
    _reset_pool()
    try:
        # Workspace A: a 10-cube AND a cylinder (so A owns a handle B never mints).
        srv.use_workspace("agentA")
        srv.new_document(name="A")
        a_box = srv.add_primitive(kind="box", w=10, d=10, h=10)
        a_cyl = srv.add_primitive(kind="cylinder", r=5, h=10)
        assert abs(a_box["volume"] - 1000.0) < 1e-6

        # Workspace B: only a 30-cube. Its first box reuses the "box_1" string.
        srv.use_workspace("agentB")
        srv.new_document(name="B")
        b_box = srv.add_primitive(kind="box", w=30, d=30, h=30)
        assert abs(b_box["volume"] - 27000.0) < 1e-6
        assert b_box["handle"] == a_box["handle"], (
            "expected the mint sequences to collide on the string — that's the "
            "case that makes independent registries worth proving")

        # (1) The colliding string resolves to B's OWN object, not A's.
        mp_b = srv.mass_properties(handle=a_box["handle"])
        assert abs(mp_b["volume_mm3"] - 27000.0) < 1e-6, (
            f"handle {a_box['handle']!r} in B resolved to {mp_b['volume_mm3']} — "
            f"registries are shared, not isolated")

        # (2) An A-only handle does not exist in B.
        try:
            srv.mass_properties(handle=a_cyl["handle"])
        except RuntimeError as e:
            assert "unknown handle" in str(e).lower(), e
        else:
            raise AssertionError("A-only handle resolved inside workspace B — handles crossed")

        # Back to A: its document + handles are still there and unchanged.
        srv.use_workspace("agentA")
        mp_a = srv.mass_properties(handle=a_box["handle"])
        assert abs(mp_a["volume_mm3"] - 1000.0) < 1e-6, mp_a
        assert abs(srv.mass_properties(handle=a_cyl["handle"])["volume_mm3"]
                   - 3.14159 * 25 * 10) < 1.0

        names = {w["name"] for w in srv.list_workspaces()["workspaces"]}
        assert {"agentA", "agentB"} <= names, names
    finally:
        _reset_pool()


def worker_test_per_call_workspace_pin():
    """Agents that share one server (subagents of one MCP client) cannot rely on
    use_workspace: it is server-wide, so one agent's switch retargets the others.
    The `workspace` argument pins a single call instead. Two threads build in
    their own pinned workspaces while a third keeps flipping use_workspace; each
    must only ever see its own object, and the global selection must not move
    because of a pinned call."""
    _reset_pool()
    errors = []
    stop = threading.Event()
    try:
        def agent(ws, edge):
            try:
                srv.new_document(name=ws, workspace=ws)
                box = srv.add_primitive(kind="box", w=edge, d=edge, h=edge, workspace=ws)
                for _ in range(15):
                    vol = srv.mass_properties(handle=box["handle"], workspace=ws)["volume_mm3"]
                    assert abs(vol - edge ** 3) < 1e-6, f"{ws} read {vol}, expected {edge ** 3}"
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        def flipper():
            while not stop.is_set():
                for ws in ("pinA", "pinB", srv.DEFAULT_WORKSPACE):
                    srv.use_workspace(ws)

        threads = [threading.Thread(target=agent, args=("pinA", 10)),
                   threading.Thread(target=agent, args=("pinB", 30))]
        flip = threading.Thread(target=flipper)
        flip.start()
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        stop.set()
        flip.join(30)
        assert not errors, errors

        srv.use_workspace(srv.DEFAULT_WORKSPACE)
        srv.list_documents(workspace="pinA")
        assert srv._current_workspace == srv.DEFAULT_WORKSPACE
        srv.use_workspace("pinB", workspace="pinA")   # a pinned call never moves the global
        assert srv._current_workspace == srv.DEFAULT_WORKSPACE

        # list_workspaces reports the workspace the call runs in, and the global
        # selection separately.
        ws = srv.list_workspaces(workspace="pinA")
        assert ws["current"] == "pinA" and ws["selected"] == srv.DEFAULT_WORKSPACE, ws
        assert [w["name"] for w in ws["workspaces"] if w["current"]] == ["pinA"], ws
        ws = srv.list_workspaces()
        assert ws["current"] == ws["selected"] == srv.DEFAULT_WORKSPACE, ws

        # Closing your own pinned workspace leaves the global alone; the next call
        # pinned to it gets a fresh worker. Closing the global's workspace resets the
        # global even from a call pinned elsewhere.
        res = srv.close_workspace("pinA", workspace="pinA")
        assert res["closed"] is True and res["current"] == "pinA", res
        assert res["selected"] == srv.DEFAULT_WORKSPACE, res
        assert srv._current_workspace == srv.DEFAULT_WORKSPACE
        assert srv.list_documents(workspace="pinA") == []
        srv.use_workspace("pinB")
        res = srv.close_workspace("pinB", workspace="pinA")
        assert res["current"] == "pinA" and res["selected"] == srv.DEFAULT_WORKSPACE, res
        assert srv._current_workspace == srv.DEFAULT_WORKSPACE

        # Through the MCP entry point, the journal files a pinned call under the
        # workspace it ran in, not the globally selected one.
        import asyncio
        from ankusdrive import journal as _j
        asyncio.run(srv.mcp._tool_manager.call_tool("list_documents", {"workspace": "pinB"}))
        last = _j.snapshot("pinB")["entries"][-1]
        assert last["tool"] == "list_documents", last

        tools = {t.name: t for t in srv.mcp._tool_manager.list_tools()}
        bare = [n for n, t in tools.items() if "workspace" not in t.parameters.get("properties", {})]
        assert not bare, f"tools without a workspace argument: {bare}"
    finally:
        stop.set()
        _reset_pool()


def worker_test_pool_cap_and_close():
    """The pool is capped; claiming past the cap raises rather than leaking
    processes, and close_workspace frees a slot so the next claim succeeds."""
    _reset_pool()
    orig_cap = srv._MAX_WORKSPACES
    srv._MAX_WORKSPACES = 2  # keep the test cheap: only 2 freecadcmd processes
    try:
        srv.use_workspace("w1")
        srv.use_workspace("w2")
        # Pool is full (2/2). A third distinct workspace must be refused.
        try:
            srv.use_workspace("w3")
        except RuntimeError as e:
            assert "pool full" in str(e).lower(), e
        else:
            raise AssertionError("claiming past the cap should have raised")

        # Re-claiming an EXISTING workspace is always fine (no new slot).
        srv.use_workspace("w1")

        # Free a slot, then the third claim succeeds.
        res = srv.close_workspace("w2")
        assert res["closed"] is True, res
        srv.use_workspace("w3")
        names = {w["name"] for w in srv.list_workspaces()["workspaces"]}
        assert names == {"w1", "w3"}, names

        # Closing the current workspace drops us back to default.
        srv.close_workspace("w3")
        assert srv._current_workspace == srv.DEFAULT_WORKSPACE
        assert srv.ping() == "pong"  # default respawns cleanly
    finally:
        srv._MAX_WORKSPACES = orig_cap
        _reset_pool()


# --- runner -------------------------------------------------------------------

def _freecad_available() -> bool:
    try:
        path = client._resolve_freecadcmd()
    except Exception:
        return False
    return bool(path and Path(path).exists())


def _tests():
    global srv
    g = globals()
    pick = lambda prefix: [(n, g[n]) for n in sorted(g)  # noqa: E731
                           if n.startswith(prefix) and callable(g[n])]
    out = pick("fake_test_")
    if importlib.util.find_spec("mcp") is None:
        print(f"  SKIP server-fake and worker tiers — {mcp_skip_reason()}")
        return out
    from ankusdrive import mcp_server
    srv = mcp_server
    out += pick("server_fake_test_")
    if not _freecad_available():
        print("  SKIP worker tier — freecadcmd not resolvable")
    else:
        out += pick("worker_test_")
    return out


def main():
    # An interpreter with `mcp` (and the rest of the host deps), found by probing —
    # not assumed to be the one the runner started (#449). Re-execs, or returns.
    ensure_mcp_interpreter(__file__, needs=HOST_DEPS)
    failures = []
    t_suite = time.time()
    tests = _tests()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:64s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:64s} ({time.time() - t0:.2f}s)")
    total = time.time() - t_suite
    print()
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(tests)}/{len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
