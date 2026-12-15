"""The analysis sidecar: what a STEP file cannot carry, in a file beside it.

A STEP file carries geometry and nothing about intent. A sidecar
(format ``ankusdrive.sidecar/1``, JSON) names what an analysis needs and the STEP file
leaves out: the material of each body, named sets of faces ("regions"), the loads and
constraints applied to those regions, and the requirements the results are checked
against. Any CAD tool can write one; docs/SIDECAR.md is the spec, ``schema.json`` beside
this file is its JSON Schema, and ``examples/sidecar/`` in this package's source tree has
a worked pair.

Four rules keep a sidecar honest about the geometry it describes:

1. **Hash lock.** ``geometry.sha256`` is the SHA-256 of the STEP file's bytes; a
   different file is refused (:func:`check_step_file`).
2. **Bodies checked on import.** Each body states its volume and centroid, and binds to
   exactly one solid that has them (:func:`resolve_bodies`).
3. **Faces bound twice.** A listed face gives its STEP entity id and a geometric
   fingerprint; where the reader can see STEP ids, both must agree on the face
   (:func:`resolve_regions`).
4. **No guessing.** A name that resolves to no face, or to more than it declares, is
   refused with the near misses, never bound to the closest candidate.

Lengths are millimetres; every other unit is in the field name (``vector_N``,
``pressure_MPa``). This package never imports FreeCAD: a backend opens the STEP file and
hands these functions plain descriptions of its faces and solids."""
from __future__ import annotations

from ._validate import (
    DEFAULT_TOLERANCE,
    FORMAT,
    GEOMETRY_QUANTITIES,
    QUANTITY_UNITS,
    SCHEMA_PATH,
    SidecarError,
    load,
    schema,
    tolerance,
    validate,
)
from .checks import check_requirements, check_step_file, sha256_file, step_path
from .match import mismatch, resolve_bodies, resolve_regions

__all__ = [
    "DEFAULT_TOLERANCE", "FORMAT", "GEOMETRY_QUANTITIES", "QUANTITY_UNITS", "SCHEMA_PATH",
    "SidecarError", "check_requirements", "check_step_file", "load", "mismatch",
    "resolve_bodies", "resolve_regions", "schema", "sha256_file", "step_path",
    "tolerance", "validate",
]
