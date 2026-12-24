"""The Design-for-X screens on live solids: each defect is planted by construction, beside a clean
twin that must pass. The references are the dimensions the part was built with.

Run: python3 tests/test_dfx_worker.py
"""
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker  # noqa: E402

_PASS = _FAIL = 0

TRAY = '''
import FreeCAD as App
import Part, math
V = App.Vector
def rect(l, w, z):
    return Part.makePolygon([V(x*l/2, y*w/2, z) for x, y in ((-1,-1),(1,-1),(1,1),(-1,1),(-1,-1))])
def frustum(l, w, h, draft, z=0.0):
    g = 2*h*math.tan(math.radians(draft))
    return Part.makeLoft([rect(l, w, z), rect(l+g, w+g, z+h)], True, True)
def tray(draft):
    return frustum(60, 40, 20, draft).cut(frustum(56, 36, 18, draft, 2))
s = %s
o = App.ActiveDocument.addObject("Part::Feature", "T")
o.Shape = s.Solids[0]
App.ActiveDocument.recompute()
'''


def _ok(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _near(label, got, want, tol):
    _ok(f"{label}: {got}", got is not None and abs(got - want) <= tol, f"want {want} +- {tol}")


def _box(w, l, d, h, at=(0, 0, 0)):
    return w.call("add_primitive", kind="box", w=l, d=d, h=h, placement=list(at))["handle"]


def _cyl(w, r, h, at):
    return w.call("add_primitive", kind="cylinder", r=r, h=h, placement=list(at))["handle"]


def _op(w, op, base, *tools):
    for t in tools:
        base = w.call("boolean_op", op=op, base=base, tool=t)["handle"]
    return base


def _tray(w, code):
    return w.call("run_script", code=TRAY % code)["registered"][-1]["handle"]


def _codes(res):
    return {f["code"] for f in res["findings"]}


def test_moulded_tray(w):
    """60 x 40 x 20 tray, 2 mm walls, 2 degrees of draft."""
    clean = w.call("dfm_check", handle=_tray(w, "tray(2)"), process="injection")
    _ok("a drafted tray passes", clean["pass"], clean["findings"])
    # normal to a wall that leans 2 degrees both faces lean together: 2 mm at the floor
    _near("thinnest wall", clean["wall_thickness_stats"]["min_mm"], 2.0, 0.05)
    straight = w.call("dfm_check", handle=_tray(w, "tray(0)"), process="injection")
    _ok("without draft all eight walls are named", len(straight["draft_violations"]) == 8, straight)
    _ok("and none is an undercut", straight["undercut_faces"] == [], straight["undercut_faces"])
    hole = w.call("dfm_check", process="injection",
                  handle=_tray(w, "tray(2).cut(Part.makeCylinder(3, 10, V(24,0,12), V(1,0,0)))"))
    _ok("a side hole is the one undercut", len(hole["undercut_faces"]) == 1 and not hole["pass"], hole)
    boss = w.call("dfm_check", process="injection",
                  handle=_tray(w, "tray(2).fuse(Part.makeCone(4, 3.65, 10, V(0,0,1.9)))"))
    _ok("a drafted round boss is no undercut", boss["undercut_faces"] == [], boss["undercut_faces"])
    # a rib 1.6 wide at the floor closing at 2 degrees a side over 18 mm
    tip = 1.6 - 2 * 18 * math.tan(math.radians(2))
    rib = w.call("dfm_check", process="injection", handle=_tray(
        w, "tray(2).fuse(frustum(1.6, 36.5, 18, -2, 2).common(frustum(56.2, 36.2, 18, 2, 2)))"))
    _ok("the rib is flagged at its tip", not rib["pass"] and rib["min_wall_violations"], rib)
    _near("tip width", min(f["value"] for f in rib["findings"] if f["code"] == "thin_wall"), tip, 0.1 * tip)


def test_moldability_reads_the_wall_not_the_part(w):
    res = w.call("moldability_check", model=_tray(w, "tray(2)"), material="PP", nominal_mm=2.0)
    _ok("a uniform PP tray is mouldable", res["pass"], res)
    _near("uniformity", res["thickness"]["uniformity_ratio"], 1.0, 0.06)
    boss = w.call("moldability_check", material="ABS", nominal_mm=2.0,
                  model=_tray(w, "tray(2).fuse(Part.makeCone(4, 3.65, 10, V(0,0,1.9)))"))
    _ok("an 8 mm boss on a 2 mm wall is a sink risk",
        not boss["pass"] and boss["thickest"]["wall_mm"] > 7.0, boss)


def test_rules_follow_the_process(w):
    cube = _box(w, 20, 20, 20)
    for process in ("cnc", "fdm", "sla", "sls"):
        res = w.call("dfm_check", handle=cube, process=process)
        _ok(f"a cube is makeable by {process}", res["pass"], res["findings"])
    res = w.call("dfm_check", handle=cube, process="injection")
    _ok("but not mouldable without draft", len(res["draft_violations"]) == 4, res)
    try:
        w.call("dfm_check", handle=cube, process="welding")
        _ok("an unknown process is refused", False)
    except Exception as e:  # noqa: BLE001 - the worker's own error type
        _ok("an unknown process is refused", "injection" in str(e), e)


def test_printing_a_tee(w):
    tee = _op(w, "fuse", _box(w, 10, 10, 30, (-5, -5, 0)), _box(w, 80, 10, 3, (-40, -5, 30)))
    up = w.call("dfm_check", handle=tee, process="fdm", pull_axis="+z")
    _ok("upright it needs support", not up["pass"] and "overhang" in _codes(up), up["findings"])
    _near("overhang area", up["printing"]["overhang_area_mm2"], 80 * 10 - 10 * 10, 7)
    down = w.call("dfm_check", handle=tee, process="fdm", pull_axis="-z")
    _ok("on its bar it does not", down["pass"], down["findings"])


def _block(w, *cuts):
    return _op(w, "cut", _box(w, 100, 60, 30), _cyl(w, 12, 30, (25, 30, 10)), *cuts)


def test_cnc_defects(w):
    clean = _block(w)
    res = w.call("cnc_machinability_check", model=clean)
    _ok("the clean block passes in one setup", res["pass"] and res["setups"] == 1, res["findings"])
    slot = w.call("cnc_machinability_check", model=_block(w, _box(w, 1, 80, 30, (70, -10, 5))))
    _ok("a 1 mm slot 25 deep is flagged", "narrow_slot" in _codes(slot), slot["findings"])
    _near("depth over width", slot["max_l_over_d_seen"], 25.0, 0.5)
    rib = w.call("cnc_machinability_check", model=_block(
        w, _box(w, 10, 80, 20, (60, -10, 20)), _box(w, 10, 80, 20, (70.5, -10, 20))))
    walls = [f["value"] for f in rib["findings"] if f["code"] == "thin_wall"]
    _ok("a rib between two pockets is flagged", bool(walls), rib["findings"])
    _near("rib", min(walls, default=0), 0.5, 0.02)
    bores = _op(w, "cut", _box(w, 80, 50, 20), _cyl(w, 10, 40, (25, 25, -10)), _cyl(w, 10, 40, (45.5, 25, -10)))
    web = w.call("dfm_check", handle=bores, process="cnc")
    _near("web between two bores", web["wall_thickness_stats"]["min_mm"], 0.5, 0.02)


CUT = '''
import FreeCAD as App
import Part
V = App.Vector
def upright(p, r):
    return p.makeFillet(r, [e for e in p.Edges if abs(e.tangentAt(e.FirstParameter).z) > 0.9])
def floor_filleted():
    p = upright(Part.makeBox(90, 30, 15, V(5, 15, 15)), 6)
    return p.makeFillet(3, [e for e in p.Edges if e.BoundBox.ZMax < 15.01])
o = App.ActiveDocument.addObject("Part::Feature", "C")
o.Shape = Part.makeBox(100, 60, 30).cut(%s)
App.ActiveDocument.recompute()
'''


def test_curved_cuts(w):
    def look(tool, **k):
        part = w.call("run_script", code=CUT % tool)["registered"][-1]["handle"]
        return w.call("cnc_machinability_check", model=part, **k)
    res = look("Part.makeSphere(12, V(50, 30, 32))")
    _ok("a dished pocket passes", res["pass"], res["findings"])
    res = look("Part.makeSphere(8, V(50, 30, 24))")
    _ok("a ball socket behind a narrow mouth is an undercut", "undercut" in _codes(res), res["findings"])
    res = look("floor_filleted()")
    _ok("a floor fillet's length is not depth", res["pass"], res["findings"])
    _near("the corner stands 15 - 3 on a 12 mm cutter", res["max_l_over_d_seen"], 1.0, 0.01)
    # corners of 1.2 mm radius, 25 deep
    res = look("upright(Part.makeBox(60, 30, 25, V(20, 15, 5)), 1.2)")
    _near("pocket corner", res["max_l_over_d_seen"], 25 / 2.4, 0.01)
    _ok("and it is flagged", "deep_pocket" in _codes(res), res["findings"])


def test_inputs_are_used_or_refused(w):
    bores = _op(w, "cut", _box(w, 70, 40, 25), _cyl(w, 8, 20, (20, 20, 8)), _cyl(w, 8, 20, (36.7, 20, 8)))
    for limit, want in ((None, False), (0.5, True), (0, True)):
        kw = {} if limit is None else {"min_wall_mm": limit}
        _ok(f"0.7 mm web against {limit}", w.call("cnc_machinability_check", model=bores, **kw)["pass"] is want
            and w.call("dfm_check", handle=bores, process="cnc", **kw)["pass"] is want)
    _ok("an empty face list does not hide the part",
        w.call("dfm_check", handle=bores, faces=[])["n_faces"] == 10)
    bend = {"id": "b", "angle_deg": 90, "inner_radius_mm": 0.5, "outer_length_mm": 30}
    sheet = {"thickness_mm": 2, "material": "AL6061-T6", "bends": [bend]}
    _ok("a sheet block alone is graded", not w.call("dfm_check", sheet=sheet)["pass"])
    _ok("and beside a handle", w.call("dfm_check", handle=bores, sheet=sheet)["process"] == "sheet")
    for kw in ({}, {"handle": bores, "faces": [{"name": "a", "draft_deg": 2}]},
               {"handle": bores, "process": "cnc", "sheet": sheet}):
        try:
            w.call("dfm_check", **kw)
            _ok(f"refused: {sorted(kw)}", False)
        except Exception as e:      # noqa: BLE001 - the worker's own error type
            _ok(f"refused: {sorted(kw)}", "handle" in str(e) or "sheet" in str(e), e)
    thin = w.call("sheet_base", thickness_mm=0.6, profile=[[0, 0], [70, 0], [70, 40], [0, 40]],
                  material="SS304")["handle"]
    _ok("a 0.6 mm sheet is a gauge, not a thin wall", w.call("dfm_check", handle=thin)["pass"])
    _ok("unless a limit is asked for", not w.call("dfm_check", handle=thin, min_wall_mm=0.8)["pass"])
    # a 1 mm rib on a 2 mm plate is exactly 2:1, which is allowed
    plate = _op(w, "fuse", _box(w, 60, 40, 2), _box(w, 1, 40, 12, (30, 0, 1.5)))
    _ok("exactly 2:1 passes", w.call("moldability_check", model=plate, material="ABS")["pass"])


def test_the_cad_frame_does_not_matter(w):
    part = _block(w)
    a = w.call("cnc_time_estimate", model=part, material="AL6061-T6")
    w.call("transform", handle=part, rotate_axis=[1, 1, 0], angle=30)
    b = w.call("cnc_time_estimate", model=part, material="AL6061-T6")
    _near("same time however it is turned", b["machine_time_min"] / a["machine_time_min"], 1.0, 0.01)
    res = w.call("cnc_machinability_check", model=part)
    _ok("same verdict", res["pass"] and res["setups"] == 1 and res["setup_axes"], res)
    drilled = _op(w, "cut", _block(w), _tilted_drill(w))
    res = w.call("cnc_machinability_check", model=drilled)
    _ok("a hole off every machine axis is an undercut", "undercut" in _codes(res), res["findings"])


def _tilted_drill(w):
    c = _cyl(w, 3, 80, (0, 0, 0))
    w.call("transform", handle=c, rotate_axis=[0, 1, 0], angle=25)
    w.call("transform", handle=c, translate=[60, 30, -10])
    return c


def test_setup_is_paid_once_per_batch(w):
    t = w.call("cnc_time_estimate", model=_block(w), material="AL6061-T6")
    _near("cycle time is the cutting only", t["cycle_time_hr"] * 60, t["cutting_min"], 0.01)
    for q in (1, 1000):
        c = w.call("cost_estimate", volume_mm3=1.7e5, material="AL6061-T6", quantity=q, machine_rate_usd_hr=60,
                   machine_time_hr=t["cycle_time_hr"], setup_min=t["setup_min_total"])
        _near(f"machining cost at {q}", c["process_cost"], t["cutting_min"] + t["setup_min_total"] / q, 0.02)


def main():
    with Worker() as w:
        for fn in (test_moulded_tray, test_moldability_reads_the_wall_not_the_part, test_rules_follow_the_process,
                   test_printing_a_tee, test_cnc_defects, test_curved_cuts,
                   test_inputs_are_used_or_refused, test_the_cad_frame_does_not_matter,
                   test_setup_is_paid_once_per_batch):
            print(fn.__name__)
            w.call("new_document", name=fn.__name__)
            fn(w)
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
