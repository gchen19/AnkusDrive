"""Internal-flow hydraulics — the exact closed-form gate for the CFD family (§6).

Pure-Python, FreeCAD-free. The unambiguous oracle the kickoff
(docs/archive/SIMULATION_P2_KICKOFF.md) names for CFD: a straight circular pipe. Laminar
flow has the exact Hagen–Poiseuille pressure drop

    Δp = 128·μ·L·Q / (π·D⁴),

with its sharp D⁴ scaling (halving the bore → ~16× Δp) — a mis-scaled CFD solver
fails it immediately. This module is also a genuinely useful first-order internal-
flow screen on its own (no solver): Reynolds number + regime, friction factor
(f = 64/Re laminar; Blasius f = 0.316·Re^−0.25 for smooth turbulent), and wall
shear. The full OpenFOAM/SU2 solve (recirculation, separation, 3-D losses) rides on
the async path and is gated against this band where the physics is exact.

Units: diameter/length mm, flow L/min or velocity m/s, pressure Pa. Fluid μ,ρ from a
small built-in table or explicit values.
"""
from __future__ import annotations

import math
import re

from . import plausibility
from ._digits import sig

# (dynamic viscosity μ [Pa·s], density ρ [kg/m³]) at ~20 °C, 1 atm. Constant
# fallback used when CoolProp (the DEFAULT source, issue #100) is unavailable.
_FLUIDS = {
    "water-20c": (1.002e-3, 998.2),
    "air-20c": (1.81e-5, 1.204),
    "oil-sae30-20c": (0.29, 891.0),
    "glycerin-20c": (1.41, 1261.0),
}

# Named fluids CoolProp resolves f(T,P) for → (CoolProp name, T_K) at 1 atm. The
# others (oil/glycerin) stay table-only — CoolProp ships no model for them.
_FLUID_COOLPROP = {
    "water-20c": ("water", 293.15),
    "air-20c": ("air", 293.15),
}


def _fluid_props(fluid, mu_pa_s, rho_kg_m3):
    """Resolve (μ, ρ): CoolProp's EOS by default for the named fluid, the constant
    table when CoolProp is absent, and caller-supplied ``mu_pa_s``/``rho_kg_m3``
    always win (explicit overrides applied last)."""
    m = r = None
    # DEFAULT: CoolProp EOS, but only when the caller gave no explicit overrides
    # (an override means the caller wants its own number, not a looked-up one).
    if fluid in _FLUID_COOLPROP and mu_pa_s is None and rho_kg_m3 is None:
        try:
            from . import fluids
            cp_name, t_k = _FLUID_COOLPROP[fluid]
            fp = fluids.fluid_props(cp_name, t_k, 101325.0)
            if (fp.get("ok") and fp.get("coolprop_available")
                    and fp.get("valid_range_ok")):
                m, r = fp["viscosity"], fp["density"]
        except Exception:
            pass  # fall through to the constant table
    if (m is None or r is None) and fluid in _FLUIDS:
        m, r = _FLUIDS[fluid]
    if mu_pa_s is not None:
        m = float(mu_pa_s)
    if rho_kg_m3 is not None:
        r = float(rho_kg_m3)
    if m is None or r is None:
        raise ValueError(
            f"unknown fluid {fluid!r}; known: {sorted(_FLUIDS)} "
            "(or pass mu_pa_s + rho_kg_m3)")
    plausibility.positive(mu_pa_s=m, rho_kg_m3=r)
    return m, r


def mean_velocity(area_m2: float, velocity_m_s=None, flow_rate_lpm=None) -> float:
    """The mean speed [m/s] through an opening from whichever of the two was given. Raises
    ValueError on neither, on one that is not > 0, and on two that contradict each other."""
    plausibility.positive(velocity_m_s=velocity_m_s, flow_rate_lpm=flow_rate_lpm)
    if velocity_m_s is None and flow_rate_lpm is None:
        raise ValueError("provide flow_rate_lpm or velocity_m_s")
    if flow_rate_lpm is None:
        return float(velocity_m_s)
    v = float(flow_rate_lpm) / 6e4 / area_m2          # L/min -> m3/s
    if velocity_m_s is not None and abs(v / float(velocity_m_s) - 1.0) > 0.01:
        raise ValueError(f"flow_rate_lpm = {flow_rate_lpm:.4g} is {v:.3g} m/s in this opening and velocity_m_s = "
                         f"{velocity_m_s:.4g}: give one of them")
    return v


# Speed of sound at 20 C [m/s] (steam: 100 C) of the gases a caller may name in ``fluid``.
_SOUND = {"hydrogen": 1310.0, "helium": 1008.0, "methane": 446.0, "natural gas": 430.0, "steam": 473.0,
          "ammonia": 430.0, "nitrogen": 349.0, "oxygen": 326.0, "propane": 250.0, "co2": 267.0,
          "carbon dioxide": 267.0, "argon": 319.0, "r134a": 160.0, "sf6": 134.0}

# How callers spell the fluids of the table: "water", "hot water", "Water 80 C", "glycerol".
_SPELLED = (("water-20c", r"((hot|cold|warm|tap|fresh|sea|salt|cooling|chilled|drinking)[ _-]?)?water([ _-]*\d+ *(deg)? *[ck]?)?"),
            ("glycerin-20c", r"glycer(in|ine|ol)([ _-]*\d+ *(deg)? *[ck]?)?"))


def _is_gas(mu: float, rho: float) -> bool:
    """A gas, up to 300 kg/m3 if it is as thin as one."""
    return 0.0 < rho < 50.0 or 50.0 <= rho < 300.0 and mu < 5e-5


_PRESSURE_PA = {"pa": 1.0, "hpa": 100.0, "mbar": 100.0, "kpa": 1e3, "torr": 133.3, "mmhg": 133.3, "mtorr": 0.1333, "bar": 1e5, "atm": 101325.0, "psi": 6895.0}
_HEIGHT_KM = {"km": 1.0, "m": 1e-3, "ft": 3.048e-4}
_SAID_STATE = re.compile(r"(\d+(?:\.\d+)?(?:e[+-]?\d+)?) *(?:(" + "|".join(_PRESSURE_PA) + ")a?|(" + "|".join(_HEIGHT_KM) + r"))\b")


def _is_thin_gas(spelled: str, mu: float, rho: float) -> bool:
    """Does the caller's own ``fluid`` say near vacuum ("air at 1 mbar", "air 40 km", "nitrogen, vacuum"), and is this
    such a gas? P / rho = R T / M runs from 1.7e4 J/kg (SF6 at 20 C) to 1e7 (hydrogen at 2400 K); air at 1 atm typed
    in g/cm3 has 8e7. What the thinness does to the flow, :func:`_gas_doubts` judges."""
    if not (1e-6 <= rho < 0.01 and mu < 1e-4):
        return False
    states = _SAID_STATE.findall(re.sub(r"(?<=\d),(?=\d{3}\b)", "", spelled))       # 130,000 ft
    if not states:
        return bool(re.search(r"vacuum|altitude|stratosph", spelled))
    pressures = [float(n) * _PRESSURE_PA[p] if p else 101325.0 * math.exp(-float(n) * _HEIGHT_KM[h] / 7.0) for n, p, h in states]
    return any(3e3 < p / rho < 1e7 for p in pressures)


def fluid_doubts(fluid, mu_pa_s, rho_kg_m3) -> list:
    """Why this viscosity and density are not to be believed: no fluid has them, or they
    contradict the fluid the caller named. An unnamed one is judged against water when its density
    is water's within 1 %, water by name within 10 % (0 to 150 C, and brine). A liquid's viscosity
    moves up to 100 times between 0 and 100 C (glycerin's does) and a dissolved polymer moves it
    more, which is what naming it is for."""
    default = fluid in ("water-20c", "air-20c")       # what an agent leaves in place beside its own numbers
    spelled = str(fluid).strip().lower()
    name = "water-20c" if default else fluid if fluid in _FLUIDS else next(
        (known for known, spelling in _SPELLED if re.fullmatch(spelling, spelled)), None)
    if name is None and _is_thin_gas(spelled, mu_pa_s, rho_kg_m3):
        return []
    why = plausibility.fluid(mu_pa_s, rho_kg_m3, mixture=name is None)
    if why and 1e-6 <= rho_kg_m3 < 0.01:
        why[-1] += ". If it is a gas near vacuum, say so in `fluid`: \"air at 1 mbar\""
    if why or name is None:
        return why
    mu, rho = _FLUIDS[name]
    if name != "water-20c" and (doubt := plausibility.far_from("rho_kg_m3", rho_kg_m3, rho, name, "kg/m3", factor=1.5)):
        return [doubt]
    if abs(rho_kg_m3 / rho - 1.0) > (0.01 if default else 0.1 if name == "water-20c" else 0.2):
        return []
    doubt = plausibility.far_from("mu_pa_s", mu_pa_s, mu, name, "Pa.s", factor=100.0)
    return [f"{doubt}, by any other `fluid` name with both mu_pa_s and rho_kg_m3"] if doubt else []


def sound_speed(fluid, mu_pa_s: float) -> float:
    """Speed of sound [m/s] of a gas: the named one's, else air's at the temperature where air has
    this viscosity (Sutherland), which holds for hot and for thin air alike."""
    from . import fluids
    named = f"{fluid} {fluids._canonical(fluid)}".lower().replace("-", " ").replace("_", " ")   # "H2" is hydrogen
    for gas, c in _SOUND.items():
        if gas in named:
            return c
    low, high = 60.0, 4000.0
    for _ in range(40):
        t = 0.5 * (low + high)
        thin = 1.716e-5 * (t / 273.15) ** 1.5 * 383.55 / (t + 110.4) < mu_pa_s
        low, high = (t, high) if thin else (low, t)
    return 20.05 * math.sqrt(low)


def _gas_doubts(velocity_m_s, mu, rho, fluid, size_m, slip_gain) -> list:
    """Compressibility, and slip at the wall: with a mean free path l the answer is off by
    ``slip_gain`` l / size (8 for the flow through a bore, 2.5 for the drag of a ball), judged at 5 %."""
    if not _is_gas(mu, rho):
        return []
    c = sound_speed(fluid, mu)
    why = []
    if fast := plausibility.compressible(velocity_m_s, rho, c):
        known = fluid == "air-20c" and abs(c - 343.2) < 5.0
        why.append(fast if known else f"{fast} (sound at {c:.0f} m/s: name the gas in `fluid` if it is not air)")
    free = 1.48 * mu / (rho * c)                      # kinetic theory: sqrt(pi gamma / 2) nu / c
    if slip_gain * free > 0.05 * size_m:
        why.append(f"a gas with a mean free path of {free * 1e6:.2g} um slips at the wall of a passage or body of "
                   f"{size_m * 1e6:.3g} um: continuum flow is off by {100 * slip_gain * free / size_m:.0f} %. Check the "
                   "unit: sizes are in mm")
    return why


def pipe_doubts(bore_mm: float, velocity_m_s: float, mu: float, rho: float, fluid="",
                pressure_drop_pa: float | None = None, name: str = "diameter_mm", length_mm: float | None = None) -> list:
    """Why an incompressible, continuum answer for a passage of this bore and mean speed does not
    hold, for the closed form and the solvers alike; with ``length_mm``, also why developed flow
    does not. An empty list if it does."""
    why = fluid_doubts(fluid, mu, rho)
    # what a hundredth of a degree across the bore drives, g beta dT D^2 / (125 nu), with water's beta of 2e-4
    draught = min(1e-4, 2e-5 * (bore_mm / 1000.0) ** 2 * rho / (125.0 * mu))
    if velocity_m_s < draught:
        why.append(f"a mean speed of {velocity_m_s:.2g} m/s is slower than the draughts a hundredth of a degree sets up in "
                   f"{name} = {bore_mm:.3g}: they are the flow, not this. Check the unit: velocity_m_s is in m/s, "
                   "flow_rate_lpm in L/min (1 m3/s is 60000)")
    if length_mm is not None:
        re = rho * velocity_m_s * bore_mm / 1000.0 / mu
        if length_mm < bore_mm:
            why.append(f"length_mm = {length_mm:.4g} is less than diameter_mm = {bore_mm:.4g}: that is an orifice, where "
                       "entry and exit losses are everything and this friction law nothing. Are the two exchanged?")
        elif re < 2300.0 and length_mm < 0.02 * re * bore_mm:   # 1.25 velocity heads of entry loss = the friction
            why.append(f"the flow never develops: at Re = {re:.0f} that takes {0.05 * re:.0f} bores and the pipe is "
                       f"{length_mm / bore_mm:.3g} long. Fed from a tank it loses over twice this; the figure holds only for "
                       "a stretch of a longer pipe")
    if size := plausibility.outside("bore_mm", bore_mm, name):
        why.append(size)
    why += _gas_doubts(velocity_m_s, mu, rho, fluid, bore_mm / 1000.0, 8.0)
    drop = abs(pressure_drop_pa or 0.0)
    if _is_gas(mu, rho):
        absolute = rho * sound_speed(fluid, mu) ** 2 / 1.4
        if drop > 0.1 * absolute:                     # Crane TP-410
            why.append(f"the gas loses {drop:.3g} Pa, over a tenth of its absolute pressure of about {absolute:.3g} Pa: "
                       "it expands and speeds up on the way, so the flow is compressible and this drop too small")
    elif far := plausibility.outside("flow_pressure_pa", drop + 0.5 * rho * velocity_m_s ** 2,
                                     f"the pressure that drives {velocity_m_s:.3g} m/s through {name} = {bore_mm:.3g}"):
        why.append(far)
    return why


def fast_liquid(bore_mm: float, velocity_m_s: float, rho: float) -> str | None:
    """Why nobody can say whether this speed of a liquid in a pipe was meant. A fire monitor's barrel reaches 45 m/s;
    a cutting jet makes up to 900, in a bore of 0.1 to 1 mm."""
    if rho < 300.0 or bore_mm < 2.0 or not velocity_m_s > 50.0:
        return None
    return (f"{velocity_m_s:.3g} m/s is the speed of a liquid in a jet's nozzle, not in a bore of {bore_mm:.3g} mm: its velocity head is "
            f"{0.5 * rho * velocity_m_s ** 2 / 1e5:.3g} bar, and pipes carry 1 to 5 m/s. Check the unit: velocity_m_s is in m/s, not cm/s or "
            "mm/s, flow_rate_lpm in L/min, the bore in mm")


def body_doubts(size_mm: float, velocity_m_s: float, mu: float, rho: float, fluid="") -> list:
    """Why an incompressible, continuum, single-phase answer for the drag of a body of this size
    does not hold. An empty list if it does."""
    why = fluid_doubts(fluid, mu, rho) + _gas_doubts(velocity_m_s, mu, rho, fluid, size_mm / 1000.0, 2.5)
    if rho >= 300.0 and size_mm < 1e-6:
        why.append(f"a body {size_mm * 1e6:.2g} nm across is no larger than a molecule of the liquid, which is no continuum to it. "
                   "Check the unit: sizes are in mm")
    if rho >= 300.0 and velocity_m_s > 50.0:          # the fastest torpedoes make 40 m/s, deep down
        why.append(f"{velocity_m_s:.3g} m/s in a liquid cavitates: its velocity head is {0.5 * rho * velocity_m_s ** 2 / 1e5:.3g} "
                   "bar, so the flow tears off the body unless the ambient pressure is higher. Check velocity_m_s, or use a "
                   "cavitating-flow model")
    return why


def oracle_doubt(ratio, name: str, band: float, remedy: str) -> str | None:
    """Why a solve that misses the law it is checked against by more than ``band`` is not to be
    relied on. None if it does not, or there is no ``ratio``."""
    if ratio is None or abs(ratio - 1.0) <= band:
        return None
    return f"{name} = {ratio:.3g}, and this case should give 1 within {100 * band:.0f} %: {remedy}"


def reference_doubts(frontal_m2: float, projected_m2: float, length_m: float, size_m) -> list:
    """Why a caller's reference area or length cannot belong to a body whose bounding box is
    ``size_m`` (three sides): they set Cd and the Reynolds number the gate reads. A planform or a
    wetted area, a chord or a hydraulic diameter all pass."""
    a, b, c = sorted(size_m)
    why = []
    if not 0.02 * projected_m2 <= frontal_m2 <= 10.0 * b * c:
        why.append(f"frontal_area_mm2 = {frontal_m2 * 1e6:.3g} mm2 is not this body's: its silhouette is "
                   f"{projected_m2 * 1e6:.3g} mm2. Check the unit, or leave it out to have it measured")
    if not 0.1 * a <= length_m <= 10.0 * c:
        why.append(f"reference_length_mm = {length_m * 1e3:.3g} mm is not this body's: its sides run from {a * 1e3:.3g} to "
                   f"{c * 1e3:.3g} mm, and Re is read on it. Check the unit, or leave it out for the longest side")
    return why


def _tiny(name: str, size_mm: float) -> list:
    """[a note] on a size that is real for a capillary or a droplet and a slip for anything else."""
    if not 0.0 < size_mm < 0.1:
        return []
    return [f"{name} = {size_mm:.3g} mm is {size_mm * 1000:.3g} um, a capillary's or a droplet's size: if metres were "
            f"meant, pass {size_mm * 1000:.3g}"]


def _judged(out: dict, why) -> dict:
    """``out`` with its ``valid_range_ok``; a disowned answer is not 'exact', nor is Stokes' law valid for it."""
    plausibility.disown(out, why)
    if not out["valid_range_ok"]:
        if out.get("fidelity") == "exact":
            out["fidelity"] = "correlation"
        if "stokes_valid" in out:
            out["stokes_valid"] = False
    return out


def colebrook_friction_factor(reynolds: float, relative_roughness: float = 0.0) -> float:
    """Darcy friction factor from the Colebrook–White equation,
    1/√f = −2·log₁₀(ε/(3.7·D) + 2.51/(Re·√f)), solved by fixed-point iteration
    (converges in a handful of steps for any turbulent Re). The standard Moody-chart
    correlation (±10 % literature band): smooth pipes track Blasius within ~2 % below
    Re≈10⁵, and the fully-rough limit f = (2·log₁₀(3.7/(ε/D)))⁻² is recovered as
    Re → ∞. Valid for turbulent flow (Re ≳ 4000). Raises ValueError otherwise."""
    if reynolds < 4000:
        raise ValueError("Colebrook is a turbulent correlation — needs Re >= 4000")
    if relative_roughness < 0:
        raise ValueError("relative_roughness must be >= 0")
    f = 0.02
    for _ in range(60):
        f = (-2.0 * math.log10(relative_roughness / 3.7
                               + 2.51 / (reynolds * math.sqrt(f)))) ** -2
    return f


def pipe_pressure_drop(
    diameter_mm: float,
    length_mm: float,
    flow_rate_lpm: float | None = None,
    velocity_m_s: float | None = None,
    fluid: str = "water-20c",
    mu_pa_s=None,
    rho_kg_m3=None,
    roughness_mm: float = 0.0,
) -> dict:
    """Steady incompressible pressure drop in a straight circular pipe.

    Give the flow as ``flow_rate_lpm`` (L/min) or ``velocity_m_s``. Re = ρ·V·D/μ sets
    the regime: laminar (Re<2300) uses f = 64/Re — which makes the Darcy drop
    f·(L/D)·(ρV²/2) identical to Hagen–Poiseuille Δp = 128·μ·L·Q/(π·D⁴); turbulent
    (Re>4000) uses the smooth-pipe Blasius f = 0.316·Re^−0.25 up to Re = 1e5, and
    Colebrook–White above it or when a wall ``roughness_mm`` is given; the transitional
    band returns the laminar f and, as ``pressure_drop_turbulent_pa``, the turbulent bound.
    ``valid_range_ok`` is false, with the reason in ``warnings``, where neither holds: the
    transitional band, a gas whose drop or speed makes it compressible, a pipe too short for
    developed flow, or an input no pipe or fluid has; None for a liquid past 50 m/s
    in a bore of 2 mm or more.

    Fidelity contract: laminar is exact; the turbulent branch is a correlation
    (fidelity='correlation', band_pct=10 — the Moody-chart scatter). Escalate to
    the OpenFOAM ``cfd_internal_flow_submit`` solve (turbulence='kOmegaSST' past
    Re≈4000).

    Returns {reynolds, regime ('laminar'|'transitional'|'turbulent'), velocity_m_s,
    flow_rate_m3_s, friction_factor, colebrook_friction_factor, relative_roughness,
    pressure_drop_pa, pressure_drop_turbulent_pa, valid_range_ok, warnings, wall_shear_pa,
    hagen_poiseuille_pa (the exact laminar reference, always reported), laminar, fidelity, band_pct, escalate_to}.
    Raises ValueError on non-positive geometry, negative roughness, or no flow."""
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    plausibility.positive(diameter_mm=diameter_mm, length_mm=length_mm, roughness_mm=roughness_mm or None)
    D = diameter_mm / 1000.0
    L = length_mm / 1000.0
    rel_rough = (roughness_mm / 1000.0) / D
    area = math.pi * D * D / 4.0

    V = mean_velocity(area, velocity_m_s, flow_rate_lpm)
    Q = V * area

    Re = rho * V * D / mu
    f_colebrook = None
    if Re < 2300:
        regime, f = "laminar", 64.0 / Re
        fidelity, band = "exact", None
    elif Re < 4000:
        regime, f = "transitional", (64.0 / Re)       # screen with laminar f
        fidelity, band = "correlation", None          # indeterminate regime
    else:
        regime = "turbulent"
        f_colebrook = colebrook_friction_factor(Re, rel_rough)
        # Blasius reads 31% low at Re = 1e7
        f = f_colebrook if roughness_mm > 0 or Re > 1e5 else 0.316 * Re ** -0.25
        fidelity, band = "correlation", 10.0

    dp = f * (L / D) * (rho * V * V / 2.0)
    tau_w = dp * D / (4.0 * L)                         # τ_w = Δp·D/(4L)
    dp_hp = 128.0 * mu * L * Q / (math.pi * D ** 4)    # exact laminar reference
    dp_turbulent = None
    if regime == "transitional":                       # Colebrook starts at 4000
        f_turbulent = max(0.316 * Re ** -0.25,
                          colebrook_friction_factor(4000.0, rel_rough) if rel_rough else 0.0)
        dp_turbulent = f_turbulent * (L / D) * (rho * V * V / 2.0)
    why = pipe_doubts(diameter_mm, V, mu, rho, fluid, dp, length_mm=length_mm)
    if regime == "transitional":
        why.append(
            f"Re = {Re:.0f} is transitional: the drop lies between {dp:.4g} Pa (laminar) and "
            f"{dp_turbulent:.4g} Pa (turbulent); design for the larger")
    if rel_rough > 0.05:                              # the Moody chart's last curve
        why.append(f"roughness_mm = {roughness_mm:.3g} is {rel_rough:.2g} of the bore and the friction law ends at 0.05. "
                   "Check the unit: commercial steel is 0.045 mm")
    if Re > 1e8:
        why.append(f"Re = {Re:.3g} is past the 1e8 where the friction law ends: check the units")

    entry = (1.25 if regime == "laminar" else 0.5) * rho * V * V / 2.0   # from a tank through a square edge
    short = entry > (0.25 if regime == "laminar" else 1.0) * dp
    return plausibility.undecided(_judged({
        "reynolds": sig(Re, 3),
        "regime": regime,
        "velocity_m_s": sig(V, 6),
        "flow_rate_m3_s": sig(Q, 10),
        "friction_factor": sig(f, 6),
        "colebrook_friction_factor": sig(f_colebrook, 6),
        "relative_roughness": sig(rel_rough, 8),
        "pressure_drop_pa": sig(dp, 4),
        "pressure_drop_turbulent_pa": sig(dp_turbulent, 4),
        "warnings": _tiny("diameter_mm", diameter_mm) + (
            [f"a short pipe: fed from a tank it loses about {entry:.3g} Pa more at the entry"] if short else []),
        "wall_shear_pa": sig(tau_w, 5),
        "hagen_poiseuille_pa": sig(dp_hp, 4),
        "laminar": regime == "laminar",
        "fidelity": fidelity,
        "band_pct": band,
        "escalate_to": "cfd_internal_flow_submit",
    }, why), fast_liquid(diameter_mm, V, rho))


def stokes_sphere_drag(
    diameter_mm: float,
    velocity_m_s: float,
    fluid: str = "water-20c",
    mu_pa_s=None,
    rho_kg_m3=None,
) -> dict:
    """Creeping-flow (Stokes) drag on a sphere — the exact external-flow oracle for the
    CFD family at Re ≪ 1.

    The Stokes drag force is F = 3·π·μ·U·D = 6·π·μ·U·R (exact as Re→0), giving the drag
    coefficient Cd = F/(½·ρ·U²·A) = **24/Re** on the frontal area A = π·R². The form is
    only valid for creeping flow (``stokes_valid`` flags Re < 1 in a fluid the answer holds for; by Re ≈ 1 the true Cd
    already runs ~10 % above 24/Re). Re = ρ·U·D/μ.

    Diameter mm, velocity m/s; fluid μ,ρ from a name or explicit ``mu_pa_s``+``rho_kg_m3``.
    Returns {reynolds, cd, cd_stokes (=24/Re), drag_force_n, frontal_area_m2,
    velocity_m_s, stokes_valid, valid_range_ok, warnings}. Raises ValueError on non-positive geometry/velocity."""
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    plausibility.positive(diameter_mm=diameter_mm, velocity_m_s=velocity_m_s)
    D = diameter_mm / 1000.0
    R = D / 2.0
    U = float(velocity_m_s)
    Re = rho * U * D / mu
    drag = 6.0 * math.pi * mu * U * R                 # = 3·π·μ·U·D, exact Stokes
    area = math.pi * R * R
    cd = drag / (0.5 * rho * U * U * area)            # identically 24/Re
    return _judged({
        "reynolds": sig(Re, 6),
        "cd": sig(cd, 6),
        "cd_stokes": sig(24.0 / Re, 6),
        "drag_force_n": drag,
        "frontal_area_m2": area,
        "velocity_m_s": U,
        "stokes_valid": Re < 1.0,
        "warnings": _tiny("diameter_mm", diameter_mm),
    }, body_doubts(diameter_mm, U, mu, rho, fluid) + (
        [] if Re < 1.0 else [f"Re = {Re:.3g} is past creeping flow (Re < 1): use sphere_drag"]))


def sphere_drag(
    diameter_mm: float,
    velocity_m_s: float,
    fluid: str = "air-20c",
    mu_pa_s=None,
    rho_kg_m3=None,
) -> dict:
    """Drag on a smooth sphere over the whole standard drag curve — the BANDED oracle
    the geometry-bridge wind tunnel (``cfd_external_flow_submit(body=…)``) is gated
    against on its canonical shape.

    Clift–Gauvin (1971), the standard smooth-sphere correlation for Re < 2·10⁵:

        Cd = 24/Re·(1 + 0.15·Re^0.687) + 0.42/(1 + 4.25·10⁴·Re^−1.16)

    It collapses to the EXACT Stokes limit Cd = 24/Re as Re → 0 (``stokes_sphere_drag``
    is that exact form; the two differ by ~3 % at Re = 0.1 and 0.6 % at Re = 0.01,
    which is the physical inertial correction, not a fitting error) and carries the
    Newton-regime plateau Cd ≈ 0.44 through Re ≈ 10⁵. It does NOT model the drag crisis
    (the laminar→turbulent separation drop to Cd ≈ 0.1 near Re ≈ 3·10⁵): past Re = 2·10⁵
    ``valid_range_ok`` is False and the reason lands in ``warnings``. Frontal area is
    π·R², Re = ρ·U·D/μ.

    Fidelity contract: fidelity='correlation', band_pct=10 (the literature scatter of
    the drag curve itself) — gates against this must stay banded, never exact. Below
    Re = 0.1 the Stokes form is exact and ``fidelity`` reports 'exact' with no band.

    Diameter mm, velocity m/s; fluid μ,ρ from a name or explicit ``mu_pa_s``+``rho_kg_m3``.
    Returns {reynolds, cd, cd_stokes, drag_force_n, frontal_area_m2, dynamic_pressure_pa,
    velocity_m_s, regime, stokes_valid, fidelity, band_pct, valid_range_ok, warnings,
    escalate_to}. Raises ValueError on non-positive geometry/velocity."""
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    plausibility.positive(diameter_mm=diameter_mm, velocity_m_s=velocity_m_s)
    D = diameter_mm / 1000.0
    U = float(velocity_m_s)
    Re = rho * U * D / mu

    cd = (24.0 / Re) * (1.0 + 0.15 * Re ** 0.687) \
        + 0.42 / (1.0 + 4.25e4 * Re ** -1.16)
    why = []
    if Re > 2e5:
        why.append(
            f"Re = {Re:.3g} is past the 2e5 envelope — the drag crisis (separation "
            "goes turbulent, Cd drops toward ~0.1) is NOT modelled by Clift-Gauvin")
    if Re < 0.1:
        regime, fidelity, band = "stokes", "exact", None
    elif Re < 1000:
        regime, fidelity, band = "intermediate", "correlation", 10.0
    else:
        regime, fidelity, band = "newton", "correlation", 10.0

    area = math.pi * (D / 2.0) ** 2
    q = 0.5 * rho * U * U
    return _judged({
        "reynolds": sig(Re, 6),
        "cd": sig(cd, 6),
        "cd_stokes": sig(24.0 / Re, 6),
        "drag_force_n": cd * q * area,
        "frontal_area_m2": area,
        "dynamic_pressure_pa": sig(q, 6),
        "velocity_m_s": U,
        "regime": regime,
        "stokes_valid": Re < 1.0,
        "fidelity": fidelity,
        "band_pct": band,
        "warnings": _tiny("diameter_mm", diameter_mm),
        "escalate_to": "cfd_external_flow_submit",
    }, why + body_doubts(diameter_mm, U, mu, rho, fluid))


def cylinder_crossflow_drag(
    diameter_mm: float,
    velocity_m_s: float,
    length_mm: float | None = None,
    fluid: str = "air-20c",
    mu_pa_s=None,
    rho_kg_m3=None,
) -> dict:
    """Drag on a circular cylinder in crossflow (axis ⟂ flow) — the wind tunnel's
    SECOND canonical shape family, so the geometry bridge is gated on more than one
    body type.

    Sucker–Brauer (1975), the standard 2-D infinite-cylinder correlation for
    Re < 2·10⁵:

        Cd = 1.18 + 6.8/Re^0.89 + 1.96/√Re − 4·10⁻⁴·Re/(1 + 3.64·10⁻⁷·Re²)

    It tracks the measured curve across six decades (Cd ≈ 10 at Re = 1, 1.45 at
    Re = 100, 1.2 at Re = 10⁵). Like the sphere it stops at the drag crisis — past
    Re = 2·10⁵ ``valid_range_ok`` is False. Frontal area is D·L (``length_mm``, default
    1 m — i.e. drag per unit span); the correlation is the INFINITE-cylinder value, so a
    short cylinder's real Cd is lower (finite-span end relief, ~0.6–0.9× for L/D < 10) —
    reported in ``warnings``, never silently applied.

    Fidelity contract: fidelity='correlation', band_pct=15 — wider than the sphere's
    because the cylinder wake is unsteady (vortex shedding) over most of the range and
    the published curves scatter accordingly.

    Returns {reynolds, cd, drag_force_n, drag_per_length_n_m, frontal_area_m2,
    dynamic_pressure_pa, velocity_m_s, length_over_diameter, fidelity, band_pct,
    valid_range_ok, warnings, escalate_to}. Raises ValueError on non-positive
    geometry/velocity."""
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    plausibility.positive(diameter_mm=diameter_mm, velocity_m_s=velocity_m_s, length_mm=length_mm)
    D = diameter_mm / 1000.0
    L = length_mm / 1000.0 if length_mm is not None else 1.0
    U = float(velocity_m_s)
    Re = rho * U * D / mu

    cd = (1.18 + 6.8 / Re ** 0.89 + 1.96 / math.sqrt(Re)
          - 4.0e-4 * Re / (1.0 + 3.64e-7 * Re * Re))
    why = []
    if Re > 2e5:
        why.append(
            f"Re = {Re:.3g} is past the 2e5 envelope — the drag crisis is NOT "
            "modelled by Sucker-Brauer")
    if Re < 1e-4:
        why.append(f"Re = {Re:.3g} is below the 1e-4 where Sucker-Brauer starts. Check the units of diameter_mm and velocity_m_s")
    l_over_d = L / D
    if l_over_d < 10.0:
        why.append(
            f"L/D = {l_over_d:.2g} < 10 — this is the INFINITE-cylinder Cd; a short "
            "cylinder sheds less drag (end relief, ~0.6-0.9x) and no correction is "
            "applied here")

    area = D * L
    q = 0.5 * rho * U * U
    return _judged({
        "reynolds": sig(Re, 6),
        "cd": sig(cd, 6),
        "drag_force_n": cd * q * area,
        "drag_per_length_n_m": cd * q * D,
        "frontal_area_m2": area,
        "dynamic_pressure_pa": sig(q, 6),
        "velocity_m_s": U,
        "length_over_diameter": sig(l_over_d, 4),
        "fidelity": "correlation",
        "band_pct": 15.0,
        "warnings": _tiny("diameter_mm", diameter_mm),
        "escalate_to": "cfd_external_flow_submit",
    }, why + body_doubts(diameter_mm, U, mu, rho, fluid))


# Drag coefficients of bluff/streamlined shapes on the shape's FRONTAL area, standard textbook values (Hoerner
# "Fluid-Dynamic Drag"; White "Fluid Mechanics" Table 7.3, "three-dimensional bodies at Re >= 1e4"), and the Reynolds
# numbers, on the square root of that area, each one holds for. Where the flow leaves at an edge the coefficient does not
# move with Re, so there is no upper end; a dome may lose its laminar separation as a sphere does. Sphere and cylinder are
# deliberately absent: they have their Re-resolved correlations above.
_BLUFF_CD = {
    "cube_face_on": (1.05, 1e4, math.inf),          # cube, face normal to flow
    "cube_edge_on": (0.80, 1e4, math.inf),          # cube rotated 45 deg about the vertical
    "flat_plate_normal": (1.17, 1e4, math.inf),     # square flat plate, face normal to flow
    "disk_normal": (1.17, 1e4, math.inf),           # circular disk, face normal to flow
    "hemisphere_open_front": (1.42, 1e4, math.inf),   # hollow, open side facing the flow (a cup, a parachute)
    "hemisphere_open_back": (0.38, 1e4, 1e6),       # hollow, dome facing the flow, open side downstream
    "hemisphere_closed": (0.42, 1e4, 1e6),          # solid, dome facing the flow
    "cone_60deg": (0.50, 1e4, math.inf),            # 60 deg apex cone, point upstream
    # 4:1 streamlined body whose layer turns turbulent: Hoerner's Cf (3 l/d + 4.5 (d/l)^0.5 + 21 (d/l)^2), with the friction of
    # a plate that has its transition at 5e5, stays within 21 % of 0.04 over this range. A laminar one separates: 0.25
    "streamlined_body": (0.04, 2e5, 1e7),
    # section at zero incidence: cd 0.006 on the chord at a chord Re of 3e6 to 9e6 (Abbott & von Doenhoff), over 12 % thickness
    "airfoil_symmetric": (0.045, 1e6, 2e7),
    # a contemporary passenger car. 40 CFR 1037.530 wants Re over 1e6 on a vehicle's width in the tunnel: 8e5 on 2.2 m2
    "car_modern": (0.30, 8e5, 2e7),
}


def bluff_body_drag(
    shape: str,
    frontal_area_mm2: float | None = None,
    velocity_m_s: float | None = None,
    fluid: str = "air-20c",
    cd: float | None = None,
    mu_pa_s=None,
    rho_kg_m3=None,
) -> dict:
    """Drag from a tabulated shape Cd on a frontal area — the coarsest external-flow
    screen, for shapes whose Cd is essentially Re-independent over the range tabulated with it.

    F = Cd·½·ρ·U²·A on the FRONTAL (projected) area. ``shape`` selects a standard
    textbook coefficient (``shape='list'`` returns the table); ``cd`` overrides it with
    a measured/known value, in which case ``shape`` is only a label. Sphere and cylinder
    are NOT in the table — use ``sphere_drag`` / ``cylinder_crossflow_drag``, which
    resolve Re instead of assuming the plateau.

    Fidelity contract: fidelity='correlation', band_pct=20 — a table lookup is the
    weakest tier in the CFD family, valid only for a shape that genuinely matches the
    tabulated one and at the Reynolds numbers its Cd was measured at: from 10⁴ up for the
    edged bodies, 10⁴–10⁶ for the domes, 8·10⁵–2·10⁷ for a car. Escalate to the solve for anything else.

    Returns {shape, cd, cd_source ('table'|'override'), drag_force_n, frontal_area_m2,
    dynamic_pressure_pa, velocity_m_s, reynolds (on the square root of the frontal area),
    fidelity, band_pct, valid_range_ok, warnings, escalate_to} — or, for
    ``shape='list'``, {shapes: {name: cd}}. Raises ValueError on an unknown shape (the
    message names the known ones) or a missing/non-positive area or velocity."""
    if shape == "list":
        return {"shapes": {name: row[0] for name, row in sorted(_BLUFF_CD.items())}}
    if frontal_area_mm2 is None or velocity_m_s is None:
        raise ValueError("frontal_area_mm2 and velocity_m_s are required "
                         "(shape='list' returns the Cd table instead)")
    if cd is None:
        if shape not in _BLUFF_CD:
            raise ValueError(
                f"unknown shape {shape!r}; known: {sorted(_BLUFF_CD)} "
                "(or pass an explicit cd; use sphere_drag/cylinder_crossflow_drag "
                "for spheres and cylinders)")
        (cd_value, lowest, highest), source = _BLUFF_CD[shape], "table"
    else:
        cd_value, source = float(cd), "override"
    plausibility.positive(cd=cd, frontal_area_mm2=frontal_area_mm2, velocity_m_s=velocity_m_s)
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    area = float(frontal_area_mm2) / 1e6
    U = float(velocity_m_s)
    q = 0.5 * rho * U * U
    Re = rho * U * math.sqrt(area) / mu
    why = body_doubts(1000.0 * math.sqrt(area), U, mu, rho, fluid)
    if source == "table" and not lowest <= Re <= highest:
        why.append(
            f"Re = {Re:.3g} is outside the range the Cd of {shape!r} was measured in, {lowest:.0e} "
            + (f"to {highest:.0e}" if highest < math.inf else "and up")
            + (": at low Re the real Cd is far higher (about 24/Re below Re = 1)"
               if Re < 1e4 else ". If you know its cd there, pass it"))
    if source == "override" and cd_value > 5.0 and Re > 1e3:
        why.append(f"cd = {cd_value:.3g}: the largest measured on any shape at this Re is about 2.3. Is it in counts "
                   "(1 count is 0.0001)?")
    elif source == "override" and cd_value < 1e-3:    # less than the friction of a flat plate at Re 1e9, 1.5e-3
        why.append(f"cd = {cd_value:.3g} is less than the friction of a bare plate: the best streamlined bodies have 0.04 on "
                   "their frontal area. Is it in another unit?")
    elif source == "override" and cd_value < 10.0 / Re:   # no flow is less than creeping flow's
        why.append(f"cd = {cd_value:.3g} at Re = {Re:.3g} is below creeping flow's, about 20/Re, which is the least any "
                   "body has: the cd was measured at a higher Re, or a size or speed is in the wrong unit")
    # a car is 2 m2, its N-gauge model (1:160) 86 mm2; the largest hangars and ships show 3e4 m2
    if shape == "car_modern" and not 5e-5 <= area <= 50.0:
        why.append(f"frontal_area_mm2 = {frontal_area_mm2:.3g} is no car's, which has about 2.2e6 mm2: check the unit")
    elif area > 1e5:
        why.append(f"frontal_area_mm2 = {frontal_area_mm2:.3g} is {area / 1e6:.3g} km2, more than anything built: check the unit")
    return _judged({
        "shape": shape,
        "cd": sig(cd_value, 6),
        "cd_source": source,
        "drag_force_n": cd_value * q * area,
        "frontal_area_m2": area,
        "dynamic_pressure_pa": sig(q, 6),
        "velocity_m_s": U,
        "reynolds": sig(Re, 3),
        "fidelity": "correlation",
        "band_pct": 20.0,
        "warnings": ([] if area >= 1e-8 else [
            f"frontal_area_mm2 = {frontal_area_mm2:.3g} is a body {1e6 * math.sqrt(area):.3g} um across: if m2 were meant, "
            f"pass {1e6 * frontal_area_mm2:.3g}"]) + ([
                "hemisphere_open_back has its dome to the flow, Cd 0.38. Up to 0.8.0 this name gave 1.42, which is the open "
                "side to the flow (a parachute): that is hemisphere_open_front"] if shape == "hemisphere_open_back" and source != "override" else []),
        "escalate_to": "cfd_external_flow_submit",
    }, why)


_DRAG_TAKES = {"sphere": ("diameter_mm",), "cylinder": ("diameter_mm", "length_mm")}     # the first is the one it needs


def body_drag(shape: str = "sphere", **values) -> dict:
    """The drag of ``shape`` by the relation it has: ``sphere_drag``, ``cylinder_crossflow_drag`` or, for every other
    name, ``bluff_body_drag``. ValueError names an argument that shape has no use for."""
    takes = _DRAG_TAKES.get(shape, ("frontal_area_mm2", "cd")) + ("velocity_m_s", "fluid", "mu_pa_s", "rho_kg_m3")
    values = {name: value for name, value in values.items() if value is not None}
    if shape not in ("list", *_DRAG_TAKES, *_BLUFF_CD) and "cd" not in values:
        raise ValueError(f"unknown shape {shape!r}; known: 'sphere', 'cylinder' and {sorted(_BLUFF_CD)}, or any name with a cd of your own")
    unused = sorted(values.keys() - takes)
    if unused and shape != "list":
        raise ValueError(
            f"{', '.join(unused)}: not used for shape {shape!r}, which takes {', '.join(takes)}. "
            + ("Its Cd is computed from the Reynolds number; for a Cd of your own give another shape name with cd and frontal_area_mm2"
               if shape in _DRAG_TAKES else "The area is given, or measured on a model along flow_direction; only a sphere and a cylinder are sized by diameter"))
    if missing := [name for name in (takes[0], "velocity_m_s") if name not in values and shape != "list"]:
        raise ValueError(f"shape {shape!r} needs {' and '.join(missing)}")
    if shape == "sphere":
        return sphere_drag(**values)
    if shape == "cylinder":
        return cylinder_crossflow_drag(**values)
    return bluff_body_drag(shape, **{name: values[name] for name in takes if name in values})


def flat_plate_drag(
    length_mm: float,
    velocity_m_s: float,
    width_mm: float | None = None,
    fluid: str = "water-20c",
    mu_pa_s=None,
    rho_kg_m3=None,
) -> dict:
    """Laminar (Blasius) friction drag on one side of a flat plate aligned with the flow.

    The Blasius boundary layer gives the local skin-friction Cf(x) = 0.664/√Re_x and the
    length-averaged **Cf = 1.328/√Re_L** (Re_L = ρ·U·L/μ); the friction drag on one wetted
    side is F = Cf·(½·ρ·U²)·(L·b) for plate length L and width b (default 1 m, i.e. drag
    per unit width). Laminar until transition near Re_L ≈ 5·10⁵ (``laminar``).

    Length/width mm, velocity m/s; fluid μ,ρ from a name or explicit overrides. Returns
    {reynolds_l, cf_avg, drag_force_n (one side), drag_per_width_n_m, dynamic_pressure_pa,
    wetted_area_m2, velocity_m_s, laminar, valid_range_ok (null for 100 < Re_L < 1000, false outside
    100 to 5·10⁵), warnings}. Raises ValueError on non-positive geometry/velocity."""
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    plausibility.positive(length_mm=length_mm, velocity_m_s=velocity_m_s, width_mm=width_mm)
    L = length_mm / 1000.0
    b = width_mm / 1000.0 if width_mm is not None else 1.0
    U = float(velocity_m_s)
    Re_L = rho * U * L / mu
    cf_avg = 1.328 / math.sqrt(Re_L)
    q = 0.5 * rho * U * U
    drag_per_width = cf_avg * q * L                   # N per metre of span
    drag = drag_per_width * b
    why = body_doubts(length_mm, U, mu, rho, fluid)
    # the next term of the series, 2.67 Re^(-7/8), adds 15 % at 1000 and 36 % at 100
    low = 100.0 <= Re_L < 1000.0 and (
        f"Re_L = {Re_L:.3g} is below 1000: the boundary layer is thick beside the plate's length and the real friction is about "
        f"{2.67 / 1.328 * Re_L ** -0.375:.0%} higher than Blasius")
    if Re_L < 100.0:
        why.append(f"Re_L = {Re_L:.3g} is below 100: the boundary layer is as thick as the plate is long and Blasius reads far "
                   "too low. Check the units of the length (mm) and velocity_m_s")
    if Re_L >= 5e5:
        why.append(f"Re_L = {Re_L:.3g} is past transition (5e5): the plate is turbulent and its friction several times this. "
                   "Use the turbulent plate (turbulence='kOmegaSST')")
    return plausibility.undecided(_judged({
        "reynolds_l": sig(Re_L, 3),
        "cf_avg": sig(cf_avg, 8),
        "drag_force_n": drag,
        "drag_per_width_n_m": drag_per_width,
        "dynamic_pressure_pa": sig(q, 6),
        "wetted_area_m2": L * b,
        "velocity_m_s": U,
        "laminar": Re_L < 5e5,
        "warnings": [],
    }, why), low or None)


def flat_plate_drag_turbulent(
    length_mm: float,
    velocity_m_s: float,
    width_mm: float | None = None,
    fluid: str = "water-20c",
    mu_pa_s=None,
    rho_kg_m3=None,
    transition_re: float = 5e5,
) -> dict:
    """Turbulent friction drag on one side of a flat plate — the banded oracle the
    kOmegaSST ``cfd_external_flow_submit`` solve is gated against past the laminar
    envelope (SIMULATION_NEXT B3). Two standard correlations, both reported:

        Cf_turbulent = 0.074·Re_L^(−1/5)            (turbulent from the leading edge)
        Cf_mixed     = 0.074·Re_L^(−1/5) − A/Re_L   (laminar run to Re_x = transition_re;
                                                     A = 1742 for the 5·10⁵ default)

    The mixed form is the realistic plate (and what a transition-resolving RANS
    lands on); the fully-turbulent form bounds a tripped plate. The headline drag
    uses Cf_mixed. fidelity='correlation', band_pct=15 (the ±10–15 % scatter of
    the 1/7-power family — gates against this MUST stay banded). Valid for
    5·10⁵ < Re_L < 10⁷ (the 1/7-power envelope); outside it ``valid_range_ok``
    is False with the reason in ``warnings``.

    Returns {reynolds_l, cf_turbulent, cf_mixed, transition_re, drag_force_n
    (one side, mixed), drag_per_width_n_m, cf_laminar_blasius (the screen this
    extends), dynamic_pressure_pa, wetted_area_m2, velocity_m_s, fidelity,
    band_pct, valid_range_ok, warnings, escalate_to}. Raises ValueError on
    non-positive geometry/velocity or a transition_re below 1e5."""
    mu, rho = _fluid_props(fluid, mu_pa_s, rho_kg_m3)
    plausibility.positive(length_mm=length_mm, velocity_m_s=velocity_m_s, width_mm=width_mm)
    L = length_mm / 1000.0
    if transition_re < 1e5:
        raise ValueError("transition_re below 1e5 is not a flat-plate transition")
    b = width_mm / 1000.0 if width_mm is not None else 1.0
    U = float(velocity_m_s)
    Re_L = rho * U * L / mu

    why = body_doubts(length_mm, U, mu, rho, fluid)
    if Re_L <= transition_re:
        why.append(
            f"Re_L = {Re_L:.3g} is below transition ({transition_re:.3g}) — the "
            "plate is laminar; use the exact Blasius flat_plate_drag instead")
    elif Re_L > 1e7:
        why.append(
            f"Re_L = {Re_L:.3g} above the 1e7 1/7-power envelope — use the "
            "Schultz-Grunow/ITTC family beyond it")

    cf_turb = 0.074 * Re_L ** -0.2
    # laminar-run correction: A = Re_xc*(Cf_turb(Re_xc) - Cf_lam(Re_xc))
    a_corr = transition_re * (0.074 * transition_re ** -0.2
                              - 1.328 / math.sqrt(transition_re))
    cf_mixed = cf_turb - a_corr / Re_L
    q = 0.5 * rho * U * U
    drag_per_width = cf_mixed * q * L
    return _judged({
        "reynolds_l": sig(Re_L, 3),
        "cf_turbulent": sig(cf_turb, 8),
        "cf_mixed": sig(cf_mixed, 8),
        "transition_re": transition_re,
        "drag_force_n": drag_per_width * b,
        "drag_per_width_n_m": drag_per_width,
        "cf_laminar_blasius": sig(1.328 / math.sqrt(Re_L), 8),
        "dynamic_pressure_pa": sig(q, 6),
        "wetted_area_m2": L * b,
        "velocity_m_s": U,
        "fidelity": "correlation",
        "band_pct": 15.0,
        "warnings": [],
        "escalate_to": "cfd_external_flow_submit",
    }, why)


# --- which (turbulence model, case family) pairs have a VERIFIED oracle -------
#
# `gated` on a CFD payload means exactly one thing: this solve path has been run
# against a known answer and landed inside that answer's band. It is NOT the trust
# block (#225) — converged / clean mesh / y+ in band say the solve was performed
# competently, not that it is right. Only a gate closes that gap, which is why
# performance.check_trust refuses a measurement when a requirement demands
# `trust: {gated: true}`.
#
# The verdict is a property of the PAIR, not of the turbulence model alone (#262):
# the same kOmegaSST that is gated on the pipe against Colebrook was, until the cube
# gate below, unverified on an arbitrary body. Each entry names the oracle and the
# LIVE ratio its gate measured, so every claim here is traceable to a solve.
_SOLVE_GATES = {
    ("laminar", "external_body"): {
        "gated": True,
        "oracle": "sphere drag curve (Clift-Gauvin, +/-10%) — live 0.8% at Re=1 and "
                  "2.0% at Re=100 (tests/test_meshbridge.py, tests/test_wind_tunnel.py)",
        # below, the farfield confines the flow (9.5% high at Re = 0.01 in the default
        # domain); above, a real wake sheds and steady laminar flow no longer exists
        "reynolds_range": (0.5, 300.0),
    },
    ("kOmegaSST", "external_body"): {
        "gated": True,
        # #262. Verified on the shape family where steady RANS is credible: a bluff
        # body whose separation line is FIXED by geometry (sharp edges), so the answer
        # does not hang on the turbulence model predicting where the boundary layer
        # lets go. The smooth sphere — where it does — is the honest boundary:
        # mesh-converged kOmegaSST reads 1.09-1.10x Clift-Gauvin, i.e. sitting ON the
        # edge of that correlation's own +/-10% band rather than comfortably inside it.
        "oracle": "bluff-body Cd table (+/-20%) — cube face-on live 1.002 at Re=1e4 "
                  "and 1.004 at Re=1e5 (tests/test_wind_tunnel.py); corroborated on "
                  "the sphere drag curve at 1.09, which is the EDGE of its +/-10% band",
        "reynolds_range": (1e4, 2e5),
    },
    ("laminar", "external_flat_plate"): {
        "gated": True,
        "oracle": "Blasius Cf = 1.328/sqrt(Re_L) — live ~9% high inside a 15% band "
                  "(tests/test_openfoam.py)",
        "reynolds_range": (1000.0, 5e5),
    },
    ("kOmegaSST", "external_flat_plate"): {
        "gated": True,
        "oracle": "mixed-transition 1/7-power Cf (+/-15%) — live cf_mixed_ratio 1.02 "
                  "at Re_L = 2e6 (tests/test_openfoam.py)",
        "reynolds_range": (5e5, 1e7),
    },
    ("laminar", "internal_channel"): {
        "gated": True,
        # #237 item 3, the SU2 native path. Plane Poiseuille has no empirical
        # constant in it, and the case is fed a parabolic inlet so it is developed
        # from x=0 rather than accumulating an entrance-length error.
        "oracle": "plane Poiseuille dp = 12*mu*U*L/h^2, EXACT — live ratio 1.0000 at "
                  "Re = 50 on SU2 (tests/test_su2_case.py)",
        "reynolds_range": (0.0, 1400.0),   # plane-channel transition
    },
    ("laminar", "internal_pipe"): {
        "gated": True,
        "oracle": "Hagen-Poiseuille dp = 128*mu*L*Q/(pi*D^4), EXACT "
                  "(tests/test_openfoam.py)",
        "reynolds_range": (0.0, 2300.0),
    },
    ("kOmegaSST", "internal_pipe"): {
        "gated": True,
        "oracle": "Colebrook friction factor (+/-10%) — live colebrook_ratio 0.93 at "
                  "Re = 1e5 (tests/test_openfoam.py)",
        "reynolds_range": (4000.0, 1e7),
    },
}

_TURBULENCE_ALIASES = {"komegasst": "kOmegaSST", "k-omega-sst": "kOmegaSST",
                       "rans": "kOmegaSST", "turbulent": "kOmegaSST",
                       "laminar": "laminar"}


def solve_gate(turbulence: str, family: str, reynolds: float | None = None,
               viscous_share: float | None = None,
               lift_to_drag: float | None = None, doubts=()) -> dict:
    """Does THIS (turbulence model, case family) pair have a verified oracle behind
    it — the single source of truth for the ``gated`` flag on a CFD payload (#262).

    Before this existed the wind tunnel set ``gated`` from ``turbulence == 'laminar'``,
    so EVERY turbulent external-flow solve shipped ``gated: false`` and any requirement
    demanding ``trust: {gated: true}`` was unsatisfiable at a realistic Reynolds number
    (laminar is gated but physically wrong above Re ~ 1000; RANS was right but
    unproven). The verdict is now per-pair, and each entry names the oracle and the
    live ratio its gate measured.

    ``family`` is the CASE being solved, not the geometry: 'external_body' (the virtual
    wind tunnel on an arbitrary solid), 'external_flat_plate', 'internal_pipe'.
    ``turbulence`` takes the same aliases the handlers do ('kOmegaSST', 'rans',
    'turbulent', 'laminar'). An unknown pair is ``gated: False`` with the reason — a
    path nobody has verified must say so rather than inherit a neighbour's credibility.

    ``reynolds``, when the entry carries a ``reynolds_range``, is checked against it:
    the RANS body gate was measured over Re = 1e4-1e5 and is claimed out to the
    correlations' own ceiling (Re = 2e5, the drag crisis), so a kOmegaSST body solve at
    Re = 500 comes back UNGATED — the oracle does not reach there and neither does the
    model. Passing no ``reynolds`` skips the envelope check.

    ``viscous_share`` (of the drag) and ``lift_to_drag`` come from the solved force. The RANS
    body gate rests on sharp-edged bluff bodies, so friction above a tenth of the drag, or
    lift above half of it, is outside what was verified: a wing at 8 degrees solved to 0.6
    of its lift and twice its drag.

    ``doubts`` are the reasons the input itself is out of the model's reach (``body_doubts``,
    ``pipe_doubts``): any of them ungates, whatever the pair, since the oracle is incompressible.

    Returns {gated, turbulence, family, oracle (None when ungated), reynolds_range,
    reason (None when gated)}. Never raises."""
    turb = _TURBULENCE_ALIASES.get(str(turbulence).strip().lower(), str(turbulence))
    entry = _SOLVE_GATES.get((turb, str(family)))
    out = {"gated": False, "turbulence": turb, "family": str(family),
           "oracle": None, "reynolds_range": None, "reason": None}
    if entry is None:
        known = sorted(f"{t}/{f}" for t, f in _SOLVE_GATES)
        out["reason"] = (
            f"no verified oracle for turbulence={turb!r} on the {family!r} case "
            f"family — the gated pairs are {known}")
        return out
    out["reynolds_range"] = entry["reynolds_range"]
    if doubts:
        out["reason"] = next(iter(doubts))
        return out
    span = entry["reynolds_range"]
    if span is not None and reynolds is not None and not (
            span[0] <= float(reynolds) <= span[1]):
        out["reason"] = (
            f"Re = {float(reynolds):.3g} is outside the {span[0]:.3g}-{span[1]:.3g} "
            f"envelope the {turb} {family} gate was verified over ({entry['oracle']}) "
            "— the solve still runs, but nothing has checked it out there")
        return out
    if (turb, str(family)) == ("kOmegaSST", "external_body") and (
            (viscous_share or 0.0) > 0.1 or abs(lift_to_drag or 0.0) > 0.5):
        out["reason"] = (
            "this is a lifting or streamlined body (friction "
            f"{(viscous_share or 0.0) * 100:.0f}% of the drag, lift/drag {lift_to_drag or 0.0:.2g}): "
            "the kOmegaSST gate covers bluff bodies only, and without boundary-layer cells "
            "this mesh can miss a wing's lift and drag by a factor of two")
        return out
    out["gated"] = bool(entry["gated"])
    out["oracle"] = entry["oracle"]
    return out
