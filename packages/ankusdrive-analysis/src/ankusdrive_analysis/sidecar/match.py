"""Bind a sidecar's names to the faces and solids a geometry kernel reports.

A backend (FreeCAD today) opens the STEP file and describes what it found; these pure
functions decide which faces and solids each name means. Nothing here guesses: a name
that resolves to no face, to more faces than it declares, or to a face whose STEP id and
fingerprint disagree is reported as a problem and left unbound.

A backend describes each face as a dict::

    {"index": <the backend's own handle, e.g. "Face3">,
     "kind": "planar" | "cylindrical" | ..., "area": mm2, "centroid": [x, y, z],
     "normal": [..] (planar, outward), "axis": [..] and "radius": mm (where they apply),
     "step_id": <ADVANCED_FACE entity number, when the backend can read it>,
     "body": <sidecar body id, when the backend has bound bodies>}

and each solid as ``{"index", "volume", "centroid", "step_id"?}``.

How a listed face binds (``regions.<name>.faces[]``):

* the backend reports STEP ids: the face with that ``step_id`` must also match the
  fingerprint, otherwise the two bindings disagree and the face is refused;
* the backend reports no STEP ids, or the entry has none: the fingerprint must match
  exactly one face.

A rule region (``rule`` + ``count``) must match exactly ``count`` faces."""
from __future__ import annotations

import math

from ._validate import tolerance


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v]


def _angle_deg(a, b, *, signed: bool = True) -> float:
    d = sum(x * y for x, y in zip(_unit(a), _unit(b)))
    if not signed:
        d = abs(d)
    return math.degrees(math.acos(max(-1.0, min(1.0, d))))


def _dist(a, b) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def mismatch(spec: dict, face: dict, tol: dict) -> str | None:
    """Why ``face`` does not meet ``spec`` (a fingerprint or a rule), or None if it does.

    Only the fields ``spec`` states are compared. A normal is compared with its sign
    (it points out of the solid); an axis is a line, so its sign does not matter."""
    if face.get("kind") != spec["kind"]:
        return f"kind {face.get('kind')!r}, not {spec['kind']!r}"
    if "area" in spec:
        if abs(face["area"] - spec["area"]) > tol["area_rel"] * spec["area"]:
            return f"area {face['area']:g}, not {spec['area']:g}"
    if "centroid" in spec:
        d = _dist(face["centroid"], spec["centroid"])
        if d > tol["length_mm"]:
            return f"centroid {d:g} mm away"
    for key, signed in (("normal", True), ("axis", False)):
        if key in spec:
            if face.get(key) is None:
                return f"has no {key}"
            a = _angle_deg(face[key], spec[key], signed=signed)
            if a > tol["angle_deg"]:
                return f"{key} {a:g} deg off"
    if "radius" in spec:
        if face.get("radius") is None:
            return "has no radius"
        if abs(face["radius"] - spec["radius"]) > tol["length_mm"]:
            return f"radius {face['radius']:g}, not {spec['radius']:g}"
    if "box" in spec:
        lo, hi = spec["box"]
        e = tol["length_mm"]
        if any(not (a - e <= c <= b + e) for c, a, b in zip(face["centroid"], lo, hi)):
            return "centroid outside the box"
    return None


def _near_misses(spec: dict, faces: list, tol: dict, n: int = 3) -> list[dict]:
    """The few faces of the right kind closest to where ``spec`` says, and why each fails."""
    same = [f for f in faces if f.get("kind") == spec["kind"]] or list(faces)
    if "centroid" in spec:
        same.sort(key=lambda f: _dist(f["centroid"], spec["centroid"]))
    return [{"index": f["index"], "why": mismatch(spec, f, tol)} for f in same[:n]]


def _in_body(faces: list, body: str | None) -> list:
    if body is None:
        return list(faces)
    return [f for f in faces if f.get("body") in (None, body)]


def resolve_regions(doc: dict, faces: list[dict]) -> dict:
    """Bind every region of a validated sidecar to faces.

    Returns ``{"ok", "regions": {name: {"faces": [index, ...], "bound_by": [...]}},
    "problems": [{"region", "problem", "detail", ...}]}``. A region with any problem is
    left out of ``regions`` entirely; ``ok`` is True only when every region bound."""
    tol = tolerance(doc)
    have_ids = any(f.get("step_id") is not None for f in faces)
    by_id = {f["step_id"]: f for f in faces if f.get("step_id") is not None}
    bound: dict = {}
    problems: list = []
    several = len(doc["geometry"]["bodies"]) > 1
    unknown = [f["index"] for f in faces if f.get("body") is None]
    for name, region in doc["regions"].items():
        if "body" in region and several and unknown:
            # With one body every face is on it; with several, a face whose body the
            # backend did not report could be on any of them, so refuse, never guess.
            problems.append({"region": name, "problem": "body_unknown",
                             "detail": f"the region is limited to body {region['body']!r}, "
                                       f"but {len(unknown)} face(s) carry no body "
                                       f"(first: {unknown[0]}); bind bodies first"})
            continue
        pool = _in_body(faces, region.get("body"))
        found, how, trouble = [], [], []
        if "faces" in region:
            for j, ref in enumerate(region["faces"]):
                fp = ref["fingerprint"]
                where = {"region": name, "face": j}
                if have_ids and "step_id" in ref:
                    face = by_id.get(ref["step_id"])
                    if face is None:
                        trouble.append({**where, "problem": "step_id_missing",
                                        "detail": f"no face has STEP id #{ref['step_id']}"})
                        continue
                    if face not in pool:
                        trouble.append({**where, "problem": "wrong_body",
                                        "detail": f"STEP id #{ref['step_id']} is "
                                                  f"{face['index']}, on body "
                                                  f"{face.get('body')!r}, not "
                                                  f"{region['body']!r}"})
                        continue
                    why = mismatch(fp, face, tol)
                    if why:
                        trouble.append({**where, "problem": "step_id_fingerprint_disagree",
                                        "detail": f"STEP id #{ref['step_id']} is "
                                                  f"{face['index']}, whose {why}"})
                        continue
                    found.append(face["index"])
                    how.append("step_id+fingerprint")
                    continue
                hits = [f for f in pool if mismatch(fp, f, tol) is None]
                if len(hits) == 1:
                    found.append(hits[0]["index"])
                    how.append("fingerprint")
                elif not hits:
                    trouble.append({**where, "problem": "no_match",
                                    "detail": "no face matches the fingerprint",
                                    "near": _near_misses(fp, pool, tol)})
                else:
                    trouble.append({**where, "problem": "ambiguous",
                                    "detail": f"{len(hits)} faces match the fingerprint; "
                                              "add its step_id to tell them apart",
                                    "candidates": [f["index"] for f in hits]})
            dup = sorted({str(i) for i in found if found.count(i) > 1})
            if dup:
                trouble.append({"region": name, "problem": "duplicate",
                                "detail": f"{', '.join(dup)} is bound by two entries"})
        else:
            rule = region["rule"]
            hits = [f for f in pool if mismatch(rule, f, tol) is None]
            if "extreme" in rule and hits:
                along = _unit(rule.get("along") or rule["normal"])
                score = {id(f): sum(c * a for c, a in zip(f["centroid"], along)) for f in hits}
                best = (max if rule["extreme"] == "max" else min)(score.values())
                hits = [f for f in hits if abs(score[id(f)] - best) <= tol["length_mm"]]
            if len(hits) == region["count"]:
                found = [f["index"] for f in hits]
                how = ["rule"] * len(found)
            else:
                trouble.append({"region": name, "problem": "count_mismatch",
                                "detail": f"the rule matches {len(hits)} faces; "
                                          f"the sidecar says {region['count']}",
                                "candidates": [f["index"] for f in hits]})
        if trouble:
            problems.extend(trouble)
        else:
            bound[name] = {"faces": found, "bound_by": how}
    return {"ok": not problems, "regions": bound, "problems": problems}


def resolve_bodies(doc: dict, solids: list[dict]) -> dict:
    """Bind each body of a validated sidecar to one solid, checking volume and centroid.

    Every solid in the file must be claimed by a body (a solid with no body has no
    material), and no solid by two. Returns ``{"ok", "bodies": {id: index},
    "problems": [...]}``."""
    tol = tolerance(doc)
    have_ids = any(s.get("step_id") is not None for s in solids)

    def why_not(body, solid):
        dv = abs(solid["volume"] - body["volume_mm3"])
        if dv > tol["volume_rel"] * body["volume_mm3"]:
            return f"volume {solid['volume']:g} mm3, not {body['volume_mm3']:g}"
        d = _dist(solid["centroid"], body["centroid"])
        if d > tol["length_mm"]:
            return f"centroid {d:g} mm away"
        return None

    bound, problems = {}, []
    for body in doc["geometry"]["bodies"]:
        if have_ids and "step_id" in body:
            hits = [s for s in solids if s.get("step_id") == body["step_id"]]
            if not hits:
                problems.append({"body": body["id"], "problem": "step_id_missing",
                                 "detail": f"no solid has STEP id #{body['step_id']}"})
                continue
            why = why_not(body, hits[0])
            if why:
                problems.append({"body": body["id"], "problem": "geometry_changed",
                                 "detail": f"solid #{body['step_id']} has {why}"})
                continue
            bound[body["id"]] = hits[0]["index"]
            continue
        hits = [s for s in solids if why_not(body, s) is None]
        if len(hits) == 1:
            bound[body["id"]] = hits[0]["index"]
        elif not hits:
            near = sorted(solids, key=lambda s: _dist(s["centroid"], body["centroid"]))[:2]
            problems.append({"body": body["id"], "problem": "no_match",
                             "detail": "no solid has this body's volume and centroid",
                             "near": [{"index": s["index"], "why": why_not(body, s)}
                                      for s in near]})
        else:
            problems.append({"body": body["id"], "problem": "ambiguous",
                             "detail": f"{len(hits)} solids match; add the body's step_id",
                             "candidates": [s["index"] for s in hits]})
    taken = list(bound.values())
    for idx in sorted({str(i) for i in taken if taken.count(i) > 1}):
        problems.append({"problem": "solid_claimed_twice",
                         "detail": f"solid {idx} is bound by two bodies"})
    if not problems:
        for s in solids:
            if s["index"] not in taken:
                problems.append({"problem": "unclaimed_solid",
                                 "detail": f"solid {s['index']} has no body, so no material"})
    return {"ok": not problems, "bodies": bound, "problems": problems}
