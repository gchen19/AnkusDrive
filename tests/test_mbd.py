"""Mechanism dynamics (ankusdrive_analysis/mbd_mujoco.py) against exact mechanics.

Needs the ``mujoco`` wheel (the ``mbd`` extra); without it only the checks of
the question (BY_HAND) run, or nothing without numpy, and
the degradation contract is covered by tests/test_solve_degradation.py. Only the test of the tool's arguments needs FreeCAD.

Every reference is computed here from the equations of motion, never from the engine:
a slider-crank's torque from the power balance of its exact kinematics, a pendulum's
period from the elliptic integral, a gear pair's from its reflected inertia.

Run:  .venv/bin/python3 tests/test_mbd.py
"""
import importlib.util
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

G = 9.81


def _has_mujoco():
    return importlib.util.find_spec("mujoco") is not None


def _mm():
    from ankusdrive.analysis import mbd_mujoco
    return mbd_mujoco


def rod(name, length, mass, parent, at, **k):
    """A uniform thin rod along x, hinged about -y at its near end."""
    return dict(name=name, mass_kg=mass, half_extents_m=[length / 2, 1e-6, 1e-6], parent=parent,
                joint_type="revolute", joint_axis=[0, -1, 0], joint_pos_m=at,
                com_m=[length / 2, 0, 0], **k)


R, L, MC, MR, MP = 0.05, 0.15, 0.4, 0.3, 0.6            # crank, conrod, their masses, piston


def slider_crank(omega):
    return dict(
        links=[rod("crank", R, MC, -1, [0, 0, 0]), rod("conrod", L, MR, 0, [R, 0, 0]),
               dict(name="piston", mass_kg=MP, half_extents_m=[.01] * 3, parent=-1,
                    joint_type="prismatic", joint_axis=[1, 0, 0], joint_pos_m=[R + L, 0, 0])],
        loop_closures=[dict(link_a=1, link_b=2, at_a_m=[L, 0, 0], at_b_m=[0, 0, 0])],
        drivers=[dict(link=0, mode="velocity", law=omega)])


def slider_crank_torque(theta, w):
    """Crank torque at constant speed: d(T + V)/dtheta of the exact kinematics."""
    def pose(t):
        ax, az = R * math.cos(t), R * math.sin(t)
        x = ax + math.sqrt(L * L - az * az)
        return ax / 2, az / 2, (ax + x) / 2, az / 2, math.atan2(-az, x - ax), x

    def energy(t, h=1e-6):
        a, b, p = pose(t - h), pose(t + h), pose(t)
        v = [(q - r) / (2 * h) * w for q, r in zip(b, a)]
        kin = (0.5 * (MC * R * R / 3) * w * w + 0.5 * MR * (v[2] ** 2 + v[3] ** 2)
               + 0.5 * (MR * L * L / 12) * v[4] ** 2 + 0.5 * MP * v[5] ** 2)
        return kin + G * (MC * p[1] + MR * p[3])
    h = 1e-4
    return (energy(theta + h) - energy(theta - h)) / (2 * h)


def test_slider_crank_torque_is_the_exact_inverse_dynamics():
    """The closed loop carries the piston's inertia to the crank. An open chain, which is
    what the tool simulated while it ignored loop_closures, never sees the piston."""
    w = 2 * math.pi * 10
    peak = max(abs(slider_crank_torque(2 * math.pi * k / 720, w)) for k in range(720))
    r = _mm().run(slider_crank(w), 0.2, samples=40)
    got = r["drives"][0]["peak"]
    assert abs(got - peak) < 1e-3 * peak, (got, peak)
    assert r["gated"] is True and all(v is not False for v in r["gates"].values()), r["gates"]
    assert r["mobility_dof"] == 1 and r["max_closure_gap_mm"] < 0.02, r["max_closure_gap_mm"]
    piston = r["joints"][2]
    assert abs((piston["max_mm"] - piston["min_mm"]) - 2000 * R) < 0.05, piston     # stroke = 2R


def test_guide_moment_beside_a_loop_closure():
    """The bending moment on the piston's guide, from Newton's laws for the rod: the closing pin's force
    was once taken to act at the wrong point, and gave 2.4 times this."""
    w, worst = 2 * math.pi * 10, 0.0
    for k in range(720):
        t = 2 * math.pi * k / 720

        def at(q):
            ax, az = R * math.cos(q), R * math.sin(q)
            x = ax + math.sqrt(L * L - az * az)
            return ax, az, x, (ax + x) / 2, az / 2, math.atan2(-az, x - ax)
        h = 1e-4
        ax, az, x, cx, cz, _ = p = at(t)
        acc = [(a - 2 * b + c) / h ** 2 * w * w for a, b, c in zip(at(t + h), p, at(t - h))]
        fx = -MP * acc[2]                                              # on the rod, at the piston's pin
        turn = MR * L * L / 12 * acc[5] + (cx - ax) * MR * (acc[4] + G) - (cz - az) * MR * acc[3]
        fz = (turn - az * fx) / (x - ax)                               # moments about the crank pin
        worst = max(worst, abs((MP * G + fz) * (x - R - L)))
    got = _mm().run(slider_crank(w), 0.2, samples=1)["joints"][2]["peak_bending_moment_nm"]
    assert abs(got - worst) < 0.005 * worst, (got, worst)


def test_a_loop_that_cannot_close_is_refused():
    spec = slider_crank(1.0)
    spec["links"][2]["joint_axis"] = [0, 0, 1]
    spec["links"][2]["joint_pos_m"] = [1.0, 0, 0]
    try:
        _mm().run(spec, 0.1)
    except ValueError as e:
        assert "cannot close" in str(e) and "mm apart" in str(e), e
    else:
        raise AssertionError("an impossible linkage was simulated")


def test_pendulum_period_and_pin_reaction():
    m, length = 1.0, 1.0
    r = _mm().run(dict(links=[rod("p", length, m, -1, [0, 0, 0])]), 2.5, samples=2500)
    a, b = 1.0, math.cos(math.pi / 4)                       # released horizontal: 90 deg amplitude
    while abs(a - b) > 1e-15:
        a, b = (a + b) / 2, math.sqrt(a * b)
    half = 2 * math.sqrt((m * length ** 2 / 3) / (m * G * length / 2)) * (math.pi / 2 / a)
    rows = r["series"]["rows"]
    turn = min(rows[:1500], key=lambda row: row[1])[0]      # the far end of the first swing
    assert abs(turn - half) < 0.002, (turn, half)
    # at the bottom: weight + centripetal = m g (1 + 3/2)
    assert abs(r["joints"][0]["peak_reaction_n"] - 2.5 * m * G) < 0.01, r["joints"][0]


def test_holding_torque_is_mg_half_l():
    spec = dict(links=[rod("rod", 1.0, 1.0, -1, [0, 0, 0])], drivers=[dict(link=0, mode="velocity", law=0.0)])
    r = _mm().run(spec, 0.2)
    assert abs(r["max_torques"]["joint_0"] - G / 2) < 1e-3 * G, r["max_torques"]


def test_spring_mass_peak_force_and_speed():
    k, m, x0 = 5000.0, 2.0, 0.01
    spec = dict(links=[dict(name="m", mass_kg=m, half_extents_m=[.01] * 3, parent=-1, joint_type="prismatic",
                            joint_axis=[1, 0, 0], initial=x0)],
                springs=[dict(link_a=-1, link_b=0, at_a_m=[-.1, 0, 0], at_b_m=[0, 0, 0], stiffness_n_m=k,
                              free_length_m=.1, damping_n_s_m=0)])
    r = _mm().run(spec, 0.5)
    assert abs(r["springs"][0]["peak_force_n"] - k * x0) < 0.1, r["springs"]
    assert abs(r["joints"][0]["peak_rate_mm_s"] - 1000 * x0 * math.sqrt(k / m)) < 1.0, r["joints"]


def test_a_drive_that_saturates_says_so():
    """0.5 N*m on 0.03 kg*m^2 reaches 3 rad/s in 0.18 s, whatever the drive law asked for."""
    spec = dict(links=[rod("arm", .3, 1.0, -1, [0, 0, 0])],
                drivers=[dict(link=0, mode="velocity", law={"table": [[0, 0], [.01, 3.0]]}, max_force=.5)])
    r = _mm().run(spec, 1.0, gravity=(0, 0, 0))
    d = r["drives"][0]
    assert d["peak"] <= 0.5 + 1e-9 and 15 < d["saturated_pct"] < 20, d
    assert any("max_force" in w for w in r["warnings"]), r["warnings"]


def _shafts(gears, driver):
    def shaft(name, x):
        return {"name": name, "half_extents_m": [0.005, 0.005, 0.03], "mass_kg": 0.05, "parent": -1,
                "joint_type": "revolute", "joint_axis": [0, 0, 1], "joint_pos_m": [x, 0, 0], "com_m": [0, 0, 0]}
    return {"links": [shaft("in", 0.0), shaft("out", 0.048)], "drivers": [driver], "gears": gears}


def test_gear_pair_ratio_and_reflected_inertia():
    na, nb, torque = 12, 36, 1e-3
    gear = [{"link_a": 0, "link_b": 1, "ratio": nb / na}]
    r = _mm().run(_shafts(gear, dict(link=0, mode="velocity", law=10.0)), 0.5)
    v = r["mean_joint_velocity"]
    assert abs(v["out"] / v["in"] + na / nb) < 1e-4, v
    inertia = 0.05 * 2 * 0.01 ** 2 / 12
    r = _mm().run(_shafts(gear, dict(link=0, mode="torque", law=torque)), 0.2, gravity=(0, 0, 0))
    want = torque / (inertia * (1 + (na / nb) ** 2)) * 0.2
    assert abs(r["joint_velocity"]["in"] / want - 1) < 2e-3, (r["joint_velocity"], want)


def test_a_small_pinion_holds_its_speed_against_a_heavy_arm():
    """1400:1 in inertia. The drive is ideal, so its speed must not sag with the load."""
    def link(mass, com, at):
        return {"mass_kg": mass, "half_extents_m": [0.01, 0.005, 0.01], "com_m": com, "parent": -1,
                "joint_type": "revolute", "joint_axis": [0, -1, 0], "joint_pos_m": at}
    r = _mm().run({"links": [link(0.1, [0, 0, 0], [0, 0, 0]), link(0.5, [0.15, 0, 0], [0.08, 0, 0])],
                   "gears": [{"link_a": 0, "link_b": 1, "ratio": 3}],
                   "drivers": [{"link": 0, "mode": "velocity", "law": math.radians(60)}]}, 0.5)
    assert abs(r["joints"][0]["peak_rate_deg_s"] - 60) < 0.01, r["joints"][0]
    assert abs(r["drives"][0]["peak"] - 0.5 * G * 0.15 / 3) < 2e-3, r["drives"][0]
    assert r["gated"] and not r["warnings"], r["warnings"]


def test_conflicting_gears_do_not_pass():
    spec = _shafts([{"link_a": 0, "link_b": 1, "ratio": q} for q in (3.0, 2.0, 1.0)],
                   dict(link=0, mode="velocity", law=10.0, max_force=50.0))
    try:
        r = _mm().run(spec, 0.5)
    except ValueError:
        return                                             # refused outright is fine too
    assert r["gated"] is False, (r["gates"], r["warnings"])


def test_collision_through_motion_two_sided():
    arm = dict(links=[dict(name="rod", mass_kg=1.0, half_extents_m=[.5, .03, .03], parent=-1,
                           joint_type="revolute", joint_axis=[0, 1, 0], joint_pos_m=[0, 0, 0], com_m=[.5, 0, 0])],
               drivers=[dict(link=0, mode="velocity", law=6.283, max_force=1e4)])
    clear = dict(arm, obstacles=[dict(name="post", half_extents_m=[.1] * 3, pos_m=[0, 1.0, 0])])
    assert _mm().run(clear, 1.0)["collisions_through_motion"] == []
    hit = dict(arm, obstacles=[dict(name="post", half_extents_m=[.15] * 3, pos_m=[0, 0, -.6])])
    cols = _mm().run(hit, 1.0, check_dt=False)["collisions_through_motion"]
    assert cols and sorted(cols[0]["between"]) == ["post", "rod"], cols[:1]
    # the bar's lower face (30 mm half height) reaches the post's side at about 0.2 s
    assert 0.1 < cols[0]["t_s"] < 0.25, cols[0]


def test_friction_slides_and_holds():
    """A free block on a 20 degree slope: it accelerates at g(sin a - mu cos a) when mu is
    below tan a, and stays put when it is above. A soft contact creeps here unless told not to."""
    a = math.radians(20)
    down = (G * math.sin(a), 0, -G * math.cos(a))

    def travel(mu, t):
        spec = dict(links=[dict(name="block", mass_kg=1.0, half_extents_m=[.05, .05, .02], parent=-1,
                                joint_type="free", joint_pos_m=[0, 0, .02])],
                    obstacles=[dict(name="slope", half_extents_m=[5, 1, .05], pos_m=[2, 0, -.05])], friction=mu)
        x = _mm().run(spec, t, gravity=down, poses=True, check_dt=False)["trajectories"]["block"]
        return x[-1][0] - x[0][0]
    slide = 0.5 * G * (math.sin(a) - 0.2 * math.cos(a))
    assert abs(travel(0.2, 1.0) / slide - 1) < 0.01, slide
    assert abs(travel(0.6, 2.0)) < 5e-5


def test_poses_track_a_driven_revolution():
    """A link spinning about its own axis has a fixed centre: only ``orientations`` shows it."""
    w = 2.0
    r = _mm().run(_shafts([], dict(link=0, mode="velocity", law=w)), 1.0, samples=20, poses=True)
    q = r["orientations"]["in"][-1]
    assert abs(q[0]) < 1e-6 and abs(q[1]) < 1e-6, q
    assert abs(2 * math.atan2(q[2], q[3]) - w) < 0.03, q
    assert len(r["orientations"]["in"]) == len(r["trajectories"]["in"]), "sampled in lockstep"


def test_mistakes_are_errors():
    ok = slider_crank(1.0)
    for change, words in (({"loop_closures": [dict(link_a=1, link_b=9, at_a_m=[0] * 3, at_b_m=[0] * 3)]}, "link"),
                          ({"drivers": [dict(link=7, mode="velocity", law=1.0)]}, "link")):
        try:
            _mm().validate({**ok, **change})
        except ValueError as e:
            assert words in str(e), e
        else:
            raise AssertionError(f"accepted {change}")


def test_the_host_runner_returns_the_same_numbers():
    """The tool's own route: the solve runs in the host's interpreter, over JSON."""
    from ankusdrive import solvers
    out = solvers.run_wheel("mbd_mujoco:run", {"spec": slider_crank(10.0), "duration_s": 0.1})
    here = _mm().run(slider_crank(10.0), 0.1)
    assert out["drives"] == here["drives"] and out["engine"] == here["engine"], out["drives"]


def test_a_result_that_is_not_finite_reads_the_same_in_either_interpreter():
    """JSON has no NaN: the host route used to turn such a result into an error."""
    from ankusdrive import wheel_runner
    bad = []
    out = wheel_runner._finite({"a": [1.0, math.nan], "b": {"c": -math.inf}, "d": 2, "e": "x"}, "", bad)
    assert out == {"a": [1.0, None], "b": {"c": None}, "d": 2, "e": "x"} and bad == ["a[1]", "b.c"], (out, bad)


def test_a_tumbling_body_keeps_its_energy_and_attitude():
    """Spun near its middle axis a free box flips over: Euler's equations, integrated here."""
    from scipy.integrate import solve_ivp
    from scipy.spatial.transform import Rotation
    half, m = [.05, .03, .01], .9
    x, y, z = (2 * h for h in half)
    J = [m / 12 * (y * y + z * z), m / 12 * (x * x + z * z), m / 12 * (x * x + y * y)]
    w0 = [.4, 20.0, .2]
    r = _mm().run(dict(links=[dict(name="box", mass_kg=m, half_extents_m=half, parent=-1, joint_type="free",
                                   com_m=[.01, 0, 0], initial_spin=w0, initial_velocity=[1, 0, 2])]), 0.8, poses=True)

    def rate(_t, s):
        q, w = s[:4], s[4:]
        return [*(0.5 * (q[3] * w[i] + q[(i + 1) % 3] * w[(i + 2) % 3] - q[(i + 2) % 3] * w[(i + 1) % 3]) for i in range(3)),
                -0.5 * sum(q[i] * w[i] for i in range(3)),
                *((J[(i + 1) % 3] - J[(i + 2) % 3]) * w[(i + 1) % 3] * w[(i + 2) % 3] / J[i] for i in range(3))]
    end = solve_ivp(rate, (0, .8), [0, 0, 0, 1, *w0], rtol=1e-10, atol=1e-12).y[:4, -1]
    off = (Rotation.from_quat(end).inv() * Rotation.from_quat(r["orientations"]["box"][-1])).magnitude()
    assert off < math.radians(1.0), math.degrees(off)
    want = [.01 + .8, 0, 1.6 - G * .32]
    assert max(abs(a - b) for a, b in zip(r["trajectories"]["box"][-1], want)) < 2e-3, r["trajectories"]["box"][-1]
    assert r["gated"] and not r["warnings"], (r["gates"], r["warnings"])


def test_drive_table_corners_do_not_kick_the_torque():
    """Peak torque of a speed ramp and of an eased move is inertia times acceleration, though the
    corners of the table fall between steps."""
    J = 1.0 * 0.4 ** 2 / 3
    arm = [rod("arm", .4, 1.0, -1, [0, 0, 0])]
    ramp = {"table": [[0, 0], [.1234, 5.0], [.5003, 5.0], [.7, 0]]}
    d = _mm().run(dict(links=arm, drivers=[dict(link=0, mode="velocity", law=ramp)]), 1.0, gravity=(0, 0, 0))
    assert abs(d["drives"][0]["peak"] / (J * 5.0 / .1234) - 1) < 5e-3 and d["gated"], (d["drives"], d["warnings"])
    # between two rests the spline is a smoothstep: 6 A / T^2 at its ends
    move = {"table": [[0, 0], [.0503, 0], [.3507, 1.0], [.4, 1.0]], "smooth": True}
    r = _mm().run(dict(links=arm, drivers=[dict(link=0, mode="position", law=move)]), 1.0, gravity=(0, 0, 0))
    assert abs(r["drives"][0]["peak"] / (J * 6 / .3004 ** 2) - 1) < 0.02 and r["gated"], (r["drives"], r["warnings"])
    assert r["joints"][0]["max_deg"] < math.degrees(1) + 1e-3 and r["joints"][0]["min_deg"] > -1e-3, r["joints"]
    dead = {"table": [[0, 0], [.3, 1.0]], "smooth": True}
    r = _mm().run(dict(links=arm, drivers=[dict(link=0, mode="position", law=dead)]), 1.0, gravity=(0, 0, 0))
    assert not r["gated"] and any("shock" in w for w in r["warnings"]), r["warnings"]


def test_a_gram_on_a_tonne_is_not_locked():
    big = dict(name="big", mass_kg=1000.0, half_extents_m=[1, .25, .25], joint_axis=[0, 1, 0], com_m=[1, 0, 0])
    tiny = dict(name="tiny", mass_kg=.001, half_extents_m=[.005, .001, .001], parent=0, joint_axis=[0, 1, 0],
                joint_pos_m=[2, 0, 0], com_m=[.005, 0, 0])
    r = _mm().run(dict(links=[big, tiny], drivers=[dict(link=0, mode="velocity", law=.5),
                                                   dict(link=1, mode="velocity", law=-10.0)]), 0.3)
    assert r["gated"] and r["gates"]["not_locked"], r["warnings"]
    assert abs(r["drives"][0]["peak"] - 1000 * G) < 2, r["drives"]


def test_a_brake_holds_and_a_slack_cable_pulls_nothing():
    arm = dict(rod("arm", .2, 1.0, -1, [0, 0, 0]), dry_friction=.5)
    r = _mm().run(dict(links=[arm], drivers=[dict(link=0, mode="torque", law=.4)]), 1.0, gravity=(0, 0, 0))
    assert r["joints"][0]["max_deg"] < 0.05, r["joints"]
    s = dict(name="s", mass_kg=.1, half_extents_m=[.005] * 3, joint_type="prismatic", joint_axis=[1, 0, 0], initial_rate=-.5)
    cable = dict(link_a=-1, link_b=0, at_a_m=[-.6, 0, 0], at_b_m=[0, 0, 0], stiffness_n_m=1000.0, free_length_m=.65,
                 damping_n_s_m=1.0, tension_only=True)
    r = _mm().run(dict(links=[s], springs=[cable]), 0.5, gravity=(0, 0, 0))
    assert abs(r["joint_velocity"]["s"] + .5) < 1e-9 and r["springs"][0]["peak_force_n"] == 0, r["springs"]


def test_max_force_caps_a_torque_drive_and_a_joint_spring_sets_the_step():
    arm = rod("arm", .2, 1.0, -1, [0, 0, 0])
    r = _mm().run(dict(links=[arm], drivers=[dict(link=0, mode="torque", law=.5, max_force=.1)]), .5, gravity=(0, 0, 0))
    assert abs(r["joint_velocity"]["arm"] / (.1 / (.04 / 3) * .5) - 1) < 1e-3, r["joint_velocity"]
    assert r["drives"][0]["peak"] == .1 and any("max_force" in w for w in r["warnings"]), r["drives"]
    k, m, x0 = 800.0, .5, .015
    r = _mm().run(dict(links=[dict(name="s", mass_kg=m, half_extents_m=[.01] * 3, joint_type="prismatic",
                                   joint_axis=[0, 1, 0], initial=x0, stiffness=k)]), 1.0, gravity=(0, 0, 0))
    assert r["gated"] and abs(r["joints"][0]["peak_rate_mm_s"] / (1000 * x0 * math.sqrt(k / m)) - 1) < 0.01, r["joints"]


def test_gears_across_a_moving_carrier_are_flagged():
    spec = _shafts([{"link_a": 0, "link_b": 2, "ratio": 2.0}], dict(link=0, mode="velocity", law=6.0))
    spec["links"].append(dict(spec["links"][1], name="planet", parent=1, joint_pos_m=[.03, 0, 0]))
    spec["drivers"].append(dict(link=1, mode="velocity", law=1.0))
    assert any("carrier" in w for w in _mm().run(spec, 0.2)["warnings"])
    spec["links"][0]["parent"] = 1                      # the sun hung on the carrier: a true mesh
    assert not any("hang both" in w for w in _mm().run(spec, 0.2)["warnings"])


def test_the_tool_refuses_what_it_would_have_ignored():
    """Through the worker: each of these used to run and pass without the thing asked for."""
    from ankusdrive import Worker
    box = dict(box_mm=[60, 40, 10], mass_g=500)
    bad = ((dict(links=[dict(box, initial_rate_mm_s=500)]), "initial_rate_mm_s"),
           (dict(links=[dict(box, joint_type="ball", limits_deg=[-5, 5])]), "limits_deg"),
           (dict(links=[dict(box, joint_type="free", initial_rate_dps=100)]), "three numbers"),
           (dict(links=[box], drivers=[dict(link=0, angle_deg=dict(amplitude=3, freq_hz=2, phase=90))]), "phase_deg"),
           (dict(links=[dict(box, initial_deg=45, limits_deg=[0, 10])]), "outside its limits"),
           (dict(links=[box], gravity=[0, -9.81]), "gravity"), (dict(links=[box], dt_s=-1e-3), "dt_s"),
           (dict(links=[box], gears=[dict(link_a=0, link_b=0)]), "ratio"),
           (dict(links=[box], base=dict(mass_kg=3)), "mass_kg"),
           (dict(links=[dict(box, com_mm=[math.nan, 0, 0])]), "links[0].com_mm[0] is nan"),
           (dict(links=[box], drivers=[dict(link=0, rate_dps=math.inf)]), "drivers[0].rate_dps is inf"),
           (dict(links=[box], drivers=[dict(link=0, angle_deg=dict(amplitude=3, freq_hz=-2))]), "freq_hz must be >= 0"),
           (dict(links=[dict(box, damping=-0.1)]), "must be >= 0"),
           (dict(links=[box], loads=[dict(link=0, force_n=[1, 0, 0], t_start_s=0.05, t_end_s=6e-5)]), "loads[0] is never on"),
           (dict(links=[box], springs=[dict(link_a=0, link_b=-1, at_a_mm=[0, 0, 0], at_b_mm=[0, 0, 9], stiffness_n_mm=1, free_length_mm=9, damping_n_s_mm=-1)]), "springs[0]"))
    with Worker() as w:
        for ask, words in bad:
            try:
                w.call("mechanism_simulate_submit", **ask)
            except Exception as e:
                assert words in str(e), (words, e)
            else:
                raise AssertionError(f"accepted {ask}")

        def solve(**ask):
            job = w.call("mechanism_simulate_submit", duration_s=.2, gravity=[0, 0, 0], **ask)
            for _ in range(400):
                s = w.call("job_result", job_id=job["job_id"])
                if s["status"] != "running":
                    return s["result"]
                time.sleep(0.1)
        # a 20 mm pinion at 360 deg/s moves its rack at 125.7 mm/s; a box's density gives its mass
        r = solve(links=[box, dict(box, joint_type="prismatic", joint_axis=[1, 0, 0])],
                  gears=[dict(link_a=0, link_b=1, ratio=-1 / 20)], drivers=[dict(link=0, rate_dps=360)])
        assert abs(r["joints"][1]["peak_rate_mm_s"] - 40 * math.pi) < .01, r["joints"][1]
        assert r["gated"] and not r["warnings"], r["warnings"]
        for link, word in ((dict(box, mass_g=None, density_g_cm3=7850), "g/cm3 is not physical"), (dict(box, mass_g=None, density_g_cm3=0.0078), "not physical")):
            try:
                w.call("mechanism_simulate_submit", links=[link])
            except Exception as e:
                assert word in str(e), e
            else:
                raise AssertionError(f"accepted {link}")
        # a named material is a second opinion on the mass; one nobody knows is none
        for grams, stuff, word in ((0.188, "Steel-A36", "mass_g = 0.188 g is 0.001 times"), (1, "Steel-A36", None), (0.188, "unobtainium", None)):
            r = solve(links=[dict(box, mass_g=grams, material=stuff)])
            assert r["gated"] is (word is None) and (not word or word in r["warnings"][0]), (grams, stuff, r["warnings"])
        r = solve(links=[dict(box, mass_g=None, density_g_cm3=0.2, material="AL6061-T6")])
        assert r["gated"] is False and "AL6061-T6" in r["warnings"][0], r["warnings"]
        w.call("new_document", name="Part")
        part = w.call("add_primitive", kind="box", w=60, d=40, h=10)["handle"]
        for grams, good in ((188, True), (5000, True), (188e3, False), (0.188, False)):
            r = solve(links=[dict(handle=part, mass_g=grams)])
            assert r["gated"] is good and (good or "the density its mass_g gives it" in r["warnings"][0]), r["warnings"]
        r = solve(coordinates="world", links=[dict(box_mm=[100, 10, 10], density_g_cm3=2.7, joint_at_mm=[500, 0, 0])],
                  base=dict(at_mm=[0, 0, 300]), loads=[dict(link=0, force_n=[0, 2.7, 0])], poses=True)
        assert r["trajectories"]["link_0"][0] == [.5, 0, 0], r["trajectories"]["link_0"][0]
        assert abs(r["joints"][0]["peak_reaction_n"] - 2.7) < 1e-3, r["joints"]


# --- questions no real mechanism asks (no engine needed) ------------------------

def _arm(size=(0.2, 0.01, 0.01), mass=0.157, **k):
    return dict(dict(name="arm", mass_kg=mass, half_extents_m=[s / 2 for s in size], joint_axis=[0, -1, 0], com_m=[size[0] / 2, 0, 0]), **k)


def _doubts(*links, gravity=(0, 0, -G), **k):
    return _mm().doubts(dict(links=list(links), **k), gravity)


def test_ordinary_mechanisms_raise_no_doubt():
    """Small, large, light, heavy, shocked: each is somebody's machine."""
    steel = 7850.0
    fair = [
        _doubts(*slider_crank(10.0)["links"], loop_closures=slider_crank(10.0)["loop_closures"]),
        _doubts(_arm()), _doubts(_arm(), gravity=(0, 0, 0)), _doubts(_arm(), gravity=(0, 0, -500 * G)),
        _doubts(_arm((0.002, 2e-4, 2e-4), steel * 8e-11)),                          # a 2 mm watch lever
        _doubts(_arm((30, 1, 1), 3000)),                                            # a crane's boom
        _doubts(_arm((2, 0.3, 0.3), 2.0)),                                          # a frame of foam, 11 kg/m3
        _doubts(_arm((0.002,) * 3, 1.0, com_m=[0.3, 0, 0])),                        # a point mass on a long lever
        _doubts(_arm((0.005,) * 3, steel * 1.25e-7, com_m=[0, 0, -2])),             # a steel bob on a 2 m string
        _doubts(_arm((0.02,) * 3, 5.0, com_m=[0, 0, 0], joint_type="prismatic")),   # a load on a token box
        _doubts(_arm(), _arm((0.001,) * 3, 0.5, name="tip", parent=0, joint_type="fixed", joint_pos_m=[0.2, 0, 0], com_m=[0, 0, 0])),
        _doubts(_arm(), _arm((0.01,) * 3, 1e-6, name="dummy", parent=0, com_m=[0, 0, 0])),   # a massless joiner
        _doubts(_arm(), obstacles=[{}], friction=1.5, contact_time_s=0.02),         # rubber
        _doubts(_arm((0.001,) * 3, steel * 1e-9, com_m=[1, 0, 0], joint_type="free")),      # a crumb far from the origin
        _doubts(_arm((0.0005,) * 3, 0.5, com_m=[0, 0, 0], joint_type="prismatic"), springs=[      # a mass and a spring
            dict(link_a=0, link_b=-1, at_a_m=[0, 0, 0], at_b_m=[0, 0, 0.1])]),
        _doubts(_arm(), friction=30.0)]                                             # nothing touches: it is not used
    for k, why in enumerate(fair):
        assert not why, (k, why)


def test_what_no_mechanism_has_is_named():
    steel = 7850.0
    crank = [_arm((4e-5, 1e-5, 1e-5), 0.3), _arm((1.4e-4, 1e-5, 1e-5), 0.2, name="rod", parent=0, joint_pos_m=[4e-5, 0, 0])]
    for why, word in ((_doubts(_arm(), gravity=(0, 0, -9810)), "mm/s2"), (_doubts(_arm(), gravity=(0, 6937, -6937)), "mm/s2"),
                      (_doubts(*crank), "denser than any solid"), (_doubts(_arm((0.0008, 3e-5, 3e-5), 2e-9)), "metres"),
                      (_doubts(_arm((2e-4, 1e-5, 1e-5), 1.6e-10, com_m=[0.1, 0, 0])), "100 mm from its joint"),
                      (_doubts(_arm((2e-4, 2e-4, 2e-4), steel * 8e-12, com_m=[0.1, 0, 0])), "100 mm from its joint"),
                      (_doubts(_arm((0.8, 0.03, 0.03), 2e-4)), "lighter than the air"),
                      (_doubts(_arm(), obstacles=[{}], friction=30.0), "coefficient"),
                      (_doubts(_arm(), self_collision=True, contact_time_s=2.0), "in seconds"),
                      (_doubts(_arm(), doubts=["mass_g is odd"]), "mass_g is odd")):
        assert sum(word in w for w in why) == 1, (word, why)


def test_a_spring_and_a_speed_have_limits():
    mm = _mm()
    assert mm.overstretched("s", (0.05, 0.9), 0.1) is None and mm.overstretched("s", (0.0, 5.0), 0.0) is None      # a zero-length spring
    assert mm.overstretched("s", (1e-4, 0.1), 0.1, tension_only=True) is None                                      # a slack cable
    assert "drawn out" in mm.overstretched("s", (0.1, 0.1), 1e-4) and "squashed" in mm.overstretched("s", (0.005, 0.1), 0.1)
    assert mm.too_fast("rotor", 700.0) is None and "N.m" in mm.too_fast("rotor", 6000.0)


def test_the_step_is_judged_by_the_turn_it_takes():
    judge = _mm()._judge_step
    spin = dict(links=[_arm()], drivers=[dict(link=0, mode="velocity", law=60.0)])
    run = dict(dt=1e-3, n=1000, turn=2.9, contact=False)
    assert judge(spin, run, False) is None and "3.1 degrees" in judge(spin, dict(run, turn=3.1), False)
    assert judge(spin, dict(run, turn=19.0), True) is None and "360 degrees" in judge(spin, dict(run, turn=360.0), True)
    assert "check_dt on" in judge(spin, dict(run, contact=True), False) and judge(spin, dict(run, contact=True), True) is None
    # a 0.5 kg weight on 500 N/m swings in 0.2 s: 4 ms is 50 steps of it
    hung = dict(links=[_arm(mass=0.5)], springs=[dict(link_a=0, link_b=-1, stiffness_n_m=500.0)])
    assert judge(hung, dict(run, dt=3.9e-3, turn=0), False) is None
    assert "spring" in judge(hung, dict(run, dt=4.1e-3, turn=0), False)
    blow = dict(links=[_arm()], loads=[dict(link=0, t_start_s=0.01, t_end_s=0.012)])
    assert judge(blow, dict(run, dt=2e-4, turn=0), False) is None and "short load" in judge(blow, run, False)


def test_a_step_that_jumps_over_the_drive_is_named():
    """A sine seen once a period is a constant, and a pulse between two steps is nothing: halving such a step agrees."""
    mm = _mm()

    def over(law, dt, end=1.0, most=0.1, **k):
        return mm.overlooked(dict(links=[_arm()], drivers=[dict(link=0, mode="torque", law=law)] if law else [], **k), dt, round(end / dt), most)
    wave, pulse = dict(amplitude=-2.0, freq_hz=10, phase_deg=30, offset=5), dict(table=[[0, 0], [.101, 0], [.102, 5], [.103, 0], [1, 0]])
    assert "at t = " in over(wave, 0.1) and over(wave, 0.05) and over(wave, 0.3) and over(wave, 0.01) is None and over(wave, 1 / 120, most=0.02) is None
    assert "arm at t = 0.102" in over(pulse, 0.05) and over(pulse, 1e-4) is None and over(pulse, 0.05, end=0.1) is None
    assert over(dict(table=[[0, 0], [.1, 0], [.1001, 5], [1, 5]]), 0.02) is None                                # a step in torque
    assert over(dict(table=[[-1, 0], [0, 0], [.3, 1.5], [1, 1.5]], smooth=True), 0.02) is None                  # a move from rest to rest
    assert over(dict(amplitude=1, freq_hz=0), 0.1) is None and over(3.0, 0.1) is None
    blow = [dict(link=0, t_start_s=0.101, t_end_s=0.106)]
    assert "load on arm" in over(None, 0.05, loads=blow) and over(None, 1e-3, loads=blow) is None and over(None, 0.05, end=0.1, loads=blow) is None
    assert "not ms" in mm.never_on(dict(loads=blow), 0.1)[0] and not mm.never_on(dict(loads=[*blow, dict(link=0)]), 0.2)
    spec = dict(links=[_arm()], drivers=[dict(link=0, mode="torque", law=dict(table=[[0, 0], [50, 0], [50.0005, 5], [50.001, 0]]))])
    assert mm.auto_dt(spec, 60.0) >= 60 / mm._MAX_RETRY / 2 and mm.auto_dt(dict(links=[_arm()], drivers=[dict(link=0, mode="torque", law=dict(table=[[0, 0], [.1013, 0], [.1023, 5], [.1033, 0]]))]), 1.0) < 5e-4


def test_a_shaft_turning_about_itself_is_slow_at_its_ends():
    """400 mm of 20 mm shaft at 60 000 rpm: 63 m/s at its skin, 89 at its box's corner, and 1257 if its half length were its radius."""
    def fastest(axis):
        spec = dict(links=[dict(name="shaft", mass_kg=1.0, half_extents_m=[.2, .01, .01], joint_axis=axis)], drivers=[dict(link=0, mode="velocity", law=2000 * math.pi)])
        return _mm().run(spec, 0.002, gravity=(0, 0, 0))
    assert fastest([1, 0, 0])["gated"]
    r = fastest([0, 0, 1])
    assert r["gated"] is False and any("1.26e+03 m/s" in w for w in r["warnings"]), r["warnings"]


def test_an_unchecked_step_is_no_pass():
    """100 g, 50 mm off a level shaft: seen only at top and bottom it needs no torque, and halving a whole turn agrees."""
    w = 20 * math.pi
    spec = dict(links=[dict(name="r", mass_kg=.1, half_extents_m=[.005] * 3, joint_axis=[0, -1, 0], com_m=[.05, 0, 0], initial=math.pi / 2)],
                drivers=[dict(link=0, mode="velocity", law=w)])
    for dt, check in ((0.05, False), (0.1, True), (0.01, True), (0.01, False)):
        r = _mm().run(spec, 1.0, dt_s=dt, check_dt=check)
        assert r["gates"]["time_step"] is False and r["gated"] is False and any("degrees in one step" in x for x in r["warnings"]), (dt, check, r["gates"])
    for dt in (None, 5e-4):
        r = _mm().run(spec, 1.0, dt_s=dt, check_dt=False)
        assert r["gated"] and not r["warnings"] and r["dt_check"] is None, (r["gates"], r["warnings"])
        assert abs(r["drives"][0]["peak"] / (.1 * G * .05) - 1) < 2e-3, r["drives"]
    r = _mm().run(spec, 0.2, gravity=(0, 0, -9810))
    assert r["gated"] is False and all(v is not False for v in r["gates"].values()) and "mm/s2" in r["warnings"][-1], r["warnings"]
    try:
        _mm().run(spec, 300.0, dt_s=1e-5, gravity=(0, 0, -9810))
    except ValueError as e:
        assert "mm/s2" in str(e) and "steps" in str(e), e
    else:
        raise AssertionError("30 million steps were taken")


BY_HAND = (test_ordinary_mechanisms_raise_no_doubt, test_what_no_mechanism_has_is_named, test_a_spring_and_a_speed_have_limits,
           test_the_step_is_judged_by_the_turn_it_takes, test_a_step_that_jumps_over_the_drive_is_named)


# --- runner -------------------------------------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    tests = _discover()
    if not _has_mujoco():
        tests = [(fn.__name__, fn) for fn in BY_HAND if importlib.util.find_spec("numpy")]
        print("  SKIP all but {} of test_mbd: mujoco not installed (pip install 'ankusdrive[mbd]')".format(len(tests)))
    failures = []
    t_suite = time.time()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, e, traceback.format_exc()))
            print(f"  FAIL {name:48s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:48s} ({time.time() - t0:.2f}s)")

    print()
    total = time.time() - t_suite
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, _, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== all {len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
