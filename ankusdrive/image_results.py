"""Renders come back as MCP image content, not base64 text (review item 10).

``render_view``, ``render_views``, ``render_fem_results``, ``render_photoreal`` and
``render_job`` build a PNG. Until 0.6.0 they returned it as ``png_base64`` inside the
JSON result, so the model paid the full token cost of a string it could not look at:
a 512x512 preview is tens of thousands of characters of base64.

Now each PNG goes back as an MCP image content block, which a client shows to the
model as an image. The text block that comes first is the same JSON as before with
every ``png_base64`` replaced by ``image``: the PNG's 1-based position among the
image blocks that follow (``render_views`` sends one image per view, in the order the
views appear). Nothing else in the result changes.

The switch is ``ANKUSDRIVE_IMAGE_RESULTS`` (env, then ``image_results`` in
config.toml):

* **unset** or ``content`` — image blocks (the default).
* ``base64`` — the old shape, ``png_base64`` in the JSON text, for a client that
  drops image content or a script that parses the JSON.

Anything else raises at server start, like the other switches.

Only the MCP boundary changes. The Python functions in ``mcp_server`` still return
the dict with ``png_base64``, and the session journal records that dict, so its
``result_digest`` is over the PNG a client received: :func:`rebuild` puts each image
block's data back in place of its ``image`` number, and ``journal_store.digest`` of
that equals the journal's digest.
"""
from __future__ import annotations

import functools
import json
from typing import Any

ENV = "ANKUSDRIVE_IMAGE_RESULTS"
KEY = "png_base64"
REF = "image"
MIME = "image/png"
# Every tool whose result can carry a PNG. tests/test_image_results.py fails when a
# tool in mcp_server.py mentions png_base64 and is missing here.
TOOLS = ("render_view", "render_views", "render_fem_results", "render_photoreal", "render_job")
# render_views nests its PNGs one level down (views -> {view} -> png_base64).
_MAX_DEPTH = 3
_MODES = {"content", "base64"}


def mode(value: str | None) -> str:
    """Parse a raw switch value. Unset/blank -> ``content``. Raises ValueError on junk."""
    raw = (value or "").strip().lower()
    if not raw:
        return "content"
    if raw in _MODES:
        return raw
    raise ValueError(f"{ENV}={value!r} is not a known mode; use content or base64")


def current() -> str:
    from ankusdrive import config as _config
    return mode(_config.get(ENV))


def split(result: Any) -> tuple[Any, list[str]]:
    """``(meta, images)``: a copy of ``result`` with each base64 PNG replaced by its
    1-based ``image`` number, and the base64 strings in that order. A dict that
    already has an ``image`` key keeps its PNG inline, so :func:`rebuild` is exact."""
    images: list[str] = []

    def walk(d: dict, depth: int) -> dict:
        out = {}
        for k, v in d.items():
            if k == KEY and isinstance(v, str) and REF not in d:
                images.append(v)
                out[REF] = len(images)
            elif isinstance(v, dict) and depth < _MAX_DEPTH:
                out[k] = walk(v, depth + 1)
            else:
                out[k] = v
        return out

    if not isinstance(result, dict):
        return result, images
    return walk(result, 0), images


def rebuild(meta: Any, images: list[str]) -> Any:
    """The inverse of :func:`split`: the tool's full result, as the journal recorded it."""
    def walk(d: dict, depth: int) -> dict:
        out = {}
        for k, v in d.items():
            if k == REF and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= len(images):
                out[KEY] = images[v - 1]
            elif isinstance(v, dict) and depth < _MAX_DEPTH:
                out[k] = walk(v, depth + 1)
            else:
                out[k] = v
        return out

    return walk(meta, 0) if isinstance(meta, dict) else meta


def to_content(result: Any) -> Any:
    """``[TextContent(meta JSON), ImageContent, ...]`` for a result that carries PNGs;
    any other result (a miss dict, a job still running) comes back unchanged."""
    meta, images = split(result)
    if not images:
        return result
    from mcp.types import ImageContent, TextContent
    return [TextContent(type="text", text=json.dumps(meta, indent=2, default=str)),
            *(ImageContent(type="image", data=b, mimeType=MIME) for b in images)]


def wrap(fn):
    if getattr(fn, "__ankusdrive_image_content__", False):
        return fn

    @functools.wraps(fn)
    def as_content(*a, **kw):
        return to_content(fn(*a, **kw))

    as_content.__ankusdrive_image_content__ = True
    return as_content


def report() -> dict:
    """``{mode}`` — or ``{mode: "base64", error}`` for an invalid switch value."""
    try:
        return {"mode": current()}
    except ValueError as e:
        return {"mode": "base64", "error": str(e)}


def apply(mcp) -> dict:
    """Wrap the image tools still registered on ``mcp`` so their PNGs go out as image
    content. Run last, after the journal wraps every tool, so the journal keeps the
    dict. Raises on an invalid switch. Returns ``{mode, tools}``."""
    m = current()
    tools = mcp._tool_manager._tools
    wrapped = []
    if m == "content":
        for name in TOOLS:
            tool = tools.get(name)
            if tool is not None:
                tool.fn = wrap(tool.fn)
                wrapped.append(name)
    return {"mode": m, "tools": wrapped}
