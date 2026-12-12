import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/builder_base_plate"
brief = json.load(open("run/multi/scripts/base_plate_brief.json"))
def c(tool, args):
    r = call(RUN, tool, args)
    print(tool, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:600])
    if r["is_error"]: sys.exit(1)
    return r["result"]
def unwrap(r):
    if isinstance(r, str):
        try: return json.loads(r)
        except Exception: return r
    return r
c("new_document", {"name": "base_plate"})
body = unwrap(c("make_body", {"name": "Body"}))["handle"]
sk = unwrap(c("make_sketch", {"body": body, "plane": "XY", "name": "PlateSketch"}))["handle"]
pts = [(0,-40),(200,-40),(200,40),(0,40)]
c("add_sketch_geometry", {"sketch": sk, "items": [{"type":"line","start":list(pts[i]),"end":list(pts[(i+1)%4])} for i in range(4)]})
c("close_sketch", {"sketch": sk})
c("pad", {"sketch": sk, "length": 8.0, "name": "Plate"})
sk2 = unwrap(c("make_sketch", {"body": body, "plane": "XY", "name": "MountHoles"}))["handle"]
c("add_sketch_geometry", {"sketch": sk2, "items": [{"type":"circle","center":[x,y],"radius":2.75} for x,y in [(8,-32),(8,32),(192,-32),(192,32)]]})
c("close_sketch", {"sketch": sk2})
c("pocket", {"sketch": sk2, "through": "wall", "name": "MountHolesCut"})
sk3 = unwrap(c("make_sketch", {"body": body, "plane": "XY", "name": "TapHoles"}))["handle"]
c("add_sketch_geometry", {"sketch": sk3, "items": [{"type":"circle","center":[x,y],"radius":1.65} for x,y in [(70,-17),(70,17),(140,-22),(140,22)]]})
c("close_sketch", {"sketch": sk3})
c("pocket", {"sketch": sk3, "through": "wall", "name": "TapHolesCut"})
for name, f in brief["interfaces"].items():
    c("publish_interface", {"handle": body, "name": name, "frame": {"origin": f["origin"], "z_axis": f["z_axis"], "x_axis": f["x_axis"]}})
c("check_shape", {"handle": body})
c("bounding_box", {"handle": body})
c("mass_properties", {"handle": body})
c("get_object", {"handle": body})
r = c("component_contract_check", {"handle": body, "brief": brief})
print(json.dumps(r, indent=1))
print("BODY", body)
