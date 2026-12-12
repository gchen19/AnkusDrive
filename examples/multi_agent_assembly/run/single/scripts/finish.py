import json, sys, shutil, os
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/single"
W = "run/single"
MAN = W + "/spec/manifest.json"
r = call(RUN, "render_views", {"handle": "assembly_1", "views": ["iso", "front"], "width": 1200, "height": 900})
os.makedirs(W + "/renders", exist_ok=True)
print("render err", r["is_error"], json.dumps(r["result"])[:400], r["images"])
out = {}
for img, v in zip(r["images"], ["iso", "front"]):
    dst = f"{W}/renders/drive_end_{v}.png"; shutil.copy(img, dst); out[v] = dst
print(out)
mat = {"base_plate": 2.70e-6, "motor_bracket": 2.70e-6, "pillow_block": 2.70e-6, "coupler": 2.70e-6,
       "drive_shaft": 7.85e-6, "motor": 2.0e-6}
boms = {d: call(RUN, "bom_extract", {"assembly": "assembly_1", "density": d})["result"] for d in set(mat.values())}
rows, total = [], 0.0
for comp, d in mat.items():
    for row in boms[d]:
        if comp in json.dumps(row):
            rows.append({"component": comp, "density": d, "volume_mm3": row["total_volume_mm3"], "mass_kg": row["total_mass_kg"]})
            total += row["total_mass_kg"]; break
    else:
        print("no row for", comp, boms[d][:1])
for x in rows: print(x)
print("TOTAL kg", round(total, 4))
json.dump({"rows": rows, "total_mass_kg": total}, open(W + "/spec/mass_rollup.json", "w"), indent=1)
print(json.dumps(call(RUN, "assembly_lock", {"manifest": MAN})["result"])[:600])
print(json.dumps(call(RUN, "assembly_lock_check", {"manifest": MAN})["result"])[:600])
