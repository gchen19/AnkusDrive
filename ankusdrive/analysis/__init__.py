"""Compatibility alias for ``ankusdrive_analysis`` (#573).

The pure-Python analysis modules moved to their own package,
``packages/ankusdrive-analysis`` in this repo, so they can run on STEP from any
CAD. ``ankusdrive.analysis.X`` keeps working and is the *same module object* as
``ankusdrive_analysis.X``: one copy of each module's state, so a test that patches
``ankusdrive.analysis.fluids`` patches the module the code under test uses. New
code imports ``ankusdrive_analysis`` directly.

Only ``fsi_case`` (and its ``fsi_template/`` data) still lives here: it drives the
container solvers through ``ankusdrive.solvers``, which is host orchestration, not
CAD-neutral analysis. A name this package does not hold is looked up in
``ankusdrive_analysis``; a name it does hold (``fsi_case``) loads from this
directory as before.

Importing this package also registers ``ankusdrive.install_kind.adapt`` as the
analysis package's install-hint rewrite, so a hint such as the fluids extra's
names the right command for pipx, uv and the Claude Desktop extension (#347).
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import os
import sys

_ALIAS = __name__ + "."          # "ankusdrive.analysis."
_REAL = "ankusdrive_analysis"

from .. import _workspace

_workspace.ensure_importable()   # a checkout that was never pip-installed

try:
    import ankusdrive_analysis as _real_pkg  # noqa: F401
    from ankusdrive_analysis import _hints
except ImportError as e:  # pragma: no cover - a broken install, said plainly
    raise ImportError(
        "ankusdrive needs its analysis package, ankusdrive-analysis, which is not "
        f"importable here ({e}). Reinstall ankusdrive, or in a checkout run "
        "`pip install -e packages/ankusdrive-analysis -e .`; the FreeCAD worker "
        "also reads ANKUSDRIVE_ANALYSIS_PATH (see ankusdrive/_workspace.py)."
    ) from e

from .. import install_kind as _install_kind

_hints.set_install_hint_adapter(_install_kind.adapt)


def _held_here(tail: str) -> bool:
    """True for a module this directory still holds (``fsi_case``)."""
    head = tail.split(".", 1)[0]
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.isfile(os.path.join(here, head + ".py")) \
        or os.path.isfile(os.path.join(here, head, "__init__.py"))


class _AliasFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serve ``ankusdrive.analysis.X`` as the already-imported ``ankusdrive_analysis.X``.

    ``create_module`` hands back the real module, so both names share one object;
    ``exec_module`` runs nothing and puts back the real ``__spec__`` that the import
    system overwrote with the alias spec (``__name__``, ``__file__`` and the rest are
    left alone, since they are only set when missing)."""

    def __init__(self) -> None:
        self._real_specs: dict = {}

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(_ALIAS):
            return None
        tail = fullname[len(_ALIAS):]
        if _held_here(tail):
            return None
        try:
            real = importlib.util.find_spec(_REAL + "." + tail)
        except ModuleNotFoundError:
            return None
        if real is None:
            return None
        return importlib.machinery.ModuleSpec(
            fullname, self, is_package=real.submodule_search_locations is not None)

    def create_module(self, spec):
        module = importlib.import_module(_REAL + spec.name[len(_ALIAS) - 1:])
        self._real_specs[spec.name] = module.__spec__
        return module

    def exec_module(self, module):
        real_spec = self._real_specs.pop(module.__spec__.name, None)
        if real_spec is not None:
            module.__spec__ = real_spec


def _install() -> None:
    for finder in sys.meta_path:
        if type(finder).__name__ == "_AliasFinder" and getattr(finder, "alias", None) == _ALIAS:
            return
    finder = _AliasFinder()
    finder.alias = _ALIAS
    # First on the path: once ankusdrive_analysis.materials is imported, its real
    # __path__ is also this alias's __path__, and the ordinary path finder would
    # load ankusdrive.analysis.materials.fcmat a second time as a separate module.
    sys.meta_path.insert(0, finder)


_install()
