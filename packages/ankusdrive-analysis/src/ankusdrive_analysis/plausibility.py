"""Is this number physically possible? One table of bands, shared by every solver tool.

A solver cannot tell 210000 MPa from 210000 Pa: it returns a confident answer for either. Most
such answers trace back to a unit slip of 1e3 to 1e9, so each band here is the range of materials
and parts that exist, not of good practice: outside it there is a wrong unit or a misread field.

What a tool does with the message:
  distrust  return the number, with the tool's trust field false and the message among its
            warnings (``disown``). The default: a rare but real case still gets its answer.
  refuse    raise ``ValueError`` (``require``). For a value with no meaning at all, such as a
            refractive index of 0.5, or before a solve of minutes that would tell nobody anything.

A value can be wrong inside its band (copper at 3.98 W/m/K is a fair ceramic). ``far_from`` catches
those the caller gave a second opinion on: a named material, or a named fluid.
"""
from __future__ import annotations

import math

# quantity: (lowest, highest, unit, what sits at the ends, an everyday value)
BANDS = {
    "youngs_mpa": (0.01, 1.3e6, "MPa", "soft gel to diamond", "steel is 210000 MPa"),
    "shear_modulus_mpa": (0.003, 5.5e5, "MPa", "soft gel to diamond", "steel is 79300 MPa"),
    "strength_mpa": (0.01, 1e4, "MPa", "foam to past the strongest carbon fibre, 8000", "mild steel yields at 250 MPa"),
    "pressure_mpa": (0.0, 7000.0, "MPa", "none to the strength of carbon fibre", "1 bar is 0.1 MPa, 1 atm 101325 Pa"),
    "hardness_mpa": (1.0, 1.2e5, "MPa", "soft rubber to diamond", "mild steel is 1300 MPa, hardened steel 7000"),
    "fracture_toughness_mpa_sqrt_m": (0.05, 600.0, "MPa.sqrt(m)", "foam to ductile stainless", "steel is 50 MPa.sqrt(m), glass 0.8"),
    "density_kg_m3": (3.0, 23000.0, "kg/m3", "melamine foam to osmium", "steel is 7850 kg/m3"),
    "bulk_density_kg_m3": (10.0, 15000.0, "kg/m3", "foam beads to tungsten powder", "dry sand is 1600 kg/m3"),
    "fluid_density_kg_m3": (0.01, 20000.0, "kg/m3", "a thin gas to molten gold", "water is 998 kg/m3, air 1.2"),
    "viscosity_pa_s": (2e-6, 1e5, "Pa.s", "liquid helium to pitch-like melts", "water is 1.0e-3 Pa.s, air 1.8e-5"),
    "bore_mm": (0.001, 2e4, "mm", "a chromatography capillary to the largest tunnel", "a garden hose is 13 mm"),
    # water freezes at 0.96 GPa and 20 C; the strongest waterjet pumps reach 0.65
    "flow_pressure_pa": (0.0, 1e9, "Pa", "still fluid to past the strongest waterjet pump", "a water main runs at 5e5 Pa"),
    "conductivity_w_mk": (0.001, 3500.0, "W/m/K", "a vacuum panel to pure diamond", "steel is 50 W/m/K, copper 398; a heat pipe's effective value goes "
                          "past it: model that as a contact resistance"),
    "specific_heat_j_kgk": (100.0, 15000.0, "J/kg/K", "uranium to hydrogen", "steel is 480 J/kg/K, water 4180"),
    "metal_conductivity_s_m": (1e4, 1e9, "S/m", "graphite to pure metal in liquid nitrogen", "copper is 5.8e7 S/m"),
    "relative_permittivity": (1.0, 1e5, "", "vacuum to barium titanate", "it is relative to vacuum: FR4 is 4.4"),
    "refractive_index": (1.0, 5.95, "", "vacuum to lead telluride in the infrared", "window glass is 1.52"),
    "cte_per_k": (-3.5e-5, 1e-3, "1/K", "alloys that shrink to soft rubber", "steel is 1.2e-5 /K, nylon 8e-5"),
    "temperature_c": (-273.15, 4000.0, "C", "absolute zero to the melting point of hafnium carbide, the last solid to go",
                      "heat goes in as W, or W/m2 of face"),
    "film_coefficient_w_m2k": (1e-3, 3e5, "W/m2K", "a near vacuum to steam condensing in drops",
                               "still air gives 5 to 10 W/m2K, moving air 50, moving water 5000"),
    "size_mm": (1e-5, 1e7, "mm", "a 10 nm coating to 10 km of rock", "1 m is 1000 mm, 1 um 0.001"),
    "sound_speed_m_s": (20.0, 5000.0, "m/s", "bubbly water to molten metal", "air is 343 m/s, water 1480"),
    "molded_wall_mm": (0.05, 100.0, "mm", "a micro-molded film to a thick lens", "most walls are 1 to 4 mm"),
    "melt_diffusivity_mm2_s": (0.03, 10.0, "mm2/s", "foamed resin to metal-filled feedstock",
                               "a plain resin is 0.1 mm2/s, which is 1e-7 m2/s"),
    "mold_temp_c": (-60.0, 300.0, "C", "chilled brine to a mould for PEEK film", "moulds run at 20 to 120 C"),
    "injection_pressure_mpa": (0.01, 500.0, "MPa", "a pour to the strongest machine", "machines give 50 to 200 MPa"),
    "thermal_diffusivity_m2_s": (3e-8, 1e-2, "m2/s", "rubber to hot hydrogen",
                                 "steel is 1.3e-5 m2/s (13 mm2/s), plastics 1e-7, water 1.4e-7, air 2.2e-5"),
    "current_density_a_mm2": (0.0, 5000.0, "A/mm2", "none to superconducting strand",
                              "copper carries about 5 A/mm2 for long and melts within 4 ms at 5000"),
    "flux_density_t": (0.0, 101.0, "T", "none to the strongest pulsed magnet that survives, 100 T",
                       "a strong permanent magnet has 0.5 T at its face, iron saturates near 2 T"),
    "steady_flux_density_t": (0.0, 50.0, "T", "none to the strongest steady magnet, 45 T",
                              "an MRI scanner makes 1.5 to 7 T, and 100 mT is 0.1"),
    "electric_field_v_m": (0.0, 2e9, "V/m", "none to the breakdown of diamond", "air breaks down at 3e6 V/m, plastics near 2e7"),
    "relative_permeability": (0.99, 1e6, "", "a diamagnet to annealed metallic glass",
                              "it is relative to vacuum: copper is 1, steel 100 to 5000"),
    # copper's electrons collide every 25 fs: past 1 / (2 pi 25 fs) its DC conductivity is not what a wave meets
    "conductor_frequency_hz": (1e-9, 5e12, "Hz", "the Earth's slowest induction to the infrared", "mains is 50 Hz, a hob 25000"),
    "thermal_resistance_m2k_w": (1e-9, 1e4, "m2K/W", "two crystals grown together to a cryostat's blanket",
                                 "a grease joint is 1e-5 m2K/W (0.1 cm2K/W), a house wall 3"),
    "expansion_per_k": (-1e-3, 0.3, "1/K", "water near freezing to helium gas at 4 K", "water is 2.1e-4 /K, air 3.4e-3"),
    # diamond holds 1.8e6, water 4.2e6, steel at 700 C 8e6
    "heat_per_volume_j_m3k": (1.0, 1e7, "J/m3K", "a rarefied gas to more than any solid or liquid",
                              "solids and liquids hold 1e6 to 5e6, air 1200"),
}


def outside(quantity: str, value, name: str | None = None) -> str | None:
    """Why ``value`` cannot be this ``quantity`` (a key of ``BANDS``), or None if it can.
    ``name`` is the argument the caller wrote, for the message. None passes; NaN does not."""
    if value is None:
        return None
    low, high, unit, ends, everyday = BANDS[quantity]
    if low <= float(value) <= high:
        return None
    unit = unit and f" {unit}"
    return (f"{name or quantity} = {float(value):.3g}{unit} is not physical: real values run from {low:.3g} to "
            f"{high:.3g}{unit} ({ends}). Check the unit: {everyday}")


def feather(rho_kg_m3, name: str = "density_kg_m3", youngs_mpa=None) -> str | None:
    """Why a density from 3 to 10 kg/m3 is in doubt: melamine foam and aerogel have it, and so does steel's 7.85 g/cm3 (or
    7.85e-9 t/mm3) read as kg/m3. None if it is no such density, or ``youngs_mpa`` is as soft as those are."""
    if rho_kg_m3 is None or not BANDS["density_kg_m3"][0] <= float(rho_kg_m3) < 10.0 or youngs_mpa is not None and youngs_mpa <= 1.0:
        return None
    return (f"{name} = {float(rho_kg_m3):.3g} kg/m3 is " + ("in doubt: " if youngs_mpa is None else "not physical for anything this stiff: ")
            + "only melamine foam and aerogel are so light. Check the unit: steel is 7850 kg/m3, which is 7.85 g/cm3")


def require(quantity: str, value, name: str | None = None) -> None:
    """Raise ``ValueError`` with ``outside``'s message if there is one."""
    if why := outside(quantity, value, name):
        raise ValueError(why)


def positive(**values) -> None:
    """Raise ``ValueError`` for the first of these arguments that is zero, negative or not finite.
    None passes: it was not given."""
    for name, value in values.items():
        if value is not None and not 0.0 < float(value) < math.inf:
            raise ValueError(f"{name} must be > 0, not {value}")


def limit(name: str, value, smallest: float = 0.0) -> None:
    """Raise ``ValueError`` unless ``value`` can be the limit a screen holds a part to: finite, and 0 for no
    limit or at least ``smallest`` mm, under which nothing is made and it was typed in metres."""
    if not 0.0 <= float(value) < math.inf:
        raise ValueError(f"{name} must be >= 0 and finite, not {value}")
    if 0.0 < float(value) < smallest:
        raise ValueError(f"{name} = {value:g} holds nothing back, for nothing that fine is made: it is in mm (0.8, not 0.0008)")


def far_from(name: str, value, reference, source: str, unit: str = "", factor: float = 9.0,
             fix: str = "check the unit, or name the material it belongs to") -> str | None:
    """Why ``value`` contradicts ``reference``, the figure of what the caller named (``source``,
    such as "Copper"): more than ``factor`` times above or below it. None when they agree.
    9 catches a lost digit (790 kg/m3 for steel's 7850) and lets nylon half full of glass, 8.4 times as stiff, pass."""
    if value is None or not reference:
        return None
    ratio = float(value) / float(reference)
    if 1.0 / factor <= ratio <= factor:
        return None
    unit = unit and f" {unit}"
    return (f"{name} = {float(value):.3g}{unit} is {ratio:.2g} times the {float(reference):.3g}{unit} of {source}: {fix}")


def fluid(mu_pa_s, rho_kg_m3, mu_name: str = "mu_pa_s", rho_name: str = "rho_kg_m3",
          mixture: bool = False) -> list:
    """Why this viscosity and density cannot belong to one fluid: each out of its band, or a
    gas's density with a liquid's viscosity, or the reverse. An empty list if they can. A foam or a
    bubbly ``mixture`` has 50 to 300 kg/m3 and any viscosity."""
    why = [w for w in (outside("viscosity_pa_s", mu_pa_s, mu_name),
                       outside("fluid_density_kg_m3", rho_kg_m3, rho_name)) if w]
    if why:
        return why
    mu, rho = float(mu_pa_s), float(rho_kg_m3)
    if rho < (50.0 if mixture else 300.0) and mu > 2e-4:   # hot gases, liquid hydrogen (71 kg/m3) and dense CO2 stay under 1e-4
        return [f"{rho_name} = {rho:.3g} kg/m3 is a gas's density and {mu_name} = {mu:.3g} Pa.s a liquid's viscosity: "
                "only a foam has both. Check the unit: water is 998 kg/m3 (0.998 g/cm3) and 1.0e-3 Pa.s"]
    if rho > 600.0 and mu < 3e-5:                    # argon and CO2 pressed to 350 kg/m3 have 2.7e-5 Pa.s, CO2 at 600 has 4.5e-5
        return [f"{rho_name} = {rho:.3g} kg/m3 is a liquid's density and {mu_name} = {mu:.3g} Pa.s a gas's viscosity: "
                "no fluid has both. Check the unit: water is 998 kg/m3 and 1.0e-3 Pa.s, air 1.2 and 1.8e-5"]
    return []


def compressible(velocity_m_s, rho_kg_m3, sound_speed_m_s: float = 343.2) -> str | None:
    """Why an incompressible answer does not hold: a gas past Mach 0.3, where its density changes
    by 5 %. None for a liquid. Gases reach 300 kg/m3 at 200 to 300 bar. The default speed of sound is air's at 20 C."""
    mach = abs(float(velocity_m_s)) / sound_speed_m_s
    if float(rho_kg_m3) >= 300.0 or not mach > 0.3:
        return None
    return (f"Mach {mach:.2f}: the flow is compressible above Mach 0.3 and this model is incompressible, "
            "so pressure and drag are not to be relied on")


def solid(name: str, youngs_mpa, density_kg_m3, yield_mpa=None, weighs: bool = True) -> list:
    """Why one solid cannot have this modulus with this density or this yield, or an empty list. Each may be
    in its band and the pair still a unit slip: 210 for steel's 210 GPa is a fair plastic, until it weighs 7850 kg/m3.
    ``weighs`` False: the answer does not depend on the density, so one too low for the modulus is no fault of it."""
    e, rho, why = float(youngs_mpa), float(density_kg_m3), []
    # Ashby's chart: no metal or ceramic this dense is softer than 10 GPa, no plain polymer denser than PTFE's 2200. In GPa they
    # run from magnesium's 45 to boron carbide's 460, tungsten carbide's 700. Rubber packed with metal powder can be as soft and
    # dense, but few are over 40 MPa; PTFE packed with bronze, 3900 kg/m3, has 600 to 1400
    if 40 <= e < (720 if rho > 14000 else 480) and rho > 2500:
        why.append(f"{name} has a modulus of {e:.4g} MPa, which nothing as dense as {rho:.4g} kg/m3 has but a rubber or plastic "
                   "filled with metal: check for GPa given as MPa (steel is 210000 MPa, 210 GPa) and the density (steel is 7850 "
                   "kg/m3, 7.85 g/cm3)")
    # sqrt(E / rho) in km/s: metals 5, wood 6, polyethylene fibre (170 GPa, 970 kg/m3; 264 in the laboratory) 13 to 16.5, carbon fibre of
    # 590 to 965 GPa 17 to 21, diamond 18.6. Under 950 kg/m3 there are wood, foam, and tubes and sandwich panels given as a solid of the same
    # stiffness and weight: 7 of aluminium, 14 of carbon fibre along the beam. Steel, aluminium or titanium a digit short would have 15.5 to 16.5
    fastest, what = ((15.0, "wood, the stiffest solid that light, has 6, a carbon-fibre tube or sandwich panel taken as solid 14") if rho < 950 else (17.0, "polymer fibre, the stiffest solid that light, "
                     "has 13") if rho < 1700 else (21.5, "diamond has 18.6"))
    if weighs and rho > 0 and (speed := math.sqrt(1e6 * e / rho) / 1e3) > fastest:
        why.append(f"{name} has a modulus of {e:.6g} MPa at {rho:.4g} kg/m3: sound would run at {speed:.3g} km/s in it, and {what}. Check the "
                   "density (steel is 7850 kg/m3, aluminium 2700) and the modulus (steel is 210000 MPa, 210 GPa)")
    # drawn nylon fibre holds a fifth of its modulus; only rubber, under 100 MPa, holds more
    if yield_mpa is not None and yield_mpa > 100 and yield_mpa > 0.5 * e:
        why.append(f"{name} has a yield of {float(yield_mpa):.4g} MPa and a modulus of {e:.4g} MPa: no solid holds half its modulus. "
                   "Check their units: steel has 250 MPa and 210000 MPa")
    return why


def disown(out: dict, why) -> dict:
    """Mark a tool's result ``out`` as not to be relied on, for each reason in ``why`` (None is
    skipped), and return it. No field an agent could read as a yes stays true: ``gated``,
    ``valid_range_ok``, ``pass`` and ``trust.trusted`` go false wherever they are; a ``pass`` of None,
    where nobody gave a limit, stays. The reasons join
    ``trust.reasons`` if there is a trust block, else ``warnings``. A result with none of the
    three trust fields gets ``valid_range_ok``, true when there is no reason; one ``undecided`` stays None."""
    why = [w for w in why if w]
    trust = out.get("trust")
    if not isinstance(trust, dict):
        out["warnings"] = [*(out.get("warnings") or []), *why]
        if "gated" not in out:
            held = out.get("valid_range_ok", True)
            out["valid_range_ok"] = held if held is None else bool(held)
    if why:
        out.update({k: False for k in ("gated", "valid_range_ok", "pass") if k in out and (k != "pass" or out[k] is not None)})
        if isinstance(trust, dict):
            trust.update(trusted=False, reasons=[*(trust.get("reasons") or []), *why])
    return out


def undecided(out: dict, why: str | None) -> dict:
    """Mark an answer ``disown`` let stand as one the tool cannot vouch for either way, for ``why`` (None
    changes nothing): ``valid_range_ok`` goes from true to None, and the reason joins ``warnings``."""
    if why:
        out["warnings"] = [*(out.get("warnings") or []), why]
        out["valid_range_ok"] = out.get("valid_range_ok", True) and None
    return out
