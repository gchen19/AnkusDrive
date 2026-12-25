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


def solve(m, tool, /, **a):
    r = m.job(tool, timeout=120, **a)
    if isinstance(r.get("result"), dict) and r["result"].get("ok") is not False:
        return r["result"]
    raise RuntimeError(str(r)[:300])


def box(m, w, d, h, at=(0, 0, 0)):
    return ask(m, "add_primitive", kind="box", w=w, d=d, h=h, placement=list(at))["handle"]


def combine(m, op, base, tool):
    return ask(m, "boolean_op", op=op, base=base, tool=tool)["handle"]


def face_list(m, handle):
    r = ask(m, "list_faces", handle=handle)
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
]
