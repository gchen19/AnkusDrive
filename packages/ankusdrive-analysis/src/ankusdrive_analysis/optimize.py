"""Optimize to a spec — vary parameters until the contract is met (#228).

The end state of the design-to-spec epic is *"make the part meet the spec, and prove
it."* Everything before this issue measures: the geometry bridge produces forces, the
trust layer puts a band on them, the contract layer turns a band into a verdict, and
the study engine records a sweep. None of them SEARCH. This module is the search, and
the two ideas that make it different from a generic minimizer both come from the
contract layer sitting underneath it.

**A three-state verdict changes what a step means.** A conventional optimizer sees
feasible / infeasible. Here a constraint can also come back ``indeterminate`` — the
measurement's uncertainty band straddles the limit — and the correct response is to
measure that point BETTER, not to step away from it. An optimizer that reads
indeterminate as a failure walks away from good designs; one that reads it as a pass
converges on unproven ones. So fidelity escalation is part of the search, not a
post-processing step.

**The search's own tolerance is not the stopping condition.** A converged simplex whose
winning point clears the limit by 2 % while its grid-convergence band is 5 % wide has
not found anything: the answer is inside the noise. Proof is a separate, harsher gate
than convergence, which is why ``proven`` is reported independently of ``converged``.

The optimizer itself is a pure-Python Nelder-Mead with bound clamping that ranks feasible
points before infeasible ones — no scipy, no gradients, no adjoint. That is deliberate on both counts:
solve counts stay honest and visible (every evaluation is a real measurement, budgeted
and recorded), and the core imports on a bare interpreter so the fast lane can prove
the search arithmetic without FreeCAD or a solver. See ``tests/test_optimize.py``.
"""
from __future__ import annotations

import math
import random

_SENSES = ("min", "max")


def refuse_keys(what: str, d: dict, allowed) -> None:
    """Refuse a key nothing would read: dropped in silence, it changes the problem."""
    extra = sorted(set(d) - set(allowed))
    if extra:
        raise ValueError(f"{what} has no key {', '.join(map(repr, extra))}; it takes "
                         f"{', '.join(allowed)}")


def validate_limit(what: str, limit) -> None:
    """Refuse a limit that would judge nothing: ``{"mn": 1.5}`` used to pass every point."""
    if not isinstance(limit, dict) or not limit:
        raise ValueError(f"{what} must be a dict with 'min' and/or 'max'")
    refuse_keys(what, limit, ("min", "max"))
    if not all(_is_number(v) for v in limit.values()):
        raise ValueError(f"{what} must be numbers, got {limit}")


def check_constraint(con: dict) -> None:
    """Refuse constraint keys the search does not read (a misspelled ``band_pct`` turned
    an unproven result into a proven one)."""
    what = f"constraint {con['name']!r}"
    refuse_keys(what, con, ("name", "tool", "metric", "conditions", "args", "limit", "band_pct",
                            "screen", "trust", "fidelity_floor"))
    validate_limit(f"{what}: limit", con["limit"])
    check_screen(what, con)


def check_screen(what: str, block: dict) -> None:
    refuse_keys(f"the 'screen' of {what}", block.get("screen") or {},
                ("tool", "metric", "conditions", "args", "band_pct"))


def validate_design_vars(variables) -> list:
    """Normalize the search variables, raising ValueError on anything malformed.

    ``{"name", "min", "max"[, "start"]}`` is continuous and bounded: an unbounded parameter
    lets a minimizer walk to an absurd value that satisfies the arithmetic. Add
    ``"type": "integer"`` or a ``"step"`` for a ladder of values from ``min``, or give
    ``{"name", "values": [...]}`` for these and only these (stock sizes, materials).
    ``start`` defaults to the middle and is clamped into the box.

    Returns ``{name, min, max, start}`` in SEARCH coordinates; a discrete variable also has
    ``levels`` (its values), and its search coordinate is the index into them."""
    if not variables:
        raise ValueError("an optimization needs at least one variable to vary")
    if isinstance(variables, dict):
        variables = [variables]
    out, seen = [], set()
    for var in variables:
        if not isinstance(var, dict):
            raise ValueError(f"each variable must be a dict, got {type(var).__name__}")
        name = var.get("name")
        if not name or not isinstance(name, str):
            raise ValueError("every variable needs a non-empty string 'name'")
        if name in seen:
            raise ValueError(f"variable {name!r} is declared twice")
        seen.add(name)
        refuse_keys(f"variable {name!r}", var,
                    ("name", "min", "max", "start", "type", "step", "values"))
        levels = var.get("values")
        if levels is not None:
            if not isinstance(levels, (list, tuple)) or not levels or any(
                    k in var for k in ("min", "max", "step", "type")):
                raise ValueError(f"variable {name!r}: 'values' must be a non-empty list, and "
                                 "replaces min/max/step/type")
            levels = list(levels)
            if all(_is_number(v) for v in levels):
                levels.sort()
        else:
            kind = var.get("type", "continuous")
            if kind not in ("continuous", "integer"):
                raise ValueError(f"variable {name!r}: type must be 'continuous' or 'integer'; "
                                 "for a choice give 'values'")
            lo, hi, step = var.get("min"), var.get("max"), var.get("step")
            if lo is None or hi is None:
                raise ValueError(
                    f"variable {name!r} needs both 'min' and 'max' (or a list of 'values'). An "
                    "optimizer must be bounded: without a box it can walk to a value that "
                    "satisfies the arithmetic and means nothing physically")
            for key, v in (("min", lo), ("max", hi), ("step", 1 if step is None else step)):
                if not _is_number(v):
                    raise ValueError(f"variable {name!r}: {key} must be a number")
            if kind == "integer":
                lo, hi, step = math.ceil(lo), math.floor(hi), step or 1
                if step != int(step):
                    raise ValueError(f"variable {name!r}: an integer needs an integer step")
                step = int(step)
            if hi < lo or (hi == lo and step is None):
                raise ValueError(f"variable {name!r}: max must exceed min "
                                 f"(got min={lo:g}, max={hi:g})")
            if step is not None:
                if hi > lo and (not 0 < step <= hi - lo or (hi - lo) / step > 1e5):
                    raise ValueError(f"variable {name!r}: step {step:g} does not fit "
                                     f"{lo:g}..{hi:g}")
                levels = [lo] if hi == lo else [
                    lo + step * i for i in range(int((hi - lo) / step + 1e-9) + 1)]
        start = var.get("start")
        if levels is None:
            lo, hi = float(lo), float(hi)
            if start is None:
                start = (lo + hi) / 2.0
            elif not _is_number(start):
                raise ValueError(f"variable {name!r}: 'start' must be a number")
            out.append({"name": name, "min": lo, "max": hi,
                        "start": min(max(float(start), lo), hi)})
            continue
        if start is None:
            at = (len(levels) - 1) // 2
        elif start in levels:
            at = levels.index(start)
        elif _is_number(start) and all(_is_number(v) for v in levels):
            at = min(range(len(levels)), key=lambda i: abs(levels[i] - start))
        else:
            raise ValueError(f"variable {name!r}: start {start!r} is not one of its values")
        out.append({"name": name, "min": 0.0, "max": float(len(levels) - 1),
                    "start": float(at), "levels": levels})
    return out


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def decode(variables, x) -> dict:
    """The parameters at search coordinates ``x``: discrete ones snap to the nearest level."""
    return {v["name"]: v["levels"][int(c + 0.5)] if "levels" in v else c
            for v, c in zip(variables, x)}


def every_combination(variables, limit: int):
    """All points of an all-discrete space, or None when it is continuous or has more than
    ``limit`` points. Measuring them all beats any search."""
    n = 1
    for v in variables:
        n *= len(v.get("levels") or [])
    if not 0 < n <= limit:
        return None
    points = [[]]
    for v in variables:
        points = [p + [float(i)] for p in points for i in range(len(v["levels"]))]
    return points


def seed_points(lower, upper, n: int, seed: int = 0) -> list:
    """``n`` points spread over the box: its two extreme corners, where designs often end up,
    and one per stratum on every axis."""
    n = max(n - 2, 0)
    rng = random.Random(seed)
    cols = []
    for lo, hi in zip(lower, upper):
        strata = list(range(n))
        rng.shuffle(strata)
        cols.append([lo + (hi - lo) * (s + 0.5) / n for s in strata])
    return [list(lower), list(upper)] + [list(p) for p in zip(*cols)]


def validate_objective(objective) -> dict:
    """Normalize the objective, raising ValueError on anything malformed.

    Shape — the performance-contract mapping, so an objective and a requirement are the
    same kind of thing::

        {"name": "dp", "tool": "cfd_internal_flow_submit",
         "metric": "pressure_drop_pa", "sense": "min",
         "conditions": {"diameter_mm": "$diameter_mm", "length_mm": 500},
         "screen": {"tool": "cfd_pipe_flow", "metric": "pressure_drop_pa",
                    "conditions": {...}}}

    The optional ``screen`` block is what makes the two-phase ladder possible: search
    cheaply on the correlation, then polish on the solver from where the screen landed.
    Returns the normalized objective."""
    if not isinstance(objective, dict):
        raise ValueError("'objective' must be a dict naming what to minimize or "
                         "maximize")
    if not objective.get("tool"):
        raise ValueError("the objective needs a 'tool' — the AnkusDrive tool that measures "
                         "it; this layer only orchestrates")
    if not objective.get("metric"):
        raise ValueError("the objective needs a 'metric' (a dotted path into the tool's "
                         "result, e.g. 'pressure_drop_pa')")
    sense = objective.get("sense", "min")
    if sense not in _SENSES:
        raise ValueError(f"objective sense must be one of {_SENSES}, got {sense!r}")
    refuse_keys("the objective", objective, ("name", "tool", "metric", "sense", "conditions",
                                             "args", "screen", "band_pct"))
    screen = objective.get("screen")
    if screen is not None and (not isinstance(screen, dict) or not screen.get("tool")):
        raise ValueError("the objective's 'screen' block needs at least a 'tool'")
    check_screen("the objective", objective)
    out = dict(objective)
    out["sense"] = sense
    out.setdefault("name", objective.get("metric"))
    out["conditions"] = dict(objective.get("conditions")
                             or objective.get("args") or {})
    return out


def validate_budget(budget) -> dict:
    """Normalize the search budget. ``{max_evals, max_wall_s}``; defaults 40 evaluations
    and no wall limit.

    A budget is not a nicety here — every evaluation at solver tier is a real solve, so
    an unbudgeted derivative-free search is an unbounded bill. Cache hits do not count
    against ``max_evals`` (a revisited point cost nothing, and charging for it would make
    the optimizer's own bookkeeping the reason it stopped)."""
    budget = dict(budget or {})
    refuse_keys("budget", budget, ("max_evals", "max_wall_s"))
    max_evals = int(budget.get("max_evals", 40))
    if max_evals < 2:
        raise ValueError("'max_evals' must be at least 2 — a search needs to compare "
                         "at least two points")
    wall = budget.get("max_wall_s")
    if wall is not None:
        wall = float(wall)
        if wall <= 0:
            raise ValueError("'max_wall_s' must be positive")
    return {"max_evals": max_evals, "max_wall_s": wall}


def score(objective_value, sense: str, violations) -> tuple:
    """What the simplex compares: (total violation, objective to minimize), in that order.

    So a feasible point beats every infeasible one, two infeasible points compare on how far
    they miss, and two feasible ones on the objective. Adding a fixed penalty to the
    objective instead let a strength in newtons outweigh a limit it broke fourfold."""
    val = float(objective_value)
    return (float(sum(max(0.0, float(v)) for v in violations)),
            -val if sense == "max" else val)


def relative_violation(measured, limit: dict) -> float:
    """How badly one measurement misses one ``{max, min}`` limit, as a fraction of the
    limit (0.0 when satisfied; infinite when it was not measured, which is no pass).

    Relative rather than absolute so limits of different size compare — see :func:`score`."""
    if measured is None:
        return math.inf
    m = float(measured)
    worst = 0.0
    hi = limit.get("max")
    if hi is not None and m > hi:
        worst = max(worst, (m - hi) / abs(hi) if hi else (m - hi))
    lo = limit.get("min")
    if lo is not None and m < lo:
        worst = max(worst, (lo - m) / abs(lo) if lo else (lo - m))
    return worst


def _clamp(x, lower, upper):
    return [min(max(v, lo), hi) for v, lo, hi in zip(x, lower, upper)]


def _centroid(pts):
    n = len(pts[0])
    return [sum(p[i] for p in pts) / len(pts) for i in range(n)]


def nelder_mead(f, x0, lower, upper, max_evals: int = 40,
                xtol: float = 1e-4, ftol: float = 1e-6, spent=None, steps=None) -> dict:
    """Bounded Nelder-Mead simplex search over ``f(x) -> float``, pure Python.

    Derivative-free by necessity: there is no adjoint through a CFD solve, and a finite
    difference would cost one extra solve per variable per step. The simplex instead
    reflects, expands and contracts a set of n+1 points, so it needs roughly one
    evaluation per iteration once running.

    Every trial point is CLAMPED into the box rather than rejected, which is what lets
    the search ride a bound — and riding a bound is the normal outcome of a real design
    problem, where the optimum sits against the envelope, not in the interior.

    ``f`` returns a number or a :func:`score` pair. It may return None for a point that could not be measured; that point is treated
    as infinitely bad rather than aborting the search (one failed solve should not
    discard the whole run). Stops on ``max_evals``, on the simplex collapsing below
    ``xtol`` in every dimension, or on its spread in f falling under ``ftol``.

    ``spent`` optionally supplies the caller's OWN count of what the budget has bought.
    A simplex revisits points constantly — shrink steps and repeated reflections land on
    coordinates already measured — and a caller that serves those from cache paid
    nothing for them, so charging them against ``max_evals`` would let bookkeeping, not
    physics, end the search. ``steps`` sets the first simplex (default 0.1 of each range). When ``spent`` is given the internal call counter stays on
    only as a runaway backstop.

    Returns {x, fx, n_evals, iterations, converged, reason, simplex}."""
    n = len(x0)
    if n == 0:
        raise ValueError("nelder_mead needs at least one variable")
    lower, upper = list(lower), list(upper)
    calls = {"n": 0}
    hard_cap = max_evals * 10 if spent is not None else max_evals

    def _budget_used():
        return spent() if spent is not None else calls["n"]

    def _out_of_budget():
        return _budget_used() >= max_evals or calls["n"] >= hard_cap

    def _f(x):
        calls["n"] += 1
        v = f(x)
        if v is None:
            return (math.inf, math.inf)
        return v if isinstance(v, tuple) else (0.0, float(v))

    # initial simplex: the start point plus one step per axis, sized to the box so the
    # first moves are meaningful whatever the parameter's units happen to be
    simplex = [_clamp(list(x0), lower, upper)]
    for i in range(n):
        pt = list(x0)
        span = upper[i] - lower[i]
        step = steps[i] if steps else 0.1 * span if span > 0 else 0.1
        pt[i] = pt[i] + step
        if not lower[i] <= pt[i] <= upper[i]:                       # step inward when already at the top
            pt[i] = x0[i] - step
        simplex.append(_clamp(pt, lower, upper))

    fvals = [_f(p) for p in simplex]
    iterations = 0
    reason = "max_evals"
    converged = False

    while not _out_of_budget():
        order = sorted(range(len(simplex)), key=lambda i: fvals[i])
        simplex = [simplex[i] for i in order]
        fvals = [fvals[i] for i in order]

        widths = [max(p[i] for p in simplex) - min(p[i] for p in simplex)
                  for i in range(n)]
        spans = [upper[i] - lower[i] or 1.0 for i in range(n)]
        if all(w <= xtol * s for w, s in zip(widths, spans)):
            reason, converged = "xtol", True
            break
        viol, vals = zip(*fvals)
        if math.isfinite(viol[-1]) and viol[-1] - viol[0] <= ftol and (
                max(vals) - min(vals) <= ftol * (abs(vals[0]) + ftol)):
            reason, converged = "ftol", True
            break

        best, worst = simplex[0], simplex[-1]
        cent = _centroid(simplex[:-1])
        refl = _clamp([c + (c - w) for c, w in zip(cent, worst)], lower, upper)
        f_refl = _f(refl)

        if f_refl < fvals[0]:                                     # expand
            if _out_of_budget():
                simplex[-1], fvals[-1] = refl, f_refl
                break
            exp = _clamp([c + 2.0 * (c - w) for c, w in zip(cent, worst)],
                         lower, upper)
            f_exp = _f(exp)
            simplex[-1], fvals[-1] = ((exp, f_exp) if f_exp < f_refl
                                      else (refl, f_refl))
        elif f_refl < fvals[-2]:                                  # accept reflection
            simplex[-1], fvals[-1] = refl, f_refl
        else:                                                     # contract
            if _out_of_budget():
                break
            con = _clamp([c + 0.5 * (w - c) for c, w in zip(cent, worst)],
                         lower, upper)
            f_con = _f(con)
            if f_con < fvals[-1]:
                simplex[-1], fvals[-1] = con, f_con
            else:                                                 # shrink toward best
                for i in range(1, len(simplex)):
                    if _out_of_budget():
                        break
                    simplex[i] = _clamp(
                        [b + 0.5 * (p - b) for b, p in zip(best, simplex[i])],
                        lower, upper)
                    fvals[i] = _f(simplex[i])
        iterations += 1

    order = sorted(range(len(simplex)), key=lambda i: fvals[i])
    simplex = [simplex[i] for i in order]
    fvals = [fvals[i] for i in order]
    return {"x": simplex[0], "fx": fvals[0][1], "n_evals": calls["n"],
            "iterations": iterations, "converged": converged, "reason": reason,
            "simplex": simplex}


def band_covers_margin(margin_pct, band_pct) -> bool:
    """Is the winning point's margin swallowed by its own uncertainty band?

    The stopping condition the trust layer adds on top of the optimizer's own tolerance
    (kickoff note): clearing a limit by 2 % with a 5 %-wide grid-convergence band is not
    a result, it is noise with a favourable sign. True means "not converged ENOUGH",
    regardless of what the simplex thinks."""
    if band_pct is None or margin_pct is None:
        return False
    return float(band_pct) >= abs(float(margin_pct))
