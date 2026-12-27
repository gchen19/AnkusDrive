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
from . import plausibility as _pl
from ._digits import sig

_STEFAN_BOLTZMANN = 5.670374419e-8  # W/m^2/K^4


# what a thermal model takes from a material: (band, accessor of the card, unit)
_PROPERTIES = {"k": ("conductivity_w_mk", "thermal_conductivity_w_mk", "W/m/K"),
               "rho": ("density_kg_m3", "density_kg_m3", "kg/m3"),
               "cp": ("specific_heat_j_kgk", "specific_heat_j_kgk", "J/kg/K")}


_CRYOGENIC_C = -150.0       # below, k and cp leave their bands and the cards' figures


def property_doubts(material: str | dict | None = None, names: dict | None = None, t_c: float = 20.0, **given) -> list:
    """Why these k, rho, cp cannot be a solid's or a still gas's, or not that of ``material`` (a name or a
    card). ``names`` gives the caller's own word for each, ``t_c`` the coldest temperature around."""
    card = material if isinstance(material, dict) else materials.get(material) if material else {}
    k, rho, cp = (float(given.get(key) or 0.0) for key in ("k", "rho", "cp"))
    if t_c < _CRYOGENIC_C:                           # pure copper at 20 K: k to 2e4 W/m/K, cp 7 J/kg/K; diamond at 77 K: cp 8
        given = {"k": None if 0.0 < k <= (1e4 if t_c > -200.0 else 3e4) else k or None, "rho": given.get("rho"),
                 "cp": None if (5.0 if t_c > -200.0 else 0.0) < cp <= 1.5e4 else cp or None}
    elif 0.0 < k <= 0.06 and 900.0 <= cp <= 1100.0 and 400.0 <= rho * cp <= 3000.0:      # a layer of still air
        given = {"k": k, "cp": cp}
    why = []
    for key, value in given.items():
        band, accessor, unit = _PROPERTIES[key]
        name = (names or {}).get(key, key)
        why.append(_pl.outside(band, value, name))
        if key == "rho" and not why[-1] and not 0.0 < k < 0.1:         # a foam that light conducts 0.03 W/m/K
            why[-1] = _pl.feather(value, name)
        if card and not why[-1]:
            why.append(_pl.far_from(name, value, materials.numeric(card, accessor), card["name"], unit))
    if given.get("rho") and given.get("cp") and not any(why):
        names = names or {}
        name = f"{names.get('rho', 'rho')} x {names.get('cp', 'cp')}"
        why.append(storage_doubt(given.get("k"), rho * cp, name, cold=t_c < _CRYOGENIC_C))
        # metals but magnesium, ceramics and glass are over 2100 kg/m3. Lighter, dust in a vacuum is as slow (the Moon's soil 1e-8 m2/s),
        # and an evacuated panel 2.5e-8; plastics conduct over 0.1, powders in air 0.15
        if rho >= 2100.0 and 0.0 < k < 0.1 and t_c >= _CRYOGENIC_C and (
                slow := _pl.outside("thermal_diffusivity_m2_s", k / (rho * cp), f"{names.get('k', 'k')} / ({name})")):
            why.append(f"{slow}. Is {names.get('k', 'k')} = {k:.3g} in W/mm/K? Steel is 50 W/m/K, which is 0.05")
    return [w for w in why if w]


def storage_doubt(k, heat_per_volume: float, name: str, cold: bool = False) -> str | None:
    """Why nothing holds this much heat (J/m3K), or nothing that holds it conducts ``k`` (W/m/K). ``cold``: near absolute
    zero, where a solid holds next to none."""
    if why := _pl.outside("heat_per_volume_j_m3k", heat_per_volume, name):
        return why
    if k is not None and float(k) > 2.0 and heat_per_volume < 5e3:      # hydrogen at 2000 C conducts 0.9; foams hold 1e4
        return (f"{name} = {heat_per_volume:.3g} J/m3K is a gas's, and k = {float(k):.3g} W/m/K a solid's: nothing has both. "
                "Check the units: solids and liquids hold 1e6 to 5e6 J/m3K")
    # a foam has the diffusivity of its solid: silver, the best metal, 1.7e-4 m2/s, graphite foam 2e-4 (k 40) to 4.5e-4 (k 150),
    # graphite film 1e-3 (k 700), diamond 1.2e-3
    if k is not None and not cold and 2.0 < float(k) < 500.0 and float(k) / heat_per_volume > (2e-4 if float(k) < 30.0 else 5e-4):
        return (f"{name} = {heat_per_volume:.3g} J/m3K with k = {float(k):.3g} W/m/K spreads heat at {float(k) / heat_per_volume:.2g} m2/s: silver, the "
                "best metal, has 1.7e-4, and only graphite and diamond more, which conduct far better. Check the units: solids hold 1e6 to "
                "5e6 J/m3K, foams of them less, and conduct less by as much")
    return None


def fluid_doubts(k, heat_per_volume: float, prandtl: float, name: str) -> list:
    """Why no fluid conducts ``k`` (W/m/K), holds ``heat_per_volume`` (J/m3K) and has this Prandtl number."""
    if why := storage_doubt(None, heat_per_volume, name):
        return [why]
    if k > 200.0:                                                        # liquid copper, the best, 170
        return [f"k = {k:.3g} W/m/K is no fluid's: water is 0.6, air 0.026, liquid sodium 80. Check the unit: is it in mW/m/K?"]
    if 0.0 < prandtl < 0.1 and k < 2.0:                                  # helium with xenon, the lowest gas, has 0.2
        return [f"Pr = {prandtl:.3g} is a liquid metal's and k = {k:.3g} W/m/K is not (mercury 8.5, sodium 80). Check the units: "
                "water is k 0.6 W/m/K, nu 1e-6 m2/s, Pr 7"]
    if prandtl > 2.0 and k / heat_per_volume > 1e-6:                     # water 1.4e-7 m2/s, ammonia 1.8e-7
        return [f"{name} = {heat_per_volume:.3g} J/m3K with k = {k:.3g} W/m/K and Pr = {prandtl:.3g}: a fluid of Pr above 2 is a "
                "liquid, and none of those spreads heat faster than 1e-6 m2/s. Check the units: water is k 0.6 W/m/K, "
                "nu 1e-6 m2/s, Pr 7"]
    return []


# C: the purest metal of each family melts here, and no plastic survives 500 C (polyimide chars)
_SOLID_TO_C = {"aluminum": 660.0, "magnesium": 650.0, "copper": 1085.0, "steel": 1540.0, "cast_iron": 1540.0,
               "titanium": 1670.0, "polymer": 500.0}


def temperature_doubts(temps: dict, cards=()) -> list:
    """Why these results, {name: C}, cannot be a solid's temperature: below absolute zero, or above
    where the last of ``cards`` (each a card, or {} for an unnamed material) has melted."""
    why = [_pl.outside("temperature_c", t, name) for name, t in temps.items()]
    if cards and all(c.get("category") in _SOLID_TO_C for c in cards):
        limit, name = max((_SOLID_TO_C[c["category"]], c["name"]) for c in cards)
        for i, (key, t) in enumerate(temps.items()):
            if t is not None and t > limit and not why[i]:
                why.append(f"{key} = {t:.4g} C: {name} has melted or burnt by {limit:.0f} C, so its solid properties do not "
                           "hold there. Check the temperature or the heat put in (W, or W/m2 of face)")
    return [w for w in why if w]


_BIOT_MAX = 0.1      # up to here one temperature describes a body to about 5 % (Incropera, section 5.2)


def slab_doubts(half_thickness_mm: float, duration_s: float, tau_s: float, t_initial_c: float, t_surface_c, card: dict) -> list:
    """Why a plate cooled or warmed at its faces is not described by the answer: it melts, or is so thin (``tau_s``
    is its rho cp L / h) that it reached the ambient long before the end. The surface goes steadily to the ambient,
    so the hottest solid is at the start or there."""
    why = temperature_doubts({"t_initial_c": t_initial_c, "t_surface_c": t_surface_c}, [card])
    if half_thickness_mm > 0.1 or not duration_s > 100.0 * tau_s:
        return why
    return [*why, f"half_thickness_mm = {half_thickness_mm:.3g} is a foil that follows the ambient within {5.0 * tau_s:.2g} s, and "
                  f"{duration_s:.4g} s were asked: it is in mm, so 10 mm is 10, not 0.01"]


def _biot_doubt(h: float, areal_mass: float, k, rho, cp: float) -> tuple:
    """(Biot number or None, True | False | None: does one temperature describe the body, why not).

    Bi = h (V/A) / k with V/A = (m/A) / rho. What is not given is taken between a plain plastic
    (0.15 W/m/K, 1000 kg/m3) and copper, or, with the c_p of no structural metal, between a foam and a
    filled plastic; if both ends agree the answer is known anyway."""
    low, high = ((0.03, 20.0), (1.0, 2000.0)) if k is None and 1100.0 < cp < 3000.0 else ((0.15, 1000.0), (400.0, 9000.0))
    worst, best = (h * areal_mass / ((k or kk) * (rho or rr)) for kk, rr in (low, high))
    known = worst if k and rho else None
    if worst <= _BIOT_MAX:
        return known, True, None
    ask = ("Give " + " and ".join(["k_w_mk"] * (not k) + ["density_kg_m3"] * (not rho)) + ", or the material"
           if known is None else "")
    if best > _BIOT_MAX:
        return known, False, (
            f"Biot number {'' if known else 'at least '}{best:.2g}: above {_BIOT_MAX:g} the inside lags the surface, so one "
            "temperature does not describe this body. Use body_conduction_submit, or thermal_transient_1d for a plate"
            + (f". That holds for any solid with this c_p; a stirred liquid is the exception. {ask}" if ask else ""))
    return known, None, (
        f"Biot number not checked: it lies between {best:.2g} and {worst:.2g} depending on the material, and one temperature "
        f"describes the body only up to {_BIOT_MAX:g}. {ask}")


def _specific_heat(c_p, material: str | None) -> float:
    """Resolve c_p (J/kg/K) from an explicit value/quantity-string, else the
    Materials DB. Raises ValueError when neither yields a number."""
    if c_p is not None:
        return materials.quantity_value(c_p, "specific_heat", "c_p")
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
    k_w_mk=None,
    density_kg_m3=None,
) -> dict:
    """Lumped first-order transient warm-up of a convectively-cooled body.

    ΔT_ss = P/(h·A), τ = m·c_p/(h·A), T(t) = T_amb + ΔT_ss·(1−e^(−t/τ)). c_p is an
    explicit value/quantity-string or read from `material`. With `duration_s` the
    temperature and fraction-of-steady reached at that time are returned; without
    it only the steady state and τ. Those are convection alone; the
    ``*_with_radiation_c`` pair adds radiation at ``emissivity`` to the same ambient, and
    ``radiation_significant`` says it exceeds a tenth of the convection.

    One temperature describes a body up to a Biot number of 0.1. ``biot`` = (h_conv + h_rad)·V/(A·k)
    takes V = m/ρ, with k and ρ from ``k_w_mk`` and ``density_kg_m3`` or `material`. ``valid_range_ok``
    is false above 0.1 or on impossible input, and None, with a warning, when what was given does not
    settle Biot.

    Returns {t_ambient_c, delta_t_steady_k, t_steady_c, time_constant_s, t_final_c,
    reached_steady_pct, h_rad_w_m2k, t_steady_with_radiation_c, t_final_with_radiation_c,
    radiation_significant, biot, valid_range_ok, warnings}. Raises ValueError on unphysical inputs or
    missing c_p."""
    if not 0.0 <= emissivity <= 1.0 or not t_ambient_c > -273.15:
        raise ValueError("need emissivity in [0, 1] and t_ambient_c above -273.15")
    if not math.isfinite(power_w) or (duration_s is not None and not 0.0 <= duration_s < math.inf):
        raise ValueError("power_w must be a finite number and duration_s >= 0")
    m = mass_g / 1000.0
    cp = _specific_heat(c_p, material)
    try:
        card = materials.get(material) if material else {}
    except materials.MaterialNotFound:
        card = {}
    k = _thermal_property(k_w_mk, card, "thermal_conductivity", name="k_w_mk")
    rho = _thermal_property(density_kg_m3, card, "Density", name="density_kg_m3")
    _pl.positive(mass_g=mass_g, h_conv=h_conv, area_mm2=area_mm2, c_p=cp, k_w_mk=k, density_kg_m3=rho)
    area_m2 = area_mm2 * 1e-6
    ha = h_conv * area_m2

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

    biot, one_temperature, why = _biot_doubt(h_conv + h_rad, m / area_m2, k, rho, cp)
    shown, shown_rad = (t_steady, ts_k - 273.15) if t_final is None else (t_final, t_rad - 273.15)
    doubts = [
        *property_doubts(card, {"k": "k_w_mk", "rho": "density_kg_m3", "cp": "c_p"}, t_ambient_c, k=k, rho=rho, cp=cp),
        _pl.outside("film_coefficient_w_m2k", h_conv, "h_conv"),
        rho and _pl.outside("size_mm", 1000.0 * m / (rho * area_m2), "the body's mean thickness, mass_g / (density x area_mm2),"),
        *temperature_doubts({"the temperature by convection": min(shown, 0.0), "the temperature with radiation": shown_rad},
                            [card]),
        why if one_temperature is False else None]
    return _pl.undecided(_pl.disown({
        "t_ambient_c": t_ambient_c,
        "delta_t_steady_k": sig(dt_ss, 2),
        "t_steady_c": round(t_steady, 2),
        "time_constant_s": sig(tau, 2),
        "t_final_c": (round(t_final, 2) if t_final is not None else None),
        "reached_steady_pct": sig(reached_pct, 1),
        "h_rad_w_m2k": sig(h_rad, 3),
        "t_steady_with_radiation_c": round(ts_k - 273.15, 2),
        "t_final_with_radiation_c": (round(t_rad - 273.15, 2) if t_rad is not None else None),
        "radiation_significant": h_rad > 0.1 * h_conv,
        "biot": None if biot is None else float(f"{biot:.4g}"),
    }, doubts), why if one_temperature is None else None)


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
        "view_factor": view_factor,
        "area_1_m2": sig(a1, 8),
        "area_2_m2": sig(a2, 8),
        "q_net_w": sig(q_net, 6),
        "flux_w_m2": sig(flux, 6),
        "two_plate_flux_w_m2": sig(two_plate, 6),
        "h_rad_w_m2k": sig(h_rad, 6),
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


def gap_doubts(t1_c: float, t2_c: float, t_surround_c: float, gap_m: float, flux_w_m2: float | None = None) -> list:
    """Why the radiation solved across a gap is not what crosses it: a gap narrower than the waves, or a
    flux past what black bodies at these temperatures exchange."""
    hot, cold = (f(t1_c, t2_c, t_surround_c) + 273.15 for f in (max, min))
    why, wave = [], 2.898e-3 / hot                   # Wien
    if gap_m < wave:
        why.append(f"gap_m = {gap_m:.3g} is narrower than the heat's own waves, {1e6 * wave:.2g} um at {hot - 273.15:.0f} C: heat then tunnels "
                   "across, many times what view factors give. gap_m is in metres")
    limit = _STEFAN_BOLTZMANN * (hot ** 4 - cold ** 4)
    if flux_w_m2 is not None and abs(flux_w_m2) > 1.02 * limit:
        why.append(f"flux_w_m2 = {flux_w_m2:.3g} is more than black bodies exchange between these temperatures, {limit:.3g}: the solve failed. "
                   "Raise n_x or check the sizes, which are in metres")
    return why


def _thermal_property(explicit, card, field, *keys, name=None):
    """Resolve a thermal property (SI) from an explicit value/quantity-string, else
    from the Materials-DB card's ``field`` or the other ``keys`` it may be under. ``name`` is the
    caller's own word for the explicit value. Returns the number or None. Raises ValueError on
    a unit that is not the property's."""
    if explicit is not None:
        return materials.quantity_value(explicit, field, name)
    for key in (field, *keys):
        if key in card:
            return materials.card_value(card, key, field)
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
    t_center_lumped_c, time_constant_s, one_term_valid, lumped_agrees, valid_range_ok,
    warnings}. Raises ValueError if the properties can't be resolved, inputs are non-positive or a
    temperature is below absolute zero."""
    card = materials.get(material) if material else {}
    L = half_thickness_mm / 1000.0
    _pl.positive(half_thickness_mm=half_thickness_mm, h_conv=h_conv, duration_s=duration_s, alpha_m2_s=alpha_m2_s)
    if not (t_initial_c > -273.15 and t_ambient_c > -273.15):
        raise ValueError("t_initial_c and t_ambient_c must be above absolute zero (-273.15 C)")

    rr = cc = None
    if alpha_m2_s is not None:
        alpha = float(alpha_m2_s)
        kk = _thermal_property(k, card, "thermal_conductivity", name="k")
    else:
        kk = _thermal_property(k, card, "thermal_conductivity", name="k")
        rr = _thermal_property(rho, card, "Density", "density", name="rho")
        cc = _thermal_property(cp, card, "specific_heat", "specific_heat_j_kgk", name="cp")
        if not (kk and rr and cc):
            raise ValueError(
                "provide alpha_m2_s, or k+rho+cp, or a material with "
                "thermal_conductivity/Density/specific_heat")
        alpha = kk / (rr * cc)
    if not kk:
        raise ValueError("thermal conductivity k is required (explicit or material)")
    _pl.positive(k=kk, rho=rr, cp=cc)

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

    coldest = min(t_initial_c, t_ambient_c)
    doubts = property_doubts(card, t_c=coldest, k=kk, rho=rr, cp=cc) + [
        _pl.outside("film_coefficient_w_m2k", h_conv, "h_conv"), _pl.outside("size_mm", half_thickness_mm, "half_thickness_mm"),
        _pl.outside("temperature_c", t_ambient_c, "t_ambient_c"),
        *slab_doubts(half_thickness_mm, duration_s, tau, t_initial_c, t_surface, card)]
    if alpha_m2_s is not None and coldest >= _CRYOGENIC_C:
        parts = [_thermal_property(None, card, key) for key in ("thermal_conductivity", "Density", "specific_heat")]
        doubts.append(_pl.outside("thermal_diffusivity_m2_s", alpha, "alpha_m2_s"))
        if all(parts) and not doubts[-1]:
            doubts.append(_pl.far_from("alpha_m2_s", alpha, parts[0] / (parts[1] * parts[2]), card["name"], "m2/s"))
        if not any(doubts):
            doubts.append(storage_doubt(kk, kk / alpha, "k / alpha_m2_s"))
    return _pl.disown({
        "biot": sig(bi, 5),
        "fourier": sig(fo, 5),
        "eigenvalue_1": sig(zeta1, 5),
        "c1": sig(c1, 5),
        "t_center_c": round(t_center, 3),
        "t_surface_c": round(t_surface, 3),
        "t_center_lumped_c": round(t_center_lumped, 3),
        "time_constant_s": sig(tau, 3),
        "one_term_valid": fo >= 0.2,
        "lumped_agrees": abs(theta_center - theta_lumped) < 0.05,
    }, doubts)
