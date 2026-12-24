"""Cavity resonances and nonlinear magnetostatics on CAD solids (NGSolve), through the worker.

References are exact formulas written beside each case, never the tool. The B-H curves and the
tools' argument checks run everywhere FreeCAD does; the solves need the ``em`` extra and
RUN_HEAVY_SOLVES=1, else they SKIP.
More problems, with published values, are in tests/solver_bench/thermal_em.py.

Run:  RUN_HEAVY_SOLVES=1 .venv/bin/python3 tests/test_em_ngsolve.py   (needs FreeCAD)
"""
import math
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ankusdrive import Worker, WorkerError, solvers  # noqa: E402
from heavy_solve import RUN_HEAVY_SOLVES, scaled_timeout  # noqa: E402

MU0 = 4e-7 * math.pi
C0 = 299792458.0
W = None


class Skip(Exception):
    pass


def _need():
    if not RUN_HEAVY_SOLVES:
        raise Skip("live solves are gated off; set RUN_HEAVY_SOLVES=1")
    if not solvers.is_available("ngsolve"):
        raise Skip("ngsolve is not installed here")


def _solve(method, **p):
    sub = W.call(method, **p, _timeout=scaled_timeout(120))
    assert "job_id" in sub, sub
    end = time.time() + scaled_timeout(300)
    while True:
        r = W.call("job_result", job_id=sub["job_id"])
        if r["status"] not in ("running", "pending", "queued"):
            assert r["status"] == "done", r
            return r["result"]
        assert time.time() < end, f"{method} did not finish"
        time.sleep(0.2)


def _refusal(method, **p):
    try:
        r = W.call(method, **p)
    except WorkerError as e:
        return e.remote_message
    raise AssertionError(f"{method} accepted {p}: {r}")


def _prim(kind, at=(0, 0, 0), **k):
    return W.call("add_primitive", kind=kind, placement=list(at), **k)["handle"]


def _cut(base, tool):
    return W.call("boolean_op", op="cut", base=base, tool=tool)["handle"]


def _ring(inner, outer, h, z=0.0):
    return _cut(_prim("cylinder", (0, 0, z), r=outer, h=h), _prim("cylinder", (0, 0, z - 1), r=inner, h=h + 2))


def _close(got, want, rel, what=""):
    assert abs(got - want) <= rel * abs(want), f"{what}: got {got:.6g}, want {want:.6g} within {100 * rel:g} %"


# --- B-H curves -------------------------------------------------------------------------

def test_bh_curves_rise_and_never_beat_vacuum_twice():
    from ankusdrive.analysis import bh_curves as bh
    for name, steel in bh.STEELS.items():
        pts, source = bh.curve(name)
        assert len(source) > 20, name
        for (h0, b0), (h1, b1) in zip(pts, pts[1:]):
            assert h1 > h0 and b1 > b0, (name, h1, b1)
            assert (b1 - b0) / (h1 - h0) > 0.9 * MU0, f"{name}: dB/dH below mu0 at {b1} T"
        for h, b in steel["points"]:
            _close(bh.b_of_h(pts, h), b, 1e-9, name)
            _close(bh.h_of_b(pts, b), h, 1e-9, name)
        top_h, top_b = pts[-1]
        _close(bh.b_of_h(pts, top_h + 1e6) - top_b, MU0 * 1e6, 1e-9, "past the end")


def test_bad_bh_tables_are_refused():
    from ankusdrive.analysis import bh_curves as bh
    for table, needle in (("unobtainium", "ss400"), ([[100, 1.0], [50, 1.2]], "ris"), ([[1.0, 100], [1.5, 1000]], "T")):
        try:
            bh.curve(table)
        except ValueError as e:
            assert needle in str(e), (needle, str(e))
        else:
            raise AssertionError(f"accepted {table}")


# --- what the tools refuse, solver or not -----------------------------------------------------

def test_bad_magnetic_requests_are_refused_by_name():
    a, b = _prim("box", w=10, d=10, h=10), _prim("box", (10, 0, 0), w=10, d=10, h=10)
    coil = _ring(10, 15, 10)
    iron = {"handle": b, "steel": "ss400"}
    magnet = {"handle": a, "br_t": 1.2, "direction": "x"}
    for p, needle in (
        ({}, "at least one"),
        ({"iron": [iron]}, "nothing makes a field"),
        ({"iron": [{"handle": b}], "magnets": [magnet]}, "ss400"),
        ({"iron": [{**iron, "mu_r": 100}], "magnets": [magnet]}, "one of"),
        ({"iron": [{"handle": b, "steels": "m19"}], "magnets": [magnet]}, "steels"),
        ({"magnets": [{"handle": a, "br_t": 1.2}]}, "direction"),
        ({"magnets": [{**magnet, "direction": "up"}]}, "up"),
        ({"iron": [iron], "magnets": [magnet], "forces_on": [b]}, "touch"),
        ({"magnets": [magnet], "iron": [{"handle": a, "mu_r": 5}]}, "twice"),
        ({"coils": [{"handle": coil, "current_a": 1}]}, "axis"),
        ({"coils": [{"handle": coil, "current_a": 1, "axis": "x"}]}, "copper"),
        ({"coils": [{"handle": a, "current_a": 1, "axis": "z"}]}, "hole"),
        ({"coils": [{"handle": coil, "current_a": 1, "axis": "z", "toroidal": True}]}, "hollow"),
        ({"coils": [{"handle": coil, "axis": "z"}]}, "current_a"),
    ):
        msg = _refusal("em_magnetostatic_submit", **p)
        assert needle in msg, (needle, msg)


def test_bad_cavity_requests_are_refused_by_name():
    box, out = _prim("box", w=40, d=30, h=20), _prim("box", (30, 0, 0), w=20, d=5, h=5)
    for p, needle in (
        ({}, "cavity"),
        ({"housing": box}, "sealed void"),
        ({"cavity": box, "bodies": [{"handle": out, "eps_r": 2}]}, "sticks"),
        ({"cavity": box, "bodies": [{"handle": out, "er": 2}]}, "er"),
        ({"cavity": box, "fill": {"eps_r": 0.5}}, "eps_r"),
        ({"cavity": box, "wall": "cheese"}, "cheese"),
        ({"cavity": box, "walls": [{"faces": [1], "symmetry": "odd"}]}, "magnetic"),
        ({"cavity": box, "walls": [{"faces": [1], "symmetry": "magnetic"}, {"faces": [1], "sigma": 1e6}]}, "share a face"),
        ({"cavity": box, "n_modes": 0}, "n_modes"),
    ):
        msg = _refusal("em_cavity_modes_submit", **p)
        assert needle in msg, (needle, msg)


def test_no_solver_is_a_clean_answer():
    """Where ngsolve is missing, both tools name the way out."""
    if solvers.is_available("ngsolve"):
        raise Skip("ngsolve is installed here; test_solve_degradation covers the registry's side")
    for r in (W.call("em_cavity_modes_submit", cavity=_prim("box", w=40, d=30, h=20)),
              W.call("em_magnetostatic_submit", magnets=[{"handle": _prim("box", w=9, d=9, h=9), "br_t": 1, "direction": "z"}])):
        assert r["ok"] is False and "ankusdrive[em]" in r["install"], r


# --- cavities -----------------------------------------------------------------------------

def test_symmetry_walls_split_the_box():
    """Half of a 40 x 30 x 20 box cut at x = 20. A magnetic wall there keeps the modes with odd m
    (110 at 6.2457 GHz), an electric one those with even m (011 at 9.0076, 210 at 9.0076)."""
    _need()
    half = _prim("box", w=20, d=30, h=20)
    cut = [int(f["index"][4:]) for f in W.call("list_faces", handle=half) if abs(f["centroid"][0] - 20) < 1e-6]
    for kind, want in (("magnetic", C0 / 2 * math.hypot(1 / .04, 1 / .03)), ("electric", C0 / 2 * math.hypot(1 / .03, 1 / .02))):
        r = _solve("em_cavity_modes_submit", cavity=half, n_modes=1, walls=[{"faces": cut, "symmetry": kind}])
        assert r["gated"], r["gates"]
        _close(r["modes"][0]["f_ghz"], want / 1e9, 5e-4, kind)
        assert any("symmetry" in w for w in r["warnings"]), r["warnings"]
        if kind == "magnetic":      # the whole box's Q: the cut plane has no loss of its own
            _close(r["modes"][0]["q_unloaded"], 10806.0, 0.01, "Q of the half box")


def test_filled_cavity_scales_and_takes_its_q_from_the_dielectric():
    """Filled with eps_r, f falls by sqrt(eps_r) and a perfect wall leaves Q = 1/tan d."""
    _need()
    r = _solve("em_cavity_modes_submit", cavity=_prim("box", w=40, d=30, h=20), n_modes=1, wall="perfect",
               fill={"eps_r": 2.25, "loss_tangent": 0.002})
    m = r["modes"][0]
    _close(m["f_ghz"], C0 / 2 * math.hypot(1 / .04, 1 / .03) / 1.5 / 1e9, 5e-4, "f")
    _close(m["q_unloaded"], 500.0, 1e-3, "Q")
    assert m["q_wall"] is None


def test_floating_metal_adds_no_mode_at_zero():
    """A metal ball hung in the cavity carries a static field at k = 0, which is not a resonance:
    the first mode is near the empty box's."""
    _need()
    r = _solve("em_cavity_modes_submit", n_modes=1, wall="perfect",
               cavity=_cut(_prim("box", w=40, d=30, h=20), _prim("sphere", (20, 15, 10), r=3)))
    assert 5.0 < r["modes"][0]["f_ghz"] < 7.0, r["modes"]


# --- magnets and iron -----------------------------------------------------------------------

def test_torque_on_a_magnet_in_a_uniform_field():
    """m x B: a cylinder of Br 1 T along x in 50 mT along z turns about -y and feels no net pull."""
    _need()
    h = _prim("cylinder", r=5, h=10)
    r = _solve("em_magnetostatic_submit", magnets=[{"handle": h, "br_t": 1.0, "direction": "x", "mu_r": 1}],
               applied_field_t=[0, 0, 0.05])
    f = r["forces"][0]
    want = 1.0 / MU0 * math.pi * 25 * 10 * 1e-9 * 0.05
    _close(f["torque_nm"][1], -want, 0.01, "torque")
    assert math.hypot(*f["force_n"]) < 1e-3 * 1.0 ** 2 / (2 * MU0) * 100e-6, f
    assert r["gated"], r["gates"]


def test_force_is_the_slope_of_the_coenergy():
    """Virtual displacement, solved again: a steel rod half out of a 6000 ampere-turn coil, moved
    2 mm at constant current. The pull is dW'/dz, whatever the field between them says."""
    _need()

    def at(z):
        coil, rod = _ring(10, 16, 20), _prim("cylinder", (0, 0, z), r=6, h=20)
        r = _solve("em_magnetostatic_submit", coils=[{"handle": coil, "current_a": 60, "turns": 100, "axis": "z"}],
                   iron=[{"handle": rod, "steel": "ss400"}])
        return r, next(f["force_n"][2] for f in r["forces"] if f["bodies"] == [rod])
    (low, a), (high, b) = at(13), at(15)
    slope = (high["coenergy_j"] - low["coenergy_j"]) / 2e-3
    assert slope < -5, (slope, a, b)                      # drawn into the coil
    _close(0.5 * (a + b), slope, 0.03, "force against coenergy")
    assert low["gated"] and math.hypot(*low["gates"]["forces_balance"]["sum_n"]) < 0.01 * abs(a), low["gates"]


def test_flux_and_inductance_of_one_coil_agree():
    """Linkage = L I for a coil in air; the flux of a disc in its bore is close to a loop's; and
    twice the energy is I times the linkage."""
    _need()
    coil, disc = _ring(18, 22, 4), _prim("cylinder", (0, 0, 2), r=10, h=1)
    top = [int(f["index"][4:]) for f in W.call("list_faces", handle=disc) if abs(f["centroid"][2] - 3) < 1e-6]
    r = _solve("em_magnetostatic_submit", coils=[{"handle": coil, "current_a": 2, "turns": 50, "axis": "z"}],
               flux_faces=[{"handle": disc, "face": top[0]}], probes_mm=[[0, 0, 2]])
    c = r["coils"][coil]
    _close(c["inductance_h"][coil] * 2, c["flux_linkage_wb"], 1e-4, "L I")
    _close(2 * r["energy_j"], 2 * c["flux_linkage_wb"], 1e-3, "energy")
    # on the axis: thick coil, closed form
    a1, a2, half = 18e-3, 22e-3, 2e-3
    want = MU0 * 100 / (2 * half * (a2 - a1)) * half * math.log((a2 + math.hypot(a2, half)) / (a1 + math.hypot(a1, half)))
    _close(r["probes"][0]["b_t"][2], want, 2e-3, "B at the centre")
    flux = r["fluxes"][0]
    assert flux["flux_wb"] > 0 and 1.0 < flux["b_mean_t"] / want < 1.2, (flux, want)


def test_gates_can_fail():
    """The field on the sharp edge of a magnet does not settle to 0.001 %, and the result says so."""
    _need()
    r = _solve("em_magnetostatic_submit", probes_mm=[[5, 5, 10.2]], tolerance_pct=0.001,
               magnets=[{"handle": _prim("box", w=10, d=10, h=10), "br_t": 1.3, "direction": "z"}])
    assert r["gated"] is False and not r["gates"]["mesh_converged"]["pass"], r["gates"]
    assert "not to be relied on" in r["warnings"][0], r["warnings"]


def _discover():
    return [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]


def main():
    global W
    tests, failures, t_suite = _discover(), [], time.time()
    only = sys.argv[1:]
    with Worker() as W:
        for name, fn in tests:
            if only and not any(o in name for o in only):
                continue
            W.call("new_document", name="em")
            t0 = time.time()
            try:
                fn()
            except Skip as e:
                print(f"  SKIP {name:62s} {e}")
            except Exception as e:
                failures.append((name, traceback.format_exc()))
                print(f"  FAIL {name:62s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
            else:
                print(f"  PASS {name:62s} ({time.time() - t0:.2f}s)")
    if failures:
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        print(f"== {len(failures)}/{len(tests)} failed ==")
        sys.exit(1)
    print(f"== all passed or skipped  ({time.time() - t_suite:.1f}s) ==")


if __name__ == "__main__":
    main()
