"""File and result checks: the STEP file is the one the sidecar was written for, and
the results meet the stated requirements."""
from __future__ import annotations

import hashlib
from pathlib import Path

from ._validate import GEOMETRY_QUANTITIES


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def step_path(doc: dict, sidecar_path) -> Path:
    """Where the sidecar's STEP file is: ``geometry.file``, relative to the sidecar."""
    p = Path(doc["geometry"]["file"])
    return p if p.is_absolute() else Path(sidecar_path).parent / p


def check_step_file(doc: dict, path) -> list[dict]:
    """Problems with using ``path`` as this sidecar's STEP file; empty when it is the one.

    The hash is the lock: a STEP file re-exported after any edit, however small, gets a
    new hash, and the sidecar's face fingerprints may no longer describe it."""
    path = Path(path)
    if not path.is_file():
        return [{"path": "/geometry/file", "message": f"{path} does not exist"}]
    got = sha256_file(path)
    if got != doc["geometry"]["sha256"]:
        return [{"path": "/geometry/sha256",
                 "message": f"{path.name} has SHA-256 {got}, but the sidecar was written "
                            f"for {doc['geometry']['sha256']}; export a new sidecar with "
                            "the STEP file"}]
    return []


def check_requirements(doc: dict, results: list[dict]) -> list[dict]:
    """Compare results with the sidecar's requirements.

    ``results`` holds ``{"quantity", "value", "region"?, "body"?, "load_case"?}`` rows,
    in the units of :data:`QUANTITY_UNITS`. A requirement takes the row with the same
    quantity, region, body and load case (a row without a load case is case
    ``"default"``). Returns one row per requirement: ``{"id", "quantity", "unit",
    "comparison", "limit", "value", "passed", "margin"}``, where ``passed`` is None and
    ``value`` is None when no result answers it — never silently a pass. When several rows answer one
    requirement, the worst of them is the value checked (the largest against a ``<=``
    limit, the smallest against ``>=``), and ``results`` says how many there were."""
    def key(row, geometric):
        case = None if geometric else row.get("load_case", "default")
        return (row["quantity"], row.get("region"), row.get("body"), case)

    table: dict = {}
    for row in results:
        table.setdefault(key(row, row["quantity"] in GEOMETRY_QUANTITIES), []).append(
            row["value"])
    out = []
    for req in doc.get("requirements", []):
        values = table.get(key(req, req["quantity"] in GEOMETRY_QUANTITIES), [])
        value = (max if req["comparison"] == "<=" else min)(values) if values else None
        row = {k: req[k] for k in ("id", "quantity", "unit", "comparison", "limit")}
        for k in ("region", "body", "load_case"):
            if k in req:
                row[k] = req[k]
        if len(values) > 1:
            row["results"] = len(values)
        if value is None:
            row.update(value=None, passed=None, margin=None)
        else:
            margin = req["limit"] - value if req["comparison"] == "<=" else value - req["limit"]
            row.update(value=value, passed=margin >= 0, margin=margin)
        out.append(row)
    return out
