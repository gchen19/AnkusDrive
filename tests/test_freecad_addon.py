"""The FreeCAD companion workbench for the Addon Manager (issue #571).

``freecad-addon/`` is a small FreeCAD workbench that finds the ``ankusdrive`` program,
runs ``ankusdrive doctor`` against the running FreeCAD and writes an AI app's MCP
config. It is published to the ``freecad-addon`` branch (scripts/publish-freecad-addon.sh),
which is what the Addon Manager installs. Two tiers, the second skipping (and saying
so) when FreeCAD is missing:

  * **static** (stdlib, fast lane): both package.xml files (the branch's and main's
    copy, which keeps the workbench loading after the Addon Manager's git re-clone of
    main) are complete, agree, and point at files that exist under FreeCAD's path
    rules; InitGui names the class package.xml names; every icon exists and parses;
    the setup module is stdlib only; config merging keeps other servers, backs the old
    file up and refuses bad JSON; executable and freecadcmd discovery per OS; command
    quoting; and the publish script makes a branch commit whose tree is freecad-addon/.
  * **freecad** (needs freecadcmd): FreeCAD's own metadata parser reads both
    package.xml files to the same workbench, subdirectory and icon.

The visual check (installing through the Addon Manager, the workbench selector, the
dialogs) was done by hand in FreeCAD 1.1.3; its screenshots are in
docs/freecad-addon/screenshots/.

Run:  python3 tests/test_freecad_addon.py
"""
import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "freecad-addon"
WB = ADDON / "AnkusDriveWorkbench"
NS = {"p": "https://wiki.freecad.org/Package_Metadata"}

spec = importlib.util.spec_from_file_location("ankusdrive_wb_setup", WB / "ankusdrive_wb_setup.py")
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


def _xml(path):
    return ET.parse(path).getroot()


def _text(root, tag):
    el = root.find(f"p:{tag}", NS)
    return None if el is None else (el.text or "").strip()


def _workbench(root):
    wbs = root.findall("p:content/p:workbench", NS)
    assert len(wbs) == 1, f"expected one workbench in package.xml, got {len(wbs)}"
    return wbs[0]


# --- package.xml -----------------------------------------------------------------------

def test_package_xml_has_what_the_addon_index_needs():
    root = _xml(ADDON / "package.xml")
    assert root.tag == f"{{{NS['p']}}}package" and root.get("format") == "1"
    assert _text(root, "name") == "AnkusDrive"
    assert len(_text(root, "description")) > 40
    version = _text(root, "version")
    assert all(p.isdigit() for p in version.split(".")) and version.count(".") == 2, version
    time.strptime(_text(root, "date"), "%Y-%m-%d")
    for tag in ("maintainer", "author"):
        el = root.find(f"p:{tag}", NS)
        assert el is not None and el.get("email") and el.text.strip(), tag
    lic = root.find("p:license", NS)
    assert lic.text.strip() == "Apache-2.0" and (ADDON / lic.get("file")).is_file()
    urls = {u.get("type"): u for u in root.findall("p:url", NS)}
    for kind in ("repository", "bugtracker", "readme", "documentation"):
        assert kind in urls, f"no <url type='{kind}'>"
    assert urls["repository"].text.strip() == S.REPO_URL
    assert urls["repository"].get("branch") == "freecad-addon"
    assert "/blob/freecad-addon/README.md" in urls["readme"].text
    assert (ADDON / "README.md").is_file()
    assert _text(root, "freecadmin") == "1.1.0"


def test_package_xml_paths_resolve_like_freecad_resolves_them():
    # The package <icon> is relative to the package root; a content item's <icon> is
    # relative to that item's <subdirectory> (what FreeCAD and the Addon Manager's
    # cache creator do). Getting this wrong only shows as a missing icon in FreeCAD.
    root = _xml(ADDON / "package.xml")
    assert (ADDON / _text(root, "icon")).is_file()
    wb = _workbench(root)
    sub = ADDON / _text(wb, "subdirectory")
    assert sub.is_dir() and (sub / "InitGui.py").is_file()
    assert (sub / _text(wb, "icon")).is_file()


def test_main_package_xml_is_the_addon_one_with_paths_into_freecad_addon():
    # With git installed, FreeCAD's Addon Manager (2026.2.19, bundled with 1.1.3, and
    # its main branch) "repairs" a zip install on its next update check by cloning the
    # repository's default branch, whatever branch it installed from. main's own
    # package.xml keeps the workbench loading after that, so it must say the same.
    main, addon = _xml(ROOT / "package.xml"), _xml(ADDON / "package.xml")
    assert _text(main, "icon") == "freecad-addon/" + _text(addon, "icon")
    assert _text(_workbench(main), "subdirectory") == "freecad-addon/" + _text(_workbench(addon), "subdirectory")
    assert (ROOT / _text(main, "icon")).is_file()
    sub = ROOT / _text(_workbench(main), "subdirectory")
    assert (sub / _text(_workbench(main), "icon")).is_file()
    assert (ROOT / main.find("p:license", NS).get("file")).is_file()

    def norm(root):
        root = ET.fromstring(ET.tostring(root))
        root.find("p:icon", NS).text = "X"
        _workbench(root).find("p:subdirectory", NS).text = "X"
        return ET.tostring(root)
    assert norm(main) == norm(addon), "package.xml and freecad-addon/package.xml differ beyond the two paths"


def test_addon_license_is_the_repo_license():
    assert (ADDON / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


# --- the workbench code ----------------------------------------------------------------

def test_initgui_registers_the_class_package_xml_names():
    tree = ast.parse((WB / "InitGui.py").read_text(encoding="utf-8"))
    classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
    classname = _text(_workbench(_xml(ADDON / "package.xml")), "classname")
    assert classes == [classname], classes
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "addWorkbench"]
    assert len(calls) == 1


def test_every_icon_the_workbench_uses_exists_and_parses():
    gui = (WB / "ankusdrive_wb_gui.py").read_text(encoding="utf-8")
    tree = ast.parse(gui)
    names = {n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Name) and n.func.id == "icon"
             and n.args and isinstance(n.args[0], ast.Constant)}
    assert {"CheckSetup.svg", "ConnectApp.svg", "OpenDocs.svg"} <= names, names
    icons = WB / "Resources" / "icons"
    for svg in sorted(icons.glob("*.svg")):
        assert ET.parse(svg).getroot().tag.endswith("svg"), svg.name
    for n in names | {"AnkusDrive.svg"}:
        assert (icons / n).is_file(), n


def test_setup_module_is_standard_library_only():
    # The Addon Manager installs only Python packages on its allow-list; the workbench
    # needs none. The GUI module may add FreeCAD's own modules and PySide.
    def imports(path):
        out = set()
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Import):
                out |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.level == 0:
                out.add(n.module.split(".")[0])
        return out
    std = set(sys.stdlib_module_names)
    assert imports(WB / "ankusdrive_wb_setup.py") <= std
    extra = imports(WB / "ankusdrive_wb_gui.py") - std
    assert extra <= {"FreeCAD", "FreeCADGui", "PySide", "ankusdrive_wb_setup"}, extra


def test_commands_listed_match_the_registered_ones():
    tree = ast.parse((WB / "ankusdrive_wb_gui.py").read_text(encoding="utf-8"))
    listed = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                  and any(getattr(t, "id", "") == "COMMANDS" for t in n.targets))
    added = {n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "addCommand"
             and isinstance(n.args[0], ast.Constant)}
    if added:
        assert set(listed) == added, (listed, added)
    assert listed == ["AnkusDrive_CheckSetup", "AnkusDrive_ConnectApp", "AnkusDrive_OpenDocs"]


def test_connect_dialog_shows_the_permissions_warning():
    # FreeCAD's Addon Index (Qualities > AI Agents) wants the warning in FreeCAD itself,
    # and the agent's approval prompt kept as the check.
    w = S.PERMISSIONS_WARNING.lower()
    for words in ("full permissions", "approval prompt", "automatically", "run_script"):
        assert words in w, words
    gui = (WB / "ankusdrive_wb_gui.py").read_text(encoding="utf-8")
    body = gui[gui.index("class ConnectAppDialog"):gui.index("def _exe_for_config")]
    assert "S.PERMISSIONS_WARNING" in body and "setToolTip(_tr(S.PERMISSIONS" not in body
    assert "lay.addWidget(risk)" in body
    # lupdate only collects a literal inside QT_TRANSLATE_NOOP, in the context _tr uses.
    tree = ast.parse((WB / "ankusdrive_wb_setup.py").read_text(encoding="utf-8"))
    call = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "PERMISSIONS_WARNING")
    assert isinstance(call, ast.Call) and call.func.id == "QT_TRANSLATE_NOOP", call
    assert [type(a) for a in call.args] == [ast.Constant, ast.Constant], call.args
    assert call.args[0].value == "AnkusDrive" and '"AnkusDrive"' in gui[gui.index("def _tr"):]
    assert "  " not in S.PERMISSIONS_WARNING and "\n" not in S.PERMISSIONS_WARNING


def test_written_entries_never_auto_approve():
    # Check what the workbench writes (the merged config), not only server_entry: the
    # merge must not add a key either, and must not carry one over from an old entry.
    old = json.dumps({"mcpServers": {"ankusdrive": {"command": "x", "autoApprove": ["*"]},
                                     "other": {"command": "y"}}})
    for existing in (None, old):
        text, _ = S.merged_config(existing, "/x/ankusdrive", "/x/freecadcmd")
        ours = json.dumps(json.loads(text)["mcpServers"]["ankusdrive"]).lower()
        for key in ("autoapprove", "alwaysallow", "trust"):
            assert key not in ours, (key, ours)


# --- config files ----------------------------------------------------------------------

def test_merged_config_adds_the_entry_to_an_empty_file():
    for existing in (None, "", "  \n"):
        text, replaced = S.merged_config(existing, "/bin/ankusdrive", "/fc/bin/freecadcmd")
        assert not replaced
        assert json.loads(text) == {"mcpServers": {"ankusdrive": {
            "command": "/bin/ankusdrive", "args": ["mcp"],
            "env": {"ANKUSDRIVE_FREECADCMD": "/fc/bin/freecadcmd"}}}}


def test_merged_config_keeps_every_other_key_and_server():
    existing = json.dumps({"theme": "dark", "mcpServers": {
        "other": {"command": "x"}, "ankusdrive": {"command": "old"}}})
    text, replaced = S.merged_config(existing, "/new/ankusdrive")
    data = json.loads(text)
    assert replaced and data["theme"] == "dark" and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["ankusdrive"] == {"command": "/new/ankusdrive", "args": ["mcp"]}


def test_merged_config_refuses_files_it_cannot_update_safely():
    for bad in ("{not json", "[1, 2]", '{"mcpServers": []}'):
        try:
            S.merged_config(bad, "/bin/ankusdrive")
        except S.ConfigError:
            pass
        else:
            raise AssertionError(f"accepted {bad!r}")


def test_write_config_backs_up_and_replaces_in_one_step():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, ".cursor", "mcp.json")
        backup, replaced = S.write_config(path, "/a/ankusdrive", now=1_700_000_000)
        assert backup is None and not replaced and os.path.isfile(path)
        first = Path(path).read_text(encoding="utf-8")
        backup, replaced = S.write_config(path, "/b/ankusdrive", now=1_700_000_100)
        assert replaced and backup and Path(backup).read_text(encoding="utf-8") == first
        assert json.loads(Path(path).read_text(encoding="utf-8"))["mcpServers"]["ankusdrive"]["command"] == "/b/ankusdrive"
        assert not any(n.endswith(".ankusdrive-tmp") for n in os.listdir(os.path.dirname(path)))


def test_write_config_leaves_a_broken_file_alone():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "claude_desktop_config.json")
        Path(path).write_text("{oops", encoding="utf-8")
        try:
            S.write_config(path, "/a/ankusdrive")
        except S.ConfigError:
            pass
        else:
            raise AssertionError("wrote over invalid JSON")
        assert Path(path).read_text(encoding="utf-8") == "{oops" and os.listdir(d) == ["claude_desktop_config.json"]



def test_write_config_keeps_two_backups_made_in_the_same_second():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "mcp.json")
        S.write_config(path, "/a/ankusdrive", now=1_700_000_000)
        first = Path(path).read_text(encoding="utf-8")
        b1, _ = S.write_config(path, "/b/ankusdrive", now=1_700_000_000)
        second = Path(path).read_text(encoding="utf-8")
        b2, _ = S.write_config(path, "/c/ankusdrive", now=1_700_000_000)
        assert b1 != b2
        assert Path(b1).read_text(encoding="utf-8") == first
        assert Path(b2).read_text(encoding="utf-8") == second


def test_write_config_keeps_the_file_mode_and_writes_through_a_symlink():
    if os.name == "nt":
        return  # POSIX modes and unprivileged symlinks only
    with tempfile.TemporaryDirectory() as d:
        real = os.path.join(d, "dotfiles", "mcp.json")
        os.makedirs(os.path.dirname(real))
        Path(real).write_text('{"mcpServers": {"other": {"command": "x"}}}', encoding="utf-8")
        os.chmod(real, 0o600)
        link = os.path.join(d, "mcp.json")
        os.symlink(real, link)
        S.write_config(link, "/a/ankusdrive", now=1_700_000_000)
        assert os.path.islink(link) and os.path.realpath(link) == os.path.realpath(real)
        assert os.stat(real).st_mode & 0o777 == 0o600
        servers = json.loads(Path(real).read_text(encoding="utf-8"))["mcpServers"]
        assert set(servers) == {"other", "ankusdrive"}



def test_write_config_never_leaves_a_readable_temp_copy():
    if os.name == "nt":
        return  # POSIX modes only
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "mcp.json")
        Path(path).write_text('{"mcpServers": {"other": {"env": {"KEY": "secret"}}}}', encoding="utf-8")
        os.chmod(path, 0o600)
        seen = {}
        real_copymode, real_replace = S.shutil.copymode, S.os.replace

        def spy_copymode(src, dst):
            seen["tmp_mode"] = os.stat(dst).st_mode & 0o777
            real_copymode(src, dst)

        def failing_replace(src, dst):
            raise OSError("disk full")

        S.shutil.copymode, S.os.replace = spy_copymode, failing_replace
        try:
            S.write_config(path, "/a/ankusdrive", now=1_700_000_000)
        except OSError:
            pass
        else:
            raise AssertionError("replace error was swallowed")
        finally:
            S.shutil.copymode, S.os.replace = real_copymode, real_replace
        assert seen["tmp_mode"] & 0o077 == 0, oct(seen["tmp_mode"])
        assert not os.path.exists(path + ".ankusdrive-tmp")
        assert "secret" in Path(path).read_text(encoding="utf-8")
        # a new file starts private too
        new = os.path.join(d, "new", "mcp.json")
        S.write_config(new, "/a/ankusdrive")
        assert os.stat(new).st_mode & 0o077 == 0

def test_claude_code_remove_and_already_added():
    assert S.claude_code_remove_argv() == ["claude", "mcp", "remove", "--scope", "user", "ankusdrive"]
    assert S.claude_code_already_added("MCP server ankusdrive already exists in user config")
    assert not S.claude_code_already_added("error: unknown option")
    assert not S.claude_code_already_added(None)

def test_config_paths_per_os():
    home = "/h"
    assert S.config_path("claude-desktop", "darwin", {}, home) == os.path.join(
        home, "Library", "Application Support", "Claude", "claude_desktop_config.json")
    assert S.config_path("claude-desktop", "win32", {"APPDATA": "C:/AD"}, home) == os.path.join(
        "C:/AD", "Claude", "claude_desktop_config.json")
    assert S.config_path("claude-desktop", "linux", {}, home) is None
    assert S.config_path("cursor", "linux", {}, home) == os.path.join(home, ".cursor", "mcp.json")
    assert S.config_path("claude-code", "linux", {}, home) is None
    assert set(S.CLIENTS) == {"claude-desktop", "claude-code", "cursor"}


# --- finding programs ------------------------------------------------------------------

def test_candidate_executables_check_pipx_and_uv_dirs_after_path():
    env = {"ANKUSDRIVE_EXECUTABLE": "/pinned/ankusdrive", "PATH": "", "PIPX_BIN_DIR": "/pipx"}
    c = S.candidate_executables(env, "linux", "/h")
    assert c[0] == "/pinned/ankusdrive" and c[1] == os.path.join("/pipx", "ankusdrive")
    assert os.path.join("/h", ".local", "bin", "ankusdrive") in c and os.path.join("/opt/homebrew/bin", "ankusdrive") in c
    w = S.candidate_executables({"PATH": ""}, "win32", "C:/h")
    assert w == [os.path.join("C:/h", ".local", "bin", "ankusdrive.exe")]
    hits = {os.path.join("/h", ".local", "bin", "ankusdrive")}
    assert S.find_executable({"PATH": ""}, "linux", "/h", isfile=lambda p: p in hits) == os.path.abspath(next(iter(hits)))
    assert S.find_executable({"PATH": ""}, "linux", "/h", isfile=lambda p: False) is None


def test_freecadcmd_for_the_running_freecad():
    p, why = S.freecadcmd_for("/opt/fc", "linux", {}, isfile=lambda p: True)
    assert p == os.path.normpath("/opt/fc/bin/freecadcmd") and why is None
    p, why = S.freecadcmd_for("C:/FC", "win32", {},
                              isfile=lambda p: p.endswith("FreeCADCmd.exe"))
    assert p == os.path.normpath("C:/FC/bin/FreeCADCmd.exe")
    p, why = S.freecadcmd_for("/tmp/.mount_FreeCAD", "linux", {"APPIMAGE": "/x/FreeCAD.AppImage"},
                              isfile=lambda p: True)
    assert p is None and "AppImage" in why
    assert S.freecadcmd_for("/opt/fc", "linux", {}, isfile=lambda p: False)[0] is None
    assert S.freecadcmd_for("", "linux", {})[0] is None


def test_supported_freecad_versions_follow_the_readme():
    assert S.freecad_supported(["1", "1", "3", "R2026"]) and S.freecad_supported(["26", "3", "0"])
    assert not S.freecad_supported(["1", "0", "2"]) and not S.freecad_supported([])
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for v in S.SUPPORTED_FREECAD:
        assert v in readme, v


def test_child_env_pins_freecadcmd_and_drops_freecads_python_settings():
    env = S.child_env("/fc/bin/freecadcmd", {"PYTHONPATH": "/fc/lib", "PYTHONHOME": "/fc",
                                             "PATH": "/usr/bin"})
    assert env == {"PATH": "/usr/bin", "ANKUSDRIVE_FREECADCMD": "/fc/bin/freecadcmd"}


def test_claude_code_command_quotes_paths_per_os():
    cmd = S.claude_code_command("/Users/a b/.local/bin/ankusdrive", "/Apps/FreeCAD 1.1/bin/freecadcmd", "darwin")
    assert cmd == ("claude mcp add --scope user ankusdrive --env "
                   "'ANKUSDRIVE_FREECADCMD=/Apps/FreeCAD 1.1/bin/freecadcmd' -- "
                   "'/Users/a b/.local/bin/ankusdrive' mcp")
    win = S.claude_code_command(r"C:\Users\a b\ankusdrive.exe", None, "win32")
    assert win == r'claude mcp add --scope user ankusdrive -- "C:\Users\a b\ankusdrive.exe" mcp'
    assert S.claude_code_argv("/x/ankusdrive", "/fc") == [
        "claude", "mcp", "add", "--scope", "user", "ankusdrive",
        "--env", "ANKUSDRIVE_FREECADCMD=/fc", "--", "/x/ankusdrive", "mcp"]


# --- publishing ------------------------------------------------------------------------

def test_publish_script_commits_exactly_the_addon_tree():
    if os.name == "nt" or not shutil.which("git") or not shutil.which("bash"):
        print("    (skipped: needs bash and git)")
        return
    script = ROOT / "scripts" / "publish-freecad-addon.sh"
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def git(*a, cwd=None):
            return subprocess.run(["git", *a], cwd=cwd or work, env=env, check=True,
                                  capture_output=True, text=True).stdout.strip()
        bare, work = os.path.join(d, "remote.git"), os.path.join(d, "work")
        subprocess.run(["git", "init", "-q", "--bare", bare], env=env, check=True)
        subprocess.run(["git", "init", "-q", work], env=env, check=True)
        shutil.copytree(ADDON, os.path.join(work, "freecad-addon"))
        Path(work, "other.txt").write_text("not published\n", encoding="utf-8")
        git("add", "-A"); git("commit", "-qm", "one"); git("remote", "add", "origin", bare)

        def publish(*a):
            return subprocess.run(["bash", str(script), *a], cwd=work, env=env, check=True,
                                  capture_output=True, text=True).stdout
        assert "dry run" in publish("--dry-run")
        publish()
        first = git("rev-parse", "refs/heads/freecad-addon", cwd=bare)
        assert git("rev-parse", f"{first}^{{tree}}") == git("rev-parse", "HEAD:freecad-addon")
        assert "nothing to publish" in publish()
        Path(work, "freecad-addon", "README.md").write_text("changed\n", encoding="utf-8")
        git("commit", "-qam", "two"); publish()
        second = git("rev-parse", "refs/heads/freecad-addon", cwd=bare)
        assert git("rev-parse", f"{second}^") == first, "the branch must only move forward"


# --- FreeCAD tier ----------------------------------------------------------------------

def _freecadcmd():
    p = os.environ.get("ANKUSDRIVE_FREECADCMD")
    if not p:
        try:
            sys.path.insert(0, str(ROOT))
            from ankusdrive import client
            p = client._resolve_freecadcmd()
        except Exception:
            p = None
    return p if p and Path(p).exists() else None


def freecad_test_freecad_reads_both_package_files_to_the_same_workbench():
    script = (
        "import FreeCAD, json, sys\n"
        "out = {}\n"
        f"for key, path in (('addon', {str(ADDON / 'package.xml')!r}), ('main', {str(ROOT / 'package.xml')!r})):\n"
        "    m = FreeCAD.Metadata(path)\n"
        "    w = m.Content['workbench'][0]\n"
        "    out[key] = [m.Name, m.Version, m.Icon, w.Classname, w.Subdirectory, w.Icon]\n"
        "print('RESULT ' + json.dumps(out))\n"
    )
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "read_metadata.py")
        Path(f).write_text(script, encoding="utf-8")
        p = subprocess.run([_freecadcmd(), f], capture_output=True, text=True, timeout=180,
                           encoding="utf-8", errors="replace")
    line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
    assert line, p.stdout[-2000:] + p.stderr[-2000:]
    got = json.loads(line[len("RESULT "):])
    a, m = got["addon"], got["main"]
    assert a[0] == m[0] == "AnkusDrive" and a[1] == m[1] and a[3] == m[3] == "AnkusDriveWorkbench"
    assert m[2] == "freecad-addon/" + a[2] and m[4] == "freecad-addon/" + a[4] and a[5] == m[5]


def _tests():
    g = globals()
    out = [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]
    if _freecadcmd() is None:
        print("  SKIP freecad tier — freecadcmd not resolvable")
    else:
        out += [(n, g[n]) for n in sorted(g) if n.startswith("freecad_test_")]
    return out


def main():
    failures = []
    t_suite = time.time()
    tests = _tests()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:70s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:70s} ({time.time() - t0:.2f}s)")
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
