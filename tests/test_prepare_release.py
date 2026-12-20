"""Release preparation contract — scripts/prepare_release.py.

Merging a PR that changes ``__version__`` now IS a release: release-tag.yml tags
it and publishes. So the script that writes that PR must either produce a tree
the fast lane accepts, or refuse and change nothing. Each test runs the script
on a temp copy of the real version-bearing files, so a change in those files'
shape breaks these tests before it reaches a release.

Pure stdlib, no package import, milliseconds.

Run:  python3 tests/test_prepare_release.py
"""
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FILES = ["ankusdrive/__init__.py", "server.json", "mcpb/manifest.json",
         "mcpb/pyproject.toml", "pyproject.toml",
         "packages/ankusdrive-analysis/src/ankusdrive_analysis/__init__.py",
         "packages/ankusdrive-analysis/server.json", "CHANGELOG.md"]

_spec = importlib.util.spec_from_file_location("prepare_release",
                                               REPO / "scripts/prepare_release.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)


def _tree(unreleased="The release that tests the release script.\n\n### Added\n\n- a thing (#1)\n"):
    root = Path(tempfile.mkdtemp())
    for rel in FILES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    # Between releases main's CHANGELOG has its own Unreleased section (or none, right
    # after one). Drop it so every test starts from the section it states, whichever
    # state main is in.
    cl = root / "CHANGELOG.md"
    text = re.sub(r"^## \[Unreleased\]\n.*?(?=^## \[)", "",
                  cl.read_text(encoding="utf-8"), count=1, flags=re.M | re.S)
    if unreleased is not None:
        first = re.search(r"^## \[\d", text, re.M).start()
        text = text[:first] + "## [Unreleased]\n\n" + unreleased + "\n" + text[first:]
    cl.write_text(text, encoding="utf-8")
    assert text.count("## [Unreleased]") == (unreleased is not None), "fixture changelog"
    return root


def _next(v):
    a, b, c = (int(x) for x in v.split("."))
    return f"{a}.{b}.{c + 1}"


def _a(root):
    """The --analysis a release of this tree needs: none once the pin is a release,
    else the pinned version's own X.Y.Z (0.1.0.dev0 -> 0.1.0)."""
    cur = pr.analysis_version(root)
    return None if re.fullmatch(r"\d+\.\d+\.\d+", cur) else ".".join(map(str, pr._base(cur)))


def _snapshot(root):
    return {rel: (root / rel).read_text(encoding="utf-8") for rel in FILES}


def test_bumps_every_copy_the_fast_lane_checks():
    root = _tree()
    old = pr.current_version(root)
    new = _next(old)
    pr.prepare(root, new, "2026-01-02", _a(root))
    assert pr.current_version(root) == new
    server = json.loads((root / "server.json").read_text(encoding="utf-8"))
    assert server["version"] == new and server["packages"][0]["version"] == new
    assert json.loads((root / "mcpb/manifest.json").read_text(encoding="utf-8"))["version"] == new
    toml = (root / "mcpb/pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{new}"' in toml and f'"ankusdrive=={new}"' in toml
    for rel in FILES[:4]:
        assert old not in (root / rel).read_text(encoding="utf-8"), f"{rel} still mentions {old}"


def test_changelog_heading_and_links_roll():
    root = _tree()
    old = pr.current_version(root)
    new = _next(old)
    pr.prepare(root, new, "2026-01-02", _a(root))
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [Unreleased]" not in text
    assert f"## [{new}] — 2026-01-02\n" in text
    assert f"[Unreleased]: {pr.COMPARE}/v{new}...HEAD\n[{new}]: {pr.COMPARE}/v{old}...v{new}\n" in text
    # publish.yml's release-notes awk keys on this exact prefix.
    assert any(ln.startswith(f"## [{new}]") for ln in text.splitlines())


def test_refuses_without_unreleased_section():
    root = _tree(unreleased=None)
    before = _snapshot(root)
    try:
        pr.prepare(root, _next(pr.current_version(root)), "2026-01-02", _a(root))
    except pr.ReleaseError as e:
        assert "Unreleased" in str(e)
    else:
        raise AssertionError("prepared a release with no changelog section")
    assert _snapshot(root) == before, "a refusal wrote files"


def test_refuses_bullets_without_release_paragraph():
    root = _tree(unreleased="### Added\n\n- a thing (#1)\n")
    before = _snapshot(root)
    try:
        pr.prepare(root, _next(pr.current_version(root)), "2026-01-02", _a(root))
    except pr.ReleaseError as e:
        assert "paragraph" in str(e)
    else:
        raise AssertionError("accepted a release with no opening paragraph")
    assert _snapshot(root) == before, "a refusal wrote files"


def test_refuses_same_or_lower_version_and_bad_format():
    root = _tree()
    old = pr.current_version(root)
    for bad in (old, "0.0.1", "1.0", "v9.9.9"):
        try:
            pr.prepare(root, bad, "2026-01-02", _a(root))
        except pr.ReleaseError:
            continue
        raise AssertionError(f"accepted {bad!r}")


# --- ankusdrive-analysis releases with ankusdrive (#573, step 7) ---------------------

def _refuses(root, *args, words):
    before = _snapshot(root)
    try:
        pr.prepare(root, *args)
    except pr.ReleaseError as e:
        assert words in str(e), str(e)
    else:
        raise AssertionError(f"prepared {args}")
    assert _snapshot(root) == before, "a refusal wrote files"


def _set_analysis(root, version, pin=None):
    for rel, old, new in (
            (pr.ANALYSIS_INIT, f'"{pr.analysis_version(root)}"', f'"{version}"'),
            ("pyproject.toml", f'"ankusdrive-analysis=={pr.analysis_pin(root)}"',
             f'"ankusdrive-analysis=={pin or version}"'),
            (pr.ANALYSIS_SERVER, f'"version": "{pr.analysis_version(root)}"', f'"version": "{version}"')):
        path = root / rel
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def test_analysis_bumps_its_three_copies():
    root = _tree()
    new = _next(pr.current_version(root))
    _set_analysis(root, "0.1.0")
    pr.prepare(root, new, "2026-01-02", "0.2.0")
    assert pr.analysis_version(root) == "0.2.0" and pr.analysis_pin(root) == "0.2.0"
    server = json.loads((root / pr.ANALYSIS_SERVER).read_text(encoding="utf-8"))
    assert server["version"] == "0.2.0" and server["packages"][0]["version"] == "0.2.0"
    assert pr.current_version(root) == new


def test_a_dev_analysis_releases_as_its_own_version():
    root = _tree()
    _set_analysis(root, "0.1.0.dev0")
    pr.prepare(root, _next(pr.current_version(root)), "2026-01-02", "0.1.0")
    assert pr.analysis_version(root) == pr.analysis_pin(root) == "0.1.0"


def test_refuses_an_ankusdrive_release_pinned_to_a_dev_analysis():
    # 0.1.0.dev0 is never on PyPI: `pip install ankusdrive` would fail to resolve.
    root = _tree()
    _set_analysis(root, "0.1.0.dev0")
    _refuses(root, _next(pr.current_version(root)), "2026-01-02", words="--analysis")


def test_without_analysis_a_released_pin_is_kept():
    root = _tree()
    _set_analysis(root, "0.3.0")
    pr.prepare(root, _next(pr.current_version(root)), "2026-01-02")
    assert pr.analysis_version(root) == pr.analysis_pin(root) == "0.3.0"


def test_refuses_a_pin_that_is_not_the_package_version():
    root = _tree()
    _set_analysis(root, "0.2.0", pin="0.1.0")
    _refuses(root, _next(pr.current_version(root)), "2026-01-02", "0.3.0", words="must match")


def test_refuses_an_analysis_version_that_does_not_go_up():
    root = _tree()
    _set_analysis(root, "0.2.0")
    for bad in ("0.2.0", "0.1.9", "0.3", "v0.3.0"):
        _refuses(root, _next(pr.current_version(root)), "2026-01-02", bad, words="")


def test_release_tag_workflow_reads_version_the_same_way():
    # release-tag.yml greps __version__ itself (no package import on the runner);
    # if the line's shape changes, both readers must change together.
    wf = (REPO / ".github/workflows/release-tag.yml").read_text(encoding="utf-8")
    assert "^__version__ = \"([^\"]+)\"$" in wf
    assert re.search(r'^__version__ = "([^"]+)"$',
                     (REPO / "ankusdrive/__init__.py").read_text(encoding="utf-8"), re.M)


# --- the release gate (release-tag.yml `gate` job, scripts/release_gate.py) ----------

_gspec = importlib.util.spec_from_file_location("release_gate", REPO / "scripts/release_gate.py")
rg = importlib.util.module_from_spec(_gspec)
_gspec.loader.exec_module(rg)
WF = REPO / ".github/workflows/release-tag.yml"


def _runs(conclusion, sha="abc1234def", n=7):
    """A GET .../actions/workflows/X/runs?status=completed&per_page=1 body."""
    if conclusion is None:
        return {"total_count": 0, "workflow_runs": []}
    return {"total_count": 1, "workflow_runs": [{
        "run_number": n, "head_sha": sha, "event": "schedule", "status": "completed",
        "conclusion": conclusion, "updated_at": "2026-12-01T09:40:00Z",
        "html_url": f"https://github.com/gchen19/AnkusDrive/actions/runs/{n}"}]}


def test_release_gate_passes_only_when_both_lanes_succeeded():
    code, lines = rg.decide({"heavy": _runs("success"), "paid": _runs("success")})
    assert code == 0 and lines[-1] == "Release gate: both lanes green.", lines
    for heavy, paid in (("failure", "success"), ("success", "failure"),
                        ("cancelled", "success"), ("success", "timed_out"),
                        (None, "success"), ("success", None)):
        code, lines = rg.decide({"heavy": _runs(heavy), "paid": _runs(paid)})
        assert code == 1, (heavy, paid, lines)
        assert lines[-1].startswith("::error::Release refused"), lines
    _, lines = rg.decide({"heavy": _runs("failure"), "paid": _runs(None)})
    assert "NOT OK  heavy-solves.yml: failure, run 7 on abc1234" in lines[0], lines
    assert lines[1] == "NOT OK  paid-evals.yml: no completed run on main", lines


def test_release_gate_override_needs_a_reason_and_logs_it():
    red = {"heavy": _runs("failure"), "paid": _runs("success")}
    code, lines = rg.decide(red, "CVE fix; the solver image is broken upstream\n::error::x")
    assert code == 0
    assert lines[-1] == ("::warning::Release gate SKIPPED with lanes not green. Reason: "
                         "CVE fix; the solver image is broken upstream ::error::x"), lines
    assert "NOT OK  heavy-solves.yml" in lines[0], "the skip must still record the red lane"
    for empty in ("", "   ", "\n"):
        code, lines = rg.decide(red, empty)
        assert code == 2 and "needs a non-empty skip_reason" in lines[-1]


def test_release_gate_cli_reads_the_api_bodies_and_writes_the_summary():
    import contextlib
    import io
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "h.json").write_text(json.dumps(_runs("success")), encoding="utf-8")
        (d / "p.json").write_text(json.dumps(_runs("failure", n=12)), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = rg.main(["--heavy", str(d / "h.json"), "--paid", str(d / "p.json"),
                            "--summary", str(d / "s.md")])
        md = (d / "s.md").read_text(encoding="utf-8")
    assert code == 1 and "::error::Release refused" in out.getvalue()
    assert md.startswith("## Release gate") and "paid-evals.yml: failure, run 12" in md
    assert "::error::" not in md, "annotations belong in the log, not the summary"


def _job(wf: str, name: str) -> str:
    """The text of one job under `jobs:` (to the next two-space-indented key)."""
    body = wf[wf.index("\njobs:\n"):]
    m = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", body, re.M | re.S)
    assert m, f"release-tag.yml has no {name!r} job"
    return m.group(1)


def test_release_tag_workflow_gates_before_tagging():
    wf = WF.read_text(encoding="utf-8")
    gate, tag = _job(wf, "gate"), _job(wf, "tag")
    # the gate reads runs with a read-only token and nothing more
    perms = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", gate).group(1)
    assert sorted(ln.split("#")[0].strip() for ln in perms.splitlines()) == \
        ["actions: read", "contents: read"], perms
    for name in ("heavy-solves", "paid-evals"):
        assert (REPO / ".github/workflows" / f"{name}.yml").is_file(), name
    assert "actions/workflows/${wf}.yml/runs?branch=main&status=completed&per_page=1" in gate
    assert "for wf in heavy-solves paid-evals" in gate
    assert "scripts/release_gate.py" in gate and "--skip-reason" in gate
    # the tag is pushed only after the gate passed
    assert re.search(r"needs: \[plan, gate\]", tag), tag
    assert "git push origin" in tag and "git push" not in gate + _job(wf, "plan")
    assert "contents: write" not in gate + _job(wf, "plan")
    # the emergency override: a dispatch input plus a required reason
    assert re.search(r"workflow_dispatch:\n\s+inputs:\n\s+skip_release_gate:", wf)
    assert "skip_reason:" in wf and "SKIP_REASON: ${{ inputs.skip_reason }}" in gate
    # a dispatch from a branch must not tag that branch
    assert 'if [ "$GITHUB_REF" != "refs/heads/main" ]' in _job(wf, "plan")


def test_publish_tells_the_website_after_the_release_exists():
    # www.ankusdrive.com reads the GitHub release (version, notes, .mcpb name), so
    # the dispatch must follow release-mcpb, which creates it. The release is out by
    # then, so a missing or broken SITE_DISPATCH_TOKEN must warn, never fail the run.
    wf = (REPO / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    job = _job(wf, "notify-site")
    assert "needs: release-mcpb" in job
    assert "if: startsWith(github.ref, 'refs/tags/v')" in job
    assert "permissions: {}" in job  # the workflow token gets nothing here
    assert "GH_TOKEN: ${{ secrets.SITE_DISPATCH_TOKEN }}" in job
    assert "repos/gchen19/ankusdrive.com/dispatches" in job
    assert "event_type=ankusdrive-release" in job
    run = job[job.index("run: |"):]
    assert "exit 1" not in run and "set -e" not in run
    assert re.search(r'if \[ -z "\$GH_TOKEN" \]; then\n.*\n\s+exit 0', run), run
    assert re.search(r"if gh api .*?\n\s*else\n", run, re.S), "a failed dispatch must fall to a warning"


PUB = REPO / ".github/workflows/publish.yml"


def _step(job: str, name: str) -> str:
    """One step of a job, from its `- name:` line to the next step."""
    m = re.search(rf"^      - name: {re.escape(name)}\n(.*?)(?=^      - |\Z)", job, re.M | re.S)
    assert m, f"no step {name!r}"
    return m.group(1)


def test_both_workflows_read_the_pin_as_the_script_does():
    # The pin line's shape is read by sed in release-tag.yml and publish.yml and by
    # prepare_release.analysis_pin; they must agree on the real pyproject.toml.
    toml = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    sed = r"""sed -nE 's/^ *"ankusdrive-analysis==([^"]+)",.*$/\1/p' pyproject.toml"""
    for wf in (WF, PUB):
        assert sed in wf.read_text(encoding="utf-8"), f"{wf.name} reads the pin differently"
    lines = re.findall(r'^ *"ankusdrive-analysis==([^"]+)",', toml, re.M)
    assert lines == [pr.analysis_pin(REPO)], lines
    init = (REPO / pr.ANALYSIS_INIT).read_text(encoding="utf-8")
    assert re.search(r'^__version__ = "([^"]+)"$', init, re.M), "analysis __version__ line changed shape"


def test_release_tag_publishes_analysis_before_ankusdrive():
    wf = WF.read_text(encoding="utf-8")
    assert "packages/ankusdrive-analysis/src/ankusdrive_analysis/__init__.py" in wf.split("jobs:")[0]
    plan, tag = _job(wf, "plan"), _job(wf, "tag")
    # a dev pin, a pin that is not the package's version, and an analysis-only bump all refuse
    assert "which is not a release and is never on PyPI" in plan
    assert '[ "$pin" != "$aver" ]' in plan and "they must match" in plan
    assert "releases with it" in plan
    # the analysis tag is pushed and published first, each publish names its package
    a_tag = tag.index("Tag ankusdrive-analysis first")
    a_pub = tag.index("-f package=ankusdrive-analysis")
    v_tag = tag.index("- name: Tag the version")
    v_pub = tag.index("-f package=ankusdrive\n")
    assert a_tag < a_pub < v_tag < v_pub, (a_tag, a_pub, v_tag, v_pub)
    assert 'git tag -a "$TAG" -m "ankusdrive-analysis $VERSION"' in tag


def test_publish_builds_the_package_its_tag_names():
    wf = PUB.read_text(encoding="utf-8")
    assert re.search(r'tags:\n\s+- "v\*"\n\s+- "analysis-v\*"', wf), "publish.yml must run on both tag kinds"
    build = _job(wf, "build")
    pkg = _step(build, "Which package")
    assert "refs/tags/analysis-v*) project=ankusdrive-analysis" in pkg
    assert "refs/tags/v*)          project=ankusdrive" in pkg
    assert 'package=${INPUT_PACKAGE} on ${GITHUB_REF}, which releases ${project}' in pkg
    assert 'python -m build "$DIR" --outdir dist' in build
    # ankusdrive's smoke install uses the analysis wheel from the same commit
    smoke = _step(build, "Smoke-test the wheel (no FreeCAD required)")
    assert "pip install --find-links /tmp/pair dist/*.whl" in smoke
    assert "refs/tags/analysis-v" in _step(build, "Real PyPI only from a release tag")


def test_ankusdrive_upload_waits_for_its_pinned_analysis():
    wf = PUB.read_text(encoding="utf-8")
    job = _job(wf, "publish-pypi")
    wait = job.index("Wait for the pinned ankusdrive-analysis on PyPI")
    upload = job.index("pypa/gh-action-pypi-publish@")
    assert wait < upload, "the wait must come before the upload"
    step = _step(job, "Wait for the pinned ankusdrive-analysis on PyPI")
    assert "if: needs.build.outputs.project == 'ankusdrive'" in step
    assert "https://pypi.org/pypi/ankusdrive-analysis/${PIN}/json" in step
    assert "exit 1" in step and "Nothing was uploaded" in step
    assert "url: https://pypi.org/project/${{ needs.build.outputs.project }}/" in job


def test_each_package_lists_its_own_server_json_and_only_ankusdrive_gets_the_bundle():
    wf = PUB.read_text(encoding="utf-8")
    reg = _job(wf, "publish-mcp-registry")
    assert './mcp-publisher publish "$SERVER_JSON"' in reg
    assert "SERVER_JSON: ${{ needs.build.outputs.server_json }}" in reg
    assert "server_json=${dir}/server.json" in _job(wf, "build")
    assert (REPO / "packages/ankusdrive-analysis/server.json").is_file()
    assert "if: needs.build.outputs.project == 'ankusdrive'" in _job(wf, "release-mcpb")


def test_release_and_eval_workflows_pin_actions_to_commits():
    for name in ("release-tag.yml", "paid-evals.yml", "publish.yml"):
        text = (REPO / ".github/workflows" / name).read_text(encoding="utf-8")
        uses = re.findall(r"uses:\s+(\S+)", text)
        assert uses, name
        for u in uses:
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", u), f"{name}: {u} is not pinned to a SHA"


def _discover():
    return [(n, f) for n, f in sorted(globals().items())
            if n.startswith("test_") and callable(f)]


def main():
    failures = []
    t_suite = time.time()
    tests = _discover()
    for name, fn in tests:
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            failures.append((name, traceback.format_exc()))
            print(f"  FAIL {name:44s} ({time.time() - t0:.2f}s)  {type(e).__name__}: {e}")
        else:
            print(f"  PASS {name:44s} ({time.time() - t0:.2f}s)")
    print()
    total = time.time() - t_suite
    if failures:
        print(f"== {len(failures)}/{len(tests)} failed  ({total:.1f}s) ==")
        for name, tb in failures:
            print(f"\n--- {name} ---\n{tb}")
        sys.exit(1)
    print(f"== {len(tests)}/{len(tests)} passed  ({total:.1f}s) ==")


if __name__ == "__main__":
    main()
