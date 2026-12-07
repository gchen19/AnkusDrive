"""Regenerate tests/fixtures/ocp_discovery_addon_unfold.json (issue #530).

Runs the FreeCAD SheetMetal addon's OWN unfolder, headless, on the 12 OCP Discovery
enclosure parts and records what it produced, so tests/test_ocp_discovery.py can
compare AnkusDrive's recovered flat patterns against a second, independent
implementation. AnkusDrive never imports the addon; this script is the only place
that does, and it is run by hand:

    git clone https://github.com/shaise/FreeCAD_SheetMetal <addon dir>
    scripts/fetch-ocp-fixtures.sh discovery
    ADDON=<addon dir> PARTS=<cache>/Discovery/mechanical/Discovery_V1_revB/Enclosure \
        OUT=tests/fixtures/ocp_discovery_addon_unfold.json \
        freecadcmd scripts/addon-unfold-reference.py

freecadcmd swallows print(); the result is the OUT file. Set COMMIT / VERSION to the
addon checkout's commit and version so the file records what made it.

K is 0.5 on the "ansi" standard, which is the convention AnkusDrive uses and the
value every Discovery part declares.
"""
import json
import os
import sys
import traceback

import FreeCAD as App

sys.path.insert(0, os.environ["ADDON"])
import SheetMetalUnfolder as U  # noqa: E402

NAMES = ["Back_wall", "Bottom", "Door_metalsheet", "Horizontal_support_busbar",
         "PSU_Support", "Side_wall", "Top", "support_power_board_sheet",
         "wall_back_left", "wall_back_right", "wall_front_left", "wall_front_right"]
ROOTS_TRIED = 6     # the largest planar faces, biggest first

out = {
    "_about": "Flat patterns produced by the FreeCAD SheetMetal addon's own unfolder "
              "(SheetMetalUnfolder.getUnfold, K=0.5 'ansi') for the 12 OCP Discovery "
              "enclosure parts. Regenerate with scripts/addon-unfold-reference.py. "
              "Issue #530.",
    "addon": {"repo": "https://github.com/shaise/FreeCAD_SheetMetal",
              "commit": os.environ.get("COMMIT", ""),
              "version": os.environ.get("VERSION", ""),
              "license": "LGPL-2.1-or-later"},
    "freecad": ".".join(App.Version()[:3]),
    "k_factor": 0.5, "k_standard": "ansi", "parts": {},
}


def measure(shape, norm):
    """The flat solid's face on the unfold plane: the blank."""
    top = None
    for f in shape.Faces:
        if (f.Surface.TypeId == "Part::GeomPlane"
                and abs(f.normalAt(0, 0).dot(norm) - 1) < 1e-5
                and (top is None or f.Area > top.Area)):
            top = f
    box = sorted([top.BoundBox.XLength, top.BoundBox.YLength, top.BoundBox.ZLength])
    return {
        "blank_area_mm2": round(top.Area, 6),
        "outer_perimeter_mm": round(top.OuterWire.Length, 4),
        "openings": len(top.Wires) - 1,
        "opening_perimeter_mm": round(sum(w.Length for w in top.Wires)
                                      - top.OuterWire.Length, 4),
        "flat_size_mm": [round(x, 4) for x in box[1:]],
        "flat_solid_volume_mm3": round(shape.Volume, 3),
        "flat_solid_valid": shape.isValid(),
    }


for n in NAMES:
    src = App.openDocument(os.path.join(os.environ["PARTS"], n + ".FCStd"))
    body = [o for o in src.Objects if o.TypeId == "PartDesign::Body"][0]
    doc = App.newDocument("ref_" + n)
    App.setActiveDocument(doc.Name)
    o = doc.addObject("Part::Feature", "Solid")
    o.Shape = body.Shape.copy()
    doc.recompute()
    faces = o.Shape.Faces
    order = sorted((i for i, f in enumerate(faces)
                    if f.Surface.TypeId == "Part::GeomPlane"),
                   key=lambda i: -faces[i].Area)[:ROOTS_TRIED]
    r = {"unfolded": False, "root_faces_tried": [],
         "source_volume_mm3": round(o.Shape.Volume, 3)}
    for i in order:
        r["root_faces_tried"].append(i + 1)
        try:
            shape, folds, norm, _a, _err, _b, _c = U.getUnfold(
                {1: 0.5}, o, "Face%d" % (i + 1), "ansi")
        except Exception:
            r["error"] = traceback.format_exc()[-600:]
            continue
        if shape is None:
            r["error"] = "the addon returned no flat pattern"
            continue
        r = {"unfolded": True, "root_face": i + 1, **measure(shape, norm),
             "fold_edge_lengths_mm": sorted(round(e.Length, 3) for e in folds.Edges),
             "source_volume_mm3": round(o.Shape.Volume, 3)}
        break
    out["parts"][n] = r
    App.closeDocument(doc.Name)
    App.closeDocument(src.Name)
    with open(os.environ["OUT"], "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
        fh.write("\n")
