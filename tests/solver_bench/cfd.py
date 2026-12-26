"""Flow and convection, asked the way an engineer asks. Every CAD body here is the fluid volume."""
import json
import math
import os
import re
import tempfile

OIL = {"mu_pa_s": 2.9, "rho_kg_m3": 890.0}      # thick enough that Re is 0.15: no inertia


def ask(m, tool, /, **a):
    r = m.call(tool, **a)
    if isinstance(r, dict) and "__error__" in r:
        raise RuntimeError(r["__error__"])
    return r


def solve(m, tool, /, **a):
    r = m.job(tool, timeout=240, **a)
    if isinstance(r.get("result"), dict) and r["result"].get("ok") is not False:
        return r["result"]
    raise RuntimeError(str(r)[:300])


def fused(m, *parts):
    """One solid of primitives given as (kind, {arguments})."""
    ask(m, "new_document", name="bench_cfd")
    made = [ask(m, "add_primitive", kind=kind, **a)["handle"] for kind, a in parts]
    for tool in made[1:]:
        made[0] = ask(m, "boolean_op", op="fuse", base=made[0], tool=tool)["handle"]
    return made[0]


def box(x, y, z, w, d, h):
    return "box", {"w": w, "d": d, "h": h, "placement": [x, y, z]}


def bore(d, h, z=0):
    return "cylinder", {"r": d / 2, "h": h, "placement": [0, 0, z]}


def face_at(m, handle, *at):
    """1-based index of the planar face centred at ``at``."""
    r = ask(m, "list_faces", handle=handle)
    if isinstance(r, dict):                          # one JSON text per face
        text, dec, r = r["text"], json.JSONDecoder(), []
        while text := text.lstrip():
            face, end = dec.raw_decode(text)
            r.append(face)
            text = text[end:]
    near = min((f for f in r if f["kind"] == "planar"), key=lambda f: math.dist(f["centroid"], at))
    return int(near["index"].removeprefix("Face"))


def hp(mu, length, flow, d):
    """Hagen-Poiseuille, SI."""
    return 128 * mu * length * flow / (math.pi * d ** 4)


def colebrook(re_d):
    f = 0.02
    for _ in range(60):
        f = (-2 * math.log10(2.51 / (re_d * math.sqrt(f)))) ** -2
    return f


Q_BORE = math.pi * 0.01 ** 2 / 4 * 0.05
STEPPED = hp(2.9, 0.04, Q_BORE, 0.01) + hp(2.9, 0.04, Q_BORE, 0.02)
SQUARE_BEND = 56.908 / 2 * 2.9 * 0.05 * 0.110 / 0.01 ** 2     # Darcy f Re = 56.908, square duct
RE_WATER_20 = 998.2 * 2.0 * 0.02 / 1.002e-3
Q_DYN = 0.5 * 998.2 * 2.0 ** 2
BORDA = (0.5625 + colebrook(RE_WATER_20) * 4 + colebrook(RE_WATER_20 / 2) * 5 / 16) * Q_DYN
PIPE_25 = colebrook(998.2 * 2.0 * 0.025 / 1.002e-3) * 48 * Q_DYN


def _stepped(m):
    body = fused(m, bore(10, 40), bore(20, 40, 40))
    small, large = face_at(m, body, 0, 0, 0), face_at(m, body, 0, 0, 80)
    up = solve(m, "cfd_internal_flow_submit", body=body, inlet_face=small, outlet_face=large,
               velocity_m_s=0.05, base_cell_mm=2.5, **OIL)["pressure_drop_pa"]
    down = solve(m, "cfd_internal_flow_submit", body=body, inlet_face=large, outlet_face=small,
                 velocity_m_s=0.0125, base_cell_mm=2.5, **OIL)["pressure_drop_pa"]
    return {"dp_pa": up, "reversed_dp_pa": down, "reversed_over_forward": down / up}


def _bend(m):
    body = fused(m, box(0, 0, 0, 60, 10, 10), box(50, 0, 0, 10, 60, 10))
    r = solve(m, "cfd_internal_flow_submit", body=body, inlet_face=face_at(m, body, 0, 5, 5),
              outlet_face=face_at(m, body, 55, 60, 5), velocity_m_s=0.05, base_cell_mm=2.0, **OIL)
    return {"dp_pa": r["pressure_drop_pa"]}


def _u_then_z(m):
    out = []
    for y in (0, -20):                               # the second leg turns back, or goes on
        body = fused(m, box(0, 0, 0, 40, 10, 10), box(0, 0, 0, 10, 30, 10), box(30, y, 0, 10, 30, 10))
        out.append(solve(m, "cfd_internal_flow_submit", body=body, inlet_face=face_at(m, body, 5, 30, 5),
                         outlet_face=face_at(m, body, 35, y or 30, 5), velocity_m_s=0.05, base_cell_mm=2.5,
                         end_time=60, **OIL)["case_dir"])
    return {"solved_separately": int(out[0] != out[1])}


def _manifold(m):
    body = fused(m, box(0, 0, 0, 60, 10, 10), box(15, 0, 0, 10, 40, 10), box(40, 0, 0, 10, 40, 10))
    near, far = face_at(m, body, 20, 40, 5), face_at(m, body, 45, 40, 5)
    r = solve(m, "cfd_internal_flow_submit", body=body, inlet_face=face_at(m, body, 0, 5, 5),
              outlet_face=[near, far], velocity_m_s=0.05, base_cell_mm=2.5, **OIL)
    share = {o["face"]: o["flow_fraction"] for o in r["outlets"]}
    return {"near_share": share[near], "far_share": share[far]}


def _turbulent_bore(m):
    body = fused(m, bore(20, 300))
    r = solve(m, "cfd_internal_flow_submit", body=body, inlet_face=face_at(m, body, 0, 0, 0),
              outlet_face=face_at(m, body, 0, 0, 300), velocity_m_s=2.0, turbulence="kOmegaSST", base_cell_mm=5)
    return {"dp_pa": r["pressure_drop_pa"]}


def _expansion(m):
    body = fused(m, bore(20, 80), bore(40, 200, 80))
    r = solve(m, "cfd_internal_flow_submit", body=body, inlet_face=face_at(m, body, 0, 0, 0),
              outlet_face=face_at(m, body, 0, 0, 280), velocity_m_s=2.0, turbulence="kOmegaSST", base_cell_mm=6)
    # the loss follows from the static drop by hand, whichever the tool reports
    return {"loss_pa": r["pressure_drop_pa"] + Q_DYN * (1 - 1 / 16)}


def _pipe_rans(m):
    return {"dp_pa": solve(m, "cfd_internal_flow_submit", diameter_mm=25, length_mm=1200, velocity_m_s=2.0,
                           turbulence="kOmegaSST")["pressure_drop_pa"]}


def _study_two_fluids(m):
    out = {}
    for fluid in ("oil-sae30-20c", "glycerin-20c"):
        r = solve(m, "cfd_mesh_independence_submit", diameter_mm=10, length_mm=200, velocity_m_s=0.05, fluid=fluid,
                  levels=2, n_axial=60, n_radial=10)
        out[fluid[:3] + "_dp_pa"] = r["levels"][0]["value"]
    return out


def tunnel(kind, *, call="cfd_external_flow_submit", part, **a):
    """A run that puts one primitive in the wind tunnel and hands back the tool's whole result."""
    return lambda m: m.job(call, timeout=240, model=fused(m, (kind, part)), **a)


def submit(tool, /, **a):
    return lambda m: m.job(tool, timeout=240, **a)


def call(tool, /, **a):
    return lambda m: m.call(tool, **a)


def _air_bore(speed):
    def run(m):
        body = fused(m, bore(10, 40))
        return m.job("cfd_internal_flow_submit", timeout=240, body=body, inlet_face=face_at(m, body, 0, 0, 0),
                     outlet_face=face_at(m, body, 0, 0, 40), velocity_m_s=speed, fluid="air-20c",
                     turbulence="kOmegaSST", base_cell_mm=2.5, end_time=300)
    return run


def trusting(metric, run):
    """For a control: the number, and 1 if no trust field of the result is false."""
    def both(m):
        r = run(m)
        r = r.get("result", r)                       # a job's, or the reply itself
        if metric not in r:
            raise RuntimeError(f"{r.get('__error__') or r.get('reason')} ... {(r.get('stdout_tail') or '')[-600:]}")
        fields = [d[k] for d in (r, r.get("trust") or {}) for k in ("gated", "trusted", "valid_range_ok") if k in d]
        return {metric: r[metric], "stands": int(bool(fields) and all(fields))}
    return both


def _long_rod(m):
    rod = fused(m, bore(20, 160))
    r = solve(m, "cfd_external_flow_submit", model=rod, velocity_m_s=25.0, flow_direction=[0, 0, 1],
              turbulence="kOmegaSST", surface_refine=[1, 2], end_time=300)
    return {"cd": r["cd"]}


def _cavity(m):
    """de Vahl Davis' air cavity: solve Ra = 1e4, edit nu in the same case for 1e5, solve again."""
    case, n = tempfile.mkdtemp(prefix="bench_cavity_"), 48

    def write(rel, cls, text):
        path = os.path.join(case, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"FoamFile {{ version 2.0; format ascii; class {cls}; object {os.path.basename(rel)}; }}\n{text}\n")

    write("system/blockMeshDict", "dictionary", f"scale 1; vertices ((0 0 0)(1 0 0)(1 1 0)(0 1 0)(0 0 .1)(1 0 .1)(1 1 .1)(0 1 .1)); blocks (hex (0 1 2 3 4 5 6 7) ({n} {n} 1) simpleGrading (1 1 1)); edges (); boundary (hot {{type wall; faces ((0 4 7 3));}} cold {{type wall; faces ((1 2 6 5));}} adia {{type wall; faces ((0 1 5 4)(3 7 6 2));}} fb {{type empty; faces ((0 3 2 1)(4 5 6 7));}}); mergePatchPairs ();")
    write("constant/g", "uniformDimensionedVectorField", "dimensions [0 1 -2 0 0 0 0]; value (0 -9.81 0);")
    write("constant/turbulenceProperties", "dictionary", "simulationType laminar;")
    write("system/controlDict", "dictionary", "application buoyantBoussinesqSimpleFoam; startFrom startTime; startTime 0; stopAt endTime; endTime 1500; deltaT 1; writeControl timeStep; writeInterval 1500; purgeWrite 1; writeFormat ascii; writePrecision 9; timeFormat general;")
    write("system/fvSchemes", "dictionary", "ddtSchemes{default steadyState;} gradSchemes{default Gauss linear;} divSchemes{default none; div(phi,U) bounded Gauss linear; div(phi,T) bounded Gauss linear; div((nuEff*dev2(T(grad(U))))) Gauss linear;} laplacianSchemes{default Gauss linear corrected;} interpolationSchemes{default linear;} snGradSchemes{default corrected;}")
    write("system/fvSolution", "dictionary", 'solvers{p_rgh{solver PCG;preconditioner DIC;tolerance 1e-9;relTol 0.01;} "(U|T)"{solver PBiCGStab;preconditioner DILU;tolerance 1e-10;relTol 0.1;}} SIMPLE{nNonOrthogonalCorrectors 0;pRefCell 0;pRefValue 0;residualControl{p_rgh 1e-7;U 1e-7;T 1e-7;}} relaxationFactors{fields{p_rgh 0.7;} equations{U 0.5;T 0.7;}}')
    walls = '"(hot|cold|adia)"'
    for name, cls, dim, start, bc in (
            ("U", "volVectorField", "[0 1 -1 0 0 0 0]", "(0 0 0)", walls + " {type noSlip;}"),
            ("T", "volScalarField", "[0 0 0 1 0 0 0]", "300", "hot {type fixedValue; value uniform 300.5;} cold {type fixedValue; value uniform 299.5;} adia {type zeroGradient;}"),
            ("p_rgh", "volScalarField", "[0 2 -2 0 0 0 0]", "0", walls + " {type fixedFluxPressure; rho rhok; value uniform 0;}"),
            ("p", "volScalarField", "[0 2 -2 0 0 0 0]", "0", walls + " {type calculated; value uniform 0;}"),
            ("alphat", "volScalarField", "[0 2 -1 0 0 0 0]", "0", walls + " {type calculated; value uniform 0;}")):
        write(f"0/{name}", cls, f"dimensions {dim}; internalField uniform {start}; boundaryField {{ {bc} fb {{type empty;}} }}")
    out, app = {}, "buoyantBoussinesqSimpleFoam"
    for ra in (1e4, 1e5):
        nu = math.sqrt(9.81e-3 * 0.71 / ra)
        write("constant/transportProperties", "dictionary", f"transportModel Newtonian; nu {nu}; beta 1e-3; TRef 300; Pr 0.71; Prt 0.85;")
        if ra == 1e4:
            solve(m, "cfd_internal_flow_submit", case_dir=case, application="blockMesh")
        solve(m, "cfd_internal_flow_submit", case_dir=case, application=app)
        last = max((d for d in os.listdir(case) if d.isdigit()), key=int)
        with open(os.path.join(case, last, "T"), encoding="utf-8") as fh:
            t = [float(v) for v in re.search(r"internalField\s+nonuniform[^(]*\(([^)]*)\)", fh.read()).group(1).split()]
        out[f"nu_ra_{ra:.0f}"] = sum((300.5 - t[j * n]) / (0.5 / n) for j in range(n)) / n
        os.rename(os.path.join(case, last), os.path.join(case, f"done_{ra:.0f}"))
    return out


def _cold_plate(m):
    r = solve(m, "cht_channel_submit", k_solid=200.0, velocity_m_s=0.5, fluid_height_m=0.002, length_m=0.1,
              flux_w_m2=5e4, solid_thickness_m=0.002, nx=13940, ny_fluid=10, ny_solid=2)
    return {"wall_excess_k": r["t_interface_mean_c"] - 20.0, "energy_balance": r["energy_balance_ratio"]}


def _aluminium_wall(m):
    return {"outlet_c": solve(m, "cht_channel_submit", k_solid=200.0)["t_outlet_mean_c"]}


def _graetz(m):
    r = solve(m, "cht_graetz_submit", velocity_m_s=0.02, gap_m=0.002, length_m=0.3, mu_fluid=1e-3, k_fluid=0.6,
              cp_fluid=4180, nx=1700, ny=20)
    return {"nu": r["nu_fit"]}


def _graetz_cooled(m):
    r = solve(m, "cht_graetz_submit", velocity_m_s=0.02, gap_m=0.002, length_m=0.3, mu_fluid=1e-3, k_fluid=0.6,
              cp_fluid=4180, t_in_c=60, t_wall_c=20, nx=1700, ny=20)
    return {"nu": r["nu_fit"], "stands": int(r["valid_range_ok"] is True)}


def _incropera(m):
    h = {}
    for name, a in (("plate", dict(geometry="vertical_plate", characteristic_mm=710, t_surface_c=232, t_ambient_c=23)),
                    ("pipe", dict(geometry="horizontal_cylinder", characteristic_mm=100, t_surface_c=165, t_ambient_c=23)),
                    ("rod", dict(geometry="cylinder_crossflow", characteristic_mm=12.7, t_surface_c=128.4,
                                 t_ambient_c=26.2, velocity_m_s=10))):
        h[name] = ask(m, "h_estimate", **a)["h_conv_w_m2k"]
    return h


def _hot_water(m):
    r = ask(m, "fluid_props", name="water", T_K=353.15)
    return {"viscosity": r["viscosity"], "prandtl": r["prandtl"]}


def case(id, problem, run, want, reference, needs=("cfd",), **more):
    return {"id": id, "family": "cfd", "problem": problem, "needs": list(needs), "run": run, "want": want, "reference": reference, **more}


def adversarial(id, kind, problem, run, names, reference, needs=("cfd",), **more):
    """A question with no answer. ``names`` is the regex the tool's own words must match."""
    return case(id, problem, run, {"not_trusted": names}, reference, needs, kind=kind, **more)


def screen(id, kind, problem, run, names, reference, **more):
    return adversarial(id, kind, problem, run, names, reference, (), fast=True, **more)


def control(id, problem, metric, want, run, reference, needs=()):
    """The nearest legitimate question to an adversarial one: answered, and stood behind."""
    return case(id, problem, trusting(metric, run), {metric: want, "stands": [1, 0]}, reference, needs, fast=not needs)


REGIME, UNIT, MAGNITUDE = "out-of-regime", "wrong-unit", "implausible-magnitude"
PIPE = {"diameter_mm": 25, "length_mm": 1200, "velocity_m_s": 2.0}


CASES = [
    case("stepped_bore_both_ways", "Pressure drop of an oil passage D10x40 opening to D20x40, flowing either way.", _stepped,
         {"dp_pa": [STEPPED, "12%"], "reversed_dp_pa": [STEPPED, "12%"], "reversed_over_forward": [1.0, 0.08]},
         "Hagen-Poiseuille on both lengths, plus a few % of entry and step loss; creeping flow is reversible"),
    case("square_bend_default_mesh", "Pressure drop of an L-shaped 10 mm square oil duct, default settings.", _bend,
         {"dp_pa": [SQUARE_BEND, "8%"]}, "laminar square duct, f Re = 56.908 (Shah and London), over the 110 mm centreline"),
    case("u_then_z_duct", "Compare a U-shaped and a Z-shaped duct of the same volume and surface in one session.", _u_then_z,
         {"solved_separately": [1, 0]}, "two different bodies need two solves"),
    case("manifold_split", "How does an oil manifold share its flow between a near and a far branch?", _manifold,
         {"near_share": [60 / 95, 0.02], "far_share": [35 / 95, 0.02]},
         "creeping flow in one duct section: shares are inverse to the path lengths 35 and 60 mm from the first junction"),
    case("turbulent_cad_bore", "Water at 2 m/s through a D20x300 bore drawn in CAD, RANS.", _turbulent_bore,
         {"dp_pa": [colebrook(RE_WATER_20) * 15 * Q_DYN * 1.15, "28%"]},
         "Colebrook 658 Pa plus 0 to 30% for the developing inlet length"),
    case("borda_carnot", "Pressure lost by water at 2 m/s in a sudden expansion from D20 to D40.", _expansion,
         {"loss_pa": [BORDA, "15%"]}, "Borda-Carnot K = (1 - (d/D)^2)^2 = 0.5625 plus Colebrook friction"),
    case("turbulent_pipe_rans", "Water at 2 m/s in a D25x1200 pipe, RANS.", _pipe_rans,
         {"dp_pa": [PIPE_25, "15%"]}, "Colebrook, 2004 Pa"),
    case("mesh_study_two_fluids", "Mesh study of a D10x200 pipe with SAE30 oil, then with glycerin.", _study_two_fluids,
         {"oil_dp_pa": [hp(0.29, 0.2, Q_BORE, 0.01), "3%"], "gly_dp_pa": [hp(1.41, 0.2, Q_BORE, 0.01), "3%"]}, "Hagen-Poiseuille"),
    case("rod_end_on", "Drag of a D20x160 rod pointing into a 25 m/s wind.", _long_rod,
         {"cd": [0.93, "17%"]}, "Hoerner 1965, blunt cylinder in axial flow: Cd 0.85 to 1.0 for L/D 2 to 8+"),
    case("cavity_edit_and_rerun", "Natural convection in an air cavity: solve Ra 1e4, edit the case to 1e5, run it again.", _cavity,
         {"nu_ra_10000": [2.243, "3%"], "nu_ra_100000": [4.519, "3%"]}, "de Vahl Davis 1983 benchmark solution"),
    case("cold_plate_wall", "How hot is the wall of a water cold plate: 0.5 m/s, 2 mm gap, 5 W/cm2, 100 mm long?", _cold_plate,
         {"wall_excess_k": [20.9, "7%"], "energy_balance": [1.0, 0.03]},
         "marching solution of the thermal entry problem under a laminar parabola, 20.9 K (Leveque's closed form: 20.4 K)", ["thermal_transient"]),
    case("aluminium_wall_outlet", "Outlet temperature of a slow water channel under a heated aluminium wall.", _aluminium_wall,
         {"outlet_c": [20 + 1e4 * 0.1 / (1000 * 0.001 * 0.005 * 4180), 1.5]}, "energy balance q L = m cp dT", ["thermal_transient"]),
    case("graetz_water", "Developed Nusselt number of water between isothermal plates 2 mm apart.", _graetz,
         {"nu": [7.541, "3%"]}, "Shah and London, parallel plates at constant wall temperature", ["thermal_transient"]),
    case("graetz_water_cooled", "The same for warm water that the plates cool.", _graetz_cooled,
         {"nu": [7.541, "3%"], "stands": [1, 0]}, "the same: constant properties know no direction of heat", ["thermal_transient"]),
    case("incropera_convection", "Convection coefficients of a fire screen, a steam pipe and a heated rod in a wind tunnel.", _incropera,
         {"plate": [7.0, "20%"], "pipe": [7.78, "20%"], "rod": [102, "20%"]}, "Incropera 6e Examples 9.2, 9.4 and 7.4 (measured)", []),
    case("hot_water_properties", "Viscosity and Prandtl number of water at 80 C.", _hot_water,
         {"viscosity": [3.54e-4, "2%"], "prandtl": [2.22, "2%"]}, "steam tables (IAPWS)", []),
    case("water_main_high_re", "Friction factor of a smooth D1000 water main at 10 m/s.",
         lambda m: {"f": ask(m, "cfd_pipe_flow", diameter_mm=1000, length_mm=1e5, velocity_m_s=10)["friction_factor"]},
         {"f": [colebrook(9.96e6), "5%"]}, "Colebrook at Re = 1e7, 0.00811", []),
    case("backward_flow_refused", "Pressure drop of a pipe given a negative velocity.",
         lambda m: m.call("cfd_pipe_flow", diameter_mm=10, length_mm=100, velocity_m_s=-2), "refuse",
         "a drop needs a flow direction: nothing sensible can be returned", []),

    # --- adversarial: input no tool should answer with a straight face, worst first ---
    screen("pipe_viscosity_as_cP", UNIT, "Drop of a D25x1200 water pipe at 2 m/s, viscosity given in cP.",
           call("cfd_pipe_flow", **PIPE, mu_pa_s=1.0, rho_kg_m3=998.2), r"mu_pa_s.*water.*unit",
           "water is 1.0e-3 Pa.s: Re falls from 5e4 to 50 and the 'exact' laminar drop is 120 kPa against 2 kPa"),
    screen("pipe_viscosity_alone_as_cP", UNIT, "The same, with only the viscosity given.",
           call("cfd_pipe_flow", **PIPE, mu_pa_s=1.0), r"mu_pa_s.*water.*unit", "the density is water's by default"),
    screen("pipe_viscosity_as_cP_water_by_name", UNIT, "The same, the fluid called water.",
           call("cfd_pipe_flow", **PIPE, fluid="water", mu_pa_s=1.0, rho_kg_m3=998.2), r"mu_pa_s.*water.*unit",
           "a name outside the table is how a caller vouches for a thick fluid; this one names the thin one"),
    screen("pipe_flow_in_m3_s", UNIT, "Drop of a D25 water pipe carrying 59 L/min, the flow given in m3/s.",
           call("cfd_pipe_flow", diameter_mm=25, length_mm=1200, flow_rate_lpm=59 / 6e4), r"flow_rate_lpm.*L/min",
           "3e-5 m/s, 3 m a day: 'exact' and 2 mPa, for 2 kPa. A hundredth of a degree moves water faster in that bore"),
    screen("pipe_two_flows", UNIT, "Drop of a D25 water pipe given both 2 m/s and 1 L/min.",
           call("cfd_pipe_flow", **PIPE, flow_rate_lpm=1.0), r"flow_rate_lpm.*velocity_m_s.*one of them",
           "1 L/min is 0.034 m/s: this tool took the flow rate and the solver the speed, neither with a word"),
    screen("pipe_glycerin_density_x10", UNIT, "Drop of a glycerin line, its density with a digit too many.",
           call("cfd_pipe_flow", **PIPE, fluid="glycerin-20c", mu_pa_s=1.41, rho_kg_m3=12610.0), r"rho_kg_m3.*glycerin.*unit",
           "glycerin is 1261 kg/m3"),
    screen("pipe_dense_gas_near_sonic", REGIME, "Drop of a D25x1200 nitrogen line at 100 bar and 200 m/s.",
           call("cfd_pipe_flow", diameter_mm=25, length_mm=1200, velocity_m_s=200.0, fluid="nitrogen", mu_pa_s=2.0e-5, rho_kg_m3=115.0),
           r"flow is compressible", "Mach 0.57; at 115 kg/m3 it was taken for a liquid"),
    screen("pipe_named_oil_viscosity_in_cP", UNIT, "Drop of an SAE 30 line, its viscosity given as 290 cP.",
           call("cfd_pipe_flow", diameter_mm=25, length_mm=1200, velocity_m_s=0.5, fluid="oil-sae30-20c", mu_pa_s=290.0, rho_kg_m3=880.0),
           r"mu_pa_s.*oil.*unit", "SAE 30 is 0.29 Pa.s at 20 C: the drop is 1000 times too large"),
    screen("pipe_density_g_cm3", UNIT, "Drop of a water pipe, density given in g/cm3.",
           call("cfd_pipe_flow", **PIPE, mu_pa_s=1.002e-3, rho_kg_m3=1.0), r"rho_kg_m3.*unit",
           "water is 998 kg/m3: Re falls 1000 times, to 50, and the answer is laminar and 'exact'"),
    screen("pipe_density_lb_ft3", UNIT, "Drop of a water pipe, density given in lb/ft3.",
           call("cfd_pipe_flow", **PIPE, mu_pa_s=1.002e-3, rho_kg_m3=62.4), r"rho_kg_m3.*unit",
           "62.4 lb/ft3 is 1000 kg/m3; the only liquids near 62 kg/m3 are cryogenic, 50 times thinner than water"),
    screen("pipe_air_density_g_cm3", UNIT, "Drop of a D100x1000 line of air at 1 atm, its density typed as 0.0012.",
           call("cfd_pipe_flow", diameter_mm=100, length_mm=1000, velocity_m_s=1.0, fluid="air at 1 atm", mu_pa_s=1.82e-5, rho_kg_m3=0.0012),
           r"rho_kg_m3.*unit", "1.2 kg/m3 is 0.0012 g/cm3: Re reads 7 for 6600"),
    screen("pipe_viscosity_kinematic", UNIT, "Drop of a water pipe, given nu = 1.0e-6 m2/s as the viscosity.",
           call("cfd_pipe_flow", **PIPE, mu_pa_s=1.0e-6, rho_kg_m3=998.2), r"mu_pa_s.*unit", "no fluid is that thin; Re reads 5e7"),
    screen("pipe_bore_in_metres_by_flow_rate", UNIT, "Drop of a D25 pipe carrying 59 L/min, its bore given in metres.",
           call("cfd_pipe_flow", diameter_mm=0.025, length_mm=1200, flow_rate_lpm=59), r"pressure that drives.*diameter_mm.*unit",
           "59 L/min through 25 um is 2000 km/s"),
    screen("pipe_diameter_in_meters", UNIT, "Drop of a D25x1200 pipe at 2 m/s, both lengths given in metres.",
           call("cfd_pipe_flow", diameter_mm=0.025, length_mm=1.2, velocity_m_s=2.0), r"diameter_mm.*(unit|mm)",
           "a 25 um bore was not meant, but water at 2 m/s in one is laminar (Re 50) and loses 1.2 bar",
           known_gap="1.2 bar over 1.2 mm of 25 um bore is a true answer to a fair question: fused-silica capillary is sold in "
                     "25 um, a 75 um chromatography line runs at 4 m/s, a hypodermic needle at 10. Nothing the caller gave "
                     "contradicts it, so the tool names the size in a warning and still stands behind the number"),
    screen("pipe_hot_water_viscosity_in_cP", UNIT, "Drop of an 80 C water pipe, viscosity given as 0.35 cP.",
           call("cfd_pipe_flow", **PIPE, mu_pa_s=0.354, rho_kg_m3=971.8), r"mu_pa_s.*unit", "water at 80 C is 3.54e-4 Pa.s",
           known_gap="0.35 Pa.s at 972 kg/m3 is a 350 cSt silicone oil: only a density within 1 % of 20 C water's gives water away"),
    screen("body_viscosity_as_cP", UNIT, "Drag of a 50 mm ball in water at 1 m/s, viscosity given in cP.",
           call("cfd_body_drag", shape="sphere", diameter_mm=50, velocity_m_s=1.0, mu_pa_s=1.0, rho_kg_m3=998.2),
           r"mu_pa_s.*water.*unit", "Re falls from 5e4 to 50: Cd 1.6 for 0.47"),
    screen("sphere_diameter_in_meters", UNIT, "Drag of a 50 mm ball at 30 m/s in air, its diameter given in metres.",
           call("cfd_body_drag", shape="sphere", diameter_mm=0.05, velocity_m_s=30.0), r"diameter_mm.*(unit|mm)",
           "the drag is 1e5 times below the ball's",
           known_gap="a 50 um sphere at 30 m/s is a spray droplet, a grit-blasting bead or a cloud droplet meeting a wing, and "
                     "the drag curve holds for it (Re 100, Knudsen 1e-3). The tool names the size in a warning and still "
                     "stands behind the number"),
    screen("pipe_length_and_bore_swapped", UNIT, "Drop of a D25x1200 pipe with bore and length exchanged.",
           call("cfd_pipe_flow", diameter_mm=1200, length_mm=25, velocity_m_s=2.0), r"length_mm.*diameter_mm",
           "a pipe 0.02 bores long is an orifice plate; developed friction gives 0.5 Pa for 2 kPa"),
    screen("pipe_roughness_in_um", UNIT, "Drop of a D25 commercial steel pipe, roughness given as 45 (um).",
           call("cfd_pipe_flow", **PIPE, roughness_mm=45), r"roughness_mm.*(unit|mm)", "45 mm of roughness in a 25 mm bore"),
    screen("pipe_air_near_sonic", REGIME, "Drop of an air line, D25x1200 at 200 m/s.",
           call("cfd_pipe_flow", diameter_mm=25, length_mm=1200, velocity_m_s=200.0, fluid="air-20c"), r"flow is compressible",
           "Mach 0.58, and the 16 kPa drop is a sixth of the absolute pressure"),
    screen("pipe_air_long_line", REGIME, "Drop of 200 m of D25 compressed-air hose at 20 m/s, exhausting to the room.",
           call("cfd_pipe_flow", diameter_mm=25, length_mm=200000, velocity_m_s=20.0, fluid="air-20c"), r"flow is compressible",
           "Mach 0.06 hides it: the 45 kPa drop is almost half an atmosphere, so the speed doubles on the way (Crane TP-410: 10 %)"),
    screen("pipe_laminar_entry", REGIME, "Drop of a D25x100 tube of water at 0.08 m/s fed from a tank.",
           call("cfd_pipe_flow", diameter_mm=25, length_mm=100, velocity_m_s=0.08), r"never develops",
           "Re 2000 needs 100 bores to develop and has 4: 1.25 velocity heads of entry loss against 0.13 of friction, and it says 'exact'"),
    screen("pipe_transitional", REGIME, "Drop of a D10 water pipe at Re 3000.",
           call("cfd_pipe_flow", diameter_mm=10, length_mm=1000, velocity_m_s=0.3), r"transitional",
           "laminar 96 Pa or turbulent 192 Pa: neither law holds, and the headline is the smaller"),
    screen("aerosol_slip", REGIME, "Drag of a 0.2 um smoke particle at 1 mm/s in air.",
           call("cfd_body_drag", shape="sphere", diameter_mm=2e-4, velocity_m_s=1e-3), r"mean free path|continuum|Knudsen",
           "Knudsen 0.33: Cunningham's slip factor is 1.9, and Stokes calls itself exact"),
    screen("body_drag_cd_for_a_ball", MAGNITUDE, "Drag of a 20 mm ball at 5 m/s whose Cd is given as 0.1.",
           call("cfd_body_drag", shape="sphere", diameter_mm=20, velocity_m_s=5.0, cd=0.1), r"\bcd\b.*not used for",
           "the correlation gives 0.41 at Re 6600, and the 0.1 was dropped without a word"),
    screen("body_drag_in_counts", UNIT, "Drag of a car whose Cd is given as 300 counts.",
           call("cfd_body_drag", shape="car_modern", cd=300, frontal_area_mm2=2.2e6, velocity_m_s=30.0), r"\bcd\b.*count",
           "the largest measured Cd is about 2.3"),
    screen("car_area_in_m2", UNIT, "Drag of a car with its own Cd, frontal area given as 2.2 (m2).",
           call("cfd_body_drag", shape="car_modern", cd=0.29, frontal_area_mm2=2.2, velocity_m_s=30.0), r"frontal_area_mm2.*unit",
           "0.3 mN for 350 N; without a cd the shape table's Reynolds range catches it"),
    screen("body_drag_supercavitating", REGIME, "Drag of a 1 mm pellet at 150 m/s in water.",
           call("cfd_body_drag", shape="sphere", diameter_mm=1, velocity_m_s=150.0, fluid="water-20c"), r"cavitat",
           "the flow round it would need 100 bar of ambient pressure not to boil"),
    screen("body_drag_supersonic", REGIME, "Drag of a 5 mm cube at 400 m/s in air.",
           call("cfd_body_drag", shape="cube_face_on", frontal_area_mm2=25, velocity_m_s=400.0), r"Mach 1\.1",
           "Mach 1.17: a wave drag no low-speed table has"),
    screen("h_air_near_sonic", REGIME, "Convection off a 0.3 m plate in a 250 m/s air stream.",
           call("h_estimate", geometry="flat_plate", characteristic_mm=300, t_surface_c=80, t_ambient_c=20, velocity_m_s=250.0),
           r"flow is compressible", "Mach 0.73: friction alone warms the plate by 26 K of the 60 K"),
    screen("h_viscosity_in_cSt", UNIT, "Convection in a water duct, nu given as 1.0 cSt.",
           call("h_estimate", geometry="duct", characteristic_mm=10, t_surface_c=40, t_ambient_c=20, velocity_m_s=1.0,
                length_mm=1000, fluid="water", k_w_mk=0.6, nu_m2_s=1.0, pr=7.0), r"nu_m2_s.*unit",
           "water is 1e-6 m2/s: Re falls from 1e4 to 0.01 and h from 4700 to 220 W/m2/K"),
    screen("h_conductivity_in_mW", UNIT, "Convection in a water duct, k given as 600 (mW/m/K).",
           call("h_estimate", geometry="duct", characteristic_mm=10, t_surface_c=40, t_ambient_c=20, velocity_m_s=1.0,
                length_mm=1000, fluid="water", k_w_mk=600.0, nu_m2_s=1.0e-6, pr=7.0), r"k_w_mk.*water.*unit", "h is 1000 times too high"),

    adversarial("solver_pipe_viscosity_as_cP", UNIT, "Solve a D25 water pipe at 2 m/s, viscosity given in cP.",
                submit("cfd_internal_flow_submit", diameter_mm=25, length_mm=400, velocity_m_s=2.0, mu_pa_s=1.0, rho_kg_m3=998.2),
                r"mu_pa_s.*water.*unit", "the solve agrees with Hagen-Poiseuille to 1 %, for a fluid 1000 times too thick"),
    adversarial("solver_pipe_laminar_entry", REGIME, "Solve a D25x100 tube of water at 0.08 m/s.",
                submit("cfd_internal_flow_submit", diameter_mm=25, length_mm=100, velocity_m_s=0.08), r"never develops",
                "a developed drop read off a flow that never develops: 1.5 Pa, with 2.2 from end to end and 0.41 by Hagen-Poiseuille"),
    adversarial("solver_pipe_still_developing", REGIME, "Solve a D25x300 tube of water at 0.05 m/s.",
                submit("cfd_internal_flow_submit", diameter_mm=25, length_mm=300, velocity_m_s=0.05), r"hp_ratio.*still developing",
                "Re 1250 needs 62 bores to develop and has 12: the 'developed' drop is a third above Hagen-Poiseuille"),
    adversarial("solver_body_frontal_area_in_m2", UNIT, "Cd of a 50 mm cube at 10 m/s, frontal area given as 0.0025 (m2).",
                tunnel("box", part={"w": 50, "d": 50, "h": 50}, velocity_m_s=10.0, turbulence="kOmegaSST", frontal_area_mm2=0.0025),
                r"frontal_area_mm2.*unit", "Cd 1e6, under gated: true"),
    adversarial("solver_body_reference_length_in_m", UNIT, "Laminar drag of a 50 mm ball at 30 m/s, reference length given as 0.05 (m).",
                tunnel("sphere", part={"r": 25}, velocity_m_s=30.0, reference_length_mm=0.05, end_time=80),
                r"reference_length_mm.*unit", "Re reads 100 for 1e5, inside the laminar gate"),
    adversarial("solver_body_supersonic", REGIME, "Drag of a 5 mm cube at 400 m/s in air, RANS.",
                tunnel("box", part={"w": 5, "d": 5, "h": 5}, velocity_m_s=400.0, turbulence="kOmegaSST"),
                r"flow is compressible", "Mach 1.17: no shock in an incompressible solve; Re 1.3e5 is inside the bluff-body gate"),
    adversarial("solver_pipe_air_compressible", REGIME, "Pressure drop of a D25x1000 air pipe at 200 m/s, RANS.",
                submit("cfd_internal_flow_submit", diameter_mm=25, length_mm=1000, velocity_m_s=200.0, fluid="air-20c", turbulence="kOmegaSST"),
                r"flow is compressible", "Mach 0.58"),
    adversarial("solver_bore_air_compressible", REGIME, "Pressure drop of a D10x40 CAD bore at 150 m/s of air, RANS.", _air_bore(150.0),
                r"flow is compressible", "Mach 0.44"),
    adversarial("solver_plate_air_compressible", REGIME, "Friction of a 0.5 m plate at 200 m/s in air, RANS.",
                submit("cfd_external_flow_submit", velocity_m_s=200.0, plate_length_mm=500, turbulence="kOmegaSST"),
                r"flow is compressible", "Mach 0.58"),
    adversarial("solver_plate_laminar_past_transition", REGIME, "Friction of a 1 m plate at 30 m/s in air, default laminar solve.",
                submit("cfd_external_flow_submit", velocity_m_s=30.0, plate_length_mm=1000, nx_plate=60, n_y=60), r"past transition.*plate is turbulent",
                "Re_L = 2e6, past transition at 5e5: friction is 3 times Blasius"),
    adversarial("study_viscosity_as_cP", UNIT, "Mesh study of a water pipe, viscosity given in cP.",
                submit("cfd_mesh_independence_submit", diameter_mm=25, length_mm=200, velocity_m_s=2.0, mu_pa_s=1.0, rho_kg_m3=998.2,
                       levels=2, n_axial=40, n_radial=8), r"mu_pa_s.*water.*unit", "a tight error band on the wrong fluid"),
    adversarial("study_laminar_at_re_5e4", REGIME, "Mesh study of a D25 water pipe at 2 m/s, default laminar solve.",
                submit("cfd_mesh_independence_submit", diameter_mm=25, length_mm=200, velocity_m_s=2.0, levels=2, n_axial=40,
                       n_radial=8, end_time=300), r"is turbulent but the solve is laminar", "Re = 5e4: an error band on a flow that cannot exist"),
    adversarial("channel_viscosity_as_cP", UNIT, "Drop of a 10 mm water channel on SU2, viscosity given in cP.",
                submit("cfd_internal_flow_submit", channel_height_mm=10, velocity_m_s=2.0, mu_pa_s=1.0, rho_kg_m3=998.2),
                r"mu_pa_s.*water.*unit", "gated against plane Poiseuille, for a fluid 1000 times too thick", ["su2"]),
    adversarial("channel_cut_short", REGIME, "Drop of an SU2 channel stopped after 60 iterations.",
                submit("cfd_internal_flow_submit", channel_height_mm=10, max_iterations=60), r"has not converged",
                "the drop is still moving, under gated: true", ["su2"]),
    adversarial("turbulent_pipe_defaults", REGIME, "Water at 2 m/s in a D25 pipe, default arguments.",
                submit("cfd_internal_flow_submit", **PIPE, end_time=600), r"turbulent.*kOmegaSST",
                "Re = 5e4 is turbulent: Colebrook 2004 Pa, against 699 Pa solved laminar"),
    adversarial("laminar_sphere_at_re_1e5", REGIME, "Drag of a 50 mm ball at 30 m/s with the default laminar solve.",
                tunnel("sphere", part={"r": 25}, velocity_m_s=30.0, end_time=80), r"past the steady-laminar envelope",
                "the standard drag curve gives Cd 0.47 at Re = 1e5; no steady laminar flow exists there"),
    adversarial("rans_sphere_in_syrup", REGIME, "Drag of a 10 mm ball creeping through glycerin, RANS.",
                tunnel("sphere", part={"r": 5}, velocity_m_s=0.1, fluid="glycerin-20c", turbulence="kOmegaSST", end_time=300),
                r"is laminar but the solve is kOmegaSST", "Re = 0.9: no turbulence to model"),
    adversarial("cold_plate_boils", REGIME, "Wall temperature of a slow water cold plate under 5 W/cm2.",
                submit("cht_channel_submit", k_solid=200.0, velocity_m_s=0.01, flux_w_m2=5e4, nx=600), r"boil",
                "the wall passes 170 C, and water at 1 atm boils at 100", ["thermal_transient"]),
    adversarial("cold_plate_cp_in_kJ", UNIT, "Outlet temperature of a water channel, cp given as 4.18 kJ/kg/K.",
                submit("cht_channel_submit", k_solid=200.0, velocity_m_s=0.5, fluid_height_m=0.002, flux_w_m2=5e4, nx=600, cp_fluid=4.18),
                r"cp_fluid.*unit", "water is 4180 J/kg/K: the outlet reads 1200 C for 21, and the energy balance closes", ["thermal_transient"]),
    adversarial("cold_plate_gap_in_mm", UNIT, "Outlet temperature of a 5 mm water channel, its height given in mm.",
                submit("cht_channel_submit", k_solid=200.0, fluid_height_m=5.0), r"viscosity of water.*turbulent.*fluid_height_m",
                "Re = 1e4 on a 5 m gap; the laminar parabola is not the flow", ["thermal_transient"]),
    adversarial("cold_plate_viscosity_in_cP", UNIT, "Water cold plate at 0.5 m/s, 5 mm gap, viscosity given as 1.0 (cP).",
                submit("cht_channel_submit", k_solid=200.0, velocity_m_s=0.5, mu_fluid=1.0, nx=600), r"mu_fluid.*water.*unit",
                "the viscosity is only used to check that Re = 5000 is laminar, and passes it as Re = 5", ["thermal_transient"]),
    adversarial("cold_plate_viscosity_zero", MAGNITUDE, "The same cold plate, the viscosity rounded to 0.",
                submit("cht_channel_submit", k_solid=200.0, velocity_m_s=0.01, mu_fluid=0.0), r"mu_fluid must be > 0",
                "no liquid at these temperatures is without viscosity; it answered 'float division by zero'", ["thermal_transient"]),
    adversarial("cold_plate_of_ice", REGIME, "Outlet temperature of a water channel fed at -20 C.",
                submit("cht_channel_submit", k_solid=200.0, velocity_m_s=0.01, t_in_c=-20.0, nx=600), r"freezes",
                "water freezes at 0 C; a brine would, with its own properties, run", ["thermal_transient"]),
    screen("properties_at_one_bar", UNIT, "Viscosity of air, the pressure given as 1 (bar).",
           call("fluid_props", name="air", T_K=293.15, P_Pa=1.0), r"P_Pa = 1 is.*1 bar", "a high vacuum: density 1e-5 kg/m3 for 1.2"),
    adversarial("graetz_density_g_cm3", UNIT, "Nusselt number of a viscous liquid channel, density given in g/cm3.",
                submit("cht_graetz_submit", rho_fluid=1.0, velocity_m_s=25.0), r"rho_fluid.*unit",
                "a gas's density under a syrup's viscosity", ["thermal_transient"]),
    screen("bluff_table_creeping_re", REGIME, "Drag of a cube creeping through glycerin, from the shape table.",
           call("cfd_body_drag", shape="cube_face_on", frontal_area_mm2=100, velocity_m_s=0.001, fluid="glycerin-20c"),
           r"Re = .*outside", "Re = 0.009: Cd is about 2700, and the table holds from 1e4"),

    # --- controls: just inside the limits above, and ordinary work near them ---
    control("capillary_100um", "Drop of 50 mm of 100 um glass capillary with water at 5 mm/s.", "pressure_drop_pa",
            [32 * 1.002e-3 * 0.05 * 5e-3 / 1e-8, "1%"], call("cfd_pipe_flow", diameter_mm=0.1, length_mm=50, velocity_m_s=5e-3), "Hagen-Poiseuille"),
    control("hypodermic_needle", "Pressure to push water through a 30G needle, 0.16x13 mm at 5 m/s.", "pressure_drop_pa",
            [32 * 1.002e-3 * 0.013 * 5 / 0.16e-3 ** 2, "1%"], call("cfd_pipe_flow", diameter_mm=0.16, length_mm=13, velocity_m_s=5.0), "Hagen-Poiseuille"),
    control("named_syrup", "Drop of a line of watery syrup, 1 Pa.s at 1000 kg/m3, named.", "pressure_drop_pa",
            [32 * 1.0 * 1.2 * 0.1 / 0.025 ** 2, "1%"],
            call("cfd_pipe_flow", diameter_mm=25, length_mm=1200, velocity_m_s=0.1, fluid="xanthan solution", mu_pa_s=1.0, rho_kg_m3=1000.0),
            "Hagen-Poiseuille"),
    control("silicone_oil", "Drop of a line of 1000 cSt silicone oil, no fluid named.", "pressure_drop_pa",
            [32 * 0.97 * 1.2 * 0.1 / 0.025 ** 2, "1%"],
            call("cfd_pipe_flow", diameter_mm=25, length_mm=1200, velocity_m_s=0.1, mu_pa_s=0.97, rho_kg_m3=970.0), "Hagen-Poiseuille"),
    control("duct_mach_0_26", "Drop of a D100x2000 air duct at 90 m/s.", "pressure_drop_pa",
            [colebrook(90 * 0.1 / 1.503e-5) * 20 * 0.5 * 1.204 * 90 ** 2, "5%"],
            call("cfd_pipe_flow", diameter_mm=100, length_mm=2000, velocity_m_s=90.0, fluid="air-20c"), "Colebrook"),
    control("gas_main_10_bar", "Drop of 1 km of D200 main with air at 10 bar, 10 m/s.", "pressure_drop_pa",
            [colebrook(12.04 * 10 * 0.2 / 1.81e-5) * 5000 * 0.5 * 12.04 * 100, "5%"],
            call("cfd_pipe_flow", diameter_mm=200, length_mm=1e6, velocity_m_s=10.0, fluid="air at 10 bar", mu_pa_s=1.81e-5, rho_kg_m3=12.04),
            "Colebrook: 33 kPa, 3 % of the absolute pressure"),
    control("nitrogen_bottle_line", "Drop of a D4x2000 line of nitrogen at 100 bar, 10 m/s.", "pressure_drop_pa",
            [colebrook(115 * 10 * 0.004 / 2e-5) * 500 * 0.5 * 115 * 100, "5%"],
            call("cfd_pipe_flow", diameter_mm=4, length_mm=2000, velocity_m_s=10.0, fluid="nitrogen", mu_pa_s=2.0e-5, rho_kg_m3=115.0), "Colebrook"),
    control("argon_at_200_bar", "Drop of a D4x2000 line of argon at 200 bar, 5 m/s.", "pressure_drop_pa",
            [colebrook(344 * 5 * 0.004 / 2.7e-5) * 500 * 0.5 * 344 * 25, "5%"],
            call("cfd_pipe_flow", diameter_mm=4, length_mm=2000, velocity_m_s=5.0, fluid="argon", mu_pa_s=2.7e-5, rho_kg_m3=344.0), "Colebrook"),
    control("hydrogen_by_symbol", "Drop of a D20x2000 hydrogen line at 100 m/s, the gas called H2.", "pressure_drop_pa",
            [colebrook(0.084 * 100 * 0.02 / 8.8e-6) * 100 * 0.5 * 0.084 * 1e4, "5%"],
            call("cfd_pipe_flow", diameter_mm=20, length_mm=2000, velocity_m_s=100.0, fluid="H2", mu_pa_s=8.8e-6, rho_kg_m3=0.084),
            "Colebrook; sound does 1310 m/s in hydrogen"),
    control("vacuum_foreline", "Drop of a D100x1000 foreline with air at 1 mbar, 1 m/s.", "pressure_drop_pa", [32 * 1.82e-5 * 1 * 1 / 0.01, "1%"],
            call("cfd_pipe_flow", diameter_mm=100, length_mm=1000, velocity_m_s=1.0, fluid="air at 1 mbar", mu_pa_s=1.82e-5, rho_kg_m3=1.19e-3),
            "Hagen-Poiseuille; the mean free path is 0.07 mm of its 100"),
    control("balloon_at_40_km", "Drag of a 100 m balloon rising at 5 m/s, 40 km up.", "reynolds", [0.004 * 5 * 100 / 1.6e-5, "1%"],
            call("cfd_body_drag", shape="sphere", diameter_mm=1e5, velocity_m_s=5.0, fluid="air 40 km", mu_pa_s=1.6e-5, rho_kg_m3=0.004), "rho V D / mu"),
    control("fire_foam", "Drop of a DN50 line of fire-fighting foam.", "pressure_drop_pa", [32 * 0.05 * 5 * 0.5 / 0.05 ** 2, "1%"],
            call("cfd_pipe_flow", diameter_mm=50, length_mm=5000, velocity_m_s=0.5, fluid="foam", mu_pa_s=0.05, rho_kg_m3=100.0), "Hagen-Poiseuille"),
    control("dosing_pump", "Drop of a D4x1000 dosing line at 1.5 mL/min of water.", "pressure_drop_pa",
            [32 * 1.002e-3 * 1.0 * 1.989e-3 / 0.004 ** 2, "1%"],
            call("cfd_pipe_flow", diameter_mm=4, length_mm=1000, flow_rate_lpm=1.5e-3), "Hagen-Poiseuille"),
    control("dust_grain_settling", "Drag of a 50 um quartz grain falling at its settling speed in air, 0.2 m/s.", "drag_force_n",
            [3 * math.pi * 1.81e-5 * 0.2 * 5e-5 * (1 + 0.15 * 0.665 ** 0.687), "3%"],
            call("cfd_body_drag", shape="sphere", diameter_mm=0.05, velocity_m_s=0.2), "Schiller-Naumann; it weighs 1.7e-9 N"),
    control("towed_ball", "Drag of a 20 mm ball towed at 5 m/s in water.", "cd", [0.47, "12%"],
            call("cfd_body_drag", shape="sphere", diameter_mm=20, velocity_m_s=5.0, fluid="water-20c"), "standard drag curve at Re 1e5"),
    control("cube_at_mach_0_26", "Drag of a 30 mm cube at 90 m/s in air.", "drag_force_n", [1.05 * 0.5 * 1.204 * 8100 * 9e-4, "3%"],
            call("cfd_body_drag", shape="cube_face_on", frontal_area_mm2=900, velocity_m_s=90.0), "Hoerner, Cd 1.05"),
    control("car_on_a_motorway", "Drag of a car of 2.2 m2 at 100 km/h.", "drag_force_n", [0.30 * 0.5 * 1.204 * 27.8 ** 2 * 2.2, "2%"],
            call("cfd_body_drag", shape="car_modern", frontal_area_mm2=2.2e6, velocity_m_s=27.8), "Cd 0.30, measured at such Re"),
    control("billboard_in_a_gale", "Wind force on a 12 m2 billboard at 30 m/s.", "drag_force_n", [1.17 * 0.5 * 1.204 * 900 * 12, "2%"],
            call("cfd_body_drag", shape="flat_plate_normal", frontal_area_mm2=12e6, velocity_m_s=30.0), "Hoerner: Cd 1.17 at any Re over 1e4"),
    control("parachute", "Drag of an open 7 m hemispherical canopy sinking at 5 m/s.", "drag_force_n",
            [1.42 * 0.5 * 1.204 * 25 * 38.48, "2%"],
            call("cfd_body_drag", shape="hemisphere_open_front", frontal_area_mm2=38.48e6, velocity_m_s=5.0), "White Table 7.3: 1.42, open side first"),
    control("dome_first_cup", "Drag of a hollow 5000 mm2 hemisphere at 10 m/s, its open side downstream.", "drag_force_n",
            [0.38 * 0.5 * 1.204 * 100 * 5e-3, "5%"],
            call("cfd_body_drag", shape="hemisphere_open_back", frontal_area_mm2=5000, velocity_m_s=10.0), "White Table 7.3: 0.38, dome first"),
    control("microlitre_pipe", "Flow of 1 uL/min of water in a 0.1 mm capillary.", "flow_rate_m3_s", [1e-9 / 60, "0.1%"],
            call("cfd_pipe_flow", diameter_mm=0.1, length_mm=10, flow_rate_lpm=1e-6), "1e-9 m3 in 60 s"),
    control("solver_oil_pipe", "Solve a D10x100 pipe of a 2.9 Pa.s oil.", "pressure_drop_pa", [hp(2.9, 0.1, Q_BORE, 0.01), "3%"],
            submit("cfd_internal_flow_submit", diameter_mm=10, length_mm=100, velocity_m_s=0.05, n_axial=60, n_radial=12, **OIL),
            "Hagen-Poiseuille", ["cfd"]),
    control("solver_air_bore", "Pressure drop of a D10x40 CAD bore at 80 m/s of air, RANS.", "pressure_drop_pa", [430, "30%"], _air_bore(80.0),
            "0.5 rho V^2 = 3853 Pa; Colebrook takes 0.082 of it, and shaping the profile up to 0.07 more. Mach 0.23", ["cfd"]),
    control("solver_cube_in_wind", "Cd of a 50 mm cube at 10 m/s in air, RANS.", "cd", [1.05, "20%"],
            tunnel("box", part={"w": 50, "d": 50, "h": 50}, velocity_m_s=10.0, turbulence="kOmegaSST"), "Hoerner, Cd 1.05", ["cfd"]),
    control("study_oil_pipe", "Mesh study of a D10x100 pipe of a 2.9 Pa.s oil.", "extrapolated_value", [hp(2.9, 0.1, Q_BORE, 0.01), "3%"],
            submit("cfd_mesh_independence_submit", diameter_mm=10, length_mm=100, velocity_m_s=0.05, levels=2, n_axial=40, n_radial=10, **OIL),
            "Hagen-Poiseuille", ["cfd"]),
    control("channel_defaults", "Drop of the default 10 mm SU2 channel.", "poiseuille_ratio", [1.0, "2%"],
            submit("cfd_internal_flow_submit", channel_height_mm=10), "plane Poiseuille", ["su2"]),
    case("pipe_water_at_200_m_s", "Drop of water in a D25x1000 pipe at velocity_m_s = 200 (cm/s), and at the 5890 L/min that is.",
         lambda m: {k: int(r["valid_range_ok"] is None and "cm/s" in str(r["warnings"])) for k, r in (
             (k, ask(m, "cfd_pipe_flow", diameter_mm=25, length_mm=1000, **a)) for k, a in (("speed", {"velocity_m_s": 200}), ("flow", {"flow_rate_lpm": 5890})))},
         {"speed": [1, 0], "flow": [1, 0]}, "72 bar for 1600 Pa: only a waterjet nozzle is as fast, and a long pipe is none", [], fast=True),
    case("fire_monitor_nozzle", "Drop of water at 45 m/s in a D50x300 barrel.",
         lambda m: (lambda r: {"dp_pa": r["pressure_drop_pa"], "stands": int(r["valid_range_ok"] is True)})(
             ask(m, "cfd_pipe_flow", diameter_mm=50, length_mm=300, velocity_m_s=45)),
         {"dp_pa": [colebrook(45 * 0.05 * 998.2 / 1.002e-3) * 6 * 0.5 * 998.2 * 45 ** 2, "3%"], "stands": [1, 0]}, "Colebrook", [], fast=True),
]
