"""Mechanism dynamics (ankusdrive_analysis/mbd_mujoco.py) against exact mechanics.

Needs the ``mujoco`` wheel (the ``mbd`` extra); without it the suite SKIPS (exit 0) and
the degradation contract is covered by tests/test_solve_degradation.py. No FreeCAD.

Every reference is computed here from the equations of motion, never from the engine:
a slider-crank's torque from the power balance of its exact kinematics, a pendulum's
period from the elliptic integral, a gear pair's from its reflected inertia.

Run:  .venv/bin/python3 tests/test_mbd.py
"""
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

G = 9.81


def _has_mujoco():
    import importlib.util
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


# --- runner -------------------------------------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    if not _has_mujoco():
        print("  SKIP test_mbd — mujoco not installed (pip install 'ankusdrive[mbd]')")
        print("== 0 run, suite skipped ==")
        return
    tests = _discover()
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
