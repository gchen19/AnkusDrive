"""Planar mechanism kinematics — the closed-form, solver-free core of family 8.

Pure-Python, FreeCAD-free. These are the *exact* anchors the multibody-dynamics
family (``docs/SIMULATION_TOOLS.md`` §8) is gated against — the closed-form truths
that a MuJoCo dynamics run must reproduce (``ankusdrive_analysis/mbd_mujoco.py``):

  * **Grübler/Kutzbach mobility** — DOF = 3·(n−1) − 2·j₁ − j₂ for a planar linkage;
    a four-bar is exactly 1.
  * **Grashof classification** — which links can fully rotate, from the four link
    lengths alone (the same relation ``tests/.../fourbar_crankrocker`` already gates).
  * **Slider-crank stroke** — piston travel is exactly 2·R, independent of the
    conrod length L (>R) — a hard-edged check a mis-scaled solver fails.
  * **Four-bar position analysis** — the vector-loop closed form (circle-circle
    intersection) for the coupler trajectory and reachable envelope, and whether
    the input crank can be driven a full revolution (vs hitting a limit).

Physical collision *through* the motion (the time-varying interference a static
``interference_check`` misses) is NOT done here — 2D link-segment crossing is a
poor proxy (a coupler routinely sweeps over the fixed ground frame). That check
belongs to the dynamics engine in ``ankusdrive_analysis/mbd_mujoco.py``, which sees real
3D geometry contacts at each timestep.

Units: lengths mm, angles degrees at the API boundary (radians internally). See
``docs/SIMULATION_EXAMPLES.md`` §8 for the worked toy (four-bar DOF=1; stroke=2R).
"""
from __future__ import annotations

import math

# Degrees of freedom a joint removes from a body in space. In the plane a revolute or
# prismatic joint removes 2 of 3, a fixed one 3.
_REMOVED_DOF = {"revolute": 5, "pin": 5, "prismatic": 5, "slider": 5, "screw": 5,
                "cylindrical": 4, "universal": 4, "spherical": 3, "ball": 3, "fixed": 6}
_PLANAR = {"revolute", "pin", "prismatic", "slider", "fixed"}
# Planar higher pairs (2-DOF: cam/gear contact, a pin in a slot): each removes 1.
_HIGHER_PAIRS = {"cam", "gear", "rolling", "higher", "pin-in-slot"}


def gruebler_dof(n_links: int, joints, planar: bool = True) -> int:
    """Degrees of freedom of a linkage by the Grübler/Kutzbach criterion.

    ``n_links`` counts every link INCLUDING ground. ``joints`` is a list of joint
    dicts (``{"type": "revolute", ...}``) or bare type strings. Planar:
    DOF = 3·(n−1) − 2·j₁ − j₂ (j₁ lower pairs, j₂ higher pairs); spatial uses 6 and
    counts each joint's removed DOFs. A four-bar (n=4, four revolutes) -> 1.

    An unknown type is an error: guessing one gives a confident wrong count.
    Returns the integer DOF (may be ≤0 for a structure)."""
    if n_links < 2:
        raise ValueError(f"n_links = {n_links}: a mechanism has at least two links, ground among them")
    j1 = j2 = spatial = 0
    for j in joints:
        jtype = (j.get("type") if isinstance(j, dict) else j) or "revolute"
        if jtype in _HIGHER_PAIRS:
            j2 += 1
            spatial += 4
        elif jtype in _REMOVED_DOF:
            if planar and jtype not in _PLANAR:
                raise ValueError(f"a {jtype} joint is spatial; pass planar=False")
            j1 += 1.5 if planar and jtype == "fixed" else 1
            spatial += _REMOVED_DOF[jtype]
        else:
            raise ValueError(f"unknown joint type {jtype!r}; use one of "
                             f"{sorted(_REMOVED_DOF)} or {sorted(_HIGHER_PAIRS)}")
    if planar:
        return int(3 * (n_links - 1) - 2 * j1 - j2)
    return 6 * (n_links - 1) - spatial


def grashof_classify(crank: float, coupler: float, rocker: float, ground: float) -> dict:
    """Classify a four-bar from its link lengths (in linkage order: input crank,
    coupler, output rocker, fixed ground).

    Grashof's theorem on S(shortest)+L(longest) vs P+Q (the other two):
      S+L < P+Q  -> Grashof (some link fully rotates); the type depends on which
                    link is shortest: ground -> double-crank (drag-link); a side
                    link (crank/rocker) -> crank-rocker; coupler -> double-rocker.
      S+L = P+Q  -> change-point (the linkage can fold / become collinear).
      S+L > P+Q  -> non-Grashof (triple-rocker; no link makes a full revolution).

    Returns {lengths, shortest, condition ('grashof'|'change_point'|'non_grashof'),
    type, input_crank_fully_rotates}. ``input_crank_fully_rotates`` is the practical
    gate: the input crank completes full revolutions iff Grashof and the shortest
    link is the crank or the ground. Raises ValueError on a non-positive length or a
    set that can't close (longest ≥ sum of the other three)."""
    names = ("crank", "coupler", "rocker", "ground")
    lengths = {"crank": float(crank), "coupler": float(coupler),
               "rocker": float(rocker), "ground": float(ground)}
    vals = list(lengths.values())
    if not all(0 < v < math.inf for v in vals):
        raise ValueError(f"all link lengths must be > 0: {lengths}")
    longest = max(vals)
    if longest >= sum(vals) - longest:               # quadrilateral inequality
        raise ValueError(
            f"links cannot form a closed four-bar (longest {longest} >= sum of "
            f"the other three {sum(vals) - longest}): {lengths}"
        )

    s = min(vals)
    l = max(vals)
    p_plus_q = sum(vals) - s - l
    if abs((s + l) - p_plus_q) < 1e-9:
        condition, base_type = "change_point", "change-point"
    elif s + l < p_plus_q:
        condition = "grashof"
        shortest_name = min(names, key=lambda n: lengths[n])
        base_type = {
            "ground": "double-crank",         # drag-link
            "coupler": "double-rocker",
        }.get(shortest_name, "crank-rocker")  # crank/rocker shortest -> crank-rocker
    else:
        condition, base_type = "non_grashof", "triple-rocker"

    shortest_name = min(names, key=lambda n: lengths[n])
    input_rotates = condition == "grashof" and shortest_name in ("crank", "ground")
    return {
        "lengths": lengths,
        "shortest": shortest_name,
        "condition": condition,
        "type": base_type,
        "input_crank_fully_rotates": input_rotates,
    }


def mixed_units(most: float, /, **lengths) -> str | None:
    """Why these links cannot be in one unit, or None: the longest over ``most`` times the shortest. Metres for mm
    shows as over 1000 in a slider-crank, whose rod is longer than its crank, and as over 500 in a four-bar unless the
    link it befell was over twice as long as any other."""
    short, long = min(lengths, key=lengths.get), max(lengths, key=lengths.get)
    ratio = float(lengths[long]) / float(lengths[short])
    if not ratio > most:
        return None
    return (f"{long} = {float(lengths[long]):g} is {ratio:.2g} times {short} = {float(lengths[short]):g}: no linkage is made so. "
            "Give every length in the same unit, mm")


def slider_crank(crank_mm: float, conrod_mm: float,
                 wrist_offset_mm: float = 0.0) -> dict:
    """In-line (or offset) slider-crank piston kinematics over a full crank turn.

    Piston position along the slide for crank angle θ (offset e):
    x(θ) = R·cosθ + sqrt(L² − (R·sinθ − e)²). For the in-line case (e=0) the
    peak-to-peak travel is exactly **2·R**, independent of the conrod length L — the
    family's hard-edged anchor. Requires L > R + |e| (else the mechanism locks).

    Returns {crank_mm, conrod_mm, wrist_offset_mm, stroke_mm, x_tdc_mm, x_bdc_mm,
    inline_stroke_exact (stroke == 2R within 1e-6 when e=0)}. Raises ValueError when
    the conrod is too short to assemble."""
    R = float(crank_mm)
    L = float(conrod_mm)
    e = float(wrist_offset_mm)
    if not (R > 0 and L > 0 and math.isfinite(R + L + e)):
        raise ValueError("crank and conrod lengths must be > 0, and wrist_offset_mm a number")
    if L <= R + abs(e):
        raise ValueError(
            f"conrod {L} too short to assemble (needs > R+|e| = {R + abs(e)})"
        )
    # crank and rod in line: the exact dead centres, which the sweep only samples
    x_max, x_min = math.sqrt((L + R) ** 2 - e * e), math.sqrt((L - R) ** 2 - e * e)
    stroke = x_max - x_min
    return {
        "crank_mm": R,
        "conrod_mm": L,
        "wrist_offset_mm": e,
        "stroke_mm": round(stroke, 6),
        "x_tdc_mm": round(x_max, 6),
        "x_bdc_mm": round(x_min, 6),
        "inline_stroke_exact": e == 0.0 and abs(stroke - 2.0 * R) < 1e-6,
    }


# --- four-bar position analysis (vector-loop closed form) ----------------------

def _circle_intersect(c0, r0, c1, r1, branch: int):
    """One intersection of circle(c0,r0) and circle(c1,r1); branch ∈ {+1,−1} picks
    the open/crossed assembly. Returns (x, y) or None if the circles don't meet."""
    (x0, y0), (x1, y1) = c0, c1
    dx, dy = x1 - x0, y1 - y0
    d = math.hypot(dx, dy)
    if d < 1e-12 or d > r0 + r1 + 1e-9 or d < abs(r0 - r1) - 1e-9:
        return None                                  # coincident centers or no overlap
    a = (d * d + r0 * r0 - r1 * r1) / (2.0 * d)
    h2 = r0 * r0 - a * a
    h = math.sqrt(h2) if h2 > 0 else 0.0
    xm, ym = x0 + a * dx / d, y0 + a * dy / d
    return (xm + branch * h * (dy / d), ym - branch * h * (dx / d))


def crank_range(crank: float, coupler: float, rocker: float, ground: float) -> list:
    """[smallest, largest] angle in degrees the crank can make with the ground link, either
    side of it. The limits are where coupler and rocker come into line; [0, 180] turns fully."""
    def limit(span):
        c = (crank ** 2 + ground ** 2 - span ** 2) / (2 * crank * ground)
        return math.degrees(math.acos(max(-1.0, min(1.0, c))))
    return [round(limit(abs(coupler - rocker)), 4), round(limit(coupler + rocker), 4)]


def fourbar_position(ground: float, crank: float, coupler: float, rocker: float,
                     theta2_deg: float, config: str = "open") -> dict | None:
    """Solve a four-bar for one input crank angle by the vector loop.

    Frame: ground pivot O₂ at the origin, O₄ at (ground, 0). The crank tip A is
    O₂ + crank·(cosθ₂, sinθ₂); the coupler-rocker pin B is the circle-circle
    intersection of circle(A, coupler) ∩ circle(O₄, rocker). ``config`` 'open' or
    'crossed' selects the assembly branch.

    Returns {theta2_deg, A, B, theta3_deg (coupler), theta4_deg (rocker)} or **None**
    when the linkage cannot close at this angle (the branch where a non-Grashof
    linkage hits a limit) — callers sweeping angles treat None as 'unreachable'."""
    O2 = (0.0, 0.0)
    O4 = (float(ground), 0.0)
    th2 = math.radians(theta2_deg)
    A = (O2[0] + crank * math.cos(th2), O2[1] + crank * math.sin(th2))
    # 'open' = the non-crossed assembly (e.g. the parallelogram branch of a
    # parallelogram linkage, where the rocker tracks the crank).
    branch = -1 if config == "open" else 1
    B = _circle_intersect(A, float(coupler), O4, float(rocker), branch)
    if B is None:
        return None
    theta3 = math.degrees(math.atan2(B[1] - A[1], B[0] - A[0]))
    theta4 = math.degrees(math.atan2(B[1] - O4[1], B[0] - O4[0]))
    return {
        "theta2_deg": theta2_deg,
        "A": [round(A[0], 6), round(A[1], 6)],
        "B": [round(B[0], 6), round(B[1], 6)],
        "theta3_deg": round(theta3, 6),
        "theta4_deg": round(theta4, 6),
    }


def fourbar_sweep(ground: float, crank: float, coupler: float, rocker: float,
                  config: str = "open", n_steps: int = 72,
                  coupler_point=(0.5, 0.0)) -> dict:
    """Drive a four-bar through a full crank revolution (or as far as it reaches).

    At each of ``n_steps`` crank angles it solves the position and tracks a coupler
    point (``coupler_point`` = (fraction along A→B, perpendicular offset fraction)).
    ``reachable`` is True only if the linkage closes at EVERY angle — i.e. the input
    crank makes a full revolution (a crank-rocker does; a triple-rocker hits a limit
    and ``n_reached`` < ``n_steps``).

    Returns {reachable, n_reached, coupler_path [[x,y],...], reachable_bbox_mm
    [w,h]}."""
    frac, perp = coupler_point
    if not math.isfinite(frac + perp):
        raise ValueError("coupler_point is two numbers, [along, across], in coupler lengths")
    path = []
    reached = 0
    for k in range(n_steps):
        th2 = 360.0 * k / n_steps
        pos = fourbar_position(ground, crank, coupler, rocker, th2, config)
        if pos is None:
            continue
        reached += 1
        A, B = pos["A"], pos["B"]
        # coupler point: along A->B by `frac`, offset perpendicular by `perp`*|AB|
        abx, aby = B[0] - A[0], B[1] - A[1]
        cp = (A[0] + frac * abx - perp * aby, A[1] + frac * aby + perp * abx)
        path.append([round(cp[0], 4), round(cp[1], 4)])
    if path:
        xs = [p[0] for p in path]
        ys = [p[1] for p in path]
        bbox = [round(max(xs) - min(xs), 4), round(max(ys) - min(ys), 4)]
    else:
        bbox = [0.0, 0.0]
    return {
        "reachable": reached == n_steps,
        "n_reached": reached,
        "coupler_path": path,
        "reachable_bbox_mm": bbox,
    }
