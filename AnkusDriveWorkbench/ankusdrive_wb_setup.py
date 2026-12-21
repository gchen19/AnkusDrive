"""The AnkusDrive workbench's logic, kept free of FreeCAD and Qt so it can be tested
with plain Python (tests/test_freecad_addon.py in the AnkusDrive repository).

The workbench does not run the MCP server. AnkusDrive is a separate program
(``pipx install ankusdrive``) that starts ``freecadcmd`` in the background; this
workbench only helps a FreeCAD user find it, check it, and connect an AI app to it.
Everything here uses the standard library only, so the Addon Manager has no Python
dependency to install.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
import time

INSTALL_COMMAND = "pipx install ankusdrive"
UPGRADE_COMMAND = "pipx upgrade ankusdrive"
DOCS_URL = "https://www.ankusdrive.com"
REPO_URL = "https://github.com/gchen19/AnkusDrive"
SERVER_NAME = "ankusdrive"
FREECADCMD_ENV = "ANKUSDRIVE_FREECADCMD"
SUPPORTED_FREECAD = ("1.1", "26.3")

# Shown in the Connect dialog, in the dialog itself rather than a tooltip or the docs
# (FreeCAD Addon Index, Qualities > AI Agents: a bridge warns inside FreeCAD that
# connected agents act with the user's full permissions, and keeps the agent's own
# approval prompt as the check).
def QT_TRANSLATE_NOOP(context, text):
    """Marks ``text`` for Qt's string extraction (lupdate) without needing Qt here; the
    GUI translates it at run time with ``_tr``, in the same "AnkusDrive" context."""
    return text


# One string literal, so lupdate collects it whole.
PERMISSIONS_WARNING = QT_TRANSLATE_NOOP("AnkusDrive", "Before you connect: the AI app \
will use AnkusDrive with your full permissions. Its tools open, change and save FreeCAD \
documents and write files (exports, drawings, reports) at paths the AI chooses, and, if \
you turn on run_script, run Python code the AI writes. The AI app's approval prompt is \
your check: read each tool call before you allow it, and don't set the app to approve \
AnkusDrive's tools automatically. Documents and files the AI reads can contain \
instructions planted by someone else.")

# AI apps the workbench can connect. "file" apps keep their MCP servers in a JSON file
# the workbench can update; "command" apps register servers with a command of their own.
CLIENTS = {
    "claude-desktop": {"label": "Claude Desktop", "kind": "file"},
    "claude-code": {"label": "Claude Code", "kind": "command"},
    "cursor": {"label": "Cursor", "kind": "file"},
}


def _is_windows(platform=None):
    return (platform or sys.platform).startswith("win")


def _exe_name(name, platform=None):
    return name + ".exe" if _is_windows(platform) else name


# --- finding the ankusdrive program ---------------------------------------------------

def candidate_executables(env=None, platform=None, home=None):
    """Where ``ankusdrive`` may be, best first. FreeCAD started from a desktop icon
    often has a shorter PATH than a terminal, so pipx's and uv's default bin
    directories are checked as well as PATH."""
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    exe = _exe_name(SERVER_NAME, platform)
    out = []
    if env.get("ANKUSDRIVE_EXECUTABLE"):
        out.append(env["ANKUSDRIVE_EXECUTABLE"])
    found = shutil.which(SERVER_NAME, path=env.get("PATH"))
    if found:
        out.append(found)
    dirs = []
    if env.get("PIPX_BIN_DIR"):
        dirs.append(env["PIPX_BIN_DIR"])
    if env.get("UV_TOOL_BIN_DIR"):
        dirs.append(env["UV_TOOL_BIN_DIR"])
    dirs.append(os.path.join(home, ".local", "bin"))      # pipx and uv default, every OS
    if not _is_windows(platform):
        dirs += ["/opt/homebrew/bin", "/usr/local/bin"]
    for d in dirs:
        out.append(os.path.join(d, exe))
    seen, unique = set(), []
    for p in out:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def find_executable(env=None, platform=None, home=None, isfile=os.path.isfile):
    for p in candidate_executables(env, platform, home):
        if isfile(p):
            return os.path.abspath(p)
    return None


# --- the FreeCAD this workbench runs in -----------------------------------------------

def freecadcmd_for(home_path, platform=None, env=None, isfile=os.path.isfile):
    """The ``freecadcmd`` that belongs to the running FreeCAD, or (None, reason).

    An AppImage runs from a temporary mount that changes on every start, so its path
    would break the AI app's config the next day; AnkusDrive's own discovery (or an
    extracted install, see the README) is the right answer there."""
    env = os.environ if env is None else env
    if env.get("APPIMAGE"):
        return None, ("this FreeCAD is an AppImage, whose files move on every start; "
                      "leave the FreeCAD path out and let `ankusdrive doctor` find one, "
                      "or extract the AppImage (scripts/install-freecad-appimage.sh)")
    if not home_path:
        return None, "FreeCAD did not report its install folder"
    cand = os.path.join(home_path, "bin", _exe_name("freecadcmd", platform))
    if isfile(cand):
        return os.path.normpath(cand), None
    if _is_windows(platform):
        alt = os.path.join(home_path, "bin", "FreeCADCmd.exe")
        if isfile(alt):
            return os.path.normpath(alt), None
    return None, f"no freecadcmd next to this FreeCAD (looked for {cand})"


def freecad_supported(version_parts):
    """``FreeCAD.Version()`` gives ['1', '1', '3', ...]; True for the releases
    AnkusDrive supports (README, Supported FreeCAD versions)."""
    try:
        major_minor = f"{int(version_parts[0])}.{int(version_parts[1])}"
    except (IndexError, ValueError, TypeError):
        return False
    return major_minor in SUPPORTED_FREECAD


# --- running ankusdrive ---------------------------------------------------------------

def child_env(freecadcmd=None, base=None):
    """The environment ``ankusdrive`` runs with: this FreeCAD's freecadcmd pinned, and
    none of FreeCAD's own Python settings, which would leak into a pipx-installed
    program and load the wrong modules."""
    env = dict(os.environ if base is None else base)
    if freecadcmd:
        env[FREECADCMD_ENV] = freecadcmd
    for k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(k, None)
    return env


def run_command(argv, timeout=60, runner=subprocess.run):
    """Run another program (``claude mcp add ...``), returning (exit code, output)."""
    kwargs = {}
    if _is_windows():
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    exe = shutil.which(argv[0]) or argv[0]
    try:
        p = runner([exe, *argv[1:]], capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=timeout, env=child_env(), **kwargs)
    except subprocess.TimeoutExpired:
        return None, f"`{argv[0]}` did not finish in {timeout} s"
    except OSError as e:
        return None, f"could not start {argv[0]}: {e}"
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


# --- AI app configuration -------------------------------------------------------------

def server_entry(exe, freecadcmd=None):
    """The MCP server entry every stdio client understands."""
    entry = {"command": exe, "args": ["mcp"]}
    if freecadcmd:
        entry["env"] = {FREECADCMD_ENV: freecadcmd}
    return entry


def config_path(client, platform=None, env=None, home=None):
    """The JSON file a "file" client reads its MCP servers from, or None where that
    app has no file on this OS (Claude Desktop has no Linux release)."""
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    platform = platform or sys.platform
    if client == "claude-desktop":
        if platform == "darwin":
            return os.path.join(home, "Library", "Application Support", "Claude",
                                "claude_desktop_config.json")
        if _is_windows(platform):
            appdata = env.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
            return os.path.join(appdata, "Claude", "claude_desktop_config.json")
        return None
    if client == "cursor":
        return os.path.join(home, ".cursor", "mcp.json")
    return None


def snippet(exe, freecadcmd=None):
    """The JSON a person pastes into an app's config by hand."""
    return json.dumps({"mcpServers": {SERVER_NAME: server_entry(exe, freecadcmd)}}, indent=2)


def _quote(arg, platform=None):
    if _is_windows(platform):
        return f'"{arg}"' if (" " in arg or not arg) else arg
    return shlex.quote(arg)


def claude_code_command(exe, freecadcmd=None, platform=None):
    """``claude mcp add`` for every project of this user (scope user)."""
    parts = ["claude", "mcp", "add", "--scope", "user", SERVER_NAME]
    if freecadcmd:
        parts += ["--env", f"{FREECADCMD_ENV}={freecadcmd}"]
    parts += ["--", exe, "mcp"]
    return " ".join(_quote(p, platform) for p in parts)


def claude_code_remove_argv():
    """Removes an earlier AnkusDrive entry; ``claude mcp add`` refuses to replace one."""
    return ["claude", "mcp", "remove", "--scope", "user", SERVER_NAME]


def claude_code_already_added(output):
    """True when ``claude mcp add`` failed only because the entry is already there."""
    return "already exists" in (output or "").lower()


def claude_code_argv(exe, freecadcmd=None):
    argv = ["claude", "mcp", "add", "--scope", "user", SERVER_NAME]
    if freecadcmd:
        argv += ["--env", f"{FREECADCMD_ENV}={freecadcmd}"]
    return argv + ["--", exe, "mcp"]


class ConfigError(Exception):
    """The existing config file cannot be updated safely; it was left untouched."""


def merged_config(existing_text, exe, freecadcmd=None):
    """The config file's new text with the AnkusDrive entry added or replaced, every
    other key and server kept. Returns (text, replaced_an_existing_entry)."""
    if existing_text is None or not existing_text.strip():
        data = {}
    else:
        try:
            data = json.loads(existing_text)
        except ValueError as e:
            raise ConfigError(f"the file is not valid JSON ({e}); fix or move it first") from e
    if not isinstance(data, dict):
        raise ConfigError("the file's top level is not a JSON object")
    servers = data.get("mcpServers")
    if servers is None:
        servers = data["mcpServers"] = {}
    elif not isinstance(servers, dict):
        raise ConfigError('"mcpServers" in the file is not a JSON object')
    replaced = SERVER_NAME in servers
    servers[SERVER_NAME] = server_entry(exe, freecadcmd)
    return json.dumps(data, indent=2) + "\n", replaced


def _unique_backup(path, now=None):
    """A backup name no earlier backup has: ``<path>.bak-<time>``, then ``-2``, ``-3``...
    so two writes in the same second never overwrite the first backup."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    base = f"{path}.bak-{stamp}"
    for n in range(1, 1000):
        cand = base if n == 1 else f"{base}-{n}"
        try:
            fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        return cand
    raise ConfigError(f"could not pick a backup name next to {path}")


def write_config(path, exe, freecadcmd=None, now=None):
    """Add or replace the AnkusDrive entry in ``path``. An existing file is copied to
    ``<name>.bak-<timestamp>`` first and replaced in one step, so a crash leaves
    either the old file or the new one. A symlinked config is written through to its
    target, and the file keeps its permissions (these files often hold other servers'
    API keys, so a 0600 file stays 0600). Returns (backup path or None, replaced)."""
    target = os.path.realpath(path)
    existing = None
    if os.path.isfile(target):
        with open(target, encoding="utf-8") as f:
            existing = f.read()
    text, replaced = merged_config(existing, exe, freecadcmd)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    backup = None
    if existing is not None:
        backup = _unique_backup(path, now)
        shutil.copy2(target, backup)
    tmp = target + ".ankusdrive-tmp"
    # Create the temp file with the target's mode from the start (0600 for a new file),
    # so other users can't read the other servers' keys while it is being written.
    mode = (os.stat(target).st_mode & 0o777) if existing is not None else 0o600
    if os.path.lexists(tmp):
        os.unlink(tmp)  # left by a crash; it is ours
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if existing is not None:
            shutil.copymode(target, tmp)  # exact mode, whatever the umask
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return backup, replaced
