"""Injection-molding VOF fill solve (issue #105) — case-structure gate (no solver)
plus the solver-backed fill / short-shot gate (skips when OpenFOAM is absent).

The no-solver half checks the interFoam case text is well-formed and the field
parsers + the moldability gate behave on synthetic fields. The solver-backed half
builds two real 2-D plaque cavities and runs blockMesh+interFoam: a fillable one
(the melt front reaches the far end, gate passes) and a deliberately too-long /
too-viscous / too-short-time one (the front stalls, gate flags a short shot).
"""
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.analysis import materials  # noqa: E402
from ankusdrive.analysis import molding_fill as mf  # noqa: E402


# --- case structure (no solver) ----------------------------------------------

def test_case_files_present_and_named():
    files = mf.cavity_case_files(length_m=0.05, height_m=0.002, depth_m=0.001,
                                 nx=40, ny=6, inject_velocity_m_s=0.5,
                                 end_time_s=0.2)
    for rel in ("system/blockMeshDict", "system/controlDict", "system/fvSchemes",
                "system/fvSolution", "constant/transportProperties",
                "constant/turbulenceProperties", "constant/g",
                "0/alpha.melt", "0/U", "0/p_rgh"):
        assert rel in files, rel
    assert "application     interFoam" in files["system/controlDict"]
    # phases declared, melt phase named, the gate/vent/wall patches present
    assert "phases (melt air)" in files["constant/transportProperties"]
    bm = files["system/blockMeshDict"]
    for patch in ("inlet", "vent", "walls", "frontAndBack"):
        assert patch in bm, patch
    # alpha starts empty (air); inlet injects melt
    assert "internalField   uniform 0" in files["0/alpha.melt"]
    assert "fixedValue; value uniform 1" in files["0/alpha.melt"]


def test_carreau_switches_viscosity_model():
    newt = mf.cavity_case_files()["constant/transportProperties"]
    assert "Newtonian" in newt and "BirdCarreau" not in newt
    car = mf.cavity_case_files(
        carreau={"nu0": 2e-3, "nuInf": 1e-5, "k": 0.5, "n": 0.4}
    )["constant/transportProperties"]
    assert "BirdCarreau" in car and "BirdCarreauCoeffs" in car


def test_blockmeshdict_rejects_bad_geometry():
    for bad in (
        dict(length_m=-1, height_m=0.002, depth_m=0.001, gate_height_m=0.001,
             vent_height_m=0.001, nx=10, ny=4),
        dict(length_m=0.05, height_m=0.002, depth_m=0.001, gate_height_m=0.003,
             vent_height_m=0.001, nx=10, ny=4),     # gate >= height
        dict(length_m=0.05, height_m=0.002, depth_m=0.001, gate_height_m=0.001,
             vent_height_m=0.001, nx=2, ny=4),       # nx too small
    ):
        try:
            mf.cavity_blockmeshdict(**bad)
            assert False, f"expected ValueError for {bad}"
        except ValueError:
            pass


def test_parse_fill_returns_none_without_field():
    d = tempfile.mkdtemp(prefix="mf_empty_")
    mf.write_cavity_case(d, length_m=0.05, height_m=0.002, depth_m=0.001,
                         nx=20, ny=4)
    assert mf.parse_fill(d, nx=20, ny=4, length_m=0.05) is None   # only 0/ exists


def test_a_fill_without_its_columns_tells_no_place():
    """Half full from the gate, 80 x 24 cells. Folded by 60 columns the front stood at the far end."""
    d = tempfile.mkdtemp(prefix="mf_cols_")
    _write_scalar_field(os.path.join(d, "0.2", "alpha.poly"), "alpha.poly", [float(k % 80 < 40) for k in range(80 * 24)])
    at = lambda nx: mf.parse_fill(d, nx=nx, ny=24, length_m=0.02)  # noqa: E731
    assert at(80)["front_x_frac"] == 0.5 and at(60)["front_x_frac"] == 1.0
    got = at(None)
    assert got["filled_fraction"] == 0.5 and not [k for k in got if "x_frac" in k or "alpha" in k], got
    gate = mf.fill_gate(got)
    assert gate["pass"] is False and gate["front_x_frac"] is None and "%" in gate["warnings"][0], gate
    assert "x≈" not in gate["warnings"][0] and "x≈1%" in mf.fill_gate(at(80) | {"last_to_fill_x_frac": 0.01})["warnings"][0]
    assert mf.solved_fill_time(d, nx=None, ny=24, length_m=0.02, fraction=0.5) == 0.2


def test_fill_gate_short_shot_and_full():
    # synthetic parse_fill dicts straight into the gate
    full = {"filled_fraction": 0.995, "last_to_fill_x_frac": 0.99,
            "front_x_frac": 1.0, "max_pressure_pa": 4.0e7}
    g = mf.fill_gate(full, expected_fill_time_s=0.1)
    assert g["pass"] is True and g["short_shot"] is False
    assert g["fidelity"] == "solve" and g["band_pct"] == 20.0
    assert g["score"] == 0.995

    short = {"filled_fraction": 0.4, "last_to_fill_x_frac": 0.8,
             "front_x_frac": 0.5, "max_pressure_pa": 3.0e7}
    g2 = mf.fill_gate(short, expected_fill_time_s=0.1)
    assert g2["pass"] is False and g2["short_shot"] is True
    assert any("short shot" in w for w in g2["warnings"])

    over = {"filled_fraction": 0.99, "last_to_fill_x_frac": 0.99,
            "front_x_frac": 1.0, "max_pressure_pa": 3.0e8}   # > 180 MPa
    g3 = mf.fill_gate(over, expected_fill_time_s=0.1)
    assert g3["pass"] is False and g3["pressure_ok"] is False


def test_screen_escalates_to_fill_when_fill_check_runs():
    from ankusdrive.analysis.molding import molding_screen
    cool_only = molding_screen(wall_thickness_mm=2.0, material="ABS")
    assert cool_only["escalate_to"] is None
    with_fill = molding_screen(wall_thickness_mm=2.0, material="ABS",
                               flow_length_mm=200.0)
    assert with_fill["escalate_to"] == "molding_fill_submit"


def test_lubrication_fill():
    """A Newtonian melt under constant pressure fills in 6 eta (L^2 - x0^2)/(h^2 p). A shear-thinning
    one under a ramp: the front equation integrated here step by step with its own quadrature."""
    cw = {"n": 0.25, "Tau": 1e15, "D1": 4.76e10, "D2": 373.15, "A1": 25.7, "A2": 61.06}
    eta = 4.76e10 * math.exp(-25.7 * 120.0 / (61.06 + 120.0))
    got = mf.lubrication_fill(cross_wlf=cw, melt_temp_k=493.15, ramp_time_s=0.0)["fill_time_s"]
    assert abs(got / (6 * eta * (0.02 ** 2 - 0.0008 ** 2) / (1e-6 * 2e6)) - 1) < 0.002, got

    cw["Tau"] = 30800.0

    def rate(tau):                                    # tau = eta0 g / (1 + (eta0 g/Tau)^(1-n)), solved for g
        lo, hi = 0.0, 1e7
        for _ in range(60):
            g = (lo + hi) / 2
            lo, hi = (g, hi) if eta * g / (1 + (eta * g / 30800.0) ** 0.75) < tau else (lo, g)
        return lo
    x, t, dt = 0.0008, 0.0, 0.002
    while x < 0.02:
        wall = 2e6 * min(1.0, (t + dt / 2) / 0.12) * 1e-3 / (2 * x)
        m = 40                                        # mean velocity = 2/h * integral of z g(tau z) dz
        x += dt * 1e-3 / 2 * sum((i + 0.5) / m * rate(wall * (i + 0.5) / m) for i in range(m)) / m
        t += dt
    got = mf.lubrication_fill(cross_wlf=cw, melt_temp_k=493.15)["fill_time_s"]
    assert abs(got / t - 1) < 0.03, (got, t)
    short = mf.lubrication_fill(length_m=0.2, end_time_s=1.0)
    assert short["fill_time_s"] is None and short["filled_fraction"] < 0.5, short
    try:
        mf.lubrication_fill(resin="PC")
    except ValueError as e:
        assert "PS" in str(e)
    else:
        raise AssertionError("a resin without a viscosity was answered with another's")


# --- solver-backed (skips when OpenFOAM is absent) ---------------------------

# The solver-backed fill/pack/cool solves below are CPU-intensive — the
# openInjMoldSim cases run several minutes each (a violent compressible fill at a
# tiny maxDeltaT, then a conduction-limited cool). Like every live external-solver
# solve they are gated behind RUN_HEAVY_SOLVES (see tests/heavy_solve.py): the
# standard per-push suite leaves it unset so these skip even where the solver IS
# installed, while the cheap no-solver half (case generation, field parsers,
# gates, Tait EOS, shrinkage) still runs every push and catches most regressions.
# The dedicated heavy-solves workflow sets the flag to run the real solves.
from tests.heavy_solve import scaled_timeout, skip_heavy  # noqa: E402


def _skip_unless_molding_solve():
    """True (and prints a reason) when the heavy molding solves are gated off."""
    return skip_heavy("openInjMoldSim fill/pack/cool")


def _run_fill(case_dir):
    bashrc = solvers.openfoam_bashrc()
    src = f"source '{bashrc}' >/dev/null 2>&1\n" if bashrc else ""
    # bash_argv routes through the WSL distro on Windows (issue #193)
    return subprocess.run(
        solvers.bash_argv(src + "blockMesh > log.bm 2>&1 && interFoam > log.if 2>&1",
                          case_dir),
        cwd=case_dir, stdin=subprocess.DEVNULL, capture_output=True, text=True)


def test_fillable_cavity_reaches_far_end():
    """A short, thin cavity with enough run time fills: the melt front reaches the
    far end (front_x_frac == 1) and the gate passes (no short shot)."""
    if _skip_unless_molding_solve():
        return
    if not solvers.is_available("openfoam") and solvers.openfoam_bashrc() is None:
        print("    SKIP — OpenFOAM not installed")
        return
    d = tempfile.mkdtemp(prefix="mf_fill_")
    built = mf.write_cavity_case(
        d, length_m=0.05, height_m=0.002, depth_m=0.001, nx=80, ny=8,
        inject_velocity_m_s=0.5, end_time_s=0.4, deltaT_s=2e-5)
    proc = _run_fill(d)
    assert proc.returncode == 0, proc.stderr[-1500:]
    parsed = mf.parse_fill(d, nx=80, ny=8, length_m=0.05)
    assert parsed is not None, "no converged alpha field"
    assert parsed["front_x_frac"] >= 0.95, parsed
    gate = mf.fill_gate(parsed, expected_fill_time_s=built["expected_fill_time_s"])
    assert gate["pass"] is True, (parsed, gate)
    assert gate["short_shot"] is False


def test_short_shot_cavity_stalls():
    """A long, thin, viscous cavity with too little run time short-shots: the melt
    front does NOT reach the far end and the gate flags a short shot."""
    if _skip_unless_molding_solve():
        return
    if not solvers.is_available("openfoam") and solvers.openfoam_bashrc() is None:
        print("    SKIP — OpenFOAM not installed")
        return
    d = tempfile.mkdtemp(prefix="mf_short_")
    built = mf.write_cavity_case(
        d, length_m=0.20, height_m=0.0015, depth_m=0.001, nx=160, ny=6,
        inject_velocity_m_s=0.4, end_time_s=0.12, deltaT_s=2e-5,
        melt_nu_m2_s=5e-3)
    proc = _run_fill(d)
    assert proc.returncode == 0, proc.stderr[-1500:]
    parsed = mf.parse_fill(d, nx=160, ny=6, length_m=0.20)
    assert parsed is not None
    assert parsed["front_x_frac"] < 0.9, parsed     # front did not reach the end
    gate = mf.fill_gate(parsed, expected_fill_time_s=built["expected_fill_time_s"])
    assert gate["pass"] is False and gate["short_shot"] is True, (parsed, gate)


# --- openInjMoldSim (OF7-org) case generation (no solver) --------------------

def test_openinjmoldsim_case_files_structure():
    """The generated OF7-org case has the right files, names openInjMoldSim, and
    bakes in BOTH SHA1 gotchas: NO `#calc`/`#codeStream` anywhere and NO
    `functions{}` functionObject block in controlDict."""
    files = mf.openinjmoldsim_case_files(resin="PS", length_m=0.02, height_m=1e-3,
                                         nx=60, ny=8)
    for rel in ("system/blockMeshDict", "system/controlDict", "system/fvSchemes",
                "system/fvSolution", "system/setFieldsDict",
                "constant/thermophysicalProperties",
                "constant/thermophysicalProperties.poly",
                "constant/thermophysicalProperties.air",
                "constant/solidificationProperties", "constant/turbulenceProperties",
                "constant/g", "0/alpha.poly", "0/U", "0/p", "0/p_rgh", "0/T",
                "0/shrRate"):
        assert rel in files, rel
    assert "application     openInjMoldSim" in files["system/controlDict"]
    # GOTCHA 1: no on-the-fly compiled directives anywhere (SHA1-broken here)
    for rel, text in files.items():
        assert "#calc" not in text, rel
        assert "#codeStream" not in text, rel
    # GOTCHA 2: no functionObject block (probes/libsampling.so aborts the loop)
    assert "functions" not in files["system/controlDict"]
    assert "libsampling" not in files["system/controlDict"]
    # the melt phase is alpha.poly; pressure-driven inlet (uniformFixedValue table)
    assert "phases (poly air)" in files["constant/thermophysicalProperties"]
    assert "uniformValue table" in files["0/p_rgh"]
    assert "fixedValue; value uniform 1" in files["0/alpha.poly"]
    # the two SHA1-prone values are written as LITERALS (no #calc)
    sp = files["constant/solidificationProperties"]
    assert "viscLimEl" in sp and "#calc" not in sp
    # elastic stress OFF by default → viscLimEl ABOVE etaMax (no elSigDev divergence
    # during cooling); elastic=True restores the tutorial's below-etaMax value
    assert "viscLimEl 20000000" in sp                 # etaMax(1e7) * 2
    sp_el = mf.openinjmoldsim_case_files(elastic=True)["constant/solidificationProperties"]
    assert "viscLimEl 5000000" in sp_el               # etaMax(1e7) * 0.5


def test_openinjmoldsim_corpus_drives_cross_wlf_and_tait():
    """The Cross-WLF + 2-domain Tait coefficients come from the #106 corpus: PS and
    HDPE produce DIFFERENT viscosity/PVT cards, and a resin without
    a viscosity on file is refused, not filled with PS's."""
    ps = mf.openinjmoldsim_case_files(resin="PS")["constant/thermophysicalProperties.poly"]
    hd = mf.openinjmoldsim_case_files(resin="HDPE")["constant/thermophysicalProperties.poly"]
    assert ps != hd                                   # corpus actually consulted
    assert "crossWLF" in ps and "polymerPVT" in ps
    # PS corpus n=0.250, HDPE n=0.330 — the cards reflect the corpus
    assert "n          0.25" in ps
    assert "n          0.33" in hd
    for resin in ("not-a-resin-xyz", "PC"):           # another resin's flow curve is not an answer
        try:
            mf.openinjmoldsim_case_files(resin=resin)
        except (ValueError, materials.MaterialNotFound):
            continue
        raise AssertionError(f"{resin} was filled with another resin's viscosity")


def test_openinjmoldsim_blockmesh_patches_and_2d():
    bm = mf.openinjmoldsim_case_files()["system/blockMeshDict"]
    for patch in ("inlet", "outlet", "walls", "frontAndBack"):
        assert patch in bm, patch
    assert "empty" in bm                              # 2-D: ±z faces are empty


# --- packing / cooling helpers (no solver; issue #113) -----------------------

def test_controldict_starts_from_latest_time():
    """The pack stage resumes from the filled state, so the fill controlDict must use
    `startFrom latestTime` (latestTime is 0 initially, so fill still starts at 0)."""
    cd = mf.openinjmoldsim_case_files()["system/controlDict"]
    assert "startFrom       latestTime" in cd


def test_the_outlet_does_not_cool_the_fill():
    """The air leaves through the outlet. Cooled there like at a mould wall, its heat piles up in the
    last cells, past 40 000 K on a 40-cell mesh, and the solve ends in nan."""
    for kw in ({}, {"wall_h_w_m2k": 1250.0}, {"split_walls": True}):
        outlet = mf.openinjmoldsim_case_files(resin="PS", **kw)["0/T"].split("outlet {")[1].split("}")[0]
        assert float(outlet.split("h uniform ")[1].split(";")[0]) <= 1e-6, outlet


def test_close_outlet_cmds_seal_and_do_not_cool():
    """close_outlet emits the BC switches that seal the outlet: p_rgh→fixedFluxPressure,
    U→fixedValue (0 0 0). Cooling it too ends the solve in nan: air is left in the cells there."""
    cmds = mf.close_outlet_cmds("0.22")
    flat = [" ".join(c) for c in cmds]
    assert any("0.22/p_rgh" in c and "fixedFluxPressure" in c for c in flat)
    assert any("0.22/U" in c and "fixedValue" in c for c in flat)
    assert any("0.22/U" in c and "(0 0 0)" in c for c in flat)
    assert not any("0.22/T" in c for c in flat), flat


def test_time_extend_and_plan_and_walls_h():
    te = mf.time_extend_cmds(end_time_s=1.0, write_interval_s=0.05, max_deltaT_s=1e-4)
    entries = {c[3] for c in te}
    assert entries == {"endTime", "writeInterval", "maxDeltaT"}
    plan = mf.pack_phase_plan(0.2, n_phases=2, cool_window_s=1.0)
    assert len(plan) == 2
    assert plan[0][0] < plan[1][0]                    # each phase extends further
    assert plan[-1][0] == 0.2 + 1.0                   # spans the cool window
    wh = mf.set_walls_h_cmd("0.22", 1250.0)
    assert wh[1] == "0.22/T" and "walls.h" in wh[3] and wh[-1] == "1250"
    rd = mf.reset_restart_deltaT_cmd("0.22")
    assert "0.22/uniform/time" in rd and rd[3] == "deltaT"


def test_tait_density_and_densification():
    """The 2-domain Tait EOS gives physical PS densities (~970 melt, denser cold) and a
    positive densification on cooling."""
    tait = mf._resin_cross_wlf_tait("PS")[1]
    rho_hot = mf.tait_density(tait, 493.15, 2.0e6)    # 220 C melt
    rho_cold = mf.tait_density(tait, 423.15, 2.0e6)   # 150 C
    assert 900 < rho_hot < 1050 and rho_cold > rho_hot
    d = mf.tait_densification_pct(tait, T_hot_k=493.15, T_cold_k=423.15, p_pa=2.0e6)
    assert 0.3 < d < 6.0                              # a few % volumetric


def test_pack_gate_sink_drives_pass_and_pvt_faithfulness():
    tait = mf._resin_cross_wlf_tait("PS")[1]
    # well-packed (rho_min close to mean) → pass; faithful densification → no warning
    g = mf.pack_gate({"volumetric_shrinkage_pct": 2.0, "rho_mean_final": 1005.0,
                      "rho_min": 990.0, "T_mean_melt": 423.15, "frozen_fraction": 0.8,
                      "residual_pressure_pa": 2.0e6},
                     tait=tait, fill_T_mean_k=493.15)
    assert g["pass"] is True and g["fidelity"] == "solve"
    assert g["score"] > 0.95 and g["sink_risk"] is False
    assert g["expected_densification_pct"] is not None and g["pvt_faithful"] is True
    # a strongly under-packed region (>8% below mean) → sink risk → FAIL
    g2 = mf.pack_gate({"volumetric_shrinkage_pct": 2.0, "rho_mean_final": 1005.0,
                       "rho_min": 880.0, "T_mean_melt": 423.15,
                       "frozen_fraction": 0.8, "residual_pressure_pa": 2.0e6},
                      tait=tait, fill_T_mean_k=493.15)
    assert g2["pass"] is False and g2["sink_risk"] is True and g2["warnings"]
    # solved densification wildly off the EOS → unfaithful warning (but NOT a fail)
    g3 = mf.pack_gate({"volumetric_shrinkage_pct": 9.0, "rho_mean_final": 1005.0,
                       "rho_min": 990.0, "T_mean_melt": 423.15,
                       "frozen_fraction": 0.8, "residual_pressure_pa": 2.0e6},
                      tait=tait, fill_T_mean_k=493.15)
    assert g3["pass"] is True and g3["pvt_faithful"] is False
    assert any("Tait-EOS" in w for w in g3["warnings"])


# --- net mold shrinkage (cavity-sizing number; issue #116, no solver) --------

def test_net_mold_shrinkage_lands_in_corpus_band():
    """The packing-feed make-up model yields a NET linear shrinkage in the resin's
    published band (PS 0.4-0.7%, HDPE 1.5-4.0%) — the cavity-sizing number, NOT the
    raw PVT densification. Both amorphous (PS) and semicrystalline (HDPE — whose
    crystallization jump is uncompensated post-gate-freeze) land in band."""
    for resin in ("PS", "HDPE"):
        tait = mf._resin_cross_wlf_tait(resin)[1]
        band = materials.parse_range(materials.get(resin)["mold_shrinkage_pct"])
        melt_k = float(str(materials.get(resin)["melt_temp_c"]).split()[0]) + 273.15
        net = mf.net_mold_shrinkage(tait, melt_temp_k=melt_k, hold_pressure_pa=1.0e7)
        assert band[0] <= net["net_linear_pct"] <= band[1], (resin, net, band)
        # net is below the raw (un-fed) melt->room densification — the feed makes up the
        # early (pre-gate-freeze) shrink, so only the uncompensated remainder is net
        assert net["net_vol_pct"] < net["raw_vol_pct"]
        assert net["compensated_vol_pct"] > 0.0


def test_net_shrinkage_responds_to_hold_pressure():
    """Higher hold pressure packs more in → less net shrinkage (the molder's lever)."""
    tait = mf._resin_cross_wlf_tait("PS")[1]
    lo = mf.net_mold_shrinkage(tait, melt_temp_k=493.15, hold_pressure_pa=2.0e6)
    hi = mf.net_mold_shrinkage(tait, melt_temp_k=493.15, hold_pressure_pa=6.0e7)
    assert lo["net_linear_pct"] > hi["net_linear_pct"]


def test_mold_shrinkage_gate_band_verdict():
    """The gate passes in-band and fails (with a directional warning) out-of-band —
    distinct from pack_gate's sink-risk pass/fail."""
    g_in = mf.mold_shrinkage_gate({"net_linear_pct": 0.55, "net_vol_pct": 1.6,
                                   "raw_vol_pct": 7.5, "compensated_vol_pct": 6.0,
                                   "gate_freeze_temp_k": 376.0},
                                  corpus_band_pct=(0.4, 0.7))
    assert g_in["pass"] is True and g_in["in_band"] is True and g_in["score"] == 1.0
    assert g_in["fidelity"] == "solve"
    g_lo = mf.mold_shrinkage_gate({"net_linear_pct": 0.20}, corpus_band_pct=(0.4, 0.7))
    assert g_lo["pass"] is False and any("over-packed" in w for w in g_lo["warnings"])
    g_hi = mf.mold_shrinkage_gate({"net_linear_pct": 1.20}, corpus_band_pct=(0.4, 0.7))
    assert g_hi["pass"] is False and any("under-packed" in w for w in g_hi["warnings"])


# --- cooling -> warpage field hand-off (issue #116, no solver) ----------------

def test_antisymmetric_dt_extracts_bending_component():
    """A pure linear through-thickness profile T(xi)=ref-dT*xi recovers dT exactly;
    adding a symmetric (even) component leaves the extracted bending dT unchanged."""
    ny, ref, dT = 8, 400.0, 30.0
    lin = [ref - dT * (((i + 0.5) / ny) - 0.5) for i in range(ny)]
    assert abs(mf.antisymmetric_dT_through(lin) - dT) < 1e-9
    sym = [lin[i] + 15.0 * (((i + 0.5) / ny - 0.5) ** 2) for i in range(ny)]  # even
    assert abs(mf.antisymmetric_dT_through(sym) - dT) < 1e-9                  # invariant
    flat = [ref] * ny
    assert abs(mf.antisymmetric_dT_through(flat)) < 1e-9                      # no bow


def test_through_thickness_layer_temps_folds_and_masks():
    """Cells fold to ny y-layers by iy=(k//nx)%ny; the mask drops non-melt cells."""
    nx, ny = 4, 3
    # layer temps 300/310/320; one whole column is 'air' via the mask
    field = [300.0 + 10.0 * ((k // nx) % ny) for k in range(nx * ny)]
    layers = mf.through_thickness_layer_temps(field, nx=nx, ny=ny)
    assert layers == [300.0, 310.0, 320.0]
    mask = [1.0] * (nx * ny)
    mask[0] = 0.0                                       # drop one cell in layer 0
    layers_m = mf.through_thickness_layer_temps(field, nx=nx, ny=ny, mask=mask)
    assert layers_m[0] == 300.0 and layers_m[1] == 310.0   # still correct means


def _write_scalar_field(path, name, values):
    """Emit a minimal OpenFOAM nonuniform scalar field the parser reads."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    body = "\n".join(f"{v:.8g}" for v in values)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"FoamFile {{ version 2.0; format ascii; class volScalarField; "
                f"object {name}; }}\n"
                f"internalField   nonuniform List<scalar>\n{len(values)}\n(\n{body}\n);\n")


def test_cooling_field_dt_through_k_from_synthetic_case():
    """End-to-end field reduction: write a synthetic T (linear+antisymmetric across y)
    and a full-melt alpha.poly into a time dir, and recover the bending dT_through_k."""
    nx, ny, dT, ref = 5, 8, 24.0, 360.0
    d = tempfile.mkdtemp(prefix="cool_dt_test_")
    td = os.path.join(d, "0.5")
    T = [ref - dT * ((((k // nx) % ny) + 0.5) / ny - 0.5) for k in range(nx * ny)]
    _write_scalar_field(os.path.join(td, "T"), "T", T)
    _write_scalar_field(os.path.join(td, "alpha.poly"), "alpha.poly", [1.0] * (nx * ny))
    got = mf.cooling_field_dT_through_k(d, nx=nx, ny=ny)
    assert got is not None and abs(got["dT_through_k"] - dT) < 1e-6, got
    assert got["n_layers"] == ny and got["time"] == "0.5"


def _cooled_case(nx, ny, mesh, dT=24.0):
    """A cooling case of nx x ny cells, dT hotter at y=0, whose blockMeshDict is ``mesh`` (none if None)."""
    d = tempfile.mkdtemp(prefix="cool_grid_test_")
    _write_scalar_field(os.path.join(d, "0.5", "T"), "T", [360.0 - dT * ((k // nx + 0.5) / ny - 0.5) for k in range(nx * ny)])
    if mesh is not None:
        os.makedirs(os.path.join(d, "system"))
        with open(os.path.join(d, "system", "blockMeshDict"), "w", encoding="utf-8") as f:
            f.write(mesh)
    return d


def _refusal(fn, *a, **kw):
    try:
        got = fn(*a, **kw)
    except ValueError as e:
        return str(e)
    raise AssertionError(f"let through: {got}")


def test_cooling_mesh_is_read_from_the_case():
    """The layers of a 60x16 case read as 60x8 gave half its dT, and nothing said so."""
    def plaque(nx, ny):
        return mf._plaque_blockmeshdict(length_m=0.02, height_m=1e-3, depth_m=1e-3, nx=nx, ny=ny)

    dT = lambda d, **kw: mf.cooling_field_dT_through_k(d, **kw)["dT_through_k"]  # noqa: E731
    for nx, ny in ((60, 8), (60, 16), (120, 8), (40, 12)):
        d = _cooled_case(nx, ny, plaque(nx, ny))
        assert abs(dT(d) - 24.0) < 1e-6 and abs(dT(d, nx=nx, ny=ny, nz=1) - 24.0) < 1e-6, (nx, ny)
        assert mf.flow_columns(d) == nx
    # 40x12 has the 480 cells of 60x8, so the count alone does not tell them apart
    assert "40 x 12 x 1" in _refusal(dT, d, nx=60, ny=8) and "40 x 12 x 1" in _refusal(dT, d, ny=8)

    # a case that does not say: the caller must, and the cell count is held against it
    text = plaque(40, 12)
    for mesh in (None, text.replace("(40 12 1)", "($nx $ny 1)"), plaque(40, 10)):
        d = _cooled_case(40, 12, mesh)
        assert "cooling_ny" in _refusal(dT, d) and "480 cells" in _refusal(dT, d, nx=60, ny=16)
        assert abs(dT(d, nx=40, ny=12) - 24.0) < 1e-6
    # comments and a named zone are read past; layers of unequal thickness are not fitted as equal
    noted = text.replace("blocks\n(", "blocks\n( // hex (0 1 2 3 4 5 6 7) (9 9 9)\n").replace("(40 12 1)", "melt (40 12 1)")
    assert abs(dT(_cooled_case(40, 12, noted)) - 24.0) < 1e-6
    graded = _cooled_case(40, 12, text.replace("simpleGrading (1 1 1)", "simpleGrading (1 4 1)"))
    assert "of one size" in _refusal(dT, graded) and "of one size" in _refusal(dT, graded, nx=40, ny=12)

    # several blocks are numbered one after the other: side by side, 60 x 8 folded two of 30 x 8 to
    # half the dT; stacked, their layers may differ in thickness
    d = _cooled_case(120, 8, mf.cavity_blockmeshdict(length_m=0.1, height_m=2e-3, depth_m=1e-3, gate_height_m=1e-3,
                                                     vent_height_m=5e-4, nx=120, ny=8))
    assert mf.flow_columns(d) is None and "3 blocks" in _refusal(dT, d) and "3 blocks" in _refusal(dT, d, nx=120, ny=8)

    # a 3-D block does not say which way the wall lies. Here it is along z: layers of 60 x 20 cells
    solid = plaque(60, 20).replace("(60 20 1)", "(60 20 8)")
    d = _cooled_case(1200, 8, solid)
    assert "which way the wall" in _refusal(dT, d) and abs(dT(d, nx=1200, ny=8) - 24.0) < 1e-6
    d = _cooled_case(60, 20, solid)                          # and here along y, in 8 slices
    T = mf._read_internal_scalar_field(os.path.join(d, "0.5", "T"))
    _write_scalar_field(os.path.join(d, "0.5", "T"), "T", T * 8)
    assert abs(dT(d, nx=60, ny=20, nz=8) - 24.0) < 1e-6 and "9600 cells" in _refusal(dT, d, nx=60, ny=20)
    graded = os.path.join(d, "system", "blockMeshDict")
    with open(graded, "w", encoding="utf-8") as f:
        f.write(solid.replace("simpleGrading (1 1 1)", "simpleGrading (1 4 1)"))
    assert "of one size" in _refusal(dT, d, nx=60, ny=20, nz=8)
    # graded along a z wall, or along the flow, where a mean over cells is not one over the layer
    d = _cooled_case(1200, 8, solid.replace("simpleGrading (1 1 1)", "simpleGrading (1 1 4)"))
    assert "of one size" in _refusal(dT, d, nx=1200, ny=8)
    along = lambda g: _cooled_case(60, 16, plaque(60, 16).replace("simpleGrading (1 1 1)", g))  # noqa: E731
    assert "of one size" in _refusal(dT, along("simpleGrading (4 1 1)"))
    assert abs(dT(along("simpleGrading (1 1.0 4)")) - 24.0) < 1e-6          # one cell deep: nothing to grade
    for unread in ("simpleGrading (1 ((0.5 0.5 2) (0.5 0.5 0.5)) 1)", "edgeGrading (1 1 1 1 1 1 1 1 1 1 1 1)"):
        assert "not read here" in _refusal(dT, along(unread))
    assert mf.flow_columns(tempfile.mkdtemp(prefix="cool_grid_test_")) is None


# --- openInjMoldSim solver-backed fill (skips when the OF7 build is absent) ---

def test_openinjmoldsim_generated_case_fills():
    """The headline path end-to-end: generate an OF7-org openInjMoldSim case from
    corpus PS, run blockMesh→setFields→openInjMoldSim -fillEnd (FOAM_SIGFPE unset),
    and confirm the real Cross-WLF + Tait fill reaches the far end and the gate
    passes. Skips unless the from-source OpenFOAM-7 build is present.

    Slow (~3 min): the violent compressible fill needs a small maxDeltaT. Guarded
    on the binary so it only runs where tools/build_openinjmoldsim.sh has run."""
    if _skip_unless_molding_solve():
        return
    binp = solvers.openinjmoldsim_bin()
    bashrc = solvers.openinjmoldsim_bashrc()
    if not binp or not bashrc:
        print("    SKIP — openInjMoldSim (OF7-org) not built")
        return
    d = tempfile.mkdtemp(prefix="oims_fill_test_")
    built = mf.write_openinjmoldsim_case(
        d, resin="PS", length_m=0.02, height_m=1e-3, depth_m=1e-3, nx=60, ny=8,
        peak_pressure_pa=2.0e6)
    script = (f"source '{bashrc}' >/dev/null 2>&1\nunset FOAM_SIGFPE\n"
              "blockMesh > log.bm 2>&1 && setFields > log.sf 2>&1 && "
              f"'{binp}' -fillEnd 0.98 > log.oims 2>&1")
    proc = subprocess.run(solvers.bash_argv(script, d), cwd=d, stdin=subprocess.DEVNULL,
                          capture_output=True,
                          text=True)
    assert proc.returncode == 0, proc.stderr[-1500:]
    parsed = mf.parse_fill(d, nx=60, ny=8, length_m=0.02)
    assert parsed is not None, "no converged alpha.poly field"
    assert parsed["filled_fraction"] >= 0.9, parsed
    assert parsed["front_x_frac"] >= 0.95, parsed
    gate = mf.fill_gate(parsed, expected_fill_time_s=built["expected_fill_time_s"])
    assert gate["pass"] is True and gate["fidelity"] == "solve", (parsed, gate)


def test_openinjmoldsim_fill_pack_cools_and_densifies():
    """The packing/cooling continuation (issue #113): fill (near-adiabatic, hot) → switch
    walls to cooling + seal the gate → cool. Confirms it runs STABLE (no nan) and the
    melt DENSIFIES on cooling, with the densification faithful to the resin's Tait EOS and
    the gate passing (no sink). Skips unless the OF7 build is present. Slow (~5-6 min)."""
    if _skip_unless_molding_solve():
        return
    binp = solvers.openinjmoldsim_bin()
    bashrc = solvers.openinjmoldsim_bashrc()
    if not binp or not bashrc:
        print("    SKIP — openInjMoldSim (OF7-org) not built")
        return
    d = tempfile.mkdtemp(prefix="oims_pack_test_")
    mf.write_openinjmoldsim_case(
        d, resin="PS", length_m=0.02, height_m=1e-3, depth_m=1e-3, nx=60, ny=8,
        peak_pressure_pa=2.0e6, wall_h_w_m2k=1.0)        # fill near-adiabatic

    def run(cmds, log):
        chain = " && ".join(" ".join(a) for a in cmds)
        script = f"source '{bashrc}' >/dev/null 2>&1\nunset FOAM_SIGFPE\n{chain}"
        with open(os.path.join(d, log), "w", encoding="utf-8") as f:
            return subprocess.run(solvers.bash_argv(script, d), cwd=d, stdout=f,
                                  stdin=subprocess.DEVNULL,
                                  stderr=subprocess.STDOUT).returncode

    assert run([["blockMesh"], ["setFields"], [binp, "-fillEnd", "0.98"]],
               "log.fill") == 0
    fe = mf._latest_time_dir(d)
    fstats = mf._melt_stats(d, fe)
    # pack: reset → switch walls to cooling → close outlet → extend + re-run
    cmds = ([mf.reset_restart_deltaT_cmd(fe), mf.set_walls_h_cmd(fe, 1250.0)]
            + mf.close_outlet_cmds(fe))
    for (e, w, m) in mf.pack_phase_plan(float(fe), n_phases=1, cool_window_s=0.6):
        cmds += mf.time_extend_cmds(end_time_s=e, write_interval_s=w, max_deltaT_s=m)
        cmds += [[binp]]
    assert run(cmds, "log.pack") == 0
    with open(os.path.join(d, "log.pack"), encoding="utf-8") as f:
        assert "nan" not in f.read().lower(), "pack diverged (nan in log)"

    ppar = mf.parse_pack(d, fill_rho_mean=fstats["rho_mean"],
                         fill_end_time_s=float(fe))
    assert ppar is not None
    assert ppar["rho_mean_final"] > fstats["rho_mean"]   # densified on cooling
    assert ppar["T_mean_melt"] < fstats["T_mean"]        # cooled
    tait = mf._resin_cross_wlf_tait("PS")[1]
    pg = mf.pack_gate(ppar, tait=tait, fill_T_mean_k=fstats["T_mean"])
    assert pg["fidelity"] == "solve"
    assert pg["pass"] is True and pg["sink_risk"] is False
    assert pg["pvt_faithful"] is True                    # solve tracks its own EOS

    # net mold shrinkage (#116): the cavity-sizing number, distinct from raw densification
    net = mf.net_mold_shrinkage(tait, melt_temp_k=fstats["T_mean"], hold_pressure_pa=2.0e6)
    band = materials.parse_range(materials.get("PS")["mold_shrinkage_pct"])
    sg = mf.mold_shrinkage_gate(net, corpus_band_pct=band)
    assert net["net_linear_pct"] < net["raw_vol_pct"]    # feed-compensated << raw PVT
    assert sg["fidelity"] == "solve"
    # cooling -> warpage hand-off (#116): the cooling field reduces to an antisymmetric dT
    cdt = mf.cooling_field_dT_through_k(d, nx=60, ny=8)
    assert cdt is not None and "dT_through_k" in cdt
    # symmetric cool (both faces same h) ⇒ ~no bending differential — the other half of
    # the #134 two-sided check (asymmetric cool gives a clearly nonzero dT_through_k).
    assert abs(cdt["dT_through_k"]) < 0.5, cdt


# --- asymmetric per-wall cooling -> warpage hand-off (#134, no solver) --------

def test_symmetric_walls_unchanged():
    """Default (no per-wall h) keeps the fused `walls` patch — byte-compatible with
    the pre-#134 case, so the validated fill golden is untouched."""
    f = mf.openinjmoldsim_case_files(resin="PS")
    bm, T = f["system/blockMeshDict"], f["0/T"]
    assert "walls  { type wall" in bm and "wallLow" not in bm and "wallHigh" not in bm
    for fld in ("0/alpha.poly", "0/U", "0/p", "0/p_rgh", "0/T", "0/shrRate"):
        assert "wallLow" not in f[fld] and "walls" in f[fld], fld


def test_split_walls_emits_two_patches_with_per_wall_h():
    """Per-wall h splits the y=0/y=H faces into wallLow/wallHigh across every field,
    with the two heat-transfer coefficients landing on T."""
    f = mf.openinjmoldsim_case_files(resin="PS", wall_h_low_w_m2k=300.0,
                                     wall_h_high_w_m2k=1800.0)
    bm, T = f["system/blockMeshDict"], f["0/T"]
    assert "wallLow  { type wall;  faces ((0 1 5 4)); }" in bm   # y=0 face
    assert "wallHigh { type wall;  faces ((3 2 6 7)); }" in bm   # y=H face
    assert "h uniform 300" in T and "h uniform 1800" in T
    for fld in ("0/alpha.poly", "0/U", "0/p", "0/p_rgh", "0/T", "0/shrRate"):
        assert "wallLow" in f[fld] and "wallHigh" in f[fld], fld
    # split_walls=True alone (no per-wall h) also splits, both at the symmetric default
    g = mf.openinjmoldsim_case_files(resin="PS", split_walls=True)
    assert "wallLow" in g["system/blockMeshDict"]


def test_set_wall_h_cmd_per_patch():
    """The pack stage sets each face's h independently on the split case."""
    lo = mf.set_wall_h_cmd("0.25", "wallLow", 300.0)
    hi = mf.set_wall_h_cmd("0.25", "wallHigh", 1800.0)
    assert lo[1] == "0.25/T" and "boundaryField.wallLow.h" in lo and lo[-1] == "300"
    assert hi[1] == "0.25/T" and "boundaryField.wallHigh.h" in hi and hi[-1] == "1800"
    # the symmetric helper still targets the fused patch
    assert "boundaryField.walls.h" in mf.set_walls_h_cmd("0.25", 1250.0)


def test_asymmetric_cooling_warp_direction():
    """The reduction maps a slower-cooled (hotter) face to a positive dT toward it.
    wallLow (y=0) hotter ⇒ dT_through_k>0 ⇒ part bows toward y=0 (the convention
    cooling_field_dT_through_k / warpage.linear_through_thickness_temps share)."""
    # layers run y=0 -> y=H; make the y=0 face the hot one (slower cooled)
    hot_low = [380.0, 372.0, 364.0, 356.0]
    assert mf.antisymmetric_dT_through(hot_low) > 0          # bows toward y=0/wallLow
    hot_high = list(reversed(hot_low))
    assert mf.antisymmetric_dT_through(hot_high) < 0          # bows toward y=H/wallHigh
    # symmetric (even) profile ⇒ no bending component
    sym = [360.0, 372.0, 372.0, 360.0]
    assert abs(mf.antisymmetric_dT_through(sym)) < 1e-9


# --- asymmetric cooling, live (#134) -----------------------------------------

def test_openinjmoldsim_asymmetric_cooling_warps():
    """LIVE: an asymmetric pack cool (wallLow near-adiabatic, wallHigh strongly
    cooled) freezes a real through-thickness gradient → a NONZERO antisymmetric
    dT_through_k pointing toward the hotter (slower-cooled, low-h) face. The symmetric
    twin (test_openinjmoldsim_fill_pack_cools_and_densifies) gives ≈0 → the two-sided
    check. Then the same case goes to molding_warpage_submit, for CalculiX to bend a part by.
    Skips unless the OF7 build is present. Slow (~5-6 min)."""
    if _skip_unless_molding_solve():
        return
    binp = solvers.openinjmoldsim_bin()
    bashrc = solvers.openinjmoldsim_bashrc()
    if not binp or not bashrc:
        print("    SKIP — openInjMoldSim (OF7-org) not built")
        return
    d = tempfile.mkdtemp(prefix="oims_asym_test_")
    # split walls; fill stays symmetric near-adiabatic, asymmetry applied at pack
    mf.write_openinjmoldsim_case(
        d, resin="PS", length_m=0.02, height_m=1e-3, depth_m=1e-3, nx=60, ny=8,
        peak_pressure_pa=2.0e6, wall_h_w_m2k=1.0, split_walls=True)

    def run(cmds, log):
        chain = " && ".join(" ".join(a) for a in cmds)
        script = f"source '{bashrc}' >/dev/null 2>&1\nunset FOAM_SIGFPE\n{chain}"
        with open(os.path.join(d, log), "w", encoding="utf-8") as f:
            return subprocess.run(solvers.bash_argv(script, d), cwd=d, stdout=f,
                                  stdin=subprocess.DEVNULL,
                                  stderr=subprocess.STDOUT).returncode

    assert run([["blockMesh"], ["setFields"], [binp, "-fillEnd", "0.98"]],
               "log.fill") == 0
    fe = mf._latest_time_dir(d)
    # asymmetric pack: wallLow barely cools (h=50), wallHigh cools hard (h=2000)
    h_low, h_high = 50.0, 2000.0
    cmds = ([mf.reset_restart_deltaT_cmd(fe),
             mf.set_wall_h_cmd(fe, "wallLow", h_low),
             mf.set_wall_h_cmd(fe, "wallHigh", h_high)]
            + mf.close_outlet_cmds(fe))
    for (e, w, m) in mf.pack_phase_plan(float(fe), n_phases=1, cool_window_s=0.6):
        cmds += mf.time_extend_cmds(end_time_s=e, write_interval_s=w, max_deltaT_s=m)
        cmds += [[binp]]
    assert run(cmds, "log.pack") == 0
    with open(os.path.join(d, "log.pack"), encoding="utf-8") as f:
        assert "nan" not in f.read().lower(), "asymmetric pack diverged (nan)"

    cdt = mf.cooling_field_dT_through_k(d)
    assert cdt is not None and len(cdt["layer_temps"]) == 8, cdt
    # wallLow (y=0) cooled far less ⇒ y=0 face hotter ⇒ dT_through_k > 0 (toward wallLow)
    assert cdt["dT_through_k"] > 0.5, cdt
    print(f"    asymmetric dT_through_k = {cdt['dT_through_k']:.2f} K (warps toward "
          "wallLow / the h=50 face)")
    _warps_by(d, cdt["dT_through_k"])


def _warps_by(case_dir, dT):
    """molding_warpage_submit on that case: a plate that takes its dT and bends to alpha dT r^2 / 2t."""
    import time

    from ankusdrive import client
    if solvers.ccx_bin() is None:
        print("    SKIP the warpage step — no ccx")
        return
    with client.Worker() as w:
        w.call("new_document", name="warp")
        body = w.call("add_primitive", kind="box", w=20, d=20, h=1)["handle"]
        r = w.call("molding_warpage_submit", body=body, cte_per_k=8e-5, youngs_mpa=3200, poisson=0.34,
                   cooling_case_dir=case_dir, _timeout=300)
        end = time.time() + scaled_timeout(300)
        while r.get("status") == "running" and time.time() < end:
            time.sleep(0.2)
            r = w.call("job_result", job_id=r["job_id"])
    got = r["result"]
    assert got["ok"] and got["dT_source"].startswith("cooling_field@") and abs(got["dT_through_k"] - dT) < 1e-5, r
    bow = 8e-5 * dT / 1.0 * (10.0 ** 2 + 10.0 ** 2) / 2          # middle to corner
    assert abs(got["gate"]["max_warp_mm"] / bow - 1.0) < 0.03, (got["gate"], bow)
    print(f"    CalculiX: {got['gate']['max_warp_mm']:.3f} mm of warp, {bow:.3f} by hand")


def test_fill_limits():
    ok = dict(length_mm=20.0, wall_mm=1.0, peak_pressure_mpa=200.0, melt_temp_c=220.0, mold_temp_c=40.0, resin="PS")
    assert mf.fill_limits(**ok) == [] and mf.fill_limits(length_mm=100.0, wall_mm=0.3) == []
    for change, word in ((dict(wall_mm=0.001, length_mm=0.02), "wall_thickness_mm"), (dict(length_mm=0.5), "length_mm"),
                         (dict(peak_pressure_mpa=2e6), "peak_pressure_mpa"), (dict(melt_temp_c=493.0), "kelvin"),
                         (dict(machine_mpa=1.8e-4), "machine_max_pressure_pa"), (dict(mold_temp_c=-196.0), "mold_temp_c")):
        why = mf.fill_limits(**dict(ok, **change))
        assert len(why) == 1 and word in why[0], (change, why)
    assert mf.fill_limits(**ok, machine_mpa=180.0, fill_fraction_pass=1.0) == []
    for change, word in ((dict(mold_temp_c=333.0), "mold_temp_c"), (dict(mold_temp_c=float("nan")), "mold_temp_c"),
                         (dict(fill_fraction_pass=97.0), "fill_fraction_pass"), (dict(wall_mm=float("nan")), "wall_thickness_mm")):
        try:
            mf.fill_limits(**dict(ok, **change))
        except ValueError as e:
            assert word in str(e)
        else:
            raise AssertionError(f"{change} was let through")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS {name}")
