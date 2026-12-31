"""
File arguments: ``~`` is the home folder, and results report the full path.

FreeCAD and ``open`` take ``~/box.step`` literally, so a save went to a folder named
``~`` under the worker's working directory and reported success. ``_user_paths`` in
worker.py resolves these arguments before a handler reads them.

  static  every handler that reads a file argument declares it with @_user_paths
  unit    the helper: ~, relative, empty, missing, nested, caller's dict untouched
  live    save / open / export / drawing / registry tools, with HOME and the working
          directory set to temporary folders (needs freecadcmd; SKIPs without it)

Run: python3 tests/test_user_paths.py
"""
import ast
import functools
import json
import os
import re
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

SRC = (REPO / "ankusdrive" / "worker.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
FUNCS = {n.name: n for n in TREE.body if isinstance(n, ast.FunctionDef)}

PATH_ARGS = {"path", "manifest", "lockfile", "registry", "project", "base_dir", "out", "out_dir",
             "output_dir", "workdir", "case_dir", "cooling_case_dir", "stl_path", "baseline"}
# These call _user_path in the body, or use the argument as a label and open nothing.
NOT_DECLARED = {("step_read", "path"), ("run_script", "path"), ("set_title_block", "project")}


def _decorator_args(node, name):
    for d in node.decorator_list:
        if isinstance(d, ast.Call) and getattr(d.func, "id", "") == name:
            return [a.value for a in d.args]
    return []


def _reads(node):
    """The PATH_ARGS a function reads from its request ``p``, or passes ``p`` on to be read."""
    seen, todo, keys = set(), [node.name], set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        text = ast.get_source_segment(SRC, FUNCS[name])
        keys |= set(re.findall(r'\bp(?:\.get\(|\[)"(\w+)"', text)) & PATH_ARGS
        for c in ast.walk(FUNCS[name]):
            if (isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in FUNCS
                    and any(isinstance(a, ast.Name) and a.id == "p" for a in c.args)):
                todo.append(c.func.id)
    return keys


def test_every_handler_declares_its_file_arguments():
    checked, missing = 0, []
    for node in FUNCS.values():
        for tool in _decorator_args(node, "handler"):
            declared = set(_decorator_args(node, "_user_paths"))
            for key in _reads(node):
                checked += 1
                if key not in declared and (tool, key) not in NOT_DECLARED:
                    missing.append((tool, key))
    assert checked > 50, f"the scan found only {checked} file arguments"
    assert not missing, f"add @_user_paths(...) under @handler for: {missing}"
    assert _decorator_args(FUNCS["_h_add_part"], "_user_paths") == ["source.path"]


def test_every_file_argument_of_an_mcp_tool_is_resolved():
    """The same check from the other side: an argument an agent can pass."""
    declared = {t: set(_decorator_args(n, "_user_paths"))
                for n in FUNCS.values() for t in _decorator_args(n, "handler")}
    tree = ast.parse((REPO / "ankusdrive" / "mcp_server.py").read_text(encoding="utf-8"))
    missing = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in declared:
            missing += [(n.name, a.arg) for a in n.args.args + n.args.kwonlyargs
                        if a.arg in PATH_ARGS and a.arg not in declared[n.name]
                        and (n.name, a.arg) not in NOT_DECLARED
                        and ast.unparse(a.annotation or ast.Constant(None)).startswith("str")]
    assert not missing, missing


def _helpers():
    ns = {"os": os, "functools": functools}
    for name in ("_user_path", "_user_paths"):
        exec(ast.get_source_segment(SRC, FUNCS[name]), ns)
    return ns["_user_path"], ns["_user_paths"]


def test_helper():
    one, many = _helpers()
    home = os.path.expanduser("~")
    assert one("~/a.step") == os.path.join(home, "a.step")
    assert one("a.step") == os.path.join(os.getcwd(), "a.step")
    assert one("") == "" and one(None) is None, "empty and missing stay as they are"

    seen = many("path", "source.path", "gone")(lambda p: p)
    given = {"path": "~/a", "source": {"path": "~/b", "object": "~/label"}, "n": 1}
    kept = json.loads(json.dumps(given))
    assert seen(given) == {"path": one("~/a"), "n": 1,
                           "source": {"path": one("~/b"), "object": "~/label"}}
    assert given == kept, "the caller's dict was changed"
    assert seen({"source": "box_1"}) == {"source": "box_1"}
    assert seen({}) == {}


def test_a_swapped_in_variant_is_resolved():
    """Its file is nested and may be relative to the manifest, so the handler expands only ``~``."""
    from ankusdrive.gates import substitutability
    ns = {"os": os, "HANDLERS": {}}
    exec(ast.get_source_segment(SRC, FUNCS["_h_substitutability_check"]), ns)
    real, seen = substitutability.substitutability_report, []
    substitutability.substitutability_report = lambda _m, _s, variant, *_a, **_k: seen.append(variant)
    try:
        for variant in ({"file": "~/b.FCStd", "library": "~x"}, {"manifest": "~/b.json"},
                        {"file": "parts/b.FCStd"}):
            ns["_h_substitutability_check"]({"manifest": "m.json", "slot": "peg", "variant": variant})
    finally:
        substitutability.substitutability_report = real
    home = os.path.expanduser("~")
    assert seen == [{"file": home + "/b.FCStd", "library": "~x"}, {"manifest": home + "/b.json"},
                    {"file": "parts/b.FCStd"}], seen


def test_replay_links_a_returned_full_path_to_the_argument_it_came_from():
    from ankusdrive import replay

    def script(given, full, later):
        def step(seq, tool, args, result):
            return {"seq": seq, "tool": tool, "args": args, "ok": True, "result": result,
                    "workspace": "default", "worker_pid": 1, "txn_depth": 0}
        out = replay.export([
            step(1, "new_document", {"name": "a"}, {"doc": "a"}),
            step(2, "export_shape", {"path": given}, {"path": full, "size": 9, "object": "Box"}),
            step(3, "open_document", {"path": later}, {"doc": "b", "objects": []})])
        assert not out["prerequisites"], out["prerequisites"]
        assert not [w for w in out["warnings"] if "produced" in w], out["warnings"]
        assert "Users" not in out["script"], out["script"]
        return [re.search(r"path=(.*?)[,)]", ln).group(1) for ln in out["script"].splitlines()
                if re.search(r"s\.(export_shape|open_document)\(", ln)]

    for given, full in (("~/job/box.step", "/Users/you/job/box.step"),
                        ("job/box.step", "/Users/you/job/box.step"),
                        ("../box.step", "/Users/you/box.step"),
                        ("~\\job\\box.step", "C:\\Users\\you\\job\\box.step")):
        wrote, read = script(given, full, full)
        assert wrote == read, (given, wrote, read)


def test_replay_knows_every_argument_the_worker_resolves():
    from ankusdrive import replay
    declared = {a for n in FUNCS.values() for a in _decorator_args(n, "_user_paths")}
    assert replay._RESOLVED_PARAMS == declared, replay._RESOLVED_PARAMS ^ declared

    for name in sorted(declared):
        def args(path, name=name):
            head, _, rest = name.partition(".")
            return {head: {rest: path} if rest else path}
        full = "/Users/you/job/part"
        got = replay._as_first_given([
            {"ok": True, "args": args("~/job/part"), "result": {"used": full}},
            {"ok": True, "args": args(full), "result": {}}])
        assert got[1]["args"] == args("~/job/part"), (name, got[1]["args"])


def _live(body):
    """Run ``body(worker, home, cwd)`` with HOME and the working directory temporary."""
    from ankusdrive import Worker
    saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
    was = os.getcwd()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = os.path.realpath(tmp)
        home, cwd = os.path.join(tmp, "home"), os.path.join(tmp, "cwd")
        os.mkdir(home)
        os.mkdir(cwd)
        try:
            os.environ.update(HOME=home, USERPROFILE=home)
            os.chdir(cwd)
            with Worker() as w:
                body(w, home, cwd)
            assert not os.path.exists(os.path.join(cwd, "~")), "a folder named ~ was created"
        finally:
            os.chdir(was)
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def _at(result, *parts):
    want = os.path.join(*parts)
    assert result["path"] == want, (result["path"], want)
    assert os.path.getsize(want) == result["size"] > 0


def test_live_save_open_export():
    def body(w, home, cwd):
        w.call("new_document", name="box")
        w.call("add_primitive", kind="box", w=10, d=10, h=10)
        for tool, name in (("save_document", "box.FCStd"), ("save_document", "saved.step"),
                           ("export_shape", "box.step"), ("export_shape", "box.stl"),
                           ("export_shape", "box.brep")):
            _at(w.call(tool, path=f"~/{name}"), home, name)
            _at(w.call(tool, path=name), cwd, name)
        w.call("close_document", name="box")
        # one copy each, so an open can only succeed by reading the right folder
        for name in ("box.FCStd", "saved.step"):
            os.unlink(os.path.join(cwd, name))
        os.unlink(os.path.join(home, "box.step"))
        for path in ("~/box.FCStd", "~/saved.step", "box.step"):
            assert w.call("open_document", path=path)["objects"], path
        w.call("new_document", name="asm")
        asm = w.call("make_assembly")
        w.call("save_document", path="~/asm.FCStd")            # a link needs a saved owner
        w.call("add_part", assembly=asm["handle"], source={"path": "~/box.FCStd"})
    _live(body)


def test_live_reports_and_projects():
    def body(w, home, cwd):
        w.call("new_document", name="d")
        box = w.call("add_primitive", kind="box", w=20, d=10, h=5)
        page = w.call("make_drawing_page")
        svg = os.path.join(home, "sheet.svg")
        with open(page["template"], encoding="utf-8") as src, open(svg, "w", encoding="utf-8") as dst:
            dst.write(src.read())
        page = w.call("make_drawing_page", template="~/sheet.svg")
        assert page["template"] == svg, page
        w.call("add_projection_group", page=page["handle"], body=box["handle"], views=["Front"])
        for name in ("d.svg", "d.dxf"):
            _at(w.call("export_drawing", page=page["handle"], path=f"~/{name}"), home, name)
            _at(w.call("export_drawing", page=page["handle"], path=name), cwd, name)

        made = w.call("scaffold_project", base_dir="~/proj", name="proj",
                      components={"a": {"file": "a.FCStd"}},
                      instances=[{"component": "a", "name": "a1"}])
        assert made["registry"] == os.path.join(home, "proj", "items.json"), made
        w.call("save_document", path="~/proj/a.FCStd")
        assert w.call("project_validate", project="~/proj/project.json")["ok"]
        new = w.call("items_new", registry="~/proj/items.json", item="bracket")
        assert new["registry"] == made["registry"], new
        assert w.call("items_validate", registry="~/proj/items.json")["count"] == 1
        lock = w.call("assembly_lock", manifest="~/proj/manifest.json", lockfile="my.lock")
        assert lock["lockfile"] == os.path.join(cwd, "my.lock"), lock
        assert os.path.isfile(lock["lockfile"])
        w.call("baseline_create", label="r1", registry="~/proj/items.json", out="~/base.json")
        assert os.path.isfile(os.path.join(home, "base.json"))
        w.call("new_document", name="flat")
        flat = w.call("sheet_base", profile=[[0, 0], [40, 0], [40, 30], [0, 30]], thickness_mm=1.0)
        _at(w.call("sheet_flat_export", handle=flat["handle"], path="~/flat.dxf"), home, "flat.dxf")
    _live(body)


def main():
    from ankusdrive.client import FREECADCMD
    import shutil
    live = bool(shutil.which(FREECADCMD) or os.path.isfile(FREECADCMD))
    failed = 0
    for name, fn in list(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        if name.startswith("test_live") and not live:
            print(f"  SKIP  {name}: freecadcmd not found")
            continue
        try:
            fn()
            print(f"  PASS  {name}")
        except Exception:
            failed += 1
            print(f"  FAIL  {name}")
            traceback.print_exc()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
