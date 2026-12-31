"""Claude Code and Codex plugin contract — plugins/ankusdrive/ and its marketplaces.

One folder is both plugins: Claude reads ``.claude-plugin/plugin.json`` + ``.mcp.json``,
Codex reads ``plugin.json`` + ``mcp.json``, and both read ``skills/`` and run
``server.py`` in the environment ``uv.lock`` pins. Users install it straight from
``main``, so a disagreement between these files reaches them with the next update:

  * **version** — both manifests, the pyproject, its ``ankusdrive==`` pin and the lock
    name one release. It is ``__version__`` or the release before it: uv.lock needs the
    hash of a wheel that is on PyPI only after the release PR merges, so the plugin
    follows a release (scripts/update_plugin.py) and may trail by one, never by two.
  * **lock** — every package comes from PyPI with a wheel, which is what
    ``uv run --no-build`` can install and Claude's plugin directory accepts.
  * **launch** — both hosts run the same command, and server.py's defaults give way to
    the user's own settings.
  * **skills** — the plugin's copy equals ``skills/``, and links work outside a clone.

Pure stdlib, no third-party import, no FreeCAD, milliseconds.

Run:  python3 tests/test_plugin.py
"""
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "ankusdrive"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


up = _load("update_plugin", REPO / "scripts" / "update_plugin.py")


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _pkg_version():
    src = (REPO / "ankusdrive" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'^__version__\s*=\s*"([^"]+)"', src, re.M).group(1)


def _allowed(current, changelog):
    """``current`` and the release before it, by the changelog's headings."""
    releases = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M)
    assert current in releases, f"CHANGELOG.md has no ## [{current}] section"
    i = releases.index(current)
    return releases[i:i + 2]


def _lock_packages():
    text = (PLUGIN / "uv.lock").read_text(encoding="utf-8")
    out = {}
    for block in text.split("[[package]]")[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.M).group(1)
        out.setdefault(name, []).append(block)
    return out


def test_every_copy_names_one_version():
    toml = (PLUGIN / "pyproject.toml").read_text(encoding="utf-8")
    want = re.search(r'^version = "([^"]+)"', toml, re.M).group(1)
    pins = re.findall(r'"ankusdrive\s*([=<>!~]=?)\s*([^"]*)"', toml)
    assert pins == [("==", want)], f"pyproject must pin exactly ankusdrive=={want}, found {pins}"
    for rel in (".claude-plugin/plugin.json", "plugin.json"):
        got = _json(PLUGIN / rel)["version"]
        assert got == want, f"{rel} version {got!r} != pyproject {want!r}"
    lock = _lock_packages()
    for name in ("ankusdrive", "ankusdrive-plugin"):
        assert len(lock[name]) == 1 and f'\nversion = "{want}"' in lock[name][0], \
            f"uv.lock does not hold {name} {want}; run scripts/update_plugin.py {want}"


def test_plugin_is_at_most_one_release_behind():
    ok = _allowed(_pkg_version(), (REPO / "CHANGELOG.md").read_text(encoding="utf-8"))
    got = _json(PLUGIN / "plugin.json")["version"]
    assert got in ok, (f"the plugin installs ankusdrive {got}, but the latest releases are {ok}. "
                       f"Run scripts/update_plugin.py {ok[-1]} and commit the result.")


def test_the_lag_rule_itself():
    log = "## [Unreleased]\n## [0.10.0] — d\n## [0.9.0] — d\n## [0.8.0] — d\n"
    assert _allowed("0.10.0", log) == ["0.10.0", "0.9.0"]
    assert _allowed("0.8.0", log) == ["0.8.0"]
    try:
        _allowed("0.11.0", log)
    except AssertionError:
        return
    raise AssertionError("a version with no changelog section was accepted")


def test_lock_installs_from_pypi_wheels_only():
    for name, blocks in _lock_packages().items():
        for b in blocks:
            if name == "ankusdrive-plugin":
                assert 'source = { virtual = "." }' in b
                continue
            assert 'source = { registry = "https://pypi.org/simple" }' in b, f"{name} is not from PyPI"
            wheels = b.partition("wheels = [")[2]
            urls = re.findall(r'url = "([^"]*)"', wheels)
            assert urls and all(u.startswith("https://files.pythonhosted.org/") for u in urls) \
                and wheels.count('hash = "sha256:') == len(urls), \
                f"{name} has no hashed PyPI wheel, so `uv run --no-build` cannot install it"
    toml = (PLUGIN / "pyproject.toml").read_text(encoding="utf-8")
    assert re.findall(r"^\[.*\]$", toml, re.M) == ["[project]"], \
        "Claude's plugin directory refuses other tables in the plugin's pyproject.toml"


def test_both_hosts_launch_the_same_server():
    claude = _json(PLUGIN / ".mcp.json")["mcpServers"]
    codex = _json(PLUGIN / "mcp.json")["mcpServers"]
    assert list(claude) == list(codex) == ["ankusdrive"]
    c, x = claude["ankusdrive"], codex["ankusdrive"]
    assert c["command"] == x["command"] == "uv"
    assert [a.replace("${CLAUDE_PLUGIN_ROOT}", "${PLUGIN_ROOT}") for a in c["args"]] == x["args"]
    # The order is the one Claude's pre-submission checklist gives for a locked server.
    assert x["args"] == ["run", "--directory", "${PLUGIN_ROOT}", "--project", "${PLUGIN_ROOT}",
                         "--frozen", "--isolated", "--no-dev", "--no-build", "--no-config",
                         "--no-python-downloads", "${PLUGIN_ROOT}/server.py"]
    assert (PLUGIN / "server.py").is_file()
    assert x["type"] == "stdio" and x["cwd"] == "${PLUGIN_ROOT}"


def test_manifests_and_marketplaces_agree():
    claude, codex = _json(PLUGIN / ".claude-plugin/plugin.json"), _json(PLUGIN / "plugin.json")
    for key in ("name", "description", "author", "homepage", "repository", "license", "keywords"):
        assert claude[key] == codex[key], f"the two manifests disagree on {key}"
    ui = codex["extensions"]["com.openai"]["interface"]
    for ref in (claude["icon"], ui["composerIcon"], ui["logo"]):
        assert (PLUGIN / ref).is_file(), f"{ref} does not exist in the plugin"
    markets = {".claude-plugin/marketplace.json": lambda e: e["source"],
               ".agents/plugins/marketplace.json": lambda e: e["source"]["path"]}
    for rel, source in markets.items():
        m = _json(REPO / rel)
        assert m["name"] == "ankusdrive", rel
        (entry,) = m["plugins"]
        assert entry["name"] == codex["name"], rel
        assert (REPO / source(entry)).resolve() == PLUGIN, f"{rel} does not point at the plugin"


def _run_server(env, configured, kinds=None):
    """Run server.py's main() against stand-ins; return the environment run() saw,
    with its working directory under "cwd". ``kinds`` stands in for the installed release's."""
    real = _load("_real_toolsets", REPO / "ankusdrive" / "toolsets.py")
    seen = {}
    pkg = types.ModuleType("ankusdrive")
    pkg.toolsets = types.SimpleNamespace(ENV=real.ENV, BUNDLE_DEFAULT=real.BUNDLE_DEFAULT)
    real_kinds = _load("_real_install_kind", REPO / "ankusdrive" / "install_kind.py").KINDS
    pkg.install_kind = types.SimpleNamespace(KINDS=kinds or real_kinds)
    pkg.config = types.SimpleNamespace(get=lambda k: os.environ.get(k) or configured)
    server = types.ModuleType("ankusdrive.mcp_server")
    server.run = lambda: seen.update(os.environ, cwd=os.getcwd())
    fakes = {"ankusdrive": pkg, "ankusdrive.mcp_server": server}
    saved_env, saved_cwd = dict(os.environ), os.getcwd()
    saved_mods = {k: sys.modules.get(k) for k in fakes}
    try:
        for k in ("ANKUSDRIVE_TOOLSETS", "ANKUSDRIVE_INSTALL_KIND", "CLAUDE_PROJECT_DIR"):
            os.environ.pop(k, None)
        os.environ.update(env)
        sys.modules.update(fakes)
        _load("_plugin_server", PLUGIN / "server.py").main()
    finally:
        os.chdir(saved_cwd)
        os.environ.clear()
        os.environ.update(saved_env)
        for k, v in saved_mods.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return seen


def test_server_defaults_give_way_to_the_user():
    seen = _run_server({}, None)
    assert seen["ANKUSDRIVE_TOOLSETS"] == "core,drawings,fem"
    assert seen["ANKUSDRIVE_INSTALL_KIND"] == "plugin"
    old = _run_server({}, None, kinds=("mcpb", "uvx", "uv_tool", "pipx", "venv"))   # 0.8.0
    assert old["ANKUSDRIVE_INSTALL_KIND"] == "uvx"
    assert _run_server({"ANKUSDRIVE_TOOLSETS": "all"}, None)["ANKUSDRIVE_TOOLSETS"] == "all"
    # From config.toml: left out of the environment, so ankusdrive reads it from the file.
    assert "ANKUSDRIVE_TOOLSETS" not in _run_server({}, "core,assembly")


def test_relative_paths_resolve_in_the_users_project():
    with tempfile.TemporaryDirectory() as d:
        assert os.path.samefile(_run_server({"CLAUDE_PROJECT_DIR": d}, None)["cwd"], d)
    # Codex sets no such variable, and a folder that is gone must not stop the server.
    for env in ({}, {"CLAUDE_PROJECT_DIR": d}):
        assert _run_server(env, None)["cwd"] == os.getcwd()


def test_skills_are_the_repo_skills():
    src = {rel: (REPO / "skills" / rel).read_text(encoding="utf-8") for rel in up.skill_files(REPO)}
    root = PLUGIN / "skills"
    got = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
           for p in root.rglob("*") if p.is_file()}
    assert src and got == src, \
        "plugins/ankusdrive/skills differs from skills/; run scripts/update_plugin.py"
    for rel, text in src.items():
        for link in re.findall(r"\]\(([^)]+)\)", text):
            assert link.startswith("https://"), \
                f"skills/{rel} links to {link}, which a plugin user does not have"


def test_update_plugin_bumps_every_copy_or_refuses():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for rel in (f"{up.PLUGIN}/pyproject.toml", *up.MANIFESTS):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, root / rel)
        old = _json(root / up.MANIFESTS[0])["version"]
        edits = dict(up.version_edits(root, "99.0.0"))
        assert len(edits) == 3
        for path, text in edits.items():
            assert "99.0.0" in text and f'"{old}"' not in text and f"=={old}" not in text, path
        broken = root / up.MANIFESTS[1]
        broken.write_text(broken.read_text(encoding="utf-8").replace(old, "1.2.3"), encoding="utf-8")
        for bad in ("99.0.0", "1.2"):
            try:
                up.version_edits(root, bad)
            except up.PluginError:
                continue
            raise AssertionError(f"version_edits accepted {bad} on a tree it should refuse")


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    t0 = time.time()
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception:
            failed += 1
            print(f"FAIL {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed in {time.time() - t0:.2f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
