"""The pip-wheel solvers, reached the way an MCP client reaches them: through the worker.

FreeCAD 1.1's Python is 3.11 and the host's is often 3.12+, so the worker cannot import a
compiled wheel the host installed. For a while every wheel family answered "solver not
installed" through the tools while ``ankusdrive doctor`` and the unit tests, which run in
the host, said it was ready. These tests go through a live worker so the two cannot
disagree again. A wheel that the host lacks SKIPs its leg.

Run:  .venv/bin/python3 tests/test_worker_wheels.py   (needs FreeCAD)
"""
import importlib.util
import math
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.client import Worker  # noqa: E402

W = None


class Skip(Exception):
    pass


def _need(module):
    if importlib.util.find_spec(module) is None:
        raise Skip(f"{module} is not installed here")


def _job(method, **params):
    sub = W.call(method, **params)
    assert "job_id" in sub, sub
    for _ in range(600):
        res = W.call("job_result", job_id=sub["job_id"])
        if res["status"] not in ("running", "pending", "queued"):
            assert res["status"] == "done", res
            return res["result"]
        time.sleep(0.2)
    raise AssertionError(f"{method} did not finish")


def test_worker_and_host_agree_on_every_wheel():
    host = solvers.capabilities()["solvers"]
    worker = W.call("solve_capabilities")["solvers"]
    wheels = [n for n, s in solvers._SOLVERS.items() if s["kind"] == "wheel" or "interpreter" in s]
    off = {n: (host[n]["available"], worker[n]["available"]) for n in wheels
           if host[n]["available"] != worker[n]["available"]}
    assert not off, f"(host, worker) availability differs: {off}"


def test_fluid_properties_follow_temperature():
    """Without CoolProp the worker served water at 20 C for any temperature."""
    _need("CoolProp")
    w = W.call("fluid_props", name="water", T_K=353.15)
    assert abs(w["density"] - 971.8) < 0.5 and abs(w["viscosity"] - 3.54e-4) < 3e-6, w   # IAPWS, 80 C


def test_lens_design_runs():
    _need("optiland")
    r = W.call("optics_lens_design", epd=10.0, surfaces=[
        {"radius": 50.0, "thickness": 5.0, "material": "N-BK7", "stop": True},
        {"radius": -50.0, "thickness": 50.0, "material": "air"}])
    assert r["ok"] and abs(r["oracle_dev_pct"]) < 0.5, r


def test_slider_crank_from_cad_parts():
    """Mass, centre and inertia come from the solids; the loop closes on the piston. The
    peak crank torque must be the exact inverse dynamics of the same mechanism."""
    _need("mujoco")
    from test_mbd import L, MC, MP, MR, R, slider_crank_torque
    W.call("new_document", name="slider_crank")

    def rod(r, length, x):
        h = W.call("add_primitive", kind="cylinder", r=r, h=length)["handle"]
        W.call("transform", handle=h, rotate_axis=[0, 1, 0], angle=90, translate=[x, 0, 0], relative=False)
        return h
    r_mm, l_mm = 1000 * R, 1000 * L
    links = [
        dict(name="crank", handle=rod(2, r_mm, 0), mass_g=1000 * MC, joint_axis=[0, -1, 0], joint_at_mm=[0, 0, 0]),
        dict(name="conrod", handle=rod(2, l_mm, r_mm), mass_g=1000 * MR, parent=0, joint_axis=[0, -1, 0],
             joint_at_mm=[r_mm, 0, 0]),
        dict(name="piston", handle=rod(20, 30, r_mm + l_mm), mass_g=1000 * MP, joint_type="prismatic",
             joint_axis=[1, 0, 0], joint_at_mm=[r_mm + l_mm, 0, 0])]
    out = _job("mechanism_simulate_submit", links=links, drivers=[dict(link=0, rate_dps=3600)], duration_s=0.2,
               loop_closures=[dict(link_a=1, link_b=2, at_mm=[r_mm + l_mm, 0, 0])])
    w = 20 * math.pi
    want = max(abs(slider_crank_torque(2 * math.pi * k / 720, w)) for k in range(720))
    assert abs(out["drives"][0]["peak"] / want - 1) < 2e-3, (out["drives"], want)
    assert out["gated"] is True, out["gates"]
    # leaving the loop open is another mechanism, and the answer has to show it
    open_loop = _job("mechanism_simulate_submit", links=links, drivers=[dict(link=0, rate_dps=3600)],
                     duration_s=0.2)
    assert open_loop["mobility_dof"] == 3 and abs(open_loop["drives"][0]["peak"] / want - 1) > 0.2, open_loop["drives"]


def test_unknown_keys_are_refused():
    try:
        W.call("mechanism_simulate_submit", links=[dict(box_mm=[10, 10, 10], mass_g=1)],
               loop_closures=[{"garbage": 1}])
    except Exception as e:
        assert "garbage" in str(e), e
    else:
        raise AssertionError("a loop closure with an unknown key was accepted")


def main():
    global W
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failures = []
    with Worker() as W:
        for name, fn in tests:
            t0 = time.time()
            try:
                fn()
            except Skip as e:
                print(f"  SKIP {name:48s} {e}")
            except Exception as e:
                failures.append((name, traceback.format_exc()))
                print(f"  FAIL {name:48s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
            else:
                print(f"  PASS {name:48s} ({time.time() - t0:.2f}s)")
    for name, tb in failures:
        print(f"\n--- {name} ---\n{tb}")
    print(f"== {len(tests) - len(failures)}/{len(tests)} passed ==")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
