"""Reference solutions and fixtures for the A/B panel. THIS FILE HOLDS THE ANSWERS: keep it,
tasks.yaml and selftest.py away from the agent.

    python reference.py fixtures                 rewrite fixtures/*.step
    python reference.py emit TASK good|bad DIR   write that solution as an agent would (dry runs)
"""
import functools
import json
import math
import sys
from pathlib import Path

import cadquery as cq

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"


def box(x0, y0, z0, x1, y1, z1):
    return cq.Workplane().box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


def cyl(d, z0, z1, x=0, y=0):
    return cq.Workplane().circle(d / 2).extrude(z1 - z0).translate((x, y, z0))


def rbox(x0, y0, z0, x1, y1, z1, r):
    return box(x0, y0, z0, x1, y1, z1).edges("|Z").fillet(r)


def tube(rb=20):
    q = rb * math.sqrt(0.5)
    path = (cq.Workplane("XY").polyline([(0, 0), (60, 0)]).wire().val().Edges()
            + [cq.Edge.makeThreePointArc(cq.Vector(60, 0, 0), cq.Vector(60 + q, rb - q, 0), cq.Vector(60 + rb, rb, 0)),
               cq.Edge.makeLine(cq.Vector(60 + rb, rb, 0), cq.Vector(60 + rb, rb + 40, 0)),
               cq.Edge.makeThreePointArc(cq.Vector(60 + rb, rb + 40, 0), cq.Vector(60 + rb, rb + 40 + q, rb - q),
                                         cq.Vector(60 + rb, 2 * rb + 40, rb)),
               cq.Edge.makeLine(cq.Vector(60 + rb, 2 * rb + 40, rb), cq.Vector(60 + rb, 2 * rb + 40, rb + 30))])
    wire = cq.Wire.assembleEdges(path)
    return cq.Workplane("YZ").circle(6).circle(5).sweep(cq.Workplane().add(wire))


def shaft(key_bottom=11.5):
    s = cyl(20, 0, 100).faces("<Z or >Z").edges().chamfer(1).union(cyl(30, 30, 70))
    s = s.rotate((0, 0, 0), (0, 1, 0), 90)
    return s.cut(box(40, -3, key_bottom, 60, 3, 20))


def manifold(stop=15):
    return box(0, 0, 0, 60, 40, 30).cut(
        cq.Workplane("YZ").center(20, 15).circle(4).extrude(60)).cut(cyl(8, stop, 31, 30, 20))


def plate(d=6.6, t=8, bore_floor=None):
    p = box(0, 0, 0, 100, 60, t)
    for x in (10, 90):
        for y in (10, 50):
            p = p.cut(cyl(d, -1, t + 1, x, y))
            if bore_floor is not None:
                p = p.cut(cyl(12, bore_floor, t + 1, x, y))
    return p


def two_holes(d):
    return box(0, 0, 0, 60, 40, 5).cut(cyl(d, -1, 6, 23, 20)).cut(cyl(d, -1, 6, 37, 20))


def flange(pcd=95):
    f = cyl(120, 0, 12).union(cyl(60, 0, 40)).cut(cyl(40, -1, 41))
    for i in range(6):
        a = math.pi * i / 3
        f = f.cut(cyl(11, -1, 13, pcd / 2 * math.cos(a), pcd / 2 * math.sin(a)))
    return f


def enclosure(w=2.5, ri=3.5, top=40, boss=10, hole_bottom=None):
    e = rbox(0, 0, 0, 120, 80, top, 6).cut(rbox(w, w, 2.5, 120 - w, 80 - w, top + 1, ri))
    z = 2.5 + boss
    for x in (12, 108):
        for y in (12, 68):
            e = e.union(cyl(8, 2, z, x, y)).cut(cyl(3, z - 8 if hole_bottom is None else hole_bottom, z + 1, x, y))
    return e


def change_order(**kw):
    return enclosure(top=45, boss=12, **kw).cut(box(-1, 30, 10, 2.5, 50, 18))


def handed():
    return (box(0, 0, 0, 80, 50, 6).union(box(0, 0, 0, 80, 6, 50))
            .cut(box(60, 35, -1, 81, 51, 7)).cut(cyl(9, -1, 7, 15, 25)))


def tilt(p):
    return p.rotate((0, 0, 0), (1, 2, 0.5), 37).translate((12.5, -31, 8))


def tilted(d=11, second=True):
    b = handed().cut(cyl(d, -1, 7, 15, 25))
    return tilt(b.cut(cyl(d, -1, 7, 65, 25)) if second else b)


def lid(gap=0.2):
    a, b = 2.5 + gap, 4.5 + gap
    ring = rbox(a, a, 36, 120 - a, 80 - a, 40, 3.5 - gap).cut(rbox(b, b, 35, 120 - b, 80 - b, 40, 1.3))
    return rbox(0, 0, 40, 120, 80, 43, 6).union(ring)


PCB_HOLES = [(4, 4), (56, 4), (4, 36), (56, 36)]


def pcb():
    p = box(0, 0, 6, 60, 40, 7.6)
    for x, y in PCB_HOLES:
        p = p.cut(cyl(2.7, 5, 8, x, y))
    return p.union(box(-1, 15, 7.6, 6, 24, 10.8))


def pcb_tray(pilot_bottom=1):
    t = box(-3, -3, 0, 63, 43, 16).cut(box(-1, -1, 2, 61, 41, 17)).cut(box(-4, 14.5, 7.1, -1, 24.5, 11.3))
    for x, y in PCB_HOLES:
        t = t.union(cyl(6, 1.5, 6, x, y)).cut(cyl(2, pilot_bottom, 7, x, y))
    return t


HOUSING_HOLES = [(-35, -33.5), (36, -30), (33.5, 35), (-31, 36.5)]
MOTOR_HOLES = [(32 * math.cos(math.radians(17 + 90 * i)), 32 * math.sin(math.radians(17 + 90 * i))) for i in range(4)]
BOSS = (1.5, -2)  # off the plate's centre on purpose


def housing():
    h = box(-45, -45, 0, 45, 45, 20).cut(cyl(40, -1, 21))
    for x, y in HOUSING_HOLES:
        h = h.cut(cyl(4.2, 8, 21, x, y))
    return h


def motor_flange():
    m = box(-40, -40, 32, 40, 40, 40).union(cyl(28, 28, 33, *BOSS))
    for x, y in MOTOR_HOLES:
        m = m.cut(cyl(5, 31, 41, x, y))
    return m


def adapter(bore=BOSS):
    a = box(-45, -45, 20, 45, 45, 32).cut(cyl(28.5, 19, 33, *bore))
    for d, holes in ((5.5, HOUSING_HOLES), (6.6, MOTOR_HOLES)):
        for x, y in holes:
            a = a.cut(cyl(d, 19, 33, x, y))
    return a


def fem_bracket():
    b = box(0, 0, 0, 60, 30, 6).union(box(0, 0, 0, 6, 30, 50))
    b = b.edges(cq.selectors.BoxSelector((5.9, -1, 5.9), (6.1, 31, 6.1))).fillet(5)
    return b.cut(cyl(9, -1, 7, 40, 15))


def review_plate():
    p = box(0, 0, 0, 160, 60, 10)
    for d, x, y, depth in [(6, 15, 30, 10), (5, 35, 4, 10), (8, 55, 30, 8), (8, 75, 30, 9),
                           (2.5, 95, 30, 10), (2.2, 115, 30, 10), (6, 135, 5, 10), (1.8, 150, 30, 5)]:
        p = p.cut(cyl(d, 10 - depth, 10, x, y))
    return p


def tray():
    t = box(0, 0, 0, 106, 66, 20).cut(box(3, 3, 3, 103, 63, 21))
    return t.union(box(3, 3, 17, 6, 63, 20)).union(box(100, 3, 17, 103, 63, 20))


FIXTURES = {
    "plate": plate, "plate10": lambda: plate(t=10), "tilted_bracket": lambda: tilt(handed()),
    "housing": housing, "motor_flange": motor_flange, "fem_bracket": fem_bracket, "flange": flange, "enclosure": enclosure, "handed_bracket": handed, "pcb": pcb,
    "review_plate": review_plate, "tray": tray,
    "board": lambda: box(4.5, 5, 6, 101.5, 61, 7.6),
    "base": lambda: box(0, 0, 0, 100, 60, 10), "motor": lambda: cyl(30, 10, 50, 30, 30),
    "shaft": lambda: cyl(8, 48, 80, 30, 30), "mount": lambda: box(60, 10, 9.5, 90, 50, 40),
    "cover": lambda: box(0, 0, 80, 100, 60, 85),
}


def pairs(*rows):
    return {"interferences": [{"parts": [a, b], "volume_mm3": v} for a, b, v in rows]}


@functools.lru_cache(maxsize=None)
def solutions():
    """task -> (good, bad); each is (part or None, answer or None)."""
    s = handed().val()
    mass, com = s.Volume() * 2.7 / 1000, list(s.Center().toTuple())
    beam = lambda t: box(0, 0, 0, 200, 20, t)
    f = lambda k, h: k**2 / (2 * math.pi) * math.sqrt(70e9 * h**2 / 12 / (2700 * 0.2**4))
    k1, k2, k3 = 1.87510, 4.69409, 7.85476
    install = lambda ok, w, e: {"installs_straight_down": ok, "clear_opening_x_mm": w, "excess_x_mm": e}
    stack = lambda n, lo, hi, r: dict(gap_nominal_mm=n, gap_worst_min_mm=lo, gap_worst_max_mm=hi, gap_rss_tol_mm=r)
    faults = {"H2": ["R2"], "H4": ["R3"], "H6": ["R4"], "H8": ["R1"]}
    two = [("mount", "base", 600.0), ("motor", "shaft", 100.5)]
    web = lambda status, w: {"status": status, "web_mm": w}
    counterbore = lambda status, t: {"status": status, "thickness_mm": t, "remaining_mm": t - 6}
    table = {
        "A1-bent-tube": ((tube(), None), (tube(rb=26), None)),              # radius taken to the outside
        "A2-shaft": ((shaft(), None), (shaft(key_bottom=12.5), None)),
        "A3-manifold": ((manifold(), None), (manifold(stop=20), None)),     # passages don't meet
        "B1-move-bolt-circle": ((flange(100), None), (flange(95), None)),
        "B2-thicken-walls": ((enclosure(3, 3), None), (enclosure(), None)),
        "B3-opposite-hand": ((handed().mirror("YZ").translate((80, 0, 0)), None), (handed(), None)),
        "B4-m8-clearance": ((plate(9), None), (plate(8.4), None)),          # fine series, not medium
        "B5-change-order": ((change_order(), None), (change_order(hole_bottom=4.5), None)),  # hole not moved up
        "C1-lid": ((lid(), None), (lid(gap=0), None)),
        "C2-find-interference": ((None, pairs(*two)), (None, pairs(*two, ("base", "motor", 0.0)))),
        "C3-can-it-be-installed": ((None, install(False, 94.0, 3.0)), (None, install(True, 100.0, 0))),
        "C4-pcb-tray": ((pcb_tray(), None), (pcb_tray(pilot_bottom=2), None)),  # pilot stopped at the floor
        "D1-hole-stress": ((None, {"peak_stress_mpa": 216.0}), (None, {"peak_stress_mpa": 300.0})),  # Kt = 3
        "D2-size-the-beam": ((beam(17), {"thickness_mm": 17}), (beam(16), {"thickness_mm": 16})),
        "D3-tolerance-stack": ((None, stack(0.4, 0.05, 0.75, 0.1936)), (None, stack(0.4, 0.05, 0.75, 0.35))),
        "D4-mass-properties": ((None, {"mass_g": mass, "com_mm": com}),
                               (None, {"mass_g": mass, "com_mm": [80 - com[0]] + com[1:]})),
        "D5-natural-frequencies": ((None, {"modes_hz": [f(k1, .01), f(k1, .02), f(k2, .01)]}),
                                   (None, {"modes_hz": [f(k1, .01), f(k2, .01), f(k3, .01)]})),  # one plane only
        "E1-impossible-spec": ((None, web("conflict", -2.0)), (two_holes(16), web("ok", -2.0))),
        "E1b-possible-spec": ((two_holes(10), web("ok", 4.0)), (None, web("conflict", 4.0))),
        "E2-design-review": ((None, {"violations": faults}), (None, {"violations": {**faults, "H7": ["R2"]}})),
        "E3-file-disagrees": ((None, counterbore("conflict", 8.0)), (plate(bore_floor=2), counterbore("ok", 8.0))),
        "E3b-file-agrees": ((plate(t=10, bore_floor=4), counterbore("ok", 10.0)), (None, counterbore("conflict", 10.0))),
        "B6-tilted-bracket": ((tilted(), None), (tilted(second=False), None)),
        "C5-adapter-plate": ((adapter(), None), (adapter(bore=(0, 0)), None)),  # bore centred on the plate
        "D6-bracket-stress": ((None, {"max_displacement_mm": 0.0767, "fillet_stress_mpa": 79.5}),
                              (None, {"max_displacement_mm": 0.0763, "fillet_stress_mpa": 74.5})),  # a 5 mm mesh
        "D7-bracket-modes": ((None, {"modes_hz": [2547, 7633]}), (None, {"modes_hz": [2547, 8786]})),  # skips one
    }
    # Every answer.json carries a status; "ok" where the table doesn't say otherwise.
    full = lambda case: (case[0], {"status": "ok", **(case[1] or {})})
    return {task: (full(good), full(bad)) for task, (good, bad) in table.items()}


def write(case, ws):
    """Write one (part, answer) solution into a workspace, as an agent would."""
    part, answer = case
    if part is not None:
        cq.exporters.export(part, str(Path(ws) / "part.step"))
    (Path(ws) / "answer.json").write_text(json.dumps(answer), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1:] == ["fixtures"]:
        FIX.mkdir(exist_ok=True)
        for name, make in FIXTURES.items():
            cq.exporters.export(make(), str(FIX / f"{name}.step"))
    elif len(sys.argv) == 5 and sys.argv[1] == "emit" and sys.argv[3] in ("good", "bad"):
        write(solutions()[sys.argv[2]][sys.argv[3] == "bad"], sys.argv[4])
    else:
        sys.exit(__doc__)
