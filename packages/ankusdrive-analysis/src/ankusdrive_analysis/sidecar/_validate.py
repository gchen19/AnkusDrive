"""Validate a sidecar: the shape from ``schema.json``, then what a schema cannot say.

:func:`validate` never raises on a bad document; it returns every problem as
``{"path", "message"}`` so a caller can show them all at once. :func:`load` reads a file
and raises :class:`SidecarError` carrying that list."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

from . import _schema

FORMAT = "ankusdrive.sidecar/1"
SCHEMA_PATH = Path(__file__).with_name("schema.json")

#: The one unit each requirement quantity is stated in. A requirement names its unit
#: so the document reads on its own, and a wrong unit is refused rather than converted.
QUANTITY_UNITS = {
    "mass": "kg",
    "volume": "mm3",
    "max_von_mises": "MPa",
    "max_displacement": "mm",
    "min_safety_factor": "1",
    "first_mode": "Hz",
    "min_clearance": "mm",
}
#: Quantities that come from geometry alone, so they take no load case.
GEOMETRY_QUANTITIES = {"mass", "volume", "min_clearance"}

#: Defaults for the ``tolerance`` block; a sidecar overrides any of them.
DEFAULT_TOLERANCE = {
    "length_mm": 0.01,      # centroid distance, radius, box edges, extreme ties
    "area_rel": 1e-3,       # face area
    "angle_deg": 0.1,       # normal and axis directions
    "volume_rel": 1e-4,     # body volume
}


class SidecarError(ValueError):
    """A sidecar that cannot be used. ``problems`` lists every reason."""

    def __init__(self, problems: list[dict], where: str = "sidecar"):
        self.problems = problems
        lines = "; ".join(f"{p['path'] or '/'}: {p['message']}" for p in problems[:5])
        more = f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""
        super().__init__(f"{where} is not a valid {FORMAT}: {lines}{more}")


@lru_cache(maxsize=1)
def schema() -> dict:
    """The JSON Schema for this format, as published in ``schema.json``."""
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _checker() -> _schema.Checker:
    return _schema.Checker(schema())


def tolerance(doc: dict) -> dict:
    """The tolerances a sidecar asks for, defaults filled in."""
    return {**DEFAULT_TOLERANCE, **(doc.get("tolerance") or {})}


def _nonzero(v) -> bool:
    return math.sqrt(sum(c * c for c in v)) > 1e-12


def validate(doc) -> list[dict]:
    """Every problem with ``doc``, as ``[{"path", "message"}]``; empty when it is valid.

    Shape problems come first. Cross-reference checks run only on a document whose
    shape is right, since they would otherwise trip over the same mistakes again."""
    problems = [{"path": p, "message": m} for p, m in _checker().errors(doc)]
    if problems:
        return problems
    out: list[dict] = []

    def bad(path: str, message: str) -> None:
        out.append({"path": path, "message": message})

    bodies = doc["geometry"]["bodies"]
    body_ids = [b["id"] for b in bodies]
    for i, bid in enumerate(body_ids):
        if bid in body_ids[:i]:
            bad(f"/geometry/bodies/{i}/id", f"body id {bid!r} is used twice")
    step_ids = [b["step_id"] for b in bodies if "step_id" in b]
    if len(step_ids) != len(set(step_ids)):
        bad("/geometry/bodies", "two bodies name the same step_id")
    for i, b in enumerate(bodies):
        if isinstance(b["material"], str):
            _check_library_material(b["material"], f"/geometry/bodies/{i}/material", bad)

    regions = doc["regions"]
    for name, region in regions.items():
        base = f"/regions/{name}"
        if "body" in region and region["body"] not in body_ids:
            bad(f"{base}/body", f"no body named {region['body']!r}")
        if "faces" in region:
            ids = [f["step_id"] for f in region["faces"] if "step_id" in f]
            if len(ids) != len(set(ids)):
                bad(f"{base}/faces", "the same step_id is listed twice")
            for j, face in enumerate(region["faces"]):
                _check_directions(face["fingerprint"], f"{base}/faces/{j}/fingerprint", bad)
        else:
            rule = region["rule"]
            _check_directions(rule, f"{base}/rule", bad)
            if "extreme" in rule and "along" not in rule and "normal" not in rule:
                bad(f"{base}/rule", "extreme needs 'along' (or a 'normal' to measure along)")
            if "along" in rule and "extreme" not in rule:
                bad(f"{base}/rule/along", "'along' means nothing without 'extreme'")
            if "box" in rule and any(lo > hi for lo, hi in zip(*rule["box"])):
                bad(f"{base}/rule/box", "box is [min corner, max corner]; a min exceeds its max")

    def need_region(name: str, path: str) -> None:
        if name not in regions:
            bad(path, f"no region named {name!r}")

    cases = set()
    _unique_ids(doc.get("loads", []), "/loads", bad)
    for i, load in enumerate(doc.get("loads", [])):
        cases.add(load.get("load_case", "default"))
        if "region" in load:
            need_region(load["region"], f"/loads/{i}/region")
        if "body" in load and load["body"] not in body_ids:
            bad(f"/loads/{i}/body", f"no body named {load['body']!r}")
        for key in ("vector_N", "vector_Nmm", "acceleration_mm_s2"):
            if key in load and not _nonzero(load[key]):
                bad(f"/loads/{i}/{key}", "a zero vector applies nothing")
        if load.get("pressure_MPa") == 0:
            bad(f"/loads/{i}/pressure_MPa", "a zero pressure applies nothing")

    _unique_ids(doc.get("constraints", []), "/constraints", bad)
    for i, con in enumerate(doc.get("constraints", [])):
        base = f"/constraints/{i}"
        if con["type"] == "contact":
            a, b = con["regions"]
            for j, r in enumerate((a, b)):
                need_region(r, f"{base}/regions/{j}")
            if a == b:
                bad(f"{base}/regions", "a contact pair needs two different regions")
            if (con["behavior"] == "friction") != ("friction_coefficient" in con):
                bad(base, "friction_coefficient goes with behavior 'friction', and only there")
        else:
            need_region(con["region"], f"{base}/region")
        if con["type"] == "displacement" and not any(k in con for k in ("x_mm", "y_mm", "z_mm")):
            bad(base, "a displacement constraint sets at least one of x_mm, y_mm, z_mm")

    _unique_ids(doc.get("requirements", []), "/requirements", bad)
    for i, req in enumerate(doc.get("requirements", [])):
        base = f"/requirements/{i}"
        q = req["quantity"]
        if req["unit"] != QUANTITY_UNITS[q]:
            bad(f"{base}/unit", f"{q} is stated in {QUANTITY_UNITS[q]!r}, not {req['unit']!r}")
        if "region" in req:
            need_region(req["region"], f"{base}/region")
        if "body" in req and req["body"] not in body_ids:
            bad(f"{base}/body", f"no body named {req['body']!r}")
        if q in GEOMETRY_QUANTITIES and "load_case" in req:
            bad(f"{base}/load_case", f"{q} comes from geometry alone and takes no load case")
        elif (q not in GEOMETRY_QUANTITIES and req.get("load_case", "default") not in cases
              and not (q == "first_mode" and "load_case" not in req)):
            # a free-vibration mode needs no load; every other result comes from a case
            case = req.get("load_case", "default")
            hint = "" if "load_case" in req else " (a requirement with no load_case means 'default')"
            bad(f"{base}/load_case" if "load_case" in req else base,
                f"no load uses load case {case!r}{hint}")
    return out


def _unique_ids(items: list, base: str, bad) -> None:
    seen = set()
    for i, item in enumerate(items):
        if item["id"] in seen:
            bad(f"{base}/{i}/id", f"id {item['id']!r} is used twice")
        seen.add(item["id"])


def _check_directions(spec: dict, base: str, bad) -> None:
    for key in ("normal", "axis", "along"):
        if key in spec and not _nonzero(spec[key]):
            bad(f"{base}/{key}", "a direction cannot be the zero vector")


def _check_library_material(name: str, path: str, bad) -> None:
    from .. import materials
    try:
        materials.get(name)
    except materials.MaterialNotFound as exc:
        bad(path, f"not in the material library: {exc}")


def load(path) -> dict:
    """Read and validate a sidecar file; raise :class:`SidecarError` if it is unusable."""
    path = Path(path)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SidecarError([{"path": "", "message": f"cannot read {path.name}: {exc}"}],
                           where=str(path)) from exc
    problems = validate(doc)
    if problems:
        raise SidecarError(problems, where=str(path))
    return doc
