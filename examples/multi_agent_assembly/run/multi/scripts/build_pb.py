import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R = "run/bridges/builder_pillow_block"
def c(t, a):
    r = call(R, t, a)
    print(t, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:600])
    if r["is_error"]: sys.exit(1)
    return r["result"]
def h(res):
    if isinstance(res, dict): return res.get("handle") or res
    return res
c("new_document", {"name": "pillow_block"})
body = c("make_body", {"name": "PillowBlock"})["handle"]
sk = c("make_sketch", {"body": body, "plane": "YZ", "name": "Profile"})["handle"]
pts = [(-30,0),(30,0),(30,10),(15,10),(15,54),(-15,54),(-15,10),(-30,10)]
items = [{"type":"line","start":list(pts[i]),"end":list(pts[(i+1)%len(pts)])} for i in range(len(pts))]
items.append({"type":"circle","center":[0,40],"radius":4.004})
c("add_sketch_geometry", {"sketch": sk, "items": items})
c("close_sketch", {"sketch": sk})
pad = c("pad", {"sketch": sk, "length": 20, "symmetric": True, "name": "Pad"})["handle"]
sk2 = c("make_sketch", {"body": body, "plane": "XY", "name": "BoltHoles"})["handle"]
c("add_sketch_geometry", {"sketch": sk2, "items": [
  {"type":"circle","center":[0,-22],"radius":2.25},
  {"type":"circle","center":[0,22],"radius":2.25}]})
c("close_sketch", {"sketch": sk2})
pk = c("pocket", {"sketch": sk2, "through_all": True, "direction": "into_body", "name": "BoltHoles_Pocket"})
print("BODY", body)
