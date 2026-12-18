"""Check a STEP file and its sidecar with a geometry backend (issue #573, step 5).

:func:`bind` opens the STEP file an ``ankusdrive.sidecar/1`` file names and binds every
body and region to the solids and faces the backend reports, refusing on any problem
as ``step_open`` does in ``ankusdrive``. :func:`measure` then answers what geometry
alone can: each body's volume and mass, and the clearance between bodies and from
regions to the other bodies, as result rows :func:`.sidecar.check_requirements` takes.

Nothing here opens geometry: the backend does (see :mod:`.backends`). That keeps this
module testable with a stand-in backend and free of any CAD import.

What a ``min_clearance`` result row means:

* with ``body``: the closest any other body comes to that body;
* with ``region``: the closest any body comes to the region's faces, other than the
  bodies those faces bound;
* with neither: the closest any two bodies come.

A model with one body has nothing to be clear of, so its clearance requirements stay
unanswered. Bodies that overlap have clearance 0 and are listed as interfering.
"""
from __future__ import annotations

from itertools import combinations
from pathlib import Path

from . import backends as _backends
from . import materials as _materials
from . import sidecar as _sidecar


def pick_backend(name: str | None = None):
    """The first installed backend that can run (or the one named). Raises
    RuntimeError naming every backend and why it cannot run when none can."""
    rows = _backends.discover()
    if name is not None:
        rows = [r for r in rows if r["name"] == name]
        if not rows:
            raise RuntimeError(f"no geometry backend named {name!r} is installed")
    for row in rows:
        if row["ok"]:
            return row["backend"]
    if not rows:
        raise RuntimeError(
            "no geometry backend is installed, so STEP files cannot be opened; "
            "install ankusdrive (it registers the FreeCAD backend) and FreeCAD")
    why = "; ".join(f"{r['name']}: {r.get('reason')}" for r in rows)
    raise RuntimeError(f"no geometry backend can run here ({why})")


def bind(backend, sidecar_path, check_step: bool = True):
    """Open the sidecar's STEP file with ``backend`` and bind its names.

    Returns ``(result, state)``. ``result`` is ``{ok, sidecar, step_file,
    step_checked, backend}`` plus, on success, ``{bodies: {id: solid index},
    regions: {name: {faces, bound_by}}}`` and otherwise ``{stage, problems}`` (stage
    is sidecar, step_file, bodies or regions). ``state`` is None on failure; on
    success it holds the open model, and the caller must pass it to :func:`close`."""
    path = Path(sidecar_path).expanduser()
    out: dict = {"ok": False, "sidecar": str(path), "backend": backend.name}
    try:
        doc = _sidecar.load(path)
    except _sidecar.SidecarError as exc:
        return {**out, "stage": "sidecar", "problems": exc.problems}, None
    step = _sidecar.step_path(doc, path)
    out.update(step_file=str(step), step_checked=bool(check_step))
    if not step.is_file():
        return {**out, "stage": "step_file", "problems": [
            {"path": "/geometry/file", "message": f"no STEP file at {step}"}]}, None
    if check_step:
        problems = _sidecar.check_step_file(doc, step)
        if problems:
            return {**out, "stage": "step_file", "problems": problems}, None
    model = backend.open_step(str(step))
    try:
        solids = backend.solids(model)
        bodies = _sidecar.resolve_bodies(doc, solids)
        if not bodies["ok"]:
            backend.close(model)
            return {**out, "stage": "bodies", "problems": bodies["problems"],
                    "solids": solids}, None
        body_of = {idx: bid for bid, idx in bodies["bodies"].items()}
        faces = [{**f, "body": body_of.get(f.get("solid"))} for f in backend.faces(model)]
        regions = _sidecar.resolve_regions(doc, faces)
        if not regions["ok"]:
            backend.close(model)
            return {**out, "stage": "regions", "problems": regions["problems"]}, None
    except BaseException:
        backend.close(model)
        raise
    state = {"backend": backend, "model": model, "doc": doc,
             "bodies": bodies["bodies"], "regions": regions["regions"],
             "faces": {f["index"]: f for f in faces}}
    return {**out, "ok": True, "bodies": bodies["bodies"],
            "regions": regions["regions"]}, state


def close(state) -> None:
    """Close the model :func:`bind` opened."""
    if state is not None:
        state["backend"].close(state["model"])


def density_kg_m3(material) -> float | None:
    """A sidecar body's density: the object's ``density_kg_m3``, or the library
    card's for a material named by string. None when the card gives none."""
    if isinstance(material, dict):
        return float(material["density_kg_m3"])
    return _materials.numeric(_materials.get(material), "density_kg_m3")


def measure(state) -> dict:
    """Volume, mass and clearance of a bound model, as result rows.

    Returns ``{bodies: {id: {solid, volume_mm3, centroid, material, mass_kg?,
    density_kg_m3?}}, pairs: [{a, b, status, clearance_mm, overlap_volume_mm3?}],
    interfering: [[a, b]], results: [{quantity, value, body?, region?}], notes}``.
    ``results`` holds volume and mass per body and for the whole model (no
    ``body``), min_clearance per body and overall when there are two or more bodies,
    and min_clearance for every region a min_clearance requirement names."""
    backend, model, doc = state["backend"], state["model"], state["doc"]
    spec = {b["id"]: b for b in doc["geometry"]["bodies"]}
    out_bodies, results, notes = {}, [], []
    total_volume, total_mass, mass_known = 0.0, 0.0, True
    for bid, solid in state["bodies"].items():
        rho = density_kg_m3(spec[bid]["material"])
        props = backend.mass_properties(model, solid, rho)
        row = {"solid": solid, "volume_mm3": props["volume_mm3"],
               "centroid": props.get("centroid"), "material": spec[bid]["material"]}
        total_volume += props["volume_mm3"]
        results.append({"quantity": "volume", "value": props["volume_mm3"], "body": bid})
        if rho is None or props.get("mass_kg") is None:
            mass_known = False
            notes.append(f"body {bid!r}: the material gives no density, so no mass"
                         if rho is None else
                         f"body {bid!r}: the {backend.name} backend returned no mass "
                         f"for density {rho:g} kg/m3")
        else:
            row.update(density_kg_m3=rho, mass_kg=props["mass_kg"])
            total_mass += props["mass_kg"]
            results.append({"quantity": "mass", "value": props["mass_kg"], "body": bid})
        out_bodies[bid] = row
    results.append({"quantity": "volume", "value": total_volume})
    if mass_known:
        results.append({"quantity": "mass", "value": total_mass})

    pairs = []
    for a, b in combinations(sorted(state["bodies"]), 2):
        got = backend.clearance(model, [state["bodies"][a]], [state["bodies"][b]])
        pairs.append({"a": a, "b": b, **got})
    if pairs:
        for bid in sorted(state["bodies"]):
            near = [p["clearance_mm"] for p in pairs if bid in (p["a"], p["b"])]
            results.append({"quantity": "min_clearance", "value": min(near), "body": bid})
        results.append({"quantity": "min_clearance",
                        "value": min(p["clearance_mm"] for p in pairs)})
    elif len(state["bodies"]) == 1:
        notes.append("one body: there is nothing for it to be clear of, so "
                     "min_clearance requirements stay unanswered")

    for req in doc.get("requirements", []):
        if req["quantity"] != "min_clearance" or "region" not in req:
            continue
        name = req["region"]
        faces = state["regions"][name]["faces"]
        own = {state["faces"][f]["body"] for f in faces}
        others = [state["bodies"][b] for b in sorted(state["bodies"]) if b not in own]
        if not others:
            notes.append(f"region {name!r}: no other body to be clear of")
            continue
        got = backend.clearance(model, list(faces), others)
        row = {"quantity": "min_clearance", "value": got["clearance_mm"], "region": name}
        if "body" in req:
            row["body"] = req["body"]
        if row not in results:
            results.append(row)
    return {"bodies": out_bodies, "pairs": pairs,
            "interfering": [[p["a"], p["b"]] for p in pairs
                            if p["status"] == "interference"],
            "results": results, "notes": notes}
