"""Topology optimization, parametric search and granular flow: what an engineer asks of them.

References: closed forms (Euler, Timoshenko, Hagen-Poiseuille, SDOF response), linearity, exact
cell counts, published results (88-line SIMP, Roache's GCI example), a separate sparse SIMP code
and separate YADE scripts. None is the tool under test.
"""
import math


def _res(r):
    """The solver's output of a job or an inline reply; a failure as {'__error__': text}."""
    if not isinstance(r, dict) or "__error__" in r:
        return r if isinstance(r, dict) else {"__error__": str(r)}
    if r.get("status") == "failed":
        return {"__error__": r.get("error") or "failed"}
    return r["result"] if isinstance(r.get("result"), dict) else r


def _topo(m, **a):
    return _res(m.job("topology_optimize_submit", timeout=100, **a))


def _flat(d):
    return [v for row in d for v in _flat(row)] if isinstance(d, list) else [d]


# --- topology ---------------------------------------------------------------------

def mbb(m):
    nx, ny = 60, 20
    r = _topo(m, nelx=nx, nely=ny, keep_fraction=0.5, penal=3.0, rmin=2.4, max_iter=200,
              load=[1, -1.0], fixed_dofs=[2 * j for j in range(ny + 1)] + [2 * (nx + 1) * (ny + 1) - 1])
    return r if "__error__" in r else {"compliance": r["compliance"], "mass": r["mass_fraction"]}


def newtons(dim):
    def run(m):
        grid = {"nelx": 16, "nely": 8, "keep_fraction": 0.4, "max_iter": 25}
        if dim == 3:
            grid["nelz"] = 2
            one, big = ({"loads": [[16, 4, 1, "y", -f]]} for f in (1.0, 1e5))
        else:
            one, big = ({"load": [2 * (9 * 16 + 4) + 1, -f]} for f in (1.0, 1e5))
        a, b = _topo(m, **grid, **one), _topo(m, **grid, **big)
        if "__error__" in a or "__error__" in b:
            return a if "__error__" in a else b
        return {"mass_fraction": b["mass_fraction"],
                "compliance_ratio_over_F2": b["compliance"] / a["compliance"] / 1e10}
    return run


def keep_out_2d(m):
    r = _topo(m, nelx=30, nely=10, keep_fraction=0.4, max_iter=15, keep_out=[[10, 20, 0, 5, 0, 1]])
    if "__error__" in r:
        return r
    rows = r["density"][5:]                          # the lower half: row 0 is the top
    return {"most_material_in_keep_out": max(v for row in rows for v in row[10:20])}


def two_cases(m):
    n = 20
    r = _topo(m, nelx=n, nely=n, keep_fraction=0.4, max_iter=100,
              load_cases=[{"loads": [[n, n, "y", 1.0]]}, {"loads": [[n, 0, "y", -1.0]]}])
    return r if "__error__" in r else dict(zip(("up", "down"), r["compliance_per_case"]))


def one_fixed_node(m):
    return _topo(m, nelx=10, nely=5, nelz=2, keep_fraction=0.4, max_iter=10, fixed_nodes=[[0, 0, 0]])


def load_in_void(m):
    return _topo(m, nelx=10, nely=5, nelz=2, keep_fraction=0.4, max_iter=10,
                 keep_out=[[8, 10, 0, 5, 0, 2]])


def edge_contact(m):
    m.call("new_document", name="ring")
    s = m.call("topology_to_solid", density=[[[1, 1, 1], [1, 0, 1], [1, 1, 0]]], cell_mm=5.0)
    if "__error__" in s:
        return s
    c = m.call("check_shape", handle=s["handle"])
    return {"valid": int(bool(c.get("valid"))), "watertight": int(bool(c.get("watertight_solid"))),
            "volume_over_cells": s["volume"] / (125.0 * s["solid_cells"])}


def volume_kept(m):
    m.call("new_document", name="kept")
    j = m.job("topology_optimize_submit", timeout=60, nelx=30, nely=10, keep_fraction=0.3, max_iter=60)
    r = _res(j)
    if "__error__" in r:
        return r
    s = m.call("topology_to_solid", job_id=j["job_id"], cell_mm=2.0, thickness_mm=5.0)
    if "__error__" in s:                             # a server that takes only the grid
        s = m.call("topology_to_solid", density=r["density"], cell_mm=2.0, thickness_mm=5.0)
    return s if "__error__" in s else {"volume_mm3": s["volume"]}


# --- parametric search -------------------------------------------------------------

def _column(length, sy, load=None):
    c = {"length_mm": length, "width_mm": "$w", "height_mm": "$h", "youngs_gpa": 210, "yield_mpa": sy}
    return {**c, "load_n": load} if load else c


def _opt(m, **a):
    return _res(m.job("optimize_submit", timeout=100, **a))


def lightest_column(m):
    c = _column(1500, 250, 20000)
    r = _opt(m, variables=[{"name": n, "min": 10, "max": 60, "start": s} for n, s in (("w", 55), ("h", 20))],
             objective={"tool": "beam_buckling", "metric": "area_mm2", "conditions": c},
             constraints=[{"name": "sf", "tool": "beam_buckling", "metric": "safety_factor",
                           "conditions": c, "limit": {"min": 2.0}}], budget={"max_evals": 200})
    return r if "__error__" in r else {"area_mm2": r["best_value"], "proven": int(r["proven"])}


def strongest_stub(m):
    c = _column(1000, 355)
    r = _opt(m, variables=[{"name": n, "min": 100, "max": 400, "start": 150} for n in ("w", "h")],
             objective={"tool": "beam_buckling", "metric": "p_cr_n", "sense": "max", "conditions": c},
             constraints=[{"name": "area", "tool": "beam_buckling", "metric": "area_mm2",
                           "conditions": c, "limit": {"max": 40000.0}}], budget={"max_evals": 200})
    if "__error__" in r:
        return r
    p = r["best_params"]
    return {"area_mm2": p["w"] * p["h"], "strength_n": r["best_value"]}


def _stub_strength(side, length, sy=355.0, e=210e3):
    lam = length / (side / math.sqrt(12))            # Johnson: stocky below sqrt(2 pi^2 E / sy)
    return side ** 2 * sy * (1 - sy * lam ** 2 / (4 * math.pi ** 2 * e))


def coarse_mesh_proof(m):
    m.call("new_document", name="cantilever")
    fem = {"length": 500.0, "width": "$b", "height": 80.0, "force": 5000.0, "mesh_size": 20}
    beam = {"length_mm": 500, "width_mm": "$b", "height_mm": 80, "youngs_gpa": 210, "yield_mpa": 250}
    r = _opt(m, variables=[{"name": "b", "min": 15, "max": 40, "start": 30}],
             objective={"tool": "beam_buckling", "metric": "area_mm2", "conditions": beam},
             constraints=[{"name": "defl", "tool": "fem_cantilever_demo", "metric": "max_displacement_mm",
                           "conditions": fem, "limit": {"max": 1.0}}], budget={"max_evals": 14})
    if "__error__" in r:
        return r
    b, h, g = r["best_params"]["b"], 80.0, 210e3 / 2.6
    true = 4 * 5000 * 500 ** 3 / (210e3 * b * h ** 3) + 1.2 * 5000 * 500 / (g * b * h)
    return {"claims_proof_of_a_miss": int(r["proven"] and true > 1.02)}


def misspelled_metric(m):
    c = _column(1500, 250, 20000)
    return _opt(m, variables=[{"name": n, "min": 10, "max": 60} for n in ("w", "h")],
                objective={"tool": "beam_buckling", "metric": "area_mm2", "conditions": c},
                constraints=[{"name": "sf", "tool": "beam_buckling", "metric": "safty_factor",
                              "conditions": c, "limit": {"min": 2.0}}], budget={"max_evals": 30})


def soft_mount(m):
    b = {"tool": "harmonic_response", "metric": "amplification", "conditions": {
        "natural_frequency_hz": "$fn", "damping_ratio": 0.05, "frequency_hz": 50}}
    r = _opt(m, variables=[{"name": "fn", "min": 30, "max": 500}], objective=b,
             constraints=[{"name": "amp", "limit": {"max": 0.7}, **b}], budget={"max_evals": 60})
    return r if "__error__" in r else {"mount_hz": r["best_params"]["fn"], "amplification": r["best_value"]}


def smallest_gear(m):
    m.call("new_document", name="gear")
    r = _opt(m, variables=[{"name": "teeth", "min": 18, "max": 40, "type": "integer", "step": 1}],
             objective={"tool": "mass_properties", "metric": "volume_mm3",
                        "conditions": {"handle": "$handle"}},
             recipe="spur_gear", fixed_inputs={"module_mm": 2}, budget={"max_evals": 12})
    return r if "__error__" in r else {"teeth": r["best_params"]["teeth"]}


def partly_invalid_box(m):
    c = {"shaft_dia_mm": 25, "hub_outer_dia_mm": "$od", "interference_mm": 0.03,
         "engagement_length_mm": 30}
    r = _opt(m, variables=[{"name": "od", "min": 20, "max": 80, "start": 22}],
             objective={"tool": "press_fit_stress", "metric": "hub_hoop_stress_mpa", "conditions": c},
             budget={"max_evals": 40})
    return r if "__error__" in r else {"hub_od_mm": r["best_params"]["od"]}


def pipe_study(m):
    r = _res(m.job("study_submit", variables=[{"name": "d", "values": [4, 5, 6, 8]}],
                   responses=[{"name": "dp", "tool": "cfd_pipe_flow", "metric": "pressure_drop_pa",
                               "conditions": {"diameter_mm": "$d", "length_mm": 500, "mu_pa_s": 0.05,
                                              "flow_rate_lpm": 0.05, "rho_kg_m3": 900}}]))
    if "__error__" in r:
        return r
    return {f"dp_{p['params']['d']}mm": p["responses"]["dp"]["value"] for p in r["points"]}


def misspelled_condition(m):
    return _res(m.job("study_submit", variables=[{"name": "vf", "values": [0.3, 0.5, 0.7]}],
                      responses=[{"name": "c", "tool": "topology_optimize_submit", "metric": "compliance",
                                  "conditions": {"nelx": 20, "nely": 8, "max_iter": 5,
                                                 "keep_fracton": "$vf"}}]))


# --- mesh convergence ----------------------------------------------------------------

def roache(m):
    r = m.call("grid_convergence", values=[0.97050, 0.96854, 0.96178], cell_sizes=[1, 2, 4])
    return r if "__error__" in r else {"order": r["observed_order"], "gci_pct": r["gci_pct"],
                                       "limit": r["extrapolated_value"]}


def corner_stress(m):
    r = m.call("grid_convergence", values=[18.3583, 13.1942, 9.2500], cell_sizes=[1, 2, 4])
    return r if "__error__" in r else {"offers_a_limit": int(r["extrapolated_value"] is not None)}


# --- granular ------------------------------------------------------------------------

def hopper(m):
    r = _res(m.job("dem_flow_submit", timeout=150, n_spheres=900, radius_m=0.003,
                   box_m=[0.05, 0.05, 0.20], outlet_m=0.036, young_pa=1e6))
    if "__error__" in r or not r.get("ok"):
        return r
    return {"flow_kg_s": r["mass_flow_kg_s"]}


def outlet_wider_than_box(m):
    return _res(m.job("dem_flow_submit", timeout=60, n_spheres=100, radius_m=0.003, young_pa=1e6,
                      box_m=[0.05, 0.05, 0.10], outlet_m=0.10, settle_steps=400, flow_steps=2000))


def packing(m):
    r = _res(m.job("dem_pack_submit", timeout=150, n_spheres=650, radius_m=0.004,
                   box_m=[0.06, 0.06], friction_deg=0.5, young_pa=1e6))
    if "__error__" in r or not r.get("ok"):
        return r
    return {"bulk_fraction": r["packing_fraction_bulk"]}


def beverloo(m):
    r = m.call("granular_screen", problem="beverloo", outlet_m=0.036, particle_d_m=0.006,
               bulk_density_kg_m3=1402)
    return r if "__error__" in r else {"flow_kg_s": r["mass_flow_kg_s"]}


_HP = {d: 128 * 0.05 * 0.5 * (0.05 / 60000) / (math.pi * (d / 1000) ** 4) for d in (4, 5, 6, 8)}


def _case(id, problem, run, want, reference, needs=()):
    return {"id": id, "family": "opt_dem", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference}


CASES = [
    _case("topo_mbb", "Stiffest half MBB beam, 60x20 cells, half the material.", mbb,
          {"compliance": [216.79, "0.5%"], "mass": [0.5, 0.001]},
          "separate sparse 88-line SIMP (Andreassen 2011): 216.789 in 103 iterations"),
    _case("topo_newtons_2d", "The same cantilever loaded with 100 kN instead of 1 N keeps 40 % of the material.",
          newtons(2), {"mass_fraction": [0.4, 0.001], "compliance_ratio_over_F2": [1.0, "1%"]},
          "linear elasticity: the layout does not depend on the load, compliance goes as F^2"),
    _case("topo_newtons_3d", "The same, in 3-D.",
          newtons(3), {"mass_fraction": [0.4, 0.001], "compliance_ratio_over_F2": [1.0, "1%"]},
          "linear elasticity, as in 2-D"),
    _case("topo_keep_out_2d", "Lay out a 2-D bracket that leaves a clearance slot empty.", keep_out_2d,
          {"most_material_in_keep_out": [0.0, 1e-9]}, "the slot must be empty"),
    _case("topo_two_load_cases", "A square plate must carry an upward corner load on some days and a "
          "downward one on others.", two_cases, {"up": [37.5, "5%"], "down": [37.5, "5%"]},
          "separate sparse SIMP with two right-hand sides: 37.5 for each"),
    _case("topo_one_fixed_node", "A 3-D part held at a single node.", one_fixed_node, "refuse",
          "one node cannot stop a rigid rotation: there is no static answer"),
    _case("topo_load_in_void", "The load sits in the region kept empty.", load_in_void, "refuse",
          "no material can carry it"),
    _case("topo_solid_edge_contact", "Turn a field with two cells touching along an edge into a body.",
          edge_contact, {"valid": [1, 0], "watertight": [1, 0], "volume_over_cells": [1.0, 1e-6]},
          "cell count times cell volume, and a valid closed B-rep"),
    _case("topo_solid_volume", "Build the body from a design that was asked to keep 30 % of 60 x 20 x 5 mm.",
          volume_kept, {"volume_mm3": [1800.0, 40.0]}, "0.3 x 6000 mm3, within two cells of 20 mm3"),
    _case("opt_lightest_column", "Lightest rectangular steel strut, 1.5 m, 20 kN, safety factor 2.",
          lightest_column, {"area_mm2": [math.sqrt(12 * 40000 * 1500 ** 2 / (math.pi ** 2 * 210e3)), "1%"],
                            "proven": [1, 0]},
          "Euler, square section: side = (12 F S L^2 / (pi^2 E))^(1/4) = 26.87 mm"),
    _case("opt_strongest_within_area", "Strongest S355 stub column with at most 40000 mm2 of section.",
          strongest_stub, {"area_mm2": [40000, "2%"], "strength_n": [_stub_strength(200.0, 1000.0), "2%"]},
          "Johnson's formula on the 200 mm square, which the limit makes the best section"),
    _case("opt_coarse_mesh_is_no_proof", "Narrowest 80 mm deep cantilever that sags 1 mm at most, by FEM.",
          coarse_mesh_proof, {"claims_proof_of_a_miss": [0, 0]},
          "Timoshenko deflection of the section it returns"),
    _case("opt_misspelled_metric", "A safety-factor constraint whose metric name has a typo.",
          misspelled_metric, "refuse", "nothing measured the constraint"),
    _case("opt_soft_mount", "Pick a mount between 30 and 500 Hz that cuts a 50 Hz vibration to 0.7.",
          soft_mount, {"mount_hz": [30, 1.0],
                       "amplification": [1 / math.hypot(1 - (5 / 3) ** 2, 0.1 * 5 / 3), "3%"]},
          "exact single-degree-of-freedom response; the stiff end only reaches 1.01"),
    _case("opt_integer_teeth", "Fewest-volume module 2 spur gear with 18 to 40 teeth.", smallest_gear,
          {"teeth": [18, 0]}, "volume grows with the tooth count"),
    _case("opt_partly_invalid_range", "Size a press-fit hub when the search range starts below the shaft size.",
          partly_invalid_box, {"hub_od_mm": [80, 2]},
          "Lame: hub hoop stress at a fixed interference falls as the hub gets thicker"),
    _case("study_pipe", "Laminar pressure drop of a 0.5 m pipe over four diameters.", pipe_study,
          {f"dp_{d}mm": [v, "0.1%"] for d, v in _HP.items()}, "Hagen-Poiseuille"),
    _case("study_misspelled_condition", "Sweep the kept fraction with its name misspelled.",
          misspelled_condition, "refuse", "the sweep would not vary anything"),
    _case("gci_roache", "Mesh convergence of Roache's published three-grid example.", roache,
          {"order": [1.78617, 1e-4], "gci_pct": [0.103083, 1e-4], "limit": [0.9713, 1e-4]},
          "Roache's worked example, as on the NASA grid-convergence page"),
    _case("gci_singular_corner", "Peak stress at a sharp inner corner on three meshes: what is the converged value?",
          corner_stress, {"offers_a_limit": [0, 0]},
          "Williams: the stress grows without bound, 1.371x per halving"),
    _case("dem_hopper", "Discharge rate of 6 mm beads through a 36 mm hole.", hopper,
          {"flow_kg_s": [0.31, "20%"]},
          "Beverloo at 1380 kg/m3 gives 0.317 kg/s; separate undamped YADE runs of a wider bin 0.278-0.302",
          ["dem"]),
    _case("dem_outlet_wider_than_box", "A 100 mm outlet in a 50 mm box.", outlet_wider_than_box, "refuse",
          "there is no floor to hold a bed", ["dem"]),
    _case("dem_smooth_packing", "Bulk packing of nearly frictionless beads.", packing,
          {"bulk_fraction": [0.637, 0.015]}, "random close packing, 0.637 (Scott and Kilgour)", ["dem"]),
    _case("granular_beverloo", "Hand estimate of the same hopper's flow.", beverloo,
          {"flow_kg_s": [0.58 * 1402 * math.sqrt(9.81) * (0.036 - 1.4 * 0.006) ** 2.5, "0.1%"]},
          "Beverloo's formula by hand"),
]
