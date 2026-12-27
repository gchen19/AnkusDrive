"""Drop / impact screen — peak G and crush from drop height, by energy balance.

Pure-Python, FreeCAD-free. A Tier-A screening estimator from
``docs/SIMULATION_NEXT.md``: the first question of every drop spec ("1 m onto
concrete — what does the board see?") answered without a dynamics run.

Energy method, exact: a part that falls h and is stopped over a further crush d has
fallen h + d, so m·g·(h + d) = F̄·d. G here is that force over the weight, which is what
an accelerometer on the part reads:

    G_avg  = 1 + h / d                  (mass cancels)
    G_peak = pulse_factor · G_avg       (constant-force crush 1.0,
                                         linear spring 2.0, half-sine π/2)
    v_impact = √(2·g·h)                 (exact)

Inverted, a deceleration limit G_lim needs crush d ≥ h/(G_lim/pulse_factor − 1) —
the cushion-sizing form. The pulse factor IS the design choice (an ideal
crumple is twice as gentle as a spring for the same stroke); beyond these
bounding shapes, real cushion-curve data or the transient contact solve
(``impact_dynamics_submit`` — ``analysis/impact_case.py``, issue #311) takes over.
Lengths mm, mass g.

``bar_impact`` is that solve's closed-form twin: St-Venant's elastic bar on a rigid
wall, the one impact problem with an exact answer, plus its bilinear plastic-wave
extension.
"""
from __future__ import annotations

import math

from . import material_trust, materials, plausibility
from ._digits import sig

_G = 9.80665  # m/s^2

_MAX_DROP_MM = 1e5         # 100 m: 44 m/s, and a 1 kg box 100 mm wide, held back by the air, lands at 34
_MIN_DROP_MM = 2.0         # the lowest standard drop is 25 mm (IEC 60068-2-31), and 2 is a 2 m drop given in metres
_MIN_CRUSH_MM = 0.1        # hard parts dent about this much at any strike; thin foam tape gives more
_MAX_G_LIMIT = 1e5         # a gun launch is 1e4 g; no part is rated past this

_PULSE_FACTORS = {
    "constant": 1.0,        # ideal crush / crumple: flat force over the stroke
    "linear_spring": 2.0,   # elastic cushion: force ramps, peak = 2x average
    "half_sine": math.pi / 2.0,
}


def odd_fall(drop_height_mm) -> str | None:
    """Why this is no height to drop a part from, or None."""
    if drop_height_mm is None or _MIN_DROP_MM < drop_height_mm <= _MAX_DROP_MM:
        return None
    if drop_height_mm <= _MIN_DROP_MM:
        return (f"drop_height_mm = {float(drop_height_mm):.4g} is hardly a fall: the lowest standard drop test is 25 mm, and a desk is 750 mm high. "
                "Check the unit: mm, not metres")
    return (f"drop_height_mm = {float(drop_height_mm):.4g} is a fall of {drop_height_mm / 1e3:.4g} m: air drag, which is left out, holds a part back "
            "past 100 m. Check the unit (mm), or give the strike speed to impact_dynamics_submit or bar_impact")


def past_small_strain(velocity_m_s, youngs_mpa, density_kg_m3, yield_mpa=None) -> str | None:
    """Why a small-strain model does not describe this strike, or None. The front strains the face by v / c0, whatever the
    shape. Past 10 % nothing is at small strain. With no yield given, a stiff solid (40 GPa and up, as metals are) is held to
    0.5 %, where a metal's yield is read (ISO 6892-1, Rt0.5)."""
    c0 = math.sqrt(youngs_mpa * 1e6 / density_kg_m3)
    strain, blind = velocity_m_s / c0, youngs_mpa >= 40e3 and yield_mpa is None
    if not strain > (0.005 if blind else 0.1):
        return None
    return (f"a strike at {velocity_m_s:.4g} m/s strains the face by {100 * strain:.2g} % ({velocity_m_s:.4g} over the wave speed {c0:.4g} m/s), "
            + ("where nearly every metal has yielded, and no yield_mpa was given: give it, or a material. " if blind else
               "and past 10 % this small-strain model does not hold. ")
            + "velocity_m_s is in m/s; a 1 m drop lands at 4.4")


def contradictions(card: dict, material, **given) -> list:
    """Why values given explicitly are not those of the ``material`` named beside them, whose card is ``card``."""
    unit = {"youngs_mpa": "MPa", "youngs_gpa": "GPa", "density_kg_m3": "kg/m3", "yield_mpa": "MPa"}
    return [w for k, v in given.items() if card
            and (w := plausibility.far_from(k, v, materials.numeric(card, k), material, unit[k]))]


def drop_impact(
    drop_height_mm: float,
    crush_distance_mm: float | None = None,
    deceleration_limit_g: float | None = None,
    pulse: str = "linear_spring",
    mass_g: float | None = None,
) -> dict:
    """Drop/impact screen by exact energy balance (no solver). Give
    ``crush_distance_mm`` (the available cushion/crumple stroke) to get the
    deceleration, OR ``deceleration_limit_g`` (the fragility spec) to get the
    required stroke — exactly one of the two. ``pulse`` bounds the pulse shape:
    'constant' (ideal crush) | 'linear_spring' (elastic cushion) | 'half_sine'.
    Mass cancels from every G; ``mass_g`` only adds peak_force_n and energy_j.

    G_avg = 1 + h/d (force over weight) and v = √(2gh) are exact (fidelity="exact"); the pulse factor is
    a stated idealization, not scatter, so band_pct is None. The stroke-mode
    pulse duration is the constant-force value t = 2d/v (other pulses are
    within ~25 % of it). Where the part is stressed, and what an edge or corner
    strike changes, is ``escalate_to='impact_dynamics_submit'``.

    Returns {drop_height_mm, impact_velocity_m_s, pulse, pulse_factor,
    crush_distance_mm, g_avg, g_peak, pulse_duration_ms, deceleration_limit_g,
    required_crush_mm, energy_j, peak_force_n, fidelity, band_pct,
    valid_range_ok, warnings, escalate_to}. Raises ValueError unless exactly one
    of crush_distance_mm / deceleration_limit_g is given (positive), or on an
    unknown pulse."""
    _positive(drop_height_mm=drop_height_mm, crush_distance_mm=crush_distance_mm,
              deceleration_limit_g=deceleration_limit_g, mass_g=mass_g)
    if pulse not in _PULSE_FACTORS:
        raise ValueError(
            f"unknown pulse {pulse!r}; choose from {sorted(_PULSE_FACTORS)}")
    if (crush_distance_mm is None) == (deceleration_limit_g is None):
        raise ValueError(
            "give exactly one of crush_distance_mm (-> deceleration) or "
            "deceleration_limit_g (-> required crush)")
    factor = _PULSE_FACTORS[pulse]
    h = drop_height_mm
    v = math.sqrt(2.0 * _G * h / 1e3)

    warnings: list[str] = []
    g_avg = g_peak = duration_ms = required_crush = None
    if crush_distance_mm is not None:
        g_avg = 1.0 + h / crush_distance_mm      # it goes on falling while it crushes
        g_peak = factor * g_avg
        duration_ms = 2.0 * (crush_distance_mm / 1e3) / v * 1e3  # t = 2d/v
        if crush_distance_mm > h:
            warnings.append(
                "crush stroke exceeds the drop height — a landing this soft is a spring "
                "bounce; check the inputs")
        if crush_distance_mm < _MIN_CRUSH_MM:
            warnings.append(
                f"crush_distance_mm = {crush_distance_mm:.4g} cushions nothing: hard parts dent by about 0.1 mm when they "
                "strike. Check the unit (mm, not metres); for a bare strike use impact_dynamics_submit")
    else:
        if deceleration_limit_g <= factor:
            raise ValueError(
                f"deceleration_limit_g must be above {factor:.3g} for a {pulse} pulse: even a "
                "part set down without falling reads that")
        required_crush = h / (deceleration_limit_g / factor - 1.0)
        g_avg = deceleration_limit_g / factor
        g_peak = deceleration_limit_g
        if deceleration_limit_g > _MAX_G_LIMIT:
            warnings.append(
                f"deceleration_limit_g = {deceleration_limit_g:.3g} stops the part in {required_crush:.2g} mm, a bare strike and no "
                "cushion (a gun launch is 10000 g): give it in g, not m/s2 or mm/s2")

    if odd := odd_fall(h):
        warnings.append(odd)
    mass_kg = mass_g / 1e3 if mass_g is not None else None
    energy = mass_kg * _G * h / 1e3 if mass_kg is not None else None
    peak_force = mass_kg * _G * g_peak if mass_kg is not None else None

    return {
        "drop_height_mm": h,
        "impact_velocity_m_s": sig(v, 4),
        "pulse": pulse,
        "pulse_factor": sig(factor, 4),
        "crush_distance_mm": crush_distance_mm,
        "g_avg": sig(g_avg, 3),
        "g_peak": sig(g_peak, 3),
        "pulse_duration_ms": sig(duration_ms, 3),
        "deceleration_limit_g": deceleration_limit_g,
        "required_crush_mm": sig(required_crush, 3),
        "energy_j": sig(energy, 4),
        "peak_force_n": sig(peak_force, 2),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "impact_dynamics_submit",
    }


def _positive(**values) -> None:
    for name, value in values.items():
        if value is not None and not 0 < value < math.inf:
            raise ValueError(f"{name} must be > 0, not {value}")


def _prop(explicit, material, accessor, what):
    """An explicit value, else ``accessor`` off a Materials-DB card."""
    if explicit is not None:
        if explicit <= 0:
            raise ValueError(f"{what} must be > 0")
        return float(explicit)
    if material:
        try:
            val = materials.numeric(materials.get(material), accessor)
        except (materials.MaterialNotFound, KeyError):
            val = None
        if val:
            return val
    raise ValueError(f"provide {what} or a material that carries it")


def bar_impact(
    velocity_m_s: float,
    length_mm: float,
    youngs_gpa: float | None = None,
    density_kg_m3: float | None = None,
    material: str | None = None,
    area_mm2: float | None = None,
    yield_mpa: float | None = None,
    tangent_mpa: float | None = None,
) -> dict:
    """St-Venant bar impact (no solver) — a uniform bar striking a rigid wall end-on
    at ``velocity_m_s``; the exact twin ``impact_dynamics_submit`` is gated against.

    A compression wave leaves the struck face at the bar speed c₀ = √(E/ρ), bringing
    the material behind it to rest at

        σ = ρ·c₀·v₀                       (exact, 1-D elastic)

    It reflects off the free end as a release wave, and when that returns — after
    T = 2L/c₀ — the bar leaves stress-free at −v₀ (restitution 1). Mass, area and
    length cancel from σ: the only way to lower it is a slower strike or a softer,
    lighter material.

    Past v_y = σ_y/(ρ·c₀) the face yields. For a bilinear material (tangent modulus
    ``tangent_mpa``) an elastic precursor carries σ_y and a slower plastic wave
    (c_p = √(E_t/ρ)) carries the rest, so σ = σ_y + ρ·c_p·(v₀ − v_y); perfectly
    plastic (E_t = 0) caps at σ_y. Give ``yield_mpa`` (or a ``material`` that has it)
    to get that branch; rebound and the 2L/c₀ duration are then no longer exact and
    are returned as None.

    Exact for uniaxial stress (a slender bar; ν drops out) — a squat body is 3-D and
    its wave speed rises toward the dilatational one. Returns {wave_speed_m_s,
    stress_mpa, elastic_stress_mpa, force_n, contact_duration_ms,
    rebound_velocity_m_s, yield_velocity_m_s, plastic, plastic_wave_speed_m_s,
    fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    _positive(velocity_m_s=velocity_m_s, length_mm=length_mm, area_mm2=area_mm2, yield_mpa=yield_mpa)
    e_mpa = _prop(youngs_gpa, material, "youngs_gpa", "youngs_gpa") * 1e3
    rho = _prop(density_kg_m3, material, "density_kg_m3", "density_kg_m3")
    try:
        card = materials.get(material) if material else {}
    except materials.MaterialNotFound:
        card = {}
    odd = contradictions(card, material, youngs_gpa=youngs_gpa, density_kg_m3=density_kg_m3, yield_mpa=yield_mpa)
    if yield_mpa is None and card:
        yield_mpa = materials.numeric(card, "yield_mpa")
    plausibility.require("youngs_mpa", e_mpa, "youngs_gpa (in MPa)")
    if low := plausibility.outside("density_kg_m3", rho) or plausibility.feather(rho, youngs_mpa=e_mpa):
        raise ValueError(low)
    plausibility.require("strength_mpa", yield_mpa, "yield_mpa")
    et = 0.0 if tangent_mpa is None else float(tangent_mpa)
    if not (0.0 <= et < e_mpa):
        raise ValueError("tangent_mpa must satisfy 0 <= tangent_mpa < E")

    c0 = math.sqrt(e_mpa * 1e6 / rho)                       # m/s
    elastic = rho * c0 * velocity_m_s / 1e6                 # MPa
    v_y = yield_mpa * 1e6 / (rho * c0) if yield_mpa else None
    plastic = v_y is not None and velocity_m_s > v_y
    warnings: list[str] = odd or plausibility.solid("the bar", e_mpa, rho, yield_mpa)
    side = math.sqrt(area_mm2 or 0.0)
    if not 0.01 <= length_mm <= 1e6 or side and not side <= length_mm <= 1000 * side:
        warnings.append(
            f"length_mm = {length_mm:.4g}" + (f" with area_mm2 = {area_mm2:.4g}" if area_mm2 is not None else "")
            + " is no bar: one is 1 to 1000 times as long as thick. A wire would buckle, and a squat part is for "
            "impact_dynamics_submit. Check the units (mm, mm2)")
    cp, notes = None, []
    if plastic:
        cp = math.sqrt(et * 1e6 / rho)
        stress = yield_mpa + rho * cp * (velocity_m_s - v_y) / 1e6
        # with a tangent_mpa that is what was asked for; without one, how the metal hardens is left out
        (notes if et else warnings).append(
            f"strike speed exceeds the yield velocity {v_y:.2f} m/s — the face "
            "yields; stress is the bilinear plastic-wave value, not ρ·c₀·v₀")
        if snaps := material_trust.brittle(material):
            warnings.append(f"{snaps} breaks at {yield_mpa:.4g} MPa and does not yield: past {v_y:.3g} m/s the bar shatters")
        elif et and (velocity_m_s - v_y) / cp > 0.1:
            warnings.append(
                f"behind the plastic wave of {cp:.4g} m/s the strain is {100 * (velocity_m_s - v_y) / cp:.2g} %, and past 10 % this small-strain "
                "model does not hold. Check that tangent_mpa is in MPa (steel hardens with 1000 to 5000), or use impact_dynamics_submit")
    else:
        stress = elastic
    if too_hard := past_small_strain(velocity_m_s, e_mpa, rho, yield_mpa):
        warnings.append(too_hard)
    return {
        "wave_speed_m_s": sig(c0, 3),
        "stress_mpa": sig(stress, 4),
        "elastic_stress_mpa": sig(elastic, 4),
        "force_n": sig(stress * area_mm2, 4) if area_mm2 is not None else None,
        "contact_duration_ms": (None if plastic
                                else sig(2.0 * length_mm / 1e3 / c0 * 1e3, 6)),
        "rebound_velocity_m_s": None if plastic else velocity_m_s,
        "yield_velocity_m_s": sig(v_y, 4),
        "plastic": plastic,
        "plastic_wave_speed_m_s": sig(cp, 3),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": not warnings,
        "warnings": warnings + notes,
        "escalate_to": "impact_dynamics_submit",
    }
