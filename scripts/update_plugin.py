#!/usr/bin/env python3
"""Bring plugins/ankusdrive/ (the Claude Code and Codex plugin) up to date.

  scripts/update_plugin.py X.Y.Z   point the plugin at a release that is on PyPI,
                                   re-lock its environment, and copy the skills
  scripts/update_plugin.py         only copy skills/ into the plugin

The plugin follows a release instead of shipping in its PR: uv.lock records the hash
of the ankusdrive wheel on PyPI, which exists only once publish.yml has uploaded it.
So run this after a release and merge the result. tests/test_plugin.py lets the
plugin be one release behind and no more. Needs `uv` for the X.Y.Z form.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = "plugins/ankusdrive"
MANIFESTS = (f"{PLUGIN}/.claude-plugin/plugin.json", f"{PLUGIN}/plugin.json")


class PluginError(Exception):
    pass


def skill_files(root):
    """The skills the plugin ships, as paths under skills/ (its README is repo docs)."""
    return sorted(p.relative_to(root / "skills").as_posix()
                  for p in (root / "skills").glob("*/**/*") if p.is_file())


def copy_skills(root):
    dest = root / PLUGIN / "skills"
    if dest.exists():
        shutil.rmtree(dest)
    for rel in skill_files(root):
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / "skills" / rel, dest / rel)


def version_edits(root, new):
    """Every file holding the plugin's version, with ``new`` in place. Refuses if one
    does not hold the current version exactly where expected."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", new):
        raise PluginError(f"{new!r} is not X.Y.Z")
    path = root / PLUGIN / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    m = re.search(r'^version = "([^"]+)"$', text, re.M)
    if not m:
        raise PluginError("no version line in the plugin's pyproject.toml")
    old = m.group(1)
    edits = []
    for p, wants in [(path, (f'\nversion = "{old}"', f'"ankusdrive=={old}"'))] + [
            (root / rel, (f'"version": "{old}"',)) for rel in MANIFESTS]:
        text = p.read_text(encoding="utf-8")
        for want in wants:
            if text.count(want) != 1:
                raise PluginError(f"{p.relative_to(root).as_posix()}: expected 1x {want!r}, "
                                  f"found {text.count(want)}")
            text = text.replace(want, want.replace(old, new))
        edits.append((p, text))
    return edits


def lock(pyproject_text):
    """uv.lock for this pyproject, resolved outside the repo so neither the repo's uv
    workspace nor the user's uv config can change it."""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "pyproject.toml").write_text(pyproject_text, encoding="utf-8")
        subprocess.run(["uv", "lock", "--no-config", "--project", tmp], check=True)
        return (Path(tmp) / "uv.lock").read_text(encoding="utf-8")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) > 1 or any(a.startswith("-") for a in argv):
        print(__doc__.strip())
        return 0 if argv in (["-h"], ["--help"]) else 2
    try:
        if argv:
            edits = version_edits(REPO, argv[0])
            # Lock before writing anything, so an unpublished version changes nothing.
            edits.append((REPO / PLUGIN / "uv.lock", lock(edits[0][1])))
            for path, text in edits:
                path.write_text(text, encoding="utf-8")
        copy_skills(REPO)
    except (PluginError, OSError, subprocess.CalledProcessError) as e:
        print(f"update_plugin: {e}", file=sys.stderr)
        return 1
    print(f"plugin {'-> ' + argv[0] + ', ' if argv else ''}skills copied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
