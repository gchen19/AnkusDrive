"""
FEM answers an engineer would use, against hand calculations written here.

Pure (always run): the deck edits and .dat reading of ankusdrive/ccx_deck.py.
Live (skip when freecadcmd or ccx is absent): each of these once returned a wrong number,
or dropped an input, with status ok.

Run:  python3 tests/test_fem_answers.py
"""
import os
import math
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker, ccx_deck, solvers  # noqa: E402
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
