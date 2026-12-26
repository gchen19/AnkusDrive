"""What a material carries, and whether the numbers given for one can be true. The part of the checks
behind ``trust`` that needs no mesh and no numpy: the closed-form tools use it as it is, and
``fem_trust`` for the fields of a solve."""
from __future__ import annotations

import math

from . import plausibility

# Elastic strain no known solid of that stiffness carries over a section: metallic glass and drawn
# wire reach 2 %, plastics under 10 %. Rubber stretches further than its modulus holds: at 20 % it is 16 % softer.
STIFF_MPA, STIFF_STRAIN, SOFT_STRAIN = 40000.0, 0.02, 0.10
# Under this modulus it can be glass fibre: E-glass breaks at 3445 MPa of 76 GPa, S-glass in the lab near 5.6 %
GLASSY_MPA, GLASSY_STRAIN = 100000.0, 0.06
RUBBER_MPA, RUBBER_STRAIN = 100.0, 0.20
# what a name says of a metal: MPa and kg/m3, then what its strongest grade in bulk (maraging 350, 7068-T6511, beta
# titanium, aged beryllium copper, spring-hard brass) and its softest one (deep-drawing steel DC07, annealed 304L, 1060-O, titanium
# grade 1, C11000, C26000) yield at, MPa
_FAMILY = (("stainless", 195000.0, 7900.0, 2500.0, 170.0), ("steel", 210000.0, 7850.0, 2500.0, 100.0), ("alu", 70000.0, 2700.0, 750.0, 15.0),
           ("titanium", 114000.0, 4430.0, 1500.0, 138.0), ("copper", 117000.0, 8960.0, 1400.0, 33.0), ("brass", 105000.0, 8500.0, 700.0, 70.0))
# a card of these with a tensile strength and no yield is of a ductile metal or plastic, and not of a brittle one
_DUCTILE = {"aluminum", "steel", "metal", "polymer", "copper", "magnesium", "titanium"}
CRUSH_TO_TENSILE = 50.0     # glass and strong concrete are 22 times as strong pressed as pulled, grey iron 3, alumina 8, some rock and glass over 30
# a name with one of these is of another solid than the metal in it: alumina, titanium carbide
_COMPOUND = ("alumina", "aluminide", "oxide", "nitride", "carbide", "boride", "silicate", "filled", "foam")
# plastics that break at a few per cent in tension
_CRAZES = {"PMMA", "PMMA-Generic", "Acrylic Glass", "PS", "PLA"}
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
    # aluminium bronze and aluminium brass are copper, alumel nickel
    return None if any(w in name for w in _COMPOUND) else next((row for row in table if row[0] in name and not (
        row[0] == "alu" and any(w in name for w in ("bronze", "brass", "alumel")))), None)


def _named_doubts(props, name, used, stand_in):
    """Where the card is at odds with what it is called."""
    from . import materials
    e, rho = None if stand_in else props.get("youngs_mpa"), props.get("density_kg_m3")
    card = named_card(name)
    if card:
        known = {k: materials.numeric(card, k) for k in ("youngs_mpa", "density_kg_m3", "yield_mpa", "cte_per_k")}
        source = card["name"]
    else:
        source, *two = (_metal(name, _FAMILY) or (None, None, None))[:3]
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


def _pair_doubts(e, rho, sy, weighs=True):
    """Why one solid cannot have these together, though each alone is in its band. ``weighs``: the answer depends on the density."""
    if not e:
        return []
    out = plausibility.solid("this material", e, rho or 0.0, sy, weighs)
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
    for key, name in (("yield_mpa", "yield strength"), ("uts_mpa", "ultimate strength"), ("ucs_mpa", "compressive strength")):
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
        out.append(plausibility.outside("density_kg_m3", rho, "Density") or plausibility.feather(rho, "Density", e))
    if "heat" in used:
        out += [plausibility.outside(k, props.get(k), n) for k, n in (
            ("conductivity_w_mk", "ThermalConductivity"), ("specific_heat_j_kgk", "SpecificHeat"),
            ("cte_per_k", "ThermalExpansionCoefficient"))]
    if any(out):
        return [w for w in out if w]
    out = _named_doubts(props, name, used, stand_in)
    if not any(out) and not stand_in:
        out += _pair_doubts(e, rho, props.get("yield_mpa"), "inertia" in used)
    return [w for w in out if w]


def curve_doubts(points, props, name=""):
    """Why a yield curve [[MPa, plastic strain], ...] cannot be that of the material it is put on."""
    e, first = props.get("youngs_mpa"), points[0][0]
    out = [plausibility.far_from("the first yield stress", first, strength(props, name)["limit_mpa"], str(name), "MPa")
           if strength(props, name)["kind"] == "yield" else None, *_pair_doubts(e, None, first)]
    if points[-1][1] > 2.0:                          # tension ends far below; torsion and wire drawn through many dies reach 5 to 7
        out.append(f"a plastic strain of {points[-1][1]:.3g} at the end of the yield curve " + (
            "is not physical: no metal is worked to over 7 (700 %)" if points[-1][1] > 7.0 else
            "is past any tension test and reads as per cent: if it is from torsion or wire drawing, end the curve at 2")
            + ". Strains are fractions: 20 % is 0.2")
    return [w for w in out if w]


def strength(props, name=""):
    """What the stress in this material is held against: {limit_mpa, kind, source}. ``kind`` is
    'yield', 'ultimate' (no yield on the card: brittle, so tension decides, with ``crush_mpa`` the compressive
    strength if known), 'rupture' (the same of a ductile material), or with no strength at all 'strain' (what no
    solid of that stiffness survives, with ``soft_mpa`` what the softest one yields at) or 'stretch' (where rubber
    stops being linear)."""
    from . import materials
    e, card, source = props.get("youngs_mpa") or 0.0, named_card(name) if name else None, str(name or "the material")
    known = card and materials.numeric(card, "youngs_mpa")
    if known and not known / 2 <= e <= 2 * known:       # the name is of something else
        card = None
    most, what = (GLASSY_STRAIN if e < GLASSY_MPA else STIFF_STRAIN, "strain") if e >= STIFF_MPA else (
        SOFT_STRAIN, "strain") if e >= RUBBER_MPA else (RUBBER_STRAIN, "stretch")
    strain = {"limit_mpa": most * e or math.inf, "kind": what, "source": source}
    if what == "strain":                                # concrete cracks at 6e-5 of its modulus; of an unnamed solid nobody can say
        strain["soft_mpa"] = (5e-5 if card else (STIFF_STRAIN if e >= STIFF_MPA else SOFT_STRAIN) / 20.0) * e
        metal, stiff, _rho, top, low = _metal(source, _FAMILY) or (None, 0.0, 0.0, 0.0, 0.0)
        if metal and stiff / 2 <= e <= 2 * stiff:       # not one that only stands for something rigid
            strain.update(limit_mpa=top, soft_mpa=low, metal={"alu": "aluminium", "stainless": "stainless steel"}.get(metal, metal))
    for key, kind in (("yield_mpa", "yield"), ("uts_mpa", "ultimate")):
        given, known = props.get(key), materials.numeric(card, key) if card else None
        if given or known:
            if not given and "".join(filter(str.isalnum, source.lower())) in _ONLY_A_METAL:
                return {**strain, "source": f"{source} ({card['name']} would yield at {known:.4g} MPa)"}
            out = {"limit_mpa": float(given or known), "kind": kind, "source": source}
            if kind == "ultimate":
                crush = props.get("ucs_mpa") or card and materials.numeric(card, "ucs_mpa")
                # the library files cast iron under steel
                if not crush and card and card.get("category") in _DUCTILE and (card["category"] != "steel" or e >= 170000.0):
                    return {**out, "kind": "rupture"}
                out.update(crush_mpa=crush, stiff_mpa=(STIFF_STRAIN if e >= STIFF_MPA else most) * e or math.inf)
            return out
    return strain


GLASS_CRUSH_TO_TENSILE = 20.0


def uncrushed(mpa, limit):
    """Why a pressure on a brittle material, under ``_pressed``'s limit, is an open question, or None."""
    if limit["kind"] != "ultimate" or limit["crush_mpa"] or not GLASS_CRUSH_TO_TENSILE * limit["limit_mpa"] < mpa <= _pressed(limit)["limit_mpa"]:
        return None
    return (f"{limit['source']} is pressed with {mpa:.4g} MPa, {mpa / limit['limit_mpa']:.0f} times what it breaks at in tension. Few brittle solids "
            "carry over 20 times that, and its compressive strength is not known. Give the material its compressive_strength, or compare the two yourself")


def _pressed(limit):
    """The limit of a brittle material where it is pressed, from its 'ultimate' one."""
    if limit["crush_mpa"]:
        return {**limit, "kind": "crushing", "limit_mpa": limit["crush_mpa"]}
    return {**limit, "kind": "uncrushed", "limit_mpa": min(CRUSH_TO_TENSILE * limit["limit_mpa"], limit["stiff_mpa"])}


def _says(limit):
    """``strength``'s limit in words."""
    mpa, source = f"{limit['limit_mpa']:.4g} MPa", limit["source"]
    return {"yield": f"{source} yields at {mpa}", "ultimate": f"{source} breaks at {mpa} in tension",
            "rupture": f"{source} breaks at {mpa}", "crushing": f"{source} is crushed at {mpa}",
            "uncrushed": f"no brittle solid of this kind carries more than {mpa} pressed (no compressive strength is known for {source})",
            "strain": f"no {limit.get('metal') or 'solid of this stiffness'} carries more than {mpa} (no strength is known for {source})",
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
    e = next((v * _GIVEN[k][1] for k, v in given.items() if v and _GIVEN[k][0] == "youngs_mpa"), None) or materials.numeric(card or {}, "youngs_mpa")
    for key, value in given.items():
        if value is None:
            continue
        band, scale, unit = _GIVEN[key]
        name = (names or {}).get(key, key)
        what = name if scale == 1.0 else f"{name} = {value:g}, that is E"
        known = card and materials.numeric(card, "youngs_mpa" if band == "youngs_mpa" else key)
        out.append(plausibility.outside(band, value * scale, what)
                   or band == "density_kg_m3" and plausibility.feather(value, what, e)
                   or plausibility.far_from(what, value * scale, known, str(material), unit))
        si[band] = value * scale
    return [w for w in out if w] or _pair_doubts(si.get("youngs_mpa"), si.get("density_kg_m3"), si.get("strength_mpa"))


def yield_strain(material, yield_mpa):
    """``yield_mpa`` over the modulus of ``material``, or None without a card for it."""
    from . import materials
    e = materials.numeric(named_card(material) or {}, "youngs_mpa")
    return yield_mpa / e if e else None


def brittle(material):
    """The name of the ``material``'s card if it breaks without yielding: composites, glass, grey iron, concrete, the plastics
    that craze. A card's equal yield and strength say nothing: ABS and nylon have them too, and bend plastically."""
    from . import materials
    card = named_card(material) if material else None
    if not card:
        return None
    stretch, stiff = materials.numeric(card, "elongation_pct"), materials.numeric(card, "youngs_mpa")
    # a metal that stretches by under 5 % is brittle; in the library only flake-graphite irons and concrete are under 150 GPa in
    # these two categories
    snaps = (stretch < 5.0 if stretch else card.get("category") in ("composite", "glass", "carbon")
             or card.get("category") in ("steel", "aggregate") and bool(stiff) and stiff < 150000.0)
    return card["name"] if snaps or card["name"] in _CRAZES else None


def unheld(mpa, limit):
    """Why a stress under ``strength``'s limit is still an open question: no strength is known, and the softest
    solid of this kind would not carry it."""
    if mpa <= limit.get("soft_mpa", math.inf) or mpa > limit["limit_mpa"]:
        return None
    return (f"no strength is known for {limit['source']}, so the {mpa:.4g} MPa it carries was held against none"
            + (f", and {limit['metal']} yields from {limit['soft_mpa']:g} MPa, by grade" if limit.get("metal") else "")
            + ". Name a material that has one, or compare the stress with it yourself")


def stress_unheld(mpa, e_mpa, material, yield_mpa=None):
    """``unheld`` and, for compression (below zero), ``uncrushed`` for a closed form. With no material named the caller knows only a stiffness and is told the stress: None, unless
    only glass fibre would carry it."""
    if not material and not yield_mpa and STIFF_MPA <= (e_mpa or 0.0) < GLASSY_MPA and STIFF_STRAIN * e_mpa < abs(mpa) <= GLASSY_STRAIN * e_mpa:
        return (f"{abs(mpa):.4g} MPa is {abs(mpa) / e_mpa:.1%} of the modulus: glass fibre and its laminates carry that, no metal of this "
                "stiffness does. Name the material")
    if not material:
        return None
    limit = strength({"youngs_mpa": e_mpa, "yield_mpa": yield_mpa}, material)
    return unheld(abs(mpa), limit) or uncrushed(-mpa, limit)


def stress_doubt(mpa, e_mpa, material=None, yield_mpa=None):
    """Why a closed form's elastic stress (compression below zero) does not hold: past the strength of
    ``material``, or with none known past what any solid of that stiffness carries."""
    limit = strength({"youngs_mpa": e_mpa, "yield_mpa": yield_mpa}, material)
    if mpa < 0 and limit["kind"] == "ultimate":
        limit = _pressed(limit)
    if abs(mpa) <= limit["limit_mpa"]:
        return None
    return (f"a stress of {mpa:.4g} MPa, and {_says(limit)}: neither this stress nor the deflection holds. Lower the load or "
            "thicken the part" + ("; fem_set_nonlinear_material follows the plasticity" if limit["kind"] == "yield" else ""))
