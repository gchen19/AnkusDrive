import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R="run/bridges/builder_drive_shaft"
brief=json.load(open("run/multi/scripts/drive_shaft_brief.json"))
def c(t,a):
    r=call(R,t,a); print(t, "ERR" if r["is_error"] else "", json.dumps(r["result"])[:1500]); return r["result"]
c("check_shape",{"handle":"body_1"})
c("bounding_box",{"handle":"body_1","tight":True})
c("list_faces",{"handle":"body_1"})
c("publish_interface",{"handle":"body_1","name":"coupler_end","frame":{"origin":[0.0,0.0,0.0],"z_axis":[0,0,1],"x_axis":[1,0,0]}})
c("component_contract_check",{"handle":"body_1","brief":brief})
