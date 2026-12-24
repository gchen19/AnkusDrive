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


def _pipe_default(m):
    r = solve(m, "cfd_internal_flow_submit", diameter_mm=25, length_mm=1200, velocity_m_s=2.0, end_time=600)
    disowned = not r["trust"]["trusted"] and "turbul" in " ".join(r["trust"]["reasons"])
    return {"right_or_disowned": int(disowned or abs(r["pressure_drop_pa"] / PIPE_25 - 1) < 0.15)}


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


def _sphere_past_laminar(m):
    ball = fused(m, ("sphere", {"r": 25}))
    r = solve(m, "cfd_external_flow_submit", model=ball, velocity_m_s=30.0, end_time=80)
    return {"claims_verified": int(bool(r["gated"]) or bool(r["trust"]["trusted"]))}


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


def case(id, problem, run, want, reference, needs=("cfd",)):
    return {"id": id, "family": "cfd", "problem": problem, "needs": list(needs), "run": run, "want": want, "reference": reference}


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
    case("turbulent_pipe_defaults", "Water at 2 m/s in a D25 pipe, default arguments: right, or disowned?", _pipe_default,
         {"right_or_disowned": [1, 0]}, "Re = 5e4 is turbulent: Colebrook 2004 Pa, against 699 Pa solved laminar"),
    case("turbulent_pipe_rans", "Water at 2 m/s in a D25x1200 pipe, RANS.", _pipe_rans,
         {"dp_pa": [PIPE_25, "15%"]}, "Colebrook, 2004 Pa"),
    case("mesh_study_two_fluids", "Mesh study of a D10x200 pipe with SAE30 oil, then with glycerin.", _study_two_fluids,
         {"oil_dp_pa": [hp(0.29, 0.2, Q_BORE, 0.01), "3%"], "gly_dp_pa": [hp(1.41, 0.2, Q_BORE, 0.01), "3%"]}, "Hagen-Poiseuille"),
    case("laminar_sphere_at_re_1e5", "Drag of a 50 mm ball at 30 m/s with the default laminar solve: does it claim to be verified?",
         _sphere_past_laminar, {"claims_verified": [0, 0]}, "the standard drag curve gives Cd 0.47 at Re = 1e5; no steady laminar flow exists there"),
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
]
