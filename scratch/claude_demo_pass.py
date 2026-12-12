"""One design pass of the shelf-bracket demo (artifacts/claude_demo/), sent through
scratch/claude_demo_bridge.py.

Prompt given to Claude:
  Design a wall-mount shelf bracket in 6061-T6 aluminum: an L with 80 mm legs, 40 mm
  wide, a 4 mm inside fillet and two M5 clearance holes in the wall leg. Each bracket
  carries 250 N at the outer end of the shelf. Start at 3 mm thick to keep it light,
  check it with FEM, and thicken it only as much as needed for a safety factor of 2
  against yield. Tell me the final stress, deflection and weight.

These are the tool calls Claude chose for one pass, kept as a script so the pass can
be replayed. Claude picked each pass's thickness from the previous pass's result:
3 mm (297.7 MPa, SF 0.93) -> 4.5 mm from sigma ~ 1/t^2 (152.6 MPa, SF 1.81) -> 5 mm
from the refitted sigma ~ t^-1.65 (124.2 MPa, SF 2.22).

  python scratch/claude_demo_pass.py RUN_DIR THICKNESS_MM TAG
"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from claude_demo_bridge import call  # noqa: E402

RUN, t, tag, H = sys.argv[1], float(sys.argv[2]), sys.argv[3], 80


def c(tool, **a):
    d = call(RUN, tool, a)
    print(f"#{d['n']} {tool} ({d['elapsed_s']}s)")
    if d["is_error"]:
        raise SystemExit(d["result"])
    return d["result"]


def one(q):
    return q[0] if isinstance(q, list) else q


c("new_document", name=f"ShelfBracket_{tag}")
b = c("make_body", name="Bracket")["handle"]
s = c("make_sketch", body=b, plane="XZ", name="LProfile")["handle"]
c("add_sketch_geometry", sketch=s, items=[{"type": "line", "start": p, "end": q} for p, q in [
    ([0, 0], [t, 0]), ([t, 0], [t, H - t]), ([t, H - t], [80, H - t]), ([80, H - t], [80, H]), ([80, H], [0, H]), ([0, H], [0, 0])]])
c("close_sketch", sketch=s)
c("pad", sketch=s, length=40, name="Width")
s2 = c("make_sketch", body=b, plane="YZ", name="MountHoles")["handle"]
c("add_sketch_geometry", sketch=s2, items=[{"type": "circle", "center": [-20, 20], "radius": 2.75},
                                           {"type": "circle", "center": [-20, 55], "radius": 2.75}])
c("close_sketch", sketch=s2)
part = c("pocket", sketch=s2, through="wall", name="M5Clearance")["handle"]
e = [x for x in c("list_edges", handle=part) if x["kind"] == "line" and abs(x["length"] - 40) < 1e-6
     and abs(x["centroid"][0] - t) < 1e-6 and abs(x["centroid"][2] - (H - t)) < 1e-6]
part = c("partdesign_fillet", feature=part, edges=[e[0]["tag"]], radius=4, name="InsideFillet")["handle"]
c("check_shape", handle=part)
c("render_view", handle=part, view="iso", width=720, height=720)
back = one(c("query_faces", handle=part, predicate={"type": "planar", "normal_dir": [-1, 0, 0], "centroid_min": "x"}))
tip = one(c("query_faces", handle=part, predicate={"type": "planar", "normal_dir": [1, 0, 0], "centroid_max": "x"}))
vert = [x for x in c("list_edges", handle=part) if x["kind"] == "line" and abs(x["centroid"][0] - 80) < 1e-6
        and abs(x["length"] - t) < 1e-6][0]
mat = c("material_get", name="AL6061-T6")
an = c("fem_new_analysis", name="ShelfLoad")["handle"]
c("fem_set_solver", analysis=an, kind="ccx")
c("fem_set_material", analysis=an, body=part,
  material={k: mat[k] for k in ("YoungsModulus", "PoissonRatio", "Density")} | {"Name": "AL6061-T6"})
c("fem_add_constraint", analysis=an, kind="fixed", name="BoltedToWall", refs=[{"handle": part, "tag": back["tag"]}])
c("fem_add_constraint", analysis=an, kind="force", name="Shelf250N", refs=[{"handle": part, "tag": tip["tag"]}],
  force=250, direction={"handle": part, "edge": vert["tag"]}, reversed=True)
c("fem_mesh", analysis=an, body=part, char_length=2.5, element_order="2nd")
c("fem_run", analysis=an)
r = c("fem_results", analysis=an)
c("render_fem_results", analysis=an, field="vonmises", edges=False, width=800, height=600)
c("mass_properties", handle=part, density=2.70e-6)
print(json.dumps({k: r[k] for k in ("max_vonmises_mpa", "max_displacement_mm")}))
