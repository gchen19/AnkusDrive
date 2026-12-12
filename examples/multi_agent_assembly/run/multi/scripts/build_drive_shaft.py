import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R="run/bridges/builder_drive_shaft"
brief=json.load(open("run/multi/scripts/drive_shaft_brief.json"))
def c(t,a):
    r=call(R,t,a); print(t, "ERR" if r["is_error"] else "", json.dumps(r["result"])[:700]); return r["result"]
c("new_document",{"name":"drive_shaft"})
b=c("make_body",{"name":"DriveShaft"})
bh=b["handle"] if isinstance(b,dict) else b
s=c("make_sketch",{"body":bh,"plane":"XY","name":"ShaftProfile"})
sh=s["handle"]
c("add_sketch_geometry",{"sketch":sh,"items":[{"type":"circle","center":[0,0],"radius":3.995}]})
c("close_sketch",{"sketch":sh})
p=c("pad",{"sketch":sh,"length":104.0,"name":"ShaftPad"})
ph=p["handle"] if isinstance(p,dict) and "handle" in p else None
print("pad handle",ph,"body",bh)
