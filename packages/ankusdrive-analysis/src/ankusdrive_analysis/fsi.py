"""Fluid–structure-interaction closed-form oracles — the analytic anchors the
partitioned preCICE solve (OpenFOAM ↔ CalculiX, coupled through the
``fsi_pressure_plate_submit`` worker path) is gated against.

Pure-Python, FreeCAD-free, the same degradation/units contract as
``ankusdrive_analysis/nonlinear.py``. The coupled CFD↔FEM solve is the unsteady
Turek–Hron limit cycle in the general case, but that is an expensive, finicky
gate. The *tractable, exact* anchor used here is the **steady pressure-loaded
flexible plate**: a thin elastic plate/beam clamped at one edge and loaded by a
known, uniform fluid pressure ``q`` deflects with a tip deflection that small-
deflection beam theory pins exactly,

    δ_tip = q · b · L⁴ / (8 · E · I)         (uniformly-loaded cantilever)

with the second moment of a solid rectangular section I = b·t³/12. Written in
terms of the *traction* q (Pa) on a plate of wetted width ``b`` (the strip the
flow presses on) and length ``L``, this is the partitioned-FSI steady state: the
fluid hands the solid a uniform pressure, the solid returns a deflection, and at
the fixed (small-deflection) operating point the two close on the handbook value.
A converged OpenFOAM(pressure)→CalculiX(displacement) solve must land on it.

Two gates, mirroring the optics energy-balance pattern:

* **plate_deflection** — the exact small-deflection cantilever-plate tip (and
  the centre deflection of a both-ends-clamped strip, δ = q·b·L⁴/(384·E·I)).
  This is the *primary* gate: the coupled tip displacement vs δ_tip.

* **interface_balance** — the partitioned force/energy balance at the wet
  interface closes: Σ(fluid traction · area) ≈ Σ(solid reaction). For the
  uniform-pressure plate the total wet load is F = q·b·L and the clamped-edge
  reaction must carry exactly that (a free body), with the bending moment at the
  root M = F·L/2 = q·b·L²/2. The relative residual |F_fluid − R_solid|/F_fluid
  is the partitioned analogue of the energy-balance gate — a real coupled solve
  conserves the interface load to mapping/quadrature tolerance.

A helper ``channel_pressure_load`` supplies the *fluid* side of the anchor: the
fully-developed laminar pressure drop a flow of mean velocity U over a channel
of gap ``h`` feeds, Δp = 12·μ·U·L/h² (plane-Poiseuille), so the plate can be
driven by a physically-sourced traction rather than an invented number.

Lengths mm, pressures/stresses MPa unless named ``_pa`` (then Pa), forces N,
moments N·mm. fidelity="exact" for the small-deflection plate (Euler–Bernoulli
thin-beam theory; the gate is the linearised operating point of the partitioned
fixed point). Theory limits (thin plate, small deflection δ≲t, fully-developed
laminar flow) are stated in each return's ``warnings`` / ``escalate_to``.
"""
from __future__ import annotations

import math

from . import materials, plausibility
from ._digits import sig


def _resolve(explicit, material, accessor, what):
    """Take an explicit value, else pull `accessor` off a Materials-DB card
    (mirrors nonlinear._resolve)."""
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


# --- the coupled flap's limits ---------------------------------------------------

# the fixed geometry of fsi_pressure_plate_submit, m
FLAP_HEIGHT, FLAP_THICKNESS, CHANNEL_HEIGHT = 1.0, 0.1, 4.0


def _sound_speed(rho_kg_m3: float) -> float:
    """Speed of sound in a gas of this density at 1 atm, sqrt(gamma p / rho): right for hydrogen, helium
    and hot air. A gas denser than air is compressed or heavy, and gets air's, the most it can have."""
    return math.sqrt(1.4e5 / min(rho_kg_m3, 1.2))


def flap_limits(*, inlet_velocity_m_s: float, nu_m2_s: float, rho_kg_m3: float, youngs_pa: float, poisson: float,
                density_kg_m3: float, end_time_s: float, time_window_s: float, **_) -> dict:
    """What the coupled flap solve cannot answer, known before its minutes are spent. Raises
    ``ValueError`` where the answer would mean nothing; returns {reynolds, period_s, why}, ``why``
    the reasons not to rely on it."""
    plausibility.positive(nu_m2_s=nu_m2_s, rho_kg_m3=rho_kg_m3, youngs_pa=youngs_pa, density_kg_m3=density_kg_m3,
                          end_time_s=end_time_s, time_window_s=time_window_s)
    if end_time_s < time_window_s:
        raise ValueError(f"end_time_s = {end_time_s:g} is shorter than one time_window_s, {time_window_s:g}")
    if not -1.0 < poisson < 0.5:
        raise ValueError(f"poisson = {poisson:g} must be under 0.5 (0.49 for rubber) and over -1")
    if low := plausibility.outside("youngs_mpa", youngs_pa / 1e6, f"youngs_pa = {youngs_pa:.3g} Pa: E"):
        raise ValueError(f"{low}. youngs_pa is in Pa, 2.1e11 for steel; only fsi_plate_deflection takes GPa")
    if low := plausibility.outside("density_kg_m3", density_kg_m3, "density_kg_m3") or plausibility.feather(
            density_kg_m3, youngs_mpa=youngs_pa / 1e6):
        raise ValueError(low)
    mu = nu_m2_s * rho_kg_m3
    # plane channel flow is laminar to about 1400 and fully turbulent from 3000 (Patel & Head 1969)
    re = abs(inlet_velocity_m_s) * CHANNEL_HEIGHT / nu_m2_s
    if not re <= 3000.0:
        raise ValueError(
            f"the flow is turbulent: Reynolds number {re:.3g} in the {CHANNEL_HEIGHT:g} m channel, laminar only to about 1400, and this "
            "solve is laminar. Get the load from cfd_external_flow_submit(turbulence='kOmegaSST') and the bending from "
            f"fsi_plate_deflection. nu_m2_s = {nu_m2_s:.3g} is in m2/s: water is 1e-6, a heavy oil 1e-3")
    plausibility.require("fluid_density_kg_m3", rho_kg_m3, "rho_kg_m3")
    plausibility.require("viscosity_pa_s", mu, "nu_m2_s x rho_kg_m3")
    why = []
    if re > 1400.0:
        why.append(f"Reynolds number {re:.4g} in the {CHANNEL_HEIGHT:g} m channel is in transition to turbulence, from about "
                   "1400, and this solve is laminar")
    if (nu_m2_s, rho_kg_m3) != (1.0, 1.0):           # the benchmark's own dimensionless fluid, the default
        why += plausibility.fluid(mu, rho_kg_m3, "nu_m2_s x rho_kg_m3")
    why.append(plausibility.compressible(inlet_velocity_m_s, rho_kg_m3, _sound_speed(rho_kg_m3)))
    if density_kg_m3 > 4000.0 and youngs_pa < 1e6:   # rubber packed with tungsten to this weight is over 1 MPa
        why.append(f"youngs_pa = {youngs_pa:.3g} is a soft gel's and density_kg_m3 = {density_kg_m3:.4g} a metal's: no solid has "
                   "both. youngs_pa is in Pa: steel is 2.1e11, not 210000 (MPa) or 210 (GPa)")
    stiff = youngs_pa / (1.0 - poisson ** 2) * FLAP_THICKNESS ** 3 / 12.0
    period = 2.0 * math.pi * FLAP_HEIGHT ** 2 / (1.8751 ** 2 * math.sqrt(stiff / (density_kg_m3 * FLAP_THICKNESS)))
    if time_window_s > period / 10.0:                # the trapezoidal rule stretches a period 3 % at ten steps
        why.append(f"time_window_s = {time_window_s:g} is too long for the flap's first period, {period:.2g} s: its swing is not "
                   f"resolved. Take {period / 10.0:.1g} s or less")
    return {"reynolds": sig(re, 3), "period_s": period, "why": [w for w in why if w]}


def flap_bent_too_far(tip_peak_m, youngs_pa: float = 0.0) -> str | None:
    """Why the coupled answer does not hold once run: its solid is linear. At 0.3 of the height a
    linear cantilever tip is 7 % off the elastica, and a stiff solid has yielded long before."""
    if tip_peak_m is None:
        return None
    strain = 2.0 * tip_peak_m * FLAP_THICKNESS / FLAP_HEIGHT ** 2        # at the root, under an even load
    if youngs_pa > 1e10 and strain > 0.02:           # spring steel yields at 1.3 %, metallic glass and carbon fibre near 2 %
        return (f"the flap's tip moved {tip_peak_m:.3g} m, which strains its root {100 * strain:.2g} %: no metal, glass or fibre "
                "composite is elastic past 2 %, and this solve is. Take a slower flow, and check youngs_pa and nu_m2_s")
    if tip_peak_m <= 0.3 * FLAP_HEIGHT:
        return None
    return (f"the flap's tip moved {tip_peak_m:.3g} m of its {FLAP_HEIGHT:g} m height: this solve holds for a small deflection, "
            "to about 0.3 m. Take a stiffer flap or a slower flow, and check that youngs_pa is in Pa and nu_m2_s in m2/s, "
            "1e-6 for water")


# --- the fluid side: a physically-sourced uniform traction --------------------

def channel_pressure_load(
    velocity_m_s: float,
    length_mm: float,
    gap_mm: float,
    mu_pa_s: float = 1.0e-3,
    rho_kg_m3: float = 1000.0,
) -> dict:
    """Fully-developed plane-channel pressure drop — the *fluid* load that drives
    the plate. For laminar flow between parallel plates a gap ``h`` apart with
    mean velocity ``U`` over a length ``L``, the wall pressure drop is the exact
    plane-Poiseuille result Δp = 12·μ·U·L / h². The Reynolds number Re = ρ·U·h/μ
    flags when the laminar (and hence exact) assumption holds (Re ≲ 1400 for
    plane channels). Default fluid is water at 20 °C (μ=1e-3 Pa·s, ρ=1000).

    Returns {pressure_pa, pressure_drop_pa, reynolds, regime, velocity_m_s,
    wall_shear_pa, fidelity, valid_range_ok, warnings, escalate_to}. The
    ``pressure_pa`` is the uniform traction to feed ``plate_deflection`` /
    ``interface_balance`` as ``pressure_pa``."""
    plausibility.positive(velocity_m_s=velocity_m_s, length_mm=length_mm, gap_mm=gap_mm, mu_pa_s=mu_pa_s, rho_kg_m3=rho_kg_m3)
    L = length_mm * 1e-3
    h = gap_mm * 1e-3
    re = rho_kg_m3 * velocity_m_s * h / mu_pa_s
    dp = 12.0 * mu_pa_s * velocity_m_s * L / (h * h)
    # plane-Poiseuille wall shear τ = 6μU/h
    tau = 6.0 * mu_pa_s * velocity_m_s / h
    warnings: list[str] = []
    laminar = re < 1400.0
    if not laminar:
        warnings.append(
            f"Re={re:.0f} ≥ 1400 — plane channel likely transitional/turbulent; "
            "the laminar Δp=12μUL/h² is no longer exact, escalate to a RANS solve")
    why = [*plausibility.fluid(mu_pa_s, rho_kg_m3), plausibility.compressible(velocity_m_s, rho_kg_m3, _sound_speed(rho_kg_m3)),
           plausibility.outside("size_mm", length_mm, "length_mm"), plausibility.outside("size_mm", gap_mm, "gap_mm"),
           plausibility.outside("flow_pressure_pa", dp, "the pressure drop")]
    entry = 0.674 * rho_kg_m3 * velocity_m_s ** 2 / 2.0      # what the profile's growth from an even inflow costs (Shah & London)
    if laminar and entry > dp:
        why.append(f"length_mm = {length_mm:g} is too short for the flow to develop: growing its profile costs {entry:.3g} Pa more, over "
                   f"the {dp:.3g} Pa of friction. This formula needs over {length_mm * entry / dp:.3g} mm; solve it with cfd_internal_flow_submit")
    if rho_kg_m3 < 50.0:                             # a gas, at 1 atm, or compressed when denser than air
        p_abs = 1e5 * max(1.0, rho_kg_m3 / 1.2)
        free = mu_pa_s * math.sqrt(math.pi / (2.0 * p_abs * rho_kg_m3))
        if dp > 0.2 * p_abs:                         # isothermal: p1^2 - p2^2 = 2 p2 dp
            why.append(f"the gas loses {dp:.3g} Pa of some {p_abs:.2g}: it expands on the way and this formula, of constant density, "
                       "is over 8 % high")
        if free > 0.01 * h:                          # slip lowers the drop by 6 free / h
            why.append(f"gap_mm = {gap_mm:g} is under 100 mean free paths of the gas, {1e9 * free:.3g} nm each: it slips along the "
                       "walls and this formula is over 6 % high")
    return plausibility.disown({
        "pressure_pa": sig(dp, 6),
        "pressure_drop_pa": sig(dp, 6),
        "reynolds": sig(re, 3),
        "regime": "laminar" if laminar else "transitional/turbulent",
        "velocity_m_s": float(velocity_m_s),
        "wall_shear_pa": sig(tau, 6),
        "fidelity": "exact" if laminar else "approximate",
        "valid_range_ok": laminar,
        "warnings": warnings,
        "escalate_to": "fsi_pressure_plate_submit",
    }, why)


# --- the solid side: the exact small-deflection plate tip ----------------------

def plate_deflection(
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
    thin plate strip — the closed-form twin the coupled OpenFOAM→CalculiX FSI
    solve is gated against. The wetted strip is ``width_mm`` × ``length_mm``, the
    pressure ``pressure_pa`` (Pa) acts normal to it, giving a line load
    q = pressure · width (N per mm of length). Section is the solid rectangle
    I = width·thickness³/12 (mm⁴) unless an explicit ``i_mm4`` is given. E from
    ``youngs_gpa`` or a Materials-DB ``material``.

    * ``support="cantilever"`` (clamped one edge, free tip): the uniformly-loaded
      cantilever tip δ = q·L⁴/(8·E·I), root moment M = q·L²/2, root reaction
      R = q·L.
    * ``support="clamped-clamped"`` (both edges clamped): the centre deflection
      δ = q·L⁴/(384·E·I), end reactions R = q·L/2 each.

    Valid while a cantilever's δ ≤ 0.2·L (linear bending is within 3 % there) and a strip
    held at both ends has δ ≲ thickness, past which it stretches and stiffens; then an
    ``*NLGEOM`` follower-pressure solve is needed (``warnings``). Returns {support, pressure_pa, line_load_n_per_mm,
    total_load_n, I_mm4, tip_disp_mm, root_moment_nmm, reaction_n, max_stress_mpa,
    youngs_mpa, slenderness, fidelity, band_pct, valid_range_ok, warnings,
    escalate_to}."""
    plausibility.positive(pressure_pa=pressure_pa, length_mm=length_mm, width_mm=width_mm, thickness_mm=thickness_mm, i_mm4=i_mm4)
    if support not in ("cantilever", "clamped-clamped"):
        raise ValueError("support must be 'cantilever' or 'clamped-clamped'")

    e_mpa = _resolve(youngs_gpa, material, "youngs_gpa", "youngs_gpa") * 1e3
    plausibility.require("youngs_mpa", e_mpa, f"youngs_gpa = {e_mpa / 1e3:.3g} GPa: E")
    full = width_mm * thickness_mm ** 3 / 12.0
    if i_mm4 is not None:
        inertia = float(i_mm4)
    else:
        inertia = full

    L = float(length_mm)
    # pressure_pa (N/m²) -> N/mm² = MPa; q line load = pressure(MPa) * width(mm) = N/mm
    p_mpa = pressure_pa * 1e-6
    q = p_mpa * width_mm                         # N per mm of length
    total_load = q * L                           # total wet force, N

    warnings: list[str] = []
    if support == "cantilever":
        tip = q * L ** 4 / (8.0 * e_mpa * inertia)
        root_moment = q * L ** 2 / 2.0            # N·mm
        reaction = q * L                          # N (free-body: carries all of F)
    else:  # clamped-clamped strip
        tip = q * L ** 4 / (384.0 * e_mpa * inertia)
        root_moment = q * L ** 2 / 12.0           # fixed-end moment
        reaction = q * L / 2.0                    # each end

    # bending stress at the most-loaded section, σ = M·c/I, c = t/2
    c = thickness_mm / 2.0
    max_stress = root_moment * c / inertia        # MPa
    slenderness = L / thickness_mm
    # a free end lets the strip pull in, so nothing stretches; the exact elastica is 3 % under this at 0.2 L, 6 % at 0.3
    small_defl = tip <= (0.2 * L if support == "cantilever" else thickness_mm)
    if not small_defl and support == "cantilever":
        warnings.append(
            f"tip δ={tip:.3g} mm is {100 * tip / L:.3g} % of the length: past the small-deflection regime, which ends at 20 %, "
            "the strip has turned so far that linear bending overstates δ; escalate to an NLGEOM follower-pressure ccx solve")
    elif not small_defl:
        warnings.append(
            f"centre δ={tip:.3g} mm > thickness {thickness_mm} mm — past the small-"
            "deflection regime; membrane stiffening matters, escalate to an "
            "NLGEOM follower-pressure ccx solve")
    if slenderness < 8.0:
        warnings.append(
            f"L/t={slenderness:.1f} < 8 — stocky strip, shear deflection not "
            "captured by Euler–Bernoulli")

    def on_card(key):
        try:
            return materials.numeric(materials.get(material), key) if material else None
        except materials.MaterialNotFound:
            return None
    # cast iron, glass and wood have no yield on file: they break
    limit, at = next(((v, w) for k, w in (("yield_mpa", "yield"), ("uts_mpa", "strength")) if (v := on_card(k))), (None, None))
    why = [plausibility.outside("size_mm", v, k) for k, v in (("length_mm", length_mm), ("width_mm", width_mm), ("thickness_mm", thickness_mm))]
    if inertia > 1.01 * full:
        why.append(f"i_mm4 = {inertia:.4g} is more than any section {width_mm:g} mm wide and {thickness_mm:g} mm deep has, {full:.4g} mm4: "
                   "give the whole section's depth as thickness_mm, the stress is taken at half of it")
    elif inertia < 1e-3 * full:
        why.append(f"i_mm4 = {inertia:.3g} is under a thousandth of the {full:.4g} mm4 of a {width_mm:g} x {thickness_mm:g} mm section: "
                   "check the unit, 1 cm4 is 1e4 mm4")
    if youngs_gpa is not None:
        why.append(plausibility.far_from("youngs_gpa", youngs_gpa, on_card("youngs_gpa"), material, "GPa"))
    if limit and max_stress > limit:
        why.append(f"the bending stress, {max_stress:.3g} MPa, is past {material}'s {at}, {limit:.3g} MPa: "
                   + ("the strip stays bent, and further than this elastic formula says. plastic_collapse gives the load it carries"
                      if at == "yield" else "the strip breaks"))
    elif not limit and e_mpa > 1e4 and max_stress > 0.02 * e_mpa:
        why.append(f"the bending stress, {max_stress:.3g} MPa, strains the strip {100 * max_stress / e_mpa:.2g} %: no metal, glass or fibre "
                   "composite is elastic past 2 %")

    return plausibility.disown({
        "support": support,
        "pressure_pa": float(pressure_pa),
        "line_load_n_per_mm": sig(q, 8),
        "total_load_n": sig(total_load, 6),
        "I_mm4": sig(inertia, 6),
        "tip_disp_mm": sig(tip, 8),
        "root_moment_nmm": sig(root_moment, 6),
        "reaction_n": sig(reaction, 6),
        "max_stress_mpa": sig(max_stress, 6),
        "youngs_mpa": sig(e_mpa, 3),
        "slenderness": round(slenderness, 3),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": small_defl and slenderness >= 8.0,
        "warnings": warnings,
        "escalate_to": "fsi_pressure_plate_submit",
    }, why)


# --- the partitioned interface conservation gate -------------------------------

def interface_balance(
    pressure_pa: float,
    length_mm: float,
    width_mm: float,
    solid_reaction_n: float | None = None,
    fluid_force_n: float | None = None,
) -> dict:
    """Partitioned wet-interface force balance — the FSI analogue of the optics
    energy-balance gate. The fluid presses a uniform ``pressure_pa`` over the
    wetted ``length_mm`` × ``width_mm`` strip, so the total fluid traction is
    F_fluid = pressure · area. A converged partitioned solve must hand the solid
    exactly this load and the solid's support reactions must carry it (Newton's
    third law across the coupling surface). Pass the measured ``fluid_force_n``
    (∮ p·dA over the OpenFOAM wet patch) and/or ``solid_reaction_n`` (Σ CalculiX
    reaction forces at the clamp); the relative residual |F_fluid − R_solid| /
    F_fluid is the conservation error.

    With neither measured value supplied this returns the *reference* analytic
    load (both sides = F = p·A, residual 0) — the target a real solve closes on.
    Returns {area_mm2, reference_load_n, fluid_force_n, solid_reaction_n,
    residual_n, relative_residual, balanced (bool, < 1%), valid_range_ok (false when a
    measured force is ten times off p·A), warnings, fidelity, escalate_to}."""
    plausibility.positive(pressure_pa=pressure_pa, length_mm=length_mm, width_mm=width_mm)
    area_mm2 = length_mm * width_mm
    p_mpa = pressure_pa * 1e-6
    f_ref = p_mpa * area_mm2                       # N, the analytic wet load

    f_fluid = float(fluid_force_n) if fluid_force_n is not None else f_ref
    r_solid = float(solid_reaction_n) if solid_reaction_n is not None else f_ref

    residual = abs(f_fluid - r_solid)
    base = abs(f_fluid) if f_fluid else 1.0
    rel = residual / base
    why = [plausibility.far_from(name, abs(v), f_ref, f"pressure_pa over {area_mm2:g} mm2", "N",
                                 fix="check the units, pressure in Pa and sizes in mm")
           for name, v in (("fluid_force_n", fluid_force_n), ("solid_reaction_n", solid_reaction_n)) if v is not None]
    return plausibility.disown({
        "area_mm2": sig(area_mm2, 6),
        "reference_load_n": sig(f_ref, 6),
        "fluid_force_n": sig(f_fluid, 6),
        "solid_reaction_n": sig(r_solid, 6),
        "residual_n": round(residual, 8),
        "relative_residual": round(rel, 8),
        "balanced": rel < 0.01,
        "fidelity": "exact",
        "escalate_to": "fsi_pressure_plate_submit",
    }, why)
