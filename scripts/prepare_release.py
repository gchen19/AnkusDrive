#!/usr/bin/env python3
"""Turn the working tree into release X.Y.Z, ready to commit as the release PR.

Does by rule the parts of CONTRIBUTING.md "Releasing" that were done by hand:

  * ``__version__`` in ankusdrive/__init__.py, plus the four copies the fast lane
    holds to it: both ``version`` fields in server.json, ``version`` in
    mcpb/manifest.json, and ``version`` + the ``ankusdrive==`` pin in
    mcpb/pyproject.toml.
  * with ``--analysis A.B.C``, ankusdrive-analysis's ``__version__``, both
    ``version`` fields in packages/ankusdrive-analysis/server.json, and the exact
    ``ankusdrive-analysis==`` pin in pyproject.toml (#573). ankusdrive pins it
    exactly and bumps whenever it does, so the two always release together.
  * ``## [Unreleased]`` in CHANGELOG.md becomes ``## [X.Y.Z] — <today>``, and the
    compare links at the bottom move with it.

It refuses rather than guesses. The version must go up. Every copy must hold the
current version exactly where expected (a count mismatch means a file changed
shape, and a blind replace would bump the wrong string). The Unreleased section
must open with the release's paragraph, which is the one part only a person can
write (CHANGELOG.md, intro).

It also refuses an ankusdrive release whose ankusdrive-analysis pin is not a
plain X.Y.Z (``0.1.0.dev0`` is never on PyPI, so ``pip install ankusdrive`` would
fail): pass ``--analysis`` to release both.

Merging the release PR is the release: .github/workflows/release-tag.yml sees the
new ``__version__`` on main, tags ``analysis-vA.B.C`` (when that is new) and
``vX.Y.Z``, and runs publish.yml on each, ankusdrive-analysis first.

Usage:  scripts/prepare_release.py X.Y.Z [--analysis A.B.C] [--date YYYY-MM-DD]
"""
import argparse
import datetime
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
COMPARE = "https://github.com/gchen19/AnkusDrive/compare"


class ReleaseError(Exception):
    pass


def _parse(v):
    if not re.fullmatch(r"\d+\.\d+\.\d+", v):
        raise ReleaseError(f"{v!r} is not X.Y.Z")
    return tuple(int(p) for p in v.split("."))


ANALYSIS_INIT = "packages/ankusdrive-analysis/src/ankusdrive_analysis/__init__.py"
ANALYSIS_SERVER = "packages/ankusdrive-analysis/server.json"


def _base(v):
    """X.Y.Z's numbers, for any PEP 440 string that starts with X.Y.Z (0.1.0.dev0 too)."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        raise ReleaseError(f"{v!r} does not start with X.Y.Z")
    return tuple(int(p) for p in m.groups())


def analysis_version(root):
    text = (root / ANALYSIS_INIT).read_text(encoding="utf-8")
    m = re.search(r'^__version__ = "([^"]+)"$', text, re.M)
    if not m:
        raise ReleaseError(f"no __version__ line in {ANALYSIS_INIT}")
    return m.group(1)


def analysis_pin(root):
    pins = re.findall(r'"ankusdrive-analysis==([^"]+)"',
                      (root / "pyproject.toml").read_text(encoding="utf-8"))
    if len(pins) != 1:
        raise ReleaseError(f'pyproject.toml: expected 1x "ankusdrive-analysis==...", found {len(pins)}')
    return pins[0]


def bump_analysis(root, new):
    old = analysis_version(root)
    if analysis_pin(root) != old:
        raise ReleaseError(f"pyproject.toml pins ankusdrive-analysis=={analysis_pin(root)} "
                           f"but the package is {old}; they must match")
    if new is None:
        if not re.fullmatch(r"\d+\.\d+\.\d+", old):
            raise ReleaseError(
                f"ankusdrive pins ankusdrive-analysis=={old}, which is not a release and "
                f"is not on PyPI; pass --analysis X.Y.Z to release both")
        return old, []
    _parse(new)
    if _base(new) < _base(old) or (_base(new) == _base(old) and new == old):
        raise ReleaseError(f"ankusdrive-analysis {new} is not above the current {old}")
    return old, [
        _sub_exact(root, ANALYSIS_INIT, f'__version__ = "{old}"', f'__version__ = "{new}"', 1),
        _sub_exact(root, ANALYSIS_SERVER, f'"version": "{old}"', f'"version": "{new}"', 2),
        _sub_exact(root, "pyproject.toml", f'"ankusdrive-analysis=={old}"',
                   f'"ankusdrive-analysis=={new}"', 1),
    ]


def current_version(root):
    text = (root / "ankusdrive/__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__ = "([^"]+)"$', text, re.M)
    if not m:
        raise ReleaseError("no __version__ line in ankusdrive/__init__.py")
    return m.group(1)


def _sub_exact(root, rel, old, new, count):
    """Replace ``old`` with ``new`` in ``rel``, which must hold it exactly ``count`` times."""
    path = root / rel
    text = path.read_text(encoding="utf-8")
    found = text.count(old)
    if found != count:
        raise ReleaseError(f"{rel}: expected {count}x {old!r}, found {found}")
    return path, text.replace(old, new)


def bump_versions(root, old, new):
    edits = [
        _sub_exact(root, "ankusdrive/__init__.py",
                   f'__version__ = "{old}"', f'__version__ = "{new}"', 1),
        _sub_exact(root, "server.json", f'"version": "{old}"', f'"version": "{new}"', 2),
        _sub_exact(root, "mcpb/manifest.json", f'"version": "{old}"', f'"version": "{new}"', 1),
    ]
    path, text = _sub_exact(root, "mcpb/pyproject.toml",
                            f'version = "{old}"', f'version = "{new}"', 1)
    if text.count(f'"ankusdrive=={old}"') != 1:
        raise ReleaseError(f'mcpb/pyproject.toml: expected 1x "ankusdrive=={old}"')
    edits.append((path, text.replace(f'"ankusdrive=={old}"', f'"ankusdrive=={new}"')))
    return edits


def roll_changelog(root, old, new, date):
    path = root / "CHANGELOG.md"
    lines = path.read_text(encoding="utf-8").split("\n")
    heads = [i for i, ln in enumerate(lines) if ln.strip() == "## [Unreleased]"]
    if len(heads) != 1:
        raise ReleaseError(f"CHANGELOG.md: expected one '## [Unreleased]' heading, "
                           f"found {len(heads)}. Entries for {new} go under it.")
    i = heads[0]
    body = next((ln for ln in lines[i + 1:] if ln.strip()), "")
    if body.startswith(("#", "-", "*")):
        raise ReleaseError(
            "CHANGELOG.md: '## [Unreleased]' must open with the release paragraph "
            f"(what {new} is *for*) before its first list or subsection.")
    lines[i] = f"## [{new}] — {date}"

    old_link = f"[Unreleased]: {COMPARE}/v{old}...HEAD"
    try:
        j = lines.index(old_link)
    except ValueError:
        raise ReleaseError(f"CHANGELOG.md: no link line {old_link!r}") from None
    lines[j:j + 1] = [f"[Unreleased]: {COMPARE}/v{new}...HEAD",
                      f"[{new}]: {COMPARE}/v{old}...v{new}"]
    return path, "\n".join(lines)


def prepare(root, new, date, analysis=None):
    old = current_version(root)
    if _parse(new) <= _parse(old):
        raise ReleaseError(f"{new} is not above the current {old}")
    # Compute every edit before writing any, so a refusal leaves the tree untouched.
    _, analysis_edits = bump_analysis(root, analysis)
    edits = (bump_versions(root, old, new) + analysis_edits
             + [roll_changelog(root, old, new, date)])
    for path, text in edits:
        path.write_text(text, encoding="utf-8")
    return old, [p.relative_to(root).as_posix() for p, _ in edits]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("version")
    ap.add_argument("--analysis", metavar="A.B.C",
                    help="also release ankusdrive-analysis as A.B.C (bumps its pin here)")
    ap.add_argument("--date", default=datetime.date.today().isoformat())
    args = ap.parse_args(argv)
    try:
        old, changed = prepare(REPO, args.version, args.date, args.analysis)
    except ReleaseError as e:
        print(f"prepare_release: {e}", file=sys.stderr)
        return 1
    print(f"{old} -> {args.version}: " + ", ".join(changed))
    tags = (f"analysis-v{args.analysis} and " if args.analysis else "") + f"v{args.version}"
    print(f"Next: open a PR titled 'release: {args.version}'. Merging it tags "
          f"{tags} and publishes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
