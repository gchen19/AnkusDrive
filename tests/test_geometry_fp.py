"""Geometry fingerprints checked on replay (review item 7).

``ankusdrive/geometry_fp.py`` fingerprints each shape a successful mutating call built
or changed; the worker sends them beside the result, ``client.on_geometry`` hands them
to the journal, and an exported script checks them with ``s.geometry(...)``. Two tiers,
each skipping (and saying so) when its prerequisite is missing:

  * **static** (stdlib, fast lane) — the fingerprint of a stand-in shape (counts,
    mass properties, a vertex hash that ignores vertex order and float noise but not a
    moved vertex; the bounds), the comparison, the client hook, the journal entry
    (and a nested observer), the exported ``s.geometry`` line, ``Session.geometry``
    against a stub, redaction and the ledger digest.
  * **worker** (needs ``mcp`` + FreeCAD) — record a real session, export it, and run
    the script three ways: unchanged (passes); with the hole moved, and with the box
    reproportioned to the same volume (both fail at ``s.geometry``, and both pass with
    the geometry checks left out, which is what a replay used to be); plus the
    switch, and what fingerprinting costs per call.

Run:  .venv/bin/python3 tests/test_geometry_fp.py
"""
import asyncio
import importlib.util
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper
from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402

from ankusdrive import client, geometry_fp as G, journal, journal_store, replay  # noqa: E402


def _shape(points, faces=6, edges=12, volume=8000.0, area=2800.0, length=280.0, solids=1):
    return SimpleNamespace(
        Solids=[0] * solids, Shells=[0] * solids, Faces=[0] * faces, Edges=[0] * edges,
        Vertexes=[SimpleNamespace(Point=SimpleNamespace(x=x, y=y, z=z)) for x, y, z in points],
        Volume=volume, Area=area, Length=length)


def _box(w, d, h, at=(0.0, 0.0, 0.0)):
    x0, y0, z0 = at
    return [(x0 + i * w, y0 + j * d, z0 + k * h) for i in (0, 1) for j in (0, 1) for k in (0, 1)]


# --- static: the fingerprint -----------------------------------------------------------

def test_fingerprint_counts_mass_properties_and_signature():
    fp = G.fingerprint(_shape(_box(40, 20, 10)))
    assert fp["v"] == G.FORMAT and (fp["solids"], fp["faces"], fp["edges"], fp["vertices"]) == (1, 6, 12, 8), fp
    assert fp["volume"] == 8000.0 and fp["area"] == 2800.0 and fp["length"] == 280.0, fp
    assert len(fp["sig"]) == 16 and len(fp["sig2"]) == 16 and fp["sig"] != fp["sig2"], fp
    json.dumps(fp)                                     # it rides a JSON reply


def test_signature_ignores_vertex_order_and_float_noise_not_a_moved_shape():
    pts = _box(40, 20, 10)
    base = G.fingerprint(_shape(pts))
    shuffled = pts[:]
    random.Random(7).shuffle(shuffled)
    assert G.fingerprint(_shape(shuffled))["sig"] == base["sig"], "vertex order is OCC's, not the shape's"
    noisy = [(x + 3e-11, y - 2e-11, z + 1e-11) for x, y, z in pts]
    assert G.compare_one(base, G.fingerprint(_shape(noisy))) == []
    # the same solid, 10 mm along x: same counts, volume, area, length
    moved = G.fingerprint(_shape(_box(40, 20, 10, at=(10.0, 0.0, 0.0))))
    assert G.compare_one(base, moved) == ["vertex positions differ"], G.compare_one(base, moved)
    # 20 x 40 x 10: the same volume, area and edge length too
    turned = G.fingerprint(_shape(_box(20, 40, 10)))
    assert G.compare_one(base, turned) == ["vertex positions differ"]


def test_a_point_on_a_rounding_boundary_still_matches():
    """A coordinate a hair either side of a grid line flips that grid's hash; the
    half-shifted grid's does not flip, and either matching is a match."""
    q = G.QUANTUM
    edge = 5 * q                                       # exactly on a grid-0 boundary
    a = _box(40, 20, 10) + [(edge - 1e-12, 1.0, 1.0)]
    b = _box(40, 20, 10) + [(edge + 1e-12, 1.0, 1.0)]
    fa, fb = G.fingerprint(_shape(a)), G.fingerprint(_shape(b))
    assert fa["sig"] != fb["sig"] and fa["sig2"] == fb["sig2"], (fa, fb)
    assert G.compare_one(fa, fb) == []


def test_bounds_skip_the_costly_fields_and_comparison_uses_what_both_have():
    big = G.fingerprint(_shape(_box(1, 1, 1), faces=10), max_faces=5, max_vertices=4)
    assert "volume" not in big and "sig" not in big and big["faces"] == 10, big
    full = G.fingerprint(_shape(_box(1, 1, 1), faces=10, volume=1.0))
    assert G.compare_one(full, big) == [] and G.compare_one(big, full) == []
    assert G.compare_one(full, {**full, "faces": 11}) == ["faces 11, recorded 10"]
    assert G.compare_one(full, {**full, "v": 99}) == [], "another format is not a difference"


def test_compare_names_each_object_and_a_missing_one():
    rec = {"objects": {"D/Box": G.fingerprint(_shape(_box(40, 20, 10))),
                       "D/Cut": G.fingerprint(_shape(_box(40, 20, 10), faces=7))}}
    got = {"objects": {"D/Box": G.fingerprint(_shape(_box(40, 20, 10), volume=8000.5)),
                       "D/Extra": {"v": 1}}}
    diffs = G.compare(rec, got)
    assert diffs == ["D/Box: volume 8000.5, recorded 8000.0", "D/Cut: not built or changed by this step"], diffs
    assert G.compare(rec, rec) == []


def test_merge_digest_and_switch():
    into = {}
    G.merge(into, {"objects": {"D/A": {"v": 1}}, "omitted": 2})
    G.merge(into, {"objects": {"D/A": {"v": 1, "faces": 6}, "D/B": {"v": 1}}, "omitted": 1})
    G.merge(into, None)
    assert into == {"objects": {"D/A": {"v": 1, "faces": 6}, "D/B": {"v": 1}}, "omitted": 3}, into
    d = G.digest(into)
    assert d.startswith("sha256:") and d == G.digest(json.loads(json.dumps(into))), d
    assert G.digest({}) is None and G.digest(None) is None
    prev = os.environ.get(G.ENV)
    try:
        for v, want in (("0", False), ("off", False), ("1", True), ("", True)):
            os.environ[G.ENV] = v
            assert G.enabled() is want, v
    finally:
        os.environ.pop(G.ENV, None) if prev is None else os.environ.__setitem__(G.ENV, prev)


# --- static: client, journal, export, Session ----------------------------------------

class _Pipe:
    def write(self, _s):
        pass

    def flush(self):
        pass


def _fake_worker(reply):
    w = object.__new__(client.Worker)
    w._call_lock, w._poisoned, w._id = threading.Lock(), None, 0
    w.proc = SimpleNamespace(poll=lambda: None, stdin=_Pipe(), pid=4242)
    w._read_response = lambda timeout=None: {"id": "r1", **reply}
    return w


def test_client_hands_the_reply_geometry_to_the_hook_never_to_the_result():
    geo = {"objects": {"D/Box": {"v": 1, "faces": 6}}}
    seen = []
    token = client.on_geometry.set(seen.append)
    try:
        assert _fake_worker({"result": {"handle": "box_1"}, "geometry": geo}).call("add_primitive") == {"handle": "box_1"}
        assert _fake_worker({"result": {"ok": True}}).call("list_objects") == {"ok": True}
    finally:
        client.on_geometry.reset(token)
    assert seen == [geo], seen
    # a hook that raises never breaks the call
    token = client.on_geometry.set(lambda g: 1 / 0)
    try:
        assert _fake_worker({"result": 1, "geometry": geo}).call("x") == 1
    finally:
        client.on_geometry.reset(token)


def _stub(**fns):
    tools = {n: SimpleNamespace(fn=f) for n, f in fns.items()}
    mgr = SimpleNamespace(_tools=tools)
    journal.apply(SimpleNamespace(_tool_manager=mgr), workspace_of=lambda: "default",
                  worker_pid_of=lambda _ws: 100)
    return lambda name, **kw: tools[name].fn(**kw)


def _emit(geo):
    """What Worker.call does with a reply's geometry."""
    hook = client.on_geometry.get()
    if hook is not None:
        hook(geo)


BOX = {"objects": {"Doc/Box": {"v": 1, "faces": 6, "sig": "a" * 16, "sig2": "b" * 16}}}
CUT = {"objects": {"Doc/Cut": {"v": 1, "faces": 7}}, "omitted": 1}


def test_journal_keeps_the_geometry_on_a_successful_call_only():
    def add_primitive(**kw):
        _emit(BOX)
        return {"handle": "box_1", "volume": 8000.0}

    def boolean_op(**kw):                     # two RPCs: both replies' geometry merge
        _emit(BOX)
        _emit(CUT)
        return {"handle": "cut_1"}

    def pocket(**kw):
        _emit(BOX)
        raise RuntimeError("no face")

    journal.clear()
    try:
        call = _stub(add_primitive=add_primitive, boolean_op=boolean_op, pocket=pocket,
                     list_objects=lambda **kw: [])
        outer = []
        token = client.on_geometry.set(outer.append)     # a replay Session observing
        try:
            call("add_primitive", kind="box")
        finally:
            client.on_geometry.reset(token)
        assert outer == [BOX], "an outer observer must still see the geometry"
        call("boolean_op", op="cut", base="box_1", tool="cyl_1")
        try:
            call("pocket")
        except RuntimeError:
            pass
        call("list_objects")
        ents = {e["tool"]: e for e in journal.snapshot()["entries"]}
        assert ents["add_primitive"]["geometry"] == BOX, ents["add_primitive"]
        assert ents["add_primitive"]["result"] == {"handle": "box_1", "volume": 8000.0}, "the result is unchanged"
        assert ents["boolean_op"]["geometry"] == {"objects": {**BOX["objects"], **CUT["objects"]}, "omitted": 1}
        assert "geometry" not in ents["pocket"] and "geometry" not in ents["list_objects"], ents
        assert client.on_geometry.get() is None, "the hook must be reset after each call"
    finally:
        journal.clear()


def _E(seq, tool, args=None, result=None, geometry=None, ok=True):
    e = {"seq": seq, "tool": tool, "args": args or {}, "ok": ok, "workspace": "default",
         "worker_pid": 10, "txn_depth": 0, "elapsed_s": 0.0}
    if ok:
        e["result"] = result if result is not None else {}
    else:
        e["error"] = "RuntimeError: boom"
    if geometry:
        e["geometry"] = geometry
    return e


def test_export_checks_geometry_right_after_its_call():
    entries = [
        _E(1, "new_document", {"name": "geo"}, {"doc": "geo"}),
        _E(2, "add_primitive", {"kind": "box", "w": 40.0}, {"handle": "box_1", "volume": 8000.0}, BOX),
        _E(3, "add_primitive", {"kind": "cylinder", "r": 3.0}, {"handle": "cyl_1"},
           {"objects": {"Doc/Cylinder": {"v": 1, "faces": 3}}}),
        _E(4, "boolean_op", {"op": "cut", "base": "box_1", "tool": "cyl_1"}, {"handle": "cut_1", "volume": 7700.0}, CUT),
        _E(5, "fillet_edges", {"handle": "cut_1"}, ok=False, geometry=BOX),
        _E(6, "add_primitive", {"kind": "sphere"}, {"handle": "sph_1"},
           {"objects": {"Doc/Sphere": {"v": 1, "faces": 1}}}),
    ]
    out = replay.export(entries)
    script = out["script"]
    compile(script, "<transcript>", "exec")
    body = script.split("with Session() as s:", 1)[1]
    assert body.count("s.geometry(") == 4, body
    # the box step: binding, then the geometry check, then the scalar check
    i_call, i_geo, i_check = body.index("r2 = s.add_primitive"), body.index("'Doc/Box'"), body.index("s.check(r2")
    assert i_call < i_geo < i_check, body
    # a step whose result nothing uses still gets its geometry check
    assert re.search(r"s\.add_primitive\(kind='sphere'\)\n\s+s\.geometry\(\{'objects': \{'Doc/Sphere'", body), body
    assert "'omitted'" not in body, "only the recorded objects are checked"
    assert "s.geometry() (4 step(s))" in script, script.split('"""')[1]
    fail_part = body.split("s.step = 5", 1)[1].split("s.step = 6", 1)[0]
    assert "s.geometry" not in fail_part, "a failed call is a comment, with no check"
    for kw in ({"checkpoints": False}, {"geometry": False}):
        assert "s.geometry" not in replay.export(entries, **kw)["script"], kw


class _Srv:
    def __init__(self, geo):
        self.geo = geo

    def _cleanup(self):
        pass

    def add_primitive(self, **kw):
        if self.geo is not None:
            _emit(self.geo)
        return {"handle": "box_1", "volume": 8000.0}


def test_session_geometry_passes_a_match_and_names_a_difference():
    s = replay.Session(server=_Srv(BOX))
    s.step = 2
    s.add_primitive(kind="box")
    s.geometry(BOX)
    moved = {"objects": {"Doc/Box": {**BOX["objects"]["Doc/Box"], "sig": "c" * 16, "sig2": "d" * 16}}}
    s2 = replay.Session(server=_Srv(moved))
    s2.step = 2
    s2.add_primitive(kind="box")
    for rec, needle in ((BOX, "step 2: geometry differs from the recording: Doc/Box: vertex positions differ"),
                        ({"objects": {"Doc/Other": {"v": 1}}}, "Doc/Other: not built or changed")):
        try:
            s2.geometry(rec)
        except replay.ReplayError as e:
            assert needle in str(e), e
        else:
            raise AssertionError(f"no failure for {rec}")
    s3 = replay.Session(server=_Srv(None))
    s3.add_primitive(kind="box")
    try:
        s3.geometry(BOX)
    except replay.ReplayError as e:
        assert "no geometry came back" in str(e), e
    else:
        raise AssertionError("a step that built nothing must fail its geometry check")
    assert client.on_geometry.get() is None


def test_redaction_hashes_the_object_keys_and_the_ledger_digests_them():
    e = _E(2, "add_primitive", {"kind": "box"}, {"handle": "box_1"}, BOX)
    red = journal_store.redact_entry(e)
    (key, fp), = red["geometry"]["objects"].items()
    assert key != "Doc/Box" and key.startswith("redacted:") and fp == BOX["objects"]["Doc/Box"], red["geometry"]
    assert e["geometry"] == BOX, "redaction copies"
    assert journal_store._geometry_digest(BOX) == G.digest(BOX)
    assert journal_store._geometry_digest({"objects": {}}) is None


def test_journal_store_ledger_carries_the_digest():
    tmp = tempfile.mkdtemp(prefix="geo_ledger_")
    path = os.path.join(tmp, "session-x.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "header", "journal": {}}) + "\n")
        fh.write(json.dumps({"type": "call", **_E(1, "add_primitive", geometry=BOX)}) + "\n")
        fh.write(json.dumps({"type": "call", **_E(2, "list_objects")}) + "\n")
    loaded = journal_store.load(path)
    rows = {r["seq"]: r for r in loaded["ledger"]}
    assert rows[1]["geometry_digest"] == G.digest(BOX) and "geometry_digest" not in rows[2], rows
    assert loaded["entries"][0]["geometry"] == BOX


# --- worker (needs mcp + FreeCAD) ------------------------------------------------------

def _run_tool():
    os.environ.setdefault("ANKUSDRIVE_TOOLSETS", "all")
    from ankusdrive import mcp_server
    call = mcp_server.mcp._tool_manager.call_tool

    def run(_tool, **args):
        return asyncio.run(call(_tool, args))
    return run, mcp_server


def _record_session(run):
    run("new_document", name="geo_replay")
    box = run("add_primitive", kind="box", w=40.0, d=20.0, h=10.0)
    cyl = run("add_primitive", kind="cylinder", r=3.0, h=10.0, placement=[10.0, 10.0, 0.0])
    cut = run("boolean_op", op="cut", base=box["handle"], tool=cyl["handle"])
    run("list_objects")
    return box, cyl, cut


def _replay(script_text, out_dir, name):
    script = Path(out_dir) / f"{name}.py"
    script.write_text(script_text, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(REPO), "ANKUSDRIVE_TOOLSETS": "all"}
    env.pop(G.ENV, None)
    p = subprocess.run([sys.executable, str(script), str(Path(out_dir) / f"{name}_regen")],
                       env=env, cwd=tempfile.gettempdir(),   # not out_dir: see test_rationale
                       capture_output=True, text=True, timeout=300)
    return p.returncode, p.stdout + p.stderr


def worker_test_a_changed_shape_fails_replay_an_identical_one_passes():
    run, mcp_server = _run_tool()
    with tempfile.TemporaryDirectory() as out_dir:
        journal.clear()
        try:
            box, cyl, cut = _record_session(run)
        finally:
            mcp_server._cleanup()
        entries = journal.snapshot("default")["entries"]
        by_tool = {}
        for e in entries:
            by_tool.setdefault(e["tool"], []).append(e)
        box_geo = by_tool["add_primitive"][0]["geometry"]["objects"]
        cut_geo = by_tool["boolean_op"][0]["geometry"]["objects"]
        assert set(box_geo) == {"geo_replay/Box"}, box_geo
        fb = box_geo["geo_replay/Box"]
        assert (fb["solids"], fb["faces"], fb["edges"], fb["vertices"]) == (1, 6, 12, 8), fb
        assert abs(fb["volume"] - 8000.0) < 1e-6 and abs(fb["area"] - 2800.0) < 1e-6, fb
        (ckey, fc), = [(k, v) for k, v in cut_geo.items() if "/Cut" in k]
        assert fc["faces"] == 7 and abs(fc["volume"] - cut["volume"]) < 1e-6, (ckey, fc, cut)
        assert "geometry" not in by_tool["list_objects"][0], "a read-only call fingerprints nothing"
        assert "geometry" not in box and "geometry" not in cut, "tool results are unchanged"

        out = replay.export(entries)
        body = out["script"].split("with Session() as s:", 1)[1]
        assert body.count("s.geometry({") == 3, out["script"]   # box, cylinder, cut
        rc, log = _replay(out["script"], out_dir, "same")
        assert rc == 0, f"an identical replay must pass:\n{log}\n--- script ---\n{out['script']}"

        # The hole 20 mm along x, and the box turned to 20 x 40 x 10: every recorded
        # number (each step's volume) is unchanged, so a replay without the geometry
        # checks passes; with them it stops at the step that built the other shape.
        hole = ("placement=[10.0, 10.0, 0.0]", "placement=[30.0, 10.0, 0.0]", "Cylinder")
        turned = ("w=40.0, d=20.0", "w=20.0, d=40.0", "Box")
        plain = replay.export(entries, geometry=False)["script"]
        for old, new, obj in (hole, turned):
            assert old in out["script"] and old in plain, (old, out["script"])
            rc, log = _replay(plain.replace(old, new), out_dir, f"scalars_{obj}")
            assert rc == 0, f"the scalar checks alone were expected to miss this ({obj}):\n{log}"
            rc, log = _replay(out["script"].replace(old, new), out_dir, f"geometry_{obj}")
            assert rc != 0, f"a changed {obj} must fail the replay:\n{log}"
            assert "geometry differs from the recording" in log and f"geo_replay/{obj}: vertex positions differ" in log, log


def worker_test_switch_off_and_cost_per_call():
    run, mcp_server = _run_tool()
    timings = {}
    prev = os.environ.get(G.ENV)
    try:
        for mode in ("0", "1"):
            os.environ[G.ENV] = mode
            mcp_server._cleanup()                     # the next call spawns a worker with it
            journal.clear()
            run("new_document", name=f"geo_cost_{mode}")
            n, t0 = 0, time.perf_counter()
            for i in range(15):
                b = run("add_primitive", kind="box", w=40.0, d=20.0, h=10.0, placement=[0.0, 0.0, 20.0 * i])
                c = run("add_primitive", kind="cylinder", r=3.0, h=10.0, placement=[10.0, 10.0, 20.0 * i])
                run("boolean_op", op="cut", base=b["handle"], tool=c["handle"])
                n += 3
            timings[mode] = (time.perf_counter() - t0) / n
            with_geo = [e for e in journal.snapshot()["entries"] if "geometry" in e]
            if mode == "0":
                assert with_geo == [], "the switch must turn fingerprinting off"
            else:
                assert len(with_geo) == n, (len(with_geo), n)
    finally:
        mcp_server._cleanup()
        journal.clear()
        os.environ.pop(G.ENV, None) if prev is None else os.environ.__setitem__(G.ENV, prev)
    over_ms = (timings["1"] - timings["0"]) * 1000
    print(f"    per mutating call: {timings['0'] * 1000:.1f} ms off, {timings['1'] * 1000:.1f} ms on "
          f"({over_ms:+.1f} ms) over a document growing to 45 solids")
    assert over_ms < 50.0, timings


def _freecad_available() -> bool:
    try:
        path = client._resolve_freecadcmd()
    except Exception:
        return False
    return bool(path and Path(path).exists())


def _tests():
    g = globals()
    out = [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]
    if importlib.util.find_spec("mcp") is None:
        print(f"  SKIP worker tier — {mcp_skip_reason()}")
    elif not _freecad_available():
        print("  SKIP worker tier — freecadcmd not resolvable")
    else:
        out += [(n, g[n]) for n in sorted(g) if n.startswith("worker_test_")]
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
            print(f"  FAIL {name:66s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:66s} ({time.time() - t0:.2f}s)")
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
