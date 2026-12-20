"""Sidecars for STEP files that AnkusDrive exported itself (#573, step 6).

The round-trip tests (tests/test_step_roundtrip.py) and the STEP-in eval scenario
(tests/reliability_scenarios.py) both build a part natively, export it to STEP, and
need an ankusdrive.sidecar/1 file that describes it. The sidecar is written from what
the FreeCAD server measured on the NATIVE part: the body's volume and centroid from
mass_properties, and each named region's fingerprint from list_faces. So when the
STEP file is opened again, every number the binding checks was measured before the
export, never after it.

Pure: no FreeCAD, no mcp. ``call(tool, /, **args)`` is whatever reaches the worker
(a Worker's ``call``, or a wrapper around an MCP session).
"""
import hashlib
import json
from pathlib import Path

FORMAT = "ankusdrive.sidecar/1"
FINGERPRINT_KEYS = ("kind", "area", "centroid", "normal", "axis", "radius")

STEEL = {"name": "steel", "youngs_modulus_MPa": 210000.0, "poisson_ratio": 0.3,
         "density_kg_m3": 7850.0}

# The L-bracket of the eval panel's l_bracket scenario, fixed on its underside and
# pushed toward the front on the top of its upright.
BRACKET_PUSH_N = 500.0
BRACKET_REGIONS = {
    # name: (kind, normal, which coordinate picks the face, its value)
    "base_underside": ("planar", (0.0, 0.0, -1.0), 2, 0.0),
    "upright_top": ("planar", (0.0, 0.0, 1.0), 2, 50.0),
    "upright_front": ("planar", (0.0, -1.0, 0.0), 1, 34.0),
}
BRACKET_DEFLECTION_LIMIT_MM = 0.5


def fingerprint(face: dict) -> dict:
    """The sidecar fingerprint of a list_faces descriptor: its geometry, not its tag."""
    return {k: face[k] for k in FINGERPRINT_KEYS if k in face}


def _near(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def pick_face(faces, kind, normal, axis_index, value, tol=1e-6):
    """The one face of ``kind`` with ``normal`` whose centroid has ``value`` on
    ``axis_index``. Anything but exactly one is an error: a fixture that guessed
    would test the wrong face."""
    hits = [f for f in faces if f.get("kind") == kind and "normal" in f
            and _near(f["normal"], normal, tol)
            and abs(f["centroid"][axis_index] - value) <= tol]
    if len(hits) != 1:
        raise AssertionError(f"{len(hits)} {kind} faces with normal {normal} at "
                             f"{'xyz'[axis_index]}={value}, want exactly one")
    return hits[0]


def sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sidecar(step_path, body_id, mass_props, material, regions, *, loads=(),
            constraints=(), requirements=(), source_note=None) -> dict:
    """An ankusdrive.sidecar/1 document for ``step_path``.

    mass_props is mass_properties' answer for the native body; regions maps a name
    to the list_faces descriptors of its faces."""
    doc = {
        "format": FORMAT,
        "length_unit": "mm",
        "geometry": {
            "file": Path(step_path).name,
            "sha256": sha256(step_path),
            "bodies": [{"id": body_id,
                        "volume_mm3": float(mass_props["volume_mm3"]),
                        "centroid": [float(c) for c in mass_props["center_of_mass_mm"]],
                        "material": material}],
        },
        "regions": {name: {"faces": [{"fingerprint": fingerprint(f)} for f in faces]}
                    for name, faces in regions.items()},
    }
    if loads:
        doc["loads"] = list(loads)
    if constraints:
        doc["constraints"] = list(constraints)
    if requirements:
        doc["requirements"] = list(requirements)
    doc["source"] = {"tool": "ankusdrive", "version": "1",
                     "data": {"note": source_note or "Measured on the native part "
                                                     "before it was exported."}}
    return doc


def write(doc: dict, path) -> Path:
    path = Path(path)
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return path


def bracket_regions(faces):
    """BRACKET_REGIONS picked from the native bracket's faces, plus its bolt holes."""
    out = {name: [pick_face(faces, *spec)] for name, spec in BRACKET_REGIONS.items()}
    holes = [f for f in faces if f.get("kind") == "cylindrical"
             and abs(float(f.get("radius", 0)) - 4.0) <= 1e-6]
    if len(holes) != 2:
        raise AssertionError(f"{len(holes)} R4 hole faces on the bracket, want 2")
    out["bolt_holes"] = holes
    return out


def bracket_sidecar(step_path, mass_props, faces) -> dict:
    """The bracket's sidecar: steel, fixed on its underside, 500 N toward -Y on the
    top of the upright, and a deflection limit for that load case."""
    return sidecar(
        step_path, "bracket", mass_props, STEEL, bracket_regions(faces),
        loads=[{"id": "push", "type": "force", "region": "upright_top",
                "vector_N": [0.0, -BRACKET_PUSH_N, 0.0], "load_case": "push"}],
        constraints=[{"id": "bolted_down", "type": "fixed", "region": "base_underside"}],
        requirements=[{"id": "REQ-DEF-01", "quantity": "max_displacement",
                       "comparison": "<=", "limit": BRACKET_DEFLECTION_LIMIT_MM,
                       "unit": "mm", "load_case": "push"}],
        source_note="The eval panel's L-bracket, measured on the native part before "
                    "it was exported.")


# FreeCAD takes a force directed by the upright's front face along +Y (into the
# part, CI run on #596), so reverse it to push toward -Y as vector_N says.
FRONT_DIRECTION_REVERSED = True
BRACKET_MESH = {"char_length": 3.0, "element_order": "2nd"}


def solve_bracket(call, label, body, fixed, top, front, force=BRACKET_PUSH_N):
    """The bracket's load case as an FEM run: steel, ``fixed`` refs held, ``force`` N
    on the ``top`` refs along the normal of the ``front`` face, 2nd-order tets.
    ``call(tool, /, **args)`` returns the tool's answer. Returns (mesh, fem_results)."""
    an = call("fem_new_analysis", name=label)["handle"]
    call("fem_set_solver", analysis=an, kind="ccx")
    call("fem_set_material", analysis=an, body=body, material={
        "YoungsModulus": f"{STEEL['youngs_modulus_MPa']:.0f} MPa",
        "PoissonRatio": str(STEEL["poisson_ratio"]),
        "Density": f"{STEEL['density_kg_m3']:.0f} kg/m^3", "Name": "Steel"})
    call("fem_add_constraint", analysis=an, kind="fixed", refs=fixed)
    call("fem_add_constraint", analysis=an, kind="force", refs=top, force=force,
         direction=front, reversed=FRONT_DIRECTION_REVERSED)
    mesh = call("fem_mesh", analysis=an, body=body, **BRACKET_MESH)
    call("fem_run", analysis=an)
    return mesh, call("fem_results", analysis=an)


def replay(call, reference, ctx, stop=None):
    """Run a scenario's correct reference build through ``call``, stopping before
    the tool named ``stop``. Returns the handle of the last shape it made."""
    gen = reference(ctx, wrong=False)
    handle = None
    try:
        name, args = next(gen)
        while name != stop:
            result = call(name, **args)
            if isinstance(result, dict) and "handle" in result:
                handle = result["handle"]
            name, args = gen.send(result)
    except StopIteration:
        pass
    return handle
