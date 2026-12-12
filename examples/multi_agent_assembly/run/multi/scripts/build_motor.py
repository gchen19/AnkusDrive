import sys, json, re
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/builder_motor"
md = open("/tmp/builder_motor.md").read()
brief = json.loads(re.search(r"```json\n(.*?)```", md, re.S).group(1))
def c(tool, args):
    r = call(RUN, tool, args)
    print(tool, "ERR" if r["is_error"] else "ok", json.dumps(r["result"])[:600])
    if r["is_error"]: sys.exit(1)
    res = r["result"]
    if isinstance(res, str):
        try: res = json.loads(res)
        except Exception: pass
    return res
c("new_document", {"name": "motor"})
body = c("make_body", {"name": "Body"})["handle"]
s = lambda n: c("make_sketch", {"body": body, "plane": "XY", "name": n})["handle"]
h = 21.15
sk = s("BodySketch")
pts = [(-h,-h),(h,-h),(h,h),(-h,h)]
c("add_sketch_geometry", {"sketch": sk, "items": [{"type":"line","start":list(pts[i]),"end":list(pts[(i+1)%4])} for i in range(4)]})
c("close_sketch", {"sketch": sk})
c("pad", {"sketch": sk, "length": 40, "reversed": True, "name": "BodyPad"})
sk = s("BossSketch")
c("add_sketch_geometry", {"sketch": sk, "items": [{"type":"circle","center":[0,0],"radius":21.95/2}]})
c("close_sketch", {"sketch": sk})
c("pad", {"sketch": sk, "length": 2, "name": "BossPad"})
sk = s("ShaftSketch")
c("add_sketch_geometry", {"sketch": sk, "items": [{"type":"circle","center":[0,0],"radius":4.992/2}]})
c("close_sketch", {"sketch": sk})
c("pad", {"sketch": sk, "length": 24, "name": "ShaftPad"})
sk = s("HoleSketch")
c("add_sketch_geometry", {"sketch": sk, "items": [{"type":"circle","center":[x,y],"radius":1.25} for x,y in [(15.5,15.5),(-15.5,15.5),(-15.5,-15.5),(15.5,-15.5)]]})
c("close_sketch", {"sketch": sk})
c("pocket", {"sketch": sk, "length": 4, "direction": "into_body", "strict": True, "name": "HolePocket"})
for name, fr in brief["interfaces"].items():
    c("publish_interface", {"handle": body, "name": name, "frame": {k: fr[k] for k in ("origin","z_axis","x_axis")}})
c("check_shape", {"handle": body})
c("bounding_box", {"handle": body, "tight": True})
c("get_object", {"handle": body})
r = c("component_contract_check", {"handle": body, "brief": brief})
print(json.dumps(r, indent=1))
print("BODY", body)
