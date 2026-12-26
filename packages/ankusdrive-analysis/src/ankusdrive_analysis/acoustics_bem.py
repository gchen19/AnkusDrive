"""Exterior acoustics: the boundary-element solver behind ``acoustic_radiation_submit``
(numpy, :func:`radiation` and :func:`scattering`) and the closed forms it is checked against.

FreeCAD-free. Two two-sided toys, each the closed-form twin of a
boundary-element solve of the exterior Helmholtz equation (the pairing
``beam_modal`` ↔ ``fem_modal`` already has for the linear structural path):

* **Pulsating (monopole) sphere** (``monopole_sphere``) — a sphere of radius ``a``
  whose surface vibrates uniformly with normal velocity amplitude ``U`` radiates a
  spherically symmetric wave. The radiated sound power is EXACT,

      W = (ρc/2)·|U|²·(4πa²)·(ka)²/(1+(ka)²),

  and the far-field pressure magnitude is |p(r)| = ρc·|U|·(ka)/√(1+(ka)²)·(a/r).
  The radiation efficiency σ = (ka)²/(1+(ka)²) → 0 as ka→0 (a small source is a
  poor radiator) and → 1 as ka→∞ (large source radiates like a piston into 2π).
  A BEM solve of the same Neumann (velocity) problem must reproduce W and |p(r)|.

* **Rigid-sphere plane-wave scattering** (``rigid_sphere_scattering``) — a rigid
  (sound-hard) sphere insonified by a unit plane wave scatters a field whose
  far-field directivity is the **Mie series** far-field form function

      f∞(θ) = (2/ ika)·Σ_n (2n+1)·[−j'ₙ(ka)/h'ₙ(ka)]·Pₙ(cosθ),

  with the backscatter (θ=π) magnitude the classic gate. This is an EXACT modal
  sum (spherical Bessel jₙ / Hankel hₙ⁽¹⁾, Legendre Pₙ); the BEM scattered field
  on a sweep of ``ka`` and angle must land on |f∞(θ)| within tolerance.

Lengths metres (SI), frequencies through the wavenumber ``k`` (rad/m), velocities
m/s. ``monopole_sphere`` is exact; ``rigid_sphere_scattering`` is an exact modal
sum truncated past convergence (fidelity="exact"). Theory limits (single rigid/
vibrating sphere in a lossless unbounded fluid) are stated in each return's
``warnings`` / ``escalate_to``.
"""
from __future__ import annotations

import math

from . import plausibility
from ._digits import sig
from .acoustics import medium, medium_unsure, sound_dies_out

# Air at 20 °C, 1 atm (defaults; both are arguments).
RHO_AIR = 1.204          # kg/m³
C_AIR = 343.0            # m/s


# --- spherical Bessel / Hankel recurrences (real argument) --------------------
# jₙ(x), yₙ(x) and their derivatives by stable recurrence — enough for the Mie
# sum (no SciPy dependency, keeping the oracle import-light like the rest of the
# analysis package).

def _sph_jn(nmax: int, x: float) -> list[float]:
    """Spherical Bessel jₙ(x), n=0..nmax. Downward recurrence (Miller), normalised
    by whichever of the closed forms j₀, j₁ is larger: j₀ is zero at x = mπ."""
    if x == 0.0:
        return [1.0] + [0.0] * nmax
    start = nmax + int(round(math.sqrt(40.0 * nmax))) + 10
    jp1, j = 0.0, 1e-30
    unscaled = [0.0] * (nmax + 1)
    for n in range(start, -1, -1):
        jp1, j = j, (2 * n + 3) / x * j - jp1
        if n <= nmax:
            unscaled[n] = j
        if abs(j) > 1e200:                           # small x: keep the recurrence in range
            jp1, j = jp1 * 1e-200, j * 1e-200
            unscaled = [v * 1e-200 for v in unscaled]
    j0 = math.sin(x) / x
    j1 = (j0 - math.cos(x)) / x
    scale = j0 / j if abs(j0) >= abs(j1) else j1 / jp1    # j, jp1: the unscaled n = 0, 1
    return [v * scale for v in unscaled]


def _sph_yn(nmax: int, x: float) -> list[float]:
    """Spherical Bessel (Neumann) yₙ(x), n=0..nmax, by stable upward recurrence
    from the closed forms y₀ = −cos x / x, y₁ = −cos x / x² − sin x / x."""
    y = [0.0] * (nmax + 1)
    y0 = -math.cos(x) / x
    y[0] = y0
    if nmax >= 1:
        y1 = -math.cos(x) / x**2 - math.sin(x) / x
        y[1] = y1
        for n in range(1, nmax):
            y[n + 1] = (2 * n + 1) / x * y[n] - y[n - 1]
    return y


def _legendre(nmax: int, ct: float) -> list[float]:
    """Legendre polynomials Pₙ(cosθ), n=0..nmax, by the three-term recurrence."""
    p = [0.0] * (nmax + 1)
    p[0] = 1.0
    if nmax >= 1:
        p[1] = ct
        for n in range(1, nmax):
            p[n + 1] = ((2 * n + 1) * ct * p[n] - n * p[n - 1]) / (n + 1)
    return p


def _nmax_for(ka: float) -> int:
    """Mie truncation order: ka + a generous tail so the series is converged well
    past test tolerance (Wiscombe rule, padded)."""
    return max(8, int(math.ceil(ka + 4.0 * ka ** (1.0 / 3.0) + 12)))


def doubts(rho: float, c: float, u_amp: float, freq_hz: float, a_m: float) -> list:
    """Why linear acoustics does not hold for a body of half-size ``a_m`` breathing at ``u_amp``: no
    such fluid, a frequency it does not carry, or a skin that moves too fast or too far."""
    why = medium(c, rho, "c", "rho")
    why.append(sound_dies_out(freq_hz, c))
    if abs(u_amp) > 0.03 * c:                        # a loudspeaker cone reaches 3 m/s, an ultrasonic horn 12
        why.append(f"u_amp = {u_amp:g} m/s is {abs(u_amp) / c:.2g} of the speed of sound: past 0.03 the wave steepens into "
                   "shocks and linear acoustics does not hold. Check the unit: u_amp is in m/s")
    swing = abs(u_amp) / (2.0 * math.pi * freq_hz)
    if swing > a_m:
        why.append(f"at u_amp = {u_amp:g} m/s and {freq_hz:g} Hz the skin moves {1e3 * swing:.2g} mm to each side, more than the body's own "
                   f"radius, {1e3 * a_m:.2g} mm. Give the real u_amp: pressure goes with it, power with its square. Sizes are in metres")
    return [w for w in why if w]


# --- pulsating (monopole) sphere ----------------------------------------------

def monopole_sphere(
    a_m: float,
    freq_hz: float,
    u_amp: float = 1.0,
    r_m: float | None = None,
    rho: float = RHO_AIR,
    c: float = C_AIR,
) -> dict:
    """Radiated power and far-field pressure of a pulsating (monopole) sphere of
    radius ``a_m`` vibrating with uniform surface normal velocity amplitude
    ``u_amp`` at ``freq_hz`` (no solver) — the closed-form twin the
    boundary-element solve (``acoustic_radiation_submit``) is gated against.

    EXACT: with k = 2πf/c and ka the compactness, the time-averaged radiated sound
    power is W = (ρc/2)·|U|²·(4πa²)·(ka)²/(1+(ka)²) and the far-field pressure
    magnitude at range ``r_m`` (≥ a) is |p(r)| = ρc·|U|·(ka)/√(1+(ka)²)·(a/r). The
    radiation efficiency σ = (ka)²/(1+(ka)²) is the fraction of the piston-limit
    power; σ→0 as ka→0 (a sub-wavelength source radiates poorly) and σ→1 as ka→∞.

    The on-surface pressure phase leads the velocity (the sphere pushes a reactive
    mass of fluid); a BEM Neumann solve of the same uniform-velocity boundary must
    reproduce both W and |p(r)|. A non-spherical or baffled radiator is beyond this
    one-sphere closed form — escalate to ``acoustic_radiation_submit``.

    Returns {a_m, freq_hz, k_per_m, ka, u_amp, rho, c, radiation_efficiency,
    radiated_power_w, surface_pressure_abs, r_m, farfield_pressure_abs,
    farfield_pressure_x_r, fidelity, band_pct, valid_range_ok, warnings,
    escalate_to}."""
    plausibility.positive(a_m=a_m, freq_hz=freq_hz, rho=rho, c=c, r_m=r_m)
    if not math.isfinite(u_amp):
        raise ValueError(f"u_amp = {u_amp} is not a number")
    if r_m is not None and r_m < a_m:
        raise ValueError("r_m must be ≥ a_m (field point outside the sphere)")

    k = 2.0 * math.pi * freq_hz / c
    ka = k * a_m
    sigma = ka * ka / (1.0 + ka * ka)               # radiation efficiency
    area = 4.0 * math.pi * a_m * a_m
    W = 0.5 * rho * c * abs(u_amp) ** 2 * area * sigma

    # surface pressure amplitude |p(a)| = ρc|U|·ka/√(1+(ka)²)  (the (a/r)=1 case)
    p_surf = rho * c * abs(u_amp) * ka / math.sqrt(1.0 + ka * ka)

    out = {
        "a_m": sig(a_m, 9),
        "freq_hz": sig(freq_hz, 6),
        "k_per_m": sig(k, 9),
        "ka": sig(ka, 9),
        "u_amp": sig(u_amp, 9),
        "rho": sig(rho, 6), "c": sig(c, 6),
        "radiation_efficiency": sig(sigma, 9),
        "radiated_power_w": W,
        "surface_pressure_abs": p_surf,
        "r_m": None,
        "farfield_pressure_abs": None,
        # the range-independent product |p|·r — the BEM far field is matched on this
        "farfield_pressure_x_r": sig(p_surf * a_m, 9),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": True,
        "warnings": [],
        "escalate_to": "acoustic_radiation_submit",
    }
    if r_m is not None:
        out["r_m"] = sig(r_m, 9)
        out["farfield_pressure_abs"] = p_surf * (a_m / r_m)
    why = doubts(rho, c, u_amp, freq_hz, a_m)
    if freq_hz * a_m > 3000.0:                       # its breathing resonance: c_solid / 2 pi a * sqrt(2 (1 + nu))
        why.append(f"a_m = {a_m:g} m cannot breathe as one at {freq_hz:g} Hz: even a ceramic shell stops at about "
                   f"{3000.0 / a_m:.3g} Hz and breaks into patches above. Check the unit: a_m is in metres")
    return plausibility.undecided(plausibility.disown(out, why), None if why else medium_unsure(c, rho, "c", "rho"))


# --- rigid-sphere plane-wave scattering (Mie series) --------------------------

def rigid_sphere_scattering(
    ka: float,
    theta_deg: float = 180.0,
    a_m: float | None = None,
) -> dict:
    """Far-field form function of a rigid (sound-hard) sphere scattering a unit
    plane wave (no solver) — the EXACT modal-sum twin the scattering
    BEM solve (``acoustic_radiation_submit``, problem='scattering') is gated
    against. ``ka`` is the compactness; ``theta_deg`` the scattering angle measured
    from the forward (incidence) direction, so θ=180° is exact backscatter.

    The scattered far field is p_sc(r,θ) → (a/2r)·f∞(θ)·e^{ikr} with the Mie
    form function

        f∞(θ) = (2/ika)·Σ_n (2n+1)·[−j'ₙ(ka)/h'ₙ⁽¹⁾(ka)]·Pₙ(cosθ),

    a rigorous spherical-harmonic sum (Neumann BC ∂p/∂r=0 on the sphere). It is
    truncated past convergence, so fidelity="exact". The classic gate is the
    backscatter magnitude |f∞(π)|, which → 1 in the geometric (ka≫1) limit and
    rises through the Rayleigh/resonance region. A BEM scattered field sampled in
    the far zone must land on |f∞(θ)| within tolerance.

    Single rigid sphere in a lossless unbounded fluid; a penetrable, lossy, or
    multi-body scatterer is beyond this closed form — escalate to
    ``acoustic_radiation_submit``.

    Returns {ka, theta_deg, a_m, form_function_abs, form_function_re,
    form_function_im, backscatter_abs, n_terms, fidelity, band_pct,
    valid_range_ok, warnings, escalate_to}."""
    if not 1e-6 <= ka <= 1e5:                        # rounding eats the sum below; above, a million terms and more
        raise ValueError(f"ka = {ka:g} must be from 1e-6 to 1e5: it is 2 pi x frequency (Hz) x radius (m) / speed of sound (m/s). "
                         "A larger sphere scatters |f| = 1 backwards")
    if not (0.0 <= theta_deg <= 360.0):
        raise ValueError("theta_deg must be in [0, 360]")

    nmax = _nmax_for(ka)
    jn = _sph_jn(nmax + 1, ka)
    yn = _sph_yn(nmax + 1, ka)

    def _djn(n: int) -> float:
        # j'ₙ(x) = jₙ₋₁(x) − (n+1)/x · jₙ(x); j₋₁(x) = cos x / x
        jm1 = jn[n - 1] if n >= 1 else (math.cos(ka) / ka)
        return jm1 - (n + 1) / ka * jn[n]

    def _dyn(n: int) -> float:
        ym1 = yn[n - 1] if n >= 1 else (math.sin(ka) / ka)
        return ym1 - (n + 1) / ka * yn[n]

    ct = math.cos(math.radians(theta_deg))
    pn = _legendre(nmax, ct)

    fsum = 0.0 + 0.0j
    for n in range(nmax + 1):
        djn = _djn(n)
        dhn = _djn(n) + 1j * _dyn(n)                 # h'ₙ⁽¹⁾ = j'ₙ + i·y'ₙ
        coeff = -djn / dhn
        fsum += (2 * n + 1) * coeff * pn[n]
    f_inf = (2.0 / (1j * ka)) * fsum

    # backscatter (θ=π) magnitude — the canonical gate
    pn_back = _legendre(nmax, -1.0)
    bsum = 0.0 + 0.0j
    for n in range(nmax + 1):
        djn = _djn(n)
        dhn = _djn(n) + 1j * _dyn(n)
        bsum += (2 * n + 1) * (-djn / dhn) * pn_back[n]
    f_back = (2.0 / (1j * ka)) * bsum

    return {
        "ka": round(ka, 9),
        "theta_deg": round(theta_deg, 6),
        "a_m": (round(a_m, 9) if a_m is not None else None),
        "form_function_abs": float(f"{abs(f_inf):.10g}"),
        "form_function_re": float(f"{f_inf.real:.10g}"),
        "form_function_im": float(f"{f_inf.imag:.10g}"),
        "backscatter_abs": float(f"{abs(f_back):.10g}"),
        "n_terms": nmax + 1,
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": True,
        "warnings": [],
        "escalate_to": "acoustic_radiation_submit",
    }


# --- boundary elements --------------------------------------------------------
# Constant triangles, collocation at the centroids, e^{-iwt}, normals into the fluid. The
# boundary integral alone has false solutions at the inside volume's resonances; asking the
# same integral to vanish at points inside the body as well (CHIEF) removes them.

MAX_ELEMENTS = 4000                  # dense complex matrix: 256 MB, some 20 s to solve

_TRI7 = ((1 / 3, 1 / 3, 0.225),
         *((a, b, w) for g, w in ((0.470142064105115, 0.132394152788506), (0.101286507323456, 0.125939180544827))
           for a, b in ((g, g), (1 - 2 * g, g), (g, 1 - 2 * g))))


def geodesic_sphere(radius: float, edge: float):
    """Triangles (n x 3 x 3) of a sphere with edges near ``edge``, sized to its true area."""
    import numpy as np
    phi = (1 + 5 ** 0.5) / 2
    ico = np.array([(-1, phi, 0), (1, phi, 0), (-1, -phi, 0), (1, -phi, 0), (0, -1, phi), (0, 1, phi),
                    (0, -1, -phi), (0, 1, -phi), (phi, 0, -1), (phi, 0, 1), (-phi, 0, -1), (-phi, 0, 1)])
    faces = ((0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2),
             (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5),
             (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1))
    f = max(3, math.ceil(1.1 * radius / edge))
    bary = [t for i in range(f) for j in range(f - i)
            for t in ([((i, j), (i + 1, j), (i, j + 1))]
                      + ([((i + 1, j), (i + 1, j + 1), (i, j + 1))] if i + j < f - 1 else []))]
    tri = np.array([[a + (b - a) * u / f + (c - a) * v / f for u, v in t]
                    for a, b, c in (ico[list(q)] for q in faces) for t in bary])
    tri /= np.linalg.norm(tri, axis=2, keepdims=True)
    area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum()
    return tri * radius * math.sqrt(4 * math.pi / area)


def _quad_points(tri, splits: int):
    """(points n x q x 3, weights q summing to 1) of a 7-point rule on 4**splits sub-triangles."""
    import numpy as np
    cells = [np.eye(3)]
    for _ in range(splits):
        cells = [np.array(t) for c in cells for m in [(c + np.roll(c, -1, axis=0)) / 2]
                 for t in ((c[0], m[0], m[2]), (m[0], c[1], m[1]), (m[2], m[1], c[2]), (m[0], m[1], m[2]))]
    bary = np.array([a * c[0] + b * c[1] + (1 - a - b) * c[2] for c in cells for a, b, _ in _TRI7])
    w = np.array([q[2] for _ in cells for q in _TRI7]) / len(cells)
    return np.einsum("qv,nvx->nqx", bary, tri), w


def solve_exterior(triangles, k: float, dpdn):
    """Surface pressure (one complex value per triangle) outside a closed body whose normal
    pressure gradient ``dpdn`` is given. Returns (p, field, areas) with ``field(points)`` the
    pressure anywhere in the fluid."""
    import numpy as np
    tri = np.asarray(triangles, float)
    n = len(tri)
    if n > MAX_ELEMENTS:
        raise ValueError(f"{n} surface elements is over the {MAX_ELEMENTS} limit")
    c = tri.mean(axis=1)
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * np.linalg.norm(cr, axis=1)
    nrm = cr / (2 * area)[:, None]
    if np.einsum("ij,ij->", c - c.mean(axis=0), cr) < 0:     # wound inside out
        nrm = -nrm
    q = np.broadcast_to(np.asarray(dpdn, complex), (n,))
    size = np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2).max(axis=1)
    rules = [(*_quad_points(tri, s), d) for s, d in ((2, 1.5), (0, 6.0))]   # finer when nearer

    def kernels(x, y, ny, w):
        r = y - x
        R = np.linalg.norm(r, axis=-1)
        R[R == 0] = 1.0                                      # an element's own terms come below
        G = np.exp(1j * k * R) / (4 * np.pi * R) * w
        return G.sum(-1), (G * (1j * k * R - 1) / (R * R) * np.einsum("...i,...i->...", r, ny)).sum(-1)

    def integrals(x):
        """The integrals of G and dG/dn over every element, seen from the points x (m x 3)."""
        S, D = kernels(x[:, None, None, :], c[None, :, None, :], nrm[None, :, None, :], area[None, :, None])
        dist = np.linalg.norm(x[:, None] - c[None], axis=2) / size
        done = np.zeros(dist.shape, bool)
        for pts, w, reach in rules:
            i, j = np.nonzero((dist < reach) & ~done)
            done[i, j] = True
            for lo in range(0, len(i), 4000):
                a, b = i[lo:lo + 4000], j[lo:lo + 4000]
                S[a, b], D[a, b] = kernels(x[a][:, None], pts[b], nrm[b][:, None], area[b][:, None] * w)
        return S, D

    # a flat element's own integral of G in closed form: rho(theta) runs from centroid to edge
    gx, gw = np.polynomial.legendre.leggauss(16)
    ring = np.zeros(n, complex)
    for e in range(3):
        a, b = tri[:, e] - c, tri[:, (e + 1) % 3] - c
        d = b - a
        L = np.linalg.norm(d, axis=1)
        foot = np.linalg.norm(np.cross(a, b), axis=1) / L
        t1, t2 = (np.arctan2(np.einsum("ij,ij->i", v, d) / L, foot) for v in (a, b))
        th = (t1 + t2)[:, None] / 2 + (t2 - t1)[:, None] / 2 * gx
        ring += (np.exp(1j * k * foot[:, None] / np.cos(th)) * (t2 - t1)[:, None] / 2 * gw).sum(1) / (2 * np.pi)

    # points inside, away from the skin, spread at random between pairs of elements
    rng = np.random.default_rng(1)
    i, j, t = rng.integers(0, n, 1500), rng.integers(0, n, 1500), rng.random(1500)[:, None]
    inner = c[i] * (1 - t) + c[j] * t
    r = c[None] - inner[:, None]
    R = np.maximum(np.linalg.norm(r, axis=2), 1e-9 * size.max())
    winding = (np.einsum("ijk,jk->ij", r, nrm) * area / R ** 3).sum(1) / (4 * np.pi)
    inner = inner[(np.abs(winding - 1) < 0.1) & ((R / size).min(1) > 1.0)][:150]

    m = n + len(inner)
    A, rhs = np.empty((m, n), complex), np.empty(m, complex)
    x = np.concatenate([c, inner])
    step = max(1, 200000 // n)
    for lo in range(0, m, step):
        ix = np.arange(lo, min(m, lo + step))
        S, D = integrals(x[ix])
        me = ix[ix < n]
        S[me - lo, me] = 0.5j / k * (1 - ring[me])
        D[me - lo, me] = -0.5
        A[ix], rhs[ix] = -D, -S @ q
    p = np.linalg.solve(A.conj().T @ A, A.conj().T @ rhs)

    def field(points):
        S, D = integrals(np.atleast_2d(np.asarray(points, float)))
        return D @ p - S @ q

    return p, field, area


def radiation(triangles, freq_hz: float, u_amp: float, field_point, rho: float = RHO_AIR, c: float = C_AIR) -> dict:
    """Sound power and field of a closed surface breathing with normal velocity ``u_amp``."""
    import numpy as np
    k = 2 * math.pi * freq_hz / c
    p, field, area = solve_exterior(triangles, k, 1j * k * rho * c * u_amp)
    # power through a far sphere: at low frequency the surface pressure is nearly all reactive
    tri = np.asarray(triangles, float)
    mid = (tri.max(axis=(0, 1)) + tri.min(axis=(0, 1))) / 2
    a = np.linalg.norm(tri - mid, axis=2).max()
    m = 8 + math.ceil(k * a)
    z, wz = np.polynomial.legendre.leggauss(m)
    ph = np.arange(2 * m) * math.pi / m
    ring = np.sqrt(1 - z * z)[:, None]
    dirs = np.stack([ring * np.cos(ph), ring * np.sin(ph), np.repeat(z[:, None], 2 * m, axis=1)], axis=2)
    r = 1e4 * a * max(1.0, k * a)
    far = np.concatenate([field(mid + r * d) for d in dirs]).reshape(m, 2 * m)
    power = float(wz @ (np.abs(far) ** 2).sum(axis=1)) * math.pi / m * r * r / (2 * rho * c)
    return {"radiated_power_w": power,
            "farfield_pressure_abs": float(abs(field(field_point)[0])),
            "surface_pressure_abs_mean": float(np.abs(p) @ area / area.sum()),
            "n_elements": len(area)}


def scattering(a_m: float, ka: float, theta_deg, h_per_wl: float = 10.0) -> dict:
    """Far-field form function |f| of a rigid sphere in a unit plane wave, by the boundary
    elements above: the check of the solver against :func:`rigid_sphere_scattering`."""
    import numpy as np
    plausibility.positive(a_m=a_m, ka=ka)
    if ka < 1e-3:                                    # |f| falls with ka^2, into the surface integrals' rounding
        raise ValueError(f"ka = {ka:g} is too small for the boundary elements, which hold from 1e-3; rigid_sphere_scattering gives the exact answer")
    k = ka / a_m
    wl = 2 * math.pi / k
    edge = max(min(wl / h_per_wl, 0.3 * a_m), 1.1 * a_m / math.floor(math.sqrt(MAX_ELEMENTS / 20)))
    if edge > wl / 5:
        raise ValueError(f"ka = {ka:g} needs more than {MAX_ELEMENTS} surface elements; the limit is about ka = 16. "
                         "rigid_sphere_scattering gives the exact answer up to 1e5")
    tri = geodesic_sphere(a_m, edge)
    c = tri.mean(axis=1)
    nz = c[:, 2] / np.linalg.norm(c, axis=1)
    _, field, area = solve_exterior(tri, k, -1j * k * nz * np.exp(1j * k * c[:, 2]))
    r = 1e4 * a_m * max(1.0, ka)                              # phase only: |f| = 2 r |p| / a
    th = np.radians(np.asarray(theta_deg, float))
    f = 2 * r / a_m * np.abs(field(r * np.stack([np.sin(th), 0 * th, np.cos(th)], axis=1)))
    return {"ka": round(ka, 6), "form_function_abs": {f"{t:g}": float(v) for t, v in zip(theta_deg, f)},
            "backscatter_abs": next((float(v) for t, v in zip(theta_deg, f) if t == 180), None),
            "n_elements": len(area), "elements_per_wavelength": round(wl / edge, 1)}


__all__ = ["monopole_sphere", "rigid_sphere_scattering", "radiation", "scattering", "RHO_AIR", "C_AIR"]
