"""Convection-coefficient screening — handbook correlations, no solver.

Pure-Python, FreeCAD-free. The first Tier-A screening estimator from
``docs/SIMULATION_NEXT.md``: it answers "what h do I feed ``thermal_lumped`` /
``thermal_transient_1d`` / a convection BC?" with a literature correlation
instead of a guess. Natural convection uses Churchill–Chu (vertical plate,
horizontal cylinder), Lloyd–Moran and Radziemska–Lewandowski (horizontal plate) and Bar-Cohen–Rohsenow
(vertical fin channel); forced convection uses the averaged flat-plate Nusselt
laws, the Hilpert cylinder-in-crossflow table, and Hausen/Gnielinski inside a
duct. Fluid properties come from ``fluids.fluid_props`` at the film temperature
(the bulk temperature in a duct); air falls back to Sutherland-law fits.

These are correlations, not exact physics, so every return carries the
fidelity contract from ``SIMULATION_NEXT.md``: ``fidelity = "correlation"``
plus ``band_pct`` (the literature scatter, e.g. Churchill–Chu ±20 %). The
higher-order twin is the Elmer conjugate-heat-transfer solve
(``cht_channel_submit``): escalate when the design margin is within ~2× the
band. Lengths mm, temperatures °C, velocity m/s — matching ``analysis/``.
"""
from __future__ import annotations

import math
import re

from . import plausibility as _pl
from ._digits import sig
from .thermal import _STEFAN_BOLTZMANN
from .thermal import fluid_doubts as _fluid_doubts

_GRAVITY = 9.80665  # m/s^2

# geometry -> convection mode. Natural geometries require velocity_m_s == 0,
# forced ones require velocity_m_s > 0 — the pairing is part of each
# correlation's identity, so a mismatch raises instead of silently switching.
_NATURAL = ("vertical_plate", "horizontal_cylinder", "horizontal_plate_up",
            "horizontal_plate_down", "fin_channel")
_FORCED = ("flat_plate", "cylinder_crossflow", "duct")

# Literature scatter per correlation (the ± band an agent should design
# against). Churchill–Chu and Hilpert are usually quoted at ±20 %; the laminar
# flat-plate average is similarity theory and tighter in practice.
_BAND_PCT = {
    "churchill_chu_vertical_plate": 20.0,
    "churchill_chu_horizontal_cylinder": 20.0,
    "flat_plate_laminar": 15.0,
    "flat_plate_mixed": 20.0,
    "hilpert_crossflow": 20.0,
    "lloyd_moran_hot_side_up": 20.0,
    "radziemska_lewandowski_hot_side_down": 25.0,
    "bar_cohen_rohsenow_channel": 20.0,
    "duct_laminar_hausen": 20.0,
    "duct_gnielinski": 10.0,
}

# Hilpert (1933) Nu = C·Re^m·Pr^(1/3) for a cylinder in crossflow, by Re band.
_HILPERT_ROWS = (
    (0.4, 4.0, 0.989, 0.330),
    (4.0, 40.0, 0.911, 0.385),
    (40.0, 4000.0, 0.683, 0.466),
    (4000.0, 40000.0, 0.193, 0.618),
    (40000.0, 400000.0, 0.027, 0.805),
)


def _air_film_properties(t_film_k: float) -> dict:
    """Dry air at 1 atm and the film temperature.

    The DEFAULT source is CoolProp's air EOS (``analysis/fluids``, issue #100) when
    the ``fluids`` extra is installed; it falls back transparently to the Sutherland
    viscosity/conductivity fits + ideal-gas density when CoolProp is absent (within
    ~2 % of table air over 250–600 K — well inside every correlation band here).
    β = 1/T (ideal gas) regardless of source."""
    try:
        from . import fluids
        fp = fluids.fluid_props("air", t_film_k, 101325.0)
        if (fp.get("ok") and fp.get("coolprop_available")
                and fp.get("valid_range_ok")):
            return {
                "k_w_mk": fp["conductivity"],
                "nu_m2_s": fp["kinematic_viscosity"],
                "pr": fp["prandtl"],
                "beta_per_k": 1.0 / t_film_k,  # ideal gas
            }
    except Exception:
        pass  # any CoolProp hiccup → deterministic Sutherland fallback below
    rho = 101325.0 / (287.05 * t_film_k)
    mu = 1.716e-5 * (t_film_k / 273.15) ** 1.5 * (273.15 + 110.4) / (t_film_k + 110.4)
    k = 0.0241 * (t_film_k / 273.15) ** 1.5 * (273.15 + 194.0) / (t_film_k + 194.0)
    cp = 1006.0
    return {
        "k_w_mk": k,
        "nu_m2_s": mu / rho,
        "pr": mu * cp / k,
        "beta_per_k": 1.0 / t_film_k,  # ideal gas
    }


def _fluid_film_properties(fluid: str, t_k: float) -> dict:
    """Liquid or gas properties at 1 atm from CoolProp, {} when it has no single-phase
    answer there (the caller must then give them)."""
    from . import fluids
    try:
        fp = fluids.fluid_props(fluid, t_k, 101325.0)
    except ValueError:
        return {}
    if not (fp.get("ok") and fp.get("coolprop_available") and fp.get("valid_range_ok")):
        return {}
    return {"k_w_mk": fp["conductivity"], "nu_m2_s": fp["kinematic_viscosity"],
            "pr": fp["prandtl"], "beta_per_k": fp.get("expansion_per_k"),
            "warnings": fp["warnings"], "state": fp}


# the fluids used near their critical point, by name: water's 2.1e-4 slipped by 1000 is in the band too
_NEAR_CRITICAL = re.compile(r"(?i)critical|\bsc|helium|hydrogen|neon|xenon|carbon dioxide|co2|\br-?\d|sf6|ethane|ethylene")


def _expansion_doubt(beta: float, heat_per_volume: float, fluid: str) -> str | None:
    """Why no fluid that holds this much heat (J/m3K) expands by ``beta``. Near its critical point or a few
    kelvin a liquid passes 0.02 1/K, but that one is named for it."""
    if why := _pl.outside("expansion_per_k", beta, "beta_per_k"):
        return why
    slack = heat_per_volume > 1e5 and beta > 0.02 and not _NEAR_CRITICAL.search(fluid)
    if slack or 0.0 < abs(beta) < 1e-5:              # ammonia 2.5e-3; water passes 1e-5 at 4.6 C
        return (f"beta_per_k = {beta:.3g} 1/K is not that of a common fluid: water is 2.1e-4, oils 7e-4, a gas 1/T, 3.4e-3 at 20 C"
                + (". If it is a liquid near its critical point, say so in `fluid`: \"supercritical CO2\"" if slack else ""))
    return None


def _wall_doubt(fluid: str, state: dict, t_wall_c: float) -> str | None:
    """Why the fluid at the wall is not the one whose properties were used: it has boiled, condensed or frozen there."""
    from . import fluids
    try:
        # bubbles need a wall some 5 K above the boiling point
        wall = fluids.fluid_props(fluid, t_wall_c + 273.15 - (5.0 if t_wall_c + 273.15 > state["T_K"] else 0.0), state["P_Pa"])
    except ValueError:
        return None
    # past its critical point a fluid at 1 atm is a gas under another name
    liquid = [s.get("phase") == "liquid" for s in (state, wall)]
    if wall.get("valid_range_ok") and liquid[0] == liquid[1]:
        return None
    return (f"{fluid} at the wall, {t_wall_c:.4g} C, " + ("boils" if liquid[0] and wall.get("valid_range_ok") else "condenses" if liquid[1]
            else "is outside what is known of it, or solid") + " at 1 atm: h with a change of phase is many times another. If it is under "
            "pressure, give k_w_mk, nu_m2_s and pr there")


def _named_state(fluid: str, t_k: float, k: float, pr: float, heat_per_volume: float) -> dict | None:
    """The named fluid at 1 atm, or None if it is not known. 'air', the default, beside a liquid's
    Prandtl number is not a name, nor beside its conductivity and heat (J/m3K): water from 145 to 320 C has a gas's Pr."""
    if fluid == "air" and (not 0.5 < pr < 1.2 or heat_per_volume > 1e5 and 0.05 < k < 2.0):
        return None
    from . import fluids
    try:
        fp = fluids.fluid_props(fluid, t_k, 101325.0)
    except ValueError:
        return None
    return fp if fp.get("ok") else None


def _contradictions(fluid: str, state: dict, props: dict, heat_per_volume: float) -> list:
    """Why these film properties, which make the fluid hold ``heat_per_volume`` (J/m3K), are not the named one's."""
    why = []
    # a gas's nu goes as 1 / pressure, so there it only shows a slip of over 1000
    for name, there, unit, factor in (("k_w_mk", "conductivity", "W/m/K", 10.0), ("pr", "prandtl", "", 10.0),
                                      ("nu_m2_s", "kinematic_viscosity", "m2/s", 10.0 if state["density"] > 300.0 else 1000.0),
                                      ("beta_per_k", "expansion_per_k", "1/K", 100.0)):
        if props.get(name) and state.get(there):      # beta is negative in water below 4 C
            why.append(_pl.far_from(name, abs(props[name]), abs(state[there]), fluid, unit, factor=factor))
    # a liquid holds the same heat per volume hot or cold, within some 20 %; nu and Pr, both of its viscosity, move together
    if not any(why) and state["density"] > 300.0 and state.get("cp"):
        why.append(_pl.far_from("k_w_mk x pr / nu_m2_s", heat_per_volume, state["density"] * state["cp"], fluid, "J/m3K", factor=3.0,
                                fix="one of the three is not this fluid's (a gas has a pr of 0.7, water 7 at 20 C and 1.8 at 100)"))
    return [w for w in why if w]


def _churchill_chu(ra: float, pr: float, lead: float, pr_const: float) -> float:
    """The Churchill–Chu all-Ra form Nu = (lead + 0.387·Ra^(1/6)/f(Pr))² with
    f(Pr) = (1+(pr_const/Pr)^(9/16))^(8/27); lead 0.825 (plate) / 0.60 (cylinder)."""
    f_pr = (1.0 + (pr_const / pr) ** (9.0 / 16.0)) ** (8.0 / 27.0)
    root = lead + 0.387 * ra ** (1.0 / 6.0) / f_pr
    return root * root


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
    """Screening convection coefficient h from handbook correlations (no solver).

    ``geometry`` picks the correlation; the characteristic length is the plate
    height (vertical_plate), the plate length along the flow (flat_plate), or
    the cylinder diameter:

    - natural (``velocity_m_s == 0``): 'vertical_plate' | 'horizontal_cylinder'
      — Churchill–Chu, Nu = (lead + 0.387·Ra^(1/6)/f(Pr))², Ra = g·β·|ΔT|·L³·Pr/ν²;
      'horizontal_plate_up' | 'horizontal_plate_down' (the side the surface faces; length =
      area/perimeter) — 0.54·Ra^(1/4), 0.15·Ra^(1/3) past 1e7 where the plume leaves freely,
      0.52·Ra^(1/5) where the plate blocks it; 'fin_channel' (length = gap between vertical
      fins, ``length_mm`` = their height) — Bar-Cohen–Rohsenow, isothermal
    - forced (``velocity_m_s > 0``): 'flat_plate' — averaged Nu = 0.664·Re^(1/2)·Pr^(1/3)
      laminar, (0.037·Re^(4/5) − 871)·Pr^(1/3) mixed past Re_c = 5·10⁵;
      'cylinder_crossflow' — Hilpert Nu = C·Re^m·Pr^(1/3) by Re band;
      'duct' (length = hydraulic diameter, ``t_ambient_c`` = bulk fluid temperature) —
      Gnielinski, or below Re = 2300 the developed 3.66, each with the higher h of its
      entry length when ``length_mm`` is given

    Properties are those of ``fluid`` at the film temperature and 1 atm (CoolProp's name;
    air also has built-in fits) unless overridden with ``k_w_mk``, ``nu_m2_s``, ``pr`` and,
    for natural convection, ``beta_per_k``. With ``emissivity`` > 0 the linearized
    radiation screen h_rad = ε·σ·(T_s²+T_a²)(T_s+T_a) is added, mirroring
    ``thermal_lumped``: h_total = h_conv + h_rad is the number to feed an
    effective-h model. Outside a correlation's published Re/Ra/Pr range the
    nearest band is still evaluated but ``valid_range_ok`` is False with the
    reason in ``warnings``, or None for a forced flow whose h buoyancy may shift by more than band_pct.

    Fidelity contract: ``fidelity`` is always "correlation" and ``band_pct`` the
    literature scatter (±15–20 %). ``escalate_to`` names the higher-order twin —
    the Elmer CHT solve ``cht_channel_submit`` (or a meshed convection BC via
    ``thermal_transient_submit``); escalate when the thermal margin is within
    ~2× band_pct.

    Returns {geometry, mode, correlation, h_conv_w_m2k, h_rad_w_m2k,
    h_total_w_m2k, nusselt, reynolds, rayleigh, prandtl, film_temp_c,
    fidelity, band_pct, valid_range_ok, warnings, escalate_to}. Raises
    ValueError on an unknown geometry, a geometry/velocity mismatch, a non-positive
    length, a temperature below absolute zero, or a fluid whose properties are unknown."""
    if geometry not in _NATURAL + _FORCED:
        raise ValueError(
            f"unknown geometry {geometry!r}; choose from {sorted(_NATURAL + _FORCED)}")
    _pl.positive(characteristic_mm=characteristic_mm, length_mm=length_mm, k_w_mk=k_w_mk, nu_m2_s=nu_m2_s, pr=pr)
    if not 0.0 <= velocity_m_s < math.inf:
        raise ValueError("velocity_m_s must be >= 0")
    if not (-273.15 < t_surface_c < math.inf and -273.15 < t_ambient_c < math.inf):
        raise ValueError("t_surface_c and t_ambient_c must be above absolute zero (-273.15 C)")
    if length_mm is not None and geometry not in ("fin_channel", "duct"):
        raise ValueError(f"{geometry!r} takes no length_mm: its length is characteristic_mm")
    if geometry == "fin_channel" and length_mm is None:
        raise ValueError("fin_channel needs length_mm, the height of the fins along gravity")
    if not 0.0 <= emissivity <= 1.0:
        raise ValueError("emissivity must be in [0, 1]")
    natural = geometry in _NATURAL
    if natural and velocity_m_s > 0:
        raise ValueError(
            f"{geometry!r} is a natural-convection correlation — use velocity_m_s=0, "
            f"or one of {_FORCED} for forced flow")
    if not natural and velocity_m_s == 0:
        raise ValueError(
            f"{geometry!r} is a forced-convection correlation — give velocity_m_s > 0, "
            f"or one of {_NATURAL} for buoyancy-driven")

    L = characteristic_mm / 1000.0
    t_film_k = 0.5 * (t_surface_c + t_ambient_c) + 273.15
    t_props_k = t_ambient_c + 273.15 if geometry == "duct" else t_film_k
    given = (k_w_mk, nu_m2_s, pr) + ((beta_per_k,) if natural else ())
    props = ({} if None not in given else _air_film_properties(t_props_k)
             if fluid == "air" else _fluid_film_properties(fluid, t_props_k))
    for key, override in (("k_w_mk", k_w_mk), ("nu_m2_s", nu_m2_s),
                          ("pr", pr), ("beta_per_k", beta_per_k)):
        if override is not None:
            props[key] = float(override)
    needed = ("k_w_mk", "nu_m2_s", "pr") + (("beta_per_k",) if natural else ())
    missing = [key for key in needed if not props.get(key)]
    if missing:
        raise ValueError(
            f"fluid {fluid!r} needs explicit film properties: {', '.join(missing)}")
    kf, nu_f, pr_f = props["k_w_mk"], props["nu_m2_s"], props["pr"]

    warnings: list[str] = list(props.get("warnings", ()))
    open_ = richardson = None
    warnings += [w for w in (
        _pl.outside("size_mm", characteristic_mm, "characteristic_mm"), _pl.outside("size_mm", length_mm, "length_mm"),
        _expansion_doubt(beta_per_k, kf * pr_f / nu_f, fluid) if beta_per_k is not None and (natural or beta_per_k and geometry != "duct") else None,
        _pl.outside("conductivity_w_mk", k_w_mk, "k_w_mk"),
        *(_pl.outside("temperature_c", t, name) for name, t in (("t_surface_c", t_surface_c), ("t_ambient_c", t_ambient_c)))) if w]
    named = _named_state(fluid, t_props_k, kf, pr_f, kf * pr_f / nu_f) if any(v is not None for v in given) else None
    if named:
        warnings += _contradictions(fluid, named, {"k_w_mk": k_w_mk, "nu_m2_s": nu_m2_s, "pr": pr, "beta_per_k": None if geometry == "duct" else beta_per_k},
                                    kf * pr_f / nu_f)
    if (k_w_mk, nu_m2_s, pr) != (None, None, None):
        warnings += [f"{w}. nu_m2_s = {nu_f:.3g}: it is in m2/s, 1 cSt = 1e-6"
                     for w in _fluid_doubts(kf, kf * pr_f / nu_f, pr_f, "k_w_mk x pr / nu_m2_s")]
    if fluid == "air" and None in given:
        if not 79.0 <= t_props_k <= 2000.0:
            warnings.append(f"air at {t_props_k - 273.15:.0f} C is " + ("liquid (it boils at -194 C)" if t_props_k < 79.0 else
                            "coming apart (past 1700 C)") + ": its gas properties do not hold, so h is not to be relied on")
    gas = kf * pr_f / nu_f < 1e4                     # J/m3K: gases near 1 atm hold about 1200, liquids above 1e6
    state = props.get("state")
    if gas and (fluid == "air" or state or named):
        # only hydrogen and helium conduct 3 times as well as air; helium's sound is the slower
        light = fluid == "air" and k_w_mk is not None and k_w_mk > 3.0 * _air_film_properties(t_props_k)["k_w_mk"]
        sound = (58.9 if light else 20.05) * math.sqrt(t_ambient_c + 273.15)
        if fluid != "air" and (at := state or named):          # gamma R T, with R = P / (rho T) and gamma = cp / (cp - R)
            r = at["P_Pa"] / (at["density"] * at["T_K"])
            sound = math.sqrt(r * (t_ambient_c + 273.15) / (1.0 - r / at["cp"]))
        if why := _pl.compressible(velocity_m_s, 1.0, sound):
            unnamed = f" (sound at {sound:.0f} m/s: name the gas in `fluid` if it is not {'helium' if light else 'air'})"
            warnings.append(f"{why}{unnamed if fluid == 'air' and k_w_mk is not None else ''}. h then acts on the recovery temperature, "
                            "not on t_ambient_c")
    if state and (why := _wall_doubt(fluid, state, t_surface_c)):
        warnings.append(why)
    reynolds = rayleigh = None
    notes: list[str] = []                            # said beside an h that holds
    if natural:
        dt, beta = abs(t_surface_c - t_ambient_c), props["beta_per_k"]
        if beta < 0:
            warnings.append(f"{fluid} contracts on heating at this film temperature (water below "
                            "4 C): warm fluid sinks, and h is a rough estimate")
        rayleigh = _GRAVITY * abs(beta) * dt * L ** 3 * pr_f / (nu_f * nu_f)
        if dt == 0:
            warnings.append("ΔT = 0 — Ra = 0, conduction-limit Nusselt")
        if geometry == "vertical_plate":
            correlation = "churchill_chu_vertical_plate"
            nusselt = _churchill_chu(rayleigh, pr_f, 0.825, 0.492)
        elif geometry == "fin_channel":
            correlation = "bar_cohen_rohsenow_channel"
            x = max(rayleigh * characteristic_mm / length_mm, 1e-12)
            nusselt = (576.0 / x ** 2 + 2.87 / math.sqrt(x)) ** -0.5
            if 0 < dt and x < 1e-3:                  # Elenbaas measured from 0.2 up; below, h falls as the gap squared
                warnings.append(f"Ra x gap / height = {x:.3g}: next to nothing flows through so narrow a gap, and the fins' ends and "
                                "faces lose more than the channel. characteristic_mm, the gap, is in mm")
        elif geometry != "horizontal_cylinder":
            # a cold plate facing down sheds its plume as a hot one facing up does
            if (geometry == "horizontal_plate_up") == ((t_surface_c - t_ambient_c) * beta >= 0):
                correlation, low, high = "lloyd_moran_hot_side_up", 1e4, 1e11
                nusselt = (0.54 * rayleigh ** 0.25 if rayleigh <= 1e7
                           else 0.15 * rayleigh ** (1.0 / 3.0))
            else:
                # Incropera 7th ed., eq. 9.32, with the 1/5 power laminar theory has; 0.27 Ra^(1/4) was the 6th's. The authors'
                # 0.68 Ra^(1/5), read as on a disk's radius, is 0.68 x 8^(1/5) / 2 = 0.515 on its area / perimeter
                correlation, low, high = "radziemska_lewandowski_hot_side_down", 1e4, 1e9
                nusselt = 0.52 * rayleigh ** 0.2
            if not low <= rayleigh <= high:
                warnings.append(f"Ra = {rayleigh:.3g} outside the {low:g}-{high:g} range")
            if pr_f < 0.6 and not (high > 1e10 and rayleigh > 1e7):      # the 1/3 power holds for any Pr
                warnings.append(f"Pr = {pr_f:.3g} is below the horizontal plate's 0.6: a liquid metal sheds less")
        else:
            correlation = "churchill_chu_horizontal_cylinder"
            nusselt = _churchill_chu(rayleigh, pr_f, 0.60, 0.559)
        low = {"vertical_plate": 0.1, "horizontal_cylinder": 1e-5}.get(geometry, 0.0)
        if 0 < rayleigh < low:                       # where Churchill and Chu's data start
            warnings.append(f"Ra = {rayleigh:.3g} is below the correlation's {low:g}: the warm layer is far thicker than the "
                            "part. characteristic_mm is in mm")
        if rayleigh > 1e12:
            warnings.append(f"Ra = {rayleigh:.3g} above the 1e12 correlation limit")
    else:
        reynolds = velocity_m_s * L / nu_f
        # a gas expands as 1/T; of a liquid given by its other properties nobody said how much: an oil and hot water 7e-4, a solvent 1.5e-3
        beta, told = props.get("beta_per_k"), True
        if beta is None:
            beta, told = 1.0 / t_film_k if gas else 7e-4 if pr_f > 20.0 or kf * pr_f / nu_f > 3.5e6 else 1.5e-3, gas
        if geometry != "duct":
            richardson = _GRAVITY * abs(beta * (t_surface_c - t_ambient_c)) * L / velocity_m_s ** 2
        if geometry == "duct":
            if length_mm is not None and length_mm < characteristic_mm:
                warnings.append(f"length_mm = {length_mm:g} is less than the bore, {characteristic_mm:g}: no duct, and the entry terms hold "
                                "from one diameter up")
            if length_mm is not None and reynolds < 2300.0 and (
                    work := 32.0 * nu_f * velocity_m_s * length_mm / 1000.0 / (L * L)) > 1e5:
                # J/kg: 1000 bar for water; for air more than the atmosphere
                warnings.append(f"pushing this through the duct takes {work:.3g} J/kg, "
                                + ("more than 1 bar, so the gas would expand on the way" if gas else f"about {work / 100.0:.3g} bar for a liquid like "
                                   "water") + ". characteristic_mm, the hydraulic diameter, is in mm")
            if reynolds < 2300.0:
                correlation, nusselt = "duct_laminar_hausen", 3.66
                if length_mm is not None:
                    gz = reynolds * pr_f * characteristic_mm / length_mm
                    nusselt += 0.0668 * gz / (1.0 + 0.04 * gz ** (2.0 / 3.0))
                else:
                    # Hausen's entry term is within the band past 0.075 Re Pr diameters; few ducts are over 1000 long
                    settled = 0.075 * reynolds * pr_f
                    (notes if 1.0 <= settled <= 1000.0 else warnings).append(
                        f"developed laminar flow assumed, the least h a duct has. It is right within {_BAND_PCT[correlation]:.0f} % past {settled:.3g} "
                        "diameters of length, and a shorter duct has more: pass length_mm"
                        + (". The fluid takes the wall's temperature at once: characteristic_mm, the hydraulic diameter, is in mm" if settled < 1.0 else ""))
            else:
                correlation = "duct_gnielinski"
                f = (0.790 * math.log(reynolds) - 1.64) ** -2
                nusselt = (f / 8.0 * (reynolds - 1000.0) * pr_f
                           / (1.0 + 12.7 * math.sqrt(f / 8.0) * (pr_f ** (2.0 / 3.0) - 1.0)))
                if length_mm is not None:
                    nusselt *= 1.0 + (characteristic_mm / length_mm) ** (2.0 / 3.0)
                if reynolds < 3000.0:
                    warnings.append(f"Re = {reynolds:.0f} is transitional: h is uncertain")
                if reynolds > 5e6 or not 0.5 <= pr_f <= 2000.0:
                    warnings.append("outside Gnielinski's Re < 5e6, 0.5 < Pr < 2000")
        elif geometry == "flat_plate":
            if reynolds < 100.0:                     # the boundary layer is as thick as the plate is long
                warnings.append(f"Re = {reynolds:.3g} is below 100, too slow or short for a boundary layer. "
                                "characteristic_mm is in mm")
            if reynolds <= 5e5:
                correlation = "flat_plate_laminar"
                nusselt = 0.664 * math.sqrt(reynolds) * pr_f ** (1.0 / 3.0)
            else:
                correlation = "flat_plate_mixed"
                nusselt = (0.037 * reynolds ** 0.8 - 871.0) * pr_f ** (1.0 / 3.0)
                if reynolds > 1e8:
                    warnings.append(f"Re = {reynolds:.3g} above the 1e8 correlation limit")
            # Incropera eq. 7.30: the laminar layer holds for any Pr from 0.6 up; 60 ends the turbulent relation
            if pr_f < 0.6 or (pr_f > 60.0 and reynolds > 5e5):
                warnings.append(f"Pr = {pr_f:.3g} outside the flat plate's range, "
                                + ("0.6 to 60 for a turbulent layer" if reynolds > 5e5 else "0.6 and up for a laminar layer"))
        else:
            correlation = "hilpert_crossflow"
            row = next((r for r in _HILPERT_ROWS if r[0] <= reynolds <= r[1]), None)
            if row is None:
                # evaluate the nearest band anyway — flagged, never silent
                row = _HILPERT_ROWS[0] if reynolds < 0.4 else _HILPERT_ROWS[-1]
                warnings.append(
                    f"Re = {reynolds:.3g} outside the Hilpert 0.4–4e5 table; "
                    "nearest band used")
            _, _, c_coef, m_exp = row
            nusselt = c_coef * reynolds ** m_exp * pr_f ** (1.0 / 3.0)
            if pr_f < 0.6:                            # Hilpert measured air: Pr 0.69-0.72
                warnings.append(f"Pr = {pr_f:.3g} below the Hilpert Pr ≥ 0.6 range")

    if richardson:                                   # Gr / Re^2
        # Nu^3 = Nu_forced^3 +- Nu_natural^3 (Incropera 9.9), with the natural Nu of the same size
        still = _GRAVITY * abs(beta * (t_surface_c - t_ambient_c)) * L ** 3 * pr_f / (nu_f * nu_f)
        still = _churchill_chu(still, pr_f, *((0.60, 0.559) if geometry == "cylinder_crossflow" else (0.825, 0.492)))
        if (shift := (still / nusselt) ** 3 / 3.0) <= _BAND_PCT[correlation] / 100.0:
            pass
        elif not told:
            unchecked = (f"buoyancy was not checked, and {velocity_m_s:g} m/s is slow: a liquid that expands by {beta:g} per K, as some do, gives "
                         f"off {still * kf / L:.3g} W/m2/K by it alone. Pass beta_per_k")
            if still >= nusselt:
                open_ = unchecked
            else:
                notes.append(unchecked)
        elif still >= nusselt:
            warnings.append(f"Gr / Re^2 = {richardson:.3g}: buoyancy drives the flow more than {velocity_m_s:g} m/s does, and this h leaves it out. "
                            f"It alone gives about {still * kf / L:.3g} W/m2/K. Compare the natural-convection geometry")
        else:
            open_ = (f"Gr / Re^2 = {richardson:.3g}: buoyancy raises or lowers this h by about {shift:.0%}, by the way it pushes, which is more "
                     f"than the correlation's own {_BAND_PCT[correlation]:.0f} %, and h leaves it out. Compare the natural-convection geometry")
    h_conv = nusselt * kf / L

    ts_k = t_surface_c + 273.15
    ta_k = t_ambient_c + 273.15
    h_rad = emissivity * _STEFAN_BOLTZMANN * (ts_k * ts_k + ta_k * ta_k) * (ts_k + ta_k)

    return {
        "geometry": geometry,
        "mode": "natural" if natural else "forced",
        "correlation": correlation,
        "h_conv_w_m2k": sig(h_conv, 4),
        "h_rad_w_m2k": sig(h_rad, 4),
        "h_total_w_m2k": sig(h_conv + h_rad, 4),
        "nusselt": sig(nusselt, 4),
        "reynolds": sig(reynolds, 2),
        "rayleigh": sig(rayleigh, 2),
        "prandtl": sig(pr_f, 4),
        "film_temp_c": round(t_film_k - 273.15, 2),
        "fidelity": "correlation",
        "band_pct": _BAND_PCT[correlation],
        "valid_range_ok": False if warnings else None if open_ else True,
        "warnings": warnings + [open_] * bool(open_) + notes,
        "escalate_to": "cht_channel_submit",
    }
