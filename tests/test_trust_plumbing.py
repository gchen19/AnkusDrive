"""How a verdict travels: from a solver that failed or doubts its own answer, through the submit handler's
reply, into verify_performance, study_submit and optimize_submit. No FreeCAD and no solver: the worker runs
over stand-ins for both, and the stand-in solver fails, or exits 0 and writes nothing, on request.

Run:  python3 tests/test_trust_plumbing.py
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
for _name in ("FreeCAD", "Part", "ObjectsFem", "Sketcher"):
    sys.modules[_name] = MagicMock()
sys.modules["FreeCAD"].Version.return_value = ["1", "1", "0", "no CAD"]

from ankusdrive import jobs, solvers  # noqa: E402
from ankusdrive.analysis import (acoustics, cfd, cht, fsi_case, molding_fill, openfoam, performance,  # noqa: E402
                                 su2_case, vibration)
from ankusdrive.gates import modal  # noqa: E402

_stdin, sys.stdin = sys.stdin, io.StringIO()          # the worker serves its stdin at import, to the end
from ankusdrive import worker as W  # noqa: E402

sys.stdin = _stdin

RC = {"code": 0}                                      # what the stand-in solver exits with
W._solve_key = lambda *a: None                        # nothing is served from an earlier run
W._require_solver = lambda name, *a, **k: {"ok": True, "path": f"/bin/{name}", "name": name}
W._run_solver = lambda *a, **k: SimpleNamespace(returncode=RC["code"], stdout="", stderr="")
RUN_FOAM = W._run_foam
W._run_foam = lambda *a, **k: (RC["code"], "FOAM FATAL ERROR" if RC["code"] else "")
solvers.openinjmoldsim_bin = lambda: None
solvers.openfoam_bashrc = lambda: "/bashrc"


def reply(tool, **p):
    """The finished result of a tool, waited for."""
    r = W.HANDLERS[tool](p)
    if "job_id" not in r:
        return r
    end = time.time() + 60
    while jobs.status(r["job_id"])["status"] == "running":
        assert time.time() < end, f"{tool} hangs"
        time.sleep(0.01)
    s = jobs.result(r["job_id"])
    assert s["status"] == "done", s
    return s["result"]


class patched:
    """Attributes of modules replaced for the length of a with block: patched((module, name, value), ...)."""

    def __init__(self, *what):
        self.what = what

    def __enter__(self):
        self.old = [(m, n, getattr(m, n)) for m, n, _ in self.what]
        for m, n, v in self.what:
            setattr(m, n, v)

    def __exit__(self, *_):
        for m, n, v in self.old:
            setattr(m, n, v)


class exits:
    """The stand-in solver's exit code within a with block."""

    def __init__(self, code):
        self.code = code

    def __enter__(self):
        RC["code"] = self.code

    def __exit__(self, *_):
        RC["code"] = 0


# each solve that is built from numbers alone
BUILT = {
    "slab": ("thermal_transient_submit", dict(half_thickness_mm=10, h_conv=100, duration_s=10, k=200, rho=2700, cp=900)),
    "radiation": ("thermal_radiation_submit", dict(t1_c=200, t2_c=50)),
    "channel": ("cht_channel_submit", dict(mu_fluid=1e-3)),
    "graetz": ("cht_graetz_submit", {}),
    "duct": ("acoustic_fem_submit", dict(kind="duct")),
    "cavity": ("acoustic_fem_submit", dict(kind="cavity")),
    "heating": ("em_induction_heating_submit", dict(frequency_hz=10000, conductor="copper")),
    "harmonic": ("harmonic_response_submit", {}),
    "skin": ("em_induction_submit", dict(frequency_hz=50, conductor="copper")),
    "fill": ("molding_fill_submit", dict(inject_velocity_m_s=0.5)),
    "pipe": ("cfd_internal_flow_submit", dict(diameter_mm=10, length_mm=500, velocity_m_s=0.05)),
    "rans pipe": ("cfd_internal_flow_submit", dict(diameter_mm=25, length_mm=1200, velocity_m_s=2, turbulence="kOmegaSST")),
    "plate": ("cfd_external_flow_submit", dict(plate_length_mm=100, velocity_m_s=1)),
}
FULL = {"filled_fraction": 0.98, "front_x_frac": 1.0, "last_to_fill_x_frac": 1.0, "max_pressure_pa": 1e6}


def filled(**p):
    """A melt that reached 98 % of the cavity according to the log, whatever the exit code."""
    with patched((molding_fill, "parse_fill", lambda *a, **k: dict(FULL)), (molding_fill, "solved_fill_time", lambda *a, **k: 0.04)):
        return reply("molding_fill_submit", inject_velocity_m_s=0.5, **p)


def stands(r):
    return [k for k in ("valid_range_ok", "gated", "pass") if r.get(k)] + (["trusted"] if (r.get("trust") or {}).get("trusted") else [])


def test_a_solve_that_fails_or_writes_nothing_is_no_answer():
    for code in (0, 1):
        for name, (tool, p) in BUILT.items():
            with exits(code):
                r = reply(tool, **p)
            assert r["ok"] is False and not stands(r), (name, code, r)
            said = " ".join([*(r.get("warnings") or []), *(r.get("trust") or {}).get("reasons", ())])
            assert ("returncode 1" if code else "wrote no results") in said, (name, code, said)


def test_a_failed_fill_gives_no_verdict_on_the_part():
    good = filled()
    assert good["ok"] and good["valid_range_ok"] is True and good["gate"]["pass"] is True, good
    with exits(1):
        bad = filled()
    assert bad["ok"] is False and bad["valid_range_ok"] is False and bad["gate"]["pass"] is None, bad


def test_a_packing_run_that_fails_is_not_lost_behind_the_fill():
    calls = []

    def foam(*a, **k):                                # the fill runs, the packing after it does not
        calls.append(a)
        return (0, "") if len(calls) == 1 else (1, "FOAM FATAL ERROR")
    with patched((solvers, "openinjmoldsim_bin", lambda: "/bin/openInjMoldSim"), (W, "_run_foam", foam),
                 (solvers, "openinjmoldsim_bashrc", lambda: "/bashrc"),
                 (molding_fill, "parse_fill", lambda *a, **k: dict(FULL)), (molding_fill, "solved_fill_time", lambda *a, **k: 0.2),
                 (molding_fill, "_latest_time_dir", lambda *a: "0.2"), (molding_fill, "_melt_stats", lambda *a, **k: None)):
        r = reply("molding_fill_submit", resin="PS", stages="fill_pack")
    assert len(calls) == 2 and r["ok"] is False and "packing" in r["reason"] and r["gate"]["pass"] is None, r


def test_a_prepared_fill_that_writes_nothing_is_no_answer():
    with tempfile.TemporaryDirectory() as d, patched((solvers, "openinjmoldsim_bin", lambda: "/bin/openInjMoldSim"),
                                                     (solvers, "openinjmoldsim_bashrc", lambda: "/bashrc")):
        r = reply("molding_fill_submit", case_dir=d)
        assert r["ok"] is False and "wrote no results" in r["reason"] and r["valid_range_ok"] is False, r
        with patched((molding_fill, "parse_fill", lambda *a, **k: dict(FULL)), (molding_fill, "solved_fill_time", lambda *a, **k: 0.2)):
            r = reply("molding_fill_submit", case_dir=d, fill_end=0.99)
        assert r["ok"] and r["fill"]["filled_fraction"] == 0.98 and r["valid_range_ok"] is None, r


# openInjMoldSim's log, step by step. From step 3 on T's residual is $BAD, for $BAD_FOR solves
MELT = r"""#!/bin/bash
echo $$ > pid
solves=0
for step in $(seq 1 ${STEPS:-1500}); do
  echo "Time = 0.00$step"; echo $step > step
  for i in $(seq 1 7); do
    r=0.01
    if [ $step -ge 3 ]; then solves=$((solves + 1)); [ $solves -le ${BAD_FOR:-0} ] && r=${BAD:-nan}; fi
    echo "diagonal:  Solving for rho, Initial residual = 0, Final residual = 0, No Iterations 0"
    echo "smoothSolver:  Solving for T, Initial residual = $r, Final residual = $r, No Iterations 1000"
  done
  sleep 0.02
done
exit ${CODE:-0}
"""


def _melt(d, **env):
    """The stand-in run by the real _run_foam with the trap off: (returncode, tail, seconds, still alive)."""
    exe = Path(d, "openInjMoldSim")
    exe.write_text(MELT, encoding="utf-8", newline="\n")
    exe.chmod(0o755)
    Path(d, "env").write_text("".join(f"export {k}={v}\n" for k, v in env.items()), encoding="utf-8")
    t = time.monotonic()
    rc, tail = RUN_FOAM(d, [[str(exe), "-fillEnd", "0.98"]], str(Path(d, "env")), unset_sigfpe=True,
                        timeout=30 if shutil.which("timeout") else None)      # macOS has none
    took = time.monotonic() - t
    time.sleep(0.1)
    try:
        os.kill(int(Path(d, "pid").read_text(encoding="utf-8")), 0)
    except ProcessLookupError:
        return rc, tail, took, False
    return rc, tail, took, True


def test_a_melt_solve_that_diverges_is_stopped():
    """Nothing ended it: with OpenFOAM's trap off, it went on over nan for hours."""
    if os.name == "nt":
        return print("    SKIP — the stand-in solver is a bash script")
    with patched((solvers, "substrate", lambda: "native")), tempfile.TemporaryDirectory() as d:
        for bad in ("nan", "-nan", "inf"):
            rc, tail, took, alive = _melt(d, BAD=bad, BAD_FOR=10 ** 9)
            # 20 bad solves are 3 steps. mawk held its input back by the block, 100 steps of this and minutes of a real one
            assert rc and not alive and int(Path(d, "step").read_text(encoding="utf-8")) < 20, (bad, rc, took, alive, Path(d, "step").read_text(encoding="utf-8"))
            assert W._foam_diverged(tail) == "the solve diverged at t = 0.003 s: the residual of T is not a finite number", tail[-300:]
            assert "Time = 0.003" in Path(d, "log.openInjMoldSim").read_text(encoding="utf-8")
        for env, code in (({}, 0), ({"BAD_FOR": 15}, 0), ({"CODE": 7}, 7)):         # well, recovered, crashed by itself
            rc, tail, _, alive = _melt(d, STEPS=12, **env)
            assert rc == code and W._foam_diverged(tail) is None and "Time = 0.0012" in tail and not alive, (env, rc, tail[-300:])


def test_a_melt_solve_that_diverged_says_so():
    said = "x\nANKUSDRIVE: the solve diverged at t = 0.156 s: the residual of T is not a finite number\n"
    runs = []

    def foam(*a, **k):                                # stopped in run number `last`
        runs.append(a)
        return (3, said) if len(runs) == last else (0, "")
    with patched((solvers, "openinjmoldsim_bin", lambda: "/bin/openInjMoldSim"), (W, "_run_foam", foam),
                 (solvers, "openinjmoldsim_bashrc", lambda: "/bashrc"), (molding_fill, "parse_fill", lambda *a, **k: dict(FULL)),
                 (molding_fill, "solved_fill_time", lambda *a, **k: 0.2), (molding_fill, "_latest_time_dir", lambda *a: "0.2"),
                 (molding_fill, "_melt_stats", lambda *a, **k: None),
                 (molding_fill, "parse_pack", lambda *a, **k: 1 / 0)), tempfile.TemporaryDirectory() as d:
        for last, p, hint in ((1, dict(resin="PS", wall_h_w_m2k=1, nx=40, ny=12), "40 x 12"), (1, dict(resin="PS", wall_h_w_m2k=1), None),
                              (2, dict(resin="PS", stages="fill_pack"), "packing and cooling"), (1, dict(case_dir=d), None)):
            runs.clear()
            r = reply("molding_fill_submit", **p)
            assert r["ok"] is False and "diverged at t = 0.156 s" in r["reason"] and (hint or "") in r["reason"], r
            assert ("60 x 8" in r["reason"]) is (hint == "40 x 12") and not stands(r), r
            if last == 1:                             # cut off, not a short shot
                assert "gate" not in r and "fill" not in r and "short" not in json.dumps(r["warnings"]), r
            else:                                     # the fill before it was sound, and is still told
                assert r["fill"]["filled_fraction"] == 0.98 and "pack" not in r and r["gate"]["pass"] is None, r


def test_a_prepared_fill_is_read_by_its_own_mesh():
    with tempfile.TemporaryDirectory() as d, patched((solvers, "openinjmoldsim_bin", lambda: "/bin/openInjMoldSim"),
                                                     (solvers, "openinjmoldsim_bashrc", lambda: "/bashrc")):
        molding_fill.write_openinjmoldsim_case(d, resin="PS", length_m=0.02, height_m=1e-3, depth_m=1e-3, nx=40, ny=12)
        read = []
        with patched((molding_fill, "parse_fill", lambda *a, nx, **k: read.append(nx) or dict(FULL)),
                     (molding_fill, "solved_fill_time", lambda *a, **k: 0.2)):
            assert reply("molding_fill_submit", case_dir=d)["ok"] and reply("molding_fill_submit", case_dir=d, nx=40)["ok"]
            try:
                r = reply("molding_fill_submit", case_dir=d, nx=60)
                raise AssertionError(f"let through: {r}")
            except ValueError as e:
                assert "nx = 60" in str(e) and "40 cells" in str(e), e
            # refined after blockMesh: the dictionary no longer says what the mesh is, so the caller's count is taken
            for where, cells in (("constant", 480), ("3e-06", 1920)):      # refineMesh writes to a time directory
                os.makedirs(os.path.join(d, where, "polyMesh"))
                Path(d, where, "polyMesh", "owner").write_text(f'note "nPoints: 9 nCells: {cells} nFaces: 9";', encoding="utf-8")
            assert reply("molding_fill_submit", case_dir=d, nx=80)["ok"]
            r = reply("molding_fill_submit", case_dir=d)                   # and without one, 60 is not made up
            assert r["ok"] and r["gate"]["pass"] is True and "Pass nx" in r["gate"]["warnings"][-1], r
        assert read == [40, 40, 80, None], read


def test_a_slicer_that_writes_nothing_is_no_answer():
    done = SimpleNamespace(returncode=0, stdout="", stderr="")
    with tempfile.TemporaryDirectory() as d, patched((subprocess, "run", lambda *a, **k: done)):
        Path(d, "part.stl").write_text("solid part\nendsolid part\n", encoding="utf-8")
        r = reply("slice_gcode_submit", stl_path=os.path.join(d, "part.stl"))
    assert r["ok"] is False and "wrote no results" in r["reason"], r


def test_a_field_solve_that_fails_keeps_what_was_wrong_with_the_question():
    fails = {"ok": False, "error": "the solved field disagrees with the exact guide", "alpha_fdtd": 130}
    with patched((W, "_em_fullwave_gpl_python", lambda: "python3"), (W, "_run_em_fullwave_gpl", lambda *a, **k: dict(fails))):
        r = reply("em_fullwave_submit", problem="dipole_s11", length_mm=150, f_start_ghz=0.5e9, f_stop_ghz=1.5e9)
    assert r["valid_range_ok"] is False and "GHz" in r["warnings"][0] and "exact guide" in r["warnings"][-1], r


def test_a_flow_through_a_body_that_fails_says_what_was_wrong_with_the_question():
    def vec(x, y, z):
        return SimpleNamespace(x=x, y=y, z=z)
    face = SimpleNamespace(Area=78.54, Length=31.42, tessellate=lambda tol: ([vec(0, 0, 0), vec(10, 0, 0), vec(0, 10, 0)], [(0, 1, 2)]))
    box = SimpleNamespace(XMin=0, YMin=0, ZMin=0, XMax=10, YMax=10, ZMax=40, XLength=10, YLength=10, ZLength=40)
    bore = SimpleNamespace(Shape=SimpleNamespace(Faces=[face] * 3, BoundBox=box, Volume=3142.0))
    with patched((W, "_shape_handle_to_obj", lambda h: bore), (W, "_into_body", lambda *a: ((5, 5, 1), (0, 0, 1)))), exits(1):
        for speed, named in ((150.0, True), (10.0, False)):
            r = reply("cfd_internal_flow_submit", body="b", inlet_face=1, outlet_face=2, velocity_m_s=speed, fluid="air-20c",
                      turbulence="kOmegaSST")
            assert r["ok"] is False and r["valid_range_ok"] is False and not stands(r), r
            assert ("flow is compressible" in " ".join(r["warnings"])) is named, r


def test_a_coupling_that_does_not_converge_is_not_in_range():
    def fsi(**out):
        with patched((solvers, "require_solver", lambda *a: {"ok": True}), (solvers, "fsi_stack_status", lambda: {"ok": True}),
                     (fsi_case, "write_fsi_case", lambda d, **k: {"params": k}),
                     (fsi_case, "run_coupled_fsi", lambda d, timeout_s: {"tip_peak_m": 1e-4, **out})):
            return reply("fsi_pressure_plate_submit")
    assert fsi(ok=True)["valid_range_ok"] is True
    r = fsi(ok=True, tip_peak_m=None)                 # both solvers ended well, and the tip was never recorded
    assert r["ok"] is False and "wrote no results" in r["reason"] and r["valid_range_ok"] is False, r
    r = fsi(ok=False, reason="2 time windows did not converge")
    assert r["valid_range_ok"] is False and "converge" in r["warnings"][0], r


def test_a_channel_solve_that_fails_is_not_gated():
    exact = {}

    def built(*a, **k):
        exact.update(write(*a, **k))
        return exact
    write = su2_case.write_channel_case
    for code, stands_ in ((0, ["gated"]), (1, [])):
        with patched((su2_case, "write_channel_case", built), (solvers, "run_argvs", lambda *a, **k: (code, "")),
                     (su2_case, "read_history", lambda d: {"ok": True, "pressure_drop_pa": exact["analytic_dp_pa"], "iterations": 700, "rms_p": -8})):
            r = reply("cfd_internal_flow_submit", channel_height_mm=10)
        assert r["ok"] is (code == 0) and stands(r) == stands_ and r["poiseuille_ratio"] == 1.0, r


def test_rays_that_all_miss_are_no_answer():
    box = SimpleNamespace(**{f"{axis}{end}": 5.0 * (end == "Max") for axis in "XYZ" for end in ("Min", "Max")})
    with patched((W, "_shape_of", lambda h: (None, SimpleNamespace(Solids=[1], BoundBox=box))),
                 (W, "_face_hit", lambda shape: (lambda *a: None, 5.0))):
        r = W._h_optics_solid_trace({"model": "m", "n_refractive": 1.5, "rays": [{"origin": [9, 9, 0], "dir": [0, 0, 1]}]})
    assert r["ok"] is False and "missed" in r["reason"] and r["valid_range_ok"] is False, r


def test_a_channel_refuses_a_viscosity_of_zero():
    for mu in (0, -1e-3, float("nan")):
        try:
            W.HANDLERS["cht_channel_submit"]({"mu_fluid": mu})
        except ValueError as e:
            assert "mu_fluid must be > 0" in str(e), e
        else:
            raise AssertionError(f"mu_fluid={mu} was let through")


def test_a_fluid_that_cools_has_a_nusselt_number_too():
    with tempfile.TemporaryDirectory() as d:
        nx, ny, length = 40, 10, 0.3
        os.mkdir(os.path.join(d, "chan"))
        for wall, inlet in ((60.0, 20.0), (20.0, 60.0)):
            t = [wall + (inlet - wall) * 2.718281828 ** (-10 * i * length / nx) for _ in range(ny + 1) for i in range(nx + 1)]
            with open(os.path.join(d, "chan", "graetz_t0001.vtu"), "w", encoding="utf-8") as f:
                f.write('<DataArray Name="temperature" format="ascii">' + " ".join(map(str, t)) + "</DataArray>"
                        '<DataArray Name="velocity" format="ascii">' + "1 0 0 " * len(t) + "</DataArray>")
            r = cht.parse_graetz_channel(d, nx=nx, ny=ny, gap_m=0.002, length_m=length, rho_fluid=1000, cp_fluid=4180, k_fluid=0.6,
                                         t_wall_c=wall)
            assert abs(r["nu_fit"] - 10 * 0.004 * 0.002 * 1000 * 4180 / 1.2) < 1e-3 * r["nu_fit"], r


def test_a_prepared_case_carries_the_verdict_of_its_build():
    solved = {"p_end_re": 1 / 0.5403023, "p_mean_re": 1.5574077}
    with patched((acoustics, "parse_helmholtz_duct", lambda *a: dict(solved))):
        for c, ok in ((343, True), (34300, False)):
            built = reply("acoustic_fem_submit", kind="duct", kl=1.0, c_m_s=c)
            again = reply("acoustic_fem_submit", case_dir=built["case_dir"])
            assert built["ok"] and built["valid_range_ok"] is ok is again["valid_range_ok"], (built, again)
            assert again["warnings"] == built["warnings"], again
    tips = [1.0, 1.1, 5.0, -5.0, -1.0]
    with patched((vibration, "parse_harmonic_beam", lambda *a, **k: list(tips)), (vibration, "judge_harmonic_beam", lambda *a: [])):
        built = reply("harmonic_response_submit")
        again = reply("harmonic_response_submit", case_dir=built["case_dir"])
        assert built["ok"] and built["valid_range_ok"] is True is again["valid_range_ok"] and built["warnings"] == [], (built, again)
    # one nobody built here: not checked, and a failed run of it is no answer
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "system"))
        Path(d, "system", "controlDict").write_text("application interFoam;\n", encoding="utf-8")
        for tool in ("acoustic_fem_submit", "harmonic_response_submit", "molding_fill_submit"):
            for code, verdict in ((0, None), (1, False)):
                with exits(code):
                    r = reply(tool, case_dir=d)
                assert r["valid_range_ok"] is verdict and r["warnings"], (tool, code, r)


# --- the consumers ------------------------------------------------------------------

def verdict_on(tool, metric, limit, vary, **conditions):
    """(verify_performance's row, the study's cell and reply, optimize_submit's reply) for one spec. The
    study and the search vary ``vary``: at its given value, and at that and a tenth more."""
    req = {"name": "spec", "tool": tool, "metric": metric, "conditions": conditions, "limit": limit}
    contract = {"requirements": [performance.validate_requirement(req)]}
    with patched((W, "_shape_of", lambda h: (None, None)), (W, "_geometry_signature", lambda s: "sig"),
                 (W, "_read_performance", lambda o: contract), (W, "_write_performance_verdict", lambda o, r: None),
                 (W, "_park_performance_verdict", lambda h, r: None)):
        row = reply("verify_performance", handle="h")["results"][0]
    at, a = float(conditions[vary]), {**conditions, vary: "$x"}
    study = reply("study_submit", variables=[{"name": "x", "values": [at]}],
                  responses=[{"name": "spec", "tool": tool, "metric": metric, "conditions": a}])
    opt = reply("optimize_submit", variables=[{"name": "x", "values": [at, 1.1 * at]}],
                objective={"tool": tool, "metric": metric, "conditions": a},
                constraints=[{**req, "conditions": a, "band_pct": 0.1}], budget={"max_evals": 4})
    return row, study["points"][0]["responses"]["spec"], study, opt


def probe(payload):
    """A tool that answers ``payload``, as verdict_on sees it."""
    with patched_handler("probe", lambda p: json.loads(json.dumps(payload))):
        return verdict_on("probe", "value", {"min": 1.0}, "x", x=1.0)


class patched_handler:
    def __init__(self, name, fn):
        self.name, self.fn = name, fn

    def __enter__(self):
        W.HANDLERS[self.name] = self.fn

    def __exit__(self, *_):
        del W.HANDLERS[self.name]


def test_the_number_of_a_failed_solve_proves_nothing():
    for reply_ in ({"ok": False, "returncode": 1, "valid_range_ok": True}, {"ok": False, "error": "disagrees with the exact guide"},
                   {"ok": False, "reason": "the solved end pressure is over 2 % from the exact one", "valid_range_ok": True}):
        row, cell, study, opt = probe({**reply_, "value": 2.0})
        assert row["state"] == "indeterminate" and row["measured"] is None, row
        assert cell["ok"] is False and cell["value"] is None and study["valid_range_ok"] is False, study
        assert opt["proven"] is False and opt["best_value"] is None and opt["valid_range_ok"] is False, opt
        said = str(reply_.get("reason") or reply_.get("error") or "returncode 1")
        assert said in row["detail"] and said in cell["detail"] and any(said in w for w in opt["warnings"]), (row, cell, opt)


def test_a_part_that_misses_its_spec_was_measured():
    # verify_performance as a response, a study with one failed point: ok false, and an answer
    row, cell, study, opt = probe({"ok": False, "failed": 1, "results": [], "value": 2.0})
    assert row["state"] == "pass" and cell == {"ok": True, "value": 2.0} and study["valid_range_ok"] is True and opt["proven"], (row, opt)


def test_a_doubt_the_tool_could_not_settle_reaches_the_verdict():
    lumped = dict(power_w=5, area_mm2=20000, mass_g=200, h_conv=10, c_p=900)
    for given, settled in ((dict(k_w_mk=200, density_kg_m3=2700), True), ({}, None)):
        row, cell, study, opt = verdict_on("thermal_lumped", "t_steady_c", {"max": 90.0}, "power_w", **lumped, **given)
        assert row["state"] == ("pass" if settled else "indeterminate") and row["measured"] == 50.0, row
        assert cell["value"] == 50.0 and cell.get("valid_range_ok", True) is settled is study["valid_range_ok"], study
        assert opt["proven"] is bool(settled) and opt["valid_range_ok"] is settled, opt
        if not settled:
            for words in (row["detail"], " ".join(study["warnings"]), " ".join(opt["warnings"])):
                assert "Biot number not checked" in words, words
    # it takes a pass away; a spec that is missed stays missed, and says what was left open
    row = verdict_on("thermal_lumped", "t_steady_c", {"max": 40.0}, "power_w", **lumped)[0]
    assert row["state"] == "fail" and row["valid_range_ok"] is None and "Biot number not checked" in row["detail"], row


def test_a_verdict_measured_by_a_study_carries_its_doubt():
    # a ball in air at Mach 0.09 and 0.87, through verify_performance as a study's response
    for v, stands_ in ((30, True), (300, False)):
        req = {"name": "drag", "tool": "cfd_body_drag", "metric": "cd", "limit": {"max": 9.0},
               "conditions": {"shape": "sphere", "diameter_mm": 50, "velocity_m_s": v}}
        contract = {"requirements": [performance.validate_requirement(req)]}
        with patched((W, "_shape_of", lambda h: (None, None)), (W, "_geometry_signature", lambda s: "sig"),
                     (W, "_read_performance", lambda o: contract), (W, "_write_performance_verdict", lambda o, r: None)):
            r = reply("study_submit", variables=[{"name": "tier", "values": ["auto"]}], responses=[
                {"name": "cd", "tool": "verify_performance", "metric": "results.0.measured", "conditions": {"handle": "h", "tier": "$tier"}}])
        cell = r["points"][0]["responses"]["cd"]
        assert 0.3 < cell["value"] < 0.6 and cell.get("valid_range_ok", True) is stands_ is r["valid_range_ok"], r
        assert stands_ or "Mach 0.87" in " ".join(r["warnings"]), r


def test_a_study_with_one_bad_point_keeps_its_range():
    s = reply("study_submit", variables=[{"name": "L", "values": [2000, 3000, -4000]}], responses=[
        {"name": "dp", "tool": "cfd_pipe_flow", "metric": "pressure_drop_pa",
         "conditions": {"diameter_mm": 25, "length_mm": "$L", "velocity_m_s": 0.02}}])
    assert s["ok"] is False and s["n_failed"] == 1 and s["valid_range_ok"] is True, s


# --- the gates and pictures that read a solve ---------------------------------------

NO_SOLID = "Steel: Density = 7.9 kg/m3 is not physical"
GOOD, BAD = {"trust": {"trusted": True, "reasons": []}}, {"trust": {"trusted": False, "reasons": [NO_SOLID]}}
OPEN = {**GOOD, "valid_range_ok": None, "warnings": ["nobody gave a strength"]}


def first_mode(f1, verdict):
    """merge_assembly's modal gate, on a solve that gave f1 and this verdict: (gate, its classified outcome)."""
    spec = {"value": 600.0, "fixture": {"clamp": {"axis": "z"}},
            "material": {"YoungsModulus": "210 GPa", "PoissonRatio": "0.3", "Density": "7900 kg/m^3"}}
    with patched((W, "_fixture_world_plane", lambda *a: ([0, 0, 0], [0, 0, 1], 0.5)), (W, "_faces_on_world_plane", lambda *a: ["Face1"]),
                 (W, "_solve_fused_first_mode", lambda *a: (f1, {"frequencies_hz": [f1], **verdict}, {"nodes": 9}))):
        solid = MagicMock()
        solid.isNull.return_value = False
        r = W._first_mode_requirement("a", spec, [("part", solid)], {})
    return r, modal.classify({"gates": {"requirements": [r["violation"]] if r.get("violation") else []}, "requirements": {
        "report": {"first_mode": r["report"]}, "skipped": ["min_first_mode_hz"] if r.get("skipped") else []}})


def test_a_modal_floor_is_not_met_by_a_mode_its_solve_disowns():
    for f1, verdict, outcome in ((700.0, GOOD, "pass"), (300.0, GOOD, "fail"), (9000.0, BAD, "error"), (300.0, BAD, "error"),
                                 (700.0, OPEN, "incomplete"), (300.0, OPEN, "fail")):
        r, got = first_mode(f1, verdict)
        assert got["outcome"] == outcome, (f1, verdict, r)
        assert bool(r.get("violation")) is (outcome in ("fail", "error")) and bool(r.get("skipped")) is (outcome == "incomplete"), r
        assert (r["report"].get("pass") is True) is (outcome == "pass"), r
        said = {"error": NO_SOLID, "incomplete": "nobody gave a strength"}.get(outcome)
        assert not said or said in got["reason"], got


def test_a_modal_floor_on_half_a_material_card_fails():
    """FreeCAD refuses to start CalculiX on one, which was taken for a solve that did not finish: no violation."""
    card = {"YoungsModulus": "210 GPa", "PoissonRatio": "0.3", "Density": "7900 kg/m^3"}
    for material, lacks in (*(({k: v for k, v in card.items() if k != out}, out) for out in card), ({**card, "Density": None}, "Density"),
                            ("Steel", "Density"), (None, "Density")):
        r = W._first_mode_requirement("a", {"value": 600.0, "fixture": {"clamp": {"axis": "z"}}, "material": material}, [], {})
        assert not r.get("skipped") and lacks in r["violation"]["error"] and r["report"]["solve"] == modal.ERROR, (material, r)


def test_a_merge_says_what_a_subassembly_left_undecided():
    child = {"requirements": {"skipped": ["min_first_mode_hz"]}, "performance": {"skipped": ["pump:dp"]},
             "children": {"valve": {"skipped": ["seat:leak"]}, "shaft": {}}}
    assert W._merge_undecided(child) == ["min_first_mode_hz", "pump:dp", "valve:seat:leak"]
    assert W._merge_undecided({"ok": True}) == []


def test_a_clearance_gate_does_not_take_a_band_for_a_size_in_metres():
    def band(size, *pin):
        return W._resolve_fit_band({"fit_class": "H7/g6", "basic_size_mm": size},
                                   SimpleNamespace(BoundBox=SimpleNamespace(**dict(zip(("XLength", "YLength", "ZLength"), pin)))))
    lo, hi, _ = band(20, 20, 20, 60)
    assert abs(lo - 0.0035) < 1e-9 and abs(hi - 0.0205) < 1e-9, (lo, hi)            # ISO 286: 7 to 41 um on the diameter
    # a watch pivot and its journal, a disc, a shaft with a collar, a 2 mm pin on a 300 mm lever
    for good in ((0.5, 6, 6, 9), (0.5, 0.5, 0.5, 2), (200, 200, 8, 200), (50, 80, 80, 400), (2, 300, 40, 12)):
        assert band(*good)[0] > 0, good
    # 20 and 200 mm in metres (the table's guard alone lets 0.2 through), and a size the pin has no room for
    for bad in ((0.02, 20, 20, 60), (0.2, 200, 200, 600), (0.2, 200, 200, 8), (200, 20, 20, 60)):
        try:
            band(*bad)
        except ValueError as e:
            assert "in mm" in str(e), e
        else:
            raise AssertionError(f"{bad}: took the clearance of another size")


def test_the_picture_of_a_run_carries_its_verdict():
    mesh = SimpleNamespace(Volumes=[1], getElementNodes=lambda e: (1, 2, 3, 4),
                           Nodes={i: SimpleNamespace(x=float(i), y=0.0, z=0.0) for i in range(1, 5)})
    for verdict in (GOOD, BAD, OPEN):
        run = {k: v for k, v in verdict.items() if k != "warnings"}
        with patched((W, "_resolve_analysis", lambda h: None), (W, "_select_final_mech_result", lambda a: None),
                     (W, "_result_femmesh", lambda a, r: mesh), (W, "_fem_record", lambda a: {"run": run}),
                     (W, "_result_field_maps", lambda r, want: ({"vonmises_mpa": {i: 1.0 for i in range(1, 5)}}, {}))):
            r = W.HANDLERS["fem_field_surface"]({"analysis": "a"})
        assert r["triangle_count"] == 4 and r["trust"] == run["trust"] and r.get("valid_range_ok", 1) == run.get("valid_range_ok", 1), r


def test_a_mesh_study_that_drifts_apart_is_left_open():
    pipe = dict(diameter_mm=10, length_mm=500, velocity_m_s=0.05)
    for values, verdict in (([4.0, 4.01, 4.05], True), ([4.0, 4.16, 4.196], None), ([4.0, 5.2, 3.6], False)):
        left = iter(values)
        with patched((openfoam, "parse_pressure_drop", lambda d, **k: {"dp_developed_pa": next(left), "n_cells": 10}),
                     (openfoam, "parse_residuals", lambda d: {"converged": True}),
                     (cfd, "pipe_doubts", lambda *a, **k: []), (openfoam, "parse_checkmesh", lambda d: None)):
            r = reply("cfd_mesh_independence_submit", **pipe)
        assert r["ok"] and [lv["value"] for lv in r["levels"]] == values, r
        assert r["valid_range_ok"] is verdict is r["grid_convergence"]["valid_range_ok"], (values, r)
        said = {None: "DIVERGING", False: "NOT monotone"}.get(verdict, "")
        assert said in " ".join(r["warnings"]), r


def _discover():
    g = globals()
    return [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]


def main():
    failures = 0
    for name, fn in _discover():
        try:
            fn()
            print(f"  PASS {name}")
        except Exception:                              # noqa: BLE001 - report each test
            failures += 1
            print(f"  FAIL {name}\n{traceback.format_exc()}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
