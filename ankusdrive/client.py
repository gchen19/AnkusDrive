"""
AnkusDrive host-side client — spawns `freecadcmd worker.py`, talks to it over
stdin/stdout using newline-delimited JSON.

Usage:
    with Worker() as w:
        w.call("new_document", name="part")
        box = w.call("add_primitive", kind="box", w=10, d=20, h=5)
        print(box["volume"])
"""
import glob
import json
import os
import platform
import shutil
import signal
import subprocess
import threading
from contextvars import ContextVar
from pathlib import Path

from . import install_kind as _install_kind
from . import _workspace


# The console binary is `freecadcmd` on POSIX and `freecadcmd.exe` / `FreeCADCmd.exe`
# on Windows. `shutil.which` (below) tries every name against PATH (honoring Windows
# PATHEXT), so these names are also what we look for by name; the per-OS lists here are
# the fallback fixed/globbed install locations when the binary isn't on PATH.
_FREECADCMD_NAMES = ("freecadcmd", "FreeCADCmd", "freecad.cmd")

# Per-OS default install locations, most-preferred first. Windows and Linux entries may
# contain glob wildcards (versioned dirs like ``FreeCAD 1.1``); macOS is a fixed bundle
# path. Resolution: ANKUSDRIVE_FREECADCMD env → PATH (any name) → these globbed candidates.
_DEFAULT_FREECADCMD_CANDIDATES = {
    "Darwin": (
        "/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd",
    ),
    "Linux": (
        "/usr/bin/freecadcmd",
        "/usr/local/bin/freecadcmd",
        "/snap/bin/freecad.cmd",
        # Extracted AppImage (issue #280). Ubuntu 24.04 dropped FreeCAD from universe
        # and neither snap nor flatpak works in a container (no snapd, no FUSE), so
        # `--appimage-extract` is THE install path there — see
        # scripts/install-freecad-appimage.sh, which unpacks into exactly these
        # prefixes. Probing the extracted tree directly makes that script's symlink
        # step optional (and rescues a hand-extracted AppImage nobody symlinked).
        # The glob also covers version-suffixed prefixes (freecad-1.1.3), newest last.
        "/opt/freecad/squashfs-root/usr/bin/freecadcmd",
        "/opt/freecad*/squashfs-root/usr/bin/freecadcmd",
        os.path.expanduser("~/.local/opt/freecad*/squashfs-root/usr/bin/freecadcmd"),
        # AppImage extractions / manual installs commonly land here. Stays LAST (=
        # highest preference, the list is probed in reverse) so adding the prefixes
        # above cannot demote an install a user already resolved through ~/.local/bin.
        os.path.expanduser("~/.local/bin/freecadcmd"),
    ),
    "Windows": (
        # Program Files installer layout, version-globbed (FreeCAD 1.1, 1.0, 0.21, …).
        r"C:\Program Files\FreeCAD *\bin\freecadcmd.exe",
        r"C:\Program Files\FreeCAD*\bin\freecadcmd.exe",
        r"C:\Program Files (x86)\FreeCAD *\bin\freecadcmd.exe",
        # Per-user install (winget / "install for me only").
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\FreeCAD *\bin\freecadcmd.exe"),
    ),
}


def _freecadcmd_candidates():
    """Every default install-location candidate for this OS, glob-expanded and
    sorted newest-version-last so the highest version wins. Pure lookup — the
    caller filters for existence."""
    out = []
    for pat in _DEFAULT_FREECADCMD_CANDIDATES.get(platform.system(), ()):
        if any(ch in pat for ch in "*?["):
            out.extend(sorted(glob.glob(pat)))   # e.g. FreeCAD 1.0 < FreeCAD 1.1
        else:
            out.append(pat)
    # Overlapping globs (``FreeCAD *`` and ``FreeCAD*``) can name the same install;
    # order-preserving dedup so we don't probe/report a path twice.
    return list(dict.fromkeys(out))


def _resolve_freecadcmd():
    # env override -> config file (~/.config/ankusdrive/config.toml `freecadcmd`;
    # the persistent layer MCP hosts' minimal env can't strip, issue #199)
    from ankusdrive import config as _config
    if explicit := _config.get("ANKUSDRIVE_FREECADCMD"):
        return explicit
    for name in _FREECADCMD_NAMES:
        if found := shutil.which(name):     # PATH lookup (Windows PATHEXT-aware)
            return found
    candidates = _freecadcmd_candidates()
    for p in reversed(candidates):          # highest globbed version first
        if os.path.isfile(p):
            return p
    # Nothing resolved: return a best-effort placeholder so the eventual Popen
    # error names a plausible path. Prefer the last (newest) glob candidate if the
    # OS had any pattern, else the bare binary name (which surfaces a clean
    # "not found" rather than a wrong-OS path).
    return candidates[-1] if candidates else _FREECADCMD_NAMES[0]


FREECADCMD = _resolve_freecadcmd()
WORKER_SCRIPT = str(Path(__file__).resolve().parent / "worker.py")


class WorkerError(Exception):
    def __init__(self, payload):
        self.type = payload.get("type", "Unknown")
        self.remote_message = payload.get("message", "")
        self.remote_traceback = payload.get("traceback", "")
        # What the worker's dispatcher put back after the failure (call_guard), and
        # the objects whose recompute failed when that was the failure. None when the
        # call left nothing to undo / failed for another reason.
        self.rolled_back = payload.get("rolled_back")
        self.failed_objects = payload.get("failed_objects")
        super().__init__(f"{self.type}: {self.remote_message}")


class WorkerDied(RuntimeError):
    pass


class WorkerLost(WorkerDied):
    """A request was SENT and no trustworthy reply came back: the worker timed out,
    answered out of turn, wrote junk on stdout, or died mid-call. Two things follow,
    and the message says both:

    * the call's **outcome is unknown**. The worker may have run it, partly or fully
      (a file written, a feature added) — a timeout only means the host stopped
      waiting. ``outcome_unknown`` is the marker the session journal keys on to record
      the call as neither ok nor failed (``journal.record``, ``ok: None``).
    * the worker is **gone**. Its stdout can no longer be trusted to pair replies with
      requests (a late reply would be read as the next call's), so the Worker is
      poisoned and its process tree killed; every document, unsaved change and handle
      it held is lost. Reusing it is refused; the MCP server drops it from the pool and
      the next call spawns a fresh one (``mcp_server._call``).
    """
    outcome_unknown = True


class WorkerTimeout(WorkerLost, TimeoutError):
    """No reply within ``_timeout``. Also a ``TimeoutError``, which is what callers
    caught before this class existed (``tests/test_merge_modal_gate.py``)."""


class WorkerDesync(WorkerLost):
    """The reply did not belong to the request (``id mismatch``) or was not JSON."""


# Execution-order hook (#407's ``seq``). Concurrent tool calls on one workspace queue
# on the Worker's _call_lock, so the order they START in (when the journal used to
# number them) is not the order the worker RUNS them in. A caller that needs the true
# order sets this to a callable; call() invokes it with the Worker while holding
# _call_lock, immediately before the request is written, so whatever it records is
# ordered exactly as the worker executes. A ContextVar so it reaches only the calls
# made by the tool invocation that set it (the journal sets it per call,
# journal.wrap); default None costs one lookup. A hook that raises is ignored.
on_execute: ContextVar = ContextVar("ankusdrive_on_execute", default=None)

# Geometry hook (geometry_fp). A successful mutating call's reply may carry, beside its
# result, fingerprints of the shapes it built or changed; call() hands them to this
# callable, set the same per-invocation way as on_execute (the journal keeps them on the
# call's entry; a replay Session compares them). A hook that raises is ignored.
on_geometry: ContextVar = ContextVar("ankusdrive_on_geometry", default=None)


class Worker:
    def __init__(
        self,
        freecadcmd=FREECADCMD,
        worker_script=WORKER_SCRIPT,
        capture_stderr=False,
        boot_timeout=15.0,
    ):
        self._stderr_buf = []
        stderr_dest = subprocess.PIPE if capture_stderr else subprocess.DEVNULL
        # start_new_session=True (POSIX) puts freecadcmd in its own session/process
        # group, so external renderer subprocesses it spawns (povray, luxcoreconsole,
        # …) inherit that group. Orphaning on worker death does NOT change a process's
        # group, so shutdown() can still sweep them with a single group kill — without
        # it, a render in flight when the worker dies leaks a 100%-CPU orphan.
        #
        # Windows has no process groups/sessions in the POSIX sense; the equivalent is
        # CREATE_NEW_PROCESS_GROUP so freecadcmd roots a new group, and _reap_tree()
        # sweeps the tree with `taskkill /T` on shutdown (see below). Without it a
        # renderer in flight when the worker dies is orphaned exactly as on POSIX.
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
        self.proc = subprocess.Popen(
            [freecadcmd, worker_script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_dest,
            bufsize=1,
            text=True,
            start_new_session=(os.name == "posix"),
            creationflags=creationflags,
            # The worker runs under FreeCAD's Python, whose sys.prefix says nothing
            # about how AnkusDrive was installed; hand it the host's answer so the
            # install hints it builds match (#347).
            # It also gets the location of the host's ankusdrive_analysis, so both
            # sides use the same copy (#573, ankusdrive/_workspace.py).
            env={**_install_kind.worker_env(), **_workspace.worker_env_additions()},
        )
        # The session leader's PGID equals its PID; capture it now so we can group-kill
        # later even after self.proc has been reaped (getpgid would then fail). On
        # Windows there is no PGID — _reap_tree() keys off self.proc.pid directly.
        self._pgid = self.proc.pid if os.name == "posix" else None
        if capture_stderr:
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr, daemon=True,
            )
            self._stderr_thread.start()

        self._id = 0
        # Serializes call(): the worker loop is strictly one request → one
        # response, so two host threads must never interleave stdin writes /
        # stdout readline()s on the same process (that races the id/response
        # pairing → "id mismatch" / WorkerDied). mcp 2.x's MCPServer runs sync
        # tools in an anyio thread pool, so concurrent tool calls land here in
        # parallel (#516); this lock makes each call atomic without making the
        # worker multi-threaded.
        self._call_lock = threading.Lock()
        # Set (to the reason) once a call lost sync with the worker (WorkerLost): the
        # process is killed and every later call() refuses, so a stale reply can never
        # be paired with a new request.
        self._poisoned = None

        ready = self._read_response(timeout=boot_timeout)
        if not ready.get("ready"):
            raise WorkerDied(f"worker did not report ready, got: {ready!r}")
        self.freecad_version = ready.get("freecad")
        # FreeCAD's embedded interpreter, [major, minor, micro]; None from an older worker.
        self.worker_python = ready.get("python")
        # The worker's `version` result ({freecad: full App.Version(), python}), sent
        # with the ready line (#458); None from an older worker.
        self.version_info = ready.get("version")

    def _drain_stderr(self):
        for line in self.proc.stderr:
            self._stderr_buf.append(line)

    def get_stderr(self):
        return "".join(self._stderr_buf)

    def _read_response(self, timeout=None):
        if timeout is None:
            line = self.proc.stdout.readline()
        else:
            result_holder = {}

            def _read():
                result_holder["line"] = self.proc.stdout.readline()

            t = threading.Thread(target=_read, daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                raise TimeoutError(f"no response within {timeout}s")
            line = result_holder["line"]

        if not line:
            raise WorkerDied("worker closed stdout (process likely died)")
        try:
            return json.loads(line)
        except json.JSONDecodeError as e:
            raise WorkerDied(f"non-JSON on stdout (stdio hygiene broken): {line!r}") from e

    @property
    def poisoned(self):
        """True once a call lost sync with this worker; it is dead and unusable."""
        return self._poisoned is not None

    def _lose(self, cls, method, what):
        """Poison this Worker, kill its process tree, and return the ``cls`` (a
        WorkerLost) to raise. Called with _call_lock held, so no other call can be
        mid-flight on it. Killing — not just abandoning — the worker is the point:
        left alive it keeps computing the lost call, and its eventual reply would be
        read as the answer to whatever is asked next (#516's id mismatch), while the
        reader thread _read_response leaked stays blocked on the same stdout and
        swallows the reply after that. Once the process dies that thread reads EOF
        and ends."""
        self._poisoned = f"{method!r}: {what}"
        # The tree first, while the leader still roots it (Windows' taskkill /T walks
        # from the live parent; POSIX killpg takes the leader too), then the leader.
        self._reap_group()
        try:
            self.proc.kill()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5.0)
        except (subprocess.TimeoutExpired, OSError):
            pass
        return cls(
            f"worker call {method!r} {what}. Its outcome is UNKNOWN: it may have run, "
            f"partly or fully, and any file it was writing may or may not exist. The "
            f"worker (pid {self.proc.pid}) was killed because its replies can no longer "
            f"be trusted, so every document, unsaved change and handle in this "
            f"workspace is lost. The next call starts a fresh, empty worker: re-open or "
            f"rebuild the model and check any file the call was to write before "
            f"relying on it.")

    def call(self, _method, _timeout=120.0, **params):
        # _method/_timeout are underscored (like the worker protocol's reserved
        # keys) so a tool param of the same name — e.g. tolerance_stackup(method=)
        # — rides through **params without colliding with the positional arg.
        #
        # Held for the whole write→read round-trip so concurrent callers of one
        # Worker are serialized (see _call_lock in __init__). Distinct Workers —
        # e.g. one per MCP workspace — hold distinct locks and still run in
        # parallel; only same-process calls contend.
        with self._call_lock:
            if self._poisoned is not None:
                # Not sent: this call's outcome is known (it never ran), so a plain
                # WorkerDied, not a WorkerLost. Queued behind the call that lost sync.
                raise WorkerDied(
                    f"worker was killed after call {self._poisoned}; {_method!r} was "
                    f"not sent. Its documents and handles are gone; the next call gets "
                    f"a fresh worker.")
            if self.proc.poll() is not None:
                raise WorkerDied(f"worker exited with code {self.proc.returncode}")
            self._id += 1
            mid = f"r{self._id}"
            hook = on_execute.get()
            if hook is not None:
                try:
                    hook(self)
                except Exception:          # an observer must never break the call
                    pass
            req = {"id": mid, "method": _method, "params": params}
            try:
                self.proc.stdin.write(json.dumps(req) + "\n")
                self.proc.stdin.flush()
            except BrokenPipeError as e:
                raise WorkerDied("worker stdin closed") from e

            # From here the request is out: any failure to get ITS reply leaves the
            # outcome unknown and the pipe unusable (WorkerLost, see _lose).
            try:
                resp = self._read_response(timeout=_timeout)
            except TimeoutError:
                raise self._lose(WorkerTimeout, _method,
                                 f"got no reply within {_timeout}s") from None
            except WorkerDied as e:
                # junk on stdout (a stray print) desyncs the pairing; EOF means the
                # worker died mid-call — either way the reply is lost
                junk = isinstance(e.__cause__, json.JSONDecodeError)
                raise self._lose(WorkerDesync if junk else WorkerLost,
                                 _method, f"lost its reply ({e})") from e
            if resp.get("id") != mid:
                raise self._lose(WorkerDesync, _method,
                                 f"got a reply out of turn (id mismatch: expected {mid}, "
                                 f"got {resp.get('id')!r})")
            if "error" in resp:
                raise WorkerError(resp["error"])
            if "geometry" in resp:
                hook = on_geometry.get()
                if hook is not None:
                    try:
                        hook(resp["geometry"])
                    except Exception:      # an observer must never break the call
                        pass
            return resp["result"]

    def _reap_group(self):
        """Kill the worker's whole process tree, sweeping any renderer subprocesses it
        spawned and left behind (e.g. an async render still running when the worker
        exited). Safe to call repeatedly; a no-op if the tree is already gone. Run AFTER
        the worker leader itself is gone. POSIX uses a single group SIGKILL; Windows has
        no process groups, so it walks the tree with `taskkill /T /F`."""
        if os.name == "nt":
            self._reap_tree_windows()
            return
        if self._pgid is None:
            return
        try:
            os.killpg(self._pgid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass  # group already empty, or not permitted — nothing to clean

    def _reap_tree_windows(self):
        """Windows counterpart of the POSIX group-kill: `taskkill /PID <pid> /T /F`
        terminates the worker and every descendant it spawned (/T = tree), forcefully
        (/F). Best-effort — if the tree is already gone taskkill exits non-zero, which
        we swallow. Uses the captured pid so it works even after self.proc is reaped."""
        try:
            subprocess.run(
                ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except (OSError, ValueError):
            pass  # taskkill missing (unlikely) or pid unusable — nothing we can do

    def shutdown(self, timeout=5.0):
        if self.proc.poll() is not None:
            self._reap_group()                       # leader gone; sweep stragglers
            return
        try:
            self.proc.stdin.write(json.dumps({"id": "shutdown", "method": "shutdown"}) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        finally:
            # The worker exits without reaping renderer children it launched in
            # background threads; sweep the process group so none are orphaned.
            self._reap_group()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.shutdown()
