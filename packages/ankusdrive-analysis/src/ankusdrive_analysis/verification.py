"""Solution verification — how much of a solved number is the discretization (issue #225).

Every other gate in AnkusDrive is a *validation* gate: compare the solve to a closed form
or a correlation and report the ratio. That works exactly where an oracle exists — the
pipe, the plate, the sphere. On arbitrary geometry there is no oracle, and the honest
question becomes the other one: **is this number converged with respect to the mesh, or
is it a property of the mesh?** That is verification, it needs no reference value, and
it is the only band available for a shape nobody has an analytic answer for.

The procedure here is the standard one (Roache's Grid Convergence Index, as codified in
ASME V&V 20-2009): solve the same case at 2–3 systematically refined meshes, fit the
observed order of convergence from how the answer moves, Richardson-extrapolate to zero
cell size, and report the extrapolation's uncertainty as a percentage band. With three
meshes the order is *measured*; with two it must be *assumed*, and the safety factor
triples to say so.

This module is deliberately family-agnostic — it takes numbers and mesh sizes, never a
case. The same three lines gate a CFD drag coefficient, an FEM peak stress, and a modal
frequency; only the caller knows what h means.

Pure-Python, FreeCAD-free, no solver. See ``tests/test_verification.py``.
"""
from __future__ import annotations

import math

# Roache's factor of safety on the extrapolated error. 1.25 is the ASME V&V 20 value for
# a three-mesh study where the order is OBSERVED; 3.0 is the two-mesh value, where the
# order had to be assumed and the band must cover being wrong about it.
_FS_THREE_MESH = 1.25
_FS_TWO_MESH = 3.0

# An observed order outside this range means the sequence is not in the asymptotic
# range (round-off, an unconverged solve, a mesh that changed topology, oscillation).
# We report the fitted value AND the clamped one used for the band, never silently swap.
_ORDER_MIN = 0.5
_ORDER_MAX = 4.0

# Levels this close differ by the solves' own scatter: a steady drag counts as settled within 0.5 %
_NOISE = 0.005
# Levels that diverge, wander or creep by more than this give no usable number
_VOID = 0.05


def _observed_order(f1: float, f2: float, f3: float, r21: float, r32: float) -> dict:
    """Fit the observed order of convergence p from three solutions on meshes with
    refinement ratios ``r21`` (medium/fine) and ``r32`` (coarse/medium).

    Solves the ASME V&V 20 fixed point

        p = |ln|ε32/ε21| + q(p)| / ln(r21),   q(p) = ln((r21^p − s)/(r32^p − s))

    with s = sign(ε32/ε21). For equal ratios q ≡ 0 and it closes in one step. Returns
    ``{order, converged_fit, sign, eps21, eps32}``; ``order`` is None when the sequence
    carries no information (two identical solutions)."""
    eps21 = f2 - f1
    eps32 = f3 - f2
    if eps21 == 0 or eps32 == 0:
        return {"order": None, "converged_fit": False, "sign": 0.0,
                "eps21": eps21, "eps32": eps32}
    ratio = eps32 / eps21
    s = 1.0 if ratio > 0 else -1.0
    p = abs(math.log(abs(ratio))) / math.log(r21)      # q = 0 first guess
    converged_fit = False
    for _ in range(60):
        try:
            q = math.log((r21 ** p - s) / (r32 ** p - s))
        except (ValueError, ZeroDivisionError, OverflowError):
            break
        p_new = abs(math.log(abs(ratio)) + q) / math.log(r21)
        if abs(p_new - p) < 1e-10:
            p, converged_fit = p_new, True
            break
        p = p_new
    return {"order": p, "converged_fit": converged_fit, "sign": s,
            "eps21": eps21, "eps32": eps32}


def grid_convergence(
    values,
    cell_sizes=None,
    cell_counts=None,
    *,
    assumed_order: float = 2.0,
    dimensions: int = 3,
) -> dict:
    """Grid Convergence Index for the same quantity solved on 2–3 refined meshes.

    ``values`` are the solved quantity **finest first**; the mesh is described either by
    ``cell_sizes`` (representative cell length h, same order as ``values``) or by
    ``cell_counts`` (total cells — h is then taken as N^(−1/``dimensions``), the standard
    representative size for an unstructured mesh). Refinement ratios come from those,
    so the meshes need not be refined by a constant factor; ASME asks for r ≳ 1.3 and
    anything below that lands in ``warnings``.

    With **three** values the order of convergence is OBSERVED from the sequence and the
    band uses Fs = 1.25. With **two** it cannot be, so ``assumed_order`` is used (default
    2.0, the formal order of a second-order scheme) and Fs = 3.0 — a materially wider
    band, which is the honest price of the missing mesh.

    The headline output is ``gci_pct``: the percentage band around the FINEST value
    inside which the mesh-independent answer is expected to lie. Treat it as this
    solve's ``band_pct`` when no analytic oracle exists. ``extrapolated_value`` is the
    Richardson estimate at h→0.

    Things that make the number untrustworthy are reported, never smoothed over:
    ``diverging`` True means the differences grow with refinement (a stress singularity, or within
    0.5 % the scatter of the solves): no limit can be fitted and ``extrapolated_value`` is None. ``monotonic`` False means the solutions oscillate (the extrapolation is not
    meaningful — the usual cause is an unconverged solve, not a mesh effect), and the band is at
    least the spread of the levels;
    ``asymptotic_ratio`` far from 1 means the meshes are not yet in the asymptotic range
    where the theory applies; ``order_clamped`` True means the fitted order was outside
    0.5–4 and the band was computed with the clamped value. Where the levels diverge, oscillate or creep
    (an order under 0.5) by more than 5 %, ``valid_range_ok`` is False and the band is void. It is None
    where they diverge or creep by less, and True within 0.5 %, the scatter of the solves, which the band then covers.

    Returns {n_levels, values, cell_sizes, refinement_ratios, observed_order,
    order_used, order_clamped, extrapolated_value, gci_pct, gci_coarse_pct, band_pct,
    relative_error_pct, monotonic, asymptotic_ratio, safety_factor, converged_fit,
    valid_range_ok, warnings}. Raises ValueError on fewer than 2 values, a values/mesh length mismatch,
    non-monotone mesh sizes, non-positive sizes/counts, or a number that is not finite."""
    vals = [float(v) for v in values]
    if not all(math.isfinite(v) for v in vals):
        raise ValueError(f"values must all be finite, not {vals}: a level without an answer has no place in the study")
    if not 0.0 < float(assumed_order) < math.inf:
        raise ValueError(f"assumed_order must be > 0, not {assumed_order}")
    if len(vals) < 2:
        raise ValueError("grid convergence needs at least 2 mesh levels "
                         "(3 to observe the order rather than assume it)")
    if len(vals) > 3:
        raise ValueError("pass the 3 finest levels; the GCI procedure is defined on "
                         "2 or 3 meshes")
    if (cell_sizes is None) == (cell_counts is None):
        raise ValueError("give exactly one of cell_sizes or cell_counts")
    if cell_sizes is not None:
        h = [float(v) for v in cell_sizes]
    else:
        counts = [float(v) for v in cell_counts]
        if not all(0.0 < c < math.inf for c in counts):
            raise ValueError("cell_counts must all be > 0 and finite")
        if dimensions not in (1, 2, 3):
            raise ValueError("dimensions must be 1, 2 or 3")
        h = [c ** (-1.0 / dimensions) for c in counts]
    if len(h) != len(vals):
        raise ValueError("values and the mesh description must be the same length")
    if not all(0.0 < v < math.inf for v in h):
        raise ValueError("cell sizes must be > 0 and finite")
    if any(a >= b for a, b in zip(h, h[1:])):
        raise ValueError("meshes must be ordered FINEST FIRST (strictly increasing "
                         "cell size)")

    warnings: list[str] = []
    ratios = [h[i + 1] / h[i] for i in range(len(h) - 1)]
    for i, r in enumerate(ratios):
        if r < 1.3:
            warnings.append(
                f"refinement ratio r{i + 2}{i + 1} = {r:.3g} is below the 1.3 ASME "
                "recommends — the solutions are too close for the fit to separate "
                "discretization error from noise")

    diverging = creeps = late = scatter = False
    spread = max(vals) - min(vals)
    if len(vals) == 3:
        fit = _observed_order(vals[0], vals[1], vals[2], ratios[0], ratios[1])
        observed = fit["order"]
        monotonic = fit["sign"] > 0
        # Differences that grow as the mesh is refined (a fitted order <= 0): no limit exists.
        # The formula's absolute value turned that into a positive order.
        e21, e32 = abs(fit["eps21"]), abs(fit["eps32"])
        diverging = bool(e21 and e32 and e21 * math.log(ratios[1]) >= e32 * math.log(ratios[0]))
        creeps = monotonic and not diverging and round(observed, 6) < _ORDER_MIN
        scatter = bool(e21) and spread <= _NOISE * abs(vals[0]) and (diverging or creeps or not monotonic)
        if scatter:
            observed = None
            warnings.append(f"the levels differ by {100 * spread / abs(vals[0]):.2g} %, and hardly closer as the mesh is refined: that is the scatter of the "
                            "solves, not the mesh. They agree, and gci_pct covers their spread")
        elif not monotonic and fit["sign"] != 0:
            warnings.append(
                "the three solutions are NOT monotone (they oscillate): Richardson "
                "extrapolation assumes monotone convergence, so extrapolated_value means "
                "nothing and gci_pct is no less than the spread of the levels — check that "
                "every level actually converged before blaming the mesh")
        elif creeps:
            warnings.append(f"observed order {observed:.3g} is under {_ORDER_MIN}: the answer still creeps, and more may be to come than the band "
                            f"below holds, which takes {_ORDER_MIN}. Refine once more, by a larger ratio")
        late = fit["sign"] == 0 and bool(e21) and not scatter
        if late:
            warnings.append("the two coarser levels agree and the finest does not: the answer started to move only there, so the "
                            "band below is not meaningful. Refine once more")
        if diverging:
            # f ~ h^-q converges in 1/h: fit the same three points from the other end
            fit = _observed_order(vals[2], vals[1], vals[0], ratios[1], ratios[0])
            fitted = fit["converged_fit"] or fit["order"] == 0
            observed = 0.0 - fit["order"] if fitted else None
        if diverging and not scatter:
            warnings.append(
                "DIVERGING: the change between meshes grows as they are refined, so there is no "
                "mesh-independent value here. For a peak stress this is a singularity (a sharp "
                "re-entrant corner, a point load or support, an edge between bonded parts): "
                "model the fillet or read the stress away from it. A finer mesh will not help, "
                "and gci_pct is not an error bound")
        fs = _FS_THREE_MESH
        converged_fit = fit["converged_fit"]
    else:
        observed = None
        monotonic = True
        fs = _FS_TWO_MESH
        converged_fit = False
        warnings.append(
            f"only 2 meshes: the order of convergence is ASSUMED ({assumed_order:g}), "
            "not observed, and the safety factor is 3.0 instead of 1.25 — add a third "
            "level to measure it")

    order_used = observed if observed is not None else float(assumed_order)
    order_clamped = False
    if diverging or creeps:
        order_used, order_clamped = _ORDER_MIN, True
    elif order_used is None or not math.isfinite(order_used):
        order_used, order_clamped = float(assumed_order), True
    elif not _ORDER_MIN <= order_used <= _ORDER_MAX:
        warnings.append(
            f"observed order {order_used:.3g} is outside {_ORDER_MIN}-{_ORDER_MAX}: the "
            "meshes are not in the asymptotic range (round-off, an unconverged level, "
            "or a mesh whose topology changed between levels). The band uses the "
            "clamped value")
        order_used = min(max(order_used, _ORDER_MIN), _ORDER_MAX)
        order_clamped = True

    f1, f2 = vals[0], vals[1]
    r21 = ratios[0]
    denom = r21 ** order_used - 1.0
    if denom <= 0:
        raise ValueError("refinement ratio and order give a degenerate extrapolation")
    extrapolated = (r21 ** order_used * f1 - f2) / denom
    e_a21 = 0.0 if f1 == f2 else abs((f1 - f2) / f1) if f1 != 0 else math.inf
    gci21 = fs * e_a21 / denom
    if len(vals) == 3 and f1 and f1 != f2 and (scatter or not monotonic):
        gci21 = max(gci21, spread / abs(f1))    # ITTC 7.5-03-01-01 takes half of it for an oscillation, from more levels

    if f1 == 0 != f2:
        warnings.append("the finest value is 0, so no percentage of it is a band: study another quantity, or this one plus a constant")

    gci32 = asym = None
    if len(vals) == 3:
        f3, r32 = vals[2], ratios[1]
        e_a32 = 0.0 if f2 == f3 else abs((f2 - f3) / f2) if f2 != 0 else math.inf
        gci32 = fs * e_a32 / (r32 ** order_used - 1.0)
        if gci21 > 0:
            asym = gci32 / (r21 ** order_used * gci21)
            if not 0.85 < asym < 1.15 and monotonic and not (diverging or creeps):
                warnings.append(
                    f"asymptotic ratio {asym:.3g} is far from 1 — the mesh sequence has "
                    "not reached the range where the extrapolation theory holds; treat "
                    "gci_pct as a lower bound on the real uncertainty")

    # two finer levels alike to the last digit (eps21 = 0) have converged, whatever the coarsest said
    aimless = diverging or creeps or not monotonic and vals[0] != vals[1]
    void = spread > _VOID * abs(f1) and (aimless or f1 == 0)
    return {
        "n_levels": len(vals),
        "values": vals,
        "cell_sizes": h,
        "refinement_ratios": ratios,
        "observed_order": (round(observed, 6) if observed is not None else None),
        "order_used": round(order_used, 6),
        "order_clamped": order_clamped,
        "extrapolated_value": None if diverging else extrapolated,
        "diverging": diverging,
        "gci_pct": gci21 * 100.0,
        "gci_coarse_pct": (gci32 * 100.0 if gci32 is not None else None),
        "band_pct": gci21 * 100.0,
        "relative_error_pct": e_a21 * 100.0,
        "monotonic": monotonic,
        "asymptotic_ratio": (round(asym, 6) if asym is not None else None),
        "safety_factor": fs,
        "converged_fit": converged_fit,
        "fidelity": "verification",
        "valid_range_ok": False if void else None if late or (diverging or creeps) and not scatter else True,
        "warnings": warnings,
    }
