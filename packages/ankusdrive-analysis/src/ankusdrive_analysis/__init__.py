"""AnkusDrive's CAD-neutral analysis layer (issue #573).

Pure-Python engineering math that *consumes* geometry (or explicit numbers) and
hands back structured results: hand calculations, manufacturing screens, material
and standards data, and solver case writers and parsers. Nothing here imports
FreeCAD, so every module is unit-testable without spawning ``freecadcmd`` and can
run on STEP from any CAD. The FreeCAD server, ``ankusdrive``, sits on top of this
package and supplies the geometry; ``ankusdrive.analysis`` is a compatibility alias
for this package, so ``from ankusdrive.analysis import thermal`` and
``from ankusdrive_analysis import thermal`` hand back the same module.

This package must never import ``ankusdrive``: the dependency runs one way only.
Where a result needs something only the host knows (how it was installed, for an
install hint), the host registers a hook here (see ``_hints``).

See ``docs/SIMULATION_TOOLS.md`` (catalog + rollout) and
``docs/SIMULATION_EXAMPLES.md`` (per-family execution examples + verification
toys). ``materials`` is the foundational module: fatigue, fracture and cost all
read from it.
"""

# Single source of truth for this package's version. It versions on its own;
# ankusdrive pins it exactly and bumps whenever it does.
__version__ = "0.1.0.dev0"

__all__ = ["__version__"]
