"""Nonlinear-structural closed-form oracles — the analytic anchors the CalculiX
nonlinear FEM path (``fem_set_nonlinear_material`` + ``contact_setup`` + the
``GeometricalNonlinearity='nonlinear'`` solver flag) is gated against.

Pure-Python, FreeCAD-free. Three exact handbook results, each the closed-form
twin of a nonlinear ``ccx`` solve (the pairing ``beam_modal`` ↔ ``fem_modal``
already has for the linear path):

* **Plastic collapse** (``plastic_collapse``) — a rectangular beam/cantilever
  yields at the surface when the bending moment reaches the *yield moment*
  M_y = σ_y·S (S = elastic section modulus b·h²/6) and forms a full plastic
  hinge at the *fully-plastic moment* M_p = σ_y·Z (Z = plastic section modulus
  b·h²/4). The shape factor Z/S = 1.5 for a rectangle is exact. A
  perfectly-plastic ``*PLASTIC`` solve must cap the surface stress at σ_y and
  collapse at M_p — linear theory keeps climbing past it.

* **Large deflection** (``elastica_deflection``) — the end-loaded cantilever
  *elastica* (Bisshopp–Drucker, 1945). With the load parameter
  α = P·L²/(E·I), linear theory δ/L = α/3 over-predicts the tip deflection and
  diverges; the exact elliptic-integral elastica tracks the real (shorter,
  rotated) tip. An ``*NLGEOM`` solve must follow the elastica, not the line.

* **Hertz contact** (``hertz_contact``) — sphere-on-flat (or sphere-on-sphere)
  peak pressure p₀ = 3F/(2πa²), contact radius a = (3FR/4E*)^(1/3), from the
  reduced modulus 1/E* = (1−ν₁²)/E₁ + (1−ν₂²)/E₂. The screening twin of a
  frictional ``*CONTACT PAIR`` solve.

Lengths mm, stresses MPa, forces N, moments N·mm. fidelity="exact" throughout
(elastica/Hertz are exact theory; the quadrature is converged well past test
tolerance). Theory limits (thin-beam, small-strain, half-space) are stated in
each return's ``warnings`` / ``escalate_to``.
"""
from __future__ import annotations

import math

from . import material_trust, materials, plausibility
from ._digits import sig


def _resolve(explicit, material, accessor, what):
    """Take an explicit value, else pull `accessor` off a Materials-DB card."""
    if explicit is not None:
        plausibility.positive(**{what: explicit})
        return float(explicit)
    if material:
        try:
            val = materials.numeric(materials.get(material), accessor)
        except (materials.MaterialNotFound, KeyError):
            val = None
        if val:
            return val
    raise ValueError(f"provide {what} or a material that carries it")


def _sideways_n(length_mm, width_mm, height_mm, e_mpa, support="cantilever"):
    """The end or central load at which a strip bent on edge tips over and twists (Timoshenko, Theory of Elastic
    Stability, 6.3 and 6.4); infinite for one bent the flat way."""
    b, h = width_mm, height_mm
    if h <= b:
        return math.inf
    twist = h * b ** 3 / 3.0 * (1.0 - 0.63 * b / h) / 2.6
    return {"cantilever": 4.013, "simply_supported": 16.94}[support] * e_mpa * math.sqrt(h * b ** 3 / 12.0 * twist) / length_mm ** 2


def _newtons(n):
    return f"{float(f'{n:.3g}'):g} N"


# --- plastic collapse ---------------------------------------------------------

def plastic_collapse(
    length_mm: float,
    width_mm: float,
    height_mm: float,
    yield_mpa: float | None = None,
    material: str | None = None,
    load_n: float | None = None,
    support: str = "cantilever",
) -> dict:
    """Exact plastic-hinge collapse of a solid rectangular beam (no solver) — the
    closed-form twin the perfectly-plastic ``ccx`` solve is gated against. The
    beam bends about the ``width_mm`` axis (depth = ``height_mm``). σ_y from
    ``yield_mpa`` or a Materials-DB ``material``.

    Section moduli (exact): elastic S = b·h²/6, plastic Z = b·h²/4, shape factor
    Z/S = 1.5. Yield moment M_y = σ_y·S (first surface yield), fully-plastic
    moment M_p = σ_y·Z (hinge). ``support`` maps the collapse moment to a tip
    point load: 'cantilever' (M = P·L, hinge at the root) or
    'simply_supported' (central load, M = P·L/4). With ``load_n`` the applied
    root/mid moment and its margin to M_y / M_p are returned.

    A real perfectly-plastic FEM solve caps the surface von Mises at σ_y and
    loses equilibrium as M → M_p; a linear-elastic solve climbs straight past
    both — that contrast is the gate. Escalate to the nonlinear ``ccx`` path
    (``fem_set_nonlinear_material``) for any non-rectangular section, partial
    plasticity field, or combined load this idealization can't see.

    Returns {support, S_elastic_mm3, Z_plastic_mm3, shape_factor, yield_mpa,
    yield_moment_nmm, plastic_moment_nmm, yield_load_n, collapse_load_n,
    applied_moment_nmm, margin_to_yield, margin_to_collapse, regime, fidelity,
    band_pct, valid_range_ok, warnings, escalate_to}."""
    plausibility.positive(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm, load_n=load_n)
    if support not in ("cantilever", "simply_supported"):
        raise ValueError("support must be 'cantilever' or 'simply_supported'")
    sy = _resolve(yield_mpa, material, "yield_mpa", "yield_mpa")
    b, h, L = float(width_mm), float(height_mm), float(length_mm)

    s_elastic = b * h ** 2 / 6.0          # elastic section modulus
    z_plastic = b * h ** 2 / 4.0          # plastic section modulus
    m_yield = sy * s_elastic
    m_plastic = sy * z_plastic

    # moment arm: M = load * lever for the chosen support
    lever = L if support == "cantilever" else L / 4.0
    p_yield = m_yield / lever
    p_collapse = m_plastic / lever

    warnings: list[str] = material_trust.given_doubts(material, yield_mpa=yield_mpa)
    warnings += material_trust.size_doubts(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm)
    if snaps := material_trust.brittle(material):
        warnings.append(
            f"no plastic hinge forms in {snaps}, which is brittle: it breaks as its surface reaches its strength, at yield_load_n = "
            f"{_newtons(p_yield)}, and never carries collapse_load_n")
    if h > L / 4.0:
        warnings.append(
            f"height {h:g} > L/4 — stocky beam, transverse shear is not "
            "negligible; plastic-hinge bending theory under-predicts capacity")
    # its end turns by s_y L / (E h) before it yields; with no modulus known, 1/2000 is the least yield strain of a metal
    strain = 1.0 / 2000.0
    if material:
        strain = material_trust.yield_strain(material, sy) or strain
    turn = strain * L / h * (1.0 if support == "cantilever" else 0.5)
    if turn > 0.5:                                    # the lever is then 7 % shorter
        warnings.append(
            f"length / height = {L / h:.4g}: this strip bends by {math.degrees(turn):.0f} degrees before it yields, which "
            "shortens the lever that this theory keeps. Check that height_mm is in mm, or use elastica_deflection")
    # as stiff as steel, unless the material says otherwise
    tips = _sideways_n(L, b, h, materials.numeric(material_trust.named_card(material) or {}, "youngs_mpa") or 210000.0, support)
    # AISC 360, F11: tipping takes a fifth off the plastic moment where the two are equal and a tenth at twice it
    if tips < 2.0 * p_collapse:
        warnings.append(
            f"bent on edge, this strip buckles sideways at about {_newtons(tips)}, " + (
                f"before it collapses at {_newtons(p_collapse)}, " if tips < p_collapse else
                f"so near the {_newtons(p_collapse)} of its collapse that both together take over 10 % off it, ")
            + "unless it is held sideways along its length. Use fem_buckling")

    applied_moment = None
    margin_yield = margin_collapse = None
    regime = None
    if load_n is not None:
        applied_moment = load_n * lever
        margin_yield = m_yield / applied_moment
        margin_collapse = m_plastic / applied_moment
        if applied_moment < m_yield:
            regime = "elastic"
        elif applied_moment < m_plastic:
            regime = "partially_plastic"
        else:
            regime = "collapsed"

    return {
        "support": support,
        "S_elastic_mm3": sig(s_elastic, 4),
        "Z_plastic_mm3": sig(z_plastic, 4),
        "shape_factor": sig(z_plastic / s_elastic, 6),
        "yield_mpa": sig(sy, 4),
        "yield_moment_nmm": sig(m_yield, 4),
        "plastic_moment_nmm": sig(m_plastic, 4),
        "yield_load_n": sig(p_yield, 4),
        "collapse_load_n": sig(p_collapse, 4),
        "applied_moment_nmm": sig(applied_moment, 4),
        "margin_to_yield": sig(margin_yield, 4),
        "margin_to_collapse": sig(margin_collapse, 4),
        "regime": regime,
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "fem_set_nonlinear_material",
    }


# --- large-deflection elastica ------------------------------------------------

def _elastica_quad(theta0: float, fn, n: int = 2000) -> float:
    """∫₀^θ₀ fn(θ)/√(sinθ₀ − sinθ) dθ via the w = √(sinθ₀ − sinθ) substitution
    that removes the inverse-square-root endpoint singularity:
    dθ = −2w/cosθ · dw, so the integral becomes ∫₀^√sinθ₀ 2·fn(θ)/cosθ dw with a
    smooth integrand for θ₀ < π/2. Composite Simpson over w."""
    s0 = math.sin(theta0)
    wmax = math.sqrt(s0)
    if n % 2:
        n += 1
    dw = wmax / n
    total = 0.0
    for i in range(n + 1):
        w = i * dw
        sin_t = s0 - w * w
        sin_t = max(-1.0, min(1.0, sin_t))
        theta = math.asin(sin_t)
        cos_t = math.sqrt(max(1.0 - sin_t * sin_t, 1e-300))
        val = 2.0 * fn(theta) / cos_t
        weight = 1 if (i == 0 or i == n) else (4 if i % 2 else 2)
        total += weight * val
    return total * dw / 3.0


def _theta0_from_alpha(alpha: float) -> float:
    """Solve √(2α) = ∫₀^θ₀ dθ/√(sinθ₀ − sinθ) for the free-end slope θ₀
    (monotone increasing in α). Bisection on (0, π/2)."""
    target = math.sqrt(2.0 * alpha)
    lo, hi = 1e-7, math.pi / 2.0 - 1e-7
    for _ in range(120):
        mid = 0.5 * (lo + hi)
        if _elastica_quad(mid, lambda _t: 1.0) < target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def elastica_deflection(
    load_n: float,
    length_mm: float,
    youngs_gpa: float | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
    i_mm4: float | None = None,
    material: str | None = None,
) -> dict:
    """Exact large-deflection tip of an end-loaded cantilever (Bisshopp–Drucker
    elastica, no solver) — the closed-form twin the ``*NLGEOM`` ``ccx`` solve is
    gated against. Section: ``width_mm``+``height_mm`` (solid rectangle, I =
    b·h³/12, load transverse to ``height_mm``) or an explicit ``i_mm4``. E from
    ``youngs_gpa`` or a Materials-DB ``material``.

    The load parameter is α = P·L²/(E·I). The tip slope θ₀ solves
    √(2α) = ∫₀^θ₀ dθ/√(sinθ₀ − sinθ); the tip then sits at
    x/L = ∫cosθ·/∫, y/L = ∫sinθ·/∫ (same kernel). Linear cantilever theory gives
    δ/L = α/3 and a straight, un-shortened beam — it over-predicts the
    transverse tip and ignores the axial draw-in, both of which the elastica
    captures. The ratio (linear δ)/(elastica δ) is the divergence the nonlinear
    solve must reproduce.

    Valid for θ₀ < ~80° (α up to ~3.5); beyond that the tip rotates past the
    formulation's half-plane and a follower-load / arc-length ``ccx`` solve is
    needed. Returns {alpha, tip_slope_deg, tip_disp_mm (transverse, load
    direction), tip_x_mm (along undeformed axis), axial_drawin_mm,
    linear_tip_mm, nonlinear_over_linear, youngs_mpa, I_mm4, fidelity,
    band_pct, valid_range_ok, warnings, escalate_to}."""
    plausibility.positive(load_n=load_n, length_mm=length_mm, width_mm=width_mm, height_mm=height_mm, i_mm4=i_mm4)
    e_mpa = _resolve(youngs_gpa, material, "youngs_gpa", "youngs_gpa") * 1e3

    if i_mm4 is not None:
        inertia = float(i_mm4)
    elif width_mm and height_mm:
        inertia = width_mm * height_mm ** 3 / 12.0
    else:
        raise ValueError("give a section: width_mm+height_mm or i_mm4")

    L = float(length_mm)
    alpha = load_n * L ** 2 / (e_mpa * inertia)

    warnings: list[str] = material_trust.given_doubts(material, youngs_gpa=youngs_gpa)
    warnings += material_trust.size_doubts(length_mm=length_mm, width_mm=width_mm, height_mm=height_mm)
    theta0 = _theta0_from_alpha(alpha)
    if theta0 >= math.radians(80.0):
        warnings.append(
            f"tip slope {math.degrees(theta0):.0f}° ≥ 80° — beyond the "
            "Bisshopp–Drucker half-plane; use a follower-load ccx solve")

    denom = _elastica_quad(theta0, lambda _t: 1.0)
    x_over_l = _elastica_quad(theta0, math.cos) / denom
    y_over_l = _elastica_quad(theta0, math.sin) / denom

    tip_disp = y_over_l * L                       # transverse, in load direction
    tip_x = x_over_l * L                          # projection on undeformed axis
    axial_drawin = L - tip_x                       # how much the tip pulls back
    linear_tip = alpha / 3.0 * L                   # PL³/3EI
    open_stress = None
    if height_mm:
        root = load_n * tip_x * height_mm / 2.0 / inertia
        why = material_trust.stress_doubt(root, e_mpa, material, _card_yield(material))
        if why:
            warnings.append(f"the elastica is elastic, and at the root it has {why}")
        open_stress = material_trust.stress_unheld(root, e_mpa, material, _card_yield(material))
        # shear adds 0.78 (h/L)^2 of the bending deflection
        if L < 4.0 * height_mm:
            warnings.append(f"length / height = {L / height_mm:.3g}: a beam this stocky also shears, which adds "
                            f"{0.78 * (height_mm / L) ** 2:.0%} to its deflection. Use fem_solve")
    else:
        open_stress = "the stress at the root was not checked: give height_mm beside i_mm4"
    solid = width_mm and height_mm and math.isclose(inertia, width_mm * height_mm ** 3 / 12.0, rel_tol=0.02)
    if solid and load_n > (tips := _sideways_n(L, width_mm, height_mm, e_mpa)):
        warnings.append(f"bent on edge, this strip buckles sideways at about {_newtons(tips)}, unless it is held sideways along its "
                        "length. Use fem_buckling")

    return plausibility.undecided({
        "alpha": sig(alpha, 6),
        "tip_slope_deg": sig(math.degrees(theta0), 4),
        "tip_disp_mm": sig(tip_disp, 6),
        "tip_x_mm": sig(tip_x, 6),
        "axial_drawin_mm": sig(axial_drawin, 6) if axial_drawin > 1e-6 * L else round(axial_drawin, 6),
        "linear_tip_mm": sig(linear_tip, 6),
        "nonlinear_over_linear": sig(tip_disp / linear_tip, 6),
        "youngs_mpa": sig(e_mpa, 4),
        "I_mm4": sig(inertia, 6),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "fem_set_nonlinear_material",
    }, open_stress)


# --- Hertz contact ------------------------------------------------------------

def _card_yield(material):
    if not material:
        return None
    try:
        return materials.numeric(materials.get(material), "yield_mpa")
    except KeyError:
        return None


def hertz_contact(
    load_n: float,
    radius_mm: float,
    youngs1_gpa: float | None = None,
    poisson1: float | None = None,
    material1: str | None = None,
    radius2_mm: float | None = None,
    youngs2_gpa: float | None = None,
    poisson2: float | None = None,
    material2: str | None = None,
    length_mm: float | None = None,
) -> dict:
    """Exact Hertzian contact peak pressure (no solver) — the screening twin
    of a frictional ``*CONTACT PAIR`` solve. Sphere of ``radius_mm`` on a flat
    (default) or on a second sphere ``radius2_mm`` (use a negative radius for an
    internal/conforming socket). With ``length_mm`` both are parallel cylinders in line
    contact over that length (no approach: it depends on the bodies' depth). Each body's elastic constants from
    ``youngs#_gpa``+``poisson#`` or a Materials-DB ``material#``; body 2 defaults
    to the same material as body 1.

    Reduced modulus 1/E* = (1−ν₁²)/E₁ + (1−ν₂²)/E₂; effective radius
    1/R = 1/R₁ + 1/R₂ (R₂ → ∞ for a flat). Contact radius a = (3FR/4E*)^(1/3),
    peak pressure p₀ = 3F/(2πa²) = (1.5×) the mean, mutual approach δ = a²/R. Line
    contact: half-width a = √(4FR/(πLE*)), p₀ = 2F/(πaL).

    Half-space theory: valid while a ≪ R (small contact patch) and the peak
    stays below ~1.6·σ_y (first sub-surface yield) — past that the patch goes
    elastic-plastic and you must escalate to the nonlinear ``ccx`` contact path.
    Returns {e_star_mpa, effective_radius_mm, contact_radius_mm,
    peak_pressure_mpa, mean_pressure_mpa, approach_mm, a_over_R, fidelity,
    band_pct, valid_range_ok, warnings, escalate_to}."""
    plausibility.positive(load_n=load_n, radius_mm=radius_mm, length_mm=length_mm)
    if radius2_mm is not None and not math.isfinite(radius2_mm):
        raise ValueError("radius2_mm must be finite (omit it for a flat)")
    material_trust.check_poisson(poisson1, "poisson1")
    material_trust.check_poisson(poisson2, "poisson2")
    e1 = _resolve(youngs1_gpa, material1, "youngs_gpa", "youngs1_gpa") * 1e3
    nu1 = _resolve(poisson1, material1, "poisson", "poisson1")
    # body 2 defaults to body 1 (e.g. a steel ball on a steel flat) when neither
    # its own modulus nor a material is given.
    if youngs2_gpa is None and material2 is None:
        e2 = e1
    else:
        e2 = _resolve(youngs2_gpa, material2 or material1, "youngs_gpa", "youngs2_gpa") * 1e3
    if poisson2 is None and material2 is None:
        nu2 = nu1
    else:
        nu2 = _resolve(poisson2, material2 or material1, "poisson", "poisson2")

    inv_estar = (1.0 - nu1 ** 2) / e1 + (1.0 - nu2 ** 2) / e2
    e_star = 1.0 / inv_estar

    inv_r = 1.0 / radius_mm
    if radius2_mm is not None:
        if radius2_mm == 0:
            raise ValueError("radius2_mm must be non-zero (omit for a flat)")
        inv_r += 1.0 / radius2_mm
    if inv_r <= 0:
        raise ValueError("effective radius is non-positive — concave pair too "
                         "conforming for point-contact Hertz theory")
    r_eff = 1.0 / inv_r

    if length_mm is None:
        a = (3.0 * load_n * r_eff / (4.0 * e_star)) ** (1.0 / 3.0)
        p0 = 3.0 * load_n / (2.0 * math.pi * a ** 2)
        mean, approach = p0 * 2.0 / 3.0, a ** 2 / r_eff
    else:
        a = math.sqrt(4.0 * load_n * r_eff / (math.pi * length_mm * e_star))
        p0 = 2.0 * load_n / (math.pi * a * length_mm)
        mean, approach = p0 * math.pi / 4.0, None
    a_over_r = a / r_eff

    warnings: list[str] = [
        *material_trust.given_doubts(material1, {"youngs_gpa": "youngs1_gpa"}, youngs_gpa=youngs1_gpa),
        *material_trust.given_doubts(material2, {"youngs_gpa": "youngs2_gpa"}, youngs_gpa=youngs2_gpa),
        *material_trust.size_doubts(radius_mm=radius_mm, radius2_mm=radius2_mm and abs(radius2_mm), length_mm=length_mm)]
    if a_over_r > 0.1:
        warnings.append(
            f"a/R = {a_over_r:.2f} > 0.1 — contact patch is not small vs the "
            "radius; half-space Hertz theory loses accuracy")
    elif a > 0.3 * radius_mm:                         # in a socket the effective radius says nothing of it
        warnings.append(
            f"the patch is {a / radius_mm:.2f} of radius_mm: the ball nearly fills its socket and is no half-space, so "
            "the real pressure differs. Solve it with contact_setup")
    yields = [_card_yield(m) for m in (material1, material2 or material1)]
    sy = min((y for y in yields if y), default=None)
    if sy and p0 > 1.6 * sy:
        warnings.append(
            f"peak pressure {p0:.0f} MPa is over 1.6 x yield ({sy:.0f} MPa): the softer body "
            "yields under the surface, so the real pressure is lower and a dent stays")
    # with no yield known: ISO 76 rates bearing steel at 4200 to 4600 MPa, where a dent begins to show;
    # stiffer bodies are ceramic or carbide, up to 1.6 x the strongest there is
    hardest = 4600.0 if min(e1, e2) <= 250000.0 else 1.6 * 7000.0
    if not sy and p0 > hardest:
        warnings.append(
            f"peak pressure {p0:.0f} MPa is over the {hardest:.0f} MPa that the hardest material of this stiffness has the "
            "strength for: it yields, so the real pressure is lower. Name material1 to check its yield")
    open_pressure = None
    for material, e, nu in ((material1, e1, nu1), (material2 or material1, e2, nu2)):
        limit = material_trust.strength({"youngs_mpa": e, "yield_mpa": _card_yield(material)}, material) if material else {}
        if p0 > 1.6 * limit.get("soft_mpa", math.inf):
            open_pressure = open_pressure or (
                f"no yield strength is known for {limit['source']}, so the peak pressure of {p0:.4g} MPa was not held against 1.6 x that, "
                "where a dent begins. Name a material that has one, or compare it yourself")
        elif limit.get("kind") == "ultimate" and length_mm is None and (pull := (1.0 - 2.0 * nu) / 3.0 * p0) > limit["limit_mpa"]:
            # Johnson, Contact Mechanics, 3.4: the tension at the rim
            open_pressure = open_pressure or (
                f"around the patch {material} is pulled with {pull:.3g} MPa and {limit['source']} breaks at {limit['limit_mpa']:.4g} MPa, so a ring "
                "crack can open there. A small ball on a sound surface carries more: test it, or lower the load")

    return plausibility.undecided({
        "e_star_mpa": sig(e_star, 4),
        "effective_radius_mm": sig(r_eff, 6),
        "contact_radius_mm": sig(a, 6),
        "peak_pressure_mpa": sig(p0, 4),
        "mean_pressure_mpa": sig(mean, 4),
        "approach_mm": sig(approach, 8),
        "a_over_R": sig(a_over_r, 6),
        "fidelity": "exact",
        "band_pct": None,
        "valid_range_ok": not warnings,
        "warnings": warnings,
        "escalate_to": "fem_set_nonlinear_material",
    }, None if warnings else open_pressure)
