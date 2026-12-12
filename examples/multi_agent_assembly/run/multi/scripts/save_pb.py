import sys, json
sys.path.insert(0, "<example>")
from bridge import call
R = "run/bridges/builder_pillow_block"
r = call(R, "list_faces", {"handle": "body_1"})
res = r["result"]
faces = res if isinstance(res, list) else res.get("faces", res)
for f in faces:
    s = json.dumps(f)
    if "ylind" in s: print(s[:400])
r = call(R, "save_document", {"path": "run/multi/components/pillow_block.FCStd"})
print(r["is_error"], r["result"])
