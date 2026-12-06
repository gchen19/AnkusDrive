"""What a worker call may leave behind: rollback on failure, and a failed recompute
reported as a failure.

The journal, ``session_transcript`` and the provenance a saved ``.FCStd`` carries
(``fcstd_provenance``) all treat a failed call as one that changed nothing: it is left
out of the record, or kept as a comment and not replayed. That is only true if the
worker makes it true. Handlers raise wherever they find a problem, often after they
have already added an object, registered a handle and hidden its inputs —
``boolean_op(strict=True)`` raises after building the Cut, ``pocket``/``hole`` strict
after the feature joined the Body and moved its Tip. Left in place, the next call
builds on state the record never mentions, and a replay of the record builds a
different part.

So the dispatcher (``worker._dispatch``) snapshots before a call that can change a
document, and when the call raises it puts back:

* **objects** created during the call, removed from every document that was open
  before it (taken out of their Body/Part first, so a Body's Tip is not left dangling);
* **documents** the call opened, closed; the active document restored;
* each pre-existing **Body's Tip**, and the **visibility** of pre-existing objects;
* the **handle registry** and its per-prefix counters (so the next handle gets the
  name it would have had: a replay without the failed call names it the same), and
  the other per-handle registries.

What is rolled back is reported in the error (``rolled_back`` in the payload, and a
one-line summary appended to the message, which is what the journal records).

Not restored: a property a handler had already changed on an object that existed
before the call. That is not observable without a per-property diff of the whole
document on every call. ``set_property`` and ``transform`` validate their arguments
before they write; ``transaction_open`` / ``transaction_abort`` is the tool for undoing
edits to existing objects.

**A failed recompute is a failure.** FreeCAD records a kernel failure on the object —
``State`` gains ``Invalid`` (or ``Error``), and the Shape stays null or stale — and
``doc.recompute()`` does not raise. A handler that then reads ``Shape.Volume`` (0.0 for
a null shape) reports a boolean that never happened as a success. After a successful
return the dispatcher looks at the objects the call CREATED, in documents open before
it, and fails the call (then rolls it back) if one of them is a shape-bearing
``Part::Feature`` in ``Invalid``/``Error``. Deliberately narrow:

* created objects only — an edit to a sketch legitimately invalidates the features
  built on it while the agent iterates, and those are not this call's result;
* not sketches (``Part::Part2DObject``): a conflicting constraint is reported by
  ``close_sketch``, not an error of the call that added it;
* the State, not the Shape: an empty or null result is a legitimate answer in places
  (an annihilated cut is warned about, an empty ``common`` is a clearance check's
  pass), and FreeCAD distinguishes the kernel failing from the kernel answering
  "nothing" only through the State.

Which methods are covered: every handler except the ``READ_ONLY`` class of
``tool_annotations`` (they change nothing a rollback could restore, and skipping the
snapshot keeps reads cheap) and the document / undo-stack plumbing in ``PLUMBING``,
which acts on whole documents and the transaction stack rather than on objects.
Handlers in ``STATE_GUARD_OPT_OUT`` are rolled back on failure but skip the State
check.

Pure stdlib and FreeCAD-free: the decisions live here so the fast lane can test them;
``worker.py`` does the FreeCAD reads and writes.
"""
from __future__ import annotations

from ankusdrive.tool_annotations import READ_ONLY

# Whole-document and undo-stack operations. A snapshot of object names cannot describe
# what they do (open/close/switch a document, commit or undo a transaction), and
# "removing the objects this call created" would fight transaction_abort's own undo.
PLUMBING = frozenset({
    "new_document", "open_document", "close_document", "set_active_document",
    "transaction_open", "transaction_commit", "transaction_abort",
})

# Rolled back on failure like everything else, but their created objects are not held
# to the State check: run_script's code is the caller's, and the objects it makes are
# whatever the caller meant them to be (a deliberately broken model included).
STATE_GUARD_OPT_OUT = frozenset({"run_script"})

FAILED_STATES = ("Invalid", "Error")


def guarded(method: str) -> bool:
    """Does a call to ``method`` get the snapshot (rollback on failure)?"""
    return method not in READ_ONLY and method not in PLUMBING


def state_checked(method: str) -> bool:
    """Is a successful call to ``method`` held to the failed-recompute check?"""
    return guarded(method) and method not in STATE_GUARD_OPT_OUT


def failed_states(state) -> list:
    """The entries of a FreeCAD ``State`` list that mean its last recompute failed."""
    return [s for s in (state or ()) if s in FAILED_STATES]


def created(before: dict, after: dict) -> dict:
    """Objects created during a call, per document: ``{doc: [name, ...]}`` in creation
    order. ``before``/``after`` map document name -> object names (``after`` in
    ``doc.Objects`` order). Only documents open before the call are compared — a
    document the call opened is reported by :func:`opened` instead."""
    out = {}
    for doc, names in after.items():
        if doc not in before:
            continue
        seen = before[doc]
        new = [n for n in names if n not in seen]
        if new:
            out[doc] = new
    return out


def opened(before: dict, after: dict) -> list:
    """Documents open after the call that were not open before it, sorted."""
    return sorted(d for d in after if d not in before)


def summary(report: dict) -> str:
    """One line for the error message: what the rollback undid. '' when nothing."""
    parts = []
    objs = report.get("removed_objects") or []
    if objs:
        parts.append("removed " + ", ".join(
            f"{o['name']} ({o['type']}) from {o['doc']}" for o in objs))
    if report.get("closed_documents"):
        parts.append("closed document(s) " + ", ".join(report["closed_documents"]))
    if report.get("handles_dropped"):
        parts.append("dropped handle(s) " + ", ".join(report["handles_dropped"]))
    if report.get("tips_restored"):
        parts.append("restored Tip of " + ", ".join(
            f"{t['body']}" for t in report["tips_restored"]))
    if report.get("visibility_restored"):
        parts.append("restored visibility of " + ", ".join(
            v["name"] for v in report["visibility_restored"]))
    if report.get("active_document"):
        parts.append(f"re-activated {report['active_document']}")
    if report.get("errors"):
        parts.append("could not undo: " + "; ".join(report["errors"]))
    return "; ".join(parts)


def state_failure_message(method: str, bad: list) -> str:
    """The error for a call that returned while an object it created failed to
    recompute. ``bad`` is ``[{doc, name, type, state, status}]``."""
    rows = []
    for b in bad:
        row = f"{b['name']} ({b['type']}) in {b['doc']} is in State {b['state']}"
        if b.get("status"):
            row += f": {b['status']}"
        rows.append(row)
    return (f"{method}: the result failed to recompute — " + "; ".join(rows)
            + ". Its Shape is null or stale, so the numbers the call would have "
              "returned describe nothing that was built.")
