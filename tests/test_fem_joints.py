"""
Bolt preload, bearing loads, springs and ties: ankusdrive/ccx_joint.py and the fem_* tools on it.

Pure (always run): the loads and equations on a hand-made mesh, and the .dat reading.
Live (skip when freecadcmd or ccx is absent): joints against hand calculations and, for the bolted
plates and the loaded hole, against models of other solvers whose numbers are written here. They need a
CalculiX that balances face-to-face contact (2.24; the ccx inside FreeCAD 1.1 does not) and say so if not.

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


def test_a_pin_loads_each_node_on_the_pressed_half_by_the_cosine():
    # Eight equal linear triangles with separate nodes so each face's share can be read on its own.
    h = math.sqrt(0.5)
    normals = [(1, 0), (h, h), (0, 1), (-h, h), (-1, 0), (-h, -h), (0, -1), (h, -h)]
    nodes, elems = {}, {}
    for e, (x, y) in enumerate(normals, 1):
        # Face 1 spans the tangent (-y, x, 0) and the z axis, so it pushes along (x, y, 0).
        n = 4 * e - 3
        nodes[n], nodes[n + 1] = (x, y, 0), (x - y, y + x, 0)
        nodes[n + 2], nodes[n + 3] = (x, y, 1), (2 * x, 2 * y, 0)
        elems[e] = [n, n + 1, n + 2, n + 3]

    # For 12 N along x the front face carries 6 N. Each neighbour gets 6 cos(45°) N
    # along its normal, or (3, ±3, 0) N. The three nodes of each triangle split it equally.
    zero = (0, 0, 0)
    along_x = [(2, 0, 0), (1, 1, 0), zero, zero, zero, zero, zero, (1, -1, 0)]
    down_y = [zero, zero, zero, zero, zero, (-1, -1, 0), (0, -2, 0), (1, -1, 0)]
    for force, expected in [([12, 0, 0], along_x), ([0, -12, 0], down_y)]:
        got = ccx_joint.bearing_loads({"nodes": nodes, "elems": elems}, [(e, 1) for e in elems], force)
        for e, want in enumerate(expected, 1):
            for n in elems[e][:3]:
                np.testing.assert_allclose(got[n], want, atol=1e-12, err_msg=f"force {force}, node {n}")


def test_dat_reads_the_bolt_preload_and_final_force_and_shear():
    # The last increment of step 1 sets the preload. Step 2 also has a 3-4-5 shear force.
    dat = """ S T E P 1
 total force (fx,fy,fz) for set ADBOLT1 and time 0.5

 0 0 -4

 S T E P 1
 total force (fx,fy,fz) for set ADBOLT1 and time 1.0

 0 0 -10

 S T E P 2
 total force (fx,fy,fz) for set ADBOLT1 and time 2.0

 -3 4 -12
"""
    bolt = {"name": "bolt", "set": "ADBOLT1", "axis": [0, 0, 1]}
    got = ccx_joint.read_back({"bolts": [bolt], "springs": []}, dat)
    assert got["bolts"] == [{"name": "bolt", "preload_n": 10, "force_n": 12, "shear_n": 5}]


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


def test_what_holds_or_turns_a_tied_face_holds_the_other_one_too():
    low, top = Bar((2, 2, 1)), Bar((3, 3, 1), size=10 / 3, at=(0, 0, 5), first=1000, element=1000)
    tie = {"kind": "tie", "name": "Tie", "slave": low.faces(2, 5.0), "master": top.faces(2, 5.0), "reach": 0.1}
    text = _deck(low, top, sets={"Fixed": low.on(2, 5.0)})
    out, info = ccx_joint.edit(text, ccx_deck.read(text), [tie], {"Fixed": [0, 1, 2]}, True)
    assert ccx_deck.read(out)["nsets"]["FIXED"] == {*low.on(2, 5.0), *top.on(2, 5.0)}
    assert "*EQUATION" not in out and "adrift" not in info
    # held along x only: the tie still carries y and z
    out, _ = ccx_joint.edit(text, ccx_deck.read(text), [tie], {"Fixed": [0]}, True)
    assert out.count("*EQUATION") == 2 * len(low.on(2, 5.0))
    # one edge of the face held: the other part's nodes on that edge, and no others
    text = _deck(low, top, sets={"Fixed": low.on(0, 0.0)})
    out, _ = ccx_joint.edit(text, ccx_deck.read(text), [tie], {"Fixed": [0, 1, 2]}, True)
    edge = set(top.on(2, 5.0)) & set(top.on(0, 0.0))
    assert len(edge) == 7 and ccx_deck.read(out)["nsets"]["FIXED"] == {*low.on(0, 0.0), *edge}
    # a remote load's rigid face takes the other one with it
    text = _deck(low, top, sets={"Fixed": low.on(2, 0.0), "Remote": low.on(2, 5.0), "Remote_RefNode": [1]})
    out, _ = ccx_joint.edit(text, ccx_deck.read(text), [tie], {"Fixed": [0, 1, 2]}, True)
    assert set(top.on(2, 5.0)) < ccx_deck.read(out)["nsets"]["REMOTE"] and "*EQUATION" not in out


def test_a_plate_stays_put_under_a_small_held_pad():
    """The pad's edge runs through elements of the plate: held by whole mesh nodes only, those moved under it."""
    for at in ((9, 9, 8), (5, 9, 8), (6.5, 11, 8)):
        plate, pad = Bar((3, 3, 1), size=8.0), Bar((2, 2, 1), size=4.0, at=at, first=1000, element=1000)
        text = _deck(plate, pad, sets={"Fixed": pad.on(2, 8.0)})
        tie = {"kind": "tie", "name": "Tie", "slave": pad.faces(2, 8.0), "master": plate.faces(2, 8.0), "reach": 0.1}
        out, info = ccx_joint.edit(text, ccx_deck.read(text), [tie], {"Fixed": [0, 1, 2]}, True)
        held = ccx_deck.read(out)["nsets"]["FIXED"]

        def moved_by(on, d, held=held, ties=info["ties"]):
            """{free node: weight} of a point of the plate, given as [(node, weight)]."""
            by = {}
            for n, w in on:
                if n not in held:
                    for m, v in (moved_by(ties[n, d], d) if (n, d) in ties else {n: 1.0}).items():
                        by[m] = by.get(m, 0.0) + w * v
            return by
        under, face = ccx_joint.tie_nodes(ccx_deck.read(text), tie["slave"], tie["master"], 0.1)
        assert len(under) == len(face) == 25
        loose = max(sum(map(abs, moved_by(on, d).values())) for on in under.values() for d in (1, 2, 3))
        assert loose < 0.15, f"pad at {at}: the plate under it moves by {loose:.2f} of its free nodes' motion"


def test_parts_that_pass_through_each_other_are_found():
    a, b = Bar((1, 1, 1)), Bar((1, 1, 1), at=(6, 0.7, 0.7), first=1000, element=1000)
    text = _deck(a, b, sets={"Fixed": a.on(2, 0.0)})
    _out, info = ccx_joint.edit(text, ccx_deck.read(text), [], {}, True)

    def after(x):
        return ccx_joint.passed_through(info, {n: (x, 0.0, 0.0) for n in a.nodes})
    assert after(0.9) is None and after(-50.0) is None
    met = after(1.5)
    assert abs(met["gap"] - 1) < 1e-9 and abs(met["depth"] - 0.5) < 1e-9, met
    assert after(40.0)["depth"] > 0.6, "it came out on the far side"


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

    # a deck it recognises leaves the warn list empty; a mismatch leaves the deck alone AND says so
    warn = []
    assert ccx_deck.whole_forces(text, [20.0, 5.0], warn) == out and warn == [], "no warning when it rescales"
    assert ccx_deck.whole_forces(text, [20.0], warn) == text, "a skip still returns the deck unchanged"
    assert len(warn) == 1 and "not rescaled" in warn[0] and "2 force load cards" in warn[0] \
        and "1 force was given" in warn[0], warn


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
        r = self.c("fem_solve", bodies=bodies, materials=material, conditions=conditions, **a)
        for said in r.get("warnings", ()):        # else the tests stop at a contact force that is not there
            assert "did not balance in this CalculiX build" not in said, said
        return r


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
        _near(r["probes"][0]["displacement_vector"][0], 0.0028605, 0.003)
        _near(r["probes"][1]["displacement_vector"][0], 6.086e-5, 0.02)
        _raises("across its axis", s.solve, ring, [K("bearing", hole, force=1, direction=[1, 0, 1])], 4)
        _raises("cylindrical", s.solve, ring, [K("bearing", s.face(ring, 0), force=1, direction=[1, 0, 0])], 4)
        half = s.cut(ring, s.box(30, 60, 5, (0, -30, 0)))
        _raises("cover only a part", s.solve, half, [K("bearing", s.face(half, r=10), force=1, direction=[1, 0, 0])], 4)
        _raises("is a hole", s.solve, ring, [K("bolt_preload", hole, force=1)], 4)


def test_a_force_on_a_face_that_touches_another_part_is_whole():
    """Half of it went with the other part's nodes, and the buckling load read 25% high."""
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        a, b = s.box(20, 20, 20), s.box(20, 20, 20, (0, 0, 20))
        hold, down = [K("fixed", F(a, 5))], {"direction": [0, 0, -1]}
        for f in (F(a, 6), F(b, 5)):
            r = s.solve([a, b], [*hold, K("tie", F(a, 6), F(b, 5)), K("force", f, force=1000, **down)], 8)["result"]
            _near(r["reactions_n"][next(iter(r["reactions_n"]))][2], 1000, 1e-3)
        r = s.solve([a, b], [*hold, K("force", F(b, 5), force=1000, **down), K("force", F(b, 6), force=500, **down)], 8,
                    contacts=[{"a": F(a, 6), "b": F(b, 5), "friction": 0.2}])["result"]
        _near(r["reaction_force_n"][2], 1500, 1e-3)
        s = Study(w)
        low, top = s.box(20, 20, 100), s.box(10, 10, 50, (5, 5, 100))
        load = [K("fixed", F(low, 5)), K("force", F(low, 6), force=1000, **down)]
        tied, whole = (s.solve([low, top], load + tie, 8, study="buckling", n_modes=1)["result"]
                       for tie in ([K("tie", F(low, 6), F(top, 5))], []))
        _near(tied["buckling_factors"][0], whole["buckling_factors"][0], 5e-3)
        _near(tied["applied_force_n"][2], -1000, 1e-6)


def test_a_sprung_column_buckles_where_it_should():
    """ccx counts a spring twice in *BUCKLE. Fixed base, spring at the top: tan u = u - u^3 E I / (k L^3)."""
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        col = s.box(10, 20, 400)
        for k, want in ((5, 7010.4), (25, 13272.3)):
            r = s.solve(col, [K("fixed", F(col, 5)), K("displacement", F(col, 3), y=0),
                              K("spring", F(col, 6), stiffness=k, direction=[1, 0, 0]),
                              K("force", F(col, 6), force=1, direction=[0, 0, -1])], 10, study="buckling", n_modes=1)
            _near(r["result"]["buckling_factors"][0], want, 6e-3)


def test_a_sliding_part_stops_at_what_it_would_hit():
    """A block with 200 N of friction is pushed with 500 N towards a wall 1 mm away; a spring takes the rest."""
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        base = s.cut(s.box(60, 20, 10), s.box(5, 20, 10, (41, 0, 10)), "fuse")
        block = s.box(20, 20, 10, (20, 0, 10))

        def push(stiffness):
            top, floor = s.face(block, 20), s.face(base, 10)
            return s.solve([base, block], [
                K("fixed", s.face(base, 0)), K("force", top, force=1000, direction=[0, 0, -1]),
                K("force", F(block, 1), force=500, direction=[1, 0, 0]),
                K("spring", F(block, 1), stiffness=stiffness, direction=[1, 0, 0])], 6,
                contacts=[{"a": s.face(block, 10), "b": floor, "friction": 0.2}])["warnings"]
        said = str(push(600))                                  # 0.5 mm
        assert "Contact_1 slips: 200 N" in said and "press on each other" not in said, said
        assert "went 0.2" in str(push(250)), "1.2 mm, 0.2 into the wall"
        _raises("press on each other", push, 100)              # 3 mm
        _raises("zero or more", s.solve, [base, block], [], 6,
                contacts=[{"a": s.face(block, 10), "b": s.face(base, 10), "friction": -1}])


def test_a_support_or_a_remote_load_shares_a_face_with_a_tie():
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        a, b = s.box(20, 20, 20), s.box(20, 20, 20, (0, 0, 20.5))
        r = s.solve([a, b], [K("tie", F(a, 6), F(b, 5)), K("fixed", F(a, 6)),
                             K("force", F(b, 6), force=100, direction=[0, 0, -1])], 8)
        _near(r["result"]["reactions_n"]["Fixed"][2], 100, 1e-3)
        assert "0.5 mm apart" in str(r["warnings"]), r["warnings"]
        # a small held face on a coarse plate, then on the finer elements that the warning asks for
        s = Study(w)
        plate, pad = s.box(80, 80, 20), s.box(8, 8, 8, (36, 36, 20))
        tied = s.solve([plate, pad], [K("fixed", F(pad, 5)), K("tie", F(plate, 6), F(pad, 5)),
                                      K("force", F(plate, 5), force=1000, direction=[0, 0, -1])], 8)
        assert "too stiff there" in str(tied["warnings"]), tied["warnings"]
        _near(tied["result"]["reaction_force_n"][2], 1000, 1e-3)
        a = tied["analysis"]
        mesh = s.c("fem_mesh", analysis=a, body=[plate, pad], char_length=8)["handle"]
        s.c("fem_mesh_refinement", mesh=mesh, refs=[F(plate, 6)], char_length=2.5)
        assert "too stiff there" not in str(s.c("fem_run", analysis=a).get("warnings"))
        # The mean of the corners, not the largest displacement: the plate balances on the pad, so a mesh that is
        # not symmetric there tips it: the largest was 17% low to 32% high with the mesh size and the Gmsh build.
        sunk = [s.c("fem_result_probe", analysis=a, point=[x, y, 0], field="displacement")["displacement_vector"][2]
                for x in (0, 80) for y in (0, 80)]
        _near(sum(sunk) / 4, -0.000944, 0.10)     # a quarter model, down to 0.12 mm elements at the pad's edge
        s = Study(w)
        sleeve, core = s.cut(s.rod(20, 30), s.rod(10, 30)), s.rod(10, 30)
        load = [K("fixed", s.face(sleeve, r=20)), K("remote", s.face(core, 30), moment=[0, 0, 50000], point=[0, 0, 30])]
        tied, whole = (s.solve([sleeve, core], load + tie, 6)["result"]["max_displacement_mm"]
                       for tie in ([K("tie", s.face(sleeve, r=10), s.face(core, r=10))], []))
        _near(tied, whole, 0.02)


def test_what_a_spring_leaves_free_and_a_keyway_beside_the_load():
    if not _live():
        return
    with Worker() as w:
        s = Study(w)
        block = s.box(100, 20, 20)
        r = s.solve(block, [K("spring", F(block, 5), stiffness=1000)], 10, study="modal", n_modes=3)
        assert r["result"]["rigid_body_modes"] == 3 and "buckling" not in str(r["warnings"]), r
        _near(r["result"]["frequencies_hz"][5], 284.02, 2e-3)
        part = s.cut(s.cut(s.box(60, 60, 20, (-30, -30, 0)), s.rod(10, 20)), s.box(6, 13, 20, (-3, 0, 0)))
        for way, ok in (([1, 0, 0], True), ([0, 1, 0], False)):
            def run(d=way):
                return s.solve(part, [K("fixed", F(part, 1)), K("bearing", s.face(part, r=10), force=5000,
                                                                direction=d)], 8)["result"]
            if ok:
                np.testing.assert_allclose(run()["reaction_force_n"], [-5000, 0, 0], atol=5)
            else:
                _raises("keyway", run)


def test_a_bolt_that_says_what_its_model_leaves_out():
    """No contact: past 16.9 kN the joint would open. And how far the parts move, not the cut shank."""
    if not _live():
        return
    soft = {**STEEL, "PoissonRatio": "0"}
    with Worker() as w:
        s = Study(w)
        ring, bolt = s.cut(s.rod(12, 30), s.rod(6, 30)), s.cut(s.rod(5, 30), s.rod(12, 6, 30), "fuse")
        bolt = s.cut(bolt, s.rod(12, 6, -6), "fuse")
        r = s.solve([ring, bolt], [K("bolt_preload", s.face(bolt, r=5), force=10000), K("fixed", s.face(bolt, -6))], 6,
                    soft)
        said = str(r["warnings"])
        assert "cannot open or slip" in said and "leaves" not in said and "shanks: those move" in said, said
        # the head comes down by what the sleeve is squeezed
        squeeze = 10000 * 30 / E / (math.pi * (144 - 36))
        assert squeeze < r["result"]["max_displacement_mm"] < 2.2 * squeeze, r["result"]
        rod = s.rod(5, 40)
        a = s.c("fem_new_analysis")["handle"]
        s.c("fem_set_solver", analysis=a, tunables={
            "AnalysisType": "thermomech", "ThermoMechSteadyState": False, "TimePeriod": 100,
            "TimeInitialIncrement": 10, "TimeMaximumIncrement": 50})
        s.c("fem_set_material", analysis=a, body=rod, material=STEEL)
        ends = [s.face(rod, 0), s.face(rod, 40)]
        for k in (K("fixed", *ends), K("temperature", *ends, temperature=20), K("initial_temperature", temperature=70),
                  K("bolt_preload", s.face(rod, r=5), force=6000)):
            s.c("fem_add_constraint", analysis=a, **k)
        s.c("fem_mesh", analysis=a, body=rod, char_length=5)
        bolt = s.c("fem_run", analysis=a)["bolts"][0]
        _near(bolt["preload_n"], 6000, 1e-3)
        # cold again after 100 s: E alpha dT A more, plus what the ends keep from narrowing
        _near(bolt["force_n"], 6000 + E * 12e-6 * 50 * math.pi * 25, 0.05)
        assert s.c("fem_thermal_results", analysis=a)["time_s"] == 100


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
