"""
FEM answers an engineer would use, against hand calculations written here.

Pure (always run): the deck edits and .dat reading of ankusdrive/ccx_deck.py, and what
ankusdrive.analysis.fem_trust makes of a result.
Live (skip when freecadcmd or ccx is absent): each of these once returned a wrong number,
or dropped an input, with status ok.

Run:  python3 tests/test_fem_answers.py
"""
import itertools
import math
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker, ccx_deck, solvers  # noqa: E402
from ankusdrive.analysis import buckling, fem_trust, laminate, machine_elements, material_trust, materials, nonlinear, plates, vibration  # noqa: E402
from ankusdrive.client import FREECADCMD  # noqa: E402

E, NU = 210000.0, 0.3
STEEL = {"Name": "Steel", "YoungsModulus": "210000 MPa", "PoissonRatio": "0.30", "Density": "7850 kg/m^3",
         "thermal_conductivity": "50 W/m/K", "cte": "12e-6 1/K", "specific_heat": "490 J/kg/K"}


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


class Part:
    """A box part in a worker. Face1/2 are x min/max, Face3/4 y, Face5/6 z."""

    def __init__(self, w, *size, **card):
        self.w = w
        w.call("new_document", name="t")
        self.body = self.box(*size)
        self.a = w.call("fem_new_analysis")["handle"]
        w.call("fem_set_solver", analysis=self.a)
        self.mat = self.material(self.body, **card)

    def box(self, x, y, z, at=(0, 0, 0)):
        return self.w.call("add_primitive", kind="box", w=x, d=y, h=z, placement=list(at))["handle"]

    def material(self, body, **card):
        return self.w.call("fem_set_material", analysis=self.a, body=body, material={**STEEL, **card})["handle"]

    def on(self, kind, *faces, body=None, **a):
        return self.w.call("fem_add_constraint", analysis=self.a, kind=kind, refs=[
            {"handle": body or self.body, "face": f} for f in faces], **a)

    def mesh(self, size, body=None, **a):
        return self.w.call("fem_mesh", analysis=self.a, body=body or self.body, char_length=size,
                           element_order="2nd", **a)

    def do(self, tool, **a):
        return self.w.call(tool, analysis=self.a, **a)


# --- text only ----------------------------------------------------------------

# one straight 10-node tet with corners 0, 10x, 10y, 10z (mm)
_CORNERS = [(0, 0, 0), (10, 0, 0), (0, 10, 0), (0, 0, 10)]
_MIDS = [(0, 1), (1, 2), (0, 2), (0, 3), (1, 3), (2, 3)]


def _tet_deck(loads):
    pts = _CORNERS + [tuple((a + b) / 2 for a, b in zip(_CORNERS[i], _CORNERS[j])) for i, j in _MIDS]
    return ("*Node, NSET=Nall\n" + "".join(f"{i + 1}, {x}, {y}, {z}\n" for i, (x, y, z) in enumerate(pts))
            + "*Element, TYPE=C3D10, ELSET=Evolumes\n1, 1, 2, 3, 4, 5, 6, 7, 8,\n9, 10\n"
            "*ELSET, ELSET=Eall\nEvolumes\n*NSET,NSET=Fixed\n1,\n2,\n*MATERIAL, NAME=M\n*DENSITY\n7.85e-9\n"
            f"*SOLID SECTION, ELSET=Eall, MATERIAL=M\n*STEP\n*STATIC\n*BOUNDARY\nFixed,1\n{loads}*NODE FILE\nU\n*END STEP\n")


def _sum(deck):
    f = ccx_deck.applied_loads(ccx_deck.read(deck)).values()
    return [float(sum(v[i] for v in f)) for i in range(3)]


def test_loads_in_a_deck_add_up():
    vol = 1000.0 / 6.0
    cases = {
        "*CLOAD\n1,3,-5\n2,3,-7\n": [0, 0, -12],
        # pressure pushes into the tet: S1 is z=0, S3 the slanted face, equal parts along -1,-1,-1
        "*DLOAD\n1,P1,2\n": [0, 0, 2 * 50],
        "*DLOAD\n1,P3,2\n": [-100, -100, -100],
        "*DLOAD\nEall,GRAV,9810,0,0,-1\n": [0, 0, -vol * 7.85e-9 * 9810],
        # centre of mass at (2.5, 2.5, 2.5), spun about z through the origin at omega^2 = 1e4
        "*DLOAD\nEall,CENTRIF,1e4,0,0,0,0,0,1\n": [vol * 7.85e-9 * 1e4 * 2.5] * 2 + [0],
    }
    for loads, want in cases.items():
        got = _sum(_tet_deck(loads))
        assert all(abs(g - x) < 1e-9 + 1e-6 * abs(x) for g, x in zip(got, want)), (loads, got, want)
    _near(ccx_deck.mass(ccx_deck.read(_tet_deck(""))), vol * 7.85e-9, 1e-9)


def test_scaling_touches_loads_only():
    text = _tet_deck("*CLOAD\n1,3,-5\n*DLOAD\nEall,GRAV,9810,0,0,-1\n*BOUNDARY\nFixed,3,3,0.5\n")
    out = ccx_deck.scale_loads(text, 1e-3)
    for line in ("1,3,-0.005", "Eall,GRAV,9.81,0,0,-1", "Fixed,3,3,0.0005", "Fixed,1", "7.85e-9"):
        assert line in out.splitlines(), (line, out)


def test_balance_sees_a_one_sided_contact():
    """The bundled ccx 2.23 pushes one contact face and not the other: the internal forces of
    the whole mesh, zero in any equilibrium, are then the missing force."""
    head = " total force (fx,fy,fz) for set NALL and time  0.1000000E+01\n\n"
    own = (" forces (fx,fy,fz) for set ADSUPPORTS and time  0.1000000E+01\n\n"
           "         1  0.0  0.0  7.0\n         2  0.0  0.0  5.0\n\n")
    deck = ccx_deck.read(_tet_deck("*CLOAD\n2,3,-12\n"))
    for total, unbalanced in (("0.0 0.0 0.0", 0.0), ("0.0 0.0 -91.0", 91.0)):
        b = ccx_deck.balance(deck, head + f"  {total}\n\n" + own, {"Fixed": [0, 1, 2]})
        assert b["unbalanced_n"] == unbalanced, b
        # node 2 carries the load itself: its reaction is what ccx prints less that load
        assert b["reactions_n"]["Fixed"] == [0.0, 0.0, 24.0], b


def test_face_contact_can_be_rewritten_node_to_surface():
    text = ("*CONTACT PAIR, INTERACTION=I1, TYPE=SURFACE TO SURFACE\nD, M\n*STEP\n*CONTACT PRINT, MASTER=M, SLAVE=D\n"
            "CF, CFN, CFS\n\n*OUTPUT, FREQUENCY=1\n*END STEP\n")
    assert ccx_deck.node_contact(text) == ("*CONTACT PAIR, INTERACTION=I1, TYPE=NODE TO SURFACE\nD, M\n*STEP\n"
                                           "\n*OUTPUT, FREQUENCY=1\n*END STEP\n")
    assert ccx_deck.node_contact("*STEP\n*END STEP\n") is None


def test_dat_tables_keep_sign_and_missing_modes():
    dat = ("     B U C K L I N G   F A C T O R   O U T P U T\n\n MODE NO       BUCKLING\n                FACTOR\n\n"
           "      1  -0.2167037E+05\n      2   0.1445411E+01\n\n                    E I G E N V A L U E    N U M B E R     1\n")
    assert ccx_deck.tables(dat)["BUCKLINGFACTOROUTPUT"] == {1: [-21670.37], 2: [1.445411]}
    dat = ("     E I G E N V A L U E   O U T P U T\n\n MODE NO    EIGENVALUE\n\n"
           "      2   0.1E+05   0.1E+03   0.1591549E+02   0.0000000E+00\n\n"
           "     P A R T I C I P A T I O N   F A C T O R S\n\nMODE NO.   X-COMPONENT\n\n"
           "      1   0.1E+00   0.2E+00   0.3E+00   0.0E+00   0.0E+00   0.0E+00\n"
           "      2   0.4E+00   0.5E+00   0.6E+00   0.0E+00   0.0E+00   0.0E+00\n")
    assert [(m["mode"], m["frequency_hz"], m["participation"]) for m in ccx_deck.modes(dat)] == [
        (1, 0.0, [0.1, 0.2, 0.3]), (2, 15.91549, [0.4, 0.5, 0.6])]


# --- is it within linear theory? ankusdrive.analysis.fem_trust, on fields written down here ------------------

STEEL_250 = {"limit_mpa": 250.0, "kind": "yield", "source": "S250"}


def _block(size, cells, keep=lambda x, y, z: True):
    """(nodes, tets) of a box, six tets to a cell."""
    grid = [np.linspace(0, s, n + 1) for s, n in zip(size, cells)]
    xyz = np.stack(np.meshgrid(*grid, indexing="ij"), -1).reshape(-1, 3)
    n = [c + 1 for c in cells]
    tets = []
    for c in np.ndindex(*cells):
        if keep(*((i + 0.5) * s / k for i, s, k in zip(c, size, cells))):
            for order in itertools.permutations(range(3)):
                at = [list(c)]
                for axis in order:
                    at.append([v + (i == axis) for i, v in enumerate(at[-1])])
                tets.append([(i * n[1] + j) * n[2] + k for i, j, k in at])
    return xyz, np.array(tets)


def _stress(xyz, xx):
    s = np.zeros((len(xyz), 6))
    s[:, 0] = xx
    return s


def test_yield_is_held_against_the_section_and_not_the_peak():
    xyz, tets = _block((100, 10, 10), (30, 6, 6))
    bend = (1 - xyz[:, 0] / 100) * (xyz[:, 2] - 5) / 5
    for root, past in ((0.9, False), (0.99, False), (1.06, True), (1.5, True), (4.6, True)):
        why, local = fem_trust.past_strength(xyz, tets, _stress(xyz, 250 * root * bend), STEEL_250)
        assert bool(why) == past and not local, (root, why, local)
    assert "S250 yields at 250 MPa" in why and "fem_set_nonlinear_material" in why, why
    # the fixed corner's singular peak on top: twice the yield at one line of nodes
    s = _stress(xyz, 250 * 0.7 * bend)
    s[(xyz[:, 0] == 0) & (xyz[:, 2] == 10)] *= 3
    why, local = fem_trust.past_strength(xyz, tets, s, STEEL_250)
    assert not why and "Local yielding" in local, (why, local)
    # even tension and torsion are the section's own; no strength known asks only for what no solid takes
    assert fem_trust.past_strength(xyz, tets, _stress(xyz, 251.0 + 0 * bend), STEEL_250)[0]
    turn = np.zeros((len(xyz), 6))
    turn[:, 3], turn[:, 4] = -160 * (xyz[:, 2] - 5) / 5, 160 * (xyz[:, 1] - 5) / 5
    assert fem_trust.past_strength(xyz, tets, turn, STEEL_250)[0]
    none = fem_trust.strength({"youngs_mpa": 210000.0}, "S")
    assert none["kind"] == "strain" and none["limit_mpa"] == 4200
    assert fem_trust.past_strength(xyz, tets, _stress(xyz, 3000 * bend), none) == (None, None)
    assert "no solid of this stiffness" in fem_trust.past_strength(xyz, tets, _stress(xyz, 5000 * bend), none)[0]
    # brittle: tension breaks it and the same compression does not
    iron = fem_trust.strength({"youngs_mpa": 110000.0, "uts_mpa": 250.0}, "Grey iron")
    assert iron["kind"] == "ultimate" and not iron["crush_mpa"]
    assert "breaks" in fem_trust.past_strength(xyz, tets, _stress(xyz, 300.0 + 0 * bend), iron)[0]
    assert fem_trust.past_strength(xyz, tets, _stress(xyz, -300.0 + 0 * bend), iron) == (None, None)
    # but not any compression: with no compressive strength known, 2 % strain or 20 x the tensile one
    pressed = lambda mpa, limit: fem_trust.past_crushing(xyz, tets, _stress(xyz, -mpa + 0 * bend), limit)
    assert pressed(200.0, iron) == (None, None) and "only its tensile strength" in pressed(800.0, iron)[1] and not pressed(800.0, iron)[0]
    assert "no brittle solid of this kind" in pressed(3000.0, iron)[0]
    class40 = fem_trust.strength({"youngs_mpa": 124000.0}, "CastIron-GrayClass40")
    assert pressed(900.0, class40) == (None, None) and "is crushed at 965 MPa" in pressed(1000.0, class40)[0]
    even = np.tile([-3000.0, -3000, -3000, 0, 0, 0], (len(xyz), 1))
    assert fem_trust.past_crushing(xyz, tets, even, class40) == (None, None)
    # a metal with no yield on its card is as weak pressed as pulled
    soft = fem_trust.strength({"youngs_mpa": 70000.0}, "Aluminum Generic")
    assert soft["kind"] == "rupture" and "breaks" in fem_trust.past_strength(xyz, tets, _stress(xyz, -900.0 + 0 * bend), soft)[0]


def test_a_wall_is_held_by_itself():
    """The floor of a tray bends over its own 3 mm, whatever its rims carry, and a wall is as deep as it is however long
    its elements are."""
    xyz, tets = _block((42, 42, 12), (14, 14, 8), lambda x, y, z: z < 3 or min(x, y, 42 - x, 42 - y) < 3)
    x, y, z = xyz.T
    s = _stress(xyz, np.where(z <= 3, (1 - z / 1.5) * np.sin(np.pi * x / 42) * np.sin(np.pi * y / 42), 0.0))
    s[:, 1] = s[:, 0]
    for load, past in ((0.9, False), (1.5, True)):
        assert bool(fem_trust.past_strength(xyz, tets, 250 * load * s, STEEL_250)[0]) == past, load
    xyz, tets = _block((99, 6, 1), (33, 2, 1))
    s = _stress(xyz, 100 * (1 - xyz[:, 0] / 99) * (2 * xyz[:, 2] - 1))
    for at in ([0, 3, 1], [30, 3, 1], [30, 0, 0], [51, 6, 1]):
        i = int(np.linalg.norm(xyz - at, axis=1).argmin())
        got, true = fem_trust.nominal(xyz, tets, s, i), 100 * (1 - at[0] / 99)          # it looks one element either way
        assert 0.95 * true < got < 1.02 * min(true + 3, 100), (at, got, true)


def test_the_edge_of_a_hole_may_yield():
    """Kirsch's plate: 3 x the pull at the hole, and what the plate carries is the pull on the 80 mm beside it."""
    xyz, tets = _block((100, 100, 4), (50, 50, 2), lambda x, y, z: math.hypot(x - 50, y - 50) > 10)
    x, y = xyz[:, 0] - 50, xyz[:, 1] - 50
    r, t = np.maximum(np.hypot(x, y), 10.0), np.arctan2(y, x)
    a, c, d = (10 / r) ** 2, np.cos(t), np.sin(t)
    rr = 0.5 * (1 - a) + 0.5 * (1 + 3 * a * a - 4 * a) * np.cos(2 * t)
    tt = 0.5 * (1 + a) - 0.5 * (1 + 3 * a * a) * np.cos(2 * t)
    rt = -0.5 * (1 - 3 * a * a + 2 * a) * np.sin(2 * t)
    unit = np.zeros((len(xyz), 6))
    unit[:, 0], unit[:, 1] = rr * c * c + tt * d * d - 2 * rt * c * d, rr * d * d + tt * c * c + 2 * rt * c * d
    unit[:, 3] = (rr - tt) * c * d + rt * (c * c - d * d)
    for pull, past in ((70, False), (110, False), (160, False), (225, True)):
        why, local = fem_trust.past_strength(xyz, tets, pull * unit, STEEL_250)
        assert bool(why) == past, (pull, why)
        assert bool(local) == (pull in (110, 160)), (pull, local)


def test_buckling_past_half_of_yield_is_johnsons():
    assert fem_trust.inelastic_buckling(12.0, 10.0, STEEL_250) is None          # 120 of 250 MPa
    assert "Johnson" in fem_trust.inelastic_buckling(13.0, 10.0, STEEL_250)
    why = fem_trust.inelastic_buckling(100.0, 100.0, STEEL_250)
    assert "yields at 2.5 x" in why and "about 2.484 x" in why, why
    # as beam_buckling has it: a 20 mm rod of slenderness 80
    r = buckling.beam_buckling(400, diameter_mm=20, youngs_gpa=210, yield_mpa=250)
    euler = math.pi ** 2 * 210000 / 80 ** 2
    assert f"about {r['sigma_cr_mpa'] / 10:.4g} x" in fem_trust.inelastic_buckling(euler / 10, 10.0, STEEL_250), r
    none = fem_trust.strength({"youngs_mpa": 210000.0})
    assert fem_trust.inelastic_buckling(4.0, 1000.0, none) is None and fem_trust.inelastic_buckling(5.0, 1000.0, none)


def test_a_brittle_column_is_crushed_and_does_not_yield():
    get, judge = fem_trust.strength, fem_trust.inelastic_buckling
    iron, glass = get({"youngs_mpa": 124000.0}, "CastIron-GrayClass40"), get({"youngs_mpa": 82000.0}, "N-BK7")
    assert judge(4.0, 100.0, iron) is None and "crushed at 965 MPa" in judge(6.0, 100.0, iron)        # half of 965
    assert judge(4.0, 10.0, glass) is None and "crushed first is open" in judge(6.0, 10.0, glass)
    soft = get({"youngs_mpa": 70000.0}, "Aluminum Generic")
    assert judge(1.5, 100.0, soft) is None and "breaks at 310 MPa" in judge(1.6, 100.0, soft)
    assert "yields or is crushed" in judge(30.0, 100.0, get({"youngs_mpa": 210000.0}, "Steel"))


def test_large_deflection_is_a_turn_or_a_stretch():
    xyz, tets = _block((300, 10, 1), (60, 2, 1))
    x = xyz[:, 0] / 300
    root = [(np.flatnonzero(xyz[:, 0] == 0), [0, 1, 2])]
    far = root + [(np.flatnonzero(xyz[:, 0] == 300), [0, 1, 2])]

    def bent(w, slope):
        return np.stack([-(xyz[:, 2] - 0.5) * slope, 0 * x, w], axis=1)
    for tip, large in ((25, False), (29, False), (32, True), (50, True)):       # a tenth of the length is 30
        why = fem_trust.large_deflection(xyz, tets, bent(tip * (3 * x ** 2 - x ** 3) / 2, tip * (6 * x - 3 * x ** 2) / 600), root)
        assert bool(why) == large, (tip, why)
    # clamped at both ends: half of the thickness
    for mid, large in ((0.45, False), (0.55, True)):
        move = bent(mid * 16 * (x * (1 - x)) ** 2, mid * 32 * x * (1 - x) * (1 - 2 * x) / 300)
        assert bool(fem_trust.large_deflection(xyz, tets, move, far)) == large, mid
    # free to draw in at the far end, it does not stretch
    roller = root + [(far[1][0], [2])]
    assert fem_trust.large_deflection(xyz, tets, move, roller) is None
    # a corner that turns alone, as at the rim of a bonded gasket, is not the part
    spin = xyz * 0.0
    spin[0] = [0.0, 0.0, 2.0]
    assert fem_trust.rotation(xyz, tets, spin) == 0.0
    # an arm on a block that outweighs it 300 times, and that block on the arm as its spring
    base, brick = _block((60, 60, 40), (3, 3, 2))
    arm, thin = _block((100, 5, 1), (40, 2, 1))
    both, all_ = np.vstack([base, arm + [60, 27, 20]]), np.vstack([brick, thin + len(base)])
    at = np.clip(both[:, 0] - 60, 0, None) / 100
    for turn, large in ((0.1, False), (0.2, True)):
        bow = np.stack([-turn * at * (both[:, 2] - 20.5), 0 * at, turn * 50 * at ** 2], axis=1)
        for move in (bow, bow - [0, 0, turn * 50]):
            assert bool(fem_trust.large_deflection(both, all_, move)) == large, turn
    # a part carried along by its supports has not deflected
    assert fem_trust.large_deflection(xyz, tets, xyz * 0 + [0, 0, 50.0], far) is None

    # a square plate on edges that only hold it up: once its thickness, since nothing holds it out
    xyz, tets = _block((100, 100, 2), (16, 16, 1))
    x, y = np.pi * xyz[:, 0] / 100, np.pi * xyz[:, 1] / 100
    edge = [(np.flatnonzero((np.abs(xyz[:, :2] - 50) == 50).any(axis=1)), [2])]
    for mid, large in ((1.8, False), (2.2, True)):
        move = np.stack([0 * x, 0 * x, mid * np.sin(x) * np.sin(y)], axis=1)
        assert bool(fem_trust.large_deflection(xyz, tets, move, edge)) == large, mid


def test_linear_tets_lock_in_bending_only():
    xyz, tets = _block((300, 10, 1), (60, 2, 1))
    x, z = xyz[:, 0], xyz[:, 2] - 0.5
    curl = np.stack([-1e-3 * x * z, 0 * x, 0.5e-3 * x ** 2], axis=1)
    pull = np.stack([1e-3 * x, -3e-4 * xyz[:, 1], -3e-4 * z], axis=1)
    assert "shear-lock" in fem_trust.locking_doubt(fem_trust.locking(xyz, tets, curl))
    assert fem_trust.locking(xyz, tets, pull) < 1e-12
    assert fem_trust.locking_doubt(fem_trust.locking(xyz, np.hstack([tets, tets[:, :1].repeat(6, 1)]), curl)) is None


def test_a_part_that_only_turns_is_not_strained():
    """With large deflection on, a strip rolled up has the strain of its bending and not that of its turning."""
    xyz, tets = _block((100, 5, 1), (50, 2, 1))

    def rolled(arc):
        r = 100 / arc
        a, depth = xyz[:, 0] / r, r - (xyz[:, 2] - 0.5)
        return np.stack([depth * np.sin(a) - xyz[:, 0], 0 * a, r - depth * np.cos(a) - xyz[:, 2] + 0.5], axis=1)
    assert fem_trust.past_curve(xyz, tets, rolled(math.pi / 3), 0.02, False) is None
    assert "Past the yield curve" in fem_trust.past_curve(xyz, tets, rolled(math.pi), 0.005, False)
    for degrees in (2, 10, 45):
        assert fem_trust.locking(xyz, tets, rolled(math.radians(degrees)), False) > 0.2, degrees


def test_a_lone_flat_element_is_read():
    """No edge of its first corner runs along the stress."""
    xyz = np.array([[0, 0, 0], [0.1, 1, 0], [0.1, 0, 1], [-0.1, 1, 1.0]])
    assert math.isclose(fem_trust.nominal(xyz, np.array([[0, 1, 2, 3]]), _stress(xyz, 300.0), 0), 300.0, rel_tol=1e-6)


def test_a_hinge_in_a_thin_arm_is_past_the_curve():
    """The first 10 mm of a 100 x 5 x 1 arm fold; the arm is 0.35 % of the volume of the part."""
    base, brick = _block((60, 60, 40), (3, 3, 2))
    arm, thin = _block((100, 5, 1), (100, 2, 2))
    xyz, tets = np.vstack([base, arm + [60, 27, 20]]), np.vstack([brick, thin + len(base)])
    along = np.clip(xyz[:, 0] - 60, 0, None)
    for strain, past in ((0.05, False), (0.4, True)):
        turn, low = 2 * strain * np.minimum(along, 10), np.where(along < 10, strain * along ** 2, strain * (100 + 20 * (along - 10)))
        move = np.stack([-turn * (xyz[:, 2] - 20.5), 0 * along, low], axis=1)
        assert ("Past the yield curve" in (fem_trust.past_curve(xyz, tets, move, 0.2, True) or "")) == past, strain


def test_bonded_parts_keep_their_own_stress():
    """At a bond the solver gives the mean of both: 60 MPa for a glue that carries 1.8, 200 for a foil that carries 400."""
    def judged(mid, matrix, layer, strain, **how):
        xyz, tets = _block((40, 20, 10), (8, 4, 10))
        inner = {i + 1 for i, t in enumerate(tets) if abs(xyz[t, 2].mean() - 5) < mid / 2}
        outer = set(range(1, len(tets) + 1)) - inner
        parts = {n: {"props": {"youngs_mpa": e, "yield_mpa": sy, "poisson": 0.3, "density_kg_m3": 7850.0 if e > 1e4 else 1100.0},
                     "name": n, "plastic": None} for n, (e, sy) in (("matrix", matrix), ("layer", layer))}
        s, n = np.zeros(len(xyz)), np.zeros(len(xyz))
        for own, name in ((inner, "layer"), (outer, "matrix")):
            for i in own:
                s[tets[i - 1]] += strain * parts[name]["props"]["youngs_mpa"]
                n[tets[i - 1]] += 1
        ids = np.arange(1, len(xyz) + 1)
        deck = {"nodes": dict(zip(ids.tolist(), xyz.tolist())), "elems": {i + 1: (t + 1).tolist() for i, t in enumerate(tets)},
                "elsets": {"A": outer, "B": inner}, "sections": {"A": "matrix", "B": "layer"}, "nsets": {}, "solid": True}
        fields = [{"DISP": (ids, strain * xyz * [1, -0.3, -0.3]), "STRESS": (ids, _stress(xyz, s / n))}]
        return fem_trust.judge("static", deck, fields, parts, **how)
    trust, said = judged(2, (200000.0, 250.0), (3000.0, 40.0), 6e-4)
    assert trust == {"trusted": True, "reasons": []} and not said, (trust, said)
    trust, _ = judged(2, (2300.0, 40.0), (200000.0, 250.0), 2e-3)
    assert not trust["trusted"] and "layer yields at 250" in trust["reasons"][0] and len(trust["reasons"]) == 1, trust
    # a solve whose stress does not follow from the strain alone says what it leaves out
    trust, _ = judged(2, (200000.0, 250.0), (3000.0, 40.0), 6e-4, linear=False)
    assert trust["trusted"] and "interface with matrix" in trust["not_checked"][0], trust


def test_a_steel_with_no_grade_leaves_the_question_open():
    xyz, tets = _block((40, 10, 10), (8, 2, 2))
    ids = np.arange(1, len(xyz) + 1)
    deck = {"nodes": dict(zip(ids.tolist(), xyz.tolist())), "elems": {i + 1: (t + 1).tolist() for i, t in enumerate(tets)},
            "elsets": {"A": set(range(1, len(tets) + 1))}, "sections": {"A": "M"}, "nsets": {}, "solid": True}
    for name, e, mpa, trusted, said in (("Steel", 210000.0, 100, True, None), ("Steel", 210000.0, 400, True, "steel yields from 100 MPa"),
                                        ("Steel", 210000.0, 3000, False, "no steel carries more than 2500"),
                                        ("Aluminium", 70000.0, 900, False, "no aluminium carries more than 750"),
                                        ("Copper", 117000.0, 20, True, None), ("Copper", 117000.0, 60, True, "copper yields from 33 MPa"),
                                        ("Brass", 105000.0, 900, False, "no brass carries more than 700"),
                                        ("Stainless", 193000.0, 3000, False, "no stainless steel carries more than 2500"),
                                        ("Generic", 210000.0, 100, True, None)):
        fields = [{"DISP": (ids, mpa / e * xyz * [1, -0.3, -0.3]), "STRESS": (ids, _stress(xyz, mpa))}]
        cards = {"M": {"props": {"youngs_mpa": e, "poisson": 0.3}, "name": name, "plastic": None}}
        trust, warned = fem_trust.judge("static", deck, fields, cards)
        assert trust["trusted"] == trusted and (said or "") in " ".join(trust["reasons"] + warned), (name, mpa, trust, warned)
        assert ([trust["unsettled"]] if "unsettled" in trust else []) == warned, (name, mpa, trust, warned)
        assert bool(warned) == (trusted and said is not None), (name, mpa, trust, warned)
        assert "no yield_strength" in trust["not_checked"][0]
    # a column that would buckle at more than half of what the softest steel yields at
    for factor, open_ in ((0.9, False), (4.0, True)):
        fields = [{"DISP": (ids, 0 * xyz), "STRESS": (ids, _stress(xyz, -50.0))}]
        cards = {"M": {"props": {"youngs_mpa": 210000.0, "poisson": 0.3}, "name": "Steel", "plastic": None}}
        trust, warned = fem_trust.judge("buckling", deck, fields, cards, factors=[factor])
        assert trust["trusted"] and ("unsettled" in trust) == open_ == ("carries 200 MPa" in " ".join(warned)), (factor, trust, warned)
    # concrete with its class alone: held where it is pressed, open where it is pulled
    for mpa, trusted in ((-20, True), (-60, False)):
        fields = [{"DISP": (ids, mpa / 32000 * xyz * [1, -0.2, -0.2]), "STRESS": (ids, _stress(xyz, mpa))}]
        cards = {"M": {"props": {"youngs_mpa": 32000.0, "poisson": 0.2, "ucs_mpa": 35.0}, "name": "C35", "plastic": None}}
        trust, _ = fem_trust.judge("static", deck, fields, cards)
        assert trust["trusted"] == trusted and ("C35 is crushed at 35 MPa" in " ".join(trust["reasons"])) != trusted, trust


def test_a_card_has_to_be_of_a_material():
    steel = {"youngs_mpa": 210000.0, "density_kg_m3": 7850.0, "poisson": 0.3, "yield_mpa": 250.0}
    for bad in ({"youngs_mpa": 0.001}, {"youngs_mpa": 2.1e11}, {"poisson": 30.0}, {"poisson": 0.5}, {"yield_mpa": 2.5e8},
                {"uts_mpa": 4e-4}):
        try:
            fem_trust.check_card({**steel, **bad})
        except ValueError as e:
            assert "not physical" in str(e), e
        else:
            raise AssertionError(bad)
    for good in ({}, {"youngs_mpa": 0.05}, {"youngs_mpa": 1.2e6}, {"youngs_mpa": 2.1e8}, {"poisson": 0.499}, {"poisson": 0.0}):
        fem_trust.check_card({**steel, **good})
    doubts = fem_trust.card_doubts
    assert not doubts(steel, "Steel") and not doubts(steel, "Generic")
    for card, name, say in (({"youngs_mpa": 210.0}, "Steel", "for Steel-A36"), ({"youngs_mpa": 210.0}, "Tool steel X", "for steel"), ({"youngs_mpa": 210.0}, "Generic", "nothing as dense"), ({"youngs_mpa": 0.21}, "Generic", "soft as a gel"),
                            ({"yield_mpa": 0.25}, "X", "every solid holds more"),
                            ({"youngs_mpa": 70000.0, "density_kg_m3": 2.7}, "Alu", "Density"),
                            ({"youngs_mpa": 205.0}, "Steel-4140-QT", "for Steel-4140-QT"),
                            ({"yield_mpa": 0.655}, "Steel-4140-QT", "yield strength"), ({"yield_mpa": 25000.0}, "X", "modulus"),
                            ({"youngs_mpa": 2.1e8}, "Steel", "not physical"), ({"cte_per_k": 12.0}, "Steel", "Expansion"),
                            ({"cte_per_k": 12e-9}, "Steel", "Expansion")):
        assert any(say in w for w in doubts({**steel, **card}, name)), (card, name, doubts({**steel, **card}, name))
    # foam, rubber, filled rubber, and a thousand times stiffer stand-in beside a real part
    for card, name in (({"youngs_mpa": 1000.0, "density_kg_m3": 300.0}, "Aluminium foam"),
                       ({"youngs_mpa": 5.0, "density_kg_m3": 1100.0}, "NBR"), ({"youngs_mpa": 5.0, "density_kg_m3": 3000.0}, "Pad")):
        assert not doubts({**card, "yield_mpa": None}, name), name
    for name in ("Rigid", "Steel"):
        assert not doubts({"youngs_mpa": 2.1e8, "density_kg_m3": 7850.0}, name, others=[210000.0]), name
    # a density nothing uses is no reason to doubt a stress
    assert not doubts({**steel, "density_kg_m3": 7.85}, "Generic", used=())
    assert not doubts({**steel, "density_kg_m3": 790.0}, "Generic", used=()) and "sound would run" in doubts({**steel, "density_kg_m3": 790.0}, "Generic")[0]
    # every material of the library is one
    for card in materials._load_corpus().values():
        props = {k: materials.numeric(card, a) for k, a in (("youngs_mpa",) * 2, ("density_kg_m3",) * 2, ("yield_mpa",) * 2,
                                                            ("uts_mpa",) * 2, ("poisson",) * 2, ("cte_per_k",) * 2)}
        fem_trust.check_card(props)
        assert not doubts(props, card["name"]), (card["name"], doubts(props, card["name"]))


def test_strength_comes_from_the_card_then_from_its_name():
    get = fem_trust.strength
    assert get({"youngs_mpa": 205000.0}, "Steel-4140-QT")["limit_mpa"] == 655
    assert get({"youngs_mpa": 205000.0, "yield_mpa": 900.0}, "Steel-4140-QT")["limit_mpa"] == 900
    assert get({"youngs_mpa": 3000.0}, "Steel-4140-QT")["kind"] == "strain"      # that is not 4140
    assert get({"youngs_mpa": 210000.0}, "My steel")["kind"] == "strain"
    # a metal is no grade: bolts are steel too
    for name, e in (("Steel", 210000.0), ("copper", 117000.0)):
        assert get({"youngs_mpa": e}, name)["kind"] == "strain" and "would yield at" in get({"youngs_mpa": e}, name)["source"], name
    assert get({"youngs_mpa": 200000.0}, "Mild-Steel")["limit_mpa"] == 250 and get({"youngs_mpa": 8000.0, "yield_mpa": 60.0})["limit_mpa"] == 60
    # rubber is not "past any strength" at a fifth of its modulus, only no longer linear
    rubber = get({"youngs_mpa": 5.0}, "NBR")
    assert rubber["limit_mpa"] == 1.0 and "rubber is linear up to about 20%" in fem_trust.stress_doubt(1.1, 5.0, "NBR"), rubber
    assert fem_trust.stress_doubt(0.9, 5.0) is None and "breaks at 293" in fem_trust.stress_doubt(300, 124000, "CastIron-GrayClass40")


def test_heat_a_part_does_not_survive():
    assert not fem_trust.heat_doubts([4.0, 3000.0]) and "not physical" in fem_trust.heat_doubts([293.0, 1e6])[0]
    assert "-600 C" in fem_trust.heat_doubts([-327.0, 293.0])[0]           # more heat taken out than there is
    hot, limit = fem_trust.too_hot, fem_trust.strength
    assert "melts at 660" in hot("Alu", 700) and not hot("Alu", 600) and "melts at 1540" in hot("Tool steel", 2000)
    assert not hot("Alumina 99.5", 1500) and not hot("Titanium aluminide", 900)
    al = {"youngs_mpa": 68900.0}
    assert "the cold one's" in hot("AL6061-T6", 300, limit(al, "AL6061-T6")) and not hot("AL6061-T6", 150, limit(al, "AL6061-T6"))
    assert not hot("AL6061-T6", 300, limit({**al, "yield_mpa": 60.0}, "AL6061-T6")) and not hot("AL6061-T6", 300)


def test_a_yield_curve_is_of_its_material_and_long_enough():
    steel = {"youngs_mpa": 210000.0, "yield_mpa": 250.0}
    doubts = fem_trust.curve_doubts
    assert not doubts([[250, 0], [450, 0.2]], steel, "S") and not doubts([[1900, 0], [2300, 0.05]], {"youngs_mpa": 210000.0}, "Steel")
    assert "0.001 times" in doubts([[0.25, 0], [0.45, 0.2]], steel, "S")[0] and "20 % is 0.2" in doubts([[250, 0], [450, 20]], steel, "S")[0]
    xyz, tets = _block((100, 10, 10), (20, 2, 2))

    def pulled(e, end, linear):
        return fem_trust.past_curve(xyz, tets, xyz * [e, -e / 2, -e / 2], end, linear)
    assert not pulled(0.05, 0.2, True) and "Past the yield curve" in pulled(0.25, 0.2, False)
    assert "geometric_nonlinearity" in pulled(0.15, 0.2, True) and not pulled(0.15, 0.2, False)


def test_a_shaken_part_past_yield():
    judge = fem_trust.past_strength_shaken
    assert judge(80.0, STEEL_250) == (None, None) and "3-sigma is 360 MPa" in judge(120.0, STEEL_250)[1]
    assert "Past elastic" in judge(260.0, STEEL_250)[0]


def test_loads_no_part_carries():
    assert fem_trust.pressure_doubt(100000.0, "pressure") and fem_trust.pressure_doubt(-8000.0, "pressure")
    assert not fem_trust.pressure_doubt(1000.0, "pressure") and not fem_trust.pressure_doubt(-5.0, "pressure")
    for g, slip in ((1, False), (9.81, True), (9.80665, True), (9810, True), (10, False), (50, False), (20000, False), (1.05e6, False), (196200, True), (9806.65 * 12.5, True), (122583, True), (147100, True), (3e6, True)):
        assert bool(fem_trust.gravity_doubt(g)) == slip, g
    assert "ultracentrifuge" in fem_trust.gravity_unsure(6e5) and not fem_trust.gravity_unsure(2e4) and fem_trust.gravity_unsure(49033.25) and not fem_trust.gravity_unsure(196200)
    assert fem_trust.too_hot("nickel aluminium bronze", 1400.0) and fem_trust.too_hot("nickel brass", 1200.0)
    assert not fem_trust.too_hot("Low Brass", 960.0) and not fem_trust.too_hot("Brass-C23000", 980.0)
    hub = machine_elements.press_fit_stress(30, 60, 0.5, 30, "Concrete")
    assert hub["valid_range_ok"] is None and hub["pass"] is None, hub


def test_real_materials_past_the_usual():
    of = fem_trust.strength
    # DC07 yields from 100 MPa, 1060-O at 17; a stainless name is not plain steel; bronzes, alumel and cupronickel are no aluminium or copper
    assert of({"youngs_mpa": 210000.0}, "my steel")["soft_mpa"] == 100.0 and of({"youngs_mpa": 70000.0}, "alu sheet")["soft_mpa"] == 15.0
    assert of({"youngs_mpa": 195000.0}, "stainless steel sheet")["metal"] == "stainless steel"
    assert not fem_trust.too_hot("aluminium bronze", 900.0) and not fem_trust.too_hot("copper nickel 70/30", 1150.0)
    assert not fem_trust.too_hot("gilding brass", 1000.0) and fem_trust.too_hot("Brass-C36000", 1000.0) and "melts" in fem_trust.too_hot("cast aluminium", 900.0)
    # E-glass fibre holds 3445 MPa at 76 GPa and a laminate 1180 at 44.6, which no metal does: open without a name, wrong past it
    doubt, open_ = fem_trust.stress_doubt, material_trust.stress_unheld
    for mpa, e in ((3445.0, 76000.0), (1180.0, 44600.0)):
        assert not doubt(mpa, e) and "glass fibre" in open_(mpa, e, None), (mpa, e)
    assert doubt(5000.0, 70000.0) and doubt(4500.0, 210000.0) and not open_(1000.0, 70000.0, None)
    hub = machine_elements.press_fit_stress(30, 60, 1.4, 30, "Magnesium AZ91", youngs_modulus_mpa=70000.0)
    assert hub["valid_range_ok"] is None and hub["pass"] is None, hub
    assert vibration.harmonic_beam_doubts(0.1, 0.02, 70e9, 1e-3, 8)
    # steel in g/cm3 beside a nylon part, under no name
    assert "melamine" in material_trust.card_doubts({"youngs_mpa": 210000.0, "density_kg_m3": 7.85}, "Generic", others=(2000.0,))[0]
    # torsion and wire drawing go past 200 %, and read as per cent all the same
    steel = {"youngs_mpa": 210000.0, "yield_mpa": 250.0}
    assert "reads as per cent" in fem_trust.curve_doubts([[250, 0], [900, 5]], steel, "S")[0]
    assert "not physical" in fem_trust.curve_doubts([[250, 0], [900, 20]], steel, "S")[0]
    # Timoshenko's beam of h/L = 0.1 clamped at both ends rings 6.3 % and 12.9 % lower than Euler's in its first two modes
    beam = vibration.beam_natural_frequencies(100, 10, 10, "clamped_clamped", youngs_gpa=210, density_kg_m3=7850)
    assert beam["valid_range_ok"] is False and "about 6%" in beam["warnings"][-1], beam
    assert vibration.beam_natural_frequencies(100, 10, 10, "simply_supported", youngs_gpa=210, density_kg_m3=7850)["valid_range_ok"] is True


def test_closed_forms_doubt_what_they_are_given():
    given = fem_trust.given_doubts
    assert not given(youngs_gpa=210, yield_mpa=250, density_kg_m3=7850) and not given("Steel-4140-QT", youngs_gpa=190)
    assert "youngs_gpa" in given(youngs_gpa=210000)[0] and "Steel-4140-QT" in given("Steel-4140-QT", youngs_gpa=0.2)[0]
    for call, say in (
            (lambda: buckling.beam_buckling(1000, diameter_mm=20, youngs_gpa=2.1e-7, yield_mpa=250), "youngs_gpa"),
            (lambda: nonlinear.plastic_collapse(100, 10, 10, yield_mpa=2.5e8), "yield_mpa"),
            (lambda: nonlinear.elastica_deflection(200, 300, width_mm=10, height_mm=5, material="AL6061-T6"), "yields at 276 MPa"),
            (lambda: nonlinear.hertz_contact(2000, 5, youngs1_gpa=210, poisson1=0.3), "hardest material"),
            (lambda: plates.plate_check("circular", 20, 10000, diameter_mm=400, support="clamped", material="AL6061-T6"), "yields at 276 MPa"),
            (lambda: vibration.beam_natural_frequencies(300, 20, 5, youngs_gpa=210, density_kg_m3=7.85), "density"),
            (lambda: vibration.beam_natural_frequencies(30, 10, 10, youngs_gpa=210, density_kg_m3=7850), "stocky"),
            (lambda: laminate.laminate_properties([{"E": 210e9, "nu": 0.3, "thickness": 1}]), "layer 0: E"),
            (lambda: buckling.beam_buckling(1000, diameter_mm=0.02, youngs_gpa=210, yield_mpa=250), "its own weight"),
            (lambda: buckling.beam_buckling(1000, diameter_mm=20, youngs_gpa=0.21, yield_mpa=250), "half its modulus"),
            (lambda: buckling.beam_buckling(1000, diameter_mm=20, youngs_gpa=210, yield_mpa=0.25), "every solid holds more"),
            (lambda: buckling.beam_buckling(1e9, width_mm=1e8, height_mm=1e8, youngs_gpa=210, yield_mpa=250), "10 km"),
            (lambda: nonlinear.plastic_collapse(100, 10, 0.01, yield_mpa=250), "before it yields"),
            (lambda: nonlinear.plastic_collapse(1000, 10, 5, material="AL6061-T6"), "before it yields"),
            (lambda: nonlinear.elastica_deflection(20000, 100, width_mm=10, height_mm=10, youngs_gpa=210), "no solid of this stiffness"),
            (lambda: nonlinear.elastica_deflection(20, 20, width_mm=10, height_mm=10, youngs_gpa=210), "also shears"),
            (lambda: nonlinear.hertz_contact(5000, 10, youngs1_gpa=210, poisson1=0.3, radius2_mm=-10.01), "fills its socket"),
            (lambda: plates.plate_check("circular", 30, 6000, diameter_mm=500, material="CastIron-GrayClass40"), "breaks at 293 MPa"),
            (lambda: vibration.beam_natural_frequencies(300, 20, 5, youngs_gpa=0.21, density_kg_m3=7850), "nothing as dense"),
            (lambda: vibration.beam_natural_frequencies(300, 20, 0.005, youngs_gpa=210, density_kg_m3=7850), "own weight"),
            (lambda: vibration.beam_natural_frequencies(80, 10, 10, n_modes=3, youngs_gpa=210, density_kg_m3=7850), "fewer n_modes"),
            (lambda: vibration.beam_natural_frequencies(100, 2, 50, youngs_gpa=210, density_kg_m3=7850), "bends across width_mm"),
            (lambda: nonlinear.plastic_collapse(500, 2, 50, yield_mpa=355), "sideways at about 138 N, before it collapses at 888 N"),
            (lambda: nonlinear.plastic_collapse(1500, 2, 50, yield_mpa=355, support="simply_supported"), "buckles sideways"),
            (lambda: nonlinear.plastic_collapse(500, 6, 50, yield_mpa=355), "so near the 2660 N of its collapse"),
            (lambda: nonlinear.elastica_deflection(200, 500, 210, 2, 50, i_mm4=2 * 50 ** 3 / 12), "buckles sideways"),
            (lambda: nonlinear.elastica_deflection(200, 500, 210, 2, 50), "buckles sideways"),
            (lambda: nonlinear.elastica_deflection(200, 300, i_mm4=104.0, height_mm=5, material="AL6061-T6"), "yields at 276 MPa"),
            (lambda: plates.plate_check("circular", 10, 1000, diameter_mm=300, material="N-BK7"), "breaks at 50 MPa"),
            (lambda: vibration.harmonic_response(100, 1e-12), "damping_ratio"),
            (lambda: vibration.random_vibration([5000], [[20, 0.01], [2000, 0.01]]), "no mode is inside"),
            (lambda: vibration.random_vibration([300], [[20, 1e4], [2000, 1e4]]), "g2/Hz"),
            (lambda: vibration.random_vibration([300], [[20, 0.01], [2000, 0.01]], q=1e11), "q = 1e+11"),
            (lambda: vibration.random_vibration([300], [[20, 0.01], [2000, 0.01]], modal_stress_mpa_per_g=1e6), "any solid carries"),
            (lambda: laminate.laminate_properties([{"material": "AL6061-T6", "thickness": 1}], delta_T=2e4), "delta_T"),
            (lambda: laminate.laminate_properties([{"E": 210000, "nu": 0.3, "thickness": 1}], force_n=1e6), "no solid of this stiffness")):
        r = call()
        assert r["valid_range_ok"] is False and say in " ".join(r["warnings"]), (say, r["warnings"])
    for r in (nonlinear.elastica_deflection(5, 300, width_mm=10, height_mm=2, material="AL6061-T6"),
              nonlinear.hertz_contact(500, 5, youngs1_gpa=210, poisson1=0.3), nonlinear.hertz_contact(500, 5, youngs1_gpa=310, poisson1=0.27),
              plates.plate_check("circular", 8, 50, diameter_mm=400, material="AL6061-T6"),
              vibration.beam_natural_frequencies(110, 10, 10, youngs_gpa=210, density_kg_m3=7850),
              nonlinear.plastic_collapse(100, 10, 10, yield_mpa=250), nonlinear.plastic_collapse(300, 10, 20, yield_mpa=250),
              nonlinear.elastica_deflection(5, 300, i_mm4=6.67, height_mm=2, material="AL6061-T6"),
              plates.plate_check("circular", 10, 100, diameter_mm=300, material="N-BK7"),
              plates.plate_check("circular", 10, 100, diameter_mm=300, youngs_gpa=70),
              # a 10 m boom in orbit has no weight; a strip, a 100:1 leaf, a ball in an open race, 6 bar on cast iron
              vibration.beam_natural_frequencies(30000, 50, 50, "free_free", youngs_gpa=70, density_kg_m3=2700),
              buckling.beam_buckling(300, width_mm=20, height_mm=0.5, youngs_gpa=193, yield_mpa=215),
              nonlinear.plastic_collapse(500, 20, 5, yield_mpa=503), nonlinear.elastica_deflection(20, 50, width_mm=10, height_mm=10, youngs_gpa=210),
              nonlinear.hertz_contact(500, 6, youngs1_gpa=208, poisson1=0.3, radius2_mm=-12.5),
              plates.plate_check("circular", 30, 600, diameter_mm=500, material="CastIron-GrayClass40"),
              vibration.harmonic_response(100, 1e-6), vibration.random_vibration([300], [[20, 1], [2000, 1]], q=50)):
        assert r["valid_range_ok"] and not r["warnings"], r
    # glass breaks when it is pulled, not when it is pressed as hard
    glass = lambda f: " ".join(laminate.laminate_properties(  # noqa: E731
        [{"material": m, "thickness": 1} for m in ("N-BK7", "AL6061-T6", "N-BK7")], force_n=f, width_mm=1)["warnings"])
    assert "N-BK7 breaks at 50 MPa" in glass(300) and not glass(-300) and "over 20 times" in glass(-3000) and "no brittle solid" in glass(-9000)
    # what was not given to check it by is an open question, and what theory leaves out is said
    for r, say in ((nonlinear.elastica_deflection(5, 300, i_mm4=6.67, material="AL6061-T6"), "give height_mm beside i_mm4"),
                   (laminate.laminate_properties([{"material": m, "thickness": 1} for m in ("AL6061-T6", "Steel-Generic", "AL6061-T6")],
                                                 force_n=300, width_mm=1), "steel yields from 100 MPa"),
                   (plates.plate_check("circular", 10, 1000, diameter_mm=300, youngs_gpa=210, material="Tool steel"), "steel yields from 100 MPa")):
        assert r["valid_range_ok"] is None and say in r["warnings"][0], r
    # a ball on glass, and on a steel of no grade; a roller cracks no ring, and a light touch neither
    ball = lambda n, m, **k: nonlinear.hertz_contact(n, 5, material1=m, **k)  # noqa: E731
    for n, m, say in ((100, "N-BK7", "ring crack"), (100, "Steel-Generic", "no yield strength is known for Steel-Generic")):
        assert ball(n, m)["valid_range_ok"] is None and say in ball(n, m)["warnings"][0], ball(n, m)
    assert ball(1, "N-BK7")["valid_range_ok"] and ball(100, "N-BK7", length_mm=20)["valid_range_ok"] and ball(1e-3, "Steel-Generic")["valid_range_ok"]
    # laminated glass was held against what glass breaks at, a layer that is only a modulus against nothing
    pane = [{"material": m, "thickness": 1} for m in ("Glass", "PVC", "Glass")]
    assert laminate.laminate_properties(pane, force_n=40, width_mm=1)["valid_range_ok"] is True
    r = laminate.laminate_properties([{"youngs_mpa": 70000, "nu": 0.3, "thickness": 1}] * 2, force_n=40, width_mm=1)
    assert r["valid_range_ok"] is None and "no layer carries a yield" in r["warnings"][0], r
    r = vibration.beam_natural_frequencies(80, 10, 10, youngs_gpa=210, density_kg_m3=7850)
    assert r["valid_range_ok"] and r["n_modes"] == 2 and "from 3 on are left out" in r["warnings"][0], r
    r = vibration.beam_natural_frequencies(300, 2, 20, youngs_gpa=210, density_kg_m3=7850)
    assert r["valid_range_ok"] and "at 18.57 Hz" in r["warnings"][0], r
    # what is no number has no answer
    nan, inf = math.nan, math.inf
    for call in (lambda x: buckling.beam_buckling(x, diameter_mm=20, youngs_gpa=210, yield_mpa=250),
                 lambda x: buckling.beam_buckling(1000, diameter_mm=20, youngs_gpa=210, yield_mpa=250, load_n=x),
                 lambda x: nonlinear.plastic_collapse(100, 10, x, yield_mpa=250), lambda x: nonlinear.elastica_deflection(x, 300, 70, 10, 2),
                 lambda x: nonlinear.hertz_contact(50, 5, 210, 0.3, radius2_mm=x), lambda x: nonlinear.hertz_contact(50, 5, 210, x),
                 lambda x: plates.plate_check("circular", 5, x, diameter_mm=300, youngs_gpa=210),
                 lambda x: vibration.beam_natural_frequencies(300, x, 5, youngs_gpa=210, density_kg_m3=7850),
                 lambda x: vibration.harmonic_response(100, 0.02, frequency_hz=x), lambda x: vibration.harmonic_response(100, 0.02, 50, x),
                 lambda x: vibration.random_vibration([300], [[20, x], [2000, 0.01]]),
                 lambda x: vibration.random_vibration([300], [[20, 0.01], [2000, 0.01]], 10, x),
                 lambda x: laminate.laminate_properties([{"E": 210000, "nu": 0.3, "thickness": 1}], moment_nmm=x),
                 lambda x: laminate.laminate_properties([{"E": 210000, "nu": x, "thickness": 1}])):
        for x in (nan, inf, -inf):
            _raises("", call, x)
    _raises("not physical", nonlinear.hertz_contact, 50, 5, 210, 0.7)
    _raises("PSD level", vibration.random_vibration, [300], [[20, -0.1], [2000, 0.01]])
    _raises("youngs_pa", vibration.check_harmonic_beam, 70)
    vibration.check_harmonic_beam(70e9, 2700)


def test_a_run_is_judged_from_its_own_files():
    """Two parts in one deck, the .frd as ccx writes it: only the part whose own yield is passed is named."""
    xyz, tets = _block((40, 10, 10), (8, 2, 2))
    left = {i + 1 for i, t in enumerate(tets) if xyz[t, 0].mean() < 20}
    deck = {"nodes": {i + 1: q for i, q in enumerate(xyz.tolist())}, "elems": {i + 1: [n + 1 for n in t] for i, t in enumerate(tets.tolist())},
            "elsets": {"A": left, "B": set(range(1, len(tets) + 1)) - left}, "sections": {"A": "M1", "B": "M2"},
            "nsets": {"FIXED": {i + 1 for i in np.flatnonzero(xyz[:, 0] == 0).tolist()}}, "solid": True}
    cards = {"M1": {"props": {"youngs_mpa": 205000.0}, "name": "Steel-4140-QT", "plastic": False},
             "M2": {"props": {"youngs_mpa": 68900.0}, "name": "AL6061-T6", "plastic": False}}

    def frd(folder, stress):
        rows = "".join(f" -1{i + 1:10d}" + "".join(f"{v:12.5E}" for v in (1e-3 * q[0], 0, 0)) + "\n" for i, q in enumerate(xyz))
        pull = "".join(f" -1{i + 1:10d}" + "".join(f"{v:12.5E}" for v in (stress, 0, 0, 1, 2, 3)) + "\n" for i in range(len(xyz)))
        with open(os.path.join(folder, "run.frd"), "w", encoding="utf-8") as f:
            f.write(f"  100CL  101 1.0\n -4  DISP        4    1\n -5  D1\n{rows} -3\n -4  STRESS      6    1\n{pull} -3\n")
        return ccx_deck.read_frd(os.path.join(folder, "run.inp"))
    with tempfile.TemporaryDirectory() as d:
        fields = frd(d, 400.0)
        assert len(fields) == 1 and fields[0]["STRESS"][1][0].tolist() == [400, 0, 0, 1, 3, 2], fields    # ccx's zx, yz
        trust, warned = fem_trust.judge("static", deck, fields, cards, {"Fixed": [0, 1, 2]})
        assert not trust["trusted"] and len(trust["reasons"]) == 1 and "AL6061-T6 yields" in trust["reasons"][0], trust
        cards["M2"]["plastic"] = True
        trust, _ = fem_trust.judge("static", deck, fields, cards)
        assert trust["trusted"] and "at its interface with AL6061-T6" in trust["not_checked"][0], trust
        cards["M2"] = {"props": {"youngs_mpa": 70000.0}, "name": "Mine", "plastic": False}
        trust, _ = fem_trust.judge("static", deck, fields, cards)
        assert trust["trusted"] and "Mine" in trust["not_checked"][0], trust
        assert not fem_trust.judge("static", deck, fields, cards, doubts=["no"])[0]["trusted"]
        assert "Johnson" in fem_trust.judge("buckling", deck, fields, cards, factors=[3.0])[0]["reasons"][0]
    assert ccx_deck.static_twin("*NODE\n*STEP\n*BUCKLE\n1\n*CLOAD\n1,1,1\n*END STEP\n") == (
        "*NODE\n*STEP\n*STATIC\n*CLOAD\n1,1,1\n*END STEP\n")
    assert ccx_deck.static_twin("*NODE\n*STEP\n*STATIC\n*CLOAD\n1,1,1\n*END STEP\n\n*STEP, PERTURBATION\n*FREQUENCY\n3\n*END STEP\n") == (
        "*NODE\n*STEP\n*STATIC\n*CLOAD\n1,1,1\n*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n")


# --- live ---------------------------------------------------------------------

def test_heat_is_solved_not_dropped():
    """A bar held at both ends and heated: E alpha dT. Then radiation, which only comes out
    right when the Celsius the tool asks for reaches ccx as kelvin."""
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 60, 10, 10)
        p.on("initial_temperature", temperature=20)
        p.on("temperature", "Face1", "Face2", temperature=120)
        p.mesh(10)
        p.do("fem_run")                             # nothing holds it: heat only
        assert p.do("fem_results")["max_vonmises_mpa"] == 0
        p.on("displacement", "Face1", "Face2", x=0)
        p.on("displacement", "Face3", y=0)
        p.on("displacement", "Face5", z=0)
        assert p.do("fem_run")["analysis_type"] == "thermomech"
        r = p.do("fem_results")
        _near(r["min_principal_mpa"], -E * 12e-6 * 100, 0.01)
        _near(p.do("fem_thermal_results")["temperatures_c"]["mean"], 120.0, 1e-3)
        w.call("fem_modal", analysis=p.a)
        _raises("thermal constraints", p.do, "fem_run")

        p = Part(w, 20, 20, 10)
        p.on("initial_temperature", temperature=80)
        p.on("heatflux", "Face5", flux_type="DFlux", flux=1000)
        p.on("heatflux", "Face6", flux_type="Radiation", ambient_temp=80, emissivity=0.9)
        p.mesh(10)
        p.do("fem_run")
        t = (1000 / 0.9 / 5.670374e-8 + 353.15 ** 4) ** 0.25 - 273.15
        assert abs(p.do("fem_thermal_results")["temperatures_c"]["min"] - t) < 0.5, t


def test_buckling_factor_does_not_depend_on_the_load():
    """Euler for a fixed-free column, at 2.3 x critical, and pulled instead of pushed."""
    if not _live():
        return
    pcr = math.pi ** 2 * E * (20 * 10 ** 3 / 12) / (4 * 200 ** 2)
    with Worker() as w:
        for force, push in ((50000.0, True), (1.0, False)):
            p = Part(w, 200, 20, 10)
            p.on("fixed", "Face1")
            p.on("force", "Face2", force=force, direction=[-1 if push else 1, 0, 0])
            p.mesh(10)
            p.do("fem_buckling")
            p.do("fem_run")
            _near(p.do("fem_buckling_results")["buckling_factors"][0], (1 if push else -1) * pcr / force, 0.02)
        _raises("mode shapes", p.do, "fem_results")
        w.call("fem_set_solver", analysis=p.a)
        p.do("fem_run")
        _near(p.do("fem_result_probe", point=[100, 10, 5])["vonmises_mpa"], 1.0 / 200, 0.02)

        # both ends clamped, one pushed in by 0.5 mm: 4 pi^2 I / (A L^2) over the strain. Asked
        # for its lowest factor only, ccx gave 1.70 here
        p = Part(w, 200, 12, 6)
        p.on("fixed", "Face1")
        p.on("displacement", "Face2", x=-0.5, y=0, z=0)
        p.mesh(6)
        p.do("fem_buckling")
        p.do("fem_run")
        got = p.do("fem_buckling_results")["buckling_factors"]
        assert len(got) == 1, got
        _near(got[0], 4 * math.pi ** 2 * 3 / 200 ** 2 / (0.5 / 200), 0.02)


def test_modal_of_a_pulled_strip_and_of_a_free_bar():
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 200, 10, 2)
        p.on("displacement", "Face1", "Face2", y=0, z=0)
        p.on("displacement", "Face1", x=0)
        p.on("force", "Face2", force=2000)
        p.mesh(6)
        # the far face keeps y and z but may tilt: clamped-pinned, and
        # f0 sqrt(1 + 0.978 T / Tcr) under tension (Bokaian 1990)
        inertia, rho_a = 10 * 2 ** 3 / 12, 7.85e-9 * 20
        f0 = 3.926602 ** 2 / (2 * math.pi) * math.sqrt(E * inertia / rho_a) / 200 ** 2
        pull = math.sqrt(1 + 0.978 * 2000 * 200 ** 2 / (2.0457 * math.pi ** 2 * E * inertia))
        got = {}
        for prestress in (True, False):
            r = w.call("fem_modal", analysis=p.a, n_modes=1, prestress=prestress)
            assert r["prestressed_by"] == (["Force"] if prestress else []), r
            run = p.do("fem_run")
            # a free-vibration modal run (prestress off) applies no forces, so whole_forces is
            # skipped; the leftover Force constraint must not raise a spurious rescaling warning
            assert not any("rescale" in m.lower() for m in run.get("warnings", [])), run.get("warnings")
            r = p.do("fem_modal_results")
            assert r["prestressed"] is prestress, r
            got[prestress] = r["frequencies_hz"][0]
        _near(got[False], f0, 0.02)
        _near(got[True], f0 * pull, 0.03)

        # a blade spun about its root: Southwell, f^2 = f0^2 + 1.193 (rev/s)^2 out of the plane
        p = Part(w, 150, 15, 3)
        p.on("fixed", "Face1")
        p.on("centrifugal", rpm=6000, point=[0, 7.5, 0], direction=[0, 0, 1])
        p.mesh(6)
        w.call("fem_modal", analysis=p.a, n_modes=1)
        p.do("fem_run")
        f0 = 1.875104 ** 2 / (2 * math.pi) * math.sqrt(E / 7.85e-9 * 3 ** 2 / 12) / 150 ** 2
        _near(p.do("fem_modal_results")["frequencies_hz"][0], math.sqrt(f0 ** 2 + 1.193 * 100 ** 2), 0.02)

        p = Part(w, 160, 20, 20)                    # square: bending modes come in equal pairs
        p.mesh(10)
        w.call("fem_modal", analysis=p.a, n_modes=8)
        p.do("fem_run")
        r = p.do("fem_modal_results")
        assert r["rigid_body_modes"] == 6 and len(r["frequencies_hz"]) == 8, r
        a, b = r["frequencies_hz"][6:]
        free = 4.730041 ** 2 / (2 * math.pi) * math.sqrt(E / 7.85e-9 * 20 ** 2 / 12) / 160 ** 2
        _near(a, b, 1e-3)
        assert 0.90 * free < a < free, (a, free)     # shear and rotary inertia lower a stubby bar


def test_the_equation_solver_runs_on_one_thread():
    """ccx's threaded SPOOLES gives a wrong answer about once in a hundred runs, exit code 0."""
    from ankusdrive import ccx_deck
    had = os.environ.pop("CCX_NPROC_EQUATION_SOLVER", None)
    try:
        env = ccx_deck.environment(4)
        assert (env["CCX_NPROC_EQUATION_SOLVER"], env["OMP_NUM_THREADS"]) == ("1", "4"), env
        os.environ["CCX_NPROC_EQUATION_SOLVER"] = "3"           # the user's own choice stands
        assert ccx_deck.environment(4)["CCX_NPROC_EQUATION_SOLVER"] == "3"
    finally:
        os.environ.pop("CCX_NPROC_EQUATION_SOLVER", None)
        if had is not None:
            os.environ["CCX_NPROC_EQUATION_SOLVER"] = had


def test_meshing_again_replaces_the_mesh():
    """A convergence check is fem_mesh and fem_run again, not a second analysis."""
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 60, 10, 6)
        p.on("fixed", "Face1")
        p.on("force", "Face2", force=100, direction=[0, 0, -1])
        tip = {}
        for size in (10, 4):
            mesh = p.mesh(size)
            p.do("fem_run")
            tip[mesh["nodes"]] = p.do("fem_results")["max_displacement_mm"]
        assert len(tip) == 2, tip
        want = 100 * 60 ** 3 / (3 * E * 10 * 6 ** 3 / 12)
        for got in tip.values():
            _near(got, want, 0.03)
        first = p.mesh(3)["handle"]                              # and a mesh that fails keeps the last
        before = p.do("fem_run")["status"]
        try:
            w.call("fem_mesh", analysis=p.a, body=p.body, char_length=5, min_length=9)
        except Exception as e:                                   # noqa: BLE001
            assert "min_length" in str(e), e
        assert before == p.do("fem_run")["status"] == "ok" and first

        # two parts, meshed twice
        up = p.box(60, 10, 6, (0, 0, 6))
        p.material(up)
        for size in (8, 6):
            p.mesh(size, [p.body, up])
        assert p.do("fem_run")["status"] == "ok"


def test_fem_solve_is_the_whole_study():
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 60, 10, 6)
        ends = [{"kind": "fixed", "faces": [1]},
                {"kind": "force", "faces": ["Face2"], "force": 100, "direction": [0, 0, -1]}]
        inertia = 10 * 6 ** 3 / 12

        def solve(conditions=ends, bodies=p.body, materials=STEEL, **a):
            return w.call("fem_solve", bodies=bodies, materials=materials, conditions=conditions, **a)

        r = solve(probes=[[30, 5, 6]])
        _near(r["result"]["max_displacement_mm"], 100 * 60 ** 3 / (3 * E * inertia), 0.03)
        _near(r["probes"][0]["vonmises_mpa"], 100 * 30 * 3 / inertia, 0.03)
        assert r["converged"] is not None and r["change_pct"]["max_displacement_mm"] < 1, r
        assert r["change_pct"]["probe 1 vonmises_mpa"] < 3, r["change_pct"]
        assert len(r["meshes"]) == 2 and r["meshes"][1]["nodes"] > 2 * r["meshes"][0]["nodes"], r["meshes"]
        # the analysis is there to be asked more
        assert w.call("fem_result_probe", analysis=r["analysis"], point=[10, 5, 6])["vonmises_mpa"] > 0

        r = solve(ends[:1], study="modal", n_modes=2, materials="Steel-4140-QT")
        weak = 1.8751 ** 2 / (2 * math.pi * 60 ** 2) * math.sqrt(205000 * inertia / (7.85e-9 * 60))
        _near(r["result"]["frequencies_hz"][0], weak, 0.03)
        assert r["converged"] is True and "warnings" not in r, r

        push = [ends[0], {"kind": "force", "faces": [2], "force": 1000, "direction": [-1, 0, 0]}]
        r = solve(push, study="buckling", n_modes=1, char_length=4)
        _near(1000 * r["result"]["buckling_factors"][0], math.pi ** 2 * E * inertia / (4 * 60 ** 2), 0.03)
        assert r["converged"] is None and "One mesh" in r["warnings"][0], r

        # steel then aluminium in one bar, each with its own card
        q = Part(w, 30, 10, 10)
        far = q.box(30, 10, 10, (30, 0, 0))
        r = solve([{"kind": "fixed", "faces": [{"handle": q.body, "face": 1}]},
                   {"kind": "force", "faces": [{"handle": far, "face": 2}], "force": 1000, "direction": [1, 0, 0]}],
                  [q.body, far], [{**STEEL, "PoissonRatio": "0"}, {**STEEL, "YoungsModulus": "70000 MPa",
                                                                   "PoissonRatio": "0"}])
        _near(r["result"]["max_displacement_mm"], 10 * (30 / E + 30 / 70000), 0.02)

        for why, bad in (("takes no face", dict(conditions=[{"kind": "fixed", "face": [1]}])),
                         ("study must be", dict(study="modes")),
                         ("one per body", dict(materials=[STEEL, STEEL], bodies=q.body)),
                         ("does not have", dict(study="modal", probes=[[0, 0, 0]])),
                         ("above 0", dict(char_length=0))):
            n = len(w.call("list_objects"))
            _raises(why, solve, **{"bodies": q.body, **bad})
            assert len(w.call("list_objects")) == n, f"{why}: the refusal left something behind"


def test_fem_solve_compares_two_different_meshes():
    """Gmsh caps an element at a tenth of the diagonal and sizes curved faces itself, so asking
    for less gave the same mesh twice: nothing changed, and it said converged."""
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        fix = {"kind": "fixed", "faces": [1]}

        def solve(body, *loads, **a):
            return w.call("fem_solve", _timeout=400, bodies=body, materials=STEEL, conditions=[fix, *loads], **a)

        cube = w.call("add_primitive", kind="box", w=100, d=100, h=100)["handle"]
        shear = {"kind": "force", "faces": [2], "force": 1e5, "direction": [0, 0, -1]}
        r = solve(cube, shear)
        assert r["meshes"][1]["nodes"] > 1.3 * r["meshes"][0]["nodes"], r["meshes"]
        # the corner of a clamp is singular
        assert r["converged"] is False and "Not converged: max_vonmises_mpa" in r["warnings"][0], r
        r = solve(cube, shear, char_length=[50, 40])
        assert r["converged"] is None and "nearly the same" in r["warnings"][0], r

        rod = w.call("add_primitive", kind="cylinder", r=5, h=100)["handle"]
        flat = [f["index"] for f in w.call("list_faces", handle=rod) if abs(f["area"] - math.pi * 25) < 0.1]
        fix = {"kind": "fixed", "faces": flat[:1]}
        r = solve(rod, {"kind": "remote", "faces": flat[1:], "point": [0, 0, 100], "moment": [0, 50000, 0]})
        assert r["meshes"][1]["nodes"] > 1.3 * r["meshes"][0]["nodes"], r["meshes"]


def test_ordinary_parts_mesh_the_right_way_out():
    """ccx stopped on 'nonpositive jacobian' in a plain 100 x 20 x 2 strip and in most small bores."""
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        strip = w.call("add_primitive", kind="box", w=100, d=20, h=2)["handle"]
        ends = [{"kind": "fixed", "faces": [1]},
                {"kind": "force", "faces": [2], "force": 10, "direction": [0, 0, -1]}]
        r = w.call("fem_solve", _timeout=400, bodies=strip, materials=STEEL, conditions=ends)
        _near(r["result"]["max_displacement_mm"], 10 * 100 ** 3 / (3 * E * 20 * 8 / 12), 0.03)
        block = w.call("add_primitive", kind="box", w=50, d=50, h=20)["handle"]
        pin = w.call("add_primitive", kind="cylinder", r=2.5, h=40, placement=[25, 25, -10])["handle"]
        holed = w.call("boolean_op", op="cut", base=block, tool=pin)["handle"]
        w.call("fem_solve", _timeout=400, bodies=holed, materials=STEEL, conditions=[
            {"kind": "fixed", "faces": [1]}, {"kind": "pressure", "faces": [2], "pressure": 5}])


def test_fem_solve_says_what_it_cannot_vouch_for():
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        bar = w.call("add_primitive", kind="box", w=100, d=10, h=10)["handle"]
        fix = {"kind": "fixed", "faces": [1]}
        push = {"kind": "force", "faces": [2], "force": 100, "direction": [0, 0, -1]}

        def solve(conditions, **a):
            return w.call("fem_solve", bodies=bar, materials=STEEL, conditions=conditions, **a)

        n = len(w.call("list_objects"))
        for why, conditions, a in (
                ("takes no moment", [fix, {**push, "moment": [0, 5e4, 0]}], {}),
                ("needs force", [fix, {"kind": "force", "faces": [2]}], {}),
                ("takes no x", [{**fix, "x": 0}], {}),
                ("holds nothing", [{"kind": "displacement", "faces": [1]}, push], {}),
                ("has no Face9", [{"kind": "fixed", "faces": [9]}, push], {}),
                ("a point is [x, y, z]", [fix, push], {"probes": [50, 5, 6]}),
                ("a point is [x, y, z]", [fix, push], {"probes": [[50, 5]]}),
                ("unknown field", [fix, push], {"probes": [{"point": [1, 1, 1], "field": "strain"}]})):
            _raises(why, solve, conditions, **a)
            assert len(w.call("list_objects")) == n, f"{why}: the refusal left something behind"

        # a free bar: the elastic modes, not six numbers of round-off
        r = solve([], study="modal", n_modes=2, char_length=[8, 4])
        first = 4.7300 ** 2 / (2 * math.pi * 100 ** 2) * math.sqrt(E * 10 ** 4 / 12 / (7.85e-9 * 100))
        assert r["result"]["rigid_body_modes"] == 6 and r["converged"] is True, r
        _near(r["result"]["frequencies_hz"][6], first, 0.05)            # it is thick for a beam

        # held along x only: it stretches right and drifts
        r = solve([{"kind": "displacement", "faces": [1], "x": 0},
                   {"kind": "force", "faces": [2], "force": 1000, "direction": [1, 0, 0]}], char_length=[8, 4])
        assert any("3 of the part's 6 rigid motions" in t for t in r["warnings"]), r.get("warnings")

        # nothing but round-off is not a change
        r = solve([{"kind": "displacement", "faces": [1], "x": 0}, {"kind": "displacement", "faces": [3], "y": 0},
                   {"kind": "displacement", "faces": [5], "z": 0},
                   {"kind": "initial_temperature", "temperature": 20, "faces": []},
                   {"kind": "temperature", "faces": [1, 2, 3, 4, 5, 6], "temperature": 120}], char_length=[8, 4])
        assert r["result"]["max_vonmises_mpa"] < 0.5 and r["converged"] is True, r

        # every number of a probe counts, and one off the part says so
        r = solve([fix, push], char_length=[8, 4],
                  probes=[{"point": [50, 5, 10], "field": "stress"}, {"handle": bar, "face": 2}, [50, 5, 40]])
        _near(r["probes"][0]["sxx_mpa"], 100 * 50 * 5 / (10 ** 4 / 12), 0.03)
        assert {"probe 1 sxx_mpa", "probe 2 displacement_mm"} <= set(r["change_pct"]), r["change_pct"]
        assert any(t.startswith("probe 3: This point is outside") for t in r["warnings"]), r["warnings"]

        # a refinement outlives the mesh it was made on
        a = r["analysis"]
        mesh = w.call("fem_mesh", analysis=a, body=bar, char_length=6)
        fine = w.call("fem_mesh_refinement", mesh=mesh["handle"], refs=[{"handle": bar, "face": 1}], char_length=1)
        again = w.call("fem_mesh", analysis=a, body=bar, char_length=6)
        assert again["refinements_kept"] == 1 and again["nodes"] > 0.8 * fine["nodes"] > mesh["nodes"], (fine, again)


def test_every_reader_carries_the_verdict_of_the_run():
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 100, 10, 10)
        body = {"analysis": p.a, "body": p.body}
        card = {"Name": "S250", "YoungsModulus": "210000 MPa", "PoissonRatio": "0.3", "Density": "7850 kg/m^3"}
        assert "'250 MPa'" in w.call("fem_set_material", **body, material={**card, "yield_strength": "250 N"})["warnings"][0]
        _raises("not a value in MPa", w.call, "fem_set_material", **body, material={**card, "YoungsModulus": "210000 N"})
        assert "warnings" not in w.call("fem_set_material", **body, material={**card, "yield_strength": "36 ksi"})
        p.on("fixed", "Face1")
        p.on("force", "Face2", force=1500, direction=[0, 0, -1])      # 900 MPa at the root
        p.mesh(6)
        trust = p.do("fem_run")["trust"]
        assert not trust["trusted"] and "S250 yields at 248.2 MPa" in trust["reasons"][0], trust
        assert p.do("fem_results")["trust"] == p.do("fem_result_probe", point=[50, 5, 5])["trust"] == trust
        p.do("fem_buckling")
        assert p.do("fem_run")["trust"] == p.do("fem_buckling_results")["trust"]


def test_two_bonded_materials_are_read_apart():
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 50, 10, 3, yield_strength="250 MPa")
        far = p.box(50, 10, 3, (50, 0, 0))
        p.material(far, Name="Soft", YoungsModulus="3000 MPa", yield_strength="40 MPa")
        p.on("fixed", "Face1")
        p.on("force", "Face2", body=far, force=300, direction=[1, 0, 0])
        p.mesh(5, body=[p.body, far])
        run = p.do("fem_run")
        assert run["trust"]["trusted"] and "valid_range_ok" not in run, run
        at_bond, inside = p.do("fem_result_probe", point=[50, 5, 1.5]), p.do("fem_result_probe", point=[20, 5, 1.5])
        assert "average over both" in at_bond["warnings"][0] and "warnings" not in inside, (at_bond, inside)

        p.do("fem_modal", n_modes=2)
        run = p.do("fem_run")
        assert run["prestressed"] and run["trust"]["trusted"], run
        shake = lambda level: p.do("random_vibration", direction="z", psd_profile=[[20, level], [2000, level]])  # noqa: E731
        calm, hard = shake(1e-4), shake(300)
        assert calm["valid_range_ok"] is True and hard["valid_range_ok"] is False, (calm, hard)
        assert any("1-sigma" in t for t in hard["warnings"]), hard["warnings"]
        for name in os.listdir(run["workdir"]):
            if name.endswith(".inp"):
                os.unlink(os.path.join(run["workdir"], name))
        lost = next(r for r in map(shake, (0.03, 0.1, 0.3, 1, 3)) if 3 * r["rms_stress_mpa"] > 40)
        assert lost["valid_range_ok"] is None and "deck is gone" in " ".join(lost["warnings"]), lost


def test_a_steel_of_no_grade_is_open_in_every_reader():
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        bar = w.call("add_primitive", kind="box", w=60, d=10, h=10)["handle"]
        r = w.call("fem_solve", bodies=bar, materials=STEEL, char_length=[8], conditions=[
            {"kind": "displacement", "faces": [1], "x": 0}, {"kind": "displacement", "faces": [3], "y": 0},
            {"kind": "displacement", "faces": [5], "z": 0}, {"kind": "force", "faces": [2], "force": 40000}])
        assert r["trust"]["trusted"] and r["valid_range_ok"] is None and "unsettled" not in r["trust"], r
        assert any("steel yields from 100 MPa" in t for t in r["warnings"]), r["warnings"]
        seen = w.call("fem_result_probe", analysis=r["analysis"], point=[30, 5, 5])
        assert seen["valid_range_ok"] is None and "steel yields from 100 MPa" in " ".join(seen["warnings"]), seen
        # the modes of the bar under that pull, and what shakes it
        w.call("fem_modal", analysis=r["analysis"], n_modes=2)
        w.call("fem_run", analysis=r["analysis"])
        seen = w.call("fem_modal_results", analysis=r["analysis"])
        assert seen["valid_range_ok"] is None and sum("Under the loads that prestress it: no strength" in t for t in seen["warnings"]) == 1, seen


def test_a_gravity_only_a_centrifuge_makes_is_open():
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        cube = w.call("add_primitive", kind="box", w=2, d=2, h=2)["handle"]
        for g, says, verdict in ((-49033.25, "reads as 5 g", None), (-9806.65 * 20, "reads as 20 g", False)):
            r = w.call("fem_solve", bodies=cube, materials={**STEEL, "yield_strength": "250 MPa"}, char_length=[1], conditions=[
                {"kind": "fixed", "faces": [1]}, {"kind": "gravity", "direction": [0, 0, g]}])
            assert (r["valid_range_ok"] if r["trust"]["trusted"] else False) is verdict and says in str(r), r


def test_two_materials_write_their_deck_quickly():
    """FreeCAD took 100 s to sort 60,000 nodes between two materials, and the client gave up at
    120. Ours must sort them the same way."""
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        core = w.call("add_primitive", kind="cylinder", r=10, h=15)["handle"]
        case = w.call("boolean_op", op="cut", base=w.call("add_primitive", kind="cylinder", r=12, h=15)["handle"],
                      tool=w.call("add_primitive", kind="cylinder", r=10, h=15)["handle"])["handle"]
        cap = w.call("add_primitive", kind="box", w=30, d=30, h=5, placement=[-15, -15, 15])["handle"]
        a = w.call("fem_new_analysis")["handle"]
        w.call("fem_mesh", analysis=a, body=[core, case, cap], char_length=8)
        got = w.call("run_script", code="""
import sys, time
from femmesh import meshtools
worker = next(m for m in list(sys.modules.values()) if hasattr(m, "_fem_elements_by_solid"))
M = [o for o in FreeCAD.ActiveDocument.Objects if o.isDerivedFrom("Fem::FemMeshObject")][0]
solids = M.Shape.Shape.Solids
table = meshtools.get_femelement_table(M.FemMesh)
t = time.time()
new = worker._fem_elements_by_solid(M.Shape.Shape, table, M.FemMesh, solids)
new_s = time.time() - t
old = []
for s in solids:
    on = set(M.FemMesh.getNodesBySolid(s))
    old.append({i for i, n in table.items() if on.issuperset(n)})
__result__ = {"same": new is not None and [set(n) for n in new] == old, "sizes": [len(o) for o in old],
              "s": new_s}
""")["result"]
        assert got["same"] and min(got["sizes"]) > 50 and got["s"] < 5, got


def test_two_bodies_in_contact_and_bonded():
    """Two touching blocks squeezed by 0.02 mm over 20 mm of steel."""
    if not _live():
        return
    with Worker() as w:
        def stack(card=None, **both):
            p = Part(w, 20, 20, 10, **both)
            p.up = p.box(20, 20, 10, (0, 0, 10))
            p.material(p.up, **{**both, **(card or {})})
            p.on("displacement", "Face5", z=0)
            p.on("displacement", "Face6", body=p.up, z=-0.02)
            for b in (p.body, p.up):
                p.on("displacement", "Face1", body=b, x=0)
                p.on("displacement", "Face3", body=b, y=0)
            return p

        def touch(p):
            return w.call("contact_setup", analysis=p.a, slope=1e6, face_pairs=[
                {"a": {"handle": p.body, "face": "Face6"}, "b": {"handle": p.up, "face": "Face5"}}])

        p = stack()
        touch(p)
        assert p.mesh(6, [p.body, p.up])["bonded"] is False
        r = p.do("fem_run")
        want = 0.02 / (20 / E + 1e-6)               # the contact is a spring of 1e6 MPa/mm
        for z in (5, 15):
            _near(p.do("fem_result_probe", point=[10, 10, z], field="stress")["szz_mpa"], -want, 0.01)
        push = sorted(f[2] for f in r["reactions_n"].values())
        _near(push[-1], want * 400, 0.01)
        _near(push[0], -want * 400, 0.01)

        p = stack()
        assert p.mesh(6, [p.body, p.up])["bonded"] is True
        touch(p)
        _raises("bonded=false", p.do, "fem_run")
        p.do("fem_modal")
        _raises("cannot carry contact", p.do, "fem_run")

        p = Part(w, 20, 20, 10)
        p.on("fixed", "Face5")
        p.mesh(10, [p.body, p.box(20, 20, 10, (0, 0, 10))])
        _raises("has 0 materials", p.do, "fem_run")

        p = stack({"YoungsModulus": "70000 MPa"}, PoissonRatio="0")
        p.mesh(6, [p.body, p.up])
        r = p.do("fem_run")
        # no Poisson effect, so exactly two springs in series
        push = max(f[2] for f in r["reactions_n"].values())
        _near(push, 400 * 0.02 / (10 / E + 10 / 70000), 1e-3)

        w.call("fem_set_material", analysis=p.a, body=p.up, solids=[1], material={
            "YoungsModulus": "70000 MPa", "PoissonRatio": "0"})     # again: it replaces
        assert p.do("fem_run")["status"] == "ok"


def test_new_loads_and_signed_stress():
    if not _live():
        return
    with Worker() as w:
        p = Part(w, 100, 10, 10)
        p.on("fixed", "Face1")
        r = p.on("force", "Face2", force=300, direction=[0, 0, -2])
        assert r["direction_vector"] == [0, 0, -1] and r["total_force_n"] == 300, r
        p.on("gravity", direction=[0, 0, -100])
        p.mesh(5)
        r = p.do("fem_run")
        weight = 7.85e-9 * 1e4 * 100 * 9806.65
        _near(r["reaction_force_n"][2], 300 + weight, 1e-3)
        bend = (300 * 50 + weight / 2 * 50 / 2) * 6 / 1000    # at mid length, top in tension
        for z, sign in ((10, 1), (0, -1)):
            got = p.do("fem_result_probe", point=[50, 5, z], field="stress")["sxx_mpa"]
            _near(got, sign * bend, 0.05)

        p = Part(w, 100, 10, 10)                     # 50 Nm at the end: Saint-Venant twist
        p.on("fixed", "Face1")
        p.on("remote", "Face2", point=[100, 5, 5], moment=[50000, 0, 0])
        p.mesh(3)
        p.do("fem_run")
        twist = 50000 * 100 / (0.1406 * 1e4 * E / 2.6)
        _near(p.do("fem_results")["max_displacement_mm"], twist * math.hypot(5, 5), 0.03)

        p = Part(w, 200, 10, 10)                     # spun about its end: rho omega^2 L^2 / 2
        p.on("displacement", "Face1", x=0)
        p.on("displacement", "Face3", y=0)
        p.on("displacement", "Face5", z=0)
        p.on("centrifugal", rpm=10000)
        p.mesh(10)
        p.do("fem_run")
        omega = 10000 * 2 * math.pi / 60
        _near(p.do("fem_result_probe", point=[0, 5, 5], field="stress")["sxx_mpa"],
              7.85e-9 * omega ** 2 * 200 ** 2 / 2, 0.02)


def test_order_of_calls_cannot_lose_the_yield_curve():
    if not _live():
        return
    with Worker() as w:
        w.call("new_document", name="t")
        body = w.call("add_primitive", kind="box", w=10, d=10, h=10)["handle"]
        a = w.call("fem_new_analysis")["handle"]
        mat = w.call("fem_set_material", analysis=a, body=body, material=STEEL)["handle"]
        _raises("fem_set_solver", w.call, "fem_set_nonlinear_material", analysis=a, base_material=mat,
                yield_mpa=250)
        _raises("CalculiX only", w.call, "fem_set_solver", analysis=a, kind="elmer")
        for bare in (210000, "210000"):
            _raises("needs a unit", w.call, "fem_set_material", analysis=a, body=body,
                    material={**STEEL, "YoungsModulus": bare})
        # a second material for a body replaces the first, and a database card has plain numbers
        soft = {**STEEL, "YoungsModulus": "70000 MPa", "hardness_hb": "95"}
        assert w.call("fem_set_material", analysis=a, body=body, material=soft)
        for face, axis in (("Face1", "x"), ("Face3", "y"), ("Face5", "z")):
            w.call("fem_add_constraint", analysis=a, kind="displacement",
                   refs=[{"handle": body, "face": face}], **{axis: 0})
        w.call("fem_add_constraint", analysis=a, kind="force", refs=[{"handle": body, "face": "Face2"}], force=7000)
        w.call("fem_set_solver", analysis=a)
        w.call("fem_mesh", analysis=a, body=body, char_length=5)
        w.call("fem_run", analysis=a)
        _near(w.call("fem_result_probe", analysis=a, point=[10, 0, 0])["displacement_vector"][0], 0.01, 1e-3)


def test_random_vibration_knows_the_shake_direction():
    """An aluminium cantilever 100x20x3, Q = 10, flat 0.02 g2/Hz to 1000 Hz, where only its first
    bending mode lies: that mode's own integral. Along the beam nothing resonates."""
    if not _live():
        return
    e, rho, lng, t = 70000.0, 2.7e-9, 100.0, 3.0
    f1 = 1.875104 ** 2 / (2 * math.pi) * math.sqrt(e * t * t / 12 / rho) / lng ** 2
    tip, steps, total = 1.5660, 40000, 0.0          # participation x tip shape of mode 1
    for i in range(steps):
        f = 20 + 980 * (i + 0.5) / steps
        h = 1 + tip * f * f / complex(f1 * f1 - f * f, f * f1 / 10)
        total += abs(h) ** 2 * 0.02 * 980 / steps
    psd = [{"hz": 20, "g2_hz": 0.02}, {"hz": 1000, "g2_hz": 0.02}]
    with Worker() as w:
        p = Part(w, 100, 20, 3, YoungsModulus="70000 MPa", PoissonRatio="0.33", Density="2700 kg/m^3")
        p.on("fixed", "Face1")
        p.mesh(6)
        w.call("fem_modal", analysis=p.a, n_modes=3)
        p.do("fem_run")
        _raises("direction", p.do, "random_vibration", psd_profile=psd)
        _near(p.do("random_vibration", psd_profile=psd, direction="z")["rms_g"], math.sqrt(total), 0.03)
        _near(p.do("random_vibration", psd_profile=psd, direction="x")["rms_g"], math.sqrt(0.02 * 980), 0.01)


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failures, t0 = [], time.time()
    for name, fn in tests:
        t = time.time()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:52s} ({time.time() - t:.1f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:52s} ({time.time() - t:.1f}s)")
    for name, tb in failures:
        print(f"\n--- {name} ---\n{tb}")
    print(f"== {len(tests) - len(failures)}/{len(tests)} passed  ({time.time() - t0:.1f}s) ==")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
