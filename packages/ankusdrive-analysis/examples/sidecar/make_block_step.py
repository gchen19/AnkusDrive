"""Write ``cantilever_block.step``: a 100 x 20 x 10 mm block, corner at the origin.

The example sidecars in this folder describe this file and are locked to its SHA-256,
so it is generated, not exported: the same bytes come out every run, on every machine,
with no CAD kernel installed. ``tests/test_sidecar.py`` regenerates it and checks the
bytes, and its live tier opens the file in FreeCAD to check the fingerprints.

The B-rep is the plain AP214 one a CAD exporter writes for a box: six PLANE faces, each
placed with its outward normal as the axis, outer loops counter-clockwise seen from
outside, twelve straight edges shared between faces.

Run:  python make_block_step.py   (writes cantilever_block.step beside this file)"""
from __future__ import annotations

import math
import sys
from pathlib import Path

SIZE = (100.0, 20.0, 10.0)
NAME = "cantilever_block"


def _r(x: float) -> str:
    """A STEP REAL: always with a decimal point, no float noise."""
    s = f"{x:.6f}".rstrip("0")
    return "0." if s in ("0.", "-0.") else s


class Writer:
    def __init__(self):
        self.lines: list[str] = []

    def add(self, text: str) -> int:
        self.lines.append(text)
        return len(self.lines)

    def point(self, p) -> int:
        return self.add(f"CARTESIAN_POINT('',({','.join(_r(c) for c in p)}))")

    def direction(self, d) -> int:
        return self.add(f"DIRECTION('',({','.join(_r(c) for c in d)}))")


def build() -> str:
    w = Writer()
    ctx = w.add("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
    w.add(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',"
          f"2000,#{ctx})")
    pctx = w.add(f"PRODUCT_CONTEXT('',#{ctx},'mechanical')")
    prod = w.add(f"PRODUCT('{NAME}','{NAME}','',(#{pctx}))")
    form = w.add(f"PRODUCT_DEFINITION_FORMATION('','',#{prod})")
    dctx = w.add(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{ctx},'design')")
    pdef = w.add(f"PRODUCT_DEFINITION('design','',#{form},#{dctx})")
    pds = w.add(f"PRODUCT_DEFINITION_SHAPE('','',#{pdef})")
    sdr = w.add("")                                    # filled in once the rep exists
    mm = w.add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    rad = w.add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    sr = w.add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    unc = w.add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-07),#{mm},"
                "'distance_accuracy_value','confusion accuracy')")
    gctx = w.add(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT"
                 f"((#{unc}))GLOBAL_UNIT_ASSIGNED_CONTEXT((#{mm},#{rad},#{sr}))"
                 "REPRESENTATION_CONTEXT('Context #1','3D Context with UNIT and UNCERTAINTY'))")
    o = w.point((0, 0, 0))
    z = w.direction((0, 0, 1))
    x = w.direction((1, 0, 0))
    origin = w.add(f"AXIS2_PLACEMENT_3D('',#{o},#{z},#{x})")

    corners = {(i, j, k): tuple(n * s for n, s in zip((i, j, k), SIZE))
               for i in (0, 1) for j in (0, 1) for k in (0, 1)}
    vertex = {}
    for key, p in corners.items():
        vertex[key] = w.add(f"VERTEX_POINT('',#{w.point(p)})")
    edges = {}                         # (lo, hi) corner keys -> EDGE_CURVE id
    for a in corners:
        for axis in range(3):
            if a[axis] == 0:
                b = tuple(1 if n == axis else c for n, c in enumerate(a))
                d = tuple(1.0 if n == axis else 0.0 for n in range(3))
                vec = w.add(f"VECTOR('',#{w.direction(d)},{_r(SIZE[axis])})")
                line = w.add(f"LINE('',#{w.point(corners[a])},#{vec})")
                edges[(a, b)] = w.add(f"EDGE_CURVE('',#{vertex[a]},#{vertex[b]},#{line},.T.)")

    faces = []
    for axis in range(3):
        for side in (0, 1):
            normal = tuple((1.0 if side else -1.0) if n == axis else 0.0 for n in range(3))
            u = tuple(1.0 if n == (axis + 1) % 3 else 0.0 for n in range(3))
            v = _cross(normal, u)
            keys = [k for k in corners if k[axis] == side]
            mid = [sum(corners[k][n] for k in keys) / 4 for n in range(3)]
            keys.sort(key=lambda k: math.atan2(_dot(_sub(corners[k], mid), v),
                                               _dot(_sub(corners[k], mid), u)))
            oriented = []
            for a, b in zip(keys, keys[1:] + keys[:1]):
                if (a, b) in edges:
                    oriented.append(w.add(f"ORIENTED_EDGE('',*,*,#{edges[(a, b)]},.T.)"))
                else:
                    oriented.append(w.add(f"ORIENTED_EDGE('',*,*,#{edges[(b, a)]},.F.)"))
            loop = w.add(f"EDGE_LOOP('',({','.join(f'#{e}' for e in oriented)}))")
            bound = w.add(f"FACE_OUTER_BOUND('',#{loop},.T.)")
            place = w.add(f"AXIS2_PLACEMENT_3D('',#{w.point(corners[keys[0]])},"
                          f"#{w.direction(normal)},#{w.direction(u)})")
            plane = w.add(f"PLANE('',#{place})")
            faces.append(w.add(f"ADVANCED_FACE('',(#{bound}),#{plane},.T.)"))
    shell = w.add(f"CLOSED_SHELL('',({','.join(f'#{f}' for f in faces)}))")
    brep = w.add(f"MANIFOLD_SOLID_BREP('{NAME}',#{shell})")
    rep = w.add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('{NAME}',(#{origin},#{brep}),#{gctx})")
    w.lines[sdr - 1] = f"SHAPE_DEFINITION_REPRESENTATION(#{pds},#{rep})"

    head = ["ISO-10303-21;", "HEADER;",
            f"FILE_DESCRIPTION(('AnkusDrive sidecar example: {SIZE[0]:g} x {SIZE[1]:g} x "
            f"{SIZE[2]:g} mm block'),'2;1');",
            f"FILE_NAME('{NAME}.step','2026-12-14T00:00:00',(''),(''),"
            "'ankusdrive-analysis examples','make_block_step.py','');",
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
            "ENDSEC;", "DATA;"]
    body = [f"#{i}={text};" for i, text in enumerate(w.lines, 1)]
    return "\n".join(head + body + ["ENDSEC;", "END-ISO-10303-21;", ""])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def main() -> int:
    out = Path(__file__).with_name(f"{NAME}.step")
    out.write_bytes(build().encode("ascii"))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
