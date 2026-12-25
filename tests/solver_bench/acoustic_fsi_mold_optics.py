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


def case(id, problem, run, want, reference, needs=()):
    return {"id": id, "family": FAMILY, "problem": problem, "needs": list(needs), "run": run, "want": want,
            "reference": reference}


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
         missed, "refuse", "no ray meets the part: there is no result to report"),
    case("wavelength_in_nanometres", "Trace a ray through N-BK7 at a wavelength_um of 550.",
         nanometres, "refuse", "the glass is measured from 0.3 to 2.5 um; its formula gives a meaningless index beyond", ["optics"]),
    case("achromat_focus", "What are the focal length and back focus of an R 33.3 / -22.3 / -291.1 N-BAF10/N-SF10 doublet?",
         achromat, {"efl_mm": [50.104, "0.1%"], "bfl_mm": [43.382, "0.1%"]},
         "paraxial trace by hand with the maker's Sellmeier indices; the catalogue lens has f 50.0, back focus 43.4", ["optics"]),
    case("white_light_spot", "How large is the spot of an R 51.5 biconvex BK7 lens in white light, 10 mm beam?",
         white_spot, {"rms_um": [51.26, "3%"]}, "exact meridional ray trace over an even pupil at the three wavelengths", ["optics"]),
    case("lens_pair_spacing", "What spacing gives two R 100 biconvex lenses a focal length of 60 mm?",
         lens_gap, {"efl_mm": [60.0, "0.2%"]}, "paraxial trace by hand of the returned surfaces", ["optics"]),
]
