import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/lead_assemble"
M = "run/multi/spec/manifest.json"
def show(r, n=3000):
    print(r["tool"], "ERR" if r["is_error"] else "ok", json.dumps(r["result"], default=str)[:n], r.get("images"))
for s in (5.0, 8.0):
    show(call(RUN, "fit_class", {"basic_size": s, "fit": "H7/g6"}))
show(call(RUN, "render_views", {"handle": "assembly_1", "views": ["iso", "front"], "width": 1200, "height": 900}))
dens = {"base_plate": 2.70e-6, "motor_bracket": 2.70e-6, "coupler": 2.70e-6, "pillow_block": 2.70e-6,
        "drive_shaft": 7.85e-6, "motor": 2.0e-6}
bom = call(RUN, "bom_extract", {"assembly": "assembly_1"})
show(bom)
