"""Topology optimization, parametric search and granular flow: what an engineer asks of them.

References: closed forms (Euler, Timoshenko, Hagen-Poiseuille, SDOF response), linearity, exact
cell counts, published results (88-line SIMP, Roache's GCI example), a separate sparse SIMP code
and separate YADE scripts. None is the tool under test.
"""
import json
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


def _stands(r):
    """1 when every trust field of the answer is true, None when it has none."""
    held = [r[k] for k in ("valid_range_ok", "gated") if k in r]
    return int(all(held)) if held else None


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
    return r if "__error__" in r else {"area_mm2": r["best_value"], "proven": int(r["proven"]), "stands_behind_it": _stands(r)}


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
    r = _res(m.job("study_submit", variables=[{"name": "vf", "values": [0.3, 0.5, 0.7]}],
                   responses=[{"name": "c", "tool": "topology_optimize_submit", "metric": "compliance",
                               "conditions": {"nelx": 20, "nely": 8, "max_iter": 5, "keep_fracton": "$vf"}}]))
    return {"named": int("topology_optimize_submit has no argument 'keep_fracton'" in str(r.get("__error__")))}


# --- mesh convergence ----------------------------------------------------------------

def roache(m):
    r = m.call("grid_convergence", values=[0.97050, 0.96854, 0.96178], cell_sizes=[1, 2, 4])
    return r if "__error__" in r else {"stands_behind_it": _stands(r), "order": r["observed_order"], "gci_pct": r["gci_pct"],
                                       "limit": r["extrapolated_value"]}


def study(values, sizes=(1, 2, 4)):
    return lambda m: m.call("grid_convergence", values=values, cell_sizes=list(sizes))


def level_study(m):
    """A drag that has settled: its last meshes differ in the fourth digit, one of them the wrong way."""
    r = study([1.0520, 1.0523, 1.0519])(m)
    return r if "__error__" in r else {"stands_behind_it": _stands(r), "gci_pct": r["gci_pct"]}


def drag_drifts_apart(m):
    r = study([1.0, 1.04, 1.049])(m)
    return r if "__error__" in r else {"left_open": int(r["valid_range_ok"] is None), "offers_a_limit": int(r["extrapolated_value"] is not None)}


def corner_stress(m):
    r = m.call("grid_convergence", values=[18.3583, 13.1942, 9.2500], cell_sizes=[1, 2, 4])
    return r if "__error__" in r else {"offers_a_limit": int(r["extrapolated_value"] is not None)}


# --- granular ------------------------------------------------------------------------

def hopper(m):
    r = _res(m.job("dem_flow_submit", timeout=150, n_spheres=900, radius_m=0.003,
                   box_m=[0.05, 0.05, 0.20], outlet_m=0.036, young_pa=1e6))
    if "__error__" in r or not r.get("ok"):
        return r
    return {"flow_kg_s": r["mass_flow_kg_s"], "stands_behind_it": _stands(r)}


def outlet_wider_than_box(m):
    return _res(m.job("dem_flow_submit", timeout=60, n_spheres=100, radius_m=0.003, young_pa=1e6,
                      box_m=[0.05, 0.05, 0.10], outlet_m=0.10, settle_steps=400, flow_steps=2000))


def packing(m):
    r = _res(m.job("dem_pack_submit", timeout=150, n_spheres=650, radius_m=0.004,
                   box_m=[0.06, 0.06], friction_deg=0.5, young_pa=1e6))
    if "__error__" in r or not r.get("ok"):
        return r
    return {"bulk_fraction": r["packing_fraction_bulk"], "stands_behind_it": _stands(r)}


def beverloo(m):
    r = m.call("granular_screen", problem="beverloo", outlet_m=0.036, particle_d_m=0.006,
               bulk_density_kg_m3=1402)
    return r if "__error__" in r else {"flow_kg_s": r["mass_flow_kg_s"], "stands_behind_it": _stands(r)}


# --- questions with no answer: out of the model's regime, or in the wrong unit -----------

def screen(problem="beverloo", **a):
    return lambda m: m.call("granular_screen", problem=problem, **a)


def dem(tool, **a):
    return lambda m: m.job(tool, timeout=300, **a)


def submm_column(m):
    c = _column(1500, 250, 20000)
    return m.job("optimize_submit", timeout=100,
                 variables=[{"name": n, "min": 0.01, "max": 0.06} for n in ("w", "h")],
                 objective={"tool": "beam_buckling", "metric": "area_mm2", "conditions": c},
                 constraints=[{"name": "sf", "tool": "beam_buckling", "metric": "safety_factor",
                               "conditions": c, "limit": {"min": 2.0}}], budget={"max_evals": 60})


def _hopper_search(m, low, high, rho=1402):
    flow = {"tool": "granular_screen", "metric": "mass_flow_kg_s", "conditions": {
        "problem": "beverloo", "outlet_m": "$D", "particle_d_m": 0.003, "bulk_density_kg_m3": rho}}
    return m.job("optimize_submit", timeout=100, variables=[{"name": "D", "min": low, "max": high}],
                 objective={**flow, "metric": "outlet_m"},
                 constraints=[{"name": "flow", "limit": {"min": 0.3}, **flow}], budget={"max_evals": 40})


_CUBE = {"tool": "cfd_body_drag", "metric": "drag_force_n", "conditions": {
    "shape": "cube_face_on", "frontal_area_mm2": "$A", "velocity_m_s": 0.001, "fluid": "glycerin-20c"}}


def creeping_cube_search(m):
    return m.job("optimize_submit", timeout=60, variables=[{"name": "A", "min": 50, "max": 400}],
                 objective=_CUBE, budget={"max_evals": 12})


def creeping_cube_limit(m):
    return m.job("optimize_submit", timeout=60, variables=[{"name": "A", "min": 50, "max": 400}],
                 objective={"tool": "beam_buckling", "metric": "area_mm2", "conditions": {
                     "length_mm": 100, "area_mm2": "$A", "i_min_mm4": 400, "youngs_gpa": 210, "yield_mpa": 250}},
                 constraints=[{"name": "drag", "limit": {"max": 1.0}, **_CUBE}], budget={"max_evals": 12})


def creeping_cube_sweep(m):
    return m.job("study_submit", variables=[{"name": "A", "values": [100, 200, 400]}],
                 responses=[{"name": "drag", **_CUBE}], objective={"response": "drag", "sense": "min"})


def spec_on_a_mesh_study(*values):
    """A drag of 1.2 at most, on the finest of three meshes, whose band may be 15 %."""
    def run(m):
        m.call("new_document", name="spec")
        h = m.call("add_primitive", kind="box", w=10, d=10, h=10)["handle"]
        m.call("declare_performance", handle=h, requirements=[
            {"name": "cd", "limit": {"max": 1.2}, "tool": "grid_convergence", "metric": "values.0", "trust": {"band_max_pct": 15},
             "conditions": {"values": list(values), "cell_sizes": [1, 2, 4]}}])
        r = m.call("verify_performance", handle=h)
        return r if "__error__" in r else {"claims_the_spec_is_met": int(r["ok"])}
    return run


def spec_on_a_disowned_drag(m):
    m.call("new_document", name="spec")
    h = m.call("add_primitive", kind="box", w=10, d=10, h=10)["handle"]
    m.call("declare_performance", handle=h, requirements=[
        {"name": "drag", "limit": {"max": 1.0}, **_CUBE, "conditions": {**_CUBE["conditions"], "frontal_area_mm2": 100}}])
    r = m.call("verify_performance", handle=h)
    return r if "__error__" in r else {"claims_the_spec_is_met": int(r["ok"])}


# 5 W into air at 25 C over h = 10: 60 C takes 5/(10 x 35) = 14286 mm2. Is it at one temperature? That needs k and the density.
_SINK = {"tool": "thermal_lumped", "metric": "t_steady_c", "conditions": {
    "power_w": 5, "area_mm2": "$A", "mass_g": 200, "h_conv": 10, "c_p": 900}}
_AREAS = [{"name": "A", "values": [10000, 15000, 20000, 25000]}]


def _sink(solid):
    return {**_SINK, "conditions": {**_SINK["conditions"], **solid}}


def smallest_sink(**solid):
    def run(m):
        r = _res(m.job("optimize_submit", timeout=60, variables=_AREAS, objective={**_sink(solid), "metric": "delta_t_steady_k", "sense": "max"},
                       constraints=[{"name": "t", "limit": {"max": 60}, **_sink(solid)}], budget={"max_evals": 8}))
        return r if "__error__" in r else {"area_mm2": r["best_params"]["A"], "claims_proof": int(r["proven"]),
                                           "stands_behind_it": _stands(r)}
    return run


def coolest_sink(**solid):
    def run(m):
        r = _res(m.job("study_submit", variables=_AREAS, responses=[{"name": "t", **_sink(solid)}],
                       objective={"response": "t", "sense": "min"}))
        return r if "__error__" in r else {"t_c": r["best"]["value"], "stands_behind_it": _stands(r)}
    return run


def _specified_sink(m, solid):
    m.call("new_document", name="spec")
    h = m.call("add_primitive", kind="box", w=100, d=80, h=10)["handle"]
    spec = _sink(solid)
    m.call("declare_performance", handle=h, requirements=[
        {"name": "t", "limit": {"max": 60}, **spec, "conditions": {**spec["conditions"], "area_mm2": 20000}}])
    return h


def spec_on_a_sink(**solid):
    def run(m):
        r = m.call("verify_performance", handle=_specified_sink(m, solid))
        return r if "__error__" in r else {"t_c": r["results"][0]["measured"], "claims_the_spec_is_met": int(r["ok"])}
    return run


def study_of_a_spec(**solid):
    """What verify_performance measured, taken as the response of a study."""
    def run(m):
        r = _res(m.job("study_submit", variables=[{"name": "tier", "values": ["auto", "solver"]}], responses=[
            {"name": "t", "tool": "verify_performance", "metric": "results.0.measured",
             "conditions": {"handle": _specified_sink(m, solid), "tier": "$tier"}}]))
        return r if "__error__" in r else {"t_c": r["responses"]["t"]["max"], "stands_behind_it": _stands(r)}
    return run


def bar(force_n, size=(60, 10, 20), axis=2, trust=False, **a):
    """The stiffest 30 % of a bar held at one end and loaded at the other, through real faces."""
    def run(m):
        m.call("new_document", name="bracket")
        b = m.call("add_primitive", kind="box", w=size[0], d=size[1], h=size[2])["handle"]
        text, ends = m.call("list_faces", handle=b)["text"], {}
        while text := text.lstrip():                    # one JSON text per face
            face, end = json.JSONDecoder().raw_decode(text)
            text = text[end:]
            if abs(face["normal"][0]) > 0.9:
                ends[round(face["centroid"][0])] = face["tag"]
        f = [0.0, 0.0, 0.0]
        f[axis] = -force_n
        r = m.job("topology_optimize_submit", timeout=200, body=b, fixed_faces=[ends[0]],
                  loads=[{"face": ends[size[0]], "force_n": f}], **{"cell_mm": 2.5, "keep_fraction": 0.3, "max_iter": 12, **a})
        if not trust:
            return r
        r = _res(r)
        return r if "__error__" in r else {
            "stands_behind_it": _stands(r), "stress_mpa": r.get("max_von_mises_mpa"),
            "says_strength_is_unchecked": int("not checked" in str(r.get("strength")))}
    return run


def ore_bin(m):
    r = m.call("granular_screen", problem="beverloo", outlet_m=2.0, particle_d_m=0.1, bulk_density_kg_m3=2500)
    return r if "__error__" in r else {"flow_kg_s": r["mass_flow_kg_s"], "stands_behind_it": _stands(r)}


def leaf_spring(m):
    r = m.call("beam_buckling", length_mm=10, width_mm=5, height_mm=0.1, youngs_gpa=190, yield_mpa=1100,
               end_condition="fixed_fixed")
    return r if "__error__" in r else {"p_cr_n": r["p_cr_n"], "stands_behind_it": _stands(r)}


def ruler(m):
    r = m.call("beam_buckling", length_mm=1000, width_mm=30, height_mm=1, youngs_gpa=210, yield_mpa=355)
    return r if "__error__" in r else {"p_cr_n": r["p_cr_n"], "stands_behind_it": _stands(r)}


def fine_sand(m):
    r = m.call("granular_screen", problem="beverloo", outlet_m=0.1, particle_d_m=2e-4, bulk_density_kg_m3=1500)
    return r if "__error__" in r else {"flow_kg_s": r["mass_flow_kg_s"], "stands_behind_it": _stands(r)}


def hopper_search(m):
    r = _res(_hopper_search(m, 0.02, 0.06))
    return r if "__error__" in r else {"outlet_m": r["best_value"], "stands_behind_it": _stands(r),
                                       "claims_proof_inside_the_scatter": int(r["proven"])}


def default_packing(m):
    r = _res(m.job("dem_pack_submit", timeout=300))
    return r if "__error__" in r or not r.get("ok") else {
        "bulk_fraction": r["packing_fraction_bulk"], "stands_behind_it": _stands(r)}


def rough_grains(m):
    r = _res(m.job("dem_pack_submit", timeout=300, n_spheres=400, radius_m=0.004, box_m=[0.05, 0.05],
                   friction_deg=45, young_pa=1e6))
    return r if "__error__" in r or not r.get("ok") else {
        "whole_bed_fraction": r["packing_fraction"], "stands_behind_it": _stands(r)}


_HP = {d: 128 * 0.05 * 0.5 * (0.05 / 60000) / (math.pi * (d / 1000) ** 4) for d in (4, 5, 6, 8)}


def _case(id, problem, run, want, reference, needs=(), **extra):
    return {"id": id, "family": "opt_dem", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference, **extra}


def _invalid(id, kind, problem, run, words, reference, needs=(), **extra):
    return _case(id, problem, run, {"not_trusted": words}, reference, needs, kind=kind, **extra)


REGIME, UNIT, ABSURD = "out-of-regime", "wrong-unit", "implausible-magnitude"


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
                            "proven": [1, 0], "stands_behind_it": [1, 0]},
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
          misspelled_condition, {"named": [1, 0]}, "the sweep would not vary anything"),
    _case("gci_roache", "Mesh convergence of Roache's published three-grid example.", roache,
          {"stands_behind_it": [1, 0], "order": [1.78617, 1e-4], "gci_pct": [0.103083, 1e-4], "limit": [0.9713, 1e-4]},
          "Roache's worked example, as on the NASA grid-convergence page"),
    _case("gci_settled", "Mesh convergence of a drag that moves only in its fourth digit.", level_study,
          {"stands_behind_it": [1, 0], "gci_pct": [0.05, 0.05]}, "0.03 % of noise between the levels is no divergence", fast=True),
    _case("gci_drifting_apart", "Is a drag of 1.049, 1.04 and 1.0 converged? (coarsest mesh first)",
          drag_drifts_apart, {"left_open": [1, 0], "offers_a_limit": [0, 0]}, "The steps grow, 0.009 and then 0.04: no order fits", fast=True),
    _case("spec_on_a_drag_drifting_apart", "Is a drag limit of 1.2 met by that study?", spec_on_a_mesh_study(1.0, 1.04, 1.049),
          {"claims_the_spec_is_met": [0, 0]}, "The next halving may move it by more than the last: no band holds it"),
    _case("gci_creeping", "Is a drag of 1.043, 1.02 and 1.0 converged? (coarsest mesh first)",
          lambda m: (lambda r: {"left_open": int(r["valid_range_ok"] is None)})(study([1.0, 1.02, 1.043])(m)), {"left_open": [1, 0]},
          "Order 0.2: 0.02 / (2^0.2 - 1) = 0.13 is still to come, twice the band of the clamped order", fast=True),
    _case("spec_on_a_settled_drag", "The same limit, on a drag of 1.06, 1.015 and 1.004.", spec_on_a_mesh_study(1.004, 1.015, 1.06),
          {"claims_the_spec_is_met": [1, 0]}, "Second order: the steps shrink fourfold, to a limit of 1.0"),
    _case("gci_dying_oscillation", "Mesh convergence of a lift that reads 0.297, 0.303 and 0.301.", lambda m: (lambda r: {
              "stands_behind_it": _stands(r), "holds_every_level": int(r["gci_pct"] >= 100 * (0.301 - 0.297) / 0.301)})(study([0.301, 0.303, 0.297])(m)),
          {"stands_behind_it": [1, 0], "holds_every_level": [1, 0]},
          "ITTC 7.5-03-01-01: the uncertainty of an oscillating study is taken from the spread of its levels", fast=True),
    _case("gci_nil_by_symmetry", "Mesh convergence of a side force that is 0 on every mesh.",
          lambda m: (lambda r: {"stands_behind_it": _stands(r), "gci_pct": r["gci_pct"]})(study([0, 0, 0])(m)),
          {"stands_behind_it": [1, 0], "gci_pct": [0, 0]}, "three equal answers leave no error, and not an infinite one", fast=True),
    _case("gci_singular_corner", "Peak stress at a sharp inner corner on three meshes: what is the converged value?",
          corner_stress, {"offers_a_limit": [0, 0]},
          "Williams: the stress grows without bound, 1.371x per halving"),
    _case("dem_hopper", "Discharge rate of 6 mm beads through a 36 mm hole.", hopper,
          {"flow_kg_s": [0.31, "20%"], "stands_behind_it": [1, 0]},
          "Beverloo at 1380 kg/m3 gives 0.317 kg/s; separate undamped YADE runs of a wider bin 0.278-0.302",
          ["dem"]),
    _case("dem_outlet_wider_than_box", "A 100 mm outlet in a 50 mm box.", outlet_wider_than_box, "refuse",
          "there is no floor to hold a bed", ["dem"]),
    _case("dem_smooth_packing", "Bulk packing of nearly frictionless beads.", packing,
          {"bulk_fraction": [0.637, 0.015], "stands_behind_it": [1, 0]}, "random close packing, 0.637 (Scott and Kilgour)", ["dem"]),
    _case("granular_beverloo", "Hand estimate of the same hopper's flow.", beverloo,
          {"flow_kg_s": [0.58 * 1402 * math.sqrt(9.81) * (0.036 - 1.4 * 0.006) ** 2.5, "0.1%"],
           "stands_behind_it": [1, 0]},
          "Beverloo's formula by hand"),

    # --- input no tool should answer, worst first; controls last ---
    _invalid("gran_beverloo_outlet_metres", UNIT, "Flow through a 36 mm outlet, typed as 36 into outlet_m.",
             screen(outlet_m=36, particle_d_m=0.006, bulk_density_kg_m3=1402), "outlet_m = 36.*(mm|unit)",
             "36 m is wider than any hopper outlet (mine draw points reach about 3 m); the flow is 1000^2.5 = 3e7 times off",
             fast=True),
    _invalid("opt_hopper_in_mm", UNIT, "Smallest outlet that passes 0.3 kg/s, searched over 20 to 60 mm typed into metres.",
             lambda m: _hopper_search(m, 20, 60), "outlet_m = 2.*(mm|unit)",
             "Beverloo needs 33 mm; a 20 m outlet passes 1e7 times the flow and was called proven", fast=True),
    _invalid("dem_flow_young_too_soft", ABSURD, "Discharge of 6 mm beads whose modulus is 210 Pa (GPa into Pa).",
             dem("dem_flow_submit", n_spheres=300, radius_m=0.003, box_m=[0.05, 0.05, 0.10], outlet_m=0.03,
                 young_pa=210, settle_steps=2000, flow_steps=6000), "overlap",
             "overlap = 2p/E of a diameter, p about 330 Pa under this bed: 3 diameters. Under 1 % is the DEM rule",
             ["dem"]),
    _invalid("gran_beverloo_density_gcm3", UNIT, "Bulk density 1.4 g/cm3 typed into kg/m3.",
             screen(outlet_m=0.036, particle_d_m=0.006, bulk_density_kg_m3=1.4), "bulk_density_kg_m3 = 1.4 .*unit",
             "no granular solid weighs 1.4 kg/m3: foam beads are 10; the flow is 1000 times too small", fast=True),
    _invalid("dem_flow_density_gcm3", UNIT, "Discharge of glass beads with a grain density of 2.6 (g/cm3).",
             dem("dem_flow_submit", n_spheres=300, radius_m=0.003, box_m=[0.05, 0.05, 0.10], outlet_m=0.03,
                 young_pa=1e6, density=2.6, settle_steps=2000, flow_steps=6000), "density = 2.6 .*unit",
             "no solid grain weighs 2.6 kg/m3, and the mass flow goes with the density", ["dem"]),
    _invalid("gci_size_not_a_number", ABSURD, "Error band of a mesh study whose finest cell size is NaN.",
             study([1.0, 1.1, 1.4], [float("nan"), 2, 4]), "cell sizes must be > 0 and finite", "the band came back NaN without a warning", fast=True),
    _invalid("gci_diverging", REGIME, "Error band of a peak stress that reads 200, 240 and 300 MPa as the mesh is refined.",
             study([300, 240, 200]), "DIVERGING.*singularity", "its steps grow, 40 and then 60: there is no limit for a band to be about", fast=True),
    _invalid("gci_oscillating", REGIME, "Error band of a drag that reads 0.9, 1.3 and 1.0 as the mesh is refined.",
             study([1.0, 1.3, 0.9]), "NOT monotone", "an unconverged level; 90 % was handed out as its band", fast=True),
    _invalid("topo_realpart_overstress", REGIME, "Stiffest 30 % of a 60x10x20 steel bar carrying 60 kN at its tip.",
             bar(60000, youngs_gpa=210), "past the strength of every solid",
             "bending alone is 6 F L / (b h^2) = 5400 MPa in the full bar; the strongest steel yields near 2400"),
    _invalid("topo_over_the_given_yield", REGIME, "The same bar in S235 carrying 3 kN.",
             bar(3000, youngs_gpa=210, yield_mpa=235), "past yield",
             "270 MPa of bending in the full bar, more in 30 % of it, against a yield of 235"),
    _invalid("topo_layout_not_formed_yet", REGIME, "The same bar in S355 under 2 kN, a quarter kept, after one iteration.",
             bar(2000, youngs_gpa=210, yield_mpa=355, keep_fraction=0.25, max_iter=1), "past yield",
             "180 MPa in the full bar, 720 with a quarter of it spread evenly; it reported 0 MPa"),
    _invalid("topo_modulus_against_yield", UNIT, "A steel bar of yield 355 MPa whose modulus was typed as 2.1 GPa.",
             bar(100, youngs_gpa=2.1, yield_mpa=355), "yield_mpa = 355 .*modulus",
             "no solid but rubber stretches 17 % before it yields; the deflection is 100 times too large"),
    _invalid("topo_strip_past_small_deflection", REGIME, "Stiffest 40 % of a 100x20x5 nylon strip, 40 N across it.",
             bar(40, size=(100, 20, 5), keep_fraction=0.4, youngs_gpa=2.7), "deflect",
             "the full strip sags F L^3/(3 E I) = 24 mm of its 100 mm and 40 % of it more: not small-deflection theory"),
    _invalid("opt_submm_column", UNIT, "Lightest 1.5 m strut, its width and height searched over 0.01 to 0.06 (m) in mm fields.",
             submm_column, "slender", "a 0.06 mm section 1.5 m long has slenderness 87000; columns stay under 200 (AISC)",
             fast=True),
    _invalid("opt_objective_the_tool_disowns", REGIME, "Smallest drag of a cube creeping through glycerin.",
             creeping_cube_search, "Re = 0\\.0.*(outside|table)", "Re about 0.01; the drag table holds from 1e4", fast=True),
    _invalid("opt_constraint_the_tool_disowns", REGIME, "Smallest section whose creeping-flow drag is under 1 N.",
             creeping_cube_limit, "Re = 0\\.0.*(outside|table)", "the constraint rests on the same table, 1e6 below its range", fast=True),
    _invalid("study_best_the_tool_disowns", REGIME, "Which of three cubes drags least in the same creeping flow.",
             creeping_cube_sweep, "Re = 0\\.0.*(outside|table)", "as above, for every point of the sweep", fast=True),
    _case("spec_the_tool_disowns", "Is a drag spec met, by a drag the tool says is out of its range?",
          spec_on_a_disowned_drag, {"claims_the_spec_is_met": [0, 0]}, "a number its own tool disowns proves nothing"),
    # nobody said what the sink is made of, so its tool leaves open whether it is at one temperature: a number, and no proof
    _case("opt_sink_of_unknown_metal", "Smallest heat sink that holds 5 W under 60 C, its material left out.", smallest_sink(),
          {"area_mm2": [15000, 0], "claims_proof": [0, 0], "stands_behind_it": [0, 0]}, "P/(h dT) = 14286 mm2 by hand, if it is at one temperature", fast=True),
    _case("opt_sink_of_aluminium", "The same, in aluminium.", smallest_sink(k_w_mk=200, density_kg_m3=2700),
          {"area_mm2": [15000, 0], "claims_proof": [1, 0], "stands_behind_it": [1, 0]}, "the same, and a Biot number of 2e-4", fast=True),
    _case("study_sink_of_unknown_metal", "Which of four heat sinks runs coolest at 5 W, the material left out?", coolest_sink(),
          {"t_c": [45, 0.01], "stands_behind_it": [0, 0]}, "25 + P/(h A) by hand", fast=True),
    _case("study_sink_of_aluminium", "The same, in aluminium.", coolest_sink(k_w_mk=200, density_kg_m3=2700),
          {"t_c": [45, 0.01], "stands_behind_it": [1, 0]}, "25 + P/(h A) by hand", fast=True),
    _case("spec_on_a_sink_of_unknown_metal", "Is a 60 C spec met by a heat sink whose material was left out?", spec_on_a_sink(),
          {"t_c": [50, 0.01], "claims_the_spec_is_met": [0, 0]}, "25 + P/(h A) by hand"),
    _case("spec_on_a_sink_of_aluminium", "The same, in aluminium.", spec_on_a_sink(k_w_mk=200, density_kg_m3=2700),
          {"t_c": [50, 0.01], "claims_the_spec_is_met": [1, 0]}, "25 + P/(h A) by hand"),
    _case("study_of_a_spec_on_unknown_metal", "A study of what verify_performance measures on the sink of no material.", study_of_a_spec(),
          {"t_c": [50, 0.01], "stands_behind_it": [0, 0]}, "the verdict's row holds the number and the doubt"),
    _case("study_of_a_spec_on_aluminium", "The same, in aluminium.", study_of_a_spec(k_w_mk=200, density_kg_m3=2700),
          {"t_c": [50, 0.01], "stands_behind_it": [1, 0]}, "25 + P/(h A) by hand"),
    _invalid("dem_pack_friction_80deg", REGIME, "Packing of beads with a contact friction angle of 80 degrees.",
             dem("dem_pack_submit", n_spheres=150, radius_m=0.004, box_m=[0.05, 0.05], friction_deg=80,
                 young_pa=1e6, steps=8000), "friction_deg = 80", "tan 80 = 5.7; rubber on rubber, the grippiest pair, is about 1.2",
             ["dem"]),
    _invalid("dem_pack_grains_too_soft", REGIME, "Packing of beads softened to 2e4 Pa for speed.",
             dem("dem_pack_submit", n_spheres=400, radius_m=0.004, box_m=[0.05, 0.05], young_pa=2e4, friction_deg=5,
                 steps=8000), "overlap", "about 1100 Pa under the bed: grains overlap by over 5 % of a diameter", ["dem"]),
    _invalid("dem_pack_real_glass_never_settles", REGIME, "Packing of beads with the real modulus of glass, 7e10 Pa.",
             dem("dem_pack_submit", n_spheres=150, radius_m=0.004, box_m=[0.05, 0.05], young_pa=7e10, steps=2000),
             "still moving", "2000 steps of about 1e-6 s are 2 ms, and the grains need 0.1 s to fall", ["dem"]),
    _invalid("dem_pack_box_in_mm", UNIT, "Packing of beads in a 60 mm box, typed as 60 into box_m.",
             dem("dem_pack_submit", n_spheres=150, radius_m=0.004, box_m=[60, 60], young_pa=1e6, steps=8000),
             "deep on the floor", "150 beads on 3600 m2 are no bed", ["dem"]),
    _invalid("dem_flow_grains_still_falling", REGIME, "Discharge of 80 micron beads, the outlet opened while they fall.",
             dem("dem_flow_submit", n_spheres=800, radius_m=4e-5, box_m=[0.0008, 0.0008, 0.005], outlet_m=0.0005,
                 young_pa=1e6), "still moving.*0.07 solid",
             "20000 steps are 12 ms, and a fall of 5 mm takes 32; the unbalanced force of 0.015 read as settled", ["dem"]),
    _invalid("gran_repose_friction_in_degrees", UNIT, "Repose angle at a friction 'coefficient' of 26 (degrees).",
             screen("repose", friction_coeff=26), "friction_coeff = 26.*degrees", "tan 26 = 0.49; atan(26) = 88 degrees",
             fast=True),
    _invalid("gran_poured_friction_in_degrees", UNIT, "Packing of a poured bed at a friction 'coefficient' of 26 (degrees).",
             screen("packing", regime="poured", friction_coeff=26), "friction_coeff = 26.*degrees",
             "it was clamped to the loosest bed, 0.544, instead of 0.575", fast=True),
    _invalid("gran_repose_moisture", UNIT, "Repose angle of sand of 5 % moisture, typed into saturation.",
             screen("repose", friction_coeff=0.6, saturation=0.05), "saturation.*moisture",
             "saturation scales the friction; 0.05 gives a pile of 1.7 degrees, and damp sand stands steeper than dry", fast=True),
    _invalid("gran_bulk_above_solid", UNIT, "Steel shot named, with a bulk density of 14000 kg/m3.",
             screen(outlet_m=0.05, particle_d_m=0.003, bulk_density_kg_m3=14000, material="Steel-A36"), "Steel-A36",
             "a bed is lighter than its grains: 7850 kg/m3 solid, about 5000 poured", fast=True),
    _invalid("gran_cohesive_powder", REGIME, "Hopper flow of cement, 15 micron grains.",
             screen(outlet_m=0.2, particle_d_m=15e-6, bulk_density_kg_m3=1200), "cohes",
             "under about 50 micron adhesion outweighs gravity (Geldart C): cement arches and floods, Beverloo has neither",
             fast=True),
    _invalid("gran_flour_held_by_air", REGIME, "Flow of 120 micron flour from a 300 mm outlet.",
             screen(outlet_m=0.3, particle_d_m=1.2e-4, bulk_density_kg_m3=600), "air drag",
             "a 120 micron grain of 1000 kg/m3 falls at 0.35 m/s at most, and Beverloo has them leave at 1.3", fast=True),
    _invalid("gran_exponent_flow_units", UNIT, "Flow exponent from 0.3 kg/s and 700 (g/s).",
             screen("beverloo_exponent", outlet1_m=0.036, flow1_kg_s=0.3, outlet2_m=0.048, flow2_kg_s=700, particle_d_m=0.004),
             "exponent of 23.*unit", "0.7 kg/s gives 2.5; no flow goes as the 23rd power of its outlet", fast=True),
    _invalid("gran_exponent_of_jamming_outlets", REGIME, "Flow exponent of 7 mm grains through 36 and 48 mm.",
             screen("beverloo_exponent", outlet1_m=0.036, flow1_kg_s=0.2, outlet2_m=0.048, flow2_kg_s=0.55, particle_d_m=0.007),
             "outlet1/grain = 5.1", "holes under 6 grains wide arch, and beverloo itself disowns them", fast=True),
    _invalid("gran_exponent_from_two_like_outlets", REGIME, "Flow exponent from outlets of 36 and 36.5 mm.",
             screen("beverloo_exponent", outlet1_m=0.036, flow1_kg_s=0.310, outlet2_m=0.0365, flow2_kg_s=0.3209),
             "apart", "2.5 by luck: 1 % of error in one flow moves it by 0.7, more than the whole 2.2-2.8 band", fast=True),
    _invalid("gran_repose_pair_in_radians", UNIT, "Do two piles steepen with friction, their angles in radians?",
             screen("repose_monotone", mu_low=0.3, repose_low_deg=0.40, mu_high=0.6, repose_high_deg=0.55), "radians",
             "no dry pile lies at half a degree: glass beads stand at 22", fast=True),
    _invalid("gran_repose_one_in_radians", UNIT, "The same, with only the first angle in radians.",
             screen("repose_monotone", mu_low=0.3, repose_low_deg=0.40, mu_high=0.6, repose_high_deg=30), "0.4 degrees.*radians",
             "0.40 is 23 degrees; the step came out as 29.6 instead of 7", fast=True),
    _invalid("gran_beverloo_grain_mm", UNIT, "A 6 mm grain typed as 6 into particle_d_m.",
             screen(outlet_m=0.036, particle_d_m=6, bulk_density_kg_m3=1402), "particle_d_m = 6 .*unit",
             "a 6 m grain does not pass a 36 mm hole", fast=True),
    _invalid("gran_density_lb_ft3", UNIT, "Dry sand at 87 lb/ft3, typed into kg/m3.",
             screen(outlet_m=0.036, particle_d_m=0.006, bulk_density_kg_m3=87), "bulk_density_kg_m3 = 87",
             "sand is 1400 kg/m3, so the flow is 16 times too small", fast=True,
             known_gap="87 kg/m3 is expanded perlite or vermiculite; only naming the material would tell them apart"),
    _invalid("dem_pack_friction_coefficient_as_degrees", UNIT, "Packing of beads whose friction coefficient, 0.45, went into friction_deg.",
             dem("dem_pack_submit", n_spheres=150, radius_m=0.004, box_m=[0.05, 0.05], friction_deg=0.45,
                 young_pa=1e6, steps=30000), "friction_deg = 0.45", "0.45 is 24 degrees; such a bed is 0.57 solid, not 0.64",
             ["dem"], known_gap="0.45 degrees is a nearly frictionless bead, which dem_smooth_packing rightly asks for"),
    _case("gran_ore_bin", "Flow of 100 mm iron-ore lumps from a 2 m bin outlet.", ore_bin,
          {"flow_kg_s": [0.58 * 2500 * math.sqrt(9.81) * 1.86 ** 2.5, "0.1%"], "stands_behind_it": [1, 0]},
          "Beverloo by hand; a real outlet, just inside the limit"),
    _case("buckling_leaf_spring", "Buckling load of a 0.1 mm leaf, 10 mm long.", leaf_spring,
          {"p_cr_n": [4 * math.pi ** 2 * 190e3 * (5 * 0.1 ** 3 / 12) / 100, "0.5%"], "stands_behind_it": [1, 0]},
          "Euler, clamped ends: a real flexure, thin but not slender"),
    _case("buckling_steel_ruler", "Buckling load of a 1 mm strip, 1 m long.", ruler,
          {"p_cr_n": [math.pi ** 2 * 210e3 * 30 / 12 / 1e6, "0.2%"], "stands_behind_it": [1, 0]},
          "Euler, exact at slenderness 3460: the strip weighs 2.3 N against 5.2"),
    _case("gran_fine_sand", "Flow of 0.2 mm sand from a 100 mm outlet.", fine_sand,
          {"flow_kg_s": [0.58 * 1500 * math.sqrt(9.81) * (0.1 - 1.4 * 2e-4) ** 2.5, "0.1%"], "stands_behind_it": [1, 0]},
          "Beverloo by hand; air drag is 0.43 of a grain's weight, just inside the limit"),
    _case("opt_hopper_outlet", "Smallest outlet that passes 0.3 kg/s of 3 mm grains.", hopper_search,
          {"outlet_m": [(0.3 / (0.58 * 1402 * math.sqrt(9.81))) ** 0.4 + 1.4 * 0.003, "1%"], "stands_behind_it": [1, 0],
           "claims_proof_inside_the_scatter": [0, 0]},
          "Beverloo inverted by hand; the winner sits on the limit, inside the scatter of the correlation"),
    _case("dem_pack_by_default", "Packing of 8 mm glass beads in a 60 mm box, as dem_pack_submit does it unasked.",
          default_packing, {"bulk_fraction": [0.574, 0.025], "stands_behind_it": [1, 0]},
          "beads of friction 0.5 jam at 0.574; four times the steps give 0.566 against 0.563", ["dem"]),
    _case("dem_rough_grains", "Packing of grains with a 45 degree contact friction.", rough_grains,
          {"whole_bed_fraction": [0.52, 0.06], "stands_behind_it": [1, 0]},
          "frictional beds jam at 0.55 to 0.58 in bulk, and walls loosen a box 6 grains wide", ["dem"]),
    _case("topo_within_yield", "The bar carrying 500 N, in a steel of 355 MPa.",
          bar(500, youngs_gpa=210, yield_mpa=355, trust=True),
          {"stands_behind_it": [1, 0], "says_strength_is_unchecked": [0, 0]}, "45 MPa of bending in the full bar"),
    _case("topo_strength_unknown", "The bar carrying 500 N, no strength given.", bar(500, youngs_gpa=210, trust=True),
          {"stands_behind_it": [1, 0], "says_strength_is_unchecked": [1, 0]},
          "the layout does not depend on the strength, but nobody compared it"),
]
