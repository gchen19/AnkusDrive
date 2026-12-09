"""
Crash-safe, cross-process-safe writes for the PLM sidecars (items.json and the
records that hang off it).

items.json is the source of truth for part numbers: `part_number_format.next` is the
only thing that stops two items being handed the same number. Every writer used to do
a plain ``open(path, "w")`` + ``json.dump`` read-modify-write, which fails two ways:

  * **a crash mid-write truncates the file.** ``open(..., "w")`` empties it first,
    so a worker killed (or a disk filled, or a value that will not serialize)
    between the truncate and the last byte leaves a half-written or EMPTY registry —
    every part number gone, and the next ``load_registry`` raises;
  * **two workspaces race.** Each MCP workspace is its own worker process. Two of
    them calling ``items_new`` at once both read ``next = 1003``, both allocate
    DP-001003, and the second write silently drops the first item — a duplicate part
    number AND a lost update, with nothing on screen.

This module is the one fix for both, pure Python (no FreeCAD), so the worker
handlers, ``project.scaffold`` and any host script share it:

  * :func:`atomic_write_bytes` / :func:`atomic_write_text` / :func:`atomic_write_json`
    — write a temp file IN THE SAME DIRECTORY, flush + fsync it, then
    ``os.replace`` it over the target. A reader (or a crash) sees the old file or
    the new one, never a mix; JSON is serialized to a string BEFORE anything is
    opened, so an unserializable value never touches the disk at all. Bytes are
    written verbatim (no newline translation), so the same registry has the same
    bytes on Windows and POSIX.
  * :func:`file_lock` — an advisory, exclusive, cross-process lock on a sidecar
    ``<path>.lock`` (``fcntl.flock`` on POSIX, ``msvcrt.locking`` on Windows), with
    a timeout that raises :class:`LockTimeout` naming the file rather than hanging.
    It is an OS lock, not a "lock file exists" flag, so a process that dies holding
    it releases it — there is no stale lock to clean up. The lock file itself is
    left in place (deleting it would let two processes lock two different inodes).
  * :func:`locked_update_json` — the read-modify-write under that lock, written back
    atomically. ``items.update_registry`` is this, specialised to the registry.

solvers.stage_runner's ``tmp`` + ``os.replace`` is the same idea for a different
file (a staged runner script); this is the general form, with fsync and a lock.
"""
import contextlib
import json
import os
import secrets
import stat
import threading
import time

# How long a writer waits for another process's registry update before giving up.
# A registry read-modify-write takes milliseconds; the long holder is
# family_materialize, which keeps the lock across a whole family's geometry so its
# part numbers cannot interleave with another workspace's. Thirty seconds lets a
# small family finish and still turns a wedged peer into an error, not a hang.
DEFAULT_LOCK_TIMEOUT = 30.0

_POLL_S = 0.05

# Windows refuses os.replace onto a file another process has open without
# FILE_SHARE_DELETE — which is every plain Python open(), so an unlocked reader
# (load_registry) holding items.json for a moment makes the replace fail. Retry
# briefly; a reader's open is milliseconds.
_REPLACE_RETRY_S = 2.0


class LockTimeout(TimeoutError):
    """Another process held the sidecar lock for longer than the timeout."""


def lock_path(path):
    """The lock file that guards ``path``: ``<path>.lock``, beside it."""
    return os.fspath(path) + ".lock"


# --- atomic writes ----------------------------------------------------------

def _fsync_dir(d):
    """Persist the directory entry the replace just changed (POSIX). Without it a
    power cut after os.replace can still come back with the OLD name pointing at
    the old inode. Windows has no directory fsync; NTFS journals the rename."""
    if os.name == "nt":
        return
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _replace(src, dst):
    deadline = time.monotonic() + _REPLACE_RETRY_S
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= deadline:
                raise
            time.sleep(_POLL_S)


def atomic_write_bytes(path, data):
    """Replace ``path`` with ``data`` atomically: the file holds either its old
    content or ``data``, never a prefix of it, whatever happens mid-write.

    The temp file is created beside the target (``os.replace`` is only atomic
    within one filesystem) with the usual umask-derived mode, and takes over the
    target's mode bits when the target already exists, so a registry does not turn
    0600 just because it was rewritten."""
    path = os.fspath(path)
    d = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(d, f".{os.path.basename(path)}.{os.getpid()}."
                          f"{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                 | getattr(os, "O_BINARY", 0), 0o666)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
        except OSError:
            pass                     # no target yet (or no chmod): keep the umask mode
        _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(d)


def atomic_write_text(path, text, encoding="utf-8"):
    """:func:`atomic_write_bytes` for text. No newline translation: ``\\n`` stays
    ``\\n`` on every platform, so a sidecar committed from Windows does not diff
    line-for-line against the same one written on Linux."""
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path, obj, **dumps_kwargs):
    """Serialize ``obj`` with ``json.dumps(**dumps_kwargs)`` FIRST, then write it
    atomically. An unserializable value raises before the target is touched — the
    failure that used to leave ``json.dump`` halfway through a truncated file."""
    atomic_write_text(path, json.dumps(obj, **dumps_kwargs))


# --- the cross-process lock -------------------------------------------------

def _os_try_lock(fd):
    """One non-blocking attempt at the OS lock. True on success."""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    except OSError as e:
        import errno
        if e.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            return False
        raise
    return True


def _os_unlock(fd):
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        with contextlib.suppress(OSError):
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl
    with contextlib.suppress(OSError):
        fcntl.flock(fd, fcntl.LOCK_UN)


# Per-process bookkeeping so the lock is RE-ENTRANT within one thread and
# serialises threads within one process. Without it a handler that holds the
# registry lock and calls into code that takes it again would wait on ITSELF:
# flock (Linux) and msvcrt.locking (Windows) both treat a second descriptor in the
# same process as a different owner.
_held = {}
_held_guard = threading.Lock()


class _Held:
    __slots__ = ("rlock", "depth", "fd")

    def __init__(self):
        self.rlock = threading.RLock()
        self.depth = 0
        self.fd = None


@contextlib.contextmanager
def file_lock(path, timeout=DEFAULT_LOCK_TIMEOUT):
    """Hold an exclusive advisory lock guarding ``path`` for the ``with`` body.

    Every writer of a shared sidecar takes this around its read-modify-write, so the
    read it bases its change on is still the current content when it writes. The
    lock lives on ``<path>.lock`` (created if absent, never deleted), not on the data
    file, because the data file is REPLACED by every write — a lock on the old inode
    would guard nothing.

    Raises :class:`LockTimeout` after ``timeout`` seconds (None waits forever)."""
    lp = os.path.abspath(lock_path(path))
    deadline = None if timeout is None else time.monotonic() + float(timeout)
    with _held_guard:
        h = _held.setdefault(os.path.normcase(lp), _Held())
    remaining = -1 if deadline is None else max(0.0, deadline - time.monotonic())
    if not h.rlock.acquire(timeout=remaining):
        raise LockTimeout(
            f"timed out after {timeout}s waiting for another thread holding {lp}")
    try:
        if h.depth == 0:
            fd = os.open(lp, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0),
                         0o666)
            try:
                while not _os_try_lock(fd):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise LockTimeout(
                            f"timed out after {timeout}s waiting for {lp}: another "
                            f"process (a second workspace or worker) is updating "
                            f"{os.fspath(path)!r}. Retry once it finishes; if none "
                            f"is running, nothing holds the lock and this is a bug.")
                    time.sleep(_POLL_S)
            except BaseException:
                os.close(fd)
                raise
            h.fd = fd
        h.depth += 1
        try:
            yield lp
        finally:
            h.depth -= 1
            if h.depth == 0:
                fd, h.fd = h.fd, None
                _os_unlock(fd)
                os.close(fd)
    finally:
        h.rlock.release()


def locked_update_json(path, mutate, *, load=None, default=None,
                       timeout=DEFAULT_LOCK_TIMEOUT, **dumps_kwargs):
    """Read-modify-write a JSON sidecar under :func:`file_lock`, written back with
    :func:`atomic_write_json`.

    ``mutate(obj)`` changes ``obj`` in place and returns whatever the caller wants
    back. If it raises, nothing is written — the file keeps its old content and the
    exception propagates. ``load(path)`` reads the current content (default
    ``json.load``); when ``path`` does not exist, ``default()`` supplies the initial
    object, or FileNotFoundError is raised if no default was given.

    Returns ``mutate``'s return value."""
    with file_lock(path, timeout=timeout):
        if os.path.exists(path):
            if load is not None:
                obj = load(path)
            else:
                with open(path, encoding="utf-8") as f:
                    obj = json.load(f)
        elif default is not None:
            obj = default()
        else:
            raise FileNotFoundError(path)
        result = mutate(obj)
        atomic_write_json(path, obj, **dumps_kwargs)
    return result
