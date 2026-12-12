import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R="run/bridges/builder_motor_bracket"
def c(t,a,n=1500):
    r=call(R,t,a); print(t, "ERR" if r["is_error"] else "", json.dumps(r["result"])[:n]); return r["result"]
B="body_1"
brief=json.load(open("run/multi/scripts_mb/brief.json"))
c("check_shape",{"handle":B})
c("bounding_box",{"handle":B})
c("list_faces",{"handle":B},6000)
c("get_object",{"handle":B},800)
for name,f in brief["interfaces"].items():
    c("publish_interface",{"handle":B,"name":name,"frame":{"origin":f["origin"],"z_axis":f["z_axis"],"x_axis":f["x_axis"]}},300)
c("component_contract_check",{"handle":B,"brief":brief},3000)
