"""Sound, coupled flow, injection molding and lenses, off the textbook case. See run.py."""
import math

FAMILY = "acoustic_fsi_mold_optics"
C_AIR = 343.0


def solve(m, tool, timeout=50, **args):
    """The solver's own output, or the reply when there is none."""
    r = m.job(tool, timeout=timeout, **args)
    return r["result"] if isinstance(r.get("result"), dict) else r


def shape(m, kind, at=(0, 0, 0), **size):
    m.call("new_document", name="bench")
    return more(m, kind, at, **size)


def more(m, kind, at=(0, 0, 0), **size):
    return m.call("add_primitive", kind=kind, placement=list(at), **size)["handle"]


def boolean(m, op, base, tool):
    return m.call("boolean_op", op=op, base=base, tool=tool)["handle"]


# --- sound --------------------------------------------------------------------

def scatter(m):
    a, b = (m.call("rigid_sphere_scattering", ka=2 * math.pi, theta_deg=t) for t in (0.0, 180.0))
    return {"forward": a["form_function_abs"], "back": b["form_function_abs"]}


def cube_power(m):
    r = solve(m, "acoustic_radiation_submit", problem="mesh_solve", freq_hz=2970.0,
              model=shape(m, "box", (-50, -50, -50), w=100, d=100, h=100))
    return {"power_w": r["radiated_power_w"]}


def ball_power(m):
    r = solve(m, "acoustic_radiation_submit", problem="mesh_solve", freq_hz=1000.0, model=shape(m, "sphere", r=50))
    return {"power_w": r["radiated_power_w"]}


def filleted_power(m):
    b = shape(m, "box", w=200, d=100, h=40)
    b = m.call("fillet_edges", handle=b, edges=list(range(1, 13)), radius=3)["handle"]
    return {"power_w": solve(m, "acoustic_radiation_submit", problem="mesh_solve", freq_hz=60.0, model=b)["radiated_power_w"]}


def nanometres(m):
    return m.call("optics_solid_trace", model=shape(m, "box", w=5, d=5, h=5), glass="N-BK7", wavelength_um=550.0,
                  rays=[{"origin": [2, 2, -5], "dir": [0, 0, 1]}])


def ball_exact():
    x = 2 * math.pi * 1000.0 / C_AIR * 0.05
    return 1.204 * C_AIR / 2 * 4 * math.pi * 0.05 ** 2 * x * x / (1 + x * x)


def room_mode(m):
    r = solve(m, "acoustic_fem_submit", kind="cavity", lx_m=1.0, ly_m=0.7, mode_nx=3, mode_ny=2)
    return {"f_hz": r["f_solved_hz"]}


def first_mode(m):
    r = solve(m, "acoustic_fem_submit", kind="cavity", lx_m=1.0, ly_m=0.7, mode_nx=1, mode_ny=0)
    return {"f_hz": r["f_solved_hz"]}


def long_duct(m):
    r = solve(m, "acoustic_fem_submit", kind="duct", length_m=1.0, kl=30.0, n_elements=30)
    return {"p_end": r["p_end_re"]}


def enclosure(m):
    f = solve(m, "acoustic_fem_submit", kind="body", body=shape(m, "box", w=600, d=400, h=300))["f_hz"]
    return {"f1_hz": f[0], "f3_hz": f[2]}


# --- a flap in a flow ---------------------------------------------------------

def flap_swing(m):
    r = solve(m, "fsi_pressure_plate_submit", timeout=58, youngs_pa=4e8, end_time_s=0.16, time_window_s=0.01)
    x = [q[1] for q in r["tip_history"]]

    def turn(i):                                        # between samples, by a parabola
        return 0.01 * (i + (x[i - 1] - x[i + 1]) / (2 * (x[i - 1] - 2 * x[i] + x[i + 1])))
    top = x.index(max(x))                               # the start jolts the flap, so count from its first turn
    return {"period_s": 2 * (turn(x.index(min(x[top:]), top)) - turn(top))}


def flap_period():
    # Euler-Bernoulli cantilever 1 m x 0.1 m in plane strain, first mode 1.8751
    stiff = 4e8 / (1 - 0.3 ** 2) * 0.1 ** 3 / 12
    return 2 * math.pi / (1.8751 ** 2 * math.sqrt(stiff / (3000 * 0.1)))


def strip(m):
    return {"tip_mm": m.call("fsi_plate_deflection", pressure_pa=1000.0, length_mm=100.0, width_mm=20.0,
                             thickness_mm=2.0, youngs_gpa=70.0)["tip_disp_mm"]}


# --- molding ------------------------------------------------------------------

WARP = {"dT_through_k": 10.0, "cte_per_k": 8e-5, "poisson": 0.35, "youngs_mpa": 2500.0}


def plate_warp(m):
    return {"warp_mm": solve(m, "molding_warpage_submit", body=shape(m, "box", w=100, d=60, h=2), **WARP)["gate"]["max_warp_mm"]}


def rounded_plate_warp(m):
    b = m.call("fillet_edges", handle=shape(m, "box", w=100, d=60, h=2), edges=list(range(1, 13)), radius=0.5)["handle"]
    return {"warp_mm": solve(m, "molding_warpage_submit", body=b, **WARP)["gate"]["max_warp_mm"]}


def disk_warp(m):
    return {"warp_mm": solve(m, "molding_warpage_submit", body=shape(m, "cylinder", r=40, h=2), **WARP)["gate"]["max_warp_mm"]}


def ribbed_warp(m):
    b = shape(m, "box", w=100, d=60, h=2)
    for y in (0, 29, 58):
        b = boolean(m, "fuse", b, more(m, "box", (0, y, 0), w=100, d=2, h=12))
    return {"warp_mm": solve(m, "molding_warpage_submit", body=b, **WARP)["gate"]["max_warp_mm"]}


def bracket_warp(m):
    b = boolean(m, "fuse", shape(m, "box", w=60, d=40, h=3), more(m, "box", w=3, d=40, h=60))
    r = solve(m, "molding_warpage_submit", body=b, **WARP)
    return {"ok": False} if r.get("gate", {}).get("pass", 0) is None else r


def fill_time(m):
    r = solve(m, "molding_fill_submit", timeout=40)
    return {"fill_time_s": r["gate"]["fill_time_s"]}


# --- light --------------------------------------------------------------------

def pipe_turns(m):
    pipe = shape(m, "box", (-3, -3, 0), w=6, d=6, h=80)
    rays = [{"origin": [0.1, 0.2, -0.5], "dir": [0, math.sin(math.radians(a)), math.cos(math.radians(a))]}
            for a in (5.0, 10.0, 20.0)]
    r = m.call("optics_solid_trace", model=pipe, n_refractive=1.49, rays=rays)
    return dict(zip(("at_5", "at_10", "at_20"), (x["turn_deg"] for x in r["rays"]), strict=True))


def lens_solid(m):
    lens = boolean(m, "common", shape(m, "cylinder", r=10, h=5), more(m, "sphere", (0, 0, 5 - 25.84), r=25.84))
    r = m.call("optics_solid_trace", model=lens, n_refractive=1.5168,
               rays=[{"origin": [0, y, -20], "dir": [0, 0, 1]} for y in (1.0, 5.0)])
    return {"turn_1mm": r["rays"][0]["turn_deg"], "turn_5mm": r["rays"][1]["turn_deg"]}


def lens_turn(y):
    """Flat entry, sphere of radius 25.84 on exit: Snell on the sphere's normal."""
    a = math.asin(y / 25.84)
    return math.degrees(math.asin(1.5168 * math.sin(a)) - a)


def missed(m):
    return m.call("optics_solid_trace", model=shape(m, "box", w=6, d=6, h=80), n_refractive=1.49,
                  rays=[{"origin": [20, 0, -5], "dir": [0, 0, 1]}])


ACHROMAT = [{"radius": 33.3, "thickness": 9.0, "material": "N-BAF10", "stop": True},
            {"radius": -22.3, "thickness": 2.5, "material": "N-SF10"}, {"radius": -291.1, "thickness": 43.4}]


def achromat(m):
    r = m.call("optics_lens_design", surfaces=ACHROMAT, epd=20.0)
    return {"efl_mm": r["efl_mm"], "bfl_mm": r["bfl_mm"]}


def white_spot(m):
    lens = [{"radius": 51.5, "thickness": 4.0, "material": "N-BK7", "stop": True}, {"radius": -51.5, "thickness": 48.0}]
    r = m.call("optics_lens_design", surfaces=lens, epd=10.0, wavelengths_um=[0.5876, 0.4861, 0.6563])
    return {"rms_um": r["rms_spot_um"][0]}


def lens_gap(m):
    n = 1.5167984
    one = {"radius": 100.0, "thickness": 3.0, "material": "N-BK7"}
    two = {"radius": -100.0, "thickness": 20.0}
    r = m.call("optics_lens_optimize", surfaces=[dict(one, stop=True), two, one, dict(two, thickness=40.0)], epd=10.0,
               variables=[{"type": "thickness", "surface": 2}], targets=[{"operand": "f2", "target": 60.0}])
    y, nu = 1.0, 0.0                                    # paraxial ray through what came back
    for s, a, b in zip(r["surfaces"], (1, n, 1, n), (n, 1, n, 1), strict=True):
        nu -= y * (b - a) / s["radius"]
        y += s["thickness"] * nu / b
    return {"efl_mm": -1 / nu}


def case(id, problem, run, want, reference, needs=(), **extra):
    return {"id": id, "family": FAMILY, "problem": problem, "needs": list(needs), "run": run, "want": want,
            "reference": reference, **extra}


# --- input no tool should answer ------------------------------------------------

def ask(tool, **args):
    return lambda m: m.call(tool, **args)


def submit(tool, **args):
    return lambda m: m.job(tool, timeout=170, **args)


def flap(**args):
    """A few coupled steps: a disowned answer needs no accuracy."""
    return submit("fsi_pressure_plate_submit", **{"end_time_s": 0.04, "max_iterations": 20, **args})


def duct_again(**args):
    """A duct, then the case_dir it left run as a prepared case."""
    return lambda m: m.job("acoustic_fem_submit", case_dir=solve(m, "acoustic_fem_submit", kind="duct", **args)["case_dir"])


def plate(**args):
    return lambda m: m.job("molding_warpage_submit", timeout=170, body=shape(m, "box", w=100, d=60, h=2), **{**WARP, **args})


def traced(**args):
    def run(m):
        m.call("new_document", name="bench")
        box = m.call("add_primitive", kind="box", w=5, d=5, h=5).get("handle", "box")    # none without CAD
        return m.call("optics_solid_trace", model=box, rays=[{"origin": [2, 2, -5], "dir": [0, 0.1, 1]}], **args)
    return run


def adverse(id, kind, problem, run, regex, reference, needs=(), **extra):
    return case(id, problem, run, {"not_trusted": regex}, reference, needs, kind=kind, **extra)


def trusted(id, problem, run, reference, needs=(), **extra):
    """An ordinary question near a guard: the tool must answer it and stand behind the answer."""
    def stands(m):
        r = run(m)
        while isinstance(r.get("result"), dict):
            r = r["result"]
        if "__error__" in r:
            return r
        gate = r.get("gate") if isinstance(r.get("gate"), dict) else {}
        return {"stands": int(r.get("valid_range_ok") is True and r.get("ok") is not False
                              and "pass" not in {k for k, v in gate.items() if v is None})}
    return case(id, problem, stands, {"stands": [1, 0]}, reference, needs, **extra)


REGIME, UNIT, SIZE = "out-of-regime", "wrong-unit", "implausible-magnitude"
BK7_LENS = [{"radius": 51.5, "thickness": 4.0, "material": 1.5168, "stop": True}, {"radius": -51.5, "thickness": 48.0}]

ADVERSARIAL = [
    # a flap in a flow
    adverse("fsi_turbulent_flow", REGIME, "How far does the flap bend in water at 10 m/s?",
            flap(inlet_velocity_m_s=10.0, nu_m2_s=1e-6, rho_kg_m3=1000.0, youngs_pa=2.1e11), r"turbulent",
            "Re = 10 m/s x 4 m / 1e-6 = 4e7 in the channel, which is turbulent from about 3000; the solver is laminar", fast=True),
    adverse("fsi_youngs_pa_as_gpa", UNIT, "How far does an aluminium flap (youngs_pa=70) bend?", flap(youngs_pa=70.0),
            r"youngs_pa.*not physical", "70 Pa is 1e9 below aluminium and 100 below the softest gel; the sibling tool takes GPa", fast=True),
    adverse("fsi_flap_density_g_cm3", UNIT, "How does a steel flap of density_kg_m3=7.85 swing?",
            flap(youngs_pa=2.1e11, density_kg_m3=7.85, time_window_s=0.0005), r"density_kg_m3.*not physical",
            "7.85 is steel in g/cm3; a flap 1000 times too light swings 30 times too fast", fast=True),
    adverse("fsi_fluid_density_g_cm3", UNIT, "How far does the flap bend in glycerin (1.26) at 0.1 m/s?",
            flap(inlet_velocity_m_s=0.1, nu_m2_s=1.1e-3, rho_kg_m3=1.26), r"gas's density.*liquid's viscosity",
            "1.26 is glycerin in g/cm3: the load is 1000 times too small", ["fsi"]),
    adverse("fsi_transitional_flow", REGIME, "How far does the flap bend at 1 m/s in an oil of 2e-3 m2/s?",
            flap(inlet_velocity_m_s=1.0, nu_m2_s=2e-3, rho_kg_m3=900.0, youngs_pa=4e8), r"Reynolds.*transition",
            "Re = 2000 in the channel: plane channel flow leaves the laminar state from about 1400 (Patel and Head 1969)", ["fsi"]),
    adverse("fsi_fast_gas", REGIME, "How far does the flap bend in a gas at 150 m/s?",
            flap(inlet_velocity_m_s=150.0, nu_m2_s=0.6, youngs_pa=2e10, time_window_s=0.002, end_time_s=0.008), r"compressible",
            "Mach 0.44 in an incompressible solver", ["fsi"]),
    adverse("fsi_flap_folds_over", REGIME, "How far does a flap of 0.1 MPa gel bend at 30 m/s?",
            flap(inlet_velocity_m_s=30.0, youngs_pa=1e5, end_time_s=0.4, time_window_s=0.02), r"flap.*small deflection",
            "the flap's deck is geometrically linear; the tip passes 0.3 of its height, where a linear tip is 7 % off", ["fsi"]),
    adverse("fsi_steel_flap_time_step", REGIME, "How does a steel flap swing, stepped at the default 0.01 s?",
            flap(youngs_pa=2.1e11), r"time_window_s.*period", "its first period is 0.012 s: one step per swing", ["fsi"]),
    adverse("fsi_viscosity_in_cst", REGIME, "How far does a soft flap bend in water (nu_m2_s=1.0)?",
            flap(rho_kg_m3=998.0, nu_m2_s=1.0, youngs_pa=4e8), r"flap.*small deflection.*nu_m2_s in m2/s, 1e-6 for water",
            "water is 1 cSt, 1e-6 m2/s; the load is a melt's and folds the flap, which is what gives it away: the stiffer one below stands", ["fsi"]),
    adverse("fsi_viscosity_in_cst_steel", UNIT, "How far does a steel flap bend in water (nu_m2_s=1.0) at 1 m/s?",
            flap(inlet_velocity_m_s=1.0, rho_kg_m3=998.0, nu_m2_s=1.0, youngs_pa=2.1e11, density_kg_m3=7850.0, time_window_s=0.001,
                 end_time_s=0.004), r"nu_m2_s", "water is 1 cSt, 1e-6 m2/s", ["fsi"],
            known_gap="998 kg/m3 is water's density and also a melt's or a gel's, and the tool takes no fluid name to tell them apart; "
                      "the usual FSI benchmark fluid is 1000 kg/m3 at 1 Pa.s"),
    adverse("fsi_steel_modulus_in_mpa", UNIT, "How far does a steel flap (youngs_pa=2.1e5, 7850 kg/m3) bend at 5 m/s?",
            flap(inlet_velocity_m_s=5.0, youngs_pa=2.1e5, density_kg_m3=7850.0), r"youngs_pa.*steel is 2\.1e11",
            "2.1e5 is steel in MPa: the flap is a million times too soft", ["fsi"]),
    # the closed forms beside it
    adverse("plate_modulus_mpa_as_gpa", UNIT, "How far does an aluminium strip (youngs_gpa=70000) bend under 1 kPa?",
            ask("fsi_plate_deflection", pressure_pa=1000.0, length_mm=100.0, width_mm=20.0, thickness_mm=2.0, youngs_gpa=70000.0),
            r"youngs_gpa.*not physical", "70000 GPa is 70 times diamond", fast=True),
    adverse("plate_modulus_not_the_material's", UNIT, "How far does a 6061 strip (youngs_gpa=0.0689) bend under 1 Pa?",
            ask("fsi_plate_deflection", pressure_pa=1.0, length_mm=100.0, width_mm=20.0, thickness_mm=2.0, youngs_gpa=0.0689,
                material="AL6061-T6"), r"youngs_gpa.*AL6061-T6", "6061 is 68.9 GPa: 0.0689 is it in TPa", fast=True),
    adverse("plate_past_yield", REGIME, "How far does a 20 x 20 x 2 mm 6061-T6 cantilever bend under 1.5 MPa?",
            ask("fsi_plate_deflection", pressure_pa=1.5e6, length_mm=20.0, width_mm=20.0, thickness_mm=2.0, material="AL6061-T6"),
            r"yield", "3 p L2/t2 = 450 MPa at the root against a yield of 276 MPa, with the tip still inside small deflection", fast=True),
    adverse("plate_cast_iron_breaks", REGIME, "How far does a 20 x 20 x 2 mm grey iron strip bend under 2 MPa?",
            ask("fsi_plate_deflection", pressure_pa=2e6, length_mm=20.0, width_mm=20.0, thickness_mm=2.0, material="CastIron-GrayClass40"),
            r"strength.*breaks", "3 p L2/t2 = 600 MPa against a strength of some 290; grey iron has no yield on its card", fast=True),
    adverse("plate_inertia_of_a_deeper_section", UNIT, "How far does a 100 x 20 x 2 mm strip of i_mm4=133 bend under 1 kPa?",
            ask("fsi_plate_deflection", pressure_pa=1000.0, length_mm=100.0, width_mm=20.0, thickness_mm=2.0, youngs_gpa=70.0, i_mm4=133.0),
            r"i_mm4.*thickness_mm", "a solid 20 x 2 mm section has 13.3 mm4; no section inside it has more", fast=True),
    adverse("interface_forces_in_kn", UNIT, "Does 1 kPa on 100 x 20 mm balance a load and a reaction of 0.002 (kN)?",
            ask("fsi_interface_balance", pressure_pa=1000.0, length_mm=100.0, width_mm=20.0, fluid_force_n=0.002, solid_reaction_n=0.002),
            r"solid_reaction_n.*check the units", "p A is 2 N: the two agree with each other and not with the pressure", fast=True),
    adverse("channel_gas_expands", REGIME, "What pressure drives air at 60 m/s through a 0.1 mm gap 100 mm long?",
            ask("fsi_channel_pressure", velocity_m_s=60.0, length_mm=100.0, gap_mm=0.1, mu_pa_s=1.8e-5, rho_kg_m3=1.2), r"expands",
            "1.3 atm by the formula, 0.9 isothermal: the density halves on the way at a Mach number of only 0.17", fast=True),
    adverse("channel_gas_slips", REGIME, "What pressure drives air at 0.01 m/s through a 0.5 um gap?",
            ask("fsi_channel_pressure", velocity_m_s=0.01, length_mm=1.0, gap_mm=0.0005, mu_pa_s=1.8e-5, rho_kg_m3=1.2), r"slips",
            "7 mean free paths wide: slip takes the drop down by 6 Kn, near half", fast=True),
    adverse("channel_too_short", REGIME, "What pressure drives water at 0.2 m/s through a 5 mm gap 100 mm long?",
            ask("fsi_channel_pressure", velocity_m_s=0.2, length_mm=100.0, gap_mm=5.0), r"too short.*develop",
            "Re 2000 develops over some 220 mm; the profile's growth costs 13 Pa over the friction's 10", fast=True),
    adverse("channel_gap_in_metres", UNIT, "What pressure drives a 1 Pa.s oil at 1 m/s through a 0.005 gap 100 mm long?",
            ask("fsi_channel_pressure", velocity_m_s=1.0, length_mm=100.0, gap_mm=0.005, mu_pa_s=1.0, rho_kg_m3=900.0), r"pressure drop.*not physical",
            "48 GPa: 5 mm was given in metres", fast=True),
    adverse("channel_density_g_cm3", UNIT, "What pressure drives water (rho 0.998) at 1 m/s through a 5 mm gap?",
            ask("fsi_channel_pressure", velocity_m_s=1.0, length_mm=100.0, gap_mm=5.0, rho_kg_m3=0.998), r"gas's density",
            "Re is 5000 and turbulent, not 5", fast=True),
    adverse("channel_fast_air", REGIME, "What pressure drives air at 150 m/s through a 0.1 mm gap?",
            ask("fsi_channel_pressure", velocity_m_s=150.0, length_mm=10.0, gap_mm=0.1, mu_pa_s=1.8e-5, rho_kg_m3=1.2),
            r"compressible", "laminar at Re 1000, but Mach 0.44, and the drop is a third of an atmosphere", fast=True),
    adverse("fsi_channel_viscosity_as_cP", UNIT, "What pressure drives water (mu 1.0) at 0.1 m/s through a 5 mm gap?",
            ask("fsi_channel_pressure", velocity_m_s=0.1, length_mm=100.0, gap_mm=5.0, mu_pa_s=1.0), r"mu_pa_s",
            "water is 1 cP, 1e-3 Pa.s", fast=True, known_gap="1 Pa.s is glycerin or a heavy oil; the caller gave no density, and the tool takes no "
            "fluid name as cfd_pipe_flow does"),
    adverse("plate_in_metres", UNIT, "How far does a 0.1 x 0.02 x 0.002 aluminium strip bend under 1 kPa?",
            ask("fsi_plate_deflection", pressure_pa=1000.0, length_mm=0.1, width_mm=0.02, thickness_mm=0.002, youngs_gpa=70.0),
            r"length_mm", "0.1 m is 100 mm", fast=True, known_gap="100 x 20 x 2 um is an ordinary atomic-force cantilever"),
    # sound
    adverse("cavity_filled_by_friction", REGIME, "Which frequencies does a 100 x 80 x 0.1 mm air film ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=100.0, ly_mm=80.0, lz_mm=0.1), r"narrowest side.*friction",
            "the wall's friction layer at 1.7 kHz is 0.05 mm on each face: it fills the film, which damps and does not ring", fast=True),
    adverse("cavity_solve_filled_by_friction", REGIME, "Where is the first resonance of a 100 x 0.1 mm slot of air?",
            submit("acoustic_fem_submit", kind="cavity", lx_m=0.1, ly_m=1e-4), r"narrowest side.*friction",
            "as the film above; the solve leaves viscosity out", ["thermal_transient"]),
    adverse("room_side_not_a_number", SIZE, "Which frequencies does a room 4 m x NaN x 2.5 m ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=4000.0, ly_mm=float("nan"), lz_mm=2500.0), r"ly_mm",
            "a side a sheet failed to fill in", fast=True),
    adverse("skin_swings_past_the_centre", REGIME, "What does a 0.1 mm bubble radiate at 1 kHz, its skin at 1 m/s?",
            ask("monopole_sphere", a_m=5e-5, freq_hz=1000.0, u_amp=1.0), r"skin moves.*radius",
            "1 m/s at 1 kHz is 0.16 mm to each side of a 0.05 mm radius", fast=True),
    adverse("echo_of_a_mountain", SIZE, "How strongly does a rigid sphere of ka 2e9 reflect sound?",
            ask("rigid_sphere_scattering", ka=2e9), r"ka.*must be from", "the series needs 2e9 terms, tens of gigabytes", fast=True),
    adverse("echo_solve_of_a_speck", SIZE, "How strongly does a rigid sphere of ka 1e-6 reflect sound, by boundary elements?",
            submit("acoustic_radiation_submit", problem="scattering", ka_list=[1e-6]), r"ka.*too small",
            "5/6 ka^2 = 8e-13 is under the rounding of the surface integrals, which gave 1e-10", fast=True),
    adverse("cavity_mm_units", UNIT, "Where is the first resonance of a 1000 x 700 cavity?",
            submit("acoustic_fem_submit", kind="cavity", lx_m=1000.0, ly_m=700.0), r"lx_m.*metres",
            "a 1 km room rings at 0.17 Hz: the length was in mm", ["thermal_transient"]),
    adverse("cavity_small_box_in_mm", UNIT, "Where is the first resonance of a 300 x 200 box?",
            submit("acoustic_fem_submit", kind="cavity", lx_m=300.0, ly_m=200.0), r"lx_m.*metres",
            "0.57 Hz, where no hall is a closed rigid box: the length was in mm", ["thermal_transient"]),
    adverse("cavity_sound_speed_cm_s", UNIT, "Where is the first resonance of a 1.0 x 0.7 m cavity, c 34300?",
            submit("acoustic_fem_submit", kind="cavity", lx_m=1.0, ly_m=0.7, c_m_s=34300.0), r"c_m_s.*not physical",
            "sound in air is 343 m/s, 34300 cm/s; diamond carries it at 18000 m/s", ["thermal_transient"]),
    adverse("duct_sound_speed_cm_s_run_again", UNIT, "The case of a duct with c 34300, run again from its folder.",
            duct_again(kl=1.0, c_m_s=34300.0), r"c_m_s.*not physical",
            "the second run solves the same deck, and used to say nothing of what the first one doubted", ["thermal_transient"]),
    adverse("duct_length_in_mm", UNIT, "What pressure stands at the closed end of a 1000 duct at kl 2?",
            submit("acoustic_fem_submit", kind="duct", length_m=1000.0, kl=2.0), r"length_m.*metres",
            "the drive is 0.11 Hz: the length was in mm", ["thermal_transient"]),
    adverse("enclosure_sound_speed_km_s", UNIT, "Which frequencies does a 600 x 400 x 300 mm enclosure ring at, c 0.343?",
            lambda m: m.job("acoustic_fem_submit", timeout=170, kind="body", n_modes=2, c_m_s=0.343, body=shape(m, "box", w=600, d=400, h=300)),
            r"c_m_s.*not physical", "0.343 is air in km/s"),
    adverse("screen_room_in_um", UNIT, "Which frequencies does a 4e6 x 3e6 x 2.5e6 room ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=4e6, ly_mm=3e6, lz_mm=2.5e6), r"lx_mm.*millimetres",
            "a 4 km room, first mode 0.04 Hz: the lengths were in micrometres", fast=True),
    adverse("screen_sound_speed_km_s", UNIT, "Which frequencies does a 4 x 3 x 2.5 m room ring at, c 0.343?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=4000, ly_mm=3000, lz_mm=2500, c_m_s=0.343), r"c_m_s.*not physical",
            "0.343 is air in km/s", fast=True),
    adverse("resonator_in_metres", UNIT, "What does a 1 litre bottle (neck 1e-4 m2 x 0.02 m, 1e-3 m3) ring at?",
            ask("acoustic_screen", kind="helmholtz", neck_area_mm2=1e-4, neck_length_mm=0.02, cavity_volume_mm3=1e-3),
            r"neck.*friction", "a neck of 6 um radius at 100 kHz is all viscous layer: nothing resonates. The bottle rings at 100 Hz", fast=True),
    adverse("resonator_volume_in_cm3", UNIT, "What does a 1000 cm3 bottle with a 100 mm2 x 20 mm neck ring at?",
            ask("acoustic_screen", kind="helmholtz", neck_area_mm2=100.0, neck_length_mm=20.0, cavity_volume_mm3=1000.0),
            r"neck.*cavity_volume_mm3", "the neck holds 3 times the air of the cavity: it is a pipe, not a resonator", fast=True),
    adverse("duct_in_metres", UNIT, "Below what frequency does a 0.3 m duct carry only plane waves?",
            ask("acoustic_screen", kind="duct_cutoff", duct_diameter_mm=0.3), r"duct_diameter_mm.*friction",
            "a 0.3 mm bore is filled by the wall's friction layer, 0.2 mm thick at 100 Hz: no plane wave runs in it. A 0.3 m duct cuts off at 670 Hz",
            fast=True),
    adverse("air_below_absolute_zero", SIZE, "Below what frequency does a 200 mm duct carry only plane waves at -300 C?",
            ask("acoustic_screen", kind="duct_cutoff", duct_width_mm=200.0, t_ambient_c=-300.0), r"absolute zero",
            "absolute zero is -273.15 C", fast=True),
    adverse("wall_density_per_volume", UNIT, "What does a steel wall (surface density 7850) stop at 500 Hz?",
            ask("acoustic_screen", kind="mass_law", frequency_hz=500.0, surface_density_kg_m2=7850.0), r"surface_density_kg_m2.*thickness",
            "7850 is kg/m3; a 2 mm steel wall is 15.7 kg/m2", fast=True),
    adverse("pulsating_sphere_radius_in_mm", UNIT, "What does a 50 mm ball (a_m=50) radiate at 1 kHz, breathing at 1 m/s?",
            ask("monopole_sphere", a_m=50.0, freq_hz=1000.0), r"a_m.*breath",
            "a 50 m sphere breathes as one up to 60 Hz at most, being a ceramic shell; the ball radiates 6 W, not 6 MW", fast=True),
    adverse("water_sound_in_air_density", REGIME, "What does a 100 mm ball radiate under water (c 1480) at 1 kHz?",
            submit("acoustic_radiation_submit", problem="radiation", a_m=0.05, freq_hz=1000.0, c=1480.0), r"gas's density",
            "the density was left at air's 1.2 kg/m3: the power is 800 times too small", fast=True),
    adverse("water_monopole_in_air_density", REGIME, "What does a 100 mm ball radiate under water (rho 998) at 1 kHz?",
            ask("monopole_sphere", a_m=0.05, freq_hz=1000.0, rho=998.0), r"liquid's density",
            "the sound speed was left at air's 343 m/s", fast=True),
    adverse("skin_velocity_in_mm_s", UNIT, "What does a 100 mm ball radiate at 1 kHz when its skin moves at 50 mm/s?",
            submit("acoustic_radiation_submit", problem="radiation", a_m=0.05, freq_hz=1000.0, u_amp=50.0), r"u_amp.*linear",
            "50 m/s is a seventh of the speed of sound, where linear acoustics ends; the power is a million times too large", fast=True),
    adverse("screen_air_in_kelvin", UNIT, "Below what frequency does a 200 mm duct carry only plane waves at 293 K?",
            ask("acoustic_screen", kind="duct_cutoff", duct_width_mm=200.0, t_ambient_c=293.0), r"t_ambient_c", "293 K is 20 C", fast=True,
            known_gap="air at 293 C is an ordinary exhaust, and the tool is used for exhaust ducts"),
    adverse("screen_room_in_metres", UNIT, "Which frequencies does a 4 x 3 x 2.5 room ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=4.0, ly_mm=3.0, lz_mm=2.5), r"lx_mm", "a room in metres", fast=True,
            known_gap="a 4 x 3 x 2.5 mm cavity is an ordinary earphone or microphone package"),
    # molding
    adverse("warp_cte_ppm_magnitude", UNIT, "How far does the plate bow with a CTE of 80 (ppm/K)?", plate(cte_per_k=80.0),
            r"cte_per_k.*not physical", "80 per kelvin: the bow is a million times too large", ["warpage"]),
    adverse("warp_dT_absurd", SIZE, "How far does the plate bow with 5000 K between its faces?", plate(dT_through_k=5000.0),
            r"dT_through_k", "both faces are solid resin: a mould gives 1 to 40 K, and no resin freezes 300 K above its coolant", ["warpage"]),
    adverse("warp_dT_melt_to_mold", REGIME, "How far does an ABS plate bow with its 240 C melt on one face and the 60 C mould on the other?",
            plate(dT_through_k=180.0, material="ABS"), r"dT_through_k.*ABS",
            "the bow freezes in once both faces are solid, below 95 C for ABS: 75 K above the coolant at most", ["warpage"]),
    adverse("warp_cte_not_the_material's", UNIT, "How far does a PP plate bow with cte_per_k 8e-6?", plate(cte_per_k=8e-6, material="PP"),
            r"cte_per_k.*PP", "PP is 1e-4 per kelvin: a dropped digit makes the plate 12 times too flat", ["warpage"]),
    adverse("warp_plate_in_metres", UNIT, "How far does a 0.1 x 0.06 x 0.002 plate bow?",
            lambda m: m.job("molding_warpage_submit", timeout=170, body=shape(m, "box", w=0.1, d=0.06, h=0.002), **WARP),
            r"wall.*not physical", "a 2 um wall: the plate was drawn in metres", ["warpage"]),
    adverse("warp_modulus_in_pa", UNIT, "How far does the plate bow with youngs_mpa 2.5e9?", plate(youngs_mpa=2.5e9),
            r"youngs_mpa.*not physical", "2.5 GPa in pascals", ["warpage"]),
    adverse("warp_past_small_rotation", REGIME, "How far does a 250 x 4 x 0.5 mm strip bow at 60 K?",
            lambda m: m.job("molding_warpage_submit", timeout=170, body=shape(m, "box", w=250, d=4, h=0.5), **{**WARP, "dT_through_k": 60.0}),
            r"rotation", "kappa L = 2.4 rad: the ends turn 69 degrees each way, and the linear bow is 75 mm of a 250 mm strip", ["warpage"]),
    adverse("moldability_cte_ppm", UNIT, "Does a 2 mm ABS part (alpha_per_k=90) mold?",
            ask("moldability_screen", nominal_mm=2.0, material="ABS", alpha_per_k=90.0), r"alpha_per_k.*not physical",
            "a shrinkage of 650000 % and a negative cavity scale, with pass true", fast=True),
    adverse("moldability_solidify_kelvin", UNIT, "Does a 2 mm ABS part that freezes at 368 (K) mold?",
            ask("moldability_screen", nominal_mm=2.0, material="ABS", t_solidify_c=368.0), r"t_solidify_c.*melt",
            "ABS is melted at 240 C: 368 is its 95 C in kelvin", fast=True),
    adverse("cooling_diffusivity_m2_s", UNIT, "How long does a 2 mm wall cool with alpha 9e-8?",
            ask("molding_screen", wall_thickness_mm=2.0, t_melt_c=240.0, t_mold_c=60.0, t_eject_c=95.0, alpha_mm2_s=9e-8),
            r"alpha_mm2_s.*not physical", "9e-8 m2/s is 0.09 mm2/s: 80 days instead of 6 s", fast=True),
    adverse("cooling_wall_in_metres", UNIT, "How long does a 0.002 ABS wall cool?",
            ask("molding_screen", wall_thickness_mm=0.002, material="ABS"), r"wall_thickness_mm.*not physical",
            "a 2 um wall cools in 6 us; none under 0.05 mm is molded", fast=True),
    adverse("cooling_melt_in_kelvin", UNIT, "How long does a 2 mm ABS wall cool from 513 (K)?",
            ask("molding_screen", wall_thickness_mm=2.0, material="ABS", t_melt_c=513.0), r"t_melt_c.*kelvin",
            "ABS is molded at 240 C and burns from 300 C", fast=True),
    adverse("cooling_mold_colder_than_coolant", SIZE, "How long does a 2 mm ABS wall cool in a mould at -196 C?",
            ask("molding_screen", wall_thickness_mm=2.0, material="ABS", t_mold_c=-196.0), r"t_mold_c.*not physical",
            "no mould is run on liquid nitrogen", fast=True),
    adverse("flow_length_in_metres", UNIT, "Does a 2 mm ABS wall fill over 0.4?",
            ask("molding_screen", wall_thickness_mm=2.0, material="ABS", flow_length_mm=0.4), r"flow_length_mm.*shorter",
            "0.4 m is a 200:1 path, past ABS's 175:1; 0.4 mm always fills", fast=True),
    adverse("screen_melt_not_molten", SIZE, "How long does a 2 mm ABS wall cool from a melt at 100 C?",
            ask("molding_screen", wall_thickness_mm=2.0, material="ABS", t_melt_c=100.0), r"t_melt_c.*not molten", "the answer was 0 s", fast=True),
    adverse("screen_eject_in_fahrenheit", UNIT, "How long does a 2 mm ABS wall cool to 203 (95 C in F)?",
            ask("molding_screen", wall_thickness_mm=2.0, material="ABS", t_eject_c=203.0), r"t_eject_c.*Fahrenheit", "0.09 s for 6.4", fast=True),
    adverse("screen_nylon_not_molten", SIZE, "How long does a 2 mm PA66 wall cool from a melt at 200 C?",
            ask("molding_screen", wall_thickness_mm=2.0, material="PA66", t_melt_c=200.0), r"t_melt_c.*not molten", "PA66 melts at 260 C; 0.3 s", fast=True),
    adverse("screen_ejected_as_it_enters", REGIME, "How long does a 2 mm wall cool from 240 to 200 C in a mould at 60?",
            ask("molding_screen", wall_thickness_mm=2.0, t_melt_c=240.0, t_mold_c=60.0, t_eject_c=200.0, alpha_mm2_s=0.09), r"one term",
            "8 x 180 / (pi^2 140) = 1.04: 0.2 s from a series cut after its first term", fast=True),
    adverse("fill_mold_in_kelvin", UNIT, "How long does polystyrene take to fill a plaque with the mould at 333 (K)?",
            submit("molding_fill_submit", mold_temp_c=333.0), r"mold_temp_c", "a mould hotter than the melt never freezes it", fast=True),
    adverse("fill_melt_in_kelvin", UNIT, "How long does polystyrene at 493 (K) take to fill a plaque?",
            submit("molding_fill_submit", melt_temp_c=493.0), r"melt_temp_c.*kelvin", "PS is molded at 220 C and decomposes from 300 C", fast=True),
    adverse("fill_plaque_in_metres", UNIT, "Does polystyrene fill a 0.02 x 0.001 plaque at 2 MPa?",
            submit("molding_fill_submit", length_mm=0.02, wall_thickness_mm=0.001), r"wall_thickness_mm.*not physical",
            "a 1 um wall", fast=True),
    adverse("fill_pressure_in_pa", UNIT, "How long does polystyrene take to fill a plaque at 2e6 (Pa)?",
            submit("molding_fill_submit", peak_pressure_mpa=2e6), r"peak_pressure_mpa", "2e6 MPa; the strongest machines reach 400 MPa", fast=True),
    adverse("fill_melt_viscosity_in_cst", UNIT, "How does a melt of 1e5 (cSt) fill a plaque at 0.5 m/s?",
            submit("molding_fill_submit", inject_velocity_m_s=0.5, melt_nu_m2_s=1e5, melt_rho_kg_m3=900.0), r"melt_nu_m2_s.*not physical",
            "9e7 Pa.s: a melt is 100 to 10000 Pa.s", fast=True),
    adverse("fill_melt_density_g_cm3", UNIT, "How does a melt of density 0.9 fill a plaque at 0.5 m/s?",
            submit("molding_fill_submit", inject_velocity_m_s=0.5, melt_nu_m2_s=1.0, melt_rho_kg_m3=0.9), r"gas's density",
            "0.9 g/cm3 is 900 kg/m3: the pressure comes out 1000 times too low", fast=True),
    adverse("fill_fraction_in_percent", UNIT, "Does polystyrene fill a plaque to 97 (%)?",
            submit("molding_fill_submit", fill_fraction_pass=97.0), r"fill_fraction_pass.*0\.97", "no fill passes 97 times full", fast=True),
    adverse("fill_machine_limit_in_mpa", UNIT, "Can a machine of machine_max_pressure_pa=180 fill the plaque?",
            submit("molding_fill_submit", machine_max_pressure_pa=180.0), r"machine_max_pressure_pa.*not physical",
            "180 MPa in megapascals: every fill fails the gate", fast=True),
    adverse("fill_rate_past_mach_one", REGIME, "How does a melt fill a 1 mm deep plaque at 400 cm3/s?",
            submit("molding_fill_submit", flow_rate_cm3_s=400.0, melt_nu_m2_s=1.0, melt_rho_kg_m3=900.0), r"enters at 400 m/s.*compressible",
            "through a 1 x 1 mm gate that is 400 m/s; inject_velocity_m_s was guarded, the same flow by rate was not", fast=True),
    adverse("fill_melt_as_thin_as_water", UNIT, "How does a melt of melt_nu_m2_s=1e-6 fill a plaque at 4 m/s?",
            submit("molding_fill_submit", inject_velocity_m_s=4.0, melt_nu_m2_s=1e-6, melt_rho_kg_m3=900.0), r"turbulent.*melt_nu_m2_s",
            "Re 8000 in a laminar solve; a resin is a million times thicker", fast=True),
    # light
    adverse("solid_trace_part_in_metres", UNIT, "Trace a ray through a 0.005 block of index 1.5.",
            lambda m: m.call("optics_solid_trace", model=shape(m, "box", w=0.005, d=0.005, h=0.005), n_refractive=1.5,
                             rays=[{"origin": [0.002, 0.002, -0.005], "dir": [0, 0.1, 1]}]), r"wavelengths of light.*mm",
            "5 um across, nine wavelengths: diffraction, not Snell"),
    adverse("lens_in_metres", UNIT, "What is the focal length of an R 0.0515 biconvex lens with a 0.01 pupil?",
            ask("optics_lens_design", surfaces=[{**s, "radius": s["radius"] / 1e3, "thickness": s["thickness"] / 1e3} for s in BK7_LENS],
                epd=0.01), r"Fresnel number.*in mm", "f 50 um behind a 10 um pupil has no focus that rays find", ["optics"]),
    adverse("lens_of_negative_glass", SIZE, "What is the focal length of an R 51.5 biconvex lens -4 mm thick?",
            ask("optics_lens_design", surfaces=[{**BK7_LENS[0], "thickness": -4.0}, BK7_LENS[1]]), r"surface 1.*faces cross",
            "the second face lies before the first", ["optics"]),
    adverse("solid_trace_index_below_one", SIZE, "Trace a ray through a block of index 0.5.", traced(n_refractive=0.5),
            r"refractive", "no transparent solid is under 1", fast=True),
    adverse("solid_trace_index_too_high", SIZE, "Trace a ray through a block of index 6.0.", traced(n_refractive=6.0),
            r"n_refractive.*not physical", "glass ends near 2, germanium is 4.0", fast=True),
    adverse("raytrace_index_below_one", SIZE, "What does a slab of index 0.5 let through?",
            ask("optics_raytrace", n_refractive=0.5, source_config={"kind": "collimated", "angle_deg": 10.0}), r"n_refractive.*not physical",
            "no transparent solid is under 1", fast=True),
    adverse("raytrace_absorption_in_percent", UNIT, "What does a slab that absorbs 5 (%) let through?",
            ask("optics_raytrace", n_refractive=1.5, model={"absorption": 5.0}), r"absorption.*fraction",
            "an efficiency of -384 %", fast=True),
    adverse("raytrace_index_in_the_model", SIZE, "What does a slab of model={'n2': 1.8} let through?",
            ask("optics_raytrace", model={"n2": 1.8}), r"n2.*n_refractive",
            "the reply is for acrylic, 1.49, the argument's default", fast=True),
    adverse("raytrace_from_behind", REGIME, "What does a slab let through of light at 100 degrees?",
            ask("optics_raytrace", source_config={"kind": "collimated", "angle_deg": 100.0}), r"angle.*90",
            "past 90 degrees the light comes from inside the slab", fast=True),
    adverse("lens_index_below_one", SIZE, "What is the focal length of an R 51.5 biconvex lens of index 0.5?",
            ask("optics_lens_design", surfaces=[{**BK7_LENS[0], "material": 0.5}, BK7_LENS[1]]), r"index.*not physical",
            "a biconvex lens that spreads light", ["optics"]),
    adverse("lens_index_has_no_dispersion", REGIME, "How large is the white-light spot of an R 51.5 biconvex lens of index 1.5168?",
            ask("optics_lens_design", surfaces=BK7_LENS, epd=10.0, wavelengths_um=[0.5876, 0.4861, 0.6563]), r"dispersion",
            "one index for three colours leaves out the colour error, most of the 51 um spot of the same lens in BK7", ["optics"]),
    adverse("lens_faster_than_light_allows", REGIME, "What is the f-number of an R 51.5 biconvex lens with a 150 mm pupil?",
            ask("optics_lens_design", surfaces=BK7_LENS, epd=150.0, want_spot=False), r"f/0\.5",
            "f/0.33: a cone of light in air is f/0.5 at its widest", ["optics"]),
    # ordinary questions beside the guards
    trusted("flap_in_a_slow_oil", "How far does the flap bend at 0.6 m/s in an oil of 2e-3 m2/s?",
            flap(inlet_velocity_m_s=0.6, nu_m2_s=2e-3, rho_kg_m3=900.0, youngs_pa=4e8), "Re 1200, a tenth of a millimetre", ["fsi"]),
    trusted("small_steel_strip", "How far does a 100 x 20 x 2 mm A36 strip bend under 5 kPa?",
            ask("fsi_plate_deflection", pressure_pa=5000.0, length_mm=100.0, width_mm=20.0, thickness_mm=2.0, material="Steel-A36"),
            "37 MPa and a tenth of its thickness", fast=True),
    trusted("strip_with_a_slot", "How far does a 100 x 20 x 2 mm strip slotted to half its inertia bend under 1 kPa?",
            ask("fsi_plate_deflection", pressure_pa=1000.0, length_mm=100.0, width_mm=20.0, thickness_mm=2.0, youngs_gpa=100.0, i_mm4=6.7),
            "less than the whole section, as a slot leaves it", fast=True),
    trusted("helium_slot", "What pressure drives helium at 110 m/s through a 0.2 mm gap 10 mm long?",
            ask("fsi_channel_pressure", velocity_m_s=110.0, length_mm=10.0, gap_mm=0.2, mu_pa_s=1.96e-5, rho_kg_m3=0.166),
            "Mach 0.11: helium carries sound at 1007 m/s, not air's 343", fast=True),
    trusted("speaker_gap", "Which frequencies does a 100 x 80 x 0.5 mm air gap ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=100.0, ly_mm=80.0, lz_mm=0.5), "five times the friction layer", fast=True),
    trusted("balanced_interface", "Does 1 kPa on 100 x 20 mm balance a load of 1.98 N and a reaction of 2.01 N?",
            ask("fsi_interface_balance", pressure_pa=1000.0, length_mm=100.0, width_mm=20.0, fluid_force_n=1.98, solid_reaction_n=2.01),
            "p A is 2 N", fast=True),
    trusted("peek_plate", "How far does a PEEK plate bow with 40 K between its faces?",
            plate(dT_through_k=40.0, cte_per_k=4.7e-5, youngs_mpa=3600.0, material="PEEK"), "a hot mould, 170 to 200 C", ["warpage"]),
    trusted("spectacle_lens", "What is the focal length of a 0.03 dioptre spectacle lens?",
            ask("optics_lens_design", surfaces=[{"radius": 1000.0, "thickness": 2.0, "material": 1.5, "stop": True},
                                                {"radius": 1070.0, "thickness": 48.0}], epd=4.0), "30 m: a weak lens, not a unit slip", ["optics"]),
    trusted("microlens", "What is the focal length of an R 0.1 mm plano-convex microlens?",
            ask("optics_lens_design", surfaces=[{"radius": 0.1, "thickness": 0.03, "material": 1.5, "stop": True}, {"thickness": 0.2}], epd=0.05),
            "0.2 mm, Fresnel number 5", ["optics"]),
    trusted("long_hall", "Which frequencies does a 120 x 40 x 20 m hall ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=120000, ly_mm=40000, lz_mm=20000), "1.4 Hz, a real hall", fast=True),
    trusted("long_closed_pipe", "Which frequencies does a closed 200 m pipe of 1 m ring at?",
            ask("acoustic_screen", kind="cavity_modes", lx_mm=200000, ly_mm=1000, lz_mm=1000), "0.86 Hz, a real pipeline section", fast=True),
    trusted("panel_absorber_hole", "What does a 0.8 mm hole through 1 mm over 25 mm deep, 100 mm2 cells ring at?",
            ask("acoustic_screen", kind="helmholtz", neck_area_mm2=0.503, neck_length_mm=1.0, cavity_volume_mm3=2500.0),
            "a micro-perforated absorber, 680 Hz, its hole 5 times the friction layer", fast=True),
    case("duct_run_again", "The case of a 1 m duct in air, run again from its folder.",
         lambda m: {"stands": int(duct_again(kl=1.0)(m)["result"]["valid_range_ok"] is True)}, {"stands": [1, 0]},
         "the same deck, unedited, as good as the first time", ["thermal_transient"]),
    trusted("exhaust_duct", "Below what frequency does a 60 mm exhaust at 500 C carry only plane waves?",
            ask("acoustic_screen", kind="duct_cutoff", duct_diameter_mm=60.0, t_ambient_c=500.0), "5.4 kHz", fast=True),
    trusted("probe_tube", "Below what frequency does a 0.5 mm probe-microphone tube carry only plane waves?",
            ask("acoustic_screen", kind="duct_cutoff", duct_diameter_mm=0.5), "the narrowest in use", fast=True),
    trusted("underwater_source", "What does a 100 mm ball radiate under water at 5 kHz?",
            ask("monopole_sphere", a_m=0.05, freq_hz=5000.0, u_amp=0.01, rho=998.0, c=1480.0), "both numbers are water's", fast=True),
    trusted("towing_tank", "Where is the first resonance of a 200 x 12 m tank of water?",
            submit("acoustic_fem_submit", kind="cavity", lx_m=200.0, ly_m=12.0, c_m_s=1480.0), "3.7 Hz", ["thermal_transient"]),
    trusted("hot_sided_plate", "How far does a PP plate bow with 40 K between its faces?", plate(dT_through_k=40.0, cte_per_k=1.2e-4, material="PP"),
            "the worst a mould gives, and a CTE inside PP's scatter", ["warpage"]),
    trusted("thin_wall_pack", "How long does a 0.4 mm PP wall cool, and does it fill over 100 mm?",
            ask("molding_screen", wall_thickness_mm=0.4, material="PP", flow_length_mm=100.0), "a thin-walled food tub", fast=True),
    trusted("thick_wall", "How long does a 6 mm HDPE wall cool?", ask("molding_screen", wall_thickness_mm=6.0, material="HDPE"),
            "41 s: slow to make, which is advice and no doubt of the number", fast=True),
    case("short_shot", "Does PA66 fill 400 mm of a 1.5 mm wall?",
         lambda m: (lambda r: {"fills": int(r["fill_ok"]), "stands": int(r["valid_range_ok"] is True)})(m.call(
             "molding_screen", wall_thickness_mm=1.5, material="PA66", t_mold_c=80.0, flow_length_mm=400.0)),
         {"fills": [0, 0], "stands": [1, 0]}, "267 times the wall, past the chart's 200: the verdict is no, and it holds", fast=True),
    trusted("hot_ejection", "How long does a 2 mm PA66 wall cool in a mould at 120 C?",
            ask("molding_screen", wall_thickness_mm=2.0, material="PA66", t_mold_c=120.0, t_eject_c=200.0), "a hot mould for crystallinity", fast=True),
    trusted("germanium_window", "Trace a ray through a block of germanium.", traced(n_refractive=4.0), "index 4.0 in the infrared"),
    case("resin_by_name_warps", "How far does the plate bow in LDPE, one face 10 K hotter?",
         lambda m: {"warp_mm": solve(m, "molding_warpage_submit", timeout=170, body=shape(m, "box", w=100, d=60, h=2), material="LDPE",
                                     dT_through_k=10.0)["gate"]["max_warp_mm"]},
         {"warp_mm": [2e-4 * 10 / 2 * (100 ** 2 + 60 ** 2) / 8, "3%"]}, "free plate with LDPE's own CTE, 2e-4 per kelvin", ["warpage"]),
]


CASES = [
    case("sphere_echo_at_2pi", "How strongly does a rigid sphere two wavelengths round reflect sound forward and back?",
         scatter, {"forward": [4.7893, "0.5%"], "back": [1.0090, "0.5%"]},
         "partial-wave sum with scipy's spherical Bessel functions"),
    case("cube_sound_power", "What sound power does a 100 mm cube radiate at 2970 Hz when its faces move at 1 m/s?",
         cube_power, {"power_w": [12.71, "3%"]}, "a separate Burton-Miller boundary-element code, mesh-converged"),
    case("cad_ball_sound_power", "What sound power does a 100 mm ball radiate at 1 kHz, breathing at 1 m/s?",
         ball_power, {"power_w": [ball_exact(), "3%"]}, "pulsating sphere, rho c u^2/2 * S * x^2/(1+x^2)"),
    case("filleted_box_sound_power", "What power does a 200 x 100 x 40 mm housing with 3 mm fillets radiate at 60 Hz, breathing at 1 m/s?",
         filleted_power, {"power_w": [1.204 * C_AIR * (2 * math.pi * 60 / C_AIR * 0.0622387) ** 2 / (8 * math.pi), "3%"]},
         "small source: rho c (k Q)^2 / 8 pi, Q the skin's area times its velocity"),
    case("room_oblique_mode", "Where is the (3,2) resonance of a 1.0 x 0.7 m cavity?",
         room_mode, {"f_hz": [C_AIR / 2 * math.hypot(3 / 1.0, 2 / 0.7), "0.5%"]}, "c/2 sqrt((m/a)^2 + (n/b)^2)", ["thermal_transient"]),
    case("room_first_mode", "Where is the first resonance of a 1.0 x 0.7 m cavity?",
         first_mode, {"f_hz": [171.5, "0.5%"]}, "c/2a", ["thermal_transient"]),
    case("duct_many_waves", "What pressure stands at the closed end of a duct nearly five wavelengths long?",
         long_duct, {"p_end": [1 / math.cos(30.0), "2%"]}, "1/cos(kL)", ["thermal_transient"]),
    case("enclosure_air_modes", "Which frequencies does the air in a 600 x 400 x 300 mm enclosure ring at?",
         enclosure, {"f1_hz": [C_AIR / 1.2, "0.5%"], "f3_hz": [C_AIR / 2 * math.hypot(1 / 0.6, 1 / 0.4), "0.5%"]},
         "c/2 sqrt((i/a)^2 + (j/b)^2 + (k/c)^2)"),
    case("flap_swing_period", "How long is one swing of a clamped E 400 MPa flap in a channel after the flow starts?",
         flap_swing, {"period_s": [flap_period(), "9%"]}, "Euler-Bernoulli cantilever, first mode, plane strain", ["fsi"]),
    case("pressed_strip", "How far does the tip of a clamped 100 x 20 x 2 mm aluminium strip move under 1 kPa?",
         strip, {"tip_mm": [0.001 * 100 ** 4 * 12 / (8 * 70000 * 2 ** 3), "0.5%"]}, "q L^4 / 8 E I per unit width"),
    case("plate_warp", "How far does a 100 x 60 x 2 mm molding bow when one face freezes 10 K hotter?",
         plate_warp, {"warp_mm": [8e-5 * 10 / 2 * (100 ** 2 + 60 ** 2) / 8, "3%"]}, "free plate, w = kappa r^2/2 at the corners", ["warpage"]),
    case("rounded_plate_warp", "How far does that plate bow with 0.5 mm radii on all its edges?",
         rounded_plate_warp, {"warp_mm": [8e-5 * 10 / 2 * (100 ** 2 + 60 ** 2) / 8, "4%"]}, "free plate, w = kappa r^2/2 at the corners", ["warpage"]),
    case("disk_warp", "How far does an 80 mm disk 2 mm thick dish when one face freezes 10 K hotter?",
         disk_warp, {"warp_mm": [8e-5 * 10 / 2 * 40 ** 2 / 2, "3%"]}, "free plate, kappa R^2/2", ["warpage"]),
    case("ribbed_plate_warp", "How far does a 100 x 60 x 2 mm plate with three 10 mm ribs bow when its face freezes 10 K hotter?",
         ribbed_warp, {"warp_mm": [0.305, "10%"]},
         "beam theory by hand: thermal moment of the skin on the ribbed section lengthwise, free curvature across", ["warpage"]),
    case("bracket_has_no_thickness", "How much does an L bracket warp for a 10 K difference through its thickness?",
         bracket_warp, "refuse", "two walls at right angles: no one direction is the thickness, so the question needs the hot faces", ["warpage"]),
    case("plaque_fill_time", "How long does polystyrene at 220 C take to fill a 20 mm plaque 1 mm thick at 2 MPa?",
         fill_time, {"fill_time_s": [0.264, "10%"]}, "front equation with the Cross-WLF flow curve, integrated separately"),
    case("light_pipe", "By how much does a straight square light pipe turn rays that enter at 5, 10 and 20 degrees?",
         pipe_turns, {"at_5": [10.0, 0.05], "at_10": [0.0, 0.05], "at_20": [40.0, 0.05]},
         "unfolded pipe: twice the angle after an odd number of wall hits, none after an even"),
    case("lens_solid", "By how much does a plano-convex lens modelled in CAD bend rays 1 mm and 5 mm off its axis?",
         lens_solid, {"turn_1mm": [lens_turn(1.0), "0.5%"], "turn_5mm": [lens_turn(5.0), "0.5%"]}, "Snell's law on the sphere's normal"),
    case("rays_beside_the_part", "Trace a ray that passes beside the light pipe.",
         missed, {"not_trusted": r"every ray missed"}, "no ray meets the part: there is no result to report", kind=REGIME),
    case("wavelength_in_nanometres", "Trace a ray through N-BK7 at a wavelength_um of 550.",
         nanometres, "refuse", "the glass is measured from 0.3 to 2.5 um; its formula gives a meaningless index beyond", ["optics"]),
    case("achromat_focus", "What are the focal length and back focus of an R 33.3 / -22.3 / -291.1 N-BAF10/N-SF10 doublet?",
         achromat, {"efl_mm": [50.104, "0.1%"], "bfl_mm": [43.382, "0.1%"]},
         "paraxial trace by hand with the maker's Sellmeier indices; the catalogue lens has f 50.0, back focus 43.4", ["optics"]),
    case("white_light_spot", "How large is the spot of an R 51.5 biconvex BK7 lens in white light, 10 mm beam?",
         white_spot, {"rms_um": [51.26, "3%"]}, "exact meridional ray trace over an even pupil at the three wavelengths", ["optics"]),
    case("lens_pair_spacing", "What spacing gives two R 100 biconvex lenses a focal length of 60 mm?",
         lens_gap, {"efl_mm": [60.0, "0.2%"]}, "paraxial trace by hand of the returned surfaces", ["optics"]),
    trusted("soft_flap_past_its_thickness", "How far does a 60 x 30 x 1 mm PP flap bend under 500 Pa?",
            ask("fsi_plate_deflection", pressure_pa=500.0, length_mm=60.0, width_mm=30.0, thickness_mm=1.0, material="PP"),
            "6.9 mm, 0.12 of its length: a free end pulls in, so linear theory is 1 % off", fast=True),
    adverse("flap_bent_by_a_third_of_its_length", REGIME, "The flap 100 mm long under 300 Pa",
            ask("fsi_plate_deflection", pressure_pa=300.0, length_mm=100.0, width_mm=30.0, thickness_mm=1.0, material="PP"),
            r"tip .*32\.1 % of the length", "32 mm: the free end has turned by 24 degrees", fast=True),
    adverse("held_strip_past_its_thickness", REGIME, "A 200 x 30 x 1 mm PP strip held at both ends under 500 Pa",
            ask("fsi_plate_deflection", pressure_pa=500.0, length_mm=200.0, width_mm=30.0, thickness_mm=1.0, material="PP", support="clamped-clamped"),
            r"membrane", "it cannot pull in, so it stretches, and is stiffer than this", fast=True),
] + ADVERSARIAL
