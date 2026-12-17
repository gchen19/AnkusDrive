"""Geometry backends: what opens a STEP file for the analysis package (issue #573).

This package never opens geometry itself. A geometry backend does: a separately
installed package that registers an object under the entry-point group
``ankusdrive_analysis.backends``. The analysis server finds backends through that
group, so installing one is all it takes, and this package needs no import of it.

A backend's entry point names either an object that has the methods below or a
class (or other zero-argument callable) that returns one::

    [project.entry-points."ankusdrive_analysis.backends"]
    freecad = "ankusdrive.backend:FreeCADBackend"

What a backend hands back is plain data. Faces and solids come in the shapes
:mod:`ankusdrive_analysis.sidecar.match` takes, so a sidecar's names bind to them with
no backend code involved. Lengths are millimetres, as everywhere in this package.

The protocol is provisional: nothing outside this repository should implement it yet.
The first backend is FreeCAD's, shipped with ``ankusdrive`` (``ankusdrive.backend``,
#573 step 5). It covers what geometry alone answers (binding, mass properties,
clearance); FEM and manufacturing descriptors join the protocol when a backend
implements them. With no backend installed, the analysis server's STEP tools say so.
"""
from __future__ import annotations

from importlib import metadata
from typing import Any, Protocol, runtime_checkable

ENTRY_POINT_GROUP = "ankusdrive_analysis.backends"


@runtime_checkable
class GeometryBackend(Protocol):
    """A geometry kernel the analysis package can open STEP files with.

    ``model`` arguments are the handle :meth:`open_step` returned. Every method
    raises (any exception, with a message an agent can act on) rather than returning
    a partial answer."""

    #: Short name, the one its entry point registers (``"freecad"``).
    name: str

    def status(self) -> dict:
        """Whether this backend can run here: ``{"ok": bool, "version"?: str,
        "reason"?: str}``. Called before anything else, and cheap: it finds the
        kernel, it does not start it."""
        ...

    def open_step(self, path: str) -> str:
        """Open a STEP file and return a model handle for the calls below."""
        ...

    def solids(self, model: str) -> list[dict]:
        """One dict per solid: ``{"index", "volume", "centroid", "step_id"?}``,
        as :func:`ankusdrive_analysis.sidecar.resolve_bodies` takes them."""
        ...

    def faces(self, model: str) -> list[dict]:
        """One dict per face: ``{"index", "solid", "kind", "area", "centroid",
        "normal"?, "axis"?, "radius"?, "step_id"?}``, as
        :func:`ankusdrive_analysis.sidecar.resolve_regions` takes them, where
        ``solid`` is the ``index`` of the solid the face bounds. The caller adds
        ``body`` once the bodies are bound."""
        ...

    def mass_properties(self, model: str, solid: str,
                        density_kg_m3: float | None = None) -> dict:
        """Mass properties of one solid, named by the ``index`` :meth:`solids`
        reported: ``{"volume_mm3", "area_mm2", "centroid", "mass_kg"?}``, with
        ``mass_kg`` when a density is given."""
        ...

    def clearance(self, model: str, first: list[str], second: list[str]) -> dict:
        """Closest approach between two sets of solids or faces, named by the
        ``index`` values :meth:`faces` and :meth:`solids` report: ``{"status":
        "clear" | "contact" | "interference", "clearance_mm",
        "overlap_volume_mm3"?}``. ``clearance_mm`` is 0 when they touch or
        overlap."""
        ...

    def close(self, model: str) -> None:
        """Forget a model and free what it holds."""
        ...


def _entry_points() -> list:
    eps = metadata.entry_points()
    if hasattr(eps, "select"):                      # Python 3.10+
        return list(eps.select(group=ENTRY_POINT_GROUP))
    return list(eps.get(ENTRY_POINT_GROUP, []))     # pragma: no cover


def _missing_methods(obj: Any) -> list[str]:
    want = [n for n in GeometryBackend.__dict__
            if not n.startswith("_") and callable(GeometryBackend.__dict__[n])]
    missing = [n for n in want if not callable(getattr(obj, n, None))]
    if not isinstance(getattr(obj, "name", None), str):
        missing.insert(0, "name")
    return missing


def discover(entry_points: list | None = None) -> list[dict]:
    """Every registered backend, loaded, with whether it can run.

    Returns one row per entry point, in name order: ``{"name", "entry_point", "ok",
    "reason"?, "version"?, "backend"?}``. ``backend`` (the object, for the caller's
    use, never serialized) is present only when ``ok`` is True. A backend that fails
    to import, lacks a method, or reports it cannot run is listed with ``ok`` False
    and the reason; one broken backend never hides the others."""
    rows = []
    for ep in sorted(_entry_points() if entry_points is None else entry_points,
                     key=lambda e: e.name):
        row: dict = {"name": ep.name, "entry_point": ep.value, "ok": False}
        rows.append(row)
        try:
            obj = ep.load()
            if isinstance(obj, type) or (callable(obj) and not hasattr(obj, "open_step")):
                obj = obj()
        except Exception as exc:                    # a broken plugin, not our crash
            row["reason"] = f"failed to load: {type(exc).__name__}: {exc}"
            continue
        missing = _missing_methods(obj)
        if missing:
            row["reason"] = f"not a geometry backend: missing {', '.join(missing)}"
            continue
        try:
            status = obj.status()
        except Exception as exc:
            row["reason"] = f"status() raised {type(exc).__name__}: {exc}"
            continue
        if not isinstance(status, dict):
            row["reason"] = f"status() returned {type(status).__name__}, not a dict"
            continue
        if "version" in status:
            row["version"] = str(status["version"])
        if not status.get("ok"):
            row["reason"] = str(status.get("reason") or "the backend reports it cannot run")
            continue
        row["ok"] = True
        row["backend"] = obj
    return rows


def describe(rows: list[dict]) -> list[dict]:
    """``rows`` from :func:`discover` without the backend objects (for a tool result)."""
    return [{k: v for k, v in r.items() if k != "backend"} for r in rows]
