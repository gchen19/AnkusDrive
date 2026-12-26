"""Random-vibration response off a modal run — Miles' equation, no new solver.

Pure-Python, FreeCAD-free. The structural-extension member of simulation family 5
(``docs/SIMULATION_TOOLS.md``) that needs *no* external solver: it layers PSD
(power-spectral-density) math on top of the modal frequencies the existing
``fem_modal`` / ``fem_modal_results`` path already produces. Because the modal
solve has already run, there is nothing to background here — this is a closed-form
post-process (no ``jobs.py``), the lowest-risk first PR of the P2 tier.

Model — Miles' equation. A single-DOF resonator at natural frequency ``f_n`` with
amplification (quality factor) ``Q``, driven by a base-acceleration PSD that is
``W`` (g²/Hz) at ``f_n``, has a 1-σ (RMS) acceleration response

    GRMS = sqrt( (π/2) · f_n · W · Q ).

A real part has several modes; treating each as an independent SDOF resonator and
combining by SRSS gives ``rms_g = sqrt(Σ_i (π/2)·f_i·W(f_i)·Q)`` — which collapses
to Miles exactly for one dominant mode. The PSD level at each mode is read from the
profile by **log-log interpolation** (the convention for vibration specs: constant
dB/octave segments), and is **zero outside the profile's frequency band** — a mode
stiffened above the excitation band escapes resonant drive, which is the whole
point of the ruggedization rule "push the first mode above the test band."

Units: frequencies Hz, PSD g²/Hz, response g (RMS). Optional modal stress coupling
(``modal_stress_mpa_per_g``) converts the g response to an RMS / 3-σ stress. See
``docs/SIMULATION_EXAMPLES.md`` §5 for the worked toy (f_n=312 Hz, W=0.01, Q=10 →
GRMS = 7.0 g).
"""
from __future__ import annotations

import math
import os
import re

from . import material_trust, plausibility
from ._digits import sig

_HALF_PI = math.pi / 2.0
TOP_Q = 1e10                        # silicon and sapphire near absolute zero; a quartz crystal has 1e7


def _normalize_profile(psd_profile) -> list:
    """Validate + sort a PSD profile into ascending [(hz, g2_hz), ...] tuples.
    Accepts dicts ({"hz":..,"g2_hz":..}) or 2-sequences. Raises ValueError if
    empty or if any breakpoint has a non-positive frequency."""
    pts = []
    for bp in psd_profile or []:
        if isinstance(bp, dict):
            f, w = bp["hz"], bp["g2_hz"]
        else:
            f, w = bp[0], bp[1]
        f, w = float(f), float(w)
        plausibility.positive(**{"PSD breakpoint frequency": f})
        if not 0.0 <= w < math.inf:
            raise ValueError(f"a PSD level is in g2/Hz and cannot be {w}")
        pts.append((f, w))
    if not pts:
        raise ValueError("psd_profile must have at least one breakpoint")
    pts.sort(key=lambda p: p[0])
    return pts


def psd_at(psd_profile, f_hz: float) -> float:
    """PSD level (g²/Hz) at ``f_hz`` from a breakpoint profile.

    Log-log interpolation between adjacent breakpoints (constant slope per octave,
    the vibration-spec convention); falls back to linear when a segment endpoint is
    non-positive. A single-breakpoint profile is a flat PSD at that level for all
    frequencies. With ≥2 breakpoints the profile defines a band [f_min, f_max] and
    the level is **0 outside it** (no specified excitation = no resonant drive)."""
    pts = _normalize_profile(psd_profile)
    if len(pts) == 1:                                # single point -> flat everywhere
        return pts[0][1]
    f_min, f_max = pts[0][0], pts[-1][0]
    if f_hz < f_min or f_hz > f_max:                 # outside the specified band
        return 0.0
    for (f0, w0), (f1, w1) in zip(pts, pts[1:]):
        if f0 <= f_hz <= f1:
            if f1 == f0:
                return w1
            if w0 <= 0 or w1 <= 0:                   # can't log a zero/neg -> linear
                t = (f_hz - f0) / (f1 - f0)
                return w0 + t * (w1 - w0)
            # w = w0 * (f/f0) ** slope, slope in log-log space
            slope = math.log(w1 / w0) / math.log(f1 / f0)
            return w0 * (f_hz / f0) ** slope
    return 0.0                                       # unreachable (covered above)


def miles_grms(f_n: float, w_g2_hz: float, q: float) -> float:
    """Miles' single-DOF RMS acceleration response (g): sqrt((π/2)·f_n·W·Q)."""
    plausibility.positive(f_n=f_n, q=q)
    return math.sqrt(_HALF_PI * f_n * max(w_g2_hz, 0.0) * q)


# Dimensionless eigenvalues (βL)_n of the Euler–Bernoulli beam by boundary condition
# — roots of the mode-shape characteristic equation. The natural frequencies are
# f_n = (βL)_n² / (2π) · sqrt(E·I / (ρ·A·L⁴)).
_BEAM_BETA_L = {
    # clamped–free: roots of cos(βL)·cosh(βL) = −1
    "cantilever":       (1.8751041, 4.6940911, 7.8547574, 10.9955407, 14.1371684),
    # pinned–pinned: βL = nπ (exact)
    "simply_supported": (math.pi, 2 * math.pi, 3 * math.pi, 4 * math.pi, 5 * math.pi),
    # clamped–clamped / free–free (same nonzero roots): cos(βL)·cosh(βL) = 1
    "clamped_clamped":  (4.7300408, 7.8532046, 10.9956078, 14.1371655, 17.2787596),
    "free_free":        (4.7300408, 7.8532046, 10.9956078, 14.1371655, 17.2787596),
    # clamped–pinned: tan(βL) = tanh(βL)
    "clamped_pinned":   (3.9266023, 7.0685827, 10.2101761, 13.3517688, 16.4933614),
}


# shear and rotary inertia lower mode n by the factor sqrt(1 + c (beta_n h / L)^2). For hinged ends c = (1 + E / (k G)) / 12 = 0.34;
# the rest, by mode, solve Timoshenko's beam for a Poisson's ratio of 0.3 and k = 5/6
_SHEAR = {"simply_supported": (0.34,) * 5, "free_free": (0.34,) * 5, "cantilever": (0.45, 0.50, 0.43, 0.40, 0.39),
          "clamped_clamped": (0.62, 0.52, 0.47, 0.44, 0.42), "clamped_pinned": (0.52, 0.44, 0.41, 0.39, 0.38)}


def beam_natural_frequencies(
    length_mm: float,
    width_mm: float,
    height_mm: float,
    boundary: str = "cantilever",
    n_modes: int | None = None,
    youngs_gpa: float | None = None,
    density_kg_m3: float | None = None,
    material: str | None = None,
) -> dict:
    """Exact Euler–Bernoulli natural frequencies of a uniform rectangular beam — the
    closed-form oracle the FEM modal solve (``fem_modal`` / CalculiX) is gated against.

    The transverse-bending frequencies are f_n = (βL)_n²/(2π)·sqrt(E·I/(ρ·A·L⁴)), where
    (βL)_n are the boundary-condition eigenvalues (``cantilever``, ``simply_supported``,
    ``clamped_clamped``, ``free_free``, ``clamped_pinned``). The beam bends in the
    ``height`` direction, so I = width·height³/12 and A = width·height. Slender-beam
    theory: accurate while L ≫ height; ``n_modes`` (default: up to 3, those that shear lowers by
    under 10 %) asks for more.

    E from ``youngs_gpa`` or a Materials-DB ``material``; ρ from ``density_kg_m3`` or the
    material. Lengths mm. Returns {boundary, n_modes, frequencies_hz, beta_l,
    first_mode_hz, youngs_gpa, density_kg_m3, area_mm2, I_mm4, slenderness, warnings,
    valid_range_ok}. Raises ValueError on bad geometry, unknown boundary, n_modes>5, or unresolved E/ρ."""
    if boundary not in _BEAM_BETA_L:
        raise ValueError(f"boundary must be one of {sorted(_BEAM_BETA_L)}")
    plausibility.positive(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm, youngs_gpa=youngs_gpa,
                          density_kg_m3=density_kg_m3)
    betas = _BEAM_BETA_L[boundary]
    lost = [1.0 - 1.0 / math.sqrt(1.0 + c * (bl * height_mm / length_mm) ** 2) for c, bl in zip(_SHEAR[boundary], betas)]
    notes = []
    if n_modes is None:
        n_modes = max(1, sum(x <= 0.10 for x in lost[:3]))
        if n_modes < 3:
            notes.append(f"the modes from {n_modes + 1} on are left out: shear, which this theory lacks, lowers them by over 10 %. Use fem_modal")
    if not 1 <= n_modes <= len(betas):
        raise ValueError(f"n_modes must be in 1..{len(betas)} for {boundary!r}")

    E, rho = _resolve_beam_material(youngs_gpa, density_kg_m3, material)
    L = length_mm / 1000.0
    b = width_mm / 1000.0
    h = height_mm / 1000.0
    A = b * h                                            # m²
    I = b * h ** 3 / 12.0                                # m⁴ (bending in height)
    coeff = math.sqrt(E * I / (rho * A * L ** 4)) / (2.0 * math.pi)
    freqs = [sig((bl * bl) * coeff, 4) for bl in betas[:n_modes]]
    doubts = material_trust.given_doubts(material, youngs_gpa=youngs_gpa, density_kg_m3=density_kg_m3)
    doubts += material_trust.size_doubts(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm)
    lost = lost[:n_modes]
    if width_mm < height_mm:
        notes.append(f"these modes bend across height_mm; the lowest mode bends across width_mm, at {freqs[0] * width_mm / height_mm:.4g} Hz")
    if lost[0] > 0.05 or lost[-1] > 0.10:
        doubts.append(f"length / height = {length_mm / height_mm:.3g}: a beam this stocky also shears, which lowers mode 1 by about "
                      f"{lost[0]:.0%}" + (f" and mode {n_modes} by {lost[-1]:.0%}" if n_modes > 1 else "") + ". "
                      + ("Use fem_modal" if lost[0] > 0.05 else "Ask for fewer n_modes, or use fem_modal"))
    # a beam's own weight bends it by about 1.4 g / (2 pi f1)^2
    sag = 1.4 * 9806.65 / (2.0 * math.pi * coeff * betas[0] ** 2) ** 2
    if boundary != "free_free" and sag > 10.0 * length_mm:
        doubts.append(f"length / height = {length_mm / height_mm:.3g}: its own weight would bend this beam by {sag / length_mm:.3g} times "
                      "its length, so it hangs like a wire. Check that height_mm is in mm")
    return plausibility.disown({
        "boundary": boundary,
        "n_modes": n_modes,
        "frequencies_hz": freqs,
        "beta_l": [sig(bl, 6) for bl in betas[:n_modes]],
        "first_mode_hz": freqs[0],
        "youngs_gpa": sig(E / 1e9, 4),
        "density_kg_m3": sig(rho, 3),
        "area_mm2": sig(A * 1e6, 4),
        "I_mm4": sig(I * 1e12, 4),
        "slenderness": sig(length_mm / height_mm, 3),
        "warnings": notes,
    }, doubts)


def _resolve_beam_material(youngs_gpa, density_kg_m3, material):
    """(E [Pa], ρ [kg/m³]) from explicit youngs_gpa/density_kg_m3, else a Materials-DB
    card by name. Raises ValueError if neither resolves both."""
    E = youngs_gpa * 1e9 if youngs_gpa is not None else None
    rho = float(density_kg_m3) if density_kg_m3 is not None else None
    if (E is None or rho is None) and material:
        from . import materials
        card = materials.get(material)
        if E is None:
            e_gpa = materials.numeric(card, "youngs_gpa")
            E = e_gpa * 1e9 if e_gpa else None
        if rho is None:
            rho = materials.numeric(card, "density_kg_m3")
    if not E or not rho:
        raise ValueError(
            "provide youngs_gpa + density_kg_m3, or a material with both")
    return E, rho


def random_vibration(
    frequencies_hz,
    psd_profile,
    q: float = 10.0,
    modal_stress_mpa_per_g: float | None = None,
    allowable_stress_mpa: float | None = None,
) -> dict:
    """Random-vibration response from modal frequencies + a base-acceleration PSD.

    A list of frequencies knows no mode shapes, so each one counts fully (participation 1):
    right for one SDOF resonator, wrong for the several modes of a part, whose response
    depends on the shake direction (``base_shake`` does that from an FE solve).
    Each mode is treated as an SDOF resonator with amplification ``q`` (default 10;
    a common rule of thumb is Q≈√f_n) and driven by the PSD level at its frequency;
    the modal responses combine by SRSS. ``rms_g`` is that combined 1-σ response;
    ``miles_grms_g`` is the pure SDOF Miles anchor at the first (lowest) mode.

    With ``modal_stress_mpa_per_g`` (peak modal stress per 1 g of RMS response) the
    g response is converted to ``rms_stress_mpa`` and the 3-σ design value
    ``three_sigma_stress_mpa``; with ``allowable_stress_mpa`` too, ``pass`` is the
    3-σ-below-allowable check (else None).

    Returns ``{rms_g, first_mode_hz, dominant_mode_hz, q, psd_band_hz, miles_grms_g,
    modes: [{mode, frequency_hz, psd_g2_hz, contribution_g, in_band}],
    rms_stress_mpa, three_sigma_stress_mpa, pass, warnings, valid_range_ok}``. Raises ValueError on empty
    inputs or non-positive q."""
    freqs = [float(f) for f in (frequencies_hz or [])]
    if not freqs:
        raise ValueError("frequencies_hz must be non-empty (run fem_modal first)")
    plausibility.positive(q=q, allowable_stress_mpa=allowable_stress_mpa)
    if modal_stress_mpa_per_g is not None and not 0.0 <= modal_stress_mpa_per_g < math.inf:
        raise ValueError(f"modal_stress_mpa_per_g is a von Mises stress per g and cannot be {modal_stress_mpa_per_g}")
    pts = _normalize_profile(psd_profile)
    band = [pts[0][0], pts[-1][0]]

    freqs.sort()
    modes = []
    sum_sq = 0.0
    for i, f in enumerate(freqs, start=1):
        w = psd_at(psd_profile, f)
        contrib = miles_grms(f, w, q)                # SDOF response of this mode
        sum_sq += contrib * contrib
        modes.append({
            "mode": i,
            "frequency_hz": f,
            "psd_g2_hz": sig(w, 8),
            "contribution_g": sig(contrib, 4),
            "in_band": band[0] <= f <= band[1],
        })

    rms_g = math.sqrt(sum_sq)
    # Dominant mode = largest single-mode contribution (drives the SRSS); ties go to
    # the lowest frequency (modes is frequency-sorted, max() keeps the first max).
    dominant = max(modes, key=lambda m: m["contribution_g"])
    miles_first = modes[0]["contribution_g"]         # SDOF anchor at the first mode

    out = {
        "rms_g": sig(rms_g, 4),
        "first_mode_hz": freqs[0],
        "dominant_mode_hz": dominant["frequency_hz"],
        "q": q,
        "psd_band_hz": band,
        "miles_grms_g": miles_first,
        "modes": modes,
        "rms_stress_mpa": None,
        "three_sigma_stress_mpa": None,
        "pass": None,
        "warnings": ["several modes summed as if the shaking drove each of them fully; for a part, "
                     "pass the analysis and a direction"] if len(freqs) > 1 else [],
    }

    if modal_stress_mpa_per_g is not None:
        rms_stress = rms_g * float(modal_stress_mpa_per_g)
        three_sigma = 3.0 * rms_stress
        out["rms_stress_mpa"] = sig(rms_stress, 3)
        out["three_sigma_stress_mpa"] = sig(three_sigma, 3)
        if allowable_stress_mpa is not None:
            out["pass"] = bool(three_sigma <= float(allowable_stress_mpa))

    doubts = shake_doubts(pts, q, out["three_sigma_stress_mpa"], allowable_stress_mpa)
    if len(pts) > 1 and not any(m["in_band"] for m in modes):
        doubts.append(f"no mode is inside the PSD's band of {band[0]:g} to {band[1]:g} Hz, so rms_g = 0 is not the answer: Miles' "
                      "equation is for a resonance in the band. A part stiffer than the band rides along with the input's own g; "
                      "pass the analysis and a direction for that")
    return plausibility.disown(out, doubts)


def shake_doubts(profile, q, three_sigma_mpa=None, allowable_mpa=None) -> list:
    """Why a random-vibration question cannot be meant as given; ``profile`` as [(hz, g2/Hz), ...]."""
    out = [plausibility.outside("strength_mpa", allowable_mpa, "allowable_stress_mpa")]
    if not 0.5 <= q <= TOP_Q:
        out.append(f"q = {q:.3g} is not physical: amplification at resonance runs from 0.5 (critically damped) to 1e10 (a "
                   "silicon crystal near absolute zero). A bolted part has 5 to 50; from a damping ratio it is 1 / (2 zeta)")
    top = max(w for _f, w in profile)
    if top > 1000.0:                                  # rocket-engine components are tested at up to about 10
        out.append(f"a PSD of {top:.3g} is not physical in g2/Hz: the harshest tests reach about 10. Check the unit: "
                   "1 g2/Hz is 96.2 (m/s2)2/Hz")
    if three_sigma_mpa and three_sigma_mpa > plausibility.BANDS["strength_mpa"][1]:
        out.append(f"a 3-sigma stress of {three_sigma_mpa:.3g} MPa is more than any solid carries: check the unit of the "
                   "modal stress (MPa per g) and of the PSD (g2/Hz)")
    return [w for w in out if w]


def base_shake(frequencies_hz, psd_profile, q: float) -> dict:
    """Integrals of the modal response to a base-acceleration PSD, all mode pairs at once.

    A base acceleration a (g) moves mode n by Γ_n·a·H_n, H_n = 1/(ω_n² − ω² + i·ω·ω_n/Q).
    For node weights w_n = Γ_n·φ_n the absolute response is 1 + Σ w_n·ω²·H_n, so
      rms_g² = input + 2·lin·w + w·acc·w,  and a stress Σ Γ_n·σ_n·H_n has Γσ·disp·Γσ,
    disp in (mm/s²)² so that mass-normalised ccx shapes (mm, t) give MPa²."""
    import numpy as np

    pts = _normalize_profile(psd_profile)
    lo, hi = pts[0][0], pts[-1][0]
    fn = np.asarray(frequencies_hz, float)
    grid = [np.geomspace(lo, hi, 2000), [p[0] for p in pts]]
    # each peak is about f/Q wide, and its flanks go down as 1/x^2 until the even grid is fine enough for them
    reach = max(6.0, math.asinh(20.0 * q * 0.1))
    for f in fn:
        near = f * (1.0 + np.sinh(np.linspace(-reach, reach, 2 * math.ceil(20.0 * reach) + 1)) / (20.0 * q))
        grid.append(near[(near > lo) & (near < hi)])
    f = np.unique(np.concatenate(grid))
    psd = np.array([psd_at(psd_profile, x) for x in f])
    step = np.gradient(f)
    step[0], step[-1] = (f[1] - f[0]) / 2.0, (f[-1] - f[-2]) / 2.0
    w, wn = 2.0 * math.pi * f, 2.0 * math.pi * fn[:, None]
    h = 1.0 / (wn ** 2 - w ** 2 + 1j * w * wn / q)
    acc = h * w ** 2
    load = psd * step
    return {"input": float(load.sum()), "lin": (acc.real * load).sum(axis=1),
            "acc": ((acc * load) @ acc.conj().T).real,
            "disp": ((h * load) @ h.conj().T).real * 9806.65 ** 2}


# --- Tier B2: harmonic forced response (SIMULATION_NEXT) ----------------------
#
# The SDOF frequency-response oracle (exact closed forms) plus the Elmer
# StressSolve harmonic-sweep case it gates: a plane-stress cantilever driven by
# a harmonic tip traction, swept through its first resonance. Three gates, all
# from the real (in-phase) response the solver writes:
#   - Re(H) = 0 exactly AT f_n (any damping) -> the swept tip response flips
#     sign through resonance; interpolating the zero against f**2 localizes f_1
#     to compare with the Euler-Bernoulli beam_modal closed form.
#   - the low-frequency point is the static tip compliance F*L**3/(3*E*I).
#   - max|Re(H)| = Q/2 times static (light damping) — the damping/Q gate.
# Case generation is pure-Python; the solve runs through harmonic_response_submit.

def harmonic_response(
    natural_frequency_hz: float,
    damping_ratio: float,
    frequency_hz: float | None = None,
    static_deflection_mm: float | None = None,
) -> dict:
    """Exact SDOF harmonic frequency response (no solver) — the FRF oracle the
    Elmer ``harmonic_response_submit`` sweep is gated against, and the bridge
    between ``beam_modal`` (which gives f_n) and ``random_vibration`` (whose Q
    is 1/(2ζ)). With r = f/f_n:

        |H| = 1/sqrt((1-r²)² + (2ζr)²),  phase = atan2(2ζr, 1-r²)
        Q (peak amplification) = 1/(2ζ·sqrt(1-ζ²)),  f_peak = f_n·sqrt(1-2ζ²)
        half-power bandwidth Δf ≈ 2ζ·f_n (= f_n/Q, light damping)

    With ``frequency_hz`` the response at that drive is returned;
    ``static_deflection_mm`` scales |H| into an absolute ``amplitude_mm``. For
    ζ ≥ 1/√2 there is no resonant peak (f_peak/q_factor are None, flagged).

    Returns {natural_frequency_hz, damping_ratio, q_factor, f_peak_hz,
    half_power_bandwidth_hz, frequency_ratio, amplification, phase_deg,
    amplitude_mm, fidelity, band_pct, valid_range_ok, warnings, escalate_to}.
    Raises ValueError on non-positive f_n / drive or ζ outside (0, 1)."""
    plausibility.positive(natural_frequency_hz=natural_frequency_hz, frequency_hz=frequency_hz)
    if static_deflection_mm is not None and not math.isfinite(static_deflection_mm):
        raise ValueError(f"static_deflection_mm must be a finite number, not {static_deflection_mm}")
    if not 0.0 < damping_ratio < 1.0:
        raise ValueError("damping_ratio must be in (0, 1)")
    fn, z = natural_frequency_hz, damping_ratio
    warnings: list[str] = []
    if z < 1.0 / math.sqrt(2.0):
        q = 1.0 / (2.0 * z * math.sqrt(1.0 - z * z))
        f_peak = fn * math.sqrt(1.0 - 2.0 * z * z)
    else:
        q = f_peak = None
        warnings.append("ζ ≥ 1/√2 — overdamped response, no resonant peak")
    if z < 0.5 / TOP_Q:
        warnings.append(f"damping_ratio = {z:.3g} is not physical: a silicon crystal near absolute zero has 5e-11, a quartz crystal 5e-8, bare metal 1e-4, "
                        "a bolted part 0.01 to 0.1")
    out = {
        "natural_frequency_hz": fn,
        "damping_ratio": z,
        "q_factor": sig(q, 4),
        "f_peak_hz": sig(f_peak, 4),
        "half_power_bandwidth_hz": sig(2.0 * z * fn, 4),
        "frequency_ratio": None,
        "amplification": None,
        "phase_deg": None,
        "amplitude_mm": None,
        "fidelity": "exact",
        "band_pct": None,
        "escalate_to": "harmonic_response_submit",
    }
    if frequency_hz is not None:
        r = frequency_hz / fn
        amp = 1.0 / math.sqrt((1.0 - r * r) ** 2 + (2.0 * z * r) ** 2)
        out["frequency_ratio"] = sig(r, 6)
        out["amplification"] = sig(amp, 6)
        out["phase_deg"] = sig(math.degrees(math.atan2(2.0 * z * r, 1.0 - r * r)), 4)
        if static_deflection_mm is not None:
            out["amplitude_mm"] = sig(static_deflection_mm * amp, 6)
    out["warnings"] = warnings
    out["valid_range_ok"] = not warnings
    return out


def check_harmonic_beam(youngs_pa: float = 200e9, density_kg_m3: float = 7850.0, poisson: float = 0.3) -> None:
    """Raise before the sweep on a modulus, density or Poisson ratio no solid has: Elmer and beam theory
    would agree on the wrong resonance, and every gate pass."""
    material_trust.check_poisson(poisson)
    if doubts := material_trust.given_doubts(youngs_pa=youngs_pa, density_kg_m3=density_kg_m3):
        raise ValueError("; ".join(doubts))


def harmonic_beam_mesh_files(length_m: float, height_m: float, nx: int, ny: int) -> dict:
    """Native Elmer 2-D mesh of the cantilever strip, 8-node quads (4-node ones lock in
    bending: 37 % stiff on a 300 x 3 mm strip): boundary tag 1 is the clamped root (x=0),
    tag 2 the driven tip edge (x=L)."""
    ids = {}
    for j in range(2 * ny + 1):
        for i in range(2 * nx + 1):
            if not (i % 2 and j % 2):               # an 8-node quad has no centre node
                ids[i, j] = len(ids) + 1
    nodes = [f"{n} -1 {i * length_m / (2 * nx):.10g} {j * height_m / (2 * ny):.10g} 0.0\n"
             for (i, j), n in ids.items()]
    ring = ((0, 0), (2, 0), (2, 2), (0, 2), (1, 0), (2, 1), (1, 2), (0, 1))
    elements, boundary = [], []
    for j in range(ny):
        for i in range(nx):
            quad = " ".join(str(ids[2 * i + a, 2 * j + b]) for a, b in ring)
            elements.append(f"{len(elements) + 1} 1 408 {quad}\n")
        for tag, col, parent in ((1, 0, j * nx + 1), (2, 2 * nx, (j + 1) * nx)):
            edge = f"{ids[col, 2 * j]} {ids[col, 2 * j + 2]} {ids[col, 2 * j + 1]}"
            boundary.append(f"{len(boundary) + 1} {tag} {parent} 0 203 {edge}\n")
    header = f"{len(ids)} {nx * ny} {len(boundary)}\n2\n203 {len(boundary)}\n408 {nx * ny}\n"
    return {"mesh.header": header, "mesh.nodes": "".join(nodes),
            "mesh.elements": "".join(elements), "mesh.boundary": "".join(boundary)}


def write_harmonic_beam_case(
    case_dir: str,
    *,
    length_m: float = 0.2,
    height_m: float = 0.01,
    nx: int = 80,
    ny: int = 4,
    youngs_pa: float = 200e9,
    density_kg_m3: float = 7850.0,
    poisson: float = 0.3,
    damping_ratio: float = 0.02,
    traction_pa: float = 1000.0,
    span_pct: float = 10.0,
    n_sweep: int = 21,
    mesh_name: str = "beam",
    output: str = "frf",
) -> dict:
    """Write the harmonic-swept plane-stress cantilever case: clamped at x=0,
    harmonic tip traction (y) at x=L, Rayleigh β = 2ζ/ω₁ tuned to give
    ``damping_ratio`` at the first mode. The Scanning sweep runs one
    quasi-static point (f₁/40) followed by ``n_sweep`` points spanning
    ±span_pct% of the Euler-Bernoulli f₁. ResultOutput writes one ASCII .vtu
    per step into the mesh directory. Returns {case_dir, sif, mesh_db, output,
    freqs, f1_eb_hz, static_exact_m, q_factor, damping_ratio, tip_node,
    n_steps, slenderness, span_pct, length_m, height_m, youngs_pa}."""
    check_harmonic_beam(youngs_pa, density_kg_m3, poisson)
    if min(length_m, height_m) <= 0 or nx < 16 or ny < 2:
        raise ValueError("need positive dimensions and nx >= 16, ny >= 2")
    if not 0.0 < damping_ratio < 0.2:
        raise ValueError("damping_ratio must be in (0, 0.2) for a meaningful peak")
    if n_sweep < 9:
        raise ValueError("n_sweep must be >= 9 to resolve the peak")
    if not 0.0 < span_pct < 100.0:
        raise ValueError("span_pct must be between 0 and 100: at 100 the sweep starts at 0 Hz")
    i_area = height_m ** 3 / 12.0           # per unit depth
    area = height_m
    f1 = (1.8751041 ** 2 / (2.0 * math.pi)) * math.sqrt(
        youngs_pa * i_area / (density_kg_m3 * area * length_m ** 4))
    beta = 2.0 * damping_ratio / (2.0 * math.pi * f1)
    span = span_pct / 100.0
    freqs = [f1 / 40.0] + [
        f1 * (1.0 - span + 2.0 * span * i / (n_sweep - 1)) for i in range(n_sweep)]
    force_n = traction_pa * height_m        # per unit depth
    static_exact = force_n * length_m ** 3 / (3.0 * youngs_pa * i_area)
    mesh_dir = os.path.join(case_dir, mesh_name)
    os.makedirs(mesh_dir, exist_ok=True)
    for name, content in harmonic_beam_mesh_files(length_m, height_m, nx, ny).items():
        with open(os.path.join(mesh_dir, name), "w", encoding="utf-8") as f:
            f.write(content)
    freq_rows = "".join(f"      {i + 1}.0 {f:.10g}\n" for i, f in enumerate(freqs))
    sif = f"""Header
  Mesh DB "." "{mesh_name}"
End

Simulation
  Coordinate System = Cartesian 2D
  Simulation Type = Scanning
  Timestep Intervals = {len(freqs)}
  Output Intervals = 0
  Frequency = Variable time
    Real
{freq_rows}    End
End

Body 1
  Equation = 1
  Material = 1
End

Equation 1
  Active Solvers(1) = 1
  Plane Stress = True
End

Material 1
  Density = {density_kg_m3:.10g}
  Youngs Modulus = {youngs_pa:.10g}
  Poisson Ratio = {poisson:.10g}
  Rayleigh Damping Alpha = 0.0
  Rayleigh Damping Beta = {beta:.10g}
End

Solver 1
  Equation = Linear Elasticity
  Procedure = "StressSolve" "StressSolver"
  Variable = Displacement
  Variable Dofs = 2
  Harmonic Analysis = True
  Linear System Solver = Direct
  Linear System Direct Method = UMFPACK
End

Solver 2
  Equation = ResultOutput
  Procedure = "ResultOutputSolve" "ResultOutputSolver"
  Output File Name = "{output}"
  Vtu Format = True
  Ascii Output = True
End

Boundary Condition 1
  Target Boundaries(1) = 1
  Displacement 1 = 0.0
  Displacement 2 = 0.0
End

Boundary Condition 2
  Target Boundaries(1) = 2
  Force 2 = {traction_pa:.10g}
End
"""
    with open(os.path.join(case_dir, "case.sif"), "w", encoding="utf-8") as f:
        f.write(sif)
    with open(os.path.join(case_dir, "ELMERSOLVER_STARTINFO"), "w", encoding="utf-8") as f:
        f.write("case.sif\n")
    # 0-based index of the mid-tip node, the last one of row ny of the 2ny + 1 node rows
    tip_node = sum(nx + 1 if j % 2 else 2 * nx + 1 for j in range(ny + 1)) - 1
    return {
        "case_dir": case_dir,
        "sif": "case.sif",
        "mesh_db": mesh_name,
        "output": output,
        "freqs": freqs,
        "f1_eb_hz": f1,
        "static_exact_m": static_exact,
        "q_factor": 1.0 / (2.0 * damping_ratio),
        "damping_ratio": damping_ratio,
        "tip_node": tip_node,
        "n_steps": len(freqs),
        "slenderness": length_m / height_m,
        "span_pct": span_pct,
        "length_m": length_m,
        "height_m": height_m,
        "youngs_pa": youngs_pa,
    }


_VTU_ARRAY_RE = (r'Name="displacement HarmonicMode1"[^>]*format="ascii"[^>]*>'
                 r'(.*?)</DataArray>')


def parse_harmonic_beam(case_dir, *, mesh_name="beam", output="frf",
                        n_steps, tip_node) -> list | None:
    """Signed in-phase tip deflection u_y per sweep step, read from the ASCII
    .vtu files ResultOutput wrote into the mesh directory ('displacement
    HarmonicMode1' holds the real part, 3 components per node). Returns a list
    of floats (one per step), or None when files are missing."""
    out = []
    for i in range(1, n_steps + 1):
        path = os.path.join(case_dir, mesh_name, f"{output}_t{i:04d}.vtu")
        if not os.path.exists(path):
            return None
        m = re.search(_VTU_ARRAY_RE, open(path, encoding="utf-8").read(), re.S)
        if not m:
            return None
        vals = m.group(1).split()
        idx = 3 * tip_node + 1
        if idx >= len(vals):
            return None
        out.append(float(vals[idx]))
    return out


def judge_harmonic_beam(out: dict, slenderness: float, span_pct: float) -> list:
    """Why a harmonic sweep's answer must not be used; empty when it may be. Beam theory is
    itself off below a slenderness of 10, so it judges the solve only above that."""
    bad = []
    if out.get("f1_solved_hz") is None:
        bad.append(f"no resonance within {span_pct:g}% of the beam-theory frequency")
    if slenderness >= 10.0:
        for key, band in (("static_ratio", 0.05), ("f1_ratio", 0.02)):
            r = out.get(key)
            if r is None or abs(r - 1.0) > band:
                bad.append(f"{key} is {r}, outside 1 +/- {band:g}")
    return bad


def harmonic_beam_doubts(length_m, height_m, youngs_pa, static_m, q_factor) -> list:
    """Why a sweep whose own checks pass is of no real beam. Elmer and beam theory are both linear, so
    they agree on a tip that swings past the beam's own length."""
    swing = q_factor * abs(static_m)
    root = 1.758 * youngs_pa * height_m * swing / length_m ** 2 / 1e6      # E h/2 times mode 1's curvature, 3.516 / L^2
    root_doubt = material_trust.stress_doubt(root, youngs_pa / 1e6) or material_trust.stress_unheld(root, youngs_pa / 1e6, None)
    return [w for w in (
        *material_trust.size_doubts(length=1e3 * length_m, height=1e3 * height_m),
        swing > 0.1 * length_m and (
            f"at resonance the tip swings by {swing:.3g} m, {swing / length_m:.3g} times the length: past a tenth of it a beam is not "
            "linear. Lower traction_pa (it is in Pa); the resonance and q_ratio do not depend on it"),
        root_doubt) if w]


def locate_frf_resonance(freqs, tip_re) -> float | None:
    """f_n from the swept in-phase response: Re(H) crosses zero exactly at f_n,
    ~linearly in f² nearby — interpolate the sign-flip pair with the largest
    response magnitude (a sample landing exactly on zero IS the resonance).
    Returns the f_n estimate in Hz, or None."""
    for f, a in zip(freqs, tip_re):
        if a == 0.0:
            return f
    best, best_mag = None, 0.0
    for (f1, a1), (f2, a2) in zip(zip(freqs, tip_re), zip(freqs[1:], tip_re[1:])):
        if (a1 > 0) == (a2 > 0):
            continue
        mag = min(abs(a1), abs(a2))
        if mag > best_mag:
            best_mag = mag
            x1, x2 = f1 * f1, f2 * f2
            best = math.sqrt(x1 - a1 * (x2 - x1) / (a2 - a1))
    return best
