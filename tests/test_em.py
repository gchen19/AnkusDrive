"""Low-frequency EM toys (P3 M6) — exact oracles + the solver-backed gates.

Two tiers, both runnable on the no-FreeCAD lane:
  * **structure** (always): the closed forms are exact — copper skin depth at
    50 Hz is the handbook 9.346 mm, R = L/(σ·A) with the Ohm/Joule pair, the wire
    field B = μ₀I/(2πr) and solenoid B = μ₀·μ_r·n·I; the decay-length fitter
    recovers δ from a synthetic exact profile to machine precision; the strip/slab
    mesh and the two .sif decks are well-formed (true boundary parents — the
    ``diffusive flux`` operator aborts without them).
  * **solver-backed** (when ElmerSolver resolves, else SKIP): the DC strip
    (StatCurrentSolver) reproduces R = L/(σ·A), the electrode current and the
    Joule power to machine precision; the harmonic skin-effect slab
    (MagnetoDynamics2DHarmonic) decays with e-folding length δ in BOTH magnitude
    and phase within 2 % (measured 0.1 % live).

Run:  python3 tests/test_em.py
"""
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.analysis import bh_curves, em, materials  # noqa: E402
from ankusdrive.analysis.em_magnetostatic import _saturation_doubts as magnetostatic  # noqa: E402
from ankusdrive.analysis import meshbridge as mb  # noqa: E402
from tests.heavy_solve import skip_heavy  # noqa: E402


# --- exact oracles ----------------------------------------------------------------

def test_skin_depth_copper_50hz_handbook():
    r = em.skin_depth(50.0, conductor="copper")
    assert abs(r["skin_depth_mm"] - 9.3459) < 1e-3, r["skin_depth_mm"]
    # δ ∝ 1/√f: 100× the frequency → δ/10
    r2 = em.skin_depth(5000.0, conductor="copper")
    assert abs(r2["skin_depth_m"] - r["skin_depth_m"] / 10.0) < 1e-12
    # R_s = 1/(σδ), and μ_r shrinks δ by √μ_r
    assert abs(r["surface_resistance_ohm"] - 1.0 / (5.8e7 * r["skin_depth_m"])) < 1e-15
    r3 = em.skin_depth(50.0, conductor="copper", mu_r=100.0)
    assert abs(r3["skin_depth_m"] - r["skin_depth_m"] / 10.0) < 1e-12


def test_conductors_come_from_materials_db():
    # issue #175: σ / µ_r now live in the Materials DB electrical layer, one source
    # of truth. Every conductor name em ships must resolve to a DB card whose
    # electrical_conductivity equals the handbook value (and the offline fallback
    # mirror must match it exactly, so the two can never drift).
    from ankusdrive.analysis import materials as M
    for name, sigma in em._FALLBACK_CONDUCTORS.items():
        card = M.get(name)                                   # alias -> card
        db = M.numeric(card, "electrical_conductivity_s_m")
        assert db == sigma, (name, db, sigma)
        assert em._db_conductivity(name) == sigma, name
        # provenance rides along like the mechanical cards' basis/source
        assert card.get("electrical_basis") == "handbook", card.get("name")
        assert card.get("electrical_source"), card.get("name")
        # and the analytic core reads the DB value (not a private table)
        r = em.dc_resistance(1000.0, 1.0, conductor=name)
        assert abs(r["conductivity_s_m"] - sigma) < 1.0, (name, r)
    # an unknown conductor still raises through the DB path
    try:
        em.skin_depth(50.0, conductor="unobtainium")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for an unknown conductor")


def test_dc_resistance_ohm_joule_pair():
    # 1 m of 1 mm² copper: the handbook ~17.2 mΩ
    r = em.dc_resistance(1000.0, 1.0, conductor="copper", voltage_v=1.0)
    assert abs(r["resistance_ohm"] - 1.0 / (5.8e7 * 1e-6)) < 1e-12
    assert abs(r["resistance_ohm"] - 0.01724) < 1e-4
    assert abs(r["current_a"] * r["resistance_ohm"] - 1.0) < 1e-9   # Ohm
    assert abs(r["joule_w"] - r["current_a"]) < 1e-9                # P = V·I at V=1


def test_wire_and_solenoid_fields_are_exact():
    # B(10 mm, 1 A) = μ₀/(2π·0.01) = 2e-5 T exactly
    w = em.wire_field(1.0, 10.0)
    assert abs(w["b_t"] - 2.0e-5) < 1e-15, w["b_t"]
    # 1000 turns/m at 1 A: B = μ₀·n·I = 4π·10⁻⁴ T
    s = em.solenoid_field(1000.0, 1.0)
    assert abs(s["b_t"] - 4.0e-7 * math.pi * 1000.0) < 1e-15, s["b_t"]
    assert abs(em.solenoid_field(1000.0, 1.0, mu_r=2.0)["b_t"] - 2 * s["b_t"]) < 1e-15


def test_short_and_cored_solenoids():
    # 500 turns over 25 mm, r = 10 mm, 2 A. Reference: 500 loops summed on the axis,
    # each mu0 I r^2 / (2 (r^2 + z^2)^1.5)
    n, L, r, i = 500, 0.025, 0.010, 2.0
    loops = sum(4e-7 * math.pi * i * r * r / 2 / (r * r + ((k + 0.5) / n * L - L / 2) ** 2) ** 1.5
                for k in range(n))
    b = em.solenoid_field(n / L, i, length_mm=25, radius_mm=10)["b_t"]
    assert abs(b / loops - 1.0) < 1e-3, (b, loops)
    # an open rod is limited by its own ends: a sphere (N = 1/3) can gain 3 at most
    ball = em.solenoid_field(n / L, i, mu_r=1e6, length_mm=20, radius_mm=10)
    assert abs(ball["core_gain"] - 3.0) < 1e-3, ball
    for bad in (lambda: em.solenoid_field(n / L, i, mu_r=2000),           # 100 T of iron
                lambda: em.solenoid_field(n / L, i, length_mm=25)):       # half a size
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("expected ValueError")


def test_conductivity_doubt():
    doubt = em.conductivity_doubt
    for sigma, name in ((5.8e7, None), (1.2e5, None), (5.8e7, "copper"), (4.5e7, "copper"), (5.8, "ABS"), (1e-14, "ABS"), (6e4, "Graphite"),
                        (4, "sea water"), (0.35, "muscle"), (1, "MnZn ferrite"), (1, "NiZn ferrite"), (5, "copper sulphate"), (1e3, "CFRP"),
                        (4, "N87 ferrite"), (4, "TiO2"), (1e-15, "mica"), (200, "PCB ink"), (0.01, None), (1e3, None), (5e3, None), (6e9, None), (6e9, "copper"), (3.7e10, "aluminum")):
        assert doubt(sigma, name) is None, (sigma, name, doubt(sigma, name))
    for sigma, name, words in ((58, None, "MS/m.*sea water"), (5.8, None, "S/m"), (100, None, "IACS"), (1.72e-8, None, "resistivity"),
                               (58, "Cu-ETP", "MS/m"), (58, "C11000", "MS/m"), (58, "6061", "MS/m"), (58, "busbar", "MS/m"), (1.72e-8, "sea water", "resistivity"),
                               (58, "busbars", "MS/m"), (36, "EN AW-6060", "MS/m"), (25, "6061-T6", "MS/m"), (6.9, "niobium", "MS/m"),
                               (1.04, "mercury", "MS/m"), (2.1, "Monel 400", "MS/m"), (4, "N87", "'N87' is no metal, say what it is.*ferrite"),
                               (6e9, "steel-mild", "Steel"), (6e9, "AL6061-T6", "not physical"), (5e11, None, "not physical"), (5e11, "copper", "Copper"), (5.8e12, None, "S/m"),
                               (5.8e5, "copper", "Copper"), (5.8, "AL6061-T6", "S/m"), (5.8e12, "ABS", "S/m")):
        assert re.search(words, doubt(sigma, name) or ""), (sigma, name, doubt(sigma, name))


def test_impossible_fields_and_currents_are_disowned():
    copper = dict(length_mm=100, area_mm2=10, conductor="copper")
    n = 20000
    for r in (em.dc_resistance(**copper), em.dc_resistance(**copper, voltage_v=0.01), em.skin_depth(1e4, conductor="steel-mild"),
              em.wire_field(2000, 5), em.wire_field(-10, 1), em.solenoid_field(n, 100), em.solenoid_field(n, 2, mu_r=25)):
        assert r["valid_range_ok"] is True, r
    for words, r in (("A/mm2", em.dc_resistance(**copper, voltage_v=48)), ("Copper", em.dc_resistance(**copper, conductivity_s_m=5.8e5)),
                     ("S/m", em.skin_depth(1e4, 58)), ("inside the wire", em.wire_field(-2000, 0.05)),
                     ("knee", em.solenoid_field(n, -2, mu_r=28)), ("not physical", em.solenoid_field(n, 1e5))):
        assert r["valid_range_ok"] is False and any(words in w for w in r["warnings"]), (words, r)


def test_conductors_that_are_no_metal_at_room_temperature():
    sea = em.skin_depth(1e4, 4.0, conductor="sea water")
    assert sea["valid_range_ok"] is True and not sea["warnings"] and abs(sea["skin_depth_m"] - 2.5165) < 1e-3, sea
    # nobody named the soil, so its answer says what it was taken for
    soil = em.skin_depth(1e3, 0.01)
    assert soil["valid_range_ok"] is True and "soil" in soil["warnings"][0], soil
    # copper of residual resistance ratio 100 at 4 K: nothing says how cold it is
    for cold in (em.dc_resistance(1e6, 1.0, 6e9), em.dc_resistance(1e6, 1.0, 6e9, "copper"), em.skin_depth(60, 2.9e9), em.skin_depth(50, 1.7e10)):
        assert cold["valid_range_ok"] is None and "few kelvin" in cold["warnings"][-1], cold
    assert em.skin_depth(1e9, 5.8e9)["valid_range_ok"] is False and "anomalous" in em.skin_depth(1e9, 5.8e9)["warnings"][0]
    assert em.skin_depth(1e11, conductor="copper")["valid_range_ok"] is True      # 0.2 um, 5 free paths


def test_skin_depth_beside_the_displacement_current():
    def exact(f, sigma, eps_r):                       # of a lossy medium
        w, eps = 2 * math.pi * f, eps_r * 8.854e-12
        return 1 / (w * math.sqrt(em.MU_0 * eps / 2 * (math.hypot(1, sigma / (w * eps)) - 1)))
    for name, f, sigma, eps_r, ok in (("sea water", 1e6, 4, 80, True), ("sea water", 1e9, 4, 75, False), ("muscle", 2.45e9, 1.74, 52.7, False),
                                      ("muscle", 1e6, 0.5, 500, True), ("wet soil", 1e5, 0.01, 20, True), ("wet soil", 1e7, 0.01, 20, None),
                                      ("wet soil", 1e8, 0.01, 20, False), ("silicon", 1e9, 5e3, 11.7, True), (None, 1e7, 0.01, 20, None)):
        r = em.skin_depth(f, sigma, conductor=name)
        assert r["valid_range_ok"] is ok and (ok or "displacement current" in " ".join(r["warnings"])), (name, f, r)
        off = r["skin_depth_m"] / exact(f, sigma, eps_r) - 1
        assert abs(off) < 0.06 if ok else off < -0.25, (name, f, off)


def test_a_conductor_whose_name_does_not_say_what_it_is():
    # 58 may be MS/m, so the tool vouches for it neither way; away from the metals' figures it holds
    for name in ("Kupfer", "PCB trace", "BeCu", "rail"):
        for r in (em.dc_resistance(100, 10, 58, name), em.skin_depth(50, 58, conductor=name)):
            assert r["valid_range_ok"] is None and f"'{name}'" in r["warnings"][0] and "MS/m" in r["warnings"][0], r
        assert em.dc_resistance(100, 10, 5.8e7, name)["valid_range_ok"] is True
        assert em.dc_resistance(100, 10, 500, name)["valid_range_ok"] is True


def test_wiring_on_a_chip():
    # 0.02 um2 of copper at 1 MA/cm2, and 1 mA at 0.2 um from such a line
    assert em.dc_resistance(0.1, 2e-8, conductor="copper", voltage_v=0.017)["valid_range_ok"] is True
    assert em.wire_field(1e-3, 2e-4)["valid_range_ok"] is True
    for r in (em.dc_resistance(0.1, 2e-8, conductor="copper", voltage_v=1.7), em.wire_field(1e-3, 2e-5), em.wire_field(2000, 0.3)):
        assert r["valid_range_ok"] is False, r
    assert em.current_doubt(0.2, 2e-5) and not em.current_doubt(0.05, 2e-5)       # a bond wire's worth is held to 5000


def test_what_no_conductor_or_coil_is():
    copper = dict(conductor="copper")
    for r in (em.skin_depth(50, 1.7e6, 1e5), em.skin_depth(1e12, **copper), em.solenoid_field(50, 2, length_mm=25, radius_mm=5),
              em.dc_resistance(1e9, 500, **copper), em.dc_resistance(1e-3, 1e-8, **copper)):
        assert r["valid_range_ok"] is True, r
    for words, r in (("mu_r", em.skin_depth(50, 1.7e6, 1.26e-4)), ("mu_r", em.skin_depth(50, 1.7e6, 1e9)), ("frequency_hz", em.skin_depth(1e19, **copper)),
                     ("displacement", em.skin_depth(1e11, 5.0)), ("of one turn", em.solenoid_field(1, 2, length_mm=100, radius_mm=10)),
                     ("length_mm", em.dc_resistance(1e-7, 1, **copper)), ("area_mm2", em.dc_resistance(1, 1e-12, **copper))):
        assert r["valid_range_ok"] is False and any(words in w for w in r["warnings"]), (words, r)
    nan = math.nan
    for bad in (lambda: em.skin_depth(nan, **copper), lambda: em.skin_depth(50, 1e6, math.inf), lambda: em.dc_resistance(nan, 1, **copper),
                lambda: em.wire_field(1, nan), lambda: em.solenoid_field(1000, 1, length_mm=nan, radius_mm=1)):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("accepted a number that is none")


def test_a_permeability_or_an_area_the_conductor_has_not():
    for metal, mu in (("copper", 100), ("aluminum", 1000), ("AL6061-T6", 2), ("Silver", 2), ("stainless-304", 100)):
        r = em.skin_depth(1e4, conductor=metal, mu_r=mu) if metal != "AL6061-T6" else em.skin_depth(1e4, 2.5e7, mu, metal)
        assert r["valid_range_ok"] is False and "not magnetic" in r["warnings"][0], r
    for metal, mu in (("copper", 1), ("copper", 1.05), ("stainless-304", 5), ("steel-mild", 1), ("steel-mild", 2000)):       # drawn 304, steel past saturation
        assert em.skin_depth(1e4, conductor=metal, mu_r=mu)["valid_range_ok"] is True, (metal, mu)
    assert em.skin_depth(1e4, 1e7, 100)["valid_range_ok"] is True           # nobody named it
    for area in (2.5e-6, 1e-5):                             # 2.5 and 10 mm2 in m2
        r = em.dc_resistance(1000, area, conductor="copper")
        assert r["valid_range_ok"] is False and "area_mm2" in r["warnings"][0] and "m2 would be" in r["warnings"][0], r
    for length, area in ((1000, 1.96e-5), (47, 5e-6), (470, 5e-6)):         # a 5 um filament, Pt1000 and Pt10000 films
        assert em.dc_resistance(length, area, 9.4e6)["valid_range_ok"] is True, (length, area)


def test_heating_doubts():
    steel, copper = (materials.get(n) for n in ("steel-mild", "copper"))
    doubts = em.heating_doubts
    assert doubts(None, 16, steel) == [] == doubts(700, 16, steel) == doubts(1000, 1, steel) == doubts(1050, 1, copper)
    assert "770 C" in doubts(800, 16, steel)[0] and "melted" in doubts(1070, 1, copper)[0]


def test_a_mu_r_that_steel_has_at_that_field():
    # the M-19 curve's own point at 1.4 T, then grain-oriented steel, then neither
    m19 = em.solenoid_field(435.3, 1.0, mu_r=2559)
    assert m19["valid_range_ok"] is True and abs(m19["b_t"] - 1.4) < 0.01, m19
    oriented = em.solenoid_field(40.0, 1.0, mu_r=30000)
    assert oriented["valid_range_ok"] is None and "grain-oriented" in oriented["warnings"][-1], oriented
    assert em.solenoid_field(11.0, 1.0, mu_r=1e5)["valid_range_ok"] is False
    core = {"bodies": [{"name": "core", "mu_r": 1840}]}

    def judged(peak):
        return magnetostatic({**core}, {"bodies": {"core": {"b_peak_t": peak, "saturated_share": 0.8}}})
    assert not judged(1.88)[0] and "grain-oriented" in judged(1.88)[1][0] and "saturated" in judged(2.2)[0][0] and not judged(2.2)[1]


def test_steel_saturates():
    t = bh_curves.saturation_t
    assert t(5000) < t(1000) < t(500) < t(100) and 1.3 < t(5000) < 1.5 and 1.9 < t(100) < 2.3, [t(m) for m in (5000, 1000, 500, 100)]
    assert t(2) == math.inf
    with tempfile.TemporaryDirectory() as d:
        def doubts(**kw):
            return em.write_induction_heating_case(d, heat_duration_s=0.01, **kw)["doubts"]
        assert doubts(conductor="steel-mild", h_surface_a_m=1000) == [] == doubts(conductor="copper", h_surface_a_m=1e5)
        assert doubts(conductor="steel-mild", h_surface_a_m=1e5, mu_r=12) == []       # the effective mu_r it is told to use
        assert "saturates" in doubts(conductor="steel-mild", h_surface_a_m=1e5)[0]
        # copper is only the default conductor: a sigma given beside it is taken at its word
        assert em.write_skin_effect_case(d, frequency_hz=1e4, conductivity_s_m=1e6)["oracle"]["valid_range_ok"]


def test_named_conductor_brings_its_whole_card():
    # mild steel at 10 kHz: delta = sqrt(2/(w mu0 mu_r sigma)) with the card's mu_r = 100
    r = em.skin_depth(1e4, conductor="steel-mild")
    want = math.sqrt(2 / (2 * math.pi * 1e4 * 4e-7 * math.pi * 100 * 6.99e6))
    assert abs(r["skin_depth_m"] / want - 1.0) < 1e-9 and r["warnings"], r
    assert em.skin_depth(1e4, conductor="steel-mild", mu_r=1)["mu_r"] == 1
    # aluminium heats as aluminium: dT = w^2 sigma A0^2 delta t / (4 rho cp L), L = 5.3 delta
    with tempfile.TemporaryDirectory() as d:
        b = em.write_induction_heating_case(d, conductor="aluminum", heat_duration_s=0.01)
        w = 2 * math.pi * 1e4
        dt = w * w * 3.77e7 * 1e-6 / 4 * 0.01 / (2700 * 897 * 5.3)
        assert abs(b["dt_mean_exact_k"] / dt - 1.0) < 1e-6, (b, dt)
        # the same drive said as a surface field: H0 = A0 sqrt(2) / (mu0 delta)
        h0 = 1e-3 * math.sqrt(2) / (4e-7 * math.pi * b["oracle"]["skin_depth_m"])
        c = em.write_induction_heating_case(d, conductor="aluminum", heat_duration_s=0.01,
                                            h_surface_a_m=h0)
        assert abs(c["p_area_w_m2"] / b["p_area_w_m2"] - 1.0) < 1e-9


def test_fit_decay_length_recovers_synthetic_delta():
    delta = 0.0093459
    pts = [(x, 1e-3 * complex(math.cos(-x / delta), math.sin(-x / delta))
            * math.exp(-x / delta)) for x in [i * delta / 20 for i in range(80)]]
    fit = em.fit_decay_length(pts, 0.5 * delta, 2.5 * delta)
    assert abs(fit["decay_length_m"] / delta - 1.0) < 1e-9, fit
    assert abs(fit["phase_length_m"] / delta - 1.0) < 1e-9, fit
    # a non-decaying profile is rejected
    flat = [(x, complex(1.0, 0.0)) for x in [i * 1e-3 for i in range(40)]]
    try:
        em.fit_decay_length(flat, 0.0, 0.05)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for a non-decaying profile")


def test_oracle_validation():
    for bad in (
        lambda: em.skin_depth(0.0, conductor="copper"),
        lambda: em.skin_depth(50.0),                            # no σ at all
        lambda: em.skin_depth(50.0, conductor="unobtainium"),
        lambda: em.dc_resistance(0.0, 1.0, conductor="copper"),
        lambda: em.dc_resistance(10.0, 1.0, conductivity_s_m=-1.0),
        lambda: em.wire_field(1.0, 0.0),
        lambda: em.solenoid_field(0.0, 1.0),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


# --- case structure ---------------------------------------------------------------

def test_rect_mesh_has_true_boundary_parents():
    files = em.rect_mesh_files(10, 4, 0.1, 0.02)
    header = files["mesh.header"].split("\n")[0].split()
    assert header == ["55", "40", "8"], header                # 11x5 nodes, 10x4 elems
    for ln in files["mesh.boundary"].strip().splitlines():
        f = ln.split()
        parent = int(f[2])
        assert 1 <= parent <= 40, f"bad parent {parent}"      # a real bulk element
        # tag 1 parents are the first column (i=0), tag 2 the last (i=nx-1)
        if f[1] == "1":
            assert (parent - 1) % 10 == 0, ln
        else:
            assert parent % 10 == 0, ln


def test_dc_and_skin_sif_structure():
    dc = mb.body_field_sif("current", materials=[{"sigma": 5.8e7}], conditions=[
        {"tags": [1], "voltage_v": 0.001}, {"tags": [2], "current_a": 2.0, "area_m2": 4e-4}])
    for token in ("StatCurrentSolver", "Electric Conductivity = 58000000",
                  "Calculate Joule Heating = True", "Potential = 0.001",
                  "Current Density = 5000"):
        assert token in dc, f"missing {token!r}"
    sk = em.skin_slab_sif(frequency_hz=50.0, conductivity_s_m=5.8e7, mu_r=1.0)
    for token in ("MagnetoDynamics2DHarmonic", "Frequency = 50",
                  "Potential Re = 0.001", "Polyline Divisions(1) = 100",
                  "Relative Permeability = 1"):
        assert token in sk, f"missing {token!r}"


def test_case_writers_and_oracles():
    with tempfile.TemporaryDirectory() as d:
        built = em.write_skin_effect_case(d)
        # the slab spans `depths` skin depths
        assert abs(built["length_m"] - 5.3 * built["oracle"]["skin_depth_m"]) < 1e-12
        try:
            em.write_skin_effect_case(d, depths=2.0)
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError for depths < 3")


# --- solver-backed gates ------------------------------------------------------------

def test_dc_conduction_is_machine_exact():
    """StatCurrentSolver through the body deck on the meshed 20 mm cube: resistance, current
    and Joule power land on R = L/(σ·A) for both ways of driving it."""
    if skip_heavy("Elmer EM"):
        return
    grid = solvers.is_available("elmer") and solvers.sibling_bin(
        solvers.find_solver("elmer")["path"], "ElmerGrid", "elmer")
    if not grid or not solvers.solver_file_exists("elmer", grid):
        print("    SKIP — ElmerSolver/ElmerGrid not installed")
        return
    fixture = Path(__file__).resolve().parent / "fixtures" / "box20_coarse.unv"
    want = 0.02 / (5.8e7 * 4e-4)
    for drive in ({"voltage_v": 0.001}, {"current_a": 100.0, "area_m2": 4e-4}):
        conditions = [{"tags": [1], **drive}, {"tags": [2], "voltage_v": 0.0}]
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(fixture, os.path.join(d, "body.unv"))
            for argv in ([grid] + mb.elmergrid_cmd("body.unv", "bodymesh")[1:],
                         [solvers.find_solver("elmer")["path"], "case.sif"]):
                names = mb.mesh_name_map(d, "bodymesh")
                deck = [dict(c, tags=[names.get(f"Face{t}", t) for t in c["tags"]]) for c in conditions]
                with open(os.path.join(d, "case.sif"), "w", encoding="utf-8") as f:
                    f.write(mb.body_field_sif("current", materials=[{"sigma": 5.8e7}], conditions=deck))
                proc = subprocess.run(solvers.solver_argv("elmer", argv, d), cwd=d,
                                      capture_output=True, text=True)
                assert proc.returncode == 0, proc.stdout[-800:]
            got = mb.parse_field_scalars(d, "current", conditions)
        assert abs(got["resistance_ohm"] / want - 1.0) < 1e-4, (drive, got, want)
        assert abs(got["joule_w"] / (got["current_a"] ** 2 * want) - 1.0) < 1e-4, (drive, got)


def test_skin_effect_decays_at_the_exact_skin_depth():
    """MagnetoDynamics2DHarmonic on the slab: the complex A(x) e-folding length
    matches δ = √(2/(ωμσ)) in BOTH magnitude and phase (measured 0.1 % live;
    gate 2 %)."""
    if skip_heavy("Elmer EM"):
        return
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    with tempfile.TemporaryDirectory() as d:
        built = em.write_skin_effect_case(d)
        proc = subprocess.run(solvers.solver_argv("elmer", [solvers.find_solver("elmer")["path"], built["sif"]], d),
                              cwd=d, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stdout[-800:]
        pts = em.parse_line_profile(d, built["line_file"])
        assert pts and len(pts) > 50, "no line profile written"
        delta = built["oracle"]["skin_depth_m"]
        fit = em.fit_decay_length(pts, 0.5 * delta, 2.5 * delta)
        assert 0.98 < fit["decay_length_m"] / delta < 1.02, (fit, delta)
        assert 0.98 < fit["phase_length_m"] / delta < 1.02, (fit, delta)
        print(f"    skin effect: decay {fit['decay_length_m'] / delta:.4f}, "
              f"phase {fit['phase_length_m'] / delta:.4f} of exact delta")



# --- B5: coupled induction heating (case gen always; Elmer gate when present) ---

def test_induction_heating_power_identity():
    # P'' = omega^2*sigma*A0^2*delta/4 must equal R_s*|H0|^2/2 with
    # H0 = A0*sqrt(2)/(mu*delta) — two routes to the same exact dissipation
    import math
    f, sigma, mu_r, a0 = 1.0e4, 5.96e7, 1.0, 1.0e-3
    p1 = em.induction_heating_power(f, sigma, mu_r, a0)
    orc = em.skin_depth(f, conductivity_s_m=sigma, mu_r=mu_r)
    delta = orc["skin_depth_m"]
    mu = mu_r * 4e-7 * math.pi
    h0 = a0 * math.sqrt(2.0) / (mu * delta)
    rs = 1.0 / (sigma * delta)
    p2 = rs * h0 ** 2 / 2.0
    assert abs(p1 / p2 - 1) < 1e-9, (p1, p2)
    # at fixed A0, H0 ~ sqrt(f) so P'' ~ f^(3/2): 4x frequency -> 8x dissipation
    p4 = em.induction_heating_power(4 * f, sigma, mu_r, a0)
    assert abs(p4 / p1 - 8.0) < 1e-6


def test_induction_heating_case_structure():
    d = tempfile.mkdtemp(prefix="indheat_gen_")
    built = em.write_induction_heating_case(d)
    sif = open(os.path.join(d, built["sif"]), encoding="utf-8").read()
    assert "MagnetoDynamicsCalcFields" in sif and "Joule Heat = Logical True" in sif
    assert "Transient" in sif and "Before Simulation" in sif
    assert built["dt_mean_exact_k"] > 0 and built["p_total_w_m"] > 0
    for bad in (
        lambda: em.write_induction_heating_case(tempfile.mkdtemp(), depths=2.0),
        lambda: em.write_induction_heating_case(tempfile.mkdtemp(),
                                                heat_duration_s=0),
        lambda: em.write_induction_heating_case(tempfile.mkdtemp(), n_steps=1),
    ):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")
    assert em.parse_induction_scalars(tempfile.mkdtemp()) is None


def test_induction_heating_solve_closes_energy_balance():
    if skip_heavy("Elmer EM"):
        return
    if not solvers.is_available("elmer"):
        print("    SKIP — ElmerSolver not installed")
        return
    d = tempfile.mkdtemp(prefix="indheat_live_")
    built = em.write_induction_heating_case(d)
    binary = solvers.find_solver("elmer")["path"]
    proc = subprocess.run(solvers.solver_argv("elmer", [binary, built["sif"]], d), cwd=d,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout[-500:]
    r = em.parse_induction_scalars(d, built["scalars"])
    assert r is not None and r["eddy_power_w_m"] is not None, r
    # gate 1: solved eddy-current power vs the exact R_s|H0|^2/2 (live 1.0003)
    joule_ratio = r["eddy_power_w_m"] / built["p_total_w_m"]
    assert abs(joule_ratio - 1) < 0.03, joule_ratio
    # gate 2: adiabatic energy balance dT = P*t/(m*cp) (live 1.005)
    balance = r["t_mean_final_k"] / built["dt_mean_exact_k"]
    assert abs(balance - 1) < 0.05, balance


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
