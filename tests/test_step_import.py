"""Interchange import and assembly scaling (issue #498).

`open_document` used to open FreeCAD documents only: a STEP file died inside FreeCAD
with "Invalid project file ... iostream error". The OCP Evenstar radio unit — a real
200 MB STEP assembly — is what showed that, and two bugs behind it. This file pins
all three on geometry small enough for the normal suite; the heavy fixture itself is
exercised by tests/test_ocp_evenstar.py (opt-in).

  * a STEP assembly imports WITH its product structure — an App::Part tree of named
    leaf parts — and the reply summarises it instead of listing every object;
  * each placement applies exactly once. A directly placed part (which every
    imported instance is) used to be moved twice, so `interference_check` reported
    clashes between parts that are nowhere near each other, and missed real ones;
  * `bom_extract` groups an imported assembly's instances by congruent geometry
    (an importer makes one object per instance, so identity-by-object gives a BOM
    with a row per placement);
  * `interference_check` has a bounding-box broad phase: its cost follows the
    number of NEIGHBOURING pairs, not the square of the part count;
  * inside a housing (#528) a pair whose surfaces cannot meet costs no boolean, a
    large part takes its small neighbours a group at a time, and a time budget
    returns what was checked instead of hanging;
  * what cannot be imported is refused by name.

Run: python3 tests/test_step_import.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker  # noqa: E402

_PASS = _FAIL = 0


def _check(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


# An assembly written the way a CAD system writes one: named products, each
# instance placed by the assembly (rotated as well as moved, because a placement
# applied twice only shows up when it is not a pure translation from the origin).
_WRITE_ASSEMBLY = r'''
import FreeCAD as App, Part, Import
doc = App.newDocument("Src")
asm = doc.addObject("App::Part", "Rack")
def box(name, size, pos, yaw=0.0):
    o = doc.addObject("Part::Box", name)
    o.Label = name
    o.Length, o.Width, o.Height = size
    o.Placement = App.Placement(App.Vector(*pos), App.Rotation(yaw, 0, 0))
    asm.addObject(o)
    return o
box("Plate", (100, 60, 4), (0, 0, 0))
box("BlockA", (10, 10, 10), (200, 50, 0), 180.0)     # far away, rotated
box("BlockB", (10, 10, 10), (300, 50, 0), 180.0)     # far away, rotated
box("Peg", (10, 10, 10), (20, 20, 2), 90.0)          # sinks 2 mm into the plate
doc.recompute()
Import.export([asm], PATH)
App.closeDocument(doc.Name)
'''


def _write_assembly(w, path):
    w.call("run_script", code=_WRITE_ASSEMBLY.replace("PATH", repr(path)))


def test_import_keeps_structure(w, tmp):
    print("\n[1] a STEP assembly imports with its product structure")
    path = os.path.join(tmp, "rack.step")
    _write_assembly(w, path)
    doc = w.call("open_document", path=path)
    imp = doc["imported"]
    _check("four leaf parts", imp["parts"] == 4 and imp["solids"] == 4, str(imp))
    _check("one assembly root", imp["assemblies"] >= 1
           and imp["roots"][0]["type"] == "App::Part", str(imp["roots"]))
    labels = {o["label"] for o in doc["objects"]}
    _check("leaf names survive", {"Plate", "BlockA", "BlockB", "Peg"} <= labels,
           str(labels))
    _check("no datum clutter in the listing",
           not any(o["type"].startswith("App::Origin") or o["type"] in
                   ("App::Line", "App::Plane", "App::Point") for o in doc["objects"]))
    _check("format, size and read time reported",
           imp["format"] == ".step" and imp["size"] == os.path.getsize(path)
           and imp["seconds"] >= 0)
    handles = [o.get("handle") for o in doc["objects"]]
    _check("every listed object has its own handle", all(handles)
           and len(set(handles)) == len(handles), str(doc["objects"]))
    plate = next(o for o in doc["objects"] if o["label"] == "Plate")
    vol = w.call("check_shape", handle=plate["handle"])["volume_mm3"]
    _check("a part's handle works without register_handle", abs(vol - 24000.0) < 1e-6, str(vol))
    byname = {o["name"]: o["handle"] for o in doc["objects"]}
    _check("a root has the handle it is listed with",
           all(r["handle"] == byname[r["name"]] for r in imp["roots"]), str(imp["roots"]))
    _check("and it works in the assembly tools", len(w.call(
           "interference_check", assembly=imp["roots"][0]["handle"])) == 1)
    capped = w.call("open_document", path=path, max_objects=2)
    _check("a capped listing says it is truncated, and still counts everything",
           len(capped["objects"]) == 2 and capped.get("objects_truncated")
           and capped["imported"]["parts"] == 4, str(capped)[:200])
    w.call("close_document")
    w.call("set_active_document", name=doc["doc"])
    return doc, path


def test_placements_apply_once(w, doc, path):
    print("\n[2] every placement applies exactly once")
    root = w.call("register_handle", object=doc["imported"]["roots"][0]["name"])
    hits = w.call("interference_check", assembly=root["handle"])
    _check("exactly one clash", len(hits) == 1, str(hits))
    # The peg is 10 x 10 and sinks 2 mm into the 4 mm plate: 200 mm^3. BlockA and
    # BlockB are identical, both rotated 180 deg: a doubled placement lands both on
    # the same spot and reports a 1000 mm^3 clash that does not exist.
    if hits:
        _check("it is the peg in the plate, 200 mm^3",
               abs(hits[0]["interference_mm3"] - 200.0) < 1e-6, str(hits[0]))
        _check("the clash names the parts by their labels",
               {hits[0].get("a_label"), hits[0].get("b_label")} == {"Plate", "Peg"},
               str(hits[0]))
    bom = w.call("bom_extract", assembly=root["handle"])
    rows = {r["part"]: r["count"] for r in bom}
    # BlockA and BlockB are two instances of one 10 mm cube, and so is the Peg: an
    # importer makes an object per instance, the BOM must not make a row per object.
    _check("BOM groups congruent imported instances", len(bom) == 2
           and sorted(rows.values()) == [1, 3], str(rows))
    # import once, save, reopen: the reopened document still reads as imported
    saved = os.path.join(os.path.dirname(path), "rack.FCStd")
    w.call("save_document", path=saved)
    w.call("close_document")
    again = w.call("open_document", path=saved)
    _check("a saved import remembers where it came from",
           again.get("imported_from") == "rack.step", str(again)[:200])
    root = next(o for o in again["objects"] if o["name"] == doc["imported"]["roots"][0]["name"])
    _check("a reopened .FCStd lists handles, but none for origin axes and planes",
           all(("handle" in o) != (o["type"] in ("App::Origin", "App::Line", "App::Plane", "App::Point"))
               for o in again["objects"]), str(again["objects"])[:300])
    rows2 = {r["part"]: r["count"]
             for r in w.call("bom_extract", assembly=root["handle"])}
    _check("and its BOM is still grouped by geometry", rows2 == rows,
           f"{rows2} vs {rows}")
    bb = w.call("bounding_box", handle=root["handle"])
    _check("the assembly spans where its parts really are",
           abs(bb["max"][0] - 300.0) < 1e-6 and abs(bb["min"][0] - 0.0) < 1e-6,
           str(bb["min"]) + str(bb["max"]))


def test_broad_phase(w):
    print("\n[3] interference_check cost follows neighbours, not pairs")
    # 400 separated blocks: 79,800 pairs, none touching. One boolean per pair is
    # tens of seconds; with a broad phase there is nothing to intersect.
    w.call("run_script", code=r'''
import FreeCAD as App
doc = App.newDocument("Grid")
asm = doc.addObject("App::Part", "Grid")
for i in range(20):
    for j in range(20):
        o = doc.addObject("Part::Box", "B")
        o.Length = o.Width = o.Height = 5
        o.Placement.Base = App.Vector(10 * i, 10 * j, 0)
        asm.addObject(o)
# two that really overlap, so the check is not vacuous
o = doc.addObject("Part::Box", "Clash")
o.Length = o.Width = o.Height = 5
o.Placement.Base = App.Vector(2.5, 0, 0)
asm.addObject(o)
doc.recompute()
''')
    root = w.call("register_handle", object="Grid")
    started = time.time()
    hits = w.call("interference_check", assembly=root["handle"])
    elapsed = time.time() - started
    _check("the one real clash is found", len(hits) == 1
           and abs(hits[0]["interference_mm3"] - 62.5) < 1e-6, str(hits)[:200])
    _check(f"401 parts checked in {elapsed:.1f}s (< 10s)", elapsed < 10.0)


def test_housing(w):
    print("\n[3b] parts inside a housing: no boolean unless surfaces can meet (#528)")
    # A closed housing boxes in everything it holds, so the broad phase keeps every
    # pair. Inside: a drilled board carrying 30 components (3 of them sunk 0.5 mm
    # into it), one loose part floating in the cavity, and one part buried whole in
    # the housing wall.
    w.call("run_script", code=r"""
import FreeCAD as App, Part
doc = App.newDocument("Housing")
asm = doc.addObject("App::Part", "Unit")
def add(name, shape):
    o = doc.addObject("Part::Feature", name)
    o.Label = name
    o.Shape = shape
    asm.addObject(o)
V = App.Vector
add("Shell", Part.makeBox(200, 200, 40).cut(Part.makeBox(190, 190, 30, V(5, 5, 5))))
board = Part.makeBox(180, 180, 2, V(10, 10, 8))
for i in range(6):
    board = board.cut(Part.makeCylinder(1.5, 2, V(20 + 30 * i, 185, 8)))
add("Board", board)
n = 0
for i in range(6):
    for j in range(5):
        sunk = 0.5 if (i, j) in ((0, 0), (3, 2), (5, 4)) else 0.0
        add("C%02d" % n, Part.makeBox(4, 4, 2, V(20 + 28 * i, 20 + 30 * j, 10 - sunk)))
        n += 1
add("Loose", Part.makeBox(3, 3, 3, V(100, 100, 25)))
add("Buried", Part.makeBox(2, 2, 2, V(1.5, 100, 20)))
doc.recompute()
""")
    root = w.call("register_handle", object="Unit")["handle"]
    hits = w.call("interference_check", assembly=root)
    got = sorted((h["a"], h["b"], round(h["interference_mm3"], 6)) for h in hits)
    _check("the 3 sunk components clash with the board by 4 x 4 x 0.5 = 8 mm^3 each",
           [g for g in got if "Board" in g[:2]]
           == [("Board", "C00", 8.0), ("Board", "C17", 8.0), ("Board", "C29", 8.0)],
           str(got))
    _check("a part buried whole in the wall is its whole volume, found without a boolean",
           ("Buried", "Shell", 8.0) in [(min(g[0], g[1]), max(g[0], g[1]), g[2])
                                        for g in got], str(got))
    _check("nothing else: 27 seated components, the board and a loose part are clear",
           len(got) == 4, str(got))
    # the same answer with one boolean per pair (batching switched off)
    w.call("run_script", code="import sys\n"
           "sys.modules['worker']._CLASH_BATCH_MIN_CANDIDATES = 10 ** 9\n")
    plain = w.call("interference_check", assembly=root)
    w.call("run_script", code="import sys\n"
           "sys.modules['worker']._CLASH_BATCH_MIN_CANDIDATES = 16\n")
    _check("grouped booleans give the per-pair volumes",
           [(h["a"], h["b"]) for h in hits] == [(h["a"], h["b"]) for h in plain]
           and all(abs(a["interference_mm3"] - b["interference_mm3"]) < 1e-6
                   for a, b in zip(hits, plain)), f"{hits} vs {plain}"[:300])
    full = w.call("interference_check", assembly=root, budget_s=600)
    _check("with a budget the reply says it is complete, and how much it checked",
           full["complete"] and full["hits"] == hits and full["pairs_remaining"] == 0
           and full["pairs_checked"] == full["candidate_pairs"] > 30
           and full["untested"] == [], str({k: v for k, v in full.items() if k != "hits"}))
    cut = w.call("interference_check", assembly=root, budget_s=0)
    _check("out of budget it says so: complete False, the pairs left, no silent hang",
           cut["complete"] is False and cut["pairs_checked"] == 0
           and cut["pairs_remaining"] == cut["candidate_pairs"] and cut["hits"] == [],
           str({k: v for k, v in cut.items() if k != "hits"}))


def test_refusals(w, tmp):
    print("\n[4] what cannot be imported is refused by name")
    stl = os.path.join(tmp, "mesh.stl")
    open(stl, "w", encoding="utf-8").write("solid x\nendsolid x\n")
    for path, needle in ((stl, "triangle mesh"),
                         (os.path.join(tmp, "notes.txt"), "unsupported extension"),
                         (os.path.join(tmp, "missing.step"), "no such file")):
        try:
            w.call("open_document", path=path)
            _check(f"{os.path.basename(path)} refused", False, "no error")
        except Exception as exc:
            _check(f"{os.path.basename(path)} refused", needle in str(exc), str(exc))
    empty = os.path.join(tmp, "empty.step")
    open(empty, "w", encoding="utf-8").write("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\n"
                           "END-ISO-10303-21;\n")
    try:
        w.call("open_document", path=empty)
        _check("a STEP with no geometry is not a success", False, "no error")
    except Exception as exc:
        _check("a STEP with no geometry is not a success", True, str(exc))


def main():
    with tempfile.TemporaryDirectory() as tmp, Worker() as w:
        doc, path = test_import_keeps_structure(w, tmp)
        test_placements_apply_once(w, doc, path)
        test_broad_phase(w)
        test_housing(w)
        test_refusals(w, tmp)
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
