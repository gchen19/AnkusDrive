"""AnkusDrive's CAD-neutral analysis layer (issue #573).

The engineering checks (hand calculations, manufacturing screens, solver case
writers and parsers, the sidecar format) that do not need FreeCAD, so they can run
on STEP from any CAD. The FreeCAD server, ``ankusdrive``, sits on top of this
package and supplies the geometry backend.

This package must never import ``ankusdrive``: the dependency runs one way only.
It is empty for now; ``ankusdrive/analysis/`` moves here in the next step of #573.
"""

# Single source of truth for this package's version. It versions on its own;
# ankusdrive pins it exactly and bumps whenever it does.
__version__ = "0.1.0.dev0"

__all__ = ["__version__"]
