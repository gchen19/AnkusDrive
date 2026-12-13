"""The uv workspace: ankusdrive on top of ankusdrive-analysis (issue #573).

Step 1 of the split adds an empty ``packages/ankusdrive-analysis`` member. Nothing
imports it yet, but the FreeCAD worker must already be able to, because the next
step moves ``ankusdrive/analysis/`` there and the worker imports it ~140 times.
FreeCAD's bundled Python cannot see an editable install, so this pins:

  * the workspace layout: root ``[tool.uv.workspace]`` names the member, the member
    is named ``ankusdrive-analysis`` and takes its version from its own
    ``__version__``;
  * the dependency runs one way: nothing in the member imports ``ankusdrive``;
  * the root wheel does not swallow the member's package;
  * ``ankusdrive/_workspace.py``: the host hands the worker the analysis package's
    location, and the worker's search finds it from a checkout with or without it;
  * ``worker.py`` binds those paths before ``import FreeCAD``, and ``client.py``
    passes them in the worker's environment;
  * live, when a ``freecadcmd`` is available: FreeCAD's own Python, running from
    this checkout, imports ``ankusdrive_analysis`` the way the worker does.

No FreeCAD needed except for the last check, which SKIPs without one.
Run: python3 tests/test_workspace.py
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ankusdrive import _workspace as ws  # noqa: E402

MEMBER = os.path.join(ROOT, "packages", "ankusdrive-analysis")
MEMBER_SRC = os.path.join(MEMBER, "src")
_PASS = _FAIL = 0


def _check(name, ok, detail=""):
    global _PASS, _FAIL
    if ok:
        _PASS += 1
        print(f"  PASS  {name}")
    else:
        _FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def _toml(path):
    try:
        import tomllib
    except ModuleNotFoundError:          # Python 3.10
        import tomli as tomllib          # type: ignore[no-redef]
    with open(path, "rb") as f:
        return tomllib.load(f)


def test_layout():
    root = _toml(os.path.join(ROOT, "pyproject.toml"))
    members = root.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", [])
    _check("root pyproject declares the uv workspace over packages/*",
           "packages/*" in members, str(members))
    member = _toml(os.path.join(MEMBER, "pyproject.toml"))
    _check("member is named ankusdrive-analysis",
           member["project"]["name"] == "ankusdrive-analysis", member["project"]["name"])
    attr = member["tool"]["setuptools"]["dynamic"]["version"]["attr"]
    _check("member versions from its own __version__",
           attr == "ankusdrive_analysis.__version__", attr)
    init = open(os.path.join(MEMBER_SRC, "ankusdrive_analysis", "__init__.py"),
                encoding="utf-8").read()
    ver = None
    for node in ast.parse(init).body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", None) == "__version__" for t in node.targets):
            ver = node.value.value
    _check("member __version__ is a PEP 440 string",
           bool(ver) and re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?(\.dev\d+)?", ver),
           repr(ver))


def test_one_way_dependency():
    bad = []
    pat = re.compile(r"^\s*(from|import)\s+ankusdrive(\.|\s|$)", re.M)
    for dirpath, _, files in os.walk(MEMBER_SRC):
        for f in files:
            if f.endswith(".py"):
                path = os.path.join(dirpath, f)
                if pat.search(open(path, encoding="utf-8").read()):
                    bad.append(os.path.relpath(path, ROOT))
    _check("nothing in ankusdrive-analysis imports ankusdrive", not bad, str(bad))


def test_root_wheel_excludes_member():
    # Read the root's own [tool.setuptools.packages.find] rather than a copy of it,
    # and honour its namespace default (true under pyproject), so a widened `where`
    # or `include` that would sweep the member into the ankusdrive wheel fails here.
    try:
        from setuptools import find_namespace_packages, find_packages
    except ImportError:
        print("  SKIP  root wheel package list (setuptools not installed)")
        return
    cfg = _toml(os.path.join(ROOT, "pyproject.toml"))["tool"]["setuptools"]["packages"]["find"]
    finder = find_namespace_packages if cfg.get("namespaces", True) else find_packages
    found = []
    for where in cfg.get("where", ["."]):
        found += finder(where=os.path.join(ROOT, where),
                        include=cfg.get("include", ["*"]), exclude=cfg.get("exclude", []))
    _check("root wheel's package list includes ankusdrive (the finder works)",
           "ankusdrive" in found, str(found[:5]))
    _check("root wheel carries no ankusdrive_analysis package",
           not any("ankusdrive_analysis" in p for p in found), str(found))


def test_search_paths():
    paths = ws.analysis_search_paths(ROOT, environ={})
    _check("from a checkout, the worker finds the member's src/",
           paths == [os.path.abspath(MEMBER_SRC)], str(paths))
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "ankusdrive_analysis"))
        paths = ws.analysis_search_paths(ROOT, environ={ws.ENV: tmp})
        _check("the host's location comes first",
               paths == [os.path.abspath(tmp), os.path.abspath(MEMBER_SRC)], str(paths))
        paths = ws.analysis_search_paths(tmp, environ={ws.ENV: tmp})
        _check("a wheel install (no packages/ dir) uses only the host's location",
               paths == [os.path.abspath(tmp)], str(paths))
    paths = ws.analysis_search_paths(ROOT, environ={ws.ENV: MEMBER_SRC})
    _check("the same directory is never added twice", len(paths) == 1, str(paths))
    with tempfile.TemporaryDirectory() as tmp:
        paths = ws.analysis_search_paths(tmp, environ={ws.ENV: os.path.join(tmp, "nope")})
        _check("a stale or missing location is ignored", paths == [], str(paths))


def test_host_side():
    preset = ws.worker_env_additions({ws.ENV: "/somewhere"})
    _check("an explicit ANKUSDRIVE_ANALYSIS_PATH is left alone", preset == {}, str(preset))
    sys.path.insert(0, MEMBER_SRC)
    try:
        sys.modules.pop("ankusdrive_analysis", None)
        parent = ws.host_analysis_parent()
        _check("the host locates its ankusdrive_analysis without importing it",
               parent == os.path.abspath(MEMBER_SRC)
               and "ankusdrive_analysis" not in sys.modules, str(parent))
        add = ws.worker_env_additions({})
        _check("the host hands that location to the worker",
               add == {ws.ENV: os.path.abspath(MEMBER_SRC)}, str(add))
    finally:
        sys.path.remove(MEMBER_SRC)


def test_worker_and_client_wiring():
    src = open(os.path.join(ROOT, "ankusdrive", "worker.py"), encoding="utf-8").read()
    bind = src.find("analysis_search_paths(_PKG_PARENT)")
    fc = src.find("import FreeCAD as App")
    _check("worker.py binds the analysis paths before importing FreeCAD",
           0 <= bind < fc, f"bind={bind} freecad={fc}")
    client = open(os.path.join(ROOT, "ankusdrive", "client.py"), encoding="utf-8").read()
    _check("client.py passes the analysis location in the worker's environment",
           "_workspace.worker_env_additions()" in client)


_PROBE = r'''
import json, os, sys
parent = os.environ["PROBE_PKG_PARENT"]
sys.path.insert(0, parent)
import ankusdrive  # noqa: F401
sys.path.remove(parent)
sys.path.append(parent)
from ankusdrive._workspace import analysis_search_paths
for p in analysis_search_paths(parent):
    if p not in sys.path:
        sys.path.append(p)
import ankusdrive_analysis
print("PROBE " + json.dumps({"file": ankusdrive_analysis.__file__,
                              "version": ankusdrive_analysis.__version__}))
'''


def test_live_freecad():
    exe = os.environ.get("ANKUSDRIVE_FREECADCMD") or shutil.which("freecadcmd") \
        or shutil.which("FreeCADCmd")
    if not exe:
        print("  SKIP  live: FreeCAD's Python imports ankusdrive_analysis (no freecadcmd)")
        return
    with tempfile.TemporaryDirectory() as tmp:
        probe = os.path.join(tmp, "probe.py")
        with open(probe, "w", encoding="utf-8") as f:
            f.write(_PROBE)
        env = {k: v for k, v in os.environ.items() if k != ws.ENV}
        env["PROBE_PKG_PARENT"] = ROOT
        try:
            out = subprocess.run([exe, probe], capture_output=True, text=True,
                                 timeout=300, env=env, cwd=tmp)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _check("live: freecadcmd ran the probe", False, repr(exc))
            return
        line = next((ln for ln in (out.stdout + out.stderr).splitlines()
                     if ln.startswith("PROBE ")), None)
        got = json.loads(line[6:]) if line else {}
        _check("live: FreeCAD's Python imports ankusdrive_analysis from this checkout",
               os.path.abspath(got.get("file", "")).startswith(os.path.abspath(MEMBER_SRC)),
               (out.stdout + out.stderr)[-2000:])


def main():
    print("== workspace layout ==")
    test_layout()
    test_one_way_dependency()
    test_root_wheel_excludes_member()
    print("== worker finds the analysis package ==")
    test_search_paths()
    test_host_side()
    test_worker_and_client_wiring()
    test_live_freecad()
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
