import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN="run/bridges/builder_coupler"
def c(tool, args, n=1500):
    r = call(RUN, tool, args)
    print(tool, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:n])
    return r["result"]
c("bounding_box", {"handle": "body_1"})
c("check_shape", {"handle": "body_1"})
c("list_faces", {"handle": "body_1"}, 4000)
