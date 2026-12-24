#!/usr/bin/env python3
"""Arm's-length runner for the GPL-3.0 discrete-element engine (YADE).

THIS STANDALONE SCRIPT IS THE ONLY PLACE THE GPL DEM ENGINE IS DRIVEN.
AnkusDrive's own process never imports YADE; the worker invokes the ``yade``
executable in a SEPARATE process (``subprocess.run([yade, dem_gpl_runner.__file__], ...)``)
and exchanges JSON over stdin/stdout. That fork/exec + pipe-IPC boundary is the
same arm's-length isolation AnkusDrive already uses for the GPL Elmer/OpenFOAM
binaries and the KrakenOS optics runner, so the copyleft of YADE does not reach
into AnkusDrive's MIT/permissive code.

YADE injects its simulation API (``O``, ``Body``, ``sphere``, ``utils``,
``ymport``, the engines/laws, ``polyhedra_utils`` …) into this script's globals
when it is run as ``yade dem_gpl_runner.py`` — so there is no ``import yade`` at
module scope; the names resolve at run time inside the YADE interpreter. When run
under a plain CPython (e.g. ``--ping`` probing from the worker) the YADE names are
absent and the dispatch returns a clean miss instead of crashing.

Protocol
--------
stdin  : one JSON object  {"problem": "...", ...}
stdout : YADE prints banners/log lines to stdout, so the machine-readable result
         is emitted on its OWN line wrapped in sentinels:
             @@JSON@@{...}@@END@@
         The caller splits on those (see worker._run_dem_gpl).

Problems
--------
"pack": pour N monodisperse spheres into a box and let them settle under gravity,
    then measure the random close-packing fraction φ = Σ(4/3πr³)/V_occupied of the
    settled bed (V_occupied = footprint × settled height). Args:
        n_spheres   : target sphere count (default 800)
        radius_m    : sphere radius (default 0.004)
        box_m       : [Lx, Ly] floor footprint (default [0.06, 0.06])
        friction_deg: inter-particle friction angle (default 26)
        young_pa    : contact Young's modulus (default 1e7)
        density     : grain density kg/m³ (default 2600)
        steps       : max DEM steps (default 30000)
    Returns: {n_settled, packing_fraction, settled_height_m, mean_coordination,
              max_unbalanced, positions:[[x,y,z,r],...]}.

"flow": discharge spheres from a flat-bottomed hopper box through a central
    circular orifice and measure the steady mass-flow rate (kg/s). Args:
        n_spheres, radius_m, box_m([Lx,Ly,Lz]), outlet_m (orifice diameter),
        friction_deg, young_pa, density, settle_steps, flow_steps.
    Returns: {outlet_m, mass_flow_kg_s, flow_window_s, n_in_window, n_placed, n_settled,
              bed_height_m, bulk_density_kg_m3, n_discharged, discharge_time_s, jammed,
              drained, restitution, positions:[[x,y,z,r,discharged],...]}.

"ping": {"problem":"ping"} -> {"ok":true, "engine":"YADE", "version": ...}
"""
import json
import math
import sys
import time

SENTINEL_HEAD = "@@JSON@@"
SENTINEL_TAIL = "@@END@@"


def _yade_globals():
    """The YADE API names live in the builtins/globals YADE injects when it runs
    this file. Pull them from the module globals; return None when absent (plain
    CPython probe)."""
    g = globals()
    if "O" in g and "sphere" in g:
        return g
    # YADE >=2023 sometimes exposes via builtins
    import builtins
    if hasattr(builtins, "O") and hasattr(builtins, "sphere"):
        return {k: getattr(builtins, k) for k in dir(builtins)}
    return None


def _yade_version():
    try:
        import yade  # noqa: F401  (only reachable inside the yade interpreter)
        from yade import version  # type: ignore
        return getattr(version, "short", lambda: "unknown")()
    except Exception:
        try:
            return globals().get("O").version  # type: ignore[attr-defined]
        except Exception:
            return "unknown"


def _pack(problem, G):
    """Pour spheres into a box, settle under gravity, measure packing fraction.

    YADE injects its API (``O``, ``FrictMat``, ``aabbWalls``, the engines/laws,
    ``Sphere``/``Box`` …) into this script's globals — pull them from ``G``; the
    ``pack``/``utils`` submodules import normally."""
    O = G["O"]
    from yade import pack as ypack    # type: ignore
    from yade import utils            # type: ignore
    FrictMat = G["FrictMat"]
    Sphere = G["Sphere"]

    radius = float(problem.get("radius_m", 0.004))
    n_target = int(problem.get("n_spheres", 800))
    box_xy = problem.get("box_m", [0.06, 0.06])
    lx, ly = float(box_xy[0]), float(box_xy[1])
    fric = math.radians(float(problem.get("friction_deg", 26.0)))
    young = float(problem.get("young_pa", 1e7))
    density = float(problem.get("density", 2600.0))
    max_steps = int(problem.get("steps", 30000))

    mat = O.materials.append(FrictMat(
        young=young, poisson=0.3, density=density, frictionAngle=fric))

    # Size the pour column so all n_target spheres fit as a LOOSE cloud (~17%
    # initial solid fraction) above the floor, then let gravity densify it. A
    # column sized to the dense-packed height would be too short for makeCloud's
    # rejection sampler to place every sphere; ~4× was too: it left 144 of 800 out.
    sph_vol = 4.0 / 3.0 * math.pi * radius ** 3
    col_h = max(0.08, 6.0 * n_target * sph_vol / (lx * ly) + 6 * radius)
    walls = utils.aabbWalls(
        ((-lx / 2, -ly / 2, 0), (lx / 2, ly / 2, col_h)),
        thickness=0, oversizeFactor=1.0, material=mat)
    # drop the top (+z) wall so the cloud can be poured/settle (index 5 is +z)
    wall_ids = O.bodies.append([w for i, w in enumerate(walls) if i != 5])

    # rain a loose cloud above the floor and let gravity pack it
    cloud = ypack.SpherePack()
    n_placed = cloud.makeCloud(
        (-lx / 2 + radius, -ly / 2 + radius, radius),
        (lx / 2 - radius, ly / 2 - radius, col_h - radius),
        rMean=radius, num=n_target, seed=1)
    cloud.toSimulation(material=mat)

    O.engines = [
        G["ForceResetter"](),
        G["InsertionSortCollider"]([G["Bo1_Sphere_Aabb"](), G["Bo1_Box_Aabb"]()]),
        G["InteractionLoop"](
            [G["Ig2_Sphere_Sphere_ScGeom"](), G["Ig2_Box_Sphere_ScGeom"]()],
            [G["Ip2_FrictMat_FrictMat_FrictPhys"]()],
            [G["Law2_ScGeom_FrictPhys_CundallStrack"]()]),
        G["NewtonIntegrator"](gravity=(0, 0, -9.81), damping=0.4),
    ]
    O.dt = 0.6 * utils.PWaveTimeStep()

    # optionally capture position SNAPSHOTS during the settle (for the artifact
    # video — the real pile building frame by frame). n_snapshots>0 records the
    # sphere centres at evenly spaced points along the settle.
    n_snap = int(problem.get("n_snapshots", 0))
    snapshots = []

    def _snap():
        if n_snap <= 0:
            return
        frame = [[round(b.state.pos[0], 5), round(b.state.pos[1], 5),
                  round(b.state.pos[2], 5), round(b.shape.radius, 5)]
                 for b in O.bodies if isinstance(b.shape, Sphere)]
        snapshots.append({"iter": O.iter, "unb": round(utils.unbalancedForce(), 5),
                          "spheres": frame})

    # settle until quasi-static (unbalanced force small) or step cap. Tight
    # threshold: a loose, still-raining cloud reads "balanced" too early, so
    # require unb < 0.005 AND a couple of extra windows of stillness.
    unb = 1.0
    still = 0
    n_windows = max(max_steps // 200, 1)
    snap_every = max(n_windows // n_snap, 1) if n_snap > 0 else 0
    _snap()                                              # frame 0: the raining cloud
    for w in range(n_windows):
        O.run(200, True)
        unb = utils.unbalancedForce()
        if snap_every and (w + 1) % snap_every == 0:
            _snap()
        if unb < 0.005:
            still += 1
            if still >= 3:
                break
        else:
            still = 0
    _snap()                                              # final settled frame

    # measure the settled bed. The occupied volume is the footprint × the bed
    # height, taken as the 95th-percentile sphere TOP (drop a stray flier). φ is
    # the solid volume of in-footprint spheres over that bed volume.
    zs, vol_sph, n_settled = [], 0.0, 0
    for b in O.bodies:
        if not isinstance(b.shape, Sphere):
            continue
        r = b.shape.radius
        x, y, z = b.state.pos
        if -lx / 2 - r <= x <= lx / 2 + r and -ly / 2 - r <= y <= ly / 2 + r and z > -r:
            zs.append(z + r)
            vol_sph += 4.0 / 3.0 * math.pi * r ** 3
            n_settled += 1
    zs_sorted = sorted(zs)
    if zs_sorted:
        top = zs_sorted[int(0.95 * (len(zs_sorted) - 1))]
    else:
        top = 0.0
    bed_vol = lx * ly * top if top > 0 else 1.0
    phi = vol_sph / bed_vol if bed_vol > 0 else 0.0

    # mean coordination number (contacts per sphere) — the ≈6 isostatic signature
    # of a random-close pack of frictionless spheres
    ncont = sum(1 for i in O.interactions if i.isReal)
    mean_z = (2.0 * ncont / n_settled) if n_settled else 0.0

    positions = []
    for b in O.bodies:
        if isinstance(b.shape, Sphere):
            x, y, z = b.state.pos
            positions.append([round(x, 6), round(y, 6), round(z, 6),
                              round(b.shape.radius, 6)])

    return {
        "problem": "pack",
        "n_placed": int(n_placed),
        "n_settled": n_settled,
        # whole-bed fraction; the caller measures the wall-free bulk from `positions`
        "packing_fraction": round(phi, 6),
        "settled_height_m": round(top, 6),
        "mean_coordination": round(mean_z, 4),
        "max_unbalanced": round(float(unb), 6),
        "footprint_m": [lx, ly],
        "positions": positions,
        "snapshots": snapshots,
        "_ids_walls": wall_ids,
    }


def _flow(problem, G):
    """Discharge spheres from a hopper box through a central circular orifice and
    measure the steady mass-flow rate."""
    O = G["O"]
    from yade import pack as ypack    # type: ignore
    from yade import utils            # type: ignore
    Sphere = G["Sphere"]

    radius = float(problem.get("radius_m", 0.003))
    n_target = int(problem.get("n_spheres", 1500))
    box_m = problem.get("box_m", [0.10, 0.10, 0.20])
    lx, ly, lz = (float(box_m[0]), float(box_m[1]), float(box_m[2]))
    outlet = float(problem.get("outlet_m", 0.03))
    young = float(problem.get("young_pa", 1e7))
    density = float(problem.get("density", 2600.0))
    settle_steps = int(problem.get("settle_steps", 20000))
    flow_steps = int(problem.get("flow_steps", 60000))

    # Contacts dissipate by restitution. The integrator's artificial damping opposes every
    # unbalanced force, gravity included, so grains falling under it are too slow: it is
    # used to settle the bed and switched off for the discharge.
    restitution = 0.5
    mat = O.materials.append(G["ViscElMat"](
        young=young, poisson=0.3, density=density, en=restitution, et=restitution,
        frictionAngle=math.radians(float(problem.get("friction_deg", 26.0)))))

    walls = utils.aabbWalls(((-lx / 2, -ly / 2, 0), (lx / 2, ly / 2, lz)),
                            thickness=0, oversizeFactor=1.0, material=mat)
    O.bodies.append(walls[:4])
    # the floor is a ring of facets around a round hole, under a plug that is pulled out
    n_seg = 48
    r_out = outlet / 2.0

    def rim(q):
        t = 2 * math.pi * q / n_seg
        c, s = math.cos(t), math.sin(t)
        k = 1.05 / max(abs(c) / (lx / 2), abs(s) / (ly / 2))
        return (r_out * c, r_out * s, 0), (k * c, k * s, 0)

    for q in range(n_seg):
        (h0, e0), (h1, e1) = rim(q), rim(q + 1)
        O.bodies.append([utils.facet([h0, h1, e0], material=mat),
                         utils.facet([h1, e1, e0], material=mat)])
    # the ring's outer edge cuts the box corners: a coarse plate per corner closes them
    for sx in (-1, 1):
        for sy in (-1, 1):
            O.bodies.append(utils.facet(
                [(sx * 0.6 * lx, sy * 0.6 * ly, 0), (sx * 0.6 * lx, sy * 0.4 * ly, 0),
                 (sx * 0.4 * lx, sy * 0.6 * ly, 0)], material=mat))
    plug = O.bodies.append(utils.wall(0, axis=2, material=mat))

    cloud = ypack.SpherePack()
    cloud.makeCloud((-lx / 2 + radius, -ly / 2 + radius, radius),
                    (lx / 2 - radius, ly / 2 - radius, lz - radius),
                    rMean=radius, num=n_target, seed=1)
    cloud.toSimulation(material=mat)
    grains = [b.id for b in O.bodies if isinstance(b.shape, Sphere)]
    n_placed = len(grains)

    newton = G["NewtonIntegrator"](gravity=(0, 0, -9.81), damping=0.4)
    O.engines = [
        G["ForceResetter"](),
        G["InsertionSortCollider"]([G["Bo1_Sphere_Aabb"](), G["Bo1_Box_Aabb"](),
                                    G["Bo1_Facet_Aabb"](), G["Bo1_Wall_Aabb"]()]),
        G["InteractionLoop"](
            [G["Ig2_Sphere_Sphere_ScGeom"](), G["Ig2_Box_Sphere_ScGeom"](),
             G["Ig2_Facet_Sphere_ScGeom"](), G["Ig2_Wall_Sphere_ScGeom"]()],
            [G["Ip2_ViscElMat_ViscElMat_ViscElPhys"]()],
            [G["Law2_ScGeom_ViscElPhys_Basic"]()]),
        newton,
    ]
    O.dt = 0.3 * utils.PWaveTimeStep()

    unb = 1.0
    for _ in range(max(settle_steps // 200, 1)):
        O.run(200, True)
        unb = utils.unbalancedForce()
        if unb < 0.02:
            break

    sph_mass = density * 4.0 / 3.0 * math.pi * radius ** 3
    tops = sorted(O.bodies[i].state.pos[2] + radius for i in grains)
    top = tops[int(0.95 * (len(tops) - 1))] if tops else 0.0
    bulk = n_placed * sph_mass / (lx * ly * top) if top > 0 else 0.0

    O.bodies.erase(plug)
    newton.damping = 0.0
    out_pos, trace, last_t, stalled = {}, [(0.0, 0)], 0.0, False
    t0 = O.time
    stall_s = max(0.25, 8 * math.sqrt(outlet / 9.81))     # many free-fall times of the hole
    for _ in range(max(flow_steps // 100, 1)):
        O.run(100, True)
        t = O.time - t0
        gone = [i for i in grains if i not in out_pos and O.bodies[i].state.pos[2] < -4 * radius]
        for i in gone:
            out_pos[i] = tuple(O.bodies[i].state.pos)
            O.bodies.erase(i)                          # free fall below the hopper is done with
        if gone:
            last_t = t
        trace.append((t, len(out_pos)))
        if len(out_pos) >= 0.6 * n_placed:
            break
        if t - last_t > stall_s:
            stalled = True
            break
    n_disc = len(out_pos)

    # Steady rate: least-squares slope while 15-50 % of the bed drains, which skips the
    # start-up and the tail; of whatever drained when the run ended sooner.
    full = max(n_disc / 0.6, 1) if n_disc < 0.5 * n_placed else n_placed
    win = [(t, c) for t, c in trace if 0.15 * full <= c <= 0.5 * full]
    slope = 0.0
    if len(win) >= 3:
        mt = sum(t for t, _ in win) / len(win)
        mc = sum(c for _, c in win) / len(win)
        stt = sum((t - mt) ** 2 for t, _ in win)
        slope = sum((t - mt) * (c - mc) for t, c in win) / stt if stt > 0 else 0.0

    # an arch leaves grains standing over the hole; a drained hopper leaves it clear
    over = sum(1 for i in grains if i not in out_pos
               and math.hypot(*tuple(O.bodies[i].state.pos)[:2]) < r_out)
    jammed = stalled and over > 0
    positions = []
    for i in grains:
        x, y, z = out_pos.get(i) or O.bodies[i].state.pos
        positions.append([round(x, 6), round(y, 6), round(z, 6), round(radius, 6),
                          1 if i in out_pos else 0])

    return {
        "problem": "flow",
        "outlet_m": round(outlet, 6),
        "mass_flow_kg_s": 0.0 if jammed else round(slope * sph_mass, 8),
        "flow_window_s": [round(win[0][0], 6), round(win[-1][0], 6)] if win else None,
        "n_in_window": win[-1][1] - win[0][1] if win else 0,
        "n_placed": n_placed,
        "bed_height_m": round(top, 6),
        "settled_unbalanced": round(float(unb), 6),
        "n_discharged": n_disc,
        "discharge_time_s": round(trace[-1][0], 6),
        "jammed": jammed,
        "drained": stalled and not jammed,
        "restitution": restitution,
        "sphere_mass_kg": sph_mass,
        "bulk_density_kg_m3": round(bulk, 4),
        "positions": positions,
    }


def _dispatch(problem):
    kind = problem.get("problem")
    if kind == "ping":
        G = _yade_globals()
        return {"ok": bool(G), "engine": "YADE", "version": _yade_version(),
                "api_ready": bool(G)}
    G = _yade_globals()
    if G is None:
        return {"ok": False, "error": "YADE API not present — this script must be "
                "run as `yade dem_gpl_runner.py`, not under plain python"}
    if kind == "pack":
        return _pack(problem, G)
    if kind == "flow":
        return _flow(problem, G)
    return {"ok": False, "error": f"unknown problem {kind!r}"}


def main():
    raw = sys.stdin.read()
    t0 = time.time()
    try:
        problem = json.loads(raw) if raw.strip() else {}
        result = _dispatch(problem)
        # strip private debug keys before serialising
        if isinstance(result, dict):
            result = {k: v for k, v in result.items() if not k.startswith("_")}
        result.setdefault("ok", "error" not in result)
        result["wall_s"] = round(time.time() - t0, 3)
    except Exception as e:
        import traceback
        result = {"ok": False, "error": f"{type(e).__name__}: {e}",
                  "trace": traceback.format_exc()[-800:]}
    sys.stdout.write("\n" + SENTINEL_HEAD + json.dumps(result) + SENTINEL_TAIL + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
