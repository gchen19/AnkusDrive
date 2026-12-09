"""The FreeCAD-weekly lane tests the build it means to test.

`scripts/freecad_build.py` picks which FreeCAD Linux AppImage
`.github/workflows/freecad-weekly.yml` downloads: the newest weekly build, the
newest stable release, or one tag (the 1.1.3 control). If it picked wrong, the lane
would go green on a build nobody asked about, or fail on one still uploading. It
must also refuse a download it has no checksum for. Fixtures are shaped like
GitHub's release list for FreeCAD/FreeCAD (asset names copied from the
weekly-2026.12.02 and 1.1.3 releases).

Stdlib only. No FreeCAD, no network.

Run:  python3 tests/test_freecad_build.py
"""
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import traceback

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import freecad_build as fb  # noqa: E402

HEX = "ab" * 32


def asset(name, digest=f"sha256:{HEX}"):
    a = {"name": name, "browser_download_url": f"https://example.invalid/{name}"}
    if digest:
        a["digest"] = digest
    return a


def weekly(date, assets=True):
    tag = f"weekly-{date}"
    names = [f"freecad_source_{tag}.tar.gz",
             f"FreeCAD_{tag}-Linux-aarch64.AppImage",
             f"FreeCAD_{tag}-Linux-x86_64.AppImage",
             f"FreeCAD_{tag}-Linux-x86_64.AppImage.zsync",
             f"FreeCAD_{tag}-Windows-x86_64.7z"] if assets else [f"freecad_source_{tag}.tar.gz"]
    return {"tag_name": tag, "prerelease": True, "draft": False,
            "assets": [asset(n) for n in names]}


def stable(tag, py="-py311"):
    return {"tag_name": tag, "prerelease": False, "draft": False,
            "assets": [asset(f"FreeCAD_{tag}-Linux-x86_64{py}.AppImage"),
                       asset(f"FreeCAD_{tag}-Linux-x86_64{py}.AppImage-SHA256.txt"),
                       asset(f"FreeCAD_{tag}-macOS-arm64{py}.dmg")]}


RELEASES = [  # newest first, as the API returns them
    stable("26.3"),
    weekly("2026.12.02"),
    {"tag_name": "26.3rc3", "prerelease": True, "draft": False,
     "assets": [asset("FreeCAD_26.3rc3-Linux-x86_64-py311.AppImage")]},
    weekly("2026.11.26"),
    stable("1.1.3"),
]


def test_weekly_is_the_newest_weekly_tag():
    r = fb.pick("weekly", RELEASES)
    out = fb.describe(r, fb.digest_of(fb.linux_asset(r)))
    assert out["tag"] == "weekly-2026.12.02", out
    assert out["asset"] == "FreeCAD_weekly-2026.12.02-Linux-x86_64.AppImage", out
    assert out["prerelease"] is True and out["sha256"] == HEX, out


def test_weekly_still_uploading_is_passed_over():
    rel = [weekly("2026.12.09", assets=False)] + RELEASES
    assert fb.pick("weekly", rel)["tag_name"] == "weekly-2026.12.02"


def test_weekly_never_takes_an_rc_or_a_stable():
    rel = [r for r in RELEASES if not r["tag_name"].startswith("weekly-")]
    try:
        fb.pick("weekly", rel)
    except fb.NoBuild:
        return
    raise AssertionError("picked a non-weekly release for the weekly channel")


def test_stable_skips_prereleases():
    rel = [weekly("2026.12.02"), RELEASES[2], stable("26.3")]
    assert fb.pick("stable", rel)["tag_name"] == "26.3"


def test_tag_picks_that_release_and_its_py_suffixed_asset():
    r = fb.pick("1.1.3", RELEASES)
    assert fb.linux_asset(r)["name"] == "FreeCAD_1.1.3-Linux-x86_64-py311.AppImage"


def test_unknown_tag_and_missing_asset_fail():
    for ch, rel in (("9.9", RELEASES),
                    ("1.1.3", [{"tag_name": "1.1.3", "assets": [asset("x.dmg")]}])):
        try:
            fb.pick(ch, rel)
        except fb.NoBuild:
            continue
        raise AssertionError(f"{ch}: expected NoBuild")


def test_drafts_are_ignored():
    d = dict(weekly("2026.12.09"), draft=True)
    assert fb.pick("weekly", [d] + RELEASES)["tag_name"] == "weekly-2026.12.02"


def test_aarch64_and_zsync_are_not_the_asset():
    for name in ("FreeCAD_weekly-2026.12.02-Linux-aarch64.AppImage",
                 "FreeCAD_weekly-2026.12.02-Linux-x86_64.AppImage.zsync",
                 "FreeCAD_1.1.3-Linux-x86_64-py311.AppImage-SHA256.txt"):
        assert not fb.ASSET_RE.match(name), name


def test_digest_parsing():
    assert fb.digest_of({"digest": f"sha256:{HEX}"}) == HEX
    assert fb.digest_of({"digest": None}) == ""
    assert fb.digest_of({"digest": "sha512:" + "ab" * 64}) == ""
    assert fb.digest_of({"digest": "sha256:xyz"}) == ""


def test_sha_file_parsing():
    name = "FreeCAD_1.1.3-Linux-x86_64-py311.AppImage"
    assert fb.sha_from_text(f"{HEX.upper()}  {name}\n", name) == HEX
    assert fb.sha_from_text(f"{HEX} *{name}", name) == HEX
    assert fb.sha_from_text(HEX, name) == HEX
    assert fb.sha_from_text(f"{HEX}  other.AppImage", name) == ""
    assert fb.sha_from_text("not a digest", name) == ""


@contextlib.contextmanager
def offline(releases, sidecar=None):
    """fb._get answered from the fixture; yields the list of URLs asked for."""
    calls = []

    def fake_get(url, accept="application/vnd.github+json"):
        calls.append(url)
        if url.endswith("-SHA256.txt"):
            return (sidecar or "").encode()
        if url.endswith("/releases/latest"):
            return json.dumps(releases[0]).encode()
        if "/releases/tags/" in url:
            tag = url.rsplit("/", 1)[1]
            return json.dumps(next(r for r in releases if r["tag_name"] == tag)).encode()
        return json.dumps(releases).encode()

    real, fb._get = fb._get, fake_get
    try:
        yield calls
    finally:
        fb._get = real


def test_resolve_uses_the_sha_sidecar_when_github_has_no_digest():
    rel = stable("26.3")
    rel["assets"][0].pop("digest")
    name = rel["assets"][0]["name"]
    with offline([rel], sidecar=f"{HEX}  {name}\n") as calls:
        out = fb.resolve("stable")
    assert out["sha256"] == HEX and out["tag"] == "26.3", out
    assert any(u.endswith("-SHA256.txt") for u in calls), calls


def test_resolve_refuses_an_unverifiable_download():
    rel = weekly("2026.12.02")
    for a in rel["assets"]:
        a.pop("digest")
    with offline([rel]):
        try:
            fb.resolve("weekly")
        except fb.NoBuild as e:
            assert "SHA-256" in str(e), e
            return
    raise AssertionError("resolved a download with no checksum")


def test_main_writes_github_output():
    with offline(RELEASES), tempfile.TemporaryDirectory() as d:
        out = pathlib.Path(d) / "out"
        old = os.environ.get("GITHUB_OUTPUT")
        os.environ["GITHUB_OUTPUT"] = str(out)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = fb.main(["freecad_build.py", "1.1.3"])
        finally:
            if old is None:
                os.environ.pop("GITHUB_OUTPUT")
            else:
                os.environ["GITHUB_OUTPUT"] = old
        lines = dict(ln.split("=", 1) for ln in out.read_text(encoding="utf-8").splitlines())
    assert code == 0
    assert lines["tag"] == "1.1.3" and lines["prerelease"] == "false", lines
    assert lines["sha256"] == HEX and lines["url"].endswith("-py311.AppImage"), lines


def main():
    g = globals()
    tests = [(n, f) for n, f in sorted(g.items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS {name}")
        except Exception:
            failed += 1
            print(f"  FAIL {name}")
            traceback.print_exc()
    print(f"\n== {len(tests) - failed}/{len(tests)} passed ==")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
