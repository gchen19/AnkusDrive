import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN="run/bridges/builder_coupler"
def c(tool, args, n=3000):
    r = call(RUN, tool, args)
    print(tool, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:n])
    return r["result"]
brief = json.load(open("run/multi/scripts/coupler_brief.json"))
c("bounding_box", {"handle": "body_1", "tight": True}, 400)
for name, f in brief["interfaces"].items():
    c("publish_interface", {"handle": "body_1", "name": name, "frame": {"origin": f["origin"], "z_axis": f["z_axis"], "x_axis": f["x_axis"]}}, 300)
c("component_contract_check", {"handle": "body_1", "brief": brief})
c("save_document", {"path": brief["output"]}, 400)
