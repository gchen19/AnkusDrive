#!/usr/bin/env python3
"""Runs one analysis-package function for the FreeCAD worker, in the host's Python.

``solvers.run_wheel`` starts this file with the interpreter AnkusDrive was installed into
and talks JSON over the pipes: ``{"target": "mbd_mujoco:run", "kwargs": {...}, "path":
<directory holding ankusdrive_analysis>}`` in; the result, or ``{"error", "type"}``, out
between two markers, because solver libraries print banners to stdout. It imports nothing
from ``ankusdrive``. TARGETS is the whole list of what it will run.
"""
import importlib
import json
import os
import sys

HEAD, TAIL = "@@JSON@@", "@@END@@"
TARGETS = frozenset((
    "em_magnetostatic:run", "em_resonance:run",
    "fluids:fluid_props",
    "mbd_mujoco:run",
    "optics_design:analyze", "optics_design:optimize", "optics_design:rayoptics_flat_trace",
    "optics_design:glass_index",
))


def call(target, kwargs):
    if target not in TARGETS:
        raise ValueError(f"{target!r} is not a wheel target")
    module, _, function = target.partition(":")
    if module.startswith("em_"):        # NGSolve brings its own threads; numpy's fight them, at twice the time
        for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
            os.environ.setdefault(name, "1")
    return getattr(importlib.import_module("ankusdrive_analysis." + module), function)(**kwargs)


def main():
    req = json.load(sys.stdin)
    # this file's own directory is the ankusdrive package: its modules must not shadow others
    sys.path[0] = req["path"]
    try:
        out = {"result": call(req["target"], req["kwargs"])}
        text = json.dumps(out, allow_nan=False)
    except Exception as e:
        text = json.dumps({"error": str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}",
                           "type": type(e).__name__})
    print(HEAD + text + TAIL, flush=True)


if __name__ == "__main__":
    main()
