"""The built-in elastic drop solver against closed forms: Hertz, the St-Venant bar, momentum.

The numerical tests need scipy; the last one flies a real CAD ball through the worker."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive import Worker  # noqa: E402

try:
    import numpy as np
    import scipy  # noqa: F401
except ImportError:
    np = None


def _brick(nx, ny, nz, size):
    """A box of ten-node tets: six to a cell, mid nodes shared through their coordinates."""
    from ankusdrive.analysis import impact_elastic as el
    six = ((0, 1, 2, 6), (0, 2, 3, 6), (0, 3, 7, 6), (0, 7, 4, 6), (0, 4, 5, 6), (0, 5, 1, 6))
    ids, pts, tets = {}, [], []

    def node(p):
        key = tuple(np.round(p, 9))
        if key not in ids:
            ids[key] = len(pts)
            pts.append(p)
        return ids[key]
    h = np.array(size, float) / (nx, ny, nz)
    corner = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
                       [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])
    for c in np.ndindex(nx, ny, nz):
        cell = (np.array(c) + corner) * h
        for t in six:
            v = [cell[i] for i in t]
            mids = [(v[a] + v[b]) / 2 for a, b in ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))]
            tets.append([node(p) for p in v + mids])
    return np.array(pts), np.array(tets), el.boundary(tets)


def _drop(mesh, **kw):
    from ankusdrive.analysis import impact_elastic as el
    return el.drop(*mesh, **kw)


def test_bar_end_on_is_the_wave_solution():
    if np is None:
        print("    SKIP — needs scipy")
        return
    e, rho, length, v = 210000.0, 7850.0, 100.0, 2.0
    c = math.sqrt(e * 1e6 / rho)
    r = _drop(_brick(2, 2, 20, (10, 10, length)), youngs_mpa=e, poisson=0.0, density_kg_m3=rho,
              velocity_m_s=v, direction=[0, 0, -1], gravity=False)
    mean = r["impulse_n_s"] / r["contact_duration_s"]
    assert abs(mean / (rho * c * v * 1e-6 * 100) - 1) < 0.05, mean
    assert abs(r["contact_duration_s"] / (2 * length / 1e3 / c) - 1) < 0.05, r["contact_duration_s"]
    assert 0.95 < r["restitution"] <= 1.0 and 0.97 < r["energy_end_ratio"] < 1.01, r


def test_corner_drop_keeps_momentum_and_energy_while_it_turns():
    """A tilted bar leaves spinning. Its spin must be the one its centre's own bounce implies,
    and a part that has turned must carry no stress for having turned."""
    if np is None:
        print("    SKIP — needs scipy")
        return
    tilt = math.radians(30)
    d = [-math.sin(tilt), 0, -math.cos(tilt)]
    mesh = _brick(10, 1, 1, (50, 5, 5))
    kw = dict(youngs_mpa=70000.0, poisson=0.33, density_kg_m3=2700.0, velocity_m_s=3.0,
              direction=d, gravity=False)
    r = _drop(mesh, duration_s=3e-4, **kw)
    m = 2700e-9 * 50 * 5 * 5                                                # kg
    inertia = m * (0.05 ** 2 + 0.005 ** 2) / 12
    # the corner that hits: its offset from the centre, across the fall
    arm = 0.025 * math.cos(tilt) - 0.0025 * math.sin(tilt)
    impulse = m * 3.0 * (1 + r["restitution"])
    assert abs(r["impulse_n_s"] / impulse - 1) < 0.01, (r["impulse_n_s"], impulse)
    assert abs(r["spin_rad_s"] * inertia / (impulse * arm) - 1) < 0.05, r["spin_rad_s"]
    # half a radian later: a frame that did not turn would read E*angle^2/2 of strain here
    long = _drop(mesh, duration_s=5e-3, **kw)
    assert 0.75 < long["energy_end_ratio"] < 1.01, long["energy_end_ratio"]


def test_two_landings_are_two_strikes():
    """The flight between them is not contact: counted in, it stretched the peak-g filter over a
    whole pulse and read a hard slap as a soft one."""
    from ankusdrive.analysis import impact_elastic as el
    ts = [k * 1e-6 for k in range(1001)]
    fs = [100.0 if 10 <= k < 30 or 32 <= k < 40 or 900 <= k < 910 else 0.0 for k in range(1001)]
    hits = el._strikes(ts, fs, 5e-6)
    assert len(hits) == 2 and abs(hits[0][1] - hits[0][0] - 29e-6) < 1e-9, hits
    assert abs(hits[0][2] - 100 * 28e-6) < 1e-9, hits


def test_ball_from_cad_is_hertz():
    r_m, e, nu, rho, v = 0.02, 10e6, 0.45, 1100.0, 2.0
    m = 4 / 3 * math.pi * r_m ** 3 * rho
    k = 4 / 3 * e / (1 - nu ** 2) * math.sqrt(r_m)
    depth = (1.25 * m * v * v / k) ** 0.4
    with Worker() as w:
        w.call("new_document", name="Ball")
        body = w.call("add_primitive", kind="sphere", r=20)["handle"]
        ask = dict(body=body, velocity_m_s=v, youngs_mpa=10, poisson=nu, density_kg_m3=rho)
        if np is None:                               # conda-forge's FreeCAD brings no scipy
            r = w.call("impact_dynamics_submit", method="elastic", **ask)
            if "job_id" not in r:
                assert r["ok"] is False and "scipy" in r["reason"] and "scipy" in r["install"], r
                return
        job = w.call("impact_dynamics_submit", char_length_mm=8, **ask)
        r = _wait(w, job)["result"]
        assert r["ok"] and r["method"] == "elastic" and r["gate"]["pass"], r
        assert not r["gate"]["warnings"], r["gate"]["warnings"]
        # Hertz takes the dent as shallow; at 7 % of the radius the real ball is stiffer
        assert 1.0 < r["peak_force_n"] / (k * depth ** 1.5) < 1.18, r["peak_force_n"]
        assert abs(r["contact_duration_s"] / (2.9432 * depth / v) - 1) < 0.12, r
        for bad in (dict(tangent_mpa=1.0), dict(method="elastic", plastic=True, yield_mpa=5),
                    dict(method="fast"), dict(poisson=0.5), dict(density_kg_m3=1.1), dict(yield_mpa=-1),
                    dict(duration_s=-1.0), dict(char_length_mm=-2)):
            try:
                w.call("impact_dynamics_submit", **{**ask, **bad})
            except Exception as err:
                assert "ValueError" in str(err) or "must be" in str(err) or "only" in str(err), err
            else:
                raise AssertionError(f"{bad} accepted")
        # a sheet landing flat: the wave crosses it in a few steps, which must be said
        sheet = w.call("add_primitive", kind="box", w=30, d=30, h=2)["handle"]
        r = _wait(w, w.call("impact_dynamics_submit", body=sheet, velocity_m_s=1, youngs_mpa=70000, poisson=.33,
                            density_kg_m3=2700))["result"]
        assert abs(r["impulse_n_s"] / (4.86e-3 * (1 + r["restitution"])) - 1) < 0.01, r["impulse_n_s"]
        assert any("elements thick" in q for q in r["gate"]["warnings"]), r["gate"]
        assert not r["second_hit_expected"], "it bounces, it does not turn onto another corner"
        far = w.call("add_primitive", kind="sphere", r=20, placement=[100, 0, 50])["handle"]
        pair = w.call("boolean_op", op="fuse", base=body, tool=far)["handle"]
        r = _wait(w, w.call("impact_dynamics_submit", **{**ask, "body": pair}))
        assert r["status"] == "failed" and "2 separate pieces" in str(r), r


def _wait(w, job):
    import time
    for _ in range(1200):
        s = w.call("job_result", job_id=job["job_id"])
        if s.get("status") not in ("running", "pending", "queued"):
            return s
        time.sleep(0.25)
    raise AssertionError("timed out")


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:                      # noqa: BLE001 - report each test
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(bool(failed))
