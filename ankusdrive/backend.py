"""FreeCAD as a geometry backend for ``ankusdrive-analysis`` (issue #573, step 5).

``ankusdrive`` registers :class:`FreeCADBackend` under the entry-point group
``ankusdrive_analysis.backends``, so installing ``ankusdrive`` with FreeCAD gives the
analysis server's ``step_check`` a way to open STEP files. The backend runs its own
FreeCAD worker (freecadcmd), started at the first call and stopped when the process
exits; nothing here touches the workers ``ankusdrive mcp`` runs for its sessions.

The worker reads the STEP file with ``Part.read`` and keeps the solids outside any
document (handlers ``step_read``, ``step_measure``, ``step_distance`` and
``step_forget``). Faces are described as ``step_open`` describes them, so the analysis
server and ``ankusdrive`` bind a sidecar's fingerprints alike. FreeCAD's STEP reader
reports no STEP entity ids, so binding is by fingerprint alone.
"""
from __future__ import annotations

import atexit
import os
import shutil
import threading

from . import client as _client
from . import config as _config


class FreeCADBackend:
    """The ``ankusdrive_analysis.backends.GeometryBackend`` FreeCAD provides."""

    name = "freecad"

    def __init__(self, freecadcmd: str | None = None):
        self._freecadcmd = freecadcmd
        self._worker = None
        self._lock = threading.Lock()
        self._models: dict[str, dict] = {}

    # --- finding and running FreeCAD --------------------------------------------

    def _binary(self) -> str | None:
        exe = self._freecadcmd or _client.FREECADCMD
        if os.path.isfile(exe):
            return exe
        return shutil.which(exe)

    def status(self) -> dict:
        exe = self._binary()
        if exe is None:
            return {"ok": False,
                    "reason": "FreeCAD's freecadcmd was not found; install FreeCAD 1.1 "
                              "or set freecadcmd = '<full path>' in "
                              f"{_config.config_path()} (`ankusdrive doctor` checks the setup)"}
        return {"ok": True}

    def _call(self, method: str, **params):
        with self._lock:
            if self._worker is None or self._worker.proc.poll() is not None:
                exe = self._binary()
                if exe is None:
                    raise RuntimeError(self.status()["reason"])
                self._worker = _client.Worker(freecadcmd=exe)
                atexit.register(self._shutdown)
            worker = self._worker
        try:
            return worker.call(method, _timeout=1800.0, **params)
        except _client.WorkerError as exc:
            raise RuntimeError(exc.remote_message or str(exc)) from None
        except _client.WorkerDied:
            with self._lock:
                self._worker = None
                self._models.clear()
            raise

    def _shutdown(self) -> None:
        with self._lock:
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.shutdown()

    # --- the protocol ------------------------------------------------------------

    def open_step(self, path: str) -> str:
        got = self._call("step_read", path=str(path))
        self._models[got["model"]] = got
        return got["model"]

    def _model(self, model: str) -> dict:
        try:
            return self._models[model]
        except KeyError:
            raise KeyError(f"no STEP model {model!r} is open") from None

    def solids(self, model: str) -> list[dict]:
        return [dict(s) for s in self._model(model)["solids"]]

    def faces(self, model: str) -> list[dict]:
        return [dict(f) for f in self._model(model)["faces"]]

    def mass_properties(self, model: str, solid: str,
                        density_kg_m3: float | None = None) -> dict:
        self._model(model)
        return self._call("step_measure", model=model, solid=solid,
                          density_kg_m3=density_kg_m3)

    def clearance(self, model: str, first: list[str], second: list[str]) -> dict:
        self._model(model)
        return self._call("step_distance", model=model, a=list(first), b=list(second))

    def close(self, model: str) -> None:
        if self._models.pop(model, None) is not None and self._worker is not None:
            try:
                self._call("step_forget", model=model)
            except Exception:              # a dead worker holds nothing to free
                pass
