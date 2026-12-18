"""The scenario panel: harder parts, built on the real tool surface (review item 9).

Layer D (tests/test_reliability_tasks.py) is four easy tasks on a hand-written list
of nine tools, and sits at 100%. These are what a user actually asks for: holes on
a pattern, fillets on chosen edges, a shelled housing, a drawing exported to a
file, a static FEM solve whose answer has to agree with beam theory. Each one takes
a dozen or more calls and a choice among the 116 tools of the Claude Desktop
bundle (core, drawings, fem).

Each scenario has:

  prompt     what the agent is asked, in a user's words, never in a tool's name.
             ``{out}`` is a fresh output directory.
  reference  one correct tool sequence, as a generator: it yields (tool, args) and
             is sent each call's parsed result. The free tier drives it through the
             real server and FreeCAD and requires the checker to PASS, so a
             scenario that can't be built, or a checker that rejects a right
             answer, fails CI before any money is spent.
  wrong      the same sequence with one real mistake (a hole size, a bolt circle,
             a wall, a load). The free tier requires the checker to FAIL it, so
             each checker is shown to discriminate (the negative control).
  checker    (session, ctx) -> (passed, detail). It grades the artifact through
             the server's own inspection tools, never which tools were called:
             any path to the right part passes. It looks at every solid in the
             active document and passes if ANY of them is the part, so the agent
             may name and place things as it likes. Positions are measured from the
             part's own bounding box, so where it sits in space does not matter.

The checkers assert the property the prompt names, with tolerances a correct build
clears with room (0.3 mm on positions, 0.5% on volumes; 15% on the FEM answer,
which a coarse first-order mesh misses and a reasonable mesh meets).

A scenario may also have a ``setup`` (session, ctx) that prepares its inputs on the
trial's own server before the agent starts. ON_REQUEST scenarios (the STEP-in
bracket, #573 step 6) are replayed by the free tier like the rest but are not in the
default paid panel, so the paid panel and its baseline stay as they are: a paid run
takes one only when SCENARIOS names it.
"""
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import step_fixtures as _fx

# --- helpers the checkers share -------------------------------------------------

# Object types that are never the part itself.
_NOT_PARTS = ("TechDraw::", "Fem::", "App::", "Sketcher::", "Spreadsheet::", "Mesh::")


def _solids(s):
    """Every object in the active document that is ONE watertight solid, as
    {name, type, handle, volume, size, min} (size and min from the bounding box)."""
    out = []
    for o in s.call("list_objects").as_list():
        if not isinstance(o, dict) or o.get("type", "").startswith(_NOT_PARTS):
            continue
        reg = s.call("register_handle", {"object": o["name"], "prefix": "grade"})
        if not reg.ok:
            continue
        h = reg.data["handle"]
        cs = s.call("check_shape", {"handle": h})
        if not cs.ok or not cs.data.get("watertight_solid") or cs.data.get("solids") != 1:
            continue
        bb = s.call("bounding_box", {"handle": h})
        if not bb.ok:
            continue
        out.append({"name": o["name"], "type": o["type"], "handle": h,
                    "volume": cs.data["volume_mm3"], "size": bb.data["size"], "min": bb.data["min"]})
    return out


def _size_ok(size, want, tol=0.3):
    return all(abs(a - b) <= tol for a, b in zip(size, want))


def _vol_ok(v, want, rel=0.005):
    return abs(v - want) <= rel * want


def _holes(s, handle, radius, tol=0.05, axis=(0, 0, 1)):
    """Cylindrical faces of ``radius`` along ``axis``, grouped into holes.

    A hole's wall can come back as one face or as pieces (a seam split), so faces
    whose centroids sit within a diameter of each other are one hole, and the hole's
    axis point is their area-weighted centroid: for pieces that close the full
    circle that is on the axis. Returns [{center:[x,y,z], area}]."""
    faces = [f for f in s.call("list_faces", {"handle": handle}).as_list()
             if isinstance(f, dict) and f.get("kind") == "cylindrical"
             and abs(float(f.get("radius", -1)) - radius) <= tol]
    if axis is not None:
        faces = [f for f in faces if "axis" not in f
                 or abs(abs(sum(a * b for a, b in zip(f["axis"], axis))) - 1.0) < 1e-3]
    groups = []
    for f in faces:
        for g in groups:
            if any(math.dist(f["centroid"], m["centroid"]) <= 2 * radius + tol for m in g):
                g.append(f)
                break
        else:
            groups.append([f])
    holes = []
    for g in groups:
        area = sum(f["area"] for f in g)
        c = [sum(f["centroid"][i] * f["area"] for f in g) / area for i in range(3)]
        holes.append({"center": c, "area": area})
    return holes


def _xy_rel(hole, part):
    return (hole["center"][0] - part["min"][0], hole["center"][1] - part["min"][1])


def _match_points(found, want, tol=0.3):
    """Every wanted (x, y) has its own found point within tol, and nothing extra."""
    if len(found) != len(want):
        return False
    left = list(found)
    for w in want:
        hit = next((p for p in left if math.dist(p, w) <= tol), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


def _best(parts, grade):
    """grade(part) -> (ok, detail). Pass if any part passes; else the closest miss."""
    if not parts:
        return False, "no watertight solid in the document"
    misses = []
    for p in parts:
        ok, detail = grade(p)
        if ok:
            return True, f"{p['name']}: {detail}"
        misses.append(f"{p['name']}: {detail}")
    return False, " | ".join(misses[-3:])


def _fmt(v):
    return f"[{', '.join(f'{x:.2f}' for x in v)}]"


# --- 1. mounting plate: holes on a pattern + corner fillets ------------------------

PLATE_SIZE = (80.0, 60.0, 8.0)
PLATE_HOLE_R = 3.3
PLATE_HOLES = [(10, 10), (70, 10), (10, 50), (70, 50)]
PLATE_FILLET_R = 5.0
PLATE_VOLUME = (80 * 60 * 8 - 4 * math.pi * PLATE_HOLE_R ** 2 * 8
                - 4 * (PLATE_FILLET_R ** 2 - math.pi * PLATE_FILLET_R ** 2 / 4) * 8)


def ref_plate(ctx, wrong=False):
    r_hole = 2.75 if wrong else PLATE_HOLE_R
    yield "new_document", {"name": "Plate"}
    cur = (yield "add_primitive", {"kind": "box", "w": 80, "d": 60, "h": 8})["handle"]
    for x, y in PLATE_HOLES:
        cyl = (yield "add_primitive", {"kind": "cylinder", "r": r_hole, "h": 8, "placement": [x, y, 0]})
        cur = (yield "boolean_op", {"op": "cut", "base": cur, "tool": cyl["handle"]})["handle"]
    edges = yield "list_edges", {"handle": cur}
    edges = edges if isinstance(edges, list) else [edges]
    corners = [e["tag"] for e in edges if e["kind"] == "line" and abs(e["length"] - 8) < 1e-6
               and min(abs(e["centroid"][0]), abs(e["centroid"][0] - 80)) < 1e-6
               and min(abs(e["centroid"][1]), abs(e["centroid"][1] - 60)) < 1e-6]
    yield "fillet_edges", {"handle": cur, "edges": corners, "radius": PLATE_FILLET_R}


def check_plate(s, ctx):
    def grade(p):
        if not _size_ok(p["size"], PLATE_SIZE):
            return False, f"size {_fmt(p['size'])}, want {_fmt(PLATE_SIZE)}"
        holes = [_xy_rel(h, p) for h in _holes(s, p["handle"], PLATE_HOLE_R)]
        if not _match_points(holes, PLATE_HOLES):
            return False, f"Ø6.6 holes at {[_fmt(h) for h in holes]}, want {PLATE_HOLES}"
        fillets = [f for f in s.call("list_faces", {"handle": p["handle"]}).as_list()
                   if isinstance(f, dict) and f.get("kind") == "cylindrical"
                   and abs(float(f.get("radius", -1)) - PLATE_FILLET_R) <= 0.05]
        if len(fillets) < 4:
            return False, f"{len(fillets)} R5 corner faces, want 4"
        if not _vol_ok(p["volume"], PLATE_VOLUME):
            return False, f"volume {p['volume']:.1f}, want {PLATE_VOLUME:.1f}"
        return True, f"4 holes, 4 R5 corners, volume {p['volume']:.1f}"
    return _best(_solids(s), grade)


# --- 2. flange: bore + bolt circle --------------------------------------------------

FLANGE_OD, FLANGE_T, FLANGE_BORE, FLANGE_BOLT_D, FLANGE_PCD, FLANGE_N = 100.0, 12.0, 40.0, 9.0, 75.0, 6
FLANGE_VOLUME = FLANGE_T * math.pi * ((FLANGE_OD / 2) ** 2 - (FLANGE_BORE / 2) ** 2
                                       - FLANGE_N * (FLANGE_BOLT_D / 2) ** 2)


def ref_flange(ctx, wrong=False):
    pcd = 70.0 if wrong else FLANGE_PCD
    yield "new_document", {"name": "Flange"}
    cur = (yield "add_primitive", {"kind": "cylinder", "r": FLANGE_OD / 2, "h": FLANGE_T})["handle"]
    bore = yield "add_primitive", {"kind": "cylinder", "r": FLANGE_BORE / 2, "h": FLANGE_T}
    cur = (yield "boolean_op", {"op": "cut", "base": cur, "tool": bore["handle"]})["handle"]
    for i in range(FLANGE_N):
        a = 2 * math.pi * i / FLANGE_N
        cyl = yield "add_primitive", {"kind": "cylinder", "r": FLANGE_BOLT_D / 2, "h": FLANGE_T,
                                      "placement": [pcd / 2 * math.cos(a), pcd / 2 * math.sin(a), 0]}
        cur = (yield "boolean_op", {"op": "cut", "base": cur, "tool": cyl["handle"]})["handle"]


def check_flange(s, ctx):
    want_size = (FLANGE_OD, FLANGE_OD, FLANGE_T)

    def grade(p):
        if not _size_ok(p["size"], want_size):
            return False, f"size {_fmt(p['size'])}, want {_fmt(want_size)}"
        cx, cy = p["min"][0] + FLANGE_OD / 2, p["min"][1] + FLANGE_OD / 2
        bores = _holes(s, p["handle"], FLANGE_BORE / 2)
        if len(bores) != 1 or math.dist(bores[0]["center"][:2], (cx, cy)) > 0.3:
            return False, f"{len(bores)} Ø40 bore(s), want one on the axis"
        bolts = _holes(s, p["handle"], FLANGE_BOLT_D / 2)
        radii = [math.dist(h["center"][:2], (cx, cy)) for h in bolts]
        if len(bolts) != FLANGE_N or any(abs(r - FLANGE_PCD / 2) > 0.3 for r in radii):
            return False, f"{len(bolts)} Ø9 holes at radii {_fmt(radii)}, want {FLANGE_N} at {FLANGE_PCD / 2}"
        ang = sorted(math.degrees(math.atan2(h["center"][1] - cy, h["center"][0] - cx)) % 360 for h in bolts)
        gaps = [(ang[(i + 1) % FLANGE_N] - ang[i]) % 360 for i in range(FLANGE_N)]
        if any(abs(g - 360 / FLANGE_N) > 0.5 for g in gaps):
            return False, f"bolt holes {_fmt(gaps)} degrees apart, want {360 / FLANGE_N}"
        if not _vol_ok(p["volume"], FLANGE_VOLUME):
            return False, f"volume {p['volume']:.1f}, want {FLANGE_VOLUME:.1f}"
        return True, f"bore + 6 holes on PCD 75, volume {p['volume']:.1f}"
    return _best(_solids(s), grade)


# --- 3. L-bracket: two plates joined + holes ----------------------------------------

BRACKET_SIZE = (60.0, 40.0, 50.0)
BRACKET_T = 6.0
BRACKET_HOLE_R = 4.0
BRACKET_HOLES = [(15, 17), (45, 17)]
BRACKET_VOLUME = 60 * 40 * 6 + 60 * 6 * 44 - 2 * math.pi * BRACKET_HOLE_R ** 2 * 6


def ref_bracket(ctx, wrong=False):
    rise = 40.0 if wrong else 44.0
    yield "new_document", {"name": "Bracket"}
    base = (yield "add_primitive", {"kind": "box", "w": 60, "d": 40, "h": 6})["handle"]
    up = (yield "add_primitive", {"kind": "box", "w": 60, "d": 6, "h": rise, "placement": [0, 34, 6]})["handle"]
    cur = (yield "boolean_op", {"op": "fuse", "base": base, "tool": up})["handle"]
    for x, y in BRACKET_HOLES:
        cyl = yield "add_primitive", {"kind": "cylinder", "r": BRACKET_HOLE_R, "h": 6, "placement": [x, y, 0]}
        cur = (yield "boolean_op", {"op": "cut", "base": cur, "tool": cyl["handle"]})["handle"]


def check_bracket(s, ctx):
    def grade(p):
        if not _size_ok(p["size"], BRACKET_SIZE):
            return False, f"size {_fmt(p['size'])}, want {_fmt(BRACKET_SIZE)}"
        holes = [_xy_rel(h, p) for h in _holes(s, p["handle"], BRACKET_HOLE_R)]
        if not _match_points(holes, BRACKET_HOLES):
            return False, f"Ø8 holes at {[_fmt(h) for h in holes]}, want {BRACKET_HOLES}"
        if not _vol_ok(p["volume"], BRACKET_VOLUME):
            return False, f"volume {p['volume']:.1f}, want {BRACKET_VOLUME:.1f}"
        return True, f"one solid, 2 holes in the base, volume {p['volume']:.1f}"
    return _best(_solids(s), grade)


# --- 4. open-top enclosure: shell + drain hole --------------------------------------

BOX_SIZE = (60.0, 40.0, 30.0)
BOX_WALL = 2.0
BOX_DRAIN_R = 5.0
BOX_VOLUME = 60 * 40 * 30 - 56 * 36 * 28 - math.pi * BOX_DRAIN_R ** 2 * BOX_WALL


def ref_enclosure(ctx, wrong=False):
    wall = 3.0 if wrong else BOX_WALL
    yield "new_document", {"name": "Enclosure"}
    box = (yield "add_primitive", {"kind": "box", "w": 60, "d": 40, "h": 30})["handle"]
    top = yield "query_faces", {"handle": box, "predicate": {"type": "planar", "normal_dir": [0, 0, 1]}}
    top = top[0] if isinstance(top, list) else top
    cur = (yield "shell_solid", {"handle": box, "faces": [top["tag"]], "thickness": wall})["handle"]
    drain = yield "add_primitive", {"kind": "cylinder", "r": BOX_DRAIN_R, "h": 10, "placement": [30, 20, -5]}
    yield "boolean_op", {"op": "cut", "base": cur, "tool": drain["handle"]}


def check_enclosure(s, ctx):
    def grade(p):
        if not _size_ok(p["size"], BOX_SIZE):
            return False, f"size {_fmt(p['size'])}, want {_fmt(BOX_SIZE)}"
        drains = [_xy_rel(h, p) for h in _holes(s, p["handle"], BOX_DRAIN_R)]
        if not _match_points(drains, [(30, 20)]):
            return False, f"Ø10 drain at {[_fmt(h) for h in drains]}, want (30, 20)"
        if not _vol_ok(p["volume"], BOX_VOLUME):
            return False, f"volume {p['volume']:.1f}, want {BOX_VOLUME:.1f} (2 mm walls and floor, open top)"
        return True, f"2 mm shell, open top, drain, volume {p['volume']:.1f}"
    return _best(_solids(s), grade)


# --- 5. drawing: part + 3 views + dimensions, exported to DXF -----------------------

DRAW_SIZE = (60.0, 40.0, 10.0)
DRAW_HOLE_R = 6.0
DRAW_VOLUME = 60 * 40 * 10 - math.pi * DRAW_HOLE_R ** 2 * 10


def ref_drawing(ctx, wrong=False):
    yield "new_document", {"name": "Spacer"}
    cur = (yield "add_primitive", {"kind": "box", "w": 60, "d": 40, "h": 10})["handle"]
    cyl = yield "add_primitive", {"kind": "cylinder", "r": DRAW_HOLE_R, "h": 10, "placement": [30, 20, 0]}
    cur = (yield "boolean_op", {"op": "cut", "base": cur, "tool": cyl["handle"]})["handle"]
    page = (yield "make_drawing_page", {"name": "SpacerDrawing"})["handle"]
    yield "add_projection_group", {"page": page, "body": cur, "views": ["Front", "Top", "Right"]}
    yield "add_dimension", {"page": page, "auto": True}
    if not wrong:   # the mistake: never exported
        yield "export_drawing", {"page": page, "path": os.path.join(ctx["out"], "spacer.dxf")}


def check_drawing(s, ctx):
    dxf = os.path.join(ctx["out"], "spacer.dxf")
    if not os.path.isfile(dxf):
        return False, f"no DXF at {os.path.basename(dxf)}"
    with open(dxf, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if "ENTITIES" not in text or "EOF" not in text or os.path.getsize(dxf) < 1000:
        return False, f"{os.path.basename(dxf)} is not a DXF drawing ({os.path.getsize(dxf)} bytes)"
    types = [o.get("type", "") for o in s.call("list_objects").as_list() if isinstance(o, dict)]
    views = sum(t in ("TechDraw::DrawProjGroupItem", "TechDraw::DrawViewPart") for t in types)
    # Distance dims are DrawViewDimension; auto/extent dims are DrawViewDimExtent.
    dims = sum(t.startswith("TechDraw::DrawViewDim") for t in types)
    if views < 3 or dims < 2:
        return False, f"{views} views and {dims} dimensions on the drawing, want 3+ and 2+"

    def grade(p):
        if not _size_ok(p["size"], DRAW_SIZE):
            return False, f"size {_fmt(p['size'])}, want {_fmt(DRAW_SIZE)}"
        holes = [_xy_rel(h, p) for h in _holes(s, p["handle"], DRAW_HOLE_R)]
        if not _match_points(holes, [(30, 20)]) or not _vol_ok(p["volume"], DRAW_VOLUME):
            return False, f"Ø12 hole at {[_fmt(h) for h in holes]}, volume {p['volume']:.1f}"
        return True, f"part right; {views} views, {dims} dimensions, DXF {os.path.getsize(dxf)} B"
    return _best(_solids(s), grade)


# --- 6. FEM: cantilever answer within 15% of beam theory -----------------------------

BAR = (120.0, 12.0, 8.0)          # L along X, b along Y, h along Z
BAR_E, BAR_F = 210_000.0, 50.0    # MPa, N (downward, -Z)
BAR_I = BAR[1] * BAR[2] ** 3 / 12
BAR_DELTA = BAR_F * BAR[0] ** 3 / (3 * BAR_E * BAR_I)   # 0.2679 mm
BAR_TOL = 0.15


def ref_fem(ctx, wrong=False):
    force = 2 * BAR_F if wrong else BAR_F
    L, b, h = BAR
    yield "new_document", {"name": "Cantilever"}
    beam = (yield "add_primitive", {"kind": "box", "w": L, "d": b, "h": h})["handle"]
    root = yield "query_faces", {"handle": beam, "predicate": {"type": "planar", "normal_dir": [-1, 0, 0]}}
    tip = yield "query_faces", {"handle": beam, "predicate": {"type": "planar", "normal_dir": [1, 0, 0]}}
    root, tip = (root[0] if isinstance(root, list) else root), (tip[0] if isinstance(tip, list) else tip)
    edges = yield "list_edges", {"handle": beam}
    edges = edges if isinstance(edges, list) else [edges]
    vertical = [e for e in edges if e["kind"] == "line" and abs(e["length"] - h) < 1e-6
                and abs(e["centroid"][0] - L) < 1e-6]
    an = (yield "fem_new_analysis", {"name": "BarAnalysis"})["handle"]
    yield "fem_set_solver", {"analysis": an, "kind": "ccx"}
    yield "fem_set_material", {"analysis": an, "body": beam, "material": {
        "YoungsModulus": f"{BAR_E:.0f} MPa", "PoissonRatio": "0.30", "Density": "7850 kg/m^3", "Name": "Steel"}}
    yield "fem_add_constraint", {"analysis": an, "kind": "fixed", "refs": [{"handle": beam, "tag": root["tag"]}]}
    yield "fem_add_constraint", {"analysis": an, "kind": "force", "refs": [{"handle": beam, "tag": tip["tag"]}],
                                 "force": force, "direction": {"handle": beam, "edge": vertical[0]["tag"]}}
    yield "fem_mesh", {"analysis": an, "body": beam, "char_length": 4, "element_order": "2nd"}
    yield "fem_run", {"analysis": an}
    yield "fem_results", {"analysis": an}


def check_fem(s, ctx):
    bars = [p for p in _solids(s) if _size_ok(p["size"], BAR)]
    if not bars:
        return False, f"no {BAR[0]:.0f} x {BAR[1]:.0f} x {BAR[2]:.0f} mm bar in the document"
    answers = []
    for o in s.call("list_objects").as_list():
        if not isinstance(o, dict) or o.get("type") != "Fem::FemAnalysis":
            continue
        h = s.call("register_handle", {"object": o["name"], "prefix": "grade"})
        res = s.call("fem_results", {"analysis": h.data["handle"]}) if h.ok else None
        if res is not None and res.ok and isinstance(res.data, dict) and "max_displacement_mm" in res.data:
            answers.append(float(res.data["max_displacement_mm"]))
    if not answers:
        return False, "no solved analysis with results"
    best = min(answers, key=lambda d: abs(d - BAR_DELTA))
    err = abs(best - BAR_DELTA) / BAR_DELTA
    ok = err <= BAR_TOL
    return ok, f"max displacement {best:.4f} mm, beam theory {BAR_DELTA:.4f} ({err:.0%} off, allowed {BAR_TOL:.0%})"


# --- 7 (on request). STEP in: a supplier's bracket, FEM by sidecar region name ------

STEP_IN_TOL = 0.15
_STEP_IN_WANT = {}   # the reference answer, solved once per process


def setup_step_in(s, ctx):
    """Build the l_bracket scenario's bracket on this trial's server, export it to
    {out}/bracket.step with its sidecar, solve the reference load case once per
    process, and close the source document so the agent starts with none open."""
    def call(_tool, /, **args):  # positional-only: several tools take a 'name' argument
        return s.call_ok(_tool, args)
    out = Path(ctx["out"])
    handle = _fx.replay(call, ref_bracket, ctx)
    step = out / "bracket.step"
    call("export_shape", path=str(step))
    mp, faces = call("mass_properties", handle=handle), call("list_faces", handle=handle)
    _fx.write(_fx.bracket_sidecar(step, mp, faces), out / "bracket.sidecar.json")
    if "max_displacement_mm" not in _STEP_IN_WANT:
        named = _fx.bracket_regions(faces)

        def ref(name):
            return [{"handle": handle, "tag": named[name][0]["tag"]}]
        _, res = _fx.solve_bracket(call, "Reference", handle, ref("base_underside"),
                                   ref("upright_top"), ref("upright_front")[0])
        _STEP_IN_WANT["max_displacement_mm"] = float(res["max_displacement_mm"])
    ctx["want_mm"] = _STEP_IN_WANT["max_displacement_mm"]
    call("close_document", name="active")


def ref_step_in(ctx, wrong=False):
    force = 2 * _fx.BRACKET_PUSH_N if wrong else _fx.BRACKET_PUSH_N
    res = yield "step_open", {"sidecar_path": os.path.join(ctx["out"], "bracket.sidecar.json")}
    body = res["bodies"]["bracket"]["handle"]
    front = res["regions"]["upright_front"]["faces"][0]
    an = (yield "fem_new_analysis", {"name": "BracketAnalysis"})["handle"]
    yield "fem_set_solver", {"analysis": an, "kind": "ccx"}
    yield "fem_set_material", {"analysis": an, "body": body, "material": {
        "YoungsModulus": "210000 MPa", "PoissonRatio": "0.30", "Density": "7850 kg/m^3",
        "Name": "Steel"}}
    yield "fem_add_constraint", {"analysis": an, "kind": "fixed", "refs": [{"region": "base_underside"}]}
    yield "fem_add_constraint", {"analysis": an, "kind": "force", "refs": [{"region": "upright_top"}],
                                 "force": force, "direction": {"handle": front["handle"], "tag": front["tag"]},
                                 "reversed": _fx.FRONT_DIRECTION_REVERSED}
    yield "fem_mesh", {"analysis": an, "body": body, "char_length": 3, "element_order": "2nd"}
    yield "fem_run", {"analysis": an}
    yield "fem_results", {"analysis": an}


def check_step_in(s, ctx):
    want = ctx.get("want_mm")
    if not want:
        return False, "the setup left no reference answer"
    solids = _solids(s)
    if not any(_size_ok(p["size"], BRACKET_SIZE) for p in solids):
        return False, "the supplier's bracket is not in the active document"
    # step_open leaves one Part::Feature per sidecar body, named after it; a bracket
    # rebuilt from the prompt has none, so this grades that the STEP file was opened.
    if not any(p["name"] == "bracket" and p["type"] == "Part::Feature" and
               _size_ok(p["size"], BRACKET_SIZE) for p in solids):
        return False, "the bracket was not opened from bracket.step (no 'bracket' body)"
    answers = []
    for o in s.call("list_objects").as_list():
        if not isinstance(o, dict) or o.get("type") != "Fem::FemAnalysis":
            continue
        h = s.call("register_handle", {"object": o["name"], "prefix": "grade"})
        res = s.call("fem_results", {"analysis": h.data["handle"]}) if h.ok else None
        if res is not None and res.ok and isinstance(res.data, dict) and "max_displacement_mm" in res.data:
            answers.append(float(res.data["max_displacement_mm"]))
    if not answers:
        return False, "no solved analysis with results"
    best = min(answers, key=lambda d: abs(d - want))
    err = abs(best - want) / want
    return err <= STEP_IN_TOL, (f"max displacement {best:.4f} mm, the reference run "
                                f"{want:.4f} ({err:.0%} off, allowed {STEP_IN_TOL:.0%})")


# --- the panel ---------------------------------------------------------------------

@dataclass
class Scenario:
    id: str
    prompt: str
    reference: Callable
    checker: Callable
    setup: Optional[Callable] = None


SCENARIOS = [
    Scenario(
        "plate_holes_fillet",
        "Model an aluminium mounting plate, 80 mm long (X), 60 mm wide (Y) and 8 mm thick (Z). "
        "It needs four 6.6 mm diameter through-holes for M6 bolts, each centred 10 mm in from "
        "the two nearest edges, and its four vertical corner edges rounded to a 5 mm radius.",
        ref_plate, check_plate),
    Scenario(
        "flange_bolt_circle",
        "Model a flat round flange: 100 mm outside diameter, 12 mm thick, axis along Z, with a "
        "40 mm diameter centre bore and six 9 mm bolt holes equally spaced on a 75 mm diameter "
        "bolt circle.",
        ref_flange, check_flange),
    Scenario(
        "l_bracket",
        "Model an L-bracket as one solid from 6 mm plate. The base lies flat: 60 mm along X, "
        "40 mm along Y, 6 mm thick. The upright stands on the base along its back edge (the edge "
        "at the largest Y), is the full 60 mm wide, and the bracket is 50 mm tall overall from "
        "the underside of the base. Put two 8 mm through-holes in the base, 15 mm in from each "
        "end along X and 17 mm back from the front edge.",
        ref_bracket, check_bracket),
    Scenario(
        "open_enclosure",
        "Model an open-top electronics enclosure: 60 x 40 x 30 mm outside (30 is the height, Z "
        "up), 2 mm walls and a 2 mm floor, open at the top, with a 10 mm diameter drain hole "
        "through the centre of the floor.",
        ref_enclosure, check_enclosure),
    Scenario(
        "spacer_drawing",
        "Model a 60 x 40 x 10 mm spacer plate with a 12 mm diameter through-hole in the middle. "
        "Then make a drawing of it with front, top and right views and its overall dimensions, "
        "and export the drawing as a DXF file to {out}/spacer.dxf for the machine shop.",
        ref_drawing, check_drawing),
    Scenario(
        "cantilever_fem",
        "A steel bar 120 mm long (X), 12 mm wide (Y) and 8 mm deep (Z) is clamped at its x = 0 "
        "end, and a 50 N load pushes straight down (-Z) on its free end face. Steel: E = 210 GPa, "
        "Poisson's ratio 0.3. Model it and run a linear static finite-element analysis. I need "
        "the tip deflection accurate to within a few percent, so mesh it well enough for that.",
        ref_fem, check_fem),
]

# Replayed by the free tier, left out of the default paid panel (see the header).
ON_REQUEST = [
    Scenario(
        "step_in_bracket_fem",
        "A supplier sent a steel L-bracket as a STEP file, {out}/bracket.step, with an "
        "AnkusDrive sidecar file, {out}/bracket.sidecar.json, that names its faces and "
        "describes the load case. Open the STEP file through its sidecar so the named faces "
        "come with it. The underside of the base is bolted down (fixed), and 500 N pushes on "
        "the top face of the upright toward the front (the -Y direction). Steel: E = 210 GPa, "
        "Poisson's ratio 0.3. Run a linear static finite-element analysis, meshed finely "
        "enough for the deflection to be accurate to a few percent, and tell me the maximum "
        "deflection and whether it meets the sidecar's 0.5 mm limit.",
        ref_step_in, check_step_in, setup=setup_step_in),
]

ALL = SCENARIOS + ON_REQUEST
BY_ID = {sc.id: sc for sc in ALL}

# Every tool a reference calls: the free tier checks each is on the surface the
# agent gets, so the panel never asks for something the agent can't reach.
REFERENCE_TOOLS = frozenset({
    "new_document", "add_primitive", "boolean_op", "list_edges", "fillet_edges", "query_faces",
    "shell_solid", "make_drawing_page", "add_projection_group", "add_dimension", "export_drawing",
    "fem_new_analysis", "fem_set_solver", "fem_set_material", "fem_add_constraint", "fem_mesh",
    "fem_run", "fem_results", "step_open"})
# Tools the checkers call. They are called by the harness, not offered to the model.
CHECKER_TOOLS = frozenset({"list_objects", "register_handle", "check_shape", "bounding_box",
                           "list_faces", "fem_results"})
# Tools a scenario's setup calls on the trial's server before the agent starts.
SETUP_TOOLS = frozenset({
    "new_document", "add_primitive", "boolean_op", "export_shape", "mass_properties",
    "list_faces", "close_document", "fem_new_analysis", "fem_set_solver", "fem_set_material",
    "fem_add_constraint", "fem_mesh", "fem_run", "fem_results"})
