"""Why a model change was made, and which requirements it serves.

The journal records what an agent did, call by call, but not why: a reviewer reading
``pocket(depth=4.2)`` in a transcript cannot tell a requirement from a guess. This is
the record of the why, written by the agent as it works:

    note_rationale("Clear the M6 head; wall stays >= 2 mm", req_ids=["REQ-12"])
    pocket(...)

The note is journaled like any call, and the journal attaches it to the **next
successful model change in the same workspace** (:func:`explains`) as that entry's
``rationale``: ``{text, req_ids, noted_at}``, ``noted_at`` being the note's own
``seq``. It then rides everywhere the entry goes: the durable journal and its ledger,
the ``.FCStd`` provenance record (``fcstd_provenance``), and the replay script, where
it is a comment above the step it explains (``replay.export``).

Rules, so the record says exactly what happened:

* a note waits through reads and failed calls — it explains a change that happened,
  not an attempt that rolled back;
* a second note before any change replaces the first as the pending one; the first
  stays in the journal, and the replay script keeps it as a comment where it was made;
* ``handle=`` makes the note about an existing object instead of the next change: it
  attaches to nothing and sits in the script where it was made;
* plumbing (workspace, transaction, handle bookkeeping, job fetches) is not a change.

One tool rather than ``rationale`` / ``req_ids`` parameters on every mutating tool:
two optional parameters on each of the 73 mutating tools in the Claude Desktop bundle
cost ~18k characters of ``tools/list`` (over its 140k budget,
``tests/test_toolsets_budget.py``) and ~35k on a full install, on every session,
whether or not it ever records a reason. ``note_rationale`` lives in the ``intent``
family and costs one tool definition.

Pure stdlib and FreeCAD-free.
"""
from __future__ import annotations

import re
import textwrap

from ankusdrive.tool_annotations import READ_ONLY

TOOL = "note_rationale"
MAX_TEXT = 2000
MAX_IDS = 32
# REQ-12, SRS-4.2.1, ACME/PRD#7, jira:ENG-881 — no spaces, nothing a comment or a
# ledger cell would have to escape.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/#+-]{0,63}$")

# Calls a note does not explain: they move the session around rather than change a
# model or produce a result. (Read-only tools are excluded through tool_annotations.)
NOT_A_CHANGE = frozenset({
    TOOL, "use_workspace", "close_workspace", "restart_worker", "set_active_document",
    "close_document", "transaction_open", "transaction_commit", "transaction_abort",
    "register_handle", "list_thread_options", "render_job", "job_result",
})


def explains(tool: str) -> bool:
    """Whether a successful call of ``tool`` consumes the pending note."""
    return tool not in READ_ONLY and tool not in NOT_A_CHANGE


def validate(rationale, req_ids=None, handle=None) -> dict:
    """The note as stored: ``{text, req_ids}`` plus ``handle`` when given. Whitespace
    is collapsed (the text becomes one line of a script comment). Raises ValueError
    naming what is wrong."""
    if not isinstance(rationale, str) or not rationale.strip():
        raise ValueError("rationale must be a non-empty string: why the next change is made")
    text = " ".join(rationale.split())
    if len(text) > MAX_TEXT:
        raise ValueError(f"rationale is {len(text)} characters; keep it under {MAX_TEXT} "
                         "(a reason, not a report)")
    ids: list = []
    if req_ids is not None:
        if isinstance(req_ids, str):
            req_ids = [req_ids]
        if not isinstance(req_ids, (list, tuple)):
            raise ValueError("req_ids must be a list of requirement ids")
        for r in req_ids:
            if not isinstance(r, str) or not _ID.match(r):
                raise ValueError(f"requirement id {r!r} is not an id: 1-64 characters, "
                                 "letters, digits and . _ : / # + -, no spaces")
            if r not in ids:
                ids.append(r)
        if len(ids) > MAX_IDS:
            raise ValueError(f"{len(ids)} requirement ids; at most {MAX_IDS} per note")
    out = {"text": text, "req_ids": ids}
    if handle is not None:
        if not isinstance(handle, str) or not handle.strip():
            raise ValueError("handle must be a non-empty string, or omitted")
        out["handle"] = handle
    return out


def comment_lines(note: dict, *, about: str | None = None, width: int = 84) -> list:
    """Script comment lines for a note: ``# Why: ...`` wrapped, then ``# Requirements:``.
    ``about`` prefixes the first line (a handle note, or a note no change followed)."""
    text = " ".join(str(note.get("text", "")).split())
    lead = f"# Why ({about}): " if about else "# Why: "
    lines = textwrap.wrap(text, width=width, initial_indent=lead,
                          subsequent_indent="#   ") or [lead.rstrip()]
    ids = [str(r) for r in note.get("req_ids") or []]
    if ids:
        lines += textwrap.wrap(", ".join(ids), width=width,
                               initial_indent="# Requirements: ", subsequent_indent="#   ")
    return lines
