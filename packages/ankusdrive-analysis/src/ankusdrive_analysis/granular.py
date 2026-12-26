"""Granular / powder-mechanics closed-form oracles — the analytic anchors the
YADE discrete-element (DEM) path (``dem_pack_submit`` / ``dem_flow_submit``) is
gated against.

Pure-Python, FreeCAD-free (same property ``nonlinear.py`` and ``jobs.py`` have),
so the band contract is testable on the no-solver CI lane. Three handbook
results for poured / flowing granular media, each the correlation twin of a real
YADE solve. Unlike the structural oracles (elastica / Hertz are *exact* theory),
granular packing and discharge are empirical **correlations** — so every result
here carries ``fidelity="correlation"`` and an honest BAND, never a fake "exact".
The band IS the oracle: a DEM solve passes by landing inside it.

* **Random close packing** (``packing_fraction``) — monodisperse hard spheres
  poured and tapped settle near the *random-close-packing* (RCP) limit
  φ ≈ 0.64. The ordered crystalline limits FCC/HCP φ = π/√18 ≈ 0.7405 bracket it
  from above; *random-loose packing* (RLP, frictional, gently deposited)
  φ ≈ 0.55–0.60 brackets it from below. A poured DEM pile must land in the
  random band 0.60–0.66, well short of the crystalline 0.74.

* **Beverloo's law** (``beverloo_discharge``) — gravity discharge of a granular
  solid from a flat-bottomed hopper through an orifice of size D:
  W = C·ρ_bulk·√g·(D − k·d)^2.5 (mass flow per unit time). The flow scales as
  the (empty-annulus-corrected) outlet to the **2.5 power** and is essentially
  *independent of fill height* — the defining non-Torricelli signature of a
  granular column (a "Janssen" stress screen, not a fluid head). The exponent
  2.5 (3-D) is the gate.

* **Angle of repose** (``angle_of_repose``) — the free-surface slope of a poured
  pile rises monotonically with the inter-particle friction coefficient μ. A
  bounded correlation θ ≈ atan(c·μ) (saturating below the μ→∞ limit) gives a
  bracketed band; the monotone trend (more friction → steeper pile) is the gate.

SI units throughout: lengths m, density kg/m³, g m/s², mass-flow kg/s, angles
returned in degrees. ``fidelity="correlation"`` everywhere; ``band`` gives the
[low, high] the real solve must fall inside, and ``valid_range_ok`` flags when
the inputs leave the correlation's regime. Escalate to ``dem_pack_submit`` /
``dem_flow_submit`` (the real YADE solve) for wall effects and actual friction; both
take equal spheres in a rectangular box only.
"""
from __future__ import annotations

import math

import numpy as np

from . import materials, plausibility

# Ordered (crystalline) and random packing limits for monodisperse hard spheres.
PHI_FCC_HCP = math.pi / math.sqrt(18.0)   # 0.74048… — densest lattice (Kepler)
PHI_RCP = 0.6366                           # random close packing (Scott & Kilgour)
PHI_RLP = 0.555                            # random loose packing (frictional)
# A poured monodisperse pile lands in the random band, never the crystal:
RANDOM_BAND = (0.60, 0.66)


# Rubber on rubber, the grippiest pair of dry grains, slides at about 1.2 (50 degrees);
# minerals, glass and metals at 0.1 to 0.8.
FRICTION_MAX = 1.2


def _finite(**values) -> None:
    """Refuse NaN and infinity: every comparison below lets NaN through."""
    if bad := [k for k, v in values.items() if v is not None and not math.isfinite(v)]:
        raise ValueError(f"{', '.join(bad)} must be a finite number")


def grain_doubts(particle_d_m, name: str = "particle_d_m") -> list:
    """Why grains of this diameter are not the free-flowing solid these models are about."""
    d = float(particle_d_m)
    if d < 50e-6:                                      # Geldart's group C, with a margin
        return [f"{name} = {d:.3g} m: grains under about 50 micron are cohesive powder, which arches and floods; "
                "this model has only gravity and friction. Check the unit (m), or test the powder in a shear cell"]
    if d > 0.5:                                        # run-of-mine ore stops at about 0.5 m
        return [f"{name} = {d:.3g} m is a boulder, not a grain. Check the unit: a 6 mm grain is 0.006 m"]
    return []


def outlet_doubts(outlet_m, name: str = "outlet_m") -> list:
    """Why this is not a hopper outlet: silos have up to about 1 m, ore bins and mine draw
    points up to about 3 m."""
    if float(outlet_m) <= 3.0:
        return []
    return [f"{name} = {float(outlet_m):.3g} m is wider than any hopper outlet (silos 1 m, ore bins and draw points "
            f"3 m). Check the unit: 36 mm is 0.036 m"]


def air_doubts(outlet_m, particle_d_m, bulk_density_kg_m3, mass_flow_kg_s) -> list:
    """Why air holds this flow back: neither Beverloo nor the DEM here has any.

    The drag on one grain falling at the outlet's mean speed, over its weight, with
    Cd = 20 Re^(-2/3) (Re 1 to 100) and grains filling 0.6 of the bed. At a half the flow is
    about 20 % under Beverloo's, which is all of Beverloo's own scatter."""
    v = mass_flow_kg_s / (bulk_density_kg_m3 * math.pi / 4.0 * outlet_m ** 2)
    drag = (15.0 * 1.2 ** (1 / 3) * 1.8e-5 ** (2 / 3) * v ** (4 / 3)
            / (bulk_density_kg_m3 / 0.6 * 9.81 * particle_d_m ** (5 / 3)))
    if not drag > 0.5:
        return []
    return [f"air drag is {drag:.2g} of the weight of a {1000 * particle_d_m:.3g} mm grain at this outlet's {v:.2g} m/s: air "
            "holds back grains so fine or light, and the real flow is over 20 % less. Measure it, or aerate the outlet"]


def friction_doubts(friction_coeff, name: str = "friction_coeff", angle_deg=None) -> list:
    """Why no pair of dry grains slides at this friction coefficient (or ``angle_deg``)."""
    if not float(friction_coeff) > FRICTION_MAX:
        return []
    if angle_deg is not None:
        return [f"{name} = {float(angle_deg):g} degrees is a friction coefficient of {float(friction_coeff):.2g}: no dry "
                "grains slide above about 50 degrees (1.2, rubber). It is the friction of one contact, not the "
                "slope of a pile: glass is about 15, sand 30"]
    return [f"{name} = {float(friction_coeff):g} is above the friction of any dry grains (1.2, rubber); a pile stops "
            "steepening near 40-45 degrees well before. It is a coefficient, not an angle in degrees: 26 degrees is 0.49"]


def contact_overlap(young_pa: float, radius_m: float, density: float, n_spheres: int, box_m,
                    friction_coeff: float = 0.0) -> float:
    """How far the bottom grains of a settled DEM bed overlap, as a fraction of their diameter.

    A YADE contact of two equal spheres has stiffness E·d/2, and one under a pressure p carries
    about p·d², so the overlap is 2p/E of a diameter. p is the bed's weight, less what friction
    hangs on the walls (Janssen, stress ratio 0.5). A box with a height holds no more than that
    much bed. In five settled YADE beds of 2e4 to 1e6 Pa the mean pair overlapped by 0.2 to 0.9
    of this and the deepest by 1.5 to 5 times it."""
    area = float(box_m[0]) * float(box_m[1])
    weight = density * 9.81 * n_spheres * 4.0 / 3.0 * math.pi * radius_m ** 3 / area
    if len(box_m) > 2:
        weight = min(weight, density * PHI_RCP * 9.81 * box_m[2])
    hung = density * 0.6 * 9.81 * area / (2 * (box_m[0] + box_m[1]) * friction_coeff * 0.5) if friction_coeff else math.inf
    p = weight if math.isinf(hung) else hung * -math.expm1(-weight / hung)
    return 2.0 * p / young_pa


def dem_doubts(problem: dict) -> list:
    """Why a DEM bed is not one of real grains: their size, weight, friction or stiffness.
    ``problem`` has radius_m, density, friction_deg, young_pa, n_spheres and box_m. Raises
    ValueError when they are so soft that the bed collapses into itself."""
    mu = math.tan(math.radians(problem["friction_deg"]))
    why = [*grain_doubts(2 * problem["radius_m"], "grain diameter"),
           plausibility.outside("density_kg_m3", problem["density"], "density") or plausibility.feather(problem["density"], "density", 1e3),
           *friction_doubts(mu, "friction_deg", problem["friction_deg"])]
    lap = contact_overlap(problem["young_pa"], problem["radius_m"], problem["density"], problem["n_spheres"],
                          problem["box_m"], mu)
    # Softening grains for speed is fair while they stay all but rigid. At 1 % of a diameter,
    # the usual DEM limit, the bed is 3 % too dense: as much as the packing band is wide.
    if lap > 0.01:
        msg = (f"young_pa = {problem['young_pa']:.3g} Pa is too soft: the grains at the bottom overlap by {100 * lap:.2g} % "
               f"of a diameter, and over 1 % they are no longer grains. Use at least {problem['young_pa'] * lap / 0.01:.1g} Pa "
               "(1e6 to 1e7 is usual; real glass is 7e10)")
        if lap > 0.1:
            raise ValueError(msg)
        why.append(msg)
    return [w for w in why if w]


def bed_motion(unbalanced, solid_fraction, quiet: float, steps: str) -> tuple:
    """(doubts, notes) on whether a DEM bed had come to rest, from YADE's unbalanced force ratio
    at the last step and the whole bed's solid fraction. ``steps`` is the argument to raise.

    In settled beds stopped early, the fraction was within 0.004 of its final value below a
    ratio of 0.05, and 0.01 short at 0.09. Over ``quiet`` that is still worth a note. Grains in
    free fall can read as balanced too, but no bed is under 0.35 solid."""
    if solid_fraction < 0.35 or not unbalanced < 0.05:             # NaN when no grain touches another yet
        return [f"the bed was still moving (unbalanced force {unbalanced:.2g}, {solid_fraction:.2f} solid): raise `{steps}`"], []
    if unbalanced >= quiet:
        return [], [f"the bed was all but settled (unbalanced force {unbalanced:.2g}); raise `{steps}` for the last 0.004 of "
                    "its solid fraction"]
    return [], []


def _resolve(explicit, material, accessor, what):
    """Take an explicit value, else pull ``accessor`` off a Materials-DB card."""
    if explicit is not None:
        if explicit <= 0:
            raise ValueError(f"{what} must be > 0")
        return float(explicit)
    if material:
        try:
            val = materials.numeric(materials.get(material), accessor)
        except (materials.MaterialNotFound, KeyError):
            val = None
        if val:
            return val
    raise ValueError(f"provide {what} or a material that carries it")


# --- random close packing -----------------------------------------------------

# Where random packings of frictional equal spheres jam (friction coefficient, fraction),
# from simulations of slowly prepared beds; good to about ±0.02.
_POURED = ((0.0, 0.639), (0.1, 0.614), (0.2, 0.595), (0.5, 0.574), (1.0, 0.556), (10.0, 0.544))


def packing_fraction(
    regime: str = "random_close",
    coordination: float | None = None,
    friction_coeff: float | None = None,
) -> dict:
    """Reference solid-volume fraction φ for monodisperse hard spheres (no solver)
    — the correlation band a poured/tapped DEM pack is gated against.

    ``regime`` selects the anchor:
      * ``'random_close'`` (RCP, default) — poured-and-tapped, φ ≈ 0.637, the
        target band 0.60–0.66 a real settle must hit.
      * ``'random_loose'`` (RLP) — gently deposited frictional grains, φ ≈ 0.555.
      * ``'poured'`` (needs ``friction_coeff``) — what a bed of grains with that friction
        settles to: 0.64 without friction, falling to about 0.57 at μ = 0.5.
      * ``'fcc'`` / ``'hcp'`` / ``'crystalline'`` — the ordered Kepler limit
        φ = π/√18 ≈ 0.7405 (the ceiling a *random* pile must stay below).

    The packing fraction is a structural correlation, not an exact theorem (RCP
    has no closed form), so ``fidelity='correlation'`` and ``band`` give the
    honest [low, high]. The void fraction is 1 − φ; the mean coordination number
    for RCP is ≈ 6 (isostatic for frictional spheres) and ≈ 12 for FCC/HCP — pass
    ``coordination`` to report its margin to the regime's expected contact count.

    Escalate to ``dem_pack_submit`` (a real YADE settle of equal spheres in a box) for wall
    and friction effects. No tool here covers size distributions, non-spherical grains or
    cohesion. Returns {regime,
    packing_fraction, void_fraction, band, expected_coordination, coordination,
    coordination_ok, fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    _finite(coordination=coordination, friction_coeff=friction_coeff)
    r = regime.lower()
    if r in ("random_close", "rcp", "close"):
        phi, band, z_exp, label = PHI_RCP, RANDOM_BAND, 6.0, "random_close"
    elif r in ("random_loose", "rlp", "loose"):
        phi, band, z_exp, label = PHI_RLP, (0.54, 0.60), 4.0, "random_loose"
    elif r == "poured":
        if friction_coeff is None or friction_coeff < 0:
            raise ValueError("regime 'poured' needs friction_coeff >= 0")
        phi = float(np.interp(friction_coeff, *zip(*_POURED)))
        band, z_exp, label = (phi - 0.025, phi + 0.025), 4.0 + 2.0 / (1 + 5 * friction_coeff), "poured"
    elif r in ("fcc", "hcp", "crystalline", "ordered"):
        phi, band, z_exp, label = PHI_FCC_HCP, (0.72, 0.7405), 12.0, "crystalline"
    else:
        raise ValueError(
            "regime must be 'random_close', 'random_loose', 'poured', or 'fcc'/'hcp'")

    warnings = friction_doubts(friction_coeff or 0.0)
    coord_ok = None
    if coordination is not None:
        if coordination < 0:
            raise ValueError("coordination must be >= 0")
        # within ±35% of the regime's expected mean contact count
        coord_ok = abs(coordination - z_exp) <= 0.35 * z_exp
        if not coord_ok:
            warnings.append(
                f"coordination {coordination:g} far from the {label} expectation "
                f"~{z_exp:g} — pack may not be in this regime")

    return {
        "regime": label,
        "packing_fraction": round(phi, 6),
        "void_fraction": round(1.0 - phi, 6),
        "band": [round(band[0], 4), round(band[1], 4)],
        "expected_coordination": z_exp,
        "coordination": coordination,
        "coordination_ok": coord_ok,
        "fidelity": "correlation",
        "band_pct": round(100.0 * (band[1] - band[0]) / phi, 2),
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "dem_pack_submit",
    }


def bulk_fraction(positions, box_m, inset_radii: float = 2.5):
    """Solid fraction inside the bed, clear of the walls and the free surface, or None when
    the bed is too small to have such a region.

    ``positions`` are settled spheres [x, y, z, r] in a box [Lx, Ly] centred on the origin
    with its floor at z = 0. The cell is sampled on a fine grid of points. Counting the
    centres in it instead gives every grain near an edge its full volume, and the ordered
    layers beside a wall put up to 11 % too many there."""
    p = np.asarray(positions, dtype=float)
    if not len(p):
        return None
    r = p[:, 3].max()
    tops = np.sort(p[:, 2] + p[:, 3])
    lo = np.array([-box_m[0] / 2, -box_m[1] / 2, 0.0]) + inset_radii * r
    hi = np.array([box_m[0] / 2, box_m[1] / 2, tops[int(0.95 * (len(p) - 1))]]) - inset_radii * r
    if (hi - lo <= 6 * r).any():
        return None
    n = np.ceil((hi - lo) / (r / 7.3)).astype(int)     # not a divisor of the layer spacing
    axes = [lo[a] + (np.arange(n[a]) + 0.5) * (hi[a] - lo[a]) / n[a] for a in range(3)]
    full = np.zeros(n, dtype=bool)
    for c, ri in zip(p[:, :3], p[:, 3]):
        cut = [slice(*np.searchsorted(axes[a], (c[a] - ri, c[a] + ri))) for a in range(3)]
        dx, dy, dz = ((axes[a][cut[a]] - c[a]) ** 2 for a in range(3))
        full[tuple(cut)] |= dx[:, None, None] + dy[None, :, None] + dz[None, None, :] <= ri * ri
    return float(full.mean())


def pack_band_gate(packing_fraction, packing_fraction_bulk, band):
    """Gate a settled DEM bed against a packing band (issue #471).

    The RCP band describes BULK packing. The whole-bed fraction of a finite box
    includes the loosely packed wall and free-surface layers, which deflate it
    well below RCP for a bed only a few diameters across. So gate on the
    wall-free ``packing_fraction_bulk`` when the runner could define an interior
    cell, and fall back to the whole-bed value only when the bed is too shallow
    or narrow to have one (bulk is None). Returns {in_band, gated_on,
    gated_fraction}; ``gated_on`` is 'packing_fraction_bulk' or
    'packing_fraction'."""
    if packing_fraction_bulk is not None:
        gated_on, phi = "packing_fraction_bulk", packing_fraction_bulk
    else:
        gated_on, phi = "packing_fraction", packing_fraction
    lo, hi = band
    return {"in_band": lo <= phi <= hi, "gated_on": gated_on,
            "gated_fraction": phi}


# --- Beverloo hopper discharge ------------------------------------------------

def _narrow(outlet_m, particle_d_m, name: str = "outlet") -> list:
    ratio = outlet_m / particle_d_m
    if ratio >= 6.0 - 1e-9:
        return []
    return [f"{name}/grain = {ratio:.1f} < 6 — orifice too narrow; flow can "
            "arch/jam and Beverloo over-predicts (use dem_flow_submit)"]


def beverloo_discharge(
    outlet_m: float,
    particle_d_m: float,
    bulk_density_kg_m3: float | None = None,
    material: str | None = None,
    discharge_coeff: float = 0.58,
    shape_factor: float = 1.4,
    g_m_s2: float = 9.81,
) -> dict:
    """Beverloo gravity-discharge mass flow from a flat-bottomed hopper (no solver)
    — the correlation twin a real YADE silo solve is gated against.

    W = C·ρ_bulk·√g·(D − k·d)^2.5  [kg/s], with outlet D (``outlet_m``), grain
    diameter d (``particle_d_m``), bulk density ρ_bulk (``bulk_density_kg_m3`` or a
    Materials-DB ``material`` times an assumed φ≈0.64 if the card carries solid
    density), Beverloo coefficient C (``discharge_coeff`` ≈ 0.55–0.65) and the
    empty-annulus factor k (``shape_factor`` ≈ 1.4 for spheres). The flow goes as
    the corrected outlet to the **2.5 power** (3-D) and is independent of fill
    height — the granular (non-Torricelli) signature. ``mass_flow`` is that W;
    ``flow_exponent`` = 2.5 is the gate a two-outlet DEM sweep must reproduce
    (log-log slope of W vs D).

    Valid while the outlet clears several grains (D ≳ 6·d), air does not hold the grains
    back (fine or light ones, :func:`air_doubts`) and the outlet is well below the
    hopper width (no Janssen wall jamming); outside that the empty-annulus
    correction breaks and the flow can arch/jam — escalate to ``dem_flow_submit``.
    Returns {outlet_m, particle_d_m, effective_outlet_m, bulk_density_kg_m3,
    mass_flow_kg_s, flow_exponent, discharge_coeff, shape_factor, fidelity,
    band, band_pct, valid_range_ok, warnings, escalate_to}."""
    _finite(outlet_m=outlet_m, particle_d_m=particle_d_m, bulk_density_kg_m3=bulk_density_kg_m3,
            discharge_coeff=discharge_coeff, shape_factor=shape_factor, g_m_s2=g_m_s2)
    if outlet_m <= 0 or particle_d_m <= 0:
        raise ValueError("outlet_m and particle_d_m must be > 0")
    if discharge_coeff <= 0 or shape_factor < 0 or g_m_s2 <= 0:
        raise ValueError("discharge_coeff and g_m_s2 must be > 0 and shape_factor >= 0")
    rho = _resolve(bulk_density_kg_m3, material, "density_kg_m3",
                   "bulk_density_kg_m3")
    # if pulled from a card it is the SOLID density; bulk ≈ φ·solid (RCP ~0.64)
    if bulk_density_kg_m3 is None and material:
        rho *= PHI_RCP

    eff = outlet_m - shape_factor * particle_d_m
    warnings = [*outlet_doubts(outlet_m), *grain_doubts(particle_d_m)]
    if bulk_density_kg_m3 is not None:
        warnings += [w for w in [plausibility.outside("bulk_density_kg_m3", rho, "bulk_density_kg_m3")] if w]
        if material and not warnings:
            solid = _resolve(None, material, "density_kg_m3", "bulk_density_kg_m3")
            # poured beds are 0.05 (fluffy powders) to 0.85 (graded gravel) solid
            if not 0.05 < rho / solid < 0.9:
                warnings.append(f"bulk_density_kg_m3 = {rho:.4g} is {rho / solid:.2g} of the {solid:.4g} kg/m3 of solid "
                                f"{material}; a poured bed is about 0.6. Check the unit, or give one of the two")
    warnings += _narrow(outlet_m, particle_d_m)
    if eff <= 0:
        warnings.append(
            "effective outlet (D − k·d) <= 0 — the empty annulus closes the "
            "orifice; no steady flow")
        mass_flow = 0.0
    else:
        mass_flow = discharge_coeff * rho * math.sqrt(g_m_s2) * eff ** 2.5
        warnings = warnings or air_doubts(outlet_m, particle_d_m, rho, mass_flow)

    return {
        "outlet_m": round(float(outlet_m), 6),
        "particle_d_m": round(float(particle_d_m), 6),
        "effective_outlet_m": round(eff, 6),
        "bulk_density_kg_m3": round(rho, 4),
        "mass_flow_kg_s": round(mass_flow, 8),
        "flow_exponent": 2.5,
        "discharge_coeff": discharge_coeff,
        "shape_factor": shape_factor,
        "fidelity": "correlation",
        # the gate is the EXPONENT, not the absolute flow: 2.5 ± 0.3
        "band": [2.2, 2.8],
        "band_pct": 20.0,                              # of the flow: C 0.55-0.65, k 1-2
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "dem_flow_submit",
    }


def beverloo_exponent(
    outlet1_m: float,
    flow1_kg_s: float,
    outlet2_m: float,
    flow2_kg_s: float,
    particle_d_m: float = 0.0,
    shape_factor: float = 1.4,
) -> dict:
    """Recover the Beverloo flow exponent from two measured (outlet, mass-flow)
    points — the reduction a two-outlet DEM discharge sweep is gated against.

    The log-log slope n = ln(W₂/W₁)/ln(D'₂/D'₁) over the empty-annulus-corrected
    outlets D' = D − k·d should land at the granular 3-D value **2.5**, NOT the
    Torricelli/fluid 2.0 of a draining tank — that contrast (2.5 vs 2.0) is the
    physics gate. Set ``particle_d_m`` to apply the (D − k·d) correction; leave 0
    to use the raw outlets. Returns {exponent, band, in_band, torricelli_exponent,
    fidelity, valid_range_ok, warnings}."""
    _finite(outlet1_m=outlet1_m, flow1_kg_s=flow1_kg_s, outlet2_m=outlet2_m, flow2_kg_s=flow2_kg_s,
            particle_d_m=particle_d_m, shape_factor=shape_factor)
    if min(outlet1_m, outlet2_m, flow1_kg_s, flow2_kg_s) <= 0 or particle_d_m < 0:
        raise ValueError("outlets and flows must be > 0, and particle_d_m >= 0")
    if outlet1_m == outlet2_m:
        raise ValueError("need two distinct outlet sizes")
    d1 = outlet1_m - shape_factor * particle_d_m
    d2 = outlet2_m - shape_factor * particle_d_m
    if d1 <= 0 or d2 <= 0:
        raise ValueError("effective outlet (D − k·d) <= 0 for one point")
    n = math.log(flow2_kg_s / flow1_kg_s) / math.log(d2 / d1)
    band = (2.2, 2.8)
    warnings = [*outlet_doubts(outlet1_m, "outlet1_m"), *outlet_doubts(outlet2_m, "outlet2_m")]
    if particle_d_m:
        warnings += [*grain_doubts(particle_d_m), *_narrow(outlet1_m, particle_d_m, "outlet1"),
                     *_narrow(outlet2_m, particle_d_m, "outlet2")]
    # a rate is known to about 3 %, and over ln(D2/D1) = 0.1 that is the whole ±0.3 band
    if abs(math.log(d2 / d1)) < 0.1:
        warnings.append(f"the two outlets are only {100 * abs(d2 / d1 - 1):.2g} % apart: 3 % of error in a flow moves the "
                        f"exponent by {0.03 / abs(math.log(d2 / d1)):.1g}. Take outlets a factor 1.3 or more apart")
    elif not 1.0 <= n <= 5.0:              # a slot 1.5, a fluid 2, a hole 2.5; near jamming, uncorrected, 4
        warnings.append(f"an exponent of {n:.3g} is no steady flow of any kind (a slot 1.5, a fluid 2, grains 2.5): check "
                        "that both outlets and both flows are in the same unit, and that neither run jammed")
    return {
        "exponent": round(n, 4),
        "band": list(band),
        "in_band": band[0] <= n <= band[1],
        "torricelli_exponent": 2.0,
        "fidelity": "correlation",
        "valid_range_ok": not warnings,
        "warnings": warnings,
    }


# --- angle of repose ----------------------------------------------------------

def angle_of_repose(
    friction_coeff: float,
    saturation: float = 1.0,
) -> dict:
    """Free-surface repose angle of a poured monodisperse pile vs inter-particle
    friction μ (no solver) — the monotone correlation a DEM pile is gated against.

    θ_repose ≈ atan(``saturation``·μ): the pile steepens with friction and
    saturates toward a bulk limit (sliding never fully reaches the μ→∞ vertical
    because rolling/rearrangement relaxes the slope). ``saturation`` (≈0.8–1.0)
    rolls the micro-friction down to the bulk angle. The defining gate is the
    **trend**: a higher-μ DEM pile must repose at a STEEPER angle than a lower-μ
    one — so this returns a band around the correlation and a partner helper
    (``repose_increases_with_friction``) for the two-μ monotonicity check.

    Frictionless spheres (μ=0) give a flat-ish pile (θ→0, they avalanche to the
    container slope); real powders sit at 25–40°. Beyond μ≈1 the angle plateaus
    near 40–45°. Cohesion (wet/fine powders) can exceed this — escalate to
    ``dem_pack_submit``. Returns {friction_coeff, repose_deg, band,
    fidelity, band_pct, valid_range_ok, warnings, escalate_to}."""
    _finite(friction_coeff=friction_coeff)
    if friction_coeff < 0:
        raise ValueError("friction_coeff must be >= 0")
    if not (0.0 < saturation <= 1.5):
        raise ValueError("saturation must be in (0, 1.5]")
    theta = math.degrees(math.atan(saturation * friction_coeff))
    # ±25% band (correlation, scatter is large in real piles)
    lo, hi = 0.75 * theta, min(1.25 * theta + 3.0, 60.0)
    warnings = friction_doubts(friction_coeff)
    if saturation < 0.5:                               # it is 0.8 to 1 for real grains
        warnings.append(f"saturation = {saturation:g} is not physical: it is the share of the grains' friction that the "
                        "pile shows, 0.8 to 1, not a moisture content. Damp grains stand steeper than any answer here")
    return {
        "friction_coeff": round(float(friction_coeff), 6),
        "repose_deg": round(theta, 4),
        "band": [round(lo, 4), round(hi, 4)],
        "fidelity": "correlation",
        "band_pct": 25.0,
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "dem_pack_submit",
    }


def repose_increases_with_friction(
    mu_low: float,
    repose_low_deg: float,
    mu_high: float,
    repose_high_deg: float,
) -> dict:
    """Monotonicity gate for a two-μ repose sweep — the higher-friction pile must
    repose STEEPER. Returns {monotone, delta_deg, mu_low, mu_high, fidelity}.

    This is the strongest, assumption-free granular gate: regardless of the exact
    correlation, raising inter-particle friction can only steepen (never flatten)
    a poured pile. A DEM run that violates it is wrong."""
    _finite(mu_low=mu_low, repose_low_deg=repose_low_deg, mu_high=mu_high, repose_high_deg=repose_high_deg)
    if not 0 <= mu_low < mu_high:
        raise ValueError("need mu_high > mu_low >= 0")
    warnings = friction_doubts(mu_high, "mu_high")
    if min(repose_low_deg, repose_high_deg) < 0 or max(repose_low_deg, repose_high_deg) >= 90:
        warnings.append(f"repose angles run from 0 to under 90 degrees, got {repose_low_deg:g} and {repose_high_deg:g}")
    # up to pi/2 it is an angle in radians: grains of this friction do not lie so flat
    elif flat := [f"{q:g}" for mu, q in ((mu_low, repose_low_deg), (mu_high, repose_high_deg)) if mu >= 0.1 and q < 1.6]:
        warnings.append(f"a repose angle of {' and '.join(flat)} degrees is flat ground: it looks like radians. Dry piles "
                        "stand at 20 to 45 degrees")
    delta = repose_high_deg - repose_low_deg
    return {
        "monotone": delta > 0,
        "delta_deg": round(delta, 4),
        "mu_low": round(float(mu_low), 6),
        "mu_high": round(float(mu_high), 6),
        "fidelity": "correlation",
        "valid_range_ok": not warnings,
        "warnings": warnings,
    }
