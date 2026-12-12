import json, sys
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/single"; W = "run/single"
order = ["base_plate", "motor_bracket", "pillow_block", "motor", "coupler", "drive_shaft"]  # manifest instance order
mat = {"base_plate": 2.70e-6, "motor_bracket": 2.70e-6, "pillow_block": 2.70e-6, "coupler": 2.70e-6,
       "drive_shaft": 7.85e-6, "motor": 2.0e-6}
boms = {d: call(RUN, "bom_extract", {"assembly": "assembly_1", "density": d})["result"] for d in set(mat.values())}
rows, total = [], 0.0
for i, comp in enumerate(order):
    row = boms[mat[comp]][i]
    rows.append({"component": comp, "density_kg_mm3": mat[comp], "volume_mm3": round(row["total_volume_mm3"], 1),
                 "mass_kg": round(row["total_mass_kg"], 4)})
    total += row["total_mass_kg"]
for x in rows: print(x)
print("TOTAL kg", round(total, 4))
json.dump({"rows": rows, "total_mass_kg": round(total, 4)}, open(W + "/spec/mass_rollup.json", "w"), indent=1)
