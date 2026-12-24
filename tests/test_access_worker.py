"""access_check end to end through the FreeCAD worker, on assemblies whose clearances are known
by construction. The verdicts are then checked a second way, with exact B-rep solids of the
tool standing in the assembly.

Run: python3 tests/test_access_worker.py
"""
import math
import sys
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


def _near(label, got, want, tol):
    _check(label, isinstance(got, (int, float)) and abs(got - want) <= tol, f"got {got!r}, want {want}")


def _box(w, x, y, z, dx, dy, dz, name=None):
    return w.call("add_primitive", kind="box", w=dx, d=dy, h=dz, placement=[x, y, z], **({"name": name} if name else {}))["handle"]


def _cyl(w, r, h, at):
    return w.call("add_primitive", kind="cylinder", r=r, h=h, placement=list(at))["handle"]


def _cut(w, base, *tools):
    for t in tools:
        base = w.call("boolean_op", op="cut", base=base, tool=t)["handle"]
    return base


def _screw(w, at, kind="socket_head_cap_screw", size="M6", length=20.0):
    return w.call("add_fastener", kind=kind, size=size, length=length, placement=list(at))["handle"]


def _refused(w, label, text, **args):
    try:
        got = w.call("access_check", **args)
        _check(label, False, f"answered {got}")
    except Exception as e:          # noqa: BLE001
        _check(label, text in str(e), str(e)[:300])


def _tool(row, start):
    """The tool whose name starts so, the shortest name first."""
    got = [t for t in row["tools_that_fit"] + row["tools_that_do_not"] if t["tool"].startswith(start)]
    return min(got, key=lambda t: len(t["tool"]), default={})


def _plate(w, hole=3.3):
    return _cut(w, _box(w, -30, -30, 0, 60, 60, 10), _cyl(w, hole, 30, (0, 0, -10)))


def test_tools_beside_a_wall(w):
    print("an M6 screw 9 mm from a wall")
    w.call("new_document", name="wall")
    parts = [_plate(w), _box(w, 9, -30, 10, 5, 60, 60), _screw(w, (0, 0, 10))]
    r = w.call("access_check", target=parts)
    f = r["fasteners"][0]
    _check("read as an M6 with its 5 mm key", (f["size"], f["drive"]["mm"], f["drive"]["basis"]) == ("M6", 5, "ISO 4762"), f)
    key = _tool(f, "5 mm hex key, short arm")
    _near("the key clears the wall by 9 - 5.774/2", key.get("clearance_mm"), 6.11, 0.03)
    # wall corners at (9, +-30): 73.3 deg out, and the arm's half width there
    want = 360 - 2 * math.degrees(math.atan2(30, 9) + math.asin(5.7735 / 2 / math.hypot(9, 30)))
    _near("and swings to the wall's corners", key.get("swing_deg"), want, 0.5)
    bit = _tool(f, "5 mm bit")
    _check("a 20 mm ratchet head is 1 mm short", bit["blocked_by"][0]["overlap_mm"] == 1.0
           and bit["largest_dia_mm"] == 18.0, bit)
    # The same two claims, asked of exact solids.
    for dia, want in ((17.9, "clear"), (18.4, "interference")):
        t = _cyl(w, dia / 2, 40, (0, 0, 16))
        _check(f"a solid dia {dia} cylinder there: {want}", w.call("min_clearance", a=t, b=parts[1])["status"] == want)
    bolt = _screw(w, (0, 0, 10), "hex_bolt")
    f = w.call("access_check", target=[parts[0], parts[1], bolt])["fasteners"][0]
    _check("a hex bolt there takes an extension bar", "extension" in f["smallest_tool"], f["smallest_tool"])
    _check("not an open wrench", _tool(f, "10 mm open").get("why", "").startswith("wrench head"), f)


def test_thin_obstacle(w):
    print("a 0.05 mm shim in the way")
    w.call("new_document", name="foil")
    foil = _cut(w, _box(w, -30, -30, 28, 60, 60, 0.05), _cyl(w, 4, 5, (0, 0, 26)))
    s = _screw(w, (0, 0, 10))
    r = w.call("access_check", target=[_plate(w), foil, s])
    f = r["fasteners"][0]
    _check("the 10 mm head cannot pass its 8 mm hole", f["insert"]["ok"] is False, f["insert"])
    _near("it stops after 12 mm", f["insert"]["travel_mm"], 12.0, 0.01)
    _near("8 mm short of coming out", f["insert"]["short_by_mm"], 8.0, 0.01)
    _check("but the screwdriver's blade reaches it", _tool(f, "5 mm hex screwdriver").get("clearance_mm") == 1.11, f)
    r = w.call("access_check", target=[_plate(w), foil, s], ignore=[foil])
    _check("with the shim ignored it is free", r["ok"] is True, r)
    lid = _box(w, -25, -25, 40, 50, 50, 4)
    lip = _box(w, 23.5, -30, 60, 10, 60, 0.05)
    r = w.call("access_check", target=[lid, lip], remove=[lid], directions=["+z", "-x"])
    d = {tuple(x["direction"]): x for x in r["remove"][0]["directions"]}
    _check("a part passes the shim sideways", r["ok"] is True and set(d) == {(-1.0, 0.0, 0.0)}, r)
    r = w.call("access_check", target=[lid, lip], remove=[lid], directions=["+z"])["remove"][0]["directions"][0]
    _near("upwards it hits after 16 mm", r["travel_mm"], 16.0, 0.11)
    _near("caught by 1.5 mm", r["overlap_mm"], 1.5, 0.04)


def test_insertion(w):
    print("what the screw itself runs into")
    w.call("new_document", name="ins")
    solid = _box(w, -20, -20, -40, 40, 40, 50)
    f = w.call("access_check", target=[solid, _screw(w, (0, 0, 10))])["fasteners"][0]
    _check("a screw drawn into solid metal has no hole", f["insert"]["ok"] is False
           and "no hole" in f["insert"]["blocked_by"][0]["why"], f["insert"])
    tapped = _cut(w, solid, _cyl(w, 2.5, 25, (0, 0, -14)))
    f = w.call("access_check", target=[tapped, _screw(w, (0, 0, 10))])["fasteners"][0]
    _check("a 5 mm tap hole is a thread, not a collision", f["ok"] is True and f["insert"].get("threads_into"), f["insert"])
    sunk = _cut(w, _plate(w), _cyl(w, 4.5, 10, (0, 0, 4)))
    f = w.call("access_check", target=[sunk, _screw(w, (0, 0, 4))])["fasteners"][0]
    _near("a 9 mm counterbore for a 10 mm head", f["insert"]["blocked_by"][0]["overlap_mm"], 0.5, 0.02)
    lid = _box(w, -30, -30, 36, 60, 60, 3)
    f = w.call("access_check", target=[_plate(w), lid, _screw(w, (0, 0, 10))])["fasteners"][0]
    _near("20 mm above the head, 20 needed", f["insert"]["travel_mm"], 20.0, 0.01)
    _check("which is enough, and it leaves sideways", f["insert"]["ok"] is True, f["insert"])
    f = w.call("access_check", target=[_plate(w), lid, _screw(w, (0, 0, 10), length=25)])["fasteners"][0]
    _near("a 25 mm screw is 5 mm short", f["insert"]["short_by_mm"], 5.0, 0.01)
    _check("and names the lid", f["insert"]["blocked_by"][0]["part"] == w.call("get_object", handle=lid)["name"], f["insert"])


def test_nut_in_a_channel(w):
    print("an M8 nut between two walls")
    w.call("new_document", name="nut")
    # walls 12 mm either side of a stud, 40 tall
    walls = [_box(w, -100, -40, 0, 200, 80, 10), _box(w, -100, 12, 10, 200, 5, 40), _box(w, -100, -17, 10, 200, 5, 40)]
    nut = w.call("add_fastener", kind="hex_nut", size="M8", placement=[0, 0, 10])["handle"]
    f = w.call("access_check", target=[*walls, _cyl(w, 4, 15, (0, 0, 10)), nut])["fasteners"][0]
    _check("read as an M8 nut, seat down", (f["kind"], f["size"], f["axis"][2]) == ("hex_nut", "M8", 1.0), f)
    _near("it lifts off the stud: 15 mm", f["insert"]["needs_travel_mm"], 15.0, 0.02)
    _check("a 29 mm wrench head does not fit 24 mm", _tool(f, "13 mm open").get("largest_dia_mm") == 24.0, f)
    short = _tool(f, "13 mm socket on a 3/8 in ratchet")
    _check("nor a 32 mm ratchet head", "ratchet head" in short.get("why", "") and short["largest_dia_mm"] == 24.0, short)
    _check("a deep socket stands above the walls", f["smallest_tool"].startswith("13 mm deep socket"), f["smallest_tool"])
    long = w.call("access_check", target=[*walls, _cyl(w, 4, 20, (0, 0, 10)), nut])["fasteners"][0]
    why = _tool(long, "13 mm socket on a 3/8 in ratchet with a 75").get("why", "")
    _check("13 mm of stud bottoms in a plain socket", "on the axis" in why, long)


def test_imported_step_screws(w):
    print("screws that arrive as plain STEP solids")
    w.call("new_document", name="made")
    code = """
import Part, math
V = App.Vector
def hexa(af, h, z):
    r = af / math.sqrt(3)
    p = [V(r*math.cos(math.radians(60*i)), r*math.sin(math.radians(60*i)), z) for i in range(7)]
    return Part.Face(Part.makePolygon(p)).extrude(V(0, 0, h))
cap = Part.makeCylinder(5, 6).fuse(Part.makeCylinder(3, 16, V(0,0,-16))).cut(hexa(5.02, 4, 3)).removeSplitter()
csk = Part.makeCone(3, 6, 3.3, V(0,0,-3.3)).fuse(Part.makeCylinder(3, 16, V(0,0,-19.2))).cut(hexa(4.02, 4, -2.5)).removeSplitter()
bolt = hexa(13, 5.3, 0).fuse(Part.makeCylinder(4, 30, V(0,0,-30))).removeSplitter()
slot = Part.makeCylinder(5, 3).fuse(Part.makeCylinder(3, 16, V(0,0,-16))).cut(Part.makeBox(1.2, 12, 4, V(-.6,-6,1.5)))
turn = App.Placement(V(7, 8, 9), App.Rotation(V(1, 2, 3), 50))
plate = Part.makeBox(120, 40, 10, V(-20,-20,-10))
for x, r in ((0, 3.3), (25, 3.3), (50, 4.5), (80, 3.3)):
    plate = plate.cut(Part.makeCylinder(r, 40, V(x, 0, -20)))
plate = plate.cut(Part.makeCone(3.0, 6.05, 3.3, V(25,0,-3.3)))
shapes = [plate] + [s.Solids[0].translated(V(x, 0, 0)) for s, x in ((cap, 0), (csk, 25), (bolt, 50), (slot, 80))]
for s in shapes:
    s.Placement = turn.multiply(s.Placement)
Part.makeCompound(shapes).exportStep(PATH)
s = Part.Shape(); s.read(PATH)
App.newDocument("back")
o = App.ActiveDocument.addObject("Part::Feature", "Imported"); o.Shape = s
"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        w.call("run_script", code=code.replace("PATH", repr(str(Path(d) / "a.step"))))
    r = w.call("access_check", target=w.call("register_handle", object="Imported")["handle"])
    got = [(f["kind"], f["size"], f["drive"]["mm"], f["ok"]) for f in r["fasteners"]]
    _check("cap, countersunk and hex head found, tilted 50 deg", sorted(got, key=str) == sorted([
        ("socket_screw", "M6", 5, True), ("socket_screw", "M6", 4, True), ("hex_bolt", "M8", 13, True)], key=str), got)
    n = w.call("access_check", target=w.call("register_handle", object="Imported")["handle"], fasteners=["Imported#5"])
    _check("the slotted one is unknown, not fine", n["ok"] is None and n["unknown"][0]["part"] == "Imported#5", n)


def test_removal(w):
    print("taking parts out")
    w.call("new_document", name="rem")
    base = _cut(w, _box(w, -40, -40, 0, 80, 80, 20), _cyl(w, 5.2, 30, (0, 0, -5)))
    pin = _cyl(w, 5, 40, (0, 0, 0))
    r = w.call("access_check", target=[base, pin], remove=[pin])["remove"][0]
    _check("a 10 mm pin slides out of a 10.4 mm hole", r["ok"] is True and abs(r["directions"][0]["direction"][2]) == 1.0, r)
    _near("with 0.2 mm all round", r["directions"][0]["clearance_mm"], 0.2, 0.03)
    r = w.call("access_check", target=[base, pin], remove=[pin], directions=["+x"])["remove"][0]["directions"][0]
    _near("sideways it meets the hole after 0.2 mm", r["travel_mm"], 0.25, 0.08)
    tight = _cyl(w, 5.4, 40, (0, 0, 0))
    r = w.call("access_check", target=[base, tight], remove=[tight], directions=["+z"])
    _check("a press fit is 'cannot tell'", r["ok"] is None and "press fit" in r["remove"][0]["directions"][0]["why"], r)
    # a tongue in a T slot leaves along the slot only
    w.call("new_document", name="tee")
    block = _cut(w, _box(w, -30, -30, 0, 60, 60, 30), _box(w, -40, -5.2, 10, 80, 10.4, 30), _box(w, -40, -10.2, 9.8, 80, 20.4, 8.4))
    tongue = w.call("boolean_op", op="fuse", base=_box(w, -10, -5, 10, 20, 10, 40), tool=_box(w, -10, -10, 10, 20, 20, 8))["handle"]
    r = w.call("access_check", target=[block, tongue], remove=[tongue])["remove"][0]
    _check("a T slot lets its tongue out along x only", {abs(d["direction"][0]) for d in r["directions"]} == {1.0}
           and len(r["directions"]) == 2, r)
    up = w.call("access_check", target=[block, tongue], remove=[tongue], directions=["+z"])["remove"][0]["directions"][0]
    _near("upwards the lips stop it after 0.2", up["travel_mm"], 0.25, 0.06)
    _near("catching 10 - 5.2 = 4.8 a side", up["overlap_mm"], 4.8, 0.06)


def test_assembly_names(w):
    print("an assembly of links, one of them a subassembly")
    w.call("new_document", name="asm")
    base = _cut(w, _box(w, -30, -30, 0, 60, 60, 20), _cyl(w, 2.5, 15, (20, 20, 6)), _cyl(w, 2.5, 15, (-20, -20, 6)))
    cover = _cut(w, _box(w, -30, -30, 0, 60, 60, 5), _cyl(w, 3.3, 20, (20, 20, -5)), _cyl(w, 3.3, 20, (-20, -20, -5)))
    screw = _screw(w, (0, 0, 0), length=16)
    sub = w.call("make_assembly", name="Lid")["handle"]
    w.call("add_part", assembly=sub, source={"handle": cover}, placement=[0, 0, 0])
    for x in (20, -20):
        w.call("add_part", assembly=sub, source={"handle": screw}, placement=[x, x, 5])
    top = w.call("make_assembly", name="Unit")["handle"]
    w.call("add_part", assembly=top, source={"handle": base})
    w.call("add_part", assembly=top, source={"handle": sub}, placement=[0, 0, 20])
    r = w.call("access_check", target=top)
    _check("two placed screws, found through the links", r["parts"] == 4 and len(r["fasteners"]) == 2 and r["ok"], r)
    at = sorted(f["head_at_mm"] for f in r["fasteners"])
    _check("each where it was placed", at == [[-20.0, -20.0, 31.0], [20.0, 20.0, 31.0]], at)
    names = [f["part"] for f in r["fasteners"]]
    r = w.call("access_check", target=top, remove=[cover])["remove"][0]
    d = r["directions"][0]
    _check("the cover comes off once its screws are out", r["ok"] is False
           and sorted(d["ok_after_removing"]) == sorted(names), r)
    r = w.call("access_check", target=top, remove=[cover], ignore=names)
    _check("and does", r["ok"] is True, r)
    _refused(w, "a part placed twice must be named", "use a name", target=top, remove=[screw])


def test_hand(w):
    print("room for a hand")
    w.call("new_document", name="hand")
    knob, panel = _cyl(w, 10, 15, (0, 0, 5)), _box(w, -150, -150, 0, 300, 300, 5)
    post, roof = _box(w, 28, -20, 5, 10, 40, 10), _box(w, -60, -60, 80, 120, 120, 5)
    side = next(f["tag"] for f in w.call("list_faces", handle=knob) if f["kind"] == "cylindrical")
    face = {"part": knob, "face": side}
    r = w.call("access_check", target=[knob, panel], hand_faces=[face])
    _check("a knob on an open panel", r["ok"] is True, r)
    r = w.call("access_check", target=[knob, panel, post, roof], hand_faces=[face])["hand"][0]
    _near("a post 28 mm off leaves 18 round a 20 mm knob", r["gap_around_mm"], 18.0, 0.03)
    _near("a roof 60 mm above it", r["room_above_mm"], 60.0, 0.03)
    short = {b["what"]: b["short_by_mm"] for b in r["blocked_by"]}
    _check("7 short for fingers, 40 for the hand", not r["ok"] and abs(short.get("fingers", 0) - 7) < 0.05
           and abs(short.get("hand", 0) - 40) < 0.05, r)
    r = w.call("access_check", target=[knob, panel, post, roof], hand_faces=[face], hand={"finger_mm": 15, "depth_mm": 55})
    _check("smaller fingers fit", r["ok"] is True, r)


def test_bare_holes(w):
    print("bare holes given as faces")
    w.call("new_document", name="holes")
    p = _cut(w, _plate(w, 3.3), _cyl(w, 5.5, 10, (0, 0, 4)))
    faces = w.call("list_faces", handle=p)
    small = next(f for f in faces if f["kind"] == "cylindrical" and f["radius"] < 4)
    screw = {"kind": "socket_head_cap_screw", "size": "M6", "length": 16}
    r = w.call("access_check", target=p, holes=[small["tag"]], screw=screw)
    h = r["holes"][0]
    _check("a tagged hole takes its screw", r["ok"] is True and h["hole_dia_mm"] == 6.6, r)
    big = w.call("access_check", target=p, holes=[small["tag"]], screw={**screw, "size": "M10"})["holes"][0]
    _check("an M10 does not go in a 6.6 hole", big["ok"] is False and "thread's root" in big["insert"]["blocked_by"][0]["why"], big)
    _refused(w, "a hole without a screw", "needs `screw`", target=p, holes=[small["tag"]])
    _refused(w, "a flat face is no hole", "must be cylindrical", target=_box(w, 100, 0, 0, 5, 5, 5), holes=["Face1"], screw=screw)
    _refused(w, "nor is a shaft", "not a hole", target=_cyl(w, 3, 10, (200, 0, 0)), holes=["Face1"], screw=screw)


def test_refusals(w):
    print("what it will not guess")
    w.call("new_document", name="no")
    a = _box(w, 0, 0, 0, 10, 10, 10)
    r = w.call("access_check", target=a)
    _check("no screw found is said, not passed", r["ok"] is None and r["warnings"], r)
    _refused(w, "an unknown part", "no part 'cover'", target=a, remove=["cover"])
    _refused(w, "an unknown screw", "kind must be one of", target=a, holes=["Face1"],
             screw={"kind": "wood_screw", "size": "M6", "length": 20})
    _refused(w, "directions without a part", "is for `remove`", target=a, directions=["+z"])
    _refused(w, "a tool without a length", "length_mm", target=a, tools=[{"diameter_mm": 5}])
    s = _screw(w, (50, 0, 0))
    _refused(w, "no time to read the parts", "budget_s", target=[a, s], budget_s=1e-9)
    many = [_screw(w, (20 * i, 40, 0), length=10) for i in range(9)]
    f = w.call("access_check", target=many)["fasteners"]
    _check("nine free screws are listed in short", len(f) == 9 and all(q["ok"] and "tools_that_fit" not in q for q in f), f[:2])
    r = w.call("access_check", target=[a, s], tools=[{"name": "my driver", "diameter_mm": 6, "length_mm": 120}])
    _check("a caller's own tool replaces the catalogue", [t["tool"] for t in r["fasteners"][0]["tools_that_fit"]] == ["my driver"], r)


def main():
    with Worker() as w:
        for t in (test_tools_beside_a_wall, test_thin_obstacle, test_insertion, test_nut_in_a_channel,
                  test_imported_step_screws, test_removal, test_assembly_names, test_hand, test_bare_holes, test_refusals):
            t(w)
    print(f"\n== {_PASS} passed, {_FAIL} failed ==")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
