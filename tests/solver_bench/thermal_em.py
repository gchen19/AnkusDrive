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


def case(id, problem, run, want, reference, needs=()):
    return {"id": id, "family": "thermal_em", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference}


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
