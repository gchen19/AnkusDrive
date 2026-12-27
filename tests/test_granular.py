"""
Granular / powder discrete-element mechanics via YADE — oracle-gated (issue #92).

Two tiers, mirroring every other family in the suite:

  Pure-oracle toys (always run, no solver) — the closed-form correlation anchors
  in ankusdrive_analysis/granular.py (these are CORRELATIONS, not exact theory, so
  the gate is a BAND, never a fake "exact"):
    - test_packing_oracle    : RCP φ≈0.637 in band 0.60–0.66, below crystalline
                               FCC/HCP 0.7405, above random-loose 0.555
    - test_beverloo_oracle   : W ∝ (D−k·d)^2.5; the recovered two-point exponent
                               is exactly 2.5 (granular), NOT the Torricelli 2.0
    - test_repose_oracle     : θ ≈ atan(μ) rises monotonically with friction
    - test_oracle_negatives  : two-sided — bad regime / closed orifice / μ→steep

  Live YADE solves (skip when the `yade` executable is absent) — each gated on a
  BANDED anchor, the strongest being:
    - test_dem_pack_live     : a poured monodisperse pile settles to a random
                               close-packing fraction inside 0.58–0.68 (the honest
                               RCP band), well short of the crystalline 0.74
    - test_dem_repose_monotone_live (optional, env ANKUSDRIVE_DEM_FULL=1): a higher-
                               friction pile reposes steeper than a low-friction one

YADE is GPL-3.0 and is driven ONLY out-of-process via the `yade` executable
running ankusdrive/dem_gpl_runner.py (sentinel-JSON over stdin/stdout) — the test
shells out exactly the way ankusdrive.worker._run_dem_gpl does, so it never imports
YADE in this process.

Run:  python3 tests/test_granular.py   (host-side subprocess mgmt is stdlib)
"""
import json
import math
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import solvers  # noqa: E402
from ankusdrive.analysis import granular as g  # noqa: E402
from tests.heavy_solve import skip_heavy  # noqa: E402

RUNNER = REPO / "ankusdrive" / "dem_gpl_runner.py"


def _yade_exec():
    """Resolve the `yade` executable the same way the worker does: ANKUSDRIVE_YADE /
    ANKUSDRIVE_YADE_PATH → ~/opt/yade/bin/yade → the solver registry (PATH/dirs).
    Returns the path or None."""
    if solvers.routes_through_container("yade"):   # #419: in-container discovery only
        return solvers.find_solver("yade").get("path")
    for env in ("ANKUSDRIVE_YADE", "ANKUSDRIVE_YADE_PATH"):
        if (v := os.environ.get(env)) and Path(v).is_file():
            return v
    cand = Path(os.path.expanduser("~/opt/yade/bin/yade"))
    if cand.is_file():
        return str(cand)
    return solvers.find_solver("yade").get("path")


def _run_yade(problem, timeout=600):
    """Drive the GPL DEM runner out-of-process and parse the sentinel JSON —
    the test twin of ankusdrive.worker._run_dem_gpl."""
    exe = _yade_exec()
    assert exe, "yade executable not resolvable"
    runner = solvers.stage_runner("yade", str(RUNNER))
    proc = subprocess.run(solvers.solver_argv("yade", [exe, "-x", "-n", runner], stdin=True),
                          input=json.dumps(problem), capture_output=True,
                          text=True, timeout=timeout)
    _, _, rest = proc.stdout.partition("@@JSON@@")
    body, _, _ = rest.partition("@@END@@")
    assert body, (f"dem_gpl_runner produced no JSON (rc={proc.returncode}); "
                  f"stderr tail: {proc.stderr[-500:]}")
    return json.loads(body)


def _yade_available():
    return _yade_exec() is not None


# --- pure-oracle toys (no solver) ---------------------------------------------

def test_packing_oracle():
    """Random close packing closed form: monodisperse RCP φ≈0.637 sits in the
    poured band 0.60–0.66, strictly below the crystalline FCC/HCP π/√18≈0.7405 and
    strictly above random-loose ≈0.555. Void fraction is the complement."""
    rcp = g.packing_fraction("random_close")
    assert rcp["fidelity"] == "correlation", rcp
    lo, hi = rcp["band"]
    assert lo <= rcp["packing_fraction"] <= hi, rcp
    assert abs(lo - 0.60) < 1e-9 and abs(hi - 0.66) < 1e-9, rcp["band"]
    assert abs(rcp["void_fraction"] - (1 - rcp["packing_fraction"])) < 1e-6

    fcc = g.packing_fraction("fcc")["packing_fraction"]
    rlp = g.packing_fraction("random_loose")["packing_fraction"]
    assert rlp < rcp["packing_fraction"] < fcc, (rlp, rcp["packing_fraction"], fcc)
    assert abs(fcc - 0.74048) < 1e-3, fcc          # Kepler limit
    # coordination margin: RCP ~6 contacts/sphere is in-band, 12 (crystal) is not
    assert g.packing_fraction("random_close", coordination=6)["coordination_ok"]
    assert not g.packing_fraction("random_close", coordination=12)["coordination_ok"]
    print(f"    packing: RCP φ={rcp['packing_fraction']} band {rcp['band']} "
          f"(RLP {rlp} < RCP < FCC {fcc:.4f})")


def test_pack_band_gate():
    """#471: dem_pack_submit's in_band judges the wall-free BULK φ, not the
    whole-bed φ that loose wall/surface layers deflate. The issue's default-run
    numbers (whole 0.502, bulk 0.602) must pass; a bed too small to have a bulk
    region (bulk None) falls back to the whole-bed φ; a bulk φ out of band fails
    even when the whole-bed φ happens to sit inside it."""
    band = g.packing_fraction("random_close")["band"]
    got = g.pack_band_gate(0.50191, 0.602349, band)
    assert got == {"in_band": True, "gated_on": "packing_fraction_bulk",
                   "gated_fraction": 0.602349}, got
    shallow = g.pack_band_gate(0.50191, None, band)
    assert shallow["gated_on"] == "packing_fraction" and not shallow["in_band"], shallow
    assert g.pack_band_gate(0.62, None, band)["in_band"]
    loose_bulk = g.pack_band_gate(0.62, 0.55, band)
    assert not loose_bulk["in_band"] and loose_bulk["gated_fraction"] == 0.55, loose_bulk
    print(f"    pack gate: bulk 0.602 in {band} (whole-bed 0.502 would fail); "
          f"no bulk → whole-bed fallback")


def test_bulk_fraction_measures_volume_not_centres():
    """A simple cubic lattice fills pi/6 = 0.5236 of any region, FCC pi/sqrt(18) = 0.7405.
    The inset leaves whole lattice cells, or an ordered bed would show its partial layers."""
    r, n = 0.004, 14
    sc = [[(i - (n - 1) / 2) * 2 * r, (j - (n - 1) / 2) * 2 * r, r + 2 * r * k, r]
          for i in range(n) for j in range(n) for k in range(n)]
    got = g.bulk_fraction(sc, [2 * r * n] * 2, inset_radii=3)
    assert abs(got - math.pi / 6) < 0.003, got
    a = 2 * math.sqrt(2) * r
    fcc = [[(i + u) * a - 5 * a, (j + v) * a - 5 * a, r + (k + w) * a, r]
           for i in range(10) for j in range(10) for k in range(10)
           for u, v, w in ((0, 0, 0), (.5, .5, 0), (.5, 0, .5), (0, .5, .5))]
    got = g.bulk_fraction(fcc, [10 * a, 10 * a], inset_radii=a / r)
    assert abs(got - math.pi / math.sqrt(18)) < 0.012, got
    assert g.bulk_fraction([p for p in sc if p[2] < 6 * r], [2 * r * n] * 2) is None     # no middle to measure


def test_poured_band_follows_friction():
    smooth, rough = (g.packing_fraction("poured", friction_coeff=mu) for mu in (0.0, 0.49))
    assert smooth["band"][0] < g.PHI_RCP < smooth["band"][1], smooth
    # sampled on settled beds at 26 degrees: 0.563 and 0.569
    assert rough["band"][0] < 0.563 < 0.569 < rough["band"][1] < 0.61, rough


def test_beverloo_oracle():
    """Beverloo discharge closed form: mass flow W ∝ (D−k·d)^2.5. A two-outlet
    sweep at fixed grain size recovers the flow exponent EXACTLY at the granular
    3-D value 2.5 (in the 2.2–2.8 band), decisively above the Torricelli/fluid
    2.0 of a draining tank — that contrast is the physics gate. Bulk density from
    a Materials-DB card is the solid density rolled down by φ≈0.64."""
    d = 0.004
    w1 = g.beverloo_discharge(0.04, d, bulk_density_kg_m3=1500)
    w2 = g.beverloo_discharge(0.07, d, bulk_density_kg_m3=1500)
    assert w1["flow_exponent"] == 2.5
    assert w2["mass_flow_kg_s"] > w1["mass_flow_kg_s"] > 0
    exp = g.beverloo_exponent(0.04, w1["mass_flow_kg_s"], 0.07,
                              w2["mass_flow_kg_s"], particle_d_m=d)
    assert exp["in_band"] and abs(exp["exponent"] - 2.5) < 1e-6, exp
    assert exp["exponent"] > exp["torricelli_exponent"], exp   # 2.5 > 2.0
    # material card path: bulk = solid·φ_RCP
    card = g.beverloo_discharge(0.04, d, material="Steel-A36")
    assert abs(card["bulk_density_kg_m3"] - 7850 * g.PHI_RCP) < 1.0, card
    print(f"    beverloo: two-outlet exponent {exp['exponent']} in {exp['band']} "
          f"(Torricelli would be {exp['torricelli_exponent']})")


def test_repose_oracle():
    """Angle-of-repose correlation: θ≈atan(μ) rises monotonically with the inter-
    particle friction. The monotonicity helper is the assumption-free gate — a
    higher-μ pile MUST repose steeper than a lower-μ one."""
    lo = g.angle_of_repose(0.2)
    hi = g.angle_of_repose(0.7)
    assert hi["repose_deg"] > lo["repose_deg"] > 0, (lo, hi)
    assert lo["band"][0] <= lo["repose_deg"] <= lo["band"][1], lo
    mono = g.repose_increases_with_friction(0.2, lo["repose_deg"],
                                            0.7, hi["repose_deg"])
    assert mono["monotone"] and mono["delta_deg"] > 0, mono
    print(f"    repose: μ=0.2→{lo['repose_deg']:.1f}°, μ=0.7→{hi['repose_deg']:.1f}° "
          f"(Δ={mono['delta_deg']:.1f}°, monotone)")


def test_oracle_negatives():
    """Two-sided guards: an unknown regime raises; a closed orifice (D−k·d≤0)
    yields zero flow + a warning; a flat pile is NOT monotone-up under equal
    friction; high μ trips the plateau warning."""
    for bad in ("unknown_regime", "bcc"):
        try:
            g.packing_fraction(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for regime {bad!r}")
    # orifice narrower than the empty annulus → no steady flow
    closed = g.beverloo_discharge(0.005, 0.004, bulk_density_kg_m3=1500)
    assert closed["mass_flow_kg_s"] == 0.0 and not closed["valid_range_ok"], closed
    # equal-friction "sweep" is not strictly increasing
    flat = g.repose_increases_with_friction(0.3, 18.0, 0.6, 18.0)
    assert not flat["monotone"], flat
    # the atan correlation flags its own breakdown past μ≈1.2
    assert not g.angle_of_repose(1.5)["valid_range_ok"]
    print("    negatives: bad regime raises; closed orifice→0 flow; "
          "flat sweep not monotone; μ=1.5 plateau-flagged")


def _doubt(r, word=None):
    """Whether the answer is disowned, and for the right reason."""
    assert r["valid_range_ok"] is not bool(r["warnings"]), r
    assert not word or any(word in w for w in r["warnings"]), (word, r["warnings"])
    return not r["valid_range_ok"]


def test_beverloo_disowns_what_no_hopper_holds():
    ok = dict(outlet_m=0.036, particle_d_m=0.006, bulk_density_kg_m3=1400)
    for change, word in (({"outlet_m": 36}, "outlet_m = 36"), ({"outlet_m": 3.1}, "wider"),
                         ({"bulk_density_kg_m3": 1.4}, "bulk_density_kg_m3 = 1.4"),
                         ({"bulk_density_kg_m3": 1.4e6}, "unit"), ({"particle_d_m": 6}, "boulder"),
                         ({"particle_d_m": 4e-5}, "cohesive"), ({"particle_d_m": 6e-5}, "air drag"),
                         ({"outlet_m": 0.3, "particle_d_m": 3e-3, "bulk_density_kg_m3": 15}, "air drag"),
                         ({"bulk_density_kg_m3": 7800, "material": "Steel-A36"}, "Steel-A36"),
                         ({"bulk_density_kg_m3": 300, "material": "Steel-A36"}, "Steel-A36")):
        assert _doubt(g.beverloo_discharge(**{**ok, **change}), word), change
    for change in ({}, {"outlet_m": 3.0, "particle_d_m": 0.4}, {"particle_d_m": 3e-4},
                   {"outlet_m": 0.1, "particle_d_m": 2e-4}, {"outlet_m": 0.00254, "particle_d_m": 1e-4, "bulk_density_kg_m3": 3000},
                   {"bulk_density_kg_m3": 12},
                   {"bulk_density_kg_m3": 11000}, {"bulk_density_kg_m3": 4700, "material": "Steel-A36"}):
        assert not _doubt(g.beverloo_discharge(**{**ok, **change})), change
    pair = dict(outlet1_m=0.036, flow1_kg_s=0.3, particle_d_m=0.004)
    assert _doubt(g.beverloo_exponent(**pair, outlet2_m=0.038, flow2_kg_s=0.36), "apart")
    assert _doubt(g.beverloo_exponent(**pair, outlet2_m=48, flow2_kg_s=9e6), "outlet2_m = 48")
    assert _doubt(g.beverloo_exponent(**pair, outlet2_m=0.048, flow2_kg_s=700), "same unit")
    assert _doubt(g.beverloo_exponent(**{**pair, "particle_d_m": 0.007}, outlet2_m=0.048, flow2_kg_s=0.7), "outlet1/grain")
    assert not _doubt(g.beverloo_exponent(0.036, 0.3, 0.048, 0.3 * (48 / 36) ** 1.5))      # a slot: out of band, but a flow
    assert not _doubt(g.beverloo_exponent(**pair, outlet2_m=0.048, flow2_kg_s=0.7))


def test_friction_is_a_coefficient_of_real_grains():
    assert _doubt(g.angle_of_repose(26), "26 degrees is 0.49")
    assert _doubt(g.packing_fraction("poured", friction_coeff=26), "not an angle")
    assert _doubt(g.angle_of_repose(0.6, saturation=0.05), "moisture")
    for mu in (0.0, 0.5, 1.2):
        assert not _doubt(g.angle_of_repose(mu)) and not _doubt(g.packing_fraction("poured", friction_coeff=mu)), mu
    assert not _doubt(g.angle_of_repose(0.6, saturation=0.8))
    assert _doubt(g.repose_increases_with_friction(0.3, 0.40, 0.6, 0.55), "radians")
    assert _doubt(g.repose_increases_with_friction(0.3, 0.40, 0.6, 30), "0.4 degrees")
    assert _doubt(g.repose_increases_with_friction(0.3, 22, 0.6, 95), "90")
    assert _doubt(g.packing_fraction(friction_coeff=26), "not an angle")
    assert _doubt(g.repose_increases_with_friction(17, 22, 31, 30), "mu_high = 31")
    assert not _doubt(g.repose_increases_with_friction(0.3, 22, 0.6, 30))
    assert not _doubt(g.repose_increases_with_friction(0.0, 0.0, 0.05, 1.5))      # nearly frictionless beads do lie flat


def test_nan_is_refused():
    """NaN passes every comparison, and came back as a trusted NaN."""
    nan, flow = float("nan"), dict(outlet_m=0.036, particle_d_m=0.006, bulk_density_kg_m3=1400)
    for call in (*(lambda k=k: g.beverloo_discharge(**{**flow, k: nan}) for k in flow),
                 lambda: g.beverloo_discharge(**flow, g_m_s2=nan), lambda: g.beverloo_exponent(0.036, nan, 0.048, 0.7),
                 lambda: g.angle_of_repose(nan), lambda: g.packing_fraction("poured", friction_coeff=nan),
                 lambda: g.packing_fraction(coordination=nan), lambda: g.repose_increases_with_friction(nan, 22, 0.6, 30),
                 lambda: g.angle_of_repose(float("inf"))):
        try:
            got = call()
        except ValueError as e:
            assert "finite" in str(e), e
        else:
            raise AssertionError(f"accepted: {got}")


_BED = dict(n_spheres=900, radius_m=0.003, box_m=[0.05, 0.05, 0.2], friction_deg=26, young_pa=1e6, density=2600)


def test_dem_grains_must_stay_grains():
    """1e6 Pa is the usual softening and stays; the guard reads the overlap, so a deep bed of
    heavy grains needs a stiffer modulus than a shallow light one."""
    for change in ({}, {"young_pa": 1e7}, {"young_pa": 7e10}, {"friction_deg": 0}, {"friction_deg": 50},
                   {"density": 7850}, {"density": 30}, {"n_spheres": 20000}, {"n_spheres": 100, "young_pa": 1e5},
                   {"n_spheres": 200000, "friction_deg": 0},                 # no deeper than the box
                   {"radius_m": 0.2, "box_m": [3, 3, 9], "young_pa": 1e8}):
        assert g.dem_doubts({**_BED, **change}) == [], (change, g.dem_doubts({**_BED, **change}))
    for change, word in (({"young_pa": 5e4}, "overlap"), ({"friction_deg": 80}, "friction_deg = 80 degrees"),
                         ({"density": 2.6}, "density = 2.6"), ({"density": 2.6e6, "young_pa": 1e10}, "density"),
                         ({"radius_m": 1e-5, "box_m": [2e-4, 2e-4, 1e-3]}, "cohesive"),
                         ({"radius_m": 3, "box_m": [50, 50, 200], "young_pa": 1e9}, "boulder")):
        got = g.dem_doubts({**_BED, **change})
        assert len(got) == 1 and word in got[0], (change, got)
    try:
        g.dem_doubts({**_BED, "young_pa": 210})
    except ValueError as e:
        assert "overlap" in str(e) and "young_pa = 210" in str(e), e
    else:
        raise AssertionError("grains that pass through each other were let through")


def test_a_bed_must_have_come_to_rest():
    nan = float("nan")
    for unbalanced, solid in ((nan, 0.5), (0.06, 0.5), (1.1, 0.2), (0.015, 0.07)):       # the last is a cloud in free fall
        why, notes = g.bed_motion(unbalanced, solid, 0.005, "steps")
        assert "still moving" in why[0] and "`steps`" in why[0] and not notes, (unbalanced, solid)
    # the default bed after its 30000 steps: 0.5632 against 0.5664 once at rest
    why, notes = g.bed_motion(0.0078, 0.516, 0.005, "steps")
    assert not why and "all but settled" in notes[0]
    assert g.bed_motion(0.004, 0.45, 0.005, "steps") == ([], [])


# --- live YADE solves (skip when the yade executable is absent) ----------------

def test_dem_pack_live():
    """REAL YADE settle: pour ~650 monodisperse frictionless spheres into a box and
    let gravity pack them to the random-close-packing limit. Two banded gates,
    BOTH of which a real random pack must pass and a lattice / gas cannot:

      1. the settled solid-volume fraction lands in 0.55–0.68 — the honest RCP band
         (the oracle's 0.60–0.66 point ± a finite-box wall-void margin), DECISIVELY
         below the crystalline FCC/HCP 0.7405;
      2. the mean coordination number is 5–7 — the ≈6 ISOSTATIC signature of a
         random-close pack of frictionless spheres (a gas would be ~0, a lattice
         ~12).

    Frictionless because micro-friction freezes a poured pack at the looser
    random-LOOSE limit (~0.55); the frictionless settle is the textbook route to
    the RCP point the oracle headlines."""
    if skip_heavy("YADE DEM"):
        return
    if not _yade_available():
        print("    SKIP — yade executable not found (set ANKUSDRIVE_YADE)")
        return
    orc = g.packing_fraction("random_close")
    res = _run_yade({"problem": "pack", "n_spheres": 800, "radius_m": 0.004,
                     "box_m": [0.06, 0.06], "friction_deg": 0.0,
                     "steps": 50000}, timeout=900)
    assert res.get("ok"), res
    phi = res["packing_fraction"]
    n = res["n_settled"]
    z = res.get("mean_coordination", 0)
    assert n >= 400, f"too few spheres settled in the bed: {n}"
    # gate 1: honest RCP band (finite box wall-deflates the point a few %)
    assert 0.55 <= phi <= 0.68, (
        f"settled φ={phi:.3f} outside the random-pack band 0.55–0.68 — "
        f"DEM pack is wrong (oracle RCP band {orc['band']})")
    assert phi < g.PHI_FCC_HCP, (
        f"settled φ={phi:.3f} at/above the crystalline 0.7405 — not a random pack")
    # gate 2: isostatic coordination ≈6 (the RCP fingerprint)
    assert 5.0 <= z <= 7.0, (
        f"mean coordination {z:.2f} not at the isostatic ~6 — pack is not RCP "
        f"(gas≈0, FCC≈12)")
    print(f"    dem_pack: YADE settled {n} spheres → φ={phi:.3f} "
          f"(RCP band {orc['band']}, crystal 0.740), coordination {z:.2f} ≈ 6")


def test_dem_flow_live():
    """REAL YADE discharge of 6 mm spheres through a 36 mm hole, against Beverloo with the
    usual constants (C 0.58, k 1.4) at the bed's own bulk density. A separate YADE script
    without artificial damping lands within 15 % of it; with the damping left on, at 0.35."""
    if skip_heavy("YADE DEM"):
        return
    if not _yade_available():
        print("    SKIP — yade executable not found (set ANKUSDRIVE_YADE)")
        return
    res = _run_yade({"problem": "flow", "n_spheres": 900, "radius_m": 0.003,
                     "box_m": [0.05, 0.05, 0.20], "outlet_m": 0.036, "young_pa": 1e6})
    assert res.get("ok"), res
    want = 0.58 * res["bulk_density_kg_m3"] * math.sqrt(9.81) * (0.036 - 1.4 * 0.006) ** 2.5
    ratio = res["mass_flow_kg_s"] / want
    assert 0.75 < ratio < 1.3 and not res["jammed"], (ratio, res["mass_flow_kg_s"], want)
    assert 1200 < res["bulk_density_kg_m3"] < 1600, res["bulk_density_kg_m3"]
    print(f"    dem_flow: {res['mass_flow_kg_s']:.3f} kg/s = {ratio:.2f} of Beverloo")


def test_dem_repose_monotone_live():
    """REAL YADE repose sweep (heavier — opt in with ANKUSDRIVE_DEM_FULL=1): pour two
    piles at low and high inter-particle friction; the high-μ pile must repose
    steeper. The monotone trend is the assumption-free granular gate; here it is
    approximated through the settled packing fraction's sensitivity to friction
    (lower φ at higher friction → a looser, steeper-shouldered pile)."""
    if skip_heavy("YADE DEM"):
        return
    if not _yade_available():
        print("    SKIP — yade executable not found")
        return
    if os.environ.get("ANKUSDRIVE_DEM_FULL") != "1":
        print("    SKIP — set ANKUSDRIVE_DEM_FULL=1 to run the live repose sweep")
        return
    common = {"problem": "pack", "n_spheres": 600, "radius_m": 0.004,
              "box_m": [0.05, 0.05], "steps": 40000}
    lo = _run_yade({**common, "friction_deg": 10.0}, timeout=600)
    hi = _run_yade({**common, "friction_deg": 35.0}, timeout=600)
    assert lo.get("ok") and hi.get("ok"), (lo, hi)
    # higher friction packs LOOSER (lower φ) — the structural signature of a
    # steeper-reposing, more frictional powder
    assert hi["packing_fraction"] <= lo["packing_fraction"] + 0.005, (
        f"high-μ φ={hi['packing_fraction']:.3f} should be ≤ low-μ "
        f"φ={lo['packing_fraction']:.3f} — friction did not loosen the pack")
    print(f"    dem_repose: μ-low φ={lo['packing_fraction']:.3f} ≥ "
          f"μ-high φ={hi['packing_fraction']:.3f} (more friction → looser pack)")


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
            print(f"  FAIL {name:42s} ({time.time() - t:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:42s} ({time.time() - t:.2f}s)")
    print()
    if failures:
        print(f"== {len(failures)}/{len(_discover())} failed  ({time.time() - t0:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(_discover())}/{len(_discover())} passed  ({time.time() - t0:.1f}s) ==")


if __name__ == "__main__":
    main()
