"""
Bolt preload, bearing loads, springs and ties: ankusdrive/ccx_joint.py and the fem_* tools on it.

Pure (always run): the loads and equations on a hand-made mesh, and the .dat reading.
Live (skip when freecadcmd or ccx is absent): joints against hand calculations and, for the bolted
plates and the loaded hole, against models of other solvers whose numbers are written here.

Run:  python3 tests/test_fem_joints.py
"""
import math
import sys
import time
import traceback
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker, ccx_deck, ccx_joint, solvers  # noqa: E402
from ankusdrive.client import FREECADCMD  # noqa: E402

STEEL = {"Name": "Steel", "YoungsModulus": "210000 MPa", "PoissonRatio": "0.30", "Density": "7850 kg/m^3",
         "ThermalConductivity": "50 W/m/K", "SpecificHeat": "490 J/kg/K", "ThermalExpansionCoefficient": "12e-6 1/K"}
E = 210000.0


def _live():
    if Path(FREECADCMD).exists() and solvers.ccx_bin():
        return True
    print("    SKIP — freecadcmd or ccx not found")
    return False


def _near(got, want, tol):
    assert abs(got - want) <= tol * abs(want), f"{got} is not {want} within {tol:.1%}"


def _raises(text, fn, *a, **k):
    try:
        fn(*a, **k)
    except Exception as e:  # noqa: BLE001
        assert text in str(e), f"{text!r} not in {e}"
        return
    raise AssertionError(f"accepted; expected an error naming {text!r}")


# --- without FreeCAD ----------------------------------------------------------

_KUHN = [(0, 1, 3, 7), (0, 3, 2, 7), (0, 2, 6, 7), (0, 6, 4, 7), (0, 4, 5, 7), (0, 5, 1, 7)]


class Bar:
    """A quadratic tet mesh of an nx x ny x nz block of cubes, as FreeCAD would write its deck."""

    def __init__(self, n=(1, 1, 4), size=5.0, at=(0, 0, 0), first=1, element=1):
        self.nodes, self.elems, ids = {}, {}, {}

        def node(p):
            if p not in ids:
                ids[p] = first + len(ids)
                self.nodes[ids[p]] = [at[i] + size * p[i] / 2 for i in range(3)]
            return ids[p]
        for i in range(n[0]):
            for j in range(n[1]):
                for k in range(n[2]):
                    c = [(2 * (i + a), 2 * (j + b), 2 * (k + d)) for d in (0, 1) for b in (0, 1) for a in (0, 1)]
                    for t in _KUHN:
                        p = [c[q] for q in t]
                        mids = [tuple((u + v) // 2 for u, v in zip(p[a], p[b]))
                                for a, b in ((0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3))]
                        self.elems[element + len(self.elems)] = [node(q) for q in p + mids]

    def faces(self, axis, value):
        out = []
        for e, ns in self.elems.items():
            for f, at in ccx_deck._FACES.items():
                if all(abs(self.nodes[ns[i]][axis] - value) < 1e-9 for i in at):
                    out.append((e, f))
        return out

    def on(self, axis, value):
        return [n for n, x in self.nodes.items() if abs(x[axis] - value) < 1e-9]


def _deck(*bars, sets=None, step="*CLOAD\n"):
    nodes = "".join(f"{n}, {x}, {y}, {z}\n" for b in bars for n, (x, y, z) in b.nodes.items())
    elems = "".join(f"{e}, " + ", ".join(map(str, ns)) + "\n" for b in bars for e, ns in b.elems.items())
    held = "".join(f"*NSET,NSET={k}\n" + "".join(f"{n},\n" for n in v) for k, v in (sets or {}).items())
    return (f"*Node, NSET=Nall\n{nodes}*Element, TYPE=C3D10, ELSET=Evolumes\n{elems}*ELSET, ELSET=Eall\nEvolumes\n{held}"
            "*MATERIAL, NAME=M\n*ELASTIC\n210000, 0.3\n*DENSITY\n7.85e-9\n*SOLID SECTION, ELSET=Eall, MATERIAL=M\n"
            f"*STEP\n*STATIC\n1.0,1.0,1e-05,1.0\n*BOUNDARY\nFixed,1,3\n{step}*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")


def test_springs_carry_the_exact_force_and_moment():
    bar = Bar((2, 3, 1))
    deck = ccx_deck.read(_deck(bar))
    got = ccx_joint.spring_nodes(deck, bar.faces(2, 5.0))
    xy = np.array([deck["nodes"][n][:2] for n, _, _ in got])
    share = np.array([s for _, s, _ in got])
    assert abs(share.sum() - 1) < 1e-12 and (share > 0).all()
    assert np.allclose(share @ xy, [5.0, 7.5])
    # second moments of the 10 x 15 face: a rigid tilt gets the exact moment back
    assert np.allclose(share @ (xy - [5.0, 7.5]) ** 2, [100 / 12, 225 / 12])
    assert all(np.allclose(way, [0, 0, -1]) for _, _, way in got), "the normal points into the part"


def test_a_tie_follows_every_linear_field_across_unlike_meshes():
    low, top = Bar((2, 2, 1)), Bar((3, 3, 1), size=10 / 3, at=(0, 0, 5), first=1000, element=1000)
    deck = ccx_deck.read(_deck(low, top))
    tied, face = ccx_joint.tie_nodes(deck, top.faces(2, 5.0), low.faces(2, 5.0), 0.1)
    assert len(tied) == len(face) == 49
    for n, on in tied.items():
        assert np.allclose(sum(w * np.array(deck["nodes"][m]) for m, w in on), deck["nodes"][n])
    # moved 0.5 mm sideways, the nodes over the edge stay free
    off = Bar((3, 3, 1), size=10 / 3, at=(0.5, 0, 5), first=1000, element=1000)
    tied, face = ccx_joint.tie_nodes(ccx_deck.read(_deck(low, off)), off.faces(2, 5.0), low.faces(2, 5.0), 0.1)
    assert len(tied) == 42


def test_a_cut_shank_has_twins_on_one_side_and_a_locked_second_step():
    bar = Bar((1, 1, 4))
    text = _deck(bar, sets={"Fixed": bar.on(2, 0.0) + bar.on(2, 20.0)}, step="*CLOAD\n1,1,3\n")
    bolt = {"kind": "bolt_preload", "name": "Bolt", "force": 1000.0, "axis": [0, 0, 1], "point": [2.5, 2.5, 0],
            "radius": 4.0, "span": (0.0, 20.0)}
    out, info = ccx_joint.edit(text, ccx_deck.read(text), [bolt], {"Fixed": [0, 1, 2]}, True)
    deck = ccx_deck.read(out)
    twins = deck["nsets"]["ADBOLT1"]
    where = {tuple(deck["nodes"][n]) for n in twins}
    assert len(twins) == len(where) == 9 and len({z for _, _, z in where}) == 1
    used = [set(ns) for ns in deck["elems"].values()]
    old = {n for n in bar.nodes if tuple(bar.nodes[n]) in where}
    assert not any(ns & old and ns & set(twins) for ns in used), "an element holds both halves together"
    assert out.count("*STEP") == 2 and "*BOUNDARY, FIXED" in out.split("*END STEP")[1]
    assert "1,1,3" not in out.split("*END STEP")[0].split("*STEP")[1], "the load belongs to the second step"
    # nothing to put on after the preload: one step
    out, _ = ccx_joint.edit(text, ccx_deck.read(text), [bolt], {"Fixed": [0, 1, 2]}, False)
    assert out.count("*STEP") == 1
    # an end that nothing holds cannot take the force
    text = _deck(bar, sets={"Fixed": bar.on(2, 0.0)})
    _raises("held by nothing", ccx_joint.edit, text, ccx_deck.read(text), [bolt], {"Fixed": [0, 1, 2]}, False)
    # nor can a shank that is bonded over its whole length
    text = _deck(bar, sets={"Fixed": list(bar.nodes)})
    _raises("nowhere to tighten", ccx_joint.edit, text, ccx_deck.read(text), [bolt], {"Fixed": [0, 1, 2]}, False)


def test_a_part_nothing_holds_is_found():
    low, top = Bar((1, 1, 1)), Bar((1, 1, 1), at=(0, 0, 5), first=1000, element=1000)
    text = _deck(low, top, sets={"Fixed": low.on(2, 0.0)})
    _out, info = ccx_joint.edit(text, ccx_deck.read(text), [], {"Fixed": [0, 1, 2]}, True)
    assert info["adrift"][0] >= 1000
    tie = {"kind": "tie", "name": "Tie", "slave": top.faces(2, 5.0), "master": low.faces(2, 5.0), "reach": 0.1}
    _out, info = ccx_joint.edit(text, ccx_deck.read(text), [tie], {"Fixed": [0, 1, 2]}, True)
    assert "adrift" not in info
    _raises("", ccx_joint.edit, text, ccx_deck.read(text), [{"kind": "glue"}], {}, True)


def test_supports_and_loads_stay_on_their_own_part():
    text = ("*NSET,NSET=Fixed\n1,\n2,\n5,\n*STEP\n*CLOAD\n** node loads on shape: Box001:Face5\n2,3,1\n5,3,1\n"
            "*DLOAD\n** Pressure.Box001:Face5\n1,P1,2\n2,P1,2\n*END STEP\n")
    elems = {1: [1, 2, 3, 4], 2: [5, 6, 7, 8]}
    out = ccx_deck.keep_parts(text, elems, {"Fixed": {1, 2, 3, 4}}, {("Box001", "Face5"): {5, 6, 7, 8}})
    assert out == ("*NSET,NSET=Fixed\n1,\n2,\n*STEP\n*CLOAD\n** node loads on shape: Box001:Face5\n5,3,1\n"
                   "*DLOAD\n** Pressure.Box001:Face5\n2,P1,2\n*END STEP\n")


def test_forces_add_up_to_what_was_asked():
    text = ("** constraints force node loads\n** A\n*CLOAD\n** node loads on shape: Box:Face1\n1,1,3\n2,1,3\n2,2,8\n\n\n"
            "** B\n*CLOAD\n3,3,-1\n\n\n\n" + "*" * 59 + "\n** outputs\n1,1,3\n")
    out = ccx_deck.whole_forces(text, [20.0, 5.0])
    assert out == text.replace("1,1,3\n2,1,3\n2,2,8", "1,1,6\n2,1,6\n2,2,16", 1).replace("3,3,-1", "3,3,-5")
    assert ccx_deck.whole_forces(text, [20.0]) == text, "a deck it does not recognise is left alone"


# --- through FreeCAD and ccx --------------------------------------------------

class Study:
    """fem_solve calls on boxes (Face1/2 are x min/max, 3/4 y, 5/6 z) and cylinders."""

    def __init__(self, w):
        self.w = w
        w.call("new_document", name="t")

    def c(self, tool, /, **a):
        return self.w.call(tool, _timeout=600, **a)

    def box(self, x, y, z, at=(0, 0, 0)):
        return self.c("add_primitive", kind="box", w=x, d=y, h=z, placement=list(at))["handle"]

    def rod(self, r, h, z=0.0):
        return self.c("add_primitive", kind="cylinder", r=r, h=h, placement=[0, 0, z])["handle"]

    def cut(self, a, b, op="cut"):
        return self.c("boolean_op", op=op, base=a, tool=b)["handle"]

    def face(self, h, z=None, r=None):
        for f in self.c("list_faces", handle=h):
            if r is not None and f["kind"] == "cylindrical" and abs(f["radius"] - r) < 1e-6 or \
                    z is not None and f["kind"] == "planar" and abs(f["centroid"][2] - z) < 1e-6 \
                    and abs(f["normal"][2]) > 0.99:
                return {"handle": h, "face": f["index"]}
        raise KeyError((h, z, r))

    def solve(self, bodies, conditions, size=None, material=STEEL, **a):
        if size:
            a["char_length"] = [size]
        return self.c("fem_solve", bodies=bodies, materials=material, conditions=conditions, **a)


def K(kind, *refs, **a):
    return {"kind": kind, "refs": list(refs), **a}


def F(handle, n):
    return {"handle": handle, "face": n}


def test_a_bolt_shares_the_load_by_stiffness_until_the_joint_opens():
    """Two sleeves and a rod between stiff discs, without Poisson's ratio: springs in parallel, exactly."""
    if not _live():
        return
    soft = {**STEEL, "PoissonRatio": "0"}
    stiff = {**soft, "YoungsModulus": "210000000 MPa"}
    share = 25.0 / (25.0 + 64.0)                       # rod r 5 against sleeves 6 to 10
    with Worker() as w:
        for load in (8000.0, 16000.0):
            s = Study(w)
            low, top = (s.cut(s.rod(10, 20, z), s.rod(6, 20, z)) for z in (0, 20))
            rod, foot, head = s.rod(5, 40), s.rod(10, 5, -5), s.rod(10, 5, 40)
            r = s.solve([low, top, rod, foot, head], [
                K("tie", s.face(low, 0), s.face(foot, 0)), K("tie", s.face(rod, 0), s.face(foot, 0)),
                K("tie", s.face(top, 40), s.face(head, 40)), K("tie", s.face(rod, 40), s.face(head, 40)),
                K("bolt_preload", s.face(rod, r=5), force=10000), K("fixed", s.face(foot, -5)),
                K("force", s.face(head, 45), force=load, direction=[0, 0, 1])], 5,
                [soft, soft, soft, stiff, stiff], contacts=[{"a": s.face(low, 20), "b": s.face(top, 20)}])
            assert ("has opened" in str(r["warnings"])) == (load > 13906), r["warnings"]
            r = r["result"]
            bolt, joint = r["bolts"][0], r["contacts_n"]["Contact_1"]
            want = max(10000.0 + share * load, load)       # it opens at 10000 / (1 - share) = 13906 N
            _near(bolt["preload_n"], 10000, 1e-3)
            _near(bolt["force_n"], want, 0.005)
            assert abs(joint - (want - load)) < 50, (joint, want - load)
            _near(-r["reaction_force_n"][2], load, 1e-3)


def test_the_bolt_goes_with_heat_modes_and_a_saved_file():
    if not _live():
        return
    import tempfile
    with Worker() as w:
        s = Study(w)
        rod = s.rod(5, 100)
        ends = [s.face(rod, 0), s.face(rod, 100)]
        hold = [K("fixed", *ends), K("bolt_preload", s.face(rod, r=5), force=20000)]
        r = s.solve(rod, hold + [K("initial_temperature", temperature=70),
                                 K("temperature", *ends, temperature=20)], 4)["result"]
        # cooled by 50 K between walls: E alpha dT A more, and a little for the ends the walls hold round
        _near(r["bolts"][0]["force_n"], 20000 + E * 12e-6 * 50 * math.pi * 25, 0.012)
        _near(r["bolts"][0]["preload_n"], 20000, 1e-3)
        # tension raises a clamped beam's frequency as in its geometric stiffness
        f = [s.solve(rod, hold[:k], 4, study="modal", n_modes=1)["result"]["frequencies_hz"][0] for k in (1, 2)]
        ei = E * math.pi * 5 ** 4 / 4
        _near(f[1] / f[0], math.sqrt(1 + 0.0246 * 20000 * 100 ** 2 / ei), 0.002)
        _raises("cannot carry bolt_preload", s.solve, rod, hold, 4, study="buckling")
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "bolt.FCStd")
            a = s.solve(rod, hold, 4)["analysis"]
            s.c("save_document", path=path)
            s.c("close_document")
            a = [o["handle"] for o in s.c("open_document", path=path)["objects"] if o["type"] == "Fem::FemAnalysis"][-1]
            for tool in ("fem_results", "fem_run"):
                _near(s.c(tool, analysis=a)["bolts"][0]["force_n"], 20000, 1e-4)


def test_two_bolts_in_the_background_with_a_yield_curve():
    """Two studs between walls in one analysis: each keeps its own force."""
    if not _live():
        return
    with Worker() as w:
        forces = (10000, 15000)
        s = Study(w)
        rods = [s.c("add_primitive", kind="cylinder", r=5, h=40, placement=[x, 0, 0])["handle"] for x in (0, 30)]
        a = s.c("fem_new_analysis")["handle"]
        s.c("fem_set_solver", analysis=a)
        mats = [s.c("fem_set_material", analysis=a, body=b, material=STEEL)["handle"] for b in rods]
        for b, force in zip(rods, forces):
            s.c("fem_add_constraint", analysis=a, kind="fixed", refs=[s.face(b, 0), s.face(b, 40)])
            s.c("fem_add_constraint", analysis=a, kind="bolt_preload", refs=[s.face(b, r=5)], force=force)
        _raises("already has a preload", s.c, "fem_add_constraint", analysis=a, kind="bolt_preload",
                refs=[s.face(rods[0], r=5)], force=1)
        s.c("fem_mesh", analysis=a, body=rods, char_length=4)
        for m in mats:
            s.c("fem_set_nonlinear_material", analysis=a, base_material=m, yield_mpa=250)
        job = s.c("fem_run_submit", analysis=a)["job_id"]
        while (st := s.c("job_status", job_id=job))["status"] in ("queued", "running"):
            time.sleep(0.3)
        assert st["status"] == "done", st
        for b, force in zip(s.c("fem_results", job_id=job)["bolts"], forces):
            _near(b["force_n"], force, 1e-3)


def test_springs_hold_a_part_as_springs_do():
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        block = s.box(100, 20, 20)
        r = s.solve(block, [K("spring", F(block, 5), stiffness=1000, direction=[0, 0, 1]),
                            K("displacement", F(block, 1), x=0), K("displacement", F(block, 3), y=0),
                            K("force", F(block, 6), force=500, direction=[0, 0, -1])], 10)["result"]
        _near(r["max_displacement_mm"], 0.5, 2e-3)
        _near(r["reactions_n"]["Spring"][2], 500, 1e-3)
        mass = 7850e-12 * 100 * 20 * 20
        r = s.solve(block, [K("spring", F(block, 5), stiffness=1000), K("displacement", F(block, 1), x=0),
                            K("displacement", F(block, 3), y=0)], 10, study="modal", n_modes=1)["result"]
        _near(r["frequencies_hz"][0], math.sqrt(1000 / mass) / (2 * math.pi), 2e-3)
        _raises("above zero", s.solve, block, [K("spring", F(block, 5), stiffness=0)], 10)
        _raises("needs stiffness", s.solve, block, [K("spring", F(block, 5))], 10)
        _raises("takes no stiffness", s.solve, block, [K("fixed", F(block, 5), stiffness=4)], 10)


def test_a_tie_carries_stress_and_heat_across_unlike_meshes():
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        a, b = s.box(50, 10, 10), s.box(50, 10, 10, (50, 0, 0))
        tie = K("tie", F(a, 2), F(b, 1))
        r = s.solve([a, b], [tie, K("displacement", F(a, 1), x=0), K("displacement", F(a, 3), F(b, 3), y=0),
                             K("displacement", F(a, 5), F(b, 5), z=0),
                             K("force", F(b, 2), force=10000, direction=[1, 0, 0])], 5)
        _near(r["result"]["max_vonmises_mpa"], 100, 1e-3)
        r = s.solve([a, b], [tie, K("fixed", F(a, 1))], 5, study="modal", n_modes=1)["result"]
        joined = s.solve([a, b], [K("fixed", F(a, 1))], 5, study="modal", n_modes=1)["result"]
        _near(r["frequencies_hz"][0], joined["frequencies_hz"][0], 2e-3)
        r = s.solve([a, b], [tie, K("fixed", F(a, 1)), K("initial_temperature", temperature=20),
                             K("temperature", F(a, 1), temperature=20), K("temperature", F(b, 2), temperature=120)],
                    5, probes=[[25, 5, 5], [75, 5, 5]])
        for q, want in zip(r["probes"], (45, 95)):
            _near(q["temperature_c"], want, 5e-3)
        far = s.box(10, 10, 10, (200, 0, 0))
        _raises("mm apart", s.solve, [a, far], [K("tie", F(a, 2), F(far, 1))], 5)
        _raises("held by nothing", s.solve, [a, b, far], [tie, K("fixed", F(a, 1)), K("force", F(b, 2), force=1)], 5)
        # the frictionless push of contact leaves the upper block free to slide, and it says so
        r = s.solve([a, b], [K("fixed", F(a, 1)), K("force", F(b, 2), force=100, direction=[-1, 0, 0])], 5,
                    contacts=[{"a": F(a, 2), "b": F(b, 1)}])
        assert "sliding or turning" in str(r["warnings"]), r.get("warnings")
        _near(r["result"]["contacts_n"]["Contact_1"], 100, 5e-3)


def test_a_support_on_one_of_two_touching_parts_leaves_the_other_free():
    """Both blocks' edges lie on the held faces' border: held there, the upper one carried none of its load."""
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        low, top = s.box(20, 20, 10), s.box(20, 20, 10, (0, 0, 10))
        r = s.solve([low, top], [K("fixed", F(low, 1), F(low, 2), F(low, 3), F(low, 4)),
                                 K("force", F(top, 6), force=4000, direction=[0, 0, -1])], 4,
                    contacts=[{"a": F(top, 5), "b": F(low, 6), "friction": 0.2}])["result"]
        _near(r["contacts_n"]["Contact_1"], 4000, 2e-3)


def test_a_pin_pushes_a_hole_with_a_cosine():
    """Ring 10 / 30 mm in plane strain, rim held: NGSolve (order 5) moves the pressed point by 0.0028605 mm."""
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        ring = s.cut(s.rod(30, 5), s.rod(10, 5))
        hole, rim = s.face(ring, r=10), s.face(ring, r=30)
        flat = K("displacement", s.face(ring, 0), s.face(ring, 5), z=0)
        r = s.solve(ring, [K("fixed", rim), flat, K("bearing", hole, force=5000, direction=[1, 0, 0])], 4,
                    probes=[{"point": [x, 0, 2.5], "field": "displacement"} for x in (10, -10)])
        assert np.allclose(r["result"]["applied_force_n"], [5000, 0, 0], atol=1e-3)
        _near(r["probes"][0]["displacement_vector"][0], 0.0028605, 0.003)
        _near(r["probes"][1]["displacement_vector"][0], 6.086e-5, 0.02)
        _raises("across its axis", s.solve, ring, [K("bearing", hole, force=1, direction=[1, 0, 1])], 4)
        _raises("cylindrical", s.solve, ring, [K("bearing", s.face(ring, 0), force=1, direction=[1, 0, 0])], 4)
        half = s.cut(ring, s.box(30, 60, 5, (0, -30, 0)))
        _raises("cover only a part", s.solve, half, [K("bearing", s.face(half, r=10), force=1, direction=[1, 0, 0])], 4)
        _raises("is a hole", s.solve, ring, [K("bolt_preload", hole, force=1)], 4)


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)
             and (len(sys.argv) < 2 or any(a in n for a in sys.argv[1:]))]
    failures, t0 = [], time.time()
    for name, fn in tests:
        t = time.time()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:66s} ({time.time() - t:.1f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:66s} ({time.time() - t:.1f}s)")
    for name, tb in failures:
        print(f"\n--- {name} ---\n{tb}")
    print(f"== {len(tests) - len(failures)}/{len(tests)} passed  ({time.time() - t0:.1f}s) ==")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
