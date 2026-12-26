"""Design-for-Cost (DfC) — turn a part volume + material into a unit-cost rollup.

Pure-Python, FreeCAD-free. Simulation family 9 (``docs/SIMULATION_TOOLS.md``):
the cost counterpart to the DfX cluster. Feed it an explicit material volume (mm³,
e.g. from ``mass_properties``) plus a material name and a process, and it returns a
per-unit cost with a material / process / tooling breakdown that drops into a BOM
or a merge gate. Density and price are read from the Materials DB
(``ankusdrive_analysis.materials``) by name, with explicit overrides and documented
fallbacks so every call works standalone — an unknown material with no override
raises (no silent default).

Method (heuristic, documented in the function):
    cost_estimate — material cost (volume·density·price) + a per-process machine-
                    time model + amortized tooling/setup over the lot quantity

Two optional inputs added by the production-readiness epic (#229), both defaulting
to today's behaviour byte-for-byte:

* ``tolerance_class`` (#235) scales the TABLE machine time by the shared
  tolerance–cost curve — the gradient that makes a design pay for precision it
  didn't need.
* ``machine_time_hr`` (#231) replaces the order-of-magnitude table outright with a
  time a real model computed (``cnc_time_estimate``), and tightens the rollup's
  declared band to that model's.

Units: volume mm³, density kg/m³, price USD/kg, machine rate USD/hr, time min/hr,
mass kg, cost USD — matching the rest of ``analysis/``. See
``docs/SIMULATION_EXAMPLES.md`` §9 for the worked toys.
"""
from __future__ import annotations

import math

from . import materials, plausibility, tolerance_cost
from ._digits import sig


# --- shared helper ------------------------------------------------------------

def _mat_value(material: str | None, accessor: str):
    """Pull a canonical numeric (e.g. 'density_kg_m3') from the Materials DB, or
    None if the material/property is unknown. Never raises on a missing material."""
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


# --- the missing-density/price error message (issue #238) ---------------------
#
# Both exits out of "I have no number for this material" must be named, because an
# agent can only take the exit the message tells it about: pass the override, or
# name a real card. The dead end #238 filed was a message that named one exit and
# a wrapper that didn't expose it.
#
# The corpus-derived half now lives in materials.exit_hint — #264 found
# slice_estimate raising the identical unfollowable error, so the hint belongs next
# to the corpus it reads rather than in whichever analysis module happened to need
# it first.

_material_exit_hint = materials.exit_hint


# --- per-process machine-time model -------------------------------------------

# Order-of-magnitude machine-time factors in hours of cutting/forming per cm³ of
# part volume (i.e. per 1000 mm³). Subtractive CNC removes stock slowly; net-shape
# injection/casting fills a cavity in seconds; FDM extrudes a moderate bead. These
# only seed a screen — calibrate to a real shop rate before trusting an absolute
# number. The *ratios* between processes are what the rollup leans on.
_PROCESS_HR_PER_CM3 = {
    "cnc":       3.0e-3,   # slow: chip-by-chip material removal
    "fdm":       8.0e-4,   # extrusion / 3d print
    "casting":   2.0e-4,   # near-net-shape pour
    "injection": 5.0e-5,   # fast: cavity fill + cycle time
}
_PROCESS_DEFAULT = "cnc"

# The declared band on the rollup. The default table is order-of-magnitude; a
# machine time supplied by a real model (cnc_time_estimate) carries its own, much
# tighter one, and the rollup must not keep claiming ±100 % once the dominant
# unknown has been measured.
_TABLE_BAND_PCT = 100.0
_SUPPLIED_TIME_BAND_PCT = 50.0


# --- cost rollup --------------------------------------------------------------

def cost_estimate(
    volume_mm3: float,
    material: str,
    process: str = "cnc",
    quantity: int = 1,
    tooling_usd: float = 0.0,
    machine_rate_usd_hr: float = 60.0,
    setup_min: float = 10.0,
    scrap_fraction: float = 0.0,
    density_kg_m3: float | None = None,
    price_usd_kg: float | None = None,
    tolerance_class=None,
    machine_time_hr: float | None = None,
    machine_time_band_pct: float | None = None,
    stock_volume_mm3: float | None = None,
) -> dict:
    """Roll up the per-unit cost of one machined/molded part (Design for Cost).

    Material cost is the exact anchor:
        mass_kg       = volume_mm3 · 1e-9 · density        (density kg/m³)
        material_cost = bought_kg · price · (1 + scrap_fraction)
    where bought_kg is ``mass_kg``, or the billet's mass when ``stock_volume_mm3`` is
    given (cnc: ``cnc_time_estimate`` returns it). A machined part is paid for as the
    billet, so for cnc without it the result warns that only the net part is priced,
    and the table time, which knows neither the chips nor the alloy, warns too.
    Density and price come from the Materials DB (``density_kg_m3`` / ``cost_usd_kg``
    accessors) unless overridden by the ``density_kg_m3`` / ``price_usd_kg`` params.
    A material that is unknown *or* lacks density/price, with no override, raises
    ValueError — there is no silent default. That error names BOTH exits (#238):
    the override, and the real Materials-DB cards in the category the caller typed
    ('aluminum' is a category, not a card → AL6061-T6, AL7075-T6, …).

    Process cost uses a per-process machine-time heuristic (``_PROCESS_HR_PER_CM3``,
    cnc slow → injection fast): machine_time_hr scales with part volume, and one-
    time setup is amortized over the lot:
        machine_time_hr = volume_cm3 · factor(process)
        process_cost    = (setup_min/60)/quantity · rate + machine_time_hr · rate
    Tooling is amortized the same way: tooling_amortized = tooling_usd / quantity.
    Hence ``unit_cost`` falls monotonically as quantity rises whenever there is any
    fixed cost (tooling or setup) to spread.

        unit_cost = material_cost + process_cost + tooling_amortized

    **Tolerance (issue #235, optional).** ``tolerance_class`` — an IT grade, e.g.
    ``'IT7'`` or ``7`` — scales the table machine time by the shared tolerance–cost
    curve (:func:`ankusdrive_analysis.tolerance_cost.time_factor`): holding a grade
    tighter than the process's natural capability buys slower finish passes, spring
    passes, in-process gauging and sometimes a whole secondary operation, and
    roughly doubles cost every 1.5 grades. ``None`` (the default) leaves the factor
    at exactly 1.0, so every pre-#235 call returns exactly what it always did.

    **A real machine time (issue #231, optional).** ``machine_time_hr`` replaces
    the ``_PROCESS_HR_PER_CM3`` table with a time an actual model computed —
    ``cycle_time_hr`` from ``cnc_time_estimate``, NOT its ``machine_time_hr``, which
    already holds the setup this rollup spreads over the lot — and
    the rollup's ``band_pct`` drops from 100 to that model's band (``50`` by
    default, or ``machine_time_band_pct``). The tolerance factor is then NOT applied
    on top: ``cnc_time_estimate`` takes its own ``tolerance_class`` and applies the
    same curve, so scaling again here would charge for the same precision twice.
    ``breakdown.tolerance_applied`` records which of the two happened.

    Fidelity (``SIMULATION_NEXT.md`` contract): ``material_cost`` is exact given
    its density/price inputs. With the default table the machine time is
    order-of-magnitude, so the rollup carries ``fidelity = "correlation"`` with
    ``band_pct = 100`` — trust the *ratios* between processes and quantities, not
    the absolute dollars. Supply ``machine_time_hr`` and the band tightens as above.

    Returns {material_cost, process_cost, tooling_amortized, unit_cost, mass_kg,
    fidelity, band_pct, valid_range_ok (false: density_kg_m3 is not that of the material named; null: it is as light as a melamine foam),
    warnings, breakdown:{volume_mm3, stock_volume_mm3, mass_kg, density_kg_m3,
    price_usd_kg, scrap_fraction, process, machine_time_hr, machine_time_basis,
    base_machine_time_hr, tolerance_class, tolerance_factor, tolerance_applied,
    tolerance_basis, machine_rate_usd_hr, setup_min, quantity, setup_amortized,
    machining_cost, tooling_usd, density_basis, price_basis}}. Raises ValueError on
    a non-positive volume/quantity/machine time, an unknown process or tolerance
    class, or a material with no usable density/price."""
    plausibility.positive(volume_mm3=volume_mm3, stock_volume_mm3=stock_volume_mm3, machine_time_hr=machine_time_hr)
    for name, given in (("tooling_usd", tooling_usd), ("machine_rate_usd_hr", machine_rate_usd_hr), ("setup_min", setup_min),
                        ("price_usd_kg", price_usd_kg or 0.0), ("machine_time_band_pct", machine_time_band_pct or 0.0)):
        if not 0.0 <= given < math.inf:
            raise ValueError(f"{name} must be >= 0, not {given}")
    if not 0.0 <= scrap_fraction <= 1.0:
        raise ValueError(f"scrap_fraction = {scrap_fraction:g} is a fraction of the material bought, 0.1 for 10 %")
    if not 1 <= quantity < math.inf:
        raise ValueError("quantity must be >= 1")
    if stock_volume_mm3 is not None and stock_volume_mm3 < volume_mm3:
        raise ValueError(f"stock_volume_mm3 ({stock_volume_mm3:g}) is smaller than the "
                         f"part it is cut to ({volume_mm3:g})")

    proc = process or _PROCESS_DEFAULT
    if proc not in _PROCESS_HR_PER_CM3:
        raise ValueError(
            f"unknown process {process!r}; choose from {sorted(_PROCESS_HR_PER_CM3)}"
        )

    if density_kg_m3 is not None:
        plausibility.require("density_kg_m3", density_kg_m3, "density_kg_m3")
        light = plausibility.feather(density_kg_m3)
        if light and plausibility.far_from("density_kg_m3", density_kg_m3, _mat_value(material, "density_kg_m3"), material):
            raise ValueError(light)
        density, density_basis = density_kg_m3, "explicit"
    else:
        density = _mat_value(material, "density_kg_m3")
        density_basis = "material"
    if not density or density <= 0:
        raise ValueError(
            f"no density for {material!r} — pass density_kg_m3 (with price_usd_kg "
            f"if the material is also unknown), "
            + _material_exit_hint(material, "density_kg_m3")
        )

    if price_usd_kg is not None:
        price, price_basis = price_usd_kg, "explicit"
    else:
        price = _mat_value(material, "cost_usd_kg")
        price_basis = "material"
    if price is None or price < 0:
        raise ValueError(
            f"no price for {material!r} — pass price_usd_kg (with density_kg_m3 "
            f"if the material is also unknown), "
            + _material_exit_hint(material, "cost_usd_kg")
        )

    # --- material cost (the exact anchor) ---
    mass_kg = volume_mm3 * 1e-9 * density
    bought = stock_volume_mm3 if stock_volume_mm3 is not None else volume_mm3
    material_cost = bought * 1e-9 * density * price * (1.0 + scrap_fraction)
    known = _mat_value(material, "density_kg_m3")
    doubt = plausibility.far_from("density_kg_m3", density, known, material, "kg/m3")
    light = None if doubt or density_kg_m3 is None or known else plausibility.feather(density)
    warnings = [w for w in (doubt, light) if w]
    if proc == "cnc" and stock_volume_mm3 is None:
        warnings.append("material_cost prices the net part, not the billet it is cut "
                        "from; pass stock_volume_mm3 (cnc_time_estimate returns it)")

    if stock_volume_mm3 is not None and stock_volume_mm3 > 100.0 * volume_mm3:
        warnings.append(f"the billet is {stock_volume_mm3 / volume_mm3:.3g} times the part: check that both volumes are in mm3")

    # --- process cost: machining time + amortized setup ---
    # The tolerance factor is computed either way so the breakdown always says what
    # the declared class would have cost, even when it is not the thing applied.
    tol = tolerance_cost.time_factor(tolerance_class, process=proc)
    volume_cm3 = volume_mm3 / 1000.0
    base_time_hr = volume_cm3 * _PROCESS_HR_PER_CM3[proc]
    if machine_time_hr is not None:
        # A supplied time already reflects its own tolerance class (see docstring):
        # applying the factor again would double-charge for the same precision.
        machine_time_hr = float(machine_time_hr)
        time_basis = "supplied"
        tolerance_applied = False
        band_pct = float(machine_time_band_pct
                         if machine_time_band_pct is not None
                         else _SUPPLIED_TIME_BAND_PCT)
    else:
        machine_time_hr = base_time_hr * tol["factor"]
        time_basis = "table"
        tolerance_applied = tolerance_class is not None
        band_pct = _TABLE_BAND_PCT
        if proc == "cnc":
            warnings.append(
                "the table time scales with the part's own volume and ignores the "
                "material and the metal removed: a part hogged from a hard billet can "
                "take 50 times longer. Use cnc_time_estimate and pass its cycle_time_hr "
                "as machine_time_hr")
    machining_cost = machine_time_hr * machine_rate_usd_hr
    setup_amortized = (setup_min / 60.0) / quantity * machine_rate_usd_hr
    process_cost = setup_amortized + machining_cost

    # --- tooling amortized over the lot ---
    tooling_amortized = tooling_usd / quantity
    if proc in ("injection", "casting") and tooling_usd <= 0:
        warnings.append(
            f"tooling_usd is 0: the {proc} mould is not in unit_cost. Every $1000 of "
            f"tooling adds ${1000.0 / quantity:.4g} per part at quantity {quantity}")

    unit_cost = material_cost + process_cost + tooling_amortized

    return {
        "material_cost": sig(material_cost, 4),
        "process_cost": sig(process_cost, 4),
        "tooling_amortized": sig(tooling_amortized, 4),
        "unit_cost": sig(unit_cost, 4),
        "mass_kg": sig(mass_kg, 6),
        # SIMULATION_NEXT.md fidelity contract: with the default table the
        # process-time model is an order-of-magnitude screen, so the rollup is a
        # focusing estimate, not a gate. material_cost alone is exact given its
        # inputs. A supplied machine_time_hr tightens the band (see docstring).
        "fidelity": "correlation",
        "band_pct": band_pct,
        "valid_range_ok": None if light else doubt is None,
        "warnings": warnings,
        "breakdown": {
            "volume_mm3": sig(volume_mm3, 3),
            "stock_volume_mm3": (sig(stock_volume_mm3, 3)
                                 if stock_volume_mm3 is not None else None),
            "mass_kg": sig(mass_kg, 6),
            "density_kg_m3": round(density, 2),
            "price_usd_kg": sig(price, 4),
            "scrap_fraction": scrap_fraction,
            "process": proc,
            "machine_time_hr": sig(machine_time_hr, 6),
            "machine_time_basis": time_basis,
            "base_machine_time_hr": sig(base_time_hr, 6),
            "tolerance_class": tolerance_class,
            "tolerance_factor": tol["factor"],
            "tolerance_applied": tolerance_applied,
            "tolerance_basis": tol["basis"],
            "machine_rate_usd_hr": machine_rate_usd_hr,
            "setup_min": setup_min,
            "quantity": quantity,
            "setup_amortized": sig(setup_amortized, 4),
            "machining_cost": sig(machining_cost, 4),
            "tooling_usd": tooling_usd,
            "density_basis": density_basis,
            "price_basis": price_basis,
        },
    }
