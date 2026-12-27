"""Optics toys — the exact Snell / Fresnel / TIR oracle + the energy-conserving
ray-bundle trace, plus the rayoptics solver gate.

Two tiers, both runnable on the no-FreeCAD lane:
  * **oracle** (always): the pure-Python core in ``ankusdrive_analysis/optics.py`` —
    Snell refraction (30° into PMMA → 19.60°, within 0.1°), Fresnel power
    reflectance (normal-incidence air/PMMA → 3.9%, within 0.2%), the critical
    angle / total internal reflection (PMMA→air → 42.16°; above it transmission is
    exactly zero), and ``trace_bundle`` energy closure (leakage + efficiency +
    absorbed == 1 within 1%). Pure ``math``, no NumPy, no solver.
  * **solver-backed** (when the rayoptics wheel resolves, else SKIP): a flat
    n1→n2 interface traced through rayoptics must reproduce Snell to < 1e-3°, so
    the heavy trace is gated against the exact oracle.

Run:  python3 tests/test_optics.py          (oracle only on a stock interpreter)
      .venv/bin/python tests/test_optics.py  (also runs the rayoptics gate)
"""
import importlib.util
import math
import os
import sys
import time
import traceback
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive.analysis import optics  # noqa: E402

PMMA = 1.49062
AIR = 1.0


def _has_rayoptics():
    try:
        return importlib.util.find_spec("rayoptics") is not None
    except (ImportError, ValueError):
        return False


def _has(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _write_prism_stl(path, L=20.0, W=20.0):
    """A 45-45-90 right-angle prism (triangular extrusion) as ASCII STL — the same
    geometry the optics benchmark used. A +Z ray enters a leg, hits the hypotenuse
    at 45° (> the BK7 critical angle), TIRs, and exits +Y: a 90° corner turn."""
    import numpy as np
    A, B, C = (0.0, 0.0), (L, 0.0), (0.0, L)          # triangle in (y,z), right angle at origin
    x0, x1 = -W / 2, W / 2
    V = []

    def v(x, y, z):
        V.append((x, y, z)); return len(V) - 1
    a0, b0, c0 = v(x0, *A), v(x0, *B), v(x0, *C)
    a1, b1, c1 = v(x1, *A), v(x1, *B), v(x1, *C)
    tris = [(a0, c0, b0), (a1, b1, c1),
            (a0, c1, c0), (a0, a1, c1), (a0, b0, b1), (a0, b1, a1),
            (b0, c0, c1), (b0, c1, b1)]

    def normal(p, q, r):
        n = np.cross(np.array(q) - np.array(p), np.array(r) - np.array(p))
        nn = np.linalg.norm(n)
        return n / nn if nn > 0 else n
    with open(path, "w", encoding="utf-8") as f:
        f.write("solid prism\n")
        for i, j, k in tris:
            p, q, r = V[i], V[j], V[k]
            n = normal(p, q, r)
            f.write(f"facet normal {n[0]:.6e} {n[1]:.6e} {n[2]:.6e}\n outer loop\n")
            for P in (p, q, r):
                f.write(f"  vertex {P[0]:.6e} {P[1]:.6e} {P[2]:.6e}\n")
            f.write(" endloop\nendfacet\n")
        f.write("endsolid prism\n")


# --- Snell (exact) ------------------------------------------------------------

def test_snell_30deg_into_pmma():
    # §7 anchor: 30° from air into PMMA refracts to asin(sin30/n).
    got = optics.refract_angle(30.0, AIR, PMMA)
    expected = math.degrees(math.asin(math.sin(math.radians(30.0)) / PMMA))
    assert abs(got - expected) < 1e-9, (got, expected)
    assert abs(got - 19.6) < 0.1, got                 # within 0.1° of the kickoff value


def test_snell_is_reversible():
    # air -> PMMA -> air returns to the launch angle (a flat interface is reciprocal)
    t = optics.refract_angle(42.0, AIR, PMMA)
    back = optics.refract_angle(t, PMMA, AIR)
    assert abs(back - 42.0) < 1e-9, (t, back)


def test_snell_normal_incidence_unbent():
    assert abs(optics.refract_angle(0.0, AIR, PMMA)) < 1e-12


# --- Fresnel (exact) ----------------------------------------------------------

def test_fresnel_normal_incidence():
    # §7 anchor: R0 = ((n1-n2)/(n1+n2))^2; air/PMMA ≈ 3.9%.
    fr = optics.fresnel_reflectance(0.0, AIR, PMMA)
    expected = ((AIR - PMMA) / (AIR + PMMA)) ** 2
    assert abs(fr["reflectance"] - expected) < 1e-12, fr
    assert abs(fr["reflectance"] * 100 - 3.9) < 0.2, fr["reflectance"]   # within 0.2%
    assert abs(fr["r_s"] - fr["r_p"]) < 1e-12, fr     # s and p coincide at θ=0
    assert abs(fr["reflectance"] + fr["transmittance"] - 1.0) < 1e-12, fr


def test_fresnel_brewster_kills_p():
    # At Brewster's angle (tan θ_B = n2/n1) the p-reflectance vanishes.
    theta_b = math.degrees(math.atan(PMMA / AIR))
    fr = optics.fresnel_reflectance(theta_b, AIR, PMMA)
    assert fr["r_p"] < 1e-9, fr["r_p"]
    assert fr["r_s"] > 0.05, fr["r_s"]                # s is very much alive


def test_fresnel_grazing_to_unity():
    fr = optics.fresnel_reflectance(89.9, AIR, PMMA)
    assert fr["reflectance"] > 0.98, fr               # grazing incidence → nearly all reflected
    assert optics.fresnel_reflectance(89.99, AIR, PMMA)["reflectance"] > 0.99


# --- critical angle / TIR (exact) ---------------------------------------------

def test_critical_angle_pmma_to_air():
    # §7 anchor: θc = asin(1/n) ≈ 42.16° for PMMA→air.
    tc = optics.critical_angle(PMMA, AIR)
    expected = math.degrees(math.asin(AIR / PMMA))
    assert abs(tc - expected) < 1e-9, (tc, expected)
    assert abs(tc - 42.16) < 0.1, tc


def test_no_critical_angle_into_denser_medium():
    assert optics.critical_angle(AIR, PMMA) is None   # air→PMMA never TIRs


def test_tir_zero_transmission():
    # Above the critical angle, transmission is exactly zero (no refracted ray).
    tc = optics.critical_angle(PMMA, AIR)
    assert optics.refract_angle(tc + 3.0, PMMA, AIR) is None
    fr = optics.fresnel_reflectance(tc + 3.0, PMMA, AIR)
    assert fr["tir"] is True and fr["transmittance"] == 0.0 and fr["reflectance"] == 1.0, fr


# --- energy-conserving bundle trace -------------------------------------------

def test_energy_closes_collimated():
    r = optics.trace_bundle(AIR, PMMA, {"kind": "collimated", "angle_deg": 0.0}, n_rays=32)
    assert abs(r["energy_balance"] - 1.0) < 0.01, r
    assert r["absorbed_fraction"] == 0.0, r
    # at normal incidence ~3.9% reflects, the rest transmits
    assert abs(r["efficiency"] - (1 - 0.0388)) < 0.01, r["efficiency"]


def test_energy_closes_cone_lambertian_absorption_target():
    for cfg, absn, target in (
        ({"kind": "cone", "half_angle_deg": 70}, 0.0, None),
        ({"kind": "lambertian", "max_angle_deg": 85}, 0.08, None),
        ({"kind": "cone", "half_angle_deg": 60}, 0.05, 25.0),
    ):
        r = optics.trace_bundle(AIR, PMMA, cfg, n_rays=64,
                                absorption=absn, target_half_angle_deg=target)
        assert abs(r["energy_balance"] - 1.0) < 0.01, (cfg, r)
        assert abs(r["absorbed_fraction"] - absn) < 1e-6, (cfg, r)
        assert 0.0 <= r["efficiency"] <= 1.0 and 0.0 <= r["leakage_fraction"] <= 1.0, r


def test_tir_bundle_traps_above_critical():
    # A PMMA→air bundle spanning the critical angle: rays past θc are trapped (TIR
    # → leakage, never transmitted). Energy still closes.
    r = optics.trace_bundle(PMMA, AIR, {"kind": "cone", "half_angle_deg": 89}, n_rays=90)
    assert r["tir_fraction"] > 0.4, r                 # most of a wide cone is past θc
    assert abs(r["energy_balance"] - 1.0) < 0.01, r
    # no transmitted ray exits beyond the (impossible) refraction of the critical ray
    assert all(b["angle_deg"] <= 90.0 for b in r["exit_distribution"])


def test_hotspot_tracks_refraction():
    # A collimated 30° beam exits at the Snell angle (~19.6°); the hotspot bin
    # brackets it.
    r = optics.trace_bundle(AIR, PMMA, {"kind": "collimated", "angle_deg": 30.0}, n_rays=16)
    snell = optics.refract_angle(30.0, AIR, PMMA)
    assert r["hotspot_locations"], r
    top = r["hotspot_locations"][0]
    assert abs(top["angle_deg"] - snell) < 5.0, (top, snell)   # within one bin


# --- source sampling ----------------------------------------------------------

def test_source_weights_sum_to_one():
    for cfg in ({"kind": "collimated", "angle_deg": 12.0},
                {"kind": "cone", "half_angle_deg": 40.0},
                {"kind": "lambertian", "max_angle_deg": 80.0}):
        _angles, weights = optics.sample_source(cfg, 50)
        assert abs(sum(weights) - 1.0) < 1e-9, (cfg, sum(weights))


def test_lambertian_favors_small_angles():
    _a, w = optics.sample_source({"kind": "lambertian", "max_angle_deg": 89.0}, 40)
    assert w[0] > w[-1], (w[0], w[-1])                # cosθ weighting → near-axis heavier


# --- rayoptics solver gate (skips when the wheel is absent) --------------------

def test_rayoptics_reproduces_snell():
    if not _has_rayoptics():
        print("    SKIP — rayoptics not installed (pip install 'ankusdrive[optics]')")
        return
    import numpy as np
    from rayoptics.environment import OpticalModel
    from rayoptics.raytr import raytrace
    from rayoptics.raytr.opticalspec import FieldSpec, PupilSpec, WvlSpec

    opm = OpticalModel(radius_mode=True)
    sm, osp = opm["seq_model"], opm["optical_spec"]
    osp["pupil"] = PupilSpec(osp, key=["object", "epd"], value=2.0)
    osp["fov"] = FieldSpec(osp, key=["object", "angle"], value=[0.0], is_relative=False)
    osp["wvls"] = WvlSpec([("d", 1.0)], ref_wl=0)
    sm.gaps[0].thi = 100.0
    sm.add_surface([1e10, 10.0, PMMA, 57.4])          # flat air→PMMA interface
    sm.add_surface([1e10, 0.0])
    sm.gaps[-1].thi = 10.0
    sm.set_stop()
    opm.update_model()
    wvl = sm.central_wavelength()
    path = list(sm.path(wl=wvl))
    for theta_i in (10.0, 30.0, 45.0, 60.0):
        t = math.radians(theta_i)
        ray, _opd, _w = raytrace.trace_raw(
            iter(path), np.array([0.0, 0.0, 0.0]),
            np.array([0.0, math.sin(t), math.cos(t)]), wvl)
        after = ray[1][1]
        theta_ro = math.degrees(math.acos(min(1.0, abs(after[2] / float(np.linalg.norm(after))))))
        snell = optics.refract_angle(theta_i, AIR, PMMA)
        assert abs(theta_ro - snell) < 1e-3, (theta_i, theta_ro, snell)


# --- rays through a real solid ------------------------------------------------

def _pipe(half=3.0, length=80.0):
    """A square light pipe along z as 12 triangles."""
    c = [(x, y, z) for x in (-half, half) for y in (-half, half) for z in (0.0, length)]
    quads = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))
    return [[c[q[0]], c[q[i]], c[q[i + 1]]] for q in quads for i in (1, 2)]


def test_light_pipe_unfolds():
    """A ray in a straight pipe leaves at its own angle, mirrored after an odd number of wall hits:
    unfold the pipe and count the walls the straight line crosses."""
    n = 1.49
    hit, size = optics.triangle_hit(_pipe())
    for deg in (0.0, 5.0, 10.0, 20.0, 30.0):
        a = math.radians(deg)
        r = optics.trace_solid(hit, [{"origin": [0.1, 0.2, -0.5], "dir": [0, math.sin(a), math.cos(a)]}], n, size)[0]
        inside = math.asin(math.sin(a) / n)
        walls = math.floor((0.2 + 0.5 * math.tan(a) + 3.0 + 80.0 * math.tan(inside)) / 6.0)
        assert r["status"] == "exited" and r["n_tir"] == walls, (deg, r["n_tir"], walls)
        assert abs(r["turn_deg"] - (2 * deg if walls % 2 else 0.0)) < 1e-6, (deg, r["turn_deg"])
    # two faces at normal incidence, 1 - ((n - 1)/(n + 1))^2 each
    r = optics.trace_solid(hit, [{"origin": [0.1, 0.2, -0.5], "dir": [0, 0, 1]}], n, size)[0]
    assert abs(r["transmission"] - (1 - ((n - 1) / (n + 1)) ** 2) ** 2) < 1e-6
    miss = optics.trace_solid(hit, [{"origin": [9.0, 0, -5], "dir": [0, 0, 1]}], n, size)[0]
    assert miss["status"] == "missed"


# --- sequential lens design / optimization (optiland, in-process) -------------

def test_thick_lens_oracle():
    # Pure analytic gate (no optiland): equiconvex BK7 singlet, R=±50, t=4.
    from ankusdrive.analysis import optics_design as od
    f = od.thick_lens_efl(1.5168, 50.0, -50.0, 4.0)
    assert abs(f - 49.043) < 0.01, f


def test_optiland_design_gate():
    if not _has("optiland"):
        return                                        # SKIP: optics extra absent
    from ankusdrive.analysis import optics_design as od
    system = {"surfaces": [
        {"radius": 50.0, "thickness": 4.0, "material": "N-BK7", "stop": True},
        {"radius": -50.0, "thickness": 45.0, "material": "air"}],
        "epd": 10.0}
    res = od.analyze(system)
    assert res["ok"], res
    assert abs(res["oracle_dev_pct"]) < 0.1, res       # optiland matches the lensmaker oracle
    assert res["rms_spot_um"] and res["rms_spot_um"][0] > 0.0, res


def test_optiland_optimize_gate():
    if not _has("optiland"):
        return                                        # SKIP
    from ankusdrive.analysis import optics_design as od
    system = {"surfaces": [
        {"radius": 80.0, "thickness": 4.0, "material": "N-BK7", "stop": True},
        {"radius": -80.0, "thickness": 96.0, "material": "air"}],
        "epd": 10.0}
    res = od.optimize(
        system,
        variables=[{"type": "radius", "surface": 1}, {"type": "radius", "surface": 2}],
        targets=[{"operand": "f2", "target": 100.0}])
    assert res["ok"] and res["converged"], res
    assert abs(res["after"]["efl_mm"] - 100.0) < 1e-3, res   # hit the EFL target


def test_optiland_uses_every_input():
    """A conic of -1/n^2 focuses the sphere's aberration away; a short wavelength far from focus
    widens the spot; the back focus of a plano-convex lens is f - t/n."""
    if not _has("optiland"):
        return                                        # SKIP
    from ankusdrive.analysis import optics_design as od
    lens = [{"radius": 25.0, "thickness": 5.0, "material": 1.5, "stop": True}, {}]
    r = od.analyze({"surfaces": lens, "epd": 5.0})
    assert abs(r["efl_mm"] - 50.0) < 1e-6 and abs(r["bfl_mm"] - (50.0 - 5.0 / 1.5)) < 1e-6, r
    bk7 = [{"radius": 25.0, "thickness": 10.0, "material": "N-BK7", "stop": True}, {}]
    one = od.analyze({"surfaces": bk7, "epd": 20.0})["rms_spot_um"][0]
    assert od.analyze({"surfaces": [dict(bk7[0], conic=-0.6), {}], "epd": 20.0})["rms_spot_um"][0] < 0.2 * one
    white = {"surfaces": bk7, "epd": 4.0, "wavelengths_um": [0.5876, 0.4861, 0.6563]}
    assert od.analyze(white)["rms_spot_um"][0] > 1.5 * od.analyze({"surfaces": bk7, "epd": 4.0})["rms_spot_um"][0]
    for bad in ([dict(bk7[0], curvature=1), {}], [bk7[0], {"stop": True}], [dict(bk7[0], radius=0), {}]):
        try:
            od.analyze({"surfaces": bad, "epd": 20.0})
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_optiland_optimize_returns_what_it_found():
    """The gap between two thin lenses for a given focal length, 1/f = 1/f1 + 1/f2 - d/(f1 f2)."""
    if not _has("optiland"):
        return                                        # SKIP
    from ankusdrive.analysis import optics_design as od
    thin = {"thickness": 1e-3, "material": 1.5}       # plano-convex, f = R/(n - 1) = 100
    system = {"surfaces": [dict(thin, radius=50.0, stop=True), {"thickness": 20.0}, dict(thin, radius=50.0),
                           {"thickness": 40.0}], "epd": 5.0}
    r = od.optimize(system, [{"type": "thickness", "surface": 2}], [{"operand": "f2", "target": 80.0}])
    assert r["ok"] and abs(r["surfaces"][1]["thickness"] - 75.0) < 0.01, r
    assert abs(od.analyze({**system, "surfaces": r["surfaces"]})["efl_mm"] - 80.0) < 1e-3
    far = od.optimize(system, [{"type": "thickness", "surface": 2}], [{"operand": "f2", "target": -50.0}])
    assert far["ok"] is False and "f2" in far["reason"], far


def test_optiland_limits_and_typos():
    """Radius limits hold; an unreachable spot, a misspelt key and a wavelength in nm get no answer."""
    if not _has("optiland"):
        return                                        # SKIP
    from ankusdrive.analysis import optics_design as od
    lens = [{"radius": 60.0, "thickness": 4.0, "material": 1.5, "stop": True}, {"radius": -60.0}]
    f75, free = [{"operand": "f2", "target": 75.0}], {"type": "radius", "surface": 2}
    # f = 75 mm needs R2 = -97.8
    for limits, r2, ok in (({"min": -200, "max": -20}, -97.7778, True), ({"min": -70}, -70, False),
                           ({"max": -120}, -120, False)):
        r = od.optimize({"surfaces": lens}, [{**free, **limits}], f75)
        assert r["ok"] is ok and abs(r["surfaces"][1]["radius"] / r2 - 1) < 1e-4, (limits, r)
    r = od.optimize({"surfaces": lens}, [{"type": "thickness", "surface": 1, "max": 5}],
                    [{"operand": "rms_spot_size", "target": 1e-6}])
    assert r["ok"] is False and "rms_spot_size" in r["reason"], r
    for variables, targets in (([{**free, "maximum": -20}], f75), ([{**free, "min": -20, "max": 20}], f75),
                               ([free], [{"operand": "f2"}])):
        try:
            od.optimize({"surfaces": lens}, variables, targets)
        except ValueError:
            continue
        raise AssertionError(f"accepted {variables} {targets}")
    for call in (lambda: od.glass_index("N-BK7", 550.0), lambda: od.analyze(
            {"surfaces": [dict(lens[0], material="N-BK7"), lens[1]], "wavelengths_um": [587.6]})):
        try:
            call()
        except ValueError as e:
            assert "micrometres" in str(e)
        else:
            raise AssertionError("a wavelength in nm was answered")


# --- non-sequential STL solid trace (KrakenOS, subprocess-isolated, GPL-3.0) ---

def test_kraken_runner_subprocess_clean():
    """The GPL engine answers a ping over the subprocess + sentinel-JSON contract,
    and this test process never imports KrakenOS."""
    if not _has("KrakenOS"):
        return                                        # SKIP: optics_gpl extra absent
    import json as _json
    import subprocess
    runner = str(Path(__file__).resolve().parent.parent
                 / "ankusdrive" / "optics_gpl_runner.py")
    proc = subprocess.run([sys.executable, runner],
                          input=_json.dumps({"problem": "ping"}),
                          capture_output=True, text=True, timeout=60)
    body = proc.stdout.partition("@@JSON@@")[2].partition("@@END@@")[0]
    res = _json.loads(body)
    assert res.get("ok") and res.get("engine") == "KrakenOS", res
    assert "KrakenOS" not in sys.modules                # parent stayed clean


def test_kraken_runs_without_pkg_resources():
    """KrakenOS imports pkg_resources, which setuptools 81+ dropped; the fix for
    CVE-2026-59890 is newer still, so the runner stands in for it (#594). The child
    hides any real pkg_resources, so this holds whichever setuptools is installed."""
    if not _has("KrakenOS"):
        return                                        # SKIP: optics_gpl extra absent
    import json as _json
    import subprocess
    runner = str(Path(__file__).resolve().parent.parent
                 / "ankusdrive" / "optics_gpl_runner.py")
    hide = ("import sys, runpy\n"
            "class _Hide:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name == 'pkg_resources' or name.startswith('pkg_resources.'):\n"
            "            raise ModuleNotFoundError(name)\n"
            "sys.meta_path.insert(0, _Hide())\n"
            "sys.argv = [sys.argv[1]]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n")
    proc = subprocess.run([sys.executable, "-c", hide, runner],
                          input=_json.dumps({"problem": "ping"}),
                          capture_output=True, text=True, timeout=60)
    body = proc.stdout.partition("@@JSON@@")[2].partition("@@END@@")[0]
    res = _json.loads(body)
    assert res.get("ok") and res.get("engine") == "KrakenOS", (res, proc.stderr[-500:])


def test_optics_gpl_extra_does_not_hold_setuptools_back():
    """`setuptools<81` in the extra kept every install on a setuptools with
    CVE-2026-59890 (#594)."""
    import re
    text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    extra = re.search(r"^optics_gpl = \[(.*?)^\]", text, re.S | re.M)  # no tomllib on 3.10
    assert extra, "optics_gpl extra not found in pyproject.toml"
    assert "setuptools" not in extra.group(1).lower(), extra.group(0)


def test_kraken_prism_tir_gate():
    """A +Z bundle through a 45° BK7 prism STL totally-internally-reflects and exits
    +Y — a 90° corner turn — traced non-sequentially through real mesh geometry."""
    if not _has("KrakenOS"):
        return                                        # SKIP
    import json as _json
    import subprocess
    import tempfile
    stl = tempfile.NamedTemporaryFile(suffix=".stl", delete=False)
    stl.close()
    _write_prism_stl(stl.name)
    problem = {
        "problem": "solid_trace", "stl_path": stl.name, "glass": "BK7",
        "wavelength_um": 0.55, "solid": {"diameter": 40, "thickness": 30, "axis_move": 1},
        "rays": [{"origin": [dx, 7.0 + dy, -2.0], "dir": [0, 0, 1.0]}
                 for dx in (-4, 0, 4) for dy in (-3, 0, 3)]}
    runner = str(Path(__file__).resolve().parent.parent
                 / "ankusdrive" / "optics_gpl_runner.py")
    proc = subprocess.run([sys.executable, runner], input=_json.dumps(problem),
                          capture_output=True, text=True, timeout=120)
    body = proc.stdout.partition("@@JSON@@")[2].partition("@@END@@")[0]
    os.unlink(stl.name)
    res = _json.loads(body)
    assert res.get("ok"), res
    assert res["n_valid"] == res["n_launched"] == 9, res
    assert abs(res["mean_turn_deg"] - 90.0) < 0.5, res  # TIR corner-turn oracle


def test_slab_and_source_refuse_the_impossible():
    optics.check_slab(1.0, 1.49, 0.0)
    optics.check_slab(1.0, 4.0, 1.0)
    optics.sample_source({"kind": "collimated", "angle_deg": 89.0}, 4)
    for fn, word in ((lambda: optics.check_slab(1.0, 0.5, 0.0, "n_refractive"), "n_refractive"),
                     (lambda: optics.check_slab(1.0, 6.0, 0.0), "n2"), (lambda: optics.check_slab(1.0, 1.5, 5.0), "fraction"),
                     (lambda: optics.sample_source({"kind": "collimated", "angle_deg": 100.0}, 4), "90"),
                     (lambda: optics.sample_source({"kind": "lambertian", "max_angle_deg": 120.0}, 4), "90")):
        try:
            fn()
        except ValueError as e:
            assert word in str(e), (word, str(e))
        else:
            raise AssertionError(f"{word} was let through")


def test_lens_doubts():
    from ankusdrive.analysis import optics_design as od
    glass, index = [{"material": "N-BK7", "thickness": 4.0}, {}], [{"material": 1.5168, "thickness": 4.0}, {}]
    white = [0.4861, 0.5876, 0.6563]

    def doubts(surfaces, wls=white, fno=5.0, spot=True, epd=10.0):
        paraxial = types.SimpleNamespace(FNO=lambda: fno, EPD=lambda: epd)
        return od._doubts({"surfaces": surfaces}, wls, types.SimpleNamespace(paraxial=paraxial), spot)

    assert doubts(glass) == doubts(index, white[:1], 0.6) == doubts(index, spot=False) == []
    assert "dispersion" in doubts(index)[0] and "f/0.5" in doubts(glass, fno=-0.33)[0]
    # a 50 um microlens and a spectacle lens of 30 m hold; the same lens typed in metres does not
    assert doubts(glass, fno=4.0, epd=0.05) == doubts(glass, fno=7570.0, epd=4.0) == doubts(glass, epd=4e4) == []
    assert "diffraction" in doubts(glass, epd=0.005)[0] and "over 100 m" in doubts(glass, epd=1e6)[0]
    mirror = {"material": "mirror", "thickness": -20.0}
    back = {"material": "N-BK7", "thickness": -4.0}
    assert doubts([mirror, back, {}]) == [] and "faces cross" in doubts([back, {}])[0] and "faces cross" in doubts([mirror, *glass])[0]


# --- runner (mirrors tests/test_cfd.py) ---------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    if not _has_rayoptics():
        print("  (rayoptics absent — oracle tests run, the rayoptics gate SKIPs)")
    tests = _discover()
    failures = []
    t_suite = time.time()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, e, traceback.format_exc()))
            print(f"  FAIL {name:48s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:48s} ({time.time() - t0:.2f}s)")

    print()
    total = time.time() - t_suite
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, _, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(tests)}/{len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
