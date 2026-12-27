"""Mechanisms with flexible links (ankusdrive_analysis/mbd_exudyn.py) against beam theory,
independent solves (tests/flex_reference.py), and MuJoCo where the links are too stiff to bend.

Needs the ``exudyn`` wheel (the ``mbd_flex`` extra); without it only the checks of the question
(BY_HAND) run, or nothing without numpy, and
the degradation contract is covered by tests/test_solve_degradation.py. The test of the tool's
arguments needs FreeCAD, and the rigid limit needs ``mujoco``.

Run:  .venv/bin/python3 tests/test_mbd_flex.py
"""
import math
import os
import sys
import time
import traceback
from pathlib import Path

for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):          # as solvers.run_wheel does: small matrices
    os.environ.setdefault(_k, "1")
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

G = 9.81
STEEL, ALU = (210e9, 7850.0), (70e9, 2700.0)


def _has(name):
    import importlib.util
    return importlib.util.find_spec(name) is not None


def _fx():
    from ankusdrive.analysis import mbd_exudyn
    return mbd_exudyn


def bar(name, size, stuff=STEEL, stiffer=1.0, **k):
    """A flexible bar hinged about -y at the end of its long side that is nearest the origin."""
    axis = max(range(3), key=lambda q: size[q])
    mass, com = stuff[1] * math.prod(size), [0.0, 0.0, 0.0]
    com[axis] = size[axis] / 2
    return dict({"name": name, "mass_kg": mass, "half_extents_m": [v / 2 for v in size], "com_m": com,
                 "flex": _fx().beam(size, mass, stuff[0] * stiffer), "joint_axis": [0, -1, 0]}, **k)


def near(got, want, tol, what=""):
    assert abs(got - want) <= tol * abs(want), f"{what}: {got:.6g}, want {want:.6g} within {100 * tol:g} %"


def raises(fn, *words):
    try:
        fn()
    except ValueError as e:
        for w in words:
            assert w in str(e), f"{w!r} not in {e}"
        return
    raise AssertionError(f"accepted what it should refuse ({words})")


def held(link, **k):
    return _fx().run(dict(links=[dict(link, joint_type="fixed")], **k), 0.0)


# --- the beam -----------------------------------------------------------------

def test_a_cantilever_sags_and_rings_as_beam_theory_says():
    """Along each axis, and in both bending planes: sag w L^4 / 8 E I, root stress, first three frequencies."""
    e, rho = STEEL
    for axis in range(3):
        for g_dir in (k for k in range(3) if k != axis):
            size = [0.0] * 3
            size[axis], size[(axis + 1) % 3], size[(axis + 2) % 3] = 0.4, 0.01, 0.016
            other = next(k for k in range(3) if k not in (axis, g_dir))
            depth, width = size[g_dir], size[other]
            gravity = [0.0] * 3
            gravity[g_dir] = -G
            r = _fx().run(dict(links=[bar("b", size, joint_type="fixed")]), 0.0, gravity=gravity)
            area, i = depth * width, width * depth ** 3 / 12
            near(r["static"][0]["deflection_mm"], 1e3 * rho * area * G * 0.4 ** 4 / (8 * e * i), 0.005, f"sag {axis}{g_dir}")
            near(r["static"][0]["stress_mpa"], 1e-6 * rho * area * G * 0.4 ** 2 / 2 * depth / 2 / i, 0.002, "root stress")
            want = sorted(k * k / (2 * math.pi) * math.sqrt(e * d * d / 12 / rho) / 0.16
                          for k in (1.87510407, 4.69409113) for d in (0.01, 0.016))
            for got, f in zip(r["natural_frequencies"], want):
                near(got["hz"], f, 0.005, f"frequency along axis {axis}")


def test_sections():
    """Hollow, round and hand-given sections: bending stiffness, and stress in bending and torsion."""
    beam = _fx().beam
    tube = beam([0.5, 0.03, 0.03], 1.0, 70e9, shape="round", wall_m=0.002)
    ro, ri = 0.015, 0.013
    near(tube["Iy"], math.pi / 4 * (ro ** 4 - ri ** 4), 1e-9)
    near(tube["J"], math.pi / 2 * (ro ** 4 - ri ** 4), 1e-9)
    near(tube["t_max"], ro / tube["J"], 1e-9)
    box = beam([0.5, 0.04, 0.02], 1.0, 70e9, wall_m=0.002)
    near(box["Iy"], (0.04 * 0.02 ** 3 - 0.036 * 0.016 ** 3) / 12, 1e-9)
    near(box["J"], 4 * (0.038 * 0.018) ** 2 * 0.002 / (2 * (0.038 + 0.018)), 1e-9, "Bredt")
    square, flat = beam([1, 0.02, 0.02], 1.0, 70e9), beam([1, 0.02, 0.01], 1.0, 70e9)
    near(square["J"], 0.1406 * 0.02 ** 4, 0.001, "Roark, square")
    near(flat["J"], 0.229 * 0.02 * 0.01 ** 3, 0.002, "Timoshenko, 2:1")
    near(1 / flat["t_max"], 0.246 * 0.02 * 0.01 ** 2, 0.002, "Timoshenko, 2:1")
    # a hand-given section lands on the right axes, for a bar along each
    for axis in range(3):
        size = [0.02] * 3
        size[axis] = 0.5
        short = [k for k in range(3) if k != axis]
        mine = beam(size, 1.0, 200e9, area_m2=1e-4, i_m4=[2.5e-9, 1e-8], j_m4=1e-9)
        load = [0.0] * 3
        load[short[0]] = 5.0                                 # bends about the second short axis
        end = [0.0] * 3
        end[axis] = 0.5
        link = dict(bar("b", size), flex=mine, mass_kg=1.0)
        r = _fx().run(dict(links=[dict(link, joint_type="fixed")], loads=[dict(link=0, at_m=end, force_n=load)]), 0.0,
                      gravity=(0, 0, 0))
        near(r["static"][0]["deflection_mm"], 1e3 * (5 * 0.125 / (3 * 200e9 * 1e-8) + 5 * 0.5 / (0.5 * 200e9 / 2.6 * 1e-4)), 0.002,
             f"bending and shear of a bar along {axis}")
    twist = _fx().run(dict(links=[bar("b", [0.5, 0.02, 0.01], joint_type="fixed")],
                           loads=[dict(link=0, at_m=[0.5, 0, 0], torque_nm=[8.0, 0, 0])]), 0.0, gravity=(0, 0, 0))
    near(twist["static"][0]["stress_mpa"], math.sqrt(3) * 8 / (0.246 * 0.02 * 0.01 ** 2) / 1e6, 0.003, "von Mises of pure shear")


# --- against independent solves -------------------------------------------------

def test_an_arm_rings_after_its_move():
    from flex_reference import eased, turning_beam
    e, rho = ALU
    r = _fx().run(dict(links=[bar("arm", [0.5, 0.008, 0.03], ALU, joint_axis=[0, 0, 1])],
                       drivers=[dict(link=0, mode="position", law={"table": [[-1, 0], [0, 0], [0.3, math.pi / 2], [1, math.pi / 2]],
                                                                  "smooth": True})]), 1.0, gravity=(0, 0, 0))
    i, hz = 0.03 * 0.008 ** 3 / 12, 1.87510407 ** 2 / (2 * math.pi) * math.sqrt(e * 0.008 ** 2 / 12 / rho) / 0.25
    t, tip, root = turning_beam(0.5, e * i, rho * 0.03 * 0.008, eased(math.pi / 2, 0.3), 1.0, 2 * 0.01 / (2 * math.pi * hz))
    arm, left = r["links"][0], r["links"][0]["after_stop"]
    assert r["gated"], (r["gates"], r["checks"])
    near(arm["peak_deflection_mm"], 1e3 * abs(tip).max(), 0.01, "tip deflection")
    near(arm["peak_stress_mpa"], abs(root).max() * 0.004 / i / 1e6, 0.01, "root stress")
    near(left["amplitude_mm"], 1e3 * abs(tip[t >= 0.3]).max(), 0.02, "ringing after the stop")
    near(left["hz"], hz, 0.005, "its frequency")
    near(left["amplitude_at_end_mm"], 1e3 * abs(tip[t >= 0.86]).max(), 0.03, "what is left at the end")
    near(r["drives"][0]["peak_if_rigid"], rho * 0.03 * 0.008 * 0.125 / 3 * 6 * math.pi / 2 / 0.09, 0.01, "rigid torque m L^2/3 a")


def test_a_move_that_starts_at_rest_starts_straight():
    """A table's first rate comes out of a spline as 0 or as 1e-16; either way nothing moved before it."""
    for t_move in (0.3, 0.35, 0.4, 0.7):
        r = _fx().run(dict(links=[bar("arm", [0.5, 0.02, 0.02], ALU, joint_axis=[0, 0, 1])], drivers=[dict(link=0, mode="position", law={
            "table": [[-1, 0], [0, 0], [t_move, math.pi / 2], [1.2, math.pi / 2]], "smooth": True})]), 0.05, check=False, gravity=(0, 0, 0))
        first, top = r["series"]["rows"][0], r["links"][0]["peak_deflection_mm"]
        c = r["series"]["columns"].index("arm.end_dx_mm")
        assert math.hypot(*first[c:c + 3]) < 1e-6 * top, (t_move, first, top)


def test_a_table_that_starts_at_speed_says_so():
    arm = dict(links=[bar("arm", [0.5, 0.02, 0.02], ALU, joint_axis=[0, 0, 1])], drivers=[dict(link=0, mode="position", law={
        "table": [[0, 0], [0.3, 1.57], [1, 1.57]], "smooth": True})])
    r = _fx().run(arm, 0.05, check=False)
    assert any("start from rest" in w for w in r["warnings"]), r["warnings"]


def test_spin_up_stiffens_the_beam():
    """The rotating-beam benchmark of Kane (1987) and Simo and Vu-Quoc (1986): a beam linearised in its own
    frame runs away here."""
    from flex_reference import turning_beam
    length, ws, ts = 10.0, 6.0, 15.0
    e, side = 7e9, math.sqrt(12 * 1.4e4 / 2.8e7)       # EA 2.8e7, EI 1.4e4, 1.2 kg/m, and wide enough not to tip over sideways
    link = dict(bar("beam", [length, side, 2.8e7 / e / side], joint_axis=[0, 0, 1]), mass_kg=12.0)
    link["flex"] = _fx().beam([length, side, 2.8e7 / e / side], 12.0, e)
    k = [ts * n / 60 for n in range(61)]
    psi = [[t, ws / ts * (t * t / 2 + (ts / 2 / math.pi) ** 2 * (math.cos(2 * math.pi * t / ts) - 1))] for t in k]
    r = _fx().run(dict(links=[link], drivers=[dict(link=0, mode="position", law={
        "table": [[-1, 0], *psi, [17, ws * 9.5], [18, ws * 10.5]], "smooth": True})]), 17.0, dt_s=0.01,
        gravity=(0, 0, 0), damping_ratio=0.0, check=False, samples=850)
    t, tip, _ = turning_beam(length, 1.4e4, 1.2, lambda x: (
        ws / ts * (x - ts / 2 / math.pi * math.sin(2 * math.pi * x / ts)), ws / ts * (1 - math.cos(2 * math.pi * x / ts)))
        if x < ts else (ws, 0.0), 17.0)
    near(r["links"][0]["peak_deflection_mm"], 1e3 * abs(tip).max(), 0.02, "largest lag")
    c = r["series"]["columns"].index("beam.end_dx_mm")
    end = r["series"]["rows"][-1]
    assert math.hypot(end[c], end[c + 1]) < 3.0, "at full speed it must straighten again"
    assert r["gates"]["no_buckling"], "pulled hard, not pressed"


CRANK, ROD = 0.05, 0.3


def slider_crank(w, depth=0.004, stiffer=1.0):
    return dict(
        links=[dict(name="crank", mass_kg=0.4, half_extents_m=[0.025, 0.005, 0.005], joint_axis=[0, -1, 0], com_m=[0.025, 0, 0]),
               bar("rod", [ROD, 0.02, depth], stiffer=stiffer, parent=0, joint_pos_m=[CRANK, 0, 0]),
               dict(name="piston", mass_kg=0.2, half_extents_m=[0.01] * 3, joint_type="prismatic", joint_axis=[1, 0, 0],
                    joint_pos_m=[CRANK + ROD, 0, 0])],
        loop_closures=[dict(link_a=1, link_b=2, at_a_m=[ROD, 0, 0], at_b_m=[0, 0, 0])],
        drivers=[dict(link=0, mode="velocity", law=w)])


def test_conrod_stress_at_speed():
    from flex_reference import conrod
    w = 150.0
    t_end = 6 * math.pi / w
    r = _fx().run(slider_crank(w), t_end, damping_ratio=0.02)
    beta = 2 * 0.02 / (2 * math.pi * r["natural_frequencies"][0]["hz"])
    _, bend, stress = conrod(CRANK, ROD, 0.02, 0.004, w, 0.2, t_end=t_end, beta=beta)
    rod = r["links"][0]
    assert r["gated"], (r["gates"], r["checks"], r["warnings"])
    near(rod["peak_deflection_mm"], 1e3 * bend.max(), 0.015, "whip of the rod")
    near(rod["peak_stress_mpa"], stress.max() / 1e6, 0.015, "stress in the rod")


def test_a_flexible_fourbar_strays_from_the_rigid_one():
    """Every link flexible, gravity on, run up to 600 rpm: against corotational finite elements."""
    import flex_reference as ref
    a, b, c, d = 0.1, 0.28, 0.25, 0.3
    pin, w = ref.joint_of(d, a, b, c, 0.0), 20 * math.pi
    size = [0.02, 0.004]
    r = _fx().run(dict(
        links=[bar("crank", [a, *size], ALU), bar("coupler", [b, *size], ALU, parent=0, joint_pos_m=[a, 0, 0],
                                                  initial=math.atan2(pin[1], pin[0] - a)),
               bar("rocker", [c, *size], ALU, joint_pos_m=[d, 0, 0], initial=math.atan2(pin[1], pin[0] - d))],
        loop_closures=[dict(link_a=1, link_b=2, at_a_m=[b, 0, 0], at_b_m=[c, 0, 0])],
        drivers=[dict(link=0, mode="velocity", law={"table": [[-1, 0], [0, 0], [0.1, w], [0.3, w]], "smooth": True})]),
        0.3, damping_ratio=0.02)
    beta = 2 * 0.02 / (2 * math.pi * r["natural_frequencies"][0]["hz"])
    _, stray, torque, stress = ref.fourbar(d, a, b, c, *size, w, 0.1, 0.3, beta=beta, n=8, steps=1500)
    assert r["gated"], (r["gates"], r["checks"], r["warnings"])
    near(r["links"][1]["end_departure_mm"], 1e3 * stray.max(), 0.015, "how far the joint strays")
    near(r["drives"][0]["peak"], abs(torque).max(), 0.015, "crank torque")
    for lk, s in zip(r["links"], stress):
        near(lk["peak_stress_mpa"], s.max() / 1e6, 0.02, lk["link"])


def test_damping_goes_to_the_links_not_to_their_spring():
    """A lever on a soft spring, hit in the middle. Its bending rings at 144 Hz with 1 % damping, although the whole thing
    swings at 3 Hz on the spring and the lever bends sideways at 38 Hz."""
    from flex_reference import struck_lever
    i = 0.02 * 0.01 ** 3 / 12
    t, moment, _ = struck_lever(0.4, STEEL[0] * i, STEEL[1] * 2e-4, 1.0, 6e-4, 500.0, 300.0, 0.002, 0.13, 0.01)
    want = abs(moment).max(axis=1) * 0.005 / i / 1e6
    r = _fx().run(dict(
        links=[bar("lever", [0.4, 0.02, 0.01], joint_axis=[0, 1, 0]),
               dict(name="wheel", mass_kg=1.0, half_extents_m=[0.03, 0.02, 0.03], parent=0, joint_type="fixed", joint_pos_m=[0.4, 0, 0])],
        springs=[dict(link_a=0, link_b=-1, at_a_m=[0.4, 0, 0], at_b_m=[0.4, 0, 0.15], stiffness_n_m=500.0, free_length_m=0.15)],
        loads=[dict(link=0, at_m=[0.2, 0, 0], force_n=[0, 0, 300], t_start_s=0.02, t_end_s=0.022)]),
        0.15, dt_s=5e-5, check=False, samples=3000, gravity=(0, 0, 0))
    near(r["links"][0]["peak_stress_mpa"], want.max(), 0.02, "stress of the blow")
    c = r["series"]["columns"].index("lever.stress_mpa")
    late = max(row[c] for row in r["series"]["rows"] if row[0] >= 0.13)
    near(late, want[t >= 0.11].max(), 0.04, "what still rings 0.11 s later")
    assert any("37.9 Hz" in w and "3.231 Hz" in w for w in r["warnings"]), r["warnings"]


def test_a_blow_has_its_impulse_at_any_step():
    """3 N*s on 1 kg between two steps of the solver."""
    s = dict(links=[dict(bar("bar", [0.4, 0.02, 0.02]), joint_type="prismatic", joint_axis=[0, 0, 1])],
             loads=[dict(link=0, force_n=[0, 0, 1000], t_start_s=0.0113, t_end_s=0.0143)])
    m = s["links"][0]["mass_kg"]
    r = _fx().run(s, 0.2, dt_s=0.002, check=False, gravity=(0, 0, 0), damping_ratio=0.2, samples=100)
    z = [row[1] for row in r["series"]["rows"]]
    near((z[-1] - z[-3]) / 1000 / (r["series"]["rows"][-1][0] - r["series"]["rows"][-3][0]), 3.0 / m, 0.01, "speed after the blow")


# --- buckling, and rods that slide --------------------------------------------------

def _post(part, tall=0.0, aside=0.0, **k):
    """A 20 x 40 x 1200 mm steel post on a lift, under ``part`` of its Euler load, whose centre is ``tall`` above it."""
    p = part * math.pi ** 2 * STEEL[0] * 0.04 * 0.02 ** 3 / 12 / (4 * 1.2 ** 2)
    return dict(links=[bar("post", [0.02, 0.04, 1.2], joint_type="prismatic", joint_axis=[0, 0, 1]),
                       dict(name="load", mass_kg=p / G, half_extents_m=[0.05] * 3, parent=0, joint_type="fixed", joint_pos_m=[0, 0, 1.2],
                            com_m=[aside, 0, tall])],
                drivers=[dict(link=0, mode="position", law={"table": [[-1, 0], [0, 0], [0.5, 0.2], [1, 0.2]], "smooth": True})], **k)


def test_a_post_that_buckles_is_not_called_safe():
    run, k = _fx().run, math.pi / 2
    raises(lambda: run(_post(1.5), 1.0), "post buckles", "1.5 times")
    raises(lambda: run(_post(1.5, aside=0.001), 0.0), "post buckles")
    r = run(_post(0.8, aside=0.001), 0.0)                                            # below it the secant formula holds
    near(r["static"][0]["deflection_mm"], 1 / math.cos(k * math.sqrt(0.8)) - 1, 0.015, "beam-column")
    near(r["checks"]["buckling_load_fraction"], 0.8, 0.005, "how near")
    assert any("% of its buckling load" in w for w in r["warnings"]), r["warnings"]
    # a payload whose centre is 0.4 m above the top buckles it earlier: k h tan(k L) = 1
    lo, hi = 0.0, k / 1.2 - 1e-9
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if mid * 0.4 * math.tan(mid * 1.2) < 1 else (lo, mid)
    top = (lo * 1.2 / k) ** 2
    near(run(_post(0.9 * top, tall=0.4), 0.0)["checks"]["buckling_load_fraction"], 0.9, 0.01, "a tall payload")
    # a deep narrow blade tips over sideways: P = 4.013 sqrt(E I G J) / L^2 (Timoshenko)
    blade = dict(bar("blade", [0.5, 0.003, 0.03], joint_type="fixed"))
    fx = blade["flex"]
    crit = 4.013 * math.sqrt(fx["E"] * fx["Iz"] * fx["G"] * fx["J"]) / 0.25
    push = dict(links=[blade], loads=[dict(link=0, at_m=[0.5, 0, 0], force_n=[0, 0, -0.7 * crit])])
    near(run(push, 0.0, gravity=(0, 0, 0))["checks"]["buckling_load_fraction"], 0.7, 0.03, "sideways")
    push["loads"][0]["force_n"][2] = -1.3 * crit
    raises(lambda: run(push, 0.0, gravity=(0, 0, 0)), "blade buckles")
    # a thrust that turns with the end does not buckle a bar but shakes it apart, from 20.05 E I / L^2 up (Beck)
    jet = bar("jet", [0.5, 0.02, 0.006], joint_type="fixed")

    def thrust(k):
        return run(dict(links=[jet], loads=[dict(link=0, at_m=[0.5, 0, 0], force_n=[-k * jet["flex"]["E"] * jet["flex"]["Iy"] / 0.25, 0, 0], follower=True)]),
                   0.0, gravity=(0, 0, 0))
    assert thrust(19.3)["gated"]
    raises(lambda: thrust(20.8), "jet flutters")


def test_buckling_in_motion():
    post = _post(0.1)
    post["links"][0]["joint_type"], post["drivers"] = "fixed", []
    p = post["links"][1]["mass_kg"] * G / 0.1

    def push(part, until):
        return _fx().run(dict(post, loads=[dict(link=0, at_m=[0, 0, 1.2], force_n=[0, 0, -part * p], t_start_s=0.05, t_end_s=until)]),
                         0.4, dt_s=5e-4, check=False)
    r = push(1.5, 0.3)
    assert r["gates"]["no_buckling"] is False and any("past its buckling load" in w for w in r["warnings"]), (r["checks"], r["warnings"])
    assert 1.6 < r["checks"]["buckling_load_fraction"] < 3.1, r["checks"]          # its own weight, and up to twice a load put on at once
    r = push(1.5, 0.0505)                                                             # a blow too short to bend it
    assert r["gates"]["no_buckling"], (r["checks"], r["warnings"])
    # a press rod under 2.5 times its Euler load: the run cannot go on, and says why
    rod = bar("rod", [0.25, 0.012, 0.006], parent=0, joint_pos_m=[0.03, 0, 0])
    force = 2.5 * math.pi ** 2 * STEEL[0] * 0.012 * 0.006 ** 3 / 12 / 0.25 ** 2
    raises(lambda: _fx().run(dict(
        links=[dict(name="crank", mass_kg=0.2, half_extents_m=[0.015, 0.01, 0.01], com_m=[0.015, 0, 0], joint_axis=[0, -1, 0]), rod,
               dict(name="ram", mass_kg=1.0, half_extents_m=[0.02] * 3, joint_type="prismatic", joint_axis=[1, 0, 0], joint_pos_m=[0.28, 0, 0])],
        loop_closures=[dict(link_a=1, link_b=2, at_a_m=[0.25, 0, 0], at_b_m=[0, 0, 0])], drivers=[dict(link=0, mode="velocity", law=2 * math.pi)],
        loads=[dict(link=2, at_m=[0, 0, 0], force_n=[-force, 0, 0], t_start_s=0.05)]), 0.2), "rod buckles at t = 0.05")


def test_a_rod_through_a_guide():
    """Its overhang grows as it comes out. At each position it is a cantilever from the guide; in motion it is refused."""
    run, i = _fx().run, math.pi * 0.016 ** 4 / 64
    rod = dict(name="rod", mass_kg=1e-3, half_extents_m=[0.25, 0.008, 0.008], com_m=[-0.15, 0, 0], parent=0, joint_type="prismatic",
               joint_axis=[1, 0, 0], joint_pos_m=[0.3, 0, 0], flex=_fx().beam([0.5, 0.016, 0.016], 1e-3, 210e9, shape="round"))
    tele = dict(links=[dict(name="house", mass_kg=2.0, half_extents_m=[0.15, 0.02, 0.02], com_m=[0.15, 0, 0], joint_type="fixed"), rod,
                       dict(name="tool", mass_kg=10.0, half_extents_m=[0.02] * 3, parent=1, joint_type="fixed", joint_pos_m=[0.1, 0, 0])])
    for out in (0.0, 0.3):
        r = run(dict(tele, drivers=[dict(link=1, mode="position", law=out)]), 0.0)["static"][0]
        near(r["stress_mpa"], 98.1 * (0.1 + out) * 0.008 / i / 1e6, 0.005, f"stress, out by {out}")
        near(r["deflection_mm"], 98.1 * (0.1 + out) ** 3 / (3 * 210e9 * i) * 1e3, 0.02, f"sag, out by {out}")
    move = {"table": [[-1, 0], [0, 0], [1.5, 0.3], [2, 0.3]], "smooth": True}
    raises(lambda: run(dict(tele, drivers=[dict(link=1, mode="position", law=move)]), 2.0), "a guide it runs through", "duration_s 0", "initial_mm")
    assert run(dict(tele, drivers=[dict(link=1, mode="position", law=0.3)]), 0.02, check=False)["links"][0]["peak_stress_mpa"] > 95, "parked"
    # held by its end it is carried along, or is it: the way that would draw it through a guide gets a warning
    for way, told in ((0.05, False), (-0.05, True)):
        lift = _post(0.05)
        lift["drivers"][0]["law"] = {"table": [[-1, 0], [0, 0], [0.1, way], [0.2, way]], "smooth": True}
        assert any("carried along by its end" in w for w in run(lift, 0.11, check=False)["warnings"]) is told, way
    # a cart parked along a flexible rail loads it where the cart is
    rail = dict(links=[bar("rail", [0.5, 0.02, 0.02], joint_type="fixed"), dict(name="cart", mass_kg=50.0, half_extents_m=[0.02] * 3, parent=0,
                                                                                joint_type="prismatic", joint_axis=[1, 0, 0], joint_pos_m=[0.1, 0, 0])],
                drivers=[dict(link=1, mode="position", law=0.2)])
    ei, w = 210e9 * 0.02 ** 4 / 12, 7850 * 4e-4 * G
    # and hands it the moment of a load to its side there too, brake and all
    r = dict(rail, links=[rail["links"][0], dict(rail["links"][1], joint_pos_m=[0.1, 0.02, 0.0])], drivers=[dict(link=1, mode="position", law=0.2)])
    near(run(r, 0.0, gravity=(-50 * G / 50, 0, 0))["static"][0]["deflection_mm"], 1e3 * 50 * G * 0.02 * (0.3 ** 2 / 2 + 0.3 * 0.2) / ei, 0.01, "bent by its moment")
    near(run(rail, 0.0)["static"][0]["deflection_mm"], 1e3 * (50 * G * 0.3 ** 2 * 1.2 / (6 * ei) + w * 0.5 ** 4 / (8 * ei)), 0.01, "sag of the rail")


# --- the rigid limit --------------------------------------------------------------

def _against_mujoco(spec, t_end, tol=0.005, **k):
    from ankusdrive.analysis import mbd_mujoco
    r = _fx().run(spec, t_end, damping_ratio=0.0, check=False, samples=1, dt_s=k.pop("dt_s", 1e-3))
    plain = dict(spec, links=[{q: v for q, v in lk.items() if q != "flex"} for lk in spec["links"]])
    m = mbd_mujoco.run(plain, t_end, samples=1)
    for a, b in zip(r["drives"], m["drives"]):
        near(a["peak"], b["peak"], tol, f"drive of {a['link']}")
        near(a["peak_if_rigid"], b["peak"], tol, f"rigid drive of {a['link']}")
    for a, b in zip(r["joints"], m["joints"]):
        near(a["peak_reaction_n"], b["peak_reaction_n"], 2 * tol, f"reaction at {a['link']}")
        if b["peak_bending_moment_nm"] > 0.05:
            near(a["peak_bending_moment_nm"], b["peak_bending_moment_nm"], 2 * tol, f"bending moment at {a['link']}")
        for key in ("max_deg", "min_deg"):
            if key in a:
                assert abs(a[key] - b[key]) < max(0.15, 0.002 * (b["max_deg"] - b["min_deg"])), (a, b)
    for a, b in zip(r["closures"], m["closures"]):
        near(a["peak_force_n"], b["peak_force_n"], 2 * tol, "closing pin")
    return r


def test_stiff_links_give_the_mujoco_answer():
    """100 times stiffer: a slider-crank, a planar loop with every link a beam, and a spatial loop with a ball."""
    if not _has("mujoco"):
        print("    (mujoco absent: not compared)")
        return
    _against_mujoco(slider_crank(60.0, 0.01, 100), 0.2, dt_s=2e-4)
    size = [0.02, 0.01]
    _against_mujoco(dict(
        links=[bar("crank", [0.1, *size], stiffer=100), bar("coupler", [0.28, *size], stiffer=100, parent=0, joint_pos_m=[0.1, 0, 0], initial=0.8),
               bar("rocker", [0.22, *size], stiffer=100, joint_pos_m=[0.3, 0, 0], initial=1.9)],
        loop_closures=[dict(link_a=1, link_b=2, at_a_m=[0.28, 0, 0], at_b_m=[0.22, 0, 0])],
        drivers=[dict(link=0, mode="velocity", law=12.0)]), 0.6)
    _against_mujoco(dict(
        links=[bar("crank", [0.1, 0.01, 0.01], stiffer=100, joint_axis=[0, 0, 1]),
               bar("coupler", [0.35, 0.01, 0.01], stiffer=100, parent=0, joint_type="ball", joint_pos_m=[0.1, 0, 0]),
               bar("rocker", [0.012, 0.012, 0.2], stiffer=100, joint_axis=[1, 0, 0], joint_pos_m=[0.2, 0.3, 0])],
        loop_closures=[dict(link_a=1, link_b=2, at_a_m=[0.35, 0, 0], at_b_m=[0, 0, 0.2])],
        drivers=[dict(link=0, mode="velocity", law=5.0)]), 0.6)


def test_a_two_joint_arm_with_a_payload_and_a_spring():
    if not _has("mujoco"):
        print("    (mujoco absent: not compared)")
        return
    _against_mujoco(dict(
        links=[bar("upper", [0.3, 0.02, 0.02], ALU, 100, joint_axis=[0, 0, 1]),
               bar("fore", [0.25, 0.015, 0.015], ALU, 100, parent=0, joint_axis=[0, 1, 0], joint_pos_m=[0.3, 0, 0], stiffness=2.0, damping=0.02),
               dict(name="load", mass_kg=0.5, half_extents_m=[0.02] * 3, parent=1, joint_type="fixed", joint_pos_m=[0.25, 0, 0])],
        drivers=[dict(link=0, mode="position", law={"amplitude": 0.5, "freq_hz": 2, "phase_deg": 0}),
                 dict(link=1, mode="torque", law=-1.6)]), 0.4, tol=0.01)


def test_gears_slides_and_loads_match_the_rigid_engine():
    if not _has("mujoco"):
        print("    (mujoco absent: not compared)")
        return
    size, up = [0.02, 0.02], dict(joint_axis=[0, 0, 1])
    _against_mujoco(dict(links=[bar("pinion", [0.2, *size], ALU, 100, **up), bar("wheel", [0.3, *size], ALU, 100, joint_pos_m=[0.6, 0, 0], initial=0.4, **up)],
                         gears=[dict(link_a=0, link_b=1, ratio=2.5)],
                         drivers=[dict(link=0, mode="velocity", law={"amplitude": 6.0, "freq_hz": 3, "phase_deg": 0})]), 0.4)
    cart = dict(name="cart", mass_kg=1.0, half_extents_m=[0.05] * 3, joint_type="prismatic", joint_axis=[1, 0, 0])
    _against_mujoco(dict(links=[cart, bar("mast", [0.02, 0.4, 0.01], ALU, 100, parent=0, joint_type="fixed", joint_pos_m=[0, 0.05, 0])],
                         drivers=[dict(link=0, mode="position", law={"amplitude": 0.05, "freq_hz": 3, "phase_deg": 90})]), 0.4)
    # a rack against a spring, its pinion a flexible lever: all of it goes through the rack's guide
    _against_mujoco(dict(links=[bar("lever", [0.2, *size], ALU, 100, **up), dict(cart, stiffness=800.0, damping=3.0, joint_pos_m=[0, 0.3, 0])],
                         gears=[dict(link_a=0, link_b=1, ratio=-1 / 0.02)],
                         drivers=[dict(link=0, mode="position", law={"amplitude": 1.5, "freq_hz": 3, "phase_deg": 90})]), 0.4)
    _against_mujoco(dict(links=[bar("flap", [0.3, *size], ALU, 100, **up)], loads=[
        dict(link=0, at_m=[0.3, 0, 0], force_n=[0, 2, 0], follower=True), dict(link=0, torque_nm=[0, 0, 0.05])]), 0.3)


# --- it says when it cannot be trusted ---------------------------------------------

def test_gates_can_fail():
    arm = dict(links=[bar("arm", [0.5, 0.008, 0.03], ALU, joint_axis=[0, 0, 1])], drivers=[dict(link=0, mode="position", law={
        "table": [[-1, 0], [0, 0], [0.3, 1.57], [0.6, 1.57]], "smooth": True})])
    r = _fx().run(arm, 0.6, dt_s=0.004)
    assert r["gates"]["time_step"] is False and r["gated"] is False, r["checks"]
    assert any("Halving the step" in w for w in r["warnings"]), r["warnings"]
    r = _fx().run(arm, 0.6, check=False)
    assert r["gated"] is False, "an unchecked run is not a gated one"
    soft = dict(links=[dict(bar("strip", [0.3, 0.02, 0.004], (2e9, 1200.0)), joint_type="fixed")],
                loads=[dict(link=0, at_m=[0.3, 0, 0], force_n=[0, 0, -20])])
    soft["links"][0]["flex"]["yield"] = 40e6
    r = _fx().run(soft, 0.1)
    assert r["gates"]["small_strain"] is False and r["gated"] is False, r["links"]
    assert any("yield" in w for w in r["warnings"]) and r["links"][0]["safety_factor"] < 1, r["warnings"]
    r = _fx().run(dict(links=[bar("stub", [0.05, 0.012, 0.012], joint_type="fixed")]), 0.01)
    assert r["gates"]["slender"] is False and r["gated"] is False


def test_a_static_answer_is_judged_too():
    """Yield, strain, slenderness and element count, as for a run."""
    e = [0.4, 0, 0]
    alu = bar("bar", [0.4, 0.01, 0.01], ALU, joint_type="fixed")
    alu["flex"]["yield"] = 276e6
    r = _fx().run(dict(links=[alu], loads=[dict(link=0, at_m=e, force_n=[0, 0, -500])]), 0.0)
    assert r["static"][0]["safety_factor"] < 0.3 and any("past its yield" in w for w in r["warnings"]), r
    assert r["gates"]["small_strain"] is False and r["gated"] is False, r["gates"]
    r = _fx().run(dict(links=[bar("stub", [0.062, 0.02, 0.02], joint_type="fixed")], loads=[dict(link=0, at_m=[0.062, 0, 0], force_n=[0, 0, -3000])]), 0.0)
    assert r["gates"]["slender"] is False and r["gated"] is False and any("fem_solve" in w for w in r["warnings"]), r
    r = _fx().run(dict(links=[alu], loads=[dict(link=0, at_m=e, force_n=[0, 0, -20])]), 0.0)
    assert r["gated"] and not r["warnings"], (r["gates"], r["warnings"])
    near(r["static"][0]["safety_factor"], 276 / (20 * 0.4 * 6 / 1e-6 / 1e6 + 2700 * 1e-4 * G * 0.08 * 6), 0.01, "safety factor")


def test_reactions_are_in_the_gate():
    """An undamped step load: stress and bend settle, the reaction does not."""
    r = _fx().run(dict(links=[bar("b", [0.4, 0.02, 0.01], ALU, joint_type="fixed")], loads=[
        dict(link=0, at_m=[0.4, 0, 0], force_n=[0, 0, -50], t_start_s=0.01)]), 0.05, dt_s=1e-4, damping_ratio=0.0, gravity=(0, 0, 0))
    assert r["gates"]["elements"] and r["gates"]["time_step"], r["checks"]
    assert r["gates"]["reactions"] is False and r["gated"] is False and any("reaction" in w for w in r["warnings"]), r["checks"]


def test_a_shaft_that_only_twists():
    """Its end stays where it is, and the joint of its disc bears no bending: neither may upset the answer or its gate."""
    shaft = dict(bar("shaft", [0.4, 0.01, 0.01], joint_type="fixed"), flex=_fx().beam([0.4, 0.01, 0.01], 0.2466, 210e9, shape="round"), mass_kg=0.2466)
    disc = dict(name="disc", mass_kg=2.0, half_extents_m=[0.01, 0.05, 0.05], parent=0, joint_type="fixed", joint_pos_m=[0.4, 0, 0])
    r = _fx().run(dict(links=[shaft, disc], loads=[dict(link=1, torque_nm=[5, 0, 0], t_start_s=0.01)]), 0.03, gravity=(0, 0, 0), damping_ratio=0.0)
    assert r["gated"] and r["links"][0]["after_stop"]["amplitude_mm"] < 1e-6, (r["checks"], r["links"])
    twice = 2 * 5 * 0.005 / (math.pi * 0.01 ** 4 / 32) * math.sqrt(3) / 1e6           # a torque put on at once; the disc is the inertia
    near(r["links"][0]["peak_stress_mpa"], twice, 0.02, "stress")
    # an arm held level by its motor: nothing moves, the load's joint bears no moment
    arm = bar("arm", [0.4, 0.02, 0.02], ALU)
    load = dict(name="load", mass_kg=1.0, half_extents_m=[0.01] * 3, parent=0, joint_type="fixed", joint_pos_m=[0.4, 0, 0])
    r = _fx().run(dict(links=[arm, load], drivers=[dict(link=0, mode="torque", law=G * (arm["mass_kg"] * 0.2 + 0.4))]), 0.1)
    assert r["gated"] and not r["warnings"], (r["checks"], r["warnings"])


def test_a_falling_link_has_no_swing():
    """Only a pose in balance has frequencies of its weight: a hanging bar swings, a thrown or falling one does not."""
    bend = 22.3733 / (2 * math.pi) * math.sqrt(ALU[0] * 0.01 ** 2 / 12 / ALU[1]) / 0.16
    r = _fx().run(dict(links=[bar("bar", [0.4, 0.01, 0.02], ALU, joint_type="free")]), 0.02)
    near(r["natural_frequencies"][0]["hz"], bend, 0.01, "free at both ends")
    assert r["gated"] and not r["warnings"], (r["checks"], r["warnings"])
    down = dict(bar("bar", [0.4, 0.01, 0.02], ALU), initial=math.pi / 2, joint_axis=[0, 1, 0])
    near(_fx().run(dict(links=[down]), 0.0)["natural_frequencies"][0]["hz"], math.sqrt(1.5 * G / 0.4) / (2 * math.pi), 0.002, "a hanging bar")
    level = _fx().run(dict(links=[dict(down, initial=0.0)]), 0.0)["natural_frequencies"][0]["hz"]
    near(level, 1.87510407 ** 2 / (2 * math.pi) * math.sqrt(ALU[0] * 0.01 ** 2 / 12 / ALU[1]) / 0.16, 0.01, "let go level, it only bends, sideways first")


def test_a_motor_already_on_at_rest_is_pointed_out():
    arm = bar("arm", [0.5, 0.008, 0.03], ALU, joint_axis=[0, 0, 1], joint_type="fixed", parent=0)
    hub = dict(name="hub", mass_kg=1.0, half_extents_m=[0.04, 0.04, 0.02])

    def told(law, **k):
        r = _fx().run(dict(links=[dict(hub, **k), arm], drivers=[dict(link=0, mode="torque", law=law)]), 0.06, check=False, gravity=(0, 0, 0))
        return any("already on" in w for w in r["warnings"]), r["links"][0]["peak_deflection_mm"]
    on, late = told(2.0), told({"table": [[0, 0], [0.01, 0], [0.0101, 2], [1, 2]]})
    assert on[0] and not late[0] and late[1] > 1.7 * on[1], (on, late)
    assert not told(2.0, initial_rate=3.0)[0], "a mechanism under way has been running"


def test_a_section_must_fit_its_box():
    beam = _fx().beam
    raises(lambda: beam([0.4, 0.01, 0.02], 1.0, 7e10, area_m2=2e-3, i_m4=[1e-6, 1e-6], j_m4=1e-6), "area_mm2", "solid bar")
    raises(lambda: beam([0.4, 0.01, 0.02], 1.0, 7e10, area_m2=1e-4, i_m4=[1e-6, 1e-9], j_m4=1e-9), "i_mm4 about y", "solid bar")
    raises(lambda: beam([0.4, 0.01, 0.02], 1.0, 7e10, area_m2=1e-4, i_m4=[4e-9, 1e-9], j_m4=8e-9), "j_mm4", "solid bar")
    raises(lambda: beam([0.4, 0.01, 0.02], 1.0, 7e10, area_m2=2e-4, i_m4=[1.6667e-9, 1.6667e-9], j_m4=4e-9), "too small", "x, y, z order")
    raises(lambda: beam([0.4, 0.01, 0.02], 1.0, 7e10, yield_pa=-5e6), "yield")
    for axis in range(3):                                # an I-profile, 40 high: right, and with its two values swapped
        size = [0.02] * 3
        size[axis] = 0.6
        up = (axis + 1) % 3                              # its height, a local y
        size[up] = 0.04
        a, strong, weak, j = 2e-3 * 0.02 * 2 + 0.036 * 1.5e-3, (0.02 * 0.04 ** 3 - 0.0185 * 0.036 ** 3) / 12, 2 * 2e-3 * 0.02 ** 3 / 12, 1.5e-10
        two = [strong if k == (axis + 2) % 3 else weak for k in range(3) if k != axis]
        fx = beam(size, 1.0, 2e11, area_m2=a, i_m4=two, j_m4=j)
        near(fx["Iz"], strong, 1e-9)
        raises(lambda: beam(size, 1.0, 2e11, area_m2=a, i_m4=two[::-1], j_m4=j), "i_mm4 about")


def test_what_it_does_not_simulate_is_refused():
    run, arm = _fx().run, bar("arm", [0.4, 0.01, 0.02])
    raises(lambda: run(dict(links=[{k: v for k, v in arm.items() if k != "flex"}]), 1.0), "no link is flexible")
    raises(lambda: run(dict(links=[arm], self_collision=True), 1.0), "contact", "mechanism_simulate_submit")
    raises(lambda: run(dict(links=[dict(arm, limits=[0, 1])]), 1.0), "stops", "arm")
    raises(lambda: run(dict(links=[dict(arm, dry_friction=0.1)]), 1.0), "dry friction")
    raises(lambda: run(dict(links=[arm], drivers=[dict(link=0, mode="velocity", law=1.0, max_force=1.0)]), 1.0), "stalls")
    raises(lambda: run(dict(links=[arm], loads=[dict(link=0, at_m=[0.5, 0, 0], force_n=[0, 0, 1])]), 1.0), "loads[0]", "beyond its end")
    raises(lambda: run(dict(links=[arm, dict(name="cart", mass_kg=1.0, half_extents_m=[0.01] * 3, parent=0, joint_type="prismatic",
                                             joint_axis=[1, 0, 0], joint_pos_m=[0.2, 0, 0])]), 1.0), "slides along a flexible link")
    raises(lambda: _fx().beam([0.02, 0.01, 0.01], 1.0, 2e11), "under 3 times")
    raises(lambda: _fx().beam([0.4, -0.01, -0.01], 1.0, 2e11), "box_mm must be > 0")
    across = dict(arm, com_m=[0, 0.2, 0])
    raises(lambda: run(dict(links=[across]), 0.0), "its joint is 200 mm to the side")
    raises(lambda: run(dict(links=[arm], loads=[dict(link=0, at_m=[0.4, 0.3, 0], force_n=[0, 0, 1])]), 0.0), "loads[0] is 300 mm", "joint_type 'fixed'")
    locked = slider_crank(10.0)
    locked["links"][2]["joint_pos_m"] = [CRANK + ROD, 0, 0.27]
    raises(lambda: run(locked, 0.7), "jams at t =")


def test_the_tool_takes_the_links_of_the_rigid_one():
    """Through the worker: units, materials, and the refusals that name the way out."""
    from ankusdrive.client import Worker, WorkerError
    links = [{"name": "arm", "box_mm": [400, 10, 20], "com_mm": [200, 0, 0], "joint_axis": [0, 0, 1], "material": "AL6061-T6", "flexible": True}]
    with Worker() as c:
        def ask(tool, **a):
            job = c.call(tool, **a)
            for _ in range(600):
                s = c.call("job_result", job_id=job["job_id"])
                if s["status"] != "running":
                    return s["result"]
                time.sleep(0.1)
            raise AssertionError(f"{tool} did not finish")

        def refused(tool, *words, **a):
            try:
                c.call(tool, **a)
            except WorkerError as e:
                assert all(w in str(e) for w in words), e
                return
            raise AssertionError(f"{tool} accepted {a}")
        r = ask("mechanism_flex_submit", links=links, duration_s=0, drivers=[{"link": 0, "angle_deg": 0}])
        near(r["natural_frequencies"][0]["hz"], 1.87510407 ** 2 / (2 * math.pi) * math.sqrt(68.9e9 * 1e-4 / 12 / 2700) / 0.16, 0.01, "from the card")
        tube = [dict(links[0], box_mm=[400, 20, 20], flexible={"shape": "round", "wall_mm": 2})]
        r = ask("mechanism_flex_submit", links=tube, duration_s=0, drivers=[{"link": 0, "angle_deg": 0}])
        i, a = math.pi / 4 * (0.01 ** 4 - 0.008 ** 4), math.pi * (0.01 ** 2 - 0.008 ** 2)
        near(r["static"][0]["deflection_mm"], 1e3 * 2700 * a * G * 0.4 ** 4 / (8 * 68.9e9 * i), 0.015, "a tube weighs what its wall does")
        refused("mechanism_simulate_submit", "mechanism_flex_submit", links=links)
        refused("mechanism_flex_submit", "material", links=[dict(links[0], material=None, mass_g=200)])
        refused("mechanism_flex_submit", "wall_mm", links=[dict(links[0], flexible={"wall": 2})])
        # an empty object is the same solid bar: two of them end to end are one of 800 mm
        half = dict(links[0], joint_type="fixed", flexible={})
        r = ask("mechanism_flex_submit", links=[half, dict(half, name="end", parent=0, joint_at_mm=[400, 0, 0], flexible=True)], duration_s=0)
        near(r["natural_frequencies"][0]["hz"], 1.87510407 ** 2 / (2 * math.pi) * math.sqrt(68.9e9 * 1e-4 / 12 / 2700) / 0.64, 0.01, "both halves bend")
        assert len(r["static"]) == 2, r["static"]
        refused("mechanism_simulate_submit", "mechanism_flex_submit", links=[half])
        refused("mechanism_flex_submit", "com_mm", links=[{k: v for k, v in links[0].items() if k != "com_mm"}])
        refused("mechanism_flex_submit", "yield", links=[dict(links[0], flexible={"yield_mpa": -5})])
        refused("mechanism_flex_submit", "links[0]: youngs_mpa = 6.89e+10 MPa is not physical", links=[dict(links[0], flexible={"youngs_mpa": 6.89e10})])
        refused("mechanism_flex_submit", "yield_mpa = 2.76e+08 MPa is not physical", links=[dict(links[0], flexible={"yield_mpa": 2.76e8})])
        refused("mechanism_flex_submit", "g/cm3 is not physical", links=[dict(links[0], density_g_cm3=2700)])
        still = dict(duration_s=0, drivers=[{"link": 0, "angle_deg": 0}])
        for given, word in ((dict(flexible={"youngs_mpa": 68.9}), "youngs_mpa = 68.9 MPa is 0.001 times"), (dict(flexible={"yield_mpa": 0.276}), "yield_mpa = 0.276 MPa"),
                            (dict(flexible={"youngs_mpa": 72000, "yield_mpa": 200}), None)):
            r = ask("mechanism_flex_submit", links=[dict(links[0], **given)], **still)
            assert r["gated"] is (word is None) and (not word or any(word in w for w in r["warnings"])), (given, r["warnings"])
        refused("mechanism_flex_submit", "solid bar", links=[dict(links[0], flexible={"area_mm2": 2000, "i_mm4": [1e6, 1e6], "j_mm4": 1e6})])
        refused("mechanism_flex_submit", "cannot be flexible yet", links=[{"handle": "Body", "material": "AL6061-T6", "flexible": True}])
        r = ask("mechanism_flex_submit", links=[dict(links[0], mass_g=1200)], duration_s=0, drivers=[{"link": 0, "angle_deg": 0}])
        assert any("joint_type 'fixed'" in w for w in r["warnings"]), r["warnings"]


# --- questions no real bar answers ----------------------------------------------

def _bar_why(e=210e9, rho=7850.0, sy=None):
    b = [0.4, 0.01, 0.01]
    return _fx()._bar_doubts(dict(links=[dict(name="b", flex=_fx().beam(b, rho * 4e-5, e, yield_pa=sy))]))


def test_real_solids_raise_no_doubt():
    for name, e, rho, sy in (("steel", 210e9, 7850, 350e6), ("music wire", 207e9, 7850, 2200e6), ("lead", 16e9, 11340, 12e6),
                             ("tungsten", 400e9, 19300, 750e6), ("carbon fibre", 230e9, 1800, 4900e6), ("titanium", 114e9, 4430, 880e6),
                             ("PTFE", 0.5e9, 2200, 23e6), ("rubber", 5e6, 1200, 20e6), ("balsa", 3e9, 150, 20e6), ("polyethylene", 0.2e9, 920, 10e6),
                             ("ferrite rubber", 20e6, 3700, None), ("drawn nylon", 5e9, 1140, 900e6)):
        assert not _bar_why(e, rho, sy), (name, _bar_why(e, rho, sy))


def test_what_no_solid_is_is_named():
    for (e, rho, sy), word in (((2.1e17, 7850, None), "youngs_mpa = 2.1e+11 MPa is not physical"), ((210e9, 7850, 3.5e14), "yield_mpa = 3.5e+08 MPa is not physical"),
                               ((210e6, 7850, None), "nothing as dense"), ((210e9, 7.85, None), "7.85 kg/m3 is not physical"),
                               ((69e6, 2000, 276e6), "half its modulus")):
        assert any(word in w for w in _bar_why(e, rho, sy)), (word, _bar_why(e, rho, sy))


def test_yield_is_judged():
    fx, said = _fx(), []
    b = fx.beam([0.4, 0.01, 0.01], 0.3, 210e9, yield_pa=350e6)
    free = fx.beam([0.4, 0.01, 0.01], 0.3, 210e9)

    def judge(f, stress, before=0.0):
        said.clear()
        return fx._judge(f, "b", {}, stress, stress / f["E"], 0.01, said, before)[2]
    assert judge(b, 349e6) is True and not said and judge(b, 351e6) is False and "past its yield" in said[0]
    assert judge(b, 200e6, 400e6) is False and "settle_s" in said[0]
    # none given: a metal at 0.5 % strain has yielded; a plastic at 0.9 % has not
    assert judge(free, 1.04e9) is None and not said and judge(free, 1.06e9) is False and "no yield_mpa" in said[0]
    assert judge(fx.beam([0.4, 0.01, 0.01], 0.05, 2.3e9), 0.009 * 2.3e9) is None and not said
    assert [fx._all(x) for x in ([True, True], [True, None], [None, False], [])] == [True, None, False, True]


def test_a_bar_with_nothing_on_it_has_an_answer():
    r = _fx().run(dict(links=[bar("bar", [0.4, 0.01, 0.01], joint_type="fixed")]), 0.02, gravity=(0, 0, 0))
    assert r["gated"] and r["links"][0]["peak_stress_mpa"] < 1e-9, (r["links"], r["warnings"])


def test_a_pulse_its_steps_jump_over_is_named():
    pulse = dict(table=[[0, 0], [.013, 0], [.014, 2], [.015, 0], [.1, 0]])
    s = dict(links=[bar("bar", [0.2, 0.02, 0.02])], drivers=[dict(link=0, mode="torque", law=pulse)])
    r = _fx().run(s, 0.1, dt_s=0.01, gravity=(0, 0, 0))
    assert r["gated"] is False and r["gates"]["time_step"] is False and any("jump over what drives bar" in w for w in r["warnings"]), r["warnings"]


def test_past_its_yield_is_not_gated():
    """At rest and for a moment in motion; just under it stays gated."""
    def bent(newtons, seconds=0.0, sy=350e6, **k):
        b = bar("bar", [0.4, 0.01, 0.01], joint_type="fixed")
        b["flex"]["yield"] = sy
        return _fx().run(dict(links=[b], loads=[dict(link=0, at_m=[0.4, 0, 0], force_n=[0, 0, -newtons], **k)]), seconds)
    r = bent(500)
    assert r["gates"]["within_yield"] is False and r["gates"]["small_strain"] and r["gated"] is False, r["gates"]
    r = bent(139)
    assert r["gated"] and r["gates"]["within_yield"] and not r["warnings"] and r["static"][0]["safety_factor"] < 1.05, (r["static"], r["warnings"])
    r = bent(150, 0.1, t_start_s=0.02, t_end_s=0.03)
    assert r["gates"]["within_yield"] is False and r["gated"] is False, (r["links"], r["gates"])
    r = bent(150, 0.1, 900e6, t_start_s=0.02, t_end_s=0.03)
    assert r["gates"]["within_yield"] and r["links"][0]["safety_factor"] > 1, r["links"]


BY_HAND = (test_real_solids_raise_no_doubt, test_what_no_solid_is_is_named, test_yield_is_judged)


# --- runner -------------------------------------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    tests = _discover()
    if not _has("exudyn"):
        tests = [(fn.__name__, fn) for fn in BY_HAND if _has("numpy")]
        print("  SKIP all but {} of test_mbd_flex: exudyn not installed (pip install 'ankusdrive[mbd_flex]')".format(len(tests)))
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
