"""Design-for-X heuristics — grade a design against a downstream process.

Pure-Python, FreeCAD-free. Simulation family 9 (``docs/SIMULATION_TOOLS.md``):
the closed-form, geometry-free counterpart to the face-tagging DfX tools. Each
check takes **explicit** inputs (face descriptors, part/fastener counts, a
bounding box) — exactly like ``tolerance.py`` takes an explicit dimension chain —
and returns a small dict of rounded numbers with a `pass`/`score`, so it drops
straight into a merge gate. Where a property is wanted it is read from the
Materials DB (``ankusdrive_analysis.materials``) by name with explicit-override
params and documented fallbacks; an unknown material with no override raises
ValueError (no silent default).

Methods (handbook heuristics, documented per function):
    dfm_check   — manufacturability screen: draft / undercut / min-wall (DfM)
    dfa_check   — Boothroyd-Dewhurst-lite assembly efficiency / score (DfA)
    pack_check  — carton fit + dimensional (volumetric) weight (packaging)

Lengths are mm, masses grams, temperatures °C — matching the rest of
``analysis/``. See ``docs/SIMULATION_EXAMPLES.md`` §9 for the worked toys.
"""
from __future__ import annotations

import math

from . import materials
from . import plausibility as P


# --- shared helper ------------------------------------------------------------

def _mat_value(material: str | None, accessor: str):
    """Pull a canonical numeric (e.g. 'density_g_cc') from the Materials DB, or
    None if the material/property is unknown. Never raises on a missing
    material — callers turn a missing override+lookup into a ValueError."""
    if not material:
        return None
    try:
        card = materials.get(material)
    except materials.MaterialNotFound:
        return None
    try:
        return materials.numeric(card, accessor)
    except KeyError:
        return None


# --- 1. DfM: manufacturability ------------------------------------------------

# Default minimum wall thickness (mm) by process — order-of-magnitude handbook
# values for a manufacturability *screen*, not a process spec. Injection moulding
# wants the thickest wall (flow/sink), CNC the thinnest (rigidity-limited). Casting has
# no default: sand, investment and die casting differ by a factor of five.
_MIN_WALL_MM = {
    "injection": 1.0,
    "casting": None,
    "cnc": 0.8,
    "sheet": 0.8,
    "fdm": 0.8,
    "sla": 0.5,
    "sls": 0.8,
}

#: Processes that pull the part off a rigid mould: the only ones draft and undercut
#: are rules of. A cutter, a brake or a printer does not care about draft.
MOULDED = ("injection", "casting")


def min_wall(process: str, override: float | None = None) -> float:
    """The wall limit for ``process``. Raises on an unknown process, and for casting
    without an ``override``."""
    if process not in _MIN_WALL_MM:
        raise ValueError(f"unknown process {process!r}; choose from "
                         f"{', '.join(sorted(_MIN_WALL_MM))}")
    limit = override if override is not None else _MIN_WALL_MM[process]
    if limit is None:
        raise ValueError("casting has no default minimum wall; pass min_wall_mm (about "
                         "1 for die or investment casting, 3 to 5 for sand)")
    if not 0.0 <= limit < math.inf:
        raise ValueError(f"min_wall_mm must be >= 0 and finite, not {limit}")
    return float(limit)


def dfm_check(
    faces: list,
    pull_axis: str = "+z",
    process: str = "injection",
    min_wall_mm: float | None = None,
    min_draft_deg: float = 1.0,
    sheet: dict | None = None,
) -> dict:
    """Screen a part for manufacturability against a pull/tool axis.

    ``faces`` is a list of ``{name, draft_deg, wall_mm (optional)}``. ``draft_deg``
    is the face's draft relative to ``pull_axis``: 0 is a vertical wall that needs
    draft to release; a negative value is a re-entrant / undercut face (a side
    hole, a snap hook) that no straight pull can free.

    - ``draft_violations``  — faces with ``0 <= draft_deg < min_draft_deg``.
    - ``undercut_faces``    — faces with ``draft_deg < 0``.
    - ``min_wall_violations`` — faces carrying a ``wall_mm`` below ``min_wall_mm``.

    Draft and undercut are graded for ``injection`` and ``casting`` only (:data:`MOULDED`).
    ``min_wall_mm`` defaults by ``process`` (:func:`min_wall`). ``score`` is
    ``1 - (#violations / max(#faces, 1))`` and ``pass`` is true only when nothing is
    flagged. ``findings`` says for each what was measured, against what limit, and
    ``at_mm`` when the descriptor carries it.

    ``sheet`` opts a sheet-metal part into the press-brake rules: either a finished
    ``sheetmetal.check`` result, or ``{thickness_mm, material?, bends: [...],
    holes: [...], interferences: [...], min_flange_t?, hole_to_bend_t?}``, graded by
    ``sheetmetal.check_bends``. Its failures gate ``pass``; ``score`` stays a
    face-coverage ratio.

    Returns {process, pull_axis, min_wall_mm, draft_violations, undercut_faces,
    min_wall_violations, findings, score, pass, sheet?}."""
    min_wall_mm = min_wall(process, min_wall_mm)
    if not 0.0 <= min_draft_deg < 90.0:
        raise ValueError(f"min_draft_deg must be finite, from 0 to 90, not {min_draft_deg}")
    for f in faces:
        for k in ("draft_deg", "wall_mm"):
            if f.get(k) is not None and not math.isfinite(f[k]):
                raise ValueError(f"{f.get('name')}: {k} must be finite, not {f[k]}")

    graded = ("draft_deg", "wall_mm") if process in MOULDED else ("wall_mm",)
    if faces and sheet is None and not any(f.get(k) is not None for f in faces for k in graded):
        raise ValueError(f"nothing to grade: for {process} each face needs "
                         f"{' or '.join(graded)}")

    draft_violations: list = []
    undercut_faces: list = []
    min_wall_violations: list = []
    findings: list = []

    def flag(kept, f, code, value, limit, at="at_mm"):
        kept.append(f.get("name"))
        findings.append({"code": code, "severity": "fail", "feature": f.get("name"),
                         "value": round(value, 4), "limit": limit,
                         **({"at_mm": f[at]} if f.get(at) else {})})

    for f in faces:
        draft = f.get("draft_deg")
        wall = f.get("wall_mm")
        if draft is not None and process in MOULDED:
            if draft < 0:
                flag(undercut_faces, f, "undercut", f.get("blocked_fraction", 1.0), 0.0,
                     "blocked_at_mm")
            elif draft < min_draft_deg - 1e-6:
                flag(draft_violations, f, "draft", draft, min_draft_deg)
        if wall is not None and wall < min_wall_mm - 1e-6:
            flag(min_wall_violations, f, "thin_wall", wall, min_wall_mm)

    score = 1.0 - len(findings) / max(len(faces), 1)
    result = {
        "process": process,
        "pull_axis": pull_axis,
        "min_wall_mm": round(min_wall_mm, 3),
        "draft_violations": draft_violations,
        "undercut_faces": undercut_faces,
        "min_wall_violations": min_wall_violations,
        "findings": findings,
        "score": round(score, 3),
        "pass": not findings,
    }
    if sheet is not None:
        # One implementation of the press-brake rules, two front doors. Imported
        # here rather than at module load so `analysis` stays importable without
        # touching the sheet-metal core.
        from .sheetmetal import check_bends
        kw = {k: float(sheet[k]) for k in ("min_flange_t", "hole_to_bend_t")
              if sheet.get(k) is not None}
        sub = sheet if "fail_count" in sheet else check_bends(
            sheet.get("bends") or [], sheet["thickness_mm"],
            material=sheet.get("material"), holes=sheet.get("holes"),
            interferences=sheet.get("interferences"), **kw)
        result["sheet"] = sub
        result["pass"] = result["pass"] and sub["ok"]
    return result


# --- 2. DfA: assembly efficiency ----------------------------------------------

def dfa_check(
    part_count: int,
    fastener_count: int = 0,
    unique_part_count: int | None = None,
    insertion_axes: int = 1,
    symmetric_fraction: float = 0.0,
) -> dict:
    """Grade an assembly's design-for-assembly (Boothroyd-Dewhurst-lite).

    ``unique_part_count`` is the theoretical minimum number of parts, NOT the number of
    distinct part numbers: count a part only if it must move relative to the others, be
    of a different material, or come apart for assembly or service. Else 1 (the
    Boothroyd ideal — one monolithic part). ``assembly_efficiency`` is the ratio
    ratio ``theoretical_min / (part_count + fastener_count)``: fewer parts and
    fasteners for the same function score higher. ``handling_difficulty`` follows
    ``insertion_axes`` (1 -> 'low', 2-3 -> 'medium', >=4 -> 'high'), nudged up one
    band when fewer than half the parts are symmetric. ``symmetry_score`` is just
    the symmetric fraction.

    ``assembly_score`` is in [0, 1] and **decreases monotonically** as part_count
    or fastener_count rises: it is the efficiency ratio scaled by a handling
    penalty, so adding any part or fastener can only lower it.

    Fidelity (``SIMULATION_NEXT.md`` contract): the grade is a Boothroyd-style
    ordinal index for *comparing variants*, not a measured quantity, so it carries
    ``fidelity = "correlation"`` with ``band_pct = None`` (no physical scatter band
    exists — rank with it, don't gate on the absolute value).

    Returns {part_count, fastener_count, insertion_axes, handling_difficulty,
    assembly_efficiency, assembly_score, symmetry_score, fidelity, band_pct}.
    Raises ValueError on a non-positive part_count, negative counts or a symmetric_fraction
    outside 0 to 1."""
    if part_count <= 0:
        raise ValueError("part_count must be > 0")
    if fastener_count < 0:
        raise ValueError("fastener_count must be >= 0")
    if unique_part_count is not None and not 1 <= unique_part_count <= part_count:
        raise ValueError(
            f"unique_part_count ({unique_part_count}) must be between 1 and part_count "
            f"({part_count}): it is the theoretical minimum number of parts")
    if insertion_axes < 1:
        raise ValueError("insertion_axes must be >= 1")

    theoretical_min = unique_part_count if unique_part_count is not None else 1
    total_ops = part_count + fastener_count
    assembly_efficiency = theoretical_min / total_ops

    sym = float(symmetric_fraction)
    if not 0.0 <= sym <= 1.0:
        raise ValueError(f"symmetric_fraction = {sym:g} is a fraction from 0 to 1, not percent")

    if insertion_axes >= 4:
        band = "high"
    elif insertion_axes >= 2:
        band = "medium"
    else:
        band = "low"
    # asymmetric parts (less than half symmetric) make handling harder: bump up
    # one band.
    if sym < 0.5:
        band = {"low": "medium", "medium": "high", "high": "high"}[band]

    # handling penalty in (0, 1]: 'low' -> 1.0, 'medium' -> 0.8, 'high' -> 0.6,
    # eased back up by the symmetric fraction (symmetric parts feed/orient easily).
    penalty = {"low": 1.0, "medium": 0.8, "high": 0.6}[band]
    handling = penalty + (1.0 - penalty) * sym

    # assembly_score = efficiency * handling. efficiency strictly decreases as
    # total_ops (part_count + fastener_count) rises, and handling is independent
    # of the counts, so the product is monotone non-increasing in each count.
    assembly_score = assembly_efficiency * handling
    return {
        "part_count": part_count,
        "fastener_count": fastener_count,
        "insertion_axes": insertion_axes,
        "handling_difficulty": band,
        "assembly_efficiency": round(assembly_efficiency, 4),
        "assembly_score": round(assembly_score, 4),
        "symmetry_score": round(sym, 4),
        # SIMULATION_NEXT.md fidelity contract: an ordinal ranking index — no
        # literature scatter band applies, hence band_pct None.
        "fidelity": "correlation",
        "band_pct": None,
    }


# --- 3. packaging: carton fit + dimensional weight ----------------------------

def pack_check(
    part_bbox_mm: list,
    carton_mm: list,
    mass_g: float,
    dim_factor: float = 5000.0,
) -> dict:
    """Check a part against a shipping carton and compute billable weight.

    ``part_bbox_mm`` and ``carton_mm`` are ``[l, w, h]`` in mm. ``fits`` is true
    when each sorted part dimension is <= the matching sorted carton dimension
    (so the part may be re-oriented to fit). ``void_fraction`` is
    ``1 - vol(part)/vol(carton)`` when it fits, else None.

    ``dim_weight_kg`` is the carrier volumetric weight: ``vol(carton in cm) /
    dim_factor`` (default divisor 5000, the common metric DIM factor).
    ``actual_mass_kg`` is ``mass_g / 1000``. ``billable_weight_kg`` is the larger
    of the two — what a carrier actually charges.

    Returns {fits, void_fraction, dim_weight_kg, actual_mass_kg,
    billable_weight_kg, pass, warnings, valid_range_ok}. valid_range_ok and pass are
    false when the part would be denser than osmium, the carton over 15 m long or dim_factor
    not a metric one.
    Raises ValueError on a non-positive carton dimension or negative mass."""
    if len(part_bbox_mm) != 3 or len(carton_mm) != 3:
        raise ValueError("part_bbox_mm and carton_mm must each be [l, w, h]")
    for name, size in (("part_bbox_mm", part_bbox_mm), ("carton_mm", carton_mm)):
        for side in size:
            P.positive(**{name: side})
    P.positive(dim_factor=dim_factor)
    if not 0.0 <= mass_g < math.inf:
        raise ValueError(f"mass_g must be >= 0, not {mass_g}")

    part_sorted = sorted(part_bbox_mm)
    carton_sorted = sorted(carton_mm)
    fits = all(p <= c for p, c in zip(part_sorted, carton_sorted))
    why, soft = [], []
    # g/mm3 to kg/m3; the bounding box is the most room the part can take
    density = mass_g / (part_bbox_mm[0] * part_bbox_mm[1] * part_bbox_mm[2]) * 1e6
    if density > P.BANDS["density_kg_m3"][1]:
        why.append(f"{mass_g:g} g in {part_bbox_mm} mm is denser than any metal ({density:.3g} kg/m3; osmium is 22600): check "
                   "that part_bbox_mm is in mm and mass_g in g")
    elif 0.0 < density < 5.0:
        soft.append(f"{mass_g:g} g in {part_bbox_mm} mm is lighter than foam ({density:.2g} kg/m3): if the part is no open frame, "
                    "mass_g is g, not kg")
    if max(carton_mm) > 15000.0:                    # the longest shipping container is 13.7 m
        why.append(f"carton_mm = {carton_mm} is longer than a shipping container: check that it is in mm")
    if not 1000.0 <= dim_factor <= 10000.0:         # carriers use 4000 to 7000 cm3/kg
        why.append(f"dim_factor = {dim_factor:g} is not in cm3/kg, 5000 or 6000 for most carriers: 139 and 166 are for "
                   "inches and pounds")

    part_vol = part_bbox_mm[0] * part_bbox_mm[1] * part_bbox_mm[2]
    carton_vol = carton_mm[0] * carton_mm[1] * carton_mm[2]
    void_fraction = (1.0 - part_vol / carton_vol) if fits else None

    # dimensional (volumetric) weight: carrier carton volume in cm^3 / DIM factor.
    carton_vol_cm3 = carton_vol / 1000.0  # mm^3 -> cm^3
    dim_weight_kg = carton_vol_cm3 / dim_factor
    actual_mass_kg = mass_g / 1000.0
    billable_weight_kg = max(actual_mass_kg, dim_weight_kg)
    return P.disown({
        "fits": fits,
        "void_fraction": (round(void_fraction, 4) if void_fraction is not None else None),
        "dim_weight_kg": round(dim_weight_kg, 4),
        "actual_mass_kg": round(actual_mass_kg, 4),
        "billable_weight_kg": round(billable_weight_kg, 4),
        "pass": fits,
        "warnings": soft,
    }, why)
