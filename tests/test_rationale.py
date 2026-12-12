"""Rationale and requirement ids on model changes (review item 8).

``note_rationale`` records why the agent is about to change the model and which
requirements the change serves; the journal attaches the note to the next successful
model change in that workspace (``ankusdrive/rationale.py``), and from there it reaches
the durable journal's ledger, a saved ``.FCStd``'s provenance and the replay script.
Two tiers, each skipping (and saying so) when its prerequisite is missing:

  * **static** (stdlib, fast lane) — validation, which calls a note explains, the
    journal's attachment rules (reads and failures keep the note waiting, a second note
    replaces the first, a handle note attaches to nothing, workspaces do not share),
    the script comments, the ledgers, redaction, and the tool's registration and cost.
  * **worker** (needs ``mcp`` + FreeCAD) — a real session through the MCP tools with
    the on-disk journal on: the notes land on the right steps, the replay script
    carries them as comments and still runs, and both ledgers (the journal file's and
    the one saved inside the ``.FCStd``) carry them.

Run:  .venv/bin/python3 tests/test_rationale.py
"""
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper
from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402

from ankusdrive import (client, fcstd_provenance, journal, journal_store,  # noqa: E402
                        rationale as R, replay, tool_annotations, toolsets)


# --- static: validation and what a note explains ----------------------------------------

def test_validate_normalizes_and_refuses_what_a_record_cannot_carry():
    n = R.validate("  Clear the M6 head;\n\twall stays >= 2 mm ", ["REQ-12", "REQ-7", "REQ-12"])
    assert n == {"text": "Clear the M6 head; wall stays >= 2 mm", "req_ids": ["REQ-12", "REQ-7"]}, n
    assert R.validate("x", "SRS-4.2.1")["req_ids"] == ["SRS-4.2.1"], "one id as a string"
    assert R.validate("x", ["ACME/PRD#7", "jira:ENG-881"], handle="cut_1") == {
        "text": "x", "req_ids": ["ACME/PRD#7", "jira:ENG-881"], "handle": "cut_1"}
    for bad, why in ((("",), "non-empty"), (("   ",), "non-empty"), ((None,), "non-empty"),
                     (("x" * (R.MAX_TEXT + 1),), "under"),
                     (("x", ["REQ 12"]), "not an id"), (("x", [12]), "not an id"),
                     (("x", ["-x"]), "not an id"), (("x", {"a": 1}), "list"),
                     (("x", [f"R{i}" for i in range(R.MAX_IDS + 1)]), "at most"),
                     (("x", None, ""), "handle")):
        try:
            R.validate(*bad)
        except ValueError as e:
            assert why in str(e), (bad, e)
        else:
            raise AssertionError(f"validate{bad!r} must refuse")


def test_a_note_explains_model_changes_not_reads_or_plumbing():
    for tool in ("add_primitive", "pocket", "boolean_op", "fillet_edges", "set_property",
                 "transform", "save_document", "fem_mesh", "open_document", "run_script"):
        assert R.explains(tool), tool
    for tool in ("list_objects", "measure_distance", "bounding_box", "note_rationale",
                 "transaction_open", "transaction_commit", "transaction_abort",
                 "use_workspace", "register_handle", "set_active_document", "render_job",
                 "job_status", "session_transcript"):
        assert not R.explains(tool), tool
    known = set(tool_annotations.READ_ONLY) | set(tool_annotations.ADDITIVE) | set(tool_annotations.DESTRUCTIVE)
    assert R.NOT_A_CHANGE <= known, R.NOT_A_CHANGE - known


# --- static: the journal ----------------------------------------------------------------

def _note(rationale, req_ids=None, handle=None, **_kw):
    n = R.validate(rationale, req_ids, handle)
    return {"rationale": n["text"], "req_ids": n["req_ids"],
            **({"handle": n["handle"]} if "handle" in n else {}),
            "applies_to": n.get("handle", "next model change"), "replaced": False}


def _stub(workspace=lambda: "default", **fns):
    tools = {n: SimpleNamespace(fn=f) for n, f in fns.items()}
    journal.apply(SimpleNamespace(_tool_manager=SimpleNamespace(_tools=tools)),
                  workspace_of=workspace, worker_pid_of=lambda _ws: 100)
    return lambda name, **kw: tools[name].fn(**kw)


def _boom(**_kw):
    raise RuntimeError("no face")


def test_the_journal_attaches_a_note_to_the_next_successful_change_only():
    journal.clear()
    try:
        call = _stub(note_rationale=_note, add_primitive=lambda **kw: {"handle": "box_1"},
                     pocket=_boom, list_objects=lambda **kw: [],
                     transaction_open=lambda **kw: {"ok": True},
                     fillet_edges=lambda **kw: {"handle": "fillet_1"})
        call("note_rationale", rationale="Envelope from the mount", req_ids=["REQ-1"])
        assert journal.pending("default")["text"] == "Envelope from the mount"
        call("list_objects")                       # a read: still waiting
        call("transaction_open")                   # plumbing: still waiting
        try:
            call("pocket", depth=4)                # failed and rolled back: still waiting
        except RuntimeError:
            pass
        call("add_primitive", kind="box")          # the change it explains
        call("fillet_edges", radius=1.0)           # nothing pending any more
        assert journal.pending("default") is None
        e = journal.snapshot()["entries"]
        by = {x["tool"]: x for x in e}
        note_seq = by["note_rationale"]["seq"]
        assert by["note_rationale"]["rationale"] == {"text": "Envelope from the mount", "req_ids": ["REQ-1"]}
        assert by["add_primitive"]["rationale"] == {
            "text": "Envelope from the mount", "req_ids": ["REQ-1"], "noted_at": note_seq}, by["add_primitive"]
        for t in ("list_objects", "transaction_open", "pocket", "fillet_edges"):
            assert "rationale" not in by[t], (t, by[t])
        assert by["add_primitive"]["result"] == {"handle": "box_1"}, "the result is untouched"
    finally:
        journal.clear()


def test_a_second_note_replaces_a_handle_note_waits_for_nothing_workspaces_apart():
    journal.clear()
    current = ["default"]
    try:
        call = _stub(workspace=lambda: current[0], note_rationale=_note,
                     add_primitive=lambda **kw: {"handle": "box_1"})
        call("note_rationale", rationale="first idea")
        call("note_rationale", rationale="second idea", req_ids=["REQ-2"])
        call("note_rationale", rationale="the wall stays 2 mm", handle="box_0")
        current[0] = "other"
        call("add_primitive", kind="box")          # another workspace: not this note
        current[0] = "default"
        call("add_primitive", kind="box")
        e = journal.snapshot()["entries"]
        notes = [x for x in e if x["tool"] == "note_rationale"]
        adds = [x for x in e if x["tool"] == "add_primitive"]
        assert notes[2]["rationale"] == {"text": "the wall stays 2 mm", "req_ids": [], "handle": "box_0"}
        assert "rationale" not in adds[0], adds[0]
        assert adds[1]["rationale"]["text"] == "second idea" and adds[1]["rationale"]["noted_at"] == notes[1]["seq"], adds[1]
    finally:
        journal.clear()


# --- static: the script, the ledgers, redaction -----------------------------------------

def _E(seq, tool, args=None, result=None, ok=True, rationale=None):
    e = {"seq": seq, "tool": tool, "args": args or {}, "ok": ok, "workspace": "default",
         "worker_pid": 10, "txn_depth": 0, "elapsed_s": 0.0}
    if ok:
        e["result"] = result if result is not None else {}
    else:
        e["error"] = "RuntimeError: boom"
    if rationale:
        e["rationale"] = rationale
    return e


def _session_entries():
    why = {"text": "Clear the M6 head; the wall stays at least 2 mm", "req_ids": ["REQ-12", "REQ-7"]}
    return [
        _E(1, "new_document", {"name": "p"}, {"doc": "p"}),
        _E(2, "note_rationale", {"rationale": why["text"], "req_ids": why["req_ids"]},
           _note(why["text"], why["req_ids"]), rationale=why),
        _E(3, "add_primitive", {"kind": "box"}, {"handle": "box_1", "volume": 8000.0},
           rationale={**why, "noted_at": 2}),
        _E(4, "note_rationale", {"rationale": "Datum A is the mounting face", "handle": "box_1"},
           _note("Datum A is the mounting face", handle="box_1"),
           rationale={"text": "Datum A is the mounting face", "req_ids": [], "handle": "box_1"}),
        _E(5, "note_rationale", {"rationale": "Thought about a fillet, did not"},
           _note("Thought about a fillet, did not"),
           rationale={"text": "Thought about a fillet, did not", "req_ids": []}),
    ]


def test_the_script_carries_each_note_as_a_comment_and_still_compiles():
    out = replay.export(_session_entries())
    script = out["script"]
    compile(script, "<transcript>", "exec")
    lines = [ln.strip() for ln in script.splitlines()]
    i = lines.index("s.step = 3")
    assert lines[i - 2:i] == ["# Why: Clear the M6 head; the wall stays at least 2 mm",
                              "# Requirements: REQ-12, REQ-7"], lines[i - 3:i + 1]
    assert lines.count("# Why: Clear the M6 head; the wall stays at least 2 mm") == 1, \
        "an attached note is printed once, above its step, not again where it was made"
    assert "# Why (about box_1): Datum A is the mounting face" in lines, script
    assert any(ln.startswith("# Why (no model change in this script followed this note): Thought")
               for ln in lines), script
    assert not any("note_rationale(" in ln for ln in lines), "a note is never replayed as a call"
    assert "Each '# Why:' comment (3) is the agent's own note" in script, script
    reasons = {s["seq"]: s["reason"] for s in out["skipped"]}
    assert all("design note" in reasons[s] for s in (2, 4, 5)), reasons
    assert out["exported"] == 2, out


def test_a_note_whose_step_is_not_in_the_script_stays_where_it_was_made():
    why = {"text": "Clear the M6 head", "req_ids": ["REQ-12"]}
    entries = [
        _E(1, "new_document", {"name": "p"}, {"doc": "p"}),
        _E(2, "transaction_open"),
        _E(3, "note_rationale", {"rationale": why["text"]}, _note(why["text"], why["req_ids"]),
           rationale=why),
        _E(4, "add_primitive", {"kind": "box"}, {"handle": "box_1"}, rationale={**why, "noted_at": 3}),
        _E(5, "transaction_abort"),
    ]
    script = replay.export(entries, prune_aborted=True)["script"]
    compile(script, "<transcript>", "exec")
    assert "s.step = 4" not in script, script
    assert "# Why (no model change in this script followed this note): Clear the M6 head" in script, script
    kept = replay.export(entries)["script"]
    assert "# Why: Clear the M6 head" in kept and "followed this note" not in kept, kept


def test_a_long_note_wraps_into_comment_lines():
    text = "word " * 120
    lines = R.comment_lines({"text": text, "req_ids": [f"REQ-{i}" for i in range(30)]})
    assert all(ln.startswith("#") and len(ln) <= 84 for ln in lines), lines
    assert lines[0].startswith("# Why: ") and any(ln.startswith("# Requirements: REQ-0, ") for ln in lines)


def test_both_ledgers_carry_the_note_and_redaction_hashes_its_words():
    entries = _session_entries()
    tmp = tempfile.mkdtemp(prefix="rationale_ledger_")
    path = os.path.join(tmp, "session-x.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "header", "journal": {}}) + "\n")
        for e in entries:
            fh.write(json.dumps({"type": "call", **e}) + "\n")
    rows = {r["seq"]: r for r in journal_store.load(path)["ledger"]}
    assert rows[3]["rationale"]["req_ids"] == ["REQ-12", "REQ-7"] and rows[3]["rationale"]["noted_at"] == 2, rows[3]
    assert rows[4]["rationale"]["handle"] == "box_1" and "rationale" not in rows[1], rows

    rec = fcstd_provenance.build(entries, doc="p", workspace="default", worker_pid=10, redact=False)
    frows = {r["seq"]: r for r in rec["ledger"]}
    assert frows[3]["rationale"]["text"].startswith("Clear the M6"), frows
    assert "# Why: Clear the M6 head" in rec["script"], rec["script"]

    red = journal_store.redact_entry(entries[2])
    assert red["rationale"]["text"].startswith("redacted:") and red["rationale"]["noted_at"] == 2, red
    assert all(r.startswith("redacted:") for r in red["rationale"]["req_ids"]), red
    rn = journal_store.redact_entry(entries[3])
    assert rn["rationale"]["handle"] == "box_1", "a handle is replay linkage, never hashed"
    assert rn["args"]["rationale"].startswith("redacted:"), rn["args"]
    assert entries[2]["rationale"]["text"].startswith("Clear"), "redaction copies"


def test_the_tool_is_registered_once_in_the_intent_family_off_the_bundle_budget():
    fams = [f for f, tools in toolsets.FAMILIES.items() if R.TOOL in tools]
    assert fams == ["intent"], fams
    assert "intent" not in toolsets.BUNDLE_DEFAULT, "the bundle default's tools/list stays as it was"
    assert R.TOOL in tool_annotations.ADDITIVE and R.TOOL in replay.SKIP_TOOLS


# --- worker (needs mcp + FreeCAD) -------------------------------------------------------

def _run_tool():
    os.environ.setdefault("ANKUSDRIVE_TOOLSETS", "all")
    from ankusdrive import mcp_server
    call = mcp_server.mcp._tool_manager.call_tool

    def run(_tool, **args):
        return asyncio.run(call(_tool, args))
    return run, mcp_server


def _fails(run, _tool, **args):
    try:
        run(_tool, **args)
    except Exception as e:
        return str(e)
    raise AssertionError(f"{_tool}({args}) was expected to fail")


def worker_test_notes_reach_the_steps_the_script_and_both_ledgers():
    run, mcp_server = _run_tool()
    with tempfile.TemporaryDirectory() as tmp:
        jdir = os.path.join(tmp, "journal")
        prev = os.environ.get("ANKUSDRIVE_JOURNAL_DIR")
        os.environ["ANKUSDRIVE_JOURNAL_DIR"] = jdir
        journal_store._reset_for_tests()
        journal.clear()
        try:
            run("new_document", name="why_part")
            n1 = run("note_rationale", rationale="40 x 20 x 10 envelope from the mount drawing",
                     req_ids=["REQ-1"])
            assert n1 == {"rationale": "40 x 20 x 10 envelope from the mount drawing",
                          "req_ids": ["REQ-1"], "applies_to": "next model change",
                          "replaced": False}, n1
            box = run("add_primitive", kind="box", w=40.0, d=20.0, h=10.0)
            run("list_objects")
            run("note_rationale", rationale="M6 clearance hole", req_ids=["REQ-12", "REQ-7"])
            err = _fails(run, "boolean_op", op="cut", base=box["handle"], tool="no_such_handle")
            assert err, err
            cyl = run("add_primitive", kind="cylinder", r=3.3, h=10.0, placement=[10.0, 10.0, 0.0])
            cut = run("boolean_op", op="cut", base=box["handle"], tool=cyl["handle"])
            n3 = run("note_rationale", rationale="Bottom face is datum A", handle=cut["handle"])
            assert n3["applies_to"] == cut["handle"] and n3["replaced"] is False, n3
            assert "no handle 'nope'" in _fails(run, "note_rationale", rationale="x", handle="nope")
            assert "not an id" in _fails(run, "note_rationale", rationale="x", req_ids=["REQ 1"])
            fcstd = os.path.join(tmp, "why_part.FCStd")
            run("save_document", path=fcstd, attach_provenance=True)
        finally:
            mcp_server._cleanup()
            if prev is None:
                os.environ.pop("ANKUSDRIVE_JOURNAL_DIR", None)
            else:
                os.environ["ANKUSDRIVE_JOURNAL_DIR"] = prev
        entries = journal.snapshot("default")["entries"]
        journal.clear()
        journal_store._reset_for_tests()

        by = {}
        for e in entries:
            by.setdefault(e["tool"], []).append(e)
        notes = [e for e in by["note_rationale"] if e["ok"]]
        assert len(notes) == 3 and len(by["note_rationale"]) == 5, by["note_rationale"]
        box_e, cyl_e = by["add_primitive"]
        assert box_e["rationale"] == {"text": "40 x 20 x 10 envelope from the mount drawing",
                                      "req_ids": ["REQ-1"], "noted_at": notes[0]["seq"]}, box_e
        assert cyl_e["rationale"]["req_ids"] == ["REQ-12", "REQ-7"] and \
            cyl_e["rationale"]["noted_at"] == notes[1]["seq"], "a failed cut must leave the note waiting"
        failed_cut, good_cut = by["boolean_op"]
        assert not failed_cut["ok"] and "rationale" not in failed_cut and "rationale" not in good_cut
        assert "rationale" not in by["list_objects"][0] and "rationale" not in by["save_document"][0]

        # the replay script: comments above the steps, and it still runs
        out = replay.export(entries)
        lines = [ln.strip() for ln in out["script"].splitlines()]
        i = lines.index(f"s.step = {cyl_e['seq']}")
        assert lines[i - 2:i] == ["# Why: M6 clearance hole", "# Requirements: REQ-12, REQ-7"], lines[i - 3:i + 1]
        assert f"# Why (about {cut['handle']}): Bottom face is datum A" in lines, out["script"]
        script = Path(tmp) / "why.py"
        script.write_text(out["script"], encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(REPO), "ANKUSDRIVE_TOOLSETS": "all"}
        env.pop("ANKUSDRIVE_JOURNAL_DIR", None)
        # Not cwd=tmp: the script and the FreeCAD worker it spawns inherit the working
        # directory, and Windows cannot remove a directory that is any process's current
        # directory, so a process from that tree still winding down when the with-block
        # ends failed cleanup with WinError 32. Every path the script needs is passed absolute.
        p = subprocess.run([sys.executable, str(script), str(Path(tmp) / "regen")], env=env,
                           cwd=tempfile.gettempdir(), capture_output=True, text=True, timeout=300)
        assert p.returncode == 0, f"the annotated script must replay:\n{p.stdout}{p.stderr}\n{out['script']}"

        # the on-disk journal's ledger
        (sess,) = journal_store.sessions(jdir)
        rows = {r["seq"]: r for r in journal_store.load(sess["file"])["ledger"]}
        assert rows[box_e["seq"]]["rationale"]["req_ids"] == ["REQ-1"], rows[box_e["seq"]]
        assert rows[cyl_e["seq"]]["rationale"]["text"] == "M6 clearance hole"
        assert rows[notes[2]["seq"]]["rationale"]["handle"] == cut["handle"]

        # the ledger and script saved inside the .FCStd
        rec = fcstd_provenance.read(fcstd)
        frows = {r["seq"]: r for r in rec["ledger"]}
        assert frows[cyl_e["seq"]]["rationale"]["req_ids"] == ["REQ-12", "REQ-7"], frows
        assert frows[box_e["seq"]]["rationale"]["noted_at"] == notes[0]["seq"], frows
        assert "# Why: M6 clearance hole" in rec["script"], rec["script"]


def worker_test_the_tool_costs_one_definition_on_a_full_install_and_none_on_the_bundle():
    run, mcp_server = _run_tool()
    try:
        tools = asyncio.run(mcp_server.mcp.list_tools())
    finally:
        mcp_server._cleanup()
    (t,) = [t for t in tools if t.name == R.TOOL]
    wire = t.model_dump(mode="json", by_alias=True, exclude_none=True)   # as tools/list sends it
    cost = len(json.dumps(wire))
    print(f"    note_rationale's tools/list entry: {cost} characters (~{cost // 4} tokens)")
    assert cost < 2000, cost
    ann = wire.get("annotations") or {}
    assert ann.get("readOnlyHint") is False and ann.get("destructiveHint") is False, ann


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
            print(f"  FAIL {name:70s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:70s} ({time.time() - t0:.2f}s)")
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
