"""B-H curves of soft magnetic steels, and the checks a curve must pass before a solve uses it.

Pure Python. A curve is a list of (H in A/m, B in tesla), linear between points. Past the last
point B rises as mu0*H, the slope every saturated iron ends up with.
"""
from __future__ import annotations

import functools
import math

MU_0 = 4.0e-7 * math.pi

# DC magnetisation curves, as published.
STEELS = {
    "ss400": {
        "source": "structural steel of TEAM Workshop problem 20, as tabulated in Ansys verification "
                  "case VM233 (PyMAPDL, MIT). The table starts at 0.7 T; below that B is taken "
                  "proportional to H",
        "points": [(355, .7), (405, .8), (470, .9), (555, 1.0), (673, 1.1), (836, 1.2), (1065, 1.3),
                   (1220, 1.35), (1420, 1.4), (1720, 1.45), (2130, 1.5), (2670, 1.55), (3480, 1.6),
                   (4500, 1.65), (5950, 1.70), (7650, 1.75), (10100, 1.8), (13000, 1.85), (15900, 1.9),
                   (21100, 1.95), (26300, 2.0), (32900, 2.05), (42700, 2.1), (61700, 2.15), (84300, 2.2),
                   (110000, 2.25), (135000, 2.3), (200000, 2.41), (400000, 2.69), (800000, 3.22)]},
    "m400-50a": {
        "source": "non-oriented electrical steel EN 10106 M400-50A, material data of pyleecan 1.4.2 "
                  "(Apache-2.0)",
        "points": [(100, .5), (150, .7), (180, .8), (200, .9), (250, 1.0), (300, 1.05), (350, 1.1),
                   (450, 1.15), (550, 1.2), (650, 1.225), (750, 1.25), (850, 1.275), (950, 1.3),
                   (1100, 1.325), (1250, 1.35), (1400, 1.375), (1550, 1.4), (1700, 1.425), (1900, 1.45),
                   (2150, 1.475), (2450, 1.5), (2750, 1.525), (3150, 1.55), (3600, 1.575), (4100, 1.6),
                   (4700, 1.625), (5250, 1.65), (6000, 1.675), (6700, 1.7), (7500, 1.725), (8650, 1.75),
                   (9500, 1.775), (10750, 1.8), (14500, 1.85), (19500, 1.9), (25000, 1.95), (33000, 2.0),
                   (44000, 2.05), (57000, 2.1), (74000, 2.15), (96000, 2.2), (130000, 2.25), (170000, 2.3)]},
    "m19": {
        "source": "non-oriented electrical steel AISI M-19, material data of pyleecan 1.4.2 (Apache-2.0)",
        "points": [(15.12, .05), (22.72, .1), (27.84, .15), (31.87, .2), (35.37, .25), (38.60, .3),
                   (41.74, .35), (44.87, .4), (48.09, .45), (51.44, .5), (54.98, .55), (58.75, .6),
                   (62.82, .65), (67.25, .7), (72.08, .75), (77.42, .8), (83.35, .85), (90.00, .9),
                   (97.54, .95), (106.2, 1.0), (116.3, 1.05), (128.5, 1.1), (143.8, 1.15), (163.8, 1.2),
                   (191.9, 1.25), (234.8, 1.3), (306.5, 1.35), (435.3, 1.4), (674.9, 1.45), (1108.3, 1.5),
                   (1813.1, 1.55), (2801.2, 1.6), (4053.7, 1.65), (5591.1, 1.7), (7448.3, 1.75),
                   (9708.8, 1.8), (12486.9, 1.85), (16041.5, 1.9), (21249.4, 1.95), (31313.5, 2.0),
                   (53589.4, 2.05), (88477.5, 2.1), (124329, 2.15), (159969, 2.2), (197752, 2.25),
                   (234025, 2.3)]},
}


def check(points) -> list:
    """The curve as [(H, B)] from (0, 0) up, or ValueError saying what is wrong with it."""
    try:
        pts = [(float(h), float(b)) for h, b in points]
    except (TypeError, ValueError):
        raise ValueError("bh is a list of [H in A/m, B in tesla] pairs") from None
    if not all(math.isfinite(v) for p in pts for v in p):
        raise ValueError("bh: every value must be a finite number")
    if pts and pts[0] != (0.0, 0.0):
        if pts[0][0] <= 0 or pts[0][1] <= 0:
            raise ValueError("bh: the first point is [0, 0] or has H and B above 0; a remanence belongs "
                             "to a magnet, not to this curve")
        pts.insert(0, (0.0, 0.0))
    if len(pts) < 3:
        raise ValueError("bh: give at least two points besides [0, 0], or use mu_r for a linear material")
    for (h0, b0), (h1, b1) in zip(pts, pts[1:]):
        if h1 <= h0 or b1 <= b0:
            raise ValueError(f"bh: H and B must both rise from point to point; [{h1:g}, {b1:g}] does not after [{h0:g}, {b0:g}]")
        if (b1 - b0) < 0.98 * MU_0 * (h1 - h0):
            raise ValueError(f"bh: between H = {h0:g} and {h1:g} A/m B rises more slowly than in air (mu0), which no "
                             "material does; are the pairs [H in A/m, B in T]?")
    h, b = max(pts[1:], key=lambda p: p[1] / p[0])
    if b / h > 1.2e6 * MU_0:
        raise ValueError(f"bh: {b:g} T at {h:g} A/m is a relative permeability of {b / h / MU_0:.2g}, more than any material "
                         "reaches (about 1e6). H is in A/m: multiply by 1000 if the table is in kA/m, by 79.6 if in oersted")
    if any(b > 1.5 and h < 20 for h, b in pts):
        raise ValueError("bh: no steel carries 1.5 T at under 20 A/m. H is in A/m: multiply by 1000 if the table is in kA/m, "
                         "by 79.6 if in oersted")
    if max(b for _h, b in pts) > 5.0:
        raise ValueError("bh: B above 5 T; are the pairs [H in A/m, B in tesla]?")
    return pts


def doubts(points) -> str:
    """What looks like the wrong unit in a curve that is just possible, or ""."""
    h, b = max(points[1:], key=lambda p: p[1] / p[0])
    if b / h > 2e5 * MU_0:
        return (f"its B-H table has {b:g} T at {h:g} A/m, a relative permeability of {b / h / MU_0:.2g}, which only special "
                "nickel or amorphous alloys reach; is H in A/m and not kA/m?")
    if any(b > 1.8 and h < 300 for h, b in points):
        return "its B-H table passes 1.8 T below 300 A/m, where steels need thousands; is H in A/m and not kA/m?"
    return ""


def curve(spec):
    """(points, source) for a steel name or a table."""
    if isinstance(spec, str):
        steel = STEELS.get(spec.strip().lower())
        if steel is None:
            raise ValueError(f"no B-H curve for {spec!r}; there are {', '.join(sorted(STEELS))}. Otherwise give "
                             "bh as [[H in A/m, B in T], ...] or a constant mu_r")
        return check(steel["points"]), steel["source"]
    return check(spec), "table given by the caller"


# grain-oriented steel along its rolling direction: 1.85 T at 800 A/m (M100-23P5), and a mu_r of up to 6e4 below that
ORIENTED_T, ORIENTED_MU = 1.85, (1840.0, 6e4)
_FALLEN = 3.0        # a linear mu_r this many times what the best steel has left is no answer


@functools.lru_cache(maxsize=256)
def saturation_t(mu_r: float) -> float:
    """The flux density (T) above which no steel here keeps a third of ``mu_r``: about 1.45 T for 5000,
    1.65 for 1000, 2.1 for 100. inf when mu_r is one that saturated steel still has."""
    curves = [check(s["points"]) for s in STEELS.values()]
    for step in range(120, 231):
        b = step / 100.0
        if mu_r > _FALLEN * max(b / (MU_0 * h_of_b(c, b)) for c in curves):
            return b
    return math.inf


def oriented(mu_r: float, b: float) -> bool:
    """Whether grain-oriented steel, and no other, can have this ``mu_r`` at ``b`` tesla."""
    return b <= ORIENTED_T and ORIENTED_MU[0] <= mu_r <= ORIENTED_MU[1]


def steel_mu_r(b: float) -> tuple:
    """(lowest, highest) relative permeability of the steels here at ``b`` tesla."""
    mu = [b / (MU_0 * h_of_b(check(s["points"]), b)) for s in STEELS.values()]
    return min(mu), max(mu)


def h_of_b(points, b: float) -> float:
    """H (A/m) at flux density ``b`` (T): the inverse of the curve the solver uses."""
    for (h0, b0), (h1, b1) in zip(points, points[1:]):
        if b <= b1:
            return h0 + (h1 - h0) * (b - b0) / (b1 - b0)
    h, last = points[-1]
    return h + (b - last) / MU_0


def b_of_h(points, h: float) -> float:
    """B (T) at field ``h`` (A/m)."""
    for (h0, b0), (h1, b1) in zip(points, points[1:]):
        if h <= h1:
            return b0 + (b1 - b0) * (h - h0) / (h1 - h0)
    last, b = points[-1]
    return b + MU_0 * (h - last)
