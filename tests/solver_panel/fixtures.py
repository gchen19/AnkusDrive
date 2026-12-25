"""Builds the panel's STEP fixtures with CadQuery (not AnkusDrive). mm.

    /opt/cad/bin/python3 tests/solver_panel/fixtures.py OUTDIR

The files are committed; this is how they were made, and references.py reads the same numbers.
"""
import math
import sys
from pathlib import Path

import cadquery as cq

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


FILES = {"crank.step": crank, "conrod.step": conrod, "piston.step": piston, "shaft.step": shaft,
         "heatsink.step": heatsink, "moulded_box.step": moulded_box, "milled_block.step": milled_block,
         "duct.step": duct, "pod.step": pod}


def main():
    out = Path(sys.argv[1])
    for name, fn in FILES.items():
        s = fn().val() if len(fn().vals()) == 1 else fn().combine().val()
        cq.exporters.export(cq.Workplane(obj=s), str(out / name))
        bb = s.BoundingBox()
        print(f"{name:20s} solids {len(cq.Workplane(obj=s).solids().vals())} valid {s.isValid()} volume {s.Volume():.3f} "
              f"bbox {[round(v, 3) for v in (bb.xmin, bb.xmax, bb.ymin, bb.ymax, bb.zmin, bb.zmax)]}")


if __name__ == "__main__":
    main()
