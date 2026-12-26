"""Does a linear finite-element answer hold? The checks behind the ``trust`` block of the fem_* tools.

CalculiX solves what it is given: steel at five times its yield, a column whose Euler stress no
steel carries, a strip bent by fifty times its thickness. Each comes back as a converged number. The
functions here say when such a number is outside linear theory, from plain arrays: ``xyz`` (n, 3) in
mm, ``tets`` (m, 4 or 10) of node indices (corners first), ``stress`` (n, 6) in MPa as xx yy zz xy
xz yz, ``move`` (n, 3) in mm. A check returns the reason as text, or None.

Yield is not compared with the peak alone. The peak of a model with a fixed face, a point load or a
sharp inner corner is singular: it grows with every refinement and passes any yield. As in ASME
VIII-2 part 5, the stress at the hot spot is split into the part that is linear over the section
(membrane and bending, what the section has to carry) and the local rest. The first past yield means
that the section yields; the second alone is contained by the elastic material around it.
"""
from __future__ import annotations

import math

import numpy as np

from . import plausibility
from .material_trust import (  # noqa: F401 - the checks of a card, beside those of a field
    GLASS_CRUSH_TO_TENSILE, SOFT_STRAIN, _metal, _pressed, _says, brittle, card_doubts, check_card, curve_doubts,
    given_doubts, named_card, strength, stress_doubt, uncrushed, unheld)

YIELDED_SHARE = 0.10        # of the volume past yield is no local peak (a cantilever at 1.7 x yield)
ONE_NODE = 60               # tets, at most, around one node
LARGE_ROTATION = 0.15       # rad: a cantilever bent by a tenth of its length
LOCKED_SHARE = 0.05         # of the strain energy: the error of the deflection
ONE_G = (9.8, 9.80665, 9.81, 9800.0, 9806.65, 9810.0)     # 1 g written in m/s2 or mm/s2
ULTRA_G = 1e5               # past a gun launch, 2e4
MAX_G = 2e6                 # an analytical ultracentrifuge makes 1e6 g, a gun launch 2e4
SHANK_MPA = 2000.0          # above any bolt steel (class 14.9 proves at 1300)
# where the last of it is liquid: a brass of 30 % zinc at 955, of 5 % (gilding) at 1070, and copper with nickel in it under nickel
MELTS_C = (("steel", 1540.0), ("alu", 660.0), ("titanium", 1670.0), ("gilding", 1070.0), ("c21000", 1070.0), ("red brass", 1030.0), ("c23000", 1030.0),
           ("low brass", 1000.0), ("c24000", 1000.0),
           ("brass", 955.0), ("bronze", 1085.0), ("nickel silver", 1110.0), ("nickel", 1455.0), ("copper", 1085.0))


# --- the inputs ------------------------------------------------------------------

def gravity_doubt(g):
    """Why ``g``, a load in multiples of standard gravity, is a slip."""
    if any(abs(g - v) < 1e-9 * v for v in ONE_G):
        return (f"gravity of {g:g} g: the length of direction counts in g, and {g:g} is 1 g in "
                f"{'m/s2' if g < 100 else 'mm/s2'}. For the part's own weight give [0, 0, -1]")
    if g > MAX_G:
        return f"gravity of {g:.3g} g is not physical: the fastest centrifuges make 1e6 g. direction counts in g, not mm/s2"
    if g > ULTRA_G and any(abs(g - round(g / n) * n) <= 0.6 for n in (980.0, 980.665, 981.0)):
        return (f"gravity of {g:.7g} g reads as {g / 9806.65:.4g} g in mm/s2: direction counts in g. Only an ultracentrifuge makes that "
                "many; if this is one, give a figure that is no round number of g in mm/s2")
    return None


def gravity_unsure(g):
    """Why nobody can say whether a ``g`` that ``gravity_doubt`` lets pass is meant."""
    if g <= ULTRA_G and g > 1.5e4 and any(abs(g - round(g / n) * n) <= 0.6 for n in (9800.0, 9806.65, 9810.0)):
        return (f"gravity of {g:.7g} g is what a gun launch or a laboratory centrifuge makes, and it reads as {g / 9806.65:.3g} g in mm/s2. "
                "direction counts in g: check which is meant")
    if g <= ULTRA_G or gravity_doubt(g):
        return None
    return (f"gravity of {g:.7g} g is what only an ultracentrifuge makes, and in mm/s2 it is a load of {g / 9806.65:.4g} g. direction counts in g: "
            "check which is meant")


def heat_doubts(kelvins):
    """Why these temperatures, a field or one a load gives, are of no solid part."""
    k = np.asarray(kelvins, float)
    return [w for w in (plausibility.outside("temperature_c", float(k.max()) - 273.15, "the temperature"),
                        plausibility.outside("temperature_c", float(k.min()) - 273.15, "the temperature")) if w][:1]


def too_hot(name, hottest_c, limit=None):
    """Why the material is not what its card says when it is this hot: it has melted, or the strength
    ``limit`` (``strength``'s) is the library's, of the cold material."""
    from . import materials
    melts = _metal(name, MELTS_C)
    if melts and hottest_c > melts[1]:
        return f"{name} reaches {hottest_c:.4g} C and melts at {melts[1]:g} C: lower the heat, or check its unit (W, or W/m2 of face)"
    card = named_card(name)
    good = card and materials.numeric(card, "service_temp_c")
    if good and limit and hottest_c > good and limit["limit_mpa"] in (materials.numeric(card, "yield_mpa"), materials.numeric(card, "uts_mpa")):
        return (f"{name} reaches {hottest_c:.4g} C and keeps its strength up to {good:g} C: the {limit['limit_mpa']:.4g} MPa this stress "
                "is held against is the cold one's. Give the material the yield_strength and YoungsModulus it has at that temperature")
    return None


def pressure_doubt(mpa, name):
    """Why no part carries this load per area on its face."""
    return plausibility.outside("pressure_mpa", abs(mpa), name)


# --- the stress --------------------------------------------------------------------

def _tensor(s):
    return s[..., [[0, 3, 4], [3, 1, 5], [4, 5, 2]]]


def measure(s, kind="yield"):
    """What is compared with the strength: von Mises, or for a brittle material the largest tension, and for its
    'crushing' the largest compression over the smallest: even pressure from all sides breaks nothing."""
    if kind in ("crushing", "uncrushed"):
        low = np.linalg.eigvalsh(_tensor(s))
        return np.maximum(np.minimum(low[..., -1], 0.0) - low[..., 0], 0.0)
    if kind == "ultimate":
        return np.maximum(np.linalg.eigvalsh(_tensor(s))[..., -1], 0.0)
    a, b, c, d, e, f = np.moveaxis(s, -1, 0)
    return np.sqrt(0.5 * ((a - b) ** 2 + (b - c) ** 2 + (c - a) ** 2) + 3.0 * (d * d + e * e + f * f))


def volumes(xyz, tets):
    q = xyz[tets[:, :4]]
    return np.abs(np.linalg.det(q[:, 1:] - q[:, :1])) / 6.0


def _split(tets):
    """Each 10-node tet as eight 4-node ones, so that a cut sees the stress at the mid nodes too."""
    return tets if tets.shape[1] == 4 else tets[:, [
        [0, 4, 6, 7], [4, 1, 5, 8], [6, 5, 2, 9], [7, 8, 9, 3], [4, 9, 5, 6], [4, 9, 6, 7], [4, 9, 7, 8], [4, 9, 8, 5]]].reshape(-1, 4)


def _cut(xyz, tets, s, p, n):
    """The section of the mesh by the plane through p normal to n: triangles' corners (k, 3, 3),
    stress there (k, 3, 6), and for each corner the mesh edge it lies on."""
    d = (xyz - p) @ n
    d = np.where(d == 0.0, 1e-300, d)
    below = (d[tets[:, :4]] < 0).sum(axis=1)
    c = tets[(below > 0) & (below < 4)]
    c = _split(c) if len(c) < 1500 else c[:, :4]         # a cut through that many resolves the stress without the mid nodes
    k = (d[c] < 0).sum(axis=1)
    tris = []
    for below, ways in ((1, (((0, 1), (0, 2), (0, 3)),)), (3, (((3, 0), (3, 1), (3, 2)),)),
                        (2, (((0, 2), (0, 3), (1, 3)), ((0, 2), (1, 3), (1, 2))))):
        hit = c[k == below]
        hit = np.take_along_axis(hit, np.argsort(d[hit], axis=1), axis=1)
        tris += [np.stack([hit[:, list(e)] for e in way], axis=1) for way in ways]
    edges = np.sort(np.concatenate(tris), axis=2)
    a, b = edges[..., 0], edges[..., 1]
    w = (d[a] / (d[a] - d[b]))[..., None]
    return xyz[a] + w * (xyz[b] - xyz[a]), s[a] + w * (s[b] - s[a]), a * len(xyz) + b


def _joined(keys, start):
    """Which triangles hang together with ``start`` through shared corners."""
    _, keys = np.unique(keys, return_inverse=True)
    keys = keys.reshape(-1, 3)
    on = np.zeros(keys.max() + 1, bool)
    on[keys[start]] = True
    while True:
        tri = on[keys].any(axis=1)
        before = on.sum()
        on[keys[tri]] = True
        if on.sum() == before:
            return tri


def _section_fit(xyz, tets, s, at, p, n, way, arms, whole):
    """(thickness, stress): of the wall that the plane through ``p`` normal to ``n`` cuts, and the linear part
    there of the stress at the point ``at``, moved onto the plane along the stress ``way``, so that it keeps its
    depth. None if the plane misses. ``arms`` go from it to the corners of the elements around it. With ``whole``
    the tets are the whole part, so that what lies across a hole shows."""
    q, v, keys = _cut(xyz, tets, s, p, n)
    if not len(q):
        return None
    part = _joined(keys, int(np.linalg.norm(q.mean(axis=1) - p, axis=1).argmin()))
    area = 0.5 * np.linalg.norm(np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]), axis=1)
    q, v, part, area = q[area > 0], v[area > 0], part[area > 0], area[area > 0]
    if not part.any():
        return None
    u = np.linalg.svd(n[None])[2][1:]                    # two axes in the plane
    # the middles of a triangle's sides integrate a quadratic exactly
    pts = 0.5 * (q + np.roll(q, 1, axis=1)) @ u.T - u @ (at - (at - p) @ n / (way @ n) * way)
    val, w = 0.5 * (v + np.roll(v, 1, axis=1)).reshape(-1, 6), np.repeat(area / 3.0, 3)
    far, pts, own = np.linalg.norm(pts, axis=2).min(axis=1), pts.reshape(-1, 2), np.repeat(part, 3)
    far[~part] = np.inf
    # from the node outward until the piece is wider than thick: a floor is in bending, whatever walls it stands on
    reach, grown = max(1.5 * np.linalg.norm(arms @ u.T, axis=1).max(), 1.01 * far.min()), 0.0
    while reach > 1.01 * grown:
        grown, near = reach, np.repeat(far <= reach, 3)
        share = w[near] / w[near].sum()
        mid = share @ pts[near]
        spread, axes = np.linalg.eigh(((pts[near] - mid).T * share) @ (pts[near] - mid))
        thick = math.sqrt(12.0 * max(spread[0], 0.0))
        reach = max(reach, 2.0 * thick)
    pts, middle = pts @ axes, float(mid @ axes[:, 0])
    wall = np.abs(pts[:, 0]) <= 1.25 * thick             # it carries by itself
    own &= wall

    def fit(keep):
        root = np.sqrt(w[keep])[:, None]
        got, _, rank, _ = np.linalg.lstsq(np.column_stack([np.ones(len(root)), pts[keep]]) * root, val[keep] * root, rcond=None)
        return got if rank == 3 else np.stack([share @ val[near]] + 2 * [np.zeros(6)])           # too few points: their mean

    def pulled(x):
        return way @ _tensor(x) @ way
    # the pull of a notch's edge is taken up by four thicknesses beside it, the bending of a floor by two
    pull, bend = (fit(own & (np.abs(pts[:, 1]) <= wide * thick)) for wide in (4.0, 2.0))
    if whole:
        # beside a hole the wall across it is pulled too, and the peak evens out over both sides: it is held to what they
        # carry together, or the far half of this one, whose own bending is no peak
        y = pts[:, 1] * (np.sign(pts[own, 1].sum()) or 1.0)
        low, high, over = y[own].min(), y[own].max(), wall & np.repeat(~part, 3)
        over &= y < low
        if over.any() and low - y[over].max() <= 4.0 * (high - low) and (
                pulled(w[over] @ val[over]) / w[over].sum() / (pulled(w[own] @ val[own]) / w[own].sum()) > 0.5):
            size = lambda f: abs(pulled(f[0] + middle * f[1]))  # noqa: E731
            pull = min(pull, max(fit(wall), fit(own & (y > 0.5 * (low + high))), key=size), key=size)
    return thick, pull[0] + middle * (pull[1] - bend[1])


def _nominal_at(xyz, tets, s, at, kind, whole):
    """(membrane and bending stress of the wall at the node ``at``, the next nodes either way along the stress)."""
    around = tets[(tets == at).any(axis=1)]
    q, ids = xyz[around[:, :4]], np.unique(around[:, :4])
    way = np.linalg.eigh(_tensor(s[np.unique(around)].mean(axis=0)))
    way = way[1][:, np.argsort(-np.abs(way[0]))].T
    c, d = math.cos(math.radians(20.0)), math.sin(math.radians(20.0))
    normals = [way[0]] + [c * way[0] + sign * d * way[i] for i in (1, 2) for sign in (1, -1)]
    p, arms = 0.5 * (xyz[at] + q.mean(axis=(0, 1))), (q - xyz[at]).reshape(-1, 3)
    out, reach, some = [], math.inf if whole else 6.0 * np.linalg.norm(arms, axis=1).max(), 0
    while some < len(tets) and not (out and max(t for t, _ in out) * 5.0 <= reach):
        reach = max(reach, *(8.0 * t for t, _ in out)) if out else reach
        close = tets[(np.linalg.norm(xyz - xyz[at], axis=1) <= reach)[tets[:, :4]].any(axis=1)]
        some = len(close)
        has, new = np.flatnonzero(np.bincount(close.ravel())), np.zeros(len(xyz), int)
        new[has] = np.arange(len(has))
        near = xyz[has], new[close], s[has]
        out = [x for x in (_section_fit(*near, xyz[at], p, n, way[0], arms, whole) for n in normals) if x]
    along, val = (xyz[ids] - xyz[at]) @ way[0], measure(s[ids], kind)
    beside = [ids[on][val[on].argmax()] for on in (sign * along > 0.5 * np.linalg.norm(xyz[ids] - xyz[at], axis=1) for sign in (1, -1))
              if on.any()]
    got = sorted(float(measure(x, kind)) for _, x in out)
    return got[min(1, len(got) - 1)] if got else 0.0, beside


def nominal(xyz, tets, s, at, kind="yield", whole=False):
    """The membrane and bending stress of the wall at the node ``at``, across the stress that is largest there: the
    highest of the sections at the node and at the next ones along the stress, since at a sharp corner between a thick
    and a thin wall the stress runs askew. Of sections tilted by 20 degrees either way it is the lowest but one: one
    that leans into a corner cuts off a wedge that holds the singular peak alone, another runs into the thick wall.
    ``whole`` looks at the whole section and not only near the node: slower, and lower beside a hole."""
    here, beside = _nominal_at(xyz, tets, s, at, kind, whole)
    return max([here] + [_nominal_at(xyz, tets, s, i, kind, whole)[0] for i in beside])


def hot_spots(xyz, tets, value, count=20):
    """Node indices of the highest values, no two within 6 % of the part's size."""
    ids = np.unique(tets)
    gap = 0.06 * np.linalg.norm(np.ptp(xyz[ids], axis=0))
    ids, out = ids[np.argsort(-value[ids], kind="stable")], []
    while len(ids) and len(out) < count:
        out.append(int(ids[0]))
        ids = ids[np.linalg.norm(xyz[ids] - xyz[ids[0]], axis=1) > gap]
    return out


def carried(xyz, tets, s, kind="yield", over=0.0, count=20):
    """(the highest membrane and bending stress of the part, its node): of the ``count`` highest peaks past ``over``,
    the highest found until one is past twice that; (0, None) if none is."""
    value, worst, where = measure(s, kind), 0.0, None
    for i in hot_spots(xyz, tets, np.where(value > over, value, 0.0), count):
        if value[i] <= over or worst > 2.0 * over > 0.0:
            break
        got = nominal(xyz, tets, s, i, kind)
        if got > max(over, worst) and kind not in ("ultimate", "crushing", "uncrushed"):         # what is brittle evens nothing out
            got = nominal(xyz, tets, s, i, kind, whole=True)
        if got > worst:
            worst, where = got, i
    return worst, where


def _at(q):
    return "(" + ", ".join(f"{v:.4g}" for v in q) + ")"


def past_strength(xyz, tets, s, limit):
    """(reason to distrust, plain warning) of a linear stress in one material, either None.
    ``limit`` is ``strength``'s."""
    sy, kind, says = limit["limit_mpa"], limit["kind"], _says(limit)
    value = measure(s, kind)
    ids = np.unique(tets)
    top = ids[int(value[ids].argmax())]
    if value[top] <= sy:
        return None, None
    worst, where = carried(xyz, tets, s, kind, sy)
    v = volumes(xyz, tets)
    share = float(v[value[tets[:, :4]].mean(axis=1) > sy].sum() / v.sum())
    if worst <= sy and share <= YIELDED_SHARE:
        return None, (f"Local yielding: the peak of {value[top]:.4g} MPa at {_at(xyz[top])} is over the strength "
                      f"({says}), but the section there carries {worst:.4g} MPa (membrane + bending), so it stays local. "
                      "The real peak is lower; it matters for fatigue" + (
                          ", and a brittle part cracks there if the corner is as sharp as in the model" if kind == "ultimate" else ""))
    what = (f"the section at {_at(xyz[where])} carries {worst:.4g} MPa (membrane + bending, without the local peak)"
            if worst > sy else f"{share:.0%} of the part is over it")
    like = {"rupture": "ultimate", "uncrushed": "crushing"}.get(kind, kind)
    then = {"yield": "it deforms plastically and a linear stress and deflection do not hold. Lower the load or thicken the "
                     "part; to follow the plasticity use fem_set_nonlinear_material (plastic_collapse for a plain beam)",
            "ultimate": "it breaks, and a linear stress is only a sign of by how much. Lower the load or thicken the part",
            "crushing": "it is crushed. Lower the load or thicken the part",
            "strain": "the load, the modulus or a unit is wrong. Give the material its yield_strength for a real check",
            "stretch": "its stiffness has changed. Lower the load, or measure YoungsModulus at this stretch and solve with "
                       "large deflection"}[like]
    head = {"yield": "Past yield", "ultimate": "Past the ultimate strength", "crushing": "Past the compressive strength",
            "strain": "Not physical", "stretch": "Large strain"}[like]
    return f"{head}: {what} and {says}, so {then}", None


def past_crushing(xyz, tets, s, limit):
    """``past_strength`` of a brittle material where it is pressed."""
    uts = limit["limit_mpa"]
    why, local = past_strength(xyz, tets, s, _pressed(limit))
    if limit["crush_mpa"]:
        return why, local
    pressed = 0.0 if why else carried(xyz, tets, s, "crushing", uts, 3)[0]
    return why, None if pressed <= uts else (
        f"{limit['source']} is pressed with {pressed:.4g} MPa and only its tensile strength of {uts:.4g} MPa is known: hold this against "
        "its compressive one, or give the material its compressive_strength")


def past_strength_shaken(rms_mpa, limit):
    """(reason to distrust, plain warning) of a random von Mises stress, 1 sigma, either None. Shaking
    crosses 1 sigma a third of the time and 3 sigma hardly; the peak of a mesh can be a local one."""
    if 3.0 * rms_mpa <= limit["limit_mpa"]:
        return None, None
    if rms_mpa > limit["limit_mpa"]:
        return (f"Past elastic: the 1-sigma stress is {rms_mpa:.4g} MPa and {_says(limit)}. Modes are elastic, so the real part "
                "responds otherwise. Stiffen it, or lower the PSD"), None
    return None, f"3-sigma is {3.0 * rms_mpa:.4g} MPa and {_says(limit)}"


def inelastic_buckling(factor, applied_mpa, limit):
    """Why an elastic buckling factor does not hold: the stress it needs is past the transition
    slenderness, half of yield (Euler and Johnson meet there), or past any strength."""
    sy, kind, source = limit["limit_mpa"], limit["kind"], limit["source"]
    critical = abs(factor) * applied_mpa
    if kind == "yield":
        if critical <= 0.5 * sy:
            return None
        johnson = sy * (1.0 - sy / (4.0 * critical)) / applied_mpa
        return (f"Inelastic buckling: at {abs(factor):.4g} x this load the section would carry {critical:.4g} MPa, and "
                f"{source} yields at {sy:.4g} MPa. Elastic (Euler) buckling holds up to half of yield; here yield "
                f"governs. The part yields at {sy / applied_mpa:.4g} x the load and by the Johnson parabola fails at about "
                f"{johnson:.4g} x: use that, not the factor (beam_buckling does it for a straight column)")
    at = f"at {abs(factor):.4g} x this load the section would carry {critical:.4g} MPa"
    size = "size the part by stress (fem_solve study='static', or beam_buckling for a straight column)"
    if crush := limit.get("crush_mpa"):
        return None if critical <= 0.5 * crush else (
            f"Not elastic: {at} in compression and {source} is crushed at {crush:.4g} MPa. Elastic (Euler) buckling holds up to half of "
            f"that; past it the part is crushed as it buckles: {size}")
    if critical <= (0.5 * sy if kind == "rupture" else sy):
        return None
    if kind == "ultimate":
        return (f"{at[0].upper()}{at[1:]} in compression, over the {sy:.4g} MPa {source} breaks at in tension, and its compressive strength is not "
                "known, so whether it buckles or is crushed first is open. Give the material its compressive_strength (3 x the tensile "
                f"one for grey iron, 10 x for concrete), and {size}")
    return (f"Not elastic: {at} and {_says(limit)}"
            f", so it yields or is crushed before it buckles. Give the material its yield_strength, and {size}")


# --- the movement ------------------------------------------------------------------

def _gradient(xyz, tets, move):
    q, u = xyz[tets[:, :4]], move[tets[:, :4]]
    return np.linalg.solve(q[:, 1:] - q[:, :1], u[:, 1:] - u[:, :1]).transpose(0, 2, 1)       # du_i / dx_j


def _most(value, volume, share):
    """The highest ``value`` of the tets, leaving out a corner or a point load: the highest 1 % of the volume, but at most
    ``share`` of the value summed over the volume (or what one node has around it), so that a thin arm on a block that
    outweighs it a hundred times is not left out."""
    order = np.argsort(-value)
    value, volume = value[order], volume[order]
    last = max(ONE_NODE, np.searchsorted(np.cumsum(volume * value), share * (volume * value).sum()))
    return float(value[min(last, np.searchsorted(np.cumsum(volume), 0.01 * volume.sum()), len(value) - 1)])


def rotation(xyz, tets, move):
    """The largest rotation of the material, rad, by the linear solution."""
    g = _gradient(xyz, tets, move)
    w = g - g.transpose(0, 2, 1)
    return _most(np.sqrt(w[:, 0, 1] ** 2 + w[:, 0, 2] ** 2 + w[:, 1, 2] ** 2), volumes(xyz, tets), 0.01) / 2.0


def _through(xyz, tets, p, d):
    """How thick the part is along ``d`` at ``p``."""
    u = np.linalg.svd(d[None])[2][1:]
    q = xyz[tets[:, :4]] - p
    flat, along = q @ u.T, q @ d
    spans = []
    for face in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)):
        a, b, c = (flat[:, i] for i in face)
        m = np.stack([b - a, c - a], axis=2)
        det = m[:, 0, 0] * m[:, 1, 1] - m[:, 0, 1] * m[:, 1, 0]
        ok = np.abs(det) > 1e-12 * (np.abs(m).max(axis=(1, 2)) ** 2 + 1e-300)
        det = np.where(ok, det, 1.0)
        s = (-a[:, 0] * m[:, 1, 1] + a[:, 1] * m[:, 0, 1]) / det
        t = (-m[:, 0, 0] * a[:, 1] + m[:, 1, 0] * a[:, 0]) / det
        hit = ok & (s > -1e-6) & (t > -1e-6) & (s + t < 1 + 1e-6)
        z = along[:, face[0]] + s * (along[:, face[1]] - along[:, face[0]]) + t * (along[:, face[2]] - along[:, face[0]])
        spans.append(np.where(hit, z, np.nan))
    spans = np.array(spans)
    spans = spans[:, ~np.isnan(spans).all(axis=0)]
    if not spans.shape[1]:
        return math.inf
    parts = sorted(zip(np.nanmin(spans, axis=0), np.nanmax(spans, axis=0)))
    slack = 1e-6 * np.linalg.norm(np.ptp(xyz, axis=0))
    lo = hi = 0.0
    for _ in range(2):                                   # the run of tets that holds p
        for a, b in parts:
            if a <= hi + slack and b >= lo - slack:
                lo, hi = min(lo, a), max(hi, b)
    return hi - lo


def large_deflection(xyz, tets, move, supports=()):
    """Why a solve in the undeformed shape does not hold: the part turns too far, or it is a plate or
    beam held around the load that moves by over half its thickness and so stretches. ``supports``:
    [(node indices, held axes)]."""
    cure = ("Solve with large deflection: fem_solve(large_deflection=true), or fem_set_solver(tunables="
            "{'GeometricalNonlinearity': 'nonlinear'})")
    used = np.unique(tets)
    held = [i for ids, _axes in supports for i in ids]
    rel = move - (move[held].mean(axis=0) if held else 0.0)
    size = np.linalg.norm(rel, axis=1)
    top = used[int(size[used].argmax())]
    d = rel[top] / (size[top] or 1.0)
    turn = rotation(xyz, tets, move)
    if turn > LARGE_ROTATION:
        return (f"Large deflection: the part moves by {size[top]:.4g} mm and turns by {math.degrees(turn):.3g} degrees, and "
                "linear theory keeps the loads and stiffness of the undeformed shape (good to about 9 degrees, a cantilever "
                f"bent by a tenth of its length). {cure}")
    if not held or size[top] == 0.0:
        return None
    thick = _through(xyz, tets, xyz[top], d)
    if size[top] <= 0.5 * thick:
        return None
    u = np.linalg.svd(d[None])[2][1:]
    along, around = np.zeros(36, bool), np.zeros(36, bool)
    for ids, axes in supports:
        r = xyz[ids] - xyz[top]
        flat = r - np.outer(r @ d, d)
        far = np.linalg.norm(flat, axis=1)
        level = (far > thick) & (np.abs(r @ d) <= 1.5 * thick)     # beside the spot, not on legs under it
        way = flat[level] / far[level][:, None]
        slot = (np.degrees(np.arctan2(way @ u[1], way @ u[0])) // 10).astype(int) % 36
        around[slot] = True
        along[slot[(way[:, list(axes)] ** 2).sum(axis=1) > 0.5]] = True
    opposite = any(along[i] and along[[(i + 16 + k) % 36 for k in range(5)]].any() for i in range(36))
    gap = max((len(r) for r in "".join(" " if a else "x" for a in np.tile(around, 2)).split()), default=0)
    # Timoshenko, plates: the cubic term is 0.47 (w/t)^2 with clamped edges and 0.26 with edges free to draw in
    if opposite or size[top] > thick and around.any() and gap <= 9:
        return (f"Large deflection: the part is held on both sides of {_at(xyz[top])}, which moves by {size[top]:.4g} mm: "
                f"{size[top] / thick:.2g} x the {thick:.3g} mm thickness there. Past half of it a plate or beam stretches and "
                f"carries the load as a membrane, so the real one moves less than this linear answer. {cure}")
    return None


def _strain(xyz, tets, move, linear=True):
    """The strain (m, 3, 3) of each tet: the small one, as a linear solve has it, or Hencky's, which is zero for a
    part that only turns."""
    g = _gradient(xyz, tets, move)
    if linear:
        return 0.5 * (g + g.transpose(0, 2, 1))
    _u, stretch, v = np.linalg.svd(g + np.eye(3))
    return np.einsum("mki,mk,mkj->mij", v, np.log(np.maximum(stretch, 1e-12)), v)


def past_curve(xyz, tets, move, end, linear):
    """Why a plastic solve does not hold: more of the part than one corner is strained past the ``end`` of its yield
    curve, where the solver goes on at constant stress, or past what small strains (``linear``) allow."""
    e, v = _strain(xyz, tets, move, linear), volumes(xyz, tets)
    e = e - np.trace(e, axis1=1, axis2=2)[:, None, None] / 3.0 * np.eye(3)
    most = _most(np.sqrt(2.0 / 3.0 * (e ** 2).sum(axis=(1, 2))), v, 0.05)                 # the root of a notch strains a lot alone
    if most > end:
        return (f"Past the yield curve: the part is strained by more than {most:.0%} and the curve ends at a plastic strain of "
                f"{end:.3g}. The real part necks or breaks there: lower the load, or give the curve further")
    if linear and most > SOFT_STRAIN:
        return (f"Large strain: the part is strained by more than {most:.0%}, and a small-strain solve is good to about "
                "10 %. Set geometric_nonlinearity=true in fem_set_nonlinear_material")
    return None


def locking(xyz, tets, move, linear=True):
    """The share of the strain energy that linear tets get wrong (the Zienkiewicz-Zhu estimate: each
    tet's constant strain against the strain smoothed over the nodes); None for quadratic ones."""
    if tets.shape[1] != 4 or not np.abs(move).max() > 0:
        return None
    e, v = _strain(xyz, tets, move, linear).reshape(len(tets), 9), volumes(xyz, tets)
    total, weight = np.zeros((len(xyz), 9)), np.zeros(len(xyz))
    for i in range(4):
        np.add.at(total, tets[:, i], e * v[:, None])
        np.add.at(weight, tets[:, i], v)
    smooth = (total / np.maximum(weight, 1e-300)[:, None])[tets]

    def energy(f):                                       # of a field linear in each tet
        return float((v / 20.0 * ((f ** 2).sum(axis=(1, 2)) + (f.sum(axis=1) ** 2).sum(axis=1))).sum())
    off = energy(smooth - e[:, None])
    return off / max(energy(smooth) + off, 1e-300)


def locking_doubt(share, what="deflection"):
    if share is None or share <= LOCKED_SHARE:
        return None
    return (f"Linear tets (element_order '1st') shear-lock in bending: {share:.0%} of the strain energy is mesh error here, so "
            f"the {what} and stress can be 2 to 3 times off. Mesh again with element_order '2nd'")


def own_stress(xyz, tets, move, e_mpa, nu):
    """The stress (n, 6) of one linear elastic part from how it moved, averaged at each node over its own elements
    alone. The solver's own average is over both parts where two are bonded, and either's stress is lost in it."""
    grad = np.linalg.inv(xyz[tets[:, 1:4]] - xyz[tets[:, :1]]).transpose(0, 2, 1)
    grad = np.concatenate([-grad.sum(axis=1, keepdims=True), grad], axis=1)                    # of the four corner coordinates
    u = move[tets]
    by = np.broadcast_to(u[:, None, :4], (len(tets), 4, 4, 3)).copy()                          # du by them, at each corner
    if tets.shape[1] == 10:
        by *= (4.0 * np.eye(4) - 1.0)[:, :, None]
        for m, (i, j) in enumerate(((0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3)), 4):
            by[:, i, j] += 4.0 * u[:, m]
            by[:, j, i] += 4.0 * u[:, m]
    g = np.einsum("mcjk,mjl->mckl", by, grad)
    e = 0.5 * (g + g.swapaxes(2, 3))
    s = e_mpa / (1.0 + nu) * (e + nu / (1.0 - 2.0 * nu) * np.trace(e, axis1=2, axis2=3)[..., None, None] * np.eye(3))
    s = s[..., [0, 1, 2, 0, 0, 1], [0, 1, 2, 1, 2, 2]]
    if tets.shape[1] == 10:
        s = np.concatenate([s, 0.5 * (s[:, [0, 1, 0, 0, 1, 2]] + s[:, [1, 2, 2, 3, 3, 3]])], axis=1)
    total, count = np.zeros((len(xyz), 6)), np.zeros(len(xyz))
    np.add.at(total, tets, s)
    np.add.at(count, tets, 1.0)
    return total / np.maximum(count, 1.0)[:, None]


def _of_part(xyz, tets, s, shared, move, card):
    """The nodal stress ``s`` with the part's own on the nodes it shares with others: from the ``move`` of a
    linear elastic solve, else (None) the mean of the nodes beside them that are its own, or nothing."""
    e, nu = card["props"].get("youngs_mpa"), card["props"].get("poisson")
    s = s.copy()
    if move is not None and e and nu is not None and nu < 0.5:
        s[shared] = own_stress(xyz, tets, move, e, nu)[shared]
        return s
    own = ~shared[tets]
    near = (s[tets] * own[..., None]).sum(axis=1) / np.maximum(own.sum(axis=1), 1)[:, None]
    total, count = np.zeros_like(s), np.zeros(len(s))
    np.add.at(total, tets, (near * own.any(axis=1)[:, None])[:, None, :])
    np.add.at(count, tets, own.any(axis=1)[:, None])
    s[shared] = (total / np.maximum(count, 1)[:, None])[shared]
    return s


# --- the verdict --------------------------------------------------------------------

def by_material(deck):
    """{material name: element ids} of a deck as ccx_deck.read gives it."""
    out = {}
    for elset, name in deck["sections"].items():
        out.setdefault(name, []).extend(sorted(deck["elsets"].get(elset, ())))
    return out


def judge(kind, deck, fields, cards, supports=None, linear=True, held=True, inertia=False, heat=False,
          doubts=(), factors=(), modes=()):
    """({trusted, reasons, not_checked?, unsettled?}, plain warnings) of a finished CalculiX run. ``unsettled``: why
    a strength nobody gave decides; it is among the warnings too.

    ``deck`` is ccx_deck.read's, ``fields`` ccx_deck.read_frd's list of {name: (node ids, values)} in the
    order ccx wrote them; of a buckling run, first the static answer under the loads as applied. ``cards`` is
    {material: {props, name, plastic: the last strain of its yield curve}}, ``supports`` {name: held axes},
    ``linear`` whether the geometry is, ``held`` whether the supports hold the part fully, ``doubts`` what is wrong with the loads."""
    supports = supports or {}
    why, warnings, skipped, unsettled = list(doubts), [], [], None
    used = ("inertia",) * bool(inertia) + ("heat",) * bool(heat)
    for name, card in cards.items():
        others = [c["props"].get("youngs_mpa") or 0.0 for n, c in cards.items() if n != name]
        why += [f"{card['name']}: {w}" for w in card_doubts(card["props"], card["name"], used, others)]
    if heats := [f["NDTEMP"][1] for f in fields if "NDTEMP" in f]:
        why += heat_doubts([v for h in heats for v in (h.min(), h.max())])
    if not deck["solid"]:
        skipped.append("stress and deflection: the checks need a mesh of solid tets")
    elif any("DISP" in f for f in fields):
        more, warned, unknown, unsettled = _judge_fields(kind, deck, fields, cards, supports, linear, held, factors, modes)
        why, warnings, skipped = why + more, warnings + warned, skipped + unknown
    elif heats:
        hot = max(h.max() for h in heats) - 273.15
        why += [w for w in (too_hot(c["name"], hot) for c in cards.values()) if w]
    why = list(dict.fromkeys(why))
    return {"trusted": not why, "reasons": why, **({"not_checked": skipped} if skipped else {}),
            **({"unsettled": unsettled} if unsettled and not why else {})}, warnings


def _judge_fields(kind, deck, fields, cards, supports, linear, held, factors, modes):
    why, warnings, skipped, unsettled = [], [], [], None
    ids = np.array(sorted({n for e in deck["elems"].values() for n in e}))
    xyz = np.array([deck["nodes"][n] for n in ids.tolist()])
    place = {n: i for i, n in enumerate(ids.tolist())}
    tets = {i: [place[n] for n in e] for i, e in deck["elems"].items()}
    parts = {m: np.array([tets[i] for i in own]) for m, own in by_material(deck).items() if own}
    every = np.array(list(tets.values()))

    def field(block, name, width):
        out = np.zeros((len(ids), width))
        have, values = block[name]
        at = np.searchsorted(ids, have)
        ok = (at < len(ids)) & (ids[np.minimum(at, len(ids) - 1)] == have)
        out[at[ok]] = values[ok, :width]
        return out

    moves = [field(f, "DISP", 3) for f in fields if "DISP" in f]
    if kind == "frequency":                              # the elastic modes; rigid ones hold no strain
        top = max((m["frequency_hz"] for m in modes), default=0.0)
        moves = [u for u, m in zip(moves[-len(modes):], modes) if m["frequency_hz"] > 1e-3 * top][:1] if modes else []
    if kind == "static" or kind == "thermomech":
        moves = moves[-1:]
    if moves:
        small = linear or kind not in ("static", "thermomech")          # a mode shape has no size
        shares = [locking(xyz, t, u, small) or 0.0 for t in parts.values() for u in moves]
        why.append(locking_doubt(max(shares, default=0.0),
                                 {"frequency": "frequency", "buckling": "buckling load"}.get(kind, "deflection")))
    if kind == "frequency":
        return [w for w in why if w], warnings, skipped, unsettled

    if kind != "buckling" and linear and held:
        on = [(np.array([place[n] for n in deck["nsets"].get(name.upper(), ()) if n in place], dtype=int), axes)
              for name, axes in supports.items()]
        why.append(large_deflection(xyz, every, moves[-1], [(i, a) for i, a in on if len(i)]))
    stressed = [f for f in fields if "STRESS" in f]
    if not stressed:
        return [w for w in why if w], warnings, skipped, unsettled
    s = field(stressed[0 if kind == "buckling" else -1], "STRESS", 6)
    on = {name: np.isin(np.arange(len(ids)), own) for name, own in parts.items()}
    # a linear elastic step gives each part's own stress at a bonded face; heat, contact history and plasticity do not
    elastic = linear and kind in ("static", "buckling") and not any("NDTEMP" in f for f in fields) and not any(
        c.get("plastic") for c in cards.values())
    peak = measure(s).max()
    for name, own in parts.items():
        card = cards.get(name) or {"props": {}, "name": name}
        shared = on[name] & (sum(on.values()) > 1)
        if card.get("plastic"):
            why.append(past_curve(xyz, own, moves[-1], card["plastic"], linear) if kind != "buckling" else None)
            continue
        limit, real = strength(card["props"], card["name"]), not (name in cards and _stand_in(name, cards))
        if limit["kind"] in ("strain", "stretch") and real:
            skipped.append(f"yield: no yield_strength is known for {limit['source']}")
        t = s
        if shared.any():
            others = " and ".join(sorted({(cards.get(n) or {"name": n})["name"] for n in parts if n != name and (on[n] & shared).any()}))
            t = _of_part(xyz, own, s, shared, moves[0 if kind == "buckling" else -1] if elastic else None, card)
            top = measure(t[on[name]]).max()
            if not elastic and measure(s[shared]).max() > 0.5 * limit["limit_mpa"]:         # either half may be up to twice it
                skipped.append(f"the stress of {card['name']} at its interface with {others}: the solver's is an average over both")
            elif elastic and kind == "static" and top > 1.1 * peak:
                warnings.append(f"{card['name']} carries {top:.4g} MPa where it meets {others}: the results show an average over both "
                                f"there, and {peak:.4g} MPa as the highest")
        if kind == "buckling":
            if factors:
                applied = carried(xyz, own, t, count=12)[0]
                why.append(inelastic_buckling(factors[0], applied, limit))
                critical = abs(factors[0]) * applied
                if real and not why[-1] and critical > 0.5 * limit.get("soft_mpa", math.inf):
                    warnings.append(
                        f"it buckles as {card['name']} carries {critical:.4g} MPa, and no strength is known for {limit['source']}: if it yields "
                        f"under twice that, it fails before the factor says. Give the material its yield_strength")
                    unsettled = unsettled or warnings[-1]
            continue
        hot = [field(f, "NDTEMP", 1)[np.unique(own)].max() - 273.15 for f in fields if "NDTEMP" in f]
        why.append(too_hot(card["name"], max(hot), limit) if hot else None)
        checks = [past_strength(xyz, own, t, limit)]
        if limit["kind"] == "ultimate":
            checks.append(past_crushing(xyz, own, t, limit))
            if real and not any(doubt for doubt, _ in checks):
                unsettled = unsettled or uncrushed(
                    carried(xyz, own, t, "crushing", GLASS_CRUSH_TO_TENSILE * limit["limit_mpa"], 5)[0], limit)
        elif limit["kind"] == "strain" and card["props"].get("ucs_mpa"):                       # concrete, by its class
            checks.append(past_strength(xyz, own, t, {**limit, "kind": "crushing", "limit_mpa": card["props"]["ucs_mpa"]}))
        if real and not any(doubt for doubt, _ in checks) and measure(t[on[name]]).max() > limit.get("soft_mpa", math.inf):
            checks.append((None, unheld(carried(xyz, own, t, over=limit["soft_mpa"], count=5)[0], limit)))
            unsettled = unsettled or checks[-1][1]
        why += [doubt for doubt, _ in checks]
        warnings += [local for _, local in checks if local]
    return [w for w in why if w], warnings, skipped, unsettled


def _stand_in(name, cards):
    """Whether this material only stands for something rigid beside real ones."""
    e = cards[name]["props"].get("youngs_mpa") or 0.0
    return bool(plausibility.outside("youngs_mpa", e)) and len(cards) > 1
