import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R = "run/bridges/builder_pillow_block"
def c(t, a, n=1500):
    r = call(R, t, a)
    print(t, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:n])
    return r["result"]
src = open("/tmp/builder_pillow_block.md").read()
brief = json.loads(src.split("```json")[1].split("```")[0])
B = "body_1"
c("get_object", {"handle": B}, 800)
c("bounding_box", {"handle": B})
c("check_shape", {"handle": B})
c("query_faces", {"handle": B, "predicate": {"type": "cylinder"}}, 3000)
for name, f in brief["interfaces"].items():
    c("publish_interface", {"handle": B, "name": name, "frame": {"origin": f["origin"], "z_axis": f["z_axis"], "x_axis": f["x_axis"]}}, 300)
c("component_contract_check", {"handle": B, "brief": brief}, 3000)
