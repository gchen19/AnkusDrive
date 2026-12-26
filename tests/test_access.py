"""Access geometry (ankusdrive/access.py): motions past triangles, against distances and angles
worked out by hand. FreeCAD-free; needs numpy.

The point of the module is that a whole motion is checked at once, so several cases put an
obstacle a few hundredths of a millimetre thick in the way.

Run: python3 tests/test_access.py
"""
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

try:
    import numpy as np
except ImportError:
    print("SKIP test_access: numpy is not installed")
    sys.exit(0)

from ankusdrive import access  # noqa: E402

_PASS = _FAIL = 0
Z = np.array((0.0, 0.0, 1.0))


def _check(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _near(label, got, want, tol=1e-6):
    _check(label, got is not None and abs(got - want) <= tol, f"got {got}, want {want}")


def prism(poly, z0, z1):
    """Body of a convex polygon (anticlockwise) stretched from z0 to z1."""
    n = len(poly)
    pts = [(x, y, z0) for x, y in poly] + [(x, y, z1) for x, y in poly]
    idx = [(0, i + 1, i) for i in range(1, n - 1)] + [(n, n + i, n + i + 1) for i in range(1, n - 1)]
    for i in range(n):
        j = (i + 1) % n
        idx += [(i, j, n + j), (i, n + j, n + i)]
    return access.Body(pts, idx)


def box(x0, x1, y0, y1, z0, z1):
    return prism([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], z0, z1)


def around(*bodies, origin=(0, 0, 0), axis=Z):
    tris = [b.pts[b.idx] for b in bodies]
    return access.Around(np.concatenate(tris), np.repeat(range(len(tris)), [len(t) for t in tris]), origin, axis)


def test_column():
    print("column: how close material comes to an axis")
    a = around(box(9, 14, -30, 30, 0, 50))
    _near("a wall 9 mm away", a.closest(5, 40, 100)[0][0], 9.0)
    _check("nothing beyond its reach", a.closest(5, 40, 8.9) == {})
    _check("nothing above it", a.closest(51, 60, 100) == {})
    foil = around(box(2, 30, -30, 30, 20, 20.01))
    _near("a 0.01 mm foil inside a 100 mm tall column", foil.closest(0, 100, 10)[0][0], 2.0)
    _near("where the column first meets it", foil.lowest(5, 0)[0][0], 20.0)
    _check("a narrower column passes", foil.lowest(1.9, 0) == {})
    # a roof falling 1 in 2 along x: over a radius of 4 it is lowest at the rim
    roof = access.Body(*_roof())
    _near("a sloping roof is lowest at the rim", around(roof).lowest(4, 0)[0][0], 20 - 2.0)
    _near("inside a block with no surface near: distance 0", around(box(-50, 50, -50, 50, -50, 50))
          .closest(-1, 1, 3)[0][0], 0.0)
    ring = around(box(-1, 1, -1, 1, -5, 5), box(3, 5, -5, 5, -5, 5))
    _check("a stud inside the bore is left out", list(ring.closest(-4, 4, 100, bore=2.0)) == [1])


def _roof():
    b = box(-50, 50, -50, 50, 0, 60)
    pts = b.pts.copy()
    low = pts[:, 2] == 0
    pts[low, 2] = 20 + 0.5 * pts[low, 0]
    return pts, b.idx


def test_swing():
    print("swing: the angles a lever can stand at")
    wall = around(box(10, 12, -100, 100, 0, 10))
    # The lever's tip corner, then its near side, meets the plane x = 10: cos t = 10 / 40 and the half width
    free, mid, by = wall.swing(1, 9, 40, 1e-9)
    _near("a thin 40 mm lever beside a wall 10 mm off", free, 360 - 2 * math.degrees(math.acos(0.25)), 1e-3)
    away = access.frame(Z)[0] * math.cos(math.radians(mid)) + access.frame(Z)[1] * math.sin(math.radians(mid))
    _near("centred away from the wall", float(away[0]), -1.0, 1e-3)
    _check("held by the wall", by == [0])
    # a short wall: corners at (10, +-10), 45 deg, 14.14 mm out, half width 2
    free, _, _ = around(box(10, 12, -10, 10, 0, 10)).swing(1, 9, 40, 2)
    _near("the corners of a short wall, half width 2", free, 360 - 2 * (45 + math.degrees(math.asin(2 / math.hypot(10, 10)))), 1e-6)
    free, _, by = around(box(10, 12, -100, 100, 0, 10), box(-12, -10, -100, 100, 0, 10)).swing(1, 9, 40, 1e-9)
    _near("between two walls", free, 180 - 2 * math.degrees(math.acos(0.25)), 1e-3)
    _check("held by both", by == [0, 1])
    _check("a post through every angle but one side", 0 < around(box(5, 6, -1, 1, 0, 10)).swing(1, 9, 40, 0.5)[0] < 360)
    _check("material inside the lever's own width stops it", around(box(1, 6, -1, 1, 0, 10)).swing(1, 9, 40, 2)[0] == 0.0)
    # Regression: an obstacle across the 0/360 seam of the frame, with others after it
    for turn in range(0, 360, 15):
        c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        a = access.Around(_turned(box(10, 12, -10, 10, 0, 10), c, s), np.zeros(12, int), (0, 0, 0), Z)
        if abs(a.swing(1, 9, 40, 2)[0] - free_of_short_wall()) > 1e-6:
            _check("the same wall at any angle", False, f"at {turn}: {a.swing(1, 9, 40, 2)}")
            break
    else:
        _check("the same wall at any angle", True)


def free_of_short_wall():
    return 360 - 2 * (45 + math.degrees(math.asin(2 / math.hypot(10, 10))))


def _turned(body, c, s):
    return (body.pts @ np.array(((c, s, 0), (-s, c, 0), (0, 0, 1))))[body.idx]


def test_bring():
    print("bring: whether the lever gets to the arc it can turn in")
    tool = access.custom_tool({"diameter_mm": 4, "length_mm": 30, "lever_reach_mm": 40, "lever_width_mm": 4, "swing_deg": 40})
    names = dict(enumerate("abcdefg"))
    # A room at y > 0, walled round. The lever can come down only along a slot at y < 0, between two
    # blocks. A roof over the room is level with the blocks, or stands well above them.
    walls = [box(-62, 62, 60, 62, 0, 80), box(-62, -60, -60, 60, 0, 80), box(60, 62, -60, 60, 0, 80)]

    def room(blocks, roof):
        a = around(*walls, box(3, 60, -60, 0, 0, blocks), box(-60, -3, -60, 0, 0, blocks), box(-60, 60, 5, 60, roof, roof + 5))
        return access.check_tool(a, tool, names, 200)
    shut, over = room(45, 40), room(32, 70)
    _check("down the slot, but no way round into the room", not shut["ok"] and "brought" in shut["why"] and shut["swing_deg"] < 40, shut)
    # past the block's corner at (3, 0), half its 4 mm width away
    _near("over blocks 32 high, round, and down again", over["swing_deg"], 180 - 2 * math.degrees(math.asin(1.95 / 3)), 0.2)
    _check("which counts", over["ok"], over)
    arcs, _ = around(box(10, 12, -100, 100, 0, 10), box(-12, -10, -100, 100, 0, 10)).arcs(1, 9, 40, 1e-9)
    _check("both arcs between two walls are listed", len(arcs) == 2 and abs(arcs[0][1] - arcs[1][1]) < 1e-6, arcs)


def test_sizes():
    print("drive_size: metric or inch, from the hexagon and the thread together")
    for inside, kind, s, d, want in (
            (True, "socket_screw", 5.02, 6, (5, None, "M6")), (True, "socket_screw", 7.9375, 9.525, (7.9375, "5/16 in", "3/8 in")),
            (True, "socket_screw", 8.03, 8.4, (8, None, "M10")), (True, "socket_screw", 4.02, 6, (4, None, "M6")),
            (True, "socket_screw", 4.7625, 6.35, (4.7625, "3/16 in", "1/4 in")), (False, "hex_bolt", 13, 8, (13, None, "M8")),
            (False, "hex_bolt", 19.05, 12.7, (19.05, "3/4 in", "1/2 in")), (False, "hex_nut", 10, 5, (10, None, "M6")),
            (False, "hex_nut", 11.1125, 5.2, (11.1125, "7/16 in", "1/4 in")), (True, "socket_screw", 9.2, 30, (9.2, None, None))):
        got = access.drive_size(inside, kind, s, d)
        _check(f"{s} on {d}: {want[2]}", abs(got[0] - want[0]) < 1e-6 and got[1:] == want[1:], got)
    ring = [(np.array((math.cos(t), math.sin(t), 0.0)),) for t in np.radians(np.arange(0, 360, 7.5))]
    side = 5 * math.tan(math.radians(3.75))
    flats = [(n, 5 * n, [5 * n + e * side * np.array((-n[1], n[0], 0)) + (0, 0, z) for e in (-1, 1) for z in (0, 6)]) for n, in ring]
    _check("48 flats round a head are no hexagon", access.hexagons(flats) == [])
    _check("and do not hide in a search along the axis", access.flats_along(flats, Z, np.zeros(3)) == [])


def test_sweep():
    print("sweep: how far a part goes before it hits")
    lid = box(0, 50, 0, 50, 0, 4)
    s = access.SLACK
    foil = box(-10, 1.5, -5, 55, 24, 24.01)
    got = access.sweep(lid, access.Scene({7: foil}), Z)
    _near("a 0.01 mm lip 20 mm up", got[7][0], 20.0, 2 * s)
    _check("the other way is free", access.sweep(lid, access.Scene({7: foil}), -Z) == {})
    _near("how far the lip reaches over", access.give(lid, access.Scene({7: foil}), Z), -1.5, 0.03)
    _near("a lip standing clear by 0.4", access.give(lid, access.Scene({0: box(-10, -0.4, -5, 55, 24, 30)}), Z), 0.4, 0.03)
    # Two crossed sticks touch edge to edge: no corner of either meets a face of the other.
    a, b = box(-20, 20, -0.5, 0.5, 0, 1), box(-0.5, 0.5, -20, 20, 9, 10)
    _near("crossed sticks", access.sweep(a, access.Scene({0: b}), Z)[0][0], 8.0, 2 * s)
    ridge = np.array((1.0, 0.0, 1.0)) / math.sqrt(2)
    _near("and along a 45 deg slope", access.sweep(a, access.Scene({0: b}), ridge)[0][0], 8.0 * math.sqrt(2), 3 * s)
    base = box(-20, 70, -20, 70, -10, 0)
    _check("resting on a base is contact, not collision", access.sweep(lid, access.Scene({0: base}), Z) == {})
    _check("and it can slide", access.sweep(lid, access.Scene({0: base}), np.array((1.0, 0, 0))) == {})
    _near("sinking 1 mm into it is reported at once", access.sweep(
        box(0, 50, 0, 50, -1, 4), access.Scene({0: base}), Z)[0][0], 0.0)
    _near("a part wholly inside another", access.sweep(
        box(1, 2, 1, 2, -5, -4), access.Scene({0: base}), Z)[0][0], 0.0)


def test_screw_reading():
    print("read_screw: which solids are screws")

    def hexagon(width, z0, z1, outward):
        out = []
        for i in range(6):
            t = math.radians(60 * i)
            n = np.array((math.cos(t), math.sin(t), 0.0))
            p = n * width / 2
            along = np.array((-n[1], n[0], 0.0)) * width / 2 / math.sqrt(3)
            out.append((n if outward else -n, p, [p + e * along + (0, 0, z) for e in (-1, 1) for z in (z0, z1)]))
        return out

    got = access.hexagons(hexagon(10, 0, 4, True) + hexagon(5, 1, 4, False))
    _check("a head and a socket", sorted((h["width"], h["inside"]) for h in got) == [(5.0, True), (10.0, False)], got)
    _check("a box is no hexagon", access.hexagons([(n, n, [n, n]) for n in np.vstack((np.eye(3), -np.eye(3)))]) == [])
    _check("three sides are not enough", access.hexagons(hexagon(10, 0, 4, True)[:3]) == [])

    def disc(r, z0, z1, n=48):
        return prism([(r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n)) for i in range(n)], z0, z1)
    tris = np.concatenate([b.pts[b.idx] for b in (disc(5, 0, 6), disc(3, -20, 0))])
    s = access.read_screw(hexagon(5, 3, 6, False), tris)
    _check("an M6 cap screw", s and (s["kind"], s["size"], s["drive"]) == ("socket_screw", "M6", "hex socket"), s)
    _near("its bearing face", s["bearing"], 0.0)
    _near("its tip", s["tip"], -20.0)
    flipped = access.read_screw([(n * (1, 1, -1), p * (1, 1, -1), [q * (1, 1, -1) for q in v]) for n, p, v in
                                 hexagon(5, 3, 6, False)], tris * (1, 1, -1))
    _near("upside down, its axis points out of the head", float(flipped["axis"] @ Z), -1.0)
    _check("a plate with a nut pocket is not a screw",
           access.read_screw(hexagon(5, 3, 6, False), box(-40, 40, -40, 40, 0, 6).pts[box(-40, 40, -40, 40, 0, 6).idx]) is None)


def test_tools():
    print("tools: the catalogue and a caller's own")
    key = access.hex_key_tools(5, 3)[0]
    _check("ISO 2936 5 mm key: 33 up, 85 out", key["lever"]["reach"] == 85 and key["height"] == 30, key)
    _check("sizes agree between tables", all(access.ISO_4014[d][1] == access.ISO_4032[d][1] for d in access.ISO_4014))
    _check("every ISO 4762 key exists", all(v[2] in access.ISO_2936 for v in access.ISO_4762.values()))
    names = {0: "wall"}
    wall = around(box(9, 14, -30, 30, 0, 50))
    fat = access.check_tool(wall, access.custom_tool({"diameter_mm": 20, "length_mm": 40}), names, 200)
    _check("20 mm tool beside a wall 9 mm off", not fat["ok"] and fat["blocked_by"][0]["overlap_mm"] == 1.0
           and fat["largest_dia_mm"] == 18.0, fat)
    slim = access.check_tool(wall, access.custom_tool({"diameter_mm": 17.5, "length_mm": 40}), names, 200)
    _check("17.5 mm tool clears by 0.25", slim["ok"] and slim["clearance_mm"] == 0.25, slim)
    shut = around(box(-50, 50, -50, 50, 60, 62), box(-50, 50, -50, -40, -1, 60), box(-50, 50, 40, 50, -1, 60),
                  box(-50, -40, -50, 50, -1, 60), box(40, 50, -50, 50, -1, 60))
    r = access.check_tool(shut, access.custom_tool({"diameter_mm": 10, "length_mm": 40}), dict(enumerate("abcde")), 200)
    _check("a tool that fits inside a closed box has no way in", not r["ok"] and "way in" in r["why"], r)
    for bad in ({"diameter_mm": 5}, {"diameter_mm": 5, "length_mm": 9, "dia": 3}, {"diameter_mm": -1, "length_mm": 9},
                {"diameter_mm": 5, "length_mm": 9, "swing_deg": 30}, {"diameter_mm": None, "length_mm": 9}):
        try:
            access.custom_tool(bad)
            _check(f"refused: {bad}", False)
        except ValueError:
            _check(f"refused: {bad}", True)


def main():
    for t in (test_column, test_swing, test_bring, test_sizes, test_sweep, test_screw_reading, test_tools):
        t()
    print(f"\n== {_PASS} passed, {_FAIL} failed ==")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
