"""The uv workspace: ankusdrive on top of ankusdrive-analysis (issue #573).

Step 1 of the split added the ``packages/ankusdrive-analysis`` member; step 2 moved
``ankusdrive/analysis/`` (all but ``fsi_case``) and ``ankusdrive/sheetmetal.py``
into it, and the old import paths are aliases for the new ones. The worker imports
those modules ~140 times and FreeCAD's bundled Python cannot see an editable
install, so this pins:

  * the workspace layout: root ``[tool.uv.workspace]`` names the member, the member
    is named ``ankusdrive-analysis`` and takes its version from its own
    ``__version__``;
  * the dependency runs one way: nothing in the member imports ``ankusdrive``;
  * the root wheel does not swallow the member's package, and ankusdrive pins the
    member's exact version, resolved from the workspace;
  * the aliases: ``ankusdrive.analysis.X`` and ``ankusdrive.sheetmetal`` are the
    same module objects as ``ankusdrive_analysis.X``, ``fsi_case`` still loads from
    ``ankusdrive/analysis/``, and the fluids install hint is still rewritten for
    the host's install kind;
  * ``ankusdrive/_workspace.py``: the host hands the worker the analysis package's
    location, and the worker's search finds it from a checkout with or without it;
  * ``worker.py`` binds those paths before ``import FreeCAD``, and ``client.py``
    passes them in the worker's environment;
  * live, when a ``freecadcmd`` is available: FreeCAD's own Python, running from
    this checkout, imports ``ankusdrive_analysis`` the way the worker does, and
    ``ankusdrive.analysis.thermal`` resolves to it.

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


def test_root_pins_member():
    root = _toml(os.path.join(ROOT, "pyproject.toml"))
    init = open(os.path.join(MEMBER_SRC, "ankusdrive_analysis", "__init__.py"),
                encoding="utf-8").read()
    ver = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.M).group(1)
    deps = root["project"]["dependencies"]
    pins = [d for d in deps if re.match(r"ankusdrive-analysis\b", d)]
    _check("ankusdrive depends on ankusdrive-analysis at exactly the member's version",
           pins == [f"ankusdrive-analysis=={ver}"], f"{pins} vs {ver}")
    src = root.get("tool", {}).get("uv", {}).get("sources", {}).get("ankusdrive-analysis")
    _check("uv resolves ankusdrive-analysis from the workspace",
           src == {"workspace": True}, str(src))


_ALIAS_PROBE = r'''
import importlib, json, os, sys
out = {}
if os.environ.get("PROBE_REAL_FIRST"):
    import ankusdrive_analysis.thermal  # noqa: F401
import ankusdrive.analysis as A
from ankusdrive.analysis import thermal, fluids
# By full dotted name, so the import system resolves it rather than an attribute
# lookup on the (real) materials package.
fcmat = importlib.import_module("ankusdrive.analysis.materials.fcmat")
from ankusdrive.analysis import fsi_case
from ankusdrive import sheetmetal
import ankusdrive_analysis as R
out["thermal"] = thermal is importlib.import_module("ankusdrive_analysis.thermal")
out["fcmat"] = fcmat is importlib.import_module("ankusdrive_analysis.materials.fcmat")
out["materials"] = A.materials is R.materials
out["sheetmetal"] = sheetmetal is importlib.import_module("ankusdrive_analysis.sheetmetal")
out["spec"] = thermal.__spec__.name
out["fsi_case"] = fsi_case.__file__
out["hint"] = fluids._install_hint()
try:
    importlib.import_module("ankusdrive.analysis.no_such_module")
    out["missing"] = "imported"
except ModuleNotFoundError as e:
    out["missing"] = e.name
print("PROBE " + json.dumps(out))
'''


def _run_alias_probe(paths=(ROOT, MEMBER_SRC), **env_extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANKUSDRIVE_INSTALL_KIND", ws.ENV)}
    env.update(env_extra)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    out = subprocess.run([sys.executable, "-c", _ALIAS_PROBE], capture_output=True,
                         text=True, timeout=120, env=env, cwd=ROOT)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("PROBE ")), None)
    return (json.loads(line[6:]) if line else {}), out.stdout + out.stderr


def test_compat_aliases():
    host = os.path.join(ROOT, "ankusdrive", "analysis")
    real = os.path.join(MEMBER_SRC, "ankusdrive_analysis")
    held = sorted(f for f in os.listdir(host)
                  if f.endswith(".py") and f != "__init__.py")
    _check("ankusdrive/analysis/ holds only fsi_case.py besides the alias",
           held == ["fsi_case.py"], str(held))
    shadowed = [f for f in held if os.path.exists(os.path.join(real, f))]
    _check("no module exists under both names (the host copy would shadow the real one)",
           not shadowed, str(shadowed))
    for real_first in ("", "1"):
        got, log = _run_alias_probe(PROBE_REAL_FIRST=real_first,
                                    ANKUSDRIVE_INSTALL_KIND="pipx")
        order = "real package imported first" if real_first else "alias imported first"
        _check(f"ankusdrive.analysis.X is ankusdrive_analysis.X ({order})",
               got.get("thermal") and got.get("materials") and got.get("fcmat"), log[-1500:])
        _check(f"ankusdrive.sheetmetal is ankusdrive_analysis.sheetmetal ({order})",
               got.get("sheetmetal"), log[-1500:])
    _check("an aliased module keeps its real __spec__",
           got.get("spec") == "ankusdrive_analysis.thermal", str(got.get("spec")))
    _check("fsi_case still loads from ankusdrive/analysis/",
           os.path.abspath(got.get("fsi_case", "")) == os.path.join(host, "fsi_case.py"),
           str(got.get("fsi_case")))
    _check("a name neither package holds is still ModuleNotFoundError",
           got.get("missing") == "ankusdrive.analysis.no_such_module", str(got.get("missing")))
    got_root, log = _run_alias_probe(paths=(ROOT,))
    _check("from a checkout with only the repo root on sys.path, the aliases still work",
           got_root.get("thermal") and got_root.get("sheetmetal"), log[-1500:])
    _check("the fluids hint is rewritten for the host's install kind (pipx)",
           str(got.get("hint", "")).startswith("pipx runpip ankusdrive install 'ankusdrive[fluids]'"),
           str(got.get("hint")))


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
    preset = ws.worker_env_additions({ws.ENV: "/somewhere", ws.HOST_PYTHON_ENV: "/py"})
    _check("explicit settings are left alone", preset == {}, str(preset))
    sys.path.insert(0, MEMBER_SRC)
    try:
        sys.modules.pop("ankusdrive_analysis", None)
        parent = ws.host_analysis_parent()
        _check("the host locates its ankusdrive_analysis without importing it",
               parent == os.path.abspath(MEMBER_SRC)
               and "ankusdrive_analysis" not in sys.modules, str(parent))
        add = ws.worker_env_additions({})
        _check("the host hands that location and its interpreter to the worker",
               add == {ws.ENV: os.path.abspath(MEMBER_SRC), ws.HOST_PYTHON_ENV: sys.executable}, str(add))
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
from ankusdrive.analysis import thermal
print("PROBE " + json.dumps({"file": ankusdrive_analysis.__file__,
                              "version": ankusdrive_analysis.__version__,
                              "alias": thermal is sys.modules["ankusdrive_analysis.thermal"]}))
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
        _check("live: in FreeCAD's Python, ankusdrive.analysis.thermal is the moved module",
               got.get("alias") is True, (out.stdout + out.stderr)[-2000:])


def main():
    print("== workspace layout ==")
    test_layout()
    test_one_way_dependency()
    test_root_wheel_excludes_member()
    test_root_pins_member()
    print("== the old import paths are aliases ==")
    test_compat_aliases()
    print("== worker finds the analysis package ==")
    test_search_paths()
    test_host_side()
    test_worker_and_client_wiring()
    test_live_freecad()
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
