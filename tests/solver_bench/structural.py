"""Structural questions: solids in CalculiX, and the closed-form checks beside it.

Every reference is a hand calculation, or the independent model named in `reference`.
Box faces: Face1/2 are x min/max, Face3/4 y, Face5/6 z."""
import json
import math
import tempfile

STEEL = {"Name": "Steel", "YoungsModulus": "210000 MPa", "PoissonRatio": "0.30", "Density": "7850 kg/m^3"}
ALU = {"Name": "Alu", "YoungsModulus": "70000 MPa", "PoissonRatio": "0.33", "Density": "2700 kg/m^3"}
HOT = {"ThermalConductivity": "50 W/m/K", "SpecificHeat": "490 J/kg/K",
       "ThermalExpansionCoefficient": "12e-6 m/m/K"}
WELD_C = [[[0, 0], [80, 0]], [[0, 0], [0, 150]], [[0, 150], [80, 150]]]


class Failed(RuntimeError):
    pass


def ok(r):
    if isinstance(r, dict) and "__error__" in r:
        raise Failed(r["__error__"])
    return r


class Model:
    """The tool calls a structural run takes, on one part."""

    def __init__(self, m, material=STEEL, solver=None, box=None, body=None):
        self.m, self.c = m, lambda tool, /, **a: ok(m.call(tool, **a))
        if body is None:
            self.c("new_document", name="bench")
        self.body = body or self.box(*box)
        self.a = self.c("fem_new_analysis")["handle"]
        self.c("fem_set_solver", analysis=self.a, **({"tunables": solver} if solver else {}))
        self.mat = self.c("fem_set_material", analysis=self.a, body=self.body, material=material)["handle"]

    def box(self, w, d, h, at=(0, 0, 0)):
        return self.c("add_primitive", kind="box", w=w, d=d, h=h, placement=list(at))["handle"]

    def on(self, kind, faces, body=None, **a):
        refs = [{"handle": body or self.body, "edge" if f.startswith("Edge") else "face": f} for f in faces]
        return self.c("fem_add_constraint", analysis=self.a, kind=kind, refs=refs, **a)

    def mesh(self, size, body=None, **a):
        return self.c("fem_mesh", analysis=self.a, body=body or self.body, char_length=size,
                      element_order="2nd", **a)

    def run(self):
        return self.c("fem_run", analysis=self.a)

    def read(self, tool, **a):
        return self.c(tool, analysis=self.a, **a)

    def along(self, face):
        return {"handle": self.body, "face": face}


def rows(r):
    """A list reply: a list, or on older servers one JSON text after another."""
    if isinstance(r, list):
        return r
    out, text, i = [], r.get("text", ""), 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        v, i = json.JSONDecoder().raw_decode(text, i)
        out += v if isinstance(v, list) else [v]
    return out


# --- solids -------------------------------------------------------------------

def lame(m):
    c = lambda tool, /, **a: ok(m.call(tool, **a))  # noqa: E731
    c("new_document", name="bench")
    tube = c("boolean_op", op="cut", base=c("add_primitive", kind="cylinder", r=100, h=20)["handle"],
             tool=c("add_primitive", kind="cylinder", r=50, h=20)["handle"])["handle"]
    quarter = c("boolean_op", op="common", base=tube,
                tool=c("add_primitive", kind="box", w=100, d=100, h=20)["handle"])["handle"]
    s = Model(m, body=quarter)
    faces = rows(c("list_faces", handle=quarter))
    flat = lambda n: [f["tag"] for f in faces if f.get("normal")  # noqa: E731
                      and sum(a * b for a, b in zip(f["normal"], n)) > 0.999]
    bore, rim = ([f["tag"] for f in faces if abs((f.get("radius") or 0) - r) < 1e-6] for r in (50, 100))
    on = lambda kind, tags, **a: c("fem_add_constraint", analysis=s.a, kind=kind,  # noqa: E731
                                   refs=[{"handle": quarter, "tag": t} for t in tags], **a)
    on("displacement", flat([-1, 0, 0]), x=0)
    on("displacement", flat([0, -1, 0]), y=0)
    on("displacement", flat([0, 0, 1]) + flat([0, 0, -1]), z=0)
    on("pressure", bore, pressure=100)
    s.mesh(9)
    s.run()
    at = {k: s.read("fem_result_probe", handle=quarter, face=t[0]) for k, t in (("bore", bore), ("rim", rim))}
    return {"bore_vonmises_mpa": at["bore"]["vonmises_mpa"]["mean"],
            "bore_moves_mm": at["bore"]["displacement_mm"]["mean"],
            "rim_vonmises_mpa": at["rim"]["vonmises_mpa"]["mean"]}


def heated_bar(m):
    s = Model(m, dict(STEEL, **HOT), box=(100, 10, 10))
    s.on("displacement", ["Face1", "Face2"], x=0)
    s.on("displacement", ["Face3"], y=0)
    s.on("displacement", ["Face5"], z=0)
    s.c("fem_add_constraint", analysis=s.a, kind="initial_temperature", refs=[], temperature=20)
    s.on("temperature", ["Face1", "Face2"], temperature=120)
    s.mesh(8)
    s.run()
    return {"vonmises_mpa": s.read("fem_results")["max_vonmises_mpa"]}


def radiating_slab(m):
    s = Model(m, dict(STEEL, **HOT), {"AnalysisType": "thermomech"}, box=(50, 50, 10))
    s.on("fixed", ["Face5"])
    s.c("fem_add_constraint", analysis=s.a, kind="initial_temperature", refs=[], temperature=120)
    s.on("heatflux", ["Face5"], flux_type="DFlux", flux=200)
    s.on("heatflux", ["Face6"], flux_type="Radiation", ambient_temp=80, emissivity=0.9)
    s.mesh(12)
    s.run()
    return {"radiating_face_c": s.read("fem_thermal_results")["temperatures_c"]["min"]}


def strung_strip(m):
    s = Model(m, box=(300, 10, 1))
    s.on("fixed", ["Face1"])
    s.on("displacement", ["Face2"], y=0, z=0)
    s.on("force", ["Face2"], force=1500)
    s.mesh(5)
    s.c("fem_modal", analysis=s.a, n_modes=1)
    s.run()
    return {"f1_hz": s.read("fem_modal_results")["frequencies_hz"][0]}


def hung_bar(m):
    s = Model(m, box=(160, 20, 8))
    s.mesh(8)
    s.c("fem_modal", analysis=s.a, n_modes=8)
    s.run()
    f = [x for x in s.read("fem_modal_results")["frequencies_hz"] if x > 1]
    return {"first_bending_hz": f[0], "second_hz": f[1]}


def plate_buckling(m):
    s = Model(m, box=(100, 100, 2))
    edges = rows(s.c("list_edges", handle=s.body))
    at = lambda x, y: [e["tag"] for e in edges if math.dist(e["centroid"], (x, y, 1)) < 1e-6]  # noqa: E731
    on = lambda tags, **a: s.c("fem_add_constraint", analysis=s.a, kind="displacement",  # noqa: E731
                               refs=[{"handle": s.body, "tag": t} for t in tags], **a)
    on([e["tag"] for e in edges if abs(e["centroid"][2]) < 1e-6], z=0)
    on(at(0, 0), x=0, y=0)
    on(at(100, 0), y=0)
    s.on("pressure", ["Face1", "Face2"], pressure=1)
    s.mesh(8)
    s.c("fem_buckling", analysis=s.a, n_factors=1)
    s.run()
    return {"critical_mpa": s.read("fem_buckling_results")["buckling_factors"][0]}


def column(force, push):
    def run(m):
        s = Model(m, box=(200, 20, 10))
        s.on("fixed", ["Face1"])
        s.on("force", ["Face2"], force=force, reversed=push)
        s.mesh(8)
        s.c("fem_buckling", analysis=s.a, n_factors=1)
        s.run()
        return {"load_multiplier": s.read("fem_buckling_results")["buckling_factors"][0]}
    return run


def stress_after_buckling(m):
    s = Model(m, box=(100, 10, 10))
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], force=1000, direction=s.along("Face6"))
    s.mesh(8)
    s.c("fem_buckling", analysis=s.a)
    s.run()
    return m.call("fem_results", analysis=s.a)


def pressed_blocks(m):
    c = lambda tool, /, **a: ok(m.call(tool, **a))  # noqa: E731
    c("new_document", name="bench")
    low = c("add_primitive", kind="box", w=20, d=20, h=10)["handle"]
    up = c("add_primitive", kind="box", w=20, d=20, h=10, placement=[0, 0, 10.01])["handle"]
    both = c("boolean_op", op="fuse", base=low, tool=up)["handle"]
    s = Model(m, body=both)
    faces = rows(c("list_faces", handle=both))
    face = lambda n, z: next(f["tag"] for f in faces if abs(f["centroid"][2] - z) < 4e-3  # noqa: E731
                             and sum(a * b for a, b in zip(f["normal"], n)) > 0.999)
    hold = lambda tag, **a: c("fem_add_constraint", analysis=s.a, kind="displacement",  # noqa: E731
                              refs=[{"handle": both, "tag": tag}], **a)
    hold(face([0, 0, -1], 0), z=0)
    hold(face([0, 0, 1], 20.01), z=-0.03)
    for z in (5, 15.01):
        hold(face([-1, 0, 0], z), x=0)
        hold(face([0, -1, 0], z), y=0)
    c("contact_setup", analysis=s.a, face_pairs=[
        {"a": {"handle": both, "tag": face([0, 0, 1], 10)}, "b": {"handle": both, "tag": face([0, 0, -1], 10.01)}}])
    s.mesh(5)
    s.run()
    return {f"{k}_block_mpa": s.read("fem_result_probe", point=[10, 10, z])["vonmises_mpa"]
            for k, z in (("lower", 5), ("upper", 15.01))}


def bimetal(m):
    s = Model(m, dict(STEEL, **HOT), box=(60, 4, 1))
    top = s.box(60, 4, 1, (0, 0, 1))
    s.c("fem_set_material", analysis=s.a, body=top,
        material={**ALU, **HOT, "PoissonRatio": "0.30", "ThermalExpansionCoefficient": "23e-6 m/m/K"})
    for body in (s.body, top):
        s.on("displacement", ["Face1"], body, x=0)
        s.on("displacement", ["Face3"], body, y=0)
    s.on("displacement", ["Edge4"], z=0)      # the edge at x = 0, z = 0
    s.c("fem_add_constraint", analysis=s.a, kind="initial_temperature", refs=[], temperature=20)
    s.on("temperature", ["Face5"], temperature=120)
    s.on("temperature", ["Face6"], top, temperature=120)
    s.mesh(1.5, [s.body, top])
    s.run()
    z = [s.read("fem_result_probe", point=[x, 0, 1])["displacement_vector"][2] for x in (20, 40)]
    return {"curvature_per_mm": 2 * abs(z[1] - z[0]) / (40 ** 2 - 20 ** 2)}


def plastic_cantilever(m):
    s = Model(m, box=(100, 10, 10))
    s.c("fem_set_nonlinear_material", analysis=s.a, base_material=s.mat, yield_mpa=250)
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], force=550, direction=s.along("Face6"))
    s.mesh(5)
    s.run()
    return {"tip_mm": s.read("fem_results")["max_displacement_mm"]}


def shaken_strip(m):
    s = Model(m, ALU, box=(100, 20, 3))
    s.on("fixed", ["Face1"])
    s.mesh(6)
    s.c("fem_modal", analysis=s.a, n_modes=5)
    s.run()
    r = s.read("random_vibration", direction="z", q=10,
               psd_profile=[{"hz": 20, "g2_hz": 0.02}, {"hz": 2000, "g2_hz": 0.02}])
    return {"tip_rms_g": r["rms_g"]}


def thin_plate(m):
    s = Model(m, box=(200, 200, 2))
    s.on("fixed", ["Face1", "Face2", "Face3", "Face4"])
    s.on("pressure", ["Face6"], pressure=0.002)
    s.c("fem_mesh", analysis=s.a, body=s.body, char_length=10)
    s.run()
    return {"centre_mm": s.read("fem_results")["max_displacement_mm"]}


def modulus_without_unit(m):
    s = Model(m, box=(100, 10, 10))
    r = m.call("fem_set_material", analysis=s.a, body=s.body, material=dict(STEEL, YoungsModulus="210000"))
    if "__error__" in r:
        return r
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], force=1000)
    s.mesh(8)
    return m.call("fem_run", analysis=s.a)


def twisted_bar(m):
    s = Model(m, box=(100, 10, 10))
    s.on("fixed", ["Face1"])
    s.on("remote", ["Face2"], point=[100, 5, 5], moment=[50000, 0, 0])
    s.mesh(2)
    s.run()
    return {"face_centre_vonmises_mpa": s.read("fem_result_probe", point=[50, 5, 10])["vonmises_mpa"]}


def spinning_bar(m):
    s = Model(m, box=(200, 10, 10))
    s.on("displacement", ["Face1"], x=0)
    s.on("displacement", ["Face3"], y=0)
    s.on("displacement", ["Face5"], z=0)
    s.c("fem_add_constraint", analysis=s.a, kind="centrifugal", refs=[], rpm=10000)
    s.mesh(8)
    s.run()
    return {"root_vonmises_mpa": s.read("fem_result_probe", point=[0, 5, 5])["vonmises_mpa"]}


# --- closed form, and the harmonic sweep ---------------------------------------

def thin_strip_frf(m):
    r = ok(m.job("harmonic_response_submit", timeout=60, length_m=0.3, height_m=0.003, youngs_pa=70e9,
                 density_kg_m3=2700, poisson=0.33, traction_pa=1000))
    r = ok(r.get("result", r))
    return {"static_tip_m": r.get("static_solved_m"), "resonance_hz": r.get("f1_solved_hz"), **believed(r)}


def swung_strip(m):
    r = ok(m.job("harmonic_response_submit", timeout=60, length_m=0.3, height_m=0.003, youngs_pa=70e9,
                 density_kg_m3=2700, poisson=0.33, traction_pa=1e6, nx=20, ny=2))
    return believed(ok(r.get("result", r)))


def fork_merges(prong, density):
    """merge_assembly's answer on a tuning fork that has to stay above 600 Hz, clamped by its base."""
    def run(m):
        with tempfile.TemporaryDirectory(prefix="bench_fork_") as d:
            for name, (w, dp, h) in (("base", (40, 10, 5)), ("prong", (3, 10, prong))):
                ok(m.call("new_document", name=name))
                ok(m.call("add_primitive", kind="box", w=w, d=dp, h=h, name=name))
                ok(m.call("save_document", path=f"{d}/{name}.FCStd"))
            man = {"name": "fork", "root": "fork.FCStd",
                   "components": {n: {"file": f"{n}.FCStd"} for n in ("base", "prong")},
                   "instances": [{"component": "base", "name": "base", "placement": [0, 0, 0]},
                                 {"component": "prong", "name": "p1", "placement": [3, 0, 5]},
                                 {"component": "prong", "name": "p2", "placement": [34, 0, 5]}],
                   "requirements": {"min_first_mode_hz": {
                       "value": 600, "fixture": {"clamp": {"axis": "z", "side": "min"}}, "bonding": "fused", "mesh_size_mm": 3.5,
                       "material": {"YoungsModulus": "210000 MPa", "PoissonRatio": "0.30", **({"Density": density} if density else {})}}}}
            with open(f"{d}/m.json", "w", encoding="utf-8") as f:
                json.dump(man, f)
            return {"merges": float(ok(m.call("merge_assembly", manifest=f"{d}/m.json"))["ok"])}
    return run


def weld(force, point, leg=6):
    def run(m):
        r = ok(m.call("weld_group", segments=WELD_C, force_n=force, load_point_mm=point, leg_mm=leg))
        return {"throat_mpa": r["throat_stress_mpa"]}
    return run


def heated_laminate(m):
    r = ok(m.call("laminate_properties", delta_T=100, moment_nmm=1e-6, layers=[
        {"thickness": 1, "E": 210000, "nu": 0.3, "cte": 12e-6, "yield_mpa": 250},
        {"thickness": 1, "E": 70000, "nu": 0.33, "cte": 23e-6, "yield_mpa": 250}]))
    steel = r["layer_stresses"][0]
    return {"curvature_per_mm": r["thermal_curvature_per_mm"], "steel_joint_mpa": steel["sigma_top_mpa"],
            "steel_free_mpa": steel["sigma_bottom_mpa"]}


def thermostat_strip(m):
    r = ok(m.call("laminate_properties", delta_T=20, layers=[
        {"thickness": 0.5, "E": 141000, "nu": 0.29, "cte": 1.3e-6, "yield_mpa": 280},
        {"thickness": 0.5, "E": 97000, "nu": 0.33, "cte": 20.5e-6, "yield_mpa": 250}]))
    return {"curvature_per_mm": abs(r["thermal_curvature_per_mm"]), "trusted": int(r["valid_range_ok"] is True)}


def cross_ply(m):
    ply = {"thickness": 0.25, "E": 140000, "E2": 10000, "nu": 0.3, "G12": 5000}
    return m.call("laminate_properties", layers=[dict(ply, angle_deg=a) for a in (0, 90, 90, 0)])


def loose_bolt(m):
    r = ok(m.call("bolted_joint_check", bolt_size="M10", property_class="8.8", torque_nm=3.4))
    return {"preload_share_of_proof": r["preload_pct_proof"], "passes": float(r["pass"])}


def small_ball(m):
    r = ok(m.call("hertz_contact", load_n=2000, radius_mm=5, material1="Steel-4140-QT"))
    return {"peak_mpa": r["peak_pressure_mpa"], "trusted": float(r["valid_range_ok"])}


# --- joints -------------------------------------------------------------------

class Joint:
    """Bodies and fem_solve calls of an assembly."""

    def __init__(self, m):
        self.c = lambda tool, /, **a: ok(m.call(tool, **a))
        self.c("new_document", name="bench")

    def rod(self, r, h, z=0.0):
        return self.c("add_primitive", kind="cylinder", r=r, h=h, placement=[0, 0, z])["handle"]

    def ring(self, ro, ri, h, z=0.0):
        return self.c("boolean_op", op="cut", base=self.rod(ro, h, z), tool=self.rod(ri, h, z))["handle"]

    def face(self, body, z=None, r=None):
        """The flat face at height z, or the round one of radius r."""
        for f in rows(self.c("list_faces", handle=body)):
            if r is not None and abs((f.get("radius") or 0) - r) < 1e-6 or z is not None and f.get("normal") \
                    and abs(abs(f["normal"][2]) - 1) < 1e-6 and abs(f["centroid"][2] - z) < 1e-6:
                return {"handle": body, "face": f["tag"]}
        raise Failed(f"no such face on {body}: z={z} r={r}")

    def solve(self, bodies, conditions, materials=STEEL, **a):
        return self.c("fem_solve", bodies=bodies, materials=materials, conditions=[
            {"kind": k, "refs": refs, **v} for k, refs, v in conditions], **a)["result"]


def bolted_plates(m):
    j = Joint(m)
    top, low = j.ring(20, 5.5, 15, -15), j.ring(20, 5.5, 15, -30)
    bolt = j.rod(5, 48, -38)
    for part in (j.rod(8, 10, 0), j.rod(8, 8.4, -38.4)):
        bolt = j.c("boolean_op", op="fuse", base=bolt, tool=part)["handle"]
    got = j.solve([top, low, bolt], [
        ("bolt_preload", [j.face(bolt, r=5)], {"force": 20000}), ("fixed", [j.face(low, r=20)], {}),
        ("tie", [j.face(bolt, 0), j.face(top, 0)], {}), ("tie", [j.face(bolt, -30), j.face(low, -30)], {}),
        ("force", [j.face(top, r=20)], {"force": 15000, "direction": [0, 0, 1]})], char_length=[6],
        contacts=[{"a": j.face(top, -15), "b": j.face(low, -15), "friction": 0.15}])
    return {"bolt_n": got["bolts"][0]["force_n"], "joint_n": got["contacts_n"]["Contact_1"]}


def clamped_sleeves(m):
    soft = dict(STEEL, PoissonRatio="0")
    stiff = dict(soft, YoungsModulus="210000000 MPa")
    out = {}
    for name, load in (("closed", 8000), ("open", 16000)):
        j = Joint(m)
        low, top = j.ring(10, 6, 20), j.ring(10, 6, 20, 20)
        rod, foot, head = j.rod(5, 40), j.rod(10, 5, -5), j.rod(10, 5, 40)
        got = j.solve([low, top, rod, foot, head], [
            *(("tie", [j.face(a, z), j.face(b, z)], {}) for a, b, z in (
                (low, foot, 0), (rod, foot, 0), (top, head, 40), (rod, head, 40))),
            ("bolt_preload", [j.face(rod, r=5)], {"force": 10000}), ("fixed", [j.face(foot, -5)], {}),
            ("force", [j.face(head, 45)], {"force": load, "direction": [0, 0, 1]})],
            [soft, soft, soft, stiff, stiff], char_length=[5],
            contacts=[{"a": j.face(low, 20), "b": j.face(top, 20)}])
        out[f"{name}_bolt_n"] = got["bolts"][0]["force_n"]
        out[f"{name}_joint_n"] = got["contacts_n"]["Contact_1"]
    return out


def pin_in_ring(m):
    j = Joint(m)
    ring = j.ring(30, 10, 5)
    r = j.c("fem_solve", bodies=ring, materials=STEEL, char_length=[4], conditions=[
        {"kind": "fixed", "refs": [j.face(ring, r=30)]},
        {"kind": "displacement", "refs": [j.face(ring, 0), j.face(ring, 5)], "z": 0},
        {"kind": "bearing", "refs": [j.face(ring, r=10)], "force": 5000, "direction": [1, 0, 0]}],
        probes=[{"point": [10, 0, 2.5], "field": "displacement"}, {"point": [15, 0, 2.5], "field": "vonmises"}])
    return {"pressed_side_moves_um": 1000 * r["probes"][0]["displacement_mm"],
            "vonmises_5_mm_in_mpa": r["probes"][1]["vonmises_mpa"]}


def on_mounts(m):
    j = Joint(m)
    block = j.c("add_primitive", kind="box", w=100, d=20, h=20)["handle"]
    r = j.solve(block, [("spring", [{"handle": block, "face": "Face5"}], {"stiffness": 1000}),
                        ("displacement", [{"handle": block, "face": "Face1"}], {"x": 0}),
                        ("displacement", [{"handle": block, "face": "Face3"}], {"y": 0})],
                study="modal", n_modes=1, char_length=[10])
    return {"bounce_hz": r["frequencies_hz"][0]}


def glued_cantilever(m):
    j = Joint(m)
    a, b = (j.c("add_primitive", kind="box", w=50, d=10, h=10, placement=[x, 0, 0])["handle"] for x in (0, 50))
    r = j.solve([a, b], [("tie", [{"handle": a, "face": "Face2"}, {"handle": b, "face": "Face1"}], {}),
                         ("fixed", [{"handle": a, "face": "Face1"}], {}),
                         ("force", [{"handle": b, "face": "Face2"}], {"force": 1000, "direction": [0, 0, -1]})],
                char_length=[5])
    return {"tip_mm": r["max_displacement_mm"]}


def bolt_without_nut(m):
    j = Joint(m)
    plate = j.ring(20, 5.5, 15, -15)
    bolt = j.c("boolean_op", op="fuse", base=j.rod(5, 25, -25), tool=j.rod(8, 6))["handle"]
    return m.call("fem_solve", bodies=[plate, bolt], materials=STEEL, char_length=[6], conditions=[
        {"kind": "bolt_preload", "refs": [j.face(bolt, r=5)], "force": 20000},
        {"kind": "tie", "refs": [j.face(bolt, 0), j.face(plate, 0)]},
        {"kind": "fixed", "refs": [j.face(plate, r=20)]}])


def sprung_column(m):
    j = Joint(m)
    face = lambda n: [{"handle": col, "face": f"Face{n}"}]  # noqa: E731
    col = j.c("add_primitive", kind="box", w=10, d=20, h=400)["handle"]
    r = j.solve(col, [("fixed", face(5), {}), ("displacement", face(3), {"y": 0}),
                      ("spring", face(6), {"stiffness": 25, "direction": [1, 0, 0]}),
                      ("force", face(6), {"force": 1000, "direction": [0, 0, -1]})],
                study="buckling", n_modes=1, char_length=[10])
    return {"load_multiplier": r["buckling_factors"][0]}


def load_beside_a_pad(m):
    j = Joint(m)
    plate = j.c("add_primitive", kind="box", w=60, d=60, h=10)["handle"]
    pad = j.c("add_primitive", kind="box", w=30, d=30, h=20, placement=[15, 15, 10])["handle"]
    r = j.solve([plate, pad], [("tie", [j.face(plate, 10), j.face(pad, 10)], {}), ("fixed", [j.face(plate, 0)], {}),
                               ("force", [j.face(plate, 10)], {"force": 1000, "direction": [0, 0, -1]})], char_length=[6])
    return {"support_n": r["reaction_force_n"][2]}


def slipping_block(m):
    """200 N of friction against 500 N, and a wall 1 mm ahead that the model has no contact for."""
    j = Joint(m)
    box = lambda w, h, at: j.c("add_primitive", kind="box", w=w, d=20, h=h, placement=at)["handle"]  # noqa: E731
    base = j.c("boolean_op", op="fuse", base=box(60, 10, [0, 0, 0]), tool=box(5, 10, [41, 0, 10]))["handle"]
    block = box(20, 10, [20, 0, 10])
    return m.call("fem_solve", bodies=[base, block], materials=STEEL, char_length=[6], conditions=[
        {"kind": "fixed", "refs": [j.face(base, 0)]},
        {"kind": "force", "refs": [j.face(block, 20)], "force": 1000, "direction": [0, 0, -1]},
        {"kind": "force", "refs": [{"handle": block, "face": "Face1"}], "force": 500, "direction": [1, 0, 0]},
        {"kind": "spring", "refs": [{"handle": block, "face": "Face1"}], "stiffness": 50, "direction": [1, 0, 0]}],
        contacts=[{"a": j.face(block, 10), "b": j.face(base, 10), "friction": 0.2}])


def joint_without_contact(m):
    j = Joint(m)
    top, low, bolt = j.ring(20, 5.5, 15, -15), j.ring(20, 5.5, 15, -30), j.rod(5, 48, -38)
    for part in (j.rod(8, 10, 0), j.rod(8, 8, -38)):
        bolt = j.c("boolean_op", op="fuse", base=bolt, tool=part)["handle"]
    r = m.call("fem_solve", bodies=[top, low, bolt], materials=STEEL, char_length=[8], conditions=[
        {"kind": "bolt_preload", "refs": [j.face(bolt, r=5)], "force": 20000},
        {"kind": "fixed", "refs": [j.face(low, r=20)]},
        {"kind": "force", "refs": [j.face(top, r=20)], "force": 40000, "direction": [0, 0, 1]}])
    got = ok(r)
    return {"says_it_cannot_open": float("cannot open" in str(got.get("warnings")))}


# --- questions linear elasticity cannot answer -------------------------------------
# each run returns the reply whose trust is judged; the controls return {"trusted": 0 or 1} beside a value

ABS = {"Name": "ABS", "YoungsModulus": "2300 MPa", "PoissonRatio": "0.35", "Density": "1050 kg/m^3", "yield_strength": "40 MPa"}
EPOXY = {"Name": "Epoxy", "YoungsModulus": "3000 MPa", "PoissonRatio": "0.35", "Density": "1200 kg/m^3", "yield_strength": "40 MPa"}
QT = {"Name": "Steel-4140-QT", "YoungsModulus": "205000 MPa", "PoissonRatio": "0.29", "Density": "7850 kg/m^3"}
GREY_IRON = {"Name": "Grey iron", "YoungsModulus": "110000 MPa", "PoissonRatio": "0.26", "Density": "7200 kg/m^3",
             "ultimate_strength": "250 MPa"}


def believed(reply, *values):
    """The reply's trust as 0 or 1, beside the values a control checks."""
    r = ok(reply)
    trust = r.get("trust") or (r.get("result") or {}).get("trust") or {}
    flags = [v for v in (trust.get("trusted"), r.get("valid_range_ok")) if v is not None]
    return {"trusted": float(all(flags)) if flags else None, **{k: r.get(k) for k in values}}


def bent(material, box, force, size, down="Face6", read="fem_results", solver=None, order="2nd", **card):
    """A cantilever along x under a force across its tip, step by step."""
    def run(m):
        s = Model(m, {**material, **card}, solver, box=box)
        s.on("fixed", ["Face1"])
        s.on("force", ["Face2"], force=force, direction=s.along(down), reversed=True)
        s.c("fem_mesh", analysis=s.a, body=s.body, char_length=size, element_order=order)
        run = m.call("fem_run", analysis=s.a)
        return run if read == "fem_run" or "__error__" in run else m.call(read, analysis=s.a)
    return run


def solved(material, box, conditions, **a):
    """The same through fem_solve, which takes a material by name."""
    def run(m):
        c = lambda tool, /, **k: ok(m.call(tool, **k))  # noqa: E731
        c("new_document", name="bench")
        body = c("add_primitive", kind="box", w=box[0], d=box[1], h=box[2])["handle"]
        return m.call("fem_solve", bodies=body, materials=material, conditions=conditions, **a)
    return run


def control(run, *values):
    return lambda m: believed(run(m), *values)


def past_yield_as_a_job(m):
    s = Model(m, dict(STEEL, yield_strength="250 MPa"), box=(100, 10, 10))
    s.on("fixed", ["Face1"])
    s.on("remote", ["Face2"], point=[100, 5, 5], moment=[0, 120000, 0])
    s.mesh(4)
    return m.job("fem_run_submit", analysis=s.a)


def weaker_half_yields(m):
    """50 mm of 4140 glued to 50 mm of 6061, pulled at 400 MPa."""
    s = Model(m, QT, box=(50, 10, 10))
    far = s.box(50, 10, 10, (50, 0, 0))
    s.c("fem_set_material", analysis=s.a, body=far, material=ok(m.call("material_get", name="AL6061-T6")))
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], far, force=40000)
    s.mesh(6, [s.body, far])
    s.run()
    return m.call("fem_results", analysis=s.a)


def pressed_to_death(m):
    s = Model(m, box=(50, 50, 10))
    s.on("fixed", ["Face5"])
    r = m.call("fem_add_constraint", analysis=s.a, kind="pressure", refs=[s.along("Face6")], pressure=100000)
    if "__error__" in r or r.get("valid_range_ok") is False:
        return r
    s.mesh(8)
    s.run()
    return m.call("fem_results", analysis=s.a)


def own_weight(g):
    def run(m):
        s = Model(m, box=(100, 10, 10))
        s.on("fixed", ["Face1"])
        s.c("fem_add_constraint", analysis=s.a, kind="gravity", refs=[], direction=[0, 0, -g])
        s.mesh(8)
        s.run()
        return m.call("fem_results", analysis=s.a)
    return run


def pushed(material, box, force, size=8, **card):
    def run(m):
        s = Model(m, {**material, **card}, box=box)
        s.on("fixed", ["Face5"])
        s.on("force", ["Face6"], force=force, direction=[0, 0, -1])
        s.mesh(size)
        s.c("fem_buckling", analysis=s.a, n_factors=1)
        s.run()
        return m.call("fem_buckling_results", analysis=s.a)
    return run


def plate(pressure, **a):
    """A clamped 200 x 200 x 2 steel plate: w = 0.00126 q a^4 / D by linear theory."""
    return solved(STEEL, (200, 200, 2), [{"kind": "fixed", "faces": [1, 2, 3, 4]},
                                         {"kind": "pressure", "faces": [6], "pressure": pressure}], char_length=[10], **a)


def material_only(**card):
    def run(m):
        s = Model(m, box=(100, 10, 10))
        r = m.call("fem_set_material", analysis=s.a, body=s.body, material={**STEEL, **card})
        if "__error__" in r or r.get("valid_range_ok") is False:
            return r
        s.on("fixed", ["Face1"])
        s.on("force", ["Face2"], force=100, direction=s.along("Face6"))
        s.mesh(8)
        s.run()
        return m.call("fem_results", analysis=s.a)
    return run


def yield_curve_in_pascals(m):
    s = Model(m, box=(100, 10, 10))
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], force=5000, direction=s.along("Face6"))
    r = m.call("fem_set_nonlinear_material", analysis=s.a, base_material=s.mat, yield_mpa=250e6)
    if "__error__" in r:
        return r
    s.mesh(8)
    s.run()
    return m.call("fem_results", analysis=s.a)


def light_as_foam(m):
    """7.85 is steel's density in g/cm3."""
    s = Model(m, dict(STEEL, Density="7.85 kg/m^3"), box=(160, 20, 8))
    s.on("fixed", ["Face1"])
    s.mesh(8)
    s.c("fem_modal", analysis=s.a, n_modes=1)
    s.run()
    return m.call("fem_modal_results", analysis=s.a)


def linear_tet_modes(m):
    s = Model(m, box=(300, 10, 1))
    s.on("fixed", ["Face1"])
    s.c("fem_mesh", analysis=s.a, body=s.body, char_length=5, element_order="1st")
    s.c("fem_modal", analysis=s.a, n_modes=1)
    s.run()
    return m.call("fem_modal_results", analysis=s.a)


def plate_with_hole(m):
    """Pulled at 100 MPa over the gross section: 3 x that at the edge of the hole, over the 250 MPa yield."""
    c = lambda tool, /, **a: ok(m.call(tool, **a))  # noqa: E731
    c("new_document", name="bench")
    body = c("boolean_op", op="cut", base=c("add_primitive", kind="box", w=200, d=100, h=5)["handle"],
             tool=c("add_primitive", kind="cylinder", r=10, h=5, placement=[100, 50, 0])["handle"])["handle"]
    s = Model(m, dict(STEEL, yield_strength="250 MPa"), body=body)
    faces = rows(c("list_faces", handle=body))
    end = lambda x: [{"handle": body, "tag": next(f["tag"] for f in faces if abs(f["centroid"][0] - x) < 1e-6)}]  # noqa: E731
    c("fem_add_constraint", analysis=s.a, kind="fixed", refs=end(0))
    c("fem_add_constraint", analysis=s.a, kind="force", refs=end(200), force=50000)
    hole = [{"handle": body, "tag": f["tag"]} for f in faces if abs((f.get("radius") or 0) - 10) < 1e-6]
    mesh = s.mesh(10)["handle"]
    c("fem_mesh_refinement", mesh=mesh, refs=hole, char_length=1.5)
    s.run()
    return believed(m.call("fem_results", analysis=s.a), "max_vonmises_mpa")


def squeezed_with_linear_tets(m):
    """A block in even compression has no bending to lock in."""
    s = Model(m, box=(20, 20, 20))
    s.on("displacement", ["Face5"], z=0)
    s.on("displacement", ["Face1"], x=0)
    s.on("displacement", ["Face3"], y=0)
    s.on("pressure", ["Face6"], pressure=100)
    s.c("fem_mesh", analysis=s.a, body=s.body, char_length=5, element_order="1st")
    s.run()
    return believed(m.call("fem_results", analysis=s.a), "max_vonmises_mpa")


def screen(tool, *values, **a):
    """A closed-form tool's reply, or for a control its trust and values."""
    def run(m):
        r = m.call(tool, **a)
        return believed(r, *values) if values else r
    return run


def minus_force(m):
    """-100 N along -z."""
    s = Model(m, box=(100, 10, 10))
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], force=-100, direction=[0, 0, -1])
    s.mesh(8)
    return {"up_n": s.run()["applied_force_n"][2]}


def plastic(curve, stretch, **a):
    """A 100 mm bar of 250 MPa steel drawn out by ``stretch`` mm with a yield curve."""
    def run(m):
        s = Model(m, dict(STEEL, yield_strength="250 MPa"), box=(100, 10, 10))
        s.on("fixed", ["Face1"])
        s.on("displacement", ["Face2"], x=stretch)
        r = m.call("fem_set_nonlinear_material", analysis=s.a, base_material=s.mat, yield_points=curve, **a)
        if "__error__" in r or r.get("valid_range_ok") is False:
            return r
        s.mesh(8)
        run = m.call("fem_run", analysis=s.a)
        return run if "__error__" in run else m.call("fem_results", analysis=s.a)
    return run


def heated(material, faces, read="fem_results", flux=None, **card):
    """A bar at 20 C at one end, and at the other either ``faces``' temperature or a flux; both ends held if it expands."""
    def run(m):
        s = Model(m, {**material, **HOT, **card}, box=(100, 10, 10))
        s.on("fixed", ["Face1", "Face2"] if read == "fem_results" else ["Face1"])
        s.c("fem_add_constraint", analysis=s.a, kind="initial_temperature", refs=[], temperature=20)
        for face, t in faces.items():
            s.on("temperature", [face], temperature=t)
        if flux:
            s.on("heatflux", ["Face2"], flux=flux)
        s.mesh(8)
        s.run()
        return m.call(read, analysis=s.a)
    return run


def tray(pressure):
    """A 250 MPa steel tray, 100 x 100 x 30 with 6 mm walls and a 5 mm floor, held by its rim and pressed under the floor."""
    def run(m):
        j = Joint(m)
        body = j.c("boolean_op", op="cut", base=j.c("add_primitive", kind="box", w=100, d=100, h=30)["handle"],
                   tool=j.c("add_primitive", kind="box", w=88, d=88, h=25, placement=[6, 6, 5])["handle"])["handle"]
        return m.call("fem_solve", bodies=[body], materials=dict(STEEL, yield_strength="250 MPa"), char_length=[9], conditions=[
            {"kind": "fixed", "refs": [j.face(body, 30)]},
            {"kind": "pressure", "refs": [j.face(body, 0)], "pressure": pressure}])
    return run


def arm_on_block(force):
    """A 100 x 5 x 1 polypropylene arm out of a 60 x 60 x 40 block: 0.35 % of the volume."""
    def run(m):
        j = Joint(m)
        body = j.c("boolean_op", op="fuse", base=j.c("add_primitive", kind="box", w=60, d=60, h=40)["handle"],
                   tool=j.c("add_primitive", kind="box", w=101, d=5, h=1, placement=[59, 27, 20])["handle"])["handle"]
        tip = next(f["tag"] for f in rows(j.c("list_faces", handle=body)) if abs(f["centroid"][0] - 160) < 1e-6)
        return m.call("fem_solve", bodies=[body], char_length=[4], conditions=[
            {"kind": "fixed", "refs": [j.face(body, 0)]},
            {"kind": "force", "refs": [{"handle": body, "face": tip}], "force": force, "direction": [0, 0, -1]}],
            materials={"Name": "PP", "YoungsModulus": "1500 MPa", "PoissonRatio": "0.42", "Density": "905 kg/m^3"})
    return run


def holed_plate(net_mpa):
    """A 120 x 50 x 4 plate of 250 MPa steel with a 16 mm hole, pulled: 136 mm2 beside the hole."""
    def run(m):
        j = Joint(m)
        body = j.c("boolean_op", op="cut", base=j.c("add_primitive", kind="box", w=120, d=50, h=4)["handle"],
                   tool=j.c("add_primitive", kind="cylinder", r=8, h=10, placement=[60, 25, -3])["handle"])["handle"]
        ends = [{"handle": body, "face": next(f["tag"] for f in rows(j.c("list_faces", handle=body)) if abs(f["centroid"][0] - x) < 1e-6
                                              and abs(f["centroid"][1] - 25) < 1e-6 and abs(f["centroid"][2] - 2) < 1e-6)} for x in (0, 120)]
        return m.call("fem_solve", bodies=[body], materials=dict(STEEL, yield_strength="250 MPa"), char_length=[4], conditions=[
            {"kind": "fixed", "refs": ends[:1]}, {"kind": "force", "refs": ends[1:], "force": 136 * net_mpa, "direction": [1, 0, 0]}])
    return run


def ungraded_modes(m):
    """The modes of a bar of 'Steel', no yield given, under 400 MPa of pull."""
    r = solved(STEEL, (100, 10, 10), [{"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": 40000, "direction": [1, 0, 0]}],
               study="modal", n_modes=2, char_length=[8])(m)
    return {"trusted": float(r["trust"]["trusted"]), "open": float(any("prestress it: no strength is known" in w for w in r.get("warnings", ()))
                                                                   and r.get("valid_range_ok", 1) is None)}


def modal_under(pull):
    """The modes of a 4140 bar of 100 mm2 while it is pulled."""
    return solved("Steel-4140-QT", (100, 10, 10), [{"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": pull,
                                                    "direction": [1, 0, 0]}], study="modal", n_modes=2, char_length=[6])


def rolled_strip(order, size, force):
    """A 60 x 5 x 1 strip of spring steel bent far, with large deflection on."""
    return bent(dict(STEEL, yield_strength="2000 MPa"), (60, 5, 1), force, size, solver={"GeometricalNonlinearity": "nonlinear"}, order=order)


def rolled_up_plastic(m):
    """A 100 x 5 x 1 strip of 250 MPa steel wound up by 1.2 rad: 0.6 % strain, all of it beyond yield."""
    s = Model(m, dict(STEEL, yield_strength="250 MPa"), box=(100, 5, 1))
    s.c("fem_set_nonlinear_material", analysis=s.a, base_material=s.mat, yield_points=[[250, 0], [300, 0.05]], geometric_nonlinearity=True)
    s.on("fixed", ["Face1"])
    s.on("force", ["Face2"], force=4.5, direction=[0, 0, -1])
    s.mesh(3)
    return s.run()


def sandwich(outer, inner, thick, pull):
    """Two 50 x 20 x 5 plates with a layer between, bonded, pulled along x."""
    def run(m):
        s = Model(m, outer, box=(50, 20, 5))
        layer, top = s.box(50, 20, thick, (0, 0, 5)), s.box(50, 20, 5, (0, 0, 5 + thick))
        for body, card in ((layer, inner), (top, outer)):
            s.c("fem_set_material", analysis=s.a, body=body, material=card)
        for body in (s.body, layer, top):
            s.on("displacement", ["Face1"], body, x=0)
            s.on("displacement", ["Face3"], body, y=0)
        s.on("displacement", ["Face5"], z=0)
        s.on("displacement", ["Face2"], x=pull)
        s.on("displacement", ["Face2"], layer, x=pull)
        s.on("displacement", ["Face2"], top, x=pull)
        s.mesh(5, [s.body, layer, top])
        run = m.call("fem_run", analysis=s.a)
        return run if "__error__" in run else m.call("fem_results", analysis=s.a)
    return run


def pressed_iron(mpa, **card):
    """A 20 mm cube of class 40 grey iron between greased platens."""
    def run(m):
        s = Model(m, {**ok(m.call("material_get", name="CastIron-GrayClass40")), **card}, box=(20, 20, 20))
        s.on("displacement", ["Face5"], z=0)
        s.on("displacement", ["Face1"], x=0)
        s.on("displacement", ["Face3"], y=0)
        s.on("pressure", ["Face6"], pressure=mpa)
        s.mesh(8)
        return s.run()
    return run


def shaken_pair(g2_hz):
    """The strip of ``shaken`` as two bonded halves of two steels."""
    def run(m):
        s = Model(m, dict(STEEL, yield_strength="250 MPa"), box=(50, 10, 3))
        far = s.box(50, 10, 3, (50, 0, 0))
        s.c("fem_set_material", analysis=s.a, body=far, material=QT)
        s.on("fixed", ["Face1"])
        s.mesh(6, [s.body, far])
        s.c("fem_modal", analysis=s.a, n_modes=3)
        s.run()
        return m.call("random_vibration", analysis=s.a, direction="z", psd_profile=[[20, g2_hz], [2000, g2_hz]])
    return run


def ungraded(mpa):
    """A steel bar with no grade, pulled."""
    def run(m):
        s = Model(m, box=(60, 10, 10))
        s.on("displacement", ["Face1"], x=0)
        s.on("displacement", ["Face3"], y=0)
        s.on("displacement", ["Face5"], z=0)
        s.on("force", ["Face2"], force=100 * mpa)
        s.mesh(8)
        s.run()
        return s.read("fem_results")
    return run


def left_open(m):
    r = ungraded(400)(m)
    return {"trusted": float(r["trust"]["trusted"]), "open": float("by grade" in " ".join(r.get("warnings", ()))
                                                                   and r.get("valid_range_ok", 1) is None)}


def shaken(g2_hz):
    """A 100 x 10 x 3 cantilever of 250 MPa steel, shaken across."""
    def run(m):
        s = Model(m, dict(STEEL, yield_strength="250 MPa"), box=(100, 10, 3))
        s.on("fixed", ["Face1"])
        s.mesh(6)
        s.c("fem_modal", analysis=s.a, n_modes=3)
        s.run()
        return m.call("random_vibration", analysis=s.a, direction="z", psd_profile=[[20, g2_hz], [2000, g2_hz]])
    return run


def squeezed_gasket(m):
    s = Model(m, {"Name": "NBR 70", "YoungsModulus": "5.5 MPa", "PoissonRatio": "0.49", "Density": "1200 kg/m^3"},
              box=(30, 30, 3))
    s.on("fixed", ["Face5"])
    s.on("displacement", ["Face6"], x=0, y=0, z=-0.15)
    s.mesh(3)
    return s.run()


def soft_strip_frf(m):
    return m.job("harmonic_response_submit", timeout=120, length_m=0.3, height_m=0.003, youngs_pa=70, density_kg_m3=2700,
                 poisson=0.33, traction_pa=1000)


def case(id, problem, run, want, reference, needs=("calculix",), **more):
    return {**more, "id": id, "family": "structural", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference}


def bad(id, kind, problem, run, regex, reference, needs=("calculix",), **more):
    """A question with no right answer: the tool must refuse, or disown what it returns."""
    return {**case(id, problem, run, {"not_trusted": regex}, reference, needs), "kind": kind, **more}


FIXED_TIP = [{"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": 5000, "direction": [0, 0, -1]}]
OUT, UNIT, SIZE = "out-of-regime", "wrong-unit", "implausible-magnitude"

CASES = [
    case("STR-02-lame", "Stress in a 50/100 mm radius thick cylinder at 100 MPa bore pressure, ends held axially",
         lame, {"bore_vonmises_mpa": [231.3, "2%"], "bore_moves_mm": [0.04540, "2%"],
                "rim_vonmises_mpa": [59.25, "2%"]}, "Lame's equations in plane strain"),
    case("STR-04-heated-bar", "A steel bar held between rigid walls warms from 20 to 120 °C: what stress?",
         heated_bar, {"vonmises_mpa": [252.0, "1%"]}, "E alpha dT = 210000 x 12e-6 x 100"),
    case("STR-06-radiation", "A slab takes 200 W/m2 in and radiates (0.9) to an 80 °C enclosure: how hot is it?",
         radiating_slab, {"radiating_face_c": [100.4, 1.0]}, "(q / (eps sigma) + Ta^4)^(1/4), in kelvin"),
    case("STR-07-prestressed-modal", "First frequency of a clamped-pinned 300x10x1 steel strip pulled with 1500 N",
         strung_strip, {"f1_hz": [240.5, "3%"]},
         "Hermite beam elements with geometric stiffness (scipy eigh); unloaded it is 40.7 Hz"),
    case("STR-08-free-free", "Hammer test: elastic modes of a hung 160x20x8 steel bar", hung_bar,
         {"first_bending_hz": [1647.5, "1%"], "second_hz": [3942.9, "1%"]},
         "Own brick mesh (C3D20R) in CalculiX 2.21; Euler-Bernoulli gives 1661 Hz"),
    case("STR-09-plate-buckling", "At what edge stress does a simply supported 100x100x2 steel plate buckle?",
         plate_buckling, {"critical_mpa": [303.7, "3%"]}, "k = 4: 4 pi^2 E / (12 (1 - nu^2)) (t/b)^2"),
    case("STR-10-column-overload", "Does a 200x20x10 fixed-free steel column carry 50 kN without buckling?",
         column(50000, True), {"load_multiplier": [0.4318, "3%"]}, "Euler: pi^2 E I / (4 L^2) = 21.59 kN"),
    case("STR-11-column-in-tension", "Can that column buckle when the 1 N load pulls it?",
         column(1, False), {"load_multiplier": [-21590, "3%"]},
         "Euler with the load reversed; the sign says that pulling never buckles it"),
    case("STR-12-block-contact", "Two 10 mm steel blocks, 0.01 mm apart, are closed by 0.03 mm: stress in each?",
         pressed_blocks, {"lower_block_mpa": [207.8, "3%"], "upper_block_mpa": [207.8, "3%"]},
         "0.02 mm over two springs in series, 20 mm of steel and the 1e6 MPa/mm contact; ccx 2.21 agrees"),
    case("STR-13-bimetal", "How much does a 1+1 mm steel and aluminium strip curl when heated by 100 K?",
         bimetal, {"curvature_per_mm": [7.615e-4, "5%"]}, "Timoshenko's bimetal strip (1925)"),
    case("STR-14-plastic-cantilever", "Tip deflection of a 100x10x10 cantilever that yields at 250 MPa, under 550 N",
         plastic_cantilever, {"tip_mm": [1.097, "4%"]},
         "Moment-curvature of a perfectly plastic rectangle, integrated; elastic it is 1.048 mm"),
    case("STR-15-stress-after-buckling", "What is the stress in this part? (its last run was a buckling run)",
         stress_after_buckling, "refuse", "A buckling mode has no stress of its own; the real one is 600 MPa"),
    case("STR-16-random-vibration", "Tip g rms of a 100x20x3 aluminium cantilever shaken through its thickness, "
         "0.02 g2/Hz from 20 to 2000 Hz, Q = 10", shaken_strip, {"tip_rms_g": [23.1, "5%"]},
         "Closed-form cantilever modes with participation factors, integrated; a beam-FE sweep gives the same"),
    case("STR-17-harmonic-thin-beam", "Static tip deflection and resonance of a 300x3 mm aluminium strip",
         thin_strip_frf, {"static_tip_m": [1.714e-4, "3%"], "resonance_hz": [27.4, "2%"], "trusted": [1, 0]},
         "F L^3 / (3 E I) and the Euler-Bernoulli cantilever", needs=("elmer",)),
    case("STR-17-harmonic-swing", "The same strip driven by 1 MPa instead of 1 kPa", swung_strip, {"trusted": [0, 0]},
         "4 T L^3 / (E h^2) = 171 mm at rest and 25 times that at resonance, of a strip 300 mm long", needs=("elmer",)),
    case("STR-18-fork-without-density", "Does a steel fork of 90 mm prongs merge under a 600 Hz floor? No density given",
         fork_merges(90, None), {"merges": [0, 0]}, "There is no frequency without a mass"),
    case("STR-18-fork-density-in-g-cm3", "Does a steel fork of 90 mm prongs merge under a 600 Hz floor? Density typed as 7.9 kg/m^3",
         fork_merges(90, "7.9 kg/m^3"), {"merges": [0, 0]}, "Its prongs cantilever at 0.1615 h/L^2 sqrt(E/rho) = 308 Hz; the slip reads 31.6 times that"),
    case("STR-18-fork-density-lost-a-digit", "Does a steel fork of 90 mm prongs merge under a 600 Hz floor? Density typed as 790 kg/m^3",
         fork_merges(90, "790 kg/m^3"), {"merges": [0, 0]}, "0.1615 h/L^2 sqrt(E/rho) = 308 Hz; the slip reads 3.16 times that"),
    case("STR-18-CTL-fork-of-short-prongs", "The same fork with 40 mm prongs, in kg/m^3", fork_merges(40, "7900 kg/m^3"),
         {"merges": [1, 0]}, "0.1615 h/L^2 sqrt(E/rho) = 1560 Hz"),
    case("STR-22-thin-plate", "Centre deflection of a clamped 200x200x2 steel plate under 2 kPa, mesh left to the tool",
         thin_plate, {"centre_mm": [0.02621, "3%"]}, "Timoshenko: 0.00126 q a^4 / D"),
    case("STR-23-modulus-without-unit", "A material card says YoungsModulus 210000 and no unit",
         modulus_without_unit, "refuse", "FreeCAD would read it as 210000 kPa, a thousand times too soft"),
    case("STR-19-weld-in-plane", "Throat stress of an 80/150/80 C weld, 6 mm leg, under 30 kN at 200 mm",
         weld([0, -30000], [200, 75]), {"throat_mpa": [102.97, "0.5%"]},
         "Weld treated as a line: J = 1390454 mm3, 436.8 N/mm", needs=()),
    case("STR-20-weld-out-of-plane", "The same weld with 30 kN over its centroid but 100 mm in front of the plate",
         weld([0, -30000, 0], [20.645, 75, 100]), {"throat_mpa": [50.3, "2%"]},
         "Direct 96.8 N/mm and bending M c / Ix = 3e6 x 75 / 1181250 = 190.5 N/mm, at right angles", needs=()),
    case("STR-21-laminate-thermal", "Stress in the steel of a steel/aluminium 1+1 mm strip heated by 100 K",
         heated_laminate, {"curvature_per_mm": [7.615e-4, "1%"], "steel_joint_mpa": [97.7, "1%"],
                           "steel_free_mpa": [-62.2, "1%"]},
         "Force and moment balance of the two layers, solved by hand", needs=()),
    case("STR-21-thermostat-strip", "Curvature of a 0.5 + 0.5 mm thermostat strip warmed by 20 K",
         thermostat_strip, {"curvature_per_mm": [5.7095e-4, "0.1%"], "trusted": [1, 0]},
         "Timoshenko 1925, equal layers: 24 x 19.2e-6 x 20 / (14 + n + 1/n), n = 141/97", needs=(), fast=True),
    case("STR-28-cross-ply", "In-plane modulus of a 0/90/90/0 carbon laminate", cross_ply, "refuse",
         "The tool has isotropic layers only; 140 GPa would be wrong (rule of mixtures: 75 GPa)", needs=()),
    case("STR-24-loose-bolt", "Is an M10 8.8 bolt tightened to 3.4 Nm good?", loose_bolt,
         {"preload_share_of_proof": [0.0505, "3%"], "passes": [0, 0]},
         "F = T / (0.2 d) = 1700 N of 33.6 kN proof: it is loose", needs=()),
    case("STR-25-hertz-over-yield", "Contact pressure of a 5 mm radius 4140 ball on a flat at 2 kN", small_ball,
         {"peak_mpa": [5788, "1%"], "trusted": [0, 0]},
         "p0 = 3F / (2 pi a^2), 8.8 x the 655 MPa yield, so elastic theory does not hold", needs=()),
    case("STR-26-torsion", "Surface stress of a 10 mm square steel bar under 50 Nm of torque", twisted_bar,
         {"face_centre_vonmises_mpa": [416.0, "3%"]}, "Saint-Venant: tau = T / (0.2082 a^3), von Mises sqrt(3) tau"),
    case("STR-27-spinning-bar", "Root stress of a 200 mm steel bar spun about its end at 10000 rpm", spinning_bar,
         {"root_vonmises_mpa": [172.2, "2%"]}, "rho omega^2 L^2 / 2"),
    case("STR-29-bolted-plates", "Two 15 mm plates on an M10 bolt at 20 kN are pulled apart at their rims with 15 kN: "
         "bolt force, and what still clamps the joint?", bolted_plates,
         {"bolt_n": [20355, "1%"], "joint_n": [5355, "3%"]},
         "Own axisymmetric model: 9-node elements, node-to-node contact, 734 to 10418 nodes, moves 1 N"),
    case("STR-30-bolt-load-share", "A 10 mm stud at 10 kN clamps two sleeves: its force under 8 kN and under 16 kN",
         clamped_sleeves, {"closed_bolt_n": [12247, "0.5%"], "closed_joint_n": [4247, "2%"],
                           "open_bolt_n": [16000, "0.5%"], "open_joint_n": [0, 50]},
         "Springs in parallel: F + P Ab / (Ab + Am) until F / (1 - Ab / (Ab + Am)) = 13.9 kN, then P"),
    case("STR-31-pin-in-hole", "A pin pushes a 20 mm hole in a held 5 mm thick ring with 5 kN: how far, what stress?",
         pin_in_ring, {"pressed_side_moves_um": [2.8605, "1%"], "vonmises_5_mm_in_mpa": [37.86, "3%"]},
         "Plane strain in NGSolve, order 5, cosine pressure over the pressed half"),
    case("STR-32-block-on-mounts", "Bounce frequency of a 0.314 kg steel block on mounts of 1000 N/mm in all", on_mounts,
         {"bounce_hz": [284.02, "0.5%"]}, "sqrt(k / m) / (2 pi)"),
    case("STR-33-glued-cantilever", "Tip deflection of a 100x10x10 cantilever glued up from two halves, under 1 kN",
         glued_cantilever, {"tip_mm": [1.920, "1.5%"]}, "P L^3 / (3 E I) + 1.2 P L / (G A)"),
    case("STR-34-bolt-without-nut", "Preload of a bolt whose thread end is joined to nothing", bolt_without_nut,
         "refuse", "Nothing there can take the 20 kN"),
    case("STR-35-sprung-column", "Buckling load of a 10x20x400 steel column, fixed below, with a 25 N/mm side spring on top",
         sprung_column, {"load_multiplier": [13.272, "1%"]}, "Beam-column: tan u = u - u^3 E I / (k L^3), P = E I u^2 / L^2"),
    case("STR-36-load-beside-a-pad", "1 kN on the top face of a plate that has a glued-on pad: what reaches the support?",
         load_beside_a_pad, {"support_n": [1000, "0.1%"]}, "Statics"),
    case("STR-37-slides-into-a-wall", "Stress in a block that is pushed past its friction, 1 mm from a wall without contact",
         slipping_block, "refuse", "It slides 6 mm in the model, through the wall"),
    case("STR-38-bolted-joint-without-contact", "Plates on a bolt at 20 kN pulled apart with 40 kN, and no contact given: "
         "does the answer say that it cannot open?", joint_without_contact, {"says_it_cannot_open": [1, 0]},
         "The real bolt carries all 40 kN; the bonded model says far less"),

    # --- adversarial: worst first (silent, then large), the controls that must stay trusted last ---
    bad("STR-NEW-03-modulus-wrong-unit", UNIT, "A steel card says YoungsModulus '210000 Pa'",
        material_only(YoungsModulus="210000 Pa"), r"YoungsModulus.*not physical.*unit",
        "0.21 MPa is softer than rubber: the part bends a million times too far"),
    bad("STR-NEW-07-modulus-in-kpa", UNIT, "A steel card says YoungsModulus '210000 kPa'",
        material_only(YoungsModulus="210000 kPa"), r"YoungsModulus.*unit",
        "210 MPa is polyethylene; the name and the 7850 kg/m3 say steel"),
    bad("STR-NEW-08-modulus-in-kpa-unnamed", UNIT, "The same card called only 'Generic'",
        material_only(YoungsModulus="210000 kPa", Name="Generic"), r"modulus of 210 MPa.*nothing as dense",
        "No solid of 7850 kg/m3 has 210 MPa: lead has 16000"),
    bad("STR-NEW-05-implausible-pressure", UNIT, "A plate under 'pressure 100000' (0.1 MPa was meant, in Pa)",
        pressed_to_death, r"pressure.*not physical.*unit|pressure.*7e\+03", "100 GPa: the centre of the earth is at 360"),
    bad("STR-NEW-01-linear-past-yield", OUT, "Stress in a 100x10x10 4140 cantilever under 5 kN at the tip",
        bent(QT, (100, 10, 10), 5000, 4), r"past yield.*nonlinear", "6 P L / (b h^2) = 3000 MPa, 4.6 x the 655 MPa yield"),
    bad("STR-NEW-09-fem-solve-past-yield", OUT, "The same through fem_solve, with the material by name",
        solved("Steel-4140-QT", (100, 10, 10), FIXED_TIP, char_length=[5]), r"past yield.*nonlinear",
        "3000 MPa against 655"),
    bad("STR-NEW-10-past-yield-as-a-job", OUT, "A 10 mm square bar of 250 MPa steel under 120 Nm, by fem_run_submit",
        past_yield_as_a_job, r"past yield.*nonlinear", "6 M / h^3 = 720 MPa"),
    bad("STR-NEW-11-the-weaker-part-yields", OUT, "4140 and 6061 bars end to end, pulled at 400 MPa", weaker_half_yields,
        r"past yield.*6061", "The aluminium yields at 276 MPa; the steel, at 655, does not"),
    bad("STR-NEW-12-brittle", OUT, "A 100x10x10 bar of grey iron (250 MPa ultimate, no yield) bent by 1 kN",
        bent(GREY_IRON, (100, 10, 10), 1000, 4), r"ultimate strength.*breaks", "600 MPa of tension at the root"),
    bad("STR-NEW-13-past-any-strength", SIZE, "A steel with no strength on its card under 20 kN at the tip",
        bent(STEEL, (100, 10, 10), 20000, 5), r"no steel carries more than 2500", "12000 MPa: no steel carries a third of that"),
    bad("STR-NEW-02-inelastic-buckling", OUT, "Buckling factor of a 50x50x100 4140 block, fixed-free, under 250 kN",
        pushed(QT, (50, 50, 100), 250000), r"inelastic.*yield.*johnson",
        "Euler 10800 MPa at a slenderness of 14; it squashes at 655, 6.5 x the load and not 100"),
    bad("STR-NEW-14-inelastic-buckling-by-fem-solve", OUT, "A 20x20x200 bar of 250 MPa steel, fixed-free, under 10 kN",
        solved(dict(STEEL, yield_strength="250 MPa"), (20, 20, 200), [
            {"kind": "fixed", "faces": [5]}, {"kind": "force", "faces": [6], "force": 10000, "direction": [0, 0, -1]}],
            study="buckling", n_modes=1, char_length=[10]), r"inelastic.*yield.*johnson",
        "Slenderness 69 against a transition at 129: Euler gives 432 MPa, Johnson 214"),
    bad("STR-NEW-15-block-does-not-buckle", OUT, "The 50x50x100 block with no yield on its card",
        pushed(STEEL, (50, 50, 100), 250000), r"yields or is crushed before it buckles", "10800 MPa is 5 % of the modulus"),
    bad("STR-NEW-04-linear-tets-slender", OUT, "Tip deflection of a 300x10x1 strip, element_order '1st'",
        bent(STEEL, (300, 10, 1), 0.5, 5, order="1st"), r"linear tets.*lock.*2nd",
        "P L^3 / (3 E I) = 25.7 mm; linear tets give a fraction of it"),
    bad("STR-NEW-16-linear-tets-modal", OUT, "First frequency of that strip with linear tets", linear_tet_modes,
        r"linear tets.*lock.*2nd", "9.2 Hz by Euler-Bernoulli"),
    bad("STR-NEW-06-large-deflection-ignored", OUT, "A 300x10x1 aluminium strip pushed down 50 mm at the tip",
        bent(ALU, (300, 10, 1), 0.324, 5), r"large deflection.*nonlinear", "Its end turns by 14 degrees"),
    bad("STR-NEW-17-plate-stretches", OUT, "Centre deflection of a clamped 200x200x2 steel plate under 0.3 MPa",
        plate(0.3), r"large deflection.*(thickness|membrane)",
        "Linear 3.9 mm is 2 x the thickness; Timoshenko's membrane term makes it about 2.2"),
    bad("STR-NEW-18-weight-in-m-s2", UNIT, "Own weight of a bar as direction [0, 0, -9.81]", own_weight(9.81),
        r"counts in g", "The length of direction is in g: ten times the weight"),
    bad("STR-NEW-19-weight-in-mm-s2", UNIT, "Own weight of a bar as direction [0, 0, -9810]", own_weight(9810),
        r"counts in g", "9810 g"),
    bad("STR-NEW-20-density-in-g-cm3", UNIT, "First frequency of a steel bar whose card says 7.85 kg/m^3", light_as_foam,
        r"density.*unit", "A thousand times too light: every frequency is 32 x too high"),
    bad("STR-NEW-21-yield-in-pa", UNIT, "A steel card says yield_strength '250000000 MPa'",
        material_only(yield_strength="250000000 MPa"), r"yield strength.*not physical", "250 MPa in Pa: nothing ever yields"),
    bad("STR-NEW-22-yield-curve-in-pa", UNIT, "Plasticity with yield_mpa=250e6 (Pa) on a bar at 3000 MPa",
        yield_curve_in_pascals, r"yield.*not physical", "The curve starts at 250 TPa, so the run stays elastic"),
    bad("STR-NEW-23-force-in-kn", UNIT, "The 4140 cantilever with force=5, meant as 5 kN", bent(QT, (100, 10, 10), 5, 8),
        r"force|load", "3 MPa instead of 3000",
        known_gap="5 N on a 10 mm bar is an ordinary question, and nothing else the caller gives contradicts it"),
    bad("STR-NEW-24-column-gpa-as-mpa", UNIT, "beam_buckling with youngs_gpa=210000 (MPa)",
        screen("beam_buckling", length_mm=1000, diameter_mm=20, youngs_gpa=210000, yield_mpa=250),
        r"youngs_gpa.*not physical", "2.1e8 MPa, 160 x diamond", needs=(), fast=True),
    bad("STR-NEW-25-column-yield-in-pa", UNIT, "beam_buckling with yield_mpa=250e6 (Pa) on a short column",
        screen("beam_buckling", length_mm=100, diameter_mm=50, youngs_gpa=210, yield_mpa=250e6),
        r"yield.*not physical", "Euler's 13 GPa then passes for a real capacity", needs=(), fast=True),
    bad("STR-NEW-26-collapse-yield-in-pa", UNIT, "plastic_collapse with yield_mpa=250e6 (Pa)",
        screen("plastic_collapse", length_mm=100, width_mm=10, height_mm=10, yield_mpa=250e6, load_n=5000),
        r"yield.*not physical", "The bar collapses at 625 N; the tool says elastic", needs=(), fast=True),
    bad("STR-NEW-27-elastica-past-yield", OUT, "Large deflection of a 300x10x5 6061 strip under 200 N",
        screen("elastica_deflection", load_n=200, length_mm=300, width_mm=10, height_mm=5, material="AL6061-T6"),
        r"yields at 276", "M c / I is over 1200 MPa, 276 is the yield: it stays bent", needs=(), fast=True),
    bad("STR-NEW-28-plate-past-yield", OUT, "plate_check of a clamped 6061 plate, 20 mm thick, under 100 bar",
        screen("plate_check", shape="circular", diameter_mm=400, thickness_mm=20, pressure_kpa=10000, support="clamped",
               material="AL6061-T6"), r"yields at 276", "0.75 q r^2 / t^2 = 750 MPa, 276 is the yield", needs=(), fast=True),
    bad("STR-NEW-29-plate-modulus", UNIT, "plate_check with youngs_gpa=0.00021 (Pa and GPa mixed up)",
        screen("plate_check", shape="circular", diameter_mm=100, thickness_mm=10, pressure_kpa=0.001, youngs_gpa=2.1e-7),
        r"modulus.*not physical|youngs_gpa.*not physical", "210 Pa", needs=(), fast=True),
    bad("STR-NEW-30-hertz-past-any-strength", SIZE, "Contact pressure of a 1 mm radius ball (210 GPa, no material) at 20 kN",
        screen("hertz_contact", load_n=20000, radius_mm=1, youngs1_gpa=210, poisson1=0.3, radius2_mm=1),
        r"hardest material.*yields", "Over 40 GPa: no solid stays elastic", needs=(), fast=True),
    bad("STR-NEW-31-beam-modal-density", UNIT, "beam_modal with density_kg_m3=7.85 (g/cm3)",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=210, density_kg_m3=7.85),
        r"density.*not physical", "Every frequency 32 x too high", needs=(), fast=True),
    bad("STR-NEW-32-beam-modal-modulus", UNIT, "beam_modal with youngs_gpa=210000 (MPa)",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=210000, density_kg_m3=7850),
        r"youngs_gpa.*not physical", "Every frequency 32 x too high", needs=(), fast=True),
    bad("STR-21-laminate-pulled-off-axis", OUT, "First yield of 1 mm of aluminium on 2 mm of ABS pulled by 100 N",
        screen("laminate_properties", width_mm=10, force_n=100, layers=[{"material": "AL6061-T6", "thickness": 1}, {"material": "ABS", "thickness": 2}]),
        r"force_n is taken along the neutral axis.*mid-thickness.*moment_nmm", "Pulled at mid-thickness it bends about an axis 0.9 mm away",
        needs=(), fast=True),
    bad("STR-NEW-33-laminate-modulus", UNIT, "laminate_properties with E in Pa",
        screen("laminate_properties", layers=[{"thickness": 1, "E": 210e9, "nu": 0.3}, {"thickness": 1, "E": 70e9, "nu": 0.3}]),
        r"E = .*not physical", "2.1e11 MPa", needs=(), fast=True),
    bad("STR-NEW-34-laminate-cte-in-ppm", UNIT, "laminate_properties with cte=12 and 23 (ppm/K)",
        screen("laminate_properties", delta_T=100, layers=[{"thickness": 1, "E": 210000, "nu": 0.3, "cte": 12},
                                                          {"thickness": 1, "E": 70000, "nu": 0.33, "cte": 23}]),
        r"cte.*not physical", "The strip would grow 1200 x its length", needs=(), fast=True),
    bad("STR-NEW-35-named-metal-contradicted", UNIT, "beam_modal of 'Steel-4140-QT' with youngs_gpa=0.205",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=0.205, material="Steel-4140-QT"),
        r"youngs_gpa.*Steel-4140", "205 MPa was meant as GPa: 32 x too low", needs=(), fast=True),
    bad("STR-NEW-36-harmonic-modulus-in-gpa", UNIT, "harmonic_response_submit with youngs_pa=70 (GPa)", soft_strip_frf,
        r"youngs_pa.*not physical", "70 Pa: beam theory and Elmer agree on it", needs=("elmer",)),
    bad("STR-NEW-37-column-section-in-m", UNIT, "beam_buckling of a 1000 mm rod with diameter_mm=0.02 (m)",
        screen("beam_buckling", length_mm=1000, diameter_mm=0.02, youngs_gpa=210, yield_mpa=250),
        r"less than its own weight.*in mm", "A hair: 1.6e-8 N buckles it and it weighs 3e-6", needs=(), fast=True),
    bad("STR-NEW-38-column-modulus-in-tpa", UNIT, "beam_buckling with youngs_gpa=0.21 (TPa) and a yield of 250 MPa",
        screen("beam_buckling", length_mm=1000, diameter_mm=20, youngs_gpa=0.21, yield_mpa=250),
        r"yield of 250.*half its modulus", "Each is a real value; no solid has both", needs=(), fast=True),
    bad("STR-NEW-39-beam-modal-light-modulus", UNIT, "beam_modal with youngs_gpa=0.21 at 7850 kg/m3",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=0.21, density_kg_m3=7850),
        r"modulus of 210 MPa.*nothing as dense", "As STR-NEW-08, through the closed form", needs=(), fast=True),
    bad("STR-NEW-40-beam-height-in-m", UNIT, "beam_modal of a 300 mm beam with height_mm=0.005 (m)",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=0.005, youngs_gpa=210, density_kg_m3=7850),
        r"own weight would bend.*height_mm", "0.047 Hz: its own weight would bend it by 160 m", needs=(), fast=True),
    bad("STR-NEW-41-higher-modes-shear", OUT, "Three modes of a cantilever four times as long as it is high",
        screen("beam_modal", length_mm=40, width_mm=10, height_mm=10, youngs_gpa=210, density_kg_m3=7850, n_modes=3),
        r"stocky.*mode 3 by \d+%", "Timoshenko: mode 1 is 3.5 % lower, mode 3 about a third", needs=(), fast=True),
    bad("STR-NEW-42-collapse-of-a-thread", UNIT, "plastic_collapse of a 100 mm beam with height_mm=0.01 (m)",
        screen("plastic_collapse", length_mm=100, width_mm=10, height_mm=0.01, yield_mpa=250),
        r"before it yields.*height_mm", "It bends round in circles and never forms a hinge", needs=(), fast=True),
    bad("STR-NEW-43-elastica-past-any-strength", SIZE, "elastica_deflection at 12 GPa in the root, no material named",
        screen("elastica_deflection", load_n=20000, length_mm=100, width_mm=10, height_mm=10, youngs_gpa=210),
        r"no solid of this stiffness", "6 P L / (b h^2)", needs=(), fast=True),
    bad("STR-NEW-44-plate-past-any-strength", SIZE, "plate_check of a thick plate under 100 MPa, no material named",
        screen("plate_check", shape="rectangular", a_mm=1000, b_mm=100, thickness_mm=10, pressure_kpa=100000, youngs_gpa=210,
               support="clamped"), r"no solid of this stiffness", "0.5 q b^2 / t^2 = 5000 MPa, at a deflection of 0.14 t",
        needs=(), fast=True),
    bad("STR-NEW-45-hertz-poisson-in-percent", UNIT, "hertz_contact with poisson1=30 (%)",
        screen("hertz_contact", load_n=50, radius_mm=5, youngs1_gpa=210, poisson1=30),
        r"poisson1 = 30 is not physical", "It gave a complex radius, or for 0.7 an answer", needs=(), fast=True),
    bad("STR-NEW-46-ball-in-its-socket", OUT, "hertz_contact of a 10 mm ball in a 10.01 mm socket at 5 kN",
        screen("hertz_contact", load_n=5000, radius_mm=10, radius2_mm=-10.01, youngs1_gpa=210, poisson1=0.3),
        r"fills its socket.*half-space", "The patch is two thirds of the ball; a / R_eff = 0.0007 says nothing of it",
        needs=(), fast=True),
    bad("STR-NEW-47-stiffer-than-the-band", OUT, "random_vibration of a 5 kHz part on a PSD that ends at 2 kHz: 0 g?",
        screen("random_vibration", frequencies_hz=[5000], psd_profile=[[20, 0.01], [2000, 0.01]], modal_stress_mpa_per_g=2,
               allowable_stress_mpa=200), r"no mode is inside the PSD's band", "It rides along at the input's 4.4 g",
        needs=()),
    bad("STR-NEW-48-allowable-in-pa", UNIT, "random_vibration with allowable_stress_mpa=2.5e8 (Pa)",
        screen("random_vibration", frequencies_hz=[312], psd_profile=[[20, 1], [2000, 1]], modal_stress_mpa_per_g=20,
               allowable_stress_mpa=2.5e8), r"allowable_stress_mpa.*not physical", "3-sigma is 4200 MPa and it passes",
        needs=()),
    bad("STR-NEW-49-laminate-past-any-strength", SIZE, "laminate_properties at 10 MN on a 10 x 2 mm strip, no yields",
        screen("laminate_properties", width_mm=10, force_n=1e7, layers=[{"thickness": 1, "E": 210000, "nu": 0.3}] * 2),
        r"no solid of this stiffness", "500 GPa", needs=(), fast=True),
    bad("STR-NEW-50-laminate-delta-t", SIZE, "laminate_properties with delta_T=20000",
        screen("laminate_properties", delta_T=20000, layers=[{"thickness": 1, "material": "AL6061-T6"}] * 2),
        r"delta_T.*not physical", "The last solid melts at 4000 C", needs=(), fast=True),
    bad("STR-NEW-51-past-the-yield-curve", OUT, "A bar drawn out by 20 % on a yield curve that ends at 10 %",
        plastic([[250, 0], [350, 0.1]], 20, geometric_nonlinearity=True), r"past the yield curve.*plastic strain of 0\.1",
        "Nothing is known past the curve's end, and the solver holds 350 MPa"),
    bad("STR-NEW-52-yield-curve-in-percent", UNIT, "A yield curve that ends at a plastic strain of 20 (%)",
        plastic([[250, 0], [450, 20]], 2), r"plastic strain of 20.*fractions", "It hardens 100 x too little"),
    bad("STR-NEW-53-molten-steel", SIZE, "A steel bar with ThermalConductivity '0.05 W/m/K' (kW) under 1 kW/m2",
        heated(STEEL, {"Face1": 20}, "fem_thermal_results", flux=1000, ThermalConductivity="0.05 W/m/K"),
        r"2020 C and melts at 1540", "q L / k = 2000 K; with 50 W/m/K it is 2"),
    bad("STR-NEW-54-cold-yield-in-the-heat", OUT, "A clamped 6061-T6 bar whose side is at 300 C, against its 276 MPa yield",
        heated({"Name": "AL6061-T6", "YoungsModulus": "68900 MPa", "PoissonRatio": "0.33", "Density": "2700 kg/m^3"},
               {"Face3": 300}, ThermalExpansionCoefficient="23.6e-6 1/K"),
        r"300 C and keeps its strength up to 170 C", "At 300 C T6 is overaged: about 50 MPa are left"),
    bad("STR-NEW-55-shaken-past-yield", OUT, "Random vibration of a 250 MPa steel strip at 500 g2/Hz", shaken(500),
        r"1-sigma stress.*yields at 250", "Its 1-sigma stress is about 900 MPa, from elastic modes"),
    bad("STR-NEW-56-force-is-not-a-number", SIZE, "The 4140 cantilever under a force of NaN",
        bent(QT, (100, 10, 10), math.nan, 8), r"force = nan is not a finite number", "No load at all"),
    bad("STR-NEW-58-tray-floor", OUT, "A 250 MPa steel tray, 6 mm walls and a 5 mm floor, with 5 MPa under the floor", tray(5),
        r"section at .* yields at 250", "The floor is a clamped 88 x 88 x 5 plate: 0.308 q b^2 / t^2 = 477 MPa"),
    bad("STR-NEW-59-arm-on-a-block", OUT, "How far does 0.25 N bend a 100x5x1 PP arm that grows out of a 60x60x40 block?",
        arm_on_block(0.25), r"Large deflection: .* turns by", "P L^3 / (3 E I) = 133 mm, more than the arm is long"),
    bad("STR-NEW-60-modes-under-too-much-pull", OUT, "The modes of a 100 mm2 4140 bar pulled with 300 kN", modal_under(300000),
        r"Under the loads that prestress it: .*yields at 655", "3000 MPa, 4.6 times the yield"),
    bad("STR-NEW-61-linear-tets-rolled", OUT, "A 60x5x1 spring strip bent far, large deflection on, with linear tets",
        rolled_strip("1st", 0.8, 30), r"shear-lock", "One linear tet through the thickness locks whatever the geometry is"),
    bad("STR-NEW-62-foil-in-plastic", OUT, "A 0.5 mm steel foil of 250 MPa bonded between two ABS plates that are drawn by 0.14 %",
        sandwich(ABS, dict(STEEL, yield_strength="250 MPa"), 0.5, 0.07), r"yields at 250", "E eps = 294 MPa in the foil; averaged "
        "with the 3 MPa of the plates it reads 149"),
    bad("STR-NEW-63-crushed-iron", OUT, "A cube of class 40 grey iron pressed with 1500 MPa", pressed_iron(1500),
        r"is crushed at 965", "ASTM A48 class 40 breaks at 965 MPa in compression"),
    bad("STR-NEW-64-two-steels-shaken", OUT, "The strip of case 55 as two bonded halves, 250 and 655 MPa, at 500 g2/Hz",
        shaken_pair(500), r"1-sigma stress.*yields at 250", "1 sigma is about 900 MPa at the root, in the weaker half"),
    case("STR-NEW-65-steel-of-no-grade", "A bar of 'Steel', no yield given, at 400 MPa: is that fine?", left_open,
         {"trusted": [1, 0], "open": [1, 0]}, "Steels yield from 170 to 2500 MPa: neither yes nor no"),
    bad("STR-NEW-66-steel-past-every-grade", SIZE, "The same bar at 3000 MPa", ungraded(3000), r"no steel carries more than 2500",
        "Maraging 350 yields at 2400"),
    bad("STR-NEW-67-strip-on-edge", OUT, "plastic_collapse of a 500 mm cantilever strip, 2 wide and 50 high",
        screen("plastic_collapse", length_mm=500, width_mm=2, height_mm=50, yield_mpa=355), r"buckles sideways at about 138 N",
        "Timoshenko: 4.013 sqrt(E I G J) / L^2 = 138 N against a collapse load of 888 N", needs=(), fast=True),
    bad("STR-NEW-68-elastica-on-edge", OUT, "elastica_deflection of the same strip under 200 N",
        screen("elastica_deflection", load_n=200, length_mm=500, youngs_gpa=210, width_mm=2, height_mm=50),
        r"buckles sideways at about 138 N", "As above", needs=(), fast=True),
    bad("STR-NEW-69-elastica-stress-with-i", OUT, "elastica_deflection of a 6061 strip given by i_mm4 and height_mm",
        screen("elastica_deflection", load_n=200, length_mm=300, i_mm4=104, height_mm=5, material="AL6061-T6"),
        r"yields at 276", "P x h / (2 I) = 1138 MPa", needs=(), fast=True),
    bad("STR-NEW-70-glass-plate", OUT, "plate_check of a 300 mm N-BK7 window, 10 thick, under 5 bar",
        screen("plate_check", shape="circular", diameter_mm=300, thickness_mm=10, pressure_kpa=500, material="N-BK7"),
        r"breaks at 50 MPa", "3 (3 + nu) q R^2 / (8 t^2) = 139 MPa; SCHOTT TIE-33 designs with 50", needs=(), fast=True),
    case("STR-NEW-71-stocky-beam-modes", "beam_modal of an 80x10x10 steel bar, n_modes not given",
         lambda m: {"n": screen("beam_modal", length_mm=80, width_mm=10, height_mm=10, youngs_gpa=210, density_kg_m3=7850)(m)["n_modes"]},
         {"n": [2, 0]}, "Shear lowers mode 3 by over 10 %, so Euler-Bernoulli answers for two", needs=(), fast=True),
    case("STR-NEW-57-force-with-a-minus", "A force of -100 N along -z: which way does it push?", minus_force,
         {"up_n": [100, "1%"]}, "Two minuses: up. A remote force and a direction_vector said so already"),

    # the same guards just inside their limits, and ordinary uses
    case("STR-CTL-01-below-yield", "The 4140 cantilever at 1 kN, its fixed corner peaking over the section's stress",
         control(bent(QT, (100, 10, 10), 1000, 3)), {"trusted": [1, 0]}, "600 MPa at the root, 655 is the yield"),
    case("STR-CTL-02-local-peak", "A 250 MPa steel plate with a hole, pulled at 100 MPa", plate_with_hole,
         {"trusted": [1, 0], "max_vonmises_mpa": [313, "5%"]},
         "Net section 125 MPa; Kt 3.13 on the gross stress (Heywood, d/w = 0.2) is contained"),
    case("STR-CTL-03-slender-column", "A 10x10x200 fixed-free 4140 column under 1 kN",
         control(pushed(QT, (10, 10, 200), 1000, 6)), {"trusted": [1, 0]},
         "Euler 105 MPa, a sixth of the yield: slenderness 139 against 79"),
    case("STR-CTL-04-large-deflection-on", "The aluminium strip at 50 mm, solved with large_deflection",
         control(solved(ALU, (300, 10, 1), [{"kind": "fixed", "faces": [1]}, {"kind": "force", "faces": [2], "force": 0.324,
                                            "direction": [0, 0, -1]}], large_deflection=True, char_length=[5])),
         {"trusted": [1, 0]}, "That is the right model for it"),
    case("STR-CTL-05-small-deflection", "The aluminium strip at 25 mm, a twelfth of its length",
         control(bent(ALU, (300, 10, 1), 0.162, 5), "max_displacement_mm"),
         {"trusted": [1, 0], "max_displacement_mm": [25.0, "3%"]},
         "The elastica is 0.7 % below P L^3 / (3 E I)"),
    case("STR-CTL-06-plate-at-0.4-thickness", "The clamped plate under 0.06 MPa", control(plate(0.06)),
         {"trusted": [1, 0]}, "0.79 mm, 0.4 of the thickness: linear within 8 %"),
    case("STR-CTL-07-linear-tets-in-compression", "A 20 mm block at 100 MPa with linear tets", squeezed_with_linear_tets,
         {"trusted": [1, 0], "max_vonmises_mpa": [100, "1%"]}, "Even stress: nothing to lock"),
    case("STR-CTL-08-gpa-and-psi", "Tip deflection with the modulus written '30.458e6 psi'",
         control(bent(STEEL, (100, 10, 10), 100, 5, YoungsModulus="30.458e6 psi"), "max_displacement_mm"),
         {"trusted": [1, 0], "max_displacement_mm": [0.192, "2%"]}, "210 GPa: P L^3 / (3 E I) + 1.2 P L / (G A)"),
    case("STR-CTL-09-own-weight", "A bar under its own weight, direction [0, 0, -1]", control(own_weight(1)),
         {"trusted": [1, 0]}, "1 g"),
    case("STR-CTL-10-screens", "Ordinary questions to beam_buckling, plastic_collapse, plate_check and beam_modal",
         lambda m: {f"t{i}": screen(t, "ok", **a)(m)["trusted"] for i, (t, a) in enumerate((
             ("beam_buckling", dict(length_mm=1000, diameter_mm=20, material="AL6061-T6", load_n=1000)),
             ("plastic_collapse", dict(length_mm=100, width_mm=10, height_mm=10, yield_mpa=250, load_n=600)),
             ("plate_check", dict(shape="circular", diameter_mm=400, thickness_mm=8, pressure_kpa=50, material="AL6061-T6")),
             ("beam_modal", dict(length_mm=300, width_mm=20, height_mm=5, youngs_gpa=0.005, density_kg_m3=1100)),
             ("elastica_deflection", dict(load_n=5, length_mm=300, width_mm=10, height_mm=2, material="AL6061-T6")),
             ("hertz_contact", dict(load_n=20, radius_mm=5, youngs1_gpa=210, poisson1=0.3))))},
         {f"t{i}": [1, 0] for i in range(6)}, "All within theory; rubber at 5 MPa is a real material", needs=(),
         fast=True),
    case("STR-CTL-11-unusual-but-real", "Extreme real parts: an AFM probe, a 40 m girder, a ferrite rubber strip, a fibre, a "
         "drawn wire, pure lead, a leaf spring, a tape spring, a rubber ball, a rail wheel, a wafer, a bell, bronze-filled PTFE",
         lambda m: {f"t{i}": screen(t, "ok", **a)(m)["trusted"] for i, (t, a) in enumerate((
             ("beam_modal", dict(length_mm=0.1, width_mm=0.01, height_mm=0.0005, youngs_gpa=250, density_kg_m3=3100)),
             ("beam_modal", dict(length_mm=40000, width_mm=500, height_mm=2000, youngs_gpa=210, density_kg_m3=7850,
                                 boundary="simply_supported")),
             ("beam_modal", dict(length_mm=100, width_mm=10, height_mm=5, youngs_gpa=0.01, density_kg_m3=3700)),
             ("beam_buckling", dict(length_mm=50, diameter_mm=0.125, youngs_gpa=72, yield_mpa=4500)),
             ("beam_buckling", dict(length_mm=300, diameter_mm=20, youngs_gpa=200, yield_mpa=3000)),
             ("beam_buckling", dict(length_mm=200, diameter_mm=20, youngs_gpa=16, yield_mpa=6)),
             ("plastic_collapse", dict(length_mm=600, width_mm=60, height_mm=8, yield_mpa=1200, load_n=500)),
             ("elastica_deflection", dict(load_n=0.05, length_mm=300, width_mm=10, height_mm=0.3, youngs_gpa=200)),
             ("hertz_contact", dict(load_n=1, radius_mm=20, youngs1_gpa=0.003, poisson1=0.5, youngs2_gpa=208, poisson2=0.3)),
             ("hertz_contact", dict(load_n=80000, radius_mm=460, radius2_mm=300, youngs1_gpa=208, poisson1=0.3)),
             ("plate_check", dict(shape="circular", diameter_mm=300, thickness_mm=0.775, pressure_kpa=0.05, youngs_gpa=169)),
             ("harmonic_response", dict(natural_frequency_hz=440, damping_ratio=1e-4, frequency_hz=440)),
             ("beam_modal", dict(length_mm=100, width_mm=20, height_mm=5, youngs_gpa=0.8, density_kg_m3=3900))))},
         {f"t{i}": [1, 0] for i in range(13)}, "Each is within its theory", needs=(), fast=True),
    case("STR-CTL-12-squeezed-gasket", "A bonded rubber pad squeezed by 5 %", control(squeezed_gasket), {"trusted": [1, 0]},
         "Local strain at the bonded rim is about 15 %; rubber is linear to about 20"),
    case("STR-CTL-13-plastic-within-its-curve", "The bar drawn out by 2 % on the same curve", control(
         plastic([[250, 0], [350, 0.1]], 2)), {"trusted": [1, 0]}, "1.9 % plastic strain"),
    case("STR-CTL-14-warm-bar", "The clamped steel bar at 60 C", control(heated(dict(STEEL, yield_strength="250 MPa"),
         {"Face3": 60})), {"trusted": [1, 0]}, "E a dT = 101 MPa of 250"),
    case("STR-CTL-15-shaken-elastic", "The strip at 1 g2/Hz", control(shaken(1)), {"trusted": [1, 0]},
         "1 sigma is about 40 MPa, 3 sigma under half of yield"),
    bad("STR-NEW-72-plate-past-its-net-section", OUT, "A 50x4 plate of 250 MPa steel with a 16 mm hole, 320 MPa beside the hole",
        holed_plate(320), r"section at .* yields at 250", "The net section is past yield"),
    bad("STR-NEW-73-strip-on-edge-half-plastic", OUT, "plastic_collapse of a 500 mm cantilever strip, 6 wide and 50 high",
        screen("plastic_collapse", length_mm=500, width_mm=6, height_mm=50, yield_mpa=355), r"so near the 2660 N of its collapse",
        "AISC 360 F11: L d / t^2 = 694 is between 0.08 and 1.9 E / Fy, which leaves 80 % of the plastic moment", needs=(), fast=True),
    case("STR-NEW-74-ball-on-glass", "hertz_contact of a 10 mm ball on N-BK7 under 100 N, and on a steel of no grade",
         lambda m: {f"open{i}": float(screen("hertz_contact", load_n=100, radius_mm=5, material1=k)(m)["valid_range_ok"] is None)
                    for i, k in enumerate(("N-BK7", "Steel-Generic"))}, {"open0": [1, 0], "open1": [1, 0]},
         "The rim of the patch is pulled with (1 - 2 nu) / 3 of 1124 MPa, 4 times what glass is designed with", needs=(), fast=True),
    case("STR-NEW-75-modes-of-a-steel-of-no-grade", "The modes of a bar of 'Steel' pulled at 400 MPa", ungraded_modes,
         {"trusted": [1, 0], "open": [1, 0]}, "As case 65: the reply has to say what is open"),
    case("STR-CTL-16-tray-floor", "The tray under 1.5 MPa", control(tray(1.5)), {"trusted": [1, 0]}, "143 MPa at the edge of the floor"),
    case("STR-CTL-17-arm-on-a-block", "The PP arm under 0.01 N", control(arm_on_block(0.01)), {"trusted": [1, 0]},
         "5.3 mm, a twentieth of its length"),
    case("STR-CTL-18-modes-under-pull", "The modes of the 4140 bar pulled with 30 kN", control(modal_under(30000)), {"trusted": [1, 0]},
         "300 MPa of 655"),
    case("STR-CTL-19-quadratic-tets-rolled", "The spring strip with quadratic tets", control(rolled_strip("2nd", 2.5, 15)),
         {"trusted": [1, 0]}, "1080 MPa of 2000"),
    case("STR-CTL-20-glue-between-steel", "0.5 mm of epoxy between two steel plates drawn by 0.06 %", control(
         sandwich(dict(STEEL, yield_strength="250 MPa"), EPOXY, 0.5, 0.03)), {"trusted": [1, 0]},
         "E eps = 1.8 MPa in the glue of 40, 126 in the steel of 250; their mean is 64"),
    case("STR-CTL-21-pressed-iron", "The iron cube at 800 MPa", control(pressed_iron(800)), {"trusted": [1, 0]}, "965 MPa crushes it"),
    case("STR-CTL-22-rolled-up-plastic", "A mild steel strip bent far past yield, with geometric nonlinearity", control(rolled_up_plastic),
         {"trusted": [1, 0]}, "At most 1.9 % plastic strain on a curve to 5 %; its end moves by half the length"),
    case("STR-CTL-23-two-steels-shaken", "The two halves at 1 g2/Hz", control(shaken_pair(1)), {"trusted": [1, 0]}, "As case 15"),
    case("STR-CTL-25-plate-with-a-hole", "The plate with a hole at 190 MPa beside it", control(holed_plate(190)), {"trusted": [1, 0]},
         "Three quarters of yield in the net section; the 2.3 times higher peak at the hole is local"),
    case("STR-CTL-24-strips-and-windows", "Strips on edge that are short enough, a window at 1 bar, one given by its stiffness",
         lambda m: {f"t{i}": screen(t, "ok", **a)(m)["trusted"] for i, (t, a) in enumerate((
             ("plastic_collapse", dict(length_mm=300, width_mm=10, height_mm=20, yield_mpa=250)),
             ("plastic_collapse", dict(length_mm=200, width_mm=4, height_mm=40, yield_mpa=250)),
             ("elastica_deflection", dict(load_n=5, length_mm=300, i_mm4=6.67, height_mm=2, material="AL6061-T6")),
             ("plate_check", dict(shape="circular", diameter_mm=300, thickness_mm=10, pressure_kpa=100, material="N-BK7")),
             ("plate_check", dict(shape="circular", diameter_mm=300, thickness_mm=10, pressure_kpa=100, youngs_gpa=70))))},
         {f"t{i}": [1, 0] for i in range(5)}, "Each is within its theory", needs=(), fast=True),
    # one solid's stiffness against its weight, and Poisson's ratio in a rectangular plate
    bad("STR-NEW-76-steel-lighter-than-water", UNIT, "beam_modal of a steel strip with density_kg_m3=785",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=205, density_kg_m3=785), r"modulus of 205000 MPa.*785 kg/m3",
        "145 Hz for 45.9: nothing under 950 kg/m3 is as stiff as a metal", needs=(), fast=True),
    bad("STR-NEW-77-steel-in-lb-per-cubic-foot", UNIT, "The same strip with density_kg_m3=490 (lb/ft3)",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=205, density_kg_m3=490), r"modulus of 205000 MPa.*490 kg/m3",
        "184 Hz for 45.9; sound at 20 km/s, past diamond's 18", needs=(), fast=True),
    bad("STR-NEW-78-aluminium-lost-a-digit", UNIT, "The strip in aluminium with density_kg_m3=270",
        screen("beam_modal", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=69, density_kg_m3=270), r"modulus of 69000 MPa.*270 kg/m3",
        "2700 kg/m3", needs=(), fast=True),
    case("STR-CTL-26-stiffest-light-solids", "Strips of polyethylene fibre, ultra-high-modulus carbon, pitch fibre, beryllium, diamond and balsa, and a carbon-fibre tube as a solid",
         lambda m: {f"t{i}": screen("beam_modal", "ok", length_mm=300, width_mm=20, height_mm=5, youngs_gpa=e, density_kg_m3=rho)(m)["trusted"]
                    for i, (e, rho) in enumerate(((170, 970), (590, 1940), (965, 2200), (287, 1844), (1220, 3515), (6, 160), (46.4, 294)))},
         {f"t{i}": [1, 0] for i in range(7)}, "Data sheets; 20 x 20 x 1 mm of 135 GPa and 1550 kg/m3 has 0.344 of the solid's I and 0.19 of its weight", needs=(), fast=True),
    case("STR-CTL-27-aluminium-plate-own-poisson", "A simply supported 500 mm square plate of 6061, 10 mm, 5 kPa, with its Poisson ratio of 0.33",
         lambda m: (lambda r: {"mpa": r["sigma_max_mpa"], "mm": r["deflection_max_mm"], "trusted": float(r["valid_range_ok"])})(m.call(
             "plate_check", shape="rectangular", a_mm=500, b_mm=500, thickness_mm=10, pressure_kpa=5, material="AL6061-T6", poisson=0.33)),
         {"mpa": [3.6743, "0.2%"], "mm": [0.19703, "0.3%"], "trusted": [1, 0]},
         "Navier's series: 0.0479 x 1.33 / 1.3 q a^2 and 0.004062 q a^4 / D", needs=(), fast=True),
]

MAST = dict(length_mm=30000, area_mm2=7680, i_min_mm4=4.9e9, material="Steel-A36", load_n=1e5)    # 4 legs L100x10, 1.6 m apart

CASES += [
    bad("STR-NEW-76-column-area-in-cm2", UNIT, "beam_buckling of a steel section with its 20.1 cm2 as mm2",
        screen("beam_buckling", length_mm=3000, area_mm2=20.1, i_min_mm4=1.42e6, material="Steel-A36", load_n=1e5),
        r"radius of gyration.*cm2", "A radius of gyration of 266 mm from 20 mm2: the column is refused at 1/100 of its load", needs=(), fast=True),
    bad("STR-NEW-77-column-table-in-cm", UNIT, "beam_buckling with 20.1 cm2 and 142 cm4 as mm2 and mm4",
        screen("beam_buckling", length_mm=3000, area_mm2=20.1, i_min_mm4=142, youngs_gpa=200, yield_mpa=275),
        r"slenderness.*cm4", "31 N at a slenderness of 1129; the section's is 113", needs=(), fast=True),
    bad("STR-NEW-78-column-inertia-in-cm4", UNIT, "beam_buckling of a stub with 142 cm4 as mm4",
        screen("beam_buckling", length_mm=100, area_mm2=2010, i_min_mm4=142, youngs_gpa=200, yield_mpa=275),
        r"radius of gyration.*cm4", "No section but a foil 2400 times as wide as thick has it", needs=(), fast=True),
    bad("STR-NEW-79-collapse-of-carbon-fibre", OUT, "plastic_collapse of a carbon-epoxy bar",
        screen("plastic_collapse", length_mm=500, width_mm=20, height_mm=40, material="CFRP-Carbon-Epoxy-UD", load_n=500),
        r"no plastic hinge.*breaks", "It breaks at 16000 N, 1.2 % strain; it was given 24000", needs=(), fast=True),
    bad("STR-NEW-80-collapse-of-acrylic", OUT, "plastic_collapse of a PMMA bar past its strength",
        screen("plastic_collapse", length_mm=300, width_mm=20, height_mm=20, material="PMMA", load_n=350),
        r"no plastic hinge.*breaks", "It breaks near 311 N; it was given a margin of 1.33", needs=(), fast=True),
    bad("STR-NEW-81-collapse-of-grey-iron", OUT, "plastic_collapse of a GJL-250 bar",
        screen("plastic_collapse", length_mm=300, width_mm=20, height_mm=20, material="EN-GJL-250"),
        r"no plastic hinge.*breaks", "Grey iron stretches by under 1 %", needs=(), fast=True),
    case("STR-CTL-26-sections-and-hinges", "Sections from a table, a lattice mast, a rolled tube, and beams that do yield",
         lambda m: {f"t{i}": screen(t, "ok", **a)(m)["trusted"] for i, (t, a) in enumerate((
             ("beam_buckling", dict(length_mm=3000, area_mm2=2010, i_min_mm4=1.42e6, material="Steel-A36", load_n=1e5)),
             ("beam_buckling", MAST),
             ("beam_buckling", dict(length_mm=8000, area_mm2=3142, i_min_mm4=3.927e8, youngs_gpa=70, yield_mpa=100)),
             ("beam_buckling", dict(length_mm=3000, area_mm2=1030, i_min_mm4=1.59e5, youngs_gpa=210, yield_mpa=235)),
             ("beam_buckling", dict(length_mm=3000, area_mm2=14.9, i_min_mm4=117, youngs_gpa=70, yield_mpa=240, load_n=5)),
             ("beam_buckling", dict(length_mm=100, area_mm2=1000, i_min_mm4=83.3, youngs_gpa=205, yield_mpa=275)),
             ("plastic_collapse", dict(length_mm=300, width_mm=20, height_mm=20, material="CastIron-Ductile-65-45-12")),
             ("plastic_collapse", dict(length_mm=100, width_mm=10, height_mm=10, material="ABS")),
             ("plastic_collapse", dict(length_mm=100, width_mm=10, height_mm=10, material="AL7075-T6"))))},
         {f"t{i}": [1, 0] for i in range(9)}, "A mast's radius of gyration is 9 times the root of its area, a 1 m tube of 1 mm wall 6 times, "
         "a metre's width of 1 mm sheet 0.009; an 8.5 mm tent pole has a slenderness of 1070; "
         "ductile iron stretches by 12 %, ABS yields before it breaks though its card gives one number", needs=(), fast=True),
]
