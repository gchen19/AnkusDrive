"""
Crash-safe + cross-process-safe sidecar writes (ankusdrive/atomic_io.py) and the
registry read-modify-write built on them (items.update_registry) — free, no LLM, no
key, no FreeCAD.

items.json is the part-number source of truth, and every PLM handler (items_new,
lifecycle_transition, lifecycle_apply_change, family_materialize) and
project.scaffold used to rewrite it with a plain open(path, "w") + json.dump. Two
failures followed, both pinned here against the real helpers the handlers now call:

  * a write that fails part way (an unserializable value, a crash, a full disk)
    truncated the registry — the atomic write must leave the OLD bytes intact and
    no temp file behind;
  * two workspaces (separate worker processes) doing read-modify-write at once lost
    updates and handed out duplicate part numbers — under the lock, N + N
    increments from two real processes must come out at exactly 2N, and N + N
    items_new-style allocations at 2N distinct part numbers in a valid registry.

Plus the lock's timeout (a wedged peer is an error naming the lock, never a hang)
and re-entrancy (a handler that already holds the lock does not wait on itself).

The processes are real (multiprocessing, spawn context — the start method Windows
uses — so the msvcrt path runs the same test on the Windows runner).

Run: python3 tests/test_atomic_io.py
"""
import json
import multiprocessing
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import atomic_io as A   # noqa: E402
from ankusdrive import items as I       # noqa: E402

_PASS = _FAIL = 0

# Enough rounds that two unlocked processes reliably interleave (measured: an
# unlocked run of this loop loses a large share of its increments), few enough
# to stay a fast-lane test.
N = 200


def _check(label, got, want):
    global _PASS, _FAIL
    if got == want:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}: got {got!r}, want {want!r}")


def _leftovers(d, keep):
    """Directory entries other than the expected ones (temp files a failed write
    would strand)."""
    return sorted(n for n in os.listdir(d) if n not in keep)


# --- child-process bodies (module level: spawn pickles them by name) ----------

def _increment(path, n, start):
    start.wait()
    for _ in range(n):
        def bump(obj):
            obj["count"] += 1
        A.locked_update_json(path, bump, timeout=60)


def _allocate(path, tag, n, start):
    start.wait()
    for i in range(n):
        def add(reg, iid=f"{tag}_{i}"):
            I.new_item(reg, iid)
        I.update_registry(path, add, create=True, timeout=60)


def _hold(path, held, release):
    with A.file_lock(path):
        held.set()
        release.wait(30)


# --- atomic writes ------------------------------------------------------------

def test_unserializable_value_leaves_the_old_registry_intact():
    print("test_unserializable_value_leaves_the_old_registry_intact")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        old = I.empty_registry()
        I.new_item(old, "bracket")
        A.atomic_write_json(path, old, indent=2, sort_keys=True)
        before = Path(path).read_bytes()

        bad = json.loads(before)
        # json.dump streams: this used to truncate the file and die with the
        # registry half-written, after the "items" key but before the value
        bad["items"]["bracket"]["metadata"] = {"mass": object()}
        try:
            A.atomic_write_json(path, bad, indent=2, sort_keys=True)
            raised = False
        except TypeError:
            raised = True
        _check("the serialization error still surfaces", raised, True)
        _check("the registry keeps its old bytes", Path(path).read_bytes(), before)
        _check("and still loads", I.load_registry(path)["items"]["bracket"]
               ["part_number"], "DP-001001")
        _check("no temp file is stranded", _leftovers(td, {"items.json"}), [])


def test_a_write_that_dies_mid_way_leaves_the_old_registry_intact():
    print("test_a_write_that_dies_mid_way_leaves_the_old_registry_intact")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        A.atomic_write_text(path, '{"old": true}')
        real_fsync = os.fsync

        def dying_fsync(fd):
            raise OSError(28, "No space left on device")
        os.fsync = dying_fsync
        try:
            A.atomic_write_text(path, '{"new": true, "padding": "' + "x" * 4096 + '"}')
            raised = False
        except OSError:
            raised = True
        finally:
            os.fsync = real_fsync
        _check("the failure surfaces", raised, True)
        _check("the target still holds the old content",
               Path(path).read_text(encoding="utf-8"), '{"old": true}')
        _check("no temp file is stranded", _leftovers(td, {"items.json"}), [])

        A.atomic_write_text(path, '{"new": true}')
        _check("a later write goes through",
               Path(path).read_text(encoding="utf-8"), '{"new": true}')


def test_bytes_are_platform_independent_and_mode_is_kept():
    print("test_bytes_are_platform_independent_and_mode_is_kept")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        A.atomic_write_json(path, {"a": [1, 2]}, indent=2)
        _check("no newline translation: the bytes are json.dumps's",
               Path(path).read_bytes(),
               json.dumps({"a": [1, 2]}, indent=2).encode("utf-8"))
        if os.name != "nt":
            os.chmod(path, 0o640)
            A.atomic_write_json(path, {"a": 3})
            _check("a rewrite keeps the file's mode bits",
                   oct(os.stat(path).st_mode & 0o777), oct(0o640))


def test_a_refused_mutation_writes_nothing():
    print("test_a_refused_mutation_writes_nothing")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        reg = I.empty_registry()
        I.new_item(reg, "bracket")
        A.atomic_write_json(path, reg, indent=2, sort_keys=True)
        before = Path(path).read_bytes()

        def dup(r):
            I.new_item(r, "pin")        # mutates in place ...
            I.new_item(r, "bracket")    # ... then is refused (duplicate id)
        try:
            I.update_registry(path, dup)
            raised = False
        except ValueError:
            raised = True
        _check("the refusal propagates", raised, True)
        _check("and the half-applied change was never written",
               Path(path).read_bytes(), before)

        missing = os.path.join(td, "nope.json")
        try:
            I.update_registry(missing, lambda r: None)
            raised = False
        except FileNotFoundError:
            raised = True
        _check("a missing registry without create= fails loudly", raised, True)
        _check("and is not created", os.path.exists(missing), False)
        pn = I.update_registry(missing, lambda r: I.new_item(r, "x")["items"]["x"]
                               ["part_number"], create=True)
        _check("create=True starts from an empty registry", pn, "DP-001001")


# --- the lock -----------------------------------------------------------------

def test_two_processes_incrementing_under_the_lock_lose_nothing():
    print("test_two_processes_incrementing_under_the_lock_lose_nothing")
    ctx = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "counter.json")
        A.atomic_write_json(path, {"count": 0})
        start = ctx.Event()
        procs = [ctx.Process(target=_increment, args=(path, N, start))
                 for _ in range(2)]
        for pr in procs:
            pr.start()
        start.set()
        for pr in procs:
            pr.join(120)
        _check("both processes finished cleanly",
               [pr.exitcode for pr in procs], [0, 0])
        _check(f"{N} + {N} read-increment-writes come out at exactly {2 * N}",
               json.loads(Path(path).read_text(encoding="utf-8"))["count"], 2 * N)


def test_two_processes_allocating_part_numbers_get_distinct_ones():
    print("test_two_processes_allocating_part_numbers_get_distinct_ones")
    ctx = multiprocessing.get_context("spawn")
    n = N // 4
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        start = ctx.Event()
        procs = [ctx.Process(target=_allocate, args=(path, tag, n, start))
                 for tag in ("ws1", "ws2")]
        for pr in procs:
            pr.start()
        start.set()
        for pr in procs:
            pr.join(120)
        _check("both processes finished cleanly",
               [pr.exitcode for pr in procs], [0, 0])
        reg = I.load_registry(path)     # raises if a write ever tore the file
        _check("the registry is valid", I.validate_registry(reg), [])
        _check("every item from both workspaces is there", len(reg["items"]), 2 * n)
        pns = [r["part_number"] for r in reg["items"].values()]
        _check("and every part number is distinct", len(set(pns)), 2 * n)
        _check("the counter advanced exactly once per item",
               reg["part_number_format"]["next"], 1001 + 2 * n)


def test_a_held_lock_times_out_with_a_clear_error():
    print("test_a_held_lock_times_out_with_a_clear_error")
    ctx = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        held, release = ctx.Event(), ctx.Event()
        holder = ctx.Process(target=_hold, args=(path, held, release))
        holder.start()
        try:
            _check("the other process took the lock", held.wait(60), True)
            t0 = time.monotonic()
            try:
                with A.file_lock(path, timeout=0.5):
                    pass
                err = None
            except A.LockTimeout as e:
                err = e
            waited = time.monotonic() - t0
            _check("a second process times out instead of hanging",
                   err is not None, True)
            _check("after roughly the timeout", 0.4 <= waited < 10, True)
            _check("and it is a TimeoutError a caller can catch",
                   isinstance(err, TimeoutError), True)
            _check("naming the lock file", A.lock_path(path) in str(err), True)
            _check("leaving the registry untouched", os.path.exists(path), False)
        finally:
            release.set()
            holder.join(60)
        with A.file_lock(path, timeout=5):
            pass
        _check("once released, the lock is free again", True, True)


def test_a_dead_holder_does_not_leave_a_stale_lock():
    print("test_a_dead_holder_does_not_leave_a_stale_lock")
    ctx = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        held, release = ctx.Event(), ctx.Event()
        holder = ctx.Process(target=_hold, args=(path, held, release))
        holder.start()
        held.wait(60)
        holder.kill()                  # dies holding it: no cleanup code runs
        holder.join(60)
        try:
            with A.file_lock(path, timeout=5):
                ok = True
        except A.LockTimeout:
            ok = False
        _check("the OS released a killed holder's lock", ok, True)


def test_the_lock_is_reentrant_within_a_thread():
    print("test_the_lock_is_reentrant_within_a_thread")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "items.json")
        with A.file_lock(path, timeout=1):
            # e.g. family_materialize holding the registry while a recipe handler
            # it dispatches to takes it again: must not wait on itself
            try:
                pn = I.update_registry(
                    path, lambda r: I.new_item(r, "a")["items"]["a"]["part_number"],
                    create=True, timeout=1)
            except A.LockTimeout:
                pn = None
        _check("a nested update under the held lock goes through", pn, "DP-001001")


def main():
    print("== atomic sidecar writes + cross-process registry lock "
          "— no API, no FreeCAD ==")
    for t in (test_unserializable_value_leaves_the_old_registry_intact,
              test_a_write_that_dies_mid_way_leaves_the_old_registry_intact,
              test_bytes_are_platform_independent_and_mode_is_kept,
              test_a_refused_mutation_writes_nothing,
              test_two_processes_incrementing_under_the_lock_lose_nothing,
              test_two_processes_allocating_part_numbers_get_distinct_ones,
              test_a_held_lock_times_out_with_a_clear_error,
              test_a_dead_holder_does_not_leave_a_stale_lock,
              test_the_lock_is_reentrant_within_a_thread):
        try:
            t()
        except Exception as e:
            global _FAIL
            _FAIL += 1
            import traceback
            print(f"  FAIL {t.__name__}: {e}")
            traceback.print_exc()
    print(f"\n== {_PASS}/{_PASS + _FAIL} checks passed "
          f"({'OK' if not _FAIL else str(_FAIL) + ' FAILED'}) ==")
    sys.exit(1 if _FAIL else 0)


if __name__ == "__main__":
    main()
