"""Can it be assembled and serviced: tool, fastener, part and hand access.

Every question here is a rigid body moving along a line or round an axis past triangles,
and each is answered for the whole motion at once, never at sampled positions, so a thin
obstacle cannot sit between two steps:

- ``column``: a cylinder about an axis (driver, socket, screw head) against the material.
- ``swing``: a lever turning about that axis: which angles it can stand at.
- ``sweep``: any part along a straight line: how far it goes before it hits something.

The only error is the chord of the tessellation. ``SLACK`` is larger than it, so an overlap
that is reported is real, and one below SLACK is taken for contact.

FreeCAD-free (numpy only). Lengths in mm, angles in degrees in and out.
"""
from __future__ import annotations

import math
from fractions import Fraction

import numpy as np

from ankusdrive.facets import Facets

CHORD = 0.015       # mm, the tessellation asked for
SLACK = 0.05        # mm, overlaps up to this are contact
_TINY = 1e-9

# --- screws and nuts ----------------------------------------------------------

# d: (dk, k, s, t) of ISO 4762 socket head cap screws: head diameter and height, key size,
# least socket depth
ISO_4762 = {3: (5.5, 3, 2.5, 1.3), 4: (7, 4, 3, 2), 5: (8.5, 5, 4, 2.5), 6: (10, 6, 5, 3), 8: (13, 8, 6, 4),
            10: (16, 10, 8, 5), 12: (18, 12, 10, 6), 14: (21, 14, 12, 7), 16: (24, 16, 14, 8), 20: (30, 20, 17, 10)}
# d: (k, s) of ISO 4014 / 4017 hexagon head bolts: head height, width across flats
ISO_4014 = {3: (2, 5.5), 4: (2.8, 7), 5: (3.5, 8), 6: (4, 10), 8: (5.3, 13), 10: (6.4, 16), 12: (7.5, 18),
            14: (8.8, 21), 16: (10, 24), 20: (12.5, 30), 24: (15, 36)}
# d: (m, s) of ISO 4032 nuts
ISO_4032 = {3: (2.4, 5.5), 4: (3.2, 7), 5: (4.7, 8), 6: (5.2, 10), 8: (6.8, 13), 10: (8.4, 16), 12: (10.8, 18),
            14: (12.8, 21), 16: (14.8, 24), 20: (18, 30), 24: (21.5, 36)}
KINDS = ("socket_head_cap_screw", "hex_bolt")
_IN = 25.4
# Unified inch screws, size: (d, socket key, head across flats, nut across flats). ASME B18.3 socket head
# cap screws, B18.2.1 hex cap screws, B18.2.2 nuts.
INCH = {"#4": (0.112, 3 / 32, None, 1 / 4), "#6": (0.138, 7 / 64, None, 5 / 16), "#8": (0.164, 9 / 64, None, 11 / 32),
        "#10": (0.190, 5 / 32, None, 3 / 8), "1/4 in": (1 / 4, 3 / 16, 7 / 16, 7 / 16),
        "5/16 in": (5 / 16, 1 / 4, 1 / 2, 1 / 2), "3/8 in": (3 / 8, 5 / 16, 9 / 16, 9 / 16),
        "7/16 in": (7 / 16, 3 / 8, 5 / 8, 11 / 16), "1/2 in": (1 / 2, 3 / 8, 3 / 4, 3 / 4),
        "5/8 in": (5 / 8, 1 / 2, 15 / 16, 15 / 16), "3/4 in": (3 / 4, 5 / 8, 9 / 8, 9 / 8)}
# Coarse pitches, to know a shank or bore drawn at the root of its thread
_PITCH = {**{f"M{m}": p for m, p in zip(ISO_4014, (0.5, 0.7, 0.8, 1, 1.25, 1.5, 1.75, 2, 2, 2.5, 3))},
          **{m: _IN / n for m, n in zip(INCH, (40, 32, 32, 24, 20, 18, 16, 14, 13, 11, 10))}}
# Keys of button, countersunk and set screws are other sizes of the same series.
_INCH_KEYS = tuple(x / 64 for x in (4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 20, 24, 32, 40, 48))

# --- tools --------------------------------------------------------------------

# s: (long arm, short arm) of ISO 2936 hexagon keys, normal length
ISO_2936 = {1.5: (46.5, 15.5), 2: (52, 18), 2.5: (58.5, 20.5), 3: (66, 23), 4: (74, 29), 5: (85, 33), 6: (96, 38),
            8: (108, 44), 10: (122, 50), 12: (137, 57), 14: (154, 70), 17: (177, 80), 19: (199, 89)}
# Ratchets by drive square: largest hexagon, socket length plain and deep, square engagement, head
# diameter, head height, handle reach, handle width, extension bar. Typical of catalogues, not a standard.
_RATCHET = {"1/4": (10, 25, 50, 7.5, 24, 22, 115, 14, 12), "3/8": (17, 30, 64, 11, 32, 28, 175, 18, 17),
            "1/2": (32, 38, 78, 15, 40, 35, 245, 22, 22)}
RATCHET_STEP = 10.0     # deg, a 36-tooth ratchet; typical, fine ones need 5
# A screwdriver: blade, handle diameter and length, and the hand round the handle. Typical.
_DRIVER = {"blade": 75.0, "handle_d": 30.0, "bare": 15.0, "hand_d": 80.0, "hand": 85.0}
# Fingers round an object, across the palm, and from the fingertips to the wrist. Typical adult
# bare hand; a glove adds about 10 to 15.
HAND = {"finger_mm": 25.0, "palm_mm": 100.0, "depth_mm": 100.0}


def _segment(z0, z1, d, what, bore=0.0):
    return {"z0": z0, "z1": z1, "r": d / 2.0, "bore": bore / 2.0, "what": what}


def _tool(name, segments, lift, swing=0.0, lever=None, basis="typical"):
    return {"name": name, "segments": segments, "lift": lift, "swing": swing, "lever": lever, "basis": basis,
            "height": max(s["z1"] for s in segments + ([lever] if lever else []))}


def _lever(z0, z1, reach, width):
    return {"z0": z0, "z1": z1, "reach": reach, "half": width / 2.0}


def hex_key_tools(s, depth, size=None):
    """Tools for an internal hexagon ``s`` across flats, ``depth`` deep. z = 0 is the head's top.
    ``size`` names an inch hexagon."""
    e = 2.0 * s / math.sqrt(3.0)
    out, named = [], size or f"{s:g} mm"
    like = s if s in ISO_2936 else min(ISO_2936, key=lambda x: abs(x - s)) if size else None
    if like:
        long, short = ISO_2936[like]
        for up, side, which in ((short, long, "short arm in"), (long, short, "long arm in")):
            top = up - depth
            if top > e:
                out.append(_tool(f"{named} hex key, {which}", [_segment(0.0, top, e, "shank")], depth, 60.0,
                                 _lever(top - e, top, side, e),
                                 f"arms as ISO 2936 {like:g} mm, typical" if size else "ISO 2936"))
    if s <= 10:
        d, z = _DRIVER, _DRIVER["blade"] - depth
        out.append(_tool(f"{named} hex screwdriver", [
            _segment(0.0, z, max(e, 4.0), "blade"), _segment(z, z + d["bare"], d["handle_d"], "handle"),
            _segment(z + d["bare"], z + d["bare"] + d["hand"], d["hand_d"], "hand on the handle")], depth))
    if s <= 6:
        z = 25.0 - depth
        out.append(_tool(f"{named} bit in a 1/4 in bit ratchet", [
            _segment(0.0, z, 7.4, "bit"), _segment(z, z + 10.0, 20.0, "ratchet head")], depth, RATCHET_STEP,
            _lever(z, z + 10.0, 90.0, 12.0)))
    return out


def hex_head_tools(s, height, size=None, proud=0.0):
    """Tools for an external hexagon ``s`` across flats and ``height`` tall. z = 0 is the
    hexagon's outer face, so it occupies -height to 0. ``proud`` is what stands above it (the
    dome of a cap nut) and must find room inside a socket."""
    out, named = [], size or f"{s:g} mm"
    # Jaw and thickness follow the usual proportions of open-ended wrenches; ISO 10102 gives the length.
    jaw, thick, long = 2.1 * s + 2.0, 1.9 * math.sqrt(s) - 1.0, 8.0 * s + 55.0
    low = -0.5 * (height + min(thick, height))
    if s <= 36:
        head = _segment(low, low + thick, jaw, "wrench head", bore=s)
        out.append(_tool(f"{named} open-ended wrench", [head], max(0.0, -low), 30.0,
                         _lever(low, low + thick, long - jaw / 2.0, 0.5 * jaw), "length ISO 10102, head typical"))
    drive = next((k for k, v in _RATCHET.items() if s <= v[0]), None)
    if drive:
        _, plain, deep, square, head_d, head_h, reach, wide, bar = _RATCHET[drive]
        body = 1.3 * s + 2.0
        for tall, extra in ((plain, 0.0), (deep, 0.0), (plain, 75.0), (plain, 150.0)):
            if tall - height - square < proud:
                continue
            # The hexagon and any stud stand inside the socket, as far as the drive square.
            top, z = tall - height, tall - height + extra
            segments = [_segment(-height, top - square, body, "socket", bore=s),
                        _segment(top - square, top, body, "socket")]
            if extra:
                segments.append(_segment(top, z, bar, "extension bar"))
            out.append(_tool(f"{named} {'deep ' if tall == deep else ''}socket on a {drive} in ratchet"
                             + (f" with a {extra:g} mm extension" if extra else ""),
                             segments + [_segment(z, z + head_h, head_d, "ratchet head")], height, RATCHET_STEP,
                             _lever(z, z + head_h, reach, wide)))
    return out


def positive(value, what):
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = math.nan
    if not (math.isfinite(v) and v > 0.0):
        raise ValueError(f"{what} must be a positive number; got {value!r}")
    return v


def custom_tool(spec, depth=0.0):
    """A caller's own tool: a shaft on the axis, optionally with a lever at its top."""
    known = {"name", "diameter_mm", "length_mm", "lever_reach_mm", "lever_width_mm", "lever_height_mm", "swing_deg"}
    extra = set(spec) - known
    if extra or any(spec.get(k) is None for k in ("diameter_mm", "length_mm")):
        raise ValueError(f"a tool needs diameter_mm and length_mm (measured from the screw head) and may give "
                         f"{sorted(known - {'diameter_mm', 'length_mm'})}; got {sorted(spec)}")
    size = {k: positive(spec[k], k) for k in known - {"name", "swing_deg", "lever_reach_mm"} if spec.get(k) is not None}
    d, length = size["diameter_mm"], size["length_mm"]
    reach, swing = (0.0 if not spec.get(k) else positive(spec[k], k) for k in ("lever_reach_mm", "swing_deg"))
    if swing > 360:
        raise ValueError(f"swing_deg must be within 0 to 360; got {swing:g}")
    if not reach and (swing or {"lever_width_mm", "lever_height_mm"} & set(size)):
        raise ValueError("a tool with swing_deg or a lever's width or height needs lever_reach_mm: what is it that swings?")
    lever = None
    if reach:
        wide = size.get("lever_width_mm", d)
        tall = size.get("lever_height_mm", min(length, wide))
        if tall > length:
            raise ValueError(f"lever_height_mm = {tall:g} is more than length_mm = {length:g}: the lever ends where the tool does")
        lever = _lever(length - tall, length, reach, wide)
    return _tool(str(spec.get("name") or f"dia {d:g} x {length:g} tool"), [_segment(0.0, length, d, "tool")],
                 depth, swing, lever, "given")


# --- triangles about an axis --------------------------------------------------

def frame(axis):
    """Rows u, v, w of a right-handed frame whose w is ``axis``."""
    w = np.asarray(axis, float) / np.linalg.norm(axis)
    u = np.cross(w, np.eye(3)[np.abs(w).argmin()])
    u /= np.linalg.norm(u)
    return np.stack((u, np.cross(w, u), w))


def _pieces(tris, z0, z1):
    """Each triangle cut down to z0..z1: the ends (T,5,2,3) of the segments bounding what is
    left (three sides, two cuts), and which of them exist."""
    a, b = tris, np.roll(tris, -1, axis=1)
    dz = b[..., 2] - a[..., 2]
    with np.errstate(divide="ignore", invalid="ignore"):
        t0, t1 = (z0 - a[..., 2]) / dz, (z1 - a[..., 2]) / dz
    flat = np.abs(dz) < _TINY
    inside = (a[..., 2] >= z0) & (a[..., 2] <= z1)
    lo = np.where(flat, np.where(inside, 0.0, 2.0), np.maximum(0.0, np.fmin(t0, t1)))
    hi = np.where(flat, np.where(inside, 1.0, -1.0), np.minimum(1.0, np.fmax(t0, t1)))
    d = b - a
    sides = np.stack((a + np.where(lo <= hi, lo, 0.0)[..., None] * d,
                      a + np.where(lo <= hi, hi, 0.0)[..., None] * d), 2)
    ends, ok = [sides], [lo <= hi]
    for t in (t0, t1):
        good = ~flat & (t >= 0.0) & (t <= 1.0)
        p = a + np.where(good, t, 0.0)[..., None] * d
        pairs = [(0, 1), (1, 2), (2, 0)]
        gap = np.stack([np.where(good[:, i] & good[:, j], np.linalg.norm(p[:, i] - p[:, j], axis=1), -1.0)
                        for i, j in pairs], 1)
        k, row = gap.argmax(1), np.arange(len(tris))
        i, j = np.array(pairs)[k].T
        ends.append(np.stack((p[row, i], p[row, j]), 1)[:, None])
        ok.append((gap.max(1, initial=-1.0) >= 0.0)[:, None])
    return np.concatenate(ends, 1), np.concatenate(ok, 1)


def _pierced(tris):
    """Where the axis x = y = 0 passes through each triangle (nan where it does not)."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]

    def side(p, q):
        return p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]
    wa, wb, wc = side(b, c), side(c, a), side(a, b)
    area = wa + wb + wc
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (wa * a[:, 2] + wb * b[:, 2] + wc * c[:, 2]) / area
    same = ((wa >= 0) & (wb >= 0) & (wc >= 0)) | ((wa <= 0) & (wb <= 0) & (wc <= 0))
    return np.where(same & (np.abs(area) > 1e-12), z, np.nan)


class Around:
    """The triangles near one axis, in its frame. ``part`` labels each triangle."""

    def __init__(self, tris, part, origin, axis):
        self.axes = frame(axis)
        self.origin = np.asarray(origin, float)
        t = (np.asarray(tris, float) - self.origin) @ self.axes.T
        self.tris, self.part = t, np.asarray(part, int)
        lo, hi = t[..., :2].min(1), t[..., :2].max(1)
        self.near = np.linalg.norm(np.maximum(0.0, np.maximum(lo, -hi)), axis=1)     # no closer than this
        self.zlo, self.zhi = t[..., 2].min(1), t[..., 2].max(1)

    def _take(self, r, z0, z1):
        return np.flatnonzero((self.near <= r) & (self.zlo <= z1) & (self.zhi >= z0))

    def _with(self, tris, part, axes):
        out = object.__new__(Around)
        out.axes, out.origin, out.tris, out.part = axes, self.origin, tris, part
        lo, hi = tris[..., :2].min(1), tris[..., :2].max(1)
        out.near = np.linalg.norm(np.maximum(0.0, np.maximum(lo, -hi)), axis=1)
        out.zlo, out.zhi = tris[..., 2].min(1), tris[..., 2].max(1)
        return out

    def only(self, part):
        """The same axis with one part's triangles."""
        k = self.part == part
        return self._with(self.tris[k], self.part[k], self.axes)

    def flipped(self):
        """The same axis pointing the other way."""
        m = np.array((1.0, -1.0, -1.0))
        return self._with(self.tris * m, self.part, self.axes * m[:, None])

    def world(self, p):
        return self.origin + np.asarray(p, float) @ self.axes

    def filled(self, z, bore=0.0):
        """Parts whose material the axis stands in at height ``z``, or the edge of ``bore`` does:
        surfaces alone cannot tell a clear column from one buried in a block."""
        votes = {}
        for turn in (0.4, 2.3, 4.1):        # off the axis, where edges like to meet
            at = (bore + 0.01) * np.array((math.cos(turn), math.sin(turn)))
            k = np.flatnonzero((self.near <= bore + 0.02) & (self.zhi > z))
            up = _pierced(self.tris[k] - np.append(at, 0.0)) > z
            part, n = np.unique(self.part[k[up]], return_counts=True)
            for q in part[n % 2 == 1]:
                votes[int(q)] = votes.get(int(q), 0) + 1
        return [q for q, n in votes.items() if n >= 2]

    def closest(self, z0, z1, reach, bore=0.0):
        """{part: (radius, point)}: the material nearest the axis between z0 and z1, out to
        ``reach``. What lies wholly inside ``bore`` (a stud in a socket) is left out."""
        if z1 <= z0:
            return {}
        out = self._closest(z0, z1, reach, bore)
        for q in self.filled((z0 + z1) / 2.0, bore):
            out[q] = (bore, self.world((0.0, 0.0, (z0 + z1) / 2.0)))
        return out

    def _closest(self, z0, z1, reach, bore):
        k = self._take(reach, z0, z1)
        out = {}
        if not len(k):
            return out
        ends, ok = _pieces(self.tris[k], z0, z1)
        p, q = ends[:, :, 0], ends[:, :, 1]
        d = (q - p)[..., :2]
        with np.errstate(divide="ignore", invalid="ignore"):
            s = np.clip(np.nan_to_num(-(p[..., :2] * d).sum(-1) / (d * d).sum(-1)), 0.0, 1.0)
        at = p + s[..., None] * (q - p)
        r = np.where(ok, np.linalg.norm(at[..., :2], axis=-1), np.inf)
        far = np.where(ok, np.maximum(np.linalg.norm(p[..., :2], axis=-1), np.linalg.norm(q[..., :2], axis=-1)),
                       0.0).max(1)
        j = r.argmin(1)
        row = np.arange(len(k))
        best, spot = r[row, j], at[row, j]
        z = _pierced(self.tris[k])
        hit = (z >= z0) & (z <= z1)
        best = np.where(hit, 0.0, best)
        spot[hit] = np.stack((0 * z[hit], 0 * z[hit], z[hit]), 1)
        keep = np.flatnonzero((best <= reach) & (far > bore))
        for part in np.unique(self.part[k[keep]]):
            i = keep[self.part[k[keep]] == part]
            i = i[best[i].argmin()]
            out[int(part)] = (float(best[i]), self.world(spot[i]))
        return out

    def lowest(self, r, z0, z1=np.inf, bore=0.0):
        """{part: (z, point)}: the first material met going up from z0 inside radius ``r``."""
        z1 = min(z1, float(self.zhi.max(initial=z0)) + 1.0)
        k, out = self._take(r, z0, z1), {q: (z0, self.world((0.0, 0.0, z0))) for q in self.filled(z0, bore)}
        if z1 <= z0 or not len(k):
            return out
        ends, ok = _pieces(self.tris[k], z0, z1)
        p, d = ends[:, :, 0], ends[:, :, 1] - ends[:, :, 0]
        a, b = (d[..., :2] ** 2).sum(-1), (p[..., :2] * d[..., :2]).sum(-1)
        c = (p[..., :2] ** 2).sum(-1) - r * r
        with np.errstate(divide="ignore", invalid="ignore"):
            root = np.sqrt(np.maximum(0.0, b * b - a * c))
            flat = a < 1e-18
            s0 = np.where(flat, 0.0, np.clip((-b - root) / a, 0.0, 1.0))
            s1 = np.where(flat, 1.0, np.clip((-b + root) / a, 0.0, 1.0))
        far = np.where(ok, np.sqrt(np.maximum(c, a + 2 * b + c) + r * r), 0.0).max(1)
        entry = ((p[..., :2] + s0[..., None] * d[..., :2]) ** 2).sum(-1)
        ok = ok & np.where(flat, c <= 0.0, (b * b >= a * c) & (s1 >= s0) & (entry <= r * r * (1 + 1e-9) + 1e-12))
        points = np.concatenate((p + s0[..., None] * d, p + s1[..., None] * d), 1)
        z = np.where(np.concatenate((ok, ok), 1), points[..., 2], np.inf)
        # A plane that cuts the whole cylinder is lowest on its rim, inside the triangle.
        t = self.tris[k]
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        with np.errstate(divide="ignore", invalid="ignore"):
            slope = -n[:, :2] / n[:, 2:3]
            size = np.linalg.norm(slope, axis=1)
            rim = np.where(size[:, None] > 1e-12, -r * slope / size[:, None], 0.0)
        steep = ~np.isfinite(size)
        rim[steep] = 0.0
        moved = t - np.concatenate((rim, 0 * rim[:, :1]), 1)[:, None]
        zr = np.where(steep, np.nan, _pierced(moved))
        zr = np.where((zr >= z0) & (zr <= z1), zr, np.inf)
        z = np.concatenate((z, zr[:, None]), 1)
        points = np.concatenate((points, np.concatenate((rim, zr[:, None]), 1)[:, None]), 1)
        j, row = z.argmin(1), np.arange(len(k))
        low, spot = np.where(far > bore, z[row, j], np.inf), points[row, j]
        for part in np.unique(self.part[k[np.isfinite(low)]]):
            i = np.flatnonzero((self.part[k] == part) & np.isfinite(low))
            i = i[low[i].argmin()]
            if int(part) not in out:
                out[int(part)] = (float(low[i]), self.world(spot[i]))
        return out

    def swing(self, z0, z1, reach, half, bore=0.0):
        """(widest free arc in deg, its middle, parts at its ends): see ``arcs``."""
        arcs, by = self.arcs(z0, z1, reach, half, bore)
        if not arcs:
            return 0.0, 0.0, by
        a = max(arcs, key=lambda x: x[1])
        return a[1], _mid(a), a[2]

    def arcs(self, z0, z1, reach, half, bore=0.0):
        """([(start, width, parts at its ends)] in deg, parts in the way if there is none): every
        arc where a lever from the axis out to ``reach``, ``half`` its width either side and
        round at the axis, can stand between z0 and z1."""
        every = [(0.0, 360.0, [])], []
        if z1 <= z0:
            return every
        inside = self.filled((z0 + z1) / 2.0, bore)
        if inside:
            return [], sorted(inside)
        k = self._take(reach, z0, z1)
        if not len(k):
            return every
        ends, ok = _pieces(self.tris[k], z0, z1)
        p, d = ends[:, :, 0, :2], (ends[:, :, 1] - ends[:, :, 0])[..., :2]
        a, b, c = (d * d).sum(-1), (p * d).sum(-1), (p * p).sum(-1)
        with np.errstate(divide="ignore", invalid="ignore"):
            foot = np.clip(np.nan_to_num(-b / a), 0.0, 1.0)
            root = np.sqrt(np.maximum(0.0, b * b - a * (c - reach * reach)))
            s0 = np.nan_to_num(np.clip((-b - root) / a, 0.0, 1.0))
            s1 = np.where(a < 1e-18, 1.0, np.clip((-b + root) / a, 0.0, 1.0))
        near = np.where(ok, np.linalg.norm(p + foot[..., None] * d, axis=-1), np.inf).min(1)
        far = np.where(ok, np.sqrt(np.maximum(c, a + 2 * b + c)), 0.0).max(1)
        z = _pierced(self.tris[k])
        near = np.where((z >= z0) & (z <= z1), 0.0, near)
        live = (near <= reach) & (far > bore)
        wall = np.flatnonzero(live & (near <= half + 1e-6))
        if len(wall):
            return [], sorted({int(i) for i in self.part[k[wall]]})
        live = np.flatnonzero(live)
        if not len(live):
            return every
        pts = np.concatenate((p + s0[..., None] * d, p + s1[..., None] * d), 1)[live]
        rho = np.linalg.norm(pts, axis=-1)
        good = np.concatenate((ok, ok), 1)[live] & (rho <= reach * (1 + 1e-9)) & (rho > half)
        # A triangle's piece is convex and clear of the axis, so its extreme angles are at corners,
        # and it spans less than half a turn: measure them from one of its own points.
        first = pts[np.arange(len(live)), good.argmax(1)]
        phi = np.arctan2(pts[..., 1], pts[..., 0])
        ref = np.arctan2(first[:, 1], first[:, 0])
        turn = (phi - ref[:, None] + np.pi) % (2 * np.pi) - np.pi
        with np.errstate(divide="ignore", invalid="ignore"):
            wide = np.arcsin(np.minimum(1.0, half / rho))
        lo = np.where(good, turn - wide, np.inf).min(1) + ref
        hi = np.where(good, turn + wide, -np.inf).max(1) + ref
        some = good.any(1)
        lo, hi, part = np.degrees(lo[some]), np.degrees(hi[some]), self.part[k[live[some]]]
        if not len(lo):
            return every
        start = lo % 360.0
        order = np.argsort(start)
        lo, hi, part = start[order], (start + hi - lo)[order], part[order]
        lo, hi, part = (np.concatenate((lo, lo + 360.0)), np.concatenate((hi, hi + 360.0)),
                        np.concatenate((part, part)))
        reached = np.maximum.accumulate(hi)
        holder = np.array([part[i] for i in np.maximum.accumulate(np.where(hi >= reached, np.arange(len(hi)), 0))])
        # Only gaps in the second turn count: the first has not yet seen what wraps past 360.
        n = len(start) - 1
        gap = lo[1:] - reached[:-1]
        out = [(float(reached[i] % 360.0), float(gap[i]), sorted({int(holder[i]), int(part[i + 1])}))
               for i in range(n, len(gap)) if gap[i] > 0.0]
        return out, [] if out else sorted({int(j) for j in part})

    def way_in(self, r, height, at, outside, bore=0.0):
        """(True, how) if a body ``r`` in radius and ``height`` tall, standing at z = ``at`` on the
        axis, can leave in straight moves: up the axis, or up and then sideways. Else
        (False, {part: (room above it, point)})."""
        above = self.lowest(r - SLACK, at + height, bore=bore)
        if not above:
            return True, "along the axis"
        room = min(v[0] for v in above.values()) - at - height
        for up in {max(0.0, room - SLACK), 0.0}:
            if self.arcs(at + up + SLACK, at + up + height - SLACK, outside, r - SLACK, bore)[0]:
                return True, "from the side"
        return False, {p: (v[0] - at - height, v[1]) for p, v in above.items()}

    def bring(self, lever, lift, r, height, at, outside, bore=0.0):
        """Where a tool's ``lever`` can turn, and whether it can be brought there. The tool is a
        body as in ``way_in``. It works between its place and ``lift`` above it. It comes down the
        axis at an angle where the lever passes, or in sideways with the lever trailing, and may
        turn on the way at any height where there is room.

        {widest: (arc, parts at its ends), best: the same among the arcs it can be brought to or
        None, how, way: whether the body gets in at all, above: {part: (room, point)}}"""
        def free(h0, h1):
            return self.arcs(lever["z0"] + h0 + SLACK, lever["z1"] + h1, lever["reach"], max(1e-9, lever["half"] - SLACK), bore)
        work, by = free(0.0, lift)
        work.sort(key=lambda a: -a[1])
        above = self.lowest(r - SLACK, at + height, bore=bore)
        top = max(0.0, float(self.zhi.max(initial=at + height)) + 1.0 - min(at, lever["z0"]))
        room = min((v[0] for v in above.values()), default=np.inf) - at - height
        most = top if not above else max(0.0, room - SLACK)
        out = {"widest": (work[0][1], work[0][2]) if work else (0.0, by), "best": None, "how": None, "way": not above,
               "above": {p: (v[0] - at - height, v[1]) for p, v in above.items()}}
        side = {up: [_mid(a) for a in self.arcs(at + up + SLACK, at + up + height - SLACK, outside, r - SLACK, bore)[0]]
                for up in {0.0, most}}
        out["way"] = out["way"] or any(side.values())
        if not work or not out["way"]:
            return out
        # Mostly the widest arc is open to the sky or to the side.
        if not above and any(_within(_mid(a), work[0]) for a in free(0.0, top)[0]):
            return dict(out, best=out["widest"], how="along the axis")
        if any(_within(m, work[0]) for m in side[0.0]):
            return dict(out, best=out["widest"], how="from the side")
        # Otherwise follow it: at each height the free arcs, linked where it can move between heights.
        k = self.near <= lever["reach"]
        steps = np.concatenate((self.zhi[k] - lever["z0"], self.zlo[k] - lever["z1"] - SLACK))
        steps = np.unique(np.round(steps[(steps > 0.0) & (steps < most)], 2))
        if len(steps) > 30:
            steps = steps[np.unique(np.linspace(0, len(steps) - 1, 30).astype(int))]
        lifts = [0.0, *(float(x) for x in steps), most] if most > 0.0 else [0.0]
        levels = [free(h, h)[0] for h in lifts]
        links = [[(i, _find(levels[i], _mid(u)), _find(levels[i + 1], _mid(u))) for u in free(lifts[i], lifts[i + 1])[0]]
                 for i in range(len(lifts) - 1)]
        starts = {"along the axis": [(len(lifts) - 1, n) for n in range(len(levels[-1]))] if not above else [],
                  "from the side": [(i, _find(levels[i], m)) for i in {0, len(lifts) - 1} for m in side[lifts[i]]]}
        for how, seen in starts.items():
            seen, grown = {q for q in seen if q[1] is not None}, True
            while grown:
                grown = False
                for i, a, b in (q for link in links for q in link):
                    pair = {(i, a), (i + 1, b)}
                    if a is not None and b is not None and len(pair & seen) == 1:
                        seen, grown = seen | pair, True
            for a in work:
                if (0, _find(levels[0], _mid(a))) in seen and (out["best"] is None or a[1] > out["best"][0]):
                    out.update(best=(a[1], a[2]), how=how)
        return out

    def is_thread(self, part, z0, z1, r, rs):
        """Whether the metal of ``part`` that stands inside the radius ``rs``, no closer than ``r``,
        is a hole on this axis (a thread) and not the edge of one beside it: metal at the least
        radius nearly all the way round."""
        reach = min(rs, r + 0.05 * rs + SLACK)
        return self.only(part).swing(z0, z1, reach, 1e-9)[0] <= 120.0

    def lips(self, r0, r1, z0):
        """(z, point) of the lowest metal above z0 that reaches in between r0 and r1 from one side
        only, or None: what a thread cannot be, though it reaches in no further than one."""
        k = self._take(r1, z0, np.inf)
        if not len(k):
            return None
        ends, ok = _pieces(self.tris[k], z0, float(self.zhi.max()) + 1.0)
        p, d = ends[:, :, 0, :2], (ends[:, :, 1] - ends[:, :, 0])[..., :2]
        with np.errstate(divide="ignore", invalid="ignore"):
            s = np.clip(np.nan_to_num(-(p * d).sum(-1) / (d * d).sum(-1)), 0.0, 1.0)
        r = np.where(ok, np.linalg.norm(p + s[..., None] * d, axis=-1), np.inf).min(1)
        k = k[(r > r0) & (r < r1)]
        if not len(k):
            return None
        some = self._with(self.tris[k], self.part[k], self.axes)
        if some.swing(z0, float(some.zhi.max()) + 1.0, r1, 1e-9)[0] <= 180.0:
            return None
        return min(some.lowest(r1, z0).values(), default=None, key=lambda v: v[0])

    def top_of(self, bore):
        """The highest material that lies wholly inside ``bore``, or -inf."""
        inside = np.linalg.norm(self.tris[..., :2], axis=-1).max(1) <= bore
        return float(self.zhi[inside].max(initial=-np.inf))


def _mid(arc):
    return (arc[0] + arc[1] / 2.0) % 360.0


def _within(angle, arc):
    return (angle - arc[0]) % 360.0 <= arc[1]


def _find(arcs, angle):
    return next((i for i, a in enumerate(arcs) if _within(angle, a)), None)


# --- a part moving along a line -----------------------------------------------

class Body:
    """A closed triangle mesh that can be offset: ``pts`` (V,3), ``idx`` (T,3)."""

    def __init__(self, pts, idx):
        self.pts, self.idx = np.asarray(pts, float), np.asarray(idx, int)
        t = self.pts[self.idx]
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        size = np.linalg.norm(n, axis=1)
        keep = size > 1e-12
        self.idx, self.normal = self.idx[keep], n[keep] / size[keep, None]
        if not len(self.idx):
            raise ValueError("a part with no surface")
        self.edge_ids = _sharp_edges(self.pts, self.idx, self.normal)
        self.edges = self.pts[self.edge_ids]
        self.inward = self._offset(self.normal, np.ones(len(self.normal)))

    def _offset(self, n, want):
        """Per vertex, the move m that shifts each adjoining face by ``want`` along ``n``."""
        m = np.zeros((len(self.pts), 3, 3))
        rhs = np.zeros((len(self.pts), 3))
        for k in range(3):
            np.add.at(m, self.idx[:, k], n[:, :, None] * n[:, None, :])
            np.add.at(rhs, self.idx[:, k], n * want[:, None])
        m += 1e-6 * np.eye(3)
        out = np.linalg.solve(m, rhs[..., None])[..., 0]
        size = np.linalg.norm(out, axis=1)
        return out * np.minimum(1.0, 4.0 / np.maximum(size, 1e-300))[:, None]

    def moved(self, direction, grow=0.0):
        """The vertices with every face drawn in by SLACK, then the sides facing across
        ``direction`` let out by ``grow``."""
        pts = self.pts - SLACK * self.inward
        if grow:
            side = self.normal - (self.normal @ direction)[:, None] * direction
            size = np.linalg.norm(side, axis=1)
            keep = size > 0.05
            pts = pts + grow * self._offset(np.where(keep[:, None], side, 0.0), np.where(keep, size, 0.0))
        return pts


def _sharp_edges(pts, idx, normal):
    """Vertex pairs of the edges that stick out: a flat or hollow edge cannot be the first
    thing to touch another edge."""
    e = np.concatenate((idx[:, [0, 1]], idx[:, [1, 2]], idx[:, [2, 0]]))
    tri = np.tile(np.arange(len(idx)), 3)
    apex = np.concatenate((idx[:, 2], idx[:, 0], idx[:, 1]))
    key = np.sort(e, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    key, tri, apex = key[order], tri[order], apex[order]
    new = np.concatenate(([True], (key[1:] != key[:-1]).any(1)))
    start = np.flatnonzero(new)
    count = np.diff(np.concatenate((start, [len(key)])))
    keep = np.ones(len(start), bool)
    two = np.flatnonzero(count == 2)
    i, j = start[two], start[two] + 1
    height = np.einsum("ij,ij->i", normal[tri[i]], pts[apex[j]] - pts[key[i, 0]])
    bend = np.einsum("ij,ij->i", normal[tri[i]], normal[tri[j]])
    keep[two] = (height < 0.0) & (bend < 1.0 - 1e-9)
    return key[start[keep]]


class Scene:
    """The parts that stand still: ``bodies`` {label: Body}."""

    def __init__(self, bodies):
        self.labels = list(bodies)
        self.bodies = bodies
        if not self.labels:
            self.facets = None
            return
        tris = [b.pts[b.idx] for b in bodies.values()]
        part = np.repeat(self.labels, [len(t) for t in tris])
        self.facets = Facets(np.concatenate(tris), part)
        self.edges = np.concatenate([b.edges for b in bodies.values()])
        self.edge_part = np.repeat(self.labels, [len(b.edges) for b in bodies.values()])
        self.points = np.concatenate([b.pts for b in bodies.values()])
        self.point_part = np.repeat(self.labels, [len(b.pts) for b in bodies.values()])

    def only(self, labels):
        return Scene({k: self.bodies[k] for k in labels})

    def holding(self, point):
        """Labels of the parts whose material contains ``point``."""
        if self.facets is None:
            return set()
        votes = []
        for d in ((0.5257, 0.6123, 0.5907), (-0.7071, 0.3333, 0.6236), (0.2182, -0.8729, 0.4364)):
            _, tri, _ = self.facets.hits(np.asarray(point, float)[None], np.array(d))
            lab, n = np.unique(self.facets.face[tri], return_counts=True)
            votes += [int(x) for x in lab[n % 2 == 1]]
        return {x for x in votes if votes.count(x) >= 2}


def sweep(body, scene, direction, grow=0.0):
    """{part: (travel, point)}: how far ``body`` goes along the unit ``direction`` before it
    meets each part of ``scene``; 0 where they already overlap by more than SLACK."""
    if scene.facets is None:
        return {}
    d = np.asarray(direction, float)
    pts = body.moved(d, grow)
    out = {}

    def note(part, t, at):
        for p in np.unique(part):
            i = np.flatnonzero(part == p)
            i = i[t[i].argmin()]
            if int(p) not in out or t[i] < out[int(p)][0]:
                out[int(p)] = (float(t[i]), at[i])

    lo, hi = pts.min(0), pts.max(0)
    f = scene.facets
    mine = Facets(pts[body.idx], np.zeros(len(body.idx), int))
    # Already overlapping: an edge of one through a face of the other, or one inside the other.
    a = pts[body.edge_ids]
    ray, tri, t = f.hits(a[:, 0], a[:, 1] - a[:, 0], 1.0)
    note(f.face[tri], 0 * t, a[ray, 0] + t[:, None] * (a[ray, 1] - a[ray, 0]))
    e = scene.edges
    close = np.flatnonzero((e.min(1) <= hi).all(1) & (e.max(1) >= lo).all(1))
    ray, _, t = mine.hits(e[close, 0], e[close, 1] - e[close, 0], 1.0)
    note(scene.edge_part[close[ray]], 0 * t, e[close[ray], 0] + t[:, None] * (e[close[ray], 1] - e[close[ray], 0]))
    for p in scene.holding(pts[0]):
        out.setdefault(p, (0.0, pts[0]))
    for label, other in scene.bodies.items():
        q = other.pts[0]
        if label not in out and (q >= lo).all() and (q <= hi).all():
            if len(mine.hits(q[None], np.array((0.5257, 0.6123, 0.5907)))[0]) % 2:
                out[label] = (0.0, q)
    # A corner of the mover meets a face, or a corner of a part meets the mover's face.
    ray, tri, t = f.hits(pts, d)
    note(f.face[tri], t, pts[ray] + t[:, None] * d)
    axes = frame(d)
    flat = pts @ axes.T
    lo2, hi2 = flat.min(0), flat.max(0)
    q = scene.points @ axes.T
    ahead = np.flatnonzero((q[:, :2] >= lo2[:2]).all(1) & (q[:, :2] <= hi2[:2]).all(1) & (q[:, 2] > lo2[2]))
    ray, _, t = mine.hits(scene.points[ahead], -d)
    note(scene.point_part[ahead[ray]], t, scene.points[ahead[ray]])
    # An edge meets an edge.
    e = scene.edges @ axes.T
    ahead = np.flatnonzero((e[..., :2].max(1) >= lo2[:2]).all(1) & (e[..., :2].min(1) <= hi2[:2]).all(1)
                           & (e[..., 2].max(1) > lo2[2]))
    a = flat[body.edge_ids]
    for part, t, at in _crossings(a, e[ahead], scene.edge_part[ahead]):
        note(part, t, at @ axes)
    return out


def _crossings(a, b, part):
    """Where edges ``a`` moving up z meet edges ``b``: (part, travel, point) in chunks."""
    if not len(a) or not len(b):
        return
    a = a[np.argsort(a[..., 0].min(1))]
    order = np.argsort(b[..., 0].min(1))
    b, part = b[order], part[order]
    b0, b1 = b[..., 0].min(1), b[..., 0].max(1)
    step = max(1, min(256, 2_000_000 // max(1, len(b))))
    for i in range(0, len(a), step):
        p = a[i:i + step]
        k = np.flatnonzero((b1 >= p[..., 0].min()) & (b0 <= p[..., 0].max())
                           & (b[..., 1].max(1) >= p[..., 1].min()) & (b[..., 1].min(1) <= p[..., 1].max()))
        if not len(k):
            continue
        q = b[k]
        u, v = p[:, 1] - p[:, 0], q[:, 1] - q[:, 0]
        det = u[:, None, 0] * v[None, :, 1] - u[:, None, 1] * v[None, :, 0]
        w = q[None, :, 0] - p[:, None, 0]
        size = np.linalg.norm(u[:, :2], axis=1)[:, None] * np.linalg.norm(v[:, :2], axis=1)[None]
        with np.errstate(divide="ignore", invalid="ignore"):
            s = (w[..., 0] * v[None, :, 1] - w[..., 1] * v[None, :, 0]) / det
            r = (w[..., 0] * u[:, None, 1] - w[..., 1] * u[:, None, 0]) / det
            t = w[..., 2] + r * v[None, :, 2] - s * u[:, None, 2]
            hit = (np.abs(det) > 1e-9 * size) & (s >= 0) & (s <= 1) & (r >= 0) & (r <= 1) & (t > 0)
        x, y = np.nonzero(hit)
        if len(x):
            yield part[k[y]], t[x, y], q[y, 0] + r[x, y][:, None] * v[y]


def give(body, scene, direction, most=10.0, resolution=0.02):
    """How much the sides of ``body`` can grow and still pass every part of ``scene``
    along ``direction``: the clearance. Negative: how much must come off for it to pass.
    None beyond ``most`` either way."""
    def passes(g):
        return not sweep(body, scene, direction, g)
    good = passes(0.0)
    near, far = 0.0, most if good else -most
    if passes(far) is good:
        return None
    while abs(far - near) > resolution:
        mid = (near + far) / 2.0
        near, far = (mid, far) if passes(mid) is good else (near, mid)
    # grow = 0 already stands SLACK inside the true surface
    return round((near + far) / 2.0, 2) - SLACK if not good else max(0.0, round((near + far) / 2.0 - SLACK, 2))


# --- which solids are screws --------------------------------------------------

def flats_along(planes, axis, centre):
    """The flat faces that could be a hexagon's about this axis: parallel to it, and as wide as
    a hexagon's side is at that distance. Leaves out the facets of a round head."""
    n, x = np.array([p[0] for p in planes], float), np.array([p[1] for p in planes], float)
    h = np.abs(((x - centre) * n).sum(1))
    side = np.cross(n, axis)
    wide = np.array([np.ptp(np.asarray(p[2], float) @ v) if len(p[2]) else 0.0 for p, v in zip(planes, side)])
    return [planes[i] for i in np.flatnonzero((np.abs(n @ axis) < 2e-3) & (wide >= 2 * _SIDE * h))]


_SIDE = 0.4         # least side of a hexagon over its width; 0.577 with sharp corners, 0.27 for 12 sides


def hexagons(planes):
    """The hexagons among flat faces [(outward normal, point, vertices)]: a list of
    {width, inside, axis, centre, lo, hi}, ``inside`` for a socket, lo..hi along the axis."""
    if len(planes) < 6:
        return []
    n = np.array([p[0] for p in planes], float)
    x = np.array([p[1] for p in planes], float)
    pairs = []
    dots = n @ n.T
    for i, j in zip(*np.nonzero(np.triu(dots < -0.99999, 1))):
        pairs.append((float(n[i] @ (x[i] - x[j])), int(i), int(j)))
    out, used = [], set()
    for a, (wide, i, j) in enumerate(pairs):
        if abs(wide) < 0.5 or i in used:
            continue
        same = [q for q in pairs[a:] if abs(q[0] - wide) <= max(0.02, 0.01 * abs(wide))]
        for _, k, m in same[1:]:
            if abs(abs(float(dots[i, k])) - 0.5) > 2e-3:
                continue
            axis = np.cross(n[i], n[k])
            axis /= np.linalg.norm(axis)
            third = [q for q in same if abs(float(n[q[1]] @ axis)) < 2e-3
                     and all(abs(abs(float(dots[z, q[1]])) - 0.5) < 2e-3 for z in (i, k))]
            for _, p, q in third:
                rows = np.stack((n[i], n[k], n[p], axis))
                rhs = np.array([n[s] @ (x[s] + x[t]) / 2.0 for s, t in ((i, j), (k, m), (p, q))] + [axis @ x[i]])
                c, *_ = np.linalg.lstsq(rows, rhs, rcond=None)
                if np.abs(rows @ c - rhs).max() > max(0.02, 0.01 * abs(wide)):
                    continue
                faces = [i, j, k, m, p, q]
                if min(np.ptp(np.asarray(planes[s][2], float) @ np.cross(n[s], axis)) for s in faces) < _SIDE * abs(wide):
                    continue                        # six facets of something rounder
                along = np.concatenate([np.asarray(planes[s][2], float) @ axis for s in faces])
                used.update(faces)
                out.append({"width": round(abs(wide), 3), "inside": wide < 0, "axis": axis,
                            "centre": c - (c @ axis) * axis, "lo": float(along.min()), "hi": float(along.max())})
                break
            if i in used:
                break
    return out


def _profile(tris, axis, centre, z0, z1):
    """Largest radius of the solid between z0 and z1 along ``axis``."""
    t = (tris - centre) @ frame(axis).T
    ends, ok = _pieces(t, z0, z1)
    r = np.where(ok[..., None], np.linalg.norm(ends[..., :2], axis=-1), 0.0)
    return float(r.max(initial=0.0))


def _nominal(s, table, column):
    for d, row in table.items():
        if abs(row[column] - s) <= 0.04 * s:
            return d
    return None


def _takes(inside, s, w):
    """Whether a hexagon drawn ``s`` across flats is meant for a tool of ``w``: a socket is drawn a shade
    over its key, a head a shade under its wrench, and neither the other way round."""
    return -0.01 * w <= (s - w if inside else w - s) <= 0.045 * w


def drive_size(inside, kind, s, d):
    """(tool size in mm, its name if inch, thread size or None) for a hexagon ``s`` across flats on
    a shank or bore ``d`` in diameter. The pair decides between metric and inch, since 7.94 mm
    is as good as an 8 mm key by itself."""
    k = 1 if inside else 3 if kind == "hex_nut" else 2
    metric = [(f"M{m}", float(m), float(v[2] if inside else v[-1])) for m, v in
              (ISO_4762 if inside else ISO_4032 if kind == "hex_nut" else ISO_4014).items()]
    inch = [(m, v[0] * _IN, v[k] * _IN) for m, v in INCH.items() if v[k]]

    def thread(m, name):
        """How far ``d`` is from this thread, drawn full or at its root; None if it is another."""
        return min(abs(m - d), abs(m - 1.0825 * _PITCH[name] - d)) / m if 0.74 * m <= d <= 1.03 * m else None

    def choose(some):
        """(how far off, whether inch, the rest) of the best metric and the best inch one: inch only if its
        width is met to 0.03 mm and the thread agrees, or if no metric one is near."""
        at = [min((x for x in some if x[1] == i), default=None) for i in (0, 1)]
        good = at[1] and (not at[0] or abs(at[1][-1] - s) <= min(0.03, abs(at[0][-1] - s))
                          and at[1][2] <= at[0][2] + 0.01)
        return at[1] if good else at[0]
    # The width counts ten times against the thread.
    got = choose([(10 * abs(w - s) / w + thread(m, name), i, thread(m, name), name, w) for i, rows in enumerate((metric, inch))
                  for name, m, w in rows if _takes(inside, s, w) and thread(m, name) is not None])
    if got:
        return got[4], _inch(got[4]) if got[1] else None, got[3]
    got = choose([(abs(w - s) / w, i, 0.0, float(w)) for i, row in enumerate((
        ISO_2936 if inside else {v[-1] for v in ISO_4014.values()} | {15, 17, 19, 22, 27},
        [w * _IN for w in _INCH_KEYS] if inside else [w for _, _, w in inch])) for w in row if _takes(inside, s, w)])
    if not got:
        return s, None, None
    _, i, _, w = got
    # Button, countersunk and set screws take smaller keys than cap screws: their size is the shank's.
    sizes = [(name, v[0] * _IN) for name, v in INCH.items()] if i else [(f"M{m}", float(m)) for m in sorted(ISO_4762)]
    near = [(thread(m, name), name) for name, m in sizes if inside and w < m and thread(m, name) is not None]
    return w, _inch(w) if i else None, min(near)[1] if near else None


def _inch(mm):
    f = Fraction(mm / _IN).limit_denominator(64)
    whole, rest = divmod(f.numerator, f.denominator)
    return (f"{whole}-" if whole and rest else str(whole) if whole else "") + (f"{rest}/{f.denominator}" if rest else "") + " in"


def read_screw(planes, tris):
    """What a solid is, read off its shape: {kind, drive, drive_mm, inch, size, axis (out of the
    head), top, bearing, tip (positions along the axis), head_r, shank_r, centre, depth, hex,
    cone, shoulder}, or None when it holds no hexagon a tool could turn, or is too big around it
    to be a screw."""
    best = None
    for h in hexagons(planes):
        axis, c = h["axis"], h["centre"]
        along = tris.reshape(-1, 3) @ axis
        lo, hi = float(along.min()), float(along.max())
        r = _profile(tris, axis, c, lo, hi)
        s = h["width"]
        if r > (2.0 if h["inside"] else 1.0) * s:
            continue
        up = (hi - h["hi"]) <= (h["lo"] - lo)       # which end the hexagon is nearer
        blind = None if h["inside"] else _nut_thread(tris, axis, c, lo, hi, s)
        if blind:
            up = blind[1]
        if not up:
            axis, lo, hi = -axis, -hi, -lo
            h = dict(h, lo=-h["hi"], hi=-h["lo"])
        got = {"drive_mm": s, "axis": axis, "centre": c, "top": hi, "tip": lo, "head_r": r, "cone": False, "shoulder": None,
               "drive": "hex socket" if h["inside"] else "external hex", "depth": h["hi"] - h["lo"] if h["inside"] else 0.0,
               "hex": (h["lo"], h["hi"])}
        tail = _profile(tris, axis, c, lo, lo + 0.25 * (h["lo"] - lo)) if h["lo"] - lo > 0.1 else r
        bore = blind[0] if blind else _bore(tris, axis, c)
        if tail >= 0.93 * r and h["inside"]:
            got.update(kind="set_screw", shank_r=r, bearing=hi)
        elif blind or (bore > 0.18 * s and tail >= 0.8 * (s / 2.0)):
            got.update(kind="hex_nut", shank_r=bore, bearing=lo, blind=bool(blind))
        elif tail >= 0.93 * r:
            continue                                # a hexagonal bar
        else:
            got.update(kind="socket_screw" if h["inside"] else "hex_bolt", shank_r=tail, **_under_head(tris, axis, c, tail, r))
        if best is None or got["drive"] == "external hex":
            best = got
    if best is not None:
        best["drive_mm"], best["inch"], best["size"] = drive_size(
            best["drive"] == "hex socket", best["kind"], best["drive_mm"], 2.0 * best["shank_r"])
    return best


def _under_head(tris, axis, centre, tail, r):
    """Where the head (radius ``r``) starts above the shank (radius ``tail``): {bearing, cone,
    shoulder: (radius, length) of a thicker length of shank below the head}."""
    t = (tris - centre) @ frame(axis).T
    p = t.reshape(-1, 3)
    wide = np.linalg.norm(p[:, :2], axis=1)
    # A shoulder is up to 2/3 of its head (ISO 7379), a washer face under a hexagon over 3/4.
    z = float(p[wide > (0.7 * r if tail < 0.65 * r else (tail + r) / 2.0), 2].min())
    below = _profile(tris, axis, centre, z - 0.12, z - 0.08)
    cone = below > 0.85 * _profile(tris, axis, centre, z - 0.02, z + 0.02)
    thick = p[(wide > 1.15 * tail) & (p[:, 2] < z - SLACK), 2]
    shoulder = None
    if len(thick) and not cone:
        start = float(thick.min())
        shoulder = (_profile(tris, axis, centre, start, z - 0.01), z - start)
    return {"bearing": z, "cone": cone, "shoulder": shoulder}


def _nut_thread(tris, axis, centre, lo, hi, s):
    """(bore radius, whether it opens downwards) of a cap nut: a hexagon with a round hole for its
    own thread that enters from one end and does not come out. A recess in a bolt's head is no
    such size, and what a bolt has behind it is a shank."""
    if hi - lo > 1.7 * s or _bore(tris, axis, centre) > 0.0:
        return None
    for down in (True, False):
        w, a = (axis, lo) if down else (-axis, -hi)
        got = Around(tris, np.zeros(len(tris), int), centre + a * w, w)
        r = min((v[0] for v in got.closest(0.1 * s, 0.4 * s, s).values()), default=0.0)
        if (0.18 * s < r < 0.36 * s and got.swing(0.1 * s, 0.4 * s, 1.05 * r, 1e-9)[0] < 30.0
                and _profile(tris, w, centre, a, a + 0.2 * s) >= 0.4 * s):
            return r, down
    return None


def looks_like(tris, axis, centre, volume):
    """What a part without a hexagon may be, about this axis: "screw" (a shank or rod with a
    recess in its end that is not round: slot, cross, Torx), "headed" (a head on a shank and
    no recess), "ring", or None."""
    t = (np.asarray(tris, float) - centre) @ frame(axis).T
    lo, hi = float(t[..., 2].min()), float(t[..., 2].max())
    r = float(np.linalg.norm(t[..., :2], axis=-1).max())
    if not 0.4 < r <= 40.0 or hi - lo > 400.0 or not 0.05 < volume / (math.pi * r * r * (hi - lo)) < 1.01:
        return None
    z = np.linspace(lo, hi, 33)
    # Distance from the axis is greatest at a corner or where an edge crosses a slice's ends.
    a, b = t.reshape(-1, 3), np.roll(t, -1, axis=1).reshape(-1, 3)
    slot = np.clip(((a[:, 2] - lo) / (hi - lo) * 32).astype(int), 0, 31)
    each = np.zeros(32)
    inside = np.minimum(a[:, 2] - z[slot], z[slot + 1] - a[:, 2]) > 1e-4
    np.maximum.at(each, slot[inside], np.linalg.norm(a[inside, :2], axis=1))
    for i in range(32):
        for level in (z[i] + 1e-4, z[i + 1] - 1e-4):
            k = np.flatnonzero((a[:, 2] - level) * (b[:, 2] - level) < 0.0)
            if len(k):
                f = ((level - a[k, 2]) / (b[k, 2] - a[k, 2]))[:, None]
                each[i] = max(each[i], float(np.linalg.norm(a[k, :2] + f * (b[k, :2] - a[k, :2]), axis=1).max()))
    if volume < 0.6 * math.pi * float((each ** 2).sum()) * (hi - lo) / 32:
        return "ring" if _bore(t, np.array((0.0, 0.0, 1.0)), np.zeros(3)) > 0.3 * r else None
    a = Around(t, np.zeros(len(t), int), (0, 0, 0), (0, 0, 1))
    for flip in (False, True):
        prof, b = (each[::-1], a.flipped()) if flip else (each, a)
        end = -lo if flip else hi
        tail = float(np.median(prof[:10]))
        n = int(np.argmax(prof > 1.2 * tail)) if (prof > 1.2 * tail).any() else 32
        headed = n < 32 and n * (hi - lo) / 32 >= tail and prof[n:].max() >= 1.25 * tail and prof[-3:].max() >= 1.2 * tail
        rod = n == 32 and r <= 12.0 and prof[3:-3].min() > 0.9 * r and hi - lo > 0.8 * r
        if not headed and not rod:
            continue
        # Just under the end: is the axis in a recess, and is its wall at one radius all round?
        at = b.closest(end - 0.35, end - 0.25, r + 1.0)
        near = min((v[0] for v in at.values()), default=0.0)
        through = near > 0.0 and _bore(t, np.array((0.0, 0.0, 1.0)), np.zeros(3)) > 0.0
        if near > 0.0 and not through and b.swing(end - 0.35, end - 0.25, 1.12 * near, 1e-9)[0] > 20.0:
            return "screw"
        if headed:
            return "headed"
    return None


def _bore(tris, axis, centre):
    """Radius of the hole along the axis, 0 if material closes it."""
    t = (tris - centre) @ frame(axis).T
    a = Around(t, np.zeros(len(t), int), (0, 0, 0), (0, 0, 1))
    got = a.closest(float(t[..., 2].min()) + SLACK, float(t[..., 2].max()) - SLACK, 1e9)
    return got[0][0] if got else 0.0


# --- the verdicts -------------------------------------------------------------

def _at(p):
    return [round(float(c), 2) for c in p]


def check_tool(around, tool, names, outside):
    """One tool on one screw: {tool, ok, clearance_mm, ...} or {tool, ok: False, why, blocked_by}.
    ``around`` has z = 0 at the plane the tool was described from, and the screw left out."""
    out = {"tool": tool["name"]}
    clear, bad = np.inf, {}
    for s in tool["segments"]:
        for part, (r, at) in around.closest(s["z0"] + SLACK, s["z1"] + tool["lift"], s["r"] + 1e3, s["bore"]).items():
            clear = min(clear, r - s["r"])
            short = s["r"] - r
            if short > SLACK and short > bad.get(part, (0.0,))[0]:
                bad[part] = (short, at, s["what"], 2.0 * r)
    if bad:
        worst = max(bad.values(), key=lambda b: b[0])
        on_axis = worst[3] < 0.1
        out.update(ok=False, why=f"something stands on the axis where the {worst[2]} must go" if on_axis else
                   f"{worst[2]} (dia {2 * _radius(tool, worst[2]):.3g}) does not fit",
                   blocked_by=[{"part": names[p], "overlap_mm": round(b[0], 2), "at_mm": _at(b[1])}
                               for p, b in sorted(bad.items(), key=lambda x: -x[1][0])][:4])
        if not on_axis:
            out["largest_dia_mm"] = round(min(b[3] for b in bad.values() if b[2] == worst[2]), 2)
        return out
    v, bore = tool["lever"], min(q["bore"] for q in tool["segments"])
    low, wide = min(q["z0"] for q in tool["segments"]), max(q["r"] for q in tool["segments"])
    tall = tool["height"] - low
    if v:
        got = around.bring(v, tool["lift"], max(wide, v["half"]), tall, low, outside, bore)
        swing, by = got["widest"]
        best = got["best"] or (0.0, by)
        out.update(swing_deg=round(best[0] if got["way"] else swing, 1), needs_deg=tool["swing"])
        if swing < tool["swing"] or swing <= 0.0:
            out.update(ok=False, swing_deg=round(swing, 1), blocked_by=[{"part": names[p]} for p in by][:4],
                       why=f"the {v['reach']:.3g} mm lever turns only {swing:.3g} deg of the {tool['swing']:g} deg one step needs")
            return out
        if got["way"] and (best[0] < tool["swing"] or best[0] <= 0.0):
            out.update(ok=False, blocked_by=[{"part": names[p]} for p in by][:4],
                       why=f"the lever has {swing:.3g} deg to turn in but cannot be brought there: where it goes in it "
                           f"turns {best[0]:.3g} of the {tool['swing']:g} deg one step needs")
            return out
        way, how = got["way"], got["how"] if got["way"] else got["above"]
    else:
        way, how = around.way_in(wide, tall, low, outside, bore)
    if not way:
        room = min((h[0] for h in how.values()), default=0.0)
        out.update(ok=False, why=f"no straight way in: {room:.3g} mm free above the {tall:.3g} mm "
                                 "tool and no way out sideways",
                   blocked_by=[{"part": names[p], "at_mm": _at(h[1])} for p, h in how.items()][:4])
        return out
    out.update(ok=True, clearance_mm=round(max(0.0, clear), 2) if np.isfinite(clear) and clear < 1e3 else None,
               needs_height_mm=round(tool["height"], 1))
    if how != "along the axis":
        out["goes_in"] = how
    return out


def _radius(tool, what):
    return max(s["r"] for s in tool["segments"] if s["what"] == what)


ROOT = 0.76         # least radius of a thread over its nominal radius, with room for coarse small sizes


def _in_the_hole(around, screw, names):
    """(what blocks the shank where it stands, {part: radius} it threads into)."""
    long, rs = screw["length"], screw["shank_r"]
    rsh, step = screw.get("shoulder") or (0.0, 0.0)
    bad, threads = [], {}
    if long - step > 2 * SLACK:
        for part, (r, at) in around.closest(-long + SLACK, -step - SLACK, rs).items():
            if rs - r <= SLACK:
                continue
            row = {"part": names[part], "overlap_mm": round(rs - r, 2), "at_mm": _at(at)}
            if around.is_thread(part, -long + SLACK, -step - SLACK, r, rs):
                if r >= ROOT * rs:
                    threads[part] = r
                    continue
                aside = False
            else:
                aside = r > 0.1 * rs
            # How far down is it clear, before the metal comes in?
            down = min((z for z, _ in around.only(part).flipped().lowest(ROOT * rs, step + SLACK).values()), default=long)
            if r < ROOT * rs and long - 2 * SLACK > down > step + 0.2:
                row.update(overlap_mm=round(long - down, 2), why=f"the way for the shank is {long - down:.3g} mm too shallow")
            else:
                row["why"] = ("the hole is off the screw's axis: metal on one side of the shank" if aside else
                              "no hole for the shank" if r < 0.1 * rs else "hole smaller than the thread's root")
            bad.append(row)
    if step:
        bad += [{"part": names[p], "overlap_mm": round(rsh - r, 2), "at_mm": _at(at), "why": "hole smaller than the shoulder"}
                for p, (r, at) in around.closest(-step + SLACK, -SLACK, rsh).items() if rsh - r > SLACK]
    return bad, threads


def _through_thread(around, threads, rs):
    """For a screw with no head, sunk in its thread: ({part: (z, point)} of what stops it on the
    way out, the height of the thread's mouth). z = 0 is the screw's top."""
    above, mouth = around.lowest(rs - SLACK, 0.0), 0.0
    for part, r in threads.items():
        own = around.only(part)
        above.pop(part, None)
        stops = list(own.lowest(ROOT * rs, 0.0).values())
        lip = own.lips(r + SLACK, rs - SLACK, SLACK)
        stops += [lip] if lip else []
        if stops:
            above[part] = min(stops, key=lambda v: v[0])
        limit = min(above.get(part, (float(own.zhi.max()) + 1.0,))[0], float(own.zhi.max()) + 1.0)
        # The mouth is the first metal of the hole's wall met coming down from what is above it.
        wall = own.flipped().lowest(rs, -limit + SLACK)
        mouth = max([mouth] + [-z for z, _ in wall.values() if -z < limit - SLACK])
    return above, mouth


def seat(around, head_r, long):
    """How far under the bearing plane (z = 0) a head of this radius first finds something to rest
    on, None if nothing within the shank's length."""
    down = min((z for z, _ in around.flipped().lowest(head_r - SLACK, -SLACK).values()), default=np.inf)
    return max(0.0, down) if down <= long else None


def mouth(around, part, head_r, tall, shank_r, deep):
    """Where the head of a screw meant for a bare hole comes to rest, from the end of the hole's
    wall (z = 0, ``deep`` long): up on the rim of a chamfer or on a washer, or down on the step
    of a counterbore whose own wall was named."""
    def fits(z):
        got = around.closest(z + SLACK, z + max(tall, 3 * SLACK), head_r - SLACK)
        return not got
    if fits(0.0):
        own = seat(around.only(part), head_r, deep + SLACK)
        return -own if own is not None and own > SLACK else 0.0
    k = around.near < head_r
    z = np.unique(np.round(around.tris[k][..., 2], 4))
    for up in z[(z > SLACK) & (z <= 0.5 * head_r)]:
        if fits(float(up)) and not around.closest(SLACK, float(up) - SLACK, ROOT * shank_r):
            return float(up)
    return 0.0


def check_insert(around, screw, names, outside):
    """Can the screw travel out along its axis (and so in)? ``around`` has z = 0 at the bearing
    plane. ``screw``: {head_r, head_h, length, shank_r}, with ``shoulder`` (radius, length) for a
    thicker length under the head. The thread's own overlap with its hole is not a collision;
    a hole narrower than the thread's root is, and so is one beside the axis. A nut has a
    ``bore``: what it sits on stands in there. A set screw is ``headless``: it may be sunk in
    its thread, and leaves through it."""
    head, tall, long = screw["head_r"], screw["head_h"], screw["length"]
    bore = screw.get("bore", 0.0)
    out = {"needs_travel_mm": round(long, 2)}
    bad, threads = _in_the_hole(around, screw, names) if long > SLACK and not bore else ([], {})
    if threads:
        out["threads_into"] = sorted(names[p] for p in threads)
    # A countersunk head sits in its cone, so only its rim can be in the way.
    if not screw.get("headless"):
        for part, (r, at) in around.closest(tall - SLACK if screw.get("cone") else SLACK, tall, head, bore).items():
            if head - r > SLACK:
                bad.append({"part": names[part], "overlap_mm": round(head - r, 2), "at_mm": _at(at),
                            "why": "the head has no room where it sits"})
    if bad:
        out.update(ok=False, travel_mm=0.0, blocked_by=bad[:4])
        return out
    mouth = 0.0
    if screw.get("headless") and threads:
        above, mouth = _through_thread(around, threads, head)
        long += mouth
        out["needs_travel_mm"] = round(long, 2)
    else:
        above = around.lowest(head - SLACK, tall, bore=bore)
    free = min((z for z, _ in above.values()), default=np.inf) - tall
    if free < long:
        first = sorted(above.items(), key=lambda x: x[1][0])
        out.update(ok=False, travel_mm=round(free, 2), short_by_mm=round(long - free, 2),
                   blocked_by=[{"part": names[p], "at_mm": _at(at)} for p, (z, at) in first if z - tall < long][:4])
        return out
    side = around.closest(tall if screw.get("cone") else mouth + SLACK, tall + long, head + 1e3, bore)
    clear = min((r for r, _ in side.values()), default=np.inf) - head
    # Lifted clear of its hole, the tip stands at the bearing plane.
    way, how = around.way_in(head, long - mouth + tall, mouth, outside, bore)
    out["travel_mm"] = None if not np.isfinite(free) else round(free, 2)
    if not way:
        out.update(ok=False, blocked_by=[{"part": names[p], "at_mm": _at(h[1])} for p, h in how.items()][:4],
                   why="it comes out of its hole but there is no straight way on from there")
        return out
    out.update(ok=True, clearance_mm=round(max(0.0, clear), 2) if np.isfinite(clear) and clear < 1e3 else None)
    return out


def removal(body, scene, directions, names, screws=(), best=3, late=None, more=None, press=None):
    """Try ``directions`` (unit vectors): {ok, directions: [the best few], tried}. ``screws`` are
    the labels of fasteners, which come out first if nothing else is in the way. ``more()``
    gives further directions, asked for if none of the first is clear. ``press(direction)`` gives
    {label: interference in mm} of the fits too tight to slide, however little."""
    tried, directions = [], list(directions)

    def attempt(some):
        for d in some:
            if tried and late and late():
                break
            hit = sweep(body, scene, d)
            tight = press(d) if press else {}
            now = [p for p, v in hit.items() if v[0] <= 0.0]
            solid = [v[0] for p, v in hit.items() if p not in screws]
            tried.append((len(solid), len(hit) and not solid, len(tight), -min(solid, default=0.0), len(tried), d, hit, now, tight))
    attempt(directions)
    if more and not any(not t[0] and not t[2] for t in tried):
        extra = more()
        directions += extra
        attempt(extra)
    tried.sort(key=lambda t: t[:5])
    clear = [t for t in tried if not t[6]]
    shown = []
    for t in (clear or tried)[:best]:
        d, hit, now, tight = t[5:]
        row = {"direction": [round(float(c), 4) + 0.0 for c in d], "ok": not hit}
        if tight and not any(p not in screws for p in hit):
            row["ok"] = None
            row["why"] = ("press fit: " + ", ".join(f"{mm:.3g} mm of interference with {names[p]}" for p, mm in
                                                    sorted(tight.items(), key=lambda x: -x[1])[:4]) + ", so it does not slide out freely")
        if hit:
            first = sorted(hit.items(), key=lambda x: x[1][0])
            row["travel_mm"] = round(first[0][1][0], 2)
            row["blocked_by"] = [{"part": names[p], "after_mm": round(v[0], 2), "at_mm": _at(v[1])}
                                 for p, v in first[:8]]
            if len(first) > 8:
                row["and_more"] = len(first) - 8
            solid = [p for p in hit if p not in screws]
            if not solid and not tight:
                row["ok_after_removing"] = sorted(names[p] for p in hit)
                row.pop("and_more", None), row.pop("blocked_by")
            elif solid and set(solid) <= set(now):
                row["ok"] = None
                row["why"] = ("already overlaps " + ", ".join(names[p] for p in solid[:4])
                              + " as modelled (press fit, thread or a modelling error), so this cannot tell")
        shown.append(row)
    for row in shown[:1]:
        if row["ok"] is not None and "ok_after_removing" not in row and not (late and late()):
            d, hit = (clear or tried)[0][5:7]
            g = give(body, scene if row["ok"] else scene.only(list(hit)), d)
            if g is not None:
                row["clearance_mm" if row["ok"] else "overlap_mm"] = abs(round(g, 2))
    state = [r["ok"] for r in shown]
    ok = True if True in state else None if None in state or len(tried) < len(directions) else False
    return {"ok": ok, "directions": shown, "tried": len(tried), "of": len(directions)}


def check_hand(around, face_r, length, names, hand, outside, bore=0.0):
    """Room for a hand at a face. ``around`` has z = 0 at the outer end of the object. A ``length``
    above 0 is an object to grasp: fingers go round it; 0 is a face to press."""
    finger, palm, depth = hand["finger_mm"], hand["palm_mm"] / 2.0, hand["depth_mm"]
    bad, out = [], {}
    if length > 0.0:
        got = around.closest(-length + SLACK, 0.0, face_r + 1e3, bore)
        gap = min((r for r, _ in got.values()), default=np.inf) - face_r
        out.update(gap_around_mm=None if not np.isfinite(gap) else round(max(0.0, gap), 2), needs_around_mm=finger)
        bad += [{"part": names[p], "what": "fingers", "short_by_mm": round(face_r + finger - r, 2), "at_mm": _at(at)}
                for p, (r, at) in got.items() if face_r + finger - r > SLACK]
    r = max(palm, face_r + finger) if length > 0.0 else max(palm, face_r)
    above = around.lowest(r - SLACK, SLACK)
    room = min((z for z, _ in above.values()), default=np.inf)
    out.update(room_above_mm=None if not np.isfinite(room) else round(room, 2), needs_above_mm=depth,
               hand_dia_mm=round(2 * r, 1))
    bad += [{"part": names[p], "what": "hand", "short_by_mm": round(depth - z, 2), "at_mm": _at(at)}
            for p, (z, at) in above.items() if depth - z > SLACK]
    if not bad:
        way, how = around.way_in(r, depth, SLACK, outside)
        if not way:
            bad = [{"part": names[p], "what": "the way in", "at_mm": _at(h[1])} for p, h in how.items()]
    out["ok"] = not bad
    if bad:
        out["blocked_by"] = sorted(bad, key=lambda b: -b.get("short_by_mm", 0.0))[:6]
    return out
