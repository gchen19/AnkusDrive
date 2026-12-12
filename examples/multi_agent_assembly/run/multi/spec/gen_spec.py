"""Lead-side spec generator for the drive_end assembly. All shared arithmetic lives here."""
import json, os

W = "run/multi"
COMP = W + "/components/{}.FCStd"
M = 0.5  # envelope margin, mm

# ---- world layout (base plate frame == world) -------------------------------
PLATE_T = 8.0
AXIS_Z = PLATE_T + 40.0          # 48: shaft axis height in world
XM = 50.0                        # motor front face (= bracket back face) world x
BRK_T = 6.0                      # bracket upright thickness
CPL_X0 = XM + 8.0                # 58: coupler motor-side end face
CPL_L = 30.0
CPL_STEP = 17.0                  # Ø5 -> Ø8 bore step, coupler local z
SHAFT_X0 = CPL_X0 + 18.0         # 76: drive-shaft motor-side end
SHAFT_L = 104.0                  # -> ends at x=180
PB_X = XM + 90.0                 # 140: pillow block centre
# modelled diameters, inside H7/g6 bands
D5_BORE, D5_SHAFT = 5.006, 4.992   # H7 5.000-5.012 ; g6 4.988-4.996 ; radial gap 0.007
D8_BORE, D8_SHAFT = 8.008, 7.990   # H7 8.000-8.015 ; g6 7.986-7.995 ; radial gap 0.009
PILOT_BORE, PILOT_BOSS = 22.02, 21.95

Z, X = [0, 0, 1], [1, 0, 0]
def fr(o, z=Z, x=X, tol=0.01):
    return {"origin": [float(c) for c in o], "z_axis": z, "x_axis": x,
            "tol_mm": tol, "angle_tol_deg": 0.1}
def env(lo, hi):
    return {"min": [round(c - M, 3) for c in lo], "max": [round(c + M, 3) for c in hi]}

COMMON = (" GENERAL RULES: model in the part's own local frame exactly as given (keep the "
          "PartDesign Body's own Placement at identity; do not move or rotate the finished "
          "body). The result must be ONE clean watertight solid (check_shape). Model holes "
          "as plain cylindrical cuts (no thread geometry, no cosmetic threads); add NO "
          "fillets and NO chamfers anywhere. Publish every interface with publish_interface "
          "on the body handle using exactly the origin, z_axis AND x_axis listed (x_axis "
          "matters for the mate even though the self-check does not test it). Run "
          "component_contract_check against this brief, fix any failure, then save_document "
          "to the output path.")

briefs = {}

# ---- base plate --------------------------------------------------------------
briefs["base_plate"] = dict(
    material="AL6061-T6",
    task=("Build the BASE PLATE, 6061 aluminium. Local frame: X along the plate's long side, "
          "Z up, origin at the plate's bottom face corner line. Plate is a rectangular slab "
          "X 0..200, Y -40..+40, Z 0..8 (200 x 80 x 8 mm; top face at Z=8). "
          "Four Ø5.5 mm through holes (plate mounting) at (X,Y) = (8,-32), (8,32), (192,-32), "
          "(192,32). Four Ø3.3 mm through holes (M4 tap-drill, representing M4 tapped holes) "
          "at (70,-17), (70,17) for the motor bracket and (140,-22), (140,22) for the pillow "
          "block. All holes vertical (along Z), through the full 8 mm. "
          "Interfaces, all on the TOP face (Z=8), z_axis +Z, x_axis +X: bracket_hole_a at "
          "(70,-17,8); bracket_hole_b at (70,17,8); pillow_hole_a at (140,-22,8); "
          "pillow_hole_b at (140,22,8)." + COMMON),
    envelope=env([0, -40, 0], [200, 40, 8]),
    interfaces={"bracket_hole_a": fr([70, -17, 8]), "bracket_hole_b": fr([70, 17, 8]),
                "pillow_hole_a": fr([140, -22, 8]), "pillow_hole_b": fr([140, 22, 8])},
    world_offset=[0, 0, 0])

# ---- motor bracket (local = world - (50,0,8), axes world-aligned) -------------
briefs["motor_bracket"] = dict(
    material="AL6061-T6",
    task=("Build the MOTOR BRACKET, an aluminium L-bracket (6061). Local frame: Z up, X along "
          "the drive-shaft direction, origin at the bottom of the upright's motor-side face, "
          "on the bracket's centre plane (Y=0). Two boxes fused into one solid: UPRIGHT "
          "X 0..6, Y -25..+25, Z 0..65 (6 mm thick plate standing vertically; its X=0 face is "
          "the motor face); FLANGE X 0..30, Y -25..+25, Z 0..6 (foot lying on the base plate, "
          "extending toward +X). Motor face features, all cut through the upright along X "
          "(axes parallel to X, through X 0..6): a Ø22.02 mm pilot bore centred at (Y=0, "
          "Z=40) (NEMA 17 Ø22 H7 pilot; must stay within Ø22.00-22.06); four Ø3.2 mm M3 "
          "clearance holes centred at (Y,Z) = (-15.5,24.5), (15.5,24.5), (-15.5,55.5), "
          "(15.5,55.5) (31 mm square pattern about the pilot centre, bolt radius 21.92 mm; "
          "hole Ø must stay within 2.8-3.3). Flange features: two Ø4.5 mm M4 clearance holes, "
          "vertical (along Z) through the 6 mm flange, centred at (X,Y) = (20,-17) and (20,17). "
          "No other holes or round features on the upright (any extra circular edge on the "
          "motor face can confuse the NEMA 17 conformance gate); no gussets. "
          "Interfaces: mount_a at (20,-17,0) and mount_b at (20,17,0) (flange bottom face at "
          "each M4 hole), both z_axis +Z [0,0,1], x_axis +X [1,0,0]; nema17_face at (0,0,40) "
          "(pilot centre on the motor-side face) with z_axis [1,0,0] (along the shaft, away "
          "from the motor) and x_axis [0,0,1] (up); nema_hole_1 at (0,-15.5,55.5) with z_axis "
          "[1,0,0], x_axis [0,0,1]." + COMMON),
    envelope=env([0, -25, 0], [30, 25, 65]),
    interfaces={"mount_a": fr([20, -17, 0]), "mount_b": fr([20, 17, 0]),
                "nema17_face": fr([0, 0, 40], [1, 0, 0], [0, 0, 1]),
                "nema_hole_1": fr([0, -15.5, 55.5], [1, 0, 0], [0, 0, 1])},
    world_offset=[XM, 0, PLATE_T])

# ---- motor (shaft along local +Z, front face at z=0) -------------------------
briefs["motor"] = dict(
    material="1C45",
    task=("Build the NEMA 17 STEPPER MOTOR stand-in (simplified solid; material steel 1C45 is a "
          "placeholder). Local frame: Z along the motor shaft pointing out of the front face, "
          "origin at the centre of the front face. BODY: square block X -21.15..+21.15, "
          "Y -21.15..+21.15, Z -40..0 (42.3 x 42.3 x 40 mm; front face at Z=0). PILOT BOSS: "
          "cylinder Ø21.95 mm, Z 0..2, centred on the Z axis. SHAFT: cylinder Ø4.992 mm "
          "(Ø5 g6, must stay within 4.988-4.996), Z 0..24, centred on the Z axis (tip at Z=24). "
          "Body, boss and shaft fused into ONE solid. FRONT-FACE HOLES: four Ø2.5 mm blind "
          "holes (M3 tap drill, representing M3 tapped holes), 4 mm deep (Z -4..0), centred "
          "at (X,Y) = (15.5,15.5), (-15.5,15.5), (-15.5,-15.5), (15.5,-15.5) (31 mm square). "
          "No shaft flat, no body chamfers. Interfaces, all z_axis [0,0,1], x_axis [1,0,0]: "
          "front_face at (0,0,0); hole_1 at (15.5,15.5,0); coupler_seat at (0,0,8) "
          "(where the coupler's motor-side end face sits, on the shaft axis)." + COMMON),
    envelope=env([-21.15, -21.15, -40], [21.15, 21.15, 24]),
    interfaces={"front_face": fr([0, 0, 0]), "hole_1": fr([15.5, 15.5, 0]),
                "coupler_seat": fr([0, 0, 8])},
    world_offset=None)

# ---- coupler ----------------------------------------------------------------
briefs["coupler"] = dict(
    material="AL6061-T6",
    task=("Build the RIGID SHAFT COUPLER, aluminium 6061. Local frame: Z along the coupler "
          "axis, origin at the centre of the motor-side end face. Outer cylinder Ø20 mm, "
          "Z 0..30, on the Z axis. Stepped through bore on the Z axis: Ø5.006 mm (Ø5 H7, must "
          "stay within 5.000-5.012) from Z=0 to Z=17, then Ø8.008 mm (Ø8 H7, must stay within "
          "8.000-8.015) from Z=17 to Z=30, so the bore is open at both ends with a flat "
          "annular step at Z=17. Flat-bottomed cuts only (no drill-point cones). No set-screw "
          "holes, no slots, no chamfers. (For reference: the Ø5 motor shaft will end at Z=16 "
          "and the Ø8 drive shaft will start at Z=18.) Interfaces, all z_axis [0,0,1], x_axis "
          "[1,0,0]: motor_end at (0,0,0); drive_seat at (0,0,18) (where the drive shaft's end "
          "face sits)." + COMMON),
    envelope=env([-10, -10, 0], [10, 10, 30]),
    interfaces={"motor_end": fr([0, 0, 0]), "drive_seat": fr([0, 0, 18])},
    world_offset=None)

# ---- drive shaft --------------------------------------------------------------
briefs["drive_shaft"] = dict(
    material="1C45",
    task=("Build the DRIVE SHAFT, steel (1C45). Local frame: Z along the shaft axis, origin at "
          "the centre of the coupler-side end face. Plain cylinder Ø7.990 mm (Ø8 g6, must "
          "stay within 7.986-7.995), Z 0..104, on the Z axis. Flat square-cut ends, no "
          "chamfers, flats, grooves or keyways. Interface: coupler_end at (0,0,0), z_axis "
          "[0,0,1], x_axis [1,0,0]." + COMMON),
    envelope=env([-3.995, -3.995, 0], [3.995, 3.995, 104]),
    interfaces={"coupler_end": fr([0, 0, 0])},
    world_offset=None)

# ---- pillow block (local = world - (140,0,8)) ---------------------------------
briefs["pillow_block"] = dict(
    material="AL6061-T6",
    task=("Build the PILLOW BLOCK, aluminium 6061. Local frame: Z up, X along the shaft "
          "direction, origin at the centre of the bottom face. Two boxes fused into one solid: "
          "BASE FLANGE X -10..+10, Y -30..+30, Z 0..10; UPRIGHT X -10..+10, Y -15..+15, "
          "Z 10..54. Plain bore Ø8.008 mm (Ø8 H7, must stay within 8.000-8.015) along X, "
          "straight through the full 20 mm (X -10..+10), centred at (Y=0, Z=40). Two Ø4.5 mm "
          "M4 clearance holes, vertical (along Z), through the 10 mm flange only, centred at "
          "(X,Y) = (0,-22) and (0,22). No bushings, grease holes or chamfers. Interfaces: "
          "mount_a at (0,-22,0) and mount_b at (0,22,0) (bottom face at each bolt hole), both "
          "z_axis [0,0,1], x_axis [1,0,0]; bore_axis at (0,0,40) with z_axis [1,0,0] and "
          "x_axis [0,0,1]." + COMMON),
    envelope=env([-10, -30, 0], [10, 30, 54]),
    interfaces={"mount_a": fr([0, -22, 0]), "mount_b": fr([0, 22, 0]),
                "bore_axis": fr([0, 0, 40], [1, 0, 0], [0, 0, 1])},
    world_offset=[PB_X, 0, PLATE_T])

# world envelopes (computed by hand for the rotated parts; local z -> world +X,
# local x -> world +Z, local y -> world -Y, origin on the shaft axis)
def rot_env(local_lo, local_hi, origin):
    ox, oy, oz = origin
    lo = [ox + local_lo[2], oy - local_hi[1], oz + local_lo[0]]
    hi = [ox + local_hi[2], oy - local_lo[1], oz + local_hi[0]]
    return {"min": [round(c, 3) for c in lo], "max": [round(c, 3) for c in hi]}

world_env = {}
for cid, b in briefs.items():
    e = b["envelope"]
    if b["world_offset"] is not None:
        o = b["world_offset"]
        world_env[cid] = {"min": [round(e["min"][i] + o[i], 3) for i in range(3)],
                          "max": [round(e["max"][i] + o[i], 3) for i in range(3)]}
world_env["motor"] = rot_env(briefs["motor"]["envelope"]["min"], briefs["motor"]["envelope"]["max"], [XM, 0, AXIS_Z])
world_env["coupler"] = rot_env(briefs["coupler"]["envelope"]["min"], briefs["coupler"]["envelope"]["max"], [CPL_X0, 0, AXIS_Z])
world_env["drive_shaft"] = rot_env(briefs["drive_shaft"]["envelope"]["min"], briefs["drive_shaft"]["envelope"]["max"], [SHAFT_X0, 0, AXIS_Z])

shared = {"units": "mm", "fit_shaft_holes": "H7/g6",
          "note": "values are already resolved by the lead; use them literally"}
for cid, b in briefs.items():
    out = {"schema": "ankusdrive.builder_brief/1", "component": cid, "assembly": "drive_end",
           "owner": f"builder-{cid}", "task": b["task"], "output": COMP.format(cid),
           "envelope": b["envelope"], "interfaces": b["interfaces"],
           "shared_parameters": shared, "material": b["material"],
           "constraints": {"process": "cnc_milling", "single_solid": True,
                           "no_fillets_or_chamfers": True}}
    json.dump(out, open(f"{W}/spec/briefs/{cid}.json", "w"), indent=2)

manifest = {
    "schema": "ankusdrive.manifest/1",
    "name": "drive_end",
    "root": W + "/assembly/drive_end.FCStd",
    "shared_parameters": {
        "world_frame": "base plate frame: X along long side, Z up, plate top at Z=8",
        "shaft_axis": "y=0, z=48, along +X", "motor_front_face_x": XM,
        "pillow_block_centre_x": PB_X, "coupler_x": [CPL_X0, CPL_X0 + CPL_L],
        "drive_shaft_x": [SHAFT_X0, SHAFT_X0 + SHAFT_L], "motor_shaft_tip_x": XM + 24,
        "modelled_diameters": {"d5_bore": D5_BORE, "d5_shaft": D5_SHAFT,
                               "d8_bore": D8_BORE, "d8_shaft": D8_SHAFT,
                               "pilot_bore": PILOT_BORE, "pilot_boss": PILOT_BOSS},
        "materials": {cid: b["material"] for cid, b in briefs.items()},
    },
    "components": {cid: {"owner": f"builder-{cid}", "file": COMP.format(cid),
                         "envelope": world_env[cid]} for cid in briefs},
    "instances": [
        {"component": "base_plate", "name": "base_plate", "placement": [0, 0, 0]},
        {"component": "motor_bracket", "name": "motor_bracket",
         "mate": {"child_iface": "mount_a", "parent": "base_plate", "parent_iface": "bracket_hole_a",
                  "verify_align": {"child_iface": "mount_b", "parent_iface": "bracket_hole_b"}}},
        {"component": "motor", "name": "motor",
         "mate": {"child_iface": "front_face", "parent": "motor_bracket", "parent_iface": "nema17_face",
                  "verify_align": {"child_iface": "hole_1", "parent_iface": "nema_hole_1"}}},
        {"component": "coupler", "name": "coupler",
         "mate": {"child_iface": "motor_end", "parent": "motor", "parent_iface": "coupler_seat"}},
        {"component": "drive_shaft", "name": "drive_shaft",
         "mate": {"child_iface": "coupler_end", "parent": "coupler", "parent_iface": "drive_seat"}},
        {"component": "pillow_block", "name": "pillow_block",
         "mate": {"child_iface": "mount_a", "parent": "base_plate", "parent_iface": "pillow_hole_a",
                  "verify_align": {"child_iface": "mount_b", "parent_iface": "pillow_hole_b"}}},
    ],
    "checks": [
        {"kind": "bore_fit", "pin": "motor", "bore": "coupler", "fit_class": "H7/g6", "basic_size_mm": 5.0},
        {"kind": "bore_fit", "pin": "drive_shaft", "bore": "coupler", "fit_class": "H7/g6", "basic_size_mm": 8.0},
        {"kind": "bore_fit", "pin": "drive_shaft", "bore": "pillow_block", "fit_class": "H7/g6", "basic_size_mm": 8.0},
        {"kind": "interface_conformance", "part": "motor_bracket", "type": "nema17_face@1", "iface": "nema17_face"},
    ],
}
json.dump(manifest, open(f"{W}/spec/manifest.json", "w"), indent=2)
print(json.dumps(world_env, indent=1))
