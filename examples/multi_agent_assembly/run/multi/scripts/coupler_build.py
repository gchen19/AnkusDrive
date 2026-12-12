import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN="run/bridges/builder_coupler"
def c(tool, args):
    r = call(RUN, tool, args)
    print(tool, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:600])
    return r["result"]
c("new_document", {"name": "coupler"})
b = c("make_body", {"name": "Coupler"})
bh = b["handle"] if isinstance(b, dict) else b
s = c("make_sketch", {"body": bh, "plane": "XZ", "name": "Profile"})
sh = s["handle"]
pts = [(2.503,0),(10,0),(10,30),(4.004,30),(4.004,17),(2.503,17)]
items = [{"type":"line","start":list(pts[i]),"end":list(pts[(i+1)%len(pts)])} for i in range(len(pts))]
c("add_sketch_geometry", {"sketch": sh, "items": items})
c("close_sketch", {"sketch": sh})
rv = c("revolve", {"sketch": sh, "axis": "Z", "angle": 360, "name": "CouplerRev"})
