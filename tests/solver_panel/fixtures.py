"""Builds the panel's STEP fixtures with CadQuery (not AnkusDrive). mm.

    /opt/cad/bin/python3 tests/solver_panel/fixtures.py OUTDIR [NAME.step ...]

The files are committed; this is how they were made, and references.py reads the same numbers.
"""
import math
import sys
from pathlib import Path

import cadquery as cq
import numpy as np

# S1: a slider-crank, modelled in place at crank angle 0 (crank along +X)
CRANK, ROD = 40.0, 130.0                       # pin-to-pin lengths


def link(length, x0, width, thick, pin_d, z0):
    """A flat link with rounded ends and a hole at each pin."""
    s = (cq.Workplane("XY", origin=(0, 0, z0)).center(x0 + length / 2, 0).slot2D(length + width, width).extrude(thick))
    return s.cut(cq.Workplane("XY", origin=(0, 0, z0 - 1)).pushPoints([(x0, 0), (x0 + length, 0)])
                 .circle(pin_d / 2).extrude(thick + 2))


def crank():
    disc = cq.Workplane("XY").center(-22, 0).rect(30, 44).extrude(12)          # counterweight
    return link(CRANK, 0, 26, 12, 14, 0).union(disc).cut(cq.Workplane("XY").circle(7).extrude(12))


def conrod():
    return link(ROD, CRANK, 22, 10, 14, 12)


def piston():
    x = CRANK + ROD
    body = cq.Workplane("YZ", origin=(x - 15, 0, 17)).circle(28).extrude(50)
    slot = cq.Workplane("XY", origin=(0, 0, 11)).center(x - 2.5, 0).rect(35, 38).extrude(12)   # the rod swings 18 degrees
    pin = cq.Workplane("XY", origin=(0, 0, 11)).center(x, 0).circle(7).extrude(12)
    return body.cut(slot).union(pin)


# S2: a stepped shaft with a shoulder fillet
SHAFT = dict(D=30.0, d=20.0, r=1.5, L1=60.0, L2=80.0)


def shaft():
    s = SHAFT
    prof = (cq.Workplane("XZ").moveTo(0, 0).lineTo(s["D"] / 2, 0).lineTo(s["D"] / 2, s["L1"])
            .lineTo(s["d"] / 2 + s["r"], s["L1"])
            .radiusArc((s["d"] / 2, s["L1"] + s["r"]), s["r"])
            .lineTo(s["d"] / 2, s["L1"] + s["L2"]).lineTo(0, s["L1"] + s["L2"]).close())
    return prof.revolve(360, (0, 0, 0), (0, 1, 0))


# S3: a finned heat sink, base down
SINK = dict(w=60.0, l=80.0, base=5.0, fin_h=30.0, fin_t=2.0, n=7, pad=20.0)


def heatsink():
    s = SINK
    body = cq.Workplane("XY").box(s["w"], s["l"], s["base"], centered=(True, True, False))
    pitch = (s["w"] - s["fin_t"]) / (s["n"] - 1)
    for i in range(s["n"]):
        x = -s["w"] / 2 + s["fin_t"] / 2 + i * pitch
        body = body.union(cq.Workplane("XY", origin=(x, 0, s["base"])).box(s["fin_t"], s["l"], s["fin_h"], centered=(True, True, False)))
    # the chip's footprint is imprinted as its own face, 20 x 20 at the centre of the underside
    pad = cq.Workplane("XY", origin=(0, 0, -1)).box(s["pad"], s["pad"], 1, centered=(True, True, False))
    return body.union(pad)


# S7: an open moulded box with planted faults, pulled along +Z
def moulded_box():
    """80 x 50 x 30, 2 mm walls with 1.5 degree draft, except: the +X wall has no draft, one rib is
    0.4 mm thin, and a 6 mm hole through the -Y wall is an undercut."""
    t = math.tan(math.radians(1.5))
    h = 30.0

    def frustum(x0, x1, y0, y1, z0, z1, dx0, dx1, dy):
        """Rectangle at z0 growing to z1: each side moves out by its own draft."""
        g = z1 - z0
        a = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        b = [(x0 - dx0 * g, y0 - dy * g), (x1 + dx1 * g, y0 - dy * g), (x1 + dx1 * g, y1 + dy * g), (x0 - dx0 * g, y1 + dy * g)]
        return (cq.Workplane("XY", origin=(0, 0, z0)).polyline(a).close()
                .workplane(offset=g).polyline(b).close().loft(combine=True, ruled=True))
    outer = frustum(-40, 40, -25, 25, 0, h, t, 0.0, t)
    cavity = frustum(-38, 38, -23, 23, 2, h, t, 0.0, t)
    box = outer.cut(cavity)
    rib = cq.Workplane("XY", origin=(-10, 0, 2)).box(0.4, 47, 12, centered=(True, True, False))
    box = box.union(rib)
    hole = cq.Workplane("XZ", origin=(20, 0, 15)).circle(3).extrude(40)        # towards -Y
    return box.cut(hole)


# S8: a milled block: how many ways up, and what is hard about it
def milled_block():
    """100 x 60 x 40. Top pocket 50 x 30 x 25 deep with 3 mm corner radii; a 5 mm hole 30 deep from
    the top; a 20 x 10 slot across the bottom; a 6 mm hole, 15 deep, in the +X face."""
    b = cq.Workplane("XY").box(100, 60, 40, centered=(True, True, False))
    b = b.cut(cq.Workplane("XY", origin=(-15, 0, 15)).rect(50, 30).extrude(25).edges("|Z").fillet(3))
    b = b.cut(cq.Workplane("XY", origin=(35, 15, 10)).circle(2.5).extrude(30))
    b = b.cut(cq.Workplane("XY", origin=(30, 0, 0)).rect(20, 60).extrude(10))
    return b.cut(cq.Workplane("YZ", origin=(35, 0, 25)).circle(3).extrude(15))


# S5: the fluid inside a stepped tube (sudden expansion), flow along +Z
DUCT = dict(d1=10.0, d2=20.0, L1=20.0, L2=120.0)


def duct():
    s = DUCT
    return (cq.Workplane("XY").circle(s["d1"] / 2).extrude(s["L1"])
            .union(cq.Workplane("XY", origin=(0, 0, s["L1"])).circle(s["d2"] / 2).extrude(s["L2"])))


# S6: a perforated strap
STRAP = dict(L=200.0, b=20.0, t=2.0)


# S13: a body in a stream along +X: hemispherical nose, straight barrel, flat base
def pod():
    return cq.Workplane("YZ").circle(10).extrude(30).union(cq.Workplane("XY").sphere(10))


# --- the hard set, H1 to H12 ----------------------------------------------------------

# H1: an angle bracket held down by two bolts, seated on z = 0. The bolts' ends are at z = -30
ANGLE = dict(a=75.0, b=100.0, t=12.0, h=90.0, r=8.0, hole=11.0, xb=42.0, yb=25.0, d=10.0, head=16.0, head_h=7.0, zb=-30.0)


def angle_joint():
    j = ANGLE
    s = (cq.Workplane("XZ", origin=(0, j["b"] / 2, 0)).moveTo(0, 0).lineTo(j["a"], 0).lineTo(j["a"], j["t"]).lineTo(j["t"] + j["r"], j["t"])
         .radiusArc((j["t"], j["t"] + j["r"]), j["r"]).lineTo(j["t"], j["h"]).lineTo(0, j["h"]).close().extrude(j["b"]))
    at = [(j["xb"], y) for y in (-j["yb"], j["yb"])]
    s = s.cut(cq.Workplane("XY", origin=(0, 0, -1)).pushPoints(at).circle(j["hole"] / 2).extrude(j["t"] + 2))
    bolts = [cq.Workplane("XY", origin=(*c, j["zb"])).circle(j["d"] / 2).extrude(j["t"] - j["zb"])
             .union(cq.Workplane("XY", origin=(*c, j["t"])).circle(j["head"] / 2).extrude(j["head_h"])) for c in at]
    return cq.Workplane(obj=cq.Compound.makeCompound([w.solids().val() for w in [s, *bolts]]))


# H2: a rotor with two rims to drill for balance. taps = angles of each rim's axial tapped holes
RIMS = dict(z=(56.0, 136.0), t=14.0, R=60.0, Ri=46.0, r_tap=53.0, d_tap=6.0, rho=7850.0,
            taps=((10, 80, 130, 165, 215, 300), (25, 60, 140, 200, 250, 335)))


def rotor():
    r = RIMS
    s = cq.Workplane("XY").circle(14).extrude(200)
    for k, z in enumerate(r["z"]):
        s = s.union(cq.Workplane("XY", origin=(0, 0, z - r["t"] / 2)).circle(r["R"]).circle(r["Ri"]).extrude(r["t"]))
        s = s.union(cq.Workplane("XY", origin=(0, 0, z - 3)).circle(r["Ri"] + 1).extrude(6))
        at = [(r["r_tap"] * math.cos(math.radians(a)), r["r_tap"] * math.sin(math.radians(a))) for a in r["taps"][k]]
        s = s.cut(cq.Workplane("XY", origin=(0, 0, z - r["t"])).pushPoints(at).circle(r["d_tap"] / 2).extrude(2 * r["t"]))
    # what puts it out of balance: a lug on one web, windows in the other, an arm between them, a keyway
    lug = cq.Workplane("XY", origin=(0, 0, 59)).center(30, 0).rect(16, 14).extrude(12).rotate((0, 0, 0), (0, 0, 1), 118)
    s = s.union(lug)
    for a in (215, 262):
        s = s.cut(cq.Workplane("XY", origin=(0, 0, 130)).center(31, 0).circle(8).extrude(12).rotate((0, 0, 0), (0, 0, 1), a))
    s = s.union(cq.Workplane("XY", origin=(0, 0, 90)).center(22, 0).rect(20, 10).extrude(14).rotate((0, 0, 0), (0, 0, 1), 335))
    return s.cut(cq.Workplane("XY", origin=(0, 14, 165)).rect(6, 8).extrude(35)).clean()


# H3: a steel casting: a heavy boss, a bar with a rib, and the feeder at the far end
def casting():
    def cyl(x, d, z0, z1):
        return cq.Workplane("XY", origin=(x, 0, z0)).circle(d / 2).extrude(z1 - z0)

    def bar(x1, b, z0, z1):
        return cq.Workplane("XY", origin=(x1 / 2, 0, z0)).box(x1, b, z1 - z0, centered=(True, True, False))
    return (cyl(0, 72, 0, 62).union(bar(170, 60, 0, 22)).union(bar(170, 18, 21, 44))
            .union(cyl(170, 64, 0, 50)).union(cyl(170, 84, 49.99, 150)).clean())


# H4: the fluid inside a header with three branches: (x, length) of each
BRANCH = ((30.0, 30.0), (60.0, 45.0), (90.0, 60.0))


def manifold():
    s = cq.Workplane("YZ").circle(6).extrude(105)
    for x, length in BRANCH:
        s = s.union(cq.Workplane("XY", origin=(x, 0, -6 - length)).circle(3).extrude(6 + length))
    return s


# H8: a crank about Z, a rocker about an axis along Y, and a round rod with a ball at each end that
# passes through a window in the frame. Drawn at crank angle 0
LINK = dict(r=30.0, zc=24.0, p=(112.0, 14.0, 24.0), rr=60.0, phi0=-12.0, rod=10.0, ball=16.0, wall=(43.0, 49.0), window=(6.5, 44.0, 47.0, 42.0, 15.0))


def crank_ball(deg):
    a = math.radians(deg)
    return (LINK["r"] * math.cos(a), LINK["r"] * math.sin(a), LINK["zc"])


def rocker_ball(phi):
    x, y, z = LINK["p"]
    return (x + LINK["rr"] * math.sin(phi), y, z + LINK["rr"] * math.cos(phi))


def frame():
    def box(x, y, z, cx, cy, z0):
        return cq.Workplane("XY", origin=(cx, cy, z0)).box(x, y, z, centered=(True, True, False))
    (x0, x1), (cy, cz, w, h, r), (px, py, pz) = LINK["wall"], LINK["window"], LINK["p"]
    s = box(190, 100, 10, 50, 0, -10).union(box(x1 - x0, 90, 86, (x0 + x1) / 2, 2, 0))
    s = s.cut(cq.Workplane("YZ", origin=(x0 - 3, cy, cz)).rect(w, h).extrude(20).edges("|X").fillet(r))
    for y in (py - 10, py + 10):
        s = s.union(box(24, 6, 24, px, y, 0).union(cq.Workplane("XZ", origin=(px, y + 3, pz)).circle(12).extrude(6)))
    s = s.cut(cq.Workplane("XZ", origin=(px, 60, pz)).circle(5).extrude(120))
    return s.union(cq.Workplane("XY").circle(12).extrude(10)).clean()


def crank_arm():
    x, _, z = crank_ball(0)
    return (cq.Workplane("XY", origin=(0, 0, 10)).center(x / 2, 0).slot2D(x + 12, 12).extrude(4)
            .union(cq.Workplane("XY", origin=(x, 0, 10)).circle(2.5).extrude(z - 10)))


def ball_rod():
    a, b = np.array(crank_ball(0)), np.array(rocker_ball(math.radians(LINK["phi0"])))
    length = float(np.linalg.norm(b - a))
    s = cq.Workplane(cq.Plane(origin=tuple(a), normal=tuple((b - a) / length))).circle(LINK["rod"] / 2).extrude(length)
    for c in (a, b):
        s = s.union(cq.Workplane("XY", origin=tuple(c)).sphere(LINK["ball"] / 2))
    return s


def rocker_arm():
    x, y, z = LINK["p"]
    s = cq.Workplane("XZ", origin=(x, y + 3, z)).center(0, LINK["rr"] / 2).rect(8, LINK["rr"]).extrude(6)
    s = s.union(cq.Workplane("XZ", origin=(x, y + 6, z)).circle(8).extrude(12)).cut(cq.Workplane("XZ", origin=(x, 60, z)).circle(5).extrude(120))
    return s.rotate((x, 0, z), (x, 1, z), LINK["phi0"])


# H10: a flanged wheel shrunk on a shaft: rectangles (z0, z1, r0, r1) turned about Z
WHEEL = ((0.0, 50.0, 20.0, 30.0), (34.0, 46.0, 30.0, 70.0), (8.0, 72.0, 70.0, 86.0))
SHAFT_FIT = (-20.0, 70.0, 8.0, 20.0)


def turned(*rects):
    s = None
    for z0, z1, r0, r1 in rects:
        ring = cq.Workplane("XY", origin=(0, 0, z0)).circle(r1).circle(r0).extrude(z1 - z0)
        s = ring if s is None else s.union(ring)
    return s


def wheel_on_shaft():
    return cq.Workplane(obj=cq.Compound.makeCompound([turned(*WHEEL).solids().val(), turned(SHAFT_FIT).solids().val()]))


# H11: a part to rough and finish from above, out of a 130 x 80 x 50 block with a corner at the origin
def milled_part():
    s = cq.Workplane("XY").box(130, 80, 50, centered=False)
    s = s.cut(cq.Workplane("XY", origin=(75, 0, 28)).rect(55, 80, centered=False).extrude(30))
    s = s.cut(cq.Workplane("XY", origin=(10, 12, 18)).rect(52, 56, centered=False).extrude(40).edges("|Z").fillet(7))
    s = s.union(cq.Workplane("XY", origin=(30, 34, 17)).circle(8).extrude(21))
    s = s.cut(cq.Workplane("XY", origin=(80, 10, 6)).rect(26, 34, centered=False).extrude(40).edges("|Z").fillet(4))
    s = s.cut(cq.Workplane("XY", origin=(82, 58, 12)).slot2D(32, 8, 0).extrude(40))
    return s.cut(cq.Workplane("XZ", origin=(0, 70, 0)).polyline([(111, 29), (126, 29), (126, 12), (111, 24)]).close().extrude(56)).clean()


FILES = {"crank.step": crank, "conrod.step": conrod, "piston.step": piston, "shaft.step": shaft,
         "heatsink.step": heatsink, "moulded_box.step": moulded_box, "milled_block.step": milled_block,
         "duct.step": duct, "pod.step": pod,
         "angle_joint.step": angle_joint, "rotor.step": rotor, "casting.step": casting, "manifold.step": manifold,
         "frame.step": frame, "crank_arm.step": crank_arm, "ball_rod.step": ball_rod, "rocker_arm.step": rocker_arm,
         "wheel_on_shaft.step": wheel_on_shaft, "milled_part.step": milled_part}


def main():
    out = Path(sys.argv[1])
    for name, fn in FILES.items():
        if sys.argv[2:] and name not in sys.argv[2:]:
            continue
        s = fn().val() if len(fn().vals()) == 1 else fn().combine().val()
        cq.exporters.export(cq.Workplane(obj=s), str(out / name))
        bb = s.BoundingBox()
        print(f"{name:20s} solids {len(cq.Workplane(obj=s).solids().vals())} valid {s.isValid()} volume {s.Volume():.3f} "
              f"bbox {[round(v, 3) for v in (bb.xmin, bb.xmax, bb.ymin, bb.ymax, bb.zmin, bb.zmax)]}")


if __name__ == "__main__":
    main()
