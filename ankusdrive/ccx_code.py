"""Does a CalculiX deck, as submitted, read a file outside its own case?

CalculiX runs no code a deck supplies. Its user subroutines (UMAT, DLOAD, DFLUX, ...)
are compiled into the ccx binary when it is built, not loaded from a deck, and no
keyword starts a shell or loads a library at solve time. The one way a deck reaches
outside itself is ``*INCLUDE, INPUT=<file>``, which ccx replaces, where it stands, with
the named file's text; an included file may include another. So this follows the
includes and refuses any whose name resolves outside ``case_dir`` -- an absolute path,
a ``..``, or a symlink that leaves it -- the containment foam_code and elmer_code hold
the other solvers to.

Reads the case once, before the run; it is no sandbox. Standard library only.
"""
import os
import re

from ankusdrive.foam_code import _inside

_INCLUDE = re.compile(r"^[ \t]*\*INCLUDE\b([^\n]*)", re.I | re.M)
_INPUT = re.compile(r"\bINPUT[ \t]*=[ \t]*(.*\S)", re.I)


def _includes(text):
    """The file each ``*INCLUDE, INPUT=`` card names (CalculiX takes INPUT's value as the
    rest of the record, so this does too)."""
    out = []
    for card in _INCLUDE.finditer(text):
        inp = _INPUT.search(card[1])
        if inp:
            out.append(inp[1].strip().strip('"').strip())
    return out


def in_deck(case_dir, deck):
    """The include in the deck that reaches outside case_dir, in words, or None."""
    case_dir = os.path.realpath(case_dir)
    todo, seen = [deck], set()
    while todo:
        name = todo.pop()
        full = os.path.realpath(os.path.join(case_dir, name))
        if full in seen or not os.path.isfile(full):
            continue
        seen.add(full)
        with open(full, encoding="utf-8", errors="replace", newline="") as fh:
            text = fh.read()
        for target in _includes(text):
            if not target or "\0" in target:
                continue
            if not _inside(os.path.join(case_dir, target), case_dir):
                return f"*INCLUDE {target} in {name}, from outside the case"
            todo.append(target)
    return None
