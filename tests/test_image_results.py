"""Renders as MCP image content (review item 10).

``ankusdrive/image_results.py`` sends each PNG a render tool builds as an MCP image
content block, with the rest of the result as JSON text where every ``png_base64``
became ``image`` (its 1-based position among the image blocks).
``ANKUSDRIVE_IMAGE_RESULTS=base64`` keeps the old JSON. Three tiers, each skipping
(and saying so) when its prerequisite is missing:

  * **static** (stdlib, fast lane) — switch parsing (unset -> content, junk raises);
    split/rebuild are exact inverses, so the journal's digest is over what the client
    got; a result without a PNG passes through; the server applies the wrapper after
    the journal; every tool in mcp_server.py that can return a PNG is in TOOLS.
  * **server** (needs ``mcp`` + numpy/Pillow, no FreeCAD) — the real server module with
    the worker call stubbed: render_view and render_views go out as one text block plus
    one decodable PNG block per image, sized as asked, with no base64 left in the text;
    the journal's result_digest equals the digest of the rebuilt result; in base64 mode
    the client gets the old single JSON block.
  * **freecad** (needs ``mcp`` + FreeCAD) — over real stdio against a real worker: a
    box rendered with render_view and render_views comes back as image blocks whose
    PNGs have the requested size, and base64 mode still returns png_base64.

Run:  .venv/bin/python3 tests/test_image_results.py
"""
import ast
import base64
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "ankusdrive"
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))   # the shared _mcp_python helper
from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason  # noqa: E402

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _png_size(b64: str) -> tuple:
    raw = base64.b64decode(b64)
    assert raw[:8] == PNG_SIG, "not a PNG"
    return struct.unpack(">II", raw[16:24])     # IHDR width, height


# --- static ---------------------------------------------------------------------

def test_mode_parsing():
    ir = _load("image_results_under_test", PKG / "image_results.py")
    assert ir.mode(None) == "content" and ir.mode("") == "content" and ir.mode("  ") == "content"
    assert ir.mode("content") == "content" and ir.mode(" BASE64 ") == "base64"
    for v in ("png", "true", "images"):
        try:
            ir.mode(v)
        except ValueError:
            continue
        raise AssertionError(f"mode({v!r}) did not raise — a typo must not pick a format silently")


def test_split_and_rebuild_are_inverses():
    ir = _load("image_results_under_test2", PKG / "image_results.py")
    one = {"png_base64": "QUFB", "width": 4, "height": 2, "view": "iso"}
    meta, imgs = ir.split(one)
    assert meta == {"image": 1, "width": 4, "height": 2, "view": "iso"} and imgs == ["QUFB"], (meta, imgs)
    assert ir.rebuild(meta, imgs) == one
    many = {"views": {"iso": {"png_base64": "A1", "width": 3}, "top": {"png_base64": "B2"}}, "vertices": 8}
    meta, imgs = ir.split(many)
    assert meta["views"]["iso"]["image"] == 1 and meta["views"]["top"]["image"] == 2 and imgs == ["A1", "B2"]
    assert "png_base64" not in json.dumps(meta)
    assert ir.rebuild(meta, imgs) == many
    js = _load("journal_store_under_test", PKG / "journal_store.py")
    assert js.digest(ir.rebuild(meta, imgs)) == js.digest(many), "the journal digest would not match"


def test_results_without_a_png_pass_through():
    ir = _load("image_results_under_test3", PKG / "image_results.py")
    for r in ({"ok": False, "status": "missing", "reason": "no Blender"},
              {"job_id": "j1", "status": "running"}, "pong", None):
        assert ir.to_content(r) is r, r
    clash = {"png_base64": "QUFB", "image": "already here"}
    meta, imgs = ir.split(clash)
    assert imgs == [] and meta == clash, "a dict with its own `image` key must keep its PNG inline"


def test_server_wiring():
    src = (PKG / "mcp_server.py").read_text(encoding="utf-8")
    journal_at = src.find("JOURNAL = _journal.apply(")
    image_at = src.find("IMAGE_RESULTS = _image_results.apply(mcp)")
    assert journal_at != -1 and image_at != -1 and journal_at < image_at, \
        "image content must wrap after the journal, so the journal keeps the full dict"
    assert src.rfind("@mcp.tool(") < image_at, "a tool is registered after image results are applied"


def test_every_png_tool_is_listed():
    ir = _load("image_results_under_test4", PKG / "image_results.py")
    src = (PKG / "mcp_server.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    tools = [n for n in tree.body if isinstance(n, ast.FunctionDef) and any(
        isinstance(d, ast.Call) and getattr(d.func, "attr", None) == "tool" for d in n.decorator_list)]
    png = {n.name for n in tools if "png_base64" in ast.get_source_segment(src, n)
           or 'image, png_path' in (ast.get_docstring(n) or "")}
    assert {"render_view", "render_views", "render_fem_results"} <= png, png
    missing = png - set(ir.TOOLS)
    assert not missing, f"tools that return a PNG but are not in image_results.TOOLS: {sorted(missing)}"
    stale = set(ir.TOOLS) - {n.name for n in tools}
    assert not stale, f"image_results.TOOLS names tools that do not exist: {sorted(stale)}"


# --- server (needs mcp + numpy/Pillow; the worker call is stubbed) ---------------------

_INPROCESS = r'''
import asyncio, json, os, sys
sys.path.insert(0, os.environ["AD_REPO"])
from ankusdrive import mcp_server as ms, journal, image_results as ir, journal_store as js

TETRA = {"vertices": [[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 10]],
         "triangles": [[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]]}
ms._call = lambda method, _timeout=None, **p: TETRA if method == "tessellate" else {}

def blocks(r):
    if hasattr(r, "content"):
        r = r.content
    elif isinstance(r, tuple):
        r = r[0]
    return [b.model_dump(by_alias=True, exclude_none=True) for b in r]

async def main():
    out = {"applied": ms.IMAGE_RESULTS}
    for name, args in (("render_view", {"handle": "t", "width": 120, "height": 90}),
                       ("render_views", {"handle": "t", "views": ["iso", "top"], "width": 64, "height": 48})):
        b = blocks(await ms.mcp.call_tool(name, args))
        entry = journal.snapshot()["entries"][-1]
        rebuilt = None
        if b and b[0]["type"] == "text":
            try:
                meta = json.loads(b[0]["text"])
                rebuilt = js.digest(ir.rebuild(meta, [x["data"] for x in b[1:] if x["type"] == "image"]))
            except ValueError:
                pass
        out[name] = {"blocks": b, "journal_tool": entry["tool"], "journal_digest": entry.get("result_digest"),
                     "rebuilt_digest": rebuilt}
    print("RESULT " + json.dumps(out))

asyncio.run(main())
'''


def _inprocess(mode):
    env = {**os.environ, "ANKUSDRIVE_TOOLSETS": "all", "AD_REPO": str(REPO),
           "ANKUSDRIVE_CONFIG": os.path.join(tempfile.mkdtemp(prefix="img_res_"), "absent.toml")}
    env.pop("ANKUSDRIVE_JOURNAL_DIR", None)
    env.pop("ANKUSDRIVE_JOURNAL_FORMAL", None)
    env.pop("ANKUSDRIVE_IMAGE_RESULTS", None)
    if mode is not None:
        env["ANKUSDRIVE_IMAGE_RESULTS"] = mode
    p = subprocess.run([sys.executable, "-c", _INPROCESS], cwd=REPO, env=env, text=True,
                       capture_output=True, timeout=180)
    line = next((ln for ln in p.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert p.returncode == 0 and line, f"in-process server run failed:\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}"
    return json.loads(line[len("RESULT "):])


def server_test_renders_go_out_as_image_blocks():
    out = _inprocess(None)
    assert out["applied"]["mode"] == "content", out["applied"]
    assert {"render_view", "render_views", "render_fem_results", "render_photoreal", "render_job"} \
        <= set(out["applied"]["tools"]), out["applied"]
    one = out["render_view"]["blocks"]
    assert [b["type"] for b in one] == ["text", "image"], [b["type"] for b in one]
    meta = json.loads(one[0]["text"])
    assert meta["image"] == 1 and "png_base64" not in one[0]["text"], one[0]["text"][:300]
    assert meta["width"] == 120 and meta["height"] == 90 and meta["triangles"] == 4, meta
    assert one[1]["mimeType"] == "image/png" and _png_size(one[1]["data"]) == (120, 90)
    many = out["render_views"]["blocks"]
    assert [b["type"] for b in many] == ["text", "image", "image"], [b["type"] for b in many]
    meta = json.loads(many[0]["text"])
    assert meta["views"]["iso"]["image"] == 1 and meta["views"]["top"]["image"] == 2, meta
    assert all(_png_size(b["data"]) == (64, 48) for b in many[1:])
    assert many[1]["data"] != many[2]["data"], "iso and top came back as the same picture"
    for name in ("render_view", "render_views"):
        r = out[name]
        assert r["journal_tool"] == name and r["journal_digest"], r
        assert r["rebuilt_digest"] == r["journal_digest"], \
            f"{name}: the journal's digest is not over the PNG the client received"


def server_test_base64_mode_keeps_the_old_json():
    out = _inprocess("base64")
    assert out["applied"] == {"mode": "base64", "tools": []}, out["applied"]
    one = out["render_view"]["blocks"]
    assert [b["type"] for b in one] == ["text"], [b["type"] for b in one]
    meta = json.loads(one[0]["text"])
    assert "image" not in meta and _png_size(meta["png_base64"]) == (120, 90), list(meta)


# --- freecad (needs mcp + a real worker) ----------------------------------------------

def _stdio(mode, calls):
    env = {**os.environ, "ANKUSDRIVE_TOOLSETS": "all",
           "ANKUSDRIVE_CONFIG": os.path.join(tempfile.mkdtemp(prefix="img_res_fc_"), "absent.toml")}
    env.pop("ANKUSDRIVE_IMAGE_RESULTS", None)
    if mode is not None:
        env["ANKUSDRIVE_IMAGE_RESULTS"] = mode
    p = subprocess.Popen([sys.executable, "-m", "ankusdrive", "mcp"], cwd=REPO, env=env, text=True, bufsize=1,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    ids = iter(range(1, 1000))

    def rpc(method, params):
        i = next(ids)
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        while True:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError(f"server exited before {method}")
            msg = json.loads(line)
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg["result"]

    def tool(_tool, **args):          # positional-only in spirit: new_document takes `name`
        r = rpc("tools/call", {"name": _tool, "arguments": args})
        assert not r.get("isError"), f"{_tool} failed: {r['content'][0].get('text', '')[:500]}"
        return r["content"]
    try:
        rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": "t", "version": "1"}})
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        p.stdin.flush()
        tool("new_document", name="img")
        box = json.loads(tool("add_primitive", kind="box", w=30, d=20, h=10)[0]["text"])
        return calls(tool, box["handle"])
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()


def freecad_test_real_renders_are_image_blocks():
    def calls(tool, h):
        return tool("render_view", handle=h, width=160, height=120), \
            tool("render_views", handle=h, views=["iso", "front", "top"], width=96, height=72)
    one, many = _stdio(None, calls)
    assert [b["type"] for b in one] == ["text", "image"], [b["type"] for b in one]
    meta = json.loads(one[0]["text"])
    assert meta["image"] == 1 and meta["triangles"] > 0 and "png_base64" not in one[0]["text"], meta
    assert one[1]["mimeType"] == "image/png" and _png_size(one[1]["data"]) == (160, 120)
    assert [b["type"] for b in many] == ["text", "image", "image", "image"], [b["type"] for b in many]
    views = json.loads(many[0]["text"])["views"]
    assert [views[v]["image"] for v in ("iso", "front", "top")] == [1, 2, 3], views
    assert all(_png_size(b["data"]) == (96, 72) for b in many[1:])
    assert len({b["data"] for b in many[1:]}) == 3, "two views came back as the same picture"
    # The text the model reads is now small: the PNG is no longer inlined as base64.
    assert len(one[0]["text"]) < 1000, len(one[0]["text"])


def freecad_test_base64_mode_on_a_real_worker():
    def calls(tool, h):
        return tool("render_view", handle=h, width=160, height=120)
    one = _stdio("base64", calls)
    assert [b["type"] for b in one] == ["text"], [b["type"] for b in one]
    meta = json.loads(one[0]["text"])
    assert "image" not in meta and _png_size(meta["png_base64"]) == (160, 120), list(meta)


def _freecad_available() -> bool:
    try:
        from ankusdrive import client
        path = client._resolve_freecadcmd()
    except Exception:
        return False
    return bool(path and Path(path).exists())


def _tests():
    g = globals()
    out = [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]
    have_mcp = importlib.util.find_spec("mcp") is not None
    have_raster = all(importlib.util.find_spec(m) is not None for m in ("numpy", "PIL"))
    if not have_mcp or not have_raster:
        print(f"  SKIP server tier — {mcp_skip_reason() if not have_mcp else 'numpy/Pillow missing'}")
    else:
        out.append(("server_test_renders_go_out_as_image_blocks", server_test_renders_go_out_as_image_blocks))
        out.append(("server_test_base64_mode_keeps_the_old_json", server_test_base64_mode_keeps_the_old_json))
    if not have_mcp or not have_raster or not _freecad_available():
        print("  SKIP freecad tier — needs mcp, numpy/Pillow and a resolvable freecadcmd")
    else:
        out.append(("freecad_test_real_renders_are_image_blocks", freecad_test_real_renders_are_image_blocks))
        out.append(("freecad_test_base64_mode_on_a_real_worker", freecad_test_base64_mode_on_a_real_worker))
    return out


def main():
    # An interpreter with `mcp` (and the rest of the host deps), found by probing —
    # not assumed to be the one run_all.sh started (#449). Re-execs, or returns.
    ensure_mcp_interpreter(__file__, needs=HOST_DEPS)
    failures = []
    t_suite = time.time()
    tests = _tests()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:52s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:52s} ({time.time() - t0:.2f}s)")
    print()
    total = time.time() - t_suite
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(tests)}/{len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
