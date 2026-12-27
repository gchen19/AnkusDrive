"""Tolerance & GD&T — dimension stack-ups, fit classes, ISO 286 limits.

Pure-Python, FreeCAD-free. The first family in AnkusDrive's simulation roadmap
(``docs/SIMULATION_TOOLS.md`` family 1 / Appendix A); it stands up the
``ankusdrive_analysis/`` pattern every other pure-Python family reuses. No geometry
read in v1 — every call takes explicit dimensions, so the toys run in milliseconds
without spawning ``freecadcmd``.

Public calls back the ``tolerance_stackup`` / ``fit_check`` / ``fit_class`` /
``gdt_check`` tools:

    stackup(chain, method, samples, spec_min, spec_max) -> resultant dict
    fit_check(hole, shaft)                              -> fit-class dict
    fit_class(basic_size, fit)                          -> ISO 286 limits dict
    gdt_check(control, zone, actual, ...)               -> {pass, actual, margin}

**Sign convention (shipped — stated so the toys test what we ship).** A dimension
is ``{name, nominal, plus, minus}`` where ``plus`` is the *upper* deviation and
``minus`` the *lower* deviation, **both signed**, with ``plus >= minus``. A
symmetric ``10 ± 0.1`` is ``plus=+0.1, minus=-0.1``; shorthand ``{nominal, tol}``
expands to that. This matches ISO 286 (a shaft g6 is ``plus=-0.007, minus=-0.020``)
and ``fit_check``'s hole/shaft inputs — one convention across the family. A stack
link may carry ``direction`` (+1 default, -1 for a gap/subtractive feature).

The half-band of a link (``(plus-minus)/2``) is taken as **3σ** for the RSS and
Monte-Carlo blocks. See ``docs/SIMULATION_EXAMPLES.md`` §1 for the worked toys.
"""
from __future__ import annotations

import math
import random
import statistics

from . import plausibility


# --- dimension parsing --------------------------------------------------------

def _devs(dim: dict) -> tuple[float, float, float, int]:
    """Normalise a dimension dict to (nominal, plus, minus, direction).

    Accepts ``{nominal, plus, minus}`` (signed deviations, plus>=minus) or the
    symmetric shorthand ``{nominal, tol}``. ``direction`` defaults to +1."""
    nominal = float(dim["nominal"])
    given = {"tol", "plus", "minus"} & set(dim)
    if not given or ("tol" in given and len(given) > 1):
        raise ValueError(f"{dim.get('name', nominal)}: give tol, or plus and minus (0 for "
                         f"an exact dimension); got {', '.join(sorted(dim))}")
    if "tol" in given:
        t = abs(float(dim["tol"]))
        plus, minus = t, -t
    else:
        plus = float(dim.get("plus", 0.0))
        minus = float(dim.get("minus", 0.0))
    if plus < minus:
        raise ValueError(
            f"plus ({plus}) must be >= minus ({minus}) — deviations are signed "
            f"(upper, lower); for ±{plus} pass plus=+{plus}, minus=-{plus}"
        )
    if plus == minus and plus != 0.0:
        raise ValueError(
            f"plus and minus are both {plus:+g}: deviations are signed, so that is a "
            f"zero-width band. For ±{abs(plus):g} pass tol={abs(plus):g} or "
            f"plus=+{abs(plus):g}, minus=-{abs(plus):g}")
    if not all(map(math.isfinite, (nominal, plus, minus))):
        raise ValueError(f"{dim.get('name', nominal)}: nominal and tolerances must be finite numbers")
    direction = int(dim.get("direction", 1))
    if direction not in (1, -1):
        raise ValueError(f"direction must be +1 or -1, got {direction}")
    return nominal, plus, minus, direction


def _off_nominal(nominal: float, plus: float, minus: float) -> bool:
    """Whether a band lies so far to one side of its nominal that its ends are limits of size (50.1 and 49.9
    on 50) or micrometres (-7 and -20 on 20). Its near end is past half the size: ISO 286's loosest shaft,
    a11, is 0.27 mm off, a quarter of 1 mm. Or its far end is, and past 10 mm: a forging has 5 to 11 on 30."""
    near, far = sorted((abs(plus), abs(minus)))
    size = abs(nominal)
    return size > 0 and plus * minus > 0 and (near > 0.5 * size or far >= 10.0 and far >= 0.5 * size)


def misread_bands(chain: list) -> list:
    """Why a tolerance in ``chain`` looks like limits of size (``_off_nominal``) or micrometres in a
    millimetre field: half of its dimension or
    more each way and 10 mm, coarser than sand castings, flame cuts and grout are held to, or all of
    its dimension and over 1 mm, so that the part could be nothing."""
    out = []
    for i, dim in enumerate(chain):
        nominal, plus, minus, _ = _devs(dim)
        half = (plus - minus) / 2.0
        size = abs(nominal)
        name = dim.get("name") or f"link {i + 1}"
        if _off_nominal(nominal, plus, minus):
            out.append(f"{name}: plus {plus:g} and minus {minus:g} on a dimension of {nominal:g} are no deviations from it: give them "
                       "in mm from the nominal (0.1 and -0.1), not as limits of size (50.1 and 49.9 on 50) nor in um")
        elif size and (half >= 10.0 and half >= 0.5 * size or half > 1.0 and half >= size):
            out.append(f"{name}: +/-{half:g} on a dimension of {nominal:g} is no tolerance: it has the "
                       "unit of the dimension, mm and not um (0.05, not 50)")
    return out


def _interval(dim: dict) -> tuple[float, float, float]:
    """Return a dimension's (low, high, mean) contribution, sign-corrected for
    ``direction`` so subtractive links flip their bounds."""
    nominal, plus, minus, d = _devs(dim)
    low, high = nominal + minus, nominal + plus
    mean = nominal + 0.5 * (plus + minus)
    if d == -1:
        low, high = -high, -low
        mean = -mean
    return low, high, mean


# --- 1. dimension stack-up ----------------------------------------------------

def stackup(
    chain: list[dict],
    method: str = "worstcase",
    samples: int = 10000,
    spec_min: float | None = None,
    spec_max: float | None = None,
    seed: int | None = 12345,
) -> dict:
    """Stack a dimension chain three ways.

    ``method`` selects the *deepest* block computed: ``worstcase`` (always),
    ``rss`` (adds the statistical 3σ band), or ``montecarlo`` (adds a sampled
    {mean, std, cpk, pct_in_spec}). Each ``chain`` entry is a signed-deviation
    dimension (see module docstring); a ``direction:-1`` link subtracts.

    Worst-case sums each link's extreme contribution. RSS treats every half-band
    as 3σ: σ = √Σ(half_band/3)². Cpk / pct_in_spec are evaluated against
    ``spec_min``/``spec_max`` when given, else against the worst-case bounds (so a
    bare call still reports a meaningful capability vs. the conservative envelope).

    Returns {nominal, units_note, worstcase:{min,max,spread}, rss:{sigma,min_3s,
    max_3s} (rss/mc only), montecarlo:{mean,std,cpk,pct_in_spec,spec} (mc only),
    warnings, valid_range_ok}; the last is false for a tolerance as large as its dimension
    and over 1 mm, for limits of size given as deviations, or for fewer than 1000 ``samples``. Raises ValueError on an empty chain, an
    unknown method, or limits that are not finite or not in order."""
    if not chain:
        raise ValueError("chain must contain at least one dimension")
    if method not in ("worstcase", "rss", "montecarlo"):
        raise ValueError(f"unknown method {method!r}: worstcase | rss | montecarlo")
    for name, limit in (("spec_min", spec_min), ("spec_max", spec_max)):
        if limit is not None and not math.isfinite(limit):
            raise ValueError(f"{name} must be finite, not {limit}")
    if spec_min is not None and spec_max is not None and spec_min >= spec_max:
        raise ValueError(f"spec_min = {spec_min:g} must be below spec_max = {spec_max:g}")

    nominal = sum(_devs(d)[0] * _devs(d)[3] for d in chain)
    intervals = [_interval(d) for d in chain]
    wc_min = sum(lo for lo, _hi, _m in intervals)
    wc_max = sum(hi for _lo, hi, _m in intervals)

    out = {
        "nominal": round(nominal, 6),
        "units_note": "all dimensions share one length unit (mm by convention)",
        "worstcase": {
            "min": round(wc_min, 6),
            "max": round(wc_max, 6),
            "spread": round(wc_max - wc_min, 6),
        },
    }
    plausibility.disown(out, misread_bands(chain))
    if method == "worstcase":
        return out

    mean = sum(m for _lo, _hi, m in intervals)
    sigmas = [((p - mn) / 2.0) / 3.0 for p, mn in
              ((_devs(d)[1], _devs(d)[2]) for d in chain)]
    sigma = math.sqrt(sum(s * s for s in sigmas))
    out["rss"] = {
        "sigma": round(sigma, 6),
        "min_3s": round(mean - 3.0 * sigma, 6),
        "max_3s": round(mean + 3.0 * sigma, 6),
    }
    if method == "rss":
        return out

    plausibility.positive(samples=samples)
    if samples < 1000:                          # a 3 sigma band loses 3 parts in 1000
        plausibility.disown(out, [f"samples = {samples}: too few for a cpk, which they give to +/-{150 / math.sqrt(samples / 2):.0f} % "
                                  "at best, or to see one reject. Take 10000"])
    lsl = spec_min if spec_min is not None else wc_min
    usl = spec_max if spec_max is not None else wc_max
    rng = random.Random(seed)
    vals = []
    for _ in range(int(samples)):
        total = 0.0
        for d in chain:
            nom, p, mn, direction = _devs(d)
            s = ((p - mn) / 2.0) / 3.0
            center = nom + 0.5 * (p + mn)
            total += direction * rng.gauss(center, s) if s > 0 else direction * center
        vals.append(total)
    mc_mean = statistics.fmean(vals)
    mc_std = statistics.pstdev(vals, mc_mean) if len(vals) > 1 else 0.0
    in_spec = sum(1 for v in vals if lsl <= v <= usl)
    if mc_std > 0:
        cpk = min(usl - mc_mean, mc_mean - lsl) / (3.0 * mc_std)
    else:
        cpk = float("inf")
    out["montecarlo"] = {
        "mean": round(mc_mean, 6),
        "std": round(mc_std, 6),
        "cpk": (round(cpk, 3) if math.isfinite(cpk) else None),
        "pct_in_spec": round(100.0 * in_spec / len(vals), 3),
        "spec": {"min": round(lsl, 6), "max": round(usl, 6),
                 "source": "explicit" if spec_min is not None or spec_max is not None
                 else "worst-case bounds"},
    }
    return out


# --- 2. fit classification ----------------------------------------------------

def fit_check(hole: dict, shaft: dict) -> dict:
    """Classify a hole/shaft pair as clearance, transition, or interference.

    Both are signed-deviation dimensions (``{nominal, plus, minus}`` or
    ``{nominal, tol}``). Clearance = hole_min − shaft_max (positive = gap).

    - **clearance**: shaft always fits (min_clearance ≥ 0).
    - **interference**: shaft always larger (max_clearance ≤ 0).
    - **transition**: the range straddles zero (could go either way).

    ``prob_interference`` is the analytical fraction of assemblies that interfere,
    modelling each part as normal with its half-band = 3σ. Returns {fit_class,
    min_clearance, max_clearance, nominal_clearance, prob_interference, warnings,
    valid_range_ok}; the last is false for deviations or nominals that are not both in mm."""
    h_nom, h_plus, h_minus, _ = _devs(hole)
    s_nom, s_plus, s_minus, _ = _devs(shaft)
    hole_min, hole_max = h_nom + h_minus, h_nom + h_plus
    shaft_min, shaft_max = s_nom + s_minus, s_nom + s_plus
    why = []
    for name, nom, *devs in (("hole", h_nom, h_plus, h_minus), ("shaft", s_nom, s_plus, s_minus)):
        far = max(devs, key=abs)
        if abs(far) > max(2.0, 0.05 * abs(nom)) or _off_nominal(nom, *devs):    # a cored hole of 20 mm is held to +/-2
            why.append(f"{name}: a deviation of {far:+g} on {nom:g} is no fit: deviations are mm from the nominal, not um (0.021, "
                       "not 21) and not a limit of size")
    if min(h_nom, s_nom) <= 0 or not 1 / 3 <= h_nom / s_nom <= 3.0:
        why.append(f"a hole of nominal {h_nom:g} and a shaft of {s_nom:g} make no fit: give both in mm")

    min_clear = hole_min - shaft_max   # tightest fit
    max_clear = hole_max - shaft_min   # loosest fit
    nom_clear = (h_nom + 0.5 * (h_plus + h_minus)) - (s_nom + 0.5 * (s_plus + s_minus))

    if min_clear >= 0:
        fit = "clearance"
    elif max_clear <= 0:
        fit = "interference"
    else:
        fit = "transition"

    # P(interference) = P(clearance < 0), clearance ~ Normal(mean, var_hole+var_shaft)
    sig_h = ((h_plus - h_minus) / 2.0) / 3.0
    sig_s = ((s_plus - s_minus) / 2.0) / 3.0
    sig_c = math.sqrt(sig_h * sig_h + sig_s * sig_s)
    if sig_c > 0:
        z = nom_clear / sig_c
        prob_interf = 0.5 * math.erfc(z / math.sqrt(2.0))
    else:
        prob_interf = 1.0 if nom_clear < 0 else 0.0

    return plausibility.disown({
        "fit_class": fit,
        "min_clearance": round(min_clear, 6),
        "max_clearance": round(max_clear, 6),
        "nominal_clearance": round(nom_clear, 6),
        "prob_interference": round(prob_interf, 6),
    }, why)


# --- 3. ISO 286 limits --------------------------------------------------------

# Standard tolerance grades IT (µm) by nominal-size band. Band index follows
# _BANDS (upper bound, mm, inclusive). Source: ISO 286-1 Table 1.
_BANDS = (3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500)
_IT = {
    4:  (3, 4, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20),
    5:  (4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27),
    6:  (6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40),
    7:  (10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63),
    8:  (14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97),
    9:  (25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155),
    10: (40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250),
    11: (60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400),
}

# Clearance-letter shafts (a..h): the fundamental deviation is the *upper*
# deviation es (µm), by _BANDS index. ei = es - IT. These letters sit on or
# below the zero line, so es is constant across each IT band.
# Source: ISO 286-1 Table 2 (curated clearance set).
_SHAFT_ES = {
    "h": (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "g": (-2, -4, -5, -6, -7, -9, -10, -12, -14, -15, -17, -18, -20),
    "f": (-6, -10, -13, -16, -20, -25, -30, -36, -43, -50, -56, -62, -68),
    "e": (-14, -20, -25, -32, -40, -50, -60, -72, -85, -100, -110, -125, -135),
}

# Transition / interference-letter shafts (js, k, m, n, p, r, s): the
# fundamental deviation is the *lower* deviation ei (µm); es = ei + IT. Above
# ~50 mm the ei of r and s subdivides finer than the IT bands, so ei is
# tabulated on the finer _FINE_BANDS grid below (k..p simply repeat their value
# across the sub-segments). Source: ISO 286-1 Table 2 / ISO 286-2 shaft limits.
#
# Note on k: the tabulated ei holds for grades IT4–IT7 (the usual interference
# pairings, incl. the k6 goldens); ISO sets k's ei to 0 outside that range. We
# apply that rule in :func:`_shaft_ei`. All other letters here are
# grade-independent.
_FINE_BANDS = (3, 6, 10, 14, 18, 24, 30, 40, 50, 65, 80, 100, 120,
               140, 160, 180, 200, 225, 250, 280, 315, 355, 400, 450, 500)
_SHAFT_EI = {
    "js": None,  # symmetric: ei = -IT/2, es = +IT/2 (handled specially)
    "k":  (0, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 5, 5),
    "m":  (2, 4, 6, 7, 7, 8, 8, 9, 9, 11, 11, 13, 13, 15, 15, 15, 17, 17, 17, 20, 20, 21, 21, 23, 23),
    "n":  (4, 8, 10, 12, 12, 15, 15, 17, 17, 20, 20, 23, 23, 27, 27, 27, 31, 31, 31, 34, 34, 37, 37, 40, 40),
    "p":  (6, 12, 15, 18, 18, 22, 22, 26, 26, 32, 32, 37, 37, 43, 43, 43, 50, 50, 50, 56, 56, 62, 62, 68, 68),
    "r":  (10, 15, 19, 23, 23, 28, 28, 34, 34, 41, 43, 51, 54, 63, 65, 68, 77, 80, 84, 94, 98, 108, 114, 126, 132),
    "s":  (14, 19, 23, 28, 28, 35, 35, 43, 43, 53, 59, 71, 79, 92, 100, 108, 122, 130, 140, 158, 170, 190, 208, 232, 252),
}
_CLEAR_LETTERS = ", ".join(f"{c}<grade>" for c in _SHAFT_ES)
_INTF_LETTERS = ", ".join(f"{c}<grade>" for c in _SHAFT_EI)
_SUPPORTED = (
    f"hole-basis H only; shaft clearance letters {_CLEAR_LETTERS}; "
    f"shaft transition/interference letters {_INTF_LETTERS}"
)


def _band_index(basic_size: float) -> int:
    if basic_size <= 0:
        raise ValueError("basic_size must be > 0 mm")
    for i, hi in enumerate(_BANDS):
        if basic_size <= hi:
            return i
    raise ValueError(f"basic_size {basic_size} mm exceeds ISO 286 table (>500 mm)")


def _fine_band_index(basic_size: float) -> int:
    if basic_size <= 0:
        raise ValueError("basic_size must be > 0 mm")
    for i, hi in enumerate(_FINE_BANDS):
        if basic_size <= hi:
            return i
    raise ValueError(f"basic_size {basic_size} mm exceeds ISO 286 table (>500 mm)")


def _shaft_ei(letter: str, grade: int, basic_size: float) -> float:
    """Lower deviation ei (mm) for a transition/interference shaft letter.

    ``js`` is symmetric (ei = -IT/2). ``k``'s tabulated ei applies for IT4–IT7;
    ISO 286-1 sets it to 0 for grades outside that range."""
    idx = _band_index(basic_size)
    if letter == "js":
        return -_it(grade, idx) / 2000.0
    fine = _fine_band_index(basic_size)
    ei_um = _SHAFT_EI[letter][fine]
    if letter == "k" and not (4 <= grade <= 7):
        ei_um = 0
    return ei_um / 1000.0


def _it(grade: int, idx: int) -> int:
    if grade not in _IT:
        raise ValueError(f"IT grade {grade} not tabulated (v1 covers IT4–IT11)")
    return _IT[grade][idx]


def _parse_code(code: str) -> tuple[str, int]:
    letter = "".join(c for c in code if c.isalpha())
    digits = "".join(c for c in code if c.isdigit())
    if not letter or not digits:
        raise ValueError(f"bad ISO 286 code {code!r} (want e.g. 'H7' or 'g6')")
    return letter, int(digits)


def fit_class(basic_size: float, fit: str = "H7/g6") -> dict:
    """ISO 286 limits for a hole/shaft fit code (e.g. ``'H7/g6'``), in mm.

    **Hole-basis H** (the dominant convention — a reamer/standard tool defines
    the hole, and the shaft letter selects the fit). Supported shaft letters:

    - clearance: ``h, g, f, e`` (line-to-line to loose),
    - transition: ``js, k, m, n`` (may clear or interfere),
    - interference: ``p, r, s`` (shaft always larger — a press/shrink fit).

    Deviations come from the ISO 286-1 IT-grade + fundamental-deviation tables
    (ei tabulated on the finer size grid used for r/s), then run through
    :func:`fit_check`. For a transition or interference result the ``clearance``
    band goes negative; the returned ``interference`` block restates it as an
    interference band and hands off to :func:`press_fit_stress` (feed
    ``interference_mm`` from that band to size contact pressure / torque).

    Returns {basic_size, fit, hole:{upper_dev,lower_dev,min,max}, shaft:{...},
    ...fit_check fields, interference:{...} (transition/interference only), warnings,
    valid_range_ok (false when the tolerance is over a tenth of the size)}.
    Non-H holes and unknown letters raise NotImplementedError naming the
    supported set; out-of-table sizes raise ValueError."""
    idx = _band_index(basic_size)
    try:
        hole_code, shaft_code = fit.split("/")
    except ValueError:
        raise ValueError(f"fit must be 'HOLE/shaft' e.g. 'H7/g6', got {fit!r}")
    h_letter, h_grade = _parse_code(hole_code)
    s_letter, s_grade = _parse_code(shaft_code)

    if h_letter != "H":
        raise NotImplementedError(
            f"hole basis must be H, got hole {h_letter!r}. ({_SUPPORTED}) — "
            f"shaft-basis systems (hole letters K, N, P, S…) need the ISO 286 "
            f"delta rule and are out of scope; specify the equivalent H-basis fit."
        )
    hole_es = _it(h_grade, idx) / 1000.0   # +IT
    hole_ei = 0.0

    s_letter_l = s_letter.lower()
    if s_letter_l in _SHAFT_ES:              # clearance letter: es is fundamental
        shaft_upper = _SHAFT_ES[s_letter_l][idx] / 1000.0
        shaft_lower = shaft_upper - _it(s_grade, idx) / 1000.0
    elif s_letter_l in _SHAFT_EI:            # transition/interference: ei is fundamental
        shaft_lower = _shaft_ei(s_letter_l, s_grade, basic_size)
        shaft_upper = shaft_lower + _it(s_grade, idx) / 1000.0
    else:
        raise NotImplementedError(
            f"shaft letter {s_letter!r} not supported. ({_SUPPORTED})"
        )

    hole = {"nominal": basic_size, "plus": hole_es, "minus": hole_ei}
    shaft = {"nominal": basic_size, "plus": shaft_upper, "minus": shaft_lower}
    result = fit_check(hole, shaft)
    result.update({
        "basic_size": basic_size,
        "fit": fit,
        "hole": {"upper_dev": round(hole_es, 6), "lower_dev": round(hole_ei, 6),
                 "min": round(basic_size + hole_ei, 6),
                 "max": round(basic_size + hole_es, 6)},
        "shaft": {"upper_dev": round(shaft_upper, 6), "lower_dev": round(shaft_lower, 6),
                  "min": round(basic_size + shaft_lower, 6),
                  "max": round(basic_size + shaft_upper, 6)},
    })
    if result["fit_class"] in ("transition", "interference"):
        # interference = -clearance. Tightest fit (min clearance) is the largest
        # interference; loosest fit (max clearance) the smallest. A transition
        # fit's min_interference is negative (some assemblies clear).
        min_intf = -result["max_clearance"]
        max_intf = -result["min_clearance"]
        result["interference"] = {
            "min_mm": round(min_intf, 6),
            "max_mm": round(max_intf, 6),
            "next": "press_fit_stress",
            "hint": (
                "diametral interference band for press_fit_stress(interference_mm=…); "
                "use max(0, min_mm) as the lower bound for a guaranteed press fit"
            ),
        }
    return plausibility.disown(result, [] if hole_es <= 0.1 * basic_size else [
        f"a {hole_code} tolerance is {hole_es * 1000:g} um, {hole_es / basic_size:.0%} of a {basic_size:g} mm size: check that "
        "basic_size is in mm"])


# --- 3b. ISO 2768-1 general tolerances (linear dimensions) ---------------------

# Permissible deviations (± mm) for linear dimensions WITHOUT an individual
# tolerance indication — the "ISO 2768-<class>" drawing-note default. ISO 2768-1
# Table 1, by class (f fine / m medium / c coarse / v very coarse) and nominal
# band (upper bound, mm, inclusive; the first band starts at 0.5 mm — below that
# the standard requires an individual indication). None marks a band the class
# does not tabulate.
_ISO2768_BANDS = (3, 6, 30, 120, 400, 1000, 2000, 4000)
_ISO2768 = {
    "f": (0.05, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5, None),
    "m": (0.1, 0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 2.0),
    "c": (0.2, 0.3, 0.5, 0.8, 1.2, 2.0, 3.0, 4.0),
    "v": (None, 0.5, 1.0, 1.5, 2.5, 4.0, 6.0, 8.0),
}


def general_tolerance_mm(nominal: float, cls: str = "m") -> float:
    """ISO 2768-1 general tolerance (the ± half-band, mm) for an untoleranced
    linear dimension of ``nominal`` mm, tolerance class ``cls`` ('f' fine, 'm'
    medium, 'c' coarse, 'v' very coarse). This is what a "ISO 2768-m" drawing
    note assigns to every dimension without its own tolerance — and what the
    handle-derived stackup chain (issue #175 v2 Shape wiring) uses when the
    caller gives no explicit tolerance. Raises ValueError below 0.5 mm (the
    standard requires an individual indication), above 4000 mm, for an unknown
    class, or where the class has no tabulated value."""
    cls = str(cls).lower()
    if cls not in _ISO2768:
        raise ValueError(f"unknown ISO 2768 class {cls!r}: f | m | c | v")
    nominal = abs(float(nominal))
    if nominal < 0.5:
        raise ValueError(
            "ISO 2768 does not cover dimensions under 0.5 mm — tolerance them "
            "individually (pass an explicit default_tol)")
    for i, hi in enumerate(_ISO2768_BANDS):
        if nominal <= hi:
            t = _ISO2768[cls][i]
            if t is None:
                raise ValueError(
                    f"ISO 2768-{cls} tabulates no value for {nominal} mm — use "
                    "another class or an explicit default_tol")
            return t
    raise ValueError("ISO 2768 covers nominals up to 4000 mm")


# --- 4. GD&T zone check -------------------------------------------------------

# Controls whose 'actual' is a single measured deviation checked against the zone.
_FORM_CONTROLS = {
    "flatness", "straightness", "circularity", "cylindricity",
    "perpendicularity", "parallelism", "angularity", "concentricity",
    "runout", "total_runout", "profile_line", "profile_surface", "position",
}


# ASME Y14.5: these hold regardless of feature size, so no material condition adds to their zone.
_NO_BONUS = {"circularity", "cylindricity", "concentricity", "runout", "total_runout", "profile_line", "profile_surface"}


def check_bonus(control: str, mmc_bonus: float) -> None:
    """Raise ValueError for a bonus on a control that takes no material condition modifier (ASME Y14.5)."""
    if mmc_bonus and control in _NO_BONUS:
        more = (". A coaxiality at MMC (ISO 2692) is checked as control='position'" if control == "concentricity" else
                ". MMC on its datum may shift the zone, not widen it" if control.startswith("profile") else "")
        raise ValueError(f"{control} has no mmc_bonus: ASME Y14.5 applies it regardless of feature size. Leave mmc_bonus at 0{more}")


def bonus_doubt(control: str, zone: float, actual: float, mmc_bonus: float) -> str | None:
    """Why a pass that hangs on the bonus is undecided for ``flatness`` and ``straightness``: Y14.5 gives a bonus to
    the median plane or axis of a feature of size, and none to a surface. None if it passes or fails either way."""
    if control not in ("flatness", "straightness") or not zone < actual <= zone + mmc_bonus:
        return None
    return (f"it passes only by the mmc_bonus, which ASME Y14.5 gives the {control} of a feature of size (the median plane of a slab "
            "or the axis of a pin, the frame beside its size) and not that of a surface, which fails here")


def position_deviation(offset: dict) -> float:
    """The diametral deviation 2·√(x²+y²) of a measured ``{x, y}`` offset; an axis left out is 0. Raises
    ValueError on any other key, which would count as no error."""
    if not offset or not set(offset) <= {"x", "y"}:
        raise ValueError(f"offset takes the measured x and y, in mm; got {', '.join(map(str, offset)) or 'nothing'}")
    return 2.0 * math.hypot(float(offset.get("x", 0.0)), float(offset.get("y", 0.0)))


def gdt_check(
    control: str,
    zone: float,
    actual: float | None = None,
    offset: dict | None = None,
    mmc_bonus: float = 0.0,
    datum_refs: list | None = None,
) -> dict:
    """Check a measured feature against a GD&T tolerance zone.

    ``actual`` is the measured deviation in the zone's units (mm). For
    ``position`` you may instead pass ``offset={'x':..,'y':..}`` and the diametral
    deviation 2·√(x²+y²) is used. ``mmc_bonus`` adds material-condition bonus
    tolerance to the zone, which may itself be 0 at MMC: for position, perpendicularity, parallelism and
    angularity, and for the flatness or straightness of a feature of size (ASME Y14.5). ``datum_refs``
    is recorded but not resolved in v1.

    Returns {control, zone, effective_zone, actual, margin, pass, datum_refs, warnings,
    valid_range_ok}; the last and pass are false for a zone that reads as um (10 mm and 100 times the
    deviation, or 100 mm and 10 times), and None for one that may be (10 mm and 10 times) or a
    flatness or straightness that only the bonus saves. Raises
    ValueError on an unknown control, a bonus on another control, a missing measurement, an offset with other keys
    than x and y or that contradicts ``actual``, or a negative or non-finite number."""
    if control not in _FORM_CONTROLS:
        raise ValueError(
            f"unknown control {control!r}; supported: {sorted(_FORM_CONTROLS)}"
        )
    if actual is None:
        if control == "position" and offset is not None:
            actual = position_deviation(offset)
        else:
            raise ValueError("provide actual (or offset={x,y} for position)")
    elif control == "position" and offset is not None:
        across = position_deviation(offset)
        if not abs(across - actual) <= max(0.02 * across, 0.001):       # a radial figure is half the diametral one
            raise ValueError(f"actual = {actual:g} is not the {across:.4g} mm across that this offset makes, 2 hypot(x, y): give one of them")
    for name, value in (("zone", zone), ("actual", actual), ("mmc_bonus", mmc_bonus)):
        if not 0.0 <= value < math.inf:
            raise ValueError(f"{name} = {value:g} must be >= 0 and finite")
    check_bonus(control, mmc_bonus)

    effective = zone + mmc_bonus
    margin = effective - actual
    # weldments and hulls do have zones past 10 mm, and are out by millimetres too
    wide = effective >= 10.0 and actual < 0.1 * effective and (
        f"a zone of {effective:g} mm for a deviation of {actual:g}: zone and mmc_bonus are in mm, not um (0.2, not 200)")
    # no feature's own size varies by 10 mm, and nobody sets a zone 100 times what the part holds
    um = effective >= 100.0 or mmc_bonus >= 10.0 or actual < 0.01 * effective
    unsettled = bonus_doubt(control, zone, actual, mmc_bonus)
    if wide and not um:
        unsettled = f"{unsettled}. Also, {wide}" if unsettled else wide
    return plausibility.undecided(plausibility.disown({
        "control": control,
        "zone": round(zone, 6),
        "effective_zone": round(effective, 6),
        "actual": round(actual, 6),
        "margin": round(margin, 6),
        "pass": None if unsettled else margin >= 0,
        "datum_refs": datum_refs or [],
    }, [wide or None] if um else []), unsettled)
