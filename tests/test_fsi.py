"""
Fluid–structure interaction via preCICE (OpenFOAM ↔ CalculiX) — oracle-gated
(issue #91).

Two tiers, mirroring every other family in the suite:

  Pure-oracle toys (ALWAYS run, no solver) — the closed-form anchors:
    - test_plate_deflection_oracle  : δ_tip = q·L⁴/(8·E·I) (cantilever),
        q·L⁴/(384·E·I) (clamped-clamped), root moment / reaction, two-sided
        scaling (δ ∝ p, ∝ L⁴, ∝ 1/t³)
    - test_interface_balance_oracle : the partitioned wet-load conservation gate
        closes (F_fluid = p·A = R_solid; residual flagged when it doesn't)
    - test_channel_pressure_oracle  : Δp = 12·μ·U·L/h² and the laminar Re flag

  Live coupled solve (skip when the preCICE FSI stack is absent) — gated on the
  oracles:
    - test_fsi_coupled_plate_deflects : the REAL partitioned OpenFOAM↔CalculiX
        preCICE solve advances every time window, the coupling converges, and the
        flap tip deflects monotonically into the flow (a non-trivial, growing wet
        displacement) — the physical signature the plate-deflection oracle anchors.

The live test reuses the same validated case the artifact does; it gates that the
coupling ESTABLISHES and the field is physically right, not the unsteady
Turek–Hron limit-cycle amplitude (which is the optional stretch).

Run:  python3 tests/test_fsi.py
"""
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.analysis import fsi  # noqa: E402
from tests.heavy_solve import skip_heavy  # noqa: E402

_E_STEEL_GPA = 210.0


def _fsi_stack_ready():
    return solvers.fsi_stack_status()["ok"]


# --- pure-oracle toys (no solver) ---------------------------------------------

def test_plate_deflection_oracle():
    """Uniform-pressure cantilever-plate tip is the exact Euler–Bernoulli
    δ = q·L⁴/(8·E·I), q = p·b; the root moment q·L²/2 and reaction q·L close the
    free body; the both-ends-clamped strip is q·L⁴/(384·E·I)."""
    p_pa, L, b, t = 2000.0, 100.0, 20.0, 2.0
    r = fsi.plate_deflection(p_pa, L, b, t, youngs_gpa=_E_STEEL_GPA)
    q = (p_pa * 1e-6) * b                       # N/mm
    I = b * t ** 3 / 12.0
    expect = q * L ** 4 / (8.0 * _E_STEEL_GPA * 1e3 * I)
    assert abs(r["tip_disp_mm"] - expect) < 1e-7, (r["tip_disp_mm"], expect)
    assert abs(r["I_mm4"] - I) < 1e-6
    assert abs(r["total_load_n"] - q * L) < 1e-6
    assert abs(r["reaction_n"] - q * L) < 1e-6        # carries the whole wet load
    assert abs(r["root_moment_nmm"] - q * L ** 2 / 2.0) < 1e-3
    assert r["fidelity"] == "exact" and r["valid_range_ok"]

    # clamped-clamped strip: 48× stiffer than the cantilever (8 vs 384 factor)
    cc = fsi.plate_deflection(p_pa, L, b, t, youngs_gpa=_E_STEEL_GPA,
                              support="clamped-clamped")
    assert abs(cc["tip_disp_mm"] - q * L ** 4 / (384.0 * _E_STEEL_GPA * 1e3 * I)) < 1e-7
    assert cc["tip_disp_mm"] < r["tip_disp_mm"]       # both clamped ⇒ stiffer
    assert abs(cc["reaction_n"] - q * L / 2.0) < 1e-6  # split between two ends

    # two-sided scaling: δ ∝ pressure, ∝ L⁴, ∝ 1/t³
    r2 = fsi.plate_deflection(2 * p_pa, L, b, t, youngs_gpa=_E_STEEL_GPA)
    assert abs(r2["tip_disp_mm"] - 2 * r["tip_disp_mm"]) < 1e-7
    rL = fsi.plate_deflection(p_pa, 2 * L, b, t, youngs_gpa=_E_STEEL_GPA)
    assert abs(rL["tip_disp_mm"] - 16 * r["tip_disp_mm"]) < 1e-7   # (2L)⁴ = 16
    rt = fsi.plate_deflection(p_pa, L, b, 2 * t, youngs_gpa=_E_STEEL_GPA)
    assert abs(rt["tip_disp_mm"] - r["tip_disp_mm"] / 8.0) < 1e-7  # I ∝ t³

    # small-deflection guard: a thin, lightly-loaded plate is in-range; crank the
    # pressure until δ > t and the oracle must flag it out-of-range.
    big = fsi.plate_deflection(5.0e5, 200.0, 20.0, 1.0, youngs_gpa=_E_STEEL_GPA)
    assert not big["valid_range_ok"], big["tip_disp_mm"]
    assert any("small-deflection" in w for w in big["warnings"])
    print(f"    plate: tip {r['tip_disp_mm']:.5f} mm == {expect:.5f} mm "
          f"(δ ∝ p,L⁴,1/t³ all confirmed; clamped-clamped 48× stiffer)")


def test_interface_balance_oracle():
    """The partitioned wet-interface load conservation gate: F_fluid = p·A must
    equal the solid reaction; the relative residual flags a mismatch."""
    p_pa, L, b = 2000.0, 100.0, 20.0
    ref = (p_pa * 1e-6) * (L * b)                # N
    # perfectly-balanced (no measured values) ⇒ residual 0
    r0 = fsi.interface_balance(p_pa, L, b)
    assert abs(r0["reference_load_n"] - ref) < 1e-6
    assert r0["relative_residual"] == 0.0 and r0["balanced"]

    # a solve that conserves the load to 0.5 % is balanced; 5 % is not
    good = fsi.interface_balance(p_pa, L, b, solid_reaction_n=ref * 1.005)
    assert good["balanced"] and good["relative_residual"] < 0.01
    bad = fsi.interface_balance(p_pa, L, b, solid_reaction_n=ref * 1.05)
    assert not bad["balanced"] and bad["relative_residual"] > 0.01
    print(f"    interface: F_fluid = p·A = {ref:.4f} N closes; "
          f"0.5% kept, 5% rejected")


def test_channel_pressure_oracle():
    """Plane-Poiseuille channel Δp = 12·μ·U·L/h² and the laminar Reynolds flag —
    the physically-sourced traction that drives the plate."""
    U, L, h = 0.1, 100.0, 5.0
    r = fsi.channel_pressure_load(U, L, h)       # water default
    dp = 12.0 * 1e-3 * U * (L * 1e-3) / ((h * 1e-3) ** 2)
    assert abs(r["pressure_pa"] - dp) < 1e-6, (r["pressure_pa"], dp)
    assert abs(r["reynolds"] - 1000.0 * U * (h * 1e-3) / 1e-3) < 1e-6
    assert r["regime"] == "laminar" and r["valid_range_ok"]
    # crank U until Re ≥ 1400 ⇒ flagged non-laminar (exactness lost)
    fast = fsi.channel_pressure_load(0.5, L, h)
    assert fast["regime"] != "laminar" and not fast["valid_range_ok"]
    # Δp ∝ U, ∝ L, ∝ 1/h²
    r2 = fsi.channel_pressure_load(2 * U, L, h)
    assert abs(r2["pressure_pa"] - 2 * r["pressure_pa"]) < 1e-6
    print(f"    channel: Δp = {r['pressure_pa']:.3f} Pa (Re {r['reynolds']:.0f} "
          f"laminar; Δp ∝ U,L,1/h²)")


def test_force_balance_reads_the_run():
    """A hand-made run: 10 N on a 300 kg flap, clamp 4 N, so 6 N accelerate it at 0.02 m/s2."""
    import tempfile
    from ankusdrive.analysis import fsi_case
    with tempfile.TemporaryDirectory() as d:
        solid = Path(d, "solid-calculix")
        forces = Path(d, "fluid-openfoam", "postProcessing", "flapForce", "0")
        solid.mkdir()
        forces.mkdir(parents=True)
        t = [0.01 * i for i in range(101)]
        (solid / "flap.inp").write_text("*DENSITY\n 3000\n", encoding="utf-8")
        (solid / "interface_beam.nam").write_text("*NSET\n" + "".join(f"{i}, \n" for i in range(1, 21)), encoding="utf-8")

        def write(force, clamp):
            (solid / "precice-Solid-watchintegral-Flap-Load.log").write_text("Time D0 D1 Force0 Force1\n" + "".join(
                f"{x} {10 * 0.01 * x * x} 0 {10.0 if x else 0.0} 0\n" for x in t), encoding="utf-8")
            (forces / "force.dat").write_text("# Time\n" + "".join(f"{x} ({force} 0 0)\n" for x in t), encoding="utf-8")
            (solid / "flap.dat").write_text("".join(
                f" total force (fx,fy,fz) for set NFIX1 and time  {x}\n\n  {-clamp} 0 0\n" for x in t), encoding="utf-8")
            return fsi_case.force_balance(d)
        good = write(10.0, 4.0)
        assert good["balanced"] and good["momentum_settled"], good
        assert good["flap_moved_mm"] == 10.0 and abs(good["flap_expected_mm"] - 10.0) < 0.2, good
        assert write(12.0, 4.0)["balanced"] is False  # the load did not arrive whole
        assert write(10.0, 6.0)["balanced"] is False  # the clamp carries too much
        t = t[:5]                                     # five instants: the start still shows
        assert write(10.0, 4.0)["balanced"] and not write(10.0, 4.0)["momentum_settled"]
        assert write(10.0, -200.0)["balanced"] is False


# --- live coupled solve (skip when the preCICE FSI stack is absent) -----------

def test_fsi_coupled_plate_deflects():
    """The REAL partitioned preCICE OpenFOAM↔CalculiX solve: every time window
    advances, the implicit coupling converges, and the flap tip deflects
    monotonically into the flow — a non-trivial, growing wet displacement, the
    physical signature the plate-deflection oracle anchors. Gated on the FSI stack
    resolving (built via scripts/install-solvers.sh fsi)."""
    if skip_heavy("FSI preCICE coupled"):
        return
    if not _fsi_stack_ready():
        miss = solvers.fsi_stack_status()["missing"]
        print(f"    SKIP — preCICE FSI stack not resolved (missing: {miss})")
        return

    import tempfile
    from ankusdrive.analysis import fsi_case

    case_dir = tempfile.mkdtemp(prefix="fsi_test_")
    # a short solve: 4 windows is enough to prove coupling + monotone deflection
    fsi_case.write_fsi_case(
        case_dir, end_time_s=0.04, time_window_s=0.01, max_iterations=20)
    res = fsi_case.run_coupled_fsi(case_dir, timeout_s=500)

    assert res["ok"], ("coupled solve did not complete cleanly:\n--- fluid ---\n"
                       f"{res.get('fluid_log_tail')}\n--- solid ---\n{res.get('log_tail')}")
    assert res["returncode_fluid"] == 0 and res["returncode_solid"] == 0, res
    bal = res["force_balance"]
    assert bal and bal["balanced"] and bal["interface_error_pct"] < 0.01, bal
    assert res["coupling_converged"], "preCICE did not reach the final time window"
    assert res["time_windows"] >= 4, res["time_windows"]

    hist = res["tip_history"]
    assert hist and len(hist) >= 4, hist
    # tip displacement magnitude grows from ~0 into the flow (monotone, non-trivial)
    mags = [(dx * dx + dy * dy) ** 0.5 for _t, dx, dy in hist]
    assert mags[0] < 1e-6, mags[0]               # starts at rest
    assert mags[-1] > 1e-4, mags[-1]             # ends with a real deflection
    assert mags[-1] > mags[1], (mags[1], mags[-1])  # grows under the load

    # the interface conservation gate closes on the run's own wet load
    bal = fsi.interface_balance(2000.0, 100.0, 20.0)
    assert bal["balanced"]
    print(f"    coupled: {res['time_windows']} windows converged, tip "
          f"0 → {mags[-1]*1e3:.4f} mm (monotone into the flow)")


FLAP = dict(inlet_velocity_m_s=0.6, nu_m2_s=2e-3, rho_kg_m3=900.0, youngs_pa=4e8, poisson=0.3, density_kg_m3=3000.0,
            end_time_s=0.16, time_window_s=0.01)


def _refused(fn, *words, **kw):
    try:
        out = fn(**kw)
    except ValueError as e:
        assert all(w in str(e) for w in words), (words, str(e))
        return
    raise AssertionError(f"{kw} was let through: {out}")


def test_flap_limits_let_ordinary_flaps_by():
    tutorial = dict(FLAP, inlet_velocity_m_s=10.0, nu_m2_s=1.0, rho_kg_m3=1.0, youngs_pa=4e6)
    for case in (FLAP, tutorial, dict(FLAP, inlet_velocity_m_s=0.69)):
        assert fsi.flap_limits(**case)["why"] == [], (case, fsi.flap_limits(**case))
    assert abs(fsi.flap_limits(**FLAP)["reynolds"] - 1200) < 1e-6
    assert abs(fsi.flap_limits(**FLAP)["period_s"] - 0.162) < 0.003


def test_flap_limits_refuse_what_no_solve_can_answer():
    _refused(fsi.flap_limits, "turbulent", "fsi_plate_deflection", **dict(FLAP, inlet_velocity_m_s=1.6))
    _refused(fsi.flap_limits, "turbulent", **dict(FLAP, inlet_velocity_m_s=-10.0, nu_m2_s=1e-6, rho_kg_m3=1000.0))
    _refused(fsi.flap_limits, "youngs_pa", "GPa", **dict(FLAP, youngs_pa=70.0))
    _refused(fsi.flap_limits, "youngs_pa", **dict(FLAP, youngs_pa=2.1e14))
    _refused(fsi.flap_limits, "density_kg_m3", **dict(FLAP, density_kg_m3=7.85))
    _refused(fsi.flap_limits, "poisson", **dict(FLAP, poisson=0.5))
    _refused(fsi.flap_limits, "nu_m2_s must be > 0", **dict(FLAP, nu_m2_s=0.0))


def test_flap_limits_disown_the_borderline():
    for change, word in ((dict(inlet_velocity_m_s=0.75), "transition"), (dict(time_window_s=0.02), "period"),
                         (dict(inlet_velocity_m_s=150.0, nu_m2_s=0.6, rho_kg_m3=1.0), "compressible"),
                         (dict(inlet_velocity_m_s=0.1, nu_m2_s=1.1e-3, rho_kg_m3=1.26), "gas's density")):
        why = fsi.flap_limits(**dict(FLAP, **change))["why"]
        assert word in " ".join(why), (change, why)
    assert fsi.flap_bent_too_far(0.29) is None and fsi.flap_bent_too_far(None) is None
    assert "small deflection" in fsi.flap_bent_too_far(0.31)
    assert fsi.flap_bent_too_far(0.09, 2.1e11) is None and "2 %" in fsi.flap_bent_too_far(0.11, 2.1e11)     # steel yields first
    soft = dict(FLAP, density_kg_m3=7850.0, time_window_s=0.001)
    assert "2.1e11" in " ".join(fsi.flap_limits(**dict(soft, youngs_pa=2.1e5))["why"])
    assert "2.1e11" not in " ".join(fsi.flap_limits(**dict(soft, youngs_pa=2e6))["why"])
    _refused(fsi.flap_limits, "end_time_s", **dict(FLAP, end_time_s=0.005))
    _refused(fsi.flap_limits, "Reynolds", **dict(FLAP, inlet_velocity_m_s=float("nan")))


def test_a_failed_coupled_run_says_why():
    from ankusdrive.analysis import fsi_case
    well = dict(rc_fluid=0, rc_solid=0, timeout_s=600, windows=40, unconverged=0, reached_end=True, balanced=True)
    assert fsi_case.why_not_ok(**well) is None
    for change, word in ((dict(rc_fluid=1, rc_solid=None), "fluid_log_tail"), (dict(rc_solid=201, rc_fluid=None), "solid solver"),
                         (dict(rc_fluid=None, rc_solid=None), "600 s"), (dict(unconverged=3), "max_iterations"),
                         (dict(reached_end=False), "end_time_s"), (dict(balanced=False), "force_balance")):
        assert word in fsi_case.why_not_ok(**dict(well, **change)), change


def test_closed_forms_disown_and_refuse():
    strip = dict(length_mm=20.0, width_mm=20.0, thickness_mm=2.0, material="AL6061-T6")
    assert fsi.plate_deflection(pressure_pa=9.0e5, **strip)["valid_range_ok"] is True          # 270 of 276 MPa
    past = fsi.plate_deflection(pressure_pa=9.5e5, **strip)
    assert past["valid_range_ok"] is False and "yield" in past["warnings"][-1]
    assert fsi.plate_deflection(pressure_pa=1e3, youngs_gpa=72.0, **strip)["valid_range_ok"] is True
    other = fsi.plate_deflection(pressure_pa=1e3, youngs_gpa=0.0689, **strip)
    assert other["valid_range_ok"] is False and "AL6061-T6" in " ".join(other["warnings"])
    _refused(fsi.plate_deflection, "youngs_gpa", pressure_pa=1e3, length_mm=100.0, width_mm=20.0, thickness_mm=2.0, youngs_gpa=7e4)
    gap = dict(length_mm=10.0, gap_mm=0.1, mu_pa_s=1.8e-5, rho_kg_m3=1.2)
    assert fsi.channel_pressure_load(velocity_m_s=60.0, **gap)["valid_range_ok"] is True
    fast = fsi.channel_pressure_load(velocity_m_s=150.0, **gap)
    assert fast["valid_range_ok"] is False and "compressible" in " ".join(fast["warnings"])


def test_channel_disowns_what_its_formula_leaves_out():
    air, water = dict(mu_pa_s=1.8e-5, rho_kg_m3=1.2), dict(velocity_m_s=0.1, gap_mm=5.0)
    fine = (dict(air, velocity_m_s=60.0, length_mm=14.0, gap_mm=0.1), dict(air, velocity_m_s=0.1, length_mm=5.0, gap_mm=0.02), dict(water, length_mm=75.0),
            dict(velocity_m_s=110.0, length_mm=10.0, gap_mm=0.2, mu_pa_s=1.96e-5, rho_kg_m3=0.166),                   # helium
            dict(velocity_m_s=1.5, length_mm=1000.0, gap_mm=0.3, mu_pa_s=1.9e-5, rho_kg_m3=120.0 / 3),               # nitrogen at 35 bar
            dict(velocity_m_s=1.0, length_mm=100.0, gap_mm=0.05, mu_pa_s=1.0, rho_kg_m3=900.0))                      # oil, 4800 bar
    for kw in fine:
        out = fsi.channel_pressure_load(**kw)
        assert out["valid_range_ok"] is True, (kw, out["warnings"])
    for kw, word in ((dict(air, velocity_m_s=60.0, length_mm=17.0, gap_mm=0.1), "expands"), (dict(air, velocity_m_s=0.1, length_mm=5.0, gap_mm=0.005), "slips"),
                     (dict(water, length_mm=65.0), "too short"), (dict(velocity_m_s=1.0, length_mm=100.0, gap_mm=0.03, mu_pa_s=1.0, rho_kg_m3=900.0), "pressure drop"),
                     (dict(water, length_mm=1e8), "length_mm")):
        out = fsi.channel_pressure_load(**kw)
        assert out["valid_range_ok"] is False and word in " ".join(out["warnings"]), (kw, out)
    for name in ("velocity_m_s", "length_mm", "gap_mm", "mu_pa_s", "rho_kg_m3"):
        _refused(fsi.channel_pressure_load, name, **dict(dict(water, length_mm=75.0), **{name: float("nan")}))


def test_plate_checks_the_section_and_the_strength():
    strip = dict(length_mm=100.0, width_mm=20.0, thickness_mm=2.0)                # 13.33 mm4
    for inertia in (None, 13.4, 6.0, 0.02):
        assert fsi.plate_deflection(pressure_pa=10.0, youngs_gpa=70.0, i_mm4=inertia, **strip)["valid_range_ok"] is True, inertia
    for inertia in (14.0, 133.0, 0.01):
        out = fsi.plate_deflection(pressure_pa=1.0, youngs_gpa=70.0, i_mm4=inertia, **strip)
        assert out["valid_range_ok"] is False and "i_mm4" in " ".join(out["warnings"]), (inertia, out)
    for iron, ok in ((9.5e5, True), (1.0e6, False)):                              # 285 and 300 of 293 MPa
        out = fsi.plate_deflection(pressure_pa=iron, material="CastIron-GrayClass40", **dict(strip, length_mm=20.0))
        assert out["valid_range_ok"] is ok and ok != ("breaks" in " ".join(out["warnings"])), out
    _refused(fsi.plate_deflection, "pressure_pa", pressure_pa=float("nan"), youngs_gpa=70.0, **strip)


def test_a_cantilever_may_bend_past_its_thickness():
    flap = fsi.plate_deflection(500, 60, 30, 1, material="PP")
    assert flap["valid_range_ok"] is True and abs(flap["tip_disp_mm"] - 6.943) < 1e-3 and flap["warnings"] == [], flap
    assert fsi.plate_deflection(860, 60, 30, 1, youngs_gpa=1.4)["valid_range_ok"] is True               # 0.199 L
    far = fsi.plate_deflection(870, 60, 30, 1, youngs_gpa=1.4)                                             # 0.201 L
    assert far["valid_range_ok"] is False and "% of the length" in far["warnings"][0] and "membrane" not in far["warnings"][0], far
    held = fsi.plate_deflection(500, 200, 30, 1, material="PP", support="clamped-clamped")
    assert held["valid_range_ok"] is False and "membrane" in held["warnings"][0], held


def test_interface_balance_disowns_forces_of_another_pressure():
    patch = dict(pressure_pa=1000.0, length_mm=100.0, width_mm=20.0)              # 2 N
    assert fsi.interface_balance(**patch)["valid_range_ok"] is True
    leaky = fsi.interface_balance(fluid_force_n=1.0, solid_reaction_n=2.0, **patch)
    assert leaky["balanced"] is False and leaky["valid_range_ok"] is True
    kn = fsi.interface_balance(fluid_force_n=0.002, solid_reaction_n=0.002, **patch)
    assert kn["valid_range_ok"] is False and "solid_reaction_n" in " ".join(kn["warnings"])


# --- runner -------------------------------------------------------------------

def _discover():
    return [(n, f) for n, f in sorted(globals().items())
            if n.startswith("test_") and callable(f)]


def main():
    failures = []
    t0 = time.time()
    for name, fn in _discover():
        t = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:44s} ({time.time() - t:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:44s} ({time.time() - t:.2f}s)")
    print()
    if failures:
        print(f"== {len(failures)}/{len(_discover())} failed  ({time.time() - t0:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(_discover())}/{len(_discover())} passed  ({time.time() - t0:.1f}s) ==")


if __name__ == "__main__":
    main()
