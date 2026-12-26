"""Column-buckling screen — Euler + Johnson, the closed-form twin of fem_buckling.

Pure-Python, FreeCAD-free. A Tier-A screening estimator from
``docs/SIMULATION_NEXT.md``: fills the same gap for ``fem_buckling`` that
``beam_modal`` fills for ``fem_modal`` — an exact handbook answer to gate the
eigenvalue solve against, and a 10 ms screen before any mesh.

Slender columns buckle elastically (Euler):  σ_cr = π²·E/λ²,  λ = K·L/r.
Stocky columns yield first; the Johnson parabola blends the two:
σ_cr = σ_y·[1 − σ_y·λ²/(4π²E)] for λ below the transition slenderness
λ_t = √(2π²E/σ_y) — at λ_t both formulas give exactly σ_y/2 (the built-in
continuity identity). K from the end condition: pinned-pinned 1.0,
fixed-free 2.0, fixed-pinned 0.699, fixed-fixed 0.5 (theoretical values —
real connections justify the conservative AISC-recommended K, which is on the
caller). Both formulas are exact closed forms; ``fidelity="exact"``.
Lengths mm, stresses MPa, loads N.
"""
from __future__ import annotations

import math

from . import material_trust, materials, plausibility
from ._digits import sig

# theoretical effective-length factors
_K_FACTORS = {
    "pinned_pinned": 1.0,
    "fixed_free": 2.0,
    "fixed_pinned": 0.699,
    "fixed_fixed": 0.5,
}


def _section(width_mm, height_mm, diameter_mm, area_mm2, i_min_mm4):
    """(area, I_min) for a solid rectangle / circle, or explicit values. Buckling
    always picks the WEAK axis, so a rectangle uses I = w·h³/12 with h the
    thinner dimension."""
    if area_mm2 is not None or i_min_mm4 is not None:
        if not (area_mm2 and i_min_mm4):
            raise ValueError("explicit section needs positive area_mm2 AND i_min_mm4")
        plausibility.positive(area_mm2=area_mm2, i_min_mm4=i_min_mm4)
        return float(area_mm2), float(i_min_mm4)
    if diameter_mm is not None:
        plausibility.positive(diameter_mm=diameter_mm)
        a = math.pi * diameter_mm ** 2 / 4.0
        return a, math.pi * diameter_mm ** 4 / 64.0
    if width_mm and height_mm:
        plausibility.positive(width_mm=width_mm, height_mm=height_mm)
        thick, thin = max(width_mm, height_mm), min(width_mm, height_mm)
        return thick * thin, thick * thin ** 3 / 12.0
    raise ValueError(
        "give a section: width_mm+height_mm, diameter_mm, or area_mm2+i_min_mm4")


def _section_doubts(area, i_min, slenderness, p_cr, load_n) -> list:
    """Why a section given as numbers is of no column, for a table in cm2 and cm4 looks the same."""
    shape = math.sqrt(i_min / area) / math.sqrt(area)
    # over the root of the area, the radius of gyration is 0.28 for a round bar, 6 for a 1 m tube of 1 mm wall and 9 for a lattice
    # mast; it is 0.0091 for a metre's width of 1 mm sheet
    if not 0.0075 <= shape <= 15.0:
        return [f"a radius of gyration of {math.sqrt(i_min / area):.4g} mm with an area of {area:.4g} mm2 is of no section. Check the units: "
                "1 cm2 is 100 mm2 and 1 cm4 is 10000 mm4. A thin sheet goes in by its width_mm and height_mm"]
    # a table read in cm makes the slenderness ten times what it is, and a tent pole has 1000: the load tells them apart, for the
    # table's column then holds 1e-4 of what it should
    if slenderness > 500.0 and (load_n is None or p_cr < 0.01 * load_n):
        return [f"a slenderness of {slenderness:.4g} is a thin rod's or tube's, for columns stay under 200. Check the units of the section: "
                "1 cm2 is 100 mm2 and 1 cm4 is 10000 mm4. If they are right, give load_n, or a solid rod's diameter_mm"]
    return []


def _resolve(explicit, material, accessor, what):
    if explicit is not None:
        plausibility.positive(**{what: explicit})
        return float(explicit)
    if material:
        try:
            val = materials.numeric(materials.get(material), accessor)
        except (materials.MaterialNotFound, KeyError):
            val = None
        if val:
            return val
    raise ValueError(f"provide {what} or a material that carries it")


def beam_buckling(
    length_mm: float,
    end_condition: str = "pinned_pinned",
    width_mm: float | None = None,
    height_mm: float | None = None,
    diameter_mm: float | None = None,
    area_mm2: float | None = None,
    i_min_mm4: float | None = None,
    youngs_gpa: float | None = None,
    yield_mpa: float | None = None,
    material: str | None = None,
    load_n: float | None = None,
) -> dict:
    """Exact column-buckling screen (Euler + Johnson, no solver) — the closed-form
    twin the CalculiX ``fem_buckling`` eigen-solve is gated against (the pairing
    ``beam_modal`` ↔ ``fem_modal`` already has). Section: ``width_mm``+``height_mm``
    (solid rectangle, weak axis taken automatically), ``diameter_mm`` (solid round),
    or explicit ``area_mm2``+``i_min_mm4``. E / σ_y from ``youngs_gpa`` /
    ``yield_mpa`` or a Materials-DB ``material``. ``end_condition``: 'pinned_pinned'
    | 'fixed_free' | 'fixed_pinned' | 'fixed_fixed' (theoretical K). With ``load_n``
    the safety factor P_cr/P is returned.

    Slenderness λ = K·L/r against the transition λ_t = √(2π²E/σ_y): Euler
    σ_cr = π²E/λ² above (``governing="euler"``), Johnson parabola
    σ_y·[1 − σ_y·λ²/(4π²E)] below (``governing="johnson"``); both equal σ_y/2 at
    λ_t exactly. Long-column theory — a very low λ (< ~10) is plain compression
    and is flagged. fidelity="exact"; escalate to ``fem_buckling`` for any
    non-prismatic / non-concentric / built-up case this idealization can't see.

    Returns {end_condition, k_factor, slenderness, transition_slenderness,
    governing, sigma_cr_mpa, p_cr_n, area_mm2, i_min_mm4, radius_gyration_mm,
    safety_factor, fidelity, band_pct, valid_range_ok, warnings, escalate_to}.
    Raises ValueError on a bad end condition, section, or material."""
    plausibility.positive(length_mm=length_mm, load_n=load_n)
    if end_condition not in _K_FACTORS:
        raise ValueError(
            f"unknown end_condition {end_condition!r}; choose from "
            f"{sorted(_K_FACTORS)}")
    k = _K_FACTORS[end_condition]
    area, i_min = _section(width_mm, height_mm, diameter_mm, area_mm2, i_min_mm4)
    e_mpa = _resolve(youngs_gpa, material, "youngs_gpa", "youngs_gpa") * 1e3
    sy = _resolve(yield_mpa, material, "yield_mpa", "yield_mpa")

    r_gyr = math.sqrt(i_min / area)
    lam = k * length_mm / r_gyr
    lam_t = math.sqrt(2.0 * math.pi ** 2 * e_mpa / sy)

    warnings: list[str] = material_trust.given_doubts(material, youngs_gpa=youngs_gpa, yield_mpa=yield_mpa)
    warnings += material_trust.size_doubts(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm, diameter_mm=diameter_mm)
    if lam >= lam_t:
        governing = "euler"
        sigma_cr = math.pi ** 2 * e_mpa / lam ** 2
    else:
        governing = "johnson"
        sigma_cr = sy * (1.0 - sy * lam ** 2 / (4.0 * math.pi ** 2 * e_mpa))
        if lam < 10.0:
            warnings.append(
                f"slenderness {lam:.1f} < 10 — this is plain compression, not a "
                "column; sigma_cr ~ yield")
    p_cr = sigma_cr * area
    if area_mm2 is not None:
        warnings += _section_doubts(area, i_min, lam, p_cr, load_n)
    # not a limit on slenderness: Euler is exact for a 1 mm strip 1 m long (3460)
    if p_cr < 1e-6 * 9.81 * area * length_mm:          # 1000 kg/m3, less than any structural solid
        warnings.append(
            f"slenderness {lam:.3g}: it buckles under less than its own weight, so it is a wire ({r_gyr:.2g} mm radius of "
            f"gyration, {length_mm:g} mm long), not a column (those stay under 200). Check that the section is in mm")

    sf = None
    if load_n is not None:
        sf = p_cr / load_n

    return {
        "end_condition": end_condition,
        "k_factor": k,
        "slenderness": sig(lam, 3),
        "transition_slenderness": sig(lam_t, 3),
        "governing": governing,
        "sigma_cr_mpa": sig(sigma_cr, 4),
        "p_cr_n": sig(p_cr, 2),
        "area_mm2": sig(area, 4),
        "i_min_mm4": sig(i_min, 4),
        "radius_gyration_mm": sig(r_gyr, 4),
        "safety_factor": sig(sf, 3),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "fem_buckling",
    }
