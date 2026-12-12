import json, sys
sys.path.insert(0, "<example>")
from bridge import call
RUN = "run/bridges/single"
h = {}
for n in ["base_plate","motor_bracket","pillow_block","motor","coupler","drive_shaft"]:
    r = call(RUN, "register_handle", {"object": n, "prefix": "lnk"})["result"]
    h[n] = r["handle"] if isinstance(r, dict) else None
    print(n, r if not isinstance(r, dict) else r.get("handle"))
for a, b in [("motor","coupler"),("drive_shaft","coupler"),("drive_shaft","pillow_block"),("motor","motor_bracket"),("coupler","motor_bracket")]:
    r = call(RUN, "min_clearance", {"a": h[a], "b": h[b]})["result"]
    print(a, b, json.dumps(r)[:300])
for n in h:
    r = call(RUN, "bounding_box", {"handle": h[n]})["result"]
    print(n, r.get("min"), r.get("max"))
