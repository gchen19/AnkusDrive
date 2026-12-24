"""Lumped-mass transient thermal — first-order warm-up without a mesh.

Pure-Python, FreeCAD-free. The pure-Python member of simulation family 4
(``docs/SIMULATION_TOOLS.md``): a lumped (single-node RC) estimate that fills the
*time* gap CalculiX steady-state conduction leaves open — "how hot after 5 min,
and does radiation matter?" — without standing up a transient FEM. The
transient/radiation-FEM members stay P2.

Model: a body of mass m and specific heat c_p loses heat convectively from area A
with coefficient h. Steady rise ΔT_ss = P/(h·A); time constant τ = m·c_p/(h·A);
response T(t) = T_amb + ΔT_ss·(1−e^(−t/τ)). The same body radiating ε·σ·A·(T⁴−T_amb⁴) to its
surroundings is solved beside it, and flagged where radiation carries a real share.

Specific heat may be read from the Materials DB by name. Mass is grams, area mm²,
power W, temperatures °C — matching the rest of ``analysis/``. See
``docs/SIMULATION_EXAMPLES.md`` §4 for the worked toy.
"""
from __future__ import annotations

import math

from . import materials

_STEFAN_BOLTZMANN = 5.670374419e-8  # W/m^2/K^4


def _specific_heat(c_p, material: str | None) -> float:
    """Resolve c_p (J/kg/K) from an explicit value/quantity-string, else the
    Materials DB. Raises ValueError when neither yields a number."""
    if c_p is not None:
        return materials.parse_quantity(c_p)[0]
    if material:
        try:
            val = materials.numeric(materials.get(material), "specific_heat_j_kgk")
        except materials.MaterialNotFound:
            val = None
        if val:
            return val
    raise ValueError("provide c_p (J/kg/K) or a material with specific_heat")


def thermal_lumped(
    mass_g: float,
    power_w: float,
    h_conv: float,
    area_mm2: float,
    c_p=None,
    material: str | None = None,
    t_ambient_c: float = 25.0,
    duration_s: float | None = None,
    emissivity: float = 0.8,
) -> dict:
    """Lumped first-order transient warm-up of a convectively-cooled body.

    ΔT_ss = P/(h·A), τ = m·c_p/(h·A), T(t) = T_amb + ΔT_ss·(1−e^(−t/τ)). c_p is an
    explicit value/quantity-string or read from `material`. With `duration_s` the
    temperature and fraction-of-steady reached at that time are returned; without
    it only the steady state and τ. Those are convection alone; the
    ``*_with_radiation_c`` pair adds radiation at ``emissivity`` to the same ambient, and
    ``radiation_significant`` says it exceeds a tenth of the convection.

    Returns {t_ambient_c, delta_t_steady_k, t_steady_c, time_constant_s, t_final_c,
    reached_steady_pct, h_rad_w_m2k, t_steady_with_radiation_c, t_final_with_radiation_c,
    radiation_significant}. Raises ValueError on unphysical inputs or missing c_p."""
    if mass_g <= 0 or not 0.0 <= emissivity <= 1.0 or t_ambient_c <= -273.15:
        raise ValueError("need mass_g > 0, emissivity in [0, 1] and t_ambient_c above -273.15")
    if duration_s is not None and duration_s < 0:
        raise ValueError("duration_s must be >= 0")
    m = mass_g / 1000.0
    cp = _specific_heat(c_p, material)
    area_m2 = area_mm2 * 1e-6
    ha = h_conv * area_m2
    if ha <= 0:
        raise ValueError("h_conv and area_mm2 must be > 0")

    dt_ss = power_w / ha
    t_steady = t_ambient_c + dt_ss
    tau = m * cp / ha

    if duration_s is not None:
        frac = 1.0 - math.exp(-duration_s / tau)
        t_final = t_ambient_c + dt_ss * frac
        reached_pct = 100.0 * frac
    else:
        t_final, reached_pct = None, None

    ta_k = t_ambient_c + 273.15

    def heating(t):                                    # net W into the body at t kelvin
        return (power_w - ha * (t - ta_k)
                - emissivity * _STEFAN_BOLTZMANN * area_m2 * (t ** 4 - ta_k ** 4))

    lo, hi = min(max(t_steady + 273.15, 0.0), ta_k), max(t_steady + 273.15, ta_k)
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if heating(mid) > 0 else (lo, mid)
    ts_k = 0.5 * (lo + hi)
    h_rad = emissivity * _STEFAN_BOLTZMANN * (ts_k * ts_k + ta_k * ta_k) * (ts_k + ta_k)
    t_rad = None
    if duration_s is not None:
        t_rad, c = ta_k, m * cp
        # past 60 time constants nothing moves, and longer steps would be unstable
        tau_all = c / ((h_conv + h_rad) * area_m2)
        span = min(duration_s, 60.0 * tau_all)
        steps = max(200, int(20 * span / tau_all) + 1)
        dt = span / steps
        for _ in range(steps):                         # RK4
            k1 = heating(t_rad) / c
            k2 = heating(t_rad + 0.5 * dt * k1) / c
            k3 = heating(t_rad + 0.5 * dt * k2) / c
            k4 = heating(t_rad + dt * k3) / c
            t_rad += dt * (k1 + 2 * k2 + 2 * k3 + k4) / 6.0
            if abs(t_rad - ts_k) < 1e-6:
                break

    return {
        "t_ambient_c": round(t_ambient_c, 2),
        "delta_t_steady_k": round(dt_ss, 2),
        "t_steady_c": round(t_steady, 2),
        "time_constant_s": round(tau, 2),
        "t_final_c": (round(t_final, 2) if t_final is not None else None),
        "reached_steady_pct": (round(reached_pct, 1) if reached_pct is not None else None),
        "h_rad_w_m2k": round(h_rad, 3),
        "t_steady_with_radiation_c": round(ts_k - 273.15, 2),
        "t_final_with_radiation_c": (round(t_rad - 273.15, 2) if t_rad is not None else None),
        "radiation_significant": h_rad > 0.1 * h_conv,
    }


def radiation_exchange(
    t1_c: float,
    t2_c: float,
    emissivity_1: float = 0.8,
    emissivity_2: float = 0.8,
    area_1_m2: float = 1.0,
    area_2_m2: float | None = None,
    view_factor: float = 1.0,
) -> dict:
    """Net gray-body radiative heat exchange between two diffuse surfaces — the exact
    closed-form oracle the Elmer ``thermal_radiation`` solve is gated against.

    The general two-surface enclosure (radiation resistance network) net heat *rate*
    from surface 1 to surface 2 is

        Q₁₂ = σ·(T₁⁴ − T₂⁴) / [ (1−ε₁)/(ε₁·A₁) + 1/(A₁·F₁₂) + (1−ε₂)/(ε₂·A₂) ]

    with absolute temperatures and the Stefan–Boltzmann σ. ``flux_w_m2`` is Q₁₂/A₁.
    The headline anchor is the **two infinite parallel plates** limit — F₁₂ = 1 and
    A₁ = A₂ — where this collapses to the kickoff's

        q = σ·(T₁⁴ − T₂⁴) / (1/ε₁ + 1/ε₂ − 1).

    ``two_plate_flux_w_m2`` always reports that limit (independent of the areas/F).
    Temperatures are °C (converted to K internally); areas m², F₁₂ the surface-1→2
    view factor in (0, 1]. Returns {t1_k, t2_k, view_factor, area_1_m2, area_2_m2,
    q_net_w, flux_w_m2, two_plate_flux_w_m2, h_rad_w_m2k}. Raises ValueError on a
    non-positive emissivity/area/F, an emissivity > 1, or a view factor that
    violates reciprocity (A1·F12 > A2 would need F21 > 1)."""
    if not (0.0 < emissivity_1 <= 1.0 and 0.0 < emissivity_2 <= 1.0):
        raise ValueError("emissivities must be in (0, 1]")
    if area_1_m2 <= 0 or (area_2_m2 is not None and area_2_m2 <= 0):
        raise ValueError("areas must be > 0")
    if not 0.0 < view_factor <= 1.0:
        raise ValueError("view_factor must be in (0, 1]")
    if min(t1_c, t2_c) <= -273.15:
        raise ValueError("temperatures must be above -273.15 °C")
    a1 = float(area_1_m2)
    a2 = float(area_2_m2) if area_2_m2 is not None else a1
    # view-factor reciprocity: A1·F12 = A2·F21 with F21 <= 1, so A1·F12 <= A2 —
    # an "enclosure" violating it is unphysical and the network formula would
    # silently return a wrong number for it.
    if a1 * view_factor > a2 * (1.0 + 1e-9):
        raise ValueError(
            f"view_factor violates reciprocity: A1*F12 = {a1 * view_factor:.6g} "
            f"> A2 = {a2:.6g} (would need F21 > 1)")
    t1_k = t1_c + 273.15
    t2_k = t2_c + 273.15
    sigma = _STEFAN_BOLTZMANN

    resistance = ((1.0 - emissivity_1) / (emissivity_1 * a1)
                  + 1.0 / (a1 * view_factor)
                  + (1.0 - emissivity_2) / (emissivity_2 * a2))
    q_net = sigma * (t1_k ** 4 - t2_k ** 4) / resistance      # watts, 1 -> 2
    flux = q_net / a1                                         # W/m² of surface 1

    two_plate = sigma * (t1_k ** 4 - t2_k ** 4) / (
        1.0 / emissivity_1 + 1.0 / emissivity_2 - 1.0)

    # Linearized radiative HTC about the two temps (the thermal_lumped h_rad screen):
    # q ≈ h_rad·ΔT as ΔT → 0, with h_rad = ε_eff·σ·(T₁²+T₂²)(T₁+T₂).
    eps_eff = 1.0 / (1.0 / emissivity_1 + 1.0 / emissivity_2 - 1.0)
    h_rad = eps_eff * sigma * (t1_k * t1_k + t2_k * t2_k) * (t1_k + t2_k)

    return {
        "t1_k": round(t1_k, 4),
        "t2_k": round(t2_k, 4),
        "view_factor": round(view_factor, 6),
        "area_1_m2": round(a1, 8),
        "area_2_m2": round(a2, 8),
        "q_net_w": round(q_net, 6),
        "flux_w_m2": round(flux, 6),
        "two_plate_flux_w_m2": round(two_plate, 6),
        "h_rad_w_m2k": round(h_rad, 6),
    }


def strip_exchange(t1_c: float, t2_c: float, emissivity_1: float, emissivity_2: float,
                   width_m: float, gap_m: float, t_surround_c: float) -> dict:
    """Two long facing strips in a black room: gray network with F12 = √(1+(H/W)²) − H/W by
    crossed strings. Each strip's radiosity is taken as uniform, exact for black strips.
    Returns {view_factor, flux_out_1_w_m2, flux_w_m2 (net into strip 2)}."""
    if min(t1_c, t2_c, t_surround_c) <= -273.15:
        raise ValueError("temperatures must be above -273.15 °C")
    h = gap_m / width_m
    f = math.sqrt(1.0 + h * h) - h
    e1, e2, es = (_STEFAN_BOLTZMANN * (t + 273.15) ** 4 for t in (t1_c, t2_c, t_surround_c))
    r1, r2 = 1.0 - emissivity_1, 1.0 - emissivity_2
    a = emissivity_1 * e1 + r1 * (1.0 - f) * es
    b = emissivity_2 * e2 + r2 * (1.0 - f) * es
    j1 = (a + r1 * f * b) / (1.0 - r1 * r2 * f * f)
    j2 = b + r2 * f * j1
    return {"view_factor": f, "flux_out_1_w_m2": j1 - f * j2 - (1.0 - f) * es,
            "flux_w_m2": f * j1 + (1.0 - f) * es - j2}


def _thermal_property(explicit, card, *keys):
    """Resolve a thermal property (SI) from an explicit value/quantity-string, else
    the named Materials-DB card keys. Returns the number or None."""
    if explicit is not None:
        return materials.parse_quantity(explicit)[0]
    for key in keys:
        if key in card:
            return materials.parse_quantity(card[key])[0]
    return None


def _eigenvalue(bi: float, n: int = 0) -> float:
    """Root n of the plane-wall transcendental ζ·tan(ζ) = Bi, on (nπ, nπ + π/2).
    f(ζ)=ζ·tanζ−Bi rises monotonically to +∞ there, so bisection is exact."""
    lo, hi = n * math.pi + 1e-9, (n + 0.5) * math.pi - 1e-9
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if mid * math.tan(mid) - bi > 0:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def thermal_transient_1d(
    half_thickness_mm: float,
    h_conv: float,
    duration_s: float,
    k=None,
    rho=None,
    cp=None,
    alpha_m2_s=None,
    material: str | None = None,
    t_initial_c: float = 100.0,
    t_ambient_c: float = 25.0,
) -> dict:
    """1-D transient conduction in a plane wall of half-thickness L, cooling (or
    heating) toward ambient through surface convection — the exact series
    (Heisler) solution, the analytic oracle the Elmer ``thermal_transient`` solve is
    gated against (and the *distributed* answer the lumped model only screens).

    θ*(x,t) = Σ Cₙ·exp(−ζₙ²·Fo)·cos(ζₙ·x/L), with Bi = h·L/k, Fo = α·t/L², ζₙ the
    roots of ζ·tanζ = Bi, Cₙ = 4·sinζₙ/(2ζₙ+sin2ζₙ); the center is x=0, the surface
    x=L. Diffusivity α = k/(ρ·cₚ) from explicit values/quantity-strings or `material`
    (Materials DB), or pass `alpha_m2_s` directly. All the terms that matter are summed;
    ``one_term_valid`` (Fo ≳ 0.2) says the first alone, a chart's, would have done.

    As Bi→0 the body is isothermal and this collapses to the lumped exponential
    exp(−Bi·Fo)=exp(−t/τ); ``t_center_lumped_c`` and ``lumped_agrees`` expose that
    cross-check. Returns {biot, fourier, eigenvalue_1, c1, t_center_c, t_surface_c,
    t_center_lumped_c, time_constant_s, one_term_valid, lumped_agrees}. Raises
    ValueError if the properties can't be resolved or inputs are non-positive."""
    card = materials.get(material) if material else {}
    L = half_thickness_mm / 1000.0
    if L <= 0 or h_conv <= 0 or duration_s <= 0:
        raise ValueError("half_thickness_mm, h_conv, duration_s must be > 0")

    if alpha_m2_s is not None:
        alpha = float(alpha_m2_s)
        kk = _thermal_property(k, card, "thermal_conductivity")
    else:
        kk = _thermal_property(k, card, "thermal_conductivity")
        rr = _thermal_property(rho, card, "Density", "density")
        cc = _thermal_property(cp, card, "specific_heat", "specific_heat_j_kgk")
        if not (kk and rr and cc):
            raise ValueError(
                "provide alpha_m2_s, or k+rho+cp, or a material with "
                "thermal_conductivity/Density/specific_heat")
        alpha = kk / (rr * cc)
    if not kk:
        raise ValueError("thermal conductivity k is required (explicit or material)")

    bi = h_conv * L / kk
    fo = alpha * duration_s / (L * L)
    theta_center = theta_surface = 0.0                        # x=0, x=L
    zeta1 = c1 = None
    for n in range(5000):
        z = _eigenvalue(bi, n)
        c = 4.0 * math.sin(z) / (2.0 * z + math.sin(2.0 * z))
        if n == 0:
            zeta1, c1 = z, c
        term = c * math.exp(-z * z * fo)
        theta_center += term
        theta_surface += term * math.cos(z)
        if z * z * fo > 40.0:
            break
    dT = t_initial_c - t_ambient_c
    t_center = t_ambient_c + theta_center * dT
    t_surface = t_ambient_c + theta_surface * dT

    # lumped limit: τ = ρ·cₚ·Lc/h with Lc = L (slab cooled both faces); θ = exp(−Bi·Fo)
    theta_lumped = math.exp(-bi * fo)
    t_center_lumped = t_ambient_c + theta_lumped * dT
    tau = (bi * fo / duration_s) ** -1 if (bi * fo) > 0 else float("inf")  # = ρcpL/h

    return {
        "biot": round(bi, 5),
        "fourier": round(fo, 5),
        "eigenvalue_1": round(zeta1, 5),
        "c1": round(c1, 5),
        "t_center_c": round(t_center, 3),
        "t_surface_c": round(t_surface, 3),
        "t_center_lumped_c": round(t_center_lumped, 3),
        "time_constant_s": round(tau, 3),
        "one_term_valid": fo >= 0.2,
        "lumped_agrees": abs(theta_center - theta_lumped) < 0.05,
    }
