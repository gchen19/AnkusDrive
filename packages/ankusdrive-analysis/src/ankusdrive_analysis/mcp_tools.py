"""The hand calculations and pure manufacturing checks, written once for both servers
(issue #573).

Each function here is the MCP tool of that name: its parameters and docstring are what
a client sees, from ``ankusdrive-analysis mcp`` and from ``ankusdrive mcp`` alike. Its
body checks and gathers the arguments, then hands them to ``_run(name, **params)``.

* ``ankusdrive-analysis mcp`` registers these functions as they are: ``_run`` calls the
  analysis function ``TARGETS[name]`` names, in-process, with no FreeCAD.
* ``ankusdrive mcp`` registers the copies ``bound(call)`` returns, whose ``_run`` is
  ``call``: its FreeCAD worker, whose handler of the same name calls that same
  analysis function. So the worker's journal, call guard and timeouts still apply.

``tests/test_analysis_mcp.py`` fails when a worker handler calls something other than
``TARGETS`` says, or when ``ankusdrive`` stops registering exactly these tools.
"""
from __future__ import annotations

import importlib
import types
from typing import Any, Callable


def _run(name: str, **params: Any) -> Any:
    """Call the analysis function behind tool ``name`` with ``params``, in-process."""
    module, function = TARGETS[name]
    return getattr(importlib.import_module(f"{__package__}.{module}"), function)(**params)


def bound(call: Callable[..., Any]) -> dict:
    """``{name: (function, title)}`` like ``TOOLS``, but each function hands its
    arguments to ``call(name, **params)`` instead of running them here. Each is a new
    function object (same code, defaults, docstring and annotations), so the functions
    in ``TOOLS`` keep running in-process for the analysis server in the same process."""
    out = {}
    for name, (fn, title) in TOOLS.items():
        scope = dict(fn.__globals__)
        scope["_run"] = call
        copy = types.FunctionType(fn.__code__, scope, fn.__name__, fn.__defaults__,
                                  fn.__closure__)
        copy.__kwdefaults__ = fn.__kwdefaults__
        copy.__doc__ = fn.__doc__
        copy.__annotations__ = dict(fn.__annotations__)
        copy.__module__ = fn.__module__
        copy.__qualname__ = fn.__qualname__
        out[name] = (copy, title)
    return out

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
    """Rate a bolted joint (VDI 2230-lite). Geometry from bolt_dia_mm (+pitch_mm) OR
    a standard thread named via bolt_size ("M8"/"M8x1.0") that pulls dia, pitch and
    tensile stress area; proof strength from the ISO 898-1
    property_class ("8.8") when given. Preload from torque via T=K*F*d (pass
    torque_nm OR preload_n). Returns {preload_n, tensile_stress_area_mm2,
    bolt_stress_mpa, preload_pct_proof, bolt_stress_with_load_mpa,
    tightening_stress_mpa, separation_load_n, separation_margin, pass, governing,
    warnings, valid_range_ok (false: not a bolt's numbers, see warnings)}.
    `preload_target_pct` is the preload aimed for, as a fraction of proof (0.75 default;
    0.65 for a reused bolt, 0.90 for a permanent joint): under 0.7 of it fails, and so does
    torque_nm whose torsion adds up past proof, which 0.90 reaches at K = 0.2."""
    params = {"k_factor": k_factor, "external_load_n": external_load_n,
              "joint_stiffness_ratio": joint_stiffness_ratio, "material": material,
              "preload_target_pct": preload_target_pct}
    for k, v in (("bolt_dia_mm", bolt_dia_mm), ("pitch_mm", pitch_mm),
                 ("torque_nm", torque_nm), ("preload_n", preload_n),
                 ("proof_strength_mpa", proof_strength_mpa),
                 ("bolt_size", bolt_size), ("property_class", property_class)):
        if v is not None:
            params[k] = v
    return _run("bolted_joint_check", **params)


def bearing_life(
    equivalent_load_p_n: float,
    speed_rpm: float,
    dynamic_load_c_n: float | None = None,
    designation: str | None = None,
    kind: str = "ball",
    target_hours: float | None = None,
) -> dict:
    """Basic rating life L10 (ISO 281): L10=(C/P)^p rev (p=3 ball, 10/3 roller),
    L10h=L10*1e6/(60n). Supply the dynamic rating C as dynamic_load_c_n, or pull it
    from the deep-groove ball catalog by designation (e.g. "6205" -> C=14.0 kN, also
    reporting bore/OD/width, C0 and static safety factor). Returns {l10_million_rev,
    l10_hours, load_ratio, dynamic_load_c_n, exponent, pass, warnings, valid_range_ok,
    ...} (pass vs target_hours when given). valid_range_ok and pass are false past 0.5 C
    or C0, under C/1000, or over speed: the life does not hold there."""
    params = {"equivalent_load_p_n": equivalent_load_p_n,
              "speed_rpm": speed_rpm, "kind": kind}
    for k, v in (("dynamic_load_c_n", dynamic_load_c_n),
                 ("designation", designation), ("target_hours", target_hours)):
        if v is not None:
            params[k] = v
    return _run("bearing_life", **params)


def spring_check(
    wire_dia_mm: float,
    coil_mean_dia_mm: float,
    active_coils: float,
    force_n: float | None = None,
    deflection_mm: float | None = None,
    material: str = "Steel-1045",
    free_length_mm: float | None = None,
    shear_modulus_mpa: float | None = None,
    allowable_shear_mpa: float | None = None,
    end_condition: str = "fixed_fixed",
) -> dict:
    """Rate a helical compression spring (Wahl). rate k=G d^4/(8 D^3 Na); corrected
    shear tau=Kw 8FD/(pi d^3). Pass force_n OR deflection_mm. Returns
    {spring_index, wahl_factor, rate_n_mm, force_n, deflection_mm, shear_stress_mpa,
    slenderness, buckling_flag, allowable_shear_mpa, shear_sf, pass, warnings,
    valid_range_ok}; the last and pass are false for an index outside 3-20 or a spring
    pushed solid. Leave free_length_mm out for an extension spring. buckling_flag is
    free_length/D over 5.26 for `end_condition` 'fixed_fixed' (flat parallel seats), 3.72
    'fixed_pinned', 2.63 'pinned_pinned' or 1.32 'fixed_free'.

    G and the allowable come from `material` unless overridden. `shear_modulus_mpa`
    sets G directly; `allowable_shear_mpa` replaces the 0.45·UTS estimate, which
    falls back to 700 MPa (spring steel) for a material carrying no UTS — pass it
    explicitly for anything else, since shear_sf and `pass` scale with it."""
    params = {"wire_dia_mm": wire_dia_mm, "coil_mean_dia_mm": coil_mean_dia_mm,
              "active_coils": active_coils, "material": material,
              "end_condition": end_condition}
    for k, v in (("force_n", force_n), ("deflection_mm", deflection_mm),
                 ("free_length_mm", free_length_mm),
                 ("shear_modulus_mpa", shear_modulus_mpa),
                 ("allowable_shear_mpa", allowable_shear_mpa)):
        if v is not None:
            params[k] = v
    return _run("spring_check", **params)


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
    """Rate spur-gear tooth bending (Lewis): sigma=Kv*Ft/(b*m*Y). Pass
    tangential_force_n, or power_w + pinion_speed_rpm. Returns {tangential_force_n,
    pitch_dia_mm, pitch_line_velocity_m_s, lewis_form_factor, dynamic_factor,
    dynamic_factor_estimate, bending_stress_mpa, allowable_bending_mpa, bending_sf,
    pass, warnings, valid_range_ok (null: the face is too wide to load evenly)}. First-order screen, not full AGMA. Kv is
    `dynamic_factor`, 1 (static) if left out: then above 10 m/s valid_range_ok and pass
    are false, as under 12 teeth without lewis_form_factor.
    The allowable defaults to the material's fatigue endurance (else 0.3·UTS);
    `allowable_bending_mpa` overrides it with an AGMA/spec number."""
    params = {"module_mm": module_mm, "teeth": teeth,
              "face_width_mm": face_width_mm, "material": material}
    for k, v in (("tangential_force_n", tangential_force_n), ("power_w", power_w),
                 ("pinion_speed_rpm", pinion_speed_rpm),
                 ("lewis_form_factor", lewis_form_factor),
                 ("allowable_bending_mpa", allowable_bending_mpa),
                 ("dynamic_factor", dynamic_factor)):
        if v is not None:
            params[k] = v
    return _run("gear_rating", **params)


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
    """Rate a belt drive (Eytelwein/capstan). Wrap theta=pi-2asin((D-d)/2C),
    Fe=P/V, T1/T2=e^(mu*theta) (V-belt divides mu by sin(beta/2)). Returns
    {wrap_angle_deg, belt_speed_m_s, effective_force_n, tension_ratio,
    centrifugal_tension_n, tight_side_n, slack_side_n, transmissible_power_w, pass,
    warnings, valid_range_ok}. `belt_mass_kg_m` adds the centrifugal tension mV^2; above
    30 m/s without it valid_range_ok and pass are false."""
    params = {"power_w": power_w, "small_pulley_dia_mm": small_pulley_dia_mm,
              "large_pulley_dia_mm": large_pulley_dia_mm,
              "center_distance_mm": center_distance_mm,
              "small_pulley_rpm": small_pulley_rpm, "friction_coef": friction_coef}
    for k, v in (("vbelt_groove_deg", vbelt_groove_deg),
                 ("tight_side_limit_n", tight_side_limit_n), ("belt_mass_kg_m", belt_mass_kg_m)):
        if v is not None:
            params[k] = v
    return _run("belt_drive", **params)


def press_fit_stress(
    shaft_dia_mm: float,
    hub_outer_dia_mm: float,
    interference_mm: float,
    engagement_length_mm: float,
    material: str = "Steel-A36",
    friction_coef: float = 0.15,
    youngs_modulus_mpa: float | None = None,
) -> dict:
    """Rate an interference (press/shrink) fit via Lamé. p=delta_r E (ro^2-rc^2)/
    (2 rc ro^2); hub bore hoop=p(ro^2+rc^2)/(ro^2-rc^2); torque=2pi mu p rc^2 L.
    interference_mm is diametral.

    E comes from `material`'s Materials-DB card; `youngs_modulus_mpa` overrides it.
    Every output is LINEAR in E, so a material the corpus has no modulus for is an
    ERROR, not an assumption (#269) — the message names both exits.

    `pass` is THREE-state: the hub yield check needs the card's yield_mpa, and a
    card without one (Fused-Silica, Gold, Concrete, ...) leaves the check
    unperformed. That returns pass=null with the reason in `warnings` — an
    unperformed check is not a passed one. Test `pass is True`, not truthiness.

    Returns {contact_pressure_mpa, hub_hoop_stress_mpa, torque_capacity_nm,
    axial_force_n, hub_yield_sf, youngs_modulus_mpa, youngs_basis, hub_yield_basis,
    pass, warnings, valid_range_ok (false once the hub yields or bursts: the rest is elastic)}."""
    return _run("press_fit_stress", shaft_dia_mm=shaft_dia_mm,
                 hub_outer_dia_mm=hub_outer_dia_mm, interference_mm=interference_mm,
                 engagement_length_mm=engagement_length_mm, material=material,
                 friction_coef=friction_coef,
                 youngs_modulus_mpa=youngs_modulus_mpa)


def seal_check(
    cross_section_dia_mm: float,
    groove_depth_mm: float,
    groove_width_mm: float,
    application: str = "static_radial",
    max_gland_fill_pct: float = 90.0,
) -> dict:
    """Rate an O-ring gland (pairs with oring_groove): squeeze=W-depth, fill=
    (pi/4 W^2)/(width*depth). Squeeze must sit in the application band (static_radial,
    static_axial 15-30%; dynamic, i.e. reciprocating, 10-20%, to 25% under 2 mm; others are refused), fill
    below max_gland_fill_pct. Returns {squeeze_mm, squeeze_pct, gland_fill_pct,
    squeeze_range_pct, within_squeeze, within_fill, pass, warnings, valid_range_ok}."""
    return _run("seal_check", cross_section_dia_mm=cross_section_dia_mm,
                 groove_depth_mm=groove_depth_mm, groove_width_mm=groove_width_mm,
                 application=application, max_gland_fill_pct=max_gland_fill_pct)


def chain_drive(
    teeth_small: int,
    speed_rpm: float,
    chain_pitch_mm: float | None = None,
    chain_number: str | None = None,
    strands: int = 1,
    power_w: float | None = None,
    k_r: float | None = None,
) -> dict:
    """Rate an ANSI roller-chain drive (ASME B29.1). Rated at the lower of the
    link-plate-fatigue (HP1=0.004*N1^1.08*n1^0.9*P^(3-0.07P), 0.0022 for No. 41, low speed) and
    roller-impact (HP2=1000*Kr*N1^1.5*P^0.8/n1^1.5, high speed) envelopes, P in
    inches. Give chain_pitch_mm (matching add_sprocket) OR a chain_number
    ("40","60",...) for pitch+Kr; strands scale by the B29.1 factor. Powers in W.
    Returns {rated_power_w, type1_power_w, type2_power_w, governing, strands,
    strand_factor, ..., power_sf?, pass, warnings, valid_range_ok}; the last and pass are
    false where the pins gall (too fast for the pitch). `k_r` overrides the roller-impact
    constant (17 for No. 40-240, 29 for No. 25 and 35, 3.4 for No. 41) for a chain
    outside the ANSI table: give it with chain_pitch_mm."""
    params = {"teeth_small": teeth_small, "speed_rpm": speed_rpm, "strands": strands}
    for k, v in (("chain_pitch_mm", chain_pitch_mm), ("chain_number", chain_number),
                 ("power_w", power_w), ("k_r", k_r)):
        if v is not None:
            params[k] = v
    return _run("chain_drive", **params)


def weld_group(
    segments: list,
    force_n: list,
    load_point_mm: list,
    leg_mm: float | None = None,
    allowable_shear_mpa: float = 96.0,
    weld_type: str = "fillet",
) -> dict:
    """Rate a planar fillet-weld group by Blodgett's treat-weld-as-a-line method.
    segments=[((x1,y1),(x2,y2)),...] (mm); force_n=[Fx,Fy(,Fz)] at
    load_point_mm=[px,py(,pz)] gives direct shear F/L, torsion T*r/J and out-of-plane
    bending M*c/I about the weld centroid, added vectorially at the worst end.
    required_leg = f_r/(0.707*allowable); given leg_mm, throat stress f_r/(0.707*leg)
    is checked vs allowable. Returns {weld_length_mm, centroid_mm, Ix_mm3, Iy_mm3,
    J_mm3, direct_shear_n_per_mm, max_shear_n_per_mm, worst_point_mm,
    required_leg_mm, throat_stress_mpa?, shear_sf?, pass (null without leg_mm), warnings,
    valid_range_ok}.
    `weld_type` only labels the group."""
    params = {"segments": segments, "force_n": force_n, "load_point_mm": load_point_mm,
              "allowable_shear_mpa": allowable_shear_mpa, "weld_type": weld_type}
    if leg_mm is not None:
        params["leg_mm"] = leg_mm
    return _run("weld_group", **params)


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
    """Rate fatigue life (S-N Basquin + Goodman mean-stress correction). σ_a =
    stress_range/2; infinite-life SF = 1/(σ_a/σ_e + σ_m/σ_uts); finite life from
    an equivalent fully-reversed amplitude on a log-log S-N line. σ_e/σ_uts come
    from the material (or overrides). pass = survives `cycles` (σ_ar ≤ σ_e ⇒
    infinite life); a tensile mean ≥ σ_uts fails outright. Returns
    {stress_amplitude_mpa, mean_stress_mpa, endurance_mpa, uts_mpa,
    equiv_reversed_mpa, safety_factor, life_cycles, required_cycles, pass,
    governing_mode, endurance_basis, warnings, valid_range_ok}; the last and pass are false
    when the peak passes yield or the life is under 1000 cycles.

    The S-N line runs from (1e3, `s1000_fraction`·UTS) to (`endurance_cycles`, σ_e).
    Both default to the steel convention (0.9 and 1e6); aluminium and other
    non-ferrous alloys have no true endurance knee, so set `endurance_cycles` to the
    life the quoted σ_e was measured at (commonly 5e8)."""
    params = {"stress_range_mpa": stress_range_mpa, "mean_stress_mpa": mean_stress_mpa,
              "cycles": cycles, "material": material,
              "s1000_fraction": s1000_fraction, "endurance_cycles": endurance_cycles}
    if endurance_mpa is not None:
        params["endurance_mpa"] = endurance_mpa
    if uts_mpa is not None:
        params["uts_mpa"] = uts_mpa
    return _run("fatigue_check", **params)


def fracture_check(
    stress_mpa: float,
    crack_len_mm: float,
    material: str = "Steel-1045",
    geometry_factor: float = 1.12,
    fracture_toughness_mpa_sqrt_m: float | None = None,
) -> dict:
    """Rate brittle fracture (LEFM): K = Y·σ·√(π·a) vs K_IC. a is crack length in
    mm; Y (geometry_factor) defaults 1.12 (edge crack), 1.0 for a centre crack.
    K_IC from the material (or override). Critical crack a_c = (K_IC/(Y·σ))²/π.
    Returns {k_applied_mpa_sqrt_m, k_ic_mpa_sqrt_m, geometry_factor, safety_factor,
    margin, critical_crack_mm, pass, warnings, valid_range_ok}; a crack past a_c gives SF<1
    and margin<0. valid_range_ok and pass are false over 0.8 of yield (not fracture)."""
    params = {"stress_mpa": stress_mpa, "crack_len_mm": crack_len_mm,
              "material": material, "geometry_factor": geometry_factor}
    if fracture_toughness_mpa_sqrt_m is not None:
        params["fracture_toughness_mpa_sqrt_m"] = fracture_toughness_mpa_sqrt_m
    return _run("fracture_check", **params)


def wear_estimate(
    load_n: float,
    sliding_dist_m: float,
    material_pair: list | None = None,
    wear_coef: float | None = None,
    hardness_mpa: float | None = None,
    apparent_area_mm2: float | None = None,
    max_depth_mm: float | None = None,
) -> dict:
    """Estimate sliding wear (Archard): V = k·F·s/H. k (wear_coef) is empirical —
    pass it, or it's looked up by the material_pair's category pair (order-of-
    magnitude). H (hardness_mpa) defaults to Tabor 3·σ_y of the softer member.
    With apparent_area_mm2 a mean depth is reported and gated by max_depth_mm.
    Returns {wear_coef, hardness_mpa, volume_loss_mm3, depth_loss_mm, coef_basis,
    hardness_basis, pass, warnings, valid_range_ok}; the last and pass are false when the
    pressure passes H/3, H is under the pair's strength (HB, HRC) or max_depth_mm has no area."""
    params = {"load_n": load_n, "sliding_dist_m": sliding_dist_m}
    for k, v in (("material_pair", material_pair), ("wear_coef", wear_coef),
                 ("hardness_mpa", hardness_mpa),
                 ("apparent_area_mm2", apparent_area_mm2),
                 ("max_depth_mm", max_depth_mm)):
        if v is not None:
            params[k] = v
    return _run("wear_estimate", **params)


def creep_flag(
    stress_mpa: float,
    temp_c: float,
    material: str = "Steel-1045",
    max_service_temp_c: float | None = None,
) -> dict:
    """Screen for creep risk: compare operating temperature to the material's max
    service temperature (Materials DB, or an override). A screen, not a
    Larson-Miller life model. pass = below the service limit. Returns
    {operating_temp_c, service_temp_c, margin_c, stress_mpa, creep_risk, pass,
    reason, warnings, valid_range_ok}; the last and pass are false past yield, for a
    polymer held over a quarter of it, or for a metal loaded in its creep range."""
    params = {"stress_mpa": stress_mpa, "temp_c": temp_c, "material": material}
    if max_service_temp_c is not None:
        params["max_service_temp_c"] = max_service_temp_c
    return _run("creep_flag", **params)


def h_estimate(
    geometry: str,
    characteristic_mm: float,
    t_surface_c: float,
    t_ambient_c: float = 25.0,
    velocity_m_s: float = 0.0,
    emissivity: float = 0.0,
    fluid: str = "air",
    k_w_mk: float | None = None,
    nu_m2_s: float | None = None,
    pr: float | None = None,
    beta_per_k: float | None = None,
    length_mm: float | None = None,
) -> dict:
    """Screening convection coefficient h (NO solver) to feed thermal_lumped /
    thermal_transient_1d / a convection BC. `geometry` and its `characteristic_mm`:
    natural (velocity_m_s = 0) 'vertical_plate' (height) | 'horizontal_cylinder'
    (diameter) | 'horizontal_plate_up' / 'horizontal_plate_down' (the way the surface
    faces; area/perimeter) | 'fin_channel' (gap; `length_mm` = fin height); forced
    'flat_plate' (length) | 'cylinder_crossflow' (diameter) | 'duct' (hydraulic diameter,
    `t_ambient_c` = bulk; `length_mm` adds the entry's higher h). `fluid` is a fluid_props
    name, or give k_w_mk + nu_m2_s + pr (+ beta_per_k for natural). emissivity > 0 adds
    linearized radiation into h_total_w_m2k.

    fidelity='correlation', band_pct the literature scatter (±10–25 %). Escalate to the conjugate solve
    `cht_channel_submit` (or a meshed convection BC via thermal_transient_submit)
    when the thermal margin is within ~2× band_pct. Returns {geometry, mode,
    correlation, h_conv_w_m2k, h_rad_w_m2k, h_total_w_m2k, nusselt, reynolds,
    rayleigh, prandtl, film_temp_c, fidelity, band_pct, valid_range_ok, warnings,
    escalate_to}."""
    params = {"geometry": geometry, "characteristic_mm": characteristic_mm,
              "t_surface_c": t_surface_c, "t_ambient_c": t_ambient_c,
              "velocity_m_s": velocity_m_s, "emissivity": emissivity,
              "fluid": fluid}
    for k, v in (("k_w_mk", k_w_mk), ("nu_m2_s", nu_m2_s), ("pr", pr),
                 ("beta_per_k", beta_per_k), ("length_mm", length_mm)):
        if v is not None:
            params[k] = v
    return _run("h_estimate", **params)


def plate_check(
    shape: str,
    thickness_mm: float,
    pressure_kpa: float,
    a_mm: float | None = None,
    b_mm: float | None = None,
    diameter_mm: float | None = None,
    support: str = "simply_supported",
    youngs_gpa: float | None = None,
    material: str | None = None,
    poisson: float = 0.3,
) -> dict:
    """Handbook bending of a uniformly loaded flat plate (NO solver) — the
    "do I need FEM at all?" screen. `shape`: 'rectangular' (a_mm × b_mm, short side
    drives; Roark/Timoshenko coefficients σ=β·q·b²/t², δ=α·q·b⁴/(E·t³),
    interpolated in a/b, at `poisson`) | 'circular' (diameter_mm; exact closed forms).
    `support`: 'simply_supported' | 'clamped' (all edges). E from youngs_gpa or a
    Materials-DB `material` (which also supplies yield for yield_safety_factor).
    Exact within thin-plate theory, and the limits are returned as flags
    (thin_plate_ok: span/t ≥ 10; small_deflection_ok: δ ≤ t/2) — a tripped flag
    means escalate to the CCX fem_* pipeline (escalate_to='fem_run').

    Returns {shape, support, aspect_ratio, beta, alpha, sigma_max_mpa,
    deflection_max_mm, yield_safety_factor, thin_plate_ok, small_deflection_ok,
    fidelity, band_pct, valid_range_ok (null: could not tell,
    see warnings), warnings, escalate_to}."""
    params = {"shape": shape, "thickness_mm": thickness_mm,
              "pressure_kpa": pressure_kpa, "support": support, "poisson": poisson}
    for k, v in (("a_mm", a_mm), ("b_mm", b_mm), ("diameter_mm", diameter_mm),
                 ("youngs_gpa", youngs_gpa), ("material", material)):
        if v is not None:
            params[k] = v
    return _run("plate_check", **params)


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
    """Exact column-buckling screen (Euler + Johnson, NO solver) — the closed-form
    twin the CalculiX `fem_buckling` eigen-solve is gated against (as `beam_modal`
    is to `fem_modal`). Section: width_mm+height_mm (solid rectangle, weak axis
    automatic), diameter_mm (round), or explicit area_mm2+i_min_mm4. E/σ_y from
    youngs_gpa/yield_mpa or a Materials-DB `material`. `end_condition`:
    'pinned_pinned' | 'fixed_free' | 'fixed_pinned' | 'fixed_fixed' (theoretical K).
    Euler σ_cr=π²E/λ² above the transition slenderness √(2π²E/σ_y), Johnson
    parabola below (both exactly σ_y/2 at it). With load_n the safety factor
    P_cr/P is returned. Escalate to `fem_buckling` for non-prismatic /
    eccentric / built-up cases.

    Returns {end_condition, k_factor, slenderness, transition_slenderness,
    governing, sigma_cr_mpa, p_cr_n, area_mm2, i_min_mm4, radius_gyration_mm,
    safety_factor, fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    params = {"length_mm": length_mm, "end_condition": end_condition}
    for k, v in (("width_mm", width_mm), ("height_mm", height_mm),
                 ("diameter_mm", diameter_mm), ("area_mm2", area_mm2),
                 ("i_min_mm4", i_min_mm4), ("youngs_gpa", youngs_gpa),
                 ("yield_mpa", yield_mpa), ("material", material),
                 ("load_n", load_n)):
        if v is not None:
            params[k] = v
    return _run("beam_buckling", **params)


def plastic_collapse(
    length_mm: float,
    width_mm: float,
    height_mm: float,
    yield_mpa: float | None = None,
    material: str | None = None,
    load_n: float | None = None,
    support: str = "cantilever",
) -> dict:
    """Exact plastic-hinge collapse of a solid rectangular beam (NO solver) — the
    closed-form twin the perfectly-plastic CalculiX solve
    (`fem_set_nonlinear_material`) is gated against. The beam bends about the
    `width_mm` axis (depth = `height_mm`). σ_y from `yield_mpa` or a Materials-DB
    `material`. Elastic modulus S = b·h²/6, plastic modulus Z = b·h²/4, shape
    factor Z/S = 1.5; yield moment M_y = σ_y·S, fully-plastic moment M_p = σ_y·Z.
    `support` maps the collapse moment to a point load: 'cantilever' (M = P·L) or
    'simply_supported' (central, M = P·L/4). With `load_n` the applied moment and
    its margins to M_y / M_p (and the regime: elastic / partially_plastic /
    collapsed) are returned. A perfectly-plastic FEM solve caps the surface stress
    at σ_y and loses equilibrium at M_p; linear theory climbs past both — that
    contrast is the gate. Escalate to `fem_set_nonlinear_material` for
    non-rectangular sections or partial-plasticity fields.

    Returns {support, S_elastic_mm3, Z_plastic_mm3, shape_factor, yield_mpa,
    yield_moment_nmm, plastic_moment_nmm, yield_load_n, collapse_load_n,
    applied_moment_nmm, margin_to_yield, margin_to_collapse, regime, fidelity,
    band_pct, valid_range_ok, warnings, escalate_to}."""
    params = {"length_mm": length_mm, "width_mm": width_mm, "height_mm": height_mm,
              "support": support}
    for k, v in (("yield_mpa", yield_mpa), ("material", material),
                 ("load_n", load_n)):
        if v is not None:
            params[k] = v
    return _run("plastic_collapse", **params)


def elastica_deflection(
    load_n: float,
    length_mm: float,
    youngs_gpa: float | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
    i_mm4: float | None = None,
    material: str | None = None,
) -> dict:
    """Exact large-deflection cantilever tip — Bisshopp–Drucker elastica (NO
    solver) — the closed-form twin the *NLGEOM CalculiX solve is gated against.
    Section: width_mm+height_mm (solid rectangle, I = b·h³/12, load transverse to
    height_mm) or explicit i_mm4. E from youngs_gpa or a Materials-DB `material`.
    Load parameter α = P·L²/(E·I); the tip slope solves the elliptic-integral
    elastica. Linear theory δ/L = α/3 over-predicts the transverse tip and ignores
    the axial draw-in — the elastica captures both, and `nonlinear_over_linear` is
    the divergence the solve must reproduce. Valid for tip slope < ~80° (α ≲ 3.5);
    beyond that escalate to a follower-load `fem_set_nonlinear_material` solve.

    Returns {alpha, tip_slope_deg, tip_disp_mm (transverse), tip_x_mm (axial
    projection), axial_drawin_mm, linear_tip_mm, nonlinear_over_linear, youngs_mpa,
    I_mm4, fidelity, band_pct, valid_range_ok (null: could not tell,
    see warnings), warnings, escalate_to}."""
    params = {"load_n": load_n, "length_mm": length_mm}
    for k, v in (("youngs_gpa", youngs_gpa), ("width_mm", width_mm),
                 ("height_mm", height_mm), ("i_mm4", i_mm4), ("material", material)):
        if v is not None:
            params[k] = v
    return _run("elastica_deflection", **params)


def hertz_contact(
    load_n: float,
    radius_mm: float,
    youngs1_gpa: float | None = None,
    poisson1: float | None = None,
    material1: str | None = None,
    radius2_mm: float | None = None,
    youngs2_gpa: float | None = None,
    poisson2: float | None = None,
    material2: str | None = None,
    length_mm: float | None = None,
) -> dict:
    """Exact Hertzian contact pressure (NO solver): a sphere of `radius_mm` on a flat
    (default) or on a second sphere `radius2_mm` (negative for a conforming socket), or
    with `length_mm` parallel cylinders in line contact. Each body's elastics from
    youngs#_gpa+poisson# or a Materials-DB `material#`; body 2 defaults to body 1.
    Warns, with valid_range_ok false, where the theory ends: a patch over a tenth of the
    radius, or a peak over 1.6 x the yield of a `material#` (then use
    fem_set_nonlinear_material).

    Returns {e_star_mpa, effective_radius_mm, contact_radius_mm (line: half-width),
    peak_pressure_mpa, mean_pressure_mpa, approach_mm (null for line), a_over_R, fidelity,
    band_pct, valid_range_ok (null: could not tell,
    see warnings), warnings, escalate_to}."""
    params = {"load_n": load_n, "radius_mm": radius_mm}
    for k, v in (("youngs1_gpa", youngs1_gpa), ("poisson1", poisson1),
                 ("material1", material1), ("radius2_mm", radius2_mm),
                 ("youngs2_gpa", youngs2_gpa), ("poisson2", poisson2),
                 ("material2", material2), ("length_mm", length_mm)):
        if v is not None:
            params[k] = v
    return _run("hertz_contact", **params)


def laminate_properties(
    layers: list,
    width_mm: float = 1.0,
    delta_T: float | None = None,
    force_n: float | None = None,
    moment_nmm: float | None = None,
) -> dict:
    """Effective stiffness, thermal warp, and first-ply failure of a bonded stack of
    isotropic layers (NO solver), e.g. 1 metal + 1 plastic layer.

    `layers` is the stack bottom→top; each entry is a mapping with a `thickness`
    (mm) and either a corpus `material` name or explicit `E`/`youngs_mpa`/
    `youngs_gpa` (+ optional `nu`/`poisson`, `yield_mpa`, `cte`/`cte_per_k`,
    `density_kg_m3`, `thermal_conductivity_w_mk`); explicit values override the
    card. Ply keys (E2, G12, angle) are refused. `width_mm` scales EI / first-ply.
    `delta_T` (K) gives the thermal curvature; with it, `force_n` (along the neutral
    axis, total across width) or `moment_nmm` (about it) come the layer stresses,
    thermal ones included, and the first-ply margin. load_factor_to_yield multiplies
    force and moment at that delta_T.

    Escalate to a layered `fem_run` solve (fem_mesh with a list of bodies) for thick
    stacks, anticlastic curvature or free-edge interlaminar stress.

    Returns {n_layers, width_mm, total_thickness_mm, layers, E_inplane_mpa,
    E_through_mpa, neutral_axis_mm, EI_eff_nmm2, E_flex_mpa, A_matrix, B_matrix,
    D_matrix, coupling_ratio, asymmetric, rho_eff_kg_m3, cte_eff_per_k,
    k_through_w_mk, k_inplane_w_mk, delta_T, thermal_curvature_per_mm,
    radius_of_curvature_mm, timoshenko_curvature_per_mm, applied_force_n,
    applied_moment_nmm, kappa_applied_per_mm, axial_strain, layer_stresses,
    first_ply, fidelity, band_pct, valid_range_ok (null: could not tell,
    see warnings), warnings, escalate_to}."""
    params = {"layers": layers, "width_mm": width_mm}
    for k, v in (("delta_T", delta_T), ("force_n", force_n),
                 ("moment_nmm", moment_nmm)):
        if v is not None:
            params[k] = v
    return _run("laminate_properties", **params)


def beam_modal(
    length_mm: float,
    width_mm: float,
    height_mm: float,
    boundary: str = "cantilever",
    n_modes: int | None = None,
    youngs_gpa: float | None = None,
    density_kg_m3: float | None = None,
    material: str | None = None,
) -> dict:
    """Exact Euler-Bernoulli natural frequencies of a uniform rectangular beam — the
    closed-form modal oracle (no solver), and the band the CalculiX `fem_modal`
    eigen-solve is gated against. f_n = (βL)_n²/(2π)·sqrt(E·I/(ρ·A·L⁴)); the beam bends
    in `height_mm` (I = width·height³/12, so a slender beam's lowest mode is the
    thinnest-direction bend). `boundary`: 'cantilever' | 'simply_supported' |
    'clamped_clamped' | 'free_free' | 'clamped_pinned' (up to 5 modes each;
    default up to 3, those shear lowers by under 10 %). Material
    via `youngs_gpa`+`density_kg_m3`, or a Materials-DB `material` name. Slender-beam
    theory — accurate while length ≫ height (thick beams need a Timoshenko correction).

    Returns {boundary, n_modes, frequencies_hz, beta_l, first_mode_hz, youngs_gpa,
    density_kg_m3, area_mm2, I_mm4, slenderness, warnings, valid_range_ok}."""
    params = {"length_mm": length_mm, "width_mm": width_mm, "height_mm": height_mm,
              "boundary": boundary}
    for k, v in (("n_modes", n_modes), ("youngs_gpa", youngs_gpa), ("density_kg_m3", density_kg_m3),
                 ("material", material)):
        if v is not None:
            params[k] = v
    return _run("beam_modal", **params)


def drop_impact(
    drop_height_mm: float,
    crush_distance_mm: float | None = None,
    deceleration_limit_g: float | None = None,
    pulse: str = "linear_spring",
    mass_g: float | None = None,
) -> dict:
    """Drop/impact screen by exact energy balance (NO solver). Give
    crush_distance_mm (available cushion/crumple stroke) -> deceleration, OR
    deceleration_limit_g (fragility spec) -> required stroke — exactly one.
    G_avg = 1 + h/d (force over weight, as an accelerometer reads; mass cancels); g_peak = pulse_factor·G_avg with `pulse`
    bounding the shape: 'constant' (ideal crush, 1×) | 'linear_spring' (elastic,
    2×) | 'half_sine' (π/2×). v = √(2gh). mass_g only adds peak_force_n and
    energy_j. fidelity='exact'; where the part is stressed, or what an edge/corner
    strike changes, is escalate_to='impact_dynamics_submit'.

    Returns {drop_height_mm, impact_velocity_m_s, pulse, pulse_factor,
    crush_distance_mm, g_avg, g_peak, pulse_duration_ms, deceleration_limit_g,
    required_crush_mm, energy_j, peak_force_n, fidelity, band_pct,
    valid_range_ok, warnings, escalate_to}."""
    params = {"drop_height_mm": drop_height_mm, "pulse": pulse}
    for k, v in (("crush_distance_mm", crush_distance_mm),
                 ("deceleration_limit_g", deceleration_limit_g),
                 ("mass_g", mass_g)):
        if v is not None:
            params[k] = v
    return _run("drop_impact", **params)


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
    """St-Venant bar impact, exact (NO solver): a uniform bar striking a rigid wall
    end-on. Face stress σ = ρ·c₀·v₀ with c₀ = √(E/ρ) — mass, area and length cancel,
    so only a slower strike or a softer/lighter material lowers it; contact lasts
    2L/c₀ and the bar leaves stress-free at the strike speed (restitution 1). Past
    the yield velocity v_y = σ_y/(ρ·c₀) the face yields and a bilinear material
    (`tangent_mpa`) caps at σ_y + ρ·c_p·(v₀ − v_y), c_p = √(E_t/ρ). E and ρ from
    `youngs_gpa`/`density_kg_m3` or a Materials-DB `material` (which also supplies
    yield). `area_mm2` adds force_n. The closed-form twin impact_dynamics_submit is
    gated against; also the quick ceiling on what any strike at this speed can do to
    this material. Uniaxial-stress (slender bar) theory.

    Returns {wave_speed_m_s, stress_mpa, elastic_stress_mpa, force_n,
    contact_duration_ms, rebound_velocity_m_s, yield_velocity_m_s, plastic,
    plastic_wave_speed_m_s, fidelity, band_pct, valid_range_ok, warnings,
    escalate_to}."""
    params = {"velocity_m_s": velocity_m_s, "length_mm": length_mm}
    for k, v in (("youngs_gpa", youngs_gpa), ("density_kg_m3", density_kg_m3),
                 ("material", material), ("area_mm2", area_mm2),
                 ("yield_mpa", yield_mpa), ("tangent_mpa", tangent_mpa)):
        if v is not None:
            params[k] = v
    return _run("bar_impact", **params)


def harmonic_response(
    natural_frequency_hz: float,
    damping_ratio: float,
    frequency_hz: float | None = None,
    static_deflection_mm: float | None = None,
) -> dict:
    """Exact SDOF harmonic frequency response (NO solver) — the FRF screen and the
    oracle the Elmer `harmonic_response_submit` sweep is gated against. Bridges
    `beam_modal` (f_n) and `random_vibration` (Q = 1/(2ζ)): with r = f/f_n,
    |H| = 1/√((1−r²)²+(2ζr)²), phase = atan2(2ζr, 1−r²), peak amplification
    Q = 1/(2ζ√(1−ζ²)) at f_peak = f_n·√(1−2ζ²), half-power bandwidth ≈ 2ζ·f_n.
    With `frequency_hz` the response at that drive is returned;
    `static_deflection_mm` scales it to an absolute amplitude_mm. fidelity='exact';
    ζ ≥ 1/√2 has no peak (flagged). `harmonic_response_submit` solves a
    rectangular cantilever; no tool sweeps a CAD body.

    Returns {natural_frequency_hz, damping_ratio, q_factor, f_peak_hz,
    half_power_bandwidth_hz, frequency_ratio, amplification, phase_deg,
    amplitude_mm, fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    params = {"natural_frequency_hz": natural_frequency_hz,
              "damping_ratio": damping_ratio}
    for k, v in (("frequency_hz", frequency_hz),
                 ("static_deflection_mm", static_deflection_mm)):
        if v is not None:
            params[k] = v
    return _run("harmonic_response", **params)


def thermal_lumped(
    mass_g: float,
    power_w: float,
    h_conv: float,
    area_mm2: float,
    c_p: str | float | None = None,
    material: str | None = None,
    t_ambient_c: float = 25.0,
    duration_s: float | None = None,
    emissivity: float = 0.8,
    k_w_mk: str | float | None = None,
    density_kg_m3: str | float | None = None,
) -> dict:
    """Lumped first-order transient warm-up (no mesh). ΔT_ss = P/(h·A),
    τ = m·c_p/(h·A), T(t) = T_amb + ΔT_ss·(1−e^(−t/τ)). c_p is an explicit
    value/quantity-string ('900 J/kg/K') or read from `material`. Get h_conv from
    the `h_estimate` correlation screen rather than guessing. With duration_s
    the temperature + fraction-of-steady reached are returned. Those are convection
    alone; use the *_with_radiation_c pair when radiation_significant (it exceeds a
    tenth of h_conv). One temperature holds up to a Biot number of 0.1: name the
    `material`, or give k_w_mk and density_kg_m3, to have it checked (valid_range_ok
    false above, null unchecked). Returns {t_ambient_c, delta_t_steady_k, t_steady_c,
    time_constant_s, t_final_c, reached_steady_pct, h_rad_w_m2k,
    t_steady_with_radiation_c, t_final_with_radiation_c, radiation_significant, biot,
    valid_range_ok, warnings}."""
    params = {"mass_g": mass_g, "power_w": power_w, "h_conv": h_conv,
              "area_mm2": area_mm2, "t_ambient_c": t_ambient_c,
              "emissivity": emissivity}
    for k, v in (("c_p", c_p), ("material", material), ("duration_s", duration_s),
                 ("k_w_mk", k_w_mk), ("density_kg_m3", density_kg_m3)):
        if v is not None:
            params[k] = v
    return _run("thermal_lumped", **params)


def thermal_transient_1d(
    half_thickness_mm: float,
    h_conv: float,
    duration_s: float,
    k: str | float | None = None,
    rho: str | float | None = None,
    cp: str | float | None = None,
    alpha_m2_s: float | None = None,
    material: str | None = None,
    t_initial_c: float = 100.0,
    t_ambient_c: float = 25.0,
) -> dict:
    """Exact 1-D plane-wall transient conduction (Heisler series, all terms) — the
    *distributed* (spatial-gradient) answer the lumped screen only approximates. A wall of half-thickness L cools/heats toward ambient by surface
    convection: Bi = h·L/k, Fo = α·t/L², α = k/(ρ·cₚ). Pass `alpha_m2_s`, or k+rho+cp,
    or a `material` (Materials DB: thermal_conductivity/Density/specific_heat); get
    h_conv from the `h_estimate` correlation screen rather than guessing.

    As Bi→0 the body is isothermal and this collapses to the lumped exponential
    exp(−t/τ) (cross-checked via t_center_lumped_c / lumped_agrees). Returns {biot,
    fourier, eigenvalue_1, c1, t_center_c, t_surface_c, t_center_lumped_c,
    time_constant_s, one_term_valid, lumped_agrees, valid_range_ok, warnings}."""
    params = {"half_thickness_mm": half_thickness_mm, "h_conv": h_conv,
              "duration_s": duration_s, "t_initial_c": t_initial_c,
              "t_ambient_c": t_ambient_c}
    for key, v in (("k", k), ("rho", rho), ("cp", cp), ("alpha_m2_s", alpha_m2_s),
                   ("material", material)):
        if v is not None:
            params[key] = v
    return _run("thermal_transient_1d", **params)


def waveguide_cutoff(
    a_mm: float,
    b_mm: float | None = None,
    mode: str = "TE10",
    eps_r: float = 1.0,
    freq_ghz: float | None = None,
) -> dict:
    """Exact rectangular-waveguide cutoff frequency (NO solver) — the closed-form
    twin the openEMS FDTD full-wave solve (`em_fullwave_submit`) is gated against.
    Broad wall `a_mm`, narrow wall `b_mm` (default a/2, WR convention). `mode` is
    'TE<m><n>'/'TM<m><n>'. f_c(m,n) = (c/2√εᵣ)·√((m/a)²+(n/b)²); dominant TE10
    reduces to the EXACT f_c = c/(2a√εᵣ). Below f_c the guide is evanescent
    (axial β imaginary, nothing transmits), above it propagates with guided
    wavelength λ_g = 2π/β. With a probe `freq_ghz` the regime (propagating /
    evanescent), k, β, λ_g and (below cutoff) the exact attenuation
    α = √(k_c²−k²) are returned — α is what the FDTD solve's field probes are gated
    against (`alpha_ratio`).

    Returns {mode, m, n, a_mm, b_mm, eps_r, cutoff_hz, cutoff_ghz, kc_per_m,
    next_mode_cutoff_ghz, single_mode_band_ghz, probe_freq_ghz, regime, k_per_m,
    beta_per_m, alpha_per_m, guided_wavelength_mm, fidelity, band_pct,
    valid_range_ok, warnings, escalate_to}."""
    params = {"a_mm": a_mm, "mode": mode, "eps_r": eps_r}
    for k, v in (("b_mm", b_mm), ("freq_ghz", freq_ghz)):
        if v is not None:
            params[k] = v
    return _run("waveguide_cutoff", **params)


def dipole_resonance(
    length_mm: float | None = None,
    freq_ghz: float | None = None,
    shortening: float = 0.48,
) -> dict:
    """Thin centre-fed half-wave dipole first resonance (NO solver, banded) — the
    closed-form twin the openEMS FDTD S11 antenna sweep (`em_fullwave_submit`) is
    gated against. Give EXACTLY ONE of `length_mm` (→ resonant frequency) or
    `freq_ghz` (→ resonant length). End-effect shortening k = `shortening` makes
    the resonant length a little under λ/2: L = k·λ, f_r = k·c/L (k≈0.48 textbook;
    ≈0.475 typical wire). Because k tracks the length/diameter ratio this is a
    ±band correlation (fidelity='banded', ~±3% over k∈[0.46,0.49]); an FDTD S11
    sweep must put its first resonance inside [freq_lo, freq_hi] (or [length_lo,
    length_hi]).

    Returns {given, shortening, half_wavelength_mm, resonant_length_mm,
    resonant_freq_ghz, freq_lo_ghz, freq_hi_ghz, length_lo_mm, length_hi_mm,
    fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    params = {"shortening": shortening}
    for k, v in (("length_mm", length_mm), ("freq_ghz", freq_ghz)):
        if v is not None:
            params[k] = v
    return _run("dipole_resonance", **params)


def monopole_sphere(
    a_m: float,
    freq_hz: float,
    u_amp: float = 1.0,
    r_m: float | None = None,
    rho: float = 1.204,
    c: float = 343.0,
) -> dict:
    """Exact pulsating (monopole) sphere radiated power + far-field pressure (NO
    solver) — the closed-form twin the boundary-element radiation solve
    (`acoustic_radiation_submit`) is gated against. A sphere of radius `a_m`
    vibrating with uniform surface normal velocity `u_amp` at `freq_hz` radiates
    W = (ρc/2)|U|²(4πa²)(ka)²/(1+(ka)²) and, at range `r_m`, |p(r)| =
    ρc|U|·ka/√(1+(ka)²)·(a/r) — both EXACT. The radiation efficiency
    σ=(ka)²/(1+(ka)²) → 0 (poor sub-wavelength radiator) as ka→0 and → 1 as ka→∞.
    `rho`/`c` default to air at 20 °C. A BEM Neumann (velocity) solve must reproduce
    W and |p(r)|.

    Returns {a_m, freq_hz, k_per_m, ka, u_amp, rho, c, radiation_efficiency,
    radiated_power_w, surface_pressure_abs, r_m, farfield_pressure_abs,
    farfield_pressure_x_r, fidelity, band_pct, valid_range_ok, warnings,
    escalate_to}."""
    params = {"a_m": a_m, "freq_hz": freq_hz, "u_amp": u_amp, "rho": rho, "c": c}
    if r_m is not None:
        params["r_m"] = r_m
    return _run("monopole_sphere", **params)


def rigid_sphere_scattering(
    ka: float,
    theta_deg: float = 180.0,
    a_m: float | None = None,
) -> dict:
    """Exact rigid-sphere plane-wave scattering far-field form function via the Mie
    series (NO solver) — the closed-form twin the boundary-element
    scattering solve (`acoustic_radiation_submit`, problem='scattering') is gated
    against. For compactness `ka` and scattering angle `theta_deg` (from the forward
    direction; 180° is backscatter), f∞(θ) = (2/ika)·Σₙ(2n+1)[−j'ₙ(ka)/h'ₙ(ka)]·
    Pₙ(cosθ) — a rigorous spherical-harmonic sum (Neumann ∂p/∂r=0 on the sphere)
    truncated past convergence (fidelity='exact'). The backscatter |f∞(π)| → 1 in
    the geometric (ka≫1) limit and rises through the resonance region. A BEM
    scattered far field must land on |f∞(θ)|.

    Returns {ka, theta_deg, a_m, form_function_abs, form_function_re,
    form_function_im, backscatter_abs, n_terms, fidelity, band_pct, valid_range_ok,
    warnings, escalate_to}."""
    params = {"ka": ka, "theta_deg": theta_deg}
    if a_m is not None:
        params["a_m"] = a_m
    return _run("rigid_sphere_scattering", **params)


def acoustic_screen(
    kind: str,
    lx_mm: float | None = None,
    ly_mm: float | None = None,
    lz_mm: float | None = None,
    n_modes: int = 10,
    neck_area_mm2: float | None = None,
    neck_length_mm: float | None = None,
    cavity_volume_mm3: float | None = None,
    frequency_hz: float | None = None,
    surface_density_kg_m2: float | None = None,
    duct_width_mm: float | None = None,
    duct_diameter_mm: float | None = None,
    t_ambient_c: float = 20.0,
    c_m_s: float | None = None,
) -> dict:
    """Closed-form acoustics screen (NO solver). `kind`: 'cavity_modes' (lx/ly/lz_mm
    -> the lowest n_modes rigid-cavity eigenfrequencies f=(c/2)·√(Σ(n/L)²) with
    [nx,ny,nz] indices — exact, and the future oracle for the planned Elmer
    HelmholtzSolve FEM) | 'helmholtz' (neck_area_mm2 + neck_length_mm +
    cavity_volume_mm3 -> resonance with flanged end correction — ±10 %) |
    'mass_law' (frequency_hz + surface_density_kg_m2 -> limp-wall TL =
    20·log₁₀(f·m″)−47 dB — ±3 dB) | 'duct_cutoff' (duct_width_mm or
    duct_diameter_mm -> first cross-mode; plane waves only below — exact). Sound
    speed from air at t_ambient_c unless c_m_s given. Fidelity is labeled per kind;
    escalate to the Elmer `acoustic_fem_submit` solve (Tier B1) when the margin is
    within ~2× the band.

    Returns {kind, c_m_s, fidelity, band_pct, band_db, valid_range_ok, warnings,
    escalate_to} plus per kind: {modes:[{f_hz,n}], f_fundamental_hz} |
    {f_resonance_hz, neck_radius_mm, l_eff_mm} | {tl_db, fm_product} |
    {f_cutoff_hz, geometry}."""
    params = {"kind": kind, "n_modes": n_modes, "t_ambient_c": t_ambient_c}
    for k, v in (("lx_mm", lx_mm), ("ly_mm", ly_mm), ("lz_mm", lz_mm),
                 ("neck_area_mm2", neck_area_mm2), ("neck_length_mm", neck_length_mm),
                 ("cavity_volume_mm3", cavity_volume_mm3),
                 ("frequency_hz", frequency_hz),
                 ("surface_density_kg_m2", surface_density_kg_m2),
                 ("duct_width_mm", duct_width_mm),
                 ("duct_diameter_mm", duct_diameter_mm), ("c_m_s", c_m_s)):
        if v is not None:
            params[k] = v
    return _run("acoustic_screen", **params)


def cfd_pipe_flow(
    diameter_mm: float,
    length_mm: float,
    flow_rate_lpm: float | None = None,
    velocity_m_s: float | None = None,
    fluid: str = "water-20c",
    mu_pa_s: float | None = None,
    rho_kg_m3: float | None = None,
    roughness_mm: float = 0.0,
) -> dict:
    """Analytic straight-pipe pressure drop (NO solver) — the fast internal-flow screen
    and the exact gate the OpenFOAM cfd_internal_flow solve is checked against. Laminar
    (Re<2300) is Hagen–Poiseuille Δp = 128·μ·L·Q/(π·D⁴), exact; turbulent uses
    smooth-pipe Blasius, or Colebrook–White above Re 1e5 or when `roughness_mm` is given,
    ±10 %; in between, `pressure_drop_turbulent_pa` is the upper bound. Incompressible. Give flow as `flow_rate_lpm` or `velocity_m_s`;
    fluid μ,ρ from a name ('water-20c','air-20c','oil-sae30-20c','glycerin-20c') or
    explicit `mu_pa_s`+`rho_kg_m3`. Escalate turbulent cases to
    cfd_internal_flow_submit(turbulence='kOmegaSST').

    Returns {reynolds, regime, velocity_m_s, flow_rate_m3_s, friction_factor,
    colebrook_friction_factor, relative_roughness, pressure_drop_pa, wall_shear_pa,
    hagen_poiseuille_pa, laminar, valid_range_ok (null: a liquid past 50 m/s), warnings, fidelity, band_pct, escalate_to}."""
    params = {"diameter_mm": diameter_mm, "length_mm": length_mm, "fluid": fluid,
              "roughness_mm": roughness_mm}
    for k, v in (("flow_rate_lpm", flow_rate_lpm), ("velocity_m_s", velocity_m_s),
                 ("mu_pa_s", mu_pa_s), ("rho_kg_m3", rho_kg_m3)):
        if v is not None:
            params[k] = v
    return _run("cfd_pipe_flow", **params)


def grid_convergence(
    values: list,
    cell_sizes: list | None = None,
    cell_counts: list | None = None,
    assumed_order: float = 2.0,
    dimensions: int = 3,
) -> dict:
    """Grid Convergence Index: how much of a solved number is the MESH (Roache, ASME V&V 20;
    milliseconds). Give the same quantity solved on 2-3 systematically refined meshes, FINEST
    FIRST: it fits the order of convergence, extrapolates to zero cell size, and returns the
    band around the finest value that holds the mesh-independent answer. Use that band as the
    `band_pct` of any result with no analytic reference. cfd_mesh_independence_submit makes the
    three CFD values for you.

    Describe the meshes by `cell_sizes` (same order as `values`) or `cell_counts` (total cells;
    h = N^(-1/`dimensions`)). With three values the order is measured; with two it is
    `assumed_order` and the band is much wider.

    Before quoting the band: `diverging` true means the differences GROW with refinement (a
    stress singularity), so there is no answer to extrapolate; `monotonic` false means the
    solutions oscillate (usually an unconverged level); `asymptotic_ratio` far from 1 means
    gci_pct is a lower bound; `order_clamped` true means the fitted order was unphysical.

    Returns {observed_order, order_used, order_clamped, extrapolated_value, gci_pct, band_pct,
    gci_coarse_pct, relative_error_pct, diverging, monotonic, asymptotic_ratio, safety_factor,
    refinement_ratios, valid_range_ok (false: the levels diverge or wander by over 5 %, the band
    is void; null: they diverge or creep by 0.5 to 5 %), warnings}."""
    params = {"values": values, "assumed_order": assumed_order,
              "dimensions": dimensions}
    for k, v in (("cell_sizes", cell_sizes), ("cell_counts", cell_counts)):
        if v is not None:
            params[k] = v
    return _run("grid_convergence", **params)


def fsi_plate_deflection(
    pressure_pa: float,
    length_mm: float,
    width_mm: float,
    thickness_mm: float,
    youngs_gpa: float | None = None,
    material: str | None = None,
    support: str = "cantilever",
    i_mm4: float | None = None,
) -> dict:
    """Exact small-deflection tip/centre deflection of a uniform-pressure-loaded
    thin plate strip (NO solver) — the closed-form twin the coupled
    OpenFOAM→CalculiX FSI solve (`fsi_pressure_plate_submit`) is gated against. The
    wetted strip is `width_mm`×`length_mm`; the fluid pressure `pressure_pa` (Pa)
    acts normal to it, giving the line load q = pressure·width. Section is the
    solid rectangle I = width·thickness³/12 unless an explicit `i_mm4` is given. E
    from `youngs_gpa` or a Materials-DB `material`. `support`='cantilever' (clamped
    one edge): δ_tip = q·L⁴/(8·E·I), root moment q·L²/2, reaction q·L; 'clamped-
    clamped': centre δ = q·L⁴/(384·E·I), reaction q·L/2 each. Valid while δ ≤
    0.2·L (cantilever) or ≲ thickness (both ends held); past that escalate to an NLGEOM follower-pressure
    ccx solve.

    Returns {support, pressure_pa, line_load_n_per_mm, total_load_n, I_mm4,
    tip_disp_mm, root_moment_nmm, reaction_n, max_stress_mpa, youngs_mpa,
    slenderness, fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    params = {"pressure_pa": pressure_pa, "length_mm": length_mm,
              "width_mm": width_mm, "thickness_mm": thickness_mm,
              "support": support}
    for k, v in (("youngs_gpa", youngs_gpa), ("material", material),
                 ("i_mm4", i_mm4)):
        if v is not None:
            params[k] = v
    return _run("fsi_plate_deflection", **params)


def fsi_interface_balance(
    pressure_pa: float,
    length_mm: float,
    width_mm: float,
    solid_reaction_n: float | None = None,
    fluid_force_n: float | None = None,
) -> dict:
    """Partitioned wet-interface force balance (NO solver) — the FSI analogue of
    the optics energy-balance gate. The fluid presses a uniform `pressure_pa` over
    the `length_mm`×`width_mm` strip, so the total traction is F = pressure·area; a
    converged partitioned solve must hand the solid exactly this load and the
    solid's support reactions must carry it (Newton's third law across the coupling
    surface). Pass the measured `fluid_force_n` (∮p·dA over the OpenFOAM wet patch)
    and/or `solid_reaction_n` (Σ ccx reaction at the clamp); the relative residual
    |F_fluid − R_solid|/F_fluid is the conservation error. With neither supplied it
    returns the reference analytic load (residual 0) the real solve closes on.

    Returns {area_mm2, reference_load_n, fluid_force_n, solid_reaction_n,
    residual_n, relative_residual, balanced, fidelity, valid_range_ok (false when a
    force is ten times off pressure·area), warnings, escalate_to}."""
    params = {"pressure_pa": pressure_pa, "length_mm": length_mm,
              "width_mm": width_mm}
    for k, v in (("solid_reaction_n", solid_reaction_n),
                 ("fluid_force_n", fluid_force_n)):
        if v is not None:
            params[k] = v
    return _run("fsi_interface_balance", **params)


def fsi_channel_pressure(
    velocity_m_s: float,
    length_mm: float,
    gap_mm: float,
    mu_pa_s: float = 1.0e-3,
    rho_kg_m3: float = 1000.0,
) -> dict:
    """Fully-developed plane-channel pressure drop Δp = 12·μ·U·L/h² (NO solver) —
    the *fluid* load that physically sources the pressure-loaded-plate FSI anchor.
    For laminar flow between parallel plates a gap `gap_mm` apart with mean velocity
    `velocity_m_s` over length `length_mm`, the exact plane-Poiseuille wall pressure
    drop feeds `fsi_plate_deflection`/`fsi_interface_balance` as `pressure_pa`. The
    Reynolds number Re = ρ·U·h/μ flags when the laminar (exact) assumption holds
    (Re ≲ 1400). Default fluid is water at 20 °C (μ=1e-3 Pa·s, ρ=1000).

    Returns {pressure_pa, pressure_drop_pa, reynolds, regime, velocity_m_s,
    wall_shear_pa, fidelity, valid_range_ok, warnings, escalate_to}."""
    return _run("fsi_channel_pressure", velocity_m_s=velocity_m_s,
                 length_mm=length_mm, gap_mm=gap_mm, mu_pa_s=mu_pa_s,
                 rho_kg_m3=rho_kg_m3)


def molding_screen(
    wall_thickness_mm: float,
    material: str | None = None,
    flow_length_mm: float | None = None,
    t_melt_c: float | None = None,
    t_mold_c: float | None = None,
    t_eject_c: float | None = None,
    alpha_mm2_s: float | None = None,
    flow_ratio_limit: float | None = None,
) -> dict:
    """Injection-molding screen (NO solver): one-term cooling time (exact given α,
    t_cool = s²/(π²α)·ln(8·(T_melt−T_mold)/(π²·(T_eject−T_mold))) — the t ∝ s²
    design lever) + the spiral-flow fill check (fill_ok when flow_length ≤
    (L/t-limit)·wall — chart correlation, ±30 %). `material` picks per-polymer
    defaults (ABS | PP | PC | PA66 | POM | HDPE | PS), each individually
    overridable; with all temps + alpha_mm2_s explicit no material is needed.
    A cooling-only call returns fidelity='exact'; adding flow_length_mm makes the
    headline answer fidelity='correlation', band_pct=30 (cooling stays exact).
    When a flow_length_mm is given the headline check is a chart correlation, so
    escalate_to='molding_fill_submit' (the openInjMoldSim VOF fill solve, #105);
    a cooling-only call needs no solver and returns escalate_to=None.

    Returns {material, wall_thickness_mm, t_melt_c, t_mold_c, t_eject_c,
    alpha_mm2_s, cooling_time_s, flow_length_mm, flow_ratio, flow_ratio_limit,
    fill_ok, fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    params = {"wall_thickness_mm": wall_thickness_mm}
    for k, v in (("material", material), ("flow_length_mm", flow_length_mm),
                 ("t_melt_c", t_melt_c), ("t_mold_c", t_mold_c),
                 ("t_eject_c", t_eject_c), ("alpha_mm2_s", alpha_mm2_s),
                 ("flow_ratio_limit", flow_ratio_limit)):
        if v is not None:
            params[k] = v
    return _run("molding_screen", **params)


def moldability_screen(
    wall_samples: list[float] | None = None,
    nominal_mm: float | None = None,
    material: str | None = None,
    alpha_per_k: float | None = None,
    t_solidify_c: float | None = None,
    t_ambient_c: float = 23.0,
    sink_factor: float = 1.5,
    warn_ratio: float = 2.0,
    fail_ratio: float = 3.0,
) -> dict:
    """Moldability DFx screen (NO solver, NO geometry) — fast analytic gate
    combining two checks molders reason about first: (1) WALL-THICKNESS QUALITY —
    is the nominal wall in the resin's recommended moldable band, and is the
    section uniform enough (uniformity_ratio = t_max/t_min; warn >2, fail >3) to
    avoid sink/warp; thick-lobe samples (> sink_factor·nominal, k≈1.5) flagged;
    cooling tied to the thickest wall (t ∝ s²). (2) SHRINKAGE — first-order from
    the resin CTE: S_linear = alpha·ΔT, S_vol ≈ 3·S_linear. That is a lower bound for
    semicrystalline resins (model_underpredicts, a warning), so cavity_scale_factor =
    1/(1−S) uses published_shrinkage_pct when the resin has one (cavity_scale_basis).

    Pass ``wall_samples`` (local wall thicknesses, mm) and/or ``nominal_mm``, plus
    ``material``. Degrades gracefully when the corpus lacks the (issue #106)
    recommended-wall / mold-shrinkage / crystallinity fields. Low-fidelity gate:
    escalate_to='molding_fill_submit'.

    Returns {thickness:{…}, shrinkage:{…}, material, pass, score, fidelity,
    band_pct, valid_range_ok, warnings, escalate_to}."""
    params: dict[str, Any] = {"t_ambient_c": t_ambient_c, "sink_factor": sink_factor,
                              "warn_ratio": warn_ratio, "fail_ratio": fail_ratio}
    for k, v in (("wall_samples", wall_samples), ("nominal_mm", nominal_mm),
                 ("material", material), ("alpha_per_k", alpha_per_k),
                 ("t_solidify_c", t_solidify_c)):
        if v is not None:
            params[k] = v
    return _run("moldability_screen", **params)


def dfa_check(
    part_count: int,
    fastener_count: int = 0,
    unique_part_count: int | None = None,
    insertion_axes: int = 1,
    symmetric_fraction: float = 0.0,
) -> dict:
    """Grade an assembly (Boothroyd-Dewhurst-lite). assembly_efficiency =
    theoretical_min/(part_count+fastener_count), theoretical_min = unique_part_count
    or 1: NOT the number of distinct parts but of those that must exist, because they
    move relative to the rest, need another material, or must come apart; assembly_score scales that by a handling penalty from insertion_axes/
    symmetry and decreases monotonically as part/fastener count rises. The grade is
    an ordinal index for comparing variants (fidelity='correlation', band_pct=None)
    — rank with it, don't gate on the absolute value. Returns
    {part_count, fastener_count, insertion_axes, handling_difficulty,
    assembly_efficiency, assembly_score, symmetry_score, fidelity, band_pct}."""
    params = {"part_count": part_count, "fastener_count": fastener_count,
              "insertion_axes": insertion_axes, "symmetric_fraction": symmetric_fraction}
    if unique_part_count is not None:
        params["unique_part_count"] = unique_part_count
    return _run("dfa_check", **params)


def pack_check(
    part_bbox_mm: list,
    carton_mm: list,
    mass_g: float,
    dim_factor: float = 5000.0,
) -> dict:
    """Check a part against a shipping carton + compute billable weight.
    part_bbox_mm/carton_mm are [l,w,h] mm; `fits` allows reorientation (sorted-dim
    compare). void_fraction = 1−vol(part)/vol(carton); dim_weight_kg =
    vol(carton cm³)/dim_factor (default 5000 metric DIM); billable_weight_kg =
    max(actual, dimensional). Returns {fits, void_fraction, dim_weight_kg,
    actual_mass_kg, billable_weight_kg, pass, warnings, valid_range_ok}."""
    return _run("pack_check", part_bbox_mm=part_bbox_mm, carton_mm=carton_mm,
                 mass_g=mass_g, dim_factor=dim_factor)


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
    tolerance_class: str | None = None,
    machine_time_hr: float | None = None,
    machine_time_band_pct: float | None = None,
    stock_volume_mm3: float | None = None,
) -> dict:
    """Per-unit cost rollup (Design for Cost). material_cost = volume·density·price
    ·(1+scrap) from the Materials DB (process: cnc | fdm | casting | injection), on
    `stock_volume_mm3` when given: pass it for cnc, where the billet is what is bought.
    process_cost = amortized setup + per-process machine time; tooling amortized
    over quantity, so unit_cost falls as quantity rises. The machine-time table is
    order-of-magnitude (fidelity='correlation', band_pct=100) — trust the ratios
    between processes/quantities, not the absolute dollars. `warnings` says what is left
    out (billet, tooling).

    `material` may be any Materials-DB card name (material_list / material_get), or
    anything at all if you price it yourself: `price_usd_kg` and `density_kg_m3`
    override the DB lookup and are flagged in breakdown.price_basis /
    density_basis as 'explicit' instead of 'material'. A generic word like
    'aluminum' is a CATEGORY, not a card — it carries a density but no price, so it
    needs `price_usd_kg` or a real card name (AL6061-T6, …); the error says which.

    Two optional inputs sharpen it. `tolerance_class` ('IT7', '9', …) scales the
    TABLE machine time by the tolerance-cost curve (see tolerance_cost_check):
    holding tighter than the process's natural capability roughly doubles cost every
    1.5 IT grades. `machine_time_hr` REPLACES the table with a real cutting time
    (cnc_time_estimate's cycle_time_hr, with its setup_min_total as setup_min) and drops
    band_pct to 50, or machine_time_band_pct; the tolerance factor is then not applied
    again.

    Returns {material_cost, process_cost, tooling_amortized, unit_cost, mass_kg,
    fidelity, band_pct, valid_range_ok (false: density_kg_m3 is not the material's),
    warnings, breakdown:{…, density_kg_m3, price_usd_kg, density_basis,
    price_basis, machine_time_hr, machine_time_basis, base_machine_time_hr,
    tolerance_class, tolerance_factor, tolerance_applied, tolerance_basis}}. Errors
    on a material with no usable density/price and no override, an unknown
    process/tolerance class, or a non-positive volume/quantity/machine time."""
    return _run("cost_estimate", volume_mm3=volume_mm3, material=material,
                 process=process, quantity=quantity, tooling_usd=tooling_usd,
                 machine_rate_usd_hr=machine_rate_usd_hr, setup_min=setup_min,
                 scrap_fraction=scrap_fraction, density_kg_m3=density_kg_m3,
                 price_usd_kg=price_usd_kg, tolerance_class=tolerance_class,
                 machine_time_hr=machine_time_hr,
                 machine_time_band_pct=machine_time_band_pct,
                 stock_volume_mm3=stock_volume_mm3)


def slice_estimate(
    volume_mm3: float,
    bbox_mm: list,
    material: str | None = None,
    infill_fraction: float = 1.0,
    layer_height_mm: float = 0.2,
    wall_fraction: float = 0.35,
    print_speed_mm_s: float = 50.0,
    nozzle_mm: float = 0.4,
    filament_dia_mm: float = 1.75,
    density_g_cc: float | None = None,
    area_mm2: float | None = None,
) -> dict:
    """First-order FDM slice estimate (analytic, NO slicer needed; see
    slice_gcode_submit for the real PrusaSlicer CLI). mass_g = volume·density
    (Materials DB); layer_count = ceil(bbox height/layer_height); print_time from nozzle
    volumetric flow. Pass the part's surface `area_mm2`: the solid shell is then three
    perimeters over it and the estimate usually lands within 35 %. Without it the shell is a guessed
    `wall_fraction` of the volume, off by 2x or more on thin-walled parts.

    `material` (PLA by default) may be any Materials-DB card name (material_list / material_get), or
    anything at all if you supply `density_g_cc` yourself — it overrides the DB
    lookup. A generic word like 'polymer' is a CATEGORY, not a card, and 'nylon' is
    a near-miss for one, so neither carries a density; the error names both exits.
    `filament_dia_mm` (1.75 default, 2.85 for the older standard) sets the spool
    stock the filament length is computed against.

    Returns {mass_g, filament_g, deposited_volume_mm3, layer_count, print_time_min,
    infill_fraction, fidelity, band_pct, warnings, valid_range_ok (false: volume, box, area, nozzle,
    filament and density contradict each other)}. Errors on a material with no density and no override, a
    negative volume, a bbox shorter than [x,y,z], or a non-positive layer height."""
    return _run("slice_estimate", volume_mm3=volume_mm3, bbox_mm=bbox_mm,
                 material=material, infill_fraction=infill_fraction,
                 layer_height_mm=layer_height_mm, wall_fraction=wall_fraction,
                 print_speed_mm_s=print_speed_mm_s, nozzle_mm=nozzle_mm,
                 filament_dia_mm=filament_dia_mm, density_g_cc=density_g_cc,
                 area_mm2=area_mm2)


def gdt_check(
    control: str,
    zone: float,
    actual: float | None = None,
    offset: dict | None = None,
    mmc_bonus: float = 0.0,
    datum_refs: list | None = None,
) -> dict:
    """Check a measured feature against a GD&T tolerance zone. control: position |
    flatness | straightness | circularity | cylindricity | perpendicularity |
    parallelism | angularity | concentricity | runout | total_runout |
    profile_line | profile_surface. actual is the measured deviation; for position
    pass offset={x,y} to use the diametral 2*hypot(x,y). mmc_bonus adds bonus
    tolerance (not to circularity, cylindricity, concentricity, runout, profile). All in mm. Returns {control, zone, effective_zone, actual, margin, pass,
    datum_refs, warnings, valid_range_ok}."""
    params = {"control": control, "zone": zone, "mmc_bonus": mmc_bonus}
    if actual is not None:
        params["actual"] = actual
    if offset is not None:
        params["offset"] = offset
    if datum_refs is not None:
        params["datum_refs"] = datum_refs
    return _run("gdt_check", **params)


# name -> (function, display title). Every tool here is read-only and closed-world:
# arithmetic on the arguments and the package's own data files, nothing else.
TOOLS = {
    "bolted_joint_check": (bolted_joint_check, "Bolted Joint Check"),
    "bearing_life": (bearing_life, "Bearing Life"),
    "spring_check": (spring_check, "Spring Check"),
    "gear_rating": (gear_rating, "Gear Rating"),
    "belt_drive": (belt_drive, "Belt Drive"),
    "press_fit_stress": (press_fit_stress, "Press Fit Stress"),
    "seal_check": (seal_check, "Seal Check"),
    "chain_drive": (chain_drive, "Chain Drive"),
    "weld_group": (weld_group, "Weld Group"),
    "fatigue_check": (fatigue_check, "Fatigue Check"),
    "fracture_check": (fracture_check, "Fracture Check"),
    "wear_estimate": (wear_estimate, "Wear Estimate"),
    "creep_flag": (creep_flag, "Creep Risk Flag"),
    "h_estimate": (h_estimate, "Heat Transfer Coefficient Estimate"),
    "plate_check": (plate_check, "Plate Check"),
    "beam_buckling": (beam_buckling, "Beam Buckling"),
    "plastic_collapse": (plastic_collapse, "Plastic Collapse"),
    "elastica_deflection": (elastica_deflection, "Elastica Deflection"),
    "hertz_contact": (hertz_contact, "Hertz Contact"),
    "laminate_properties": (laminate_properties, "Laminate Properties"),
    "beam_modal": (beam_modal, "Beam Modal"),
    "drop_impact": (drop_impact, "Drop Impact"),
    "bar_impact": (bar_impact, "Bar Impact"),
    "harmonic_response": (harmonic_response, "Harmonic Response"),
    "thermal_lumped": (thermal_lumped, "Thermal Lumped"),
    "thermal_transient_1d": (thermal_transient_1d, "Thermal Transient 1D"),
    "waveguide_cutoff": (waveguide_cutoff, "Waveguide Cutoff"),
    "dipole_resonance": (dipole_resonance, "Dipole Resonance"),
    "monopole_sphere": (monopole_sphere, "Monopole Sphere"),
    "rigid_sphere_scattering": (rigid_sphere_scattering, "Rigid Sphere Scattering"),
    "acoustic_screen": (acoustic_screen, "Acoustic Screen"),
    "cfd_pipe_flow": (cfd_pipe_flow, "CFD Pipe Flow"),
    "grid_convergence": (grid_convergence, "Grid Convergence"),
    "fsi_plate_deflection": (fsi_plate_deflection, "FSI Plate Deflection"),
    "fsi_interface_balance": (fsi_interface_balance, "FSI Interface Balance"),
    "fsi_channel_pressure": (fsi_channel_pressure, "FSI Channel Pressure"),
    "molding_screen": (molding_screen, "Molding Screen"),
    "moldability_screen": (moldability_screen, "Moldability Screen"),
    "dfa_check": (dfa_check, "DFA Check"),
    "pack_check": (pack_check, "Molding Pack Check"),
    "cost_estimate": (cost_estimate, "Cost Estimate"),
    "slice_estimate": (slice_estimate, "Slice Estimate"),
    "gdt_check": (gdt_check, "GD&T Check"),
}

# name -> (module, function) in this package: what each tool calls.
TARGETS = {
    "bolted_joint_check": ("machine_elements", "bolted_joint_check"),
    "bearing_life": ("machine_elements", "bearing_life"),
    "spring_check": ("machine_elements", "spring_check"),
    "gear_rating": ("machine_elements", "gear_rating"),
    "belt_drive": ("machine_elements", "belt_drive"),
    "press_fit_stress": ("machine_elements", "press_fit_stress"),
    "seal_check": ("machine_elements", "seal_check"),
    "chain_drive": ("machine_elements", "chain_drive"),
    "weld_group": ("machine_elements", "weld_group"),
    "fatigue_check": ("durability", "fatigue_check"),
    "fracture_check": ("durability", "fracture_check"),
    "wear_estimate": ("durability", "wear_estimate"),
    "creep_flag": ("durability", "creep_flag"),
    "h_estimate": ("convection", "h_estimate"),
    "plate_check": ("plates", "plate_check"),
    "beam_buckling": ("buckling", "beam_buckling"),
    "plastic_collapse": ("nonlinear", "plastic_collapse"),
    "elastica_deflection": ("nonlinear", "elastica_deflection"),
    "hertz_contact": ("nonlinear", "hertz_contact"),
    "laminate_properties": ("laminate", "laminate_properties"),
    "beam_modal": ("vibration", "beam_natural_frequencies"),
    "drop_impact": ("impact", "drop_impact"),
    "bar_impact": ("impact", "bar_impact"),
    "harmonic_response": ("vibration", "harmonic_response"),
    "thermal_lumped": ("thermal", "thermal_lumped"),
    "thermal_transient_1d": ("thermal", "thermal_transient_1d"),
    "waveguide_cutoff": ("em_fullwave", "waveguide_cutoff"),
    "dipole_resonance": ("em_fullwave", "dipole_resonance"),
    "monopole_sphere": ("acoustics_bem", "monopole_sphere"),
    "rigid_sphere_scattering": ("acoustics_bem", "rigid_sphere_scattering"),
    "acoustic_screen": ("acoustics", "acoustic_screen"),
    "cfd_pipe_flow": ("cfd", "pipe_pressure_drop"),
    "grid_convergence": ("verification", "grid_convergence"),
    "fsi_plate_deflection": ("fsi", "plate_deflection"),
    "fsi_interface_balance": ("fsi", "interface_balance"),
    "fsi_channel_pressure": ("fsi", "channel_pressure_load"),
    "molding_screen": ("molding", "molding_screen"),
    "moldability_screen": ("molding", "moldability_screen"),
    "dfa_check": ("dfx", "dfa_check"),
    "pack_check": ("dfx", "pack_check"),
    "cost_estimate": ("cost", "cost_estimate"),
    "slice_estimate": ("slicing", "slice_estimate"),
    "gdt_check": ("tolerance", "gdt_check"),
}
