"""Build every drive-end component through the AnkusDrive bridge."""
import json
import sys

sys.path.insert(0, "<example>")
from bridge import call  # noqa: E402

RUN = "run/bridges/single"
OUT = "run/single/components"


def c(_tool, **args):
    r = call(RUN, _tool, args)
    if r["is_error"] or not isinstance(r["result"], dict) or "error" in r["result"]:
        raise RuntimeError(f"{_tool} {args} -> {r['result']}")
    return r["result"]


def box(w, d, h, at, name=None):
    return c("add_primitive", kind="box", w=w, d=d, h=h, placement=at, name=name)["handle"]


def cyl(r, h, at, axis=None, name=None):
    hd = c("add_primitive", kind="cylinder", r=r, h=h, placement=at, name=name)["handle"]
    if axis == "x":  # +Z -> +X, base point kept at `at` (absolute placement)
        c("transform", handle=hd, translate=at, rotate_axis=[0, 1, 0], angle=90, relative=False)
    return hd


def op(kind, a, b):
    return c("boolean_op", op=kind, base=a, tool=b, strict=True)["handle"]


def cut_all(base, tools):
    for t in tools:
        base = op("cut", base, t)
    return base


def finish(doc, h, frames):
    for name, fr in frames.items():
        c("publish_interface", handle=h, name=name, frame=fr)
    chk = c("check_shape", handle=h)
    mp = c("mass_properties", handle=h)
    path = f"{OUT}/{doc}.FCStd"
    c("save_document", path=path)
    print(doc, "watertight", chk["watertight_solid"], "solids", chk["solids"],
          "vol", round(chk["volume_mm3"], 1), "->", path)
    return chk


UP = {"z_axis": [0, 0, 1], "x_axis": [1, 0, 0]}
ALONG_X = {"z_axis": [1, 0, 0], "x_axis": [0, 1, 0]}

# ---------------- base plate (local == world; top face z=0) ----------------
c("new_document", name="base_plate")
p = box(200, 80, 8, [0, -40, -8], name="BasePlate")
holes = [cyl(2.75, 10, [x, y, -9]) for x in (8, 192) for y in (-32, 32)]           # Ø5.5 mounts
holes += [cyl(1.65, 10, [x, y, -9]) for x in (26, 42) for y in (-24, 24)]          # M4 tap drill, bracket
holes += [cyl(1.65, 10, [140, y, -9]) for y in (-23, 23)]                          # M4 tap drill, pillow block
p = cut_all(p, holes)
finish("base_plate", p, {
    "bracket_seat": {"origin": [50, 0, 0], **UP},
    "brk_tap_1": {"origin": [26, 24, 0], **UP},
    "pb_seat": {"origin": [140, 0, 0], **UP},
    "pb_tap_1": {"origin": [140, 23, 0], **UP},
})

# ---------------- motor bracket (origin: upright back face, bottom centre) ----------------
c("new_document", name="motor_bracket")
b = op("fuse", box(5, 60, 64, [0, -30, 0], name="Upright"), box(35, 60, 5, [-30, -30, 0], name="Foot"))
holes = [cyl(11.005, 7, [-1, 0, 40], axis="x")]                                    # Ø22.01 pilot (H7)
holes += [cyl(1.6, 7, [-1, y, z], axis="x") for y in (-15.5, 15.5) for z in (24.5, 55.5)]  # Ø3.2
holes += [cyl(2.25, 7, [x, y, -1]) for x in (-8, -24) for y in (-24, 24)]          # Ø4.5 M4 clearance
b = cut_all(b, holes)
finish("motor_bracket", b, {
    "base": {"origin": [0, 0, 0], **UP},
    "foot_hole_1": {"origin": [-24, 24, 0], **UP},
    "nema17_face": {"origin": [0, 0, 40], **ALONG_X},
    "m3_hole_1": {"origin": [0, 15.5, 55.5], **ALONG_X},
})

# ---------------- motor stand-in (origin: front-face centre, shaft +Z) ----------------
c("new_document", name="motor")
m = op("fuse", box(42.3, 42.3, 40, [-21.15, -21.15, -40], name="MotorBody"), cyl(11, 2, [0, 0, 0]))
m = op("fuse", m, cyl(2.496, 24, [0, 0, 0]))                                       # Ø4.992 shaft (g6 mid)
m = cut_all(m, [cyl(1.25, 5, [x, y, -4.5]) for x in (-15.5, 15.5) for y in (-15.5, 15.5)])  # M3 tap drill
finish("motor", m, {
    "front_face": {"origin": [0, 0, 0], **UP},
    "m3_hole_1": {"origin": [15.5, 15.5, 0], **UP},
    "coupler_seat": {"origin": [0, 0, 7], **UP},
    "shaft_tip": {"origin": [0, 0, 24], **UP},
})

# ---------------- coupler (origin: motor-side face centre, axis +Z) ----------------
c("new_document", name="coupler")
k = cyl(10, 30, [0, 0, 0], name="Coupler")
k = cut_all(k, [cyl(2.503, 19, [0, 0, -1]),                                         # Ø5.006 bore, to z=18
                cyl(4.00375, 13, [0, 0, 18])])                                      # Ø8.0075 bore, z=18..30
finish("coupler", k, {
    "motor_side": {"origin": [0, 0, 0], **UP},
    "motor_shaft_tip": {"origin": [0, 0, 17], **UP},
    "shaft_side": {"origin": [0, 0, 19], **UP},
    "far_face": {"origin": [0, 0, 30], **UP},
})

# ---------------- drive shaft (origin: coupler end, axis +Z) ----------------
c("new_document", name="drive_shaft")
s = cyl(3.99525, 104, [0, 0, 0], name="DriveShaft")                                # Ø7.9905 (g6 mid)
finish("drive_shaft", s, {
    "coupler_end": {"origin": [0, 0, 0], **UP},
    "coupler_exit": {"origin": [0, 0, 11], **UP},
})

# ---------------- pillow block (origin: base centre; bore along +X at z=40) ----------------
c("new_document", name="pillow_block")
pb = op("fuse", box(20, 60, 10, [-10, -30, 0], name="Flange"), box(20, 28, 54, [-10, -14, 0], name="Tower"))
pb = cut_all(pb, [cyl(4.00375, 22, [-11, 0, 40], axis="x")]                         # Ø8.0075 bore (H7 mid)
             + [cyl(2.25, 12, [0, y, -1]) for y in (-23, 23)])                      # Ø4.5 M4 clearance
finish("pillow_block", pb, {
    "base": {"origin": [0, 0, 0], **UP},
    "bolt_1": {"origin": [0, 23, 0], **UP},
    "bore_axis": {"origin": [0, 0, 40], **ALONG_X},
})
