"""STEP + sidecar through the FreeCAD worker (#573, step 5).

`step_open` opens the STEP file an ankusdrive.sidecar/1 file describes and binds the
sidecar's body and region names to FreeCAD's solids and faces. The binding rules live
in the pure sidecar code (tests/test_sidecar.py); this drives the real worker and pins
what the FreeCAD side adds:

  * the example sidecars open: one object per body, with a handle, at the file's own
    coordinates, and every region resolves to face refs that list_faces agrees with;
  * a region name is an FEM ref: {"region": name} in fem_add_constraint lands on the
    same FreeCAD faces as the region's own refs, and an unknown name is refused with
    the names that exist;
  * two bodies bind to the right solids, and a region limited to one body takes its
    face from that body only;
  * every refusal (a broken sidecar, a missing or changed STEP file, a body whose
    volume is off, a rule that matches twice) returns ok: false with the stage and
    the problems, and opens NO document;
  * check_step=false opens a changed STEP file, because the caller said so;
  * close_document forgets the binding, so a region name cannot reach a document
    step_open did not open.

Needs freecadcmd. Run: python3 tests/test_step_open.py
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker  # noqa: E402
from ankusdrive.client import WorkerError  # noqa: E402

EXAMPLES = REPO / "packages" / "ankusdrive-analysis" / "examples" / "sidecar"

_PASS = _FAIL = 0


def _check(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _close(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _docs(w):
    return sorted(d["name"] for d in w.call("list_documents"))


def _refs_of(w, constraint_name):
    """[[object Name, [sub, ...]], ...] of an FEM constraint, read off FreeCAD."""
    code = ("c = App.ActiveDocument.getObject(%r)\n"
            "__result__ = sorted([o.Name, sorted(s if isinstance(s, (list, tuple)) else [s])]"
            " for o, s in c.References)" % constraint_name)
    out = w.call("run_script", code=code, auto_register=False)
    return out.get("result", out) if isinstance(out, dict) else out


def _face(w, handle, tag):
    return next((f for f in w.call("list_faces", handle=handle) if f["tag"] == tag), None)


# run_script bodies that change body a's Shape in place (``obj`` is the object)
_REVERSED_FACES = ("s = obj.Shape\n"
                   "obj.Shape = Part.Solid(Part.Shell(list(reversed(s.Faces))))\n")
_SHORTER = "obj.Shape = Part.makeBox(20, 10, 10, App.Vector(5, 0, 0))\n"


def _set_shape(w, obj_name, body):
    code = ("import Part\nobj = App.ActiveDocument.getObject(%r)\n" % obj_name) + body \
        + "App.ActiveDocument.recompute()\n__result__ = len(obj.Shape.Faces)\n"
    return w.call("run_script", code=code, auto_register=False)


def _face_centroid(w, obj_name, face):
    code = ("f = App.ActiveDocument.getObject(%r).Shape.getElement(%r)\n"
            "c = f.CenterOfMass\n__result__ = [c.x, c.y, c.z]\n" % (obj_name, face))
    out = w.call("run_script", code=code, auto_register=False)
    return out.get("result", out) if isinstance(out, dict) else out


def test_example_sidecar_opens_and_binds():
    print("test_example_sidecar_opens_and_binds")
    with Worker() as w:
        before = _docs(w)
        res = w.call("step_open", sidecar=str(EXAMPLES / "cantilever_block.sidecar.json"))
        _check("the example opens", res.get("ok") is True, res)
        if not res.get("ok"):
            return
        _check("a new document, made active", res["doc"] not in before
               and any(d["active"] and d["name"] == res["doc"]
                       for d in w.call("list_documents")), res["doc"])
        _check("the hash was checked", res["step_checked"] is True)
        _check("FreeCAD reports no STEP ids", res["step_ids"] is False)
        block = res["bodies"].get("block", {})
        _check("one body, named as in the sidecar", list(res["bodies"]) == ["block"],
               res["bodies"])
        _check("the body keeps its material name", block.get("material") == "AL6061-T6",
               block)
        mp = w.call("mass_properties", handle=block["handle"])
        _check("the body's handle measures 20000 mm3",
               abs(mp["volume_mm3"] - 20000.0) < 1e-6, mp)
        _check("at the file's own coordinates (centroid 50, 10, 5)",
               _close(block["centroid"], [50.0, 10.0, 5.0]), block)
        _check("every region binds", sorted(res["regions"]) == ["root", "tip", "top"],
               res["regions"])
        want = {"root": ([0.0, 10.0, 5.0], [-1.0, 0.0, 0.0]),
                "tip": ([100.0, 10.0, 5.0], [1.0, 0.0, 0.0]),
                "top": ([50.0, 10.0, 10.0], [0.0, 0.0, 1.0])}
        for name, (centroid, normal) in want.items():
            refs = res["regions"][name]["faces"]
            f = _face(w, refs[0]["handle"], refs[0]["tag"]) if len(refs) == 1 else None
            _check(f"region {name!r} is the face list_faces puts at {centroid}",
                   f is not None and _close(f["centroid"], centroid, 1e-4)
                   and _close(f["normal"], normal, 1e-4), (refs, f))
            _check(f"region {name!r} bound by its fingerprint",
                   res["regions"][name]["bound_by"] == ["fingerprint"],
                   res["regions"][name])
        _check("the loads, constraints and requirements are listed",
               res["loads"] == ["tip_load", "self_weight"]
               and res["constraints"] == ["wall"]
               and res["requirements"] == ["REQ-MASS-01", "REQ-STR-01", "REQ-DEF-01"], res)

        # FEM by region name
        an = w.call("fem_new_analysis", name="Analysis")["handle"]
        tip = res["regions"]["tip"]["faces"][0]
        by_name = w.call("fem_add_constraint", analysis=an, kind="fixed",
                         refs=[{"region": "root"}], name="ByRegion")
        by_tag = w.call("fem_add_constraint", analysis=an, kind="fixed",
                        refs=[{"handle": res["regions"]["root"]["faces"][0]["handle"],
                               "tag": res["regions"]["root"]["faces"][0]["tag"]}],
                        name="ByTag")
        a, b = _refs_of(w, by_name["name"]), _refs_of(w, by_tag["name"])
        _check("{region: root} lands on the same face as root's own ref",
               a == b and len(a) == 1, (a, b))
        p = w.call("fem_add_constraint", analysis=an, kind="pressure", pressure=1.0,
                   refs=[{"region": "top"}, {"handle": tip["handle"], "tag": tip["tag"]}],
                   name="Mixed")
        got = _refs_of(w, p["name"])
        _check("a region ref and a tag ref mix in one constraint",
               sum(len(s) for _, s in got) == 2, got)
        try:
            w.call("fem_add_constraint", analysis=an, kind="fixed",
                   refs=[{"region": "nowhere"}])
            _check("an unknown region is refused", False, "no error")
        except WorkerError as e:
            _check("an unknown region is refused, naming the ones that exist",
                   "nowhere" in str(e) and "tip" in str(e), str(e))


def test_rule_sidecar_opens():
    print("test_rule_sidecar_opens")
    with Worker() as w:
        res = w.call("step_open",
                     sidecar=str(EXAMPLES / "cantilever_block_rules.sidecar.json"))
        _check("the rule sidecar opens", res.get("ok") is True, res)
        if res.get("ok"):
            _check("long_sides binds two faces by rule",
                   len(res["regions"]["long_sides"]["faces"]) == 2
                   and res["regions"]["long_sides"]["bound_by"] == ["rule", "rule"],
                   res["regions"].get("long_sides"))
            _check("an inline material has no name to report",
                   "material" not in res["bodies"]["block"]
                   or isinstance(res["bodies"]["block"]["material"], dict),
                   res["bodies"]["block"])


_TWO_BOXES = r'''
import Part
a = Part.makeBox(20, 10, 10)
b = Part.makeBox(10, 10, 10, App.Vector(40, 0, 0))
Part.makeCompound([a, b]).exportStep(PATH)
__result__ = True
'''


def _two_box_sidecar(step, **change):
    doc = {
        "format": "ankusdrive.sidecar/1", "length_unit": "mm",
        "geometry": {
            "file": step.name,
            "sha256": hashlib.sha256(step.read_bytes()).hexdigest(),
            "bodies": [
                {"id": "a", "volume_mm3": 2000.0, "centroid": [10.0, 5.0, 5.0],
                 "material": "Steel"},
                {"id": "b", "volume_mm3": 1000.0, "centroid": [45.0, 5.0, 5.0],
                 "material": "AL6061-T6"},
            ],
        },
        "regions": {
            "a_end": {"faces": [{"fingerprint": {
                "kind": "planar", "area": 100.0, "centroid": [0.0, 5.0, 5.0],
                "normal": [-1.0, 0.0, 0.0]}}]},
            "b_top": {"body": "b", "rule": {"kind": "planar", "normal": [0.0, 0.0, 1.0]},
                      "count": 1},
        },
    }
    for key, fn in change.items():
        fn(doc)
    return doc


def test_two_bodies_and_refusals():
    print("test_two_bodies_and_refusals")
    tmp = Path(tempfile.mkdtemp())
    try:
        with Worker() as w:
            step = tmp / "two_boxes.step"
            w.call("new_document", name="Writer")
            w.call("run_script", code=_TWO_BOXES.replace("PATH", repr(str(step))),
                   auto_register=False)
            w.call("close_document", name="active")
            _check("the two-box STEP file was written", step.is_file())
            if not step.is_file():
                return

            def write(name, doc):
                path = tmp / name
                path.write_text(json.dumps(doc), encoding="utf-8")
                return str(path)

            good = write("two.sidecar.json", _two_box_sidecar(step))
            res = w.call("step_open", sidecar=good)
            _check("two bodies open", res.get("ok") is True, res)
            if res.get("ok"):
                a, b = res["bodies"]["a"], res["bodies"]["b"]
                _check("each body has its own handle and volume",
                       a["handle"] != b["handle"]
                       and abs(a["volume_mm3"] - 2000.0) < 1e-6
                       and abs(b["volume_mm3"] - 1000.0) < 1e-6, res["bodies"])
                top = res["regions"]["b_top"]["faces"]
                _check("a region limited to body b takes b's top face",
                       len(top) == 1 and top[0]["handle"] == b["handle"], top)
                end = res["regions"]["a_end"]["faces"]
                _check("a fingerprint finds a's end face on a",
                       len(end) == 1 and end[0]["handle"] == a["handle"], end)
                gap = w.call("min_clearance", a=a["handle"], b=b["handle"])
                _check("the bodies sit 20 mm apart, as in the file",
                       gap["status"] == "clear"
                       and abs(gap["clearance_mm"] - 20.0) < 1e-6, gap)

                # A region follows its face's tag, as a tag ref does: renumber a's faces
                # and {"region": "a_end"} still lands on the end face; take that face
                # away and the region is refused rather than moved to another face.
                an = w.call("fem_new_analysis", name="Analysis")["handle"]
                _set_shape(w, a["name"], _REVERSED_FACES)
                c = w.call("fem_add_constraint", analysis=an, kind="fixed",
                           refs=[{"region": "a_end"}], name="AfterRenumber")
                got = _refs_of(w, c["name"])
                face = got[0][1][0] if len(got) == 1 and len(got[0][1]) == 1 else None
                centroid = _face_centroid(w, a["name"], face) if face else None
                _check("after the faces are renumbered, a_end is still the end face",
                       centroid is not None and _close(centroid, [0.0, 5.0, 5.0], 1e-6),
                       (got, centroid))
                _set_shape(w, a["name"], _SHORTER)
                try:
                    w.call("fem_add_constraint", analysis=an, kind="fixed",
                           refs=[{"region": "a_end"}])
                    _check("a region whose face is gone is refused", False, "no error")
                except WorkerError as e:
                    _check("a region whose face is gone is refused",
                           "a_end" in str(e) and "no longer" in str(e), str(e))

            def bad_volume(d):
                d["geometry"]["bodies"][0]["volume_mm3"] = 2100.0

            def no_body_limit(d):
                del d["regions"]["b_top"]["body"]

            def broken(d):
                del d["geometry"]

            cases = [
                ("a body whose volume is off", "bodies",
                 write("vol.sidecar.json", _two_box_sidecar(step, v=bad_volume))),
                ("a rule that matches two faces", "regions",
                 write("rule.sidecar.json", _two_box_sidecar(step, r=no_body_limit))),
                ("a sidecar that does not validate", "sidecar",
                 write("broken.sidecar.json", _two_box_sidecar(step, x=broken))),
            ]
            moved = _two_box_sidecar(step)
            moved["geometry"]["file"] = "not_there.step"
            cases.append(("a STEP file that is not there", "step_file",
                          write("gone.sidecar.json", moved)))
            changed_dir = tmp / "changed"
            changed_dir.mkdir()
            shutil.copy(step, changed_dir / step.name)
            changed = str(changed_dir / "two.sidecar.json")
            Path(changed).write_text(json.dumps(_two_box_sidecar(step)), encoding="utf-8")
            with open(changed_dir / step.name, "ab") as fh:
                fh.write(b"\n")
            cases.append(("a STEP file whose hash changed", "step_file", changed))

            for label, stage, path in cases:
                before = _docs(w)
                r = w.call("step_open", sidecar=path)
                _check(f"{label} is refused at stage {stage}",
                       r.get("ok") is False and r.get("stage") == stage
                       and bool(r.get("problems")), r)
                _check(f"{label}: no document is opened", _docs(w) == before,
                       (before, _docs(w)))

            r = w.call("step_open", sidecar=changed, check_step=False)
            _check("check_step=false opens the changed file", r.get("ok") is True
                   and r.get("step_checked") is False, r)

            # close_document forgets the binding: a new document under the closed
            # one's name must not inherit its regions
            if r.get("ok"):
                w.call("close_document", name=r["doc"])
                reopened = w.call("new_document", name=r["doc"])
                _check("the new document reuses the closed one's name",
                       reopened.get("name", reopened.get("doc")) == r["doc"], reopened)
                w.call("add_primitive", kind="box", w=10, d=10, h=10)
                an = w.call("fem_new_analysis", name="Analysis")["handle"]
                try:
                    w.call("fem_add_constraint", analysis=an, kind="fixed",
                           refs=[{"region": "a_end"}])
                    _check("a region name in a plain document is refused", False,
                           "no error")
                except WorkerError as e:
                    _check("a region name in a plain document is refused",
                           "step_open" in str(e), str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_plain_step_file_is_sent_to_open_document():
    """An agent with only a STEP file must be told which tool opens it, whether it passes
    the STEP file itself, a sidecar that isn't there, or one it made up."""
    print("test_a_plain_step_file_is_sent_to_open_document")
    tmp = Path(tempfile.mkdtemp())
    try:
        step = tmp / "part.STEP"
        shutil.copy(EXAMPLES / "cantilever_block.step", step)
        made_up = tmp / "made_up.sidecar.json"
        made_up.write_text(json.dumps({"schema": "ankusdrive.sidecar/1", "step": step.name}),
                           encoding="utf-8")
        with Worker() as w:
            before = _docs(w)
            for label, path in (("the STEP file itself", step),
                                ("a sidecar that is not there", tmp / "part.sidecar.json"),
                                ("a made-up sidecar", made_up)):
                r = w.call("step_open", sidecar=str(path))
                _check(f"{label} is refused with a pointer to open_document",
                       r.get("ok") is False and r.get("stage") == "sidecar"
                       and bool(r.get("problems")) and "open_document" in r.get("hint", ""), r)
                _check(f"{label}: no document is opened", _docs(w) == before, _docs(w))
            r = w.call("step_open", sidecar=str(step))
            _check("a STEP file is named as one, not as bad JSON",
                   "not a sidecar" in r["problems"][0]["message"], r)
            r = w.call("open_document", path=str(step))
            _check("open_document, as the hint says, opens it",
                   r.get("imported", {}).get("counts", {}).get("solids", len(r.get("objects", []))) >= 1, r)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for fn in (test_example_sidecar_opens_and_binds, test_rule_sidecar_opens,
               test_two_bodies_and_refusals, test_a_plain_step_file_is_sent_to_open_document):
        fn()
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
