"""What actually computed a number: the environment behind a session (#433, epic #309).

The journal (``journal.py``) records *which tools ran with which arguments*, and the
exporter (``replay.py``) turns that into a script. Neither says what the machine was:
which AnkusDrive, which FreeCAD, and — for anything that reached an external solver —
which binary, which version, reached how. For screening that is fine. For a number
that goes into a design decision, "Elmer said 45.3 °C" is not evidence until you can
say *which Elmer*: my own substrate moved from Multipass to a container mid-session
and five solvers relocated with it (#433).

Two things live here, both pure Python (no FreeCAD, no ``mcp``), so the exporter and
the journal can use them without importing the server:

* :func:`identify` — one solver's identity: the resolved path (or module), the
  substrate it is reached through (``via``: host / wsl / multipass / container), and
  its **version**, probed by running the binary once. Cached per (path, mtime): the
  probe costs 0.1-3 s, so it never runs on a tool call — the journal records the
  cheap half (path + via, resolved the same way the solve resolved it, at the moment
  it ran) and the version is filled in later, when a transcript is exported.
* :func:`header` — the session's own environment: AnkusDrive and Python versions, the
  platform, how AnkusDrive was installed, the substrate, and (when the caller hands it
  one, since only the worker knows) FreeCAD's version.

Probing is best-effort by construction. A solver that will not say its version yields
``version: None`` with ``version_source`` explaining why, and never an exception: an
audit record that is missing one field is useful, one that failed to be written is not.
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
from typing import Any

PROBE_TIMEOUT_S = 30.0

# How to ask each solver its version. Either:
#   ("argv", [args after the binary], regex with one group)  — run it once, read stdout+stderr
#   ("path", regex with one group)                           — read it off the resolved path
# A solver absent from this table reports version None (version_source "no probe").
# Notes on the odd ones:
#   * ElmerSolver has no pure --version: it boots, prints its banner, and exits 0 with
#     no case to run. Harmless (nothing is written) and it is the only way to get 26.2.
#   * OpenFOAM's apps need their environment sourced before they will run at all, and
#     the version is in the install path anyway (openfoam2606, OpenFOAM-11).
#   * SU2_CFD with no arguments prints its banner, then complains about the missing cfg.
_VERSION_PROBE: dict = {
    "elmer":       ("argv", ["--version"], r"ELMER SOLVER \(v\s*([^)]+?)\s*\)"),
    "calculix":    ("argv", ["-v"], r"[Vv]ersion\s+([\w.]+)"),
    "precice":     ("argv", ["-v"], r"[Vv]ersion\s+([\w.]+)"),
    "prusaslicer": ("argv", ["--help"], r"PrusaSlicer-(\S+)"),
    "blender":     ("argv", ["--version"], r"Blender\s+([\w.]+)"),
    "yade":        ("argv", ["--version"], r"[Yy]ade(?:\s+version)?:?\s+([\w.-]+)"),
    "su2":         ("argv", [], r"[Rr]elease\s+([\w.]+)"),
    "openfoam":    ("path", r"(?:openfoam|OpenFOAM)[-_]?(\d[\w.]*)"),
}

_lock = threading.Lock()
_cache: dict = {}                     # (name, path, mtime) -> {version, version_source}


def _solvers():
    from ankusdrive import solvers
    return solvers


def _run(argv: list, cwd: str | None = None) -> str:
    """Run ``argv`` once, time-boxed, and return stdout+stderr. Never raises."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                              timeout=PROBE_TIMEOUT_S, stdin=subprocess.DEVNULL, cwd=cwd)
    except (OSError, subprocess.SubprocessError) as e:
        return f"\x00probe failed: {type(e).__name__}: {e}"
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


def _probe_binary(name: str, path: str, via: str | None) -> dict:
    """Ask a binary its version, through whatever substrate it is reached by."""
    probe = _VERSION_PROBE.get(name)
    if probe is None:
        return {"version": None, "version_source": "no probe for this solver"}
    if probe[0] == "path":
        m = re.search(probe[1], path)
        return ({"version": m.group(1), "version_source": "install path"} if m else
                {"version": None, "version_source": "version not in the install path"})
    _, args, pattern = probe
    if via in (None, "host", "native"):
        argv = [path, *args]
    else:                              # wsl / multipass / container: the same bash launcher
        script = " ".join(shlex.quote(a) for a in [path, *args]) + " 2>&1"
        try:
            argv = _solvers().bash_argv(script)
        except Exception as e:
            return {"version": None, "version_source": f"cannot launch via {via}: {e}"}
    out = _run(argv, cwd=os.path.dirname(path) if via in (None, "host", "native") else None)
    if out.startswith("\x00"):
        return {"version": None, "version_source": out[1:]}
    m = re.search(pattern, out)
    if m is None:
        return {"version": None, "version_source": "the binary did not state a version"}
    return {"version": m.group(1), "version_source": f"{os.path.basename(path)} "
                                                     f"{' '.join(args)}".strip()}


def _probe_module(module: str, interpreter: str | None) -> dict:
    """A wheel solver's version: its distribution metadata, read in the interpreter
    that will import it (some solvers run under their own — issue #351)."""
    if interpreter and interpreter != sys.executable:
        expr = (f"import importlib.metadata as m;print(m.version({module!r}))")
        out = _run([interpreter, "-c", expr])
        m = re.search(r"^\s*([\w.+-]+)\s*$", out.strip().splitlines()[0] if out.strip() else "")
        return ({"version": m.group(1), "version_source": "importlib.metadata"} if m else
                {"version": None, "version_source": "the module did not state a version"})
    try:
        import importlib.metadata as md
        return {"version": md.version(module), "version_source": "importlib.metadata"}
    except Exception:
        pass
    try:
        mod = __import__(module)
        v = getattr(mod, "__version__", None)
        if v:
            return {"version": str(v), "version_source": "__version__"}
    except Exception:
        pass
    return {"version": None, "version_source": "the module did not state a version"}


def resolve(name: str) -> dict:
    """Where ``name`` resolves **right now**, without running anything.

    ``{name, available, kind, family, path|module, via}`` — the cheap half, safe on a
    tool call: pure path resolution, no subprocess. ``via`` is the substrate the solve
    is reached through (``host`` when it is this machine). Returns
    ``{name, available: False, ...}`` for a solver that does not resolve, and
    ``{name, error}`` for a name the registry does not know."""
    try:
        info = _solvers().find_solver(name)
    except Exception as e:
        return {"name": name, "error": f"{type(e).__name__}: {e}"}
    out = {"name": name, "available": bool(info.get("available")),
           "kind": info.get("kind"), "family": info.get("family"),
           "via": info.get("via", "host")}
    for k in ("path", "module", "status"):
        if info.get(k) is not None:
            out[k] = info[k]
    if out["available"] and "path" in out:
        try:
            out["mtime"] = int(os.path.getmtime(out["path"]))
        except OSError:
            pass
    return out


def identify(name: str, resolved: dict | None = None) -> dict:
    """:func:`resolve` plus the version — the full identity, for an audit record.

    ``resolved`` is a record :func:`resolve` produced earlier (the journal keeps one
    per solve, taken while the solve ran); pass it so the identity describes the
    binary that *ran*, not whatever resolves at export time. The version probe runs
    the binary once and is cached per (name, path, mtime)."""
    out = dict(resolved) if resolved else resolve(name)
    if out.get("error") or not out.get("available"):
        return out
    key = (name, out.get("path") or out.get("module"), out.get("mtime"))
    with _lock:
        hit = _cache.get(key)
    if hit is None:
        try:
            if out.get("module") and out.get("kind") == "wheel":
                # a `path` on a wheel solver is the dedicated interpreter that imports
                # it (#351), not a binary — ask *that* Python, not this one
                hit = _probe_module(out["module"], out.get("path"))
            else:
                hit = _probe_binary(name, out["path"], out.get("via"))
        except Exception as e:                     # a probe must never break an export
            hit = {"version": None, "version_source": f"probe error: {type(e).__name__}: {e}"}
        with _lock:
            _cache[key] = hit
    return {**out, **hit}


def tilde(path: str | None) -> str | None:
    """``/home/user/opt/yade/bin/yade`` -> ``~/opt/yade/bin/yade``.

    A transcript is meant to be shareable, and a solver under ``$HOME`` carries the
    user's name in its path. Which install it was survives; who they are does not.
    Applied to both sides of a :func:`drift` comparison, so the collapse never reads
    as a difference."""
    if not path:
        return path
    home = os.path.expanduser("~")
    if home and home != os.sep and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home):]
    return path


def _redact(info: dict) -> dict:
    out = dict(info)
    for key in ("path", "module"):
        if isinstance(out.get(key), str):
            out[key] = tilde(out[key])
    out.pop("mtime", None)
    return out


def from_entries(entries: list, freecad: dict | None = None) -> dict:
    """The environment record for a session's journal entries.

    ``{env: <header>, solvers: {name: {…identity…, moved: [...]}}}``. Each solver the
    session reached is identified once — the resolution the journal captured *while
    the solve ran*, plus the version probed now. When a solver resolved differently
    at different points (a substrate change relocates everything under it — #433),
    the last resolution is the identity and the earlier ones are listed under
    ``moved``, because "which binary produced this number" then has two answers and
    an audit record must say so."""
    seen: dict = {}
    for e in sorted(entries, key=lambda e: e.get("seq", 0)):
        for rec in e.get("solvers") or []:
            name = rec.get("name")
            if not name:
                continue
            seen.setdefault(name, []).append(rec)
    out: dict = {"env": header(freecad), "solvers": {}}
    for name, records in sorted(seen.items()):
        ident = _redact(identify(name, records[-1]))
        earlier = []
        for rec in records[:-1]:
            slim = _redact({k: v for k, v in rec.items()
                            if k in ("path", "module", "via", "available")})
            if slim != {k: v for k, v in ident.items() if k in slim} and slim not in earlier:
                earlier.append(slim)
        if earlier:
            ident["moved"] = earlier
        out["solvers"][name] = ident
    return out


def header(freecad: dict | None = None) -> dict:
    """The session's environment: ``{ankusdrive, python, platform, install, substrate,
    run_script_allowed, git, freecad}``.

    ``freecad`` is the worker's own ``version`` result when the caller has one (only
    the worker knows which FreeCAD it booted); omitted otherwise rather than guessed.
    ``git`` (:func:`git_info`) only when AnkusDrive runs from a git checkout.
    ``run_script_allowed`` is :func:`script_policy.current`; an invalid switch value
    records ``None`` and ``run_script_error`` instead of raising."""
    from ankusdrive import __version__ as ver
    out: dict = {
        "ankusdrive": ver,
        "python": platform.python_version(),
        "platform": {"system": platform.system(), "machine": platform.machine(),
                     "release": platform.release()},
    }
    try:
        from ankusdrive import install_kind
        out["install"] = install_kind.detect()
    except Exception:
        pass
    try:
        out["substrate"] = _solvers().substrate()
    except Exception:
        pass
    # The same resolution the server used to decide whether run_script is registered:
    # env, then config.toml, unset meaning ALLOWED. Reading the bare env var recorded
    # False for a default install that had code execution on, and True for
    # ANKUSDRIVE_ALLOW_RUN_SCRIPT=false — exactly backwards for an audit record.
    try:
        from ankusdrive import script_policy
        out["run_script_allowed"] = script_policy.current()
    except Exception as e:                 # an invalid switch value: say so, don't guess
        out["run_script_allowed"] = None
        out["run_script_error"] = f"{type(e).__name__}: {e}"
    git = git_info()
    if git:
        out["git"] = git
    if freecad:
        out["freecad"] = _freecad_version(freecad)
    return out


# --- the AnkusDrive checkout ----------------------------------------------------------
#
# ``ankusdrive 0.9.0`` names a release, but a clone or an editable install runs
# whatever is checked out — possibly with local edits. For a record a design review
# cites, the commit (and whether the tree had uncommitted changes) is the version.

_PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _git_dirs(root: str) -> tuple | None:
    """``(gitdir, commondir)`` when ``root`` itself is a git checkout, else ``None``.
    Only ``root`` is looked at, never its parents: a wheel unpacked into a venv that
    happens to sit inside some unrelated repository is not that repository's code. A
    linked worktree's ``.git`` is a file naming its gitdir, whose ``commondir`` holds
    the shared refs."""
    dotgit = os.path.join(root, ".git")
    if os.path.isdir(dotgit):
        gitdir = dotgit
    elif os.path.isfile(dotgit):
        text = (_read(dotgit) or "").strip()
        if not text.startswith("gitdir:"):
            return None
        gitdir = os.path.normpath(os.path.join(root, text[len("gitdir:"):].strip()))
    else:
        return None
    common = (_read(os.path.join(gitdir, "commondir")) or "").strip()
    commondir = os.path.normpath(os.path.join(gitdir, common)) if common else gitdir
    return gitdir, commondir


def _resolve_ref(gitdir: str, commondir: str, ref: str) -> str | None:
    for base in (gitdir, commondir):
        sha = (_read(os.path.join(base, *ref.split("/"))) or "").strip()
        if _SHA.match(sha):
            return sha
    for line in (_read(os.path.join(commondir, "packed-refs")) or "").splitlines():
        parts = line.strip().split(" ", 1)
        if len(parts) == 2 and parts[1] == ref and _SHA.match(parts[0]):
            return parts[0]
    return None


def _git_dirty(root: str) -> bool | None:
    """Whether tracked files differ from HEAD (``git describe --dirty``'s rule:
    untracked files do not count). ``None`` when git is not installed or will not
    answer (a "dubious ownership" refusal, a timeout) — unknown, never guessed."""
    git = shutil.which("git")
    if not git:
        return None
    try:
        proc = subprocess.run(
            [git, "-C", root, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, errors="replace", timeout=10,
            stdin=subprocess.DEVNULL,
            # read-only: never take the index lock another git process might hold
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            creationflags=0x08000000 if os.name == "nt" else 0)   # CREATE_NO_WINDOW
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return bool(proc.stdout.strip())


def git_info(root: str | None = None) -> dict | None:
    """``{commit, ref?, dirty}`` for the AnkusDrive checkout that is running, or
    ``None`` when it is not a git checkout (a wheel install). The commit is read from
    the repository's files — no subprocess, works without git installed; only
    ``dirty`` runs ``git status``, and is ``None`` when it cannot. Never raises."""
    try:
        root = root or _PKG_ROOT
        dirs = _git_dirs(root)
        if dirs is None:
            return None
        gitdir, commondir = dirs
        head = (_read(os.path.join(gitdir, "HEAD")) or "").strip()
        out: dict = {}
        if head.startswith("ref:"):
            ref = head[len("ref:"):].strip()
            out["ref"] = ref
            sha = _resolve_ref(gitdir, commondir, ref)
        else:
            sha = head if _SHA.match(head) else None    # a detached HEAD
        out["commit"] = sha
        out["dirty"] = _git_dirty(root)
        return out
    except Exception as e:
        return {"commit": None, "error": f"{type(e).__name__}: {e}"}


# --- input files ----------------------------------------------------------------------
#
# A path in the journal says which file a session opened, not what was in it: the
# STEP a supplier sends next week has the same name. The content hash is what lets a
# review show the model was built from *this* revision of an input.

HASH_MAX_BYTES = 16 * 1024 ** 3        # past this, say so rather than read for minutes
_CHUNK = 1024 * 1024


def sidecar_step_file(sidecar) -> str | None:
    """The STEP file an ``ankusdrive.sidecar/1`` file names (``geometry.file``,
    relative to the sidecar), or None when the sidecar can't be read. Never raises."""
    import json
    try:
        with open(os.path.expanduser(sidecar), encoding="utf-8") as fh:
            name = json.load(fh)["geometry"]["file"]
    except Exception:
        return None
    if not isinstance(name, str) or not name:
        return None
    return name if os.path.isabs(name) else os.path.join(os.path.dirname(sidecar), name)


def file_digest(path: str) -> dict:
    """``{sha256: "sha256:<hex>", bytes}`` of the file at ``path``, streamed in 1 MiB
    chunks (memory stays flat for a 200 MB STEP; hashing runs at ~1 GB/s, against
    seconds to minutes for OCC to read the same file). ``{error}`` when it cannot be
    read, ``{bytes, skipped}`` past :data:`HASH_MAX_BYTES`. Never raises."""
    try:
        size = os.path.getsize(path)
        if size > HASH_MAX_BYTES:
            return {"bytes": size, "skipped": f"larger than {HASH_MAX_BYTES} bytes; "
                                              f"not hashed"}
        h = hashlib.sha256()
        n = 0
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_CHUNK)
                if not chunk:
                    break
                h.update(chunk)
                n += len(chunk)
        return {"sha256": "sha256:" + h.hexdigest(), "bytes": n}
    except OSError as e:
        return {"error": f"{type(e).__name__}: {e}"}


def _freecad_version(payload: dict) -> dict:
    """The worker's ``version`` result as ``{version, build, python, occt}``.

    FreeCAD reports its version as the raw ``App.Version()`` list — major, minor,
    patch, build string, then the git branch and hash. Flattened here, hash kept:
    two FreeCAD 1.1.0 builds from different commits are different FreeCADs. ``occt``
    is the OpenCASCADE kernel the build links (``Part.OCC_VERSION``): every boolean,
    fillet and STEP read is OCCT's, and the same FreeCAD version ships against
    different OCCT releases per platform and packager. A worker from before it was
    reported simply has no ``occt``."""
    out: dict = {}
    raw = payload.get("freecad")
    if isinstance(raw, dict):               # already flattened (a durable worker line, #458)
        return {k: str(raw[k]) for k in _FREECAD_KEYS if raw.get(k)}
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        out["version"] = ".".join(str(x) for x in raw[:3])
        rest = [str(x) for x in raw[3:] if x and str(x) != "Unknown"]
        if rest:
            out["build"] = rest[-1][:12] if len(rest[-1]) == 40 else rest[0]
    elif isinstance(raw, str):
        out["version"] = raw
    elif payload.get("version"):
        out["version"] = str(payload["version"])
    if payload.get("python"):
        out["python"] = str(payload["python"])
    if payload.get("occt"):
        out["occt"] = str(payload["occt"])
    return out


_FREECAD_KEYS = ("version", "build", "python", "occt")


def freecad_identity(version_info: Any = None, freecad: Any = None,
                     python: Any = None) -> dict | None:
    """A worker's FreeCAD identity from its boot info, as :func:`_freecad_version`
    flattens the live ``version`` result: ``{version, build, python}`` (#458).

    ``version_info`` is the ready line's ``version`` (the ``version`` method's own
    result); an older worker sends only ``freecad`` (``[major, minor, patch]``) and
    ``python`` (``[major, minor, micro]``), which give ``{version, python}``. ``None``
    when there is nothing to report."""
    if isinstance(version_info, dict) and version_info.get("freecad"):
        out = _freecad_version(version_info)
    else:
        payload: dict = {"freecad": freecad}
        if isinstance(python, (list, tuple)) and python:
            payload["python"] = ".".join(str(x) for x in python)
        elif isinstance(python, str):
            payload["python"] = python
        out = _freecad_version(payload)
    return out or None


def drift(recorded: dict, current: dict | None = None) -> list:
    """What differs between a recorded environment and this machine's, as a list of
    human-readable lines. Empty means the two agree on everything recorded.

    The audit question a replay answers is not "did it run" but "did it run the same
    way": a different solver version is not a failure, it is the finding."""
    cur = current if current is not None else {}
    lines = []
    if not cur:
        cur = {"env": header(), "solvers": {}}
        for name, rec in (recorded.get("solvers") or {}).items():
            cur["solvers"][name] = _redact(identify(name))
    for key in ("ankusdrive", "python", "substrate"):
        was, now = (recorded.get("env") or {}).get(key), (cur.get("env") or {}).get(key)
        if was is not None and now is not None and was != now:
            lines.append(f"{key}: recorded {was}, now {now}")
    was_fc = ((recorded.get("env") or {}).get("freecad") or {}).get("version")
    now_fc = ((cur.get("env") or {}).get("freecad") or {}).get("version")
    if was_fc and now_fc and was_fc != now_fc:
        lines.append(f"freecad: recorded {was_fc}, now {now_fc}")
    was_occ = ((recorded.get("env") or {}).get("freecad") or {}).get("occt")
    now_occ = ((cur.get("env") or {}).get("freecad") or {}).get("occt")
    if was_occ and now_occ and was_occ != now_occ:
        lines.append(f"occt: recorded {was_occ}, now {now_occ}")
    was_git = ((recorded.get("env") or {}).get("git") or {})
    now_git = ((cur.get("env") or {}).get("git") or {})
    if was_git.get("commit") and now_git.get("commit") and \
            was_git["commit"] != now_git["commit"]:
        lines.append(f"ankusdrive commit: recorded {was_git['commit'][:12]}, "
                     f"now {now_git['commit'][:12]}")
    for name, rec in sorted((recorded.get("solvers") or {}).items()):
        now = (cur.get("solvers") or {}).get(name) or {}
        if not now.get("available"):
            lines.append(f"solver {name}: recorded {rec.get('version') or 'unknown version'} "
                         f"at {rec.get('path') or rec.get('module')}, NOT AVAILABLE here")
            continue
        for key in ("version", "via", "path", "module"):
            was, got = rec.get(key), now.get(key)
            if was and got and was != got:
                lines.append(f"solver {name} {key}: recorded {was}, now {got}")
    return lines
