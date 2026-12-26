"""Conjugate-heat-transfer toys (P3 M6) — exact oracles + the solver-backed gates.

Two tiers, both runnable on the no-FreeCAD lane:
  * **structure** (always): the composite-wall network is exact (handbook insulated
    wall, single-layer Fourier limit, drops sum to ΔT identically), the channel
    oracle obeys the energy balance algebra, the two-body mesh/sif are well-formed
    (shared interface nodes, per-BC SaveScalars masks, convection on the fluid
    equation only), and the cell-Péclet guard rejects the regime where stabilized
    advection visibly leaks energy. Pure string/math checks, no solver.
  * **solver-backed** (when ElmerSolver resolves, else SKIP): run the conjugate
    plug-flow channel — the outlet bulk temperature must match the exact h-free
    energy balance q″·L = ṁ·c_p·ΔT within 3 % and the solid-layer drop must match
    q″·t/k within 3 % (measured 0.5 % / 0.2 % live); the zero-flux negative must
    return T_out == T_in.

Run:  python3 tests/test_cht.py
"""
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.analysis import cht  # noqa: E402
from tests.heavy_solve import skip_heavy  # noqa: E402


# --- composite wall (exact oracle) ----------------------------------------------

def test_composite_wall_handbook_insulated_wall():
    # 20 mm brick-ish (k=1) + 50 mm insulation (k=0.04), films 10 / 25 W/m²K,
    # 20 °C across: R = 0.1 + 0.02 + 1.25 + 0.04 = 1.41, U = 0.70922, q = 14.184
    r = cht.composite_wall(
        [{"thickness_mm": 20, "k": 1.0}, {"thickness_mm": 50, "k": 0.04}],
        t_in_c=20.0, t_out_c=0.0, h_in=10.0, h_out=25.0)
    assert abs(r["r_total_m2k_w"] - 1.41) < 1e-9, r["r_total_m2k_w"]
    assert abs(r["u_w_m2k"] - 1.0 / 1.41) < 1e-6, r["u_w_m2k"]
    assert abs(r["q_w_m2"] - 20.0 / 1.41) < 1e-4, r["q_w_m2"]
    # interface temps walk monotonically and the drops reconstruct ΔT exactly
    temps = r["interface_temps_c"]
    assert len(temps) == 3 and all(a > b for a, b in zip(temps, temps[1:])), temps
    q = 20.0 / 1.41
    assert abs((20.0 - temps[0]) - q / 10.0) < 1e-3          # inner film drop
    assert abs((temps[-1] - 0.0) - q / 25.0) < 1e-3          # outer film drop


def test_composite_wall_single_layer_is_fourier():
    # no films, one layer: q = k·ΔT/t exactly (Fourier's law)
    r = cht.composite_wall([{"thickness_mm": 10, "k": 2.0}],
                           t_in_c=100.0, t_out_c=0.0)
    assert abs(r["q_w_m2"] - 2.0 * 100.0 / 0.01) < 1e-6, r["q_w_m2"]
    assert r["interface_temps_c"][0] == 100.0 and r["interface_temps_c"][-1] == 0.0


def test_composite_wall_material_lookup_and_area():
    r = cht.composite_wall([{"thickness_mm": 10, "material": "AL6061-T6"}],
                           t_in_c=50.0, t_out_c=0.0, area_m2=2.0)
    assert r["q_w"] == r["q_w_m2"] * 2.0
    assert r["q_w_m2"] > 1e5, "aluminum wall must conduct strongly"


def test_composite_wall_refuses_a_layer_it_would_half_use():
    for layer in ({"thickness_mm": 3, "k": 10, "r_m2k_w": 2e-5}, {"thickness_mm": 3, "k": 10, "rth": 2e-5}):
        try:
            cht.composite_wall([layer], t_in_c=90, t_out_c=30)
        except ValueError:
            continue
        raise AssertionError(f"accepted {layer}")
    assert cht.composite_wall([{"name": "TIM", "r_m2k_w": 2e-5}], t_in_c=90, t_out_c=30)["q_w_m2"] == 3e6


def test_composite_wall_trust():
    films = [{"thickness_mm": 0.025, "k": 3}, {"thickness_mm": 0.035, "k": 398}, {"thickness_mm": 1.6, "k": 0.3}]
    for r in (cht.composite_wall(t_in_c=80, t_out_c=40, layers=films), cht.composite_wall(t_in_c=81, t_out_c=80, layers=films[:1]),
              cht.composite_wall(t_in_c=100, t_out_c=20, layers=[{"thickness_mm": 10, "material": "AL6061-T6", "k": 150}], h_in=8, h_out=5e4),
              cht.composite_wall(t_in_c=5, t_out_c=25, layers=[{"thickness_mm": 0.012, "k": 0.3}], h_in=8, h_out=8),
              cht.composite_wall(t_in_c=81, t_out_c=80, layers=[{"thickness_mm": 0.005, "k": 200}, {"r_m2k_w": 1e-6}], h_out=1e4),
              cht.composite_wall(t_in_c=1500, t_out_c=30, layers=[{"thickness_mm": 230, "k": 1.5}, {"thickness_mm": 5, "material": "SS304"}], h_out=15)):
        assert r["valid_range_ok"] is True and r["warnings"] == [], r
    for r in (cht.composite_wall([{"thickness_mm": 5, "k": math.inf}], 80, 20, 10, 10), cht.composite_wall([{"thickness_mm": 0.005, "k": 0.03}], 80, 20, 10, 10),
              cht.composite_wall([{"thickness_mm": 0.01, "k": 50}], 40, 20)):               # 10 mm of steel, typed in metres
        assert r["valid_range_ok"] is False, r
    try:
        cht.composite_wall([{"thickness_mm": 5, "k": math.inf}], 80, 20)
        raise AssertionError("a wall of no resistance has an answer")
    except ValueError as e:
        assert "not physical" in str(e), e
    # a fuel cell's 8 um membrane, and a wall under a laboratory's water jet
    for r in (cht.composite_wall(t_in_c=81, t_out_c=80, layers=[{"thickness_mm": 0.008, "k": 0.2}], h_in=1e3, h_out=1e3),
              cht.composite_wall(t_in_c=300, t_out_c=20, layers=[{"thickness_mm": 0.6, "k": 398}, {"r_m2k_w": 1e-7}], h_out=None)):
        assert r["valid_range_ok"] is None and "not metres" in r["warnings"][0], r
    metres = [{"thickness_mm": 0.002, "k": 2}, {"thickness_mm": 0.006, "k": 398}]
    for words, r in (("thickness_mm.*metres", cht.composite_wall(t_in_c=500, t_out_c=25, layers=metres)),
                     ("thickness_mm.*metres", cht.composite_wall(t_in_c=500, t_out_c=25, layers=metres, h_in=500, h_out=500)),
                     ("r_m2k_w", cht.composite_wall(t_in_c=80, t_out_c=20, layers=[*films, {"r_m2k_w": 1e5}])),
                     ("hottest surface", cht.composite_wall(t_in_c=1.5e5, t_out_c=20, layers=[{"thickness_mm": 230, "k": 1.5}])),
                     ("layer 1: its hot face.*melted", cht.composite_wall(t_in_c=900, t_out_c=850, layers=[{"thickness_mm": 5, "material": "AL6061-T6"}])),
                     ("Sun", cht.composite_wall(t_in_c=100, t_out_c=20, layers=[{"thickness_mm": 0.02, "k": 398}])),
                     ("layer 1: k = 1.67.*AL6061", cht.composite_wall(t_in_c=100, t_out_c=20, layers=[{"thickness_mm": 9, "material": "AL6061-T6", "k": 1.67}])),
                     ("layer 2: k = ", cht.composite_wall(t_in_c=100, t_out_c=20, layers=[films[2], {"thickness_mm": 9, "k": 4e5}])),
                     ("h_in = ", cht.composite_wall(t_in_c=100, t_out_c=20, layers=films, h_in=1e6))):
        assert r["valid_range_ok"] is False and re.search(words, " ".join(r["warnings"])), (words, r["warnings"])


def test_channel_doubts():
    water, oil, air = {}, {"rho_fluid": 870, "cp_fluid": 2000, "k_fluid": 0.14}, {"k_fluid": 0.026, "rho_fluid": 1.2, "cp_fluid": 1005}
    for ok, mu in (({"velocity_m_s": 0.1}, None), ({"velocity_m_s": 0.4}, 1e-3), ({**air, "velocity_m_s": 3}, None),
                   ({**air, "velocity_m_s": 1}, 1.8e-5), ({**oil, "velocity_m_s": 0.02}, None), ({**oil, "velocity_m_s": 2}, 0.03)):
        assert cht.channel_doubts(ok, mu) == ([], None), (ok, cht.channel_doubts(ok, mu))
    for bad, mu, words in (({**water, "velocity_m_s": 2}, None, "turbulent"), ({**air, "velocity_m_s": 50}, None, "turbulent"),
                           ({**air, "rho_fluid": 1200}, 1.8e-5, "density"), ({"cp_fluid": 4.18}, None, "cp_fluid"),
                           ({"k_solid": 4e5}, None, "k_solid"), ({"velocity_m_s": 0.4, "t_in_c": 80}, None, "turbulent"),
                           ({"fluid_height_m": 5e-9}, 1e-3, "fluid_height_m"), ({"t_in_c": -10}, 1e-3, "freezes"), ({}, 1.0, "mu_fluid.*water"), ({"rho_fluid": 1.0}, None, "k_fluid"), ({}, 1e-7, "mu_fluid"),
                           ({"rho_fluid": 900, "k_fluid": 600.0}, 1e-3, "no fluid"), ({"k_fluid": 60.0}, None, "k_fluid.*water")):
        assert re.search(words, " ".join(cht.channel_doubts(bad, mu)[0])), (bad, cht.channel_doubts(bad, mu))
    assert "t_outlet_mean_c" in cht.channel_doubts({}, 1e-3, {"t_outlet_mean_c": 9000.0})[0][0]
    # an oil's viscosity decides, and was not given
    doubts, unsettled = cht.channel_doubts({**oil, "velocity_m_s": 2})
    assert doubts == [] and "mu_fluid" in unsettled, (doubts, unsettled)
    assert "boils" in cht.channel_doubts({}, 1e-3, {"t_interface_mean_c": 180.0})[0][0]
    assert cht.channel_doubts({}, 1e-3, {"t_interface_mean_c": 95.0, "t_outer_mean_c": 180.0}) == ([], None)       # the wall's outside is dry
    doubts, unsettled = cht.channel_doubts({}, 1e-3, {"t_interface_mean_c": 110.0})        # a sealed circuit may hold it
    assert doubts == [] and "pressure" in unsettled


def test_composite_wall_validation():
    for bad in (
        lambda: cht.composite_wall([], 20, 0),
        lambda: cht.composite_wall([{"thickness_mm": 0, "k": 1}], 20, 0),
        lambda: cht.composite_wall([{"thickness_mm": 10, "k": -1}], 20, 0),
        lambda: cht.composite_wall([{"thickness_mm": 10}], 20, 0),
        lambda: cht.composite_wall([{"thickness_mm": 10, "k": 1}], 20, 0, h_in=0),
        lambda: cht.composite_wall([{"thickness_mm": float("nan"), "k": 1}], 20, 0),
        lambda: cht.composite_wall([{"thickness_mm": 10, "k": 1}], float("nan"), 0),
        lambda: cht.composite_wall([{"r_m2k_w": float("inf")}], 20, 0),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- channel oracle + case structure ---------------------------------------------

def test_channel_oracle_energy_balance_algebra():
    orc = cht.cht_channel_oracle(
        flux_w_m2=10000.0, length_m=0.1, fluid_height_m=0.005,
        velocity_m_s=0.001, t_in_c=20.0, rho=1000.0, cp=4180.0,
        solid_thickness_m=0.002, k_solid=1.0)
    assert abs(orc["m_dot_kg_s_m"] - 0.005) < 1e-12
    assert abs(orc["t_out_c"] - (20.0 + 1000.0 / (0.005 * 4180.0))) < 1e-6
    assert abs(orc["dt_solid_k"] - 20.0) < 1e-9
    # doubling the flux doubles both temperature rises (linearity)
    orc2 = cht.cht_channel_oracle(
        flux_w_m2=20000.0, length_m=0.1, fluid_height_m=0.005,
        velocity_m_s=0.001, t_in_c=20.0, rho=1000.0, cp=4180.0,
        solid_thickness_m=0.002, k_solid=1.0)
    assert abs(orc2["dt_out_k"] - 2 * orc["dt_out_k"]) < 1e-9
    assert abs(orc2["dt_solid_k"] - 2 * orc["dt_solid_k"]) < 1e-9


def test_channel_mesh_shares_interface_nodes():
    files = cht.cht_channel_mesh_files(8, 3, 2, 0.1, 0.005, 0.002)
    header = files["mesh.header"].split("\n")[0].split()
    # nodes: 9 columns x (3+2+1) rows = 54; elems 8x5=40; bnd 2*3 + 3*8 = 30
    assert header == ["54", "40", "30"], header
    # the interface row is single (shared): exactly (nx+1) nodes at y = 0.005
    ys = [float(ln.split()[3]) for ln in files["mesh.nodes"].strip().splitlines()]
    assert sum(1 for y in ys if abs(y - 0.005) < 1e-12) == 9, "interface not shared"
    # five boundary tags present, interface tag 5 has nx segments
    tags = [int(ln.split()[1]) for ln in files["mesh.boundary"].strip().splitlines()]
    assert sorted(set(tags)) == [1, 2, 3, 4, 5]
    assert tags.count(5) == 8


def test_channel_sif_structure():
    sif = cht.cht_channel_sif(velocity_m_s=0.001, flux_w_m2=10000.0, t_in_c=20.0,
                              k_fluid=0.6, rho_fluid=1000.0, cp_fluid=4180.0,
                              k_solid=1.0)
    for token in ("Convection Velocity 1 = 0.001", "Heat Flux = 10000",
                  "Temperature = 20", "Mask Name 1 = outletmask",
                  "Mask Name 2 = outermask", "Mask Name 3 = ifacemask",
                  "Stabilize = True"):
        assert token in sif, f"missing {token!r}"
    # the conjugate asymmetry: convection on the fluid equation ONLY
    eq1 = sif.split("Equation 1")[1].split("End")[0]
    eq2 = sif.split("Equation 2")[1].split("End")[0]
    assert "Convection = Constant" in eq1 and "Convection" not in eq2


def test_channel_writer_profiles_and_graded_mesh():
    """The writer used to refuse a cell Peclet above 25, blaming streamwise advection. The
    error was the uniform mesh across the channel and the wall touching the inlet, so a real
    cold plate was refused, or solved 50 % off; see the live test below."""
    with tempfile.TemporaryDirectory() as d:
        built = cht.write_cht_channel_case(d, velocity_m_s=0.5, fluid_height_m=0.002)
        sif = open(os.path.join(d, "case.sif"), encoding="utf-8").read()
        # the parabola 6 U/H^2 y (H - y): its mean over the height is U
        assert '750000*tx*(0.002-tx)' in sif, sif
        assert abs(built["oracle"]["dt_solid_k"] - 20.0) < 1e-9
        nodes = [ln.split() for ln in open(os.path.join(d, "chan", "mesh.nodes"), encoding="utf-8")]
        assert min(float(n[2]) for n in nodes) < -0.002                 # the inlet run
        ys = sorted({float(n[3]) for n in nodes if float(n[3]) <= 0.002})
        assert ys[-1] - ys[-2] < 0.1 * (ys[1] - ys[0]), ys              # graded to the wall
        cht.write_cht_channel_case(d, profile="plug")
        assert "Convection Velocity 1 = 0.001\n" in open(os.path.join(d, "case.sif"), encoding="utf-8").read()
        for bad in (dict(profile="turbulent"), dict(velocity_m_s=0.0)):
            try:
                cht.write_cht_channel_case(d, **bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"expected ValueError for {bad}")


def test_outlet_bulk_is_flow_weighted():
    # T = y on a channel of height 1: weighted by y (1 - y) the mean is 1/2, and T = y^2
    # gives 3/10 against a plain mean of 1/3
    with tempfile.TemporaryDirectory() as d:
        n = 200
        with open(os.path.join(d, "outlet_cht.dat"), "w", encoding="utf-8") as fh:
            for i in range(n + 1):
                fh.write(f"1 2 {i} 0.1 {i / n} 0.0 {(i / n) ** 2}\n")
        assert abs(cht.parse_cht_outlet_bulk(d, fluid_height_m=1.0) - 0.3) < 1e-4
        assert abs(cht.parse_cht_outlet_bulk(d, fluid_height_m=1.0, profile="plug") - 1 / 3) < 1e-4
        assert cht.parse_cht_outlet_bulk(d, fluid_height_m=1.0, scalars="none") is None


def test_parse_cht_scalars_reads_columns():
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "cht.dat"), "w", encoding="utf-8").write(
            "6.8e1 8.8e1 6.8e1\n6.806768766018E+001 8.798331272069E+001 6.794480627737E+001\n")
        r = cht.parse_cht_scalars(d)
        assert abs(r["t_outlet_mean_c"] - 68.06768766018) < 1e-9
        assert abs(r["dt_solid_k"] - (87.98331272069 - 67.94480627737)) < 1e-9
        assert cht.parse_cht_scalars(d, "missing.dat") is None


# --- solver-backed: the conjugate gates -----------------------------------------

def test_conjugate_channel_matches_energy_balance_and_solid_drop():
    """The M6 CHT gate: one Elmer solve across the coupled fluid+solid regions —
    outlet bulk temperature on the exact h-free energy balance, solid-layer drop on
    q″·t/k (measured 0.5 % / 0.2 % live; gates 3 %)."""
    if skip_heavy("Elmer CHT"):
        return
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    with tempfile.TemporaryDirectory() as d:
        built = cht.write_cht_channel_case(d)
        proc = subprocess.run(solvers.solver_argv("elmer", [solvers.find_solver("elmer")["path"], built["sif"]], d),
                              cwd=d, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stdout[-800:]
        parsed = cht.parse_cht_scalars(d, built["scalars"])
        assert parsed, "no scalars written"
        orc = built["oracle"]
        bulk = cht.parse_cht_outlet_bulk(d, fluid_height_m=0.005)
        eb = (bulk - 20.0) / orc["dt_out_k"]
        sd = parsed["dt_solid_k"] / orc["dt_solid_k"]
        assert 0.97 < eb < 1.03, (bulk, orc["t_out_c"], eb)
        assert 0.97 < sd < 1.03, (parsed["dt_solid_k"], orc["dt_solid_k"], sd)
        print(f"    conjugate channel: energy balance {eb:.4f}, "
              f"solid drop {sd:.4f}")


def test_cold_plate_wall_temperature():
    """Water at 0.5 m/s in a 2 mm gap takes 5 W/cm2 through an aluminium wall (cell Peclet
    4400). The mean interface excess is 20.9 K, from marching rho cp u(y) dT/dx = k d2T/dy2
    with u a laminar parabola; Leveque's closed form gives 20.4 K. Plug flow gives 10.6 K,
    the number this tool used to return with ok:true."""
    if skip_heavy("Elmer CHT"):
        return
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    for profile, excess in (("laminar", 20.9), ("plug", 10.6)):
        with tempfile.TemporaryDirectory() as d:
            built = cht.write_cht_channel_case(
                d, velocity_m_s=0.5, fluid_height_m=0.002, k_solid=200.0, flux_w_m2=5e4,
                profile=profile)
            proc = subprocess.run(solvers.solver_argv(
                "elmer", [solvers.find_solver("elmer")["path"], built["sif"]], d),
                cwd=d, capture_output=True, text=True)
            assert proc.returncode == 0, proc.stdout[-800:]
            got = cht.parse_cht_scalars(d)["t_interface_mean_c"] - 20.0
            assert abs(got / excess - 1) < 0.03, (profile, got, excess)


def test_conjugate_channel_zero_flux_negative():
    """The two-sided negative: with q″ = 0 every gate temperature equals the inlet
    temperature — any spurious source/sink in the coupled assembly would show."""
    if skip_heavy("Elmer CHT"):
        return
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    with tempfile.TemporaryDirectory() as d:
        built = cht.write_cht_channel_case(d, flux_w_m2=0.0)
        proc = subprocess.run(solvers.solver_argv("elmer", [solvers.find_solver("elmer")["path"], built["sif"]], d),
                              cwd=d, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stdout[-800:]
        parsed = cht.parse_cht_scalars(d, built["scalars"])
        for key in ("t_outlet_mean_c", "t_outer_mean_c", "t_interface_mean_c"):
            assert abs(parsed[key] - 20.0) < 0.05, (key, parsed[key])



# --- B4: flow-coupled Graetz channel (case gen always; Elmer gate when present) --

def test_graetz_case_structure_and_policing():
    d = tempfile.mkdtemp(prefix="graetz_gen_")
    built = cht.write_graetz_channel_case(d)
    sif = open(os.path.join(d, built["sif"]), encoding="utf-8").read()
    assert "FlowSolve" in sif and "Convection = Computed" in sif, sif[:200]
    assert "Viscosity" in sif and "ResultOutputSolve" in sif
    assert 4 <= built["reynolds"] <= 400 and built["pe_cell"] <= 25, built
    # the writer polices the physics the fit depends on
    for bad in (
        lambda: cht.write_graetz_channel_case(tempfile.mkdtemp(),
                                              velocity_m_s=1.0),    # Re too high
        lambda: cht.write_graetz_channel_case(tempfile.mkdtemp(),
                                              length_m=0.02),       # undeveloped
        lambda: cht.write_graetz_channel_case(tempfile.mkdtemp(),
                                              t_wall_c=20.0),       # no decay
        lambda: cht.write_graetz_channel_case(tempfile.mkdtemp(), ny=4),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")
    assert cht.parse_graetz_channel(
        tempfile.mkdtemp(), nx=10, ny=10, gap_m=0.01, length_m=0.1,
        rho_fluid=1000, cp_fluid=4000, k_fluid=80, t_wall_c=80) is None


def test_fit_nusselt_recovers_synthetic_exponential():
    # exact identity: theta = exp(-Nu*k*P/(Dh*mdot*cp)*x) must round-trip Nu
    import math
    nu_in, dh, mdot_cp, k, per = 7.5407, 0.02, 100.0, 80.0, 2.0
    rate = nu_in * k * per / (dh * mdot_cp)
    xs = [0.05 + 0.005 * i for i in range(12)]
    theta = [math.exp(-rate * x) for x in xs]
    nu = cht.fit_nusselt(xs, theta, dh=dh, mdot_cp=mdot_cp, k_fluid=k,
                         perimeter=per)
    assert abs(nu / nu_in - 1) < 1e-9, nu
    # too few usable points -> None, never a fabricated number
    assert cht.fit_nusselt([0.1], [0.5], dh=dh, mdot_cp=mdot_cp, k_fluid=k,
                           perimeter=per) is None


def test_graetz_solve_matches_eigenvalue():
    if skip_heavy("Elmer CHT"):
        return
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    d = tempfile.mkdtemp(prefix="graetz_live_")
    built = cht.write_graetz_channel_case(d)
    binary = solvers.find_solver("elmer")["path"]
    proc = subprocess.run(solvers.solver_argv("elmer", [binary, built["sif"]], d), cwd=d,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout[-500:]
    r = cht.parse_graetz_channel(
        d, nx=built["nx"], ny=built["ny"], gap_m=built["gap_m"],
        length_m=built["length_m"], rho_fluid=built["rho_fluid"],
        cp_fluid=built["cp_fluid"], k_fluid=built["k_fluid"],
        t_wall_c=built["t_wall_c"])
    assert r is not None and r["nu_fit"] is not None, r
    # gate 1: FlowSolve found the exact parabola (u_max/u_mean = 3/2)
    assert abs(r["u_max_over_mean"] - 1.5) < 0.05, r["u_max_over_mean"]
    # gate 2: the fitted Nu is the Graetz eigenvalue (7.5407), banded ±10 % —
    # and decisively NOT the slug-flow pi^2 the plug model would imply
    ratio = r["nu_fit"] / built["nu_exact"]
    assert 0.90 <= ratio <= 1.10, (r["nu_fit"], ratio)
    assert r["nu_fit"] < 0.92 * built["nu_slug"], (r["nu_fit"], built["nu_slug"])


# --- runner -------------------------------------------------------------------

def _discover():
    return [
        (name, fn) for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]


def main():
    if not solvers.is_available("elmer"):
        print("  (ElmerSolver absent — structure tests run, solver tests SKIP)")
    tests = _discover()
    failures = []
    t_suite = time.time()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, e, traceback.format_exc()))
            print(f"  FAIL {name:56s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:56s} ({time.time() - t0:.2f}s)")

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
