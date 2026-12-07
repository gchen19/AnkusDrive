"""``ankusdrive doctor`` — one cross-platform setup/health report.

Resolves FreeCAD **and** every solver/renderer family and, per item, reports
found/missing, the resolved path (or the reason it didn't resolve), and the exact
fix. Replaces the "set 24 env vars" mental model with a single guided checklist.

Side-effect-free by construction: the solver half reuses
``solvers.capabilities()`` (no execution, no env mutation) and the FreeCAD half
reuses ``client._resolve_freecadcmd()``. A FreeCAD *boot* is attempted only to read
back the version, is time-boxed, and degrades to "resolved but unverified" — so
``doctor`` still produces a report on a box where FreeCAD is installed but broken.

The MCP half (issue #278) is the same discipline applied to the thing this install
exists for: it imports the server module for real and, on request, spawns
``ankusdrive mcp`` over stdio for one initialize+ping round-trip.

Consumed by the CLI (``cmd_doctor``); returns plain dicts so it can also back an
agent-guided setup surface (issue #196) and ``--json`` for CI preflight.
"""
from __future__ import annotations

import importlib
import os
import platform
import sys
import tempfile
import time

from pathlib import Path

from . import image_results, install_kind, script_policy, solvers, toolsets
from .client import (
    _DEFAULT_FREECADCMD_CANDIDATES,
    _freecadcmd_candidates,
    _resolve_freecadcmd,
)


_REPO_URL = "https://github.com/gchen19/AnkusDrive"


def _container_image_report(verify: bool):
    """The solver container's image, and — only when asked — whether this repository
    signed it (#423). The check reaches the network, so it never rides along on a
    default status call: `doctor --verify-image` / `setup_status(verify_image=True)`."""
    img = solvers.container_image()
    if img:
        # Local read, no network: what the container is allowed to do (#423).
        img = {**img, "privileges": solvers.container_privileges()}
    if img and verify:
        img = {**img, "verification": solvers.verify_container_image()}
    return img


def _installer_scripts_location() -> str:
    """Where the ``scripts/install-solvers.*`` named by the fix hints actually lives.

    The hints spell a *repo-relative* path, which is correct from a clone and a dead
    end for everyone else: the installers are not package data, so a
    ``pip install ankusdrive`` never puts them on disk and the advice reads as a
    missing file. Resolve the real directory when we are running out of a checkout,
    and hand out the URL when we are not.
    """
    local = Path(__file__).resolve().parent.parent / "scripts"
    if (local / "install-solvers.sh").is_file():
        return str(local)
    return f"{_REPO_URL}/tree/main/scripts"


def _freecad_fix_hint() -> str:
    """OS-specific guidance when FreeCAD does not resolve."""
    system = platform.system()
    if system == "Windows":
        return (
            "install FreeCAD 1.1.x from https://www.freecad.org/ (default lands in "
            r"'C:\Program Files\FreeCAD 1.1\bin\freecadcmd.exe'); if installed to a "
            "non-standard location set ANKUSDRIVE_FREECADCMD to the freecadcmd.exe path."
        )
    if system == "Darwin":
        return (
            "install FreeCAD 1.1.x from https://www.freecad.org/ (drag to "
            "/Applications); for a non-standard location set ANKUSDRIVE_FREECADCMD to the "
            "freecadcmd path inside the .app (Contents/Resources/bin/freecadcmd)."
        )
    return (
        "install FreeCAD 1.1.x (distro package, AppImage, or https://www.freecad.org/) "
        "and ensure `freecadcmd` is on PATH, or set ANKUSDRIVE_FREECADCMD to its path."
    )


def _resolution_source() -> str:
    """Which resolution layer produced the FreeCAD path: env override, the config
    file, PATH, or an auto-discovered default install location. Mirrors
    _resolve_freecadcmd's order (issue #199)."""
    from . import config as _config
    _, src = _config.lookup("ANKUSDRIVE_FREECADCMD")
    if src == "env":
        return "env (ANKUSDRIVE_FREECADCMD)"
    if src == "config":
        return f"config ({_config.config_path()})"
    import shutil

    from .client import _FREECADCMD_NAMES
    if any(shutil.which(n) for n in _FREECADCMD_NAMES):
        return "PATH"
    return "auto (default install location)"


def config_report() -> dict:
    """The persistent-config layer's state: where the file is expected, whether it
    exists, and which ANKUSDRIVE_* equivalents it currently supplies (issue #199)."""
    from . import config as _config
    path = _config.config_path()
    data = _config.load()
    keys = []
    if isinstance(data.get("freecadcmd"), str):
        keys.append("freecadcmd")
    solvers_tbl = data.get("solvers")
    if isinstance(solvers_tbl, dict):
        keys += [f"solvers.{k}" for k in sorted(solvers_tbl)]
    return {"path": path, "present": os.path.isfile(path), "keys": keys,
            **legacy_report()}


# --- pre-rename leftovers (#295, removed in 0.6 by #519) -----------------------
#
# 0.5 renamed DriftPin -> AnkusDrive and kept a shim for every surface a user's
# machine holds; 0.6 deleted them. Each deletion fails SILENTLY on an unmigrated
# box: a DRIFTPIN_* override is simply unset, so the solver auto-discovers and
# "works" against the wrong binary; an old config file is simply unread; solvers
# under the old provisioning directory simply stop resolving. Nothing below is
# read or used. It is detected only so `doctor` can name what the user was
# relying on, and say how to move it.
_LEGACY_ENV_PREFIX = "DRIFTPIN_"
_LEGACY_NAME = "driftpin"


def _legacy_solver_dirs(system: str | None = None) -> list:
    """(old, new) provisioned-solver directories, for the ones whose old directory
    still exists. Same per-platform roots solvers.py probes for the new name."""
    system = system or platform.system()
    pairs = []
    if system == "Windows" and (lad := os.environ.get("LOCALAPPDATA")):
        pairs = [(os.path.join(lad, "DriftPin", "solvers"),
                  os.path.join(lad, "AnkusDrive", "solvers"))]
    elif system == "Darwin":
        base = os.path.expanduser("~/Library/Application Support")
        pairs = [(os.path.join(base, "DriftPin", "solvers"),
                  os.path.join(base, "AnkusDrive", "solvers"))]
    return [{"path": old, "move_to": new} for old, new in pairs if os.path.isdir(old)]


def legacy_report(environ=None, system: str | None = None) -> dict:
    """What on this machine still uses a pre-rename spelling that 0.6 no longer
    reads: ``legacy_env`` (DRIFTPIN_* names set, each with whether its
    ANKUSDRIVE_* name is also set), ``legacy_config`` (the old config file's path,
    or None), ``legacy_solver_dirs`` and ``legacy_command`` (a ``driftpin`` still on
    PATH, which is a stale pre-0.5 install rather than this one)."""
    import shutil

    from . import config as _config
    env = os.environ if environ is None else environ
    legacy_env = [{"name": k, "new": "ANKUSDRIVE_" + k[len(_LEGACY_ENV_PREFIX):],
                   "new_set": bool(env.get("ANKUSDRIVE_" + k[len(_LEGACY_ENV_PREFIX):]))}
                  for k in sorted(env) if k.startswith(_LEGACY_ENV_PREFIX)]
    old_cfg = os.path.join(_config._config_base(), _LEGACY_NAME, "config.toml")
    return {
        "legacy_env": legacy_env,
        "legacy_config": old_cfg if os.path.isfile(old_cfg) else None,
        "legacy_solver_dirs": _legacy_solver_dirs(system),
        "legacy_command": shutil.which(_LEGACY_NAME),
    }


def _fmt_legacy(cfg: dict) -> list[str]:
    """The 0.6 removal notices: one line per pre-rename surface still present."""
    why = "pre-rename spelling, not read since 0.6; see MIGRATION.md"
    lines = []
    for v in cfg.get("legacy_env") or []:
        fix = (f"delete it, {v['new']} is already set" if v["new_set"]
               else f"rename it to {v['new']}")
        lines.append(f"  IGNORED: env var {v['name']} ({why}) — {fix}.")
    if cfg.get("legacy_config"):
        fix = (f"delete it, settings come only from {cfg['path']}" if cfg.get("present")
               else f"move it to {cfg['path']}")
        lines.append(f"  IGNORED: config file {cfg['legacy_config']} ({why}) — {fix}.")
    for d in cfg.get("legacy_solver_dirs") or []:
        lines.append(f"  IGNORED: solvers under {d['path']} ({why}) — move them to "
                     f"{d['move_to']}, or re-run the solver installer.")
    if cfg.get("legacy_command"):
        lines.append(f"  IGNORED: `driftpin` on PATH ({cfg['legacy_command']}) is a "
                     "pre-0.5 install, not this one — `pipx uninstall driftpin`, and "
                     "point MCP host configs, scripts and aliases at `ankusdrive`.")
    return lines


def freecad_report(probe_version: bool = True, boot_timeout: float = 20.0) -> dict:
    """Resolve FreeCAD and, if ``probe_version``, boot it once to read the version.

    Returns ``{available, path, exists, source, version?, fix?, error?, gatekeeper?}``.
    ``available`` is True only when the binary exists on disk; ``version`` is filled
    when the boot succeeds, else ``error`` carries why it couldn't be verified. On
    macOS a failed boot also carries ``gatekeeper`` (see ``gatekeeper_report``), and
    ``fix`` when Gatekeeper is what refused it."""
    path = _resolve_freecadcmd()
    exists = bool(path) and os.path.isfile(path)
    report = {
        "available": exists,
        "path": path,
        "exists": exists,
        "source": _resolution_source() if exists else None,
        "candidates_checked": _freecadcmd_candidates()
        or list(_DEFAULT_FREECADCMD_CANDIDATES.get(platform.system(), ())),
    }
    if not exists:
        report["fix"] = _freecad_fix_hint()
        return report
    if probe_version:
        # Boot the worker once purely to confirm FreeCAD actually runs and read its
        # version. Time-boxed; any failure downgrades to "resolved but unverified"
        # rather than aborting the whole report.
        boot_start = time.time()
        try:
            from .client import Worker
            w = Worker(boot_timeout=boot_timeout)
            try:
                report["version"] = ".".join(w.freecad_version)
                wp = worker_python_report(getattr(w, "worker_python", None))
                if wp:
                    report["worker_python"] = wp
            finally:
                w.shutdown()
        except Exception as e:  # noqa: BLE001 — doctor must never crash on a bad boot
            report["error"] = f"resolved but did not boot: {type(e).__name__}: {e}"
            gk = gatekeeper_report(path, since=boot_start)
            if gk is not None:
                report["gatekeeper"] = gk
                if gk.get("fix"):
                    report["fix"] = gk["fix"]
    return report


def _worker_reads_host_packages() -> bool:
    """True when the worker's sys.path carries this host's site-packages: in a wheel
    install (pipx, uv tool, venv) the package's parent directory IS that
    site-packages, and the worker appends it (#468). A source checkout's parent is
    the repo, so the worker sees none of the host's compiled wheels."""
    import ankusdrive
    return Path(ankusdrive.__file__).resolve().parent.parent.name in (
        "site-packages", "dist-packages")


def _reinstall_hint(mm: str) -> str:
    """Rebuild THIS install on Python ``mm`` (e.g. "3.11"), per install kind (#347)."""
    k = install_kind.kind()
    if k == "pipx":
        return f"pipx reinstall --python {mm} ankusdrive"
    if k == "uv_tool":
        return (f"uv tool install --reinstall --python {mm} \"ankusdrive[<your extras>]\"")
    if k == "venv":
        return (f"recreate the venv on Python {mm} (`py -{mm} -m venv .venv` on Windows, "
                f"`python{mm} -m venv .venv` elsewhere) and reinstall into it")
    return f"run AnkusDrive under Python {mm}"


def worker_python_report(worker_python, host_version=None,
                         reads_host_packages=None) -> dict | None:
    """Does FreeCAD's embedded Python match the host venv whose wheels it imports?

    The worker falls back to the host venv's site-packages for anything FreeCAD
    does not bundle (rayoptics, optiland, pybullet, ...). Those compiled wheels only
    load when both interpreters share a major.minor: a venv on 3.12 beside
    FreeCAD 1.1's 3.11 fails every worker-side optics call (#468). Returns None when
    the worker did not say (an older worker); arguments default to this process."""
    if not worker_python:
        return None
    wmm = tuple(worker_python[:2])
    hmm = tuple((host_version or sys.version_info)[:2])
    reads = _worker_reads_host_packages() if reads_host_packages is None else reads_host_packages
    rep = {"version": ".".join(map(str, worker_python)), "host": ".".join(map(str, hmm)),
           "reads_host_packages": reads, "match": wmm == hmm}
    if reads and wmm != hmm:
        mm = ".".join(map(str, wmm))
        rep["warning"] = (
            f"FreeCAD's Python is {mm} but this install's venv is "
            f"{rep['host']}: the worker imports the venv's compiled wheels "
            "(numpy-based solvers, optics), which do not load across Python versions")
        rep["fix"] = _reinstall_hint(mm)
    return rep


# --- macOS Gatekeeper (issue #310) ---------------------------------------------
#
# A quarantined FreeCAD whose code seal was broken before it ever ran is killed by
# Gatekeeper behind a dialog nobody at an MCP host sees; the boot then fails as a bare
# `WorkerDied`. This names the cause. It deliberately does NOT print the command that
# clears the quarantine flag: a broken seal means the bundle changed after FreeCAD
# signed it, the report is read by an agent that can run shell commands, and whether
# to trust the change is the user's call (docs/MACOS.md, "Gatekeeper and quarantine").

_GATEKEEPER_DOC = f"{_REPO_URL}/blob/main/docs/MACOS.md#gatekeeper-and-quarantine"

# Absolute: MCP hosts spawn the server with a minimal PATH, and spctl lives in
# /usr/sbin, which that PATH leaves out.
_XATTR, _SPCTL, _LOG = "/usr/bin/xattr", "/usr/sbin/spctl", "/usr/bin/log"


def _run(argv: list, timeout: float = 60.0):
    """subprocess.run, capturing text. A module-level seam so tests can inject."""
    import subprocess
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def _app_bundle(path: str):
    """The enclosing ``*.app`` directory of ``path``, or None when it isn't in one."""
    for parent in Path(path).resolve().parents:
        if parent.suffix == ".app":
            return str(parent)
    return None


def _bundle_id(bundle: str):
    """CFBundleIdentifier from the bundle's Info.plist, or None."""
    import plistlib
    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier")
    except Exception:  # noqa: BLE001
        return None


def _gatekeeper_blocked_since(bundle: str, since: float):
    """Did syspolicyd put up a dialog for this bundle, or kill a process on a
    Gatekeeper rejection, since ``since``? True/False, or None when the unified log
    couldn't be read. A rejection line names no path (it logs ``<private>``), so it
    counts on its own; a dialog line counts only with this bundle's identifier."""
    start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since - 1))
    try:
        r = _run([_LOG, "show", "--style", "compact", "--start", start, "--predicate",
                  'process == "syspolicyd" AND (eventMessage CONTAINS "Gatekeeper '
                  'rejection" OR eventMessage CONTAINS "Prompt shown")'])
    except Exception:  # noqa: BLE001
        return None
    if r.returncode != 0:
        return None
    bid = _bundle_id(bundle)
    for line in r.stdout.splitlines():
        if "Gatekeeper rejection" in line:
            return True
        if "Prompt shown" in line and bid and f"(id: {bid})" in line:
            return True
    return False


def gatekeeper_report(path: str, system: str | None = None, since: float | None = None):
    """Why macOS might have refused to run ``path``: its bundle's quarantine flag,
    Gatekeeper's verdict on the bundle, and — given ``since``, the boot's start time —
    whether syspolicyd actually blocked it then. Every probe is read-only.

    Returns None off macOS or outside an ``.app``; otherwise
    ``{bundle, quarantined, quarantine?, assessment, detail, blocked?, fix?}`` where
    ``assessment`` is ``accepted`` / ``rejected`` / ``unknown``. ``fix`` is set only
    when the bundle is quarantined, Gatekeeper rejects it, and the log does not show
    the boot going unblocked. A rejected assessment alone is not enough: a bundle
    that passed once before its seal broke (the documented solver install) keeps
    running, so blaming Gatekeeper for its failed boot would send the user after the
    wrong cause."""
    if (system or platform.system()) != "Darwin":
        return None
    bundle = _app_bundle(path)
    if bundle is None:
        return None
    rep: dict = {"bundle": bundle}
    try:
        q = _run([_XATTR, "-p", "com.apple.quarantine", bundle])
        rep["quarantined"] = q.returncode == 0 and bool(q.stdout.strip())
        if rep["quarantined"]:
            rep["quarantine"] = q.stdout.strip()
    except Exception as e:  # noqa: BLE001 — a diagnosis must never crash the report
        rep["quarantined"] = None
        rep["quarantine_error"] = f"{type(e).__name__}: {e}"
    try:
        a = _run([_SPCTL, "--assess", "-vv", "--type", "execute", bundle])
        text = (a.stdout + a.stderr).strip()
        rep["assessment"] = "accepted" if a.returncode == 0 else "rejected"
        rep["detail"] = text.splitlines()[0] if text else ""
    except Exception as e:  # noqa: BLE001
        rep["assessment"] = "unknown"
        rep["detail"] = f"{type(e).__name__}: {e}"
    if not (rep.get("quarantined") and rep["assessment"] == "rejected"):
        return rep
    if since is not None:
        rep["blocked"] = _gatekeeper_blocked_since(bundle, since)
    if rep.get("blocked") is False:
        rep["note"] = ("Gatekeeper rejects this bundle's current state, but it did not "
                       "block this boot (it passed the bundle before), so look elsewhere "
                       "for why FreeCAD did not start.")
        return rep
    why = ("its code seal is broken: files changed after FreeCAD signed it"
           if "sealed resource" in rep["detail"] else rep["detail"])
    rep["fix"] = (
        f"macOS Gatekeeper refuses to run this quarantined FreeCAD ({why}). "
        f"See what changed: codesign --verify --deep --strict -v '{bundle}'. "
        "If anything is modified, or added files aren't packages you installed "
        "yourself, download FreeCAD again from the official release and verify its "
        "SHA-256. Trusting the changed bundle is the user's decision; don't clear "
        f"the quarantine flag on their behalf. Details: {_GATEKEEPER_DOC}")
    return rep


def _toolsets_report() -> dict:
    """toolsets.report(), or the ValueError text when ANKUSDRIVE_TOOLSETS names an
    unknown family — the server refuses to start then, and doctor must say why."""
    try:
        return toolsets.report()
    except ValueError as e:
        return {"error": str(e)}


def _journal_report() -> dict:
    """journal_store.status(), or the error text — doctor must not fail on it."""
    try:
        from ankusdrive import journal_store
        return journal_store.status()
    except Exception as e:
        return {"mode": "unknown", "error": f"{type(e).__name__}: {e}"}


def build_report(probe_version: bool = True, mcp_serve: bool = False,
                 verify_image: bool = False) -> dict:
    """Full doctor payload: platform, FreeCAD, config, MCP, and solver capabilities.

    ``mcp_serve`` opts into the deeper MCP probe (spawn the server over stdio). It
    defaults OFF because the MCP server's own ``setup_status`` tool calls this
    function — a default-on probe would have the server spawn a copy of itself on
    every status call (issue #278). The CLI passes it explicitly."""
    return {
        "platform": {"system": platform.system(), "machine": platform.machine()},
        "freecad": freecad_report(probe_version=probe_version),
        "config": config_report(),
        "mcp": mcp_report(serve=mcp_serve),
        # How this AnkusDrive was installed (#347) — every fix string below is
        # already written for it; reported so the assumption is visible.
        "install": install_kind.detect(),
        # Which tool families this install registers, and how to enable the rest
        # (#377) — a disabled family is reported, never just absent.
        "toolsets": _toolsets_report(),
        # Whether the run_script tool may execute agent-written code (#378).
        "run_script": script_policy.report(),
        # How renders reach the client: image content blocks, or base64 JSON text.
        "image_results": image_results.report(),
        # Where tool calls are recorded: memory only, the durable journal, or formal
        # mode — and, for formal, whether it can be written (calls are refused if not).
        "journal": _journal_report(),
        "solvers": solvers.capabilities(),
        # Which image the solvers actually run from, when they run in a container
        # (#423). Reported so "what am I running your geometry through?" has an
        # answer a user can verify, instead of whatever the registry served that day.
        "container_image": _container_image_report(verify_image),
    }


def _fmt_journal(jr: dict) -> list:
    mode = jr.get("mode")
    if jr.get("error"):
        out = [f"{_MARK['missing']} journal: {mode} — {jr['error']}"]
        if mode == "formal":
            out.append("        tool calls are refused until the journal can be written")
        return out
    if mode == "formal":
        return [f"journal: formal — every call fsync'd to {jr.get('dir')}; "
                f"retention never deletes"]
    if mode == "durable":
        return [f"journal: durable — {jr.get('dir')} (keeps {jr.get('keep')} sessions / "
                f"{jr.get('max_mb')} MB, best-effort writes)",
                "        for design-review records set ANKUSDRIVE_JOURNAL_FORMAL=1"]
    return [f"{_MARK['absent']} journal: memory only (ends with the server)",
            "        keep a record: ANKUSDRIVE_JOURNAL_DIR=<dir> ANKUSDRIVE_JOURNAL_FORMAL=1"]


# --- MCP server preflight (issue #278) -----------------------------------------
#
# A field install had `ankusdrive ping` and `ankusdrive doctor` both passing while
# `ankusdrive mcp` was dead on arrival: mcp 2.0.0 dropped `mcp.server.fastmcp`
# (issue #277) and nothing on the CLI path ever imports the `mcp` package, so
# doctor certified an install whose entire reason for existing — serving the tools
# to an LLM client — did not work. These probes report that absence instead of
# filling it in by omission. The server now runs on both SDK lines (#516), but the
# probes stay: the next major can break the import the same way.

# Printed verbatim as the remediation. It is the pyproject pin: the floor is where
# FastMCP tools gained `title` (1.10, needed by the tool annotations, #368), the
# ceiling is the next SDK major, which nothing has been verified against (#516).
MCP_PIN_FIX = 'pip install "mcp>=1.10,<3"'


def _pin_fix() -> str:
    """MCP_PIN_FIX as a command that reaches THIS install (pipx / uv / extension, #347)."""
    return install_kind.adapt(MCP_PIN_FIX)

# The interpreter window AnkusDrive's dependency set is verified on: the floor is
# pyproject's requires-python, the ceiling is its newest Programming Language
# classifier. requires-python deliberately carries NO ceiling (#279: refusing the
# next CPython sight-unseen is worse than warning on it), so pip installs happily
# on a newer interpreter and a dependency with no wheels for it breaks at import —
# which is the shape of the field report that opened #278. 3.14 is inside the
# window because #279 ran the whole install on it, not because nothing stopped it.
# tests/test_windows_support.py keeps this pair, install-core.ps1 and pyproject in
# sync — bump all three together, and only after installing on that interpreter.
_PY_MIN = (3, 10)
_PY_MAX_TESTED = (3, 14)


def python_report(version_info=None, version_text: str | None = None) -> dict:
    """The interpreter doctor is running under, and whether the dependency set has
    wheels for it.

    Returns ``{version, version_short, supported, warning?, fix?}``. Both arguments
    exist so the out-of-window branches are testable without a second interpreter;
    they default to this process's ``sys``. Reads ``sys`` only, never ``platform``
    — the doctor tests patch ``doctor.platform`` with a two-method stub."""
    info = tuple(version_info if version_info is not None else sys.version_info)[:3]
    text = version_text if version_text is not None else sys.version
    short = ".".join(str(p) for p in info)
    window = f"{'.'.join(map(str, _PY_MIN))}-{'.'.join(map(str, _PY_MAX_TESTED))}"
    rep = {
        "version": " ".join(text.split()),
        "version_short": short,
        "supported": _PY_MIN <= info[:2] <= _PY_MAX_TESTED,
    }
    if info[:2] < _PY_MIN:
        rep["warning"] = (f"Python {short} is below AnkusDrive's floor ({window}): "
                          "the host package will not install here")
        rep["fix"] = f"run AnkusDrive under a Python {window} interpreter"
    elif info[:2] > _PY_MAX_TESTED:
        rep["warning"] = (
            f"Python {short} is newer than anything AnkusDrive is verified on "
            f"({window}), and requires-python has no ceiling to stop the install: "
            "mcp/Pillow/numpy may have no wheels for it, so the resolve succeeds "
            "and the MCP server still fails to import")
        newest = ".".join(map(str, _PY_MAX_TESTED))
        rep["fix"] = (f"run AnkusDrive under a Python {window} interpreter "
                      f"(e.g. `py -{newest} -m venv .venv` on Windows)")
    return rep


def _installed_mcp_version() -> str | None:
    """Version of the installed ``mcp`` distribution, or None when it isn't
    installed. Read from the distribution metadata rather than the module, so the
    version is still reported when importing the package's server half fails."""
    try:
        from importlib.metadata import PackageNotFoundError, version
        return version("mcp")
    except PackageNotFoundError:
        return None
    except Exception:  # noqa: BLE001 — doctor must never crash on metadata oddities
        return None


def mcp_import_report() -> dict:
    """Import ``ankusdrive.mcp_server`` in this process, exactly as ``ankusdrive mcp``
    does.

    Returns ``{available, package_version, error?, fix?}``. ``available`` is True
    only when the server module (and therefore the SDK's server half) imported;
    otherwise ``error`` carries the exception text and ``fix`` the pin."""
    rep: dict = {"available": False, "package_version": _installed_mcp_version()}
    try:
        importlib.import_module("ankusdrive.mcp_server")
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:  # noqa: BLE001 — a broken dep is reported, never raised
        rep["error"] = f"{type(e).__name__}: {e}"
        rep["fix"] = (
            _pin_fix() if rep["package_version"]
            else f"{_pin_fix()}   (no mcp distribution found in this interpreter)"
        )
        return rep
    rep["available"] = True
    return rep


def _exc_text(e: BaseException) -> str:
    """One line naming what actually failed. anyio surfaces a dead stdio server as an
    ExceptionGroup whose own message names no cause ("unhandled errors in a
    TaskGroup"), so groups are flattened to their leaves."""
    subs = getattr(e, "exceptions", None)
    if subs:
        return "; ".join(_exc_text(sub) for sub in subs) or f"{type(e).__name__}: {e}"
    return f"{type(e).__name__}: {e}"


def _tail(fh, lines: int = 6) -> str:
    """Last few lines a spawned server wrote to stderr — the child's own account of
    why it died. Best-effort: an unreadable capture file must not break the report."""
    try:
        fh.seek(0)
        text = fh.read()
    except Exception:  # noqa: BLE001 — doctor must never crash on a capture file
        return ""
    kept = [ln for ln in text.splitlines() if ln.strip()][-lines:]
    return "\n".join(kept)


def mcp_serve_report(timeout: float = 60.0, argv: list[str] | None = None) -> dict:
    """Spawn ``ankusdrive mcp`` over stdio and drive one initialize + ping round-trip.

    Same harness as tests/test_mcp.py (stdio_client + ClientSession), cut down to the
    calls that prove the server serves. Returns
    ``{checked, ok, boot_s?, ping_s?, tools?, server?, error?, fix?}``; every failure
    mode — no mcp SDK, a server that dies on boot, a hang — degrades to a reported
    state inside ``timeout`` rather than raising.

    ``argv`` overrides the launched command (default: this interpreter running
    ``-m ankusdrive mcp``). It exists so the dead-server path can be exercised against
    a stub instead of by breaking a real install."""
    rep: dict = {"checked": True, "ok": False}
    # The server logs to stderr and, when it dies, prints the reason there — so the
    # child's stderr goes to a file rather than the user's terminal: silent on
    # success, quoted back as the diagnosis on failure.
    errlog = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
    cmd = argv or [sys.executable, "-m", "ankusdrive", "mcp"]
    try:
        import asyncio

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        # Launch the way an MCP host does: this interpreter, `-m ankusdrive mcp`. cwd is
        # the package's parent so a source checkout resolves the module too, and env is
        # left to the SDK's minimal default — the same stripped environment a host
        # hands the server, which is what the config layer (issue #199) exists to
        # survive.
        params = StdioServerParameters(
            command=cmd[0],
            args=cmd[1:],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )

        # errlog has been in the SDK's signature for a long time, but a pinned floor
        # of mcp 1.2 is not a guarantee — falling back keeps an old SDK reporting the
        # round-trip instead of a bogus TypeError.
        try:
            transport = stdio_client(params, errlog=errlog)
        except TypeError:
            transport = stdio_client(params)

        async def _probe() -> dict:
            t0 = time.monotonic()
            async with transport as (read, write):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    out = {"boot_s": round(time.monotonic() - t0, 2)}
                    # Protocol ping, NOT the `ping` TOOL: the tool boots freecadcmd,
                    # which the FreeCAD section already reports. This line answers one
                    # question — is the server serving — and nothing else. Guarded
                    # because send_ping is not in every supported SDK version.
                    send_ping = getattr(session, "send_ping", None)
                    if send_ping is not None:
                        t1 = time.monotonic()
                        await send_ping()
                        out["ping_s"] = round(time.monotonic() - t1, 2)
                    out["tools"] = len((await session.list_tools()).tools)
                    # serverInfo on mcp 1.x, server_info on mcp 2.x (#516).
                    info = getattr(init, "server_info", None) or getattr(init, "serverInfo", None)
                    out["server"] = getattr(info, "name", None)
                    return out

        async def _timeboxed() -> dict:
            return await asyncio.wait_for(_probe(), timeout)

        rep.update(asyncio.run(_timeboxed()))
        rep["ok"] = True
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:  # noqa: BLE001 — anyio surfaces cancellation as groups
        rep["error"] = _exc_text(e)
        stderr = _tail(errlog)
        if stderr:
            rep["stderr"] = stderr
        # Collapse whitespace: the command is echoed for the user to paste back.
        shown = " ".join(" ".join(cmd).split())
        rep["fix"] = (f"reproduce with `{shown}`; if the server dies on an mcp "
                      f"import: {_pin_fix()}")
    finally:
        errlog.close()
    return rep


def mcp_report(serve: bool = False, timeout: float = 60.0) -> dict:
    """The MCP half of the report: interpreter, server import, and — when ``serve``
    — a live initialize+ping round-trip.

    Returns ``{python, import, serve}``. The serve probe is skipped, with the reason
    recorded, when not requested or when the import already failed: spawning a server
    that cannot import only reproduces the same traceback more slowly."""
    imp = mcp_import_report()
    if not serve:
        srv = {"checked": False, "ok": False, "reason": "not requested"}
    elif not imp["available"]:
        srv = {"checked": False, "ok": False,
               "reason": "skipped — the MCP server module does not import"}
    else:
        srv = mcp_serve_report(timeout=timeout)
    return {"python": python_report(), "import": imp, "serve": srv}


# --- human-readable rendering --------------------------------------------------

_MARK = {"ok": "[ok]  ", "unwired": "[warn]", "absent": "[--]  ", "missing": "[XX]  "}


def _fmt_freecad(fc: dict) -> list[str]:
    lines = []
    if fc.get("version"):
        lines.append(f"{_MARK['ok']} FreeCAD {fc['version']}  {fc['path']}")
        lines.append(f"        source: {fc['source']}")
        wp = fc.get("worker_python")
        if wp:
            lines.append(f"        python: {wp['version']} (host venv {wp['host']})")
            if wp.get("warning"):
                lines.append(f"        {_MARK['unwired']} {wp['warning']}")
                lines.append(f"        fix: {wp['fix']}")
    elif fc.get("exists"):
        lines.append(f"{_MARK['unwired']} FreeCAD (unverified)  {fc['path']}")
        if fc.get("error"):
            lines.append(f"        {fc['error']}")
        gk = fc.get("gatekeeper")
        if gk:
            q = gk.get("quarantine") if gk.get("quarantined") else "not quarantined"
            lines.append(f"        gatekeeper: {gk['assessment']} ({gk.get('detail', '')}); "
                         f"quarantine: {q}")
            if gk.get("note"):
                lines.append(f"        {gk['note']}")
        if fc.get("fix"):
            lines.append(f"        fix: {fc['fix']}")
    else:
        lines.append(f"{_MARK['missing']} FreeCAD not found")
        lines.append(f"        fix: {fc['fix']}")
    return lines


def _resolved_label(state: dict) -> str:
    """How a ready solver should be named in the ``ready via …`` line. For a wheel
    whose resolved module differs from the registry key (topology's "topopt" entry
    satisfied by solidspy), name the package that actually resolved; otherwise the
    entry name (binaries keep their key, e.g. su2/calculix)."""
    name = state["name"]
    module = state.get("module")
    if module and module != name:
        return module
    return name


def _fmt_container_image(img: dict) -> list[str]:
    """The image the solver container runs, and how to check it is ours (#423).

    A digest is what a signature is over, so it is what gets printed and what the
    verify script takes. An image built locally has no registry digest — said plainly,
    because "cannot verify" and "failed verification" are different answers and only
    one of them is a problem."""
    ref, digest = img.get("ref"), img.get("digest")
    lines = [f"        image:  {ref or '(unknown)'}"]
    if digest:
        lines.append(f"        digest: {digest}")
    else:
        lines.append("        digest: none — built locally, so there is nothing "
                     "published to verify it against")
    priv = img.get("privileges")
    if priv and priv.get("loose"):
        lines.append(f"{_MARK['unwired']}     more privilege than the solvers need: "
                     + "; ".join(priv["loose"]))
        lines.append("        Recreate it with the documented flags "
                     "(docs/CONTAINER_SUBSTRATE.md) — nothing here needs the network.")
    v = img.get("verification")
    if not v:
        if digest:
            lines.append(f"        verify: bash scripts/verify-container-image.sh "
                         f"{solvers.image_base(ref or '')}@{digest}")
        return lines
    status = v.get("status")
    built = v.get("self_declared") or {}
    origin = ""
    if built.get("source") == "local":
        origin = f" — built here{', commit ' + built['commit'] if built.get('commit') else ''}"
    elif built.get("source") == "published":
        origin = f" — published build{', commit ' + built['commit'] if built.get('commit') else ''}"
    if status == "verified":
        lines.append(f"{_MARK['ok']}     signed by {v['repo']} ({v['workflow']})")
    elif status == "mismatch":
        # No setting silences this one: an attestation that names someone else is an
        # image claiming to be ours, which is the case the signature exists to catch.
        lines.append(f"{_MARK['unwired']}     NOT signed by {v['repo']}: {v['reason']}")
        lines.append("        This image carries provenance from somewhere else. Do "
                     "not run it unless you know why.")
    elif status == "unsigned" and v.get("allowed_by_config"):
        lines.append(f"{_MARK['ok']}     unsigned{origin} (allowed by "
                     "ANKUSDRIVE_ALLOW_UNVERIFIED_IMAGE)")
    elif status == "unsigned":
        lines.append(f"{_MARK['unwired']}     unsigned{origin}: {v['reason']}")
        lines.append("        Expected for an image you built yourself. Silence it "
                     "with ANKUSDRIVE_ALLOW_UNVERIFIED_IMAGE=1, or pull the published "
                     "image to get a signed one.")
    else:
        lines.append(f"        signature: not checked — {v['reason']}")
    return lines


# On Windows every Linux-only solver's own hint is a Linux recipe (apt, source
# builds, install-solvers.sh) that only works typed into the WSL distro. The solver
# image carries all of them, and one command provisions it there.
CONTAINER_SETUP_HINT = ("ankusdrive container setup --install-engine  (runs the "
                        "prebuilt solver image with Docker inside WSL; docs/WINDOWS.md)")


def _container_route_hint(solver_names, system: str | None = None) -> list[str]:
    """The ``or:`` line offering the container route, on Windows, for a family the
    image can run, unless the container substrate is already selected (its own hints
    then say what is missing)."""
    if (system or platform.system()) != "Windows":
        return []
    try:
        if solvers.substrate() == "container":
            return []
    except ValueError:
        return []
    if not any(solvers.container_carries(s) for s in solver_names):
        return []
    return [f"        or:    {CONTAINER_SETUP_HINT}"]


def _fmt_solvers(caps: dict) -> list[str]:
    lines = []
    families = caps["families"]
    for fam in sorted(families):
        info = families[fam]
        solver_states = {s: caps["solvers"][s] for s in info["solvers"]}
        if info["any_available"]:
            # A wheel family can be satisfied by a package whose name differs from
            # the registry key (e.g. topology's "topopt" entry resolves via solidspy
            # when topopt itself is absent). Report the package that actually
            # resolved, not the entry name — "ready via topopt" while topopt is not
            # installed is exactly the stale hint this doctor exists to avoid.
            # Only the solvers that made it ready get named: one AnkusDrive cannot
            # build a case for (SU2, issue #237) resolves without contributing, and
            # "ready via su2" would send the reader back to a solver that can only
            # run a case_dir they wrote themselves.
            drivable = [s for s in sorted(info["available"])
                        if not solver_states[s].get("prepared_case_only")]
            ready = ", ".join(_resolved_label(solver_states[s]) for s in drivable)
            # in-substrate resolutions (issue #193) don't run natively: they launch
            # through `wsl -e bash` (Windows) or `multipass exec` (macOS), so say so
            # — "ready" on a box with no local OpenFOAM is otherwise baffling.
            via = {solver_states[s].get("via") for s in drivable}
            substrate = (" (in WSL)" if "wsl" in via else
                         " (in Multipass VM)" if "multipass" in via else
                         " (in container)" if "container" in via else "")
            lines.append(f"{_MARK['ok']} {fam:<16} ready via {ready}{substrate}")
            continue
        # nothing ready: prefer the unwired (installed-but-not-wired) hint if present,
        # else the install hint of the first solver in the family.
        if info["unwired"]:
            name = info["unwired"][0]
            st = solver_states[name]
            lines.append(f"{_MARK['unwired']} {fam:<16} unwired ({name})")
            lines.append(f"        found: {st.get('found_at')}")
            lines.append(f"        fix:   {st.get('wire_hint')}")
        else:
            name = info["solvers"][0]
            st = solver_states[name]
            lines.append(f"{_MARK['absent']} {fam:<16} absent")
            lines.append(f"        fix:   {st.get('install_hint')}")
        # A solver can RESOLVE and still not make the family usable: nothing in
        # AnkusDrive builds a case for it, so only a hand-prepared case_dir reaches it
        # (SU2, issue #237). It is deliberately not counted as ready above, but
        # saying nothing would make "cfd unwired" baffling next to an SU2_CFD the
        # user just installed — so name it and say what it can still do.
        for name in info.get("prepared_case_only", ()):
            st = solver_states[name]
            lines.append(f"        note:  {name} resolves ({st.get('path') or st.get('module')})")
            lines.append(f"               but {st['prepared_case_only']}")
        # last, so the family's own notes stay next to its status line
        lines += _container_route_hint(info["solvers"])
    return lines


def _fmt_mcp(mcp: dict) -> list[str]:
    """The MCP section: interpreter, server import, served ping. The interpreter line
    lives here because that is what it decides — the field failure was an interpreter
    (3.14) with no wheels for the dependency set, reported as a doctor pass."""
    lines = []
    py = mcp["python"]
    # sys.version already leads with the number, so it is not repeated here.
    if py["supported"]:
        lines.append(f"{_MARK['ok']} python {py['version']}")
    else:
        lines.append(f"{_MARK['unwired']} python {py['version']}")
        lines.append(f"        {py['warning']}")
        lines.append(f"        fix:   {py['fix']}")

    imp = mcp["import"]
    ver = imp.get("package_version")
    if imp["available"]:
        lines.append(f"{_MARK['ok']} mcp {ver or '(version unknown)'}  "
                     "ankusdrive.mcp_server imports")
    else:
        installed = f"mcp {ver} installed" if ver else "mcp not installed"
        lines.append(f"{_MARK['missing']} MCP server will not start ({installed})")
        lines.append(f"        {imp['error']}")
        lines.append(f"        fix:   {imp['fix']}")

    srv = mcp["serve"]
    if srv["ok"]:
        ping = f", ping {srv['ping_s']:.2f}s" if srv.get("ping_s") is not None else ""
        lines.append(f"{_MARK['ok']} served    initialize {srv['boot_s']:.2f}s{ping}, "
                     f"{srv['tools']} tools over stdio")
    elif srv["checked"]:
        lines.append(f"{_MARK['missing']} `ankusdrive mcp` did not serve")
        lines.append(f"        {srv['error']}")
        # The child's own last words beat any guess we could print here.
        for ln in srv.get("stderr", "").splitlines():
            lines.append(f"        stderr: {ln}")
        lines.append(f"        fix:   {srv['fix']}")
    else:
        lines.append(f"{_MARK['absent']} served    not checked ({srv['reason']})")
    return lines


def render(report: dict) -> str:
    """Render the report dict as a human-readable checklist."""
    plat = report["platform"]
    caps = report["solvers"]
    out = [f"platform: {plat['system']} ({plat['machine']})", ""]
    out += _fmt_freecad(report["freecad"])
    cfg = report.get("config")
    if cfg:
        state = ("supplies: " + ", ".join(cfg["keys"])
                 if cfg["present"] and cfg["keys"]
                 else ("present, no keys set" if cfg["present"] else "not present"))
        out.append(f"config: {cfg['path']} ({state})")
        out += _fmt_legacy(cfg)
    out.append("")
    inst = report.get("install")
    if inst:
        # Which install the fix commands below are written for (#347).
        how = {"env": f"from {install_kind.ENV}", "prefix": "from the interpreter path",
               "default": "no managed install detected"}[inst["source"]]
        out.append(f"install: {inst['kind']} ({how})")
        if inst.get("ignored_env"):
            out.append(f"  ignored {install_kind.ENV}={inst['ignored_env']!r} — not one of "
                       f"{', '.join(install_kind.KINDS)}")
        out.append("")
    ts = report.get("toolsets")
    if ts:
        if ts.get("error"):
            out.append(f"{_MARK['missing']} toolsets: {ts['error']}")
        else:
            out.append(f"toolsets: {', '.join(ts['enabled'])}")
            for fam, d in ts["disabled"].items():
                out.append(f"{_MARK['absent']} {fam:<16} off ({d['tools']} tools) — {d['label']}")
                out.append(f"        enable: {d['enable']}")
        out.append("")
    rs = report.get("run_script")
    if rs:
        if rs.get("error"):
            out.append(f"{_MARK['missing']} run_script: {rs['error']}")
        elif rs["allowed"]:
            out.append("run_script: allowed (executes agent-written Python)")
        else:
            out.append(f"{_MARK['absent']} run_script: off (the default since 0.6.0)")
            out.append(f"        enable: {rs['enable']}")
        out.append("")
    ir = report.get("image_results")
    if ir:
        if ir.get("error"):
            out.append(f"{_MARK['missing']} renders: {ir['error']}")
        elif ir["mode"] == "base64":
            out.append(f"renders: base64 text in the JSON ({image_results.ENV}=base64)")
        else:
            out.append("renders: MCP image content (the default since 0.6.0)")
        out.append("")
    jr = report.get("journal")
    if jr:
        out += _fmt_journal(jr)
        out.append("")
    mcp = report.get("mcp")
    if mcp:
        out.append("MCP server:")
        out += _fmt_mcp(mcp)
        out.append("")
    img = report.get("container_image")
    if img:
        out.append("Solver container image:")
        out += _fmt_container_image(img)
        out.append("")
    out.append("Solver families:")
    out += _fmt_solvers(caps)
    out.append("")
    fam = caps["families"]
    ready = sum(1 for f in fam.values() if f["any_available"])
    unwired = sum(1 for f in fam.values() if not f["any_available"] and f["unwired"])
    absent = len(fam) - ready - unwired
    if ready < len(fam):
        # The fix hints above name scripts/install-solvers.{sh,ps1}; say where that is
        # for the pip-installed case, where no such path exists locally.
        out.append(f"install-solvers scripts: {_installer_scripts_location()}")
        out.append("")
    out.append(f"{ready} families ready | {unwired} unwired | {absent} absent")
    return "\n".join(out)
