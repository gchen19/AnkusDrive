#!/usr/bin/env python3
"""Pick the FreeCAD Linux AppImage that the FreeCAD-weekly lane tests against.

Used by .github/workflows/freecad-weekly.yml. Every other lane pins FreeCAD 1.1.x;
this lane runs the same worker-side suites on FreeCAD's newest stable release and
its newest weekly development build, so a FreeCAD change that breaks AnkusDrive
shows up before users install it, and so the bug reports FreeCAD asks for come
with a repro on its latest weekly build.

    python scripts/freecad_build.py weekly      # newest weekly-YYYY.MM.DD prerelease
    python scripts/freecad_build.py stable      # GitHub's "latest" release (26.3 today)
    python scripts/freecad_build.py 1.1.3       # one release by its tag (the control)

It prints one JSON object (tag, asset, url, sha256, prerelease) and, under GitHub
Actions, writes the same keys to $GITHUB_OUTPUT. It reads FreeCAD's public release
list with $GH_TOKEN (the job's own GITHUB_TOKEN) when set, unauthenticated otherwise.

The SHA-256 comes from the digest GitHub records for each uploaded asset, or else
from the `<asset>-SHA256.txt` file FreeCAD publishes beside stable assets. With
neither, it fails: a download nobody can check is not something to run tests on.
The selection logic is pure (`pick`) and is tested offline by
tests/test_freecad_build.py.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

API = "https://api.github.com/repos/FreeCAD/FreeCAD"

# FreeCAD_weekly-2026.12.02-Linux-x86_64.AppImage, FreeCAD_1.1.3-Linux-x86_64-py311.AppImage
ASSET_RE = re.compile(r"^FreeCAD_.+-Linux-x86_64(-py\d+)?\.AppImage$")


class NoBuild(Exception):
    """No release or asset matches what was asked for."""


def linux_asset(release: dict) -> dict | None:
    for a in release.get("assets") or []:
        if ASSET_RE.match(a.get("name", "")):
            return a
    return None


def pick(channel: str, releases: list[dict]) -> dict:
    """The release to test for `channel`, from a newest-first release list.

    weekly: the newest weekly-* tag that already carries a Linux x86_64 AppImage
    (a weekly whose assets are still uploading is passed over, not failed on).
    stable: the newest release that is neither a prerelease nor a draft.
    anything else: the release with exactly that tag.
    """
    def ok(r):
        return not r.get("draft") and linux_asset(r) is not None

    if channel == "weekly":
        for r in releases:
            if r.get("tag_name", "").startswith("weekly-") and ok(r):
                return r
        raise NoBuild("no weekly-* release with a Linux x86_64 AppImage in the list")
    if channel == "stable":
        for r in releases:
            if not r.get("prerelease") and ok(r):
                return r
        raise NoBuild("no stable release with a Linux x86_64 AppImage in the list")
    for r in releases:
        if r.get("tag_name") == channel:
            if linux_asset(r) is None:
                raise NoBuild(f"release {channel} has no Linux x86_64 AppImage")
            return r
    raise NoBuild(f"no release tagged {channel}")


def digest_of(asset: dict) -> str:
    """The hex SHA-256 GitHub recorded for the asset, or '' if it recorded none."""
    d = asset.get("digest") or ""
    if d.startswith("sha256:") and re.fullmatch(r"[0-9a-f]{64}", d[7:]):
        return d[7:]
    return ""


def sha_from_text(text: str, asset_name: str) -> str:
    """Parse a FreeCAD `-SHA256.txt`: `<hex>  <name>` lines, or a bare hex digest."""
    for line in text.splitlines():
        parts = line.split()
        if not parts or not re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            continue
        if len(parts) == 1 or parts[-1].lstrip("*") == asset_name:
            return parts[0].lower()
    return ""


def describe(release: dict, sha256: str) -> dict:
    a = linux_asset(release)
    return {
        "tag": release["tag_name"],
        "asset": a["name"],
        "url": a["browser_download_url"],
        "sha256": sha256,
        "prerelease": bool(release.get("prerelease")),
    }


def _get(url: str, accept: str = "application/vnd.github+json") -> bytes:
    req = urllib.request.Request(url, headers={"Accept": accept,
                                               "User-Agent": "ankusdrive-ci"})
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def fetch_releases(channel: str) -> list[dict]:
    if channel == "stable":
        return [json.loads(_get(f"{API}/releases/latest"))]
    if channel == "weekly":
        return json.loads(_get(f"{API}/releases?per_page=40"))
    return [json.loads(_get(f"{API}/releases/tags/{channel}"))]


def resolve(channel: str) -> dict:
    release = pick(channel, fetch_releases(channel))
    asset = linux_asset(release)
    sha = digest_of(asset)
    if not sha:
        side = next((a for a in release["assets"]
                     if a["name"] == asset["name"] + "-SHA256.txt"), None)
        if side:
            sha = sha_from_text(_get(side["browser_download_url"], "*/*").decode(),
                                asset["name"])
    if not sha:
        raise NoBuild(f"{asset['name']} has no recorded SHA-256 to check the download against")
    return describe(release, sha)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        out = resolve(argv[1])
    except NoBuild as e:
        print(f"freecad_build: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            for k, v in out.items():
                f.write(f"{k}={str(v).lower() if isinstance(v, bool) else v}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
