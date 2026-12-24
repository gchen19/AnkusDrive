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
for c in CASES:
    c.update(family="mbd", needs=[])
