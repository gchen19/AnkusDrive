"""Refuse a tool argument the tool does not have.

The MCP SDK validates a call against a pydantic model that ignores extra fields, so
``beam_modal(..., tip_mass_kg=5)`` ran without the tip mass and returned a clean answer
to a different problem. Both servers call :func:`refuse` before the tool runs.
"""
from __future__ import annotations

import difflib


class UnknownArgument(ValueError):
    """The call named an argument the tool does not take."""


def refuse(tool, name: str, arguments) -> None:
    """Raise :class:`UnknownArgument` when ``arguments`` has a key that is not in the
    input schema of ``tool`` (an SDK ``Tool``; None, an unknown tool, is left to the SDK)."""
    schema = getattr(tool, "parameters", None)
    if not isinstance(schema, dict) or not isinstance(arguments, dict) or schema.get("additionalProperties"):
        return
    known = [k for k in schema.get("properties", {})]
    extra = [k for k in arguments if k not in known]
    if not extra:
        return
    parts = []
    for k in extra:
        near = difflib.get_close_matches(k, known, n=2, cutoff=0.6)
        parts.append(f"'{k}'" + (f" (did you mean {' or '.join(near)}?)" if near else ""))
    missing = [k for k in schema.get("required") or [] if k not in arguments]
    raise UnknownArgument(
        f"{name} has no argument {', '.join(parts)}. Nothing was run, because the result would "
        f"have left it out. It takes: {', '.join(known) or 'no arguments'}."
        + (f" Required and missing: {', '.join(missing)}." if missing else ""))
