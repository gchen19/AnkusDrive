"""Locate the pinned Open Compute Project fixtures (issues #497, #498).

The designs are third-party, large (the Evenstar assembly STEP is ~200 MB of Git
LFS) and fetched, never vendored: `scripts/fetch-ocp-fixtures.sh` puts them in a
cache outside the repo. A test that needs one calls :func:`discovery` or
:func:`evenstar` and SKIPS — loudly, with the command to run — when it is absent,
so the normal suite and CI stay green and small.

  ANKUSDRIVE_OCP_FIXTURES   cache root (default: <user cache>/ankusdrive/ocp)
"""
import os
from pathlib import Path

DISCOVERY_SUBDIR = Path("Discovery") / "mechanical" / "Discovery_V1_revB"
EVENSTAR_SUBDIR = Path("Evenstar") / "Mechanical"
FETCH = "scripts/fetch-ocp-fixtures.sh"


def root():
    override = os.environ.get("ANKUSDRIVE_OCP_FIXTURES")
    if override:
        return Path(override)
    cache = os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
    return Path(cache) / "ankusdrive" / "ocp"


def _is_lfs_pointer(path):
    """A Git LFS file that was never pulled is a ~130-byte text stub."""
    try:
        if path.stat().st_size > 1024:
            return False
        return path.read_bytes().startswith(b"version https://git-lfs")
    except OSError:
        return True


def discovery():
    """The Discovery enclosure directory, or None when it was not fetched."""
    path = root() / DISCOVERY_SUBDIR
    return path if (path / "Enclosure").is_dir() else None


def evenstar(relative=None):
    """The Evenstar `Mechanical` directory — or one materialised file under it —
    or None when it is absent or still an un-pulled LFS pointer."""
    base = root() / EVENSTAR_SUBDIR
    if relative is None:
        return base if base.is_dir() else None
    path = base / relative
    if not path.is_file() or _is_lfs_pointer(path):
        return None
    return path


def skip(what):
    print(f"SKIP: the OCP {what} fixture is not present. Fetch it with:\n"
          f"        {FETCH} {what}\n"
          f"      (cache root: {root()})")
