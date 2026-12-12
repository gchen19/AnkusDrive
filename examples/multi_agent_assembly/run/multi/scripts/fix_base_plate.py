import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/builder_base_plate"
def c(tool, args):
    r = call(RUN, tool, args)
    s = json.dumps(r["result"])
    print(tool, "ERR" if (r["is_error"] or "Error executing" in s) else "ok", s[:700])
    return r["result"]
c("list_objects", {})
c("pocket", {"sketch": "sketch_3", "length": 8.0, "direction": "into_body", "name": "TapHolesCut"})
c("list_objects", {})
