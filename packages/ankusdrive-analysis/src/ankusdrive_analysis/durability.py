"""Wear, fatigue & fracture — turn a stress number into a durability verdict.

Pure-Python, FreeCAD-free. Simulation family 3 (``docs/SIMULATION_TOOLS.md``):
the closed-form counterpart to ``fem_results`` — feed it a stress (from FEM or a
hand number) plus a material name and it returns life / safety-factor / a `pass`
bool that drops into a merge gate. Strengths, endurance, toughness and service
temperature are read from the Materials DB (``ankusdrive_analysis.materials``) by
name, with explicit overrides and documented fallbacks so every call works
standalone. A question the method cannot answer comes back with `valid_range_ok` and
`pass` false and the reason in `warnings`.

Methods (textbook closed-form, documented per function):
    fatigue_check   — S-N (Basquin) life + Goodman mean-stress correction
    fracture_check  — LEFM stress-intensity K vs K_IC, with critical crack size
    wear_estimate   — Archard sliding-wear volume
    creep_flag      — service-temperature screen

Stresses are MPa, lengths mm, forces N, temperatures °C — matching the rest of
``analysis/``. See ``docs/SIMULATION_EXAMPLES.md`` §3 for the worked toys.
"""
from __future__ import annotations

import math
import re

from . import materials
from . import plausibility as P
from ._digits import sig

# The card a call falls back on when the caller names no material.
_DEFAULT_MATERIAL = "Steel-1045"


# --- shared helper ------------------------------------------------------------

def _mat_value(material: str | None, accessor: str):
    """Pull a canonical numeric (e.g. 'uts_mpa') from the Materials DB, or None if
    the material/property is unknown. Never raises on a missing material."""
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


def _category(material: str | None):
    if not material:
        return None
    try:
        return materials.get(material).get("category")
    except materials.MaterialNotFound:
        return None


# melting point in C of a card's category, the share of it in kelvin past which a stress decides (metals creep from 0.3 to 0.4 on,
# Ashby and Jones, Engineering Materials 1, austenite and iron-carbon castings from the upper end), and how fast its strength goes there
_CREEPS = {"steel": (1540.0, 0.35, 7.5), "austenitic": (1425.0, 0.40, 3.1), "cast_iron": (1150.0, 0.40, 3.1), "aluminum": (660.0, 0.40, 3.1),
           "titanium": (1670.0, 0.30, 3.1), "magnesium": (650.0, 0.35, 3.1), "copper": (940.0, 0.35, 3.1)}


def _creep_onset(material, temp_c):
    """(share of the melting point, share where creep starts, share of its strength that this metal holds for years) at this
    temperature, or None below the start or for no metal. The last falls from the usual two thirds of yield by 3.1 for each
    unit of the first, which gives 304 what ASME II-D allows it at 600 to 700 C (65 to 27 MPa), and stops at 0.05, its 11 MPa at 800.
    Carbon steel falls by 7.5: P265GH breaks after 100 000 h under 141, 77 and 32 MPa at 400, 450 and 500 C (EN 10216-2), and gets 134,
    79 and 25 here. Chromium-molybdenum steels hold more."""
    kind = _category(material)
    # austenite expands by half as much again as other steels; the EN cards (X5CrNi18-10) all give 1.1e-5
    if kind == "steel" and ((_mat_value(material, "cte_per_k") or 0.0) > 1.5e-5 or re.match(r"X\d+CrNi", str(material))):
        kind = "austenitic"
    if kind not in _CREEPS:
        return None
    melts, onset, fall = _CREEPS[kind]
    share = (temp_c + 273.15) / (melts + 273.15)
    return (share, onset, max(2.0 / 3.0 - fall * (share - onset), 0.05)) if share > onset else None


def _misread(sf: float, name: str, why: list, soft: list) -> None:
    """Say that a safety factor 500 times off 1 looks like a stress in the wrong unit. A part can be that
    lightly loaded, so there it is a warning; nothing is designed to be that overloaded."""
    if math.isfinite(sf) and not 1.0 / 500.0 < sf < 500.0:
        (soft if sf > 1.0 else why).append(
            f"a safety factor of {sf:.3g} is far from any design. Check the unit: {name} in MPa, not GPa or Pa")


# --- 1. fatigue ---------------------------------------------------------------

def fatigue_check(
    stress_range_mpa: float,
    mean_stress_mpa: float = 0.0,
    cycles: float = 1_000_000.0,
    material: str = "Steel-1045",
    endurance_mpa: float | None = None,
    uts_mpa: float | None = None,
    s1000_fraction: float = 0.9,
    endurance_cycles: float = 1_000_000.0,
) -> dict:
    """Rate fatigue life (S-N Basquin + Goodman mean-stress correction).

    Amplitude σ_a = stress_range/2, mean σ_m = mean_stress. The infinite-life
    safety factor is Goodman: 1/n = σ_a/σ_e + σ_m/σ_uts. For finite life the mean
    is folded into an equivalent fully-reversed amplitude σ_ar = σ_a/(1−σ_m/σ_uts),
    then read off a log-log S-N line from (1e3, s1000_fraction·σ_uts) to
    (endurance_cycles, σ_e). σ_e defaults to the Materials DB fatigue endurance,
    else 0.4·σ_uts (flagged in `endurance_basis`).

    `pass` = the part survives the required `cycles` (σ_ar ≤ σ_e ⇒ infinite life).
    A tensile mean ≥ σ_uts is a static overload (`pass` false at any cycle count).

    Returns {stress_amplitude_mpa, mean_stress_mpa, endurance_mpa, uts_mpa,
    equiv_reversed_mpa, safety_factor, life_cycles, required_cycles, pass,
    governing_mode, endurance_basis, warnings, valid_range_ok}. valid_range_ok and `pass`
    are false where stress-life does not apply: a peak past the card's yield, a life under
    1000 cycles, or an endurance that belongs to another strength. Raises ValueError without
    a usable σ_uts."""
    if not 0.0 <= stress_range_mpa < math.inf or not math.isfinite(mean_stress_mpa):
        raise ValueError(f"stress_range_mpa = {stress_range_mpa} is maximum less minimum stress, so it is >= 0, and both "
                         "stresses must be finite")
    if not 1e3 < endurance_cycles < math.inf:
        raise ValueError(f"endurance_cycles = {endurance_cycles:g} is where the S-N line levels off, past 1000: 1e6 for steel, "
                         "5e8 for aluminium")
    if not 0.0 < s1000_fraction <= 1.0:
        raise ValueError(f"s1000_fraction = {s1000_fraction:g} is a fraction of the ultimate strength, such as 0.9")
    if not 1.0 <= cycles < math.inf:
        raise ValueError(f"cycles = {cycles} is a count, at least 1")
    P.require("strength_mpa", uts_mpa, "uts_mpa")
    P.require("strength_mpa", endurance_mpa, "endurance_mpa")
    sa = stress_range_mpa / 2.0
    sm = mean_stress_mpa
    why, soft = [], []

    uts = uts_mpa if uts_mpa is not None else _mat_value(material, "uts_mpa")
    if not uts:
        raise ValueError(f"no ultimate strength for {material!r}; pass uts_mpa")

    if endurance_mpa is not None:
        se, basis = endurance_mpa, "explicit"
    else:
        se = _mat_value(material, "fatigue_mpa")
        if se:
            basis = "material"
        else:
            se, basis = 0.4 * uts, "estimated_0.4_uts"
    # Two numbers of two materials make an S-N line of neither
    if basis == "material" and P.far_from("uts_mpa", uts_mpa, _mat_value(material, "uts_mpa"), material, "MPa", 1.5):
        why.append(f"the endurance limit of {se:.3g} MPa is {material}'s, whose ultimate strength is "
                   f"{_mat_value(material, 'uts_mpa'):.3g} MPa and not {uts:.3g}: name the material, or pass endurance_mpa "
                   "with uts_mpa")
    elif basis == "material" and uts_mpa is not None and material == _DEFAULT_MATERIAL:
        soft.append(f"the endurance limit of {se:.3g} MPa is {material}'s, the default: name the material, or pass endurance_mpa")
    if se >= s1000_fraction * uts:
        why.append(f"an endurance limit of {se:.3g} MPa is over the strength at 1000 cycles, {s1000_fraction * uts:.3g} MPa: they "
                   "are not of one material (steel's is about half its ultimate strength)")
    # Stress-life is for nominal stresses that stay elastic (Langer's line)
    card_uts = _mat_value(material, "uts_mpa")
    named = material != _DEFAULT_MATERIAL and card_uts and uts_mpa and abs(uts_mpa / card_uts - 1.0) <= 0.1
    y = _mat_value(material, "yield_mpa") if uts_mpa is None or named else None
    if y and abs(sm) + sa > y:
        why.append(f"the peak stress of {abs(sm) + sa:.3g} MPa is past {material}'s yield of {y:.3g} MPa: the part yields in the "
                   "first cycle, which this stress-life method does not see. Lower the stress, or use strain life")

    goodman_denom = sa / se + max(sm, 0.0) / uts
    sf = (1.0 / goodman_denom) if goodman_denom > 0 else float("inf")
    _misread(sf, "stress_range_mpa and mean_stress_mpa", why, soft)

    # static-overload screen: a tensile mean (or peak) at/above UTS fails outright.
    if sm >= uts or (sm + sa) >= uts:
        return P.disown(_fatigue_result(sa, sm, se, uts, None, min(sf, 0.99), 0.0, cycles,
                                        False, "static_overload", basis, soft), why)

    # equivalent fully-reversed amplitude (Goodman) -> S-N line.
    s_ar = sa / (1.0 - sm / uts) if sm < uts else float("inf")
    s1000 = s1000_fraction * uts
    if s_ar <= se or se >= s1000:
        # below the endurance limit: infinite life. (A line that rises has no life to read off.)
        return P.disown(_fatigue_result(sa, sm, se, uts, s_ar, sf, None, cycles,
                                        s_ar <= se, "infinite_life" if s_ar <= se else "fully_reversed_fatigue",
                                        basis, soft), why)

    b = math.log10(se / s1000) / math.log10(endurance_cycles / 1e3)
    log_n = 3.0 + (math.log10(s_ar) - math.log10(s1000)) / b
    life = 10.0 ** log_n

    if life < 1e3:
        why.append(f"a life under 1000 cycles is low-cycle fatigue: the S-N line starts at 1000 and {life:.3g} is read off its "
                   "extension. Use strain life")
    ok = life >= cycles
    mode = "goodman_mean_stress" if sm > 0 else "fully_reversed_fatigue"
    return P.disown(_fatigue_result(sa, sm, se, uts, s_ar, sf, life, cycles, ok, mode, basis, soft), why)


def _fatigue_result(sa, sm, se, uts, s_ar, sf, life, cycles, ok, mode, basis, soft):
    return {
        "stress_amplitude_mpa": sig(sa, 2),
        "mean_stress_mpa": sm,
        "endurance_mpa": sig(se, 4),
        "uts_mpa": sig(uts, 4),
        "equiv_reversed_mpa": (sig(s_ar, 2) if s_ar is not None and math.isfinite(s_ar) else None),
        "safety_factor": (sig(sf, 3) if math.isfinite(sf) else None),
        "life_cycles": (round(life) if life is not None else None),
        "required_cycles": round(cycles),
        "pass": ok,
        "governing_mode": mode,
        "endurance_basis": basis,
        "warnings": soft,
    }


# --- 2. fracture --------------------------------------------------------------

def fracture_check(
    stress_mpa: float,
    crack_len_mm: float,
    material: str = "Steel-1045",
    geometry_factor: float = 1.12,
    fracture_toughness_mpa_sqrt_m: float | None = None,
) -> dict:
    """Rate brittle fracture (LEFM): K = Y·σ·√(π·a) vs K_IC.

    a is the crack length in mm (converted to m). Y (geometry_factor) defaults to
    1.12 — a single-edge through-crack; use 1.0 for a centre crack. K_IC defaults
    to the Materials DB fracture toughness. The critical crack length inverts the
    same relation: a_c = (K_IC/(Y·σ))²/π.

    Returns {k_applied_mpa_sqrt_m, k_ic_mpa_sqrt_m, geometry_factor,
    safety_factor, margin, critical_crack_mm, pass, warnings, valid_range_ok}. `pass` =
    K < K_IC. A crack past a_c yields safety_factor < 1 and a negative margin (never a
    false-positive SF). valid_range_ok and `pass` are false where K does not decide: stress
    over 0.8 of the card's yield or past any solid's, compression, or a metal crack under
    0.02 mm. Raises
    ValueError without a usable K_IC or for a non-positive crack."""
    P.positive(crack_len_mm=crack_len_mm, geometry_factor=geometry_factor)
    if not math.isfinite(stress_mpa):
        raise ValueError("stress_mpa must be finite")
    P.require("fracture_toughness_mpa_sqrt_m", fracture_toughness_mpa_sqrt_m, "fracture_toughness_mpa_sqrt_m")
    kic = (fracture_toughness_mpa_sqrt_m if fracture_toughness_mpa_sqrt_m is not None
           else _mat_value(material, "fracture_mpa_sqrt_m"))
    if not kic:
        raise ValueError(
            f"no fracture toughness for {material!r}; pass fracture_toughness_mpa_sqrt_m"
        )
    why, soft = [P.outside("strength_mpa", max(stress_mpa, 0.01), "stress_mpa")], []
    if material != _DEFAULT_MATERIAL:
        why.append(P.far_from("fracture_toughness_mpa_sqrt_m", fracture_toughness_mpa_sqrt_m,
                              _mat_value(material, "fracture_mpa_sqrt_m"), material, "MPa.sqrt(m)"))
    # A toughness given on its own says nothing of the default card's yield
    y = (_mat_value(material, "yield_mpa")
         if fracture_toughness_mpa_sqrt_m is None or material != _DEFAULT_MATERIAL else None)
    if stress_mpa < 0:
        why.append("a compressive stress closes the crack, so it has no K: pass the tensile stress across it, or check the "
                   "part for yield and buckling")
    elif y and stress_mpa > 0.8 * y:
        why.append(f"the stress of {stress_mpa:.3g} MPa is over 0.8 of {material}'s yield, {y:.3g} MPa: the section goes plastic "
                   "and fails by collapse before K reaches the toughness")
    # Glass and ceramics do fail from such flaws, and so does cemented carbide, up to 25 MPa.sqrt(m), whose grains are 1 um
    brittle = 25.0 if fracture_toughness_mpa_sqrt_m is not None and material == _DEFAULT_MATERIAL else 10.0
    if crack_len_mm < 0.02 and kic >= brittle:
        why.append(f"crack_len_mm = {crack_len_mm:.3g} is smaller than a metal's grain, where K does not govern, and than any "
                   "inspection finds. Check the unit: it is mm, not m")
    if not 0.3 <= geometry_factor <= 10.0:
        why.append(f"geometry_factor = {geometry_factor:g}: Y is 0.64 for a penny crack, 1.12 at an edge and under 10 even for "
                   "a nearly broken section")
    a_m = crack_len_mm / 1000.0
    k = geometry_factor * stress_mpa * math.sqrt(math.pi * a_m)
    sf = kic / k if k > 0 else float("inf")
    _misread(sf, "stress_mpa", why, soft)
    a_c_m = (kic / (geometry_factor * stress_mpa)) ** 2 / math.pi if stress_mpa > 0 else float("inf")
    return P.disown({
        "k_applied_mpa_sqrt_m": sig(k, 3),
        "k_ic_mpa_sqrt_m": sig(kic, 4),
        "geometry_factor": geometry_factor,
        "safety_factor": (sig(sf, 3) if math.isfinite(sf) else None),
        "margin": (round(sf - 1.0, 3) if math.isfinite(sf) else None),
        "critical_crack_mm": (sig(a_c_m * 1000.0, 3) if math.isfinite(a_c_m) else None),
        "pass": k < kic,
        "warnings": soft,
    }, why)


# --- 3. wear ------------------------------------------------------------------

# Order-of-magnitude Archard dimensionless wear coefficients k by category pair
# (unlubricated sliding). Calibrate to the real tribo-pair before trusting; these
# only seed a screen. Keyed by a sorted (category, category) tuple.
_WEAR_COEF = {
    ("steel", "steel"): 5e-4,
    ("aluminum", "steel"): 2e-4,
    ("polymer", "steel"): 1e-5,
    ("polymer", "polymer"): 1e-6,
}
_WEAR_COEF_DEFAULT = 1e-4


def wear_estimate(
    load_n: float,
    sliding_dist_m: float,
    material_pair: list | None = None,
    wear_coef: float | None = None,
    hardness_mpa: float | None = None,
    apparent_area_mm2: float | None = None,
    max_depth_mm: float | None = None,
) -> dict:
    """Estimate sliding wear (Archard): V = k·F·s/H.

    k (wear_coef) is empirical — pass it explicitly when you have it, else it is
    looked up by the material_pair's category pair (order-of-magnitude only). H
    (hardness_mpa, not HB or HRC) defaults to the Tabor estimate 3·σ_y of the softer pair member,
    else 1000 MPa. Volume V is in mm³; with apparent_area_mm2 a mean depth_loss is
    reported, gated against max_depth_mm.

    Returns {wear_coef, hardness_mpa, volume_loss_mm3, depth_loss_mm,
    coef_basis, hardness_basis, pass, warnings, valid_range_ok}. valid_range_ok and
    `pass` are false when the contact pressure passes H/3, where wear stops being
    proportional to load, when max_depth_mm has no area to be checked with, when
    hardness_mpa is under the pair's own strength, or when the depth is over ten times the width of the face. Raises
    ValueError on non-positive H."""
    P.positive(wear_coef=wear_coef, hardness_mpa=hardness_mpa, apparent_area_mm2=apparent_area_mm2,
               max_depth_mm=max_depth_mm)
    P.require("hardness_mpa", hardness_mpa, "hardness_mpa")
    if not (0.0 <= load_n < math.inf and 0.0 <= sliding_dist_m < math.inf):
        raise ValueError("load_n and sliding_dist_m must be >= 0")
    if material_pair and len(material_pair) != 2:
        raise ValueError(f"material_pair is two names, not {len(material_pair)}")
    why, soft = [], []
    if material_pair and (wear_coef is None or hardness_mpa is None):
        missing = [m for m in material_pair if _category(m) is None]
        if missing:
            why.append(f"{' and '.join(map(repr, missing))} not in the materials list, so a default wear coefficient or "
                       "hardness was assumed: name a card from material_list, or pass wear_coef and hardness_mpa")
    if wear_coef is not None and wear_coef > 0.1:
        why.append(f"wear_coef = {wear_coef:.3g} is past the worst seizing metals (0.01 to 0.03): K is dimensionless, 1e-8 to "
                   "1e-2, and not mm3/N/m")
    elif wear_coef is not None and wear_coef < 1e-11:       # full lubrication ends near 1e-10
        why.append(f"wear_coef = {wear_coef:.3g} is under any that was measured, 1e-10 with full lubrication: K is dimensionless, "
                   "and a rate in m2/N has to be multiplied by the hardness in Pa")
    cats = [(_category(m) or "?") for m in (material_pair or [])]
    bearing = None                                          # hardness of the metal under a coat, which carries the load

    if wear_coef is not None:
        k, coef_basis = wear_coef, "explicit"
    elif len(cats) == 2:
        k = _WEAR_COEF.get(tuple(sorted(cats)), _WEAR_COEF_DEFAULT)
        coef_basis = f"category_pair:{'+'.join(sorted(cats))}"
    else:
        k, coef_basis = _WEAR_COEF_DEFAULT, "default"

    if hardness_mpa is not None:
        h, h_basis = hardness_mpa, "explicit"
        # case hardening makes a mild steel ten times harder than its yield says; a coat has its own hardness, from
        # hard anodising at 3000 MPa to diamond-like carbon at 40000, and Archard's is that of the face that rubs
        yields = [y for y in (_mat_value(m, "yield_mpa") for m in material_pair or []) if y]
        # no metal is dented by less than it breaks at; a plastic is by less than its dry yield once it is damp (nylon 6: 70 MPa for
        # both), and a fibre composite across its fibres
        holds = min(((v, m) for m in material_pair or [] if _category(m) != "composite" and (
            v := 0.5 * (_mat_value(m, "yield_mpa") or 0.0) if _category(m) == "polymer" else _mat_value(m, "uts_mpa"))), default=None)
        if holds and hardness_mpa < holds[0]:
            why.append(f"hardness_mpa = {hardness_mpa:g} is under the {holds[0]:.4g} MPa that {holds[1]} holds, and a dent takes about three times "
                       "that. Check the unit: HB and HV are kgf/mm2, times 9.81 in MPa, 60 HRC is 7000 MPa and 1 GPa 1000. If it is a soft "
                       "coat's, name the coat's material")
        elif yields:
            base = 3.0 * min(yields)
            coat = hardness_mpa > 20.0 * base and 2000.0 <= hardness_mpa <= 40000.0
            (soft if coat else why).append(P.far_from(
                "hardness_mpa", hardness_mpa, base, "3 x yield for the softer of the pair", "MPa", 20.0,
                "taken as a hard coat's, so the volume holds only until the coat is through. It is MPa, not psi" if coat
                else "check the unit, or name the material it belongs to"))
            bearing = base if coat else None
    elif material_pair:
        yields = [_mat_value(m, "yield_mpa") for m in material_pair]
        yields = [y for y in yields if y]
        if yields:
            h, h_basis = 3.0 * min(yields), "tabor_3x_yield"
        else:
            h, h_basis = 1000.0, "default"
    else:
        h, h_basis = 1000.0, "default"
    # Burwell and Strang (1952): wear is proportional to load up to a pressure of H/3
    bearing = bearing or h
    if apparent_area_mm2 is not None and load_n / apparent_area_mm2 > bearing / 3.0:
        why.append(f"a contact pressure of {load_n / apparent_area_mm2:.3g} MPa is over a third of the hardness, {bearing:.3g} MPa: the "
                   "softer part yields and wear runs away, faster than this law. Spread the load")
    if max_depth_mm is not None and apparent_area_mm2 is None:
        why.append("max_depth_mm was checked against nothing: pass apparent_area_mm2, which the depth is worked out from")

    h_pa = h * 1e6
    vol_m3 = k * load_n * sliding_dist_m / h_pa
    vol_mm3 = vol_m3 * 1e9
    depth_mm = (vol_mm3 / apparent_area_mm2) if apparent_area_mm2 else None
    # a long carbon brush is worn to six times its width, a stick of chalk to nine
    if depth_mm and depth_mm > 10.0 * math.sqrt(apparent_area_mm2):
        why.append(f"a wear depth of {depth_mm:.4g} mm on a face of {apparent_area_mm2:.4g} mm2 is more than the part has. Check that "
                   f"sliding_dist_m = {sliding_dist_m:.4g} is in metres (1 km is 1000), then wear_coef and hardness_mpa")
    ok = True if (max_depth_mm is None or depth_mm is None) else depth_mm <= max_depth_mm
    return P.disown({
        "wear_coef": k,
        "hardness_mpa": sig(h, 4),
        "volume_loss_mm3": sig(vol_mm3, 4),
        "depth_loss_mm": sig(depth_mm, 5),
        "coef_basis": coef_basis,
        "hardness_basis": h_basis,
        "pass": ok,
        "warnings": [w for w in soft if w],
    }, why)


# --- 4. creep screen ----------------------------------------------------------

def creep_flag(
    stress_mpa: float,
    temp_c: float,
    material: str = "Steel-1045",
    max_service_temp_c: float | None = None,
) -> dict:
    """Screen for creep risk by comparing operating temperature to the material's
    max service temperature (Materials DB `service_temp_c`, or an override).

    This is a *screen*, not a Larson-Miller life model: it flags when sustained
    load at temperature warrants a real creep analysis. `pass` = operating temp is
    below the service limit. Returns {operating_temp_c, service_temp_c, margin_c,
    stress_mpa, creep_risk, pass, reason, warnings, valid_range_ok}. valid_range_ok and
    `pass` are false where temperature alone does not decide: stress past the card's yield,
    a polymer held at over a quarter of it, or a metal past 0.3 to 0.4 of its melting point under
    more than it holds there for years. Raises ValueError without a service
    temperature."""
    if not (temp_c > -273.15 and math.isfinite(temp_c) and math.isfinite(stress_mpa)):
        raise ValueError(f"temp_c = {temp_c} is in degrees Celsius, above -273.15, and stress_mpa must be finite")
    t_svc = (max_service_temp_c if max_service_temp_c is not None
             else _mat_value(material, "service_temp_c"))
    if t_svc is None:
        raise ValueError(
            f"no service temperature for {material!r}; pass max_service_temp_c"
        )
    if not math.isfinite(t_svc):
        raise ValueError(f"max_service_temp_c = {max_service_temp_c} must be finite")
    why, soft = [P.outside("strength_mpa", max(abs(stress_mpa), 1.0), "stress_mpa")], []
    if max(temp_c, t_svc) > 4000.0:
        why.append(f"{max(temp_c, t_svc):.4g} C is past the melting point of every solid (tantalum hafnium carbide, 3900): check "
                   "temp_c and max_service_temp_c")
    named = max_service_temp_c is None or material != _DEFAULT_MATERIAL
    y = _mat_value(material, "yield_mpa") if named else None
    strength, creeps, onset = y or (_mat_value(material, "uts_mpa") if named else None), False, _creep_onset(material, temp_c)
    if y and abs(stress_mpa) >= y:
        why.append(f"{abs(stress_mpa):.3g} MPa is past {material}'s yield of {y:.3g} MPa at room temperature: it yields at once, "
                   "before it can creep")
    elif y and _category(material) == "polymer" and abs(stress_mpa) > 0.25 * y:
        # plastics design allows a sustained load of about a quarter of the short-term yield
        creeps = True
        why.append(f"{abs(stress_mpa):.3g} MPa held on {material} is over a quarter of its yield of {y:.3g} MPa: polymers creep at "
                   "any temperature under such a load, so its service temperature says nothing. Use its creep-rupture curve")
    elif strength and onset and temp_c < t_svc and abs(stress_mpa) > onset[2] * strength:
        creeps = True
        why.append(f"{abs(stress_mpa):.3g} MPa held on {material} at {temp_c:g} C, {onset[0]:.2f} of its melting point in kelvin: metals creep from "
                   f"{onset[1]:g} of it on, and its service temperature is a limit of scaling and softening, not of load. Hold the stress "
                   f"to a creep-rupture curve for the life you want: past about {onset[2] * strength:.0f} MPa there, temperature alone does not decide")
    card_t = _mat_value(material, "service_temp_c")
    if max_service_temp_c is not None and card_t is not None and abs(max_service_temp_c - card_t - 273.15) < 5.0:
        # with the default material the limit may well be another's: 677 C is alloy 718's
        (why if material != _DEFAULT_MATERIAL else soft).append(
            f"max_service_temp_c = {max_service_temp_c:g} is {material}'s {card_t:g} C in kelvin: pass it in degrees Celsius")
    margin = t_svc - temp_c
    risk = temp_c >= t_svc or creeps
    return P.disown({
        "operating_temp_c": temp_c,
        "service_temp_c": t_svc,
        "margin_c": round(margin, 1),
        "stress_mpa": stress_mpa,
        "creep_risk": risk,
        "pass": not risk,
        "reason": ("operating temp at/above service limit — run a creep analysis"
                   if temp_c >= t_svc else "below service temperature, but under a stress it creeps at — run a creep analysis"
                   if creeps else "below service temperature"),
        "warnings": soft,
    }, why)
