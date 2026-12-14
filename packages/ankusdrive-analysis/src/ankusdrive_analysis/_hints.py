"""Install-hint hook (#347, #573).

A hint such as ``pip install 'ankusdrive[fluids]'`` is right for a plain venv and
wrong under pipx, uv or the Claude Desktop extension. Only the host knows how it
was installed, and this package must not import it, so the host registers its
rewrite here (``ankusdrive.analysis`` does, with ``install_kind.adapt``). With no
adapter registered a hint is handed out exactly as written, which is the right
advice for a plain venv.

Pure stdlib, FreeCAD-free.
"""
from __future__ import annotations

from typing import Callable, Optional

_adapter: Optional[Callable[[str], str]] = None


def set_install_hint_adapter(adapter: Optional[Callable[[str], str]]) -> None:
    """Route every install hint this package hands out through ``adapter``
    (``None`` restores the hints as written)."""
    global _adapter
    _adapter = adapter


def adapt(hint: str) -> str:
    """``hint`` as the registered adapter rewrites it, or unchanged."""
    return _adapter(hint) if _adapter is not None else hint
