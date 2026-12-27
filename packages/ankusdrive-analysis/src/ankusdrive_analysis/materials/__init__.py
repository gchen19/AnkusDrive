"""Materials database — lookup, Ashby-style selection, and FEM-card mapping.

Pure-Python, FreeCAD-free. The corpus is a JSON library of material cards whose
property values are **SI quantity strings** (``"68900 MPa"``, ``"2700 kg/m^3"``)
matching the FreeCAD FCMat / ``fem_set_material`` convention — so a card returned
by :func:`get` drops straight into a FEM material card via :func:`to_fem_material`.

Three public calls back the ``material_get`` / ``material_select`` /
``material_list`` tools:

    get(name)                       -> one card (dict)
    select(criteria, rank_by)       -> ranked list of cards that pass the filter
    list_materials(category=None)   -> brief names/categories

Optionally enrich the corpus with FreeCAD's bundled ``.FCMat`` cards via
:func:`ankusdrive_analysis.materials.fcmat.load_fcmat_cards` — see that module.

Design notes live in ``docs/SIMULATION_EXAMPLES.md`` (§2 + materials-corpus
section) and ``docs/SIMULATION_TOOLS.md`` (family 2).
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

_SEED_PATH = Path(__file__).with_name("seed.json")
_OPTICAL_PATH = Path(__file__).with_name("optical.json")
# Vendored FreeCAD FCMat library (tools/build_material_corpus.py). Always
# shipped, so the ~100+ FCMat cards are present without a runtime FreeCAD path.
_FCMAT_PATH = Path(__file__).with_name("fcmat.json")

# FEM material card keys consumed directly by fem_set_material.
_FEM_KEYS = ("YoungsModulus", "PoissonRatio", "Density")

# Canonical numeric accessors: name -> (card_field, scale, target_unit).
# Each converts a card's quantity string into a single float in the target unit,
# giving select()/rank_by a unit-stable basis. Scale multiplies the parsed value.
_NUMERIC = {
    "youngs_gpa":            ("YoungsModulus", 1e-3, "GPa"),
    "youngs_mpa":            ("YoungsModulus", 1.0, "MPa"),
    "poisson":               ("PoissonRatio", 1.0, ""),
    "density_g_cc":          ("Density", 1e-3, "g/cm^3"),
    "density_kg_m3":         ("Density", 1.0, "kg/m^3"),
    "yield_mpa":             ("yield_strength", 1.0, "MPa"),
    "uts_mpa":               ("ultimate_strength", 1.0, "MPa"),
    "ucs_mpa":               ("compressive_strength", 1.0, "MPa"),
    "fatigue_mpa":           ("fatigue_endurance", 1.0, "MPa"),
    "fracture_mpa_sqrt_m":   ("fracture_toughness", 1.0, "MPa*m^0.5"),
    "thermal_conductivity_w_mk": ("thermal_conductivity", 1.0, "W/m/K"),
    "specific_heat_j_kgk":   ("specific_heat", 1.0, "J/kg/K"),
    "cte_per_k":             ("cte", 1.0, "1/K"),
    "service_temp_c":        ("max_service_temp", 1.0, "C"),
    "cost_usd_kg":           ("rough_cost", 1.0, "USD/kg"),
    "hardness_hb":           ("hardness_hb", 1.0, "HB"),
    "hardness_hv":           ("hardness_hv", 1.0, "HV"),
    "elongation_pct":        ("elongation", 1.0, "%"),
    "refractive_index":      ("refractive_index", 1.0, ""),
    "abbe":                  ("abbe_number", 1.0, ""),
    # --- electrical layer (folds em.py's handbook conductor table, issue #175) ---
    "electrical_conductivity_s_m": ("electrical_conductivity", 1.0, "S/m"),
    "relative_permeability":       ("relative_permeability", 1.0, ""),
    # --- process / rheology layer (injection molding, issue #106) ---
    "melt_temp_c":           ("melt_temp_c", 1.0, "C"),
    "mold_temp_c":           ("mold_temp_c", 1.0, "C"),
    "eject_temp_c":          ("eject_temp_c", 1.0, "C"),
}

# Range-valued accessors: name -> (card_field, end, scale, target_unit) where the
# card value is a two-token "lo hi" string (e.g. recommended_wall_mm "0.8 3.5").
# end ∈ {"min","max"} selects which token. numeric() resolves these too.
_NUMERIC_RANGE = {
    "recommended_wall_min_mm": ("recommended_wall_mm", "min", 1.0, "mm"),
    "recommended_wall_max_mm": ("recommended_wall_mm", "max", 1.0, "mm"),
    "mold_shrinkage_min_pct":  ("mold_shrinkage_pct", "min", 1.0, "%"),
    "mold_shrinkage_max_pct":  ("mold_shrinkage_pct", "max", 1.0, "%"),
}

# rank_by -> (numeric-key expression, descending?). "specific_*" are computed.
_RANKERS = {
    "strength":          ("yield_mpa", True),
    "stiffness":         ("youngs_gpa", True),
    "cost":              ("cost_usd_kg", False),
    "density":           ("density_g_cc", False),
    "specific_strength": ("__specific_strength", True),
    "specific_stiffness": ("__specific_stiffness", True),
}


class MaterialNotFound(KeyError):
    """Raised by get() when no card matches the requested name."""


# --- corpus loading -----------------------------------------------------------

_CACHE: dict | None = None


def _merge_card(base: dict, overlay: dict) -> dict:
    """Field-wise merge: overlay fills/updates base, preserving base fields the
    overlay doesn't mention (so a vendor optical card augments a hand card's
    mechanical props rather than dropping them)."""
    out = dict(base)
    out.update(overlay)
    return out


def _claimed_keys(card: dict) -> set[str]:
    """The normalized identity keys a card occupies: its own name plus every
    declared alias. Two cards that share any key are the SAME physical material
    under different names (e.g. 'AL6061-T6' and FCMat 'Aluminum 6061-T6')."""
    keys = {_norm(card["name"])}
    keys.update(_norm(a) for a in card.get("aliases", []) or [])
    return keys


def _build_corpus(layers: list[tuple[int, dict]]) -> dict:
    """Collapse ranked material cards into one canonical card per physical
    material. `layers` is (rank, card) pairs, low rank = base; cards are grouped
    by overlapping identity keys (name + aliases, transitively chained), then
    merged within a group in ascending rank so a higher-rank card's values win.
    The canonical name is the highest-ranked card's name (the curated seed name
    beats the FCMat/optical name). One card per material — never two."""
    groups: list[dict] = []
    for rank, card in layers:
        keys = _claimed_keys(card)
        hits = [g for g in groups if g["keys"] & keys]
        if not hits:
            groups.append({"keys": set(keys), "cards": [(rank, card)]})
            continue
        g = hits[0]
        for other in hits[1:]:               # keys can chain two groups into one
            g["keys"] |= other["keys"]
            g["cards"] += other["cards"]
            groups.remove(other)
        g["keys"] |= keys
        g["cards"].append((rank, card))

    corpus: dict[str, dict] = {}
    for g in groups:
        ordered = sorted(g["cards"], key=lambda rc: rc[0])  # base .. winner
        merged: dict = {}
        for _, c in ordered:
            merged = _merge_card(merged, c)
        merged["name"] = ordered[-1][1]["name"]             # top rank names it
        # union the alias lists so every claimed name still resolves
        aliases = {a for _, c in ordered for a in (c.get("aliases") or [])}
        aliases |= {c["name"] for _, c in ordered if c["name"] != merged["name"]}
        if aliases:
            merged["aliases"] = sorted(aliases)
        corpus[merged["name"]] = merged
    return corpus


def _load_corpus() -> dict:
    global _CACHE
    if _CACHE is None:
        # Ranked layers, low=base: vendored FreeCAD FCMat library (always
        # shipped, rank 0) < vendor-extracted optical (rank 1, fills optical-only
        # props) < hand-curated seed (rank 2, the curated source of truth).
        # Same physical material across layers (by name or alias) collapses to
        # ONE card named by the seed; the seed's values win, FCMat/optical fill
        # gaps. So 'AL6061-T6' subsumes FCMat 'Aluminum 6061-T6' and seed 'PC'
        # subsumes optical 'Polycarbonate' — never two cards for one material.
        layers: list[tuple[int, dict]] = []
        if _FCMAT_PATH.is_file():
            layers += [(0, m) for m in json.loads(_FCMAT_PATH.read_text(encoding="utf-8"))["materials"]]
        if _OPTICAL_PATH.is_file():
            layers += [(1, m) for m in json.loads(_OPTICAL_PATH.read_text(encoding="utf-8"))["materials"]]
        layers += [(2, m) for m in json.loads(_SEED_PATH.read_text(encoding="utf-8"))["materials"]]
        _CACHE = _build_corpus(layers)
    return _CACHE


def reload_corpus(extra_cards: list[dict] | None = None) -> int:
    """Reset the in-memory corpus from seed.json + optical.json, optionally
    merging extra_cards (e.g. from fcmat.load_fcmat_cards()). Returns the total
    card count. An extra card whose name/alias already names a canonical card is
    merged INTO it (the existing/seed card wins) rather than added as a duplicate;
    a genuinely new card is appended."""
    global _CACHE
    _CACHE = None
    cards = dict(_load_corpus())
    keyindex = {k: nm for nm, card in cards.items() for k in _claimed_keys(card)}
    for c in extra_cards or []:
        target = next((keyindex[k] for k in _claimed_keys(c) if k in keyindex), None)
        if target is not None:
            cards[target] = _merge_card(c, cards[target])  # existing/seed wins
        else:
            cards[c["name"]] = c
            for k in _claimed_keys(c):
                keyindex[k] = c["name"]
    _CACHE = cards
    return len(_CACHE)


# --- quantity-string parsing --------------------------------------------------

def parse_quantity(s) -> tuple[float, str]:
    """Split an SI quantity string into (value, unit). ``"68900 MPa"`` ->
    (68900.0, "MPa"); ``"0.33"`` -> (0.33, ""). Accepts an already-numeric input.
    Returns a (float, str) tuple. Raises ValueError on an unparseable value."""
    if isinstance(s, (int, float)):
        return float(s), ""
    if s is None:
        raise ValueError("cannot parse quantity from None")
    parts = str(s).strip().split(None, 1)
    try:
        value = float(parts[0])
    except (ValueError, IndexError) as e:
        raise ValueError(f"unparseable quantity: {s!r}") from e
    unit = parts[1].strip() if len(parts) > 1 else ""
    return value, unit


def parse_range(s) -> tuple[float, float]:
    """Split a two-token range string ``"0.8 3.5"`` -> (0.8, 3.5). A single token
    is treated as a degenerate range (lo == hi). Returns (lo, hi) floats with
    lo <= hi. Raises ValueError if unparseable or if lo > hi (a likely typo)."""
    if s is None:
        raise ValueError("cannot parse range from None")
    toks = str(s).strip().split()
    try:
        nums = [float(t) for t in toks[:2]]
    except (ValueError, IndexError) as e:
        raise ValueError(f"unparseable range: {s!r}") from e
    if not nums:
        raise ValueError(f"empty range: {s!r}")
    lo, hi = (nums[0], nums[1]) if len(nums) > 1 else (nums[0], nums[0])
    if lo > hi:
        raise ValueError(f"range lo>hi: {s!r}")
    return lo, hi


# Per canonical unit, the other units a value may be written in and what brings them to it. FreeCAD's own
# cards write some moduli in GPa and some expansions in µm/m/K. A unit in neither place is refused.
_UNIT_SCALE = {
    "MPa": {"GPa": 1e3, "kPa": 1e-3, "Pa": 1e-6, "N/mm^2": 1.0, "kN/mm^2": 1e3},
    "1/K": {"m/m/K": 1.0, "mm/mm/K": 1.0, "µm/m/K": 1e-6, "ppm/K": 1e-6},
    "J/kg/K": {"kJ/kg/K": 1e3},
    "W/m/K": {"W/cm/K": 1e2, "W/mK": 1.0, "W/m°C": 1.0},          # here mK is a metre kelvin, not a millikelvin
    "kg/m^3": {"g/cm^3": 1e3, "g/cc": 1e3, "g/ml": 1e3, "g/mL": 1e3},
    "S/m": {"S/cm": 1e2, "MS/m": 1e6},
}

_SUPERSCRIPT = str.maketrans("⁻⁰¹²³⁴⁵⁶⁷⁸⁹", "-0123456789")


def _spelling(unit: str) -> str:
    """One spelling for a unit however it is written: ``kJ/(kg*K)``, ``kJ/kg·K`` and
    ``kJ kg^-1 K^-1`` are all ``kJ/K/kg``. Whatever follows the first ``/`` divides."""
    u = re.sub("[⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + m[0].translate(_SUPERSCRIPT), unit)
    u = re.sub(r"(?:°|º|\bdeg)\s*C\b|℃", "C", u).replace("µ", "u").replace("μ", "u")
    u = re.sub(r"\s*\^\s*", "^", re.sub(r"[()]", " ", u))
    u = re.sub(r"(?<=\w)[.-](?=[A-Za-z])", "*", u)                  # m.K, kg-K
    u = re.sub(r"\b(kg|cm)(?=[KC]\b)", r"\1*", u)                  # kgK
    u = re.sub(r"([A-Za-z])(-?\d)", r"\1^\2", u)                   # cm3, K-1
    top, slash, bottom = u.partition("/")
    over, under = ([f for f in re.split(r"[\s*·⋅∙×/]+", part) if f] for part in (top, bottom))
    if not slash:                                                  # beside a "/" a negative power is ambiguous: no match
        under = [f.replace("^-", "^").removesuffix("^1") for f in over if "^-" in f]
        over = [f for f in over if "^-" not in f]
    if under:                                                      # a difference of 1 C is one of 1 K; a temperature is not
        over, under = (["K" if f == "C" else f for f in part] for part in (over, under))
    return "/".join(["*".join(sorted(f for f in over if f != "1")) or ("1" if under else ""), *sorted(under)])


# card field -> the unit its values are counted in, and per such unit {spelling: scale}
_FIELD_UNIT = {field: unit for field, scale, unit in _NUMERIC.values() if scale == 1.0}
_SCALES = {unit: {_spelling(u): scale for u, scale in {unit: 1.0, **_UNIT_SCALE.get(unit, {})}.items()}
           for unit in _FIELD_UNIT.values()}


def quantity_value(s, field: str, label: str | None = None) -> float:
    """The number in an SI quantity string, counted in the unit the cards' ``field`` uses (see
    _NUMERIC) whatever unit it is written in: ``"119 GPa"`` as a YoungsModulus -> 119000.0 (MPa),
    ``"23.1 µm/m/K"`` as a cte -> 2.31e-5 (1/K). A bare number is taken to be in that unit already.
    Raises ValueError on an unparseable value, a unit not known here, or one of another quantity; it
    names ``label`` (default: the field), the text and the unit expected."""
    want = _FIELD_UNIT[field]
    expected = f"expected {want}" if want else "expected a bare number"
    try:
        value, unit = parse_quantity(s)
    except ValueError as e:
        raise ValueError(f"{label or field} = {s!r} is not a number, then a space and a unit; {expected}") from e
    if not unit:
        return value
    spelt = _spelling(unit)
    if spelt in _SCALES[want]:
        return value * _SCALES[want][spelt]
    why = ("is a unit of another quantity" if any(spelt in known for known in _SCALES.values())
           else "is not a unit taken here")
    other = f" (or {', '.join(_UNIT_SCALE[want])})" if want in _UNIT_SCALE else ""
    raise ValueError(f"{label or field} = {s!r}: {unit!r} {why}; {expected}{other}")


def card_value(card: dict, key: str, field: str | None = None) -> float:
    """:func:`quantity_value` of ``card[key]``, whose error names the card too. ``field`` is the
    property it is, where a card keeps it under another key."""
    return quantity_value(card[key], field or key, f"material {card.get('name', 'card')!r}: {key}")


def numeric(card: dict, key: str):
    """Return a card property as a single float in canonical units (see _NUMERIC /
    _NUMERIC_RANGE), whatever unit the card writes it in, or None if the card lacks that
    property. Returns a float or None. Raises KeyError if key is not a known canonical accessor,
    ValueError if the card's value has no number or a unit that is not the property's."""
    if key in _NUMERIC_RANGE:
        field, end, scale, _unit = _NUMERIC_RANGE[key]
        if field not in card:
            return None
        try:
            lo, hi = parse_range(card[field])
        except ValueError as e:
            raise ValueError(f"material {card.get('name', 'card')!r}: {field} = {card[field]!r} is not a range; "
                             f"expected two bare numbers, low then high, in {_unit}") from e
        return (lo if end == "min" else hi) * scale
    if key not in _NUMERIC:
        raise KeyError(f"unknown numeric accessor: {key!r}")
    field, scale, _unit = _NUMERIC[key]
    if field not in card:
        return None
    return card_value(card, field) * scale


def _reader(faults: dict):
    """:func:`numeric` for a call that goes over many cards: a value that cannot be read counts as
    absent, and why is added to ``faults`` as a key, so one bad card does not end the call."""
    def read(card: dict, key: str):
        try:
            return numeric(card, key)
        except ValueError as e:
            faults[f"{e}. Treated as absent"] = None
            return None
    return read


# --- public API ---------------------------------------------------------------

def get(name: str) -> dict:
    """Return the full material card for `name` (case-insensitive, hyphen/space
    insensitive). A registered alias (e.g. 'Delrin' -> POM, 'Aluminum 6061-T6'
    -> AL6061-T6) resolves to its canonical card. Returns the card dict. Raises
    MaterialNotFound (with a 'did_you_mean' suggestion list) when nothing
    matches."""
    corpus = _load_corpus()
    if name in corpus:
        return dict(corpus[name])
    norm = _norm(name)
    for k, v in corpus.items():
        if _norm(k) == norm:
            return dict(v)
    for v in corpus.values():            # resolve a declared alias to its card
        if any(_norm(a) == norm for a in v.get("aliases", []) or []):
            return dict(v)
    suggestions = [k for k in corpus if norm in _norm(k) or _norm(k) in norm]
    raise MaterialNotFound(
        f"{name!r} not found; did_you_mean={suggestions or sorted(corpus)[:5]}"
    )


def list_materials(category: str | None = None) -> dict:
    """List corpus materials, optionally filtered to one category. Returns
    {count, category, materials:[{name, category}, ...], warnings} sorted by name;
    warnings names each property of a listed card that cannot be read."""
    listed = sorted((c for c in _load_corpus().values() if category is None or c.get("category") == category),
                    key=lambda c: c["name"])
    faults: dict = {}
    read = _reader(faults)
    for c in listed:
        for key in (*_NUMERIC, *_NUMERIC_RANGE):
            read(c, key)
    cards = [{"name": c["name"], "category": c.get("category", "unknown")} for c in listed]
    return {"count": len(cards), "category": category, "materials": cards, "warnings": list(faults)}


def select(criteria: dict | None = None, rank_by: str = "specific_strength") -> dict:
    """Filter the corpus by `criteria`, then Ashby-rank survivors by `rank_by`.

    criteria keys are ``min_<accessor>`` / ``max_<accessor>`` where <accessor> is
    one of the canonical numeric names (e.g. ``min_yield_mpa``, ``max_density_g_cc``,
    ``min_service_temp_c``). A card missing the queried property fails a min and
    passes a max (conservative). rank_by: strength | stiffness | cost | density |
    specific_strength | specific_stiffness.

    Returns {rank_by, count, criteria, candidates:[{name, score, ...numerics}, ...],
    warnings} best-first. An empty filter yields candidates:[] (not the closest miss), and
    warnings names each criterion that no card meets, with the range they have, and each
    property it filters on, ranks by or returns that a card gives in a form that cannot be read:
    it counts as missing.
    Raises KeyError on an unknown criterion or rank_by, ValueError on a bound that is not finite."""
    criteria = criteria or {}
    corpus = _load_corpus()

    if rank_by not in _RANKERS:
        raise KeyError(f"unknown rank_by: {rank_by!r}; choose from {sorted(_RANKERS)}")

    parsed = []
    for raw_key, bound in criteria.items():
        if not (raw_key.startswith("min_") or raw_key.startswith("max_")):
            raise KeyError(f"criterion must start with min_/max_: {raw_key!r}")
        kind, acc = raw_key.split("_", 1)
        if acc not in _NUMERIC and acc not in _NUMERIC_RANGE:
            raise KeyError(f"unknown criterion accessor: {acc!r}")
        if not math.isfinite(float(bound)):
            raise ValueError(f"{raw_key} must be finite, not {bound}")
        parsed.append((kind, acc, float(bound)))

    faults: dict = {}
    read = _reader(faults)
    survivors = [c for c in corpus.values() if _passes(c, parsed, read)]
    scored = []
    for c in survivors:
        score = _score(c, rank_by, read)
        if score is None:
            continue  # can't rank a card missing the ranking property
        scored.append((score, c))

    descending = _RANKERS[rank_by][1]
    scored.sort(key=lambda t: t[0], reverse=descending)

    candidates = []
    for score, c in scored:
        candidates.append({
            "name": c["name"], "category": c.get("category"),
            "score": round(score, 4),
            "yield_mpa": read(c, "yield_mpa"),
            "density_g_cc": read(c, "density_g_cc"),
            "youngs_gpa": read(c, "youngs_gpa"),
            "cost_usd_kg": read(c, "cost_usd_kg"),
        })
    warnings = []
    for kind, acc, bound in () if candidates else parsed:
        have = [v for v in (read(c, acc) for c in corpus.values()) if v is not None]
        if have and (bound > max(have) if kind == "min" else bound < min(have)):
            warnings.append(f"no material has {acc} {'over' if kind == 'min' else 'under'} {bound:g}: the list runs from "
                            f"{min(have):g} to {max(have):g}. Check the unit")
    return {
        "rank_by": rank_by, "count": len(candidates),
        "criteria": criteria, "candidates": candidates, "warnings": [*warnings, *faults],
    }


def refractive_index_at(card: dict, wavelength_nm: float = 587.56) -> float:
    """Refractive index of an optical card at `wavelength_nm` (default the d-line).

    Uses the card's vendor dispersion formula ('formula 1'/'formula 2' Sellmeier,
    coefficients in micrometres) when present; otherwise falls back to the static
    'refractive_index' (n_d). Returns n (float). Raises KeyError if the card has
    neither a dispersion formula nor a refractive_index, ValueError if the
    wavelength is outside the fitted range."""
    if "dispersion_coefficients" not in card:
        if "refractive_index" not in card:
            raise KeyError(f"card {card.get('name')!r} has no optical data")
        return parse_quantity(card["refractive_index"])[0]

    lam = wavelength_nm / 1000.0  # nm -> um
    rng = card.get("wavelength_range_um")
    if rng:
        lo, hi = (float(x) for x in str(rng).split())
        if not (lo <= lam <= hi):
            raise ValueError(
                f"{wavelength_nm} nm outside fitted range {rng} um for {card.get('name')!r}"
            )
    ftype = card.get("dispersion_formula", "formula 2")
    coeffs = [float(x) for x in card["dispersion_coefficients"]]
    l2 = lam * lam
    n2m1 = coeffs[0]
    pairs = coeffs[1:]
    for i in range(0, len(pairs) - 1, 2):
        b, c = pairs[i], pairs[i + 1]
        denom = l2 - (c * c if ftype == "formula 1" else c)
        n2m1 += b * l2 / denom
    return (1.0 + n2m1) ** 0.5


def to_fem_material(card: dict, name: str | None = None) -> dict:
    """Project a material card down to the keys fem_set_material consumes.
    Returns {YoungsModulus, PoissonRatio, Density, Name} as quantity strings.
    Raises KeyError if the card is missing a required structural property."""
    out = {}
    for k in _FEM_KEYS:
        if k not in card:
            raise KeyError(f"card {card.get('name')!r} missing FEM key {k!r}")
        out[k] = card[k]
    out["Name"] = name or card.get("name", "Material")
    return out


# --- helpers ------------------------------------------------------------------

def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def _passes(card: dict, parsed, read) -> bool:
    for kind, acc, bound in parsed:
        val = read(card, acc)
        if kind == "min":
            if val is None or val < bound:
                return False
        else:  # max
            if val is not None and val > bound:
                return False
    return True


def _score(card: dict, rank_by: str, read):
    expr = _RANKERS[rank_by][0]
    if expr == "__specific_strength":
        y, d = read(card, "yield_mpa"), read(card, "density_g_cc")
        return None if (y is None or not d) else y / d
    if expr == "__specific_stiffness":
        e, d = read(card, "youngs_gpa"), read(card, "density_g_cc")
        return None if (e is None or not d) else e / d
    return read(card, expr)


# --- the "I have no number for this material" exit hint (issues #238, #264) ----
#
# An analysis function that needs a property the corpus does not carry for the
# material it was handed has exactly two exits, and an agent can only take the one
# the error message tells it about: pass the explicit override, or name a real
# card. The dead end #238 filed — repeated verbatim by slice_estimate in #264 —
# was a message that named one exit and a wrapper that did not even expose it.
# This lives here, next to the corpus it reads, so a third caller gets it free.

_HINT_MAX = 4          # category members to name before trailing off


def _category_members(material, accessor: str):
    """Fuzzy-match what the caller typed against the corpus *categories* and return
    (category, member names that actually carry `accessor`).

    A generic word — 'aluminum', 'steel', 'PLA' — is usually a category rather than
    a card, which is exactly why the lookup failed. Matching is exact, then
    substring either way, then difflib-close ('aluminium' -> 'aluminum'). Members
    missing the property in question are dropped, so a suggestion never sends the
    caller into the same error twice. Returns (None, []) when nothing matches."""
    import difflib
    norm = _norm(str(material or ""))
    if not norm:
        return None, []
    cards = list_materials()["materials"]
    cats = sorted({c["category"] for c in cards if c.get("category")})
    hit = next((c for c in cats if _norm(c) == norm), None)
    if hit is None:
        hit = next((c for c in cats if norm in _norm(c) or _norm(c) in norm), None)
    if hit is None:
        close = difflib.get_close_matches(norm, [_norm(c) for c in cats], n=1, cutoff=0.7)
        hit = next((c for c in cats if _norm(c) == close[0]), None) if close else None
    if hit is None:
        return None, []
    members = []
    for c in cards:
        if c.get("category") != hit:
            continue
        try:
            if numeric(get(c["name"]), accessor) is not None:
                members.append(c["name"])
        except (KeyError, ValueError):          # not there, or not readable
            continue
    return hit, sorted(members)


def _near_cards(material, accessor: str):
    """Card names that resemble what the caller typed and carry `accessor`.

    The fallback for a word that is neither a card nor a category — 'nylon' is
    neither, but it is one hop from 'Nylon-6/6', and :func:`get` already knows that
    (its MaterialNotFound carries the same did_you_mean). Substring either way,
    then difflib-close."""
    import difflib
    norm = _norm(str(material or ""))
    if not norm:
        return []
    names = [c["name"] for c in list_materials()["materials"]]
    hits = [n for n in names if norm in _norm(n) or _norm(n) in norm]
    if not hits:
        close = difflib.get_close_matches(norm, [_norm(n) for n in names], n=3, cutoff=0.7)
        hits = [n for n in names if _norm(n) in close]
    out = []
    for n in hits:
        try:
            if numeric(get(n), accessor) is not None:
                out.append(n)
        except (KeyError, ValueError):          # not there, or not readable
            continue
    return sorted(out)


def exit_hint(material, accessor: str) -> str:
    """The '...or use a Materials-DB name' half of a missing-property error, derived
    from the LIVE corpus (never a hardcoded list, which would rot the way
    package-data did in #249).

    `accessor` is the canonical numeric the caller needed ('cost_usd_kg',
    'density_g_cc', ...); only cards that actually carry it are suggested, so a
    suggestion can never walk the caller into the same error twice. Tries the
    caller's word as a CATEGORY first ('aluminum' -> AL6061-T6, ...), then as a
    near-miss CARD name ('nylon' -> Nylon-6/6), then degrades to a generic 'see
    material_list'. Swallows any failure of its own — a hint must never mask the
    error it is decorating."""
    try:
        category, members = _category_members(material, accessor)
    except Exception:
        category, members = None, []
    if members:
        shown = ", ".join(members[:_HINT_MAX])
        if len(members) > _HINT_MAX:
            shown += ", ..."
        return ("or use a Materials-DB name "
                f"(material_list; category {category!r} → {shown})")
    try:
        near = _near_cards(material, accessor)
    except Exception:
        near = []
    if near:
        shown = ", ".join(near[:_HINT_MAX])
        if len(near) > _HINT_MAX:
            shown += ", ..."
        return f"or use a Materials-DB name (material_list; did you mean {shown}?)"
    # A card that EXISTS but lacks this property is a different situation, and
    # "use a Materials-DB name" reads as nonsense to someone who just did. Say
    # what is actually missing, and point at the cards in its own category that
    # have it (which is where a substitute would come from).
    try:
        card, read = get(str(material)), _reader({})
        siblings = [c["name"] for c in
                    list_materials(card.get("category"))["materials"]
                    if read(get(c["name"]), accessor) is not None]
    except Exception:
        card, siblings = None, []
    if card is not None:
        detail = (f" (cards in category {card.get('category')!r} that have it: "
                  + ", ".join(siblings[:_HINT_MAX]) + ")") if siblings else ""
        return (f"and note {card['name']!r} IS in the Materials DB but carries no "
                f"{accessor}{detail}")
    return "or use a Materials-DB name (see material_list)"
