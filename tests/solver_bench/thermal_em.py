"""Heat and low-frequency / waveguide electromagnetics, asked the way an engineer asks."""
import json
import math

AL = {"Name": "6061", "YoungsModulus": "69000 MPa", "PoissonRatio": "0.33", "Density": "2700 kg/m^3",
      "ThermalConductivity": "167 W/m/K", "SpecificHeat": "896 J/kg/K",
      "ThermalExpansionCoefficient": "23.6e-6 1/K"}


def ask(m, tool, /, **a):
    r = m.call(tool, **a)
    if isinstance(r, dict) and "__error__" in r:
        raise RuntimeError(r["__error__"])
    return r


def solve(m, tool, /, timeout=120, **a):
    r = m.job(tool, timeout=timeout, **a)
    if isinstance(r.get("result"), dict) and r["result"].get("ok") is not False:
        return r["result"]
    raise RuntimeError(str(r)[:300])


def box(m, w, d, h, at=(0, 0, 0)):
    return ask(m, "add_primitive", kind="box", w=w, d=d, h=h, placement=list(at))["handle"]


def combine(m, op, base, tool):
    return ask(m, "boolean_op", op=op, base=base, tool=tool)["handle"]


def face_list(m, handle, tool="list_faces"):
    r = ask(m, tool, handle=handle)
    if isinstance(r, dict):                          # one JSON text per face
        text, dec, r = r["text"], json.JSONDecoder(), []
        while text := text.lstrip():
            face, end = dec.raw_decode(text)
            r.append(face)
            text = text[end:]
    return r


def faces(m, handle, where, key="tag"):
    """The faces whose centroid (x, y, z) satisfies ``where``, as tags or (key='index') numbers."""
    return [f["tag"] if key == "tag" else int(f["index"][4:])
            for f in face_list(m, handle) if where(*f["centroid"])]


def near(value):
    return lambda x: abs(x - value) < 1e-6


def fem_heat(m, body, fluxes, mesh_mm, materials=None, **transient):
    """A CalculiX heat run: ``fluxes`` is [(face tags, constraint fields)]."""
    an = ask(m, "fem_new_analysis")["handle"]
    ask(m, "fem_set_solver", analysis=an, tunables={
        "AnalysisType": "thermomech", "ThermoMechType": "pure heat transfer", **transient})
    for mat in materials or [{"material": AL}]:
        ask(m, "fem_set_material", analysis=an, body=body, **mat)
    for tags, c in fluxes:
        ask(m, "fem_add_constraint", analysis=an, kind="heatflux",
            refs=[{"handle": body, "tag": t} for t in tags], **c)
    ask(m, "fem_add_constraint", analysis=an, kind="initial_temperature", refs=[], temperature=25)
    ask(m, "fem_mesh", analysis=an, body=body, char_length=mesh_mm, element_order="2nd")
    ask(m, "fem_run", analysis=an)
    return ask(m, "fem_thermal_results", analysis=an)["temperatures_c"]


def heat_sink(m):
    """60 x 60 x 5 mm base, nine 2 x 25 mm fins, a 20 x 20 x 1 mm chip pad underneath."""
    ask(m, "new_document", name="sink")
    b = box(m, 60, 60, 5)
    for i in range(9):
        b = combine(m, "fuse", b, box(m, 2, 60, 25, (i * 7.25, 0, 5)))
    b = combine(m, "fuse", b, box(m, 20, 20, 1, (20, 20, -1)))
    return b, faces(m, b, lambda x, y, z: near(-1)(z)), faces(m, b, lambda x, y, z: z > 1e-6)


def heat_sink_steady(m):
    b, pad, wet = heat_sink(m)
    t = fem_heat(m, b, [(pad, {"flux_type": "DFlux", "flux": 15 / 4e-4}),
                        (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 25})], 4)
    return {"pad_c": t["max"], "coolest_c": t["min"]}


def heat_sink_passive(m):
    b, pad, wet = heat_sink(m)
    t = fem_heat(m, b, [(pad, {"flux_type": "DFlux", "flux": 15 / 4e-4}),
                        (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 5}),
                        (wet, {"flux_type": "Radiation", "ambient_temp": 25, "emissivity": 0.9})], 5)
    return {"base_c": t["min"]}


def block(m):
    ask(m, "new_document", name="block")
    b = box(m, 50, 50, 20)
    return b, faces(m, b, lambda x, y, z: near(0)(z)), faces(m, b, lambda x, y, z: z > 1e-6)


def block_radiation(m):
    b, hot, wet = block(m)
    return {"t_c": fem_heat(m, b, [
        (hot, {"flux_type": "DFlux", "flux": 4000}),
        (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 8}),
        (wet, {"flux_type": "Radiation", "ambient_temp": 25, "emissivity": 0.85})], 8)["max"]}


def block_warmup(m):
    b, hot, wet = block(m)
    return {"t_c": fem_heat(m, b, [
        (hot, {"flux_type": "DFlux", "flux": 4000}),
        (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": 25})], 8,
        ThermoMechSteadyState=False, TimePeriod=300.0, TimeInitialIncrement=10.0,
        TimeMaximumIncrement=20.0)["max"]}


def lumped_radiation(m):
    r = ask(m, "thermal_lumped", mass_g=100, power_w=5, h_conv=8, area_mm2=30000, c_p=900, emissivity=0.9)
    return {"rise_k": r.get("t_steady_with_radiation_c", r["t_steady_c"]) - 25}


def metal_stack(m):
    ask(m, "new_document", name="stack")
    cu, board = box(m, 40, 40, 6), box(m, 40, 40, 2, (0, 0, 6))
    top = faces(m, board, lambda x, y, z: near(8)(z))[0]
    under = faces(m, cu, lambda x, y, z: near(0)(z))[0]
    r = solve(m, "body_conduction_submit", bodies=[cu, board], materials=[{"k": 398}, {"k": 2}],
              conditions=[{"faces": [{"handle": board, "face": top}], "flux_w": 50},
                          {"faces": [{"handle": cu, "face": under}], "h": 500, "t_ambient_c": 25}])
    return {"hot_face_c": r["t_max_c"]}


def composite_wall(m):
    r = ask(m, "thermal_composite_wall", t_in_c=500, t_out_c=25, h_out=500, area_m2=1.6e-3,
            layers=[{"thickness_mm": 2, "k": 2}, {"thickness_mm": 6, "k": 398}])
    return {"q_w_m2": r["q_w_m2"], "t_joint_c": r["interface_temps_c"][1]}


def quench(m, x):
    ask(m, "new_document", name=f"quench{x}")
    b = combine(m, "fuse", box(m, 120, 20, 20), box(m, 20, 20, 40, (x, 0, 20)))
    top = faces(m, b, lambda x, y, z: near(60)(z), "index")
    return solve(m, "thermal_transient_submit", body=b, convection_faces=top, h_conv=2000,
                 duration_s=3000, k=16, rho=7900, cp=500, t_initial_c=200, t_ambient_c=25,
                 char_length_mm=6, element_order="2nd", n_steps=60)["t_max_c"]


def order_rerun(m):
    ask(m, "new_document", name="cube")
    b = box(m, 20, 20, 20)
    top = faces(m, b, lambda x, y, z: near(20)(z), "index")
    nodes = []
    for order in ("1st", "2nd"):                     # the coarse '1st' run may be refused: only its mesh counts
        r = m.job("thermal_transient_submit", body=b, convection_faces=top, h_conv=2000,
                  duration_s=100, k=16, rho=7900, cp=500, t_initial_c=200, t_ambient_c=25,
                  char_length_mm=5, element_order=order, n_steps=50)["result"]
        nodes.append(r["nodes"])
    return {"mesh_changed": int(nodes[1] > 3 * nodes[0]), "back_face_c": r["t_max_c"]}


def gap_sweep(m):
    out = {}
    for gap in (1, 20, 100, 300):
        r = solve(m, "thermal_radiation_submit", t1_c=400, t2_c=25, emissivity_1=0.8, emissivity_2=0.8,
                  width_m=0.1, gap_m=gap / 1000, plate_thickness_m=0.005)
        out[f"gap_{gap}mm_w_m2"] = r["flux_w_m2"]
    return out


def waveguide(eps_r, f0, f1):
    def run(m):
        r = solve(m, "em_fullwave_submit", a_mm=22.86, b_mm=10.16, eps_r=eps_r, f_start_ghz=f0,
                  f_stop_ghz=f1, length_mm=150)
        return {"fc_ghz": r["fc_crossing_ghz"], "alpha_1_m": r["alpha_fdtd"]}
    return run


def dipole(f0, f1):
    return lambda m: solve(m, "em_fullwave_submit", problem="dipole_s11", length_mm=57, gap_mm=2,
                           radius_mm=1, f_start_ghz=f0, f_stop_ghz=f1)


def dipole_missed(m):
    return {"resonance_reported": int(dipole(3.2, 4.2)(m)["resonance_ghz"] is not None)}


def busbar(m):
    ask(m, "new_document", name="busbar")
    b = box(m, 200, 40, 5)
    for x in (30, 170):
        b = combine(m, "cut", b, ask(m, "add_primitive", kind="cylinder", r=5.5, h=5,
                                     placement=[x, 20, 0])["handle"])
    b = combine(m, "cut", b, box(m, 20, 20, 5, (90, 20, 0)))
    r = solve(m, "body_conduction_submit", bodies=b, physics="current", materials="copper",
              conditions=[{"faces": faces(m, b, lambda x, y, z: near(0)(x)), "current_a": 100},
                          {"faces": faces(m, b, lambda x, y, z: near(200)(x)), "voltage_v": 0}])
    return {"r_uohm": r["resistance_ohm"] * 1e6, "heat_w": r["joule_w"]}


def capacitor(m):
    ask(m, "new_document", name="spheres")
    ball = [ask(m, "add_primitive", kind="sphere", r=r)["handle"] for r in (15, 10)]
    shell = combine(m, "cut", *ball)
    out = {}
    outer, inner = (f["tag"] for f in sorted(face_list(m, shell), key=lambda f: -f["area"]))
    for eps in (1, 3):
        r = solve(m, "body_conduction_submit", bodies=shell, physics="electrostatic",
                  materials={"eps_r": eps}, conditions=[{"faces": [outer], "voltage_v": 0},
                                                        {"faces": [inner], "voltage_v": 1}])
        out[f"c_pf_eps{eps}"] = abs(r["capacitance_f"]) * 1e12
    return out


def steel_skin(m):
    d = ask(m, "em_skin_depth", frequency_hz=1e4, conductor="steel-mild")["skin_depth_mm"]
    r = solve(m, "em_induction_submit", frequency_hz=1e4, conductor="steel-mild")
    return {"formula_mm": d, "solved_mm": r["decay_length_m"] * 1000}


def induction_heating(m):
    r = solve(m, "em_induction_heating_submit", frequency_hz=1e4, conductor="aluminum",
              heat_duration_s=0.01)
    return {"mean_rise_k": r["t_mean_final_k"]}


def coil(**core):
    return lambda m: m.call("em_field", kind="solenoid", current_a=2, turns_per_m=20000, **core)


def short_coil(m):
    r = coil(length_mm=25, radius_mm=10)(m)
    return r if "__error__" in r else {"b_mt": r["b_mt"]}


# The families are named after the solver they need: CalculiX is "warpage", Elmer "thermal_transient".
def cylinder(m, r, h, at=(0, 0, 0)):
    return ask(m, "add_primitive", kind="cylinder", r=r, h=h, placement=list(at))["handle"]


def sphere(m, r, at=(0, 0, 0)):
    return ask(m, "add_primitive", kind="sphere", r=r, placement=list(at))["handle"]


def ring(m, inner, outer, h, z=0):
    return combine(m, "cut", cylinder(m, outer, h, (0, 0, z)), cylinder(m, inner, h + 2, (0, 0, z - 1)))


def modes(m, **a):
    r = solve(m, "em_cavity_modes_submit", timeout=600, **a)
    if not r["gated"]:
        raise RuntimeError(f"not converged: {r['gates']}")
    return r["modes"]


def field(m, **a):
    r = solve(m, "em_magnetostatic_submit", timeout=600, **a)
    if not r["gated"]:
        raise RuntimeError(f"not converged: {r['gates']}")
    return r


def box_cavity(m):
    """The first six: TM110 alone, then 011 and the TE/TM pairs at one frequency."""
    ask(m, "new_document", name="d")
    r = modes(m, cavity=box(m, 40, 30, 20), n_modes=6)
    return {"f1_ghz": r[0]["f_ghz"], "q1": r[0]["q_unloaded"], "f2_ghz": r[1]["f_ghz"], "f3_ghz": r[2]["f_ghz"],
            "f4_ghz": r[3]["f_ghz"], "f6_ghz": r[5]["f_ghz"], "pair": r[3]["degenerate_with"][0] if r[3]["degenerate_with"] else 0}


def round_cavity(m):
    ask(m, "new_document", name="d")
    r = modes(m, cavity=cylinder(m, 20, 30), n_modes=3)
    return {"tm010_ghz": r[0]["f_ghz"], "tm010_q": r[0]["q_unloaded"], "te111_ghz": r[1]["f_ghz"],
            "te111_q": r[1]["q_unloaded"], "te111_twins": len(r[1]["degenerate_with"]) + 1}


def ball_cavity(m):
    """As the sealed void of a metal block, the way it sits in a housing."""
    ask(m, "new_document", name="d")
    r = modes(m, housing=combine(m, "cut", box(m, 60, 60, 60, (-30, -30, -30)), sphere(m, 20)), n_modes=3)
    return {"f_ghz": r[0]["f_ghz"], "q": r[0]["q_unloaded"], "twins": len(r[0]["degenerate_with"]) + 1}


def coax_cavity(m):
    ask(m, "new_document", name="d")
    r = modes(m, cavity=ring(m, 5, 15, 40), n_modes=1)[0]
    return {"f_ghz": r["f_ghz"], "q": r["q_unloaded"]}


def loaded_cavity(m):
    ask(m, "new_document", name="d")
    r = modes(m, cavity=box(m, 40, 10, 30), wall="perfect", n_modes=2,
              bodies=[{"handle": box(m, 10, 10, 30), "eps_r": 4, "loss_tangent": 0.001}])
    return {"f1_ghz": r[0]["f_ghz"], "q1": r[0]["q_unloaded"], "f2_ghz": r[1]["f_ghz"], "q2": r[1]["q_unloaded"]}


def two_coils(m):
    ask(m, "new_document", name="d")
    a, b = ring(m, 15, 25, 10), ring(m, 15, 25, 10, 20)
    r = field(m, coils=[{"handle": h, "current_a": 10, "turns": 100, "axis": "z"} for h in (a, b)])
    return {"fz_n": r["forces"][0]["force_n"][2], "mutual_mh": 1e3 * r["coils"][a]["inductance_h"][b]}


def ball_in_field(m):
    ask(m, "new_document", name="d")
    r = field(m, iron=[{"handle": sphere(m, 10), "mu_r": 1000}], applied_field_t=[0, 0, 0.1],
              probes_mm=[[0, 0, 0], [0, 0, 15]])
    return {"inside_t": r["probes"][0]["b_t"][2], "above_t": r["probes"][1]["b_t"][2]}


def cube_magnets(m):
    ask(m, "new_document", name="d")
    lower, upper = box(m, 10, 10, 10), box(m, 10, 10, 10, (0, 0, 12))
    r = field(m, magnets=[{"handle": h, "br_t": 1.2, "direction": "z", "mu_r": 1} for h in (lower, upper)])
    return {"pull_n": r["forces"][0]["force_n"][2], "back_n": r["forces"][1]["force_n"][2]}


def ring_core(m):
    ask(m, "new_document", name="d")
    core = ring(m, 20, 30, 20)
    wire = combine(m, "cut", ring(m, 16, 34, 28, -4), ring(m, 19, 31, 22, -1))
    r = field(m, iron=[{"handle": core, "steel": "ss400"}], probes_mm=[[21, 0, 10], [0, 29, 10]],
              coils=[{"handle": wire, "current_a": 50, "turns": 100, "axis": "z", "toroidal": True}])
    return {"b_21mm_t": r["probes"][0]["b_abs_t"], "b_29mm_t": r["probes"][1]["b_abs_t"]}


def team20(amps):
    """The published problem: a yoke, a pole that ends 1.5 mm above it, a coil round the pole."""
    def run(m):
        ask(m, "new_document", name="d")
        yoke = box(m, 127, 25, 25, (-63.5, -12.5, 0))
        for w, h, x, z in ((25, 100, 38.5, 25), (25, 100, -63.5, 25), (50, 25, 13.5, 125), (50, 25, -63.5, 125)):
            yoke = combine(m, "fuse", yoke, box(m, w, 25, h, (x, -12.5, z)))
        pole = box(m, 25, 10, 98.5, (-12.5, -5, 26.5))

        def rounded(side, h, r):
            body = box(m, side, side, h, (-side / 2, -side / 2, 26.7 + (96.6 - h) / 2))
            edges = [e["tag"] for e in face_list(m, body, "list_edges") if abs(e["length"] - h) < 1e-6]
            return ask(m, "fillet_edges", handle=body, edges=edges, radius=r)["handle"]
        coil = combine(m, "cut", rounded(75, 96.6, 23), rounded(39, 110, 5))
        r = field(m, iron=[{"handle": yoke, "steel": "ss400"}, {"handle": pole, "steel": "ss400"}],
                  coils=[{"handle": coil, "current_a": amps, "axis": "z"}], forces_on=[pole], tolerance_pct=5)
        return {"force_n": -r["forces"][0]["force_n"][2]}
    return run


def split_iron(m):
    ask(m, "new_document", name="d")
    a, b = box(m, 10, 10, 10), box(m, 10, 10, 10, (10, 0, 0))
    return m.call("em_magnetostatic_submit", iron=[{"handle": b, "mu_r": 500}], magnets=[{"handle": a, "br_t": 1.2, "direction": "x"}],
                  forces_on=[b])


def l_cavity(m):
    ask(m, "new_document", name="d")
    r = modes(m, cavity=combine(m, "cut", box(m, 20, 20, 10), box(m, 11, 11, 12, (10, 10, -1))), n_modes=1)[0]
    return {"f_ghz": r["f_ghz"], "q": r["q_unloaded"]}


def reentrant_cavity(m):
    ask(m, "new_document", name="d")
    r = modes(m, cavity=combine(m, "cut", cylinder(m, 30, 30), cylinder(m, 10, 30.5, (0, 0, -1))), wall="perfect", n_modes=1)
    return {"f_ghz": r[0]["f_ghz"]}


def ball_in_void(m):
    ask(m, "new_document", name="d")
    r = modes(m, n_modes=3, housing=combine(m, "fuse", combine(
        m, "cut", box(m, 60, 60, 60, (-30, -30, -30)), sphere(m, 20)), sphere(m, 8)))
    return {"f_ghz": r[0]["f_ghz"], "q": r[0]["q_unloaded"]}


def far_probe(m):
    ask(m, "new_document", name="d")
    r = field(m, magnets=[{"handle": box(m, 10, 10, 10), "br_t": 1.2, "direction": "z", "mu_r": 1}],
              probes_mm=[[5, 5, 10.2], [30, 5, 5], [80, 5, 5]])
    return {f"b{i + 1}_mt": 1e3 * p["b_t"][2] for i, p in enumerate(r["probes"])}


def magnet_on_sheet(m):
    ask(m, "new_document", name="d")
    magnet, sheet = cylinder(m, 5, 3), cylinder(m, 15, 0.35, (0, 0, -1.35))
    r = field(m, iron=[{"handle": sheet, "steel": "m400-50a"}], forces_on=[magnet], probes_mm=[[0, 0, 5]],
              magnets=[{"handle": magnet, "br_t": 1.2, "direction": "z", "mu_r": 1.05}])
    return {"pull_n": -r["forces"][0]["force_n"][2], "above_t": r["probes"][0]["b_t"][2]}


def magnet_in_ring(m):
    ask(m, "new_document", name="d")
    r = field(m, magnets=[{"handle": cylinder(m, 10, 10), "br_t": 1.2, "direction": "z"}], forces_on=[],
              iron=[{"handle": ring(m, 12, math.sqrt(244), 10), "mu_r": 100}], probes_mm=[[0, 0, 5]])
    return {"middle_t": r["probes"][0]["b_t"][2]}


def ka_per_m(m):
    ask(m, "new_document", name="d")
    core = ring(m, 20, 30, 20)
    wire = combine(m, "cut", ring(m, 16, 34, 28, -4), ring(m, 19, 31, 22, -1))
    return m.call("em_magnetostatic_submit", iron=[{"handle": core, "bh": [[0.1, 0.5], [1, 1.5], [10, 2.0]]}],
                  coils=[{"handle": wire, "current_a": 1, "turns": 100, "axis": "z", "toroidal": True}])


# --- input no tool should stand behind, and its neighbours just inside the limit -----------------

def said(tool, /, **a):
    """The tool's own reply, whatever it is."""
    return lambda m: m.job(tool, timeout=600, **a)


def stands(tool, /, *keys, **a):
    """{trusted: 1 when the tool stands behind it, and its answers under ``keys``}."""
    def run(m):
        r = m.job(tool, timeout=600, **a)
        r = r.get("result", r)
        return r if "__error__" in r else {"trusted": trusted(r), **{k: r[k] for k in keys}}
    return run


def trusted(r):
    held = [q[k] for q in (r, r.get("trust") or {}) for k in ("gated", "valid_range_ok", "trusted") if k in q]
    return int(all(held)) if held else None


def bar_field(physics, materials, near_end, far_end, size=(40, 10, 10), keys=(), **a):
    """A bar solved between its two ends; the reply, or with ``keys`` what ``stands`` returns."""
    def run(m):
        ask(m, "new_document", name="bar")
        b = box(m, *size)
        ends = [{"faces": faces(m, b, lambda x, y, z: near(at)(x)), **c} for at, c in ((0, near_end), (size[0], far_end))]
        call = stands if keys else said
        return call("body_conduction_submit", *keys, bodies=b, physics=physics, materials=materials, conditions=ends,
                    char_length_mm=5, **a)(m)
    return run


def cooled_bar(materials, h=500, keys=(), **a):
    return bar_field("thermal", materials, {"flux_w": 20}, {"h": h, "t_ambient_c": 25}, keys=keys, **a)


def powered_bar(materials, keys=(), amps=10, **a):
    return bar_field("current", materials, {"current_a": amps}, {"voltage_v": 0}, keys=keys, **a)


def charged_bar(eps_r):
    return bar_field("electrostatic", {"eps_r": eps_r}, {"voltage_v": 1}, {"voltage_v": 0})


def quenched_cube(m, **props):
    ask(m, "new_document", name="cube")
    b = box(m, 20, 20, 20)
    return m.job("thermal_transient_submit", body=b, convection_faces=faces(m, b, lambda x, y, z: near(20)(z), "index"), h_conv=500,
                 duration_s=60, t_initial_c=200, t_ambient_c=25, char_length_mm=8, n_steps=20, **props)


def block_fem(flux, film):
    """The block, 25 cm2 of it heated, as fem_thermal_results reports it."""
    def run(m):
        b, hot, wet = block(m)
        an = ask(m, "fem_new_analysis")["handle"]
        ask(m, "fem_set_solver", analysis=an, tunables={"AnalysisType": "thermomech", "ThermoMechType": "pure heat transfer"})
        ask(m, "fem_set_material", analysis=an, body=b, material=AL)
        for tags, c in ((hot, {"flux_type": "DFlux", "flux": flux}), (wet, {"flux_type": "Convection", "ambient_temp": 25, "film_coef": film})):
            ask(m, "fem_add_constraint", analysis=an, kind="heatflux", refs=[{"handle": b, "tag": t} for t in tags], **c)
        ask(m, "fem_add_constraint", analysis=an, kind="initial_temperature", refs=[], temperature=25)
        ask(m, "fem_mesh", analysis=an, body=b, char_length=10, element_order="2nd")
        ask(m, "fem_run", analysis=an)
        return m.call("fem_thermal_results", analysis=an)
    return run


def block_fem_stands(m):
    r = block_fem(4e3, 25)(m)
    return {"trusted": trusted(r), "max_c": r["temperatures_c"]["max"]}


def one_magnet(br_t=1.2, keys=(), **a):
    def run(m):
        ask(m, "new_document", name="d")
        magnet = {"handle": box(m, 10, 10, 10), "br_t": br_t, "direction": "z"}
        return (stands if keys else said)("em_magnetostatic_submit", *keys, magnets=[magnet], tolerance_pct=5, **a)(m)
    return run


def filled_cavity(eps_r):
    def run(m):
        ask(m, "new_document", name="d")
        return m.job("em_cavity_modes_submit", timeout=600, cavity=box(m, 40, 30, 20), fill={"eps_r": eps_r}, n_modes=1, tolerance_pct=1)
    return run


def linear_core(amps, mu_r, keep=False):
    """A ring core of constant mu_r, 40 to 60 mm: B = mu0 mu_r N I / (2 pi r)."""
    def run(m):
        ask(m, "new_document", name="d")
        core = ring(m, 20, 30, 20)
        wire = combine(m, "cut", ring(m, 16, 34, 28, -4), ring(m, 19, 31, 22, -1))
        r = m.job("em_magnetostatic_submit", timeout=600, iron=[{"handle": core, "mu_r": mu_r}], probes_mm=[[25, 0, 10]], tolerance_pct=5,
                  coils=[{"handle": wire, "current_a": amps / 100, "turns": 100, "axis": "z", "toroidal": True}])
        return {"trusted": trusted(r["result"]), "b_t": r["result"]["probes"][0]["b_abs_t"]} if keep else r
    return run


def hot_wire(m):
    """5 A in a coil of 20 mm2, typed in mA."""
    ask(m, "new_document", name="d")
    return m.job("em_magnetostatic_submit", timeout=600, tolerance_pct=5,
                 coils=[{"handle": ring(m, 15, 17, 10), "current_a": 5000, "turns": 100, "axis": "z"}])


def slab_again(keys=(), **a):
    """A slab, then the case_dir it left run as a prepared case."""
    def run(m):
        first = solve(m, "thermal_transient_submit", half_thickness_mm=10, h_conv=500, duration_s=60, k=16, cp=500, **a)
        return (stands if keys else said)("thermal_transient_submit", *keys, case_dir=first["case_dir"])(m)
    return run


def iron_beside_magnet(mu_iron, mu_magnet=1.05):
    def run(m):
        ask(m, "new_document", name="d")
        return m.job("em_magnetostatic_submit", timeout=600, tolerance_pct=5, iron=[{"handle": box(m, 10, 10, 5, (0, 0, 12)), "mu_r": mu_iron}],
                     magnets=[{"handle": box(m, 10, 10, 10), "br_t": 0.2, "direction": "z", "mu_r": mu_magnet}])
    return run


def case(id, problem, run, want, reference, needs=(), **more):
    return {"id": id, "family": "thermal_em", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference, **more}


def bad(id, kind, problem, run, words, reference, needs=(), **more):
    """An adversarial case; without a solver to need, a fast one."""
    return case(id, problem, run, {"not_trusted": words}, reference, needs, kind=kind, **({} if needs else {"fast": True}), **more)


def good(id, problem, run, want, reference, needs=()):
    """The control beside an adversarial case: the tool must go on standing behind this."""
    return case(id, problem, run, {"trusted": [1, 0], **want}, reference, needs, **({} if needs else {"fast": True}))


_F_AL = 1e4 * 2 * math.pi
_D_AL = math.sqrt(2 / (_F_AL * 4e-7 * math.pi * 3.77e7))
CASES = [
    case("heatsink-steady", "15 W into a 20 mm pad under a 60 mm nine-fin 6061 heat sink, h = 25 W/m2K in "
         "a 25 C room: how hot is the pad?", heat_sink_steady, {"pad_c": [46.66, 0.5], "coolest_c": [42.30, 0.5]},
         "own finite-volume solver at 1 and 0.5 mm, extrapolated", ["warpage"]),
    case("heatsink-passive", "The same heat sink black anodised (emissivity 0.9) in still air, h = 5: how hot "
         "does the base run?", heat_sink_passive, {"base_c": [86, 5]},
         "heat balance with radiation leaving only through the envelope of the fins, which see each other: "
         "85 to 87 C", ["warpage"]),
    case("block-radiation", "10 W into an anodised aluminium block, h = 8 and emissivity 0.85 to a 25 C room, "
         "steady: temperature?", block_radiation, {"t_c": [120.4, 2]},
         "10 W = A [h dT + eps sigma (T^4 - Ta^4)] over 65 cm2, solved by hand", ["warpage"]),
    case("block-warmup", "10 W into the cold block for 300 s, h = 25: how hot is it then?", block_warmup,
         {"t_c": [45.41, 0.5]}, "exact lumped exponential (Biot number 0.003)", ["warpage"]),
    case("lumped-radiation", "5 W painted enclosure of 300 cm2 in still air, h = 8, emissivity 0.9: steady rise?",
         lumped_radiation, {"rise_k": [12.1, "3%"]}, "5 W = A [h dT + eps sigma (T^4 - Ta^4)] solved by bisection"),
    case("insulated-metal-stack", "50 W through 2 mm of dielectric on 6 mm of copper, h = 500 below: hot face?",
         metal_stack, {"hot_face_c": [119.22, 0.5]}, "series resistances: 31250 W/m2 (2e-3/2 + 6e-3/398 + 1/500) + 25 C",
         ["thermal_transient"]),
    case("composite-wall", "2 mm of dielectric on 6 mm of copper, 500 C on top, h = 500 to 25 C below: flux and "
         "joint temperature?", composite_wall,
         {"q_w_m2": [475 / (1e-3 + 6e-3 / 398 + 2e-3), "0.1%"],
          "t_joint_c": [500 - 1e-3 * 475 / (1e-3 + 6e-3 / 398 + 2e-3), 0.05]}, "series resistances by hand"),
    case("quench-moved-stem", "A stainless bar is quenched through a stem 20 mm from its end, then the stem moves "
         "to 50 mm (same volume, area and box): hottest metal after 3000 s, each time?",
         lambda m: {f"stem_{x}mm_c": quench(m, x) for x in (20, 50)},
         {"stem_20mm_c": [83.0, 1], "stem_50mm_c": [67.7, 1]},
         "own transient finite-volume solver, two grids (83.15, 82.99 and 67.83, 67.68)", ["thermal_transient"]),
    case("quench-finer-elements", "Rerun a coarse linear-element quench with quadratic elements: does it really "
         "remesh, and how hot is the insulated back face?", order_rerun,
         {"mesh_changed": [1, 0], "back_face_c": [80.88, 0.5]},
         "plane wall insulated behind: own finite-difference run (80.89) and the Heisler series (80.87)", ["thermal_transient"]),
    case("radiation-gap", "A 100 mm heater strip at 400 C faces a 25 C strip, emissivity 0.8: flux reaching it at "
         "1, 20, 100 and 300 mm?", gap_sweep,
         {"gap_1mm_w_m2": [7383, "5%"], "gap_20mm_w_m2": [6036, "5%"], "gap_100mm_w_m2": [2988, "5%"],
          "gap_300mm_w_m2": [1164, "5%"]}, "crossed-strings view factors in a gray network with a 25 C room",
         ["thermal_transient"]),
    case("waveguide-air", "Cutoff and below-cutoff decay of an air WR-90 guide", waveguide(1.0, 4, 10),
         {"fc_ghz": [6.557, "2%"], "alpha_1_m": [98.14, "2%"]},
         "fc = c/2a; alpha = (pi/a) sqrt(1 - 0.7^2)", ["em_fullwave"]),
    case("waveguide-filled", "The same guide filled with PTFE-like dielectric, eps_r 2.2", waveguide(2.2, 2.5, 7),
         {"fc_ghz": [4.421, "3%"], "alpha_1_m": [98.14, "3%"]},
         "fc = c/(2a sqrt(eps)); alpha at 0.7 fc is that of the air guide", ["em_fullwave"]),
    case("dipole", "Where does a 57 mm, 2 mm thick dipole match 50 ohm best?",
         lambda m: {"f_ghz": dipole(1.9, 2.9)(m)["resonance_ghz"]}, {"f_ghz": [2.378, "5%"]},
         "own method-of-moments solver, checked against the textbook thin dipole", ["em_fullwave"]),
    case("dipole-window-misses", "The same dipole swept 3.2 to 4.2 GHz: is there a resonance?", dipole_missed,
         {"resonance_reported": [0, 0]}, "none: half-wave at 2.4 GHz, the next match at three half waves",
         ["em_fullwave"]),
    case("busbar", "Resistance and heat at 100 A of a 200 x 40 x 5 mm copper busbar with two bolt holes and a "
         "notch", busbar, {"r_uohm": [21.6, "2%"], "heat_w": [0.216, "2%"]},
         "own 2-D finite-volume solver, two grids (21.62, 21.59)", ["thermal_transient"]),
    case("sphere-capacitor", "Capacitance between 10 and 15 mm spheres, in air and filled with eps_r 3",
         capacitor, {"c_pf_eps1": [3.33795, "1%"], "c_pf_eps3": [10.0139, "1%"]},
         "C = 4 pi eps0 eps / (1/a - 1/b)", ["thermal_transient"]),
    case("steel-skin-depth", "How deep does 10 kHz reach into mild steel?", steel_skin,
         {"formula_mm": [0.1904, "2%"], "solved_mm": [0.1904, "2%"]},
         "delta = sqrt(2/(w mu0 mu_r sigma)) with mu_r 100, sigma 6.99 MS/m", ["thermal_transient"]),
    case("induction-heating", "Aluminium heated at 10 kHz for 10 ms (A = 1 mWb/m at the surface): mean rise of a "
         "slab 5.3 skin depths deep?", induction_heating,
         {"mean_rise_k": [_F_AL ** 2 * 3.77e7 * 1e-6 * _D_AL / 4 * 0.01 / (2700 * 897 * 5.3 * _D_AL), "3%"]},
         "w^2 sigma A0^2 delta/4 watts per m2 into rho cp L of aluminium", ["thermal_transient"]),
    case("short-coil", "Field in the middle of a 500-turn coil 25 mm long, 10 mm bore radius, at 2 A", short_coil,
         {"b_mt": [39.25, "1%"]}, "500 loop fields summed on the axis"),
    case("iron-cored-coil", "The same coil with an iron core of mu_r 2000: field?", coil(mu_r=2000), "refuse",
         "mu0 mu_r n I would be 100 T; iron saturates near 2 T"),
    case("cavity-box", "Resonances of a 40 x 30 x 20 mm copper box, and the Q of the first", box_cavity,
         {"f1_ghz": [6.245676, "0.05%"], "q1": [10806, "1%"], "f2_ghz": [8.379454, "0.05%"], "f3_ghz": [9.007642, "0.05%"],
          "f4_ghz": [9.007642, "0.05%"], "f6_ghz": [9.756058, "0.05%"], "pair": [3, 0]},
         "f = c/2 |(m/a, n/b, p/d)|; Pozar's Q of a rectangular cavity", ["ngsolve"]),
    case("cavity-round", "A copper can, 40 mm bore, 30 mm deep: TM010 and TE111, frequency and Q", round_cavity,
         {"tm010_ghz": [5.737126, "0.05%"], "tm010_q": [13754, "1%"], "te111_ghz": [6.652754, "0.05%"],
          "te111_q": [15366, "1%"], "te111_twins": [2, 0]}, "Bessel zeros 2.404826 and 1.841184; textbook Q", ["ngsolve"]),
    case("cavity-ball", "A 40 mm spherical void in a copper block: first resonance, Q, and how many modes share it",
         ball_cavity, {"f_ghz": [6.545587, "0.05%"], "q": [17980, "1%"], "twins": [3, 0]},
         "TM101: k a = 2.743707, the first root of (x j1)' = 0; Q = (a / skin depth) (1 - 2 / (k a)^2)", ["ngsolve"]),
    case("cavity-coax", "Half-wave coaxial resonator, 10 mm rod in a 30 mm bore, 40 mm long, copper", coax_cavity,
         {"f_ghz": [3.747406, "0.05%"], "q": [5405.5, "1%"]}, "f = c/2L; TEM field integrated by hand over the walls",
         ["ngsolve"]),
    case("cavity-dielectric", "A 40 x 10 x 30 mm box with a 10 mm slab of eps_r 4, tan d 0.001, against one end",
         loaded_cavity, {"f1_ghz": [4.916493, "0.05%"], "q1": [1000 / 0.707235, "0.5%"], "f2_ghz": [7.183415, "0.05%"],
                         "q2": [1000 / 0.911517, "0.5%"]},
         "transverse resonance of the two regions; Q = 1/(share of energy in the slab x tan d)", ["ngsolve"]),
    case("coil-pair", "Two 1000 ampere-turn coils (30 to 50 mm, 10 mm high) 20 mm apart on one axis: pull and mutual "
         "inductance?", two_coils, {"fz_n": [0.72988, "1%"], "mutual_mh": [0.101261, "1%"]},
         "Maxwell's loop formulas summed over 12^4 filament pairs", ["ngsolve"]),
    case("ball-in-field", "A mu_r 1000 ball of 10 mm radius in a uniform 0.1 T: B inside, and 5 mm above it",
         ball_in_field, {"inside_t": [0.1 * 3000 / 1002, "0.5%"], "above_t": [0.1 * (1 + 2 * 999 / 1002 * (2 / 3) ** 3), "0.5%"]},
         "exact sphere in a uniform field", ["ngsolve"]),
    case("cube-magnets", "Two 10 mm cubes of Br 1.2 T, 2 mm apart, attracting: pull on each?", cube_magnets,
         {"pull_n": [21.128, "1%"], "back_n": [-21.128, "1%"]}, "magnetic charge on the four pole faces, integrated",
         ["ngsolve"]),
    case("ring-core", "A structural-steel ring core, 40 to 60 mm, wound with 5000 ampere-turns: B near the bore and near "
         "the rim?", ring_core, {"b_21mm_t": [2.0755, "0.3%"], "b_29mm_t": [2.0086, "0.3%"]},
         "H = NI / 2 pi r and the steel's published B-H points by hand", ["ngsolve"]),
    case("team-20", "TEAM problem 20: pull on the centre pole at 5000 ampere-turns, deep in saturation", team20(5000),
         {"force_n": [80.1, "5%"]}, "measured value of the TEAM workshop", ["ngsolve"]),
    case("cavity-l-shape", "An L-shaped copper cavity, 20 x 20 less 10 x 10, 10 mm high: first resonance and Q", l_cavity,
         {"f_ghz": [14.81403, "0.05%"], "q": [6383, "2%"]}, "first eigenvalue of the L, 9.6397238 (Fox, Henrici and Moler "
         "1967); Q from own 2-D 7th-order solve graded to 2 um at the corner", ["ngsolve"]),
    case("cavity-reentrant", "A 60 mm can, 30 mm deep, with a 20 mm post that stops 0.5 mm short of the lid: first resonance",
         reentrant_cavity, {"f_ghz": [0.726378, "0.05%"]}, "own axisymmetric solve graded to the post's edge", ["ngsolve"]),
    case("cavity-ball-in-void", "A housing with a 40 mm spherical void and a loose 16 mm metal ball in its middle: "
         "first resonance and Q", ball_in_void, {"f_ghz": [5.210388, "0.05%"], "q": [13234.9, "1%"]},
         "TM101 between concentric spheres: spherical Bessel functions, losses integrated over both", ["ngsolve"]),
    case("far-probe", "Field of a 10 mm cube magnet 0.2 mm over its pole, and 25 and 75 mm from its centre to the side",
         far_probe, {"b1_mt": [503.933, "0.3%"], "b2_mt": [-6.07855, "0.5%"], "b3_mt": [-0.226338, "0.5%"]},
         "charge on the two pole faces, closed form", ["ngsolve"]),
    case("sheet-iron", "A disc magnet 1 mm over a 0.35 mm lamination, 30 mm wide: pull, and field above", magnet_on_sheet,
         {"pull_n": [4.5947, "2%"], "above_t": [0.227865, "1%"]}, "own axisymmetric solve, two meshes and two orders "
         "(4.5947, 4.5947)", ["ngsolve"]),
    case("magnet-in-ring", "A disc magnet in an iron ring of the same volume and centre: field in the middle", magnet_in_ring,
         {"middle_t": [0.57161, "0.5%"]}, "own axisymmetric solve with air to 2 m", ["ngsolve"]),
    case("bh-in-ka-per-m", "A ring core whose B-H table was typed in kA/m", ka_per_m, "refuse",
         "0.5 T at 0.1 A/m is a relative permeability of 4 million", ["ngsolve"]),
    case("touching-iron", "Force on iron stuck to a magnet, no gap", split_iron, "refuse",
         "the force between touching bodies needs a gap to act across", ["ngsolve"]),
]

ELMER, NGS = ["thermal_transient"], ["ngsolve"]
REGIME, UNIT, SIZE = "out-of-regime", "wrong-unit", "implausible-magnitude"
_CU = 5.8e7
_SS_BLOCK = dict(mass_g=4000, power_w=200, area_mm2=4e4, t_ambient_c=25)     # 100 x 100 x 50 mm, V/A = 12.5 mm
CASES += [
    # Adversarial: wrong units and impossible values, then a model past its regime, then the controls.
    bad("conduction-eps-absolute", UNIT, "Capacitance of a bar of air, its permittivity typed as 8.854e-12", charged_bar(8.854e-12),
        r"eps_r.*relative", "eps_r is relative to vacuum, 1 to 1e5: the capacitance came out 1e11 times too small", ELMER),
    bad("conduction-sigma-is-resistivity", UNIT, "Resistance of a copper bar given 1.72e-8, copper's resistivity in ohm m",
        powered_bar({"sigma": 1.72e-8}), r"sigma.*(resistivity|not physical)", "copper conducts 5.8e7 S/m: 3e15 out", ELMER),
    bad("conduction-sigma-magnitude", UNIT, "Resistance of a busbar with sigma = 5.8", powered_bar({"sigma": 5.8}),
        r"sigma.*(S/m|conductiv)", "a metal conducts 1e4 to 6e7 S/m; 5.8 is copper's mantissa without its 1e7", ELMER),
    bad("conduction-hotter-than-any-solid", UNIT, "20 W into an aluminium bar, typed in mW",
        bar_field("thermal", "AL6061-T6", {"flux_w": 20000}, {"h": 500, "t_ambient_c": 25}), r"t_max_c.*(melt|not physical)",
        "20 kW through 1 cm2 at h = 500 is a rise of 400 000 K", ELMER),
    bad("conduction-below-absolute-zero", REGIME, "A bar cooled by drawing 200 W out of one end", bar_field(
        "thermal", "AL6061-T6", {"flux_w": -200}, {"h": 500, "t_ambient_c": 25}), r"absolute zero",
        "at h = 500 over 1 cm2 the film would need 4000 K; from 25 C there are 298", ELMER),
    bad("fem-heat-flux-per-mm2", UNIT, "10 W into the aluminium block with the flux typed per mm2 (CalculiX)", block_fem(4e6, 25),
        r"temperature = .*not physical", "4e6 W/m2 for 4e3: a rise of 60 000 K", ["warpage"]),
    bad("conduction-density-g-cm3", UNIT, "Warm-up of a copper bar with rho = 8.96", cooled_bar(
        {"k": 398, "rho": 8.96, "cp": 385}, duration_s=20), r"rho.*kg/m3", "copper is 8960 kg/m3: it warms 1000 times too fast", ELMER),
    bad("quench-cp-in-kj", UNIT, "Quench of a steel cube with cp = 0.48 (thermal_transient_submit, CAD body)",
        lambda m: quenched_cube(m, k=16, rho=7900, cp=0.48), r"cp.*J/kg", "steel is 480 J/kg/K", ELMER),
    bad("slab-density-g-cm3", UNIT, "Quench of a 20 mm steel slab with rho = 7.9 (thermal_transient_submit, plane wall)",
        said("thermal_transient_submit", half_thickness_mm=10, h_conv=500, duration_s=60, k=16, rho=7.9, cp=500), r"rho.*kg/m3",
        "steel is 7900 kg/m3", ELMER),
    bad("conduction-k-against-its-name", UNIT, "A bar of material 'Copper' whose k is given as 3.98 (W/cm/K)",
        cooled_bar({"material": "Copper", "k": 3.98}), r"k = 3\.98.*Copper", "the card says 398 W/m/K", ELMER),
    bad("conduction-k-in-mw", UNIT, "A copper bar with k = 398000 (mW/m/K)", cooled_bar({"k": 398000}), r"k = .*W/m/K",
        "diamond, the best there is, conducts 2200 W/m/K", ELMER),
    bad("conduction-k-wrong-unit", UNIT, "A copper bar with k = 3.98 (W/cm/K) and nothing that says copper", cooled_bar({"k": 3.98}),
        r"k = 3\.98.*W/m/K", "copper is 398 W/m/K", ELMER,
        known_gap="3.98 W/m/K is a fair ceramic, glass-ceramic or filled epoxy, and the request holds nothing that says copper"),
    bad("conduction-h-off-scale", SIZE, "A cooled bar with h = 1e6 W/m2K", cooled_bar("AL6061-T6", h=1e6), r"\bh = .*W/m2K",
        "steam condensing in drops, the best film measured, gives about 3e5", ELMER),
    bad("induction-sigma-ms-m", UNIT, "Skin effect in copper with sigma = 58 (MS/m)", said("em_induction_submit", conductivity_s_m=58),
        r"conductivity_s_m.*S/m", "copper is 5.8e7 S/m: the skin came out 1000 times too deep", ELMER),
    bad("cht-gas-with-liquid-density", UNIT, "Air at 1 m/s under a wall, its density typed as 1200 (g/m3)",
        said("cht_channel_submit", velocity_m_s=0.02, k_fluid=0.026, rho_fluid=1200, cp_fluid=1005, mu_fluid=1.8e-5, nx=40),
        r"density.*viscosity|turbulent", "no fluid has a liquid's density and a gas's viscosity", ELMER),
    bad("graetz-water-in-g-cm3", UNIT, "Developed Nusselt number of water at 1 m/s with rho = 1.0", said(
        "cht_graetz_submit", velocity_m_s=1.0, rho_fluid=1.0, mu_fluid=1e-3, nx=60, ny=10), r"density.*viscosity",
        "998 kg/m3: Re is 20 000, not 20", ELMER),
    bad("radiation-plate-k-in-mw", UNIT, "Two plates 20 mm apart, the copper one with k = 400000 (mW/m/K)", said(
        "thermal_radiation_submit", t1_c=400, t2_c=25, width_m=0.1, gap_m=0.02, plate_thickness_m=0.005, k_plate=4e5), r"k_plate.*W/m/K",
        "copper is 400 W/m/K", ELMER),
    bad("cavity-eps-off-scale", SIZE, "First resonance of a box filled with eps_r = 1e6", filled_cavity(1e6), r"eps_r.*relative",
        "the best ferroelectrics reach 1e4 to 1e5", NGS),
    bad("magnet-br-impossible", SIZE, "Field of a 10 mm cube magnet of Br 2.0 T", one_magnet(2.0), r"Br = 2 T",
        "Nd2Fe14B itself is magnetised to 1.61 T; the best magnets reach 1.5", NGS),
    bad("applied-field-in-mt", UNIT, "A magnet in an outside field of 100 mT, typed as 100", one_magnet(applied_field_t=[0, 0, 100]),
        r"applied_field_t.*T is not physical", "the strongest steady magnet makes 45 T", NGS),
    bad("coil-current-in-ma", UNIT, "A 100-turn coil of 20 mm2 at 5 A, typed as 5000", hot_wire, r"current density.*A/mm2 is not physical",
        "25 000 A/mm2 melts copper in about 0.1 ms", NGS),
    bad("lumped-power-in-mw", UNIT, "A 120 g aluminium box losing 15 W, typed as 15000", said(
        "thermal_lumped", material="AL6061-T6", mass_g=120, power_w=15000, area_mm2=2e4, h_conv=12), r"temperature with radiation = .*melted",
        "62 500 K above the room by convection, 1900 C with radiation, on 87 C"),
    bad("lumped-below-absolute-zero", REGIME, "A box cooled by drawing 100 W out of it", said(
        "thermal_lumped", material="AL6061-T6", mass_g=120, power_w=-100, area_mm2=2e4, h_conv=12), r"absolute zero",
        "-392 C by the formula"),
    bad("lumped-cp-in-kj", UNIT, "Warm-up time of an aluminium box with c_p = 0.9", said(
        "thermal_lumped", c_p=0.9, mass_g=120, power_w=15, area_mm2=2e4, h_conv=12, duration_s=300), r"c_p.*J/kg",
        "aluminium is 900 J/kg/K: tau is 450 s, not 0.45"),
    bad("transient-1d-alpha-in-mm2-s", UNIT, "Cooling of a steel plate with alpha = 4.1 (mm2/s)", said(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=500, duration_s=60, k=16, alpha_m2_s=4.1), r"alpha_m2_s.*m2/s",
        "304 is 4.1e-6 m2/s"),
    bad("transient-1d-rho-against-its-name", UNIT, "The same plate as SS304 with rho = 8.0", said(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=500, duration_s=60, material="SS304", rho=8.0), r"rho.*kg/m3",
        "304 is 8000 kg/m3"),
    bad("transient-1d-below-absolute-zero", REGIME, "The plate quenched in a bath at -400 C", said(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=500, duration_s=60, material="SS304", t_ambient_c=-400), r"absolute zero",
        "there is no such temperature"),
    bad("h-estimate-nu-in-cst", UNIT, "h of water at 1 m/s along a 100 mm plate, viscosity typed as 1.0 (cSt)", said(
        "h_estimate", geometry="flat_plate", characteristic_mm=100, t_surface_c=60, t_ambient_c=20, velocity_m_s=1, fluid="water",
        k_w_mk=0.6, nu_m2_s=1.0, pr=7.0), r"nu_m2_s", "water is 1.0e-6 m2/s; h came out 1000 times too low"),
    bad("h-estimate-height-in-metres", UNIT, "h of a 0.1 m plate in still air, typed as 0.1 mm", said(
        "h_estimate", geometry="vertical_plate", characteristic_mm=0.1, t_surface_c=65), r"Ra = .*(mm|below)",
        "Ra = 0.003: the plume is far thicker than the plate, and Churchill and Chu's data start at 0.1"),
    bad("composite-wall-thickness-m", UNIT, "2 mm of dielectric on 6 mm of copper typed in metres, 500 C to 25 C", said(
        "thermal_composite_wall", t_in_c=500, t_out_c=25, layers=[{"thickness_mm": 0.002, "k": 2}, {"thickness_mm": 0.006, "k": 398}]),
        r"thickness_mm.*(thick|metres)", "8 um of wall and 470 MW/m2; it is 8 mm and 0.47"),
    bad("composite-wall-thickness-m-films", UNIT, "The same wall between h = 500 films", said(
        "thermal_composite_wall", t_in_c=500, t_out_c=25, h_in=500, h_out=500,
        layers=[{"thickness_mm": 0.002, "k": 2}, {"thickness_mm": 0.006, "k": 398}]), r"thickness_mm.*(thick|metres)",
        "the films hide the flux; 8 um is thinner than cling film"),
    bad("composite-wall-flux-beyond-the-sun", UNIT, "20 mm of copper typed as 0.02 mm, 100 C to 20 C", said(
        "thermal_composite_wall", t_in_c=100, t_out_c=20, layers=[{"thickness_mm": 0.02, "k": 398}]), r"W/m2",
        "1.6 GW/m2; the surface of the Sun gives off 63 MW/m2"),
    bad("composite-wall-k-against-its-name", UNIT, "A 10 mm wall of AL6061-T6 with k = 1.67", said(
        "thermal_composite_wall", t_in_c=100, t_out_c=20, layers=[{"thickness_mm": 10, "material": "AL6061-T6", "k": 1.67}]),
        r"k = 1\.67.*AL6061", "the card says 167 W/m/K"),
    bad("composite-wall-house-in-metres", UNIT, "100 mm of brick and 50 mm of wool typed in metres, films 8 and 25", said(
        "thermal_composite_wall", t_in_c=20, t_out_c=-5, h_in=8, h_out=25,
        layers=[{"thickness_mm": 0.1, "k": 0.7}, {"thickness_mm": 0.05, "k": 0.035}]), r"thickness_mm",
        "U is 0.6 W/m2K, and came out 6", known_gap="0.1 mm at 0.7 W/m/K and 0.05 mm at 0.035 are also a plastic sheet and an air "
        "gap, both ordinary in electronics; nothing in the request says building"),
    bad("solenoid-beyond-any-magnet", SIZE, "An air coil of 20000 turns/m at 1e5 A", said(
        "em_field", kind="solenoid", current_a=1e5, turns_per_m=20000), r"\bT is not physical", "2500 T; the strongest steady magnet makes 45"),
    bad("wire-field-distance-in-metres", UNIT, "Field 50 mm from a busbar at 2000 A, typed as 0.05", said(
        "em_field", kind="wire", current_a=2000, distance_mm=0.05), r"distance_mm.*(inside|wire)",
        "8 T at a point inside the conductor: 2000 A needs a wire of more than 0.36 mm radius even for a millisecond"),
    bad("dc-resistance-ms-m", UNIT, "Resistance of 1 m of 10 mm2 copper with sigma = 58 (MS/m)", said(
        "em_dc_resistance", length_mm=1000, area_mm2=10, conductivity_s_m=58), r"conductivity_s_m.*S/m",
        "1.7 mohm, and came out 1.7 kohm"),
    bad("dc-resistance-ms-m-by-grade", UNIT, "The same in busbar aluminium EN AW-6101 with sigma = 32 (MS/m)", said(
        "em_dc_resistance", length_mm=1000, area_mm2=10, conductor="EN AW-6101", conductivity_s_m=32), r"conductivity_s_m.*MS/m",
        "3.1 mohm, and came out 3.1 kohm; a grade is a metal's name though no card has it"),
    bad("dc-resistance-against-its-name", UNIT, "The same with conductor copper and sigma = 5.8e5 (S/cm)", said(
        "em_dc_resistance", length_mm=1000, area_mm2=10, conductor="copper", conductivity_s_m=5.8e5), r"conductivity_s_m.*Copper",
        "the card says 5.8e7 S/m"),
    bad("dc-resistance-fuse", REGIME, "Current of 48 V straight across 100 mm of 10 mm2 copper", said(
        "em_dc_resistance", length_mm=100, area_mm2=10, conductor="copper", voltage_v=48), r"current density.*A/mm2 is not physical",
        "28 000 A/mm2 melts copper in 0.1 ms"),
    bad("skin-depth-ms-m", UNIT, "Skin depth of copper at 10 kHz with sigma = 58 (MS/m)", said(
        "em_skin_depth", frequency_hz=1e4, conductivity_s_m=58), r"conductivity_s_m.*S/m", "0.66 mm, and came out 660"),
    bad("waveguide-eps-absolute", UNIT, "Cutoff of WR-90 with eps_r = 8.854e-12", said("waveguide_cutoff", a_mm=22.86, eps_r=8.854e-12),
        r"eps_r.*relative", "6.56 GHz, and came out 2.2 million"),
    bad("electrostatic-past-breakdown", UNIT, "Energy in a 40 mm bar of plastic at 10 kV, typed in uV", bar_field(
        "electrostatic", {"eps_r": 3}, {"voltage_v": 1e10}, {"voltage_v": 0}), r"mean field.*V/m",
        "2.5e11 V/m; diamond breaks down at 2e9, plastics near 2e7", ELMER),
    bad("prepared-case-of-a-disowned-one", UNIT, "The slab of rho 7.9 again, by the case_dir its first run left", slab_again(rho=7.9),
        r"rho.*kg/m3", "the deck is the same, so is what is wrong with it", ELMER),
    bad("cht-k-in-mw", UNIT, "The water cold plate with k = 600 (mW/m/K)", said(
        "cht_channel_submit", velocity_m_s=0.05, flux_w_m2=5e3, k_fluid=600, nx=40), r"k_fluid = 600 W/m/K", "water is 0.6", ELMER),
    bad("induction-melts-copper", UNIT, "Copper at 1e4 A/m peak for 1 s, the field typed as 1e6", said(
        "em_induction_heating_submit", conductor="copper", h_surface_a_m=1e6, heat_duration_s=1), r"t_surface_final_k.*(melted|not physical)",
        "10 000 times the power: a rise far past copper's 1085 C", ELMER),
    bad("fem-film-off-scale", UNIT, "The aluminium block cooled by h = 25 W/m2K typed per mm2 (CalculiX)", block_fem(4e3, 25e6),
        r"film_coef = .*W/m2K", "steam condensing in drops gives 3e5", ["warpage"]),
    bad("magnet-of-soft-iron", SIZE, "A magnet of Br 0.2 T whose mu_r is given as 1000", iron_beside_magnet(1000, 1000), r"mu_r = 1000 is iron's",
        "recoil permeability is 1.05 for NdFeB and at most about 5 for AlNiCo", NGS),
    bad("skin-depth-mu-absolute", UNIT, "Skin depth of steel with mu = 1.26e-4 H/m given as mu_r", said(
        "em_skin_depth", frequency_hz=1e4, conductivity_s_m=5e6, mu_r=1.26e-4), r"mu_r.*relative", "mu_r is 100: 2.3 mm, and came out 2 m"),
    bad("skin-depth-at-x-rays", UNIT, "Skin depth of copper at 10 GHz, typed as 1e19", said(
        "em_skin_depth", frequency_hz=1e19, conductor="copper"), r"frequency_hz.*infrared", "copper's DC conductivity holds to about 5e12 Hz"),
    bad("waveguide-in-metres", UNIT, "Cutoff of WR-90, its width typed as 0.02286", said("waveguide_cutoff", a_mm=0.02286),
        r"a_mm.*not metres", "6.56 GHz, and came out 6.56 THz; the smallest standard guide is 57 um wide"),
    bad("waveguide-freq-in-hz", UNIT, "WR-90 at 10 GHz, typed as 1e10", said("waveguide_cutoff", a_mm=22.86, freq_ghz=1e10),
        r"GHz.*not Hz", "1e19 Hz is a gamma ray"),
    bad("solenoid-turns-per-mm", UNIT, "A 100 mm coil of 1 turn per mm, typed as 1", said(
        "em_field", kind="solenoid", current_a=2, turns_per_m=1, length_mm=100, radius_mm=10), r"turns_per_m.*of one turn", "0.1 turn; it has 100"),
    bad("h-estimate-k-in-mw", UNIT, "h of water in a 10 mm bore with k = 600 (mW/m/K)", said(
        "h_estimate", geometry="duct", characteristic_mm=10, length_mm=1000, t_surface_c=60, t_ambient_c=20, velocity_m_s=1, fluid="water",
        k_w_mk=600, nu_m2_s=1e-6, pr=7), r"k_w_mk.*J/m3K", "k Pr / nu is 4.2e9 J/m3K, a thousand times what water holds"),
    bad("h-estimate-beta-scaled", UNIT, "Natural convection in water with beta = 207 (1e-6 /K)", said(
        "h_estimate", geometry="vertical_plate", characteristic_mm=100, t_surface_c=40, t_ambient_c=20, fluid="water",
        k_w_mk=0.6, nu_m2_s=1e-6, pr=7, beta_per_k=207), r"beta_per_k.*1/K", "water is 2.07e-4 /K"),
    bad("h-estimate-beta-per-mille", UNIT, "Natural convection in sea water with beta = 0.21 (1e-3 /K)", said(
        "h_estimate", geometry="vertical_plate", characteristic_mm=100, t_surface_c=40, t_ambient_c=20, fluid="sea water",
        k_w_mk=0.6, nu_m2_s=1e-6, pr=7, beta_per_k=0.21), r"beta_per_k.*critical point", "sea water is 2.6e-4 /K; only a fluid at its critical point has 0.2"),
    bad("h-estimate-bore-in-metres", UNIT, "h of water at 1 m/s in 1 m of 10 mm bore, typed as 0.01 mm", said(
        "h_estimate", geometry="duct", characteristic_mm=0.01, length_mm=1000, t_surface_c=60, t_ambient_c=20, velocity_m_s=1, fluid="water",
        k_w_mk=0.6, nu_m2_s=1e-6, pr=7), r"J/kg.*characteristic_mm", "it would take 3200 bar"),
    bad("h-estimate-fin-gap-in-metres", UNIT, "h of a heat sink with 8 mm gaps, typed as 0.008", said(
        "h_estimate", geometry="fin_channel", characteristic_mm=0.008, length_mm=100, t_surface_c=65), r"narrow a gap.*in mm", "no air passes 8 um"),
    bad("transient-1d-cp-tenfold", UNIT, "Cooling of a steel plate with cp = 4800", said(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=500, duration_s=60, k=16, rho=7900, cp=4800), r"rho x cp.*J/m3K",
        "3.8e7 J/m3K; the most any solid holds is about 5e6, and steel's cp is 480"),
    bad("composite-wall-r-off-scale", UNIT, "A grease joint of 1e-5 m2K/W typed as 1e5", said(
        "thermal_composite_wall", t_in_c=80, t_out_c=40, layers=[{"r_m2k_w": 1e5}, {"thickness_mm": 5, "k": 16}]), r"r_m2k_w.*m2K/W",
        "a cryostat's blanket is 1000"),
    bad("composite-wall-hotter-than-any-solid", UNIT, "A furnace wall with 1500 C typed as 150000", said(
        "thermal_composite_wall", t_in_c=150000, t_out_c=30, h_out=15, layers=[{"thickness_mm": 230, "k": 1.5}]), r"hottest surface = .*C is not physical",
        "nothing is solid above 4000 C"),
    bad("lumped-not-a-number", SIZE, "Warm-up with a power of NaN", said(
        "thermal_lumped", material="AL6061-T6", mass_g=120, power_w=float("nan"), area_mm2=2e4, h_conv=12), r"power_w must be a finite",
        "there is no answer"),
    bad("h-estimate-not-a-number", SIZE, "h of a plate of length NaN", said(
        "h_estimate", geometry="flat_plate", characteristic_mm=float("nan"), t_surface_c=65, velocity_m_s=5), r"characteristic_mm must be > 0",
        "h came back NaN with valid_range_ok true"),
    bad("transient-1d-in-metres", UNIT, "Cooling of a 20 mm steel plate in water, its half thickness typed as 0.01", said(
        "thermal_transient_1d", half_thickness_mm=0.01, h_conv=500, duration_s=20, material="Steel-A36", t_initial_c=800),
        r"half_thickness_mm.*foil", "636 C at the centre after 20 s, and came out 25"),
    bad("slab-in-metres", UNIT, "The same plate solved (thermal_transient_submit, plane wall)", said(
        "thermal_transient_submit", half_thickness_mm=0.01, h_conv=500, duration_s=20, material="Steel-A36", t_initial_c=800),
        r"half_thickness_mm.*foil", "as above", ELMER),
    bad("transient-1d-melted", REGIME, "Cooling of a 20 mm plate of ABS from 1500 C", said(
        "thermal_transient_1d", half_thickness_mm=10, h_conv=100, duration_s=10, material="ABS", t_initial_c=1500),
        r"t_initial_c.*ABS has melted", "ABS burns by 500 C"),
    bad("slab-melted", REGIME, "The same plate solved (thermal_transient_submit, plane wall)", said(
        "thermal_transient_submit", half_thickness_mm=10, h_conv=100, duration_s=10, material="ABS", t_initial_c=1500),
        r"t_initial_c.*ABS has melted", "as above", ELMER),
    bad("induction-saturated-steel", REGIME, "Mild steel in an induction coil of 1000 peak ampere-turns per cm at 10 kHz: how fast does it heat?",
        said("em_induction_heating_submit", conductor="steel-mild", h_surface_a_m=1e5, heat_duration_s=0.01), r"surface field of .* T, and steel saturates",
        "mu_r = 100 at 1e5 A/m is 12.6 T; steel stops near 2 T, where its mu_r is about 16", ELMER),
    bad("cht-turbulent-unsaid", REGIME, "Water at 2 m/s in a 5 mm cold-plate gap, viscosity left out",
        said("cht_channel_submit", velocity_m_s=2.0, flux_w_m2=5e4, nx=40), r"turbulent",
        "Re = 2 H V rho / mu is 11 000 even for water at 0 C (1.8e-3 Pa.s); laminar flow ends at 2300", ELMER),
    bad("linear-iron-no-saturation", REGIME, "A ring core of mu_r 5000 wound with 5000 ampere-turns: B?", linear_core(5000, 5000),
        r"is saturated: ", "a linear core gives mu0 mu_r NI/(2 pi r) = 200 T; steel stops near 2 T", NGS),
    bad("linear-iron-just-saturated", REGIME, "A ring core of mu_r 1000 wound with 270 ampere-turns: B?", linear_core(270, 1000),
        r"is saturated: ", "2.16 T by the linear law, at 1700 A/m; steel is at 1.55 T there and needs 150 000 A/m for 2.2 T", NGS),
    bad("lumped-high-biot", REGIME, "200 W in a 100 x 100 x 50 mm block of 304 in fast water, h = 500: how hot?",
        said("thermal_lumped", material="SS304", h_conv=500, **_SS_BLOCK), r"Biot.*body_conduction_submit",
        "Bi = h (V/A) / k = 500 x 0.0125 / 16 = 0.39; one temperature describes a body up to 0.1"),
    bad("lumped-high-biot-plastic", REGIME, "The same block in ABS, warmed by 5 W in moving air", said(
        "thermal_lumped", material="ABS", mass_g=525, power_w=5, area_mm2=4e4, h_conv=30), r"Biot.*body_conduction_submit",
        "Bi = 30 x 0.0125 / 0.17 = 2.2"),
    bad("lumped-high-biot-by-cp", REGIME, "The ABS block in water, its c_p given and no material", said(
        "thermal_lumped", c_p=1300, mass_g=525, power_w=5, area_mm2=4e4, h_conv=500), r"Biot.*(material|k_w_mk)",
        "Bi = 37. No metal has a c_p of 1300, and no plain plastic brings 500 W/m2K x 13 kg/m2 under 0.1"),
    bad("lumped-high-biot-unsaid", REGIME, "The 304 block in water, by c_p = 500 alone", said("thermal_lumped", c_p=500, h_conv=500, **_SS_BLOCK),
        r"Biot.*(material|k_w_mk)", "Bi = 0.39",
        known_gap="aluminium or copper of this mass and area would pass, and c_p does not say which metal it is: the answer comes "
                  "with valid_range_ok null and a warning that Biot is unchecked, not false"),
    bad("h-estimate-transonic", REGIME, "h on a plate in air at 250 m/s", said(
        "h_estimate", geometry="flat_plate", characteristic_mm=100, t_surface_c=60, t_ambient_c=20, velocity_m_s=250), r"Mach",
        "Mach 0.73: the air at the wall is 30 K hotter than the stream, and h acts on that"),
    bad("h-estimate-liquid-air", REGIME, "h of a plate at -220 C in air at -200 C", said(
        "h_estimate", geometry="vertical_plate", characteristic_mm=100, t_surface_c=-220, t_ambient_c=-200), r"liquid",
        "air boils at -194 C"),
    bad("solenoid-core-near-knee", REGIME, "An iron-cored coil run to 1.4 T by the linear formula", coil(mu_r=28),
        r"(knee|satur)", "mu0 x 28 x 20000 x 2 = 1.41 T; steel's mu_r falls from 4400 at 1.3 T to 1100 at 1.5"),
    bad("cht-water-boils", REGIME, "A water cold plate at 20 W/cm2 and 5 mm/s: how hot is the wall?", said(
        "cht_channel_submit", velocity_m_s=0.005, flux_w_m2=2e5, nx=40), r"water at .* C boils", "the outlet alone would be 210 C", ELMER),
    bad("radiation-near-field", REGIME, "Radiation from 400 C across a gap of 1 um", said(
        "thermal_radiation_submit", t1_c=400, t2_c=25, width_m=1e-5, gap_m=1e-6, plate_thickness_m=1e-6, n_x=40), r"gap_m.*waves",
        "the heat's waves are 4.3 um long there; near fields carry many times the black-body flux", ELMER),
    bad("induction-past-curie", REGIME, "Mild steel of mu_r 16 heated for 5 s at 1e5 A/m", said(
        "em_induction_heating_submit", conductor="steel-mild", mu_r=16, h_surface_a_m=1e5, heat_duration_s=5), r"stops being magnetic at 770 C",
        "iron is not magnetic above 770 C, so the skin deepens fourfold there", ELMER),
    case("h-estimate-boiling-wall", "h of water at 1 atm along a plate at 170 C", said(
        "h_estimate", geometry="flat_plate", characteristic_mm=100, t_surface_c=170, t_ambient_c=20, velocity_m_s=1, fluid="water"),
        {"not_trusted": r"170 C, boils"}, "the film, 95 C, is liquid; at the wall it boils", kind=REGIME),       # needs CoolProp, so not fast
    bad("h-estimate-buoyancy-dominates", REGIME, "h on a 100 mm plate 40 K above air that drifts at 0.05 m/s", said(
        "h_estimate", geometry="flat_plate", characteristic_mm=100, t_surface_c=65, t_ambient_c=25, velocity_m_s=0.05), r"Gr / Re\^2.*buoyancy",
        "Gr / Re^2 is about 50: the plate's own plume moves faster, and h is 6, not 2"),
    bad("skin-depth-of-muscle-at-2-ghz", REGIME, "Skin depth of muscle, 1.74 S/m, at 2.45 GHz", said(
        "em_skin_depth", frequency_hz=2.45e9, conductivity_s_m=1.74, conductor="muscle"), r"displacement current.*eps_r",
        "eps_r is 53, so sigma is a third of omega eps: 22 mm by the exact law of a lossy medium, not 7.7"),
    bad("skin-depth-anomalous", REGIME, "Skin depth at 1 GHz of copper of residual resistance ratio 100 at 4 K", said(
        "em_skin_depth", frequency_hz=1e9, conductivity_s_m=5.8e9), r"electrons fly .*anomalous",
        "0.2 um by the formula; its electrons fly 4 um between collisions"),
    # The controls: ordinary questions near those limits, which every guard must let through.
    good("ok-conduction-ceramic", "20 W along an alumina bar, k = 25, h = 2e4 below", cooled_bar({"k": 25}, h=2e4, keys=("t_max_c",)),
         {"t_max_c": [25 + 20 / 1e-4 * (0.04 / 25 + 1 / 2e4), "0.5%"]}, "q (L/k + 1/h) + 25 C", ELMER),
    good("ok-conduction-named-with-k", "The bar as 'Copper' with a k of 350, an alloy's", cooled_bar(
        {"material": "Copper", "k": 350}, h=2e4, keys=("t_max_c",)), {"t_max_c": [25 + 2e5 * (0.04 / 350 + 1 / 2e4), "0.5%"]},
        "q (L/k + 1/h) + 25 C", ELMER),
    good("ok-conduction-filled-plastic", "10 mA through a bar of ABS filled to 100 S/m, the plastic named", powered_bar(
        {"material": "ABS", "sigma": 100}, keys=("resistance_ohm",), amps=0.01), {"resistance_ohm": [4.0, "0.5%"]}, "L / (sigma A)", ELMER),
    good("ok-induction-weak-field", "Mild steel at 1000 A/m peak, 10 kHz", stands(
        "em_induction_heating_submit", conductor="steel-mild", h_surface_a_m=1000, heat_duration_s=0.01), {},
        "mu0 x 100 x 1000 = 0.13 T, well under saturation", ELMER),
    good("ok-cold-plate-laminar", "Water at 0.1 m/s in a 5 mm gap", stands("cht_channel_submit", velocity_m_s=0.1, flux_w_m2=5e3, nx=40), {},
         "Re is 1000 at 20 C", ELMER),
    good("ok-graetz", "The Graetz channel as it comes", stands("cht_graetz_submit"), {}, "a viscous liquid at Re = 25", ELMER),
    good("ok-radiation-gap", "Two copper plates 20 mm apart", stands(
        "thermal_radiation_submit", t1_c=400, t2_c=25, width_m=0.1, gap_m=0.02, plate_thickness_m=0.005), {}, "k is 400 W/m/K", ELMER),
    good("ok-linear-iron", "The ring core of mu_r 1000 at 120 ampere-turns", linear_core(120, 1000, keep=True),
         {"b_t": [0.96, "1%"]}, "mu0 mu_r NI / (2 pi r) at 25 mm", NGS),
    good("ok-strongest-magnet", "A 10 mm cube of N55, Br 1.5 T", one_magnet(1.5, keys=("energy_j",)), {}, "N55 is 1.47 to 1.52 T", NGS),
    good("ok-fem-block", "The aluminium block, 10 W in and h = 25 W/m2K (CalculiX)", block_fem_stands, {"max_c": [87.1, "3%"]},
         "10 W / (25 x 65 cm2) = 61.5 K above 25 C, and 0.5 K through the block", ["warpage"]),
    good("ok-prepared-case-again", "The slab of rho 7900 again, by its case_dir", slab_again(rho=7900, keys=("scalars_final",)), {},
         "the deck is as it was built", ELMER),
    good("ok-charged-plastic", "A 40 mm bar of plastic at 10 kV", bar_field(
        "electrostatic", {"eps_r": 3}, {"voltage_v": 1e4}, {"voltage_v": 0}, keys=("capacitance_f",)), {"capacitance_f": [6.641e-14, "0.5%"]},
         "eps0 eps_r A / d", ELMER),
    good("ok-resistance-by-one-volt", "Resistance of a 40 mm copper bar from 1 V across it", bar_field(
        "current", "copper", {"voltage_v": 1}, {"voltage_v": 0}, keys=("resistance_ohm",)), {"resistance_ohm": [6.897e-6, "0.5%"]},
         "L / (sigma A)", ELMER),
    good("ok-lumped-aluminium", "A 120 g aluminium box, 15 W, h = 12", stands(
        "thermal_lumped", "t_steady_c", material="AL6061-T6", mass_g=120, power_w=15, area_mm2=2e4, h_conv=12),
        {"t_steady_c": [87.5, 0.1]}, "Bi = 0.0003"),
    good("ok-lumped-near-the-limit", "The 304 block at h = 100, painted black", stands(
        "thermal_lumped", "t_steady_c", material="SS304", h_conv=100, emissivity=0.9, **_SS_BLOCK), {"t_steady_c": [75, 0.1]},
        "Bi = (100 + 7) x 0.0125 / 16 = 0.084"),
    good("ok-lumped-thin-by-cp", "A 100 g electronics box of 300 cm2 with c_p = 900 alone, h = 3", stands(
        "thermal_lumped", "t_steady_c", c_p=900, mass_g=30, power_w=1, area_mm2=3e4, h_conv=3), {"t_steady_c": [36.1, 0.1]},
        "1 kg/m2 at 9 W/m2K stays under Bi 0.1 in any solid from plain plastic up"),
    good("ok-transient-1d-rubber", "A rubber slab, alpha 8e-8 m2/s", stands(
        "thermal_transient_1d", half_thickness_mm=5, h_conv=20, duration_s=600, k=0.15, alpha_m2_s=8e-8), {}, "natural rubber"),
    good("ok-h-estimate-bond-wire", "h of a 0.1 mm wire in still air", stands(
        "h_estimate", geometry="horizontal_cylinder", characteristic_mm=0.1, t_surface_c=65), {}, "cylinder data go down to Ra = 1e-5"),
    good("ok-h-estimate-oil", "h of oil at 1 m/s in a 20 mm bore, its properties given", stands(
        "h_estimate", geometry="duct", characteristic_mm=20, length_mm=1000, t_surface_c=60, t_ambient_c=40, velocity_m_s=1,
        fluid="oil", k_w_mk=0.14, nu_m2_s=4.6e-5, pr=600), {}, "ISO VG 46"),
    good("ok-composite-wall-films", "A 25 um bond line and 35 um of copper on 1.6 mm of FR4", stands(
        "thermal_composite_wall", "r_total_m2k_w", t_in_c=80, t_out_c=40,
        layers=[{"thickness_mm": 0.025, "k": 3}, {"thickness_mm": 0.035, "k": 398}, {"thickness_mm": 1.6, "k": 0.3}]),
        {"r_total_m2k_w": [5.3418e-3, "0.1%"]}, "series resistances by hand"),
    good("ok-composite-wall-bond-line", "A 25 um bond line alone, 1 K across it", stands(
        "thermal_composite_wall", "q_w_m2", t_in_c=81, t_out_c=80, layers=[{"thickness_mm": 0.025, "k": 3}]), {"q_w_m2": [1.2e5, "0.1%"]},
        "k dT / t"),
    good("ok-composite-wall-cling-film", "Heat through 12 um of film between two airs", stands(
        "thermal_composite_wall", "u_w_m2k", t_in_c=5, t_out_c=25, h_in=8, h_out=8, layers=[{"thickness_mm": 0.012, "k": 0.3}]),
        {"u_w_m2k": [3.9994, "0.01%"]}, "1 / (2/8 + 4e-5)"),
    good("ok-composite-wall-sintered-silver", "A 15 um die attach, 1 K across it", stands(
        "thermal_composite_wall", "q_w_m2", t_in_c=81, t_out_c=80, layers=[{"thickness_mm": 0.015, "k": 200}]), {"q_w_m2": [1.3333e7, "0.1%"]}, "k dT / t"),
    good("ok-transient-1d-cryogenic", "A copper plate at 20 K, k 2000 and cp 7", stands(
        "thermal_transient_1d", half_thickness_mm=5, h_conv=500, duration_s=10, k=2000, rho=8960, cp=7, t_initial_c=-253, t_ambient_c=-269), {},
        "copper loses its heat capacity and gains conductivity in the cold"),
    good("ok-transient-1d-foil", "A 20 um steel foil after 0.1 s in water", stands(
        "thermal_transient_1d", half_thickness_mm=0.01, h_conv=500, duration_s=0.1, material="Steel-A36", t_initial_c=800), {}, "1.3 time constants"),
    good("ok-transient-1d-in-hot-gas", "A 20 mm copper plate after 10 s in 1400 C gas", stands(
        "thermal_transient_1d", "t_surface_c", half_thickness_mm=10, h_conv=100, duration_s=10, material="Copper", t_initial_c=20, t_ambient_c=1400),
        {"t_surface_c": [20 + 1380 * (1 - math.exp(-100 * 10 / (8960 * 385 * 0.01))), "3%"]}, "1 - exp(-h t / (rho cp L)): the gas is past copper's 1085 C, the copper is not"),
    good("ok-slab-in-hot-gas", "The same plate solved", stands(
        "thermal_transient_submit", "t_surface_c", half_thickness_mm=10, h_conv=100, duration_s=10, material="Copper", t_initial_c=20, t_ambient_c=1400),
        {"t_surface_c": [20 + 1380 * (1 - math.exp(-100 * 10 / (8960 * 385 * 0.01))), "3%"]}, "as above", ELMER),
    good("ok-h-estimate-oil-plate", "h of hot engine oil along a 5 m plate at 2 m/s", stands(
        "h_estimate", "h_conv_w_m2k", geometry="flat_plate", characteristic_mm=5000, t_surface_c=20, t_ambient_c=60, velocity_m_s=2,
        fluid="engine oil", k_w_mk=0.1444, nu_m2_s=2.485e-4, pr=2962), {"h_conv_w_m2k": [55.2, "1%"]}, "Cengel, Example 7-1: a laminar layer"),
    good("ok-h-estimate-developed-duct", "h of water at 0.05 m/s in a 5 mm tube, its length not said", stands(
        "h_estimate", "nusselt", geometry="duct", characteristic_mm=5, t_surface_c=60, t_ambient_c=20, velocity_m_s=0.05, fluid="water",
        k_w_mk=0.63, nu_m2_s=6.6e-7, pr=4.3), {"nusselt": [3.66, "0.5%"]}, "developed laminar flow at constant wall temperature"),
    bad("h-estimate-duct-in-metres", UNIT, "h of water in a 5 mm tube whose bore is given in metres, its length not said", said(
        "h_estimate", geometry="duct", characteristic_mm=0.005, t_surface_c=60, t_ambient_c=20, velocity_m_s=0.05, fluid="water",
        k_w_mk=0.63, nu_m2_s=6.6e-7, pr=4.3), r"developed laminar.*is in mm", "461 kW/m2K, a thousand times the tube's"),
    bad("h-estimate-oil-tube-no-length", REGIME, "h of oil of Pr 600 at 1 m/s in a 10 mm tube, its length not said", said(
        "h_estimate", geometry="duct", characteristic_mm=10, t_surface_c=20, t_ambient_c=60, velocity_m_s=1, fluid="engine oil",
        k_w_mk=0.14, nu_m2_s=5e-5, pr=600), r"right within 20 % past 9e\+03 diameters.*pass length_mm",
        "Hausen: 1 m of it has Nu 18, not the 3.66 the flow settles to after 90 m"),
    good("ok-h-estimate-board-face-down", "h under a 100 x 100 mm board at 65 C, hot face down", stands(
        "h_estimate", "nusselt", geometry="horizontal_plate_down", characteristic_mm=25, t_surface_c=65, t_ambient_c=25),
        {"nusselt": [0.52 * 4.47e4 ** 0.2, "3%"]}, "Incropera 7th ed., eq. 9.32: 0.52 Ra^(1/5) from Ra = 1e4"),
    good("ok-h-estimate-pressurised-water", "h of water at 310 C and 155 bar in a 12 mm channel, 5 m/s, its properties given", stands(
        "h_estimate", "h_conv_w_m2k", geometry="duct", characteristic_mm=12, length_mm=4000, t_surface_c=340, t_ambient_c=310, velocity_m_s=5,
        k_w_mk=0.54, nu_m2_s=1.2e-7, pr=0.92), {"h_conv_w_m2k": [0.023 * 5e5 ** 0.8 * 0.92 ** 0.4 * 0.54 / 0.012, "15%"]}, "Dittus-Boelter"),
    good("ok-h-estimate-hydrogen", "h on a generator rotor in hydrogen at 180 m/s, the properties given and the gas not named", stands(
        "h_estimate", geometry="flat_plate", characteristic_mm=500, t_surface_c=90, t_ambient_c=45, velocity_m_s=180, k_w_mk=0.19, nu_m2_s=2.9e-5,
        pr=0.7), {}, "sound does 1350 m/s in it: Mach 0.13"),
    good("ok-h-estimate-near-critical", "Natural convection of CO2 at 80 bar and 36 C, beta 0.08", stands(
        "h_estimate", geometry="vertical_plate", characteristic_mm=50, t_surface_c=40, t_ambient_c=32, fluid="scCO2", k_w_mk=0.06, nu_m2_s=6.5e-8,
        pr=5, beta_per_k=0.08), {}, "a fluid near its critical point expands that much"),
    good("ok-h-estimate-drift", "h on the plate at 1 m/s", stands(
        "h_estimate", geometry="flat_plate", characteristic_mm=100, t_surface_c=65, t_ambient_c=25, velocity_m_s=1), {}, "Gr / Re^2 = 0.1"),
    good("ok-h-estimate-rarefied", "h of a plate in air at 6 mbar, its properties given", stands(
        "h_estimate", geometry="flat_plate", characteristic_mm=500, t_surface_c=60, t_ambient_c=20, velocity_m_s=50, k_w_mk=0.027, nu_m2_s=2.9e-3,
        pr=0.71), {}, "nu goes as one over the pressure"),
    good("ok-skin-depth-mu-metal", "Skin depth of mu-metal at 50 Hz", stands(
        "em_skin_depth", "skin_depth_mm", frequency_hz=50, conductivity_s_m=1.7e6, mu_r=1e5), {"skin_depth_mm": [0.1726, "0.1%"]},
        "sqrt(2 / (w mu0 mu_r sigma))"),
    good("ok-waveguide-terahertz", "WM-57 at 4 THz", stands("waveguide_cutoff", "cutoff_ghz", a_mm=0.057, freq_ghz=4000),
         {"cutoff_ghz": [2629.8, "0.01%"]}, "c / 2a"),
    good("ok-solenoid-core", "A short iron rod in a coil, 0.5 T", stands(
        "em_field", kind="solenoid", current_a=2, turns_per_m=20000, mu_r=2000, length_mm=60, radius_mm=20), {}, "N limits the rod's gain"),
    good("ok-solenoid-core-on-its-curve", "A closed M-19 core at 1.4 T with the mu_r it has there", stands(
        "em_field", "b_mt", kind="solenoid", current_a=1, turns_per_m=435.3, mu_r=2559), {"b_mt": [1400, "0.1%"]}, "a point of the M-19 curve"),
    good("ok-wire-field", "Field 1 mm from a wire at 10 A", stands("em_field", "b_mt", kind="wire", current_a=10, distance_mm=1),
         {"b_mt": [2.0, "0.1%"]}, "mu0 I / (2 pi r)"),
    good("ok-skin-depth-sea-water", "Skin depth of sea water at 10 kHz", stands(
        "em_skin_depth", "skin_depth_m", frequency_hz=1e4, conductivity_s_m=4, conductor="sea water"), {"skin_depth_m": [2.5165, "0.1%"]},
        "sqrt(2 / (w mu0 sigma))"),
    good("ok-conduction-sea-water", "Resistance of a 40 mm cell of sea water, 1 mA", powered_bar(
        {"material": "sea water", "sigma": 4}, keys=("resistance_ohm",), amps=1e-3), {"resistance_ohm": [100, "0.5%"]}, "L / (sigma A)", ELMER),
    case("ok-dc-resistance-at-4-k", "Resistance of 1 km of 1 mm2 copper stabiliser at 4 K, sigma 6e9", lambda m: (lambda r: {
        "says_cold": int(r["valid_range_ok"] is None and "few kelvin" in str(r["warnings"])), "resistance_ohm": r["resistance_ohm"]})(m.call(
            "em_dc_resistance", length_mm=1e6, area_mm2=1.0, conductivity_s_m=6e9)), {"says_cold": [1, 0], "resistance_ohm": [1 / 6, "0.1%"]},
         "L / (sigma A); nobody said it is cold, so the tool cannot vouch for it", fast=True),
    case("ok-induction-heating-at-4-k", "Induction heating of that copper at 50 Hz and 1000 A/m", lambda m: (lambda r: {
        "says_cold": int(r["valid_range_ok"] is None and "few kelvin" in str(r["warnings"])), "energy_balance_ratio": r["energy_balance_ratio"]})(said(
            "em_induction_heating_submit", conductor="copper", conductivity_s_m=6e9, frequency_hz=50, h_surface_a_m=1000, heat_duration_s=0.01)(m)["result"]),
         {"says_cold": [1, 0], "energy_balance_ratio": [1, "1%"]}, "as above; the heat goes with 1 / (sigma delta)", ELMER),
    case("ok-dc-resistance-of-who-knows-what", "Resistance of a PCB trace with sigma 58", lambda m: (lambda r: {
        "undecided": int(r["valid_range_ok"] is None and "MS/m" in str(r["warnings"]))})(m.call(
            "em_dc_resistance", length_mm=100, area_mm2=0.035, conductor="PCB trace", conductivity_s_m=58)), {"undecided": [1, 0]},
         "a printed carbon track has 58 S/m, a copper one 58 MS/m, and the name does not say which", fast=True),
    good("ok-dc-resistance-on-a-chip", "0.017 V along 0.1 mm of a 0.02 um2 copper line", stands(
        "em_dc_resistance", "current_a", length_mm=0.1, area_mm2=2e-8, conductor="copper", voltage_v=0.017), {"current_a": [1.972e-4, "0.1%"]},
        "1 MA/cm2, the usual design limit of electromigration"),
    good("ok-dc-resistance-graphite", "A graphite electrode with sigma 1.2e5", stands(
        "em_dc_resistance", "resistance_ohm", length_mm=1000, area_mm2=1e4, conductivity_s_m=1.2e5, voltage_v=2),
        {"resistance_ohm": [8.333e-4, "0.1%"]}, "L / (sigma A)"),
    good("ok-dc-resistance-filled-plastic", "A strip of conductive ABS, the plastic named", stands(
        "em_dc_resistance", "resistance_ohm", length_mm=100, area_mm2=10, conductor="ABS", conductivity_s_m=5.8),
        {"resistance_ohm": [1724, "0.1%"]}, "L / (sigma A)"),
    # numbers in their bands that contradict each other, or what the call names
    bad("transient-1d-k-in-w-per-mm", UNIT, "Cooling of a 304 plate with k = 0.0162 (W/mm/K)", said(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=500, duration_s=120, k=0.0162, rho=8000, cp=500, t_initial_c=200),
        r"k / \(rho x cp\).*not physical.*W/mm/K", "the centre is at 127 C, and came out 200"),
    bad("transient-1d-alpha-a-hundredfold", UNIT, "The plate with alpha = 4e-4 beside its k of 16.2", said(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=500, duration_s=120, k=16.2, alpha_m2_s=4e-4, t_initial_c=200),
        r"k / alpha_m2_s.*graphite", "304 is 4.05e-6 m2/s; the ratio says it holds a hundredth of a solid's heat"),
    bad("h-duct-water-with-the-prandtl-of-air", SIZE, "h of water at 2 m/s in a 20 mm duct with pr = 0.71", said(
        "h_estimate", geometry="duct", characteristic_mm=20, length_mm=2000, t_surface_c=60, t_ambient_c=40, velocity_m_s=2, fluid="water",
        k_w_mk=0.63, nu_m2_s=0.66e-6, pr=0.71), r"k_w_mk x pr / nu_m2_s.*water", "Pr is 4.3 at 40 C: h is 10400, and came out 4020"),
    bad("skin-depth-magnetic-copper", SIZE, "Skin depth of copper at 10 kHz with mu_r = 100", said(
        "em_skin_depth", frequency_hz=1e4, conductor="copper", mu_r=100), r"mu_r = 100.*not magnetic", "0.66 mm, and came out 0.066"),
    bad("dc-resistance-area-in-m2", UNIT, "Resistance of 1 m of 2.5 mm2 copper, its area as 2.5e-6", said(
        "em_dc_resistance", length_mm=1000, area_mm2=2.5e-6, conductor="copper", voltage_v=1), r"area_mm2.*m2", "6.9 mohm, and came out 6900 ohm"),
    good("ok-transient-1d-vacuum-panel", "An evacuated panel, k 0.0045", stands(
        "thermal_transient_1d", half_thickness_mm=10, h_conv=8, duration_s=3600, k=0.0045, rho=200, cp=800), {}, "fumed silica, 2.8e-8 m2/s"),
    good("ok-transient-1d-moon-soil", "The Moon's soil, k 0.01 at 1700 kg/m3", stands(
        "thermal_transient_1d", half_thickness_mm=100, h_conv=5, duration_s=86400, k=0.01, rho=1700, cp=750), {}, "dust in a vacuum, 7.8e-9 m2/s"),
    good("ok-transient-1d-steel-powder", "A bed of steel powder, k 0.2", stands(
        "thermal_transient_1d", half_thickness_mm=5, h_conv=20, duration_s=600, k=0.2, rho=4300, cp=500), {}, "a laser printer's, 9e-8 m2/s"),
    good("ok-transient-1d-foams", "Aluminium foam, k 8 at 270 kg/m3", stands(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=50, duration_s=60, k=8, rho=270, cp=900), {}, "a tenth of the metal: 3.3e-5 m2/s"),
    good("ok-transient-1d-graphite-foam", "Graphite foam, k 150 at 500 kg/m3", stands(
        "thermal_transient_1d", half_thickness_mm=20, h_conv=50, duration_s=60, k=150, rho=500, cp=700), {}, "4.3e-4 m2/s"),
    good("ok-h-hot-water-in-a-duct", "The duct with the water's own figures", stands(
        "h_estimate", "h_conv_w_m2k", geometry="duct", characteristic_mm=20, length_mm=2000, t_surface_c=60, t_ambient_c=40, velocity_m_s=2,
        fluid="water", k_w_mk=0.63, nu_m2_s=0.66e-6, pr=4.3), {"h_conv_w_m2k": [10360, "1%"]}, "Gnielinski at Re 6.06e4, times 1.046"),
    good("ok-skin-depth-drawn-stainless", "Skin depth at 1 MHz of 304 wire, drawn until mu_r is 5", stands(
        "em_skin_depth", "skin_depth_mm", frequency_hz=1e6, conductor="stainless-304", mu_r=5), {"skin_depth_mm": [0.191, "1%"]},
        "cold work turns some of it to martensite"),
    good("ok-dc-resistance-tungsten-filament", "1 m of 5 um tungsten wire", stands(
        "em_dc_resistance", "resistance_ohm", length_mm=1000, area_mm2=1.96e-5, conductivity_s_m=1.8e7), {"resistance_ohm": [2834, "0.1%"]},
        "L / (sigma A); the finest wire that is drawn by the metre"),
    good("ok-dc-resistance-platinum-film", "A Pt1000 sensor: 47 mm of 10 x 0.5 um track", stands(
        "em_dc_resistance", "resistance_ohm", length_mm=47, area_mm2=5e-6, conductivity_s_m=9.4e6), {"resistance_ohm": [1000, "0.1%"]}, "L / (sigma A)"),
]
