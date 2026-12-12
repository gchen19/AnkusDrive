import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/builder_base_plate"
brief = json.load(open("run/multi/scripts/base_plate_brief.json"))
def c(tool, args, n=900):
    r = call(RUN, tool, args)
    s = json.dumps(r["result"])
    print(tool, "ERR" if (r["is_error"] or "Error executing" in s) else "ok", s[:n])
    return r["result"]
c("check_shape", {"handle": "body_1"})
c("bounding_box", {"handle": "body_1"})
lf = c("list_faces", {"handle": "body_1"}, 200)
fs = lf if isinstance(lf, list) else lf.get("faces", lf)
for f in fs:
    print({k: f.get(k) for k in ("tag","type","surface","radius","center","axis","area","normal") if k in f})
c("get_object", {"handle": "body_1"}, 3000)
c("component_contract_check", {"handle": "body_1", "brief": brief}, 3000)
c("save_document", {"path": brief["output"]})
