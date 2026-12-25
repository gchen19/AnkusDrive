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

# Elastic strain no known solid of that stiffness carries over a section: metallic glass and drawn
# wire reach 2 %, plastics under 10 %. Rubber stretches further than its modulus holds: at 20 % it is 16 % softer.
STIFF_MPA, STIFF_STRAIN, SOFT_STRAIN = 40000.0, 0.02, 0.10
RUBBER_MPA, RUBBER_STRAIN = 100.0, 0.20
YIELDED_SHARE = 0.10        # of the volume past yield is no local peak (a cantilever at 1.7 x yield)
LARGE_ROTATION = 0.15       # rad: a cantilever bent by a tenth of its length
LOCKED_SHARE = 0.05         # of the strain energy: the error of the deflection
ONE_G = (9.8, 9.80665, 9.81, 9800.0, 9806.65, 9810.0)     # 1 g written in m/s2 or mm/s2
MAX_G = 1e5                 # a gun launch is 2e4 g
SHANK_MPA = 2000.0          # above any bolt steel (class 14.9 proves at 1300)
# what a name says of a metal: MPa and kg/m3
_FAMILY = (("steel", 210000.0, 7850.0), ("alu", 70000.0, 2700.0), ("titanium", 114000.0, 4430.0))
MELTS_C = (("steel", 1540.0), ("alu", 660.0), ("titanium", 1670.0), ("copper", 1085.0), ("brass", 940.0))
# a name with one of these is of another solid than the metal in it: alumina, titanium carbide
_COMPOUND = ("alumina", "aluminide", "oxide", "nitride", "carbide", "boride", "silicate", "filled", "foam")
# names of a metal and not of a grade: steel yields anywhere from 200 to 2000 MPa
_ONLY_A_METAL = {"steel", "carbonsteel", "aluminum", "aluminium", "copper", "coppergeneric", "cu", "brass", "cartridgebrass"}


# --- the inputs ------------------------------------------------------------------

def named_card(name):
    """The card of the material this name is of, or None."""
    from . import materials
    try:
        return materials.get(str(name))
    except KeyError:
        return None


def _metal(name, table):
    """The row of ``table`` for the metal this name holds, or None."""
    name = str(name).lower()
    return None if any(w in name for w in _COMPOUND) else next((row for row in table if row[0] in name), None)


def _named_doubts(props, name, used, stand_in):
    """Where the card is at odds with what it is called."""
    from . import materials
    e, rho = None if stand_in else props.get("youngs_mpa"), props.get("density_kg_m3")
    card = named_card(name)
    if card:
        known = {k: materials.numeric(card, k) for k in ("youngs_mpa", "density_kg_m3", "yield_mpa", "cte_per_k")}
        source = card["name"]
    else:
        source, *two = _metal(name, _FAMILY) or (None, None, None)
        known = dict(zip(("youngs_mpa", "density_kg_m3"), two))
        # steel wool and aluminium foam are neither as stiff nor as dense: only one of the two off is a slip
        if source and all(v and not 0.5 <= v / k <= 2 for v, k in zip((e, rho), two)):
            return []
    stiff = known.get("youngs_mpa")
    out = [plausibility.far_from("YoungsModulus", e, stiff, source, "MPa") and
           f"YoungsModulus = {e:.3g} MPa is not physical for {source}, which has {stiff:.3g} MPa: check the unit, or name the "
           "material it belongs to",
           plausibility.far_from("yield strength", props.get("yield_mpa"), known.get("yield_mpa"), source, "MPa")]
    return out + [plausibility.far_from("Density", rho, known.get("density_kg_m3"), source, "kg/m3")] * ("inertia" in used) + [
        plausibility.far_from("ThermalExpansionCoefficient", props.get("cte_per_k"), known.get("cte_per_k"), source, "1/K")] * (
        "heat" in used)


def check_poisson(nu, name="poisson", below=0.5000001):
    """Raise for a Poisson's ratio no isotropic solid has. A closed form takes 0.5 (rubber), a solver does not."""
    if nu is not None and not -1.0 < nu < below:
        raise ValueError(f"{name} = {nu:g} is not physical: an isotropic solid is between -1 and 0.5. "
                         "Steel is 0.3; for rubber give 0.49")


def _pair_doubts(e, rho, sy):
    """Why one solid cannot have these together, though each alone is in its band."""
    if not e:
        return []
    out = plausibility.solid("this material", e, rho or 0.0, sy)
    if rho and rho > 4000.0 and e < 1.0:             # tungsten-filled rubber is as dense, and over 1 MPa
        out.append(f"a modulus of {e:.3g} MPa with a density of {rho:.3g} kg/m3: something as dense as a metal is not as soft "
                   "as a gel. Check the unit: steel is 210000 MPa (210 GPa) and 7850 kg/m3")
    if sy and e >= STIFF_MPA and sy > 0.07 * e:      # glass fibre breaks at 5.6 %
        out.append(f"a yield strength of {sy:.3g} MPa is {sy / e:.0%} of the modulus: no metal passes 2 %. "
                   "Check the unit: mild steel yields at 250 MPa")
    if sy and sy < 1e-5 * e:                         # concrete in tension cracks at 6e-5, pure annealed lead yields at 3e-4
        out.append(f"a yield strength of {sy:.3g} MPa is {sy / e:.1g} of the modulus: every solid holds more. "
                   "Check the unit: mild steel yields at 250 MPa, not at 0.25")
    return out


def check_card(props):
    """Raise ``ValueError`` for a card value that means nothing at all. ``props`` holds numbers:
    youngs_mpa, poisson, yield_mpa, uts_mpa, density_kg_m3, ..., each optional."""
    e = props.get("youngs_mpa")
    low, high = plausibility.BANDS["youngs_mpa"][:2]
    if e is not None and not low <= e <= 1e3 * high:          # up to there it may stand for something rigid
        plausibility.require("youngs_mpa", e, "YoungsModulus")
    check_poisson(props.get("poisson"), "PoissonRatio", below=0.5)
    for key, name in (("yield_mpa", "yield strength"), ("uts_mpa", "ultimate strength")):
        plausibility.require("strength_mpa", props.get(key), name)


def card_doubts(props, name="", used=("inertia", "heat"), others=()):
    """Why this card cannot be a real material: its values out of their bands, or at odds with each
    other or with the material it is named after. ``used`` says what of the card the solve reads
    besides the stiffness; ``others`` are the moduli of the other parts."""
    e, rho = props.get("youngs_mpa"), props.get("density_kg_m3")
    out = []
    stand_in = bool(e) and any(1e-6 * e <= x <= 1e-2 * e and not plausibility.outside("youngs_mpa", x) for x in others)
    if not stand_in:
        out.append(plausibility.outside("youngs_mpa", e, "YoungsModulus"))
    if "inertia" in used:
        out.append(plausibility.outside("density_kg_m3", rho, "Density"))
    if "heat" in used:
        out += [plausibility.outside(k, props.get(k), n) for k, n in (
            ("conductivity_w_mk", "ThermalConductivity"), ("specific_heat_j_kgk", "SpecificHeat"),
            ("cte_per_k", "ThermalExpansionCoefficient"))]
    if any(out):
        return [w for w in out if w]
    out = _named_doubts(props, name, used, stand_in)
    if not any(out) and not stand_in:
        out += _pair_doubts(e, rho, props.get("yield_mpa"))
    return [w for w in out if w]


def curve_doubts(points, props, name=""):
    """Why a yield curve [[MPa, plastic strain], ...] cannot be that of the material it is put on."""
    e, first = props.get("youngs_mpa"), points[0][0]
    out = [plausibility.far_from("the first yield stress", first, strength(props, name)["limit_mpa"], str(name), "MPa")
           if strength(props, name)["kind"] == "yield" else None, *_pair_doubts(e, None, first)]
    if points[-1][1] > 2.0:                          # wire drawn through many dies
        out.append(f"a plastic strain of {points[-1][1]:.3g} at the end of the yield curve is not physical: no metal is stretched to "
                   "over 2 (200 %). Strains are fractions: 20 % is 0.2")
    return [w for w in out if w]


def strength(props, name=""):
    """What the stress in this material is held against: {limit_mpa, kind, source}. ``kind`` is
    'yield', 'ultimate' (no yield on the card: brittle, so tension decides), or with no strength at all
    'strain' (what no solid of that stiffness survives) or 'stretch' (where rubber stops being linear)."""
    from . import materials
    e, card, source = props.get("youngs_mpa") or 0.0, named_card(name) if name else None, str(name or "the material")
    known = card and materials.numeric(card, "youngs_mpa")
    if known and not known / 2 <= e <= 2 * known:       # the name is of something else
        card = None
    most, what = (STIFF_STRAIN, "strain") if e >= STIFF_MPA else (SOFT_STRAIN, "strain") if e >= RUBBER_MPA else (
        RUBBER_STRAIN, "stretch")
    strain = {"limit_mpa": most * e or math.inf, "kind": what, "source": source}
    for key, kind in (("yield_mpa", "yield"), ("uts_mpa", "ultimate")):
        given, known = props.get(key), materials.numeric(card, key) if card else None
        if given or known:
            if not given and "".join(filter(str.isalnum, source.lower())) in _ONLY_A_METAL:
                return {**strain, "source": f"{source} ({card['name']} would yield at {known:.4g} MPa)"}
            return {"limit_mpa": float(given or known), "kind": kind, "source": source}
    return strain


def _says(limit):
    """``strength``'s limit in words."""
    mpa, source = f"{limit['limit_mpa']:.4g} MPa", limit["source"]
    return {"yield": f"{source} yields at {mpa}", "ultimate": f"{source} breaks at {mpa} in tension",
            "strain": f"no solid of this stiffness carries more than {mpa} (no strength is known for {source})",
            "stretch": f"rubber is linear up to about {RUBBER_STRAIN:.0%} strain, here {mpa}"}[limit["kind"]]


_GIVEN = {"youngs_gpa": ("youngs_mpa", 1e3, "MPa"), "youngs_mpa": ("youngs_mpa", 1.0, "MPa"),
          "youngs_pa": ("youngs_mpa", 1e-6, "MPa"), "yield_mpa": ("strength_mpa", 1.0, "MPa"),
          "density_kg_m3": ("density_kg_m3", 1.0, "kg/m3")}


def size_doubts(**mm):
    """Why these lengths, None for one not given, are of no part."""
    return [w for w in (plausibility.outside("size_mm", v, k) for k, v in mm.items()) if w]


def given_doubts(material=None, names=None, **given):
    """The same questions for the closed-form tools: why the values given (youngs_gpa=..., yield_mpa=...,
    None for one that was not) are no real ones, or not those of the ``material`` named beside them.
    ``names`` renames an argument for the message."""
    from . import materials
    card, out, si = named_card(material) if material else None, [], {}
    for key, value in given.items():
        if value is None:
            continue
        band, scale, unit = _GIVEN[key]
        name = (names or {}).get(key, key)
        what = name if scale == 1.0 else f"{name} = {value:g}, that is E"
        known = card and materials.numeric(card, "youngs_mpa" if band == "youngs_mpa" else key)
        out.append(plausibility.outside(band, value * scale, what)
                   or plausibility.far_from(what, value * scale, known, str(material), unit))
        si[band] = value * scale
    return [w for w in out if w] or _pair_doubts(si.get("youngs_mpa"), si.get("density_kg_m3"), si.get("strength_mpa"))


def yield_strain(material, yield_mpa):
    """``yield_mpa`` over the modulus of ``material``, or None without a card for it."""
    from . import materials
    e = materials.numeric(named_card(material) or {}, "youngs_mpa")
    return yield_mpa / e if e else None


def stress_doubt(mpa, e_mpa, material=None, yield_mpa=None):
    """Why a closed form's elastic stress does not hold: past the strength of ``material``, or with none
    known past what any solid of that stiffness carries."""
    limit = strength({"youngs_mpa": e_mpa, "yield_mpa": yield_mpa}, material)
    if mpa <= limit["limit_mpa"]:
        return None
    return (f"a stress of {mpa:.4g} MPa, and {_says(limit)}: neither this stress nor the deflection holds. Lower the load or "
            "thicken the part" + ("; fem_set_nonlinear_material follows the plasticity" if limit["kind"] == "yield" else ""))


def gravity_doubt(g):
    """Why ``g``, a load in multiples of standard gravity, is a slip."""
    if any(abs(g - v) < 1e-9 * v for v in ONE_G):
        return (f"gravity of {g:g} g: the length of direction counts in g, and {g:g} is 1 g in "
                f"{'m/s2' if g < 100 else 'mm/s2'}. For the part's own weight give [0, 0, -1]")
    if g > MAX_G:
        return f"gravity of {g:.3g} g is not physical: a gun launch is 2e4 g. direction counts in g, not mm/s2"
    return None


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
    """What is compared with the strength: von Mises, or for a brittle material the largest tension."""
    if kind == "ultimate":
        return np.maximum(np.linalg.eigvalsh(_tensor(s))[..., -1], 0.0)
    a, b, c, d, e, f = np.moveaxis(s, -1, 0)
    return np.sqrt(0.5 * ((a - b) ** 2 + (b - c) ** 2 + (c - a) ** 2) + 3.0 * (d * d + e * e + f * f))


def volumes(xyz, tets):
    q = xyz[tets[:, :4]]
    return np.abs(np.linalg.det(q[:, 1:] - q[:, :1])) / 6.0


def _cut(xyz, tets, s, p, n):
    """The section of the mesh by the plane through p normal to n: triangles' corners (k, 3, 3),
    stress there (k, 3, 6), and for each corner the mesh edge it lies on."""
    d = (xyz - p) @ n
    d = np.where(d == 0.0, 1e-300, d)
    c = tets[:, :4]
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


def _section_fit(xyz, tets, s, at, p, n):
    """The linear part at ``at`` of the stress over the section through ``p`` normal to ``n``."""
    q, v, keys = _cut(xyz, tets, s, p, n)
    if not len(q):
        return s[at]
    mid = q.mean(axis=1)
    start = int(np.linalg.norm(mid - p, axis=1).argmin())
    part = _joined(keys, start)
    q, v = q[part], v[part]
    area = 0.5 * np.linalg.norm(np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]), axis=1)
    if not area.sum() > 0:
        return s[at]
    u = np.linalg.svd(n[None])[2][1:]                    # two axes in the plane
    # the middles of a triangle's sides integrate a quadratic exactly
    pts = 0.5 * (q + np.roll(q, 1, axis=1)) @ u.T
    val, w = 0.5 * (v + np.roll(v, 1, axis=1)), np.repeat(area / 3.0, 3)
    pts, val, own = pts.reshape(-1, 2), val.reshape(-1, 6), u @ xyz[at]

    centre = (w @ pts) / w.sum()
    spread = ((pts - centre).T * w) @ (pts - centre) / w.sum()
    thick = math.sqrt(12.0 * max(np.linalg.eigvalsh(spread)[0], 0.0))
    far = np.linalg.norm(pts - own, axis=1).reshape(-1, 3)
    reach = max(4.0 * thick, 2.0 * math.sqrt(area[int(far.min(axis=1).argmin())]))
    keep = np.repeat(far.min(axis=1) <= reach, 3)        # a plate wider than that carries by strips
    pts, val, w = pts[keep], val[keep], w[keep]

    root = np.sqrt(w)[:, None]
    a = np.column_stack([np.ones(len(pts)), pts - own])
    fit = np.linalg.lstsq(a * root, val * root, rcond=None)[0]
    return fit[0]


def nominal(xyz, tets, s, at, kind="yield"):
    """The membrane and bending stress of the section through the node ``at``, across the stress that
    is largest there. Of sections tilted by 20 degrees either way it is the lowest, since one that leans
    into a corner cuts off a wedge that holds the singular peak alone."""
    around = tets[(tets == at).any(axis=1)]
    p = 0.5 * (xyz[at] + xyz[around[:, :4]].mean(axis=(0, 1)))
    way = np.linalg.eigh(_tensor(s[np.unique(around)].mean(axis=0)))
    way = way[1][:, np.argsort(-np.abs(way[0]))].T
    c, d = math.cos(math.radians(20.0)), math.sin(math.radians(20.0))
    normals = [way[0]] + [c * way[0] + sign * d * way[i] for i in (1, 2) for sign in (1, -1)]
    return min(float(measure(_section_fit(xyz, tets, s, at, p, n), kind)) for n in normals)


def hot_spots(xyz, tets, value, count=20):
    """Node indices of the highest values, no two within 6 % of the part's size."""
    ids = np.unique(tets)
    gap = 0.06 * np.linalg.norm(np.ptp(xyz[ids], axis=0))
    ids, out = ids[np.argsort(-value[ids], kind="stable")], []
    while len(ids) and len(out) < count:
        out.append(int(ids[0]))
        ids = ids[np.linalg.norm(xyz[ids] - xyz[ids[0]], axis=1) > gap]
    return out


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
    worst, where = 0.0, top
    for i in hot_spots(xyz, tets, np.where(value > sy, value, 0.0)):
        if value[i] <= sy:
            break
        got = nominal(xyz, tets, s, i, kind)
        if got > worst:
            worst, where = got, i
        if worst > 2.0 * sy:
            break
    v = volumes(xyz, tets)
    share = float(v[value[tets[:, :4]].mean(axis=1) > sy].sum() / v.sum())
    if worst <= sy and share <= YIELDED_SHARE:
        return None, (f"Local yielding: the peak of {value[top]:.4g} MPa at {_at(xyz[top])} is over the strength "
                      f"({says}), but the section there carries {worst:.4g} MPa (membrane + bending), so it stays local. "
                      "The real peak is lower; it matters for fatigue" + (
                          ", and a brittle part cracks there if the corner is as sharp as in the model" if kind == "ultimate" else ""))
    what = (f"the section at {_at(xyz[where])} carries {worst:.4g} MPa (membrane + bending, without the local peak)"
            if worst > sy else f"{share:.0%} of the part is over it")
    then = {"yield": "it deforms plastically and a linear stress and deflection do not hold. Lower the load or thicken the "
                     "part; to follow the plasticity use fem_set_nonlinear_material (plastic_collapse for a plain beam)",
            "ultimate": "it breaks, and a linear stress is only a sign of by how much. Lower the load or thicken the part",
            "strain": "the load, the modulus or a unit is wrong. Give the material its yield_strength for a real check",
            "stretch": "its stiffness has changed. Lower the load, or measure YoungsModulus at this stretch and solve with "
                       "large deflection"}[kind]
    head = {"yield": "Past yield", "ultimate": "Past the ultimate strength", "strain": "Not physical", "stretch": "Large strain"}[kind]
    return f"{head}: {what} and {says}, so {then}", None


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
    if critical <= sy:
        return None
    return (f"Not elastic: at {abs(factor):.4g} x this load the section would carry {critical:.4g} MPa and {_says(limit)}"
            ", so it yields or is crushed before it buckles. Give the material its yield_strength, and size the part by "
            "stress (fem_solve study='static', or beam_buckling for a straight column)")


# --- the movement ------------------------------------------------------------------

def _gradient(xyz, tets, move):
    q, u = xyz[tets[:, :4]], move[tets[:, :4]]
    return np.linalg.solve(q[:, 1:] - q[:, :1], u[:, 1:] - u[:, :1]).transpose(0, 2, 1)       # du_i / dx_j


def _most(value, volume):
    """The highest ``value`` of the tets, leaving out the highest 1 % of the volume: a corner or a point load."""
    order = np.argsort(-value)
    return float(value[order[np.searchsorted(np.cumsum(volume[order]), 0.01 * volume.sum())]])


def rotation(xyz, tets, move):
    """The largest rotation of the material, rad, by the linear solution."""
    g = _gradient(xyz, tets, move)
    w = g - g.transpose(0, 2, 1)
    return _most(np.sqrt(w[:, 0, 1] ** 2 + w[:, 0, 2] ** 2 + w[:, 1, 2] ** 2), volumes(xyz, tets)) / 2.0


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
    turn = rotation(xyz, tets, move)
    if turn > LARGE_ROTATION:
        return (f"Large deflection: the part moves by {size[top]:.4g} mm and turns by {math.degrees(turn):.3g} degrees, and "
                "linear theory keeps the loads and stiffness of the undeformed shape (good to about 9 degrees, a cantilever "
                f"bent by a tenth of its length). {cure}")
    if not held or size[top] == 0.0:
        return None
    d = rel[top] / size[top]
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


def past_curve(xyz, tets, move, end, linear):
    """Why a plastic solve does not hold: over 1 % of the part is strained past the ``end`` of its yield
    curve, where the solver goes on at constant stress, or past what small strains (``linear``) allow."""
    g, v = _gradient(xyz, tets, move), volumes(xyz, tets)
    e = 0.5 * (g + g.transpose(0, 2, 1))
    e = e - np.trace(e, axis1=1, axis2=2)[:, None, None] / 3.0 * np.eye(3)
    most = _most(np.sqrt(2.0 / 3.0 * (e ** 2).sum(axis=(1, 2))), v)
    if most > end:
        return (f"Past the yield curve: over 1 % of the part is strained by more than {most:.0%} and the curve ends at a plastic strain of "
                f"{end:.3g}. The real part necks or breaks there: lower the load, or give the curve further")
    if linear and most > SOFT_STRAIN:
        return (f"Large strain: over 1 % of the part is strained by more than {most:.0%}, and a small-strain solve is good to about "
                "10 %. Set geometric_nonlinearity=true in fem_set_nonlinear_material")
    return None


def locking(xyz, tets, move):
    """The share of the strain energy that linear tets get wrong (the Zienkiewicz-Zhu estimate: each
    tet's constant strain against the strain smoothed over the nodes); None for quadratic ones."""
    if tets.shape[1] != 4 or not np.abs(move).max() > 0:
        return None
    g, v = _gradient(xyz, tets, move), volumes(xyz, tets)
    e = 0.5 * (g + g.transpose(0, 2, 1)).reshape(len(tets), 9)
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


# --- the verdict --------------------------------------------------------------------

def by_material(deck):
    """{material name: element ids} of a deck as ccx_deck.read gives it."""
    out = {}
    for elset, name in deck["sections"].items():
        out.setdefault(name, []).extend(sorted(deck["elsets"].get(elset, ())))
    return out


def judge(kind, deck, fields, cards, supports=None, linear=True, held=True, inertia=False, heat=False,
          doubts=(), factors=(), modes=()):
    """({trusted, reasons, not_checked?}, plain warnings) of a finished CalculiX run.

    ``deck`` is ccx_deck.read's, ``fields`` ccx_deck.read_frd's list of {name: (node ids, values)} in the
    order ccx wrote them; of a buckling run, first the static answer under the loads as applied. ``cards`` is
    {material: {props, name, plastic: the last strain of its yield curve}}, ``supports`` {name: held axes},
    ``linear`` whether the geometry is, ``held`` whether the supports hold the part fully, ``doubts`` what is wrong with the loads."""
    supports = supports or {}
    why, warnings, skipped = list(doubts), [], []
    used = ("inertia",) * bool(inertia) + ("heat",) * bool(heat)
    for name, card in cards.items():
        others = [c["props"].get("youngs_mpa") or 0.0 for n, c in cards.items() if n != name]
        why += [f"{card['name']}: {w}" for w in card_doubts(card["props"], card["name"], used, others)]
    if heats := [f["NDTEMP"][1] for f in fields if "NDTEMP" in f]:
        why += heat_doubts([v for h in heats for v in (h.min(), h.max())])
    if not deck["solid"]:
        skipped.append("stress and deflection: the checks need a mesh of solid tets")
    elif any("DISP" in f for f in fields):
        more, warned, unknown = _judge_fields(kind, deck, fields, cards, supports, linear, held, factors, modes)
        why, warnings, skipped = why + more, warnings + warned, skipped + unknown
    elif heats:
        hot = max(h.max() for h in heats) - 273.15
        why += [w for w in (too_hot(c["name"], hot) for c in cards.values()) if w]
    why = list(dict.fromkeys(why))
    return {"trusted": not why, "reasons": why, **({"not_checked": skipped} if skipped else {})}, warnings


def _judge_fields(kind, deck, fields, cards, supports, linear, held, factors, modes):
    why, warnings, skipped = [], [], []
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
        shares = [locking(xyz, t, u) or 0.0 for t in parts.values() for u in moves]
        why.append(locking_doubt(max(shares, default=0.0),
                                 {"frequency": "frequency", "buckling": "buckling load"}.get(kind, "deflection")))
    if kind == "frequency":
        return [w for w in why if w], warnings, skipped

    if kind != "buckling" and linear and held:
        on = [(np.array([place[n] for n in deck["nsets"].get(name.upper(), ()) if n in place], dtype=int), axes)
              for name, axes in supports.items()]
        why.append(large_deflection(xyz, every, moves[-1], [(i, a) for i, a in on if len(i)]))
    stressed = [f for f in fields if "STRESS" in f]
    if not stressed:
        return [w for w in why if w], warnings, skipped
    s = field(stressed[0 if kind == "buckling" else -1], "STRESS", 6)
    for name, own in parts.items():
        card = cards.get(name) or {"props": {}, "name": name}
        if card.get("plastic"):
            why.append(past_curve(xyz, own, moves[-1], card["plastic"], linear) if kind != "buckling" else None)
            continue
        limit = strength(card["props"], card["name"])
        if limit["kind"] in ("strain", "stretch") and not (name in cards and _stand_in(name, cards)):
            skipped.append(f"yield: no yield_strength is known for {limit['source']}")
        if kind == "buckling":
            if factors:
                spots = hot_spots(xyz, own, measure(s, "yield"), 12)
                why.append(inelastic_buckling(factors[0], max(nominal(xyz, own, s, i) for i in spots), limit))
            continue
        hot = [field(f, "NDTEMP", 1)[np.unique(own)].max() - 273.15 for f in fields if "NDTEMP" in f]
        why.append(too_hot(card["name"], max(hot), limit) if hot else None)
        doubt, local = past_strength(xyz, own, s, limit)
        why.append(doubt)
        warnings += [local] if local else []
    return [w for w in why if w], warnings, skipped


def _stand_in(name, cards):
    """Whether this material only stands for something rigid beside real ones."""
    e = cards[name]["props"].get("youngs_mpa") or 0.0
    return bool(plausibility.outside("youngs_mpa", e)) and len(cards) > 1
