"""How a verdict travels: from a solver that failed or doubts its own answer, through the submit handler's
reply, into verify_performance, study_submit and optimize_submit. No FreeCAD and no solver: the worker runs
over stand-ins for both, and the stand-in solver fails, or exits 0 and writes nothing, on request.

Run:  python3 tests/test_trust_plumbing.py
"""
import io
import json
import os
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
from ankusdrive.analysis import acoustics, cht, fsi_case, molding_fill, performance  # noqa: E402

_stdin, sys.stdin = sys.stdin, io.StringIO()          # the worker serves its stdin at import, to the end
from ankusdrive import worker as W  # noqa: E402

sys.stdin = _stdin

RC = {"code": 0}                                      # what the stand-in solver exits with
W._solve_key = lambda *a: None                        # nothing is served from an earlier run
W._require_solver = lambda name, *a, **k: {"ok": True, "path": f"/bin/{name}", "name": name}
W._run_solver = lambda *a, **k: SimpleNamespace(returncode=RC["code"], stdout="", stderr="")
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


def test_a_coupling_that_does_not_converge_is_not_in_range():
    def fsi(**out):
        with patched((solvers, "require_solver", lambda *a: {"ok": True}), (solvers, "fsi_stack_status", lambda: {"ok": True}),
                     (fsi_case, "write_fsi_case", lambda d, **k: {"params": k}),
                     (fsi_case, "run_coupled_fsi", lambda d, timeout_s: {"tip_peak_m": 1e-4, **out})):
            return reply("fsi_pressure_plate_submit")
    assert fsi(ok=True)["valid_range_ok"] is True
    r = fsi(ok=False, reason="2 time windows did not converge")
    assert r["valid_range_ok"] is False and "converge" in r["warnings"][0], r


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
    # it takes a pass away; a spec that is missed stays missed
    assert verdict_on("thermal_lumped", "t_steady_c", {"max": 40.0}, "power_w", **lumped)[0]["state"] == "fail"


def test_a_study_with_one_bad_point_keeps_its_range():
    s = reply("study_submit", variables=[{"name": "L", "values": [2000, 3000, -4000]}], responses=[
        {"name": "dp", "tool": "cfd_pipe_flow", "metric": "pressure_drop_pa",
         "conditions": {"diameter_mm": 25, "length_mm": "$L", "velocity_m_s": 0.02}}])
    assert s["ok"] is False and s["n_failed"] == 1 and s["valid_range_ok"] is True, s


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
