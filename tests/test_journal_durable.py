"""The durable journal (#433): the session journal on disk, opt-in, bounded, exportable.

``ankusdrive/journal_store.py`` appends every tool call the in-memory journal records
(#407) to one JSONL file per session when ``ANKUSDRIVE_JOURNAL_DIR`` is set, and
``journal_export`` / ``ankusdrive journal export`` turn such a file back into the
record ``session_transcript`` gives. Three tiers, each skipping (and saying so) when
its prerequisite is missing:

  * **static** (stdlib, fast lane) — the journal against stub tools: off by default
    writes nothing anywhere; on, a header then one line per call in ``seq`` order with a
    digest of the *full* result; ``run_script`` code verbatim plus its SHA-256 on disk;
    an unwritable directory never breaks (or changes) a tool call and is logged;
    retention caps reap oldest-first but never the live file, a file in its grace
    window, or a foreign file; the per-session size cap keeps arguments and digests;
    redaction hashes paths and names but never ``run_script`` code or handles; the
    config file's ``journal_dir`` / ``[journal] dir`` spellings; and a journal file
    exports to exactly the script the in-memory journal would have produced — also
    through the CLI.
    Formal mode (``ANKUSDRIVE_JOURNAL_FORMAL``): retention deletes nothing across more
    than KEEP restarts, every line is fsync'd, an unwritable journal refuses the call
    before it runs (and a write that fails after it ran is in its result), with no gap
    once the directory recovers; input files are hashed into their entry; OCCT rides
    the FreeCAD identity.
  * **server** (needs ``mcp``) — ``journal_export`` is registered READ_ONLY in ``core``
    with no write-target parameter; calls made through FastMCP land on disk; for
    the live session, ``journal_export`` returns the same script as
    ``session_transcript``; and the real server in formal mode keeps every session,
    fsyncs, reports the mode in ``setup_status`` and refuses an unjournalable call.

Run:  .venv/bin/python3 tests/test_journal_durable.py
"""
import ast
import hashlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "ankusdrive"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper
from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402

from ankusdrive import journal, journal_store, provenance, replay  # noqa: E402

# A worker's `version` result — what it also sends with its ready line (#458).
FREECAD = {"freecad": ["1", "1", "0", "43210 (Git)", "https://example.invalid/FreeCAD.git main",
                       "2026/01/01 00:00:00", "main", "34a9716668b1" + "0" * 28],
           "python": "3.11.14"}
FREECAD_ID = {"version": "1.1.0", "build": "34a9716668b1", "python": "3.11.14"}

_VARS = ("ANKUSDRIVE_JOURNAL_DIR", "ANKUSDRIVE_JOURNAL_REDACT", "ANKUSDRIVE_JOURNAL_KEEP",
         "ANKUSDRIVE_JOURNAL_MAX_MB", "ANKUSDRIVE_JOURNAL_FILE_MAX_MB",
         "ANKUSDRIVE_JOURNAL_GRACE_S", "ANKUSDRIVE_JOURNAL_FORMAL", "ANKUSDRIVE_CONFIG")


class _Env:
    """A scratch directory, a private (absent) config file, the journal vars cleared,
    and fresh journal state. ``dir=True`` also turns the durable journal on there."""

    def __init__(self, on=True, **env):
        self.on, self.env = on, env

    def __enter__(self):
        self.tmp = tempfile.mkdtemp(prefix="journal_durable_")
        self.dir = os.path.join(self.tmp, "journal")
        self.prev = {v: os.environ.get(v) for v in _VARS}
        for v in _VARS:
            os.environ.pop(v, None)
        os.environ["ANKUSDRIVE_CONFIG"] = os.path.join(self.tmp, "config.toml")
        if self.on:
            os.environ["ANKUSDRIVE_JOURNAL_DIR"] = self.dir
        for k, v in self.env.items():
            os.environ[k] = str(v)
        journal.clear()
        journal_store._reset_for_tests()
        return self

    def __exit__(self, *exc):
        for v, val in self.prev.items():
            if val is None:
                os.environ.pop(v, None)
            else:
                os.environ[v] = val
        journal.clear()
        journal_store._reset_for_tests()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def lines(self):
        files = [f for f in os.listdir(self.dir) if f.startswith("session-")]
        assert len(files) == 1, files
        with open(os.path.join(self.dir, files[0]), encoding="utf-8") as fh:
            return [json.loads(x) for x in fh if x.strip()]

    def file(self):
        return journal_store.status()["file"]


class _Stub:
    """A FastMCP stand-in: ``_tool_manager._tools`` of objects with ``fn``."""

    def __init__(self, **fns):
        self._tool_manager = SimpleNamespace(
            _tools={n: SimpleNamespace(fn=f) for n, f in fns.items()})
        self.ws, self.pid = "default", 100

    def apply(self):
        return journal.apply(self, workspace_of=lambda: self.ws,
                             worker_pid_of=lambda _ws: self.pid,
                             freecad_of=lambda _ws: provenance.freecad_identity(FREECAD))

    def call(self, _tool, **kw):
        return self._tool_manager._tools[_tool].fn(**kw)


def _cad_stub():
    """Tools shaped like the real ones (names and results), no FreeCAD."""
    count = {"h": 0}

    def add_primitive(kind="box", w=10.0, d=10.0, h=10.0, r=5.0, placement=None, name=None):
        count["h"] += 1
        return {"handle": f"h{count['h']}", "volume": w * d * h}

    def mass_properties(handle, density=None):
        return {"handle": handle, "volume": 4000.0, "area": 2200.0}

    def run_script(code, timeout=60.0):
        return {"result": 42, "registered": []}

    def h_estimate(**kw):
        return {"h_w_m2k": 7.9, "fidelity": "correlation", "band_pct": 20.0}

    def render_view(handle, **kw):
        return {"png_base64": "A" * 5000}

    def save_document(path, visibility_hygiene=True):
        return {"saved": path}

    def boom(**kw):
        raise RuntimeError("cannot open /srv/alice/client_x/secret.FCStd")

    stub = _Stub(add_primitive=add_primitive, mass_properties=mass_properties,
                 run_script=run_script, h_estimate=h_estimate, render_view=render_view,
                 save_document=save_document, open_document=boom)

    def use_workspace(name):
        stub.ws = name
        return {"workspace": name}
    stub._tool_manager._tools["use_workspace"] = SimpleNamespace(fn=use_workspace)
    stub.apply()
    return stub


CODE = "import math\n__result__ = {'t': 13.2 * math.exp(0.26)}  # the load-bearing step\n"


def _session(stub):
    box = stub.call("add_primitive", kind="box", w=40.0, d=20.0, h=5.0)
    stub.call("mass_properties", handle=box["handle"])
    stub.call("h_estimate", geometry="vertical_plate", length_m=0.1, delta_t_k=175.0)
    stub.call("run_script", code=CODE)
    stub.call("render_view", handle=box["handle"])
    stub.call("save_document", path="/srv/alice/client_x/bracket.FCStd")
    try:
        stub.call("open_document", path="/srv/alice/client_x/secret.FCStd")
    except RuntimeError:
        pass
    return box


# --- static -------------------------------------------------------------------------

def test_off_by_default_writes_nothing():
    with _Env(on=False) as env:
        stub = _cad_stub()
        _session(stub)
        assert journal.snapshot()["count"] == 7, "the in-memory journal still records"
        assert journal_store.journal_dir() is None
        assert os.listdir(env.tmp) == [], f"wrote {os.listdir(env.tmp)} with the journal off"
        assert journal_store.status()["session"] is None, "no session minted while off"
        assert journal_store.append({"seq": 1, "tool": "x", "ok": True}, {}) is False


def test_enabled_writes_header_then_calls_in_order():
    with _Env() as env:
        stub = _cad_stub()
        _session(stub)
        lines = env.lines()
        head, rest = lines[0], lines[1:]
        assert head["type"] == "header" and head["format"] == journal_store.FORMAT
        assert head["env"]["ankusdrive"] and head["env"]["python"], head["env"]
        assert "solvers" not in head["env"], "no solver probes on the tool-call path"
        sid = head["session"]
        assert os.path.basename(env.file()) == f"session-{sid}.jsonl"
        workers = [x for x in rest if x["type"] == "worker"]
        calls = [x for x in rest if x["type"] == "call"]
        assert len(workers) == 1 and workers[0]["freecad"] == FREECAD_ID, \
            ("the worker line carries the FreeCAD identity the live PROVENANCE does", workers)
        assert [c["seq"] for c in calls] == list(range(1, 8)), [c["seq"] for c in calls]
        assert [c["tool"] for c in calls] == [e["tool"] for e in journal.snapshot()["entries"]]
        assert all(c["session"] == sid and c["ts"].endswith("Z") for c in calls)
        render = calls[4]
        assert render["result"]["png_base64"]["__elided__"] == "str", "stored result is compacted"
        full = {"png_base64": "A" * 5000}
        assert render["result_digest"] == journal_store.digest(full), \
            "the digest must be over the full, uncompacted result"
        expected = "sha256:" + hashlib.sha256(json.dumps(
            full, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        assert render["result_digest"] == expected
        failed = calls[6]
        assert not failed["ok"] and "result_digest" not in failed and "secret" in failed["error"]
        # the memory entry carries the same digest (#462), computed once
        mem = journal.snapshot()["entries"][4]
        assert mem["result_digest"] == render["result_digest"], mem


def test_run_script_code_verbatim_and_hashed_on_disk():
    with _Env() as env:
        stub = _cad_stub()
        stub.call("run_script", code=CODE)
        call = [x for x in env.lines() if x["type"] == "call"][0]
        assert call["args"]["code"] == CODE, "run_script code must be on disk verbatim"
        assert call["code_sha256"] == "sha256:" + hashlib.sha256(CODE.encode()).hexdigest()


def test_unwritable_dir_never_breaks_a_tool_call():
    with _Env(on=False) as env:
        blocker = os.path.join(env.tmp, "a_file")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("not a directory")
        os.environ["ANKUSDRIVE_JOURNAL_DIR"] = os.path.join(blocker, "journal")
        seen = []

        class _H(logging.Handler):
            def emit(self, rec):
                seen.append(rec.getMessage())
        h = _H()
        journal_store.log.addHandler(h)
        try:
            stub = _cad_stub()
            box = stub.call("add_primitive", kind="box", w=1.0, d=2.0, h=3.0)
            assert box == {"handle": "h1", "volume": 6.0}, box
            try:
                stub.call("open_document", path="x")
            except RuntimeError as e:
                assert "secret" in str(e), "the tool's own error must come through unchanged"
            else:
                raise AssertionError("the raising tool did not raise")
            for _ in range(3):
                stub.call("mass_properties", handle="h1")
        finally:
            journal_store.log.removeHandler(h)
        assert journal.snapshot()["count"] == 5, "the memory journal is unaffected"
        assert journal_store.status()["errors"] == 5
        assert len(seen) == 1 and "could not write" in seen[0], seen   # logged, not spammed


def _fake_sessions(where, n, *, age_s, size=100, start=0):
    os.makedirs(where, exist_ok=True)
    now = time.time()
    out = []
    for i in range(n):
        p = os.path.join(where, f"session-20260101T00000{i % 10}Z-{start + i}-abcdef.jsonl")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("x" * size)
        t = now - age_s - (n - i) * 10          # later i = newer
        os.utime(p, (t, t))
        out.append(p)
    return out


def test_rotation_caps_oldest_first_never_live_or_in_grace():
    with _Env() as env:
        old = _fake_sessions(env.dir, 5, age_s=7200)
        foreign = os.path.join(env.dir, "notes.jsonl")
        with open(foreign, "w", encoding="utf-8") as fh:
            fh.write("mine")
        os.utime(foreign, (0, 0))
        r = journal_store.reap(env.dir, live=old[0], keep=2, grace_s=3600)
        left = sorted(os.listdir(env.dir))
        assert os.path.exists(old[0]), "the live file is never reaped, even when oldest"
        assert os.path.exists(old[4]) and not os.path.exists(old[3]), left
        assert r["removed"] == 3 and r["kept"] == 2, r
        assert os.path.exists(foreign), "a file the journal did not name is left alone"
        # grace: recent files survive any cap
        recent = _fake_sessions(env.dir, 3, age_s=0, start=50)
        r = journal_store.reap(env.dir, keep=1, grace_s=3600)
        assert all(os.path.exists(p) for p in recent) and r["skipped_in_grace"] >= 2, r
        # the byte cap
        shutil.rmtree(env.dir)
        big = _fake_sessions(env.dir, 4, age_s=7200, size=400_000)
        r = journal_store.reap(env.dir, keep=100, max_mb=1.0, grace_s=3600)
        assert [os.path.exists(p) for p in big] == [False, False, True, True], r


def test_rotation_runs_when_a_session_opens_and_env_tunes_it():
    with _Env(ANKUSDRIVE_JOURNAL_KEEP=3) as env:
        old = _fake_sessions(env.dir, 6, age_s=7200)
        stub = _cad_stub()
        stub.call("add_primitive")
        files = sorted(f for f in os.listdir(env.dir) if f.startswith("session-"))
        assert len(files) == 3, files
        assert os.path.basename(env.file()) in files, "the live session survives its own reap"
        assert all(not os.path.exists(p) for p in old[:4]) and os.path.exists(old[5])


def test_file_disappearing_rewrites_the_header():
    with _Env() as env:
        stub = _cad_stub()
        stub.call("add_primitive")
        os.remove(env.file())
        stub.call("add_primitive")
        lines = env.lines()
        assert lines[0]["type"] == "header" and lines[0].get("reopened") is True, lines[0]
        assert [x["seq"] for x in lines if x["type"] == "call"] == [2]


def test_per_session_cap_keeps_args_and_digest():
    with _Env(ANKUSDRIVE_JOURNAL_FILE_MAX_MB="0.001") as env:     # ~1 KB
        stub = _cad_stub()
        for _ in range(8):
            stub.call("run_script", code=CODE)
        calls = [x for x in env.lines() if x["type"] == "call"]
        elided = [c for c in calls if c.get("result_elided")]
        assert elided, "the cap never engaged"
        for c in elided:
            assert "result" not in c and c["args"]["code"] == CODE and c["result_digest"]
        out = journal_store.export(env.file().split("session-")[1][:-6], provenance=False)
        assert any("size cap" in w for w in out["warnings"]), out["warnings"]


def test_redaction_hashes_names_and_paths_but_never_code():
    with _Env(ANKUSDRIVE_JOURNAL_REDACT="1") as env:
        stub = _cad_stub()
        _session(stub)
        stub.call("add_primitive", kind="box", w=10.0, name="AcmeClientBracket")
        calls = {c["seq"]: c for c in env.lines() if c["type"] == "call"}
        assert env.lines()[0]["journal"]["redact"] is True
        rs = calls[4]
        assert rs["args"]["code"] == CODE, "run_script code is never redacted"
        assert rs["code_sha256"] == "sha256:" + hashlib.sha256(CODE.encode()).hexdigest()
        save = calls[6]
        path = "/srv/alice/client_x/bracket.FCStd"
        want = "redacted:sha256:" + hashlib.sha256(path.encode()).hexdigest()
        assert save["args"]["path"] == want, save["args"]
        assert save["result"]["saved"] == want, "the same value hashes the same in a result"
        assert "alice" not in json.dumps(calls[7]), calls[7]["error"]
        assert calls[8]["args"]["name"].startswith("redacted:sha256:")
        assert calls[8]["args"]["kind"] == "box" and calls[8]["args"]["w"] == 10.0
        assert calls[2]["args"]["handle"] == "h1", "handles are replay linkage, not names"
        assert "alice" not in Path(env.file()).read_text(encoding="utf-8")
        # the digest pins the *unredacted* result
        assert save["result_digest"] == journal_store.digest({"saved": path})
        out = journal_store.export("latest", provenance=False)
        assert out["redacted"] and any("not a runnable replay" in w for w in out["warnings"])
        assert CODE.strip().splitlines()[0] in out["script"]


def test_config_file_spellings():
    with _Env(on=False) as env:
        cfg = os.environ["ANKUSDRIVE_CONFIG"]
        with open(cfg, "w", encoding="utf-8") as fh:
            fh.write(f'journal_dir = "{env.dir.replace(os.sep, "/")}"\n')
        assert journal_store.journal_dir() == os.path.abspath(env.dir)
        time.sleep(0.01)
        with open(cfg, "w", encoding="utf-8") as fh:
            fh.write(f'[journal]\ndir = "{env.dir.replace(os.sep, "/")}"\nredact = true\n'
                     f'keep = 7\n')
        os.utime(cfg, (time.time() + 5, time.time() + 5))     # defeat the mtime cache
        assert journal_store.journal_dir() == os.path.abspath(env.dir)
        assert journal_store.redacting() is True and journal_store.caps()["keep"] == 7
        os.environ["ANKUSDRIVE_JOURNAL_REDACT"] = "0"
        assert journal_store.redacting() is False, "env overrides the config file"
        from ankusdrive import config
        assert config._config_key("ANKUSDRIVE_JOURNAL_DIR") == ("journal_dir",)


def _expected_script(ws, provenance=False):
    """What session_transcript builds from the in-memory journal, minus the server."""
    snap = journal.snapshot(ws)
    prov = _expected_provenance(ws) if provenance else None
    return replay.export(snap["entries"], workspace=ws, truncated=snap["truncated"],
                         provenance=prov)["script"]


def _expected_provenance(ws):
    """session_transcript's PROVENANCE: built from the worker's live `version` result."""
    return provenance.from_entries(journal.snapshot(ws)["entries"], freecad=FREECAD)


def test_export_round_trips_to_the_transcript_script():
    with _Env() as env:
        stub = _cad_stub()
        _session(stub)
        stub.call("use_workspace", name="w2")
        stub.call("add_primitive", kind="cylinder", r=3.0, h=9.0)
        path = env.file()
        sid = os.path.basename(path)[len("session-"):-len(".jsonl")]
        out = journal_store.export(sid, provenance=False)
        assert out["workspace"] == "w2", "default: the workspace current when it ended"
        assert out["script"] == _expected_script("w2")
        out = journal_store.export(sid, workspace="default", provenance=False)
        assert out["script"] == _expected_script("default"), "round trip differs"
        assert CODE in out["script"] or CODE.splitlines()[0] in out["script"]
        assert [r["seq"] for r in out["ledger"]] == list(range(1, 10))
        assert out["ledger"][3]["code_sha256"].startswith("sha256:")
        assert all(r.get("result_digest") for r in out["ledger"] if r["ok"])
        assert out["integrity"] == {"calls": 9, "gaps": [], "bad_lines": 0, "elided": 0}
        assert out["env"]["ankusdrive"] and not out["truncated"]
        # provenance: the recorded env + this machine's solver identities
        out = journal_store.export(sid, workspace="default", provenance=True)
        assert out["provenance"]["env"]["freecad"] == FREECAD_ID, out["provenance"]
        assert out["provenance"] == _expected_provenance("default"), \
            "the on-disk PROVENANCE differs from the live one (#458)"
        assert out["script"] == _expected_script("default", provenance=True)
        # a torn last line and a missing seq are reported, not fatal
        with open(path, "a", encoding="utf-8") as fh:
            fh.write('{"type": "call", "seq": 12, "tool": "ping", "ok": true, "args": {}, '
                     '"workspace": "default", "worker_pid": 100, "txn_depth": 0}\n{"type": "ca')
        out = journal_store.export(sid, workspace="default", provenance=False)
        assert out["integrity"]["bad_lines"] == 1 and out["integrity"]["gaps"] == [[10, 11]]
        assert out["truncated"] and any("missing" in w for w in out["warnings"])


def test_freecad_identity_from_boot_info_and_old_worker_lines():
    """#458: the worker line's FreeCAD dict comes off the worker's boot info — the full
    `version` result when the worker sends it, else the older ``[major, minor, patch]``
    plus Python — and a journal written before #458 (a bare version list) still
    exports its version."""
    assert provenance.freecad_identity(FREECAD) == FREECAD_ID
    assert provenance.freecad_identity(None, ["1", "0", "2"], [3, 11, 14]) == {
        "version": "1.0.2", "python": "3.11.14"}
    assert provenance.freecad_identity(None, None, None) is None
    assert provenance._freecad_version({"freecad": FREECAD_ID}) == FREECAD_ID
    with _Env() as env:
        stub = _cad_stub()
        stub.call("add_primitive")
        path = env.file()
        lines = env.lines()
        for x in lines:
            if x["type"] == "worker":
                x["freecad"] = ["1", "1", "0", "R1", "main"]      # the pre-#458 shape
        Path(path).write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        out = journal_store.export("latest", workspace="default", provenance=True)
        assert out["provenance"]["env"]["freecad"]["version"] == "1.1.0", out["provenance"]


def test_export_rejects_anything_but_a_session_id():
    with _Env():
        for bad in ("../etc/passwd", "/tmp/x.jsonl", "session-x", ""):
            try:
                journal_store.export(bad)
            except ValueError:
                continue
            raise AssertionError(f"export accepted {bad!r}")


def test_cli_export_matches():
    from ankusdrive import cli
    with _Env() as env:
        stub = _cad_stub()
        _session(stub)
        out_py = os.path.join(env.tmp, "t.py")
        cli.main(["journal", "export", env.file(), "-o", out_py, "--no-provenance",
                  "--workspace", "default"])
        assert Path(out_py).read_text(encoding="utf-8") == _expected_script("default")
        out_json = os.path.join(env.tmp, "t.json")
        cli.main(["journal", "export", "latest", "--json", "-o", out_json,
                  "--no-provenance"])
        rec = json.loads(Path(out_json).read_text(encoding="utf-8"))
        assert rec["ledger"] and rec["env"] and rec["script"]
        ast.parse(rec["script"])


def test_journal_py_itself_still_writes_nothing():
    tree = ast.parse((PKG / "journal.py").read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            name = getattr(n.func, "id", None) or getattr(n.func, "attr", None)
            assert name not in {"open", "write_text", "write_bytes", "dump", "mkdir"}, name


# --- formal mode: a record a design review can cite ---------------------------------

class _FsyncSpy:
    """Count ``os.fsync`` calls (the real one still runs) for the duration."""

    def __enter__(self):
        self.real, self.fds = os.fsync, []

        def spy(fd):
            self.fds.append(fd)
            return self.real(fd)
        os.fsync = spy
        return self

    def __exit__(self, *exc):
        os.fsync = self.real


def _session_files(where):
    return sorted(f for f in os.listdir(where) if f.startswith("session-"))


def test_formal_retention_never_deletes_across_restarts():
    """Every MCP client restart is a new session file. With the default caps, restart
    number KEEP+1 deleted the oldest record; in formal mode none is ever reaped."""
    with _Env(ANKUSDRIVE_JOURNAL_FORMAL="1", ANKUSDRIVE_JOURNAL_GRACE_S="0") as env:
        old = _fake_sessions(env.dir, 3, age_s=10 * 86400)
        stub = _cad_stub()
        restarts = journal_store.KEEP + 5
        for _ in range(restarts):
            journal_store._reset_for_tests()   # a new server process: a new session id
            stub.call("add_primitive")         # opens its file, which runs retention
        files = _session_files(env.dir)
        assert len(files) == restarts + 3, f"formal retention deleted sessions: {len(files)}"
        assert all(os.path.exists(p) for p in old), "an old formal record was reaped"
        r = journal_store.reap(env.dir, keep=1, max_mb=0.0001, grace_s=0)
        assert r["removed"] == 0 and r["formal"] is True, r
        assert len(_session_files(env.dir)) == restarts + 3
        head = json.loads(Path(env.file()).read_text(encoding="utf-8").splitlines()[0])
        assert head["journal"]["mode"] == "formal" and head["journal"]["keep"] is None, head
        st = journal_store.status()
        assert st["mode"] == "formal" and st["fsync"] and "never" in st["retention"], st
    # the default is untouched: the same restarts are capped at KEEP
    with _Env(ANKUSDRIVE_JOURNAL_GRACE_S="0", ANKUSDRIVE_JOURNAL_KEEP="4") as env:
        stub = _cad_stub()
        for _ in range(7):
            journal_store._reset_for_tests()
            stub.call("add_primitive")
        assert len(_session_files(env.dir)) == 4, _session_files(env.dir)
        assert journal_store.mode() == "durable"


def test_formal_fsyncs_every_line():
    with _Env(ANKUSDRIVE_JOURNAL_FORMAL="1") as env, _FsyncSpy() as spy:
        stub = _cad_stub()
        stub.call("add_primitive")             # header + worker + call, and the new dir
        first = len(spy.fds)
        assert first >= 2, ("the file's first write and its directory are fsync'd", spy.fds)
        for i in range(5):
            stub.call("mass_properties", handle="h1")
            assert len(spy.fds) == first + i + 1, "every journal line is fsync'd"
        calls = [x for x in env.lines() if x["type"] == "call"]
        assert [c["seq"] for c in calls] == list(range(1, 7)), calls
    with _Env() as env, _FsyncSpy() as spy:     # the default stays a plain append
        stub = _cad_stub()
        for _ in range(3):
            stub.call("add_primitive")
        assert spy.fds == [], "the default (non-formal) journal must not fsync"


def _blocked_dir(env):
    blocker = os.path.join(env.tmp, "a_file")
    with open(blocker, "w", encoding="utf-8") as fh:
        fh.write("not a directory")
    return os.path.join(blocker, "journal")


def test_formal_unwritable_journal_refuses_calls_loudly():
    """A path under a file is unwritable even for root (chmod is not)."""
    with _Env(on=False, ANKUSDRIVE_JOURNAL_FORMAL="1") as env:
        os.environ["ANKUSDRIVE_JOURNAL_DIR"] = _blocked_dir(env)
        ran = []
        stub = _Stub(add_primitive=lambda **kw: ran.append(kw) or {"handle": "h1"},
                     setup_status=lambda **kw: {"journal": journal_store.status()})
        stub.apply()
        try:
            stub.call("add_primitive", kind="box")
        except journal.JournalUnavailable as e:
            assert "NOT run" in str(e) and "a_file" in str(e), str(e)
        else:
            raise AssertionError("formal mode ran a call it could not journal")
        assert ran == [], "the tool must not run when its call cannot be recorded"
        status = stub.call("setup_status")       # exempt: the agent can still diagnose
        assert status["journal"]["mode"] == "formal" and status["journal"]["last_error"]
        mem = journal.snapshot()["entries"]
        assert mem[0]["tool"] == "add_primitive" and mem[0]["rejected"] is True, mem
        # the directory comes back: the next call runs, and the refused call's line,
        # held in memory, lands first — no gap in the record
        os.environ["ANKUSDRIVE_JOURNAL_DIR"] = env.dir
        assert stub.call("add_primitive", kind="box") == {"handle": "h1"} and len(ran) == 1
        calls = [x for x in env.lines() if x["type"] == "call"]
        assert sorted(c["seq"] for c in calls) == [1, 2, 3], calls
        assert calls[0]["rejected"] is True and "NOT run" in calls[0]["error"], calls[0]
        assert journal_store.load(env.file())["gaps"] == []
    with _Env(on=False, ANKUSDRIVE_JOURNAL_FORMAL="1") as env:   # formal, no directory
        stub = _cad_stub()
        try:
            stub.call("add_primitive")
        except journal.JournalUnavailable as e:
            assert "ANKUSDRIVE_JOURNAL_DIR" in str(e), str(e)
        else:
            raise AssertionError("formal mode without a directory ran a call")
        assert "ANKUSDRIVE_JOURNAL_DIR" in journal_store.status()["error"]


def test_formal_write_failure_after_the_call_ran_is_surfaced():
    with _Env(ANKUSDRIVE_JOURNAL_FORMAL="1") as env:
        ran = []
        stub = _Stub(add_primitive=lambda **kw: ran.append("a") or {"handle": "h1"},
                     list_objects=lambda **kw: ran.append("l") or ["Box"])
        stub.apply()
        stub.call("add_primitive")              # the session file is open and fine
        real = journal_store._write_locked

        def full_disk(*a, **kw):
            raise OSError(28, "No space left on device")
        journal_store._write_locked = full_disk
        try:
            out = stub.call("add_primitive")    # passes preflight; its write fails
            assert out["handle"] == "h1" and ran == ["a", "a"], (out, ran)
            assert "RAN" in out["journal_error"] and "No space" in out["journal_error"], out
            try:
                stub.call("list_objects")       # refused: the held line cannot land
            except journal.JournalUnavailable:
                pass
            else:
                raise AssertionError("a call ran while an earlier entry was unwritten")
            assert ran == ["a", "a"]
        finally:
            journal_store._write_locked = real
        assert stub.call("list_objects") == ["Box"], "recovered: the call runs again"
        calls = [x for x in env.lines() if x["type"] == "call"]
        assert sorted(c["seq"] for c in calls) == [1, 2, 3, 4], calls
        assert journal_store.load(env.file())["gaps"] == [], "no hole in the record"
        # a non-dict result has nowhere to carry the warning: the call raises instead
        journal_store._write_locked = full_disk
        try:
            stub.call("list_objects")
        except journal.JournalWriteError as e:
            assert "RAN" in str(e), str(e)
        else:
            raise AssertionError("an unjournaled list result came back silently")
        finally:
            journal_store._write_locked = real


def test_formal_records_a_lost_worker_call_as_outcome_unknown():
    """#538 x formal mode: a call whose worker was lost mid-call (``client.WorkerLost``,
    duck-typed on ``outcome_unknown``) may have changed the model, so the formal journal
    keeps it on disk as ``ok: null`` / ``outcome: "unknown"``, never as a failure, and
    the ledger carries the marker."""
    class Lost(RuntimeError):
        outcome_unknown = True

    def boom(**kw):
        raise Lost("worker timed out; outcome unknown")
    with _Env(ANKUSDRIVE_JOURNAL_FORMAL="1") as env:
        stub = _Stub(add_primitive=lambda **kw: {"handle": "h1"}, pocket=boom)
        stub.apply()
        stub.call("add_primitive")
        try:
            stub.call("pocket", depth=2)
        except Lost:
            pass
        else:
            raise AssertionError("the lost call's error must reach the caller")
        stub.call("add_primitive")             # the journal is still writable after it
        calls = {c["tool"] + str(c["seq"]): c for c in env.lines() if c["type"] == "call"}
        lost = next(c for c in calls.values() if c["tool"] == "pocket")
        assert lost["ok"] is None and lost["outcome"] == "unknown", lost
        assert "outcome unknown" in lost["error"], lost
        loaded = journal_store.load(env.file())
        row = next(r for r in loaded["ledger"] if r["tool"] == "pocket")
        assert row["outcome"] == "unknown" and row["ok"] is None, row
        assert loaded["gaps"] == [], loaded["gaps"]


def test_input_files_are_hashed_into_the_entry():
    with _Env() as env:
        part = os.path.join(env.tmp, "supplier", "bracket.step")
        os.makedirs(os.path.dirname(part))
        data = b"ISO-10303-21;\n" + os.urandom(3 * 1024 * 1024)      # > one chunk
        with open(part, "wb") as fh:
            fh.write(data)
        want = "sha256:" + hashlib.sha256(data).hexdigest()
        stub = _Stub(open_document=lambda path, max_objects=200: {"doc": "bracket"},
                     add_part=lambda **kw: {"name": "Part"},
                     save_document=lambda path, **kw: {"saved": path})
        stub.apply()
        stub.call("open_document", path=part)
        stub.call("add_part", assembly="A", source={"path": part})
        stub.call("save_document", path=part + ".FCStd")   # `path` here is an output
        stub.call("open_document", path=os.path.join(env.tmp, "missing.FCStd"))
        mem = journal.snapshot()["entries"]
        assert mem[0]["input_files"] == [{"arg": "path", "path": part, "sha256": want,
                                          "bytes": len(data)}], mem[0]
        assert mem[1]["input_files"][0]["arg"] == "source.path" and \
            mem[1]["input_files"][0]["sha256"] == want, mem[1]
        assert "input_files" not in mem[2] and "input_files" not in mem[3], mem[2:]
        calls = [x for x in env.lines() if x["type"] == "call"]
        assert calls[0]["input_files"][0]["sha256"] == want, "the hash is on disk too"
        ledger = journal_store.load(env.file())["ledger"]
        assert ledger[0]["input_files"][0]["sha256"] == want, ledger[0]
        script = journal_store.export("latest", provenance=False)["script"]
        assert want in script, "the transcript's Prerequisites carry each input's hash"
    with _Env(ANKUSDRIVE_JOURNAL_REDACT="1") as env:
        part = os.path.join(env.tmp, "secret_client.step")
        Path(part).write_bytes(b"x")
        stub = _Stub(open_document=lambda path, max_objects=200: {"doc": "d"})
        stub.apply()
        stub.call("open_document", path=part)
        rec = [x for x in env.lines() if x["type"] == "call"][0]["input_files"][0]
        assert rec["path"].startswith("redacted:sha256:") and \
            rec["sha256"] == "sha256:" + hashlib.sha256(b"x").hexdigest(), rec


def test_occt_rides_the_freecad_identity():
    boot = {**FREECAD, "occt": "7.8.1"}
    ident = provenance.freecad_identity(boot)
    assert ident == {**FREECAD_ID, "occt": "7.8.1"}, ident
    assert provenance._freecad_version({"freecad": ident}) == ident, "worker line passthrough"
    rec = {"env": {"freecad": ident}, "solvers": {}}
    now = {"env": {"freecad": {**ident, "occt": "7.9.0"}}, "solvers": {}}
    assert any("occt: recorded 7.8.1, now 7.9.0" in x for x in provenance.drift(rec, now))
    with _Env() as env:
        stub = _Stub(add_primitive=lambda **kw: {"handle": "h1"})
        journal.apply(stub, workspace_of=lambda: "default", worker_pid_of=lambda _ws: 7,
                      freecad_of=lambda _ws: provenance.freecad_identity(boot))
        stub.call("add_primitive")
        worker = [x for x in env.lines() if x["type"] == "worker"][0]
        assert worker["freecad"]["occt"] == "7.8.1", worker


# --- server (needs mcp) -------------------------------------------------------------

def server_test_journal_export_registered_read_only_core():
    src = (PKG / "mcp_server.py").read_text(encoding="utf-8")
    fns = {n.name: n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)}
    fn = fns["journal_export"]
    for a in fn.args.args + fn.args.kwonlyargs:
        assert not any(w in a.arg for w in ("path", "file", "dir", "out")), a.arg
    from ankusdrive import tool_annotations as ta, toolsets as ts
    assert "journal_export" in ta.READ_ONLY and ta.hints_for("journal_export")["readOnlyHint"]
    assert "journal_export" in ts.FAMILIES["core"]
    assert replay.SKIP_TOOLS.get("journal_export"), "exports must not replay themselves"


def server_test_live_session_export_matches_session_transcript():
    import asyncio
    os.environ.setdefault("ANKUSDRIVE_TOOLSETS", "all")
    from ankusdrive import mcp_server
    tools = mcp_server.mcp._tool_manager._tools
    with _Env() as env:
        listing = tools["journal_export"].fn()
        assert listing["enabled"] and listing["sessions"] == [], listing
        asyncio.run(mcp_server.mcp._tool_manager.call_tool("list_workspaces", {}))
        try:
            asyncio.run(mcp_server.mcp._tool_manager.call_tool("use_workspace", {"name": ""}))
        except Exception:
            pass
        bad = {"geometry": "vertical_plate", "length_m": 0.1, "delta_t_k": 175.0}
        try:        # #457: refused at argument validation, never reaches the tool
            asyncio.run(mcp_server.mcp._tool_manager.call_tool("h_estimate", bad))
        except Exception:
            pass
        sid = journal_store.status()["session"]
        listing = tools["journal_export"].fn()
        assert [s["session"] for s in listing["sessions"]] == [sid] and \
            listing["sessions"][0]["live"] and "file" not in listing["sessions"][0]
        # unjournaled, so the transcript call itself is not one of the calls compared
        want = tools["session_transcript"].fn.__wrapped__(provenance=False)["script"]
        got = tools["journal_export"].fn(session=sid, provenance=False)
        assert got["script"] == want, "journal_export differs from session_transcript"
        assert "file" not in got, "the MCP result does not name a local path"
        calls = [x for x in env.lines() if x["type"] == "call"]
        tools = [x["tool"] for x in calls]
        assert tools[:4] == ["journal_export", "list_workspaces", "use_workspace",
                             "h_estimate"], tools
        rej = calls[3]
        assert rej["seq"] == 4 and rej["ok"] is False and rej["rejected"] is True, rej
        assert rej["args"] == bad and "characteristic_mm" in rej["error"], rej
        assert "h_estimate" not in got["script"], "a rejected call is not replayed"


def server_test_formal_real_server_session_survives_restarts():
    """The real mcp_server in formal mode: every call through FastMCP is fsync'd to its
    session file, more than KEEP server sessions all survive, setup_status reports the
    mode, and an unwritable journal makes the real tool call fail before it runs."""
    import asyncio
    os.environ.setdefault("ANKUSDRIVE_TOOLSETS", "all")
    from ankusdrive import mcp_server
    call = mcp_server.mcp._tool_manager.call_tool
    with _Env(ANKUSDRIVE_JOURNAL_FORMAL="1", ANKUSDRIVE_JOURNAL_GRACE_S="0") as env:
        with _FsyncSpy() as spy:
            assert mcp_server._journal.start_session() == {"journal_mode": "formal"}
            asyncio.run(call("list_workspaces", {}))
            asyncio.run(call("list_workspaces", {}))
        lines = env.lines()
        assert lines[0]["type"] == "header" and lines[0]["journal"]["mode"] == "formal"
        assert [x["tool"] for x in lines if x["type"] == "call"] == ["list_workspaces"] * 2
        assert len(spy.fds) >= 3, ("header and both calls fsync'd", spy.fds)
        for _ in range(journal_store.KEEP + 3):    # each a new server session
            journal_store._reset_for_tests()
            journal.clear()
            mcp_server._journal.start_session()
            asyncio.run(call("list_workspaces", {}))
        assert len(_session_files(env.dir)) == journal_store.KEEP + 4, \
            "formal sessions were reaped"
        report = asyncio.run(call("setup_status", {}))
        text = json.dumps(report, default=str)
        assert '"mode": "formal"' in text and '"fsync": true' in text, text[:400]
        os.environ["ANKUSDRIVE_JOURNAL_DIR"] = _blocked_dir(env)
        journal_store._reset_for_tests()
        err = mcp_server._journal.start_session()
        assert err["journal_mode"] == "formal" and "a_file" in err["journal_error"], err
        try:
            asyncio.run(call("use_workspace", {"name": "formal_probe"}))
        except Exception as e:
            assert "NOT run" in str(e), e
        else:
            raise AssertionError("the real server ran a call formal mode could not record")
        assert mcp_server._current_workspace != "formal_probe", "the refused call ran"


def _tests():
    g = globals()
    out = [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]
    if importlib.util.find_spec("mcp") is None:
        print(f"  SKIP server tier — {mcp_skip_reason()}")
        return out
    out += [(n, g[n]) for n in sorted(g) if n.startswith("server_test_")]
    return out


def main():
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
            print(f"  FAIL {name:56s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:56s} ({time.time() - t0:.2f}s)")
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
