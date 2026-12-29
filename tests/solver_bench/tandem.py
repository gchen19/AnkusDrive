"""Several solvers on one problem: one's answer passed to the next, or the same question put to each."""
import json
import math
import time

STEEL = {"Name": "Steel", "YoungsModulus": "210000 MPa", "PoissonRatio": "0.3", "Density": "7850 kg/m^3",
         "yield_strength": "350 MPa"}
ALU = {"Name": "Al", "YoungsModulus": "69000 MPa", "PoissonRatio": "0.33", "Density": "2700 kg/m^3",
       "ThermalConductivity": "167 W/m/K", "SpecificHeat": "896 J/kg/K",
       "ThermalExpansionCoefficient": "23.6e-6 1/K", "yield_strength": "276 MPa"}


def ok(r):
    if not isinstance(r, dict) or "__error__" in r or r.get("ok") is False or r.get("status") == "failed":
        raise RuntimeError(str(r)[:700])
    return r


def res(r):
    return ok(ok(r).get("result", r))


def box(m, w, d, h, at=(0, 0, 0)):
    return ok(m.call("add_primitive", kind="box", w=w, d=d, h=h, placement=list(at)))["handle"]


def new(m):
    ok(m.call("new_document", name="tandem"))


def spin(m):
    """MuJoCo's tip and hinge forces -> CalculiX with the same spin -> Exudyn's stress in the same arm."""
    new(m)
    arm, w = box(m, 200, 20, 10, (0, -10, -5)), 100.0
    links = [{"name": "arm", "handle": arm, "density_g_cm3": 7.85, "joint_axis": [0, 0, 1], "joint_at_mm": [0, 0, 0]},
             {"name": "tip", "box_mm": [2, 2, 2], "com_mm": [200, 0, 0], "mass_g": 200, "parent": 0, "joint_type": "fixed",
              "joint_at_mm": [200, 0, 0]}]
    drive = [{"link": 0, "rate_dps": math.degrees(w)}]
    r = res(m.job("mechanism_simulate_submit", links=links, drivers=drive, gravity=[0, 0, 0], duration_s=0.2, coordinates="world"))
    hinge = r["joints"][0]["peak_reaction_n"]
    tips = [j["peak_reaction_n"] for j in r["joints"][1:]]
    pull = tips[0] if tips else 0.2 * w * w * 0.2
    f = ok(m.call("fem_solve", bodies=arm, materials=STEEL, char_length=[6], probes=[[100, 0, 0]], conditions=[
        {"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": pull, "direction": [1, 0, 0]},
        {"kind": "centrifugal", "refs": [], "rpm": w * 30 / math.pi, "point": [0, 0, 0], "direction": [0, 0, 1]}]))
    links[0] = {"name": "arm", "box_mm": [200, 20, 10], "com_mm": [100, 0, 0], "density_g_cm3": 7.85, "joint_axis": [0, 0, 1],
                "joint_at_mm": [0, 0, 0], "flexible": {"youngs_mpa": 210000, "yield_mpa": 350}}
    links[1] = {**links[1], "com_mm": [0, 0, 0]}
    e = res(m.job("mechanism_flex_submit", links=links, drivers=drive, gravity=[0, 0, 0], duration_s=0.05))
    root = math.hypot(*f["result"]["reaction_force_n"])
    return {"tip_from_mujoco": float(bool(tips)), "hinge_n_mujoco": hinge, "root_n_ccx": root, "mid_mpa_ccx": f["probes"][0]["vonmises_mpa"],
            "root_mpa_exudyn": e["links"][0]["peak_stress_mpa"]}


def heat(m):
    """Elmer's end temperatures -> CalculiX: how far the bar grows."""
    new(m)
    bar = box(m, 100, 10, 10)
    e = res(m.job("body_conduction_submit", bodies=bar, materials={"k": 167, "rho": 2700, "cp": 896}, conditions=[
        {"faces": [2], "flux_w": 5}, {"faces": [1], "h": 2000, "t_ambient_c": 25}]))
    a = ok(m.call("fem_new_analysis"))["handle"]
    c = lambda **k: ok(m.call("fem_add_constraint", analysis=a, **k))  # noqa: E731
    ref = lambda f: [{"handle": bar, "face": f}]  # noqa: E731
    ok(m.call("fem_set_solver", analysis=a, tunables={"AnalysisType": "thermomech"}))
    ok(m.call("fem_set_material", analysis=a, body=bar, material=ALU))
    for f, ax in (("Face1", "x"), ("Face3", "y"), ("Face5", "z")):
        c(kind="displacement", refs=ref(f), **{ax: 0})
    c(kind="initial_temperature", refs=[], temperature=25)
    c(kind="temperature", refs=ref("Face2"), temperature=e["t_max_c"])
    c(kind="temperature", refs=ref("Face1"), temperature=e["t_min_c"])
    ok(m.call("fem_mesh", analysis=a, body=bar, char_length=5, element_order="2nd"))
    ok(m.call("fem_run", analysis=a))
    d = ok(m.call("fem_result_probe", analysis=a, point=[100, 5, 5], field="displacement"))
    return {"hot_elmer": e["t_max_c"], "cold_elmer": e["t_min_c"], "grow_mm_ccx": d["displacement_vector"][0]}


def note(m):
    """One bar's first bending frequency in three solvers."""
    new(m)
    bar = box(m, 200, 20, 10)
    c = ok(m.call("fem_solve", bodies=bar, materials=STEEL, study="modal", n_modes=1, char_length=[6],
                  conditions=[{"kind": "fixed", "faces": [1]}]))
    e = res(m.job("harmonic_response_submit", length_m=0.2, height_m=0.01, youngs_pa=210e9, density_kg_m3=7850, poisson=0.3))
    x = res(m.job("mechanism_flex_submit", duration_s=0, gravity=[0, 0, 0], links=[
        {"name": "bar", "box_mm": [200, 20, 10], "com_mm": [100, 0, 0], "joint_axis": [0, 1, 0], "joint_at_mm": [0, 0, 0],
         "density_g_cm3": 7.85, "flexible": {"youngs_mpa": 210000}}], drivers=[{"link": 0, "angle_deg": 0}]))
    modes = c["result"]["modes"]
    return {"hz_ccx": modes[0]["frequency_hz"], "hz_elmer": e["f1_solved_hz"], "hz_exudyn": x["natural_frequencies"][0]["hz"]}


def wind(m):
    """OpenFOAM's drag on a cube -> CalculiX: how far the mast under it bends."""
    new(m)
    cube = box(m, 50, 50, 50)
    r = res(m.job("cfd_external_flow_submit", model=cube, velocity_m_s=10, turbulence="kOmegaSST", timeout=900))
    drag, mast = r["drag_force_n"], box(m, 300, 5, 5, (0, 200, 0))
    f = ok(m.call("fem_solve", bodies=mast, materials=STEEL, char_length=[4], conditions=[
        {"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": drag, "direction": [0, 1, 0]}]))
    sway = f["result"]["max_displacement_mm"]
    return {"trusted": float(r["trust"]["trusted"]), "sway_mm": sway, "sway_over_beam": sway / (drag * 300 ** 3 / (3 * 210000 * 5 ** 4 / 12))}


def magnet(m):
    """NGSolve's pull between two magnets -> CalculiX: how far the leaf that holds one gives way."""
    new(m)
    lo, up = box(m, 10, 10, 10), box(m, 10, 10, 10, (0, 0, 12))
    r = res(m.job("em_magnetostatic_submit", timeout=900, magnets=[{"handle": h, "br_t": 1.2, "direction": "z", "mu_r": 1} for h in (lo, up)]))
    pull, leaf = r["forces"][0]["force_n"][2], box(m, 40, 10, 2, (100, 0, 0))
    f = ok(m.call("fem_solve", bodies=leaf, materials=STEEL, char_length=[2], conditions=[
        {"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": pull, "direction": [0, 0, 1]}]))
    return {"pull_n": pull, "give_mm": f["result"]["max_displacement_mm"]}


def layout(m):
    """The optimiser's own deflection of its layout, against CalculiX on the solid made from it."""
    new(m)
    b = box(m, 60, 10, 30)
    j = ok(m.job("topology_optimize_submit", timeout=400, body=b, fixed_faces=["Face1"], keep_fraction=0.6, cell_mm=2.5,
                 loads=[{"face": "Face2", "force_n": [0, 0, -1000]}], youngs_gpa=210))
    r = ok(j["result"])
    s = ok(m.call("topology_to_solid", job_id=j["job_id"]))
    faces = [json.loads(line) for line in ok(m.call("list_faces", handle=s["handle"]))["text"].splitlines() if line.startswith("{")]
    at = lambda x: [f["index"] for f in faces if abs(f["centroid"][0] - x) < 1e-3 and abs(f["normal"][0]) > 0.99]  # noqa: E731
    f = ok(m.call("fem_solve", bodies=s["handle"], materials=STEEL, char_length=[2.5], conditions=[
        {"kind": "fixed", "faces": at(0)}, {"kind": "force", "faces": at(60), "force": 1000, "direction": [0, 0, -1]}]))
    return {"ccx_over_optimiser": f["result"]["max_displacement_mm"] / (r["deflection_mm"][0] if isinstance(r["deflection_mm"], list) else r["deflection_mm"])}


def sweep(m):
    """One study whose points are answered by OpenFOAM and by Elmer."""
    r = res(m.job("study_submit", timeout=900, variables=[{"name": "d", "values": [8, 10]}], responses=[
        {"name": "dp", "tool": "cfd_internal_flow_submit", "metric": "pressure_drop_pa",
         "conditions": {"diameter_mm": "$d", "length_mm": 200, "velocity_m_s": 0.02}},
        {"name": "hz", "tool": "harmonic_response_submit", "metric": "f1_solved_hz",
         "conditions": {"length_m": 0.2, "height_m": "=d/1000", "youngs_pa": 210e9}}]))
    p = [q["responses"] for q in r["points"]]
    return {"dp_ratio": p[0]["dp"]["value"] / p[1]["dp"]["value"], "hz_ratio": p[0]["hz"]["value"] / p[1]["hz"]["value"], "failed": r["n_failed"]}


def crowd(m):
    """Seven solves at once through one server, then each alone in a new one: the same numbers?"""
    def ask(m):
        new(m)
        plate, bar = box(m, 80, 40, 3), box(m, 100, 10, 10, (0, 100, 0))
        rod = {"box_mm": [200, 10, 10], "com_mm": [100, 0, 0], "joint_axis": [0, 1, 0], "joint_at_mm": [0, 0, 0]}
        return {
            "elmer": ("body_conduction_submit", {"bodies": bar, "materials": {"k": 167, "rho": 2700, "cp": 896}, "conditions": [
                {"faces": [2], "flux_w": 5}, {"faces": [1], "h": 2000, "t_ambient_c": 25}]}, lambda r: r["t_max_c"]),
            "elmer_frf": ("harmonic_response_submit", {"length_m": 0.2, "height_m": 0.01}, lambda r: r["f1_solved_hz"]),
            "ccx": ("molding_warpage_submit", {"body": plate, "dT_through_k": 5, "youngs_mpa": 2300, "poisson": 0.35, "cte_per_k": 9e-5},
                    lambda r: r["gate"]["max_warp_mm"]),
            "openfoam": ("cfd_internal_flow_submit", {"diameter_mm": 8, "length_mm": 200, "velocity_m_s": 0.02}, lambda r: r["pressure_drop_pa"]),
            "mujoco": ("mechanism_simulate_submit", {"duration_s": 2, "links": [{**rod, "name": "p", "mass_g": 500}]},
                       lambda r: r["joints"][0]["peak_reaction_n"]),
            "exudyn": ("mechanism_flex_submit", {"duration_s": 0, "drivers": [{"link": 0, "angle_deg": 0}], "links": [
                {**rod, "name": "b", "density_g_cm3": 7.85, "flexible": {"youngs_mpa": 210000}}]}, lambda r: r["static"][0]["deflection_mm"]),
            "yade": ("dem_flow_submit", {"n_spheres": 900, "radius_m": 0.003, "box_m": [0.05, 0.05, 0.20], "outlet_m": 0.036, "young_pa": 1e6},
                     lambda r: r["mass_flow_kg_s"]),
        }

    def wait(m, job):
        end = time.time() + 600
        while (s := m.call("job_result", job_id=ok(job)["job_id"])).get("status") == "running" and time.time() < end:
            time.sleep(0.2)
        return ok(s)["elapsed_s"], ok(s["result"])

    asked, jobs, began = ask(m), {}, {}
    for k, (tool, args, _) in asked.items():
        jobs[k], began[k] = ok(m.call(tool, **args)), time.time()
    ran = {k: wait(m, j) for k, j in jobs.items()}
    together = {k: asked[k][2](r) for k, (_, r) in ran.items()}
    # the most jobs under way at the moment any one of them started
    crowd = max(sum(began[o] <= t < began[o] + ran[o][0] for o in jobs) for t in began.values())
    other = type(m)()                                       # a new server, so nothing is answered from the first one's cache
    try:
        alone = {k: read(res(other.job(tool, **args))) for k, (tool, args, read) in ask(other).items()}
    finally:
        other.close()
    return {"overlapped": float(crowd >= 3), **{k: together[k] / alone[k] for k in asked}}


F1 = 1.87510407 ** 2 / (2 * math.pi * 0.2 ** 2) * math.sqrt(210e9 * 0.01 ** 2 / 12 / 7850)
PULL = 21.128


def case(id, problem, run, want, reference, needs):
    return {"id": id, "family": "tandem", "problem": problem, "run": run, "want": want, "reference": reference, "needs": needs}


CASES = [
    case("tandem-spin", "Whirling arm: joint forces to stress", spin,
         {"tip_from_mujoco": [1, 0], "hinge_n_mujoco": [714, "1%"], "root_n_ccx": [714, "1%"], "mid_mpa_ccx": [3.1775, "2%"], "root_mpa_exudyn": [3.57, "2%"]},
         "m w^2 r", ["mujoco", "calculix", "exudyn"]),
    case("tandem-heat", "Heated bar: temperature to growth", heat,
         {"hot_elmer": [79.94, 0.3], "cold_elmer": [50, 0.3], "grow_mm_ccx": [0.09433, "1%"]},
         "Fourier and alpha dT L", ["elmer", "calculix"]),
    case("tandem-note", "One bar, one frequency, three solvers", note,
         {k: [F1, "2%"] for k in ("hz_ccx", "hz_elmer", "hz_exudyn")}, "Euler-Bernoulli", ["calculix", "elmer", "exudyn"]),
    case("tandem-wind", "Drag on a cube to the sway of its mast", wind,
         {"trusted": [1, 0], "sway_mm": [0.13, "20%"], "sway_over_beam": [1, "2%"]}, "Hoerner's 1.05, F L^3 / 3 E I", ["openfoam", "calculix"]),
    case("tandem-magnet", "Magnet pull to a leaf's give", magnet,
         {"pull_n": [PULL, "1%"], "give_mm": [PULL * 40 ** 3 / (3 * 210000 * 10 * 8 / 12), "3%"]}, "pole charges, F L^3 / 3 E I", ["ngsolve", "calculix"]),
    case("tandem-layout", "Optimised layout, solved again as a solid", layout, {"ccx_over_optimiser": [1, "25%"]}, "the optimiser's own", ["topology", "calculix"]),
    case("tandem-sweep", "One study over OpenFOAM and Elmer", sweep, {"dp_ratio": [(10 / 8) ** 2, "3%"], "hz_ratio": [0.8, "1%"], "failed": [0, 0]},
         "Hagen-Poiseuille at one speed, f ~ h", ["openfoam", "elmer"]),
    case("tandem-crowd", "Seven solves running at once, against each alone", crowd,
         {"overlapped": [1, 0], **{k: [1, 1e-6] for k in ("elmer", "elmer_frf", "ccx", "openfoam", "mujoco", "exudyn", "yade")}},
         "each solve on its own, in another server: what is checked is that they do not meet, not the physics",
         ["elmer", "calculix", "openfoam", "mujoco", "exudyn", "yade"]),
]
