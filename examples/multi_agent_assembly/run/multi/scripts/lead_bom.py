import sys, json
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/lead_assemble"
M = "run/multi/spec/manifest.json"
mat = {"base_plate": 2.70e-6, "motor_bracket": 2.70e-6, "coupler": 2.70e-6, "pillow_block": 2.70e-6,
       "drive_shaft": 7.85e-6, "motor": 2.0e-6}
rows = {}
for d in sorted(set(mat.values())):
    r = call(RUN, "bom_extract", {"assembly": "assembly_1", "density": d})
    for row in r["result"]:
        if mat.get(row["part"]) == d:
            rows[row["part"]] = row
tot = 0
for p, row in rows.items():
    print(p, row["count"], round(row["total_volume_mm3"]), round(row["total_mass_kg"], 4)); tot += row["total_mass_kg"]
print("TOTAL kg", round(tot, 4))
for t in ("assembly_lock", "assembly_lock_check"):
    r = call(RUN, t, {"manifest": M})
    print(t, "ERR" if r["is_error"] else "ok", json.dumps(r["result"], default=str)[:1500])
