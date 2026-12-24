"""Where the FreeCAD worker finds ``ankusdrive_analysis`` (issue #573).

The worker runs under FreeCAD's bundled Python (``freecadcmd worker.py``), which
knows nothing about the host's environment. It binds ``ankusdrive`` by putting the
package's parent directory on ``sys.path``. In a wheel install that directory is the
host's site-packages, so ``ankusdrive_analysis`` installed beside it is found too.
In a git checkout it is not: the workspace member lives under
``packages/ankusdrive-analysis/src``, and an editable install reaches it through a
``.pth`` file that FreeCAD's Python never reads.

So the worker appends two candidates, in order:

* ``ANKUSDRIVE_ANALYSIS_PATH`` — set by the host (``client.Worker``) to the parent
  directory of whatever ``ankusdrive_analysis`` the HOST imports, so the worker
  uses the same copy;
* the checkout's ``packages/ankusdrive-analysis/src``, when the worker itself runs
  from a checkout (a worker launched by hand, or a host without the package).

The host can be in the same position: a test or script run from a checkout that
was never ``pip install``-ed puts only the repo root on ``sys.path``.
``ensure_importable()`` covers that case with the same search; the
``ankusdrive.analysis`` and ``ankusdrive.sheetmetal`` aliases call it first.

Pure stdlib and FreeCAD-free: imported by the worker before ``import FreeCAD`` and
tested offline by ``tests/test_workspace.py``.
"""
from __future__ import annotations

import importlib.util
import os
import sys

ENV = "ANKUSDRIVE_ANALYSIS_PATH"
HOST_PYTHON_ENV = "ANKUSDRIVE_HOST_PYTHON"
PACKAGE = "ankusdrive_analysis"
MEMBER_SRC = os.path.join("packages", "ankusdrive-analysis", "src")


def host_analysis_parent() -> str | None:
    """The directory holding the ``ankusdrive_analysis`` the host would import, or
    None when the host has none. Finds it without importing it."""
    try:
        spec = importlib.util.find_spec(PACKAGE)
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    return os.path.dirname(os.path.dirname(os.path.abspath(spec.origin)))


def worker_env_additions(environ=None) -> dict:
    """What the host adds to the worker's environment, each unless the caller already
    set it: the analysis package's location, and the interpreter this host runs under.
    The worker runs the pip-installed solvers in that interpreter
    (``solvers.host_python``), because FreeCAD's own Python is often another version and
    cannot load their compiled wheels."""
    env = os.environ if environ is None else environ
    out = {}
    if not env.get(ENV) and (parent := host_analysis_parent()):
        out[ENV] = parent
    if not env.get(HOST_PYTHON_ENV) and sys.executable:
        out[HOST_PYTHON_ENV] = sys.executable
    return out


def analysis_search_paths(pkg_parent: str, environ=None) -> list:
    """Directories the worker appends to ``sys.path`` so ``ankusdrive_analysis``
    imports. ``pkg_parent`` is the directory the worker bound ``ankusdrive`` from.
    Only existing directories, no duplicates, in priority order."""
    env = os.environ if environ is None else environ
    out = []
    for cand in (env.get(ENV, ""), os.path.join(pkg_parent, MEMBER_SRC)):
        if not cand:
            continue
        cand = os.path.abspath(cand)
        if os.path.isdir(os.path.join(cand, PACKAGE)) and cand not in out:
            out.append(cand)
    return out


def ensure_importable(environ=None) -> None:
    """Make ``ankusdrive_analysis`` importable when nothing installed it: append the
    same candidates the worker uses (the env location, then this checkout's member
    ``src/``). A no-op when it is already importable, and in a wheel install, where
    no ``packages/`` directory sits beside ``ankusdrive``."""
    try:
        if importlib.util.find_spec(PACKAGE) is not None:
            return
    except (ImportError, ValueError):
        pass
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for path in analysis_search_paths(pkg_parent, environ):
        if path not in sys.path:
            sys.path.append(path)
