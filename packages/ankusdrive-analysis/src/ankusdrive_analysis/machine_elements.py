"""Machine-element rating — closed-form life / safety-factor for standard parts.

Pure-Python, FreeCAD-free. Each function is the durability counterpart to one of
AnkusDrive's component generators (add_fastener/add_thread, add_bearing, add_spring,
add_gear, ...): the generator encodes the geometry, this rates it. Strengths and
moduli are read from the Materials DB (ankusdrive_analysis.materials) by name, with
sensible defaults so every call works standalone. A question the method cannot answer
comes back with `valid_range_ok` and `pass` false and the reason in `warnings`.

Methods (textbook closed-form, documented per function):
    bolted_joint_check  — VDI 2230-lite preload / separation
    bearing_life        — ISO 281 basic rating life (L10)
    spring_check        — helical compression spring (Wahl)
    gear_rating         — spur-gear tooth bending (Lewis)
    chain_drive         — ANSI roller-chain power rating (ASME B29.1)
    weld_group          — fillet weld group, treat-weld-as-a-line (Blodgett)

Units are explicit engineering scalars (mm, N, N*mm or N*m where noted, rpm, MPa),
matching how the FEM tools take forces as plain floats. Results return a numeric
safety-factor / life plus a `pass` bool so they drop into multi-agent merge gates.

See docs/SIMULATION_TOOLS.md (family 10) and docs/SIMULATION_EXAMPLES.md.
"""
from __future__ import annotations

import math

from . import material_trust, materials
from . import plausibility as P
from ._digits import given, sig

# ISO metric coarse-thread pitch (mm) for common nominal diameters.
_COARSE_PITCH = {
    3: 0.5, 4: 0.7, 5: 0.8, 6: 1.0, 8: 1.25, 10: 1.5,
    12: 1.75, 14: 2.0, 16: 2.0, 20: 2.5, 24: 3.0,
}


# A rating this many times the load, or the load this many times the rating, is a unit slip and not a
# design: power in kW or force in kN reads 1000 times off, so this also catches one really overloaded twofold.
_MISREAD = 500.0


# --- shared helpers -----------------------------------------------------------

def _misread(factor: float | None, what: str, check: str) -> str | None:
    """Why a safety factor this far from 1 says that a number was misread, or None."""
    if not factor or 1.0 / _MISREAD < factor < _MISREAD:
        return None
    return f"{what} carries {factor:.3g} times this load, and designs carry 1 to 20. Check the unit: {check}"


def _past_solids(stress: float, name: str) -> str | None:
    """Why no solid carries this stress, pulled or pushed, or None."""
    return P.outside("strength_mpa", max(abs(stress), 0.01), name)


def _unlisted(material: str | None, assumed: str) -> str | None:
    """Why a default stood in for the property of a material that has no card, or None if it has one."""
    try:
        materials.get(material or "")
    except materials.MaterialNotFound:
        return (f"{material!r} is not in the materials list, so {assumed} was assumed: name a card from "
                "material_list, or pass the value")
    return None


def _mat_value(material: str | None, accessor: str):
    """Pull a canonical numeric (e.g. 'yield_mpa') from the Materials DB, or None
    if the material/property is unknown. Never raises on a missing material."""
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


def _category(material: str) -> str | None:
    try:
        return materials.get(material).get("category")
    except materials.MaterialNotFound:
        return None


def tensile_stress_area_mm2(dia_mm: float, pitch_mm: float | None = None) -> float:
    """ISO metric tensile stress area At = (pi/4)(d - 0.9382 p)^2, mm^2.
    Falls back to coarse-thread pitch for the nominal diameter when pitch is None.
    Returns At (float)."""
    if pitch_mm is None:
        pitch_mm = _COARSE_PITCH.get(round(dia_mm), 0.15 * dia_mm)
    return (math.pi / 4.0) * (dia_mm - 0.9382 * pitch_mm) ** 2


# --- ratings ------------------------------------------------------------------

def too_fine_a_pitch(dia_mm: float, pitch_mm: float) -> bool:
    """Whether a pitch is finer than any ISO metric thread of that diameter has: ISO 261 Table 1 lets 0.5 mm go to 22 mm, 0.75 to 33,
    1 to 80, 1.5 to 150, 2 to 200 and 3 to 300."""
    return dia_mm > (100.0 if pitch_mm >= 1.0 else 44.0) * pitch_mm


def bolted_joint_check(
    bolt_dia_mm: float | None = None,
    pitch_mm: float | None = None,
    torque_nm: float | None = None,
    preload_n: float | None = None,
    k_factor: float = 0.2,
    external_load_n: float = 0.0,
    joint_stiffness_ratio: float = 0.3,
    material: str = "Steel-4140-QT",
    proof_strength_mpa: float | None = None,
    preload_target_pct: float = 0.75,
    bolt_size: str | None = None,
    property_class: str | None = None,
) -> dict:
    """Rate a bolted joint (VDI 2230-lite).

    Geometry: give bolt_dia_mm (+ optional pitch_mm), OR name a standard thread
    via bolt_size (e.g. "M8"/"M8x1.0") to pull nominal diameter, pitch and tensile
    stress area (tabulated for the coarse pitch, pi/4 (d - 0.9382 p)^2 for another).
    preload from torque via T = K*F*d (give torque_nm OR preload_n directly). The external tensile load splits by
    joint_stiffness_ratio C: the bolt sees C*P, and the joint separates at
    P_sep = F_preload/(1-C). It fails above 92% of proof, below 0.7 x preload_target_pct of
    proof (under-tightened, wider than torque scatter), or when tension plus the torsion
    left by torque_nm passes proof. proof_strength_mpa is taken from the ISO 898-1
    property_class (e.g. "8.8") when given, else ~0.9*yield from the Materials DB,
    else 640 MPa (~class 8.8).

    Returns {preload_n, tensile_stress_area_mm2, bolt_stress_mpa, proof_load_n,
    preload_pct_proof, tightening_stress_mpa (von Mises, with torque_nm),
    bolt_stress_with_load_mpa, separation_load_n, separation_margin, pass, governing,
    warnings, valid_range_ok}. valid_range_ok and pass go false when the preload would break
    the bolt or not grip at all, or the pitch, nut factor, proof strength or stress is no bolt's."""
    P.positive(bolt_dia_mm=bolt_dia_mm, pitch_mm=pitch_mm, k_factor=k_factor, torque_nm=torque_nm)
    if not math.isfinite(external_load_n) or not math.isfinite(preload_n or 0.0):
        raise ValueError("external_load_n and preload_n must be finite")
    P.require("strength_mpa", proof_strength_mpa, "proof_strength_mpa")
    asked = given(preload_n=preload_n)
    why, soft = [], []
    if not 0.0 <= joint_stiffness_ratio < 1.0:
        raise ValueError("joint_stiffness_ratio is the bolt's share of the load: 0 <= C < 1")
    if not 0.0 < preload_target_pct <= 1.0:
        raise ValueError("preload_target_pct is a fraction of proof load, such as 0.75")
    at = None
    if bolt_size is not None:
        from . import standards
        card = standards.thread(bolt_size)
        if bolt_dia_mm is None:
            bolt_dia_mm = card["nominal_dia_mm"]
        elif abs(bolt_dia_mm / card["nominal_dia_mm"] - 1.0) > 0.05:
            why.append(f"bolt_dia_mm = {bolt_dia_mm:g} is not the diameter of {bolt_size}: give one or the other")
        if pitch_mm is None:
            pitch_mm = standards.thread_pitch(bolt_size)
        elif (own := standards.named_pitch(bolt_size)) and abs(pitch_mm / own - 1.0) > 0.01:
            why.append(f"pitch_mm = {pitch_mm:g} is not the pitch of {bolt_size}: give one or the other")
        if pitch_mm > 1.001 * card["coarse_pitch_mm"]:
            why.append(f"no {card['designation']} has a pitch of {pitch_mm:g} mm: the coarse one is {card['coarse_pitch_mm']:g} mm, "
                       f"finer ones {card['fine_pitches_mm']}. What follows the x in bolt_size is the pitch, not the length")
        if abs(pitch_mm - card["coarse_pitch_mm"]) < 1e-6:
            at = card["tensile_stress_area_mm2"]      # tabulated for the coarse thread; a fine one is cut less deep
        elif too_fine_a_pitch(bolt_dia_mm, pitch_mm):         # a micrometer's 12 x 0.25 has no ISO name: it is given by diameter
            why.append(f"a pitch of {pitch_mm:g} mm is finer than any {card['designation']} has (ISO 261), and the stress area "
                       "too large for it: it is mm, 1.25 for an M8")
        if property_class is not None and proof_strength_mpa is None:
            proof_strength_mpa = standards.proof_strength_mpa(bolt_size, property_class)
    if bolt_dia_mm is None:
        raise ValueError("provide bolt_dia_mm or bolt_size")
    if property_class is not None and proof_strength_mpa is None:
        from . import standards
        # property class without a named size: derive Sp ignoring the >M16 split
        proof_strength_mpa = standards.thread_property_class(property_class)["proof_strength_mpa"]
    # The coarsest machine threads, M1 to M3, have a pitch of a quarter to a sixth of the diameter; screws that cut or
    # form their own thread reach 0.45 of it, in sizes to about 10 mm. An inch bolt under 7 mm has 20 threads per inch or more.
    if pitch_mm is not None and pitch_mm > (0.5 if bolt_dia_mm <= 10.0 else 0.3) * bolt_dia_mm:
        raise ValueError(f"pitch_mm = {pitch_mm:g} is no thread for a {bolt_dia_mm:g} mm bolt: it is the distance "
                         f"between threads, a quarter of the diameter in the coarsest bolts and half in small tapping screws ({25.4 / pitch_mm:.3g} mm if it is threads per inch)")
    if pitch_mm is not None and pitch_mm > 0.3 * bolt_dia_mm:
        soft.append(f"a pitch of {pitch_mm:g} mm on {bolt_dia_mm:g} mm is a tapping screw's: the stress area is the ISO metric "
                    "thread's formula, so check it against the screw's own core diameter")
    if pitch_mm is not None and pitch_mm < 0.05:    # the finest watch screws have 0.075 mm
        raise ValueError(f"pitch_mm = {pitch_mm:g} is finer than any thread: it is mm, 1.5 for an M10")
    if at is None:
        at = tensile_stress_area_mm2(bolt_dia_mm, pitch_mm)
    if preload_n is None:
        if torque_nm is None:
            raise ValueError("provide torque_nm or preload_n")
        preload_n = torque_nm / (k_factor * (bolt_dia_mm / 1000.0))  # N
    elif torque_nm is not None and preload_n > 0:   # nut factors run from 0.05 to 0.5
        why.append(P.far_from("torque_nm", torque_nm, k_factor * preload_n * bolt_dia_mm / 1000.0,
                              f"this preload_n at k_factor {k_factor:g}", "N.m", 4.0,
                              "check the unit, and give the torque or the preload, not both"))
    if preload_n <= 0:
        raise ValueError("the preload must be > 0: a bolt cannot push its joint together")

    if proof_strength_mpa is None:
        y = _mat_value(material, "yield_mpa")
        proof_strength_mpa = 0.9 * y if y else 640.0
        why.append(_unlisted(material, "a proof strength of 640 MPa"))
    elif proof_strength_mpa > 2000.0:               # the strongest bolts made, 16.8 and up, are at 1300 to 1500
        why.append(f"proof_strength_mpa = {proof_strength_mpa:.3g} MPa is past any bolt: class 12.9 is 970 MPa")
    if torque_nm is not None and not 0.05 <= k_factor <= 0.5:
        why.append(f"k_factor = {k_factor:g} is no nut factor: waxed threads are 0.1, dry 0.2, rusty 0.35, and the "
                   "preload scales with its inverse")

    bolt_stress = preload_n / at
    proof_load = proof_strength_mpa * at
    pct_proof = preload_n / proof_load

    d_bolt = joint_stiffness_ratio * external_load_n
    bolt_stress_with_load = (preload_n + d_bolt) / at
    sep_load = preload_n / (1.0 - joint_stiffness_ratio)
    sep_margin = (sep_load / external_load_n) if external_load_n > 0 else float("inf")

    tightening = None
    if torque_nm is not None:
        # The thread's part of the torque twists the shank. Its friction is the one K stands
        # for: K d = 0.16 P + 0.58 d2 mu + 0.65 d mu, the head bearing at 1.3 d.
        d0 = math.sqrt(4.0 * at / math.pi)
        pitch = (bolt_dia_mm - d0) / 0.9382
        d2 = bolt_dia_mm - 0.6495 * pitch
        mu = max(k_factor * bolt_dia_mm - 0.16 * pitch, 0.0) / (0.58 * d2 + 0.65 * bolt_dia_mm)
        shear = 16.0 * preload_n * (0.16 * pitch + 0.58 * d2 * mu) / (math.pi * d0 ** 3)
        tightening = math.sqrt(bolt_stress ** 2 + 3.0 * shear ** 2)

    reasons = []
    if pct_proof < 0.7 * preload_target_pct:
        reasons.append(f"under-tightened: preload is {pct_proof:.0%} of proof, target {preload_target_pct:.0%}")
    if tightening is not None and tightening > proof_strength_mpa:
        reasons.append("tension plus tightening torsion exceeds proof")
    if pct_proof > 0.92:
        reasons.append("preload exceeds 92% of proof")
    if bolt_stress_with_load > proof_strength_mpa:
        reasons.append("bolt yields under external load")
    if external_load_n > 0 and sep_margin < 1.0:
        reasons.append("joint separates")
    # ISO 898-1: the tensile strength is at most 1.8 times proof
    if pct_proof > 2.0:
        why.append(f"the bolt breaks before it reaches this preload, {pct_proof:.3g} times proof: check the unit "
                   "(torque_nm is N.m, not N.mm, and bolt_dia_mm is mm)")
    elif pct_proof < 0.01:
        why.append(f"a preload of {preload_n:.3g} N is under 1% of proof, less than a locknut's own drag: check the "
                   "unit (preload_n is N, not kN)")
    why.append(_past_solids(bolt_stress_with_load, "the bolt stress from external_load_n (N)"))
    if sep_margin >= _MISREAD and external_load_n > 0:
        soft.append(f"the joint holds {sep_margin:.3g} times this external load: if that is a surprise, external_load_n is N, not kN")
    ok = not reasons
    return P.disown({
        "preload_n": sig(preload_n, 1),
        "tensile_stress_area_mm2": sig(at, 2),
        "bolt_stress_mpa": sig(bolt_stress, 1),
        "proof_load_n": sig(proof_load, 1),
        "preload_pct_proof": sig(pct_proof, 3),
        "tightening_stress_mpa": sig(tightening, 1),
        "bolt_stress_with_load_mpa": sig(bolt_stress_with_load, 1),
        "separation_load_n": sig(sep_load, 1),
        "separation_margin": (sig(sep_margin, 2) if math.isfinite(sep_margin) else None),
        "pass": ok,
        "governing": reasons[0] if reasons else f"preload {pct_proof:.0%} of proof",
        "target_preload_pct": preload_target_pct,
        "warnings": soft,
        **asked,
    }, why)


def bearing_life(
    dynamic_load_c_n: float | None = None,
    equivalent_load_p_n: float | None = None,
    speed_rpm: float | None = None,
    designation: str | None = None,
    kind: str = "ball",
    target_hours: float | None = None,
) -> dict:
    """Basic rating life L10 (ISO 281): L10 = (C/P)^p revolutions, p=3 for ball,
    10/3 for roller. L10h = L10*1e6 / (60*n).

    Supply the dynamic load rating C directly (dynamic_load_c_n) or pull it from
    the deep-groove ball-bearing catalog by `designation` (e.g. "6205" -> C=14.0 kN).
    An explicit dynamic_load_c_n overrides the catalog value. A catalog lookup also
    reports the bearing's bore/OD/width and static rating C0 plus the static safety
    factor s0 = C0/P.

    Returns {l10_million_rev, l10_hours, load_ratio, dynamic_load_c_n, exponent,
    pass, warnings, valid_range_ok} plus {designation, bore_mm, od_mm, width_mm,
    static_load_c0_n, static_safety_factor} when a designation is used. `pass` is True when
    target_hours is None, else L10h >= target_hours. Where fatigue does not set the life
    valid_range_ok and `pass` are false: P above 0.5 C or C0 (ISO 281, ISO 76), P under
    C/1000, or a speed past any catalogue's limit. Raises ValueError if neither C
    nor a designation is given (or P/speed missing), standards.StandardNotFound for
    an unknown designation."""
    if equivalent_load_p_n is None or speed_rpm is None:
        raise ValueError("provide equivalent_load_p_n and speed_rpm")
    P.positive(equivalent_load_p_n=equivalent_load_p_n, speed_rpm=speed_rpm, dynamic_load_c_n=dynamic_load_c_n,
               target_hours=target_hours)
    roller = any(k in str(kind).lower() for k in ("roller", "needle", "tapered", "cylindrical"))
    if not roller and "ball" not in str(kind).lower():
        raise ValueError(f"kind is 'ball' or 'roller', not {kind!r}")
    why = []
    card = None
    if designation is not None:
        from . import standards
        card = standards.bearing(designation)
        if roller:
            why.append(f"{designation} is a ball bearing, so p = 3: rated as a roller bearing its life reads too long")
        if dynamic_load_c_n is None:
            dynamic_load_c_n = card["dynamic_c_n"]
        # makers' ratings of one size differ by a third at most
        why.append(P.far_from("dynamic_load_c_n", dynamic_load_c_n, card["dynamic_c_n"], f"a {designation}", "N", 3.0,
                              "check that it is in N, not kN, or leave out the designation"))
    if dynamic_load_c_n is None:
        raise ValueError("provide dynamic_load_c_n or designation")
    p = 10.0 / 3.0 if roller else 3.0
    ratio = dynamic_load_c_n / equivalent_load_p_n
    l10_mrev = ratio ** p
    l10_hours = l10_mrev * 1e6 / (60.0 * speed_rpm)
    ok = True if target_hours is None else l10_hours >= target_hours
    out = {
        "l10_million_rev": sig(l10_mrev, 2),
        "l10_hours": sig(l10_hours, 1),
        "load_ratio": sig(ratio, 3),
        "dynamic_load_c_n": dynamic_load_c_n,
        "exponent": p,
        "pass": ok,
    }
    if card is not None:
        out.update({
            "designation": card["designation"],
            "bore_mm": card["bore_mm"], "od_mm": card["od_mm"],
            "width_mm": card["width_mm"],
            "static_load_c0_n": card["static_c0_n"],
            "static_safety_factor": sig(card["static_c0_n"] / equivalent_load_p_n, 2),
        })
        s0 = card["static_c0_n"] / equivalent_load_p_n
        if s0 < 1.0:
            why.append(f"static safety factor {s0:.2f}: the load is past the static rating C0 = "
                       f"{card['static_c0_n']:.0f} N and dents the races (ISO 76), so the fatigue life does not hold")
        # Catalogue limits of open deep-groove bearings are 0.5e6 (grease) to 0.8e6 (oil)
        ndm = speed_rpm * (card["bore_mm"] + card["od_mm"]) / 2.0
        if ndm > 1.0e6:
            why.append(f"speed x mean diameter is {ndm:.3g} mm.rpm, past the limit of any catalogue deep-groove bearing "
                       "(0.5e6 with grease, 0.8e6 with oil): it runs hot and seizes before it fatigues")
    if speed_rpm > 1.0e6:                           # dental turbines, on 3 mm bearings, reach half of it
        why.append(f"speed_rpm = {speed_rpm:.3g} is past any rolling bearing: check that it is rev/min")
    if ratio < 2.0:
        why.append(f"the load is {1.0 / ratio:.3g} C, and the life formula stops at 0.5 C (ISO 281): past it the contacts "
                   "yield. Take a larger bearing, or check that both are in N, not kN")
    elif ratio > 1000.0:
        why.append(f"the load is 1/{ratio:.0f} of C, a tenth or less of what keeps the rolling elements from skidding "
                   "(0.01 C): fatigue does not set this life. Check that equivalent_load_p_n is in N, not kN")
    elif ratio > 100.0:
        out["warnings"] = [f"the load is 1/{ratio:.0f} of C, under the usual minimum of 0.01 C (0.02 C for rollers): "
                           "the rolling elements may skid, so preload the bearing or take a smaller one"]
    return P.disown(out, why)


_SPRING_STEEL = "Steel-1045"

# Shigley Table 10-2: alpha of the free length that never buckles, 2.63 D / alpha for steel (the 2.63 moves by 1 %
# between a Poisson ratio of 0.29 and 0.34, so it serves the other spring metals too)
_SPRING_ENDS = {
    "fixed_fixed": (0.5, "both ends flat between parallel seats"),
    "fixed_pinned": (0.707, "one end on a flat seat and one free to tilt"),
    "pinned_pinned": (1.0, "both ends free to tilt"),
    "fixed_free": (2.0, "one end clamped and one free"),
}


def spring_check(
    wire_dia_mm: float,
    coil_mean_dia_mm: float,
    active_coils: float,
    force_n: float | None = None,
    deflection_mm: float | None = None,
    material: str = _SPRING_STEEL,
    shear_modulus_mpa: float | None = None,
    free_length_mm: float | None = None,
    allowable_shear_mpa: float | None = None,
    end_condition: str = "fixed_fixed",
) -> dict:
    """Rate a helical compression spring (Wahl correction).

    Index C = D/d; Wahl Kw = (4C-1)/(4C-4) + 0.615/C; rate k = G d^4/(8 D^3 Na);
    corrected shear stress tau = Kw * 8 F D / (pi d^3). Provide force_n OR
    deflection_mm. G defaults from the Materials DB (E, nu -> G = E/2(1+nu)),
    else 79300 MPa. Buckling is flagged when free_length/D exceeds 2.63/alpha (Shigley eq. 10-10): by
    end_condition 5.26 for 'fixed_fixed' (ends squared, between flat parallel seats), 3.72 'fixed_pinned',
    2.63 'pinned_pinned', 1.32 'fixed_free'. Leave free_length_mm out for an extension spring, which has
    no solid length and does not buckle.

    Returns {spring_index, wahl_factor, rate_n_mm, force_n, deflection_mm,
    shear_stress_mpa, slenderness, buckling_flag, allowable_shear_mpa,
    shear_sf, pass, warnings, valid_range_ok}. valid_range_ok and pass go false where the
    formulas do not hold: C outside 3 to 20, fewer than 2 active coils, or pushed solid; or where
    shear_modulus_mpa is not that of the material."""
    P.positive(wire_dia_mm=wire_dia_mm, coil_mean_dia_mm=coil_mean_dia_mm, active_coils=active_coils, force_n=force_n,
               deflection_mm=deflection_mm, free_length_mm=free_length_mm)
    P.require("shear_modulus_mpa", shear_modulus_mpa, "shear_modulus_mpa")
    P.require("strength_mpa", allowable_shear_mpa, "allowable_shear_mpa")
    if end_condition not in _SPRING_ENDS:
        raise ValueError(f"end_condition is one of {sorted(_SPRING_ENDS)}, not {end_condition!r}")
    asked = given(force_n=force_n, deflection_mm=deflection_mm, allowable_shear_mpa=allowable_shear_mpa)
    why, soft = [], []
    c = coil_mean_dia_mm / wire_dia_mm
    if c <= 1.0:
        raise ValueError(f"spring index D/d = {c:.3g}: the mean coil diameter must exceed the wire's, or there is no bore")
    # EN 13906-1 covers C = 4 to 20 and at least 2 active coils; C = 3 is wound with care
    if not 3.0 <= c <= 20.0:
        why.append(f"spring index D/d = {c:.3g} is outside 3 to 20, what can be wound and what Wahl's factor is for: "
                   + ("the wire cracks on the mandrel" if c < 3.0 else "the coils sag and tangle") + "; aim for 4 to 12")
    elif not 4.0 <= c <= 12.0:
        soft.append(f"spring index D/d = {c:.3g} is outside the usual 4 to 12: "
                    + ("hard to wind" if c < 4.0 else "apt to buckle and tangle"))
    if active_coils < 2.0:
        why.append(f"{active_coils:g} active coils: under 2 the ends set the rate, not the helix (EN 13906-1)")
    elif active_coils > 1000.0:
        why.append(f"{active_coils:g} active coils is no compression spring: they have 3 to 30")
    if allowable_shear_mpa is not None and allowable_shear_mpa > 2500.0:    # 0.6 of the finest music wire's strength
        why.append(f"allowable_shear_mpa = {allowable_shear_mpa:.3g} MPa is past any spring wire: 500 to 1200 is usual")
    if not 0.02 <= wire_dia_mm <= 150.0:
        why.append(f"wire_dia_mm = {wire_dia_mm:.3g}: spring wire runs from 0.02 to 150 mm. Check the unit")
    if shear_modulus_mpa is not None and shear_modulus_mpa < 200.0:
        why.append(f"shear_modulus_mpa = {shear_modulus_mpa:.3g} MPa is softer than any spring, plastic ones too: "
                   "is it in GPa? Steel is 79300 MPa")
    kw = (4 * c - 1) / (4 * c - 4) + 0.615 / c

    e, nu = _mat_value(material, "youngs_mpa"), _mat_value(material, "poisson")
    # the default steel is only named where its strength is used too. Metals keep within 2 times each other's G by grade; nylon moves
    # that far with its water, and 9 times with glass. A card's E of wood or a laminate is along the fibre and says nothing of G
    kind = _category(material)
    if (e and nu and (shear_modulus_mpa or 0.0) >= 200.0 and kind not in ("composite", "wood")
            and not (material == _SPRING_STEEL and allowable_shear_mpa)):
        why.append(P.far_from("shear_modulus_mpa", shear_modulus_mpa, e / (2 * (1 + nu)), material, "MPa",
                              9.0 if kind == "polymer" else 2.0,
                              "is it in GPa or ksi, or is it E, which is 2 (1 + nu) times G? Leave it out to take the material's, or name the "
                              "material it belongs to"))
    if shear_modulus_mpa is None:
        shear_modulus_mpa = e / (2 * (1 + nu)) if (e and nu) else 79300.0
        why.append(_unlisted(material, "steel's shear modulus of 79300 MPa"))
        if not (e and nu) and not why[-1]:
            soft.append(f"{material} has no modulus on its card: steel's 79300 MPa was used")

    rate = shear_modulus_mpa * wire_dia_mm ** 4 / (
        8 * coil_mean_dia_mm ** 3 * active_coils
    )
    if force_n is None and deflection_mm is None:
        raise ValueError("provide force_n or deflection_mm")
    if force_n is None:
        force_n = rate * deflection_mm
    if deflection_mm is None:
        deflection_mm = force_n / rate

    tau = kw * 8 * force_n * coil_mean_dia_mm / (math.pi * wire_dia_mm ** 3)

    slenderness = (free_length_mm / coil_mean_dia_mm) if free_length_mm else None
    alpha, seats = _SPRING_ENDS[end_condition]
    buckling = (slenderness > 2.63 / alpha) if slenderness is not None else None
    if buckling:
        soft.append(f"free_length_mm is {slenderness:.3g} coil diameters, and with {seats} (end_condition {end_condition!r}) a spring "
                    f"can buckle sideways past {2.63 / alpha:.3g} (Shigley eq. 10-10): shorten it, widen the coil, or guide it on a rod "
                    "or in a bore")

    if allowable_shear_mpa is None:
        uts = _mat_value(material, "uts_mpa")
        allowable_shear_mpa = 0.45 * uts if uts else 700.0
        why.append(_unlisted(material, "a spring steel's 700 MPa"))
        if not uts and not why[-1]:
            soft.append(f"{material} has no tensile strength on its card: a spring steel's 700 MPa was used")
    shear_sf = allowable_shear_mpa / tau
    if free_length_mm is not None and deflection_mm > free_length_mm - active_coils * wire_dia_mm:
        why.append(f"the spring is solid after {max(free_length_mm - active_coils * wire_dia_mm, 0.0):.3g} mm "
                   f"(free length less {active_coils:g} coils of wire), so it cannot deflect {deflection_mm:.3g} mm, and "
                   "force no longer follows the rate. For an extension spring leave free_length_mm out")
    # Wahl's stress and the rate are for close coils; at a pitch of pi D the wire climbs at 45 degrees
    pitch = max(free_length_mm or 0.0, deflection_mm) / active_coils
    if pitch > math.pi * coil_mean_dia_mm:
        why.append(f"{pitch:.3g} mm of height per coil on a {coil_mean_dia_mm:g} mm coil is no helical spring: check that the "
                   "lengths are mm and the force N, or take a stiffer wire")

    why.append(_past_solids(tau, "the wire's shear stress"))
    slip = _misread(shear_sf, "the wire", "force_n is N, not kN, and allowable_shear_mpa is MPa")
    (soft if shear_sf > 1.0 else why).append(slip)  # a unit load is a fair way to ask for the rate
    ok = shear_sf >= 1.0 and not (buckling is True)
    return P.disown({
        "spring_index": sig(c, 3),
        "wahl_factor": sig(kw, 4),
        "rate_n_mm": sig(rate, 4),
        "force_n": sig(force_n, 2),
        "deflection_mm": sig(deflection_mm, 3),
        "shear_stress_mpa": sig(tau, 1),
        "slenderness": sig(slenderness, 2),
        "buckling_flag": buckling,
        "allowable_shear_mpa": sig(allowable_shear_mpa, 1),
        "shear_sf": sig(shear_sf, 2),
        "pass": ok,
        "warnings": [w for w in soft if w],
        **asked,
    }, why)


# Lewis form factor Y of 20-degree full-depth teeth by tooth count (Shigley Table 14-2); a rack has 0.485
_LEWIS_Y = ((12, 0.245), (13, 0.261), (14, 0.277), (15, 0.290), (16, 0.296), (17, 0.303), (18, 0.309), (19, 0.314), (20, 0.322),
            (21, 0.328), (22, 0.331), (24, 0.337), (26, 0.346), (28, 0.353), (30, 0.359), (34, 0.371), (38, 0.384), (43, 0.397),
            (50, 0.409), (60, 0.422), (75, 0.435), (100, 0.447), (150, 0.460), (300, 0.472), (400, 0.480))


def _lewis_form_factor(teeth: float) -> float:
    """Lewis form factor Y of a 20-deg full-depth spur tooth: the table, linear in the tooth count between its rows."""
    if teeth < 12:                                  # undercut, off the table: a guess that meets it at 12
        return 0.484 - 2.87 / teeth
    for (z0, y0), (z1, y1) in zip(_LEWIS_Y, _LEWIS_Y[1:]):
        if teeth <= z1:
            return y0 + (y1 - y0) * (teeth - z0) / (z1 - z0)
    return 0.485 - 0.005 * 400 / teeth


def gear_rating(
    module_mm: float,
    teeth: int,
    face_width_mm: float,
    tangential_force_n: float | None = None,
    power_w: float | None = None,
    pinion_speed_rpm: float | None = None,
    material: str = "Steel-4140-QT",
    lewis_form_factor: float | None = None,
    allowable_bending_mpa: float | None = None,
    dynamic_factor: float | None = None,
) -> dict:
    """Rate spur-gear tooth bending (Lewis): sigma = Kv * Ft / (b * m * Y).

    Give tangential_force_n directly, or power_w + pinion_speed_rpm (Ft is then
    derived from pitch-line velocity V = pi * d * n, with pitch dia d = m*z). Y is
    interpolated from Shigley Table 14-2 (20-deg full-depth teeth) unless overridden.
    Allowable bending defaults to the material's fatigue endurance (else 0.3*UTS).
    dynamic_factor is Kv >= 1; left out, the stress is the static one (Kv = 1), and
    dynamic_factor_estimate says what Barth's formula gives hobbed teeth at that speed.

    valid_range_ok and `pass` go false where that is no rating: above 10 m/s without
    dynamic_factor, under 12 teeth (undercut) without lewis_form_factor, or a load 500
    times under the tooth's strength (a warning only up to module 1.27) or over it.
    valid_range_ok is None for a face over 40 modules or two pitch diameters.

    Returns {tangential_force_n, pitch_dia_mm, pitch_line_velocity_m_s,
    lewis_form_factor, dynamic_factor, dynamic_factor_estimate, bending_stress_mpa,
    allowable_bending_mpa, bending_sf, pass, warnings, valid_range_ok}. This is a
    first-order screen, NOT a full AGMA rating."""
    P.positive(module_mm=module_mm, teeth=teeth, face_width_mm=face_width_mm, tangential_force_n=tangential_force_n,
               power_w=power_w, pinion_speed_rpm=pinion_speed_rpm, lewis_form_factor=lewis_form_factor)
    P.require("strength_mpa", allowable_bending_mpa, "allowable_bending_mpa")
    if dynamic_factor is not None and not 1.0 <= dynamic_factor < math.inf:
        raise ValueError(f"dynamic_factor = {dynamic_factor} multiplies the stress, so it is >= 1 (older AGMA texts "
                         "print its inverse)")
    asked = given(tangential_force_n=tangential_force_n, lewis_form_factor=lewis_form_factor, allowable_bending_mpa=allowable_bending_mpa)
    why, soft = [], []
    pitch_dia_mm = module_mm * teeth
    v = None
    if tangential_force_n is None:
        if power_w is None or pinion_speed_rpm is None:
            raise ValueError("provide tangential_force_n, or power_w + pinion_speed_rpm")
        v = math.pi * (pitch_dia_mm / 1000.0) * (pinion_speed_rpm / 60.0)  # m/s
        tangential_force_n = power_w / v
    elif pinion_speed_rpm is not None:
        v = math.pi * (pitch_dia_mm / 1000.0) * (pinion_speed_rpm / 60.0)

        if power_w is not None:
            why.append(P.far_from("tangential_force_n", tangential_force_n, power_w / v,
                                  "the power_w and speed also given", "N", 2.0,
                                  "check the units, or leave one out"))

    y = lewis_form_factor if lewis_form_factor is not None else _lewis_form_factor(teeth)
    # A 20-degree rack undercuts below 2/sin^2(20) = 17 teeth. Lewis tables go on to 12, whose Y
    # allows for it; below that the root is cut away and Y is no longer the tooth's.
    if y <= 0:
        raise ValueError(f"a standard gear of {teeth} teeth has no Lewis form factor: it is undercut to nothing (17 teeth "
                         "avoid undercut, 12 are the fewest in the tables). Pass the lewis_form_factor of the shifted tooth")
    if lewis_form_factor is None and teeth < 12:
        why.append(f"{teeth} teeth are undercut (20-degree teeth are below 17) and Lewis tables stop at 12, so the form "
                   "factor is a guess: use more teeth, or shift the profile and pass its lewis_form_factor")
    elif lewis_form_factor is None and teeth < 17:
        soft.append(f"{teeth} teeth are undercut unless the profile is shifted (17 avoid it)")
    elif not 0.16 <= y <= 1.0:
        why.append(f"lewis_form_factor = {y:.3g} is not Lewis's Y, which divides the stress and runs from 0.2 (10 teeth) to "
                   "0.5 (a rack): above 1 it is ISO 6336's form factor, which multiplies it; under 0.16 it is y = Y/pi")
    kv = None
    if v is not None:
        kv = (3.56 + math.sqrt(v)) / 3.56               # Barth, hobbed or shaped teeth, V in m/s
        if v > 200.0:
            why.append(f"a pitch line at {v:.3g} m/s is past the fastest turbine gears (200 m/s): check the speed")
    # ISO 54 modules run from 0.05 to 100 mm; faces from thin sheet to long pinion wire
    if not 0.05 <= module_mm <= 100.0 or not 0.2 <= face_width_mm / module_mm <= 200.0:
        why.append(f"module {module_mm:.3g} mm with a face of {face_width_mm:.3g} mm is no gear: the face is usually 8 to 16 "
                   "modules. Check that both are in mm")
    if allowable_bending_mpa is not None and allowable_bending_mpa > 1500.0:
        why.append(f"allowable_bending_mpa = {allowable_bending_mpa:.3g} MPa is past any gear steel: carburized teeth are allowed "
                   "about 450")
    if dynamic_factor is not None and dynamic_factor > 5.0 * (kv or 2.0):    # cast teeth have twice Barth's figure for hobbed ones
        why.append(f"dynamic_factor = {dynamic_factor:.3g} is no Kv: it runs from 1 to about 3"
                   + (f", and is near {kv:.2g} for hobbed teeth at {v:.3g} m/s" if kv else ""))
    bending_stress = (dynamic_factor or 1.0) * tangential_force_n / (face_width_mm * module_mm * y)
    why.append(_past_solids(bending_stress, "the bending stress from this load (W or N)"))

    if allowable_bending_mpa is None:
        fe = _mat_value(material, "fatigue_mpa")
        uts = _mat_value(material, "uts_mpa")
        allowable_bending_mpa = fe if fe else (0.3 * uts if uts else 300.0)
        why.append(_unlisted(material, "an allowable of 300 MPa"))
        if not (fe or uts) and not why[-1]:
            soft.append(f"{material} has no strength on its card: an allowable of 300 MPa was used")
    sf = allowable_bending_mpa / bending_stress
    slip = _misread(sf, "the tooth", ("power_w is W, not kW" if power_w is not None else "tangential_force_n is N, not kN")
                    + ", and the module and face are mm")
    # Instrument gears, AGMA's fine pitch (20 per inch, module 1.27, and finer), are cut for size, not for strength
    (soft if sf > 1.0 and module_mm <= 1.27 else why).append(slip)
    if kv is not None and dynamic_factor is None and v > 10.0:
        why.append(f"at {v:.3g} m/s the teeth hit each other and this stress is static: above 10 m/s it needs a dynamic "
                   f"factor, about {kv:.2g} for hobbed teeth, which leaves a safety factor of {sf / kv:.2g}. Pass dynamic_factor")
    elif kv is not None and dynamic_factor is None and 1.0 <= sf < kv:
        soft.append(f"this is the static stress: with a dynamic factor of {kv:.2g}, usual for hobbed teeth at {v:.3g} m/s, "
                    f"the safety factor is {sf / kv:.2g}. Pass dynamic_factor")
    # Niemann: a face of up to 30 modules in a stiff housing, 40 in turbine gears, and at most twice the pitch diameter
    wide = face_width_mm > 40.0 * module_mm or face_width_mm > 2.0 * pitch_dia_mm
    return P.undecided(P.disown({
        "tangential_force_n": sig(tangential_force_n, 1),
        "pitch_dia_mm": sig(pitch_dia_mm, 2),
        "pitch_line_velocity_m_s": sig(v, 3),
        "lewis_form_factor": sig(y, 4),
        "dynamic_factor": dynamic_factor or 1.0,
        "dynamic_factor_estimate": sig(kv, 2),
        "bending_stress_mpa": sig(bending_stress, 1),
        "allowable_bending_mpa": sig(allowable_bending_mpa, 1),
        "bending_sf": sig(sf, 2),
        "pass": sf >= 1.0,
        "warnings": [w for w in soft if w],
        **asked,
    }, why), f"face_width_mm = {face_width_mm:.4g} is {face_width_mm / module_mm:.3g} modules and {face_width_mm / pitch_dia_mm:.3g} pitch "
             "diameters: past 40 or 2 the shafts bend and twist too much to load it evenly, and this stress is spread over all of it. The "
             "face is usually 8 to 16 modules: check that it is in mm" if wide else None)


def belt_drive(
    power_w: float,
    small_pulley_dia_mm: float,
    large_pulley_dia_mm: float,
    center_distance_mm: float,
    small_pulley_rpm: float,
    friction_coef: float = 0.3,
    vbelt_groove_deg: float | None = None,
    tight_side_limit_n: float | None = None,
    belt_mass_kg_m: float | None = None,
) -> dict:
    """Rate a belt drive (Eytelwein / capstan).

    Wrap on the small pulley theta = pi - 2*asin((D-d)/2C); belt speed
    V = pi*d*n. Effective force Fe = P/V. Tension ratio T1/T2 = e^(mu*theta)
    (flat) or e^(mu*theta/sin(beta/2)) for a V-belt of groove angle beta. Required
    tensions to transmit Fe without slip: T1 = Fe*R/(R-1), T2 = Fe/(R-1), each plus the
    centrifugal tension m*V^2 when belt_mass_kg_m is given.

    Returns {wrap_angle_deg, belt_speed_m_s, effective_force_n, tension_ratio,
    centrifugal_tension_n (null without the mass), tight_side_n, slack_side_n,
    transmissible_power_w, pass, warnings, valid_range_ok}. If tight_side_limit_n
    is given, pass = required T1 <= limit (else pass True). Above 30 m/s without
    belt_mass_kg_m, valid_range_ok and pass are false."""
    P.positive(power_w=power_w, small_pulley_dia_mm=small_pulley_dia_mm, large_pulley_dia_mm=large_pulley_dia_mm,
               center_distance_mm=center_distance_mm, small_pulley_rpm=small_pulley_rpm, friction_coef=friction_coef,
               tight_side_limit_n=tight_side_limit_n, belt_mass_kg_m=belt_mass_kg_m)
    d, dd, c = small_pulley_dia_mm, large_pulley_dia_mm, center_distance_mm
    if c <= (d + dd) / 2.0:
        raise ValueError(f"the pulleys overlap: their radii add up to {(d + dd) / 2.0:.4g} mm and their centres are "
                         f"{c:.4g} mm apart")
    if friction_coef > 2.0:
        raise ValueError(f"friction_coef = {friction_coef:g} is past any belt: rubber on steel is 0.3 to 0.8, as a fraction")
    # ISO 4183 grooves are 32 to 38 degrees, ribbed belts 40, wide polyurethane ones 60
    if vbelt_groove_deg is not None and not 25.0 <= vbelt_groove_deg <= 90.0:
        raise ValueError(f"vbelt_groove_deg = {vbelt_groove_deg:g} is no V-belt groove: it is the full angle in degrees, "
                         "not radians or the half angle, 32 to 40 for most belts")
    why = []
    if d > dd:
        why.append(f"small_pulley_dia_mm = {d:g} is the larger one: the belt slips on the smaller, which wraps less. Swap them, "
                   "with the speed of the smaller")
    theta = math.pi - 2.0 * math.asin((dd - d) / (2.0 * c))
    v = math.pi * (d / 1000.0) * (small_pulley_rpm / 60.0)  # m/s
    fe = power_w / v
    mu_eff = (friction_coef / math.sin(math.radians(vbelt_groove_deg) / 2.0)
              if vbelt_groove_deg else friction_coef)
    r = math.exp(mu_eff * theta)
    t1 = fe * r / (r - 1.0)
    t2 = fe / (r - 1.0)
    # 2 MPa between belt and pulley, over a face ten diameters wide: past the heaviest conveyors
    if t1 > 10.0 * d * d:
        why.append(f"{t1:.3g} N of pull is more than any belt on a {d:g} mm pulley carries: check that power_w is W, the "
                   "diameters are mm and the speed is rev/min")
    fc = belt_mass_kg_m * v * v if belt_mass_kg_m is not None else None
    if fc is not None:                              # both sides carry it, and none of it grips
        t1, t2 = t1 + fc, t2 + fc
        ribbed = vbelt_groove_deg is not None and 39.0 <= vbelt_groove_deg <= 41.0        # the PJ section is rated to 60 m/s
        kind, fastest = ("ribbed belts", 60.0) if ribbed else ("V-belts", 50.0) if vbelt_groove_deg else ("flat belts", 100.0)
        if v > fastest:
            why.append(f"{v:.3g} m/s is past what {kind} run at ({fastest:.0f} m/s)")
        # pull per mass is stress over density: a working belt of polyamide, aramid or steel is near 2.5e4 m2/s2. The widest
        # steel-cord conveyor belts have 200 kg/m, and are that heavy because they pull
        if belt_mass_kg_m > 300.0 or (belt_mass_kg_m > 50.0 and fe / belt_mass_kg_m < 1000.0) or t1 / belt_mass_kg_m > 2e5:
            why.append(f"belt_mass_kg_m = {belt_mass_kg_m:g} is no belt for {t1:.3g} N of pull: a V-belt is 0.1 to 1 kg per "
                       "metre. Check the unit")
    elif v > 30.0:
        # the usual ceiling of classical V-belts and of cast-iron pulleys
        why.append(f"at {v:.3g} m/s the belt's own centrifugal tension m V^2 is no longer small ({0.1 * v * v:.0f} N for a belt of "
                   "0.1 kg/m) and is left out above: the belt carries less than this. Pass belt_mass_kg_m")
    if tight_side_limit_n:
        fe_max = max(tight_side_limit_n - (fc or 0.0), 0.0) * (r - 1.0) / r
        transmissible = fe_max * v
        ok = t1 <= tight_side_limit_n
        why.append(_misread(transmissible / power_w, "the belt", "power_w is W, not kW, and tight_side_limit_n is N"))
    else:
        transmissible = power_w
        ok = True
    return P.disown({
        "wrap_angle_deg": sig(math.degrees(theta), 1),
        "belt_speed_m_s": sig(v, 3),
        "effective_force_n": sig(fe, 1),
        "tension_ratio": sig(r, 4),
        "centrifugal_tension_n": sig(fc, 1),
        "tight_side_n": sig(t1, 1),
        "slack_side_n": sig(t2, 1),
        "transmissible_power_w": sig(transmissible, 1),
        "pass": ok,
    }, why)


def press_fit_stress(
    shaft_dia_mm: float,
    hub_outer_dia_mm: float,
    interference_mm: float,
    engagement_length_mm: float,
    material: str = "Steel-A36",
    friction_coef: float = 0.15,
    youngs_modulus_mpa: float | None = None,
) -> dict:
    """Rate an interference (press/shrink) fit via Lamé thick-wall theory.

    Solid shaft + hub of the same material. With contact radius rc, hub outer
    radius ro, radial interference delta_r = interference/2:
      p = delta_r*E*(ro^2-rc^2)/(2*rc*ro^2)            contact pressure
      sigma_theta_hub = p*(ro^2+rc^2)/(ro^2-rc^2)      hub bore hoop stress (max)
      torque = 2*pi*mu*p*rc^2*L ; axial_force = mu*p*2*pi*rc*L

    interference_mm is diametral. Every output is LINEAR in E, so E must come from
    the part's own material or from `youngs_modulus_mpa` — never from an assumption
    (#269). A material the corpus has no `youngs_mpa` for raises, naming both exits.

    `pass` is THREE-state. The hub yield check needs `yield_mpa`; a corpus card that
    lacks it (cast iron, glass, concrete, ...) leaves the check unperformed, and an
    unperformed check is not a passed one — `pass` is then None with the reason in
    `warnings`, never True, or False past the strength it breaks at. Callers that need a decision must test `is True` /
    `is False` rather than truthiness.

    Returns {contact_pressure_mpa, hub_hoop_stress_mpa, torque_capacity_nm,
    axial_force_n, hub_yield_sf, youngs_modulus_mpa, youngs_basis
    ('explicit'|'material'), hub_yield_basis ('material'|'unavailable'), pass
    (True|False|None), warnings, valid_range_ok}. valid_range_ok and pass are false when the
    hub yields or breaks (pressure and torque are elastic, so too high) or when the interference is
    under the surface roughness or over 5 % of the diameter."""
    P.positive(shaft_dia_mm=shaft_dia_mm, hub_outer_dia_mm=hub_outer_dia_mm, engagement_length_mm=engagement_length_mm,
               friction_coef=friction_coef)
    if not 0.0 <= interference_mm < math.inf:
        raise ValueError(f"interference_mm = {interference_mm} is a clearance: there is no press fit")
    P.require("youngs_mpa", youngs_modulus_mpa, "youngs_modulus_mpa")
    rc = shaft_dia_mm / 2.0
    ro = hub_outer_dia_mm / 2.0
    if ro <= rc:
        raise ValueError("hub_outer_dia_mm must exceed shaft_dia_mm")
    delta_r = interference_mm / 2.0

    # E: explicit override, else the card, else REFUSE. The old code ended this
    # chain with `or 200000.0` — steel — so an aluminium or glass hub was rated
    # with steel's modulus and nothing in the result said so, overstating contact
    # pressure, torque and axial force ~2.9x in the unsafe direction (#269).
    if youngs_modulus_mpa is not None:
        e, youngs_basis = float(youngs_modulus_mpa), "explicit"
    else:
        e, youngs_basis = _mat_value(material, "youngs_mpa"), "material"
    if not e or e <= 0:
        raise ValueError(
            f"no Young's modulus for {material!r} — pass youngs_modulus_mpa, "
            + materials.exit_hint(material, "youngs_mpa")
        )

    p = delta_r * e * (ro**2 - rc**2) / (2.0 * rc * ro**2)
    hoop = p * (ro**2 + rc**2) / (ro**2 - rc**2)
    torque_nmm = 2.0 * math.pi * friction_coef * p * rc**2 * engagement_length_mm
    axial = friction_coef * p * 2.0 * math.pi * rc * engagement_length_mm

    warnings = []
    why = [P.far_from("youngs_modulus_mpa", youngs_modulus_mpa, _mat_value(material, "youngs_mpa"), material, "MPa")]
    # Ground surfaces are 0.5 to 3 um rough; metal hubs yield near 0.3 % of the diameter, plastic ones near 3 %
    if interference_mm < 0.000999:
        why.append(f"interference_mm = {interference_mm:.3g} is under 1 um, less than the roughness it is pressed through: there "
                   "is no grip to rate. Check the unit")
    elif interference_mm > 0.05 * shaft_dia_mm:
        why.append(f"interference_mm = {interference_mm:.3g} is a strain of {interference_mm / shaft_dia_mm:.2g} on a "
                   f"{shaft_dia_mm:g} mm shaft, past what an elastic fit allows (0.001 is usual). Check the unit: 50 um is 0.05")
    if not 0.003 <= engagement_length_mm / shaft_dia_mm <= 100.0:   # from a shim to a roll on its arbor
        why.append(f"engagement_length_mm = {engagement_length_mm:.3g} on a {shaft_dia_mm:g} mm shaft is no hub: the length is "
                   "usually 0.5 to 2 diameters. Check that both are in mm")
    if friction_coef > 1.0:
        why.append(f"friction_coef = {friction_coef:g} is past dry metal on metal: 0.1 to 0.2 is usual, as a fraction")
    y, open_ = _mat_value(material, "yield_mpa"), None
    hub_sf = (y / hoop) if y and hoop else None
    if y and not hoop:
        ok = True
    elif hub_sf is None:
        # The check could not be RUN. Reporting that as pass:True is the silent
        # pass #248 and #261 were fixed for, one layer down.
        ok = None
        warnings.append(
            f"no yield strength for {material!r}, so the hub yield check was not "
            "performed — `pass` is null (NOT a pass); pass a material the corpus "
            "carries yield_mpa for, or check the hub stress against your own limit"
        )
        limit = material_trust.strength({"youngs_mpa": e}, material)
        if hoop > material_trust.STIFF_STRAIN * e:   # as far as only glass fibre goes
            open_ = material_trust.unheld(hoop, limit)
        if hoop > limit["limit_mpa"]:
            ok = False
            why.append(f"the hub bursts: {hoop:.4g} MPa of hoop stress at its bore, and {material_trust._says(limit)}. There is no torque or axial force "
                       "to count on. Take less interference or a tougher hub")
    else:
        ok = hub_sf >= 1.0
        if not ok:
            why.append(f"the hub yields ({hoop:.3g} MPa of hoop stress against {y:.3g}): the pressure, torque and axial force "
                       "are the elastic ones, and too high")
    return P.undecided(P.disown({
        "contact_pressure_mpa": sig(p, 2),
        "hub_hoop_stress_mpa": sig(hoop, 1),
        "torque_capacity_nm": sig(torque_nmm / 1000.0, 1),
        "axial_force_n": sig(axial, 1),
        "hub_yield_sf": sig(hub_sf, 2),
        "youngs_modulus_mpa": e,
        "youngs_basis": youngs_basis,
        "hub_yield_basis": ("material" if y else "unavailable"),
        "pass": ok,
        "warnings": warnings,
    }, why), None if any(why) else open_)


# --- chain / sprocket rating (ASME B29.1) -------------------------------------

# ANSI standard roller-chain numbers: pitch (in), roller diameter (in) and the
# roller-impact constant K_r used in the Type-II rating: 29 for No. 25 and 35, 17
# for No. 40 to 240, 3.4 for the lightweight No. 41 (American Chain Association;
# Shigley eq. 17-33). Pitch is the defining
# geometry the add_sprocket generator consumes (chain_pitch_mm = pitch·25.4).
_ANSI_CHAIN = {
    # number: (pitch_in, roller_dia_in, k_r)
    "25":  (0.250, 0.130, 29.0),
    "35":  (0.375, 0.200, 29.0),
    "40":  (0.500, 0.312, 17.0),
    "41":  (0.500, 0.306, 3.4),   # lightweight
    "50":  (0.625, 0.400, 17.0),
    "60":  (0.750, 0.469, 17.0),
    "80":  (1.000, 0.625, 17.0),
    "100": (1.250, 0.750, 17.0),
    "120": (1.500, 0.875, 17.0),
    "140": (1.750, 1.000, 17.0),
    "160": (2.000, 1.125, 17.0),
    "200": (2.500, 1.562, 17.0),
    "240": (3.000, 1.875, 17.0),
}

# Multiple-strand power factors (ASME B29.1): a chain of N strands transmits less
# than N× a single strand (uneven load sharing).
_STRAND_FACTOR = {1: 1.0, 2: 1.7, 3: 2.5, 4: 3.3, 5: 3.9, 6: 4.6}

_HP_TO_W = 745.699872


def _galling_speed_rpm(teeth: float, pitch_in: float, tension_n: float) -> float:
    """The small-sprocket speed at which the pins gall in their bushings (American Chain
    Association; Shigley eq. 17-40): neither power formula knows this limit."""
    pull = min(tension_n / 4448.0, 100.0)               # kips
    room = 82.5 / (7.95 ** pitch_in * 1.0278 ** teeth * 1.323 ** pull)
    return 1000.0 * room ** (1.0 / (1.59 * math.log10(pitch_in) + 1.873))


def chain_drive(
    teeth_small: int,
    speed_rpm: float,
    chain_pitch_mm: float | None = None,
    chain_number: str | None = None,
    strands: int = 1,
    power_w: float | None = None,
    k_r: float | None = None,
) -> dict:
    """Rate an ANSI roller-chain drive (ASME B29.1 single-strand horsepower).

    Two failure envelopes bound the rated power of one strand; the drive is rated
    at the LOWER of the two at the operating speed:

      * **Type I — link-plate fatigue** (governs at low/moderate speed):
        ``HP1 = 0.004 · N1^1.08 · n1^0.9 · P^(3 − 0.07·P)`` (0.0022 for No. 41)
      * **Type II — roller/bushing impact** (governs at high speed):
        ``HP2 = 1000 · K_r · N1^1.5 · P^0.8 / n1^1.5``

    with N1 the small-sprocket tooth count, n1 the small-sprocket rpm and P the
    chain pitch in **inches**. Give the pitch metrically (``chain_pitch_mm``, to
    match ``add_sprocket``) OR name a standard ``chain_number`` ("40", "60", …)
    to pull pitch and K_r from the ANSI table. Multiple ``strands`` scale by the
    B29.1 factor (2→1.7, 3→2.5, 4→3.3). Powers are returned in watts.

    Returns {rated_power_w, type1_power_w, type2_power_w, governing, strands,
    strand_factor, teeth_small, speed_rpm, chain_pitch_mm, required_power_w?,
    power_sf?, pass, warnings, valid_range_ok}. `pass` is True when power_w is None, else
    rated >= power_w. A 12.7 mm pitch without chain_number is rated as No. 40, with a warning; both
    are None for a load that a No. 40 carries and the light No. 41 of that pitch does not. valid_range_ok and `pass` are false 1.5 times above the speed where the pins
    gall (for a pitch over 26 mm without counting its pull, up to 3 times), over 40 m/s, under 9 teeth, for a pitch no chain has, a k_r that is not the chain_number's, or a
    chain 500 times too strong (a warning only for No. 25, the smallest) or too weak.
    Raises ValueError on bad geometry / an unknown chain_number."""
    if not 3 <= teeth_small <= 1000:
        raise ValueError(f"teeth_small = {teeth_small} is no sprocket: it is >= 3, and 11 to 30 is usual")
    P.positive(speed_rpm=speed_rpm, k_r=k_r)
    if power_w is not None and not 0.0 <= power_w < math.inf:
        raise ValueError(f"power_w must be >= 0, not {power_w}")
    why, soft = [], []
    if strands not in _STRAND_FACTOR:
        raise ValueError(f"strands must be one of {sorted(_STRAND_FACTOR)}")
    key = None
    if chain_number is not None:
        key = str(chain_number).strip().upper().lstrip("#")
        if key not in _ANSI_CHAIN:
            raise ValueError(
                f"unknown chain_number {chain_number!r}; known: {sorted(_ANSI_CHAIN)}")
        pitch_in, _roller, tbl_kr = _ANSI_CHAIN[key]
        if chain_pitch_mm is None:
            chain_pitch_mm = pitch_in * 25.4
        elif abs(chain_pitch_mm / (pitch_in * 25.4) - 1.0) > 0.01:
            why.append(f"chain_pitch_mm = {chain_pitch_mm:g} is not the pitch of a No. {key} chain, "
                       f"{pitch_in * 25.4:g} mm: give one or the other")
        if k_r is None:
            k_r = tbl_kr
        elif abs(k_r / tbl_kr - 1.0) > 0.01:
            why.append(f"k_r = {k_r:g} is not the roller-impact constant of a No. {key} chain, {tbl_kr:g}: leave it out, or give "
                       "chain_pitch_mm in place of chain_number for a chain outside the ANSI table")
    if chain_pitch_mm is None or chain_pitch_mm <= 0:
        raise ValueError("provide chain_pitch_mm (or a chain_number) > 0")
    # No. 41 has the pitch of No. 40, a narrower roller and thinner plates
    maybe_41 = key is None and k_r is None and abs(chain_pitch_mm / 12.7 - 1.0) < 0.01
    if k_r is None:                                  # by the pitch alone: No. 25 and 35 are under 10 mm
        k_r = 29.0 if chain_pitch_mm < 10.0 else 17.0
    elif not 2.0 <= k_r <= 50.0:
        why.append(f"k_r = {k_r:g} is no roller-impact constant: the ANSI chains have 3.4 to 29")
    # ISO 606 pitches end at 114.3 mm; the smallest precision chains have 3.7 mm
    if not 3.5 <= chain_pitch_mm <= 115.0:
        why.append(f"chain_pitch_mm = {chain_pitch_mm:.3g}: roller chains run from 3.7 to 114.3 mm. Check the unit: a No. 40 "
                   "is 12.7 mm, not 0.5")
    else:
        travel = teeth_small * chain_pitch_mm * speed_rpm / 60000.0       # m/s
        limit = _galling_speed_rpm(teeth_small, chain_pitch_mm / 25.4, (power_w or 0.0) / travel / _STRAND_FACTOR[strands])
        # the formula takes too much off a large chain for its pull: a maker rates No. 240 on 17 teeth at 300 kW and 300 rpm, 2.2 times
        # this limit but under the one without load
        if speed_rpm > limit:
            most = min(3.0 * limit, 1.5 * _galling_speed_rpm(teeth_small, chain_pitch_mm / 25.4, 0.0)) if chain_pitch_mm > 26.0 else 1.5 * limit
            (why if speed_rpm > most else soft).append(
                f"the pins gall above about {limit:.3g} rpm on {teeth_small} teeth, which neither power formula allows for: "
                "take a smaller pitch with more strands")
        if travel > 40.0:
            why.append(f"the chain runs at {travel:.3g} m/s, past what roller chains do (40 m/s)")
    if teeth_small < 9:
        why.append(f"{teeth_small} teeth: the ANSI ratings start at 9, and under that the chain jerks round a polygon")

    n1 = float(teeth_small)
    p_in = chain_pitch_mm / 25.4
    hp1 = (0.0022 if key == "41" else 0.004) * n1 ** 1.08 * speed_rpm ** 0.9 * p_in ** (3.0 - 0.07 * p_in)
    hp2 = 1000.0 * k_r * n1 ** 1.5 * p_in ** 0.8 / speed_rpm ** 1.5

    factor = _STRAND_FACTOR[strands]
    p1 = hp1 * _HP_TO_W * factor
    p2 = hp2 * _HP_TO_W * factor
    rated = min(p1, p2)
    governing = "link_plate_fatigue" if p1 <= p2 else "roller_impact"

    out = {
        "rated_power_w": sig(rated, 2),
        "type1_power_w": sig(p1, 2),
        "type2_power_w": sig(p2, 2),
        "governing": governing,
        "strands": strands,
        "strand_factor": factor,
        "teeth_small": teeth_small,
        "speed_rpm": speed_rpm,
        "chain_pitch_mm": sig(chain_pitch_mm, 4),
    }
    if power_w is not None:
        out["required_power_w"] = power_w
        out["power_sf"] = sig(rated / power_w, 3) if power_w > 0 else None
        out["pass"] = rated >= power_w
        if power_w > 0:
            (soft if rated > power_w and chain_pitch_mm < 6.4 else why).append(     # nothing smaller to choose than a No. 25
                _misread(rated / power_w, "the chain", "power_w is W, not kW"))
    else:
        out["pass"] = True
    unsettled = None
    if maybe_41:
        light = min(0.55 * p1, 0.2 * p2)             # its constants: 0.0022 for 0.004, 3.4 for 17
        said = (f"rated as a No. 40 chain. The light No. 41 has the same pitch and carries {light:.3g} W here: "
                "give chain_number")
        if power_w is not None and light < power_w <= rated:
            unsettled, out["pass"] = said, None
        else:
            soft.append(said)
    out["warnings"] = [w for w in soft if w]
    return P.undecided(P.disown(out, why), unsettled)


# --- fillet weld group rating (Blodgett treat-weld-as-a-line) -----------------

def _weld_line_props(segments):
    """Unit-throat (treat-weld-as-a-line) section properties of a set of straight
    weld segments. Each segment is ((x1,y1),(x2,y2)) in mm. Returns
    (length, cx, cy, Ix, Iy, J) — line length (mm), centroid (mm) and the
    centroidal second moments of the LINE (mm^3, unit throat), J = Ix + Iy."""
    total_l = 0.0
    sx = sy = 0.0
    for (x1, y1), (x2, y2) in segments:
        ell = math.hypot(x2 - x1, y2 - y1)
        total_l += ell
        sx += ell * (x1 + x2) / 2.0
        sy += ell * (y1 + y2) / 2.0
    if total_l <= 0:
        raise ValueError("weld segments have zero total length")
    cx, cy = sx / total_l, sy / total_l

    ix = iy = 0.0
    for (x1, y1), (x2, y2) in segments:
        ell = math.hypot(x2 - x1, y2 - y1)
        # second moment of a line segment about the global axes:
        #   ∫ y^2 ds = ell·(y1^2 + y1·y2 + y2^2)/3  (Simpson on a linear y(s))
        ix += ell * (y1 * y1 + y1 * y2 + y2 * y2) / 3.0
        iy += ell * (x1 * x1 + x1 * x2 + x2 * x2) / 3.0
    # parallel-axis shift to the centroid
    ix -= total_l * cy * cy
    iy -= total_l * cx * cx
    return total_l, cx, cy, ix, iy, ix + iy


def _weld_runs(segments) -> list:
    """The length of each continuous weld: segments that touch or cross are one run. A segment of no length is none."""
    segments = [[(float(p[0]), float(p[1])) for p in s] for s in segments if math.dist(*s) > 0.0]
    tol, run = 1e-3 * max(math.dist(*s) for s in segments), list(range(len(segments)))

    def root(i):
        while run[i] != i:
            run[i] = i = run[run[i]]
        return i

    def off(p, a, b):
        t = sum((p[k] - a[k]) * (b[k] - a[k]) for k in (0, 1)) / math.dist(a, b) ** 2
        return math.dist(p, [a[k] + min(max(t, 0.0), 1.0) * (b[k] - a[k]) for k in (0, 1)])

    def side(p, a, b):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

    def meet(s, t):
        return min(*(off(p, *t) for p in s), *(off(p, *s) for p in t)) <= tol or (
            side(s[0], *t) * side(s[1], *t) < 0.0 and side(t[0], *s) * side(t[1], *s) < 0.0)
    # a faceted curve has thousands of segments: sorted by x, each is held only against those it can reach
    box = [(min(a[0], b[0]) - tol, max(a[0], b[0]) + tol, min(a[1], b[1]) - tol, max(a[1], b[1]) + tol) for a, b in segments]
    near = []
    for i in sorted(run, key=lambda n: box[n][0]):
        near = [j for j in near if box[j][1] >= box[i][0]]
        for j in near:
            if box[j][2] <= box[i][3] and box[i][2] <= box[j][3] and root(i) != root(j) and meet(segments[i], segments[j]):
                run[root(i)] = root(j)
        near.append(i)
    total = {}
    for i, s in enumerate(segments):
        total[root(i)] = total.get(root(i), 0.0) + math.dist(*s)
    return list(total.values())


def weld_group(
    segments: list,
    force_n: list | tuple,
    load_point_mm: list | tuple,
    leg_mm: float | None = None,
    allowable_shear_mpa: float = 96.0,
    weld_type: str = "fillet",
) -> dict:
    """Rate a planar fillet-weld group by Blodgett's treat-the-weld-as-a-line method.

    ``segments`` is a list of straight welds ``[((x1,y1),(x2,y2)), …]`` (mm), all
    in the z = 0 plane. A force ``force_n = [Fx, Fy]`` or ``[Fx, Fy, Fz]`` applied at
    ``load_point_mm = [px, py]`` or ``[px, py, pz]`` produces, per unit weld length:

      * **direct shear** f_d = F / L (uniform over the group),
      * **torsional shear** f_t = T·r / J from the eccentric moment
        T = (px−x̄)·Fy − (py−ȳ)·Fx about the weld centroid, directed ⟂ to the
        radius (f_tx = −T·(y−ȳ)/J, f_ty = +T·(x−x̄)/J),
      * **bending** f_b = M·c / I out of the plane, from Fz and from pz.

    They are added vectorially at every segment end; the **worst point** sets
    the resultant force per unit length f_r (N/mm). The required fillet leg is
    ``ω = f_r / (0.707 · allowable_shear)``; given ``leg_mm`` the actual throat
    stress ``f_r / (0.707·ω)`` is compared to ``allowable_shear_mpa`` for a
    safety factor. All properties use the unit-throat line idealisation, so J and
    the section moduli scale linearly with the real throat.

    Returns {weld_length_mm, centroid_mm, Ix_mm3, Iy_mm3, J_mm3,
    direct_shear_n_per_mm, max_shear_n_per_mm, worst_point_mm, required_leg_mm,
    leg_mm?, throat_stress_mpa?, shear_sf?, pass (null without leg_mm), warnings,
    valid_range_ok}. valid_range_ok and pass are false for a run of weld shorter than 4 legs (AWS
    D1.1), a leg no fillet has, or an allowable or stress no filler has. Raises ValueError on empty /
    zero-length geometry or a non-positive allowable."""
    if not segments:
        raise ValueError("provide at least one weld segment")
    P.positive(allowable_shear_mpa=allowable_shear_mpa, leg_mm=leg_mm)
    P.require("strength_mpa", allowable_shear_mpa, "allowable_shear_mpa")
    why, soft = [], []
    if allowable_shear_mpa > 600.0:                 # 0.6 of the strongest filler's 965 MPa
        why.append(f"allowable_shear_mpa = {allowable_shear_mpa:.3g} MPa is past any filler metal: E70 is allowed 145 MPa")
    if len(force_n) not in (2, 3) or len(load_point_mm) not in (2, 3):
        raise ValueError("force_n and load_point_mm take 2 or 3 components")
    fx, fy, fz = (*map(float, force_n), 0.0)[:3]
    px, py, pz = (*map(float, load_point_mm), 0.0)[:3]
    if not all(map(math.isfinite, (fx, fy, fz, px, py, pz, *(float(v) for s in segments for p in s for v in p)))):
        raise ValueError("segments, force_n and load_point_mm must be finite numbers")

    length, cx, cy, ix, iy, j = _weld_line_props(segments)
    torque = (px - cx) * fy - (py - cy) * fx        # about centroid, +z

    fdx, fdy, fdz = fx / length, fy / length, fz / length
    direct = math.hypot(fdx, fdy, fdz)

    # out-of-plane bending: normal line load by*(y-cy) + bx*(x-cx) that balances Mx and My
    mx = (py - cy) * fz - pz * fy
    my = pz * fx - (px - cx) * fz
    bx = by = 0.0
    if abs(mx) + abs(my) > 1e-9 * math.hypot(fx, fy, fz) * length:
        ixy = 0.0
        for (x1, y1), (x2, y2) in segments:
            u1, v1, u2, v2 = x1 - cx, y1 - cy, x2 - cx, y2 - cy
            ixy += math.hypot(x2 - x1, y2 - y1) * (2 * u1 * v1 + 2 * u2 * v2 + u1 * v2 + u2 * v1) / 6.0
        det = ix * iy - ixy * ixy
        if det > 1e-9 * (ix + iy) ** 2:
            by = (mx * iy + my * ixy) / det
            bx = (-my * ix - mx * ixy) / det
        else:                                       # one straight line of weld
            (x1, y1), (x2, y2) = segments[0]
            run = math.hypot(x2 - x1, y2 - y1)
            dx, dy = (x2 - x1) / run, (y2 - y1) / run
            if abs(mx * dx + my * dy) > 1e-6 * math.hypot(mx, my):
                raise ValueError("this load bends a single straight weld about its own line, which "
                                 "the line method cannot carry: weld both sides or add a return")
            slope = (mx * dy - my * dx) / (ix + iy)
            bx, by = slope * dx, slope * dy

    # evaluate the resultant per-length force at every segment endpoint
    pts = []
    for (x1, y1), (x2, y2) in segments:
        pts.append((x1, y1))
        pts.append((x2, y2))
    worst = 0.0
    worst_pt = (cx, cy)
    for x, y in pts:
        ftx = -torque * (y - cy) / j if j > 0 else 0.0
        fty = torque * (x - cx) / j if j > 0 else 0.0
        fr = math.hypot(fdx + ftx, fdy + fty, fdz + by * (y - cy) + bx * (x - cx))
        if fr > worst:
            worst = fr
            worst_pt = (x, y)

    required_leg = worst / (0.707 * allowable_shear_mpa)
    out = {
        "weld_length_mm": sig(length, 4),
        "centroid_mm": [round(cx, 4), round(cy, 4)],
        "Ix_mm3": sig(ix, 4) if ix > 1e-9 * j else 0.0,         # one straight weld has none about itself
        "Iy_mm3": sig(iy, 4) if iy > 1e-9 * j else 0.0,
        "J_mm3": sig(j, 4),
        "direct_shear_n_per_mm": sig(direct, 4),
        "max_shear_n_per_mm": sig(worst, 4),
        "worst_point_mm": [round(worst_pt[0], 4), round(worst_pt[1], 4)],
        "required_leg_mm": sig(required_leg, 4),
        "weld_type": weld_type,
    }
    leg = leg_mm if leg_mm is not None else required_leg
    if (shortest := min(_weld_runs(segments))) < 4.0 * leg:
        why.append(f"a weld length of {shortest:.3g} mm in one run is under 4 times its leg of {leg:.3g} mm, all start and crater: AWS D1.1 "
                   f"counts its leg as a quarter of its length, {shortest / 4.0:.3g} mm. Check that the segments are in mm, or weld more")
    if leg_mm is not None:
        if not 0.5 <= leg_mm <= 75.0:
            why.append(f"leg_mm = {leg_mm:.3g} is no fillet weld: legs run from 0.5 to 75 mm. Check the unit")
        throat_stress = worst / (0.707 * leg_mm)
        sf = allowable_shear_mpa / throat_stress if throat_stress > 0 else None
        out["leg_mm"] = leg_mm
        out["throat_stress_mpa"] = sig(throat_stress, 3)
        out["shear_sf"] = sig(sf, 3) if sf is not None else None
        out["pass"] = throat_stress <= allowable_shear_mpa
        why.append(_past_solids(throat_stress, "the throat stress from force_n (N)"))
        slip = _misread(sf, "the weld", "force_n is N, not kN, and the segments are mm")
        if slip:                                    # the plate and the heat size a weld, so a strong one is real
            (soft if sf > 1.0 else why).append(slip)
    else:
        out["pass"] = None
    out["warnings"] = soft
    return P.disown(out, why)


# Acceptable O-ring squeeze bands (% of cross-section) by application.
_SQUEEZE_RANGE = {
    "static_radial": (0.15, 0.30),
    "static_axial": (0.15, 0.30),
    "dynamic": (0.10, 0.20),        # reciprocating
}
# Parker ORD 5700's reciprocating glands squeeze the 0.070 in ring 15 to 25 %, the wider ones 17 % at most: a thin
# ring's own tolerance and the runout take more of its section
_THIN_RING_MM, _THIN_RING_SQUEEZE = 2.0, 0.25


def seal_check(
    cross_section_dia_mm: float,
    groove_depth_mm: float,
    groove_width_mm: float,
    application: str = "static_radial",
    max_gland_fill_pct: float = 90.0,
) -> dict:
    """Rate an O-ring gland (squeeze + gland-fill), pairing with oring_groove.

    squeeze = W - depth; squeeze_pct = squeeze/W. gland_fill = O-ring CS area
    (pi/4 W^2) / groove area (width*depth). Squeeze must fall in the application
    band (static_radial and static_axial 15-30%, dynamic i.e. reciprocating 10-20%, or to 25%
    for a section under 2 mm); the one that fails is named in warnings;
    fill must stay below max_gland_fill_pct (room for thermal expansion). Any other
    application raises: a rotary seal runs at a few percent and shrinks onto the shaft
    as it warms, which this rating does not model.

    Returns {squeeze_mm, squeeze_pct, gland_fill_pct, squeeze_range_pct,
    within_squeeze, within_fill, pass, warnings, valid_range_ok}. valid_range_ok and pass
    are false for a ring section outside 0.4 to 30 mm or a groove 3 times deeper or 5 times
    wider than the ring."""
    if application not in _SQUEEZE_RANGE:
        raise ValueError(f"unknown application {application!r}; choose from "
                         f"{', '.join(_SQUEEZE_RANGE)} (dynamic = reciprocating; rotary "
                         "seals are not rated here)")
    P.positive(cross_section_dia_mm=cross_section_dia_mm, groove_depth_mm=groove_depth_mm, groove_width_mm=groove_width_mm)
    if not 1.0 < max_gland_fill_pct <= 100.0:       # rubber does not compress: a full gland is the end
        raise ValueError(f"max_gland_fill_pct = {max_gland_fill_pct:g} is a percentage of the groove up to 100, such as 90")
    w = cross_section_dia_mm
    why = [] if 0.4 <= w <= 30.0 else [
        f"cross_section_dia_mm = {w:.3g} is no O-ring: sections run from 0.5 to 25 mm. Check the unit: 0.139 in is 3.53 mm"]
    # a groove is about 0.8 by 1.35 sections, up to three wide with two back-up rings
    why.append(P.far_from("groove_depth_mm", groove_depth_mm, w, "the ring's section", "mm", 3.0, "check the unit"))
    why.append(P.far_from("groove_width_mm", groove_width_mm, w, "the ring's section", "mm", 5.0, "check the unit"))
    squeeze = w - groove_depth_mm
    squeeze_pct = squeeze / w * 100.0
    ring_area = math.pi / 4.0 * w**2
    groove_area = groove_width_mm * groove_depth_mm
    fill_pct = ring_area / groove_area * 100.0

    lo, hi = _SQUEEZE_RANGE[application]
    if application == "dynamic" and w < _THIN_RING_MM:
        hi = _THIN_RING_SQUEEZE
    within_sq = (lo * 100.0) <= squeeze_pct <= (hi * 100.0)
    within_fill = fill_pct <= max_gland_fill_pct
    soft = []
    if not within_sq:
        soft.append(f"a squeeze of {squeeze_pct:.3g} % is outside the {lo:.0%} to {hi:.0%} of a {application} seal of this section: "
                    + ("it leaks. Make the groove shallower" if squeeze_pct < 100.0 * lo else "it is hard to fit and takes a set"
                       + (", and wears" if application == "dynamic" else "") + ". Make the groove deeper"))
    if not within_fill:
        soft.append(f"the ring fills {fill_pct:.3g} % of the groove, over the {max_gland_fill_pct:g} % allowed: it needs room to swell "
                    "and to grow with heat. Make the groove wider")
    return P.disown({
        "squeeze_mm": sig(squeeze, 3),
        "squeeze_pct": sig(squeeze_pct, 1),
        "gland_fill_pct": sig(fill_pct, 1),
        "squeeze_range_pct": [lo * 100.0, hi * 100.0],
        "within_squeeze": within_sq,
        "within_fill": within_fill,
        "pass": within_sq and within_fill,
        "warnings": soft,
    }, why)
