"""The analysis sidecar format, ankusdrive.sidecar/1 (issue #573, step 3).

``ankusdrive_analysis.sidecar`` defines a CAD-neutral file that sits beside a STEP file
and carries what STEP cannot: materials per body, named face regions, loads,
constraints and requirements. Two tiers, the second SKIPping without FreeCAD:

  * **static** (stdlib; ``jsonschema`` only for the parity checks, which skip without
    it) —
      - the schema is valid JSON Schema, the stdlib checker refuses a keyword it does
        not implement, and it agrees with ``jsonschema`` on the examples and on every
        broken document below;
      - each kind of broken document is refused with a path that points at the
        mistake, including the cross-references a schema cannot express;
      - the example STEP file regenerates byte for byte, both examples are locked to
        it, and every STEP id in them names the entity its fingerprint describes;
      - faces bind by STEP id and fingerprint together, or by fingerprint alone when
        the reader sees no STEP ids, and every way a binding can fail is refused
        rather than guessed: no match (with the near misses), two matches, the two
        bindings disagreeing, a rule matching the wrong count, a face listed twice;
      - bodies bind by volume and centroid; a changed, doubled or unclaimed solid is
        refused;
      - the hash lock, the requirement check (a missing result is never a pass), and
        the command line.
  * **live** (``freecadcmd``) — FreeCAD opens the example STEP file, and the faces and
    solids it reports resolve both examples exactly as the static tier predicts.

Run:  python3 tests/test_sidecar.py
"""
import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MEMBER_SRC = REPO / "packages" / "ankusdrive-analysis" / "src"
EXAMPLES = REPO / "packages" / "ankusdrive-analysis" / "examples" / "sidecar"
sys.path.insert(0, str(MEMBER_SRC))

from ankusdrive_analysis import sidecar as S  # noqa: E402
from ankusdrive_analysis.sidecar import _schema  # noqa: E402

try:
    import jsonschema
except ImportError:          # the fast lane installs only ruff + build
    jsonschema = None

_PASS = _FAIL = 0


def _check(name, ok, detail=""):
    global _PASS, _FAIL
    if ok:
        _PASS += 1
        print(f"  PASS  {name}")
    else:
        _FAIL += 1
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def _example(name="cantilever_block.sidecar.json"):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


# The block as a kernel reports it: 100 x 20 x 10 mm, corner at the origin. Index is
# the order FreeCAD lists the faces of this file in; the live tier checks the
# fingerprints, not the order.
def _faces(step_ids=False):
    rows = [
        ("Face1", 106, 200.0, [0, 10, 5], [-1, 0, 0]),
        ("Face2", 118, 200.0, [100, 10, 5], [1, 0, 0]),
        ("Face3", 130, 1000.0, [50, 0, 5], [0, -1, 0]),
        ("Face4", 142, 1000.0, [50, 20, 5], [0, 1, 0]),
        ("Face5", 154, 2000.0, [50, 10, 0], [0, 0, -1]),
        ("Face6", 166, 2000.0, [50, 10, 10], [0, 0, 1]),
    ]
    out = []
    for index, sid, area, c, n in rows:
        f = {"index": index, "kind": "planar", "area": area,
             "centroid": [float(v) for v in c], "normal": [float(v) for v in n]}
        if step_ids:
            f["step_id"] = sid
        out.append(f)
    return out


def _solids(step_ids=False):
    s = {"index": "Solid1", "volume": 20000.0, "centroid": [50.0, 10.0, 5.0]}
    if step_ids:
        s["step_id"] = 168
    return [s]


# --- the schema and its checker ------------------------------------------------------

def test_schema():
    schema = S.schema()
    _check("schema.json sits beside the module, where the wheel carries it",
           S.SCHEMA_PATH.name == "schema.json" and S.SCHEMA_PATH.parent.name == "sidecar")
    _check("the format string is the schema's own const",
           schema["properties"]["format"]["const"] == S.FORMAT == "ankusdrive.sidecar/1")
    _check("every requirement quantity has exactly one unit",
           set(schema["$defs"]["requirement"]["properties"]["quantity"]["enum"])
           == set(S.QUANTITY_UNITS))
    def doc_exists(rel):
        # each part of the path, folders included, with its exact case (#580 review)
        here = REPO / "docs"
        for part in rel.split("/"):
            if part not in os.listdir(here):
                return False
            here = here / part
        return here.is_file()

    doc_path = r"docs/((?:[\w.-]+/)*[\w.-]+\.md)"
    docs = re.findall(doc_path, schema["description"])
    _check("every docs path the schema names exists, with its exact case",
           docs and all(doc_exists(d) for d in docs), docs)
    src = REPO / "packages" / "ankusdrive-analysis" / "src"
    stale = [f"{p.relative_to(REPO)}: docs/{d}" for p in sorted(src.rglob("*.py"))
             for d in re.findall(doc_path, p.read_text(encoding="utf-8"))
             if not doc_exists(d)]
    _check("every docs path the package's code names exists, with its exact case",
           not stale, stale)
    bad = copy.deepcopy(schema)
    bad["$defs"]["vec3"]["uniqueItems"] = True
    try:
        _schema.Checker(bad)
        refused = False
    except ValueError as exc:
        refused = "uniqueItems" in str(exc)
    _check("the stdlib checker refuses a keyword it would otherwise skip", refused)
    if jsonschema is None:
        print("  SKIP  schema is valid draft 2020-12 (no jsonschema)")
        return
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
        ok, detail = True, ""
    except jsonschema.SchemaError as exc:
        ok, detail = False, str(exc)
    _check("schema.json is valid draft 2020-12 JSON Schema", ok, detail)


# Broken documents: (label, mutate(doc), path fragment, message fragment, schema-level).
# schema-level ones must fail jsonschema too; the rest are what a schema cannot say,
# so jsonschema must let them through (that is why validate() exists).
def _set(path, value):
    def f(doc):
        node = doc
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value
    return f


def _drop(path):
    def f(doc):
        node = doc
        for k in path[:-1]:
            node = node[k]
        del node[path[-1]]
    return f


def _do(*fs):
    def f(doc):
        for g in fs:
            g(doc)
    return f


BROKEN = [
    ("wrong format", _set(["format"], "ankusdrive.sidecar/2"), "/format", "must be", True),
    ("inches", _set(["length_unit"], "in"), "/length_unit", "must be", True),
    ("no regions", _drop(["regions"]), "", "'regions'", True),
    ("bad hash", _set(["geometry", "sha256"], "ABC"), "/geometry/sha256", "does not match",
     True),
    ("no bodies", _set(["geometry", "bodies"], []), "/geometry/bodies", "at least 1", True),
    ("2-D centroid", _set(["geometry", "bodies", 0, "centroid"], [1, 2]),
     "/geometry/bodies/0/centroid", "at least 3", True),
    ("negative area", _set(["regions", "root", "faces", 0, "fingerprint", "area"], -1),
     "/regions/root/faces/0/fingerprint/area", "> 0", True),
    ("unknown kind", _set(["regions", "root", "faces", 0, "fingerprint", "kind"], "nurbs"),
     "/regions/root/faces/0/fingerprint/kind", "one of", True),
    ("typo key", _set(["regions", "tip", "facez"], []), "/regions/tip", "", True),
    ("bad region name", _set(["regions", "9lives"], {"rule": {"kind": "planar"},
                                                     "count": 1}),
     "/regions/9lives", "does not match", True),
    ("rule without count", _set(["regions", "top"], {"rule": {"kind": "planar"}}),
     "/regions/top", "'count'", True),
    ("load of no type", _set(["loads", 0, "type"], "torque"), "/loads/0", "none of", True),
    ("force without vector", _drop(["loads", 0, "vector_N"]), "/loads/0", "'vector_N'",
     True),
    ("boolean limit", _set(["requirements", 0, "limit"], True),
     "/requirements/0/limit", "number", True),
    ("poisson 0.5", _set(["geometry", "bodies", 0, "material"],
                         {"name": "rubber", "youngs_modulus_MPa": 5,
                          "poisson_ratio": 0.5, "density_kg_m3": 1100}),
     "/geometry/bodies/0/material/poisson_ratio", "< 0.5", True),
    ("inline material with a name only",
     _set(["geometry", "bodies", 0, "material"], {"name": "MyAlloy"}),
     "/geometry/bodies/0/material", "youngs_modulus_MPa", True),
    # what a schema cannot say:
    ("dangling load region", _set(["loads", 0, "region"], "nowhere"),
     "/loads/0/region", "no region named", False),
    ("dangling constraint region", _set(["constraints", 0, "region"], "nowhere"),
     "/constraints/0/region", "no region named", False),
    ("region on no body", _set(["regions", "tip", "body"], "frame"),
     "/regions/tip/body", "no body named", False),
    ("duplicate load id", _set(["loads", 1, "id"], "tip_load"), "/loads/1/id", "twice",
     False),
    ("wrong unit", _set(["requirements", 1, "unit"], "psi"), "/requirements/1/unit",
     "'MPa'", False),
    ("mass with a load case", _set(["requirements", 0, "load_case"], "tip"),
     "/requirements/0/load_case", "geometry alone", False),
    ("unknown load case", _set(["requirements", 1, "load_case"], "crash"),
     "/requirements/1/load_case", "no load uses", False),
    ("unknown material", _set(["geometry", "bodies", 0, "material"], "Unobtainium"),
     "/geometry/bodies/0/material", "material library", False),
    ("zero normal", _set(["regions", "root", "faces", 0, "fingerprint", "normal"],
                         [0, 0, 0]),
     "/regions/root/faces/0/fingerprint/normal", "zero vector", False),
    ("zero force", _set(["loads", 0, "vector_N"], [0, 0, 0]), "/loads/0/vector_N",
     "applies nothing", False),
    ("zero pressure",
     _set(["loads", 0], {"id": "p", "type": "pressure", "region": "tip", "pressure_MPa": 0,
                         "load_case": "tip"}),
     "/loads/0/pressure_MPa", "applies nothing", False),
    ("requirement in a default case no load uses", _drop(["requirements", 1, "load_case"]),
     "/requirements/1", "no load_case means 'default'", False),
    ("friction without coefficient",
     _do(_set(["regions", "top", "body"], "block"),
         _set(["constraints", 0], {"id": "c", "type": "contact", "regions": ["top", "tip"],
                                   "behavior": "friction"})),
     "/constraints/0", "friction_coefficient", False),
    ("contact with itself",
     _set(["constraints", 0], {"id": "c", "type": "contact", "regions": ["top", "top"],
                               "behavior": "bonded"}),
     "/constraints/0/regions", "two different", False),
    ("empty displacement",
     _set(["constraints", 0], {"id": "d", "type": "displacement", "region": "root"}),
     "/constraints/0", "at least one", False),
    ("extreme with nothing to measure",
     _set(["regions", "top"], {"rule": {"kind": "cylindrical", "extreme": "max"},
                               "count": 1}),
     "/regions/top/rule", "along", False),
    ("inverted box",
     _set(["regions", "top"], {"rule": {"kind": "planar", "box": [[1, 0, 0], [0, 1, 1]]},
                               "count": 1}),
     "/regions/top/rule/box", "min exceeds", False),
]


def test_examples_and_broken():
    for name in ("cantilever_block.sidecar.json", "cantilever_block_rules.sidecar.json"):
        problems = S.validate(_example(name))
        _check(f"{name} is valid", not problems, problems)
        if jsonschema is not None:
            errs = list(jsonschema.Draft202012Validator(S.schema()).iter_errors(_example(name)))
            _check(f"{name} is valid to jsonschema too", not errs,
                   [e.message for e in errs][:3])
    for label, mutate, path, msg, schema_level in BROKEN:
        doc = _example()
        mutate(doc)
        problems = S.validate(doc)
        hit = [p for p in problems if p["path"].startswith(path) and msg in p["message"]]
        _check(f"refused: {label} ({path or '/'})", bool(hit), problems)
        if jsonschema is not None:
            js = list(jsonschema.Draft202012Validator(S.schema()).iter_errors(doc))
            if schema_level:
                _check(f"  jsonschema refuses it too: {label}", bool(js))
            else:
                _check(f"  jsonschema lets it through (only validate() sees it): {label}",
                       not js, [e.message for e in js][:2])
    try:
        S.load(EXAMPLES / "cantilever_block.step")
        raised = False
    except S.SidecarError as exc:
        raised = "cannot read" in str(exc)
    _check("load() on a file that is not JSON raises SidecarError", raised)


# --- the example STEP file -----------------------------------------------------------

def _make_block():
    spec = importlib.util.spec_from_file_location("make_block_step",
                                                  EXAMPLES / "make_block_step.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _step_entities(text):
    return {int(m.group(1)): m.group(2)
            for m in re.finditer(r"^#(\d+)=(.*);$", text, re.M)}


def _nums(s):
    return [float(x) for x in re.findall(r"-?\d+\.\d*(?:E[-+]?\d+)?", s)]


def test_example_step():
    step = EXAMPLES / "cantilever_block.step"
    text = step.read_text(encoding="ascii")
    _check("cantilever_block.step regenerates byte for byte from make_block_step.py",
           _make_block().build() == text)
    for name in ("cantilever_block.sidecar.json", "cantilever_block_rules.sidecar.json"):
        doc = _example(name)
        _check(f"{name} is locked to the STEP file beside it",
               S.check_step_file(doc, S.step_path(doc, EXAMPLES / name)) == [])
    ents = _step_entities(text)
    doc = _example()
    ok, why = True, []
    for rname, region in doc["regions"].items():
        for ref in region["faces"]:
            face = ents.get(ref["step_id"], "")
            m = re.match(r"ADVANCED_FACE\('',\(#\d+\),#(\d+),\.T\.\)", face)
            if not m:
                ok = False
                why.append(f"{rname}: #{ref['step_id']} is not an ADVANCED_FACE")
                continue
            place = re.match(r"PLANE\('',#(\d+)\)", ents[int(m.group(1))]).group(1)
            p, d, _ = (int(x) for x in re.findall(r"#(\d+)", ents[int(place)]))
            point, axis = _nums(ents[p]), _nums(ents[d])
            fp = ref["fingerprint"]
            on_plane = abs(sum((c - q) * a for c, q, a in zip(fp["centroid"], point, axis)))
            if axis != fp["normal"] or on_plane > 1e-9:
                ok = False
                why.append(f"{rname}: plane through {point} along {axis} is not {fp}")
    _check("every face STEP id in the example names the plane its fingerprint describes",
           ok, why)
    body = doc["geometry"]["bodies"][0]
    _check("the body's STEP id is the file's MANIFOLD_SOLID_BREP",
           ents.get(body["step_id"], "").startswith("MANIFOLD_SOLID_BREP("))
    tmp = Path(tempfile.mkdtemp())
    try:
        changed = tmp / "cantilever_block.step"
        changed.write_bytes(text.replace("100.", "101.", 1).encode("ascii"))
        problems = S.check_step_file(doc, changed)
        _check("an edited STEP file is refused by its hash",
               problems and problems[0]["path"] == "/geometry/sha256", problems)
        problems = S.check_step_file(doc, tmp / "gone.step")
        _check("a missing STEP file is refused", problems and "does not exist"
               in problems[0]["message"], problems)
    finally:
        shutil.rmtree(tmp)


# --- binding faces and bodies --------------------------------------------------------

def test_resolve_faces():
    doc = _example()
    r = S.resolve_regions(doc, _faces())
    _check("without STEP ids, every example region binds by its fingerprint",
           r["ok"] and r["regions"] == {
               "root": {"faces": ["Face1"], "bound_by": ["fingerprint"]},
               "tip": {"faces": ["Face2"], "bound_by": ["fingerprint"]},
               "top": {"faces": ["Face6"], "bound_by": ["fingerprint"]}}, r)
    r = S.resolve_regions(doc, _faces(step_ids=True))
    _check("with STEP ids, every face binds by STEP id and fingerprint together",
           r["ok"] and all(v["bound_by"] == ["step_id+fingerprint"]
                           for v in r["regions"].values()), r)
    rules = S.resolve_regions(_example("cantilever_block_rules.sidecar.json"), _faces())
    _check("the rule example binds root, tip, top and both long sides",
           rules["ok"] and rules["regions"]["long_sides"]["faces"] == ["Face3", "Face4"]
           and rules["regions"]["top"]["faces"] == ["Face6"], rules)

    # a tip face 0.5 mm further out: within no tolerance
    faces = _faces()
    faces[1]["centroid"] = [100.5, 10.0, 5.0]
    r = S.resolve_regions(doc, faces)
    p = [x for x in r["problems"] if x["region"] == "tip"]
    _check("a face that moved is refused, not bound to the nearest one",
           not r["ok"] and "tip" not in r["regions"] and p
           and p[0]["problem"] == "no_match", r)
    _check("  ... and the refusal shows the near miss and why it missed",
           p and p[0]["near"][0]["index"] == "Face2"
           and "centroid" in p[0]["near"][0]["why"], p)
    _check("  ... while the regions that did bind are still reported",
           set(r["regions"]) == {"root", "top"}, r["regions"])

    loose = copy.deepcopy(doc)
    loose["tolerance"] = {"length_mm": 30.0, "area_rel": 1.0, "angle_deg": 180.0}
    loose["regions"]["top"]["faces"][0].pop("step_id")
    r = S.resolve_regions(loose, _faces())
    p = [x for x in r["problems"] if x["region"] == "top"]
    _check("a fingerprint that fits two faces is refused as ambiguous",
           p and p[0]["problem"] == "ambiguous"
           and set(p[0]["candidates"]) >= {"Face6"} and len(p[0]["candidates"]) >= 2, r)
    r = S.resolve_regions(loose, _faces(step_ids=True))
    _check("  ... and the same fit with no STEP id is still ambiguous when ids exist",
           any(x["region"] == "top" and x["problem"] == "ambiguous" for x in r["problems"]),
           r)

    swapped = copy.deepcopy(doc)
    swapped["regions"]["root"]["faces"][0]["step_id"] = 118
    r = S.resolve_regions(swapped, _faces(step_ids=True))
    p = [x for x in r["problems"] if x["region"] == "root"]
    _check("a STEP id that names a different face than the fingerprint is refused",
           p and p[0]["problem"] == "step_id_fingerprint_disagree"
           and "Face2" in p[0]["detail"], r)
    _check("  ... though the fingerprint alone would have bound it",
           S.resolve_regions(swapped, _faces())["ok"])

    on_frame = copy.deepcopy(doc)
    on_frame["regions"]["root"]["body"] = "block"
    faces = _faces(step_ids=True)
    faces[0]["body"] = "frame"
    r = S.resolve_regions(on_frame, faces)
    _check("a face bound by STEP id must still be on the region's body",
           any(x["region"] == "root" and x["problem"] == "wrong_body"
               for x in r["problems"]), r)

    two = copy.deepcopy(doc)
    two["geometry"]["bodies"].append({**two["geometry"]["bodies"][0], "id": "frame"})
    two["regions"]["root"]["body"] = "block"
    for ids in (False, True):
        r = S.resolve_regions(two, _faces(step_ids=ids))
        _check(f"with two bodies, a region limited to one is refused when faces carry no "
               f"body ({'STEP ids' if ids else 'fingerprints'})",
               any(x["region"] == "root" and x["problem"] == "body_unknown"
                   for x in r["problems"]) and "root" not in r["regions"], r)
    tagged = _faces(step_ids=True)
    for f in tagged:
        f["body"] = "block"
    _check("  ... and binds once the backend reports each face's body",
           S.resolve_regions(two, tagged)["ok"])
    one = copy.deepcopy(doc)
    one["regions"]["root"]["body"] = "block"
    _check("with one body, faces with no body still bind (every face is on it)",
           S.resolve_regions(one, _faces())["ok"])

    gone = copy.deepcopy(doc)
    gone["regions"]["root"]["faces"][0]["step_id"] = 999
    r = S.resolve_regions(gone, _faces(step_ids=True))
    _check("a STEP id no face has is refused",
           any(x["problem"] == "step_id_missing" for x in r["problems"]), r)

    twice = copy.deepcopy(doc)
    twice["regions"]["root"]["faces"].append(
        {"fingerprint": twice["regions"]["root"]["faces"][0]["fingerprint"]})
    r = S.resolve_regions(twice, _faces())
    _check("a face listed twice in one region is refused",
           any(x["problem"] == "duplicate" for x in r["problems"]), r)

    rules = _example("cantilever_block_rules.sidecar.json")
    rules["regions"]["long_sides"]["count"] = 3
    r = S.resolve_regions(rules, _faces())
    p = [x for x in r["problems"] if x["region"] == "long_sides"]
    _check("a rule that matches a different number of faces than it declares is refused",
           p and p[0]["problem"] == "count_mismatch" and p[0]["candidates"]
           == ["Face3", "Face4"], r)
    rules["regions"]["long_sides"]["count"] = 2
    rules["regions"]["bottom"] = {"rule": {"kind": "planar", "along": [0, 0, 1],
                                           "extreme": "min"}, "count": 1}
    r = S.resolve_regions(rules, _faces())
    _check("extreme min along +Z picks the bottom face",
           r["ok"] and r["regions"]["bottom"]["faces"] == ["Face5"], r)
    rules["regions"]["bottom"]["rule"]["kind"] = "cylindrical"
    r = S.resolve_regions(rules, _faces())
    _check("a rule that matches nothing is refused (count 0 of 1)",
           any(x["region"] == "bottom" and x["problem"] == "count_mismatch"
               and x["candidates"] == [] for x in r["problems"]), r)

    flipped = _faces()
    flipped[5]["normal"] = [0.0, 0.0, -1.0]
    r = S.resolve_regions(doc, flipped)
    _check("a normal is compared with its sign (an inward normal is a different face)",
           any(x["region"] == "top" for x in r["problems"]), r)
    cyl = {"kind": "cylindrical", "area": 100.0, "centroid": [0.0, 0.0, 0.0],
           "axis": [0.0, 0.0, 1.0], "radius": 2.0}
    face = dict(cyl, index="Face9", axis=[0.0, 0.0, -1.0])
    _check("an axis is a line: its sign does not matter",
           S.mismatch(cyl, face, S.tolerance({})) is None)
    _check("  ... but its radius does",
           "radius" in (S.mismatch(cyl, dict(face, radius=2.5), S.tolerance({})) or ""))


def test_resolve_bodies():
    doc = _example()
    for ids in (False, True):
        r = S.resolve_bodies(doc, _solids(step_ids=ids))
        _check(f"the block binds to its solid ({'with' if ids else 'without'} STEP ids)",
               r["ok"] and r["bodies"] == {"block": "Solid1"}, r)
    grown = [dict(_solids()[0], volume=20400.0)]
    r = S.resolve_bodies(doc, grown)
    _check("a solid whose volume changed is refused",
           not r["ok"] and r["problems"][0]["problem"] == "no_match"
           and "volume" in r["problems"][0]["near"][0]["why"], r)
    r = S.resolve_bodies(doc, [dict(_solids(True)[0], volume=20400.0)])
    _check("  ... also when its STEP id still matches",
           r["problems"] and r["problems"][0]["problem"] == "geometry_changed", r)
    r = S.resolve_bodies(doc, _solids() + [dict(_solids()[0], index="Solid2")])
    _check("two solids that both fit one body are refused as ambiguous",
           r["problems"] and r["problems"][0]["problem"] == "ambiguous", r)
    other = {"index": "Solid2", "volume": 500.0, "centroid": [0.0, 0.0, 50.0]}
    r = S.resolve_bodies(doc, _solids() + [other])
    _check("a solid no body claims is refused (it would have no material)",
           not r["ok"] and r["problems"][0]["problem"] == "unclaimed_solid", r)


# --- requirements and the command line -----------------------------------------------

def test_requirements():
    doc = _example()
    rows = S.check_requirements(doc, [
        {"quantity": "mass", "value": 0.054, "body": "block"},
        {"quantity": "max_von_mises", "value": 131.0, "load_case": "tip"},
        {"quantity": "max_von_mises", "value": 60.0},              # the default case
    ])
    by = {r["id"]: r for r in rows}
    _check("a result under a <= limit passes, with its margin",
           by["REQ-MASS-01"]["passed"] is True
           and abs(by["REQ-MASS-01"]["margin"] - 0.006) < 1e-12, by["REQ-MASS-01"])
    _check("a result over the limit fails, in its own load case only",
           by["REQ-STR-01"]["passed"] is False and by["REQ-STR-01"]["value"] == 131.0,
           by["REQ-STR-01"])
    _check("a requirement no result answers is not a pass",
           by["REQ-DEF-01"]["passed"] is None and by["REQ-DEF-01"]["value"] is None,
           by["REQ-DEF-01"])
    rows = S.check_requirements(doc, [
        {"quantity": "max_von_mises", "value": 250.0, "load_case": "tip"},
        {"quantity": "max_von_mises", "value": 110.0, "load_case": "tip"}])
    r = [x for x in rows if x["id"] == "REQ-STR-01"][0]
    _check("two results for one requirement: the worse one is checked, not the last",
           r["passed"] is False and r["value"] == 250.0 and r["results"] == 2, r)
    rules = _example("cantilever_block_rules.sidecar.json")
    rows = S.check_requirements(rules, [{"quantity": "min_safety_factor", "value": 1.5}])
    _check("a >= requirement fails below its limit",
           rows[0]["passed"] is False and rows[0]["margin"] == -0.5, rows)


def test_cli():
    env = dict(os.environ, PYTHONPATH=str(MEMBER_SRC))
    files = sorted(str(p) for p in EXAMPLES.glob("*.sidecar.json"))
    run = subprocess.run([sys.executable, "-m", "ankusdrive_analysis.sidecar", *files],
                         capture_output=True, text=True, env=env)
    _check("python -m ankusdrive_analysis.sidecar passes both examples",
           run.returncode == 0 and run.stdout.count("STEP hash matches") == 2,
           run.stdout + run.stderr)
    tmp = Path(tempfile.mkdtemp())
    try:
        doc = _example()
        doc["loads"][0]["region"] = "nowhere"
        bad = tmp / "bad.sidecar.json"
        bad.write_text(json.dumps(doc), encoding="utf-8")
        run = subprocess.run([sys.executable, "-m", "ankusdrive_analysis.sidecar", str(bad),
                              "--no-step"], capture_output=True, text=True, env=env)
        _check("  ... and fails a broken one, naming the problem",
               run.returncode == 1 and "/loads/0/region" in run.stdout, run.stdout)
    finally:
        shutil.rmtree(tmp)


def test_no_cad_imports():
    pkg = MEMBER_SRC / "ankusdrive_analysis" / "sidecar"
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(pkg.glob("*.py")))
    _check("the sidecar code imports neither FreeCAD nor ankusdrive",
           not re.search(r"^\s*(import|from)\s+(FreeCAD|Part|ankusdrive)\b", text, re.M))


# --- live: FreeCAD opens the example -------------------------------------------------

_PROBE = r'''
import json, os, sys
sys.path.insert(0, os.environ["PROBE_SRC"])
import Part
from ankusdrive_analysis import sidecar as S

KINDS = {"Plane": "planar", "Cylinder": "cylindrical", "Cone": "conical",
         "Sphere": "spherical", "Toroid": "toroidal"}
shape = Part.read(os.environ["PROBE_STEP"])
faces = []
for i, f in enumerate(shape.Faces, 1):
    u0, u1, v0, v1 = f.ParameterRange
    d = {"index": "Face%d" % i, "kind": KINDS.get(type(f.Surface).__name__, "other"),
         "area": f.Area, "centroid": list(f.CenterOfMass)}
    if d["kind"] == "planar":
        d["normal"] = list(f.normalAt((u0 + u1) / 2, (v0 + v1) / 2))
    faces.append(d)
solids = [{"index": "Solid%d" % i, "volume": s.Volume, "centroid": list(s.CenterOfMass)}
          for i, s in enumerate(shape.Solids, 1)]
out = {"valid": shape.isValid(), "solids": len(shape.Solids), "faces": faces}
for name in sys.argv[1:]:
    doc = S.load(name)
    out[os.path.basename(name)] = {"regions": S.resolve_regions(doc, faces),
                                   "bodies": S.resolve_bodies(doc, solids)}
print("PROBE " + json.dumps(out))
'''


def test_live_freecad():
    exe = os.environ.get("ANKUSDRIVE_FREECADCMD") or shutil.which("freecadcmd") \
        or shutil.which("FreeCADCmd")
    if not exe:
        print("  SKIP  live: FreeCAD resolves the example sidecars (no freecadcmd)")
        return
    tmp = Path(tempfile.mkdtemp())
    try:
        probe = tmp / "probe.py"
        probe.write_text(_PROBE, encoding="utf-8")
        files = sorted(str(p) for p in EXAMPLES.glob("*.sidecar.json"))
        env = dict(os.environ, PROBE_SRC=str(MEMBER_SRC),
                   PROBE_STEP=str(EXAMPLES / "cantilever_block.step"))
        # freecadcmd runs a script with arguments only through -c; pass them via argv.
        code = ("import sys; sys.argv = [%r] + %r; exec(open(%r).read())"
                % (str(probe), files, str(probe)))
        try:
            run = subprocess.run([exe, "-c", code], capture_output=True, text=True,
                                 timeout=300, env=env, cwd=tmp)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _check("live: freecadcmd ran the probe", False, repr(exc))
            return
        log = run.stdout + run.stderr
        line = next((ln for ln in log.splitlines() if ln.startswith("PROBE ")), None)
        got = json.loads(line[6:]) if line else {}
        _check("live: FreeCAD reads the example STEP as one valid solid with six faces",
               got.get("valid") is True and got.get("solids") == 1
               and len(got.get("faces", [])) == 6, log[-2000:])
        for name in ("cantilever_block.sidecar.json", "cantilever_block_rules.sidecar.json"):
            res = got.get(name, {})
            _check(f"live: {name} binds its body to the solid FreeCAD reads",
                   res.get("bodies", {}).get("ok") is True, res.get("bodies"))
            _check(f"live: every region of {name} binds to FreeCAD's faces",
                   res.get("regions", {}).get("ok") is True, res.get("regions"))
        by_centroid = {tuple(round(c, 6) for c in f["centroid"]): f
                       for f in got.get("faces", [])}
        want = {tuple(float(c) for c in f["centroid"]): f for f in _faces()}
        same = all(k in by_centroid and abs(by_centroid[k]["area"] - f["area"]) < 1e-6
                   and [round(n, 9) for n in by_centroid[k]["normal"]] == f["normal"]
                   for k, f in want.items())
        _check("live: FreeCAD's faces are the ones the static tier describes", same,
               got.get("faces"))
    finally:
        shutil.rmtree(tmp)


def main():
    tests = [("the schema", test_schema),
             ("valid and broken documents", test_examples_and_broken),
             ("the example STEP file", test_example_step),
             ("binding faces", test_resolve_faces),
             ("binding bodies", test_resolve_bodies),
             ("requirements", test_requirements),
             ("the command line", test_cli),
             ("no CAD imports", test_no_cad_imports),
             ("live", test_live_freecad)]
    for title, fn in tests:
        print(f"== {title} ==")
        try:
            fn()
        except Exception:
            _check(f"{title} ran without crashing", False, traceback.format_exc())
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
