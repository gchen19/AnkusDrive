"""Geometric optics — the exact closed-form gate for the Optics family (§7).

Pure-Python, FreeCAD-free, stdlib-only (``triangle_hit`` alone uses NumPy), so it runs on the
fast lane and inside FreeCAD's bundled interpreter alike. Snell's law, the Fresnel
power-reflectance equations, and total internal reflection are *exact* — the
unambiguous oracles the kickoff (``docs/archive/SIMULATION_P3_KICKOFF.md``) names for
optics:

    Snell     n1·sinθ1 = n2·sinθ2     (30° into PMMA n=1.49062 → 19.60°)
    Fresnel   R₀ = ((n1−n2)/(n1+n2))²  at normal incidence (air/PMMA → 3.9%)
    TIR       θc = asin(n2/n1)         (PMMA→air → 42.16°; above it T = 0)

These back a deterministic, energy-conserving ray-bundle trace
(:func:`trace_bundle`) across a single dielectric interface: every ray's unit
energy is partitioned — exactly — into transmitted (``efficiency``), reflected +
totally-internally-reflected (``leakage``), and bulk-absorbed (``absorbed``), so
``leakage + efficiency + absorbed == 1`` to floating point. The full diffuser /
lens trace rides on the ``rayoptics`` wheel (the ``optics`` extra) behind
``optics_raytrace`` and is gated against this band where the physics is exact.

Angles are degrees, refractive indices dimensionless. Worked toys live in
``docs/SIMULATION_EXAMPLES.md`` §7.
"""
from __future__ import annotations

import math

from . import plausibility


def check_slab(n1: float, n2: float, absorption: float, name: str = "n2") -> None:
    """Raise ``ValueError`` on an index no transparent material has, or an absorption over 1."""
    plausibility.require("refractive_index", n1, "n1")
    plausibility.require("refractive_index", n2, name)
    if not 0.0 <= absorption <= 1.0:
        raise ValueError(f"absorption = {absorption:g} is a fraction, from 0 to 1: 5 % is 0.05")


def refract_angle(theta_i_deg: float, n1: float, n2: float):
    """Snell refraction angle (deg) for incidence ``theta_i_deg`` at an n1→n2
    interface. Returns the transmitted angle as a float, or None on total
    internal reflection (n1>n2 with the incidence above the critical angle)."""
    s = n1 * math.sin(math.radians(theta_i_deg)) / n2
    if abs(s) > 1.0:
        return None
    return math.degrees(math.asin(s))


def critical_angle(n1: float, n2: float):
    """Critical angle (deg) for total internal reflection at an n1→n2 interface,
    asin(n2/n1). Returns a float, or None when n1<=n2 (no TIR going into a denser
    or equal medium)."""
    if n1 <= n2:
        return None
    return math.degrees(math.asin(n2 / n1))


def fresnel_reflectance(theta_i_deg: float, n1: float, n2: float,
                        polarization: str = "unpolarized") -> dict:
    """Exact Fresnel power reflectance at an n1→n2 dielectric interface.

    ``polarization`` selects the returned ``reflectance``: 's', 'p', or
    'unpolarized' (the (r_s+r_p)/2 average). Above the critical angle (n1>n2) the
    wave is totally internally reflected — reflectance 1, transmittance 0, ``tir``
    True. At normal incidence r_s == r_p == ((n1−n2)/(n1+n2))².

    Returns {r_s, r_p, reflectance, transmittance, tir}."""
    theta_i = math.radians(theta_i_deg)
    cos_i = math.cos(theta_i)
    sin_t = n1 * math.sin(theta_i) / n2
    if abs(sin_t) > 1.0:                              # TIR (either sign of incidence)
        return {"r_s": 1.0, "r_p": 1.0, "reflectance": 1.0,
                "transmittance": 0.0, "tir": True}
    cos_t = math.sqrt(1.0 - sin_t * sin_t)
    rs = ((n1 * cos_i - n2 * cos_t) / (n1 * cos_i + n2 * cos_t)) ** 2
    rp = ((n1 * cos_t - n2 * cos_i) / (n1 * cos_t + n2 * cos_i)) ** 2
    if polarization == "s":
        R = rs
    elif polarization == "p":
        R = rp
    elif polarization == "unpolarized":
        R = 0.5 * (rs + rp)
    else:
        raise ValueError(f"polarization must be 's'|'p'|'unpolarized', got {polarization!r}")
    return {"r_s": rs, "r_p": rp, "reflectance": R, "transmittance": 1.0 - R,
            "tir": False}


def sample_source(source_config: dict, n_rays: int):
    """Deterministic incidence-angle samples (deg) + per-ray weights summing to 1.

    No RNG (so a trace is reproducible and cacheable). ``source_config['kind']``:
      * ``collimated`` — every ray at ``angle_deg`` (default 0).
      * ``cone``       — ``n_rays`` rays evenly across [0, ``half_angle_deg``],
                         equal weight.
      * ``lambertian`` — same angular grid up to ``max_angle_deg`` (default 90),
                         weighted by cosθ (a Lambertian emitter).

    Returns (angles_deg, weights). Raises ValueError on an unknown kind or
    ``n_rays`` < 1."""
    if n_rays < 1:
        raise ValueError("n_rays must be >= 1")
    kind = source_config.get("kind", "collimated")
    if kind == "collimated":
        a = float(source_config.get("angle_deg", 0.0))
        if not -90.0 < a < 90.0:
            raise ValueError(f"angle_deg = {a:g}: light meets the face at under 90 degrees from its normal")
        return [a] * n_rays, [1.0 / n_rays] * n_rays
    a_max = float(source_config.get(
        "half_angle_deg", source_config.get("max_angle_deg", 90.0)))
    if not 0.0 < a_max <= 90.0:
        raise ValueError(f"the source's half angle, {a_max:g}, must be over 0 and at most 90 degrees from the normal")
    angles = [a_max * (k + 0.5) / n_rays for k in range(n_rays)]
    if kind == "cone":
        weights = [1.0 / n_rays] * n_rays
    elif kind == "lambertian":
        raw = [math.cos(math.radians(t)) for t in angles]
        total = sum(raw)
        weights = [r / total for r in raw]
    else:
        raise ValueError(f"unknown source kind {kind!r}")
    return angles, weights


def _histogram(samples, n_bins: int, lo: float = 0.0, hi: float = 90.0):
    """Weighted histogram of (angle, energy) ``samples`` into ``n_bins`` over
    [lo, hi]. Returns a list of {angle_deg (bin centre), intensity}."""
    width = (hi - lo) / n_bins
    bins = [0.0] * n_bins
    for angle, energy in samples:
        idx = int((angle - lo) / width) if width > 0 else 0
        idx = min(max(idx, 0), n_bins - 1)
        bins[idx] += energy
    return [{"angle_deg": round(lo + (i + 0.5) * width, 4),
             "intensity": round(b, 6)} for i, b in enumerate(bins)]


def trace_bundle(n1: float, n2: float, source_config: dict | None = None,
                 n_rays: int = 64, absorption: float = 0.0,
                 target_half_angle_deg: float | None = None,
                 n_bins: int = 18) -> dict:
    """Deterministic, energy-conserving trace of a ray bundle across one n1→n2
    dielectric interface — the pure-Python oracle behind ``optics_raytrace``.

    Each ray carries unit energy split, exactly, by Fresnel / TIR plus an optional
    bulk-absorption fraction ``absorption`` (0..1, a lumped Beer–Lambert loss
    before the interface). Per ray: ``absorbed`` = absorption; the remaining
    (1−absorption) hits the interface — totally reflected (→ leakage) above the
    critical angle, else split into transmitted (→ efficiency) and reflected
    (→ leakage). When ``target_half_angle_deg`` is set, only transmitted rays
    exiting within that cone count toward ``efficiency`` (off-target transmitted
    light becomes leakage). By construction ``efficiency + leakage + absorbed`` ==
    1 to floating point (reported as ``energy_balance``).

    ``source_config`` is :func:`sample_source`'s (default collimated, normal
    incidence). Returns {n_rays, n1, n2, critical_angle_deg, efficiency,
    leakage_fraction, absorbed_fraction, tir_fraction, energy_balance,
    exit_distribution:[{angle_deg, intensity}], hotspot_locations:[{angle_deg,
    intensity}]}."""
    check_slab(n1, n2, absorption)
    source_config = source_config or {"kind": "collimated", "angle_deg": 0.0}
    angles, weights = sample_source(source_config, n_rays)
    theta_c = critical_angle(n1, n2)

    efficiency = leakage = absorbed = tir = 0.0
    exit_samples = []                                # (exit_angle_deg, energy)
    for theta_i, w in zip(angles, weights):
        absorbed += w * absorption
        remaining = w * (1.0 - absorption)
        fr = fresnel_reflectance(theta_i, n1, n2)
        if fr["tir"]:
            leakage += remaining                     # trapped — never exits
            tir += remaining
            continue
        transmitted = remaining * fr["transmittance"]
        leakage += remaining * fr["reflectance"]     # surface reflection
        theta_t = refract_angle(theta_i, n1, n2)
        exit_samples.append((theta_t, transmitted))
        if target_half_angle_deg is None or theta_t <= target_half_angle_deg:
            efficiency += transmitted
        else:
            leakage += transmitted                   # exits, but off the target

    dist = _histogram(exit_samples, n_bins)
    hot = sorted((b for b in dist if b["intensity"] > 0),
                 key=lambda b: b["intensity"], reverse=True)[:3]
    return {
        "n_rays": n_rays,
        "n1": n1,
        "n2": n2,
        "critical_angle_deg": (round(theta_c, 4) if theta_c is not None else None),
        "efficiency": round(efficiency, 6),
        "leakage_fraction": round(leakage, 6),
        "absorbed_fraction": round(absorbed, 6),
        "tir_fraction": round(tir, 6),
        "energy_balance": round(efficiency + leakage + absorbed, 6),
        "exit_distribution": dist,
        "hotspot_locations": hot,
    }


# --- rays through a solid ------------------------------------------------------

def trace_solid(hit, rays, n: float, size: float, max_hits: int = 2000) -> list:
    """Follow each ray through a solid of index ``n`` in air: Snell at every surface it
    can cross, total internal reflection where it cannot, no split rays.

    ``hit(point, direction, t_min)`` returns (t, outward unit normal) of the nearest
    surface beyond ``t_min``, or None; ``size`` is the solid's largest dimension. Per ray:
    {status: 'exited' | 'missed' | 'trapped', path, and when exited exit_point, exit_dir,
    turn_deg, n_tir, transmission (product of the Fresnel transmittances, unpolarized)}."""
    if n < 1.0:
        raise ValueError("the solid's refractive index must be >= 1")
    dot = lambda a, b: a[0] * b[0] + a[1] * b[1] + a[2] * b[2]  # noqa: E731
    out = []
    for r in rays:
        x = [float(v) for v in r["origin"]]
        d = [float(v) for v in r["dir"]]
        length = math.sqrt(dot(d, d))
        if length == 0:
            raise ValueError("a ray's dir must not be zero")
        d = d0 = [v / length for v in d]
        rec = {"status": "missed", "path": [x]}
        energy, n_tir, exited, inside = 1.0, 0, None, None
        for _ in range(max_hits):
            h = hit(x, d, 1e-7 * size)
            if h is None:
                break
            t, nrm = h
            x = [a + t * b for a, b in zip(x, d)]
            rec["path"].append(x)
            c = dot(d, nrm)
            inside = c > 0                                   # it reached this face from within
            n1, n2 = (n, 1.0) if inside else (1.0, n)
            if not inside:
                nrm, c = [-v for v in nrm], -c
            eta = n1 / n2
            k = 1.0 - eta * eta * (1.0 - min(c, 1.0) ** 2)
            if k < 0:
                d = [a - 2.0 * c * b for a, b in zip(d, nrm)]
                n_tir += 1
            else:
                d = [eta * a + (math.sqrt(k) - eta * c) * b for a, b in zip(d, nrm)]
                energy *= fresnel_reflectance(math.degrees(math.acos(min(c, 1.0))), n1, n2)["transmittance"]
                exited, inside = (x if inside else None), not inside
        else:
            inside = True
        if inside:                                           # still in there (or lost at an edge)
            rec["status"] = "trapped"
        elif exited:
            turn = math.degrees(math.acos(max(-1.0, min(1.0, dot(d, d0)))))
            rec.update(status="exited", exit_point=exited, exit_dir=d, turn_deg=turn,
                       n_tir=n_tir, transmission=energy)
        out.append(rec)
    return out


def triangle_hit(triangles, smooth_deg: float = 30.0):
    """(hit, size) for :func:`trace_solid` from a closed triangle mesh (n x 3 x 3).

    Neighbouring facets that meet at under ``smooth_deg`` belong to one curved surface: the
    normal is interpolated across them, since a facet's own normal is wrong by up to half
    the facet angle and a lens doubles that in the ray."""
    import numpy as np
    tri = np.asarray(triangles, float)
    e1, e2 = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    area = np.cross(e1, e2)
    keep = np.linalg.norm(area, axis=1) > 0
    tri, e1, e2, area = tri[keep], e1[keep], e2[keep], area[keep]
    if len(tri) < 4:
        raise ValueError("the mesh has no closed surface")
    if np.einsum("ij,ij->", tri[:, 0], area) < 0:            # wound inside out
        area = -area
    flat = area / np.linalg.norm(area, axis=1)[:, None]
    size = float(np.ptp(tri.reshape(-1, 3), axis=0).max())
    _, vid = np.unique(np.round(tri.reshape(-1, 3) / (size * 1e-6)).astype(np.int64), axis=0,
                       return_inverse=True)
    vid = vid.reshape(-1)
    order = np.argsort(vid, kind="stable")
    groups = np.split(order, np.flatnonzero(np.diff(vid[order])) + 1)
    # weight by the facet's angle at the corner: independent of how the surface was cut up
    ang = np.empty((len(tri), 3))
    for i in range(3):
        a, b = tri[:, (i + 1) % 3] - tri[:, i], tri[:, (i + 2) % 3] - tri[:, i]
        ang[:, i] = np.arctan2(np.linalg.norm(np.cross(a, b), axis=1), np.einsum("ij,ij->i", a, b))
    corner, cos_s = np.empty((len(tri) * 3, 3)), math.cos(math.radians(smooth_deg))
    for g in groups:
        f = flat[g // 3]
        corner[g] = ((f @ f.T > cos_s) * ang[g // 3, g % 3]) @ f
    corner = (corner / np.linalg.norm(corner, axis=1)[:, None]).reshape(-1, 3, 3)

    def hit(x, d, t_min):
        d = np.asarray(d)
        h = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, h)
        with np.errstate(divide="ignore", invalid="ignore"):
            s = np.asarray(x) - tri[:, 0]
            u = np.einsum("ij,ij->i", s, h) / det
            q = np.cross(s, e1)
            v = q @ d / det
            t = np.einsum("ij,ij->i", e2, q) / det
        t = np.where((u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > t_min), t, np.inf)
        i = int(np.argmin(t))
        if not np.isfinite(t[i]):
            return None
        m = corner[i].T @ np.array([1 - u[i] - v[i], u[i], v[i]])
        m /= np.linalg.norm(m)
        if (m @ d) * (flat[i] @ d) <= 0:                     # at grazing incidence keep the facet's side
            m = flat[i]
        return float(t[i]), [float(c) for c in m]

    return hit, size
