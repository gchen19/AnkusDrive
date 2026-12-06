"""Geometry fingerprints: what each mutating call built, checked again on replay.

A replay used to compare only the numbers a tool returned — usually a volume. Two
different solids can share a volume (a box moved, a hole drilled somewhere else, a
10x10x40 bar rebuilt as 20x20x10), so a replay could drift and still pass. Now, after
every guarded call that succeeds, the worker fingerprints each Part::Feature whose
shape the call created or changed, the response carries those fingerprints next to the
result (never inside it, so a tool's result and its token cost are unchanged), the
journal keeps them on the call's entry, and an exported script checks them with
``s.geometry(...)`` right after the call.

A fingerprint is::

    {"v": 1, "solids", "shells", "faces", "edges", "vertices",   # exact counts
     "volume", "area", "length",                                 # rel 1e-6
     "sig", "sig2"}                                              # vertex signatures

``sig`` is a hash of the shape's vertex coordinates, sorted, each rounded to
:data:`QUANTUM` mm. Vertices are exact B-rep data, so the hash does not depend on
triangulation, on the order OCC lists sub-shapes in, or on whether something meshed the
shape first — which an exported BREP hash would. A coordinate within float noise of a
rounding boundary could flip one grid's hash, so ``sig2`` hashes the same points on a
grid shifted by half a quantum: a point near a boundary of one grid is far from every
boundary of the other, and the two match when either hash does.

Bounds keep it cheap: no more than :data:`MAX_OBJECTS` objects or :data:`BUDGET_S`
seconds per call (the rest are counted in ``omitted``), and the vertex signature and
the mass properties are skipped on a shape past :data:`MAX_VERTICES` /
:data:`MAX_FACES`. ``ANKUSDRIVE_GEOMETRY_FINGERPRINT=0`` turns it off.

No FreeCAD import here: :func:`fingerprint` reads a shape through the attributes a
``Part.Shape`` has, so the fast lane tests it with a stand-in."""
from __future__ import annotations

import hashlib
import json
import math
import os

FORMAT = 1
QUANTUM = 1e-3          # mm
MAX_OBJECTS = 64
BUDGET_S = 2.0
MAX_FACES = 2000
MAX_VERTICES = 50000
ENV = "ANKUSDRIVE_GEOMETRY_FINGERPRINT"
COUNTS = ("solids", "shells", "faces", "edges", "vertices")
SCALARS = ("volume", "area", "length")


def enabled() -> bool:
    return os.environ.get(ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def _num(x) -> float | None:
    try:
        x = float(x)
    except Exception:
        return None
    return x if math.isfinite(x) else None


def _sig(points, offset: float) -> str:
    q = QUANTUM
    keys = sorted(tuple(int(math.floor(c / q + offset)) for c in p) for p in points)
    h = hashlib.sha256(b"grid+%g;" % offset)      # the two grids never share a hash
    for k in keys:
        h.update(("%d,%d,%d;" % k).encode())
    return h.hexdigest()[:16]


def fingerprint(shape, *, max_faces: int = MAX_FACES, max_vertices: int = MAX_VERTICES) -> dict:
    """The fingerprint of one ``Part.Shape`` (module docstring)."""
    fp = {"v": FORMAT}
    for k in COUNTS:
        fp[k] = len(getattr(shape, k.capitalize() if k != "vertices" else "Vertexes"))
    if fp["faces"] <= max_faces:
        for k in SCALARS:
            v = _num(getattr(shape, k.capitalize(), None))
            if v is not None:
                fp[k] = round(v, 9)
    if fp["vertices"] <= max_vertices:
        pts = []
        for vx in shape.Vertexes:
            p = vx.Point
            pts.append((p.x, p.y, p.z))
        fp["sig"] = _sig(pts, 0.0)
        fp["sig2"] = _sig(pts, 0.5)
    return fp


def merge(into: dict, more) -> dict:
    """Fold one response's ``geometry`` into a call's (a tool may make several RPCs;
    the later fingerprint of an object wins)."""
    if isinstance(more, dict):
        into.setdefault("objects", {}).update(more.get("objects") or {})
        if more.get("omitted"):
            into["omitted"] = into.get("omitted", 0) + int(more["omitted"])
    return into


def compare_one(rec: dict, got: dict, rel: float = 1e-6, abs_tol: float = 1e-9) -> list:
    """How ``got`` differs from ``rec``, one string each; empty when they agree. Only
    fields both carry are compared (a bound may have skipped one side's)."""
    if rec.get("v") != got.get("v"):
        return []                       # a different fingerprint format: nothing to say
    out = []
    for k in COUNTS:
        if k in rec and k in got and rec[k] != got[k]:
            out.append(f"{k} {got[k]}, recorded {rec[k]}")
    for k in SCALARS:
        if k in rec and k in got and not math.isclose(got[k], rec[k], rel_tol=rel, abs_tol=abs_tol):
            out.append(f"{k} {got[k]!r}, recorded {rec[k]!r}")
    if "sig" in rec and "sig" in got and rec["sig"] != got["sig"] \
            and rec.get("sig2") != got.get("sig2"):
        out.append("vertex positions differ")
    return out


def compare(recorded: dict, got: dict | None, **tol) -> list:
    """Every difference between a step's recorded geometry and the replay's, as
    ``"Doc/Object: …"`` strings. An object the recording fingerprinted that the replay
    did not build or change is a difference; one only the replay changed is not
    (a recording may have omitted it past a bound)."""
    rec_objs = (recorded or {}).get("objects") or {}
    got_objs = (got or {}).get("objects") or {}
    out = []
    for key in sorted(rec_objs):
        if key not in got_objs:
            out.append(f"{key}: not built or changed by this step")
            continue
        out += [f"{key}: {d}" for d in compare_one(rec_objs[key], got_objs[key], **tol)]
    return out


def digest(geometry: dict | None) -> str | None:
    """One hash of a call's fingerprints, for the ledgers (journal_store, the FCStd
    provenance record): the shapes a call built, attested in one field."""
    objs = (geometry or {}).get("objects")
    if not objs:
        return None
    text = json.dumps(objs, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()
