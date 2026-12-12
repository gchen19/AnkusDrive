import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R="run/bridges/builder_motor_bracket"
def c(t,a):
    r=call(R,t,a)
    print(t, "ERR" if r["is_error"] else "", json.dumps(r["result"])[:600])
    if r["is_error"]: sys.exit(1)
    return r["result"]
def res(r):
    return r if isinstance(r,dict) else json.loads(r) if isinstance(r,str) else r
c("new_document",{"name":"motor_bracket"})
b=res(c("make_body",{"name":"Body"}))
B=b["handle"]
s=res(c("make_sketch",{"body":B,"plane":"XZ","name":"Profile"}))["handle"]
pts=[(0,0),(30,0),(30,6),(6,6),(6,65),(0,65)]
lines=[{"type":"line","start":list(pts[i]),"end":list(pts[(i+1)%len(pts)])} for i in range(len(pts))]
c("add_sketch_geometry",{"sketch":s,"items":lines})
c("close_sketch",{"sketch":s})
c("pad",{"sketch":s,"length":50,"symmetric":True,"name":"Pad"})
c("bounding_box",{"handle":B})
s2=res(c("make_sketch",{"body":B,"plane":"YZ","name":"MotorHoles"}))["handle"]
items=[{"type":"circle","center":[0,40],"radius":11.01}]+[{"type":"circle","center":[y,z],"radius":1.6} for y,z in [(-15.5,24.5),(15.5,24.5),(-15.5,55.5),(15.5,55.5)]]
c("add_sketch_geometry",{"sketch":s2,"items":items})
c("close_sketch",{"sketch":s2})
c("pocket",{"sketch":s2,"through":"wall","name":"MotorPocket","strict":True})
s3=res(c("make_sketch",{"body":B,"plane":"XY","name":"FlangeHoles"}))["handle"]
c("add_sketch_geometry",{"sketch":s3,"items":[{"type":"circle","center":[20,-17],"radius":2.25},{"type":"circle","center":[20,17],"radius":2.25}]})
c("close_sketch",{"sketch":s3})
c("pocket",{"sketch":s3,"through":"wall","name":"FlangePocket","strict":True})
c("check_shape",{"handle":B})
c("bounding_box",{"handle":B})
c("mass_properties",{"handle":B})
print("BODY",B)
