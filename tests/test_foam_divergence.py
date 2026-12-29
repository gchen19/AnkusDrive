"""A solve whose residuals turn nan is stopped, and its job says that it diverged and when.

openInjMoldSim runs with OpenFOAM's floating point trap off, so nothing ends a run that has diverged:
every linear solve goes on to its 1000 iterations and the job reads "running" for hours. The stand-in
solver here does the same. No FreeCAD and no solver: the worker runs over stand-ins, and so do the
container engine and the VM launcher.

Run:  python3 tests/test_foam_divergence.py
"""
import contextlib
import io
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
for _name in ("FreeCAD", "Part", "ObjectsFem", "Sketcher"):
    sys.modules[_name] = MagicMock()
sys.modules["FreeCAD"].Version.return_value = ["1", "1", "0", "no CAD"]

from ankusdrive import jobs  # noqa: E402

_stdin, sys.stdin = sys.stdin, io.StringIO()          # the worker serves its stdin at import, to the end
from ankusdrive import worker as W  # noqa: E402

sys.stdin = _stdin

GOOD = """echo "Time = 0.1559"
echo "smoothSolver:  Solving for T, Initial residual = 0.01, Final residual = 1e-11, No Iterations 3"
"""
# As the real one: nan from one step on, and no end. This one gives up after 40 s, so that a test
# which fails leaves nothing behind.
DIVERGES = GOOD + """echo "Time = 0.15599"
for i in $(seq 4000); do
  echo "smoothSolver:  Solving for T, Initial residual = nan, Final residual = nan, No Iterations 1000"
  echo "GAMG:  Solving for p_rgh, Initial residual = -nan, Final residual = -nan, No Iterations 1000"
  sleep 0.01
done
"""
SAID = "the solve diverged at simulated time 0.15599 s: the T residual became nan"


@contextlib.contextmanager
def installed(solver, substrate="native"):
    """An OpenFOAM of stand-ins whose openInjMoldSim is the script `solver`, on `substrate`."""
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)

        def program(folder, name, body):
            path = root / folder / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
            path.chmod(0o755)
            return str(path)
        for mesher in ("blockMesh", "setFields"):
            program("foam", mesher, f"echo {mesher} ran\n")
        env = {"ANKUSDRIVE_OPENINJMOLDSIM": program("foam", "openInjMoldSim", 'echo $$ > "$PWD/pid"\n' + solver),
               "ANKUSDRIVE_SUBSTRATE": substrate, "PATH": f"{root / 'host'}{os.pathsep}{os.environ['PATH']}"}
        # <engine> exec -w <case> <container> bash -c <script>, multipass exec <vm> -- bash -c <script>
        program("host", "docker", '[ "$1 $2" = "exec -w" ] || exit 1\ncd "$3" && shift 4 && exec "$@"\n')
        program("host", "multipass", '[ "$1 $3" = "exec --" ] || exit 1\nshift 3 && cd / && exec "$@"\n')
        bashrc = root / "bashrc"
        bashrc.write_text(f"export PATH='{root / 'foam'}':\"$PATH\"\n", encoding="utf-8")
        env["ANKUSDRIVE_OPENINJMOLDSIM_BASHRC"] = str(bashrc)
        with patch.dict(os.environ, env):
            yield env


def run(solver, substrate="native", timeout=None):
    """(return code, tail, log, whether the solver still runs, seconds) of `solver` in an empty case."""
    with installed(solver, substrate) as env, tempfile.TemporaryDirectory() as case:
        t0 = time.monotonic()
        rc, tail = W._run_foam(case, [["blockMesh"], [env["ANKUSDRIVE_OPENINJMOLDSIM"], "-fillEnd", "0.98"]],
                               env["ANKUSDRIVE_OPENINJMOLDSIM_BASHRC"], unset_sigfpe=True, timeout=timeout)
        took = time.monotonic() - t0
        try:
            os.kill(int(Path(case, "pid").read_text(encoding="utf-8")), 0)
            alive = True
        except ProcessLookupError:
            alive = False
        return rc, tail, Path(case, "log.openInjMoldSim").read_text(encoding="utf-8"), alive, took


def test_a_diverged_solve_is_stopped_on_every_substrate():
    for substrate, timeout in (("native", None), ("container", None), ("multipass", None), ("native", 60)):
        rc, tail, log, alive, took = run(DIVERGES, substrate, timeout)
        where = (substrate, timeout, rc, tail[-300:])
        assert rc and took < 15 and not alive, (took, alive, where)
        assert W._foam_diverged(tail) == SAID, where
        assert log.startswith("Time = 0.1559\n") and "residual = nan" in log, (log[:300], where)


def test_a_solver_that_ignores_the_signal_is_killed():
    rc, tail, _, alive, took = run("trap '' TERM\n" + DIVERGES)
    assert rc and took < 20 and not alive and W._foam_diverged(tail) == SAID, (rc, took, alive, tail[-300:])


def test_a_solve_that_holds_runs_to_its_end():
    # nan in a line that is no residual, and a long output after it
    rc, tail, log, _, _ = run(GOOD + 'echo "min(T) nan, a nan here is no residual"\nseq 200000\necho End\n')
    assert rc == 0 and tail.endswith("End\n") and W._foam_diverged(tail) is None, (rc, tail[-300:])
    assert log.count("\n") == 200004 and "$PPID" not in log and log.startswith("Time = "), log[:300]


def test_a_solver_that_ends_by_itself_after_nan_diverged_too():
    nan = GOOD + 'echo "smoothSolver:  Solving for U, Initial residual = nan, Final residual = nan, No Iterations 9"\n'
    rc, tail, *_ = run(nan + "exit 136\n")                        # the floating point trap
    assert rc == 136 and "simulated time 0.1559 s: the U residual" in W._foam_diverged(tail), (rc, tail)
    rc, tail, *_ = run(nan + "seq 9 | sed 's/.*/T, Initial residual = nan/'\nexit 0\n")
    assert rc and W._foam_diverged(tail), (rc, tail)
    rc, tail, *_ = run(nan + "exit 0\n")                         # one line, too few to stop it: left to the parsers
    assert rc == 0 and W._foam_diverged(tail) is None, (rc, tail)


def test_a_later_app_that_fails_is_not_called_diverged():
    nan = "echo 'T, Initial residual = nan'\n"
    with installed(nan) as env, tempfile.TemporaryDirectory() as case:
        solver, bashrc = env["ANKUSDRIVE_OPENINJMOLDSIM"], env["ANKUSDRIVE_OPENINJMOLDSIM_BASHRC"]
        rc, tail = W._run_foam(case, [[solver], ["noSuchFoam"]], bashrc)
        assert rc == 127 and "residual = nan" in tail and W._foam_diverged(tail) is None, (rc, tail)
        assert "\036" not in tail and "\036" not in Path(case, "log.openInjMoldSim").read_text(encoding="utf-8"), tail


def test_the_time_is_the_last_one_printed_and_none_is_made_up():
    line = "GAMG:  Solving for p, Initial residual = nan, Final residual = nan, No Iterations 1000\n"
    said = ": the p residual became nan"
    assert W._foam_divergence("Time = 1e-05s\n" + line) == "the solve diverged at simulated time 1e-05 s" + said
    assert W._foam_divergence("Create time\n" + line) == "the solve diverged before its first time step" + said
    assert len(W._FOAM_NAN.findall(line * 3)) == 3             # lines, as the watch in the shell counts them


def test_a_solver_that_fails_or_is_missing_still_says_so():
    rc, tail, *_ = run(GOOD + "echo 'FOAM FATAL ERROR'\nexit 3\n")
    assert rc == 3 and tail.endswith("FOAM FATAL ERROR\n") and W._foam_diverged(tail) is None, (rc, tail)
    with tempfile.TemporaryDirectory() as case:
        rc, tail = W._run_foam(case, [["noSuchFoam"], ["blockMesh"]], None)
        assert rc == 127 and "noSuchFoam" in tail and not Path(case, "log.blockMesh").exists(), (rc, tail)


def reply(**p):
    """The finished result of molding_fill_submit, waited for."""
    job = W.HANDLERS["molding_fill_submit"](p)["job_id"]
    end = time.monotonic() + 60
    while jobs.status(job)["status"] == "running":
        assert time.monotonic() < end, "the job does not end"
        time.sleep(0.05)
    got = jobs.result(job)
    assert got["status"] == "done", got
    return got["result"]


def test_the_fill_job_says_that_it_diverged_and_when():
    fields = 'mkdir -p 0.15 && cp 0/* 0.15/\n'                    # what it wrote before is no short shot
    with installed(fields + DIVERGES):
        r = reply(application="openInjMoldSim", resin="PS", length_mm=20, wall_thickness_mm=1, peak_pressure_mpa=2)
        assert r["ok"] is False and r["reason"] == SAID and r["valid_range_ok"] is False, r
        assert "gate" not in r and SAID in " ".join(r["warnings"]), r
        p = reply(case_dir=r["case_dir"])
        assert p["ok"] is False and p["reason"] == SAID and "gate" not in p, p


def _discover():
    g = globals()
    return [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]


def main():
    if os.name == "nt":
        print("  SKIP the stand-ins are bash programs")
        return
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
