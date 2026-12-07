"""OCP Discovery enclosure (issue #497) — sheet-metal parts AnkusDrive did not author.

Discovery is a real rack enclosure drawn in FreeCAD with the SheetMetal ADDON, which
AnkusDrive deliberately does not import. Its 12 sheet parts interleave bends with
pockets and holes, auto-mitre their flanges and carry closed hems — none of which
the sheet_* feature model can describe. So this is the test that the sheet tools
work on the parts people actually make, not only on the ones they built themselves:

  * every one of the 12 parts develops into ONE flat blank through `sheet_unfold`;
  * the development conserves volume at K = 0.5 — the flat blank holds exactly the
    material the folded solid does. That gate is independent of the unfolder: a
    missed flange, a wrong thickness or a wrong radius cannot pass it;
  * the addon's stored thickness and K-factor are read off the document WITHOUT the
    addon and agree with what the solid shows;
  * the DXF re-imports as closed cut loops whose area is the blank area;
  * the flat patterns agree with the ones the SheetMetal addon's OWN unfolder
    produces (#530): a second, independent implementation, recorded once in
    tests/fixtures/ocp_discovery_addon_unfold.json;
  * `sheet_check` screens the same parts; `sheet_refold` refuses them plainly;
  * the enclosure's A2plus ASSEMBLY — loose parts and constraint objects, no
    container — is adopted on open, so bom_extract / interference_check /
    bounding_box run on it, and the BOM is held against the shipped spreadsheet;
    dfm_check, a one-part screen, refuses it by name instead of never answering.

Opt-in: needs `scripts/fetch-ocp-fixtures.sh discovery`. Skips (exit 0) otherwise.

Run: python3 tests/test_ocp_discovery.py
"""
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import _ocp_fixtures  # noqa: E402
from ankusdrive import Worker  # noqa: E402
from ankusdrive import sheetmetal as sm  # noqa: E402

_PASS = _FAIL = 0

# part -> (thickness mm, bends, [flat x, flat y] mm). Measured 2026-11-27 on
# FreeCAD 1.1.0 at the pinned commit; the flat sizes are at the addon's own K=0.5.
PARTS = {
    "Back_wall": (2.0, 4, (272.91, 632.91)),
    "Bottom": (3.0, 6, (1051.41, 285.75)),
    "Door_metalsheet": (1.5, 7, (273.65, 646.0)),
    "Horizontal_support_busbar": (3.0, 2, (82.58, 237.9)),
    "PSU_Support": (1.5, 6, (362.42, 262.25)),
    "Side_wall": (2.0, 4, (606.08, 590.71)),
    "Top": (3.0, 6, (1052.41, 285.75)),
    "support_power_board_sheet": (1.0, 2, (160.0, 160.71)),
    "wall_back_left": (2.0, 7, (297.01, 603.0)),
    "wall_back_right": (2.0, 7, (297.01, 603.0)),
    "wall_front_left": (2.0, 7, (333.01, 603.0)),
    "wall_front_right": (2.0, 7, (333.01, 603.0)),
}
# the one part with no addon wall feature: nothing declares a K, so the corpus picks
NO_DECLARED_K = {"Horizontal_support_busbar"}
# a closed zero-radius hem is a sharp crease on the largest face's skin, so these
# two only develop completely from the opposite skin
OPPOSITE_SKIN = {"wall_front_left", "wall_front_right"}


def _check(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _open_body(w, path):
    """Open a part file and hand back a handle to its one PartDesign Body."""
    doc = w.call("open_document", path=str(path))
    bodies = [o["name"] for o in doc["objects"] if o["type"] == "PartDesign::Body"]
    assert len(bodies) == 1, f"{path.name}: expected one Body, got {bodies}"
    return w.call("register_handle", object=bodies[0])["handle"]


def _poly_area(points):
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1)
                   in zip(points, points[1:] + points[:1]))) / 2.0


def test_every_part_develops(w, enclosure):
    print("\n[1] all 12 SheetMetal-addon parts develop, and conserve volume")
    for name, (t, bends, size) in PARTS.items():
        handle = _open_body(w, enclosure / f"{name}.FCStd")
        k = {"k_factor": 0.5} if name in NO_DECLARED_K else {}
        flat = w.call("sheet_unfold", handle=handle, build=False, **k)
        gate = flat["volume_gate"]
        _check(f"{name}: develops clean", flat["ok"] and not flat["warnings"],
               str(flat["warnings"]))
        _check(f"{name}: recovered from the solid",
               flat["source"] == "recovered_from_solid")
        _check(f"{name}: thickness {t} mm", abs(flat["thickness"] - t) < 1e-6,
               str(flat["thickness"]))
        _check(f"{name}: {bends} bends", len(flat["bends"]) == bends,
               str(len(flat["bends"])))
        _check(f"{name}: volume conserved at K=0.5 ({gate['error_pct']}%)",
               gate["ok"] and gate["error_pct"] < 0.1, str(gate))
        _check(f"{name}: flat size {size}",
               all(abs(a - b) < 0.01 for a, b in zip(flat["flat_size"], size)),
               str(flat["flat_size"]))
        _check(f"{name}: exact, K echoed per bend",
               flat["fidelity"] == "exact"
               and all(b["k_factor"] == 0.5 for b in flat["bends"]),
               flat["fidelity"])
        _check(f"{name}: walked the {'opposite' if name in OPPOSITE_SKIN else 'primary'} skin",
               (flat["skin"] == "opposite") == (name in OPPOSITE_SKIN), flat["skin"])
        w.call("close_document")


# Bend lines: on these three parts the addon emits more, shorter fold edges than we
# draw bend lines (20 + 90 + 20 mm against one 160 mm line), which is what one edge
# per stretch of MATERIAL against one line per bend would give. Lengths only are
# compared. On the other four parts the two lists are identical.
ADDON_SPLITS_BEND_LINES = {"Bottom", "PSU_Support", "support_power_board_sheet"}
ADDON_REFERENCE = REPO / "tests" / "fixtures" / "ocp_discovery_addon_unfold.json"


def _perimeter(points):
    return sum(math.dist(a, b) for a, b in zip(points, points[1:] + points[:1]))


def test_against_addon_unfold(w, enclosure):
    """#530: hold the recovered flat patterns against the addon's own unfolder.

    Same K (0.5, the value every part declares) on both sides, so nothing here is a
    K-factor difference. Arcs are polygonised on our side and exact on the addon's,
    which is the whole of the perimeter tolerance."""
    ref = json.loads(ADDON_REFERENCE.read_text(encoding="utf-8"))
    print(f"\n[2] flat patterns vs the SheetMetal addon's own unfolder "
          f"(v{ref['addon']['version']} @ {ref['addon']['commit']}, K={ref['k_factor']})")
    split, unfolded = set(), 0
    for name, r in ref["parts"].items():
        handle = _open_body(w, enclosure / f"{name}.FCStd")
        flat = w.call("sheet_unfold", handle=handle, build=False, k_factor=ref["k_factor"])
        if not r["unfolded"]:
            # the addon gives up on these ("sheet thickness invalid") from every one
            # of the six faces it was started on. All five carry a 180-degree hem,
            # but so does Side_wall, which it unfolds, so the cause is not pinned.
            # All we can say is that ours conserves volume, as test [1] holds.
            _check(f"{name}: addon produced no flat pattern; ours does",
                   flat["ok"] and flat["volume_gate"]["ok"], str(flat["warnings"]))
            w.call("close_document")
            continue
        unfolded += 1
        d_area = flat["blank_area_mm2"] - r["blank_area_mm2"]
        _check(f"{name}: blank area {r['blank_area_mm2']:.3f} mm^2 ({d_area:+.1e})",
               abs(d_area) < 1e-3, str(flat["blank_area_mm2"]))
        _check(f"{name}: flat size {r['flat_size_mm']}",
               all(abs(a - b) < 0.01 for a, b
                   in zip(sorted(flat["flat_size"]), r["flat_size_mm"])),
               str(flat["flat_size"]))
        d_per = _perimeter(flat["outline"]) - r["outer_perimeter_mm"]
        _check(f"{name}: outline length {r['outer_perimeter_mm']:.2f} mm ({d_per:+.3f})",
               abs(d_per) < 0.05, str(d_per))
        openings = len(flat["holes"]) + len(flat["cutouts"])
        open_len = (sum(math.pi * h["diameter_mm"] for h in flat["holes"])
                    + sum(_perimeter(c) for c in flat["cutouts"]))
        _check(f"{name}: {r['openings']} openings, {r['opening_perimeter_mm']:.2f} mm of cut",
               openings == r["openings"]
               and abs(open_len - r["opening_perimeter_mm"]) < 0.05,
               f"{openings}, {open_len:.3f}")
        ours = sorted(round(math.dist(*b["points"]), 3) for b in flat["bend_lines"])
        theirs = r["fold_edge_lengths_mm"]
        same = len(ours) == len(theirs) and all(abs(a - b) < 0.01
                                                for a, b in zip(ours, theirs))
        if not same:
            split.add(name)
        _check(f"{name}: bend lines "
               + ("identical" if same else f"{len(ours)} whole vs {len(theirs)} split"),
               same or sum(ours) > sum(theirs), f"{ours} vs {theirs}")
        w.call("close_document")
    _check(f"the addon splits bend lines at openings on exactly {sorted(ADDON_SPLITS_BEND_LINES)}",
           split == ADDON_SPLITS_BEND_LINES, str(sorted(split)))
    _check(f"compared {unfolded} of {len(ref['parts'])} parts (the addon unfolds no more)",
           unfolded == 7 and set(ref["parts"]) == set(PARTS), str(unfolded))


def test_addon_declarations(w, enclosure):
    print("\n[3] the addon's stored numbers are read without the addon")
    handle = _open_body(w, enclosure / "Side_wall.FCStd")
    flat = w.call("sheet_unfold", handle=handle, build=False)
    decl = flat["declared"]
    _check("declared thickness 2.0", decl["thickness_mm"] == 2.0, str(decl))
    _check("declared K 0.5 used", decl["k_factor"] == 0.5
           and "addon" in flat["bends"][0]["k_source"], str(flat["bends"][0]))
    _check("declared radii match the solid's",
           decl["radii_mm"] == decl["recovered_radii_mm"] == [0.1, 1.0], str(decl))
    _check("declared bend count matches",
           decl["wall_bend_count"] == decl["recovered_bend_count"] == 4, str(decl))
    _check("nothing contradicted", decl["mismatches"] == [])
    # the hems are 180-degree bends, the walls 90
    _check("two hems and two walls",
           sorted(b["angle_deg"] for b in flat["bends"]) == [90.0, 90.0, 180.0, 180.0])

    # K is a real input, not a label: a different K moves the blank, and the
    # caller's K outranks the addon's.
    other = w.call("sheet_unfold", handle=handle, build=False, k_factor=0.3)
    _check("caller K outranks the addon's",
           all(b["k_factor"] == 0.3 for b in other["bends"]))
    _check("a smaller K gives a smaller blank",
           other["blank_area_mm2"] < flat["blank_area_mm2"] - 1.0,
           f"{other['blank_area_mm2']} vs {flat['blank_area_mm2']}")
    # without the addon's K the corpus picks one, and says the result is a correlation
    w.call("close_document")
    handle = _open_body(w, enclosure / "Horizontal_support_busbar.FCStd")
    corpus = w.call("sheet_unfold", handle=handle, build=False)
    _check("no declared K -> correlation, with a band",
           corpus["fidelity"] == "correlation" and corpus["band_pct"] > 0,
           corpus["fidelity"])
    w.call("close_document")


def test_flat_solid_and_dxf(w, enclosure):
    print("\n[4] the flat blank is a real solid and the DXF a real cutting file")
    handle = _open_body(w, enclosure / "Door_metalsheet.FCStd")
    flat = w.call("sheet_unfold", handle=handle)
    _check("door: 51 non-circular cut-outs survive the unfold",
           len(flat["cutouts"]) == 51 and len(flat["holes"]) == 4,
           f"{len(flat['cutouts'])} cutouts, {len(flat['holes'])} holes")
    _check("flat solid volume = blank volume = folded volume (K=0.5)",
           abs(flat["volume"] - flat["blank_volume_mm3"]) < 1.0
           and abs(flat["volume"] - flat["volume_gate"]["solid_volume_mm3"])
           < 1e-3 * flat["volume"],
           f"{flat['volume']} / {flat['blank_volume_mm3']} / {flat['volume_gate']}")

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "door.dxf")
        res = w.call("sheet_flat_export", handle=handle, path=out)
        _check("export ok, from the solid",
               res["ok"] and res["source"] == "recovered_from_solid", str(res)[:200])
        parsed = sm.parse_dxf(open(out, encoding="utf-8").read())
    cut = [pl for pl in parsed["polylines"] if pl["layer"] == sm.LAYER_CUT]
    _check("DXF: outline + 51 cut-outs on CUT, all closed",
           len(cut) == 52 and all(pl["closed"] for pl in cut), str(len(cut)))
    _check("DXF: 4 circles", len(parsed["circles"]) == 4)
    bend_layers = [ln["layer"] for ln in parsed["lines"]]
    _check("DXF: 7 bend lines on BEND_UP / BEND_DOWN",
           len(bend_layers) == 7 and set(bend_layers) <= {sm.LAYER_BEND_UP,
                                                         sm.LAYER_BEND_DOWN},
           str(bend_layers))
    areas = sorted((_poly_area([tuple(p) for p in pl["points"]]) for pl in cut),
                   reverse=True)
    import math
    net = areas[0] - sum(areas[1:]) - sum(
        math.pi * c["radius"] ** 2 for c in parsed["circles"])
    _check("DXF: cut loops enclose the blank area",
           abs(net - flat["blank_area_mm2"]) < 1e-3 * flat["blank_area_mm2"],
           f"{net} vs {flat['blank_area_mm2']}")
    w.call("close_document")


def test_check_and_refusals(w, enclosure):
    print("\n[5] sheet_check screens them; what cannot be done is refused plainly")
    handle = _open_body(w, enclosure / "Side_wall.FCStd")
    res = w.call("sheet_check", handle=handle, material="Steel-A36")
    codes = {f["code"] for f in res["findings"]}
    _check("check ran on the recovered part",
           res["source"] == "recovered_from_solid" and res["thickness_mm"] == 2.0)
    _check("hems screened as hems", "hem_process_assumed" in codes, str(codes))
    _check("check carries the volume gate", res["volume_gate"]["ok"])
    try:
        w.call("sheet_refold", handle=handle)
        _check("refold of a recovered part is refused", False, "no error")
    except Exception as exc:
        _check("refold of a recovered part is refused",
               "no bend tree" in str(exc), str(exc))
    w.call("close_document")

    # a solid that is NOT a constant-thickness sheet must fail the gate rather than
    # develop quietly: a plate with a boss holds more material than its flat does.
    w.call("new_document", name="NotSheet")
    plate = w.call("add_primitive", kind="box", w=40, d=30, h=3)
    boss = w.call("add_primitive", kind="cylinder", r=6, h=10, placement=[20, 15, 0])
    lump = w.call("boolean_op", op="fuse", base=plate["handle"], tool=boss["handle"])
    flat = w.call("sheet_unfold", handle=lump["handle"], build=False)
    _check("a plate with a boss fails the volume gate",
           not flat["ok"] and not flat["volume_gate"]["ok"]
           and flat["fidelity"] == "correlation", str(flat["volume_gate"]))


# mechanical/Discovery_BOM.xlsx at the pinned commit, reduced to the rows that are
# MODELLED in Discovery_asm.FCStd: shipped name -> (source part file stem, qty).
SHIPPED_BOM = {
    "Door metal sheet": ("Door_metalsheet", 1),
    "Door locker": ("Handle_Southco-62-42-301-3", 1),
    "Hinge F6 leaf door": ("Hinge_door_part_F6_1_1_southco", 2),
    "Side wall": ("Side_wall", 2),
    "Wall Front right": ("wall_front_right", 1),
    "Wall Front left": ("wall_front_left", 1),
    "Wall back right": ("wall_back_right", 1),
    "Wall back left": ("wall_back_left", 1),
    "Back wall": ("Back_wall", 1),
    "Self clinching nut": ("SP-M6-1-PennEngineering", 8),
    "Hinge F6 frame leaf": ("Hinge_frame_part_F6_1_1_southco", 2),
    "Top": ("Top", 1),
    "Bottom": ("Bottom", 1),
    "Caster front + Caster Back": ("Caster_item_0_0_444_93", 4),
    "Horizontal support busbar": ("Horizontal_support_busbar", 1),
    "Support server lock": ("Support_server_lock", 5),
    "Support base left": ("Support_base_left", 5),
    "Support base right": ("Support_base_right", 5),
    "BusBar": ("Busbar", 1),
    "Busbar lug cover": ("BUS_BAR_LUG COVER", 1),
    "Power board support": ("support_power_board_asm", 1),
    "PSU support": ("PSU_Support", 1),
}
# the one row where the CAD and the spreadsheet disagree: the model places three
# door hinge leaves, two of them in exactly the same place
BOM_DISAGREES = {"Hinge F6 leaf door": 3}


def test_a2plus_assembly(w, root):
    print("\n[6] the A2plus assembly is usable without A2plus")
    doc = w.call("open_document", path=str(root / "Discovery_asm.FCStd"))
    a2p = doc.get("a2plus")
    _check("recognised as an A2plus assembly", bool(a2p), str(doc)[:200])
    if not a2p:
        return
    _check("52 placed parts, 112 constraint objects",
           a2p["parts"] == 52 and a2p["constraints"] == 112, str(a2p)[:200])
    # 9 of the 10 are A2plus's own doing: it stores a multi-solid source part as ONE
    # solid with several shells, which OCC rejects although every source part is
    # valid. The handle is the exception — it is bad geometry at source.
    _check("the 10 invalid cached shapes are named",
           len(a2p["invalid_shapes"]) == 10
           and {n.rsplit("_", 1)[0] for n in a2p["invalid_shapes"]} == {
               "Busbar", "Caster_item_0_0_444_93", "Handle_Southco-62-42-301-3",
               "Hinge_door_part_F6_1_1_southco", "support_power_board"},
           str(a2p["invalid_shapes"]))
    asm = w.call("register_handle", object=a2p["assembly"])["handle"]

    bom = {r["part"]: r["count"] for r in w.call("bom_extract", assembly=asm)}
    _check("BOM rows are source parts, not constraint objects or the assembly file",
           "Discovery_asm" not in bom and sum(bom.values()) == 52, str(bom))
    for name, (stem, qty) in SHIPPED_BOM.items():
        want = BOM_DISAGREES.get(name, qty)
        _check(f"BOM: {name} x{want}"
               + (f" (spreadsheet says {qty})" if name in BOM_DISAGREES else ""),
               bom.get(stem) == want, f"got {bom.get(stem)}")
    _check("the only modelled part the spreadsheet does not name: 4 aluminium nuts",
           set(bom) - {stem for stem, _ in SHIPPED_BOM.values()} == {"aluminum nut_pmm"}
           and bom["aluminum nut_pmm"] == 4, str(set(bom)))

    bb = w.call("bounding_box", handle=asm)
    _check("enclosure envelope 1036 x 248 x 712 mm",
           all(abs(a - b) < 1.0 for a, b in zip(bb["size"], (1036.3, 247.9, 712.1))),
           str(bb["size"]))
    hits = w.call("interference_check", assembly=asm, _timeout=900.0)
    # the duplicated hinge: one leaf sits entirely inside another
    dup = [h for h in hits if {h.get("a_label"), h.get("b_label")}
           == {"Hinge_door_part_F6_1_1_southco_001",
               "Hinge_door_part_F6_1_1_southco_003"}]
    _check("the duplicated hinge leaf is found as a full-volume clash",
           len(dup) == 1 and abs(dup[0]["interference_mm3"] - 7456.3) < 1.0,
           str(dup))

    # dfm_check (#529): the assembly's compound is 11,123 faces and the screen costs
    # three booleans per face against all of it, so it used to outlive the 120 s
    # call. It is a one-part, one-pull-axis screen: the assembly is refused at once,
    # by name, and the part it says to pass is screened.
    t0 = time.time()
    try:
        w.call("dfm_check", handle=asm, process="sheet")
        _check("dfm_check refuses the assembly", False, "no error")
    except Exception as e:
        msg = str(e)
        _check("dfm_check refuses the assembly, naming it and its 52 parts",
               "assembly of 52 parts" in msg and "A2plus assembly" in msg
               and "b_PSU_Support_001_" in msg and "register_handle" in msg, msg)
    took = time.time() - t0
    _check(f"...and answers at once ({took:.1f} s, was > 120 s)", took < 10.0, str(took))
    part = w.call("register_handle", object="b_PSU_Support_001_")["handle"]
    t0 = time.time()
    one = w.call("dfm_check", handle=part, process="sheet")
    _check(f"a part it names is screened: PSU_Support, 88 faces ({time.time() - t0:.1f} s)",
           one["n_faces"] == 88 and one["wall_thickness_stats"]["n"] > 0
           and "pass" in one, str(one)[:300])
    w.call("close_document")


def main():
    enclosure = _ocp_fixtures.discovery()
    if enclosure is None:
        _ocp_fixtures.skip("discovery")
        return 0
    enclosure = enclosure / "Enclosure"
    with Worker() as w:
        test_every_part_develops(w, enclosure)
        test_against_addon_unfold(w, enclosure)
        test_addon_declarations(w, enclosure)
        test_flat_solid_and_dxf(w, enclosure)
        test_check_and_refusals(w, enclosure)
        test_a2plus_assembly(w, enclosure.parent)
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
