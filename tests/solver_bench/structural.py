"""Structural questions: solids in CalculiX, and the closed-form checks beside it.

Every reference is a hand calculation, or the independent model named in `reference`.
Box faces: Face1/2 are x min/max, Face3/4 y, Face5/6 z."""
import json
import math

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
    return {"static_tip_m": r.get("static_solved_m"), "resonance_hz": r.get("f1_solved_hz")}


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


def case(id, problem, run, want, reference, needs=("calculix",)):
    return {"id": id, "family": "structural", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference}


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
         thin_strip_frf, {"static_tip_m": [1.714e-4, "3%"], "resonance_hz": [27.4, "2%"]},
         "F L^3 / (3 E I) and the Euler-Bernoulli cantilever", needs=("elmer",)),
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
]
