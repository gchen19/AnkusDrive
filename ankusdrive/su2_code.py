"""Does an SU2 configuration, as submitted, read or write a file outside its own case?

SU2 runs no code a config supplies. The file is plain ``KEY= value`` with ``%`` comments,
read line by line; no key includes code, starts a shell, or runs a program.
(``CUSTOM_OUTPUTS``/``CUSTOM_OBJFUNC`` are a numeric expression language over output fields,
with no file or system access; ``MARKER_PYTHON_CUSTOM`` does something only under the pysu2
Python driver, which AnkusDrive does not use -- it runs ``SU2_CFD`` on the config directly.)
What a config reaches outside itself is files: a mesh, a restart to read, results to write,
and ``CONFIG_LIST`` sub-configs for a multizone run. This finds every such name and refuses any
that resolves outside ``case_dir`` -- an absolute path, a ``..``, or a symlink that leaves it --
following ``CONFIG_LIST`` into each sub-config, the containment foam_code and elmer_code hold the
other solvers to. An output name counts too: one that escaped would overwrite a file outside.

Reads the case once, before the run; it is no sandbox. Standard library only.
"""
import os

from ankusdrive.foam_code import _inside

# keys that name files but do not end in _FILENAME, and the ones whose value is itself a config
_FILE_KEYS = {"CANTERA_MECHANISM_FILE", "FILENAMES_INTERPOLATOR"}
_CONFIG_KEYS = {"CONFIG_LIST"}


def _assignments(text):
    """(KEY, value) for each ``KEY= value`` line, with ``%`` comments off."""
    for line in text.splitlines():
        line = line.split("%", 1)[0].strip()
        if "=" in line:
            key, _, value = line.partition("=")
            yield key.strip().upper(), value.strip()


def _paths(value):
    """The file names a value holds, bare (``a.su2``) or as a ``( a, b )`` list."""
    value = value.strip()
    if value.startswith("("):
        value = value.strip("()")
        return [p.strip().strip('"').strip() for p in value.split(",") if p.strip()]
    return [value.strip('"').strip()] if value.strip('"').strip() else []


def in_deck(case_dir, deck):
    """The file a config names from outside case_dir, in words, or None."""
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
        for key, value in _assignments(text):
            if not (key.endswith("_FILENAME") or key in _FILE_KEYS or key in _CONFIG_KEYS):
                continue
            for target in _paths(value):
                if "\0" in target:
                    continue
                if "$" in target:                       # SU2 fills nothing in; a '$' cannot be reasoned about
                    return f"{key}= {target} in {name}, which cannot be checked"
                if not _inside(os.path.join(case_dir, target), case_dir):
                    return f"{key}= {target} in {name}, from outside the case"
                if key in _CONFIG_KEYS:
                    todo.append(target)
    return None
