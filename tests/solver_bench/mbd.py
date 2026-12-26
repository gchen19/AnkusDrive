"""Mechanisms and impacts, asked the way an engineer asks."""
import math

G = 9.81


def ask(m, tool, /, **a):
    r = m.call(tool, **a)
    if isinstance(r, dict) and "__error__" in r:
        raise RuntimeError(r["__error__"])
    return r


def solve(m, tool, /, **a):
    r = m.job(tool, timeout=120, **a)
    if isinstance(r.get("result"), dict) and r["result"].get("ok") is not False:
        return r["result"]
    raise RuntimeError(str(r)[:300])


def bar(name, length, mass, parent, at, **k):
    return {"name": name, "box_mm": [length, 10, 10], "mass_g": mass, "parent": parent,
            "joint_type": "revolute", "joint_axis": [0, -1, 0], "joint_at_mm": at,
            "com_mm": [length / 2, 0, 0], **k}


def peak_drive(r):
    if "drives" in r:
        return r["drives"][0]["peak"]
    return max(abs(v) for v in (r["max_torques"].values() if isinstance(r["max_torques"], dict)
                                else r["max_torques"]))


def crank_torque(r, rod, m_crank, m_rod, m_pin, w):
    """Peak torque of a horizontal slider-crank at constant speed: power balance over the exact
    kinematics, by central differences."""
    def energy(t, h=1e-5):
        def pose(x):
            s = r * math.sin(x)
            c = math.sqrt(rod * rod - s * s)
            px = r * math.cos(x)
            return (px / 2, s / 2, px + c / 2, s / 2, math.atan2(-s, c), px + c)
        a, b, p = pose(t - h), pose(t + h), pose(t)
        v = [(q - o) / (2 * h) * w for q, o in zip(b, a)]
        return (0.5 * m_crank * (v[0] ** 2 + v[1] ** 2 + (r * r + 1e-4) / 12 * w * w)
                + 0.5 * m_rod * (v[2] ** 2 + v[3] ** 2 + (rod * rod + 1e-4) / 12 * v[4] ** 2)
                + 0.5 * m_pin * v[5] ** 2 + G * (m_crank * p[1] + m_rod * p[3]))
    h = 1e-4
    return max(abs(energy(t + h) - energy(t - h)) / (2 * h)
               for t in (2 * math.pi * k / 720 for k in range(720)))


def compressor(m):
    r = solve(m, "mechanism_simulate_submit", duration_s=0.2, drivers=[{"link": 0, "rate_dps": 3600}], links=[
        bar("crank", 40, 300, -1, [0, 0, 0]), bar("rod", 140, 200, 0, [40, 0, 0]),
        {"name": "piston", "box_mm": [30, 30, 30], "mass_g": 500, "parent": -1, "joint_type": "prismatic",
         "joint_axis": [1, 0, 0], "joint_at_mm": [180, 0, 0], "com_mm": [0, 0, 0]}],
        loop_closures=[{"link_a": 1, "link_b": 2, "at_a_mm": [140, 0, 0], "at_b_mm": [0, 0, 0]}])
    return {"torque_nm": peak_drive(r)}


def pendulum(m):
    r = solve(m, "mechanism_simulate_submit", duration_s=1.0, links=[bar("bar", 200, 100, -1, [0, 0, 50])])
    return {"peak_deg_s": r["joints"][0]["peak_rate_deg_s"]}


def gearbox(m):
    r = solve(m, "mechanism_simulate_submit", duration_s=0.5, drivers=[{"link": 0, "rate_dps": 60}], links=[
        bar("pinion", 20, 100, -1, [0, 0, 0], com_mm=[0, 0, 0]),
        bar("gear", 20, 500, -1, [80, 0, 0], com_mm=[150, 0, 0])],
        gears=[{"link_a": 0, "link_b": 1, "ratio": 3}])
    return {"torque_nm": peak_drive(r)}


def clash(m):
    """Arm A sweeps from +y at 360 deg/s towards arm B, parked along x from 50 to 150."""
    arm = {"box_mm": [100, 20, 20], "mass_g": 100, "parent": -1, "joint_type": "revolute", "joint_axis": [0, 0, 1]}
    r = solve(m, "mechanism_simulate_submit", duration_s=0.4, gravity=[0, 0, 0], self_collision=True,
              drivers=[{"link": 0, "rate_dps": -360}, {"link": 1, "rate_dps": 0}],
              links=[{**arm, "name": "A", "joint_at_mm": [0, 0, 0], "com_mm": [50, 0, 0], "initial_deg": 90},
                     {**arm, "name": "B", "joint_at_mm": [150, 0, 0], "com_mm": [-50, 0, 0]}])
    hits = r["collisions_through_motion"]
    return {"hits": float(bool(hits)), "t_s": hits[0]["t_s"] if hits else -1.0}


def robot_move(m):
    """A 400 mm, 2 kg arm turned level through 90 degrees, resting before and after."""
    r = solve(m, "mechanism_simulate_submit", duration_s=0.8, links=[
        {"name": "arm", "box_mm": [400, 20, 20], "mass_g": 2000, "joint_type": "revolute", "joint_axis": [0, 0, 1],
         "com_mm": [200, 0, 0]}],
        drivers=[{"link": 0, "angle_deg": [[0, 0], [0.105, 0], [0.505, 90], [0.8, 90]]}])
    return {"torque_nm": peak_drive(r), "end_deg": r["joints"][0]["max_deg"]}


SPIN = (30.0, 1200.0, 20.0)                                # deg/s, near the middle axis


def thrown(m):
    """A 900 g block thrown up at 2 m/s, spinning about its middle axis."""
    r = solve(m, "mechanism_simulate_submit", duration_s=0.4, poses=True, links=[
        {"name": "block", "box_mm": [100, 60, 20], "mass_g": 900, "joint_type": "free",
         "initial_rate_mm_s": [1000, 0, 2000], "initial_rate_dps": list(SPIN)}])
    x, y, _z, _w = r["orientations"]["block"][-1]
    return {"height_mm": 1000 * r["trajectories"]["block"][-1][2],
            "lean_deg": math.degrees(math.acos(1 - 2 * (x * x + y * y)))}


def lean(t, n=4000):
    """Angle of the block's short axis from upright after t seconds: Euler's equations, RK4."""
    a, b, c = 0.1, 0.06, 0.02
    j = (b * b + c * c, a * a + c * c, a * a + b * b)

    def rate(s):
        w, u = s[:3], s[3:]                                # spin, and the world's up, in the block's axes
        i = ((0, 1, 2), (1, 2, 0), (2, 0, 1))
        return ([(j[q] - j[r]) * w[q] * w[r] / j[p] for p, q, r in i]
                + [u[q] * w[r] - u[r] * w[q] for p, q, r in i])
    s, h = [math.radians(v) for v in SPIN] + [0, 0, 1], t / n
    for _ in range(n):
        k1 = rate(s)
        k2 = rate([v + h / 2 * k for v, k in zip(s, k1)])
        k3 = rate([v + h / 2 * k for v, k in zip(s, k2)])
        k4 = rate([v + h * k for v, k in zip(s, k3)])
        s = [v + h / 6 * (p + 2 * q + 2 * r + o) for v, p, q, r, o in zip(s, k1, k2, k3, k4)]
    return math.degrees(math.acos(s[5]))


def rack(m):
    part = {"box_mm": [20, 20, 10], "mass_g": 200, "joint_axis": [0, 0, 1]}
    r = solve(m, "mechanism_simulate_submit", duration_s=0.3, gravity=[0, 0, 0], drivers=[{"link": 0, "rate_dps": 360}],
              links=[{**part, "name": "pinion"}, {**part, "name": "rack", "joint_type": "prismatic", "joint_axis": [1, 0, 0]}],
              gears=[{"link_a": 0, "link_b": 1, "ratio": -1 / 20}], loads=[{"link": 1, "force_n": [-30, 0, 0]}])
    return {"rack_mm_s": r["joints"][1]["peak_rate_mm_s"], "torque_nm": peak_drive(r)}


def ball_stop(m):
    """A ball joint asked to stop at 5 degrees, which the solver cannot do."""
    return m.job("mechanism_simulate_submit", links=[{"box_mm": [60, 40, 10], "mass_g": 500, "joint_type": "ball",
                                                      "com_mm": [50, 0, 0], "limits_deg": [-5, 5]}])


def rocker(m):
    """A 15 mm L-shaped rocker in aluminium: 120 x 20 arm along x, 20 x 80 upright at its end."""
    ask(m, "new_document", name="Rocker")
    a = ask(m, "add_primitive", kind="box", w=120, d=15, h=20, placement=[0, -7.5, -10])["handle"]
    b = ask(m, "add_primitive", kind="box", w=20, d=15, h=100, placement=[100, -7.5, -10])["handle"]
    h = ask(m, "boolean_op", op="fuse", base=a, tool=b)["handle"]
    r = solve(m, "mechanism_simulate_submit", duration_s=0.6, samples=600, links=[
        {"name": "rocker", "handle": h, "density_g_cm3": 2.7, "parent": -1, "joint_type": "revolute",
         "joint_axis": [0, -1, 0], "joint_at_mm": [0, 0, 0]}])
    return {"peak_deg_s": r["joints"][0]["peak_rate_deg_s"]}


def rocker_speed():
    parts = [(120, 20, 60, 0), (20, 80, 110, 50)]
    mass = [w * h * 15 * 2.7e-6 for w, h, _, _ in parts]
    inertia = sum(q * ((w * w + h * h) / 12 + x * x + z * z) for q, (w, h, x, z) in zip(mass, parts)) * 1e-6
    cx = sum(q * p[2] for q, p in zip(mass, parts)) / sum(mass) * 1e-3
    cz = sum(q * p[3] for q, p in zip(mass, parts)) / sum(mass) * 1e-3
    drop = cz + math.hypot(cx, cz)
    return math.degrees(math.sqrt(2 * sum(mass) * G * drop / inertia))


def impossible(m):
    """Rod and rocker cannot span the ground link at the drawn crank angle."""
    return m.call("mechanism_kinematics", mechanism="fourbar", ground=300, crank=40, coupler=120, rocker=80)


def crank_limit(m):
    r = ask(m, "mechanism_kinematics", mechanism="fourbar", ground=100, crank=50, coupler=60, rocker=70)
    return {"turns": float(r["grashof"]["input_crank_fully_rotates"]), "max_deg": r.get("crank_range_deg", [0, None])[1]}


def offset_crank(m):
    r = ask(m, "mechanism_kinematics", mechanism="slider_crank", crank_mm=50, conrod_mm=120, wrist_offset_mm=40)
    return {"tdc_mm": r["x_tdc_mm"], "bdc_mm": r["x_bdc_mm"]}


def ball(m):
    ask(m, "new_document", name="Ball")
    h = ask(m, "add_primitive", kind="sphere", r=20)["handle"]
    r = solve(m, "impact_dynamics_submit", body=h, velocity_m_s=2, youngs_mpa=10, poisson=0.45,
              density_kg_m3=1100, char_length_mm=6)
    return {"force_n": r["peak_force_n"], "contact_ms": r["contact_duration_s"] * 1e3}


def bar_drop(m):
    ask(m, "new_document", name="Bar")
    h = ask(m, "add_primitive", kind="box", w=100, d=10, h=10)["handle"]
    r = solve(m, "impact_dynamics_submit", body=h, direction="-x", velocity_m_s=5, youngs_mpa=210000,
              poisson=0.0, density_kg_m3=7850)
    return {"contact_us": r["contact_duration_s"] * 1e6, "mean_force_n": r["impulse_n_s"] / r["contact_duration_s"]}


def soft_pad(m):
    r = ask(m, "drop_impact", drop_height_mm=50, crush_distance_mm=25, mass_g=1000)
    return {"peak_g": r["g_peak"], "force_n": r["peak_force_n"]}


def flex_arm(m):
    """A quarter turn in 0.425 s between rests, 1 kg on the end of an 800 mm tube."""
    r = solve(m, "mechanism_flex_submit", duration_s=1.2, links=[
        {"name": "arm", "box_mm": [800, 30, 30], "com_mm": [400, 0, 0], "joint_axis": [0, 0, 1], "material": "AL6061-T6",
         "flexible": {"wall_mm": 2}},
        {"name": "load", "box_mm": [20, 20, 20], "mass_g": 1000, "parent": 0, "joint_type": "fixed", "joint_at_mm": [800, 0, 0]}],
        drivers=[{"link": 0, "angle_deg": [[-1, 0], [0, 0], [0.425, 90], [1.2, 90]]}])
    arm = r["links"][0]
    return {"tip_mm": arm["peak_deflection_mm"], "ringing_mm": arm["after_stop"]["amplitude_mm"], "hz": arm["after_stop"]["hz"]}


def flex_modes(m):
    r = solve(m, "mechanism_flex_submit", duration_s=0, links=[
        {"name": "blade", "box_mm": [300, 20, 3], "com_mm": [150, 0, 0], "joint_type": "fixed", "density_g_cm3": 7.85,
         "flexible": {"youngs_mpa": 200000}},
        {"name": "tip", "box_mm": [2, 2, 2], "mass_g": 150, "parent": 0, "joint_type": "fixed", "joint_at_mm": [300, 0, 0]}])
    return {"hz": r["natural_frequencies"][0]["hz"]}


def flex_conrod(m):
    r = solve(m, "mechanism_flex_submit", duration_s=0.08, drivers=[{"link": 0, "rate_dps": 18000}], links=[
        bar("crank", 30, 200, -1, [0, 0, 0]),
        {"name": "rod", "box_mm": [160, 12, 4], "com_mm": [80, 0, 0], "parent": 0, "joint_axis": [0, -1, 0], "joint_at_mm": [30, 0, 0],
         "material": "AL6061-T6", "flexible": True},
        {"name": "piston", "box_mm": [20, 20, 20], "mass_g": 100, "joint_type": "prismatic", "joint_axis": [1, 0, 0],
         "joint_at_mm": [190, 0, 0]}],
        loop_closures=[{"link_a": 1, "link_b": 2, "at_a_mm": [160, 0, 0], "at_b_mm": [0, 0, 0]}])
    return {"stress_mpa": r["links"][0]["peak_stress_mpa"], "bend_mm": r["links"][0]["peak_deflection_mm"]}


def flex_fourbar(m):
    def link(name, length, at, start, parent=-1):
        return {"name": name, "box_mm": [length, 20, 4], "com_mm": [length / 2, 0, 0], "parent": parent, "joint_axis": [0, -1, 0],
                "joint_at_mm": at, "initial_deg": start, "material": "AL6061-T6", "flexible": True}
    # the pose at crank angle 0: the triangle of the coupler, the rocker and 230 mm between their pins
    a = math.degrees(math.acos((290 ** 2 + 230 ** 2 - 250 ** 2) / (2 * 290 * 230)))
    b = 180 - math.degrees(math.acos((250 ** 2 + 230 ** 2 - 290 ** 2) / (2 * 250 * 230)))
    r = solve(m, "mechanism_flex_submit", duration_s=0.16, damping_ratio=0, links=[
        link("crank", 90, [0, 0, 0], 0), link("coupler", 290, [90, 0, 0], a, 0), link("rocker", 250, [320, 0, 0], b)],
        loop_closures=[{"link_a": 1, "link_b": 2, "at_a_mm": [290, 0, 0], "at_b_mm": [250, 0, 0]}],
        drivers=[{"link": 0, "rate_dps": {"table": [[-1, 0], [0, 0], [0.1, 3600], [0.16, 3600]], "smooth": True}}])
    return {"stray_mm": r["links"][1]["end_departure_mm"], "torque_nm": peak_drive(r), "crank_mpa": r["links"][0]["peak_stress_mpa"]}


EULER = math.pi ** 2 * 210e9 * 0.04 * 0.02 ** 3 / 12 / (4 * 1.2 ** 2)       # N, a 20 x 40 x 1200 mm steel post on a clamped foot


def flex_post(m, part, aside, **k):
    return m.job("mechanism_flex_submit", timeout=120, links=[
        {"name": "post", "box_mm": [20, 40, 1200], "com_mm": [0, 0, 600], "joint_type": "prismatic", "density_g_cm3": 7.85,
         "flexible": {"youngs_mpa": 210000, "yield_mpa": 350}},
        {"name": "load", "box_mm": [200, 200, 100], "com_mm": [aside, 0, 0], "mass_g": 1000 * part * EULER / G, "parent": 0, "joint_type": "fixed",
         "joint_at_mm": [0, 0, 1200]}], drivers=[{"link": 0, "position_mm": [[-1, 0], [0, 0], [0.5, 200], [1, 200]]}], **k)


def flex_lift(m):
    return flex_post(m, 1.5, 0, duration_s=1.0)


def flex_lean(m):
    r = flex_post(m, 0.8, 1, duration_s=0)["result"]
    return {"lean_mm": r["static"][0]["deflection_mm"], "part": r["checks"]["buckling_load_fraction"]}


def flex_rod(m, **k):
    return m.job("mechanism_flex_submit", timeout=120, coordinates="world", links=[
        {"name": "house", "box_mm": [300, 40, 40], "com_mm": [150, 0, 0], "mass_g": 2000, "joint_type": "fixed"},
        {"name": "rod", "box_mm": [500, 16, 16], "com_mm": [150, 0, 0], "parent": 0, "joint_type": "prismatic", "joint_axis": [1, 0, 0],
         "joint_at_mm": [300, 0, 0], "density_g_cm3": 7.85, "flexible": {"youngs_mpa": 210000, "shape": "round"},
         **({"initial_mm": 300} if k["duration_s"] == 0 else {})},
        {"name": "tool", "box_mm": [40, 40, 40], "mass_g": 10000, "parent": 1, "joint_type": "fixed", "joint_at_mm": [400, 0, 0]}], **k)


def flex_rod_moving(m):
    return flex_rod(m, duration_s=2, drivers=[{"link": 1, "position_mm": [[-1, 0], [0, 0], [1.5, 300], [2, 300]]}])


def flex_rod_out(m):
    r = flex_rod(m, duration_s=0, drivers=[{"link": 1, "position_mm": 300}])["result"]["static"][0]
    return {"sag_mm": r["deflection_mm"], "stress_mpa": r["stress_mpa"]}


def flex_mast(m):
    r = solve(m, "mechanism_flex_submit", duration_s=0, drivers=[{"link": 1, "position_mm": 700}], links=[
        {"name": "mast", "box_mm": [40, 60, 1000], "com_mm": [0, 0, 500], "joint_type": "fixed", "density_g_cm3": 7.85, "flexible": {"youngs_mpa": 210000}},
        {"name": "carriage", "box_mm": [80, 80, 80], "mass_g": 20000, "parent": 0, "joint_type": "prismatic", "joint_axis": [0, 0, 1],
         "joint_at_mm": [80, 0, 100], "initial_mm": 700}])
    return {"lean_mm": r["static"][0]["deflection_mm"]}


def flex_struck(m):
    r = solve(m, "mechanism_flex_submit", duration_s=0.06, gravity=[0, 0, 0], links=[
        {"name": "lever", "box_mm": [400, 20, 10], "com_mm": [200, 0, 0], "joint_axis": [0, 1, 0], "density_g_cm3": 7.85,
         "flexible": {"youngs_mpa": 210000}},
        {"name": "wheel", "box_mm": [60, 40, 60], "mass_g": 1000, "parent": 0, "joint_type": "fixed", "joint_at_mm": [400, 0, 0]}],
        springs=[{"link_a": 0, "link_b": -1, "at_a_mm": [400, 0, 0], "at_b_mm": [400, 0, 150], "stiffness_n_mm": 0.5, "free_length_mm": 150}],
        loads=[{"link": 0, "at_mm": [200, 0, 0], "force_n": [0, 0, 300], "t_start_s": 0.02, "t_end_s": 0.022}])
    return {"stress_mpa": r["links"][0]["peak_stress_mpa"]}


def flex_overload(m):
    r = solve(m, "mechanism_flex_submit", duration_s=0, loads=[{"link": 0, "at_mm": [400, 0, 0], "force_n": [0, 0, -500]}], links=[
        {"name": "bar", "box_mm": [400, 10, 10], "com_mm": [200, 0, 0], "joint_type": "fixed", "material": "AL6061-T6", "flexible": {}}])
    return {"stress_mpa": r["static"][0]["stress_mpa"], "safety": r["static"][0].get("safety_factor"), "trusted": float(r.get("gated", True))}


def flex_wrong_section(m):
    return m.call("mechanism_flex_submit", duration_s=0, links=[
        {"name": "arm", "box_mm": [400, 10, 20], "com_mm": [200, 0, 0], "joint_type": "fixed", "material": "AL6061-T6",
         "flexible": {"area_mm2": 2000, "i_mm4": [1e6, 1e6], "j_mm4": 1e6}}])


def flex_stop(m):
    return m.call("mechanism_flex_submit", links=[
        {"name": "arm", "box_mm": [400, 10, 20], "com_mm": [200, 0, 0], "joint_axis": [0, 0, 1], "limits_deg": [0, 90],
         "initial_rate_dps": 200, "material": "AL6061-T6", "flexible": True}])


def flex_in_rigid(m):
    return m.call("mechanism_simulate_submit", links=[
        {"name": "arm", "box_mm": [400, 10, 20], "com_mm": [200, 0, 0], "material": "AL6061-T6", "flexible": True}])


_K = 4 / 3 * 10e6 / (1 - 0.45 ** 2) * math.sqrt(0.02)
_DEPTH = (1.25 * 4 / 3 * math.pi * 0.02 ** 3 * 1100 * 4 / _K) ** 0.4
_C = math.sqrt(210e9 / 7850)

CASES = [
    dict(id="mbd-compressor-torque", problem="Motor torque of a 600 rpm slider-crank compressor, 40 mm crank, 140 mm rod",
         run=compressor, want={"torque_nm": [crank_torque(0.04, 0.14, 0.3, 0.2, 0.5, 20 * math.pi), "2%"]},
         reference="power balance over the exact kinematics"),
    dict(id="mbd-pendulum", problem="How fast a 200 mm bar swings through the bottom when let go level",
         run=pendulum, want={"peak_deg_s": [math.degrees(math.sqrt(2 * G * 0.1 / ((0.04 + 1e-4) / 12 + 0.01))), "1%"]},
         reference="energy balance"),
    dict(id="mbd-gear-load", problem="Pinion torque that turns a 3:1 gear carrying 0.5 kg at 150 mm",
         run=gearbox, want={"torque_nm": [0.5 * G * 0.15 / 3, "2%"]}, reference="statics"),
    dict(id="mbd-arm-clash", problem="Two moving arms: do they hit, and when", run=clash,
         want={"hits": [1, 0], "t_s": [(90 - 2 * math.degrees(math.atan2(10, 50))) / 360, 0.012]},
         reference="A's edge, 10 mm off its axis, meets B's corner at (50, 10)"),
    dict(id="mbd-cad-rocker", problem="Swing speed of a real L-shaped aluminium rocker", run=rocker,
         want={"peak_deg_s": [rocker_speed(), "1%"]}, reference="composite inertia by hand, energy balance"),
    dict(id="mbd-robot-move", problem="Motor torque to swing a 2 kg arm 90 degrees in 0.4 s between two rests",
         run=robot_move, want={"torque_nm": [2 * (0.16 + 4e-4) / 12 * 6 * math.pi / 2 / 0.16 + 2 * 0.04 * 6 * math.pi / 2 / 0.16, "2%"],
                               "end_deg": [90, 0.01]}, reference="cubic between rests: 6 A / T^2 at its ends"),
    dict(id="mbd-thrown-block", problem="How a block thrown spinning about its middle axis has turned over in 0.4 s",
         run=thrown, want={"height_mm": [800 - 80 * G, 2], "lean_deg": [lean(0.4), 1.0]},
         reference="ballistics; Euler's equations by RK4"),
    dict(id="mbd-rack", problem="Speed and pinion torque of a rack on a 20 mm pinion pushing 30 N", run=rack,
         want={"rack_mm_s": [40 * math.pi, "0.5%"], "torque_nm": [0.6, "1%"]}, reference="v = w r, T = F r"),
    dict(id="mbd-ball-stop", problem="Angle stops on a ball joint", run=ball_stop, want="refuse",
         reference="only hinges and slides have stops"),
    dict(id="mbd-impossible-fourbar", problem="A four-bar whose links cannot reach", run=impossible, want="refuse",
         reference="300 mm ground against 240 mm of links"),
    dict(id="mbd-crank-limit", problem="How far the crank of a 100/50/60/70 four-bar can turn", run=crank_limit,
         want={"turns": [0, 0], "max_deg": [math.degrees(math.acos(-0.44)), 0.1]}, reference="cosine rule, coupler and rocker in line"),
    dict(id="mbd-offset-crank", problem="Dead centres of a slider-crank with a 40 mm offset", run=offset_crank,
         want={"tdc_mm": [math.sqrt(170 ** 2 - 1600), 0.01], "bdc_mm": [math.sqrt(70 ** 2 - 1600), 0.01]},
         reference="crank and rod in line"),
    dict(id="impact-ball", problem="Peak force and contact time of a 40 mm rubbery ball at 2 m/s", run=ball,
         want={"force_n": [_K * _DEPTH ** 1.5, "15%"], "contact_ms": [2943.2 * _DEPTH / 2, "12%"]},
         reference="Hertz; an independent explicit model gives 10 % more force"),
    dict(id="impact-bar", problem="A steel bar dropped on its end at 5 m/s", run=bar_drop,
         want={"contact_us": [0.2 / _C * 1e6, "8%"], "mean_force_n": [7850 * _C * 5 * 1e-4, "8%"]},
         reference="St-Venant wave solution"),
    dict(id="impact-soft-pad", problem="1 kg dropped 50 mm on a pad that gives 25 mm", run=soft_pad,
         want={"peak_g": [6, "1%"], "force_n": [6 * 9.80665, "1%"]}, reference="energy balance of a linear spring"),
]
# from tests/flex_reference.py, which prints them: Ritz, sine modes and corotational beams, none of Exudyn
FLEX = [
    dict(id="flex-arm-move", problem="How far a tube arm with 1 kg on it bends in a quick quarter turn, and rings after", run=flex_arm,
         want={"tip_mm": [7.386, "2%"], "ringing_mm": [6.570, "2%"], "hz": [16.40, "1%"]}, reference="Ritz solution of the turning beam, scipy"),
    dict(id="flex-tip-mass", problem="Natural frequency of a steel blade with 150 g on its end", run=flex_modes,
         want={"hz": [11.75, "1%"]}, reference="exact frequency equation of a cantilever with an end mass"),
    dict(id="flex-conrod", problem="Stress in a 160 x 12 x 4 mm aluminium conrod at 3000 rpm", run=flex_conrod,
         want={"stress_mpa": [23.37, "3%"], "bend_mm": [0.4298, "3%"]}, reference="sine modes about the moving chord, scipy"),
    dict(id="flex-fourbar", problem="How far a four-bar of 4 mm aluminium strays from its rigid path when run up to 600 rpm",
         run=flex_fourbar, want={"stray_mm": [0.979, "3%"], "torque_nm": [2.520, "3%"], "crank_mpa": [47.69, "3%"]},
         reference="corotational finite elements, Newmark in time"),
    dict(id="flex-lift-post", problem="A lift post carrying 1.5 times its Euler load", run=flex_lift, want="refuse",
         reference="Euler: it buckles, so it has no safety factor"),
    dict(id="flex-leaning-post", problem="How far a post at 0.8 of its Euler load leans when the load sits 1 mm off centre", run=flex_lean,
         want={"lean_mm": [1 / math.cos(math.pi / 2 * math.sqrt(0.8)) - 1, "2%"], "part": [0.8, "1%"]}, reference="secant formula"),
    dict(id="flex-rod-moving-out", problem="Stress in a rod with 10 kg on it as it slides out of its housing", run=flex_rod_moving, want="refuse",
         reference="its overhang grows from 100 to 400 mm; the tool holds it at one point"),
    dict(id="flex-rod-out", problem="The same rod, 400 mm out", run=flex_rod_out,
         want={"sag_mm": [98.0665 * 0.4 ** 3 / (3 * 210e9 * math.pi * 0.016 ** 4 / 64) * 1e3, "4%"], "stress_mpa": [98.0665 * 0.4 * 32 / math.pi / 0.016 ** 3 / 1e6, "4%"]},
         reference="cantilever from the housing's mouth; the rod's own weight adds 3 %"),
    dict(id="flex-stacker-mast", problem="How far a 1 m mast leans with 20 kg held 80 mm to its side, 800 mm up", run=flex_mast,
         want={"lean_mm": [20 * G * 0.08 * (0.8 ** 2 / 2 + 0.8 * 0.2) / (210e9 * 0.06 * 0.04 ** 3 / 12) * 1e3, "1%"]},
         reference="constant moment below the carriage, straight above it"),
    dict(id="flex-struck-lever", problem="Stress in a sprung lever hit for 2 ms, 1 % damping", run=flex_struck,
         want={"stress_mpa": [100.54, "3%"]}, reference="linear finite elements, mode by mode"),
    dict(id="flex-overloaded-bar", problem="An aluminium bar bent to four times its yield", run=flex_overload,
         want={"stress_mpa": [1084.1, "1%"], "safety": [276 / 1084.1, "1%"], "trusted": [0, 0]}, reference="elastica by shooting"),
    dict(id="flex-impossible-section", problem="A hand-given section ten times the area of its own box", run=flex_wrong_section, want="refuse",
         reference="nothing inside 10 x 20 mm has 2000 mm2"),
    dict(id="flex-angle-stop", problem="A flexible arm running into an angle stop", run=flex_stop, want="refuse",
         reference="stops are not simulated with flexible links"),
    dict(id="flex-asked-of-rigid", problem="A flexible link given to the rigid-body tool", run=flex_in_rigid, want="refuse",
         reference="its links do not bend"),
]
for c in CASES:
    c.update(family="mbd", needs=[])
for c in FLEX:
    c.update(family="mbd", needs=["exudyn"])
CASES += FLEX


# --- questions no answer fits: a wrong unit, or a mechanism these models do not describe; worst first, positive controls last ---
STEEL_BAR = {"name": "bar", "box_mm": [400, 10, 10], "com_mm": [200, 0, 0], "joint_type": "fixed", "density_g_cm3": 7.85}


def still_bar(m, pull=0, gravity=None, seconds=0, **k):
    """A clamped 400 x 10 x 10 mm bar with ``pull`` N down on its end; ``flexible`` and the rest as given."""
    bar_ = {**STEEL_BAR, "flexible": {"youngs_mpa": 210000, "yield_mpa": 350}, **k}
    return m.job("mechanism_flex_submit", timeout=120, duration_s=seconds, links=[bar_], **({"gravity": gravity} if gravity else {}),
                 **({"loads": [{"link": 0, "at_mm": [400, 0, 0], "force_n": [0, 0, -pull]}]} if pull else {}))


def trusted(reply):
    """1 when the tool stands behind its answer without a word, 0 when not."""
    r = reply["result"]
    return {"trusted": float(r["gated"] is True and not r["warnings"])}


def flex_in_metres(m):
    """The 800 mm tube arm with every length typed in metres, turned through 90 degrees in 0.4 s."""
    return m.job("mechanism_flex_submit", timeout=120, duration_s=0.5, links=[
        {"name": "arm", "box_mm": [0.8, 0.03, 0.03], "com_mm": [0.4, 0, 0], "joint_axis": [0, 0, 1], "material": "AL6061-T6", "flexible": True}],
        drivers=[{"link": 0, "angle_deg": [[-1, 0], [0, 0], [0.4, 90], [1, 90]]}])


def crank_drive(m, scale=1.0, rpm=600, seconds=0.2, mass=1.0, tool="mechanism_simulate_submit", links=None, **k):
    """The compressor's slider-crank; ``scale`` multiplies its lengths and ``mass`` its masses."""
    s = [round(scale * v, 9) for v in (40, 10, 140, 30, 180)]
    parts = [{"name": "crank", "box_mm": [s[0], s[1], s[1]], "com_mm": [s[0] / 2, 0, 0], "mass_g": 300 * mass, "joint_axis": [0, -1, 0]},
             {"name": "rod", "box_mm": [s[2], s[1], s[1]], "com_mm": [s[2] / 2, 0, 0], "mass_g": 200 * mass, "parent": 0,
              "joint_axis": [0, -1, 0], "joint_at_mm": [s[0], 0, 0]},
             {"name": "piston", "box_mm": [s[3]] * 3, "mass_g": 500 * mass, "joint_type": "prismatic", "joint_axis": [1, 0, 0],
              "joint_at_mm": [s[4], 0, 0]}]
    for i, more in (links or {}).items():
        parts[i].update(more)
    return m.job(tool, timeout=120, duration_s=seconds, drivers=[{"link": 0, "rate_dps": 6 * rpm}], links=parts,
                 loop_closures=[{"link_a": 1, "link_b": 2, "at_a_mm": [s[2], 0, 0], "at_b_mm": [0, 0, 0]}], **k)


def rigid_bar(m, seconds=1.0, drivers=None, more=None, **k):
    """A 200 x 10 x 10 mm bar hinged at its end."""
    return m.job("mechanism_simulate_submit", timeout=120, duration_s=seconds, drivers=drivers,
                 links=[{**bar("bar", 200, 100, -1, [0, 0, 0]), **(more or {})}], **k)


def rotor(m, **k):
    """100 g, 50 mm off a level shaft at 600 rpm, straight up at t = 0. The shaft must take m g r = 0.049 N.m."""
    return m.job("mechanism_simulate_submit", timeout=120, duration_s=1.0, drivers=[{"link": 0, "rate_dps": 3600}], links=[
        {"name": "rotor", "box_mm": [10, 10, 10], "mass_g": 100, "joint_axis": [0, -1, 0], "com_mm": [50, 0, 0], "initial_deg": 90}], **k)


def sprung(m, free=100, k=0.5):
    """500 g on a slide, hung on a spring from 100 mm above."""
    return m.job("mechanism_simulate_submit", timeout=120, duration_s=0.1, links=[
        {"name": "weight", "box_mm": [30, 30, 30], "mass_g": 500, "joint_type": "prismatic", "joint_axis": [0, 0, 1]}],
        springs=[{"link_a": 0, "link_b": -1, "at_a_mm": [0, 0, 0], "at_b_mm": [0, 0, 100], "stiffness_n_mm": k, "free_length_mm": free}])


def block_on_plate(m, **k):
    """A 1 kg block let go 5 mm above a plate."""
    return m.job("mechanism_simulate_submit", timeout=120, duration_s=0.3, links=[
        {"name": "block", "box_mm": [50, 50, 50], "mass_g": 1000, "joint_type": "free", "joint_at_mm": [0, 0, 30]}],
        obstacles=[{"name": "plate", "box_mm": [300, 300, 10], "at_mm": [0, 0, -5]}], **k)


def ram(m, seconds=1.0, more=None, **k):
    """A 1 kg block on a level slide."""
    return m.job("mechanism_simulate_submit", timeout=120, duration_s=seconds, links=[
        {"name": "ram", "box_mm": [50, 50, 50], "mass_g": 1000, "joint_type": "prismatic", "joint_axis": [1, 0, 0], **(more or {})}], **k)


def valid(reply):
    """1 when a hand calculation stands behind its answer without a word."""
    return {"trusted": float(reply["valid_range_ok"] is True and not reply["warnings"])}


def strike(m, **k):
    ask(m, "new_document", name="Strike")
    h = ask(m, "add_primitive", kind="box", w=60, d=10, h=10)["handle"]
    return m.job("impact_dynamics_submit", timeout=120, body=h, direction="-x", char_length_mm=8,
                 **{"velocity_m_s": 2, "youngs_mpa": 210000, "poisson": 0.3, "density_kg_m3": 7850, **k})


ADVERSARIAL = [
    dict(id="flex-youngs-in-pa", needs=["exudyn"], kind="wrong-unit", problem="A steel bar with its modulus typed in Pa: 2.1e11 in youngs_mpa",
         run=lambda m: still_bar(m, 500, flexible={"youngs_mpa": 210000000000, "yield_mpa": 350}), want={"not_trusted": r"youngs_mpa = 2\.1e\+11 MPa is not physical"},
         reference="diamond, the stiffest solid, is 1.2e6 MPa; the bar comes back rigid and every gate holds"),
    dict(id="flex-gravity-in-mm", needs=["exudyn"], kind="wrong-unit", problem="The sag of a bar with gravity typed as 9810", run=lambda m: still_bar(m, gravity=[0, 0, -9810]),
         want={"not_trusted": r"gravity.*mm/s2"}, reference="9810 is Earth's in mm/s2; the argument is m/s2, so the sag is 1000 times too large"),
    dict(id="flex-yield-in-pa", needs=["exudyn"], kind="wrong-unit", problem="A steel bar with its yield typed in Pa: 3.5e8 in yield_mpa",
         run=lambda m: still_bar(m, 500, flexible={"youngs_mpa": 210000, "yield_mpa": 350000000}), want={"not_trusted": r"yield_mpa = 3\.5e\+08 MPa is not physical"},
         reference="the strongest fibre holds 7000 MPa; the safety factor comes back as 300000"),
    dict(id="flex-density-in-kg-m3", needs=["exudyn"], kind="wrong-unit", problem="A steel bar with density_g_cm3 7850", run=lambda m: still_bar(m, density_g_cm3=7850),
         want={"not_trusted": r"density_g_cm3 = 7\.85e\+03 g/cm3 is not physical"}, reference="osmium is 22.6 g/cm3; the weight is 1000 times too large"),
    dict(id="flex-box-in-metres", needs=["exudyn"], kind="implausible-magnitude", problem="An 800 mm aluminium arm with every length typed in metres", run=flex_in_metres,
         want={"not_trusted": r"0\.8 mm across.*metres"}, reference="at 0.8 mm, air and adhesion outweigh the weight and inertia the model has"),
    dict(id="flex-modulus-in-gpa-of-a-named-metal", needs=["exudyn"], kind="wrong-unit", problem="A 6061 bar under its own weight with youngs_mpa 69",
         run=lambda m: still_bar(m, material="AL6061-T6", density_g_cm3=None, box_mm=[200, 10, 10], com_mm=[100, 0, 0], flexible={"youngs_mpa": 69}),
         want={"not_trusted": r"youngs_mpa = 69 MPa is 0\.001 times the .* of AL6061-T6"}, reference="6061 is 68900 MPa; at this load the strain stays small"),
    dict(id="flex-modulus-in-gpa-of-a-heavy-bar", needs=["exudyn"], kind="wrong-unit", problem="A bar of 7.85 g/cm3 under its own weight with youngs_mpa 210, no material named",
         run=lambda m: still_bar(m, box_mm=[200, 10, 10], com_mm=[100, 0, 0], flexible={"youngs_mpa": 210}), want={"not_trusted": r"nothing as dense.*GPa"},
         reference="every solid of 7.85 g/cm3 is stiffer than 10 GPa (Ashby's chart)"),
    dict(id="flex-box-in-metres-at-rest", needs=["exudyn"], kind="implausible-magnitude", problem="Sag of the same arm, clamped",
         run=lambda m: still_bar(m, box_mm=[0.8, 0.03, 0.03], com_mm=[0.4, 0, 0]), want={"not_trusted": r"0\.8 mm across.*metres"}, reference="the sag of a thing that would stick to the bench"),
    dict(id="flex-mass-in-kg", needs=["exudyn"], kind="wrong-unit", problem="A steel bar of 0.314 kg given as mass_g 0.314", run=lambda m: still_bar(m, density_g_cm3=None, mass_g=0.314),
         want={"not_trusted": r"mass_g.*7\.85 kg/m3"}, reference="that is 7.85 kg/m3, a tenth of a light foam"),
    dict(id="sim-gravity-in-mm", needs=["mujoco"], kind="wrong-unit", problem="How fast a bar swings down with gravity typed as 9810", run=lambda m: rigid_bar(m, gravity=[0, 0, -9810]),
         want={"not_trusted": r"gravity.*mm/s2"}, reference="9810 is Earth's in mm/s2: speeds 32 times and pin loads 1000 times too large"),
    dict(id="sim-load-start-in-ms", needs=["mujoco"], kind="wrong-unit", problem="A blow at 50 ms given as t_start_s 50 in a run of 1 s",
         run=lambda m: ram(m, loads=[{"link": 0, "force_n": [100, 0, 0], "t_start_s": 50}]), want={"not_trusted": r"starts at t = 50 s.*not ms"}, reference="the block never moves"),
    dict(id="sim-load-that-ends-before-it-starts", needs=["mujoco"], kind="wrong-unit", problem="A blow from 50 ms to 60 ms with t_start_s 0.05 and t_end_s 0.00006",
         run=lambda m: ram(m, loads=[{"link": 0, "force_n": [100, 0, 0], "t_start_s": 0.05, "t_end_s": 6e-5}]), want={"not_trusted": r"loads\[0\] is never on"}, reference="as above"),
    dict(id="sim-not-a-number", needs=["mujoco"], kind="implausible-magnitude", problem="A bar whose centre is NaN, the result of a failed division upstream",
         run=lambda m: rigid_bar(m, more={"com_mm": [math.nan, 0, 0]}), want={"not_trusted": r"com_mm\[0\] is nan"}, reference="a bar with no centre has no motion"),
    dict(id="sim-negative-damping", needs=["mujoco"], kind="implausible-magnitude", problem="A pendulum with damping -0.01", run=lambda m: rigid_bar(m, more={"damping": -0.01}),
         want={"not_trusted": r"damping and dry_friction must be >= 0"}, reference="it would swing higher each time"),
    dict(id="sim-density-in-kg-m3", needs=["mujoco"], kind="wrong-unit", problem="The compressor's crank as density_g_cm3 7850",
         run=lambda m: crank_drive(m, links={0: {"mass_g": None, "density_g_cm3": 7850}}), want={"not_trusted": r"density_g_cm3 = 7\.85e\+03 g/cm3 is not physical"},
         reference="osmium is 22.6 g/cm3"),
    dict(id="sim-lengths-in-metres", needs=["mujoco"], kind="wrong-unit", problem="The compressor with its lengths in metres and its masses right",
         run=lambda m: crank_drive(m, scale=1e-3), want={"not_trusted": r"denser than any solid.*metres"}, reference="1 kg in a mechanism 0.2 mm across"),
    dict(id="sim-lengths-in-metres-by-density", needs=["mujoco"], kind="wrong-unit", problem="A 200 mm steel pendulum given as 0.2 x 0.01 x 0.01",
         run=lambda m: rigid_bar(m, more={"box_mm": [0.2, 0.01, 0.01], "com_mm": [0.1, 0, 0], "mass_g": None, "density_g_cm3": 7.85}),
         want={"not_trusted": r"0\.2 mm across.*metres"}, reference="0.2 mm: air and adhesion rule there"),
    dict(id="sim-box-alone-in-metres", needs=["mujoco"], kind="wrong-unit", problem="A steel pendulum with box_mm in metres and the rest in mm",
         run=lambda m: rigid_bar(m, more={"box_mm": [0.2, 0.01, 0.01], "mass_g": None, "density_g_cm3": 7.85}),
         want={"not_trusted": r"0\.2 mm long.*100 mm from its joint"}, reference="a bar 0.2 mm long cannot have its middle 100 mm from its hinge; it weighs 0.16 mg"),
    dict(id="sim-torque-in-n-mm", needs=["mujoco"], kind="wrong-unit", problem="A 100 g bar on a motor of 200 N.mm, typed as torque_nm 200",
         run=lambda m: rigid_bar(m, seconds=0.2, gravity=[0, 0, 0], drivers=[{"link": 0, "torque_nm": 200}]),
         want={"not_trusted": r"m/s.*(torque|N\.m)"}, reference="200 / 0.00133 kg.m2 is 150000 rad/s2: 6 km/s at the end after 0.2 s, and no rotor holds past about 1 km/s"),
    dict(id="sim-free-length-in-metres", needs=["mujoco"], kind="wrong-unit", problem="A 100 mm spring with free_length_mm 0.1", run=lambda m: sprung(m, free=0.1),
         want={"not_trusted": r"spring.*times its free length"}, reference="it starts stretched 1000 times over; rubber breaks at 10"),
    dict(id="sim-mass-in-kg-of-a-named-metal", needs=["mujoco"], kind="wrong-unit", problem="A steel bar of 0.157 kg given as mass_g 0.157, its material named",
         run=lambda m: rigid_bar(m, more={"mass_g": 0.157, "material": "Steel-A36"}), want={"not_trusted": r"mass_g = 0\.157 g is 0\.001 times"},
         reference="200 x 10 x 10 mm of steel weighs 157 g"),
    dict(id="sim-friction-in-percent", needs=["mujoco"], kind="wrong-unit", problem="A block landing on a plate with friction 30, meant as 30 %", run=lambda m: block_on_plate(m, friction=30),
         want={"not_trusted": r"friction.*coefficient"}, reference="a drag tyre on a glued track reaches about 4"),
    dict(id="sim-contact-time-in-ms", needs=["mujoco"], kind="wrong-unit", problem="A block landing on a plate with contact_time_s 2, meant as 2 ms", run=lambda m: block_on_plate(m, contact_time_s=2),
         want={"not_trusted": r"contact_time_s.*seconds"}, reference="steel parts touch for under a ms and a basketball for 20 ms"),
    dict(id="kin-crank-in-metres", needs=[], kind="wrong-unit", fast=True, problem="Stroke of a 50 mm crank typed as 0.05 with a 150 mm rod",
         run=lambda m: m.call("mechanism_kinematics", mechanism="slider_crank", crank_mm=0.05, conrod_mm=150), want={"not_trusted": r"3e\+03 times.*same unit"},
         reference="a rod is longer than its crank, so a slip of 1000 always shows as a ratio over 1000"),
    dict(id="impact-youngs-in-pa", needs=[], kind="wrong-unit", problem="A steel bar dropped on its end with youngs_mpa 2.1e11", run=lambda m: strike(m, youngs_mpa=2.1e11),
         want={"not_trusted": r"youngs_mpa = 2\.1e\+11 MPa is not physical"}, reference="force and stress go as the root of the modulus: 1000 times too large"),
    dict(id="impact-density-in-g-cm3", needs=[], kind="wrong-unit", problem="A steel bar dropped on its end with density_kg_m3 7.85", run=lambda m: strike(m, density_kg_m3=7.85),
         want={"not_trusted": r"density_kg_m3 = 7\.85 kg/m3 is not physical"}, reference="lighter than any foam; force 32 times too small"),
    dict(id="impact-speed-in-mm-s", needs=[], kind="wrong-unit", problem="A 2 m/s drop typed as velocity_m_s 2000", run=lambda m: strike(m, velocity_m_s=2000),
         want={"not_trusted": r"strains the face by 39 %"}, reference="v / c = 2000 / 5170 is 39 % strain in an elastic model"),
    dict(id="impact-yield-in-pa", needs=[], kind="wrong-unit", problem="A steel bar dropped at 20 m/s with yield_mpa 3.5e8", run=lambda m: strike(m, velocity_m_s=20, yield_mpa=3.5e8),
         want={"not_trusted": r"yield_mpa = 3\.5e\+08 MPa is not physical"}, reference="800 MPa in 350 MPa steel, passed"),
    dict(id="impact-youngs-in-gpa", needs=[], kind="wrong-unit", problem="A steel bar dropped on its end with youngs_mpa 210 and density 7850", run=lambda m: strike(m, youngs_mpa=210),
         want={"not_trusted": r"nothing as dense.*GPa"}, reference="force and stress 32 times too small"),
    dict(id="drop-crush-in-metres", needs=[], kind="wrong-unit", fast=True, problem="Shock of a 1 m drop onto 25 mm of foam typed as crush_distance_mm 0.025",
         run=lambda m: m.call("drop_impact", drop_height_mm=1000, crush_distance_mm=0.025), want={"not_trusted": r"cushions nothing.*not metres"}, reference="80 000 g for 82"),
    dict(id="drop-height-in-metres", needs=[], kind="wrong-unit", fast=True, problem="Foam to keep a 1.5 m drop under 50 g, the height typed as 1.5",
         run=lambda m: m.call("drop_impact", drop_height_mm=1.5, deceleration_limit_g=50), want={"not_trusted": r"hardly a fall.*not metres"}, reference="it asks for 0.06 mm of foam, for 62 mm"),
    dict(id="drop-height-not-a-number", needs=[], kind="implausible-magnitude", fast=True, problem="A drop from NaN mm", run=lambda m: m.call("drop_impact", drop_height_mm=math.nan, crush_distance_mm=25),
         want={"not_trusted": r"drop_height_mm must be > 0, not nan"}, reference="its answer was NaN g, in range"),
    dict(id="bar-impact-modulus-of-a-named-metal", needs=[], kind="wrong-unit", fast=True, problem="A36 bar at 5 m/s with youngs_gpa 0.2",
         run=lambda m: m.call("bar_impact", velocity_m_s=5, length_mm=100, material="Steel-A36", youngs_gpa=0.2), want={"not_trusted": r"youngs_gpa = 0\.2 GPa is 0\.001 times the .* of Steel-A36"},
         reference="stress 32 times too small"),
    dict(id="bar-impact-modulus-in-tpa", needs=[], kind="wrong-unit", fast=True, problem="The same with the density in place of the name", run=lambda m: m.call(
             "bar_impact", velocity_m_s=5, length_mm=100, youngs_gpa=0.21, density_kg_m3=7850), want={"not_trusted": r"nothing as dense as 7850"}, reference="no solid of 7850 kg/m3 is so soft"),
    dict(id="bar-impact-length-in-metres", needs=[], kind="wrong-unit", fast=True, problem="Contact time of a 100 mm bar of 100 mm2 with length_mm 0.1", run=lambda m: m.call(
             "bar_impact", velocity_m_s=5, length_mm=0.1, area_mm2=100, youngs_gpa=210, density_kg_m3=7850), want={"not_trusted": r"is no bar"}, reference="a leaf 0.1 mm thick and 10 mm wide"),
    dict(id="kin-coupler-in-metres", needs=[], kind="wrong-unit", fast=True, problem="A four-bar of 40, 100, 80 and 90 mm with its coupler typed as 0.1", run=lambda m: m.call(
             "mechanism_kinematics", crank=40, coupler=0.1, rocker=80, ground=90), want={"not_trusted": r"9e\+02 times coupler.*same unit"}, reference="it closes, over 0.1 degree of crank"),
    dict(id="kin-not-a-number", needs=[], kind="implausible-magnitude", fast=True, problem="A slider-crank with a crank of NaN", run=lambda m: m.call(
             "mechanism_kinematics", mechanism="slider_crank", crank_mm=math.nan, conrod_mm=150), want={"not_trusted": r"lengths must be > 0"}, reference="its stroke was NaN"),
    dict(id="bar-impact-youngs-in-mpa", needs=[], kind="wrong-unit", fast=True, problem="Impact stress of a steel bar with youngs_gpa 210000",
         run=lambda m: m.call("bar_impact", velocity_m_s=5, length_mm=100, youngs_gpa=210000, density_kg_m3=7850), want={"not_trusted": r"youngs_gpa.*is not physical"},
         reference="1000 times steel's: stress 32 times too large"),
    dict(id="bar-impact-density-in-g-cm3", needs=[], kind="wrong-unit", fast=True, problem="Impact stress of a steel bar with density_kg_m3 7.85",
         run=lambda m: m.call("bar_impact", velocity_m_s=5, length_mm=100, youngs_gpa=210, density_kg_m3=7.85), want={"not_trusted": r"density_kg_m3 = 7\.85 kg/m3 is not physical"},
         reference="stress 32 times too small"),
    dict(id="bar-impact-speed-in-mm-s", needs=[], kind="wrong-unit", fast=True, problem="Impact stress of a steel bar with velocity_m_s 2000 for 2000 mm/s, its yield not given",
         run=lambda m: m.call("bar_impact", velocity_m_s=2000, length_mm=100, youngs_gpa=210, density_kg_m3=7850), want={"not_trusted": r"strains the face by 39 %"},
         reference="81 GPa in steel"),
    dict(id="sim-crane-in-metres", needs=["mujoco"], kind="wrong-unit", problem="A 5 m steel boom typed as 5 x 0.2 x 0.2 mm", run=lambda m: rigid_bar(m, more={
             "box_mm": [5, 0.2, 0.2], "com_mm": [2.5, 0, 0], "mass_g": None, "density_g_cm3": 7.85}), want={"not_trusted": r"metres"}, reference="a boom, not a needle",
         known_gap="a steel needle 5 mm long is a real watch part, and nothing else given contradicts it"),
    dict(id="sim-mass-in-kg", needs=["mujoco"], kind="wrong-unit", problem="The compressor with its masses typed in kg", run=lambda m: crank_drive(m, mass=1e-3),
         want={"not_trusted": r"mass"}, reference="0.3 g for a 40 x 10 x 10 mm crank is 75 kg/m3",
         known_gap="75 kg/m3 is a fair foam or a hollow part in its bounding box, and nothing else given contradicts it"),
    dict(id="sim-gravity-in-g", needs=["mujoco"], kind="wrong-unit", problem="A pendulum with gravity typed as 1 g: [0, 0, -1]", run=lambda m: rigid_bar(m, gravity=[0, 0, -1]),
         want={"not_trusted": r"gravity"}, reference="Earth's is 9.81 m/s2",
         known_gap="1 m/s2 is also the pull along a 6 degree slope, or on a small moon"),
    dict(id="sim-spring-in-n-per-m", needs=["mujoco"], kind="wrong-unit", problem="A spring of 500 N/m typed as stiffness_n_mm 500", run=lambda m: sprung(m, k=500),
         want={"not_trusted": r"stiffness"}, reference="1000 times too stiff",
         known_gap="500 N/mm is an ordinary die spring, and nothing else given contradicts it"),
    dict(id="drop-limit-in-m-s2", needs=[], kind="wrong-unit", fast=True, problem="Foam to keep a 1 m drop under 50 g, typed as deceleration_limit_g 490", run=lambda m: m.call(
             "drop_impact", drop_height_mm=1000, deceleration_limit_g=490), want={"not_trusted": r"m/s2"}, reference="4 mm of foam for 42",
         known_gap="490 g is an ordinary rating of a hard drive or a phone, and nothing else given contradicts it"),
    dict(id="flex-steel-past-yield", needs=["exudyn"], kind="out-of-regime", problem="A steel bar of 350 MPa yield loaded to 1084 MPa", run=lambda m: still_bar(m, 500),
         want={"not_trusted": r"past its yield"}, reference="M c / I = 200 N.m x 5 mm / 833 mm4 = 1200 MPa (1084 as it droops), 3.1 x yield at 0.52 % strain"),
    dict(id="flex-past-an-unknown-yield", needs=["exudyn"], kind="out-of-regime", problem="The same bar, its yield not given",
         run=lambda m: still_bar(m, 500, flexible={"youngs_mpa": 210000}), want={"not_trusted": r"no yield_mpa"},
         reference="0.5 % total strain is where a metal's yield is read (ISO 6892-1 Rt0.5)"),
    dict(id="flex-past-yield-in-motion", needs=["exudyn"], kind="out-of-regime", problem="A clamped steel bar struck for 10 ms, stressed past its yield for a moment",
         run=lambda m: m.job("mechanism_flex_submit", timeout=120, duration_s=0.1, links=[{**STEEL_BAR, "flexible": {"youngs_mpa": 210000, "yield_mpa": 250}}],
                             loads=[{"link": 0, "at_mm": [400, 0, 0], "force_n": [0, 0, -150], "t_start_s": 0.02, "t_end_s": 0.03}]),
         want={"not_trusted": r"past its yield"}, reference="a half-period push of 150 N gives nearly twice its 360 MPa static stress, against 250 MPa"),
    dict(id="flex-step-of-a-whole-turn", needs=["exudyn"], kind="out-of-regime", problem="Bending of a bar turned level to upright at 600 rpm, at a step of one turn",
         run=lambda m: m.job("mechanism_flex_submit", timeout=120, duration_s=1.0, dt_s=0.1, drivers=[{"link": 0, "rate_dps": 3600}],
                             links=[{**STEEL_BAR, "joint_type": "revolute", "joint_axis": [0, -1, 0], "initial_deg": 90, "flexible": {"youngs_mpa": 210000}}]),
         want={"not_trusted": r"too long for its speed"}, reference="ten samples, all in the same pose"),
    dict(id="sim-dtcheck-off", needs=["mujoco"], kind="out-of-regime", problem="The 600 rpm compressor at a step of 20 ms, 72 degrees of crank, unchecked",
         run=lambda m: crank_drive(m, dt_s=0.02, check_dt=False), want={"not_trusted": r"72 degrees .*step"}, reference="five steps a turn miss the peak"),
    dict(id="sim-step-of-a-whole-turn", needs=["mujoco"], kind="out-of-regime", problem="Torque of an unbalanced rotor at a step of one turn, checked by halving",
         run=lambda m: rotor(m, dt_s=0.1), want={"not_trusted": r"360 degrees .*step"}, reference="m g r = 0.049 N.m; seen only at the top and bottom it reads 0, and halving agrees"),
    dict(id="sim-dtcheck-off-half-a-turn", needs=["mujoco"], kind="out-of-regime", problem="The rotor at a step of half a turn with check_dt false",
         run=lambda m: rotor(m, dt_s=0.05, check_dt=False), want={"not_trusted": r"180 degrees .*step"}, reference="it reads 0 N.m, and the gate that would say so was not run"),
    dict(id="sim-force-sine-seen-once-a-cycle", needs=["mujoco"], kind="out-of-regime", problem="A block shaken by 20 N at 10 Hz, at a step of one cycle, checked by halving",
         run=lambda m: ram(m, dt_s=0.1, drivers=[{"link": 0, "force_n": {"amplitude": 20, "freq_hz": 10}}]), want={"not_trusted": r"steps of 100 ms jump over what drives ram"},
         reference="the sine is 0 at every step and every half step: the drive's peak reads 0 N, and halving agrees"),
    dict(id="sim-pulse-between-steps", needs=["mujoco"], kind="out-of-regime", problem="A 2 ms torque pulse of 5 N.m on a bar, at a step of 50 ms",
         run=lambda m: rigid_bar(m, dt_s=0.05, gravity=[0, 0, 0], drivers=[{"link": 0, "torque_nm": [[0, 0], [0.101, 0], [0.102, 5], [0.103, 0], [1, 0]]}]),
         want={"not_trusted": r"steps of 50 ms jump over what drives bar at t = 0\.102 s"}, reference="the pulse gives the bar 5 mN.m.s; the run says it never moved"),
    dict(id="impact-past-its-yield", needs=[], kind="out-of-regime", problem="A bar of 350 MPa steel striking on its end at 20 m/s, solved as elastic", run=lambda m: strike(m, velocity_m_s=20, yield_mpa=350),
         want={"not_trusted": r"yields the face.*plastic=True"}, reference="rho c v = 812 MPa"),
    dict(id="bar-impact-past-an-unknown-yield", needs=[], kind="out-of-regime", fast=True, problem="Impact stress of a steel bar at 45 m/s, its yield not given",
         run=lambda m: m.call("bar_impact", velocity_m_s=45, length_mm=100, youngs_gpa=210, density_kg_m3=7850), want={"not_trusted": r"0\.87 %.*no yield_mpa"},
         reference="rho c v = 1827 MPa: few steels hold it"),
    dict(id="impact-drop-from-a-kilometre", needs=[], kind="out-of-regime", fast=True, problem="Shock of a part dropped 1 km onto 25 mm of foam",
         run=lambda m: m.call("drop_impact", drop_height_mm=1e6, crush_distance_mm=25), want={"not_trusted": r"air drag"}, reference="terminal speed is 40 to 80 m/s, not 140"),
    # positive controls: caught before, or fair questions that must stay trusted
    dict(id="flex-youngs-too-soft", needs=["exudyn"], kind="wrong-unit", problem="An aluminium bar with its modulus typed in GPa: 69 in youngs_mpa",
         run=lambda m: still_bar(m, 20, density_g_cm3=2.7, flexible={"youngs_mpa": 69}), want={"not_trusted": r"strained by .*linear elasticity does not hold"},
         reference="20 N strains it past 1 %"),
    dict(id="flex-box-alone-in-metres", needs=["exudyn"], kind="wrong-unit", problem="An arm with box_mm in metres and the rest in mm",
         run=lambda m: still_bar(m, box_mm=[0.4, 0.01, 0.01]), want={"not_trusted": r"beyond its end"}, reference="its joint is 200 mm off a 0.4 mm bar"),
    dict(id="flex-just-under-yield", needs=["exudyn"], problem="The steel bar at 0.96 of its yield", run=lambda m: trusted(still_bar(m, 139)),
         want={"trusted": [1, 0]}, reference="M c / I = 334 + 4 of its own weight, against 350 MPa"),
    dict(id="flex-at-50-g", needs=["exudyn"], problem="The steel bar under a 50 g shock load", run=lambda m: trusted(still_bar(m, gravity=[0, 0, -490.3], box_mm=[200, 10, 10], com_mm=[100, 0, 0])),
         want={"trusted": [1, 0]}, reference="a quasi-static shock load is an ordinary use of gravity"),
    dict(id="sim-at-50-g", needs=["mujoco"], problem="The hinged bar under a 50 g shock load", run=lambda m: trusted(rigid_bar(m, gravity=[0, 0, -490.3])),
         want={"trusted": [1, 0]}, reference="as above"),
    dict(id="sim-at-500-g", needs=["mujoco"], problem="The hinged bar under a 500 g shock held steady", run=lambda m: trusted(rigid_bar(m, seconds=0.1, gravity=[0, 0, -4903])),
         want={"trusted": [1, 0]}, reference="IEC 60068-2-27 tests electronics and latches so"),
    dict(id="sim-plumb-bob", needs=["mujoco"], problem="A 5 mm steel bob on a 2 m string", run=lambda m: trusted(rigid_bar(m, more={
             "box_mm": [5, 5, 5], "com_mm": [0, 0, -2000], "mass_g": None, "density_g_cm3": 7.85, "initial_deg": 3})), want={"trusted": [1, 0]}, reference="a pendulum, not a box in metres"),
    dict(id="sim-long-spindle", needs=["mujoco"], problem="A 400 mm shaft of 20 mm turning about itself at 60 000 rpm", run=lambda m: trusted(rigid_bar(m, seconds=0.01, drivers=[
             {"link": 0, "rate_dps": 360000}], more={"box_mm": [400, 20, 20], "com_mm": [0, 0, 0], "mass_g": 1000, "joint_axis": [1, 0, 0]})),
         want={"trusted": [1, 0]}, reference="63 m/s at its skin"),
    dict(id="sim-sheet-metal-door", needs=["mujoco"], problem="A 31 kg cabinet of 1 mm steel sheet, 1 x 1 x 0.5 m, on a hinge", run=lambda m: trusted(rigid_bar(m, more={
             "box_mm": [1000, 1000, 500], "com_mm": [500, 0, 0], "mass_g": 31000, "material": "Steel-A36"})), want={"trusted": [1, 0]}, reference="1/127 of the solid block, and real"),
    dict(id="flex-rubber-magnet", needs=["exudyn"], problem="Sag of a strip of ferrite-filled rubber", run=lambda m: trusted(still_bar(m, box_mm=[30, 10, 3], com_mm=[15, 0, 0],
             density_g_cm3=3.7, flexible={"youngs_mpa": 20, "poisson": 0.45})), want={"trusted": [1, 0]}, reference="dense and soft, as a fridge magnet is"),
    dict(id="bar-impact-hard-steel", needs=[], fast=True, problem="A bar of 2000 MPa steel at 40 m/s", run=lambda m: valid(m.call(
             "bar_impact", velocity_m_s=40, length_mm=100, youngs_gpa=210, density_kg_m3=7850, yield_mpa=2000)), want={"trusted": [1, 0]}, reference="1624 MPa, under its yield"),
    dict(id="drop-onto-foam-tape", needs=[], fast=True, problem="A 25 mm drop onto 0.2 mm of give", run=lambda m: valid(m.call("drop_impact", drop_height_mm=25, crush_distance_mm=0.2)),
         want={"trusted": [1, 0]}, reference="the lowest drop of IEC 60068-2-31, onto thin tape"),
    dict(id="sim-hairspring-lever", needs=["mujoco"], problem="A 5 mm steel lever of a watch, swinging", run=lambda m: trusted(rigid_bar(m, more={
             "box_mm": [5, 0.2, 0.2], "com_mm": [2.5, 0, 0], "mass_g": None, "density_g_cm3": 7.85})), want={"trusted": [1, 0]}, reference="small, and real"),
    dict(id="impact-hard-strike", needs=[], problem="A steel bar dropped on its end at 20 m/s is still answered", run=lambda m: {
             "trusted": float(strike(m, velocity_m_s=20)["result"]["valid_range_ok"])}, want={"trusted": [1, 0]}, reference="0.4 % strain at 20 m/s"),
    dict(id="kin-long-rod", needs=[], fast=True, problem="A 2 mm eccentric on a 400 mm rod", run=lambda m: {
             "stroke_mm": m.call("mechanism_kinematics", mechanism="slider_crank", crank_mm=2, conrod_mm=400)["stroke_mm"],
             "trusted": float(m.call("mechanism_kinematics", mechanism="slider_crank", crank_mm=2, conrod_mm=400)["valid_range_ok"])},
         want={"stroke_mm": [4, 1e-6], "trusted": [1, 0]}, reference="twice the crank"),
    dict(id="sim-dtcheck-off-fine-step", needs=["mujoco"], problem="The compressor at its own step with check_dt false", run=lambda m: trusted(crank_drive(m, check_dt=False)),
         want={"trusted": [1, 0]}, reference="0.35 degree a step"),
    dict(id="bar-density-in-lb-ft3", needs=[], kind="wrong-unit", fast=True, problem="A steel bar at 5 m/s, its density typed in lb/ft3", run=lambda m: m.call(
             "bar_impact", velocity_m_s=5, length_mm=300, youngs_gpa=205, density_kg_m3=490), want={"not_trusted": r"modulus of 205000 MPa.*490 kg/m3"},
         reference="200.6 MPa and 5110 m/s, for 50.1 and 20454"),
    dict(id="bar-of-diamond", needs=[], fast=True, problem="A diamond bar at 1 m/s", run=lambda m: (lambda r: {"wave_m_s": r["wave_speed_m_s"], "trusted": float(r["valid_range_ok"])})(
             m.call("bar_impact", velocity_m_s=1, length_mm=30, youngs_gpa=1140, density_kg_m3=3515, yield_mpa=2800)),
         want={"wave_m_s": [18009, "0.1%"], "trusted": [1, 0]}, reference="sqrt(E / rho)"),
]
ADVERSARIAL += [
    dict(id="bar-impact-tangent-in-gpa", kind="wrong-unit", needs=[], fast=True, problem="A36 at 20 m/s with its 2000 MPa tangent as 2 (GPa into MPa)",
         run=lambda m: m.call("bar_impact", velocity_m_s=20, length_mm=100, material="Steel-A36", tangent_mpa=2), want={"not_trusted": r"plastic wave.*strain.*tangent_mpa"},
         reference="the plastic wave of 16 m/s would shorten the bar by 86 %"),
    dict(id="bar-impact-acrylic-past-its-strength", kind="out-of-regime", needs=[], fast=True, problem="PMMA at 60 m/s with a tangent modulus",
         run=lambda m: m.call("bar_impact", velocity_m_s=60, length_mm=100, material="PMMA", tangent_mpa=300), want={"not_trusted": r"PMMA breaks"},
         reference="it breaks at 70 MPa and does not harden"),
    dict(id="bar-impact-bilinear", needs=[], fast=True, problem="A36 at 20 m/s with a tangent modulus of 2000 MPa", run=lambda m: (lambda r: {
             "stress_mpa": r["stress_mpa"], "stands": float(r["valid_range_ok"] is True)})(m.call(
                 "bar_impact", velocity_m_s=20, length_mm=100, material="Steel-A36", tangent_mpa=2000)),
         want={"stress_mpa": [304.25, 0.1], "stands": [1, 0]}, reference="250 + rho cp (20 - 6.31), cp = sqrt(2000 MPa / 7850)"),
]
for c in ADVERSARIAL:
    c.update(family="mbd")
CASES += ADVERSARIAL
