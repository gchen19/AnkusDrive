"""FreeCAD as the analysis server's geometry backend (#573, step 5).

``ankusdrive.backend.FreeCADBackend`` is what ``ankusdrive-analysis``'s ``step_check``
opens STEP files with. The binding and the requirement rules are pure and tested in
tests/test_sidecar.py and tests/test_analysis_mcp.py (with a stand-in backend); this
drives the real FreeCAD worker and pins:

  * the backend meets the protocol, and when ankusdrive is installed its entry point
    is discovered and can run;
  * the example sidecar: the block binds, measures 20000 mm3 and 0.054 kg of
    AL6061-T6, and REQ-MASS-01 passes while the FEM requirements stay unanswered;
  * three boxes, two clear and two overlapping: per-body volume and mass (a material
    object's density and a library card's), the clearance between each pair, the
    overlap listed as interfering, a region's clearance to the other bodies, and the
    clearance requirements judged from them (the overlap fails one);
  * refusals (a changed STEP file, a body whose volume is off) return the stage and
    problems and leave no model open in the worker.

Needs freecadcmd. Run: python3 tests/test_step_backend.py
"""
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "packages" / "ankusdrive-analysis" / "src"))

from ankusdrive import Worker  # noqa: E402
from ankusdrive.backend import FreeCADBackend  # noqa: E402
from ankusdrive_analysis import backends, mcp_server, step_geometry  # noqa: E402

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


def _near(a, b, tol=1e-6):
    return abs(a - b) <= tol * max(1.0, abs(b))


_REAL_PICK = step_geometry.pick_backend


def _with(backend):
    """step_check with this backend instance, whatever is installed. Each test that
    calls it puts the real pick_backend back in its finally (_restore)."""
    step_geometry.pick_backend = lambda name=None: backend


def _restore():
    step_geometry.pick_backend = _REAL_PICK


def test_protocol_and_entry_point():
    print("test_protocol_and_entry_point")
    be = FreeCADBackend()
    _check("FreeCADBackend has every protocol method",
           not backends._missing_methods(be), backends._missing_methods(be))
    _check("it can run here", be.status().get("ok") is True, be.status())
    _check("a missing freecadcmd is reported, not raised",
           FreeCADBackend("/no/such/freecadcmd").status().get("ok") is False)
    rows = [r for r in backends.discover() if r["name"] == "freecad"]
    if not rows:
        print("  SKIP the entry point (ankusdrive is not installed as a package here)")
        return
    _check("the installed entry point is discovered and can run", rows[0]["ok"],
           backends.describe(rows))
    _check("it names ankusdrive.backend",
           rows[0]["entry_point"] == "ankusdrive.backend:FreeCADBackend", rows[0])


def test_example_block():
    print("test_example_block")
    be = FreeCADBackend()
    _with(be)
    try:
        r = mcp_server.step_check(str(EXAMPLES / "cantilever_block.sidecar.json"))
        _check("the example checks", r.get("ok") is True, r)
        if not r.get("ok"):
            return
        block = r["bodies"]["block"]
        _check("the block measures 20000 mm3", _near(block["volume_mm3"], 20000.0), block)
        _check("0.054 kg of AL6061-T6 (2700 kg/m3)",
               _near(block["mass_kg"], 0.054, 1e-9) and block["density_kg_m3"] == 2700.0,
               block)
        _check("every region binds", sorted(r["regions"]) == ["root", "tip", "top"],
               r["regions"])
        _check("one body: no pairs", r["pairs"] == [] and r["interfering"] == [], r)
        _check("REQ-MASS-01 passes", r["failed"] == [] and
               next(q for q in r["requirements"] if q["id"] == "REQ-MASS-01")["passed"],
               r["requirements"])
        _check("the FEM requirements stay unanswered, so no overall pass",
               sorted(r["unanswered"]) == ["REQ-DEF-01", "REQ-STR-01"]
               and r["passed"] is None, r)
        json.dumps(r)
        _check("the model was closed in the worker", be._models == {}, be._models)
    finally:
        _restore()
        be._shutdown()


_THREE_BOXES = r'''
import Part
a = Part.makeBox(20, 10, 10)
b = Part.makeBox(10, 10, 10, App.Vector(40, 0, 0))
c = Part.makeBox(10, 10, 10, App.Vector(15, 0, 0))
Part.makeCompound([a, b, c]).exportStep(PATH)
__result__ = True
'''


def _three_box_sidecar(step):
    return {
        "format": "ankusdrive.sidecar/1", "length_unit": "mm",
        "geometry": {
            "file": step.name,
            "sha256": hashlib.sha256(step.read_bytes()).hexdigest(),
            "bodies": [
                {"id": "a", "volume_mm3": 2000.0, "centroid": [10.0, 5.0, 5.0],
                 "material": {"name": "test steel", "youngs_modulus_MPa": 200000,
                              "poisson_ratio": 0.3, "density_kg_m3": 7850}},
                {"id": "b", "volume_mm3": 1000.0, "centroid": [45.0, 5.0, 5.0],
                 "material": "AL6061-T6"},
                {"id": "c", "volume_mm3": 1000.0, "centroid": [20.0, 5.0, 5.0],
                 "material": "AL6061-T6"},
            ],
        },
        "regions": {
            "a_end": {"faces": [{"fingerprint": {
                "kind": "planar", "area": 100.0, "centroid": [0.0, 5.0, 5.0],
                "normal": [-1.0, 0.0, 0.0]}}]},
        },
        "requirements": [
            {"id": "END-GAP", "quantity": "min_clearance", "comparison": ">=",
             "limit": 10.0, "unit": "mm", "region": "a_end"},
            {"id": "B-GAP", "quantity": "min_clearance", "comparison": ">=",
             "limit": 10.0, "unit": "mm", "body": "b"},
            {"id": "ANY-GAP", "quantity": "min_clearance", "comparison": ">=",
             "limit": 0.5, "unit": "mm"},
            {"id": "MASS", "quantity": "mass", "comparison": "<=", "limit": 0.03,
             "unit": "kg"},
        ],
    }


def test_three_boxes_and_refusals():
    print("test_three_boxes_and_refusals")
    tmp = Path(tempfile.mkdtemp())
    be = FreeCADBackend()
    _with(be)
    try:
        step = tmp / "three_boxes.step"
        with Worker() as w:
            w.call("new_document", name="Writer")
            w.call("run_script", code=_THREE_BOXES.replace("PATH", repr(str(step))),
                   auto_register=False)
        _check("the three-box STEP file was written", step.is_file())
        if not step.is_file():
            return
        doc = _three_box_sidecar(step)
        side = tmp / "three.sidecar.json"
        side.write_text(json.dumps(doc), encoding="utf-8")

        r = mcp_server.step_check(str(side))
        _check("three bodies check", r.get("ok") is True, r)
        if r.get("ok"):
            bodies = r["bodies"]
            _check("a's mass from its material object (7850 kg/m3)",
                   _near(bodies["a"]["mass_kg"], 2000 * 7850e-9, 1e-9), bodies["a"])
            _check("b's mass from the library card (2700 kg/m3)",
                   _near(bodies["b"]["mass_kg"], 1000 * 2700e-9, 1e-9), bodies["b"])
            pairs = {(p["a"], p["b"]): p for p in r["pairs"]}
            _check("a and b are 20 mm apart", pairs[("a", "b")]["status"] == "clear"
                   and _near(pairs[("a", "b")]["clearance_mm"], 20.0), pairs[("a", "b")])
            _check("b and c are 15 mm apart",
                   _near(pairs[("b", "c")]["clearance_mm"], 15.0), pairs[("b", "c")])
            _check("a and c overlap by 500 mm3",
                   pairs[("a", "c")]["status"] == "interference"
                   and _near(pairs[("a", "c")]["overlap_volume_mm3"], 500.0, 1e-6),
                   pairs[("a", "c")])
            _check("the overlap is listed as interfering", r["interfering"] == [["a", "c"]],
                   r["interfering"])
            by = {q["id"]: q for q in r["requirements"]}
            _check("a_end is 15 mm from the nearest other body (c)",
                   _near(by["END-GAP"]["value"], 15.0) and by["END-GAP"]["passed"],
                   by["END-GAP"])
            _check("b is 15 mm from its nearest body",
                   _near(by["B-GAP"]["value"], 15.0) and by["B-GAP"]["passed"], by["B-GAP"])
            _check("the overlap fails the overall clearance",
                   by["ANY-GAP"]["value"] == 0.0 and by["ANY-GAP"]["passed"] is False,
                   by["ANY-GAP"])
            _check("total mass judged: 0.0211 kg <= 0.03",
                   _near(by["MASS"]["value"], 0.0157 + 0.0027 * 2, 1e-9)
                   and by["MASS"]["passed"], by["MASS"])
            _check("one failure, so passed is false",
                   r["passed"] is False and r["failed"] == ["ANY-GAP"], r)

        changed = tmp / "changed.step"
        shutil.copy(step, changed)
        with open(changed, "ab") as f:
            f.write(b"\n")
        doc2 = _three_box_sidecar(step)
        doc2["geometry"]["file"] = changed.name
        side2 = tmp / "changed.sidecar.json"
        side2.write_text(json.dumps(doc2), encoding="utf-8")
        r = mcp_server.step_check(str(side2))
        _check("a changed STEP file is refused at stage step_file",
               r.get("ok") is False and r.get("stage") == "step_file", r)

        doc3 = _three_box_sidecar(step)
        doc3["geometry"]["bodies"][1]["volume_mm3"] = 1500.0
        side3 = tmp / "off.sidecar.json"
        side3.write_text(json.dumps(doc3), encoding="utf-8")
        r = mcp_server.step_check(str(side3))
        _check("a body whose volume is off is refused at stage bodies",
               r.get("ok") is False and r.get("stage") == "bodies", r)
        _check("no model is left open in the worker", be._models == {}, be._models)
    finally:
        _restore()
        be._shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for fn in (test_protocol_and_entry_point, test_example_block,
               test_three_boxes_and_refusals):
        fn()
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
