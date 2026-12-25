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
    _refused(w, "a zero budget is refused, not defaulted", "budget_s", target=[a, s], budget_s=0)
    many = [_screw(w, (20 * i, 40, 0), length=10) for i in range(9)]
    f = w.call("access_check", target=many)["fasteners"]
    _check("nine free screws are listed in short", len(f) == 9 and all(q["ok"] and "tools_that_fit" not in q for q in f), f[:2])
    r = w.call("access_check", target=[a, s], tools=[{"name": "my driver", "diameter_mm": 6, "length_mm": 120}])
    _check("a caller's own tool replaces the catalogue", [t["tool"] for t in r["fasteners"][0]["tools_that_fit"]] == ["my driver"], r)


_PRE = """
import Part, math, Mesh
from FreeCAD import Vector as V
def cy(r, h, z=0, x=0, y=0): return Part.makeCylinder(r, h, V(x, y, z))
def bx(w, d, h, x, y, z): return Part.makeBox(w, d, h, V(x, y, z))
def hx(s, h, z, x=0, y=0):
    r = s / 3 ** .5
    p = [V(x + r * math.cos(i * math.pi / 3), y + r * math.sin(i * math.pi / 3), z) for i in range(7)]
    return Part.Face(Part.makePolygon(p)).extrude(V(0, 0, h))
def cap(d, dk, k, s, t, L): return cy(d / 2, L, -L).fuse(cy(dk / 2, k, 0)).removeSplitter().cut(hx(s, t, k - t))
def bolt(d, s, k, L): return cy(d / 2, L, -L).fuse(hx(s, k, 0)).removeSplitter()
def plate(r, t=10, x=0): return bx(60, 60, t, x - 30, -30, -t).cut(cy(r, t + 20, -t - 10, x))
def add(n, s):
    o = App.ActiveDocument.addObject("Part::Feature", n); o.Shape = s; return o
"""


def _made(w, code, *names):
    """Handles of the objects ``names`` that ``code`` makes in a new document."""
    w.call("new_document", name="made")
    w.call("run_script", code=_PRE + code)
    return [w.call("register_handle", object=n)["handle"] for n in names]


def test_where_handles_stand(w):
    print("several handles, one of them a moved assembly")
    w.call("new_document", name="moved")
    a = w.call("make_assembly", name="Unit")["handle"]
    for h in (_plate(w), _screw(w, (0, 0, 10))):
        w.call("add_part", assembly=a, source={"handle": h})
    w.call("transform", handle=a, translate=[200, 0, 0])
    over, off = _box(w, 170, -30, 20, 60, 60, 5), _box(w, -30, -30, 20, 60, 60, 5)
    r = w.call("access_check", target=[a, over])
    _check("a roof 4 mm above the moved head stops the screw", r["ok"] is False
           and r["fasteners"][0]["insert"]["travel_mm"] == 4.0, r["fasteners"][0]["insert"])
    _check("the head is where the assembly put it", r["fasteners"][0]["head_at_mm"] == [200.0, 0.0, 16.0], r["fasteners"][0])
    _check("a roof where it used to stand does not", w.call("access_check", target=[a, off])["ok"] is True)
    w.call("new_document", name="tray")
    top, tray = (w.call("make_assembly", name=n)["handle"] for n in ("Top", "Tray"))
    part = w.call("add_part", assembly=tray, source={"handle": _box(w, 0, 0, 0, 20, 20, 20)})
    link = w.call("add_part", assembly=top, source={"handle": tray}, placement=[0, 50, 0])
    w.call("transform", handle=tray, translate=[100, 0, 0])
    wall = _box(w, 125, -20, -20, 5, 200, 60)
    r = w.call("access_check", target=[tray, wall], remove=["Part"], directions=["+x"])
    _near("a tray part at x = 120 meets a wall at 125", r["remove"][0]["directions"][0]["travel_mm"], 5.0, 0.06)
    leaf = w.call("register_handle", object="Part")["handle"]
    r = w.call("access_check", target=[leaf, wall], remove=[leaf], directions=["+x"])
    _near("also when named by its own handle", r["remove"][0]["directions"][0]["travel_mm"], 5.0, 0.06)
    _check("which warns that a link places it elsewhere too", any("link" in x for x in r["warnings"]), r["warnings"])
    r = w.call("access_check", target=[tray, leaf, wall], remove=[leaf], directions=["-x"])
    _check("a part reached twice is one part", r["ok"] is True and r["parts"] == 2, r)
    # two links to one subassembly: each instance counts
    w.call("new_document", name="twice")
    sub, top = (w.call("make_assembly", name=n)["handle"] for n in ("Sub", "Top"))
    for h in (_plate(w), _screw(w, (0, 0, 10))):
        w.call("add_part", assembly=sub, source={"handle": h})
    for i, x in enumerate((0, 100)):
        w.call("add_part", assembly=top, source={"handle": sub}, placement=[x, 0, 0], name=f"Inst{i}")
    inst = [w.call("register_handle", object=f"Inst{i}")["handle"] for i in (0, 1)]
    r = w.call("access_check", target=[*inst, _box(w, 70, -30, 20, 60, 60, 5)])
    _check("two instances of a subassembly are two sets of parts", r["parts"] == 5
           and sorted(f["ok"] for f in r["fasteners"]) == [False, True], r)
    _check("and the originals' own places are said to be added", any("original has a placement" in x for x in r["warnings"]), r["warnings"])
    del part, link


def test_seat_and_thread(w):
    print("what holds the screw: its seat and its thread")
    for off, good in ((0.0, True), (0.3, True), (0.4, False), (1.0, False)):
        h = _made(w, f"add('Cover', bx(60,60,5,-30,-30,-5).cut(cy(3.3,20,-15,{off}))); "
                     "add('Base', bx(60,60,20,-30,-30,-25).cut(cy(2.5,40,-35))); add('S', cap(6,10,6,5,3,20))", "Cover", "Base", "S")
        f = w.call("access_check", target=h)["fasteners"][0]
        want = ["Base"] if good else None
        _check(f"a 6.6 mm cover hole {off} mm off its screw: {'goes' if good else 'blocked'}", f["ok"] is good
               and (f["insert"].get("threads_into") == want if good else f["insert"]["blocked_by"][0]["part"] == "Cover"
                    and abs(f["insert"]["blocked_by"][0]["overlap_mm"] - (off - 0.3)) < 0.02), f["insert"])
    h = _made(w, "add('B', bx(60,60,20,-30,-30,-20).cut(cy(2.5,40,-35,0.6))); add('S', cap(6,10,6,5,3,16))", "B", "S")
    _check("a tapped hole 0.6 mm off is no thread", w.call("access_check", target=h)["fasteners"][0]["ok"] is False)
    # half the thread's turns end on a slope, and a cross hole goes through them
    h = _made(w, "b = bx(60,60,20,-30,-30,-20).cut(cy(2.5,40,-35)).cut(Part.makeCylinder(4, 80, V(-40,0,-9), V(1,0,0)))\n"
                 "b = b.cut(Part.makeBox(80,80,40,V(-40,-40,0)).rotated(V(0,0,0), V(1,0,0), 20).translated(V(0,0,-18)).mirror(V(0,0,-10), V(0,0,1)))\n"
                 "add('B', b); add('S', cap(6,10,6,5,3,12))", "B", "S")
    f = w.call("access_check", target=h)["fasteners"][0]
    _check("a thread cut by a cross hole still is one", f["insert"].get("threads_into") == ["B"] and f["ok"] is True, f["insert"])
    # A 10 mm head over a 20 mm hole
    h = _made(w, "add('P', plate(10)); add('S', cap(6,10,6,5,3,20))", "P", "S")
    r = w.call("access_check", target=h)
    _check("a screw standing in a hole wider than its head is not fine", r["ok"] is None and r["warnings"], r)
    screw = {"kind": "socket_head_cap_screw", "size": "M6", "length": 20}
    r = w.call("access_check", target=h[0], holes=[_bore(w, h[0], 10)], screw=screw)
    _check("nor is it put in one", r["ok"] is False and "falls through" in r["holes"][0]["insert"]["why"], r["holes"][0]["insert"])
    # a grub screw 5.8 mm down its thread
    grub = "g = cy(3,6,-6).cut(hx(3,3,-3)); add('G', g); add('Hub', bx(40,40,20,-20,-20,-14.2).cut(cy(2.5,60,-30)))"
    h = _made(w, grub, "Hub", "G")
    f = w.call("access_check", target=h)["fasteners"][0]
    _check("a recessed grub screw comes out through its thread", f["ok"] is True and f["smallest_tool"].startswith("3 mm hex key"), f)
    _near("6 mm long and 5.8 deep", f["insert"]["needs_travel_mm"], 11.8, 0.02)
    h = _made(w, grub + "; add('Lid', bx(40,40,3,-20,-20,15.8))", "Hub", "G", "Lid")
    f = w.call("access_check", target=h)["fasteners"][0]
    _near("a lid 10 mm above the hub stops it 15.8 up", w.call("access_check", target=h[:2] + [h[2]])["fasteners"][0]["insert"]
          .get("travel_mm"), 15.8, 0.02)
    lip = grub.replace("add('Hub', ", "add('Hub', bx(10,20,1,2.8,-10,8).fuse(bx(2,20,3,11,-10,5.7)).fuse(").replace("-30)))", "-30))))")
    f = w.call("access_check", target=_made(w, lip, "Hub", "G"))["fasteners"][0]
    _check("a lip of the same part over a third of the thread's depth stops it", f["insert"]["ok"] is False, f["insert"])
    # ISO 7379: shoulder 10 x 20, thread M8 x 13, head 16 x 7
    shoulder = "s = cy(4,13,-33).fuse(cy(5,20,-20)).fuse(cy(8,7,0)).removeSplitter().cut(hx(5,3.5,3.5)); add('S', s)\n"
    h = _made(w, shoulder + "add('L', plate(5.05, 19.5)); add('B', bx(60,60,20,-30,-30,-40).cut(cy(3.4,60,-60)))", "S", "L", "B")
    f = w.call("access_check", target=h)["fasteners"][0]
    _near("a shoulder screw is 33 long under its head", f["insert"]["needs_travel_mm"], 33.0, 0.02)
    _check("and goes in", f["ok"] is True and f["insert"]["threads_into"] == ["B"], f["insert"])
    h = _made(w, shoulder + "add('L', plate(4.7, 19.5)); add('B', bx(60,60,20,-30,-30,-40).cut(cy(3.4,60,-60)))", "S", "L", "B")
    f = w.call("access_check", target=h)["fasteners"][0]
    _check("its shoulder does not enter a 9.4 mm hole", f["insert"]["ok"] is False
           and abs(f["insert"]["blocked_by"][0]["overlap_mm"] - 0.3) < 0.02, f["insert"])


def _bore(w, h, radius):
    return next(f["tag"] for f in w.call("list_faces", handle=h) if f["kind"] == "cylindrical" and abs(f["radius"] - radius) < 0.01)


def test_unread_screws(w):
    print("screws that cannot be read are said, not skipped")
    pan = ("pan = cy(2.5,12,-12).fuse(cy(5,3.7,0)).removeSplitter().cut(bx(5,1,3,-2.5,-.5,2)).cut(bx(1,5,3,-.5,-2.5,2))\n"
           "add('NAME', pan); add('Plate', bx(100,40,10,-20,-20,-10).cut(cy(2.75,20,-15)).cut(cy(3.3,20,-15,50)))\n"
           "add('Good', bolt(6,10,4,16).translated(V(50,0,0)))")
    for name in ("PanHead_M5x12", "Teil_7"):
        r = w.call("access_check", target=_made(w, pan.replace("NAME", name), name, "Plate", "Good"))
        _check(f"a cross-recess screw named {name}", r["ok"] is None and [u["part"] for u in r["unknown"]] == [name]
               and r["fasteners"][0]["ok"] is True, r)
    r = w.call("access_check", target=_made(w, "add('Pin', cy(4,30,-30).fuse(cy(7,3,0)).removeSplitter()); add('P', plate(4.1))\n"
                                               "add('Good', bolt(6,10,4,16).translated(V(200,0,0)))", "Pin", "P", "Good"))
    _check("a headed pin with no drive is a warning", r["ok"] is True and any("Pin" in x for x in r["warnings"]), r)
    r = w.call("access_check", target=_made(w, "add('Shaft', cy(6,80,-80).cut(cy(1.5,5,-5)).cut(bx(12,12,20,4,-6,-20)))\n"
                                               "add('Block', bx(40,40,20,50,0,0)); add('Good', bolt(6,10,4,16).translated(V(200,0,0)))",
                                            "Shaft", "Block", "Good"))
    _check("a centre-drilled shaft with a flat is no screw", r["ok"] is True and "unknown" not in r
           and not any("Shaft" in x for x in r["warnings"]), r)
    # a head of N flats: 160 are too many to be a hexagon, and 48 hold eight false ones
    for n in (160, 48):
        r = w.call("access_check", target=_made(w, f"p = [V(5*math.cos(2*math.pi*i/{n}), 5*math.sin(2*math.pi*i/{n}), 0) for i in range({n})]\n"
                   "s = Part.Face(Part.makePolygon(p + p[:1])).extrude(V(0,0,6)).fuse(cy(3,16,-16)).cut(hx(5,4,3)); add('Part_9', s)\n"
                   "add('Plate', plate(3.3)); add('Roof', bx(30,40,3,-15,-20,8))", "Part_9", "Plate", "Roof"))
        f = r["fasteners"][0] if r["fasteners"] else {}
        _check(f"a cap screw with a head of {n} flats under a roof", r["ok"] is False and f["size"] == "M6"
               and f["drive"]["mm"] == 5 and f["insert"]["travel_mm"] == 2.0, r)


def test_what_is_left_out(w):
    print("meshes and loose surfaces")
    stl = ("add('Plate', plate(3.3)); add('S', cap(6,10,6,5,3,20))\n"
           "m = App.ActiveDocument.addObject('Mesh::Feature', 'Cover'); m.Mesh = Mesh.Mesh(bx(60,60,5,-30,-30,0).tessellate(0.1))\n"
           "m.Placement.Base = V(0,0,8)\n"
           "a = App.ActiveDocument.addObject('App::Part', 'U')\n"
           "for n in ('Plate', 'S', 'Cover'): a.addObject(App.ActiveDocument.getObject(n))\n")
    r = w.call("access_check", target=_made(w, stl, "U")[0])
    _check("an STL cover 2 mm above the head is in the way", r["ok"] is False and r["parts"] == 3
           and r["fasteners"][0]["insert"]["travel_mm"] == 2.0, r)
    r = w.call("access_check", target=_made(w, stl, "U")[0], ignore=["Cover"])
    _check("and can be ignored", r["ok"] is True, r)
    torn = stl + "f = m.Mesh.copy(); f.removeFacets([0]); m.Mesh = f\n"
    r = w.call("access_check", target=_made(w, torn, "U")[0])
    _check("a mesh with a hole in it is named, and the answer is 'cannot tell'", r["ok"] is None
           and r["left_out"][0]["part"] == "Cover", r)
    mixed = ("add('Plate', Part.makeCompound([plate(3.3), Part.makePlane(60,60,V(-30,-30,8))])); add('S', cap(6,10,6,5,3,20))\n"
             "add('Label', Part.makePlane(10,10,V(0,0,30))); add('Clean', plate(3.3))")
    plate, s, label, clean = _made(w, mixed, "Plate", "S", "Label", "Clean")
    r = w.call("access_check", target=[plate, s])
    _check("so is a loose surface beside a solid", r["ok"] is None and r["left_out"][0]["part"] == "Plate"
           and any("Plate" in x for x in r["warnings"]), r)
    r = w.call("access_check", target=[clean, s, label])
    _check("a part that is only a surface does not stop the rest", r["ok"] is None and r["fasteners"][0]["ok"] is True, r)
    r = w.call("access_check", target=[clean, s, label], ignore=[label])
    _check("and `ignore` drops it", r["ok"] is True and "left_out" not in r, r)


def test_entry_and_arc(w):
    print("the angle a tool comes in at and the arc it works in")
    house = ("add('P', bx(400,400,10,-200,-200,-10).cut(cy(3.3,40,-20))); add('S', bolt(6,10,4,12))\n"
             "b = bx(400,400,40,-200,-200,0).cut(bx(215,28,22,-215,-14,0))\n"
             "w = Part.Face(Part.makePolygon([V(0,0,0),V(134,A,0),V(0,175,0),V(-134,112,0),V(0,0,0)])).extrude(V(0,0,22))\n"
             "add('H', b.cut(w).cut(cy(14,22,0)))")
    f = w.call("access_check", target=_made(w, house.replace("A", "112"), "P", "S", "H"))["fasteners"][0]
    t = _tool(f, "10 mm open")
    _check("a wrench let in at 180 deg cannot turn to an arc at 40 to 140", f["ok"] is False and "brought" in t["why"], t)
    joined = house.replace("add('H', b", "b = b.cut(Part.makeCylinder(140,22,V(0,0,0),V(0,0,1),120).rotated(V(0,0,0),V(0,0,1),80))\nadd('H', b")
    f = w.call("access_check", target=_made(w, joined.replace("A", "112"), "P", "S", "H"))["fasteners"][0]
    _check("it can when the metal between them is gone", "swing_deg" in _tool(f, "10 mm open") and f["ok"] is True, _tool(f, "10 mm open"))
    # The key's arm drops in along a slot at 180 deg; the room to turn is under a roof at 0 deg.
    well = ("add('P', bx(300,300,10,-150,-150,-10).cut(cy(3.3,40,-20))); add('S', cap(6,10,6,5,3,20))\n"
            "b = bx(300,300,60,-150,-150,0).cut(cy(9,80,-1)).cut(bx(160,8,80,-155,-4,-1))\n"
            "w = Part.Face(Part.makePolygon([V(0,0,-1),V(110,-131,-1),V(130,0,-1),V(110,131,-1),V(0,0,-1)])).extrude(V(0,0,41))\n"
            "add('H', b.cut(w)EXTRA)")
    f = w.call("access_check", target=_made(w, well.replace("EXTRA", ""), "P", "S", "H"))["fasteners"][0]
    _check("nor can a key", "brought" in _tool(f, "5 mm hex key, short").get("why", ""), _tool(f, "5 mm hex key, short"))
    # A ring-shaped gallery 45 to 60 up joins the two: down the slot, round in the gallery, down again
    # through an opening over the arc.
    ring = ".cut(cy(95,15,40)).cut(bx(60,16,70,0,-8,-1).cut(cy(1,1,900)))"
    f = w.call("access_check", target=_made(w, well.replace("EXTRA", ring), "P", "S", "H"))["fasteners"][0]
    _check("a gallery above lets it round", "swing_deg" in _tool(f, "5 mm hex key, short") and "why" not in _tool(f, "5 mm hex key, short"),
           _tool(f, "5 mm hex key, short"))


def test_fits(w):
    print("press fits below the contact allowance")
    fit = "add('Hub', bx(60,60,20,-30,-30,0).cut(cy(10,40,-5))); add('Pin', cy({r},40,-10))"
    for r, want in ((9.99, True), (10.0, True), (10.0175, None), (10.06, None)):
        h = _made(w, fit.format(r=r), "Hub", "Pin")
        for k in (0, 1):
            got = w.call("access_check", target=h, remove=[h[k]], directions=["+z"])["remove"][0]
            _check(f"dia {2 * r:g} in a 20 mm bore, moving the {'pin' if k else 'hub'}: {want}", got["ok"] is want
                   and (want or "press fit" in got["directions"][0]["why"]), got)
    key = "add('Hub', bx(60,60,20,-30,-30,0).cut(bx(8,80,4,-4,-40,16))); add('Key', bx({w},30,8,{x},-15,16))"
    for wide, x, want in ((8.03, -4.015, None), (7.98, -3.96, True)):
        h = _made(w, key.format(w=wide, x=x), "Hub", "Key")
        got = w.call("access_check", target=h, remove=[h[1]], directions=["+z", "+y"])["remove"][0]
        _check(f"a {wide} mm key in an 8 mm slot: {want}", got["ok"] is want, got)
    h = _made(w, "add('Base', bx(60,60,20,-30,-30,0)); add('Lid', bx(40,40,5,-20,-20,19.97))", "Base", "Lid")
    _check("a lid 0.03 mm deep in its base still lifts off", w.call("access_check", target=h, remove=[h[1]])["ok"] is True)


def test_reading_shapes(w):
    print("shapes that are nearly screws")
    pin = "add('Pin', cy(10,20,0).fuse(cy(9,30,-30)).removeSplitter().cut(hx(8,6,14))); add('P', plate(9.1)); add('S', cap(6,10,6,5,3,8).translated(V(100,0,0)))"
    r = w.call("access_check", target=_made(w, pin, "Pin", "P", "S"))
    f = {q["part"]: q for q in r["fasteners"]}
    _check("a 20 / 18 mm stepped pin with a hexagon does not stop the call", f["S"]["ok"] is True
           and f["Pin"]["drive"]["mm"] == 8 and f["Pin"]["insert"]["needs_travel_mm"] == 30.0, r)
    f = w.call("access_check", target=_made(w, "add('Plug', cy(11,15,-15).fuse(hx(21,10,0)).removeSplitter()); add('P', plate(11.1))", "Plug", "P"))["fasteners"][0]
    _check("nor does a 21 mm hexagon on a 22 mm thread", f["kind"] == "hex_bolt" and f["drive"]["mm"] == 21, f)
    cap = ("add('N', hx(10,8,0).fuse(Part.makeSphere(4.5, V(0,0,7.5))).removeSplitter().cut(cy(2.5,9,-0.5))); add('P', plate(3.3))\n"
           "add('Roof', bx(60,60,5,-30,-30,13)); add('Stud', cy(3,17,-10))")
    n, p, roof, stud = _made(w, cap, "N", "P", "Roof", "Stud")
    f = w.call("access_check", target=[n, p, stud])["fasteners"][0]
    _check("a cap nut is a nut, turned from its closed end", f["ok"] is True and (f["kind"], f["size"], f["axis"][2]) == ("hex_nut", "M6", 1.0)
           and any("socket" in t["tool"] for t in f["tools_that_fit"]), f)
    _near("lifting off 7 mm of stud", f["insert"]["needs_travel_mm"], 7.0, 0.02)
    f = w.call("access_check", target=[n, p, stud, roof])["fasteners"][0]
    _near("a roof 1 mm above its dome stops it", f["insert"].get("travel_mm"), 1.0, 0.02)
    for code, size, drive in (("cap(6.35,9.525,6.35,4.7625,3.05,25.4)", "1/4 in", "3/16 in"),
                              ("cap(9.525,14.288,9.525,7.9375,4.8,25.4)", "3/8 in", "5/16 in"),
                              ("bolt(12.7,19.05,8,40)", "1/2 in", "3/4 in")):
        f = w.call("access_check", target=_made(w, f"add('S', {code}); add('P', plate(7 if '1/2' in '{size}' else 5))", "S", "P"))["fasteners"][0]
        _check(f"a {size} screw takes a {drive} tool", f["size"] == size and f["smallest_tool"].startswith(drive)
               and all(not t["tool"].startswith(("5 mm", "8 mm", "19 mm")) for t in f["tools_that_fit"]), f)
    for d, dk, k, s, t, dm in ((10, 16, 10, 8.03, 5, 8.4), (6, 10, 6, 5.1, 3, 5.2)):
        f = w.call("access_check", target=_made(w, f"add('S', cap({dm},{dk},{k},{s},{t},20)); add('P', plate({d / 2 + 0.3}))", "S", "P"))["fasteners"][0]
        _check(f"an M{d} drawn at its thread's root stays an M{d}", f["size"] == f"M{d}" and f["drive"]["mm"] == round(s), f)


def test_ways_out_of_a_neighbour(w):
    print("a way out that only the part around it knows")
    ball = ("ax = V(0.5, 0, 3 ** .5 / 2); add('Block', bx(60,60,40,-30,-30,0).cut(Part.makeCylinder(5.05, 60, V(0,0,20), ax)))\n"
            "add('Ball', Part.makeSphere(5, V(0,0,20) + ax * 5.1))")
    h = _made(w, ball, "Block", "Ball")
    r = w.call("access_check", target=h, remove=[h[1]])["remove"][0]
    _check("a ball leaves a tilted blind bore along it", r["ok"] is True and abs(r["directions"][0]["direction"][0] - 0.5) < 1e-3, r)
    slot = ("s = bx(80,10.2,60,-40,-5.1,0).rotated(V(0,0,0), V(0,1,0), 35).translated(V(0,0,20))\n"
            "add('Block', bx(60,60,40,-30,-30,0).cut(s)); add('Ball', Part.makeSphere(5, V(4,0,28)))")
    h = _made(w, slot, "Block", "Ball")
    _check("and a tilted slot", w.call("access_check", target=h, remove=[h[1]])["ok"] is True)
    h = _made(w, "add('Box', bx(40,40,40,-20,-20,0).cut(bx(30,30,30,-15,-15,5))); add('Ball', Part.makeSphere(5, V(0,0,20)))", "Box", "Ball")
    r = w.call("access_check", target=h, remove=[h[1]])
    _check("shut in a box, the answer says which ways were tried", r["ok"] is False and any("directions" in x for x in r["warnings"]), r)


def test_which_end_of_a_hole(w):
    print("which end of a bare hole")
    p, = _made(w, "add('B', bx(60,60,20,-30,-30,-20).cut(cy(2.5,15,-15)))", "B")
    bolt = {"kind": "hex_bolt", "size": "M6", "length": 20}
    h = w.call("access_check", target=p, holes=[_bore(w, p, 2.5)], screw=bolt)["holes"][0]
    _check("a 15 mm blind hole is 5 mm too shallow for 20", h["ok"] is False and "5 mm too shallow" in h["insert"]["blocked_by"][0]["why"]
           and h["axis"] == [0.0, 0.0, 1.0] and h["tools_that_fit"], h["insert"])
    _check("and takes 12", w.call("access_check", target=p, holes=[_bore(w, p, 2.5)], screw={**bolt, "length": 12})["ok"] is True)
    cap = {"kind": "socket_head_cap_screw", "size": "M6", "length": 20}
    p, roof = _made(w, "add('B', bx(40,40,20,-20,-20,0).cut(cy(3.3,40,-10)).cut(cy(5.5,10,14))); add('Roof', bx(40,40,5,-20,-20,25))", "B", "Roof")
    r = w.call("access_check", target=[p, roof], holes=[{"part": p, "face": _bore(w, p, 3.3)}], screw=cap)
    h = r["holes"][0]
    _check("a roof over the counterbore is said, though the back is free", h["axis"][2] == -1.0
           and h["other_end"]["ok"] is False and any("other end" in x for x in r["warnings"]), r)
    h = w.call("access_check", target=p, holes=[_bore(w, p, 5.5)], screw=cap)["holes"][0]
    _check("the counterbore's own wall leads to the same seat", h["ok"] is True and h["seat_at_mm"][2] == 14.0, h)
    p, = _made(w, "add('B', plate(3.3).cut(Part.makeCone(3.3, 3.8, 0.5, V(0,0,-0.5))))", "B")
    h = w.call("access_check", target=p, holes=[_bore(w, p, 3.3)], screw={**cap, "length": 16})["holes"][0]
    _check("a chamfered mouth carries the head on its rim", h["ok"] is True and h["seat_at_mm"][2] in (0.0, -10.0), h)


def test_nonsense(w):
    print("sizes that make no sense")
    w.call("new_document", name="nan")
    t = [_plate(w), _screw(w, (0, 0, 10))]
    tool = {"diameter_mm": 5.7, "length_mm": 30, "lever_reach_mm": 80, "swing_deg": 60}
    for k, v in (("lever_width_mm", float("nan")), ("lever_width_mm", -5.7), ("lever_height_mm", -5), ("lever_height_mm", 0),
                 ("length_mm", float("inf")), ("lever_height_mm", 40)):
        _refused(w, f"{k} = {v}", k, target=t, tools=[{**tool, k: v}])
    _refused(w, "screw without holes", "is for `holes`", target=t, screw={"kind": "hex_bolt", "size": "M6", "length": 20})
    _refused(w, "hand without hand_faces", "is for `hand_faces`", target=t, hand={"finger_mm": 10})
    _refused(w, "a hand of nan", "hand", target=t, hand_faces=["Face1"], hand={"finger_mm": float("nan")})



def main():
    with Worker() as w:
        only = sys.argv[1:]
        for t in (test_tools_beside_a_wall, test_thin_obstacle, test_insertion, test_nut_in_a_channel,
                  test_imported_step_screws, test_removal, test_assembly_names, test_hand, test_bare_holes, test_refusals,
                  test_where_handles_stand, test_seat_and_thread, test_unread_screws, test_what_is_left_out, test_entry_and_arc,
                  test_fits, test_reading_shapes, test_ways_out_of_a_neighbour, test_which_end_of_a_hole, test_nonsense):
            if only and not any(k in t.__name__ for k in only):
                continue
            try:
                t(w)
            except Exception as e:      # noqa: BLE001  (the tests after it still count)
                _check(f"{t.__name__} ran to its end", False, repr(e)[:300])
    print(f"\n== {_PASS} passed, {_FAIL} failed ==")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
