"""MCP Registry contract (issue #201) — server.json must describe the release it ships with.

AnkusDrive is listed on the official MCP Registry twice (#573, step 7):
``io.github.gchen19/ankusdrive`` from ``server.json``, published on every ``v*``
tag, and ``io.github.gchen19/ankusdrive-analysis`` from
``packages/ankusdrive-analysis/server.json``, published on every ``analysis-v*``
tag. ``publish.yml`` publishes each right after its PyPI upload, and the registry
accepts it only if three things line up — none of which fails anywhere *before*
the tag is pushed, at which point the PyPI version is already burned:

  * **version** — ``server.json`` ``version`` and ``packages[0].version`` both
    equal the package's ``__version__``. A release PR that bumps ``__init__.py`` and
    forgets this file would publish a registry entry pointing at the previous
    release, or fail the job after PyPI has the new one.
  * **ownership** — PyPI ownership is proven by an ``mcp-name: <name>`` token in
    the README as uploaded, followed by a boundary (whitespace or ``-->``). Delete
    that comment in a README tidy-up and every later publish is refused.
  * **identity** — the package identifier is the PyPI project name, the launch
    argument is the real stdio subcommand, the env var is one the client actually
    reads, and the description fits the registry's 100-character limit.

Like ``test_naming.py`` this imports NEITHER the package nor any third-party
module: it reads files as text. Pure stdlib, milliseconds, no FreeCAD.

Run:  python3 tests/test_mcp_registry.py
"""
import json
import re
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ANALYSIS = REPO / "packages" / "ankusdrive-analysis"
NAME = "io.github.gchen19/ankusdrive"

# One row per registry listing. root: where its pyproject.toml and README.md live.
LISTINGS = [
    {"name": NAME, "root": REPO, "init": REPO / "ankusdrive" / "__init__.py",
     "script": r'^ankusdrive\s*=\s*"ankusdrive\.cli:main"', "env_reader": REPO / "ankusdrive" / "client.py"},
    {"name": "io.github.gchen19/ankusdrive-analysis", "root": ANALYSIS,
     "init": ANALYSIS / "src" / "ankusdrive_analysis" / "__init__.py",
     "script": r'^ankusdrive-analysis\s*=\s*"ankusdrive_analysis\.mcp_server:main"',
     "env_reader": ANALYSIS / "src" / "ankusdrive_analysis" / "mcp_server.py"},
]
_TOKEN = re.compile(r"mcp-name:\s*(\S+?)(?=\s|-->|<|$)")


def _server(row):
    return json.loads((row["root"] / "server.json").read_text(encoding="utf-8"))


def _package(row):
    pkgs = _server(row)["packages"]
    assert len(pkgs) == 1, f"{row['name']}: expected exactly one package entry, found {len(pkgs)}"
    return pkgs[0]


def _pkg_version(row):
    src = row["init"].read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', src, re.M)
    assert m, f"no __version__ line in {row['init'].relative_to(REPO)}"
    return m.group(1)


def _toml(row):
    return (row["root"] / "pyproject.toml").read_text(encoding="utf-8")


def test_versions_match_the_package():
    for row in LISTINGS:
        want, s = _pkg_version(row), _server(row)
        assert s["version"] == want, \
            f"{row['name']}: server.json version {s['version']!r} != __version__ {want!r} — bump both together"
        assert _package(row)["version"] == want, \
            f"{row['name']}: packages[0].version {_package(row)['version']!r} != __version__ {want!r}"


def test_readme_proves_ownership():
    for row in LISTINGS:
        readme = (row["root"] / "README.md").read_text(encoding="utf-8")
        # The registry's rule: the token must be followed by a boundary, so a name
        # glued to punctuation ("…/ankusdrive.") does not count. Mirror it exactly.
        hits = _TOKEN.findall(readme)
        assert hits, f"{row['name']}: its README has no `mcp-name:` token — the registry will refuse the publish"
        assert set(hits) == {row["name"]}, f"README mcp-name token(s) {hits} != {row['name']!r}"
        assert _server(row)["name"] == row["name"], \
            f"server.json name {_server(row)['name']!r} != {row['name']!r}"


def test_readme_is_the_uploaded_readme():
    """The token only proves anything if README.md is what PyPI receives."""
    for row in LISTINGS:
        assert re.search(r'^readme\s*=\s*"README\.md"', _toml(row), re.M), \
            f"{row['name']}: pyproject.toml no longer uploads README.md — the mcp-name token would not reach PyPI"


def test_package_identity():
    for row in LISTINGS:
        toml = _toml(row)
        project = re.search(r'^name\s*=\s*"([^"]+)"', toml, re.M).group(1)
        pkg = _package(row)
        assert pkg["registryType"] == "pypi"
        assert pkg["identifier"] == project, f"identifier {pkg['identifier']!r} != PyPI name {project!r}"
        assert pkg["transport"] == {"type": "stdio"}
        args = [a.get("value") for a in pkg.get("packageArguments", [])]
        assert args == ["mcp"], f"{row['name']}: launch args {args} — the stdio server is `{project} mcp`"
        assert re.search(row["script"], toml, re.M), \
            f"the `{project}` console script moved — uvx would no longer launch the server"


def test_the_analysis_server_has_an_mcp_subcommand():
    src = (ANALYSIS / "src" / "ankusdrive_analysis" / "mcp_server.py").read_text(encoding="utf-8")
    assert 'add_parser("mcp"' in src, "ankusdrive-analysis no longer has an `mcp` subcommand"


def test_env_vars_are_real():
    """An advertised variable the code never reads is a silent no-op for the user."""
    for row in LISTINGS:
        reader = row["env_reader"].read_text(encoding="utf-8")
        for var in _package(row).get("environmentVariables", []):
            assert f'"{var["name"]}"' in reader, \
                f"server.json advertises {var['name']} but {row['env_reader'].name} never reads it"
            assert var.get("isRequired") is False, \
                f"{var['name']} marked required — FreeCAD is auto-discovered, nothing is mandatory"


def test_description_fits():
    for row in LISTINGS:
        d = _server(row)["description"]
        assert 1 <= len(d) <= 100, f"{row['name']}: description is {len(d)} chars; the registry caps it at 100"


def test_listings_are_distinct():
    """Two server.json files that named one listing would overwrite each other."""
    names = [_server(row)["name"] for row in LISTINGS]
    ids = [_package(row)["identifier"] for row in LISTINGS]
    assert len(set(names)) == len(names) and len(set(ids)) == len(ids), (names, ids)


def test_the_checks_can_fail():
    """Guard the guard: the ownership regex must reject what the registry rejects."""
    assert _TOKEN.findall(f"<!-- mcp-name: {NAME} -->") == [NAME]
    assert _TOKEN.findall(f"mcp-name: {NAME}\n") == [NAME]
    assert _TOKEN.findall(f"see mcp-name: {NAME}.") != [NAME], "trailing punctuation must not match"
    # A README carrying the other listing's token proves nothing for this one.
    assert set(_TOKEN.findall(f"<!-- mcp-name: {NAME}-analysis -->")) != {NAME}


def _discover():
    g = globals()
    return [(n, g[n]) for n in sorted(g) if n.startswith("test_") and callable(g[n])]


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
