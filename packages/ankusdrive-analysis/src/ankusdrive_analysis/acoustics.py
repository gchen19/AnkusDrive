"""Acoustics screening — cavity modes, resonator tuning, wall attenuation.

Pure-Python, FreeCAD-free. A Tier-A screening estimator from
``docs/SIMULATION_NEXT.md``: the closed-form acoustics an enclosure / duct /
resonator design needs *before* any FEM. Four kinds under one tool:

- ``cavity_modes`` — rigid rectangular cavity eigenfrequencies
  f = (c/2)·√((n_x/L_x)² + (n_y/L_y)² + (n_z/L_z)²)            (exact)
- ``helmholtz`` — neck-on-volume resonator f = (c/2π)·√(A/(V·L_eff)),
  L_eff = L + 1.7·r (two flanged-end corrections)              (correlation ±10 %)
- ``mass_law`` — normal-incidence transmission loss of a limp wall
  TL = 20·log₁₀(f·m″) − 47 dB                                  (correlation ±3 dB)
- ``duct_cutoff`` — first cross-mode cutoff: rectangular f_c = c/(2·a),
  circular f_c = 1.8412·c/(π·d); below it only plane waves     (exact)

Fidelity is labeled per kind (``SIMULATION_NEXT.md`` contract): the exact rows
carry ``fidelity="exact"``; the correlations carry ``band_pct`` / ``band_db``.
The rigid-cavity modes double as the oracle the Elmer ``HelmholtzSolve``
acoustic FEM (Tier B1, ``acoustic_fem_submit`` — case builders at the bottom of
this module) is gated against. Lengths mm, temperatures °C.
"""
from __future__ import annotations

import glob
import math
import os

from . import plausibility
from ._digits import sig

# speed of sound in dry air: c = sqrt(gamma*R*T)
_GAMMA_AIR = 1.400
_R_AIR = 287.05  # J/kg/K


def speed_of_sound(t_ambient_c: float = 20.0) -> float:
    """c = √(γ·R·T) for dry air — 343.2 m/s at 20 °C (exact ideal-gas form)."""
    return math.sqrt(_GAMMA_AIR * _R_AIR * (t_ambient_c + 273.15))


def medium(c_m_s, rho_kg_m3=None, c_name: str = "c_m_s", rho_name: str = "rho") -> list:
    """Why no fluid carries sound at this speed, or none of this density does; empty if one can."""
    if why := [w for w in (plausibility.outside("sound_speed_m_s", c_m_s, c_name),
                           plausibility.outside("fluid_density_kg_m3", rho_kg_m3, rho_name)) if w]:
        return why
    if rho_kg_m3 is None:
        return []
    c, rho = float(c_m_s), float(rho_kg_m3)
    usual = f"Give both: air is {rho_name} 1.2, {c_name} 343; water 998 and 1480"
    # air left in place, or water in g/cm3. Not wider: hot hydrogen at 20 bar has 1.2 kg/m3 and 1534 m/s
    if (1.1 < rho < 1.3 or 0.99 <= rho <= 1.03) and 1400.0 < c <= 1500.0 or abs(rho - 1.204) < 1e-9 and 1400.0 < c < 2000.0:
        return [f"{rho_name} = {rho:.4g} kg/m3 is a gas's density and {c_name} = {c:.4g} m/s a liquid's speed of sound; only "
                f"hydrogen or helium at 10 to 20 bar has both. {usual}"]
    # water or sea water with air's c left in place. Not wider: warm liquid refrigerants have 976 to 1053 kg/m3 and 337 to 349 m/s
    if (995.0 <= rho <= 1000.5 or 1020.0 <= rho <= 1030.0) and any(
            abs(c - air) <= 1.0 for air in (331.3, 340.3, 343.2, 346.1)):
        return [f"{rho_name} = {rho:.4g} kg/m3 is a liquid's density and {c_name} = {c:.3g} m/s a gas's speed of sound. {usual}"]
    return []


def medium_unsure(c_m_s, rho_kg_m3, c_name: str = "c_m_s", rho_name: str = "rho") -> str | None:
    """Why nobody can say whether a fluid that ``medium`` lets pass is meant: a gas's density with a liquid's speed of
    sound, or the reverse, which few fluids have."""
    c, rho = float(c_m_s), float(rho_kg_m3)
    if 0.7 < rho < 1.5 and c > 1400.0:
        what = "a gas's density with a liquid's speed of sound, which only hot hydrogen or helium under pressure has"
    elif rho > 800.0 and 320.0 < c < 360.0:
        what = "a liquid's density with a gas's speed of sound, which only warm refrigerants and bubbly liquids have"
    else:
        return None
    return f"{rho_name} = {rho:.4g} kg/m3 and {c_name} = {c:.4g} m/s is {what}. Air is 1.2 and 343, water 998 and 1480"


def friction_layer_m(f_hz: float, c_m_s: float) -> float:
    """Thickness of the viscous layer sound drags along a wall, sqrt(nu / pi f), in air or a liquid."""
    return math.sqrt((1.5e-5 if c_m_s < 1000.0 else 1.0e-6) / (math.pi * f_hz))


def sound_dies_out(f_hz: float, c_m_s: float) -> str | None:
    """Why no wave runs at this frequency: with a friction layer over a tenth of the wavelength the
    fluid's own viscosity takes most of it within one wave (Stokes), from 0.25 GHz in air."""
    if 10.0 * friction_layer_m(f_hz, c_m_s) <= c_m_s / f_hz:
        return None
    return (f"{f_hz:.3g} Hz is past where this fluid carries sound: its viscosity damps the wave out within one wavelength, "
            f"{1e9 * c_m_s / f_hz:.2g} nm. Check the units of the frequency and the size")


def room_no_box(sizes_m, c_m_s: float, sizes: str) -> str | None:
    """Why a room of these sides is no closed rigid box: its first mode, c/2L, is under 1 Hz
    (170 m of air; 0.2 Hz for a pipe, up to 5 m wide and over 20 times as long), where any door or duct lets the
    pressure out, or the wall's friction layer fills its narrowest side."""
    f = c_m_s / (2.0 * max(sizes_m))
    long, *rest = sorted(sizes_m, reverse=True)
    if f < (0.2 if rest and rest[0] <= 5.0 and long > 20.0 * rest[0] else 1.0):
        return (f"the first resonance is at {f:.2g} Hz: no room of that size is closed and rigid. "
                f"Check the unit: {sizes}")
    layer = friction_layer_m(f, c_m_s)
    if min(sizes_m) / 2.0 < layer:
        return (f"the narrowest side, {1e3 * min(sizes_m):.2g} mm, is filled by the wall's friction layer, {1e3 * layer:.2g} mm at "
                f"{f:.3g} Hz: the air sticks and nothing resonates. Check the unit: {sizes}")
    return None


def _cavity_modes(lx_m, ly_m, lz_m, c, n_modes):
    """All (n_x,n_y,n_z) rigid-wall eigenfrequencies up to n_modes, ascending."""
    modes = []
    n_max = 8  # indices beyond this are far past any screening interest
    for nx in range(n_max + 1):
        for ny in range(n_max + 1):
            for nz in range(n_max + 1):
                if nx == ny == nz == 0:
                    continue
                f = (c / 2.0) * math.sqrt(
                    (nx / lx_m) ** 2 + (ny / ly_m) ** 2 + (nz / lz_m) ** 2)
                modes.append((f, [nx, ny, nz]))
    modes.sort(key=lambda m: m[0])
    return modes[:n_modes]


def acoustic_screen(
    kind: str,
    # cavity_modes
    lx_mm: float | None = None,
    ly_mm: float | None = None,
    lz_mm: float | None = None,
    n_modes: int = 10,
    # helmholtz
    neck_area_mm2: float | None = None,
    neck_length_mm: float | None = None,
    cavity_volume_mm3: float | None = None,
    # mass_law
    frequency_hz: float | None = None,
    surface_density_kg_m2: float | None = None,
    # duct_cutoff
    duct_width_mm: float | None = None,
    duct_diameter_mm: float | None = None,
    # shared
    t_ambient_c: float = 20.0,
    c_m_s: float | None = None,
) -> dict:
    """Closed-form acoustics screen (no solver) — see the module docstring for the
    four kinds and their formulas.

    ``kind``: 'cavity_modes' (needs lx/ly/lz_mm; returns the lowest ``n_modes``
    rigid-cavity eigenfrequencies with their [n_x,n_y,n_z] indices — exact, and
    the oracle the acoustic_fem_submit solve is gated against) | 'helmholtz' (neck_area_mm2,
    neck_length_mm, cavity_volume_mm3; flanged end correction L_eff = L + 1.7·r —
    ±10 %) | 'mass_law' (frequency_hz, surface_density_kg_m2; limp-wall
    normal-incidence TL — ±3 dB, and +6 dB per doubling of f or m″) |
    'duct_cutoff' (duct_width_mm or duct_diameter_mm; below f_c only plane waves
    propagate — exact). Sound speed from dry air at ``t_ambient_c`` unless
    ``c_m_s`` is given.

    Returns {kind, c_m_s, fidelity, band_pct, band_db, valid_range_ok, warnings,
    escalate_to} plus per kind: cavity_modes → {modes:[{f_hz, n}], f_fundamental_hz};
    helmholtz → {f_resonance_hz, neck_radius_mm, l_eff_mm}; mass_law → {tl_db,
    fm_product}; duct_cutoff → {f_cutoff_hz, geometry}. Raises ValueError on an
    unknown kind, missing inputs for the kind, or non-positive dimensions."""
    plausibility.positive(lx_mm=lx_mm, ly_mm=ly_mm, lz_mm=lz_mm, neck_area_mm2=neck_area_mm2, neck_length_mm=neck_length_mm,
                          cavity_volume_mm3=cavity_volume_mm3, frequency_hz=frequency_hz, c_m_s=c_m_s,
                          surface_density_kg_m2=surface_density_kg_m2, duct_width_mm=duct_width_mm, duct_diameter_mm=duct_diameter_mm)
    warnings: list[str] = []
    if c_m_s is not None:
        c = float(c_m_s)
        warnings += medium(c)
    else:
        if not -273.15 < t_ambient_c < math.inf:
            raise ValueError(f"t_ambient_c = {t_ambient_c:g} must be over absolute zero, -273.15 C")
        c = speed_of_sound(t_ambient_c)
        if not -190.0 <= t_ambient_c <= 1000.0:      # liquid below; above, gamma falls and c is 4 % high
            warnings.append(f"t_ambient_c = {t_ambient_c:g} C is outside -190 to 1000 C, where air is a gas of "
                            "constant specific heat: give c_m_s")
    out = {
        "kind": kind,
        "c_m_s": round(c, 2),
        "band_pct": None,
        "band_db": None,
        # the Tier-B1 higher-order twin: the Elmer HelmholtzSolve FEM, whose
        # gates are exactly these screens (duct standing wave, cavity modes).
        "escalate_to": "acoustic_fem_submit",
    }

    if kind == "cavity_modes":
        if not (lx_mm and ly_mm and lz_mm) or min(lx_mm, ly_mm, lz_mm) <= 0:
            raise ValueError("cavity_modes needs positive lx_mm, ly_mm, lz_mm")
        if n_modes < 1:
            raise ValueError("n_modes must be >= 1")
        modes = _cavity_modes(lx_mm / 1e3, ly_mm / 1e3, lz_mm / 1e3, c, n_modes)
        out["fidelity"] = "exact"
        out["modes"] = [{"f_hz": round(f, 3), "n": n} for f, n in modes]
        out["f_fundamental_hz"] = round(modes[0][0], 3)
        if why := room_no_box([v / 1e3 for v in (lx_mm, ly_mm, lz_mm)], c, "lx_mm, ly_mm and lz_mm are in millimetres"):
            warnings.append(why)

    elif kind == "helmholtz":
        if not (neck_area_mm2 and neck_length_mm and cavity_volume_mm3) or \
                min(neck_area_mm2, neck_length_mm, cavity_volume_mm3) <= 0:
            raise ValueError(
                "helmholtz needs positive neck_area_mm2, neck_length_mm, "
                "cavity_volume_mm3")
        a_m2 = neck_area_mm2 * 1e-6
        v_m3 = cavity_volume_mm3 * 1e-9
        r_m = math.sqrt(a_m2 / math.pi)          # equivalent circular neck
        l_eff = neck_length_mm / 1e3 + 1.7 * r_m  # two flanged ends (0.85·r each)
        f = (c / (2.0 * math.pi)) * math.sqrt(a_m2 / (v_m3 * l_eff))
        out["fidelity"] = "correlation"
        out["band_pct"] = 10.0
        out["f_resonance_hz"] = round(f, 3)
        out["neck_radius_mm"] = sig(r_m * 1e3, 4)
        out["l_eff_mm"] = sig(l_eff * 1e3, 4)
        # lumped model needs the resonator small vs wavelength
        wavelength_m = c / f
        if v_m3 ** (1.0 / 3.0) > wavelength_m / 4.0:
            warnings.append(
                "cavity dimension is not small vs wavelength/4 — the lumped "
                "Helmholtz model degrades toward a cavity-mode problem")
        if a_m2 * l_eff > 0.5 * v_m3:                # lowers f by 1/6 of the ratio (Rayleigh): the band is 10 %
            warnings.append(
                f"the neck holds {a_m2 * l_eff / v_m3:.2g} times the air of cavity_volume_mm3 = {cavity_volume_mm3:g}: "
                "that is a pipe, not a resonator. Check the unit: a litre is 1e6 mm3")
        layer = friction_layer_m(f, c)
        if r_m < layer:
            warnings.append(
                f"the neck's radius, {r_m * 1e3:.2g} mm, is inside the wall's friction layer, {layer * 1e3:.2g} mm at "
                f"{f:.3g} Hz: the motion is damped out and nothing resonates. Check the units: mm, mm2 and mm3")

    elif kind == "mass_law":
        if not (frequency_hz and surface_density_kg_m2) or \
                min(frequency_hz, surface_density_kg_m2) <= 0:
            raise ValueError(
                "mass_law needs positive frequency_hz, surface_density_kg_m2")
        fm = frequency_hz * surface_density_kg_m2
        tl = 20.0 * math.log10(fm) - 47.0
        out["fidelity"] = "correlation"
        out["band_db"] = 3.0
        out["tl_db"] = round(tl, 2)
        out["fm_product"] = round(fm, 3)
        if tl < 0:
            warnings.append(
                "f·m″ below the mass-law floor (TL < 0 dB) — the wall is "
                "acoustically transparent at this frequency; the law does not apply")
        else:
            warnings.extend(
                [] if tl < 60 else
                ["TL > 60 dB — flanking/coincidence limits real walls below "
                 f"the mass-law line. surface_density_kg_m2 = {surface_density_kg_m2:g} "
                 "is density times thickness: 2 mm of steel is 15.7"])

    elif kind == "duct_cutoff":
        if duct_width_mm is not None and duct_diameter_mm is not None:
            raise ValueError("give duct_width_mm OR duct_diameter_mm, not both")
        if duct_width_mm is not None:
            if duct_width_mm <= 0:
                raise ValueError("duct_width_mm must be > 0")
            f_c = c / (2.0 * duct_width_mm / 1e3)
            out["geometry"] = "rectangular"
        elif duct_diameter_mm is not None:
            if duct_diameter_mm <= 0:
                raise ValueError("duct_diameter_mm must be > 0")
            # first asymmetric mode of a rigid circular duct: ka = 1.8412
            f_c = 1.8412 * c / (math.pi * duct_diameter_mm / 1e3)
            out["geometry"] = "circular"
        else:
            raise ValueError("duct_cutoff needs duct_width_mm or duct_diameter_mm")
        out["fidelity"] = "exact"
        out["f_cutoff_hz"] = round(f_c, 3)
        name = "duct_width_mm" if duct_width_mm is not None else "duct_diameter_mm"
        size = duct_width_mm if duct_width_mm is not None else duct_diameter_mm
        layer = friction_layer_m(100.0, c)           # a probe tube, 0.5 mm, still carries sound
        if size / 2e3 < layer:
            warnings.append(
                f"{name} = {size:g} is a bore filled by the wall's friction layer, {layer * 1e3:.2g} mm at 100 Hz: "
                "sound is damped out in it. Check the unit: it is in millimetres")
        if why := room_no_box([size / 1e3], c, f"{name} is in millimetres"):
            warnings.append(why)

    else:
        raise ValueError(
            f"unknown kind {kind!r}; choose from ['cavity_modes', 'duct_cutoff', "
            "'helmholtz', 'mass_law']")

    out["warnings"] = warnings
    out["valid_range_ok"] = not warnings
    return out


# --- Tier B1: Elmer HelmholtzSolve cases (SIMULATION_NEXT) -------------------
#
# Two driven-Helmholtz cases whose gates are the exact screens above:
#
# - duct: a 1-D closed duct driven p=1 at x=0, rigid at x=L. Exact field
#   p(x) = cos(k(L-x))/cos(kL), so the rigid-end pressure 1/cos(kL) is a
#   machine-tight oracle (drive off-resonance: kL away from pi/2 + n*pi).
# - cavity: a 2-D rigid rectangular cavity driven by a Wave Flux patch on a
#   corner of the left edge (a flux source keeps the homogeneous problem
#   ALL-rigid, so the resonances are exactly the acoustic_screen cavity modes).
#   A Scanning sweep tabulates the in-phase response A(f); A flips sign through
#   each eigenfrequency, and interpolating the zero of 1/A against f**2 (the
#   response is ~C/(f_n**2 - f**2)) localizes f_n to well under the sweep step.
#
# Case generation is pure-Python (testable without Elmer); the solve needs the
# ElmerSolver binary and runs through acoustic_fem_submit.

def duct_end_pressure(kl: float) -> float:
    """Exact rigid-end pressure of the driven closed duct: p(L)/p(0) = 1/cos(kL)."""
    return 1.0 / math.cos(kl)


def duct_elements(kl: float, tol: float = 0.002) -> int:
    """Linear elements that hold the duct's end pressure to ``tol``: the discrete wave runs
    kL·(kh)²/24 ahead over the length, and 1/cos(kL) magnifies that by |tan(kL)|."""
    return math.ceil(kl * math.sqrt(kl * max(1.0, abs(math.tan(kl))) / (24.0 * tol)))


def duct_mean_pressure(kl: float) -> float:
    """Exact domain mean of the duct standing wave: sin(kL)/(kL*cos(kL))."""
    return math.sin(kl) / (kl * math.cos(kl))


def helmholtz_duct_mesh_files(n_elements: int, length_m: float) -> dict:
    """Native Elmer 1-D line mesh: tag 1 = driven end x=0, tag 2 = rigid end x=L."""
    n_nodes = n_elements + 1
    nodes = "".join(
        f"{i} -1 {(i - 1) * length_m / n_elements:.10g} 0.0 0.0\n"
        for i in range(1, n_nodes + 1))
    elements = "".join(
        f"{e} 1 202 {e} {e + 1}\n" for e in range(1, n_elements + 1))
    boundary = f"1 1 1 0 101 1\n2 2 {n_elements} 0 101 {n_nodes}\n"
    header = f"{n_nodes} {n_elements} 2\n2\n101 2\n202 {n_elements}\n"
    return {"mesh.header": header, "mesh.nodes": nodes,
            "mesh.elements": elements, "mesh.boundary": boundary}


def write_helmholtz_duct_case(
    case_dir: str,
    *,
    length_m: float = 1.0,
    kl: float = 2.0,
    n_elements: int = 200,
    c_m_s: float = 343.0,
    mesh_name: str = "duct",
    scalars: str = "duct.dat",
) -> dict:
    """Write the driven closed-duct Helmholtz case. ``kl`` sets the drive
    frequency f = kL*c/(2*pi*L); keep it away from the quarter-wave resonances
    (pi/2 + n*pi) where the exact answer diverges. Returns {case_dir, sif,
    mesh_db, scalars, frequency_hz, kl, p_end_exact, p_mean_exact}."""
    if length_m <= 0 or n_elements < 8 or c_m_s <= 0:
        raise ValueError("need length_m > 0, n_elements >= 8, c_m_s > 0")
    if abs(math.cos(kl)) < 0.05:
        raise ValueError(f"kl = {kl:g} is within 5% of a duct resonance — "
                         "the exact oracle diverges there; pick another kl")
    need = duct_elements(kl)
    if need > 200000:
        raise ValueError(f"kl = {kl:g} needs {need} elements (limit 200000); lower kl")
    n_elements = max(n_elements, need)
    frequency_hz = kl * c_m_s / (2.0 * math.pi * length_m)
    mesh_dir = os.path.join(case_dir, mesh_name)
    os.makedirs(mesh_dir, exist_ok=True)
    for name, content in helmholtz_duct_mesh_files(n_elements, length_m).items():
        with open(os.path.join(mesh_dir, name), "w", encoding="utf-8") as f:
            f.write(content)
    sif = f"""Header
  Mesh DB "." "{mesh_name}"
End

Simulation
  Coordinate System = Cartesian 1D
  Simulation Type = Steady State
  Steady State Max Iterations = 1
  Output Intervals = 0
  Frequency = {frequency_hz:.10g}
End

Body 1
  Equation = 1
  Material = 1
End

Equation 1
  Active Solvers(1) = 1
End

Material 1
  Density = 1.205
  Sound Speed = {c_m_s:.10g}
End

Solver 1
  Equation = Helmholtz Equation
  Procedure = "HelmholtzSolve" "HelmholtzSolver"
  Variable = Pressure
  Variable Dofs = 2
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
End

Solver 2
  Equation = SaveScalars
  Procedure = "SaveData" "SaveScalars"
  Filename = "{scalars}"
  Variable 1 = Pressure 1
  Operator 1 = "boundary mean"
  Variable 2 = Pressure 2
  Operator 2 = "boundary mean"
  Variable 3 = Pressure 1
  Operator 3 = "mean"
End

Boundary Condition 1
  Target Boundaries(1) = 1
  Pressure 1 = 1.0
  Pressure 2 = 0.0
End

Boundary Condition 2
  Target Boundaries(1) = 2
  Save Scalars = True
End
"""
    with open(os.path.join(case_dir, "case.sif"), "w", encoding="utf-8") as f:
        f.write(sif)
    with open(os.path.join(case_dir, "ELMERSOLVER_STARTINFO"), "w", encoding="utf-8") as f:
        f.write("case.sif\n")
    return {
        "case_dir": case_dir,
        "sif": "case.sif",
        "mesh_db": mesh_name,
        "scalars": scalars,
        "frequency_hz": frequency_hz,
        "kl": kl,
        "n_elements": n_elements,
        "p_end_exact": duct_end_pressure(kl),
        "p_mean_exact": duct_mean_pressure(kl),
    }


def parse_helmholtz_duct(case_dir: str, scalars: str = "duct.dat") -> dict | None:
    """Last SaveScalars row -> {p_end_re, p_end_im, p_mean_re}. None if absent."""
    path = os.path.join(case_dir, scalars)
    if not os.path.exists(path):
        hits = glob.glob(os.path.join(case_dir, scalars + "*"))
        hits = [h for h in hits if not h.endswith(".names")]
        if not hits:
            return None
        path = hits[0]
    rows = [ln.split() for ln in open(path, encoding="utf-8") if ln.strip()]
    if not rows:
        return None
    last = [float(v) for v in rows[-1]]
    return {"p_end_re": last[0], "p_end_im": last[1], "p_mean_re": last[2]}


def helmholtz_cavity_mesh_files(
    lx_m: float, ly_m: float, nx: int, ny: int, drive_fraction: float = 0.125,
) -> dict:
    """Native Elmer 2-D quad mesh of the rectangular cavity. Boundary tag 1 is
    the Wave Flux drive patch (the bottom ``drive_fraction`` of the left edge —
    off-center so oblique modes are excited too); tag 3 is a one-element probe
    at the far corner (Lx, Ly) — a corner is never on a nodal line and keeps a
    fixed sign per mode, so the in-phase probe flips sign cleanly through each
    resonance; tag 2 is every other rigid wall."""
    nnx, nny = nx + 1, ny + 1

    def nid(i, j):
        return j * nnx + i + 1

    def parent(i, j):
        return j * nx + i + 1

    nodes = []
    for j in range(nny):
        for i in range(nnx):
            nodes.append(
                f"{nid(i, j)} -1 {i * lx_m / nx:.10g} {j * ly_m / ny:.10g} 0.0\n")
    elements = []
    eid = 0
    for j in range(ny):
        for i in range(nx):
            eid += 1
            elements.append(
                f"{eid} 1 404 {nid(i, j)} {nid(i + 1, j)} "
                f"{nid(i + 1, j + 1)} {nid(i, j + 1)}\n")
    boundary, bid = [], 0
    drive_n = max(2, int(round(ny * drive_fraction)))
    for j in range(ny):           # left edge: drive patch then rigid
        bid += 1
        tag = 1 if j < drive_n else 2
        boundary.append(f"{bid} {tag} {parent(0, j)} 0 202 {nid(0, j)} {nid(0, j + 1)}\n")
    for j in range(ny):           # right edge; top element is the corner probe
        bid += 1
        tag = 3 if j == ny - 1 else 2
        boundary.append(f"{bid} {tag} {parent(nx - 1, j)} 0 202 {nid(nx, j)} {nid(nx, j + 1)}\n")
    for i in range(nx):           # bottom + top edges
        bid += 1
        boundary.append(f"{bid} 2 {parent(i, 0)} 0 202 {nid(i, 0)} {nid(i + 1, 0)}\n")
        bid += 1
        boundary.append(f"{bid} 2 {parent(i, ny - 1)} 0 202 {nid(i, ny)} {nid(i + 1, ny)}\n")
    header = f"{nnx * nny} {nx * ny} {bid}\n2\n202 {bid}\n404 {nx * ny}\n"
    return {"mesh.header": header, "mesh.nodes": "".join(nodes),
            "mesh.elements": "".join(elements), "mesh.boundary": "".join(boundary)}


def _frequency_table(freqs) -> str:
    """A tabulated Elmer dependency: Frequency = Variable time, evaluated at the
    integer scan steps 1..N -> exactly the listed frequencies."""
    rows = "".join(f"      {i + 1}.0 {f:.10g}\n" for i, f in enumerate(freqs))
    return f"Variable time\n    Real\n{rows}    End"


def write_helmholtz_cavity_case(
    case_dir: str,
    *,
    lx_m: float = 0.5,
    ly_m: float = 0.4,
    nx: int = 50,
    ny: int = 40,
    mode_nx: int = 1,
    mode_ny: int = 0,
    span_pct: float = 8.0,
    n_steps: int = 13,
    c_m_s: float = 343.0,
    mesh_name: str = "cav",
    scalars: str = "cav.dat",
) -> dict:
    """Write the flux-driven cavity sweep around the exact (mode_nx, mode_ny)
    rigid-cavity eigenfrequency (from the same closed form acoustic_screen
    uses). The sweep spans ±span_pct% in n_steps Scanning steps; sweep points
    avoid landing exactly on the eigenvalue (singular matrix). Returns
    {case_dir, sif, mesh_db, scalars, f_exact_hz, freqs, mode}."""
    if min(lx_m, ly_m) <= 0 or nx < 8 or ny < 8:
        raise ValueError("need positive lx_m/ly_m and nx, ny >= 8")
    if mode_nx < 0 or mode_ny < 0 or mode_nx + mode_ny == 0:
        raise ValueError("mode_nx/mode_ny must be >= 0 with at least one > 0")
    if n_steps < 5:
        raise ValueError("n_steps must be >= 5 to bracket the resonance")
    f_exact = (c_m_s / 2.0) * math.hypot(mode_nx / lx_m, mode_ny / ly_m)
    # the sweep finds whichever mode it crosses: keep every other one outside the window
    f_max = f_exact * (1.0 + 2.5 * span_pct / 100.0)
    gap = min((abs(f / f_exact - 1.0)
               for i in range(int(2 * f_max * lx_m / c_m_s) + 1) for j in range(int(2 * f_max * ly_m / c_m_s) + 1)
               for f in [(c_m_s / 2.0) * math.hypot(i / lx_m, j / ly_m)]
               if i + j and abs(f / f_exact - 1.0) > 1e-6), default=1.0)
    if gap < 0.003:
        raise ValueError(f"another mode lies {gap:.2%} from ({mode_nx}, {mode_ny}): this sweep cannot tell them "
                         "apart; acoustic_screen(kind='cavity_modes') gives both exactly")
    span = min(span_pct / 100.0, 0.4 * gap)
    # bilinear elements put a mode (kh)²/24 high: 40 per wavelength is 0.1 %
    nx, ny = max(nx, 20 * mode_nx), max(ny, 20 * mode_ny)
    # even n_steps straddles f_exact without ever evaluating exactly on it
    n_steps += (n_steps % 2 == 1)
    freqs = [f_exact * (1.0 - span + 2.0 * span * i / (n_steps - 1))
             for i in range(n_steps)]
    mesh_dir = os.path.join(case_dir, mesh_name)
    os.makedirs(mesh_dir, exist_ok=True)
    for name, content in helmholtz_cavity_mesh_files(lx_m, ly_m, nx, ny).items():
        with open(os.path.join(mesh_dir, name), "w", encoding="utf-8") as f:
            f.write(content)
    sif = f"""Header
  Mesh DB "." "{mesh_name}"
End

Simulation
  Coordinate System = Cartesian 2D
  Simulation Type = Scanning
  Timestep Intervals = {n_steps}
  Output Intervals = 0
  Frequency = {_frequency_table(freqs)}
End

Body 1
  Equation = 1
  Material = 1
End

Equation 1
  Active Solvers(1) = 1
End

Material 1
  Density = 1.205
  Sound Speed = {c_m_s:.10g}
End

Solver 1
  Equation = Helmholtz Equation
  Procedure = "HelmholtzSolve" "HelmholtzSolver"
  Variable = Pressure
  Variable Dofs = 2
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
End

Solver 2
  Equation = SaveScalars
  Procedure = "SaveData" "SaveScalars"
  Filename = "{scalars}"
  Variable 1 = Pressure 1
  Operator 1 = "boundary mean"
End

Boundary Condition 1
  Target Boundaries(1) = 1
  Wave Flux 1 = 1.0
  Wave Flux 2 = 0.0
End

Boundary Condition 2
  Target Boundaries(1) = 3
  Save Scalars = True
End
"""
    with open(os.path.join(case_dir, "case.sif"), "w", encoding="utf-8") as f:
        f.write(sif)
    with open(os.path.join(case_dir, "ELMERSOLVER_STARTINFO"), "w", encoding="utf-8") as f:
        f.write("case.sif\n")
    return {
        "case_dir": case_dir,
        "sif": "case.sif",
        "mesh_db": mesh_name,
        "scalars": scalars,
        "f_exact_hz": f_exact,
        "freqs": freqs,
        "mode": [mode_nx, mode_ny],
    }


def parse_helmholtz_cavity(case_dir: str, scalars: str = "cav.dat") -> list | None:
    """SaveScalars sweep rows -> [(response, frequency_hz), ...]. The 'max abs'
    operator keeps the sign of the extreme value — exactly what the resonance
    locator needs. None when the file is absent/empty."""
    path = os.path.join(case_dir, scalars)
    if not os.path.exists(path):
        hits = glob.glob(os.path.join(case_dir, scalars + "*"))
        hits = [h for h in hits if not h.endswith(".names")]
        if not hits:
            return None
        path = hits[0]
    rows = []
    for ln in open(path, encoding="utf-8"):
        parts = ln.split()
        if len(parts) >= 2:
            rows.append((float(parts[0]), float(parts[1])))
    return rows or None


def _tet_points(x):
    """(shape functions, their gradients, volume weight) of 10-node tetrahedra ``x`` (m x 10 x 3)
    at each Gauss point of the cube folded onto the tet."""
    import numpy as np
    pairs = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
    dL = np.array([[-1.0, -1.0, -1.0], [1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]])
    g, w = np.polynomial.legendre.leggauss(4)
    g, w = (g + 1) / 2, w / 2
    for a, wa in zip(g, w):
        for b, wb in zip(g, w):
            for c, wc in zip(g, w):
                r, s, t = a, b * (1 - a), c * (1 - a) * (1 - b)
                L = np.array([1 - r - s - t, r, s, t])
                N = np.concatenate([L * (2 * L - 1), [4 * L[i] * L[j] for i, j in pairs]])
                dN = np.concatenate([(4 * L - 1)[:, None] * dL, [4 * (L[i] * dL[j] + L[j] * dL[i]) for i, j in pairs]])
                J = np.einsum("nd,enx->edx", dN, x)
                yield N, dN, J, np.linalg.det(J) * wa * wb * wc * (1 - a) ** 2 * (1 - b)


def tet_volume(nodes, tets) -> float:
    """Volume of a 10-node tetrahedral mesh; 0 when an element is folded over, which a solve
    would not show."""
    import numpy as np
    dets = np.array([d for *_, d in _tet_points(np.asarray(nodes, float)[np.asarray(tets, int)])])
    return 0.0 if dets.min() * dets.max() <= 0 else float(abs(dets.sum()))


def body_modes(nodes, tets, c_m_s: float, n_modes: int, open_nodes=()) -> list:
    """Lowest acoustic eigenfrequencies (Hz) of an air volume with rigid walls, and p = 0 on
    ``open_nodes``: K p = (ω/c)² M p on 10-node tetrahedra, curved sides included. ``nodes``
    is n x 3 in metres; ``tets`` m x 10, corners then the mid-sides 01 12 20 03 13 23. The
    zero mode of a closed volume (uniform pressure) is left out."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import eigsh
    nodes, tets = np.asarray(nodes, float), np.asarray(tets, int)
    K, M = np.zeros((len(tets), 10, 10)), np.zeros((len(tets), 10, 10))
    for N, dN, J, det in _tet_points(nodes[tets]):
        G = np.einsum("edx,nx->end", np.linalg.inv(J), dN)
        K += np.einsum("end,emd,e->enm", G, G, np.abs(det))
        M += np.einsum("n,m,e->enm", N, N, np.abs(det))
    i, j = np.repeat(tets, 10, axis=1).ravel(), np.tile(tets, 10).ravel()
    n = len(nodes)
    keep = np.setdiff1d(np.unique(tets), np.asarray(list(open_nodes), int))
    K, M = (coo_matrix((v.ravel(), (i, j)), shape=(n, n)).tocsc()[keep][:, keep] for v in (K, M))
    scale = 1.0 / float(np.ptp(nodes, axis=0).max()) ** 2
    lam = np.sort(eigsh(K, k=n_modes + 1, M=M, sigma=-scale, return_eigenvectors=False))
    lam = lam[lam > 1e-6 * scale][:n_modes]
    return [float(c_m_s * math.sqrt(v) / (2.0 * math.pi)) for v in lam]


def locate_resonance(rows) -> float | None:
    """Eigenfrequency from a swept in-phase response: A(f) ~ C/(f_n**2 - f**2)
    flips sign through f_n, so 1/A is ~linear in f**2 there — interpolate its
    zero on the sign-flip pair with the largest response magnitude. Returns the
    f_n estimate in Hz, or None if no flip was captured."""
    best, best_mag = None, 0.0
    for (a1, f1), (a2, f2) in zip(rows, rows[1:]):
        if a1 == 0.0 or a2 == 0.0 or (a1 > 0) == (a2 > 0):
            continue
        mag = min(abs(a1), abs(a2))
        if mag > best_mag:
            best_mag = mag
            x1, x2 = f1 * f1, f2 * f2
            y1, y2 = 1.0 / a1, 1.0 / a2
            best = math.sqrt(x1 - y1 * (x2 - x1) / (y2 - y1))
    return best
