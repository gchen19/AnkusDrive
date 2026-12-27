"""Low-frequency electromagnetics — DC conduction + AC skin effect (P3 M6 frontier).

Pure-Python, FreeCAD-free (the analytic core + case text run on the no-FreeCAD
lane; the *solve* needs the ElmerSolver binary). The frontier family the P3 kickoff
names "low-frequency electromagnetics / induction heating", built on Elmer's EM
solvers with **exact** closed-form anchors:

    DC conduction   R = L/(σ·A)  (and Joule P = V²/R)            — exact
    skin effect     δ = √(2/(ω·μ·σ));  A(x) = A₀·e^(−x/δ)·e^(−i·x/δ) — exact
    long wire       B(r) = μ₀·I/(2π·r)                            — exact (Ampère)
    solenoid        B = μ₀·n·I·L/√(L²+4R²)                        — exact (air, centre)

DC conduction on real geometry is ``meshbridge.body_field_sif``. The Elmer gate here,
validated live to <0.2 %:

* **Skin-effect slab** (``MagnetoDynamics2DHarmonic``): a conductor half-space
  driven by the vector potential at its surface; the solved complex A(x) must
  decay with e-folding length δ in BOTH magnitude and phase (measured 0.999 /
  1.000 of δ for copper at 50 Hz). This is the induction-heating anchor — the
  Joule deposition profile is |J|² ∝ e^(−2x/δ).

Units SI; conductivities S/m. The conductor σ / µ_r values now live in the
Materials DB (``ankusdrive_analysis.materials`` — the electrical layer added in
issue #175, carrying ``electrical_conductivity`` + ``relative_permeability`` with
provenance), so ``em_*`` tools and ``material_get`` share ONE source of truth.
``_FALLBACK_CONDUCTORS`` below is a mirror used only when the DB can't be loaded.
See ``tests/test_em.py``.
"""
from __future__ import annotations

import math
import os
import re

from . import bh_curves as _bh
from . import plausibility as _pl
from ._digits import sig

MU_0 = 4.0e-7 * math.pi  # vacuum permeability, H/m
_EPS_0 = 8.8541878128e-12

# Offline fallback ONLY (used when the Materials DB is unavailable). The DB is the
# source of truth — test_em.py::test_conductors_come_from_materials_db asserts each
# of these equals the DB value so the mirror can never silently drift. Handbook DC
# conductivities (S/m) near 20 °C — CRC / IACS values.
_FALLBACK_CONDUCTORS = {
    "silver": 6.14e7,
    "copper": 5.80e7,          # annealed, 100% IACS
    "gold": 4.10e7,
    "aluminum": 3.77e7,
    "brass": 1.60e7,
    "steel-mild": 6.99e6,
    "stainless-304": 1.39e6,
}

# The conductor names em ships. material_get resolves each to a DB card via the
# aliases seeded in issue #175 (e.g. 'copper' -> 'Copper Generic').
CONDUCTOR_NAMES = tuple(_FALLBACK_CONDUCTORS)


def _db_conductivity(conductor: str) -> float | None:
    """σ (S/m) for a named conductor from the Materials DB electrical layer, or
    None if the DB / card / electrical field is unavailable. Raises ValueError when the
    card has one that cannot be read, which a handbook value must not hide."""
    try:
        from . import materials
        card = materials.get(conductor)
    except Exception:
        return None
    return materials.numeric(card, "electrical_conductivity_s_m")


def conductor_conductivity(conductor: str) -> float:
    """Public: resolve a conductor name to σ (S/m) — DB first, handbook fallback
    otherwise. Raises ValueError for an unknown conductor or a card whose value has a wrong unit."""
    sigma = _db_conductivity(conductor)
    if sigma is None:
        sigma = _FALLBACK_CONDUCTORS.get(conductor.strip().lower())
    if sigma is None:
        raise ValueError(
            f"unknown conductor {conductor!r}; known: {sorted(_FALLBACK_CONDUCTORS)} "
            "(or pass conductivity_s_m)")
    return sigma


def _conductivity(conductivity_s_m, conductor: str | None) -> float:
    """Resolve σ (S/m) from an explicit value or a named conductor (Materials DB
    electrical layer, handbook fallback)."""
    if conductivity_s_m is not None:
        sigma = float(conductivity_s_m)
    elif conductor:
        sigma = conductor_conductivity(conductor)
    else:
        raise ValueError("provide conductivity_s_m or a conductor name")
    _pl.positive(conductivity_s_m=sigma)
    return sigma


_METALS = {"steel", "aluminum", "cast_iron", "copper", "metal", "magnesium", "titanium"}
_PURE = {"Copper Generic", "Aluminum Generic", "Silver", "Gold"}    # refined far enough to conduct 10 to 2000 times better at 4 K
# What a name without a card says. A compound or a filled plastic is no metal though it names one ("copper sulphate", "TiO2"),
# and a metal is one whatever else is said ("carbon steel"). A bare number is a grade: 6061, C11000, 1.4301
_COMPOUND = re.compile(r"(?i)ferrite|oxide|chloride|sul(ph|f)ate|nitrate|solution|electrolyte|filled|epoxy|plastic|(?-i:[a-z\d]O\d*\b)")
_METAL_NAME = re.compile(
    r"(?i)copper|alumin|steel|iron|brass|bronze|silver|gold|nickel|zinc|metal|titan|magnes|tungsten|solder|alloy|inconel|nichrome|constantan|"
    r"niobium|tantal|molybd|chrom|cobalt|platin|mercury|gallium|indium|beryll|monel|kovar|invar|manganin|kanthal|stainless|"
    r"\b(tin|lead|aisi|sae|inox|ofhc|busbars?|conductors?|coils?|windings?|wires?|cables?|bars?|rods?)\b|"
    r"(?-i:\b(C[uU]|A[lLgGuU]|F[eE]|N[iIb]|S[nN]|Z[nN]|T[iI])(?![a-z]))|\b(cu|al|en aw)\b|^\W*\w{0,2}\W*\d+\w*(-[th]\d+)?\W*$")
_NO_METAL = re.compile(
    r"(?i)water|brine|saline|blood|plasma|muscle|tissue|nerve|brain|bone|skin|soil|clay|sand|rock|concrete|cement|wood|carbon|graphit|c[fr]+p\b|"
    r"silicon|germanium|semicond|acid|\bsalts?\b|glass|polymer|rubber|resin|foam|\bgel\b|\b(nacl|kcl|koh|naoh|ito|sic|gaas|abs|pla|peek|pedot)\b")


_WET = re.compile(r"(?i)water|brine|saline|blood|plasma|muscle|tissue|nerve|brain|skin|\bgel\b|acid|electrolyte|solution")    # eps_r 40 to 80


def _says_metal(material) -> bool | None:
    """Is the conductor the caller named, which has no card, a metal? None if its name does not say, or there is none."""
    said = str(material or "")
    if _COMPOUND.search(said):
        return False
    return True if _METAL_NAME.search(said) else False if _NO_METAL.search(said) else None


def _card(material) -> dict:
    from . import materials
    try:
        return materials.get(material) if material else {}
    except materials.MaterialNotFound:
        return {}


_SLIP_S_M = 0.3, 110.0      # the metals in MS/m or without their 1e6 or 1e7 are 0.3 to 65, in % IACS up to 110


def conductivity_doubt(sigma, material: str | None = None, name: str = "conductivity_s_m") -> str | None:
    """Why ``sigma`` (S/m) is not that of ``material``, or, with none named, looks like a metal's in another
    unit. A named plastic, carbon, ceramic or liquid may have any. :func:`conductivity_unsettled` has what can be either."""
    from . import materials
    sigma, card = float(sigma), _card(material)
    if conductivity_unsettled(sigma, material):
        return None
    if ref := materials.numeric(card, "electrical_conductivity_s_m"):
        return _pl.far_from(name, sigma, ref, card["name"], "S/m")
    low, high = _pl.BANDS["metal_conductivity_s_m"][:2]
    if sigma > high or not sigma < low:
        return _pl.outside("metal_conductivity_s_m", sigma, name)
    metal = card["category"] in _METALS if card.get("category") else _says_metal(material)
    # every metal's resistivity is 1.6e-8 to 2e-6 ohm m
    if material and not metal and (card or not 1e-8 < sigma < 1e-6):
        return None
    say = f"{name} = {sigma:.3g} S/m is no metal's: copper is 5.8e7 S/m"
    if sigma < 1e-6:
        return f"{say}. A value like 1.7e-8 is a resistivity in ohm m: sigma is one over it"
    if metal or _SLIP_S_M[0] <= sigma <= _SLIP_S_M[1]:
        return (f"{say}, which is 58 in MS/m and 100 in % IACS. If " + (f"{material!r} is no metal, say what it is" if material else
                "it is no metal, name it") + f" in `{'material' if name == 'sigma' else 'conductor'}`: 'sea water', 'muscle', 'N87 ferrite'")
    return None


def conductivity_unsettled(sigma, material: str | None = None, name: str = "conductivity_s_m") -> str | None:
    """Why nobody can say whether ``sigma`` is right: only a pure metal within some 20 K of absolute zero conducts so
    well, up to 1e11 S/m, and nothing says how cold or how pure it is; or it would be a metal's in MS/m, and the name does
    not say whether ``material`` is one."""
    sigma, card = float(sigma), _card(material)
    metal = None if card else _says_metal(material)
    if material and not card and metal is None and _SLIP_S_M[0] <= sigma <= _SLIP_S_M[1]:
        return (f"{name} = {sigma:.3g} S/m holds if {material!r} is a liquid, a soil or a filled plastic. If it is a metal the unit is "
                "wrong: copper is 5.8e7 S/m, which is 58 in MS/m and 100 in % IACS")
    low, high = _pl.BANDS["metal_conductivity_s_m"][1], 1e11
    if card.get("name") in _PURE:
        from . import materials
        ref = materials.numeric(card, "electrical_conductivity_s_m")
        low, high = 10.0 * ref, 2000.0 * ref
    elif card or metal is False:
        return None
    if not low < sigma <= high:
        return None
    return (f"{name} = {sigma:.3g} S/m is what only a very pure metal has, at a few kelvin: the numbers hold for one. "
            "Copper at 20 C is 5.8e7 S/m, times its residual resistance ratio at 4 K")


def _judged(out: dict, sigma: float, conductor: str | None, doubts: list) -> dict:
    """``out`` with its ``valid_range_ok``: false for any of ``doubts`` or a σ that is not the conductor's, None
    for one that may be. A σ under the metals' that nobody named brings a note."""
    doubts = [conductivity_doubt(sigma, conductor), *doubts]
    if not conductor and not doubts[0] and sigma < _pl.BANDS["metal_conductivity_s_m"][0]:
        out["warnings"] = [*out.get("warnings", ()), f"conductivity_s_m = {sigma:.3g} S/m is taken as a soil's, a liquid's or a filled "
                           "plastic's: metals have 1e5 to 6e7"]
    return _pl.undecided(_pl.disown(out, doubts), conductivity_unsettled(sigma, conductor))


# a film on a chip loses its heat to the silicon: 1e4 A/mm2 (1 MA/cm2) is a design value there, and it melts past 1e5
_FILM_MM2, _FILM_A_MM2 = 1e-5, 1e5


def current_doubt(current_a: float, area_mm2: float) -> str | None:
    """Why no conductor of this cross-section carries this current, for long enough to measure it."""
    density = abs(current_a) / area_mm2
    if area_mm2 < _FILM_MM2 and density <= _FILM_A_MM2:
        return None
    why = _pl.outside("current_density_a_mm2", density, "current density")
    return why and f"{why}. current_a is in A, and voltage_v is the drop along the conductor, not the supply's"


_NOT_MAGNETIC = {"aluminum", "copper", "magnesium", "titanium"}


def _card_mu(card: dict) -> float | None:
    from . import materials
    return materials.numeric(card, "relative_permeability")


def _permeability(mu_r, conductor: str | None) -> tuple[float, str | None]:
    """(μ_r, warning): the explicit value, else the named conductor's card, else 1. Leaving
    a steel at 1 makes its skin depth ten times too deep."""
    if mu_r is not None:
        _pl.positive(mu_r=mu_r)
        return float(mu_r), None
    card = 1.0
    if conductor:
        from . import materials
        try:
            card = materials.numeric(materials.get(conductor), "relative_permeability") or 1.0
        except materials.MaterialNotFound:
            pass
    if card <= 1.0:
        return 1.0, None
    return card, (f"mu_r {card:g} is {conductor}'s low-field value; it falls toward 1 as the steel "
                  "saturates (strong induction heating), which deepens the skin. Pass mu_r if known")


def _magnetic_doubt(mu_r: float, conductor: str | None) -> str | None:
    """Why the metal named is not this magnetic. 304 is, once cold drawn: its martensite makes it 2 to 10."""
    card = _card(conductor)
    most = 10.0 if card.get("category") == "steel" else 1.1
    if not mu_r > most or not (card.get("category") in _NOT_MAGNETIC or card and _card_mu(card) == 1.0):
        return None
    return (f"mu_r = {mu_r:g}: {card['name']} is not magnetic, its mu_r is 1. Leave mu_r out, or name the iron or steel it belongs to. The skin "
            "depth goes as one over its root")


def skin_depth(frequency_hz: float, conductivity_s_m: float | None = None,
               mu_r: float | None = None, conductor: str | None = None) -> dict:
    """Exact AC skin depth δ = √(2/(ω·μ₀·μ_r·σ)) and the derived surface measures.

    ``surface_resistance_ohm`` is R_s = 1/(σ·δ) (the per-square AC sheet
    resistance); fields and current density decay e^(−x/δ) into the conductor, so
    ~95 % of the induced Joule heat deposits within 1.5·δ (the induction-heating
    rule of thumb). Returns {skin_depth_m, skin_depth_mm, surface_resistance_ohm,
    angular_frequency_rad_s, conductivity_s_m, mu_r, valid_range_ok, warnings}: a warning when μ_r
    came from a ferromagnetic card, and ``valid_range_ok`` false when μ_r is not the conductor's, σ looks like a metal's in another unit,
    None when only a cold pure metal has it, the conductor's name does not say what it is, or its
    eps_r would matter. Raises ValueError on non-positive frequency/σ/μ_r."""
    _pl.positive(frequency_hz=frequency_hz)
    mu_r, note = _permeability(mu_r, conductor)
    sigma = _conductivity(conductivity_s_m, conductor)
    omega = 2.0 * math.pi * frequency_hz
    delta = math.sqrt(2.0 / (omega * MU_0 * mu_r * sigma))
    # conduction carries ten times the displacement current, and the depth is good to 5 %, up to this eps_r
    eps_r, wet = sigma / (10.0 * omega * _EPS_0), bool(_WET.search(str(conductor or ""))) and _says_metal(conductor) is False
    least = 40.0 if wet else 1.0
    unsaid = sigma < _pl.BANDS["metal_conductivity_s_m"][0] and least <= eps_r < 80.0 and (
        f"at {frequency_hz:.3g} Hz this holds only where eps_r is under {eps_r:.2g}; above, the displacement current counts beside "
        "sigma and the depth is larger. Soil has 5 to 30, water and tissue 40 to 80")
    free = 6.6e-16 * sigma                           # m: copper's mean free path times its resistivity, in ohm m2
    return _pl.undecided(_judged({
        "skin_depth_m": delta,
        "skin_depth_mm": sig(delta * 1000.0, 6),
        "surface_resistance_ohm": 1.0 / (sigma * delta),
        "angular_frequency_rad_s": omega,
        "conductivity_s_m": sigma,
        "mu_r": mu_r,
        "warnings": [note] if note else [],
    }, sigma, conductor, [
        _pl.outside("relative_permeability", mu_r, "mu_r") or _magnetic_doubt(mu_r, conductor),
        _pl.outside("conductor_frequency_hz", frequency_hz, "frequency_hz"),
        f"at {frequency_hz:.3g} Hz a material of {sigma:.3g} S/m is no conductor: its displacement current, omega eps0 = "
        f"{omega * _EPS_0:.3g} S/m{' times its eps_r of 40 to 80' if wet else ''}, counts beside sigma, and this depth neglects it"
        if eps_r < least else None,
        f"electrons fly {free * 1e6:.2g} um between collisions at {sigma:.3g} S/m, further than the skin of {delta * 1e6:.2g} um is deep: "
        "the skin effect is anomalous there and the real depth larger" if free > delta else None]), unsaid or None)


def _short(mm: float, name: str) -> str | None:
    """Why a conductor is not this small. A long one is only long: there are cables across oceans."""
    return _pl.outside("size_mm", mm, name) if mm < 1.0 else None


def _thread_doubt(length_mm: float, area_mm2: float) -> str | None:
    """Why no conductor is as long and as thin as this. The finest wire drawn by the metre is 5 um across, 2e-5 mm2; a film can
    be thinner, and winds up to 470 mm on a chip (a Pt10000 sensor)."""
    if area_mm2 > 1e-5 or length_mm < 500.0:
        return None
    return (f"area_mm2 = {area_mm2:.3g} mm2 over {length_mm:.4g} mm of length is finer than any wire, 2e-5 mm2 at 5 um across. Check the unit: "
            f"{area_mm2:.3g} m2 would be {1e6 * area_mm2:.3g} mm2")


def dc_resistance(length_mm: float, area_mm2: float,
                  conductivity_s_m: float | None = None,
                  conductor: str | None = None,
                  voltage_v: float | None = None) -> dict:
    """Exact DC resistance of a uniform conductor, R = L/(σ·A) — the closed-form
    anchor of the body-mode ``StatCurrentSolver`` solve.

    With ``voltage_v`` the Ohm/Joule pair is included: I = V/R, P = V·I. Returns
    {resistance_ohm, conductivity_s_m, length_m, area_m2, current_a?, joule_w?, valid_range_ok,
    warnings}; ``valid_range_ok`` is false for a σ that looks like a metal's in another unit or a current that
    melts the conductor or a section finer than any wire, None for a σ only a cold pure metal has or a name that does not
    say what it is. Raises ValueError on non-positive geometry/σ."""
    _pl.positive(length_mm=length_mm, area_mm2=area_mm2)
    sigma = _conductivity(conductivity_s_m, conductor)
    L = length_mm / 1000.0
    A = area_mm2 * 1e-6
    R = L / (sigma * A)
    out = {
        "resistance_ohm": R,
        "conductivity_s_m": sigma,
        "length_m": L,
        "area_m2": A,
    }
    if voltage_v is not None:
        out["current_a"] = voltage_v / R
        out["joule_w"] = voltage_v * voltage_v / R
    return _judged(out, sigma, conductor, [
        current_doubt(out.get("current_a", 0.0), area_mm2), _short(length_mm, "length_mm"),
        _short(math.sqrt(area_mm2), "the side of a square of area_mm2") or _thread_doubt(length_mm, area_mm2)])


def wire_field(current_a: float, distance_mm: float) -> dict:
    """Exact magnetic flux density of a long straight wire (Ampère's law):
    B(r) = μ₀·I/(2π·r). Returns {b_t, b_mt, current_a, distance_m, valid_range_ok, warnings};
    ``valid_range_ok`` is false inside the thinnest wire that could carry the current. Raises
    ValueError on a non-positive distance."""
    _pl.positive(distance_mm=distance_mm)
    r = distance_mm / 1000.0
    b = MU_0 * current_a / (2.0 * math.pi * r)
    area = abs(current_a) / _pl.BANDS["current_density_a_mm2"][1]
    wire = math.sqrt((abs(current_a) / _FILM_A_MM2 if area < _FILM_MM2 else area) / math.pi)
    inside = distance_mm < wire and (
        f"distance_mm = {distance_mm:.3g} is inside the wire: {abs(current_a):.4g} A needs a radius of at least {wire:.2g} mm even "
        "for a millisecond. It is measured from the wire's axis, in mm")
    return _pl.disown({"b_t": b, "b_mt": sig(b * 1000.0, 9), "current_a": current_a, "distance_m": r},
                      [inside or None, _pl.outside("flux_density_t", abs(b), "b_t")])


def _rod_demagnetising_factor(aspect: float) -> float:
    """Axial demagnetising factor of a rod, taken as the spheroid of the same length/diameter."""
    m = aspect
    if abs(m - 1.0) < 1e-3:
        return 1.0 / 3.0
    if m > 1.0:
        q = math.sqrt(m * m - 1.0)
        return (m / q * math.log(m + q) - 1.0) / (m * m - 1.0)
    q = math.sqrt(1.0 - m * m)
    return (1.0 - m / q * math.acos(m)) / (1.0 - m * m)


_KNEE_T = 1.3


def solenoid_field(turns_per_m: float, current_a: float, mu_r: float = 1.0,
                   length_mm: float | None = None, radius_mm: float | None = None) -> dict:
    """Field at the centre of a solenoid. In air, exact: μ₀·n·I·L/√(L² + 4R²), or μ₀·n·I for a
    long one when the size is not given.

    With ``mu_r`` > 1 a core fills the bore. A long or closed core multiplies the field by
    μ_r; an open rod of the coil's own size only by μ_r/(1 + N(μ_r − 1)), N its
    demagnetising factor (an estimate, spheroid model). Iron stops near 1.6 T, so a linear
    answer above that is refused, and past the knee of its curve, 1.3 T, ``valid_range_ok`` is false unless
    ``mu_r`` is one that steel has at that field (null if only grain-oriented steel does).
    Returns {b_t, b_mt, turns_per_m, current_a, mu_r, valid_range_ok, warnings}."""
    _pl.positive(turns_per_m=turns_per_m, mu_r=mu_r, length_mm=length_mm, radius_mm=radius_mm)
    if (length_mm is None) != (radius_mm is None):
        raise ValueError("a short coil needs both length_mm and radius_mm")
    b, gain = MU_0 * turns_per_m * current_a, mu_r
    if length_mm is not None:
        if length_mm <= 0 or radius_mm <= 0:
            raise ValueError("length_mm and radius_mm must be > 0")
        b *= length_mm / math.hypot(length_mm, 2.0 * radius_mm)
        gain = mu_r / (1.0 + _rod_demagnetising_factor(length_mm / (2.0 * radius_mm)) * (mu_r - 1.0))
    b *= gain
    if mu_r > 1.0 and abs(b) > 1.6:
        raise ValueError(f"a linear core would carry {abs(b):.3g} T, but iron saturates near 1.6 to 2 T, "
                         "so this formula has no answer here; lower the ampere-turns or use a B-H curve")
    out = {"b_t": b, "b_mt": sig(b * 1000.0, 9),
           "turns_per_m": turns_per_m, "current_a": current_a, "mu_r": mu_r}
    if length_mm is None:
        out["warnings"] = ["infinitely long coil assumed; pass length_mm and radius_mm for a real one"]
    elif mu_r > 1.0:
        out["core_gain"] = gain
    # below mu_r 2 the core is no iron. Steel is at a third of its best mu_r by 1.4 T, at a tenth by 1.55
    knee = open_ = None
    if mu_r >= 2.0 and abs(b) > _KNEE_T:
        low, high = _bh.steel_mu_r(abs(b))
        if not low / 3.0 <= mu_r <= 1.2 * high:
            knee = (f"the core would carry {abs(b):.3g} T, past the knee of iron's curve (about {_KNEE_T:g} T), where mu_r falls as B rises: "
                    f"steels have {low:.2g} to {high:.2g} left there, not {mu_r:g}. ")
            if mu_r < low:
                knee += ("No steel is that weak there, and a powder core or ferrite with this mu_r is saturated at a lower field. "
                         "Use em_magnetostatic_submit with a steel or a B-H table")
            elif _bh.oriented(mu_r, abs(b)):
                knee, open_ = None, knee + "Only grain-oriented steel along its rolling direction has that; for any other the real field is lower"
            else:
                knee += "The real field is lower. Use em_magnetostatic_submit with a steel or its B-H table"
    turns = turns_per_m * length_mm / 1000.0 if length_mm is not None else 1.0
    return _pl.undecided(_pl.disown(out, [
        knee, _pl.outside("flux_density_t", abs(b), "b_t"), _pl.outside("relative_permeability", mu_r, "mu_r"),
        _pl.outside("size_mm", length_mm, "length_mm"), _pl.outside("size_mm", radius_mm, "radius_mm"),
        f"turns_per_m x length_mm is {turns:.2g} of one turn: no coil. turns_per_m counts the turns in a metre, 1000 for a 1 mm "
        "wire wound close" if turns < 0.99 else None]), open_)


def heating_doubts(rise_k, mu_r: float, card: dict) -> list:
    """Why a surface that got ``rise_k`` hotter has not the properties the solve kept: molten, or iron
    past its Curie point. The rise is from room temperature."""
    from . import thermal as _thermal
    if rise_k is None:
        return []
    why = _thermal.temperature_doubts({"20 C and t_surface_final_k together": 20.0 + rise_k}, [card])
    if not why and mu_r >= 2.0 and rise_k > 750.0:
        why.append(f"t_surface_final_k is a rise of {rise_k:.4g} K: iron stops being magnetic at 770 C, and mu_r was {mu_r:g} throughout. "
                   "Beyond it the skin is far deeper and the heating slower: solve that part with mu_r = 1")
    return why


# --- rectangle mesh of the skin slab --------------------------------

def rect_mesh_files(nx: int, ny: int, length_m: float, width_m: float) -> dict:
    """Native Elmer 2-D rectangle mesh, nx×ny quads over [0,L]×[0,W]. Boundary
    tags: **1** the x=0 edge, **2** the x=L edge — each with its true parent bulk
    element (required by SaveScalars' ``diffusive flux``). The long edges are
    natural (insulated / field-symmetric). Returns the four Elmer mesh files as
    ``{filename: text}``. Raises ValueError on degenerate sizes."""
    if nx < 4 or ny < 1:
        raise ValueError("need nx >= 4 and ny >= 1")
    if length_m <= 0 or width_m <= 0:
        raise ValueError("length_m and width_m must be > 0")

    nodes: list = []
    nid: dict = {}

    def add(i, j):
        if (i, j) not in nid:
            nid[(i, j)] = len(nodes) + 1
            nodes.append((nid[(i, j)], length_m * i / nx, width_m * j / ny))
        return nid[(i, j)]

    elems = []
    for j in range(ny):
        for i in range(nx):
            elems.append((len(elems) + 1, 1, add(i, j), add(i + 1, j),
                          add(i + 1, j + 1), add(i, j + 1)))
    bnd = []
    for j in range(ny):
        bnd.append((len(bnd) + 1, 1, j * nx + 1, add(0, j), add(0, j + 1)))
        bnd.append((len(bnd) + 1, 2, j * nx + nx, add(nx, j), add(nx, j + 1)))

    header = f"{len(nodes)} {len(elems)} {len(bnd)}\n2\n202 {len(bnd)}\n404 {len(elems)}\n"
    return {
        "mesh.header": header,
        "mesh.nodes": "".join(f"{n} -1 {x:.10g} {y:.10g} 0.0\n" for n, x, y in nodes),
        "mesh.elements": "".join(
            f"{e[0]} {e[1]} 404 {e[2]} {e[3]} {e[4]} {e[5]}\n" for e in elems),
        "mesh.boundary": "".join(
            f"{b[0]} {b[1]} {b[2]} 0 202 {b[3]} {b[4]}\n" for b in bnd),
    }


# --- AC skin-effect case ----------------------------------------------------------

def skin_slab_sif(*, frequency_hz: float, conductivity_s_m: float, mu_r: float,
                  a_surface: float = 1.0e-3, mesh_name: str = "skin",
                  line_file: str = "line.dat", length_m: float = 0.05,
                  width_m: float = 0.002) -> str:
    """The ``.sif`` deck for the harmonic skin-effect slab:
    ``MagnetoDynamics2DHarmonic`` (complex out-of-plane vector potential) with
    ``Potential Re = a_surface`` on the x=0 surface and 0 at the far end; a
    SaveLine solver writes the complex A(x) profile along the mid-line for
    :func:`parse_line_profile` / :func:`fit_decay_length`."""
    if frequency_hz <= 0 or conductivity_s_m <= 0 or mu_r <= 0:
        raise ValueError("frequency_hz, conductivity_s_m, mu_r must be > 0")
    ym = width_m / 2.0
    return f"""Header
  Mesh DB "." "{mesh_name}"
End
Simulation
  Coordinate System = Cartesian 2D
  Simulation Type = Steady State
  Steady State Max Iterations = 1
  Output Intervals = 0
End
Body 1
  Equation = 1
  Material = 1
End
Material 1
  Electric Conductivity = {conductivity_s_m:.10g}
  Relative Permeability = {mu_r:.10g}
End
Equation 1
  Active Solvers(2) = 1 2
End
Solver 1
  Equation = MgDyn2DHarmonic
  Procedure = "MagnetoDynamics2D" "MagnetoDynamics2DHarmonic"
  Variable = Potential[Potential Re:1 Potential Im:1]
  Frequency = {frequency_hz:.10g}
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
  Steady State Convergence Tolerance = 1.0e-9
End
Solver 2
  Equation = SaveLine
  Procedure = "SaveData" "SaveLine"
  Filename = "{line_file}"
  Polyline Coordinates(2,2) = 0.0 {ym:.10g} {length_m:.10g} {ym:.10g}
  Polyline Divisions(1) = 100
End
Boundary Condition 1
  Target Boundaries(1) = 1
  Potential Re = {a_surface:.10g}
  Potential Im = 0.0
End
Boundary Condition 2
  Target Boundaries(1) = 2
  Potential Re = 0.0
  Potential Im = 0.0
End
"""


def _named(conductor, conductivity_s_m):
    """The conductor whose card σ is held to: copper is the default, so beside a σ it says nothing."""
    return None if conductivity_s_m is not None and str(conductor).lower() == "copper" else conductor


def write_skin_effect_case(
    case_dir: str,
    *,
    frequency_hz: float = 50.0,
    conductivity_s_m: float | None = None,
    conductor: str | None = "copper",
    mu_r: float | None = None,
    depths: float = 5.3,
    nx: int = 100,
    ny: int = 2,
    mesh_name: str = "skin",
    line_file: str = "line.dat",
) -> dict:
    """Write a complete, runnable skin-effect case under ``case_dir``: the slab is
    ``depths`` skin depths deep (the far-end truncation error is e^(−depths), 0.5 %
    at the default 5.3) with ~``nx/depths`` cells per δ. The default ``conductor`` counts only when no
    σ is given. Returns {case_dir, sif,
    mesh_name, line_file, length_m, oracle: skin_depth(...)}."""
    orc = skin_depth(frequency_hz, conductivity_s_m, mu_r, _named(conductor, conductivity_s_m))
    sigma, mu_r = orc["conductivity_s_m"], orc["mu_r"]
    if depths < 3.0:
        raise ValueError("depths < 3 — the far-end truncation would pollute the fit")
    length_m = depths * orc["skin_depth_m"]
    width_m = length_m / 25.0
    mesh_dir = os.path.join(case_dir, mesh_name)
    os.makedirs(mesh_dir, exist_ok=True)
    for fname, text in rect_mesh_files(nx, ny, length_m, width_m).items():
        with open(os.path.join(mesh_dir, fname), "w", encoding="utf-8") as f:
            f.write(text)
    with open(os.path.join(case_dir, "case.sif"), "w", encoding="utf-8") as f:
        f.write(skin_slab_sif(frequency_hz=frequency_hz, conductivity_s_m=sigma,
                              mu_r=mu_r, mesh_name=mesh_name, line_file=line_file,
                              length_m=length_m, width_m=width_m))
    with open(os.path.join(case_dir, "ELMERSOLVER_STARTINFO"), "w", encoding="utf-8") as f:
        f.write("case.sif\n")
    return {
        "case_dir": case_dir,
        "sif": "case.sif",
        "mesh_name": mesh_name,
        "line_file": line_file,
        "length_m": length_m,
        "oracle": orc,
    }


def parse_line_profile(case_dir: str, line_file: str = "line.dat"):
    """Read a SaveLine output of the harmonic solve into a sorted list of
    (x_m, complex A). Columns per the ``.names`` sidecar: 4 = x, 7 = Re, 8 = Im.
    Returns the list, or None when the file is absent/unreadable."""
    path = os.path.join(case_dir, line_file)
    if not os.path.isfile(path):
        return None
    pts = []
    try:
        for ln in open(path, encoding="utf-8"):
            f = ln.split()
            if len(f) >= 8:
                pts.append((float(f[3]), complex(float(f[6]), float(f[7]))))
    except ValueError:
        return None
    pts.sort(key=lambda p: p[0])
    return pts or None


def fit_decay_length(points, x_min: float, x_max: float) -> dict:
    """Least-squares e-folding lengths of a complex exponential profile over
    [x_min, x_max]: ln|A| and (unwrapped) phase are both linear in x for the exact
    skin solution A₀·e^(−x/δ)·e^(−i·x/δ), each with slope −1/δ. Pure-Python (the
    gate helper — feed it :func:`parse_line_profile`'s points). Returns
    {decay_length_m, phase_length_m, n_points}. Raises ValueError with fewer than
    4 usable points."""
    sel = [(x, a) for x, a in points if x_min <= x <= x_max and abs(a) > 0.0]
    if len(sel) < 4:
        raise ValueError(f"only {len(sel)} usable points in [{x_min}, {x_max}]")
    xs = [x for x, _ in sel]
    ln_mag = [math.log(abs(a)) for _, a in sel]
    ph = [math.atan2(a.imag, a.real) for _, a in sel]
    for i in range(1, len(ph)):                        # unwrap
        while ph[i] - ph[i - 1] > math.pi:
            ph[i] -= 2.0 * math.pi
        while ph[i] - ph[i - 1] < -math.pi:
            ph[i] += 2.0 * math.pi

    def slope(ys):
        n = len(xs)
        mx = sum(xs) / n
        my = sum(ys) / n
        den = sum((x - mx) ** 2 for x in xs)
        return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den

    s_mag, s_ph = slope(ln_mag), slope(ph)
    if s_mag >= 0 or s_ph >= 0:
        raise ValueError("profile does not decay — not a skin-effect solution")
    return {"decay_length_m": -1.0 / s_mag, "phase_length_m": -1.0 / s_ph,
            "n_points": len(sel)}


# --- Tier B5: coupled induction heating (SIMULATION_NEXT) -----------------------
#
# Completes the skin-effect slab into a THERMAL answer: the harmonic
# MagnetoDynamics solve runs once (Before Simulation), MagnetoDynamicsCalcFields
# turns it into a time-averaged Joule loss field, and a transient HeatSolver
# integrates it with adiabatic walls. Two exact anchors:
#
#   P'' = omega^2*sigma*A0^2*delta/4  ( == R_s*|H0|^2/2 with H0 = A0*sqrt(2)/(mu*delta) )
#       — the total dissipation per unit driven area of a thick slab (>= ~5 delta),
#   dT_mean = P*t/(m*cp)              — the adiabatic energy balance.
#
# CalcFields also reports the integrated 'eddy current power' as a SaveScalars
# 'res:' global — the solved P the joule gate reads (lands ~0.03 % off the
# closed form on the default mesh).


def induction_heating_power(frequency_hz: float, conductivity_s_m: float,
                            mu_r: float, a_surface: float) -> float:
    """Exact dissipation per unit driven-surface area of a deep slab,
    P'' = omega^2*sigma*A0^2*delta/4 (identically R_s*|H0|^2/2)."""
    omega = 2.0 * math.pi * frequency_hz
    delta = skin_depth(frequency_hz, conductivity_s_m=conductivity_s_m,
                       mu_r=mu_r)["skin_depth_m"]
    return omega ** 2 * conductivity_s_m * a_surface ** 2 * delta / 4.0


def write_induction_heating_case(
    case_dir: str,
    *,
    frequency_hz: float = 1.0e4,
    conductivity_s_m: float | None = None,
    conductor: str | None = "copper",
    mu_r: float | None = None,
    a_surface: float | None = None,
    h_surface_a_m: float | None = None,
    density_kg_m3: float | None = None,
    cp_j_kgk: float | None = None,
    k_thermal: float | None = None,
    heat_duration_s: float = 0.01,
    n_steps: int = 20,
    depths: float = 5.3,
    nx: int = 100,
    ny: int = 2,
    mesh_name: str = "skin",
    scalars: str = "induct.dat",
) -> dict:
    """Write the coupled induction-heating slab: the same ``depths``-deep
    geometry as the skin-effect case, plus MagnetoDynamicsCalcFields (Joule
    heating) and a transient adiabatic HeatSolver driven through the Body Force
    ``Joule Heat = True`` idiom. The drive is the surface field ``h_surface_a_m``
    (peak A/m; for a coil, its ampere-turns per metre) or vector potential ``a_surface``
    (Wb/m, default 1e-3). Properties not given come from the conductor's card. Returns
    {case_dir, sif, mesh_name, scalars, length_m, width_m, oracle:{skin...}, p_area_w_m2,
    p_total_w_m, dt_mean_exact_k, heat_duration_s, properties, doubts: why the result will not
    hold, card: the conductor's, {} for one given by its numbers}. Raises ValueError on non-positive
    inputs or a slab too shallow for the closed form."""
    from . import materials
    from . import thermal as _thermal
    card = materials.get(conductor) if conductor else {}
    props = {"density_kg_m3": density_kg_m3, "cp_j_kgk": cp_j_kgk, "k_thermal": k_thermal}
    for name, field in (("density_kg_m3", "Density"), ("cp_j_kgk", "specific_heat"),
                        ("k_thermal", "thermal_conductivity")):
        if props[name] is None and field in card:
            props[name] = materials.card_value(card, field)
        if props[name] is None:
            raise ValueError(f"give {name}: {conductor!r} does not carry it")
    density_kg_m3, cp_j_kgk, k_thermal = props.values()
    _pl.positive(density_kg_m3=density_kg_m3, cp_j_kgk=cp_j_kgk, k_thermal=k_thermal, heat_duration_s=heat_duration_s)
    if n_steps < 2:
        raise ValueError("n_steps must be at least 2")
    if depths < 4.0:
        raise ValueError("depths < 4 — the closed-form P'' assumes a deep slab")
    named = _named(conductor, conductivity_s_m)
    orc = skin_depth(frequency_hz, conductivity_s_m, mu_r, named)
    sigma, mu_r = orc["conductivity_s_m"], orc["mu_r"]
    if a_surface is not None and h_surface_a_m is not None:
        raise ValueError("give a_surface or h_surface_a_m, not both")
    if h_surface_a_m is not None:          # H0 = A0 sqrt(2) / (mu delta)
        a_surface = h_surface_a_m * MU_0 * mu_r * orc["skin_depth_m"] / math.sqrt(2.0)
    elif a_surface is None:
        a_surface = 1.0e-3
    doubts = _thermal.property_doubts(named, names={"k": "k_thermal", "rho": "density_kg_m3", "cp": "cp_j_kgk"},
                                      k=k_thermal, rho=density_kg_m3, cp=cp_j_kgk)
    h0 = abs(a_surface) * math.sqrt(2.0) / (MU_0 * mu_r * orc["skin_depth_m"])
    if MU_0 * mu_r * h0 > _bh.saturation_t(mu_r):
        doubts.append(f"mu_r = {mu_r:g} at a surface field of {h0:.3g} A/m is {MU_0 * mu_r * h0:.3g} T, and steel saturates near 2 T: "
                      f"the skin is deeper and the heat less. Pass the mu_r it falls to there, about {max(1.0, 2.0 / (MU_0 * h0)):.2g}")
    doubts.append(_pl.outside("flux_density_t", MU_0 * h0, "the field at the surface"))
    length_m = depths * orc["skin_depth_m"]
    width_m = length_m / 25.0
    p_area = induction_heating_power(frequency_hz, sigma, mu_r, a_surface)
    p_total = p_area * width_m                       # W per unit depth (2-D)
    mass_cp = density_kg_m3 * cp_j_kgk * length_m * width_m
    dt_exact = p_total * heat_duration_s / mass_cp
    mesh_dir = os.path.join(case_dir, mesh_name)
    os.makedirs(mesh_dir, exist_ok=True)
    for fname, text in rect_mesh_files(nx, ny, length_m, width_m).items():
        with open(os.path.join(mesh_dir, fname), "w", encoding="utf-8") as f:
            f.write(text)
    sif = f"""Header
  Mesh DB "." "{mesh_name}"
End
Simulation
  Coordinate System = Cartesian 2D
  Simulation Type = Transient
  Timestep Intervals = {n_steps}
  Timestep Sizes = {heat_duration_s / n_steps:.10g}
  Timestepping Method = BDF
  BDF Order = 2
  Output Intervals = 0
End
Body 1
  Equation = 1
  Material = 1
  Body Force = 1
  Initial Condition = 1
End
Initial Condition 1
  Temperature = 0.0
End
Body Force 1
  Joule Heat = Logical True
End
Material 1
  Electric Conductivity = {sigma:.10g}
  Relative Permeability = {mu_r:.10g}
  Density = {density_kg_m3:.10g}
  Heat Conductivity = {k_thermal:.10g}
  Heat Capacity = {cp_j_kgk:.10g}
End
Equation 1
  Active Solvers(4) = 1 2 3 4
End
Solver 1
  Equation = MgDyn2DHarmonic
  Procedure = "MagnetoDynamics2D" "MagnetoDynamics2DHarmonic"
  Variable = Potential[Potential Re:1 Potential Im:1]
  Frequency = {frequency_hz:.10g}
  Exec Solver = Before Simulation
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
End
Solver 2
  Equation = CalcFields
  Procedure = "MagnetoDynamics" "MagnetoDynamicsCalcFields"
  Potential Variable = "Potential"
  Calculate Joule Heating = Logical True
  Exec Solver = Before Simulation
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
End
Solver 3
  Equation = Heat Equation
  Procedure = "HeatSolve" "HeatSolver"
  Variable = Temperature
  Stabilize = True
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
  Nonlinear System Max Iterations = 1
End
Solver 4
  Equation = SaveScalars
  Procedure = "SaveData" "SaveScalars"
  Filename = "{scalars}"
  Variable 1 = Temperature
  Operator 1 = "mean"
  Variable 2 = Temperature
  Operator 2 = "max"
End
Boundary Condition 1
  Target Boundaries(1) = 1
  Potential Re = {a_surface:.10g}
  Potential Im = 0.0
End
Boundary Condition 2
  Target Boundaries(1) = 2
  Potential Re = 0.0
  Potential Im = 0.0
End
"""
    with open(os.path.join(case_dir, "case.sif"), "w", encoding="utf-8") as f:
        f.write(sif)
    with open(os.path.join(case_dir, "ELMERSOLVER_STARTINFO"), "w", encoding="utf-8") as f:
        f.write("case.sif\n")
    return {
        "case_dir": case_dir,
        "sif": "case.sif",
        "mesh_name": mesh_name,
        "scalars": scalars,
        "length_m": length_m,
        "width_m": width_m,
        "oracle": orc,
        "p_area_w_m2": p_area,
        "p_total_w_m": p_total,
        "dt_mean_exact_k": dt_exact,
        "heat_duration_s": heat_duration_s,
        "properties": {"conductivity_s_m": sigma, "mu_r": mu_r, **props},
        "doubts": [w for w in doubts if w],
        "card": materials.get(named) if named else {},
    }


def parse_induction_scalars(case_dir: str, scalars: str = "induct.dat") -> dict | None:
    """Last SaveScalars row, with columns located via the ``.names`` sidecar
    (CalcFields appends its 'res:' globals after the requested variables, so
    positions are not fixed). Returns {t_mean_final_k, t_surface_final_k,
    eddy_power_w_m}, rises above the start, or None
    when the file/columns are absent."""
    path = os.path.join(case_dir, scalars)
    if not os.path.exists(path):
        return None
    names_path = path + ".names"
    cols = {}
    if os.path.exists(names_path):
        for ln in open(names_path, encoding="utf-8"):
            m = ln.strip()
            if ":" in m and m[0].isdigit():
                idx, label = m.split(":", 1)
                cols[label.strip().lower()] = int(idx) - 1
    rows = [ln.split() for ln in open(path, encoding="utf-8") if ln.strip()]
    if not rows:
        return None
    last = [float(v) for v in rows[-1]]
    t_idx = cols.get("mean: temperature", 0)
    p_idx = cols.get("res: eddy current power")
    peak = cols.get("max: temperature")
    out = {"t_mean_final_k": last[t_idx] if t_idx < len(last) else None,
           "t_surface_final_k": last[peak] if peak is not None and peak < len(last) else None,
           "eddy_power_w_m": (last[p_idx] if p_idx is not None
                              and p_idx < len(last) else None)}
    if out["t_mean_final_k"] is None:
        return None
    return out
