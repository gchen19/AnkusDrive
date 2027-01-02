# Contributing to AnkusDrive

Thanks for looking. Two things about this project are unusual enough that they are
the reason this file exists; everything else is a link to the README.

1. **FreeCAD is a prerequisite you install by hand.** There is no pip dependency
   that gives you one. The reflex `pip install -e '.[dev]' && pytest` will not
   work here, and the failure is confusing rather than informative.
2. **Every CI lane is GitHub-hosted, but the heavy solver lanes do not run on pull
   requests.** You will see checks on `main` that never appear on your PR. That is
   deliberate, and it is explained below, so you do not have to wonder whether
   something is broken.

If you only want to file a bug or ask a question, none of this applies — open an
issue. For a **security** problem, do not open an issue: see
[`SECURITY.md`](SECURITY.md).

By contributing you agree that your contribution is licensed under Apache-2.0, per
section 5 of [`LICENSE`](LICENSE). There is no CLA and no DCO sign-off. The
AnkusDrive word mark is separate from the code licence — see
[`TRADEMARKS.md`](TRADEMARKS.md) if you plan to fork and rename.

## Finding something to work on

- Open issues labelled
  [`help wanted`](https://github.com/gchen19/AnkusDrive/labels/help%20wanted) or
  [`good first issue`](https://github.com/gchen19/AnkusDrive/labels/good%20first%20issue)
  are ready for anyone to pick up.
  [#574](https://github.com/gchen19/AnkusDrive/issues/574) lists small starter tasks
  that need neither a paid API key nor a heavy solver.
- A bug fix, a missing test or a docs correction can go straight to a PR.
- Open an issue first for a new tool family, a new dependency, a renamed or removed
  tool, or a change to what an existing tool returns. Those may be declined on design
  grounds, and it is better to learn that before writing the code.

## Setting up a machine that can run the suite

Install FreeCAD 1.1.x and AnkusDrive as the [README's Setup
section](README.md#setup) describes — that part is the same for contributors as for
users. Then the two contributor-specific steps:

```bash
git clone https://github.com/gchen19/AnkusDrive.git && cd AnkusDrive
python3 -m venv .venv && .venv/bin/pip install -e packages/ankusdrive-analysis -e .
pip install "ruff==0.15.15"          # same version CI pins

bash tests/setup_local.sh            # wires this machine for the test suite
bash tests/run_all.sh                # the whole thing
```

`tests/setup_local.sh` is idempotent and downloads nothing. It reuses a FreeCAD
AppImage you already have (or `$FREECAD_HOME` / `$ANKUSDRIVE_APPIMAGE` if you point
it at one), symlinks `freecadcmd` onto `PATH`, and points `.venv/bin/python3` at
FreeCAD's *bundled* Python — which already ships numpy and Pillow.

`tests/test_fem_joints.py` needs a CalculiX that balances face-to-face contact, which the `ccx`
inside FreeCAD 1.1 does not. Install 2.24 and set `ANKUSDRIVE_CALCULIX_PATH` as the README's
[Target environment](README.md#target-environment) says, or its contact tests fail.

### Repository layout: two packages, one repo

The repo is a [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/)
(issue #573). `ankusdrive`, the FreeCAD server, is the root package. The CAD-neutral
analysis layer lives in `packages/ankusdrive-analysis` (import name
`ankusdrive_analysis`), which versions on its own and must never import
`ankusdrive`. `ankusdrive` pins it at an exact version, and between releases `main`
can be ahead of what PyPI has, so install both from the clone in one command, as above:
`pip install -e packages/ankusdrive-analysis -e .`.

The pure-Python analysis modules and `sheetmetal` live there now. Import them as
`ankusdrive_analysis.X` in new code; `ankusdrive.analysis.X` and
`ankusdrive.sheetmetal` are aliases kept so the worker's existing imports keep
working, and each is the same module object as the new name. Only
`ankusdrive/analysis/fsi_case.py` (and its `fsi_template/`) stays in `ankusdrive`,
because it drives the container solvers through `ankusdrive.solvers`. The FreeCAD
worker finds the package from a checkout without an install
(`ankusdrive/_workspace.py`), and `tests/test_workspace.py` pins the layout and the
aliases.

### The two-interpreter split — read this before running pytest directly

`tests/run_all.sh` is not a thin wrapper around `pytest`. It routes each test file
to one of two interpreters:

- **system `python3`** for tests that load FreeCAD (worker, integration, geometry),
  and for the static contract tests, which import nothing and need no dependencies;
- **`.venv/bin/python3`** for tests that need Pillow and numpy (render, some
  integration).

Running `pytest tests/` yourself will collect both halves under one interpreter and
produce a mess of import errors that look like real failures. Run `run_all.sh`, or
run a single file under the interpreter that file needs. Tests that cannot run under
the interpreter they got are written to **SKIP cleanly** rather than fail, so a
clean run with skips is a normal result on a partially provisioned machine.

### Gated suites

Two things do not run by default, and you should leave them that way unless you are
specifically working on them:

- `RUN_HEAVY_SOLVES=1` enables the live external-solver cases — OpenFOAM, Elmer,
  openEMS, Bempp, YADE, preCICE↔CalculiX, CalculiX warpage. Minutes each, a few
  flaky under load. The cheap analytic-oracle and case-structure halves run either
  way.
- `RUN_RELIABILITY=1` enables the reliability suites, which **call a paid LLM API**.
  Do not set it casually. See `tests/RELIABILITY.md`. The Layer D harness
  *validator* runs unconditionally and needs no API key, so a broken harness fails
  before any billable run.

## What CI runs, and how to reproduce each lane locally

| Check | Where it runs | Reproduce locally |
|---|---|---|
| `Lint + contracts (no FreeCAD)` | hosted | `ruff check ankusdrive tests`, `python3 -m compileall -q ankusdrive tests`, then `python3 tests/test_contracts.py`, `tests/test_naming.py`, `tests/test_compat_rename.py`, `tests/test_package_data.py` |
| `Secret scan (git history)` | hosted | `gitleaks git --log-opts="--all" --config .gitleaks.toml --redact --exit-code 1` |
| `Worker suite (hosted FreeCAD)` | hosted | `bash tests/run_all.sh` (the FreeCAD-side subset) |
| `Test suite (hosted FreeCAD 1.1)` | hosted Linux | `bash tests/run_all.sh` |
| `Test suite (hosted Windows, FreeCAD 1.1)` | hosted Windows | `pwsh tests\run_all.ps1` |
| `Core install (hosted Windows, Python 3.x)` | hosted Windows | `pip install -e .`, then the MCP stdio boot |
| `Heavy solver regressions` (lanes A–D) | hosted Linux amd64/arm64 + macOS, inside `ghcr.io/gchen19/ankusdrive-heavy` | `RUN_HEAVY_SOLVES=1 bash tests/run_all.sh` with the solvers installed; `tests/run_macos_heavy.sh` on a Mac |
| `FreeCAD weekly / stable / 1.1.3 (AppImage, not required)` | hosted Linux; Thursdays, on demand, and on PRs that change the lane | `scripts/install-freecad-appimage.sh --appimage <FreeCAD AppImage>`, then `ANKUSDRIVE_EXPECT_FREECAD=any python3 tests/test_worker.py` (and the FEM suites the workflow lists, `test_mating_dims.py`, `test_fillet_validation.py`, `test_reliability_scenarios.py`) |

Every lane runs on a GitHub-hosted runner; the project uses no self-hosted machines
(retired in #343). Branch protection requires the lint, secret-scan, hosted worker,
hosted Linux and hosted Windows suites. The FreeCAD-weekly cells are left out on purpose: a broken FreeCAD
weekly build must not block merges. The stable cell is also the only CI that runs FreeCAD 26.3, which the
README lists as supported; see [Supported FreeCAD versions](README.md#supported-freecad-versions).

Green CI is not "everything ran": a live test whose solver is absent SKIPs. What CI
deliberately does **not** exercise, and what covers each gap instead, is listed in
[`tests/TEST_PLAN.md`](tests/TEST_PLAN.md#what-ci-does-not-cover).

### Why your fork's PR sees fewer checks

Two separate mechanisms, and it is worth knowing which is which:

- **Workflows that need approval.** GitHub holds the workflow runs on every outside
  contributor's PR, not only the first one, until a maintainer approves them. A new
  push needs a new approval. If your PR shows no checks, or they sit at "waiting",
  that is what is happening.
- **`Heavy solver regressions` is not on `pull_request` for anyone**, fork or not.
  Those solves take minutes and a couple are flaky under load, so gating merges on
  them would re-introduce exactly the flakiness the split removed. They run on
  pushes to `main`, nightly, and on demand via `workflow_dispatch`.

- **`Agent review` skips fork PRs.** A maintainer's PR from a branch in this repo
  gets an automated Claude review, posted as one comment that is updated on each
  push. A PR from a fork gets no secrets, so the check passes with a note that it
  was not reviewed, and a maintainer reads it by hand. The review is advisory: a red result flags something for the maintainer
  to look at, but it is not a required check and never approves a PR. A maintainer
  merges.

So: fewer checks on a fork PR is not a judgement about you. If a change needs the
heavy lanes to be believed, say so in the PR and the maintainer will run them.

## Adding a tool

This is the part you cannot guess from reading one file, so here it is explicitly.

Every capability is registered **more than once, by hand**, and the registries are
authored independently. `tests/test_contracts.py` enforces the whole contract by
static parsing — it imports neither `worker.py` nor `mcp_server.py`, so it needs no
FreeCAD and runs in seconds. Miss one of these and a test fails, usually far from
the code you wrote.

1. **The pure core** — `ankusdrive/<name>.py`, or `packages/ankusdrive-analysis/src/ankusdrive_analysis/<name>.py` for
   an analysis family. FreeCAD-free, plain stdlib import. *All* the arithmetic lives
   here, so it unit-tests in milliseconds without a CAD kernel. The worker layer
   reads geometry and delegates every decision down to this.
2. **`ankusdrive/worker.py`** — the `@handler("your_tool")` that runs inside
   FreeCAD's interpreter.
3. **`ankusdrive/mcp_server.py`** — the `@mcp.tool()` wrapper, **same name**,
   dispatching via `_call("your_tool", ...)`. A copy-pasted `_call` target is the
   classic silent break and is a test failure here. The docstring is the only spec
   the calling agent ever sees: it needs a real summary line and it **must describe
   what the tool returns** — name the keys. There is a grandfather list for legacy
   tools; it is closed to new entries.

   A hand calculation or manufacturing check whose handler is one call into the
   analysis package is written instead in
   `packages/ankusdrive-analysis/src/ankusdrive_analysis/mcp_tools.py`, with
   `_run("your_tool", ...)` where the wrapper would call `_call`, and listed in its
   `TOOLS` and `TARGETS`. Both servers take it from there: `ankusdrive mcp` sends it
   to the worker, `ankusdrive-analysis mcp` runs it in-process.
   `tests/test_analysis_mcp.py` fails if such a tool is written in `mcp_server.py`.
4. **`tests/determinism_registry.py`** — classify it, or
   `test_every_tool_has_a_determinism_class` trips. A kwargs-only closed-form tool
   goes in `EXACT_TOOLS` **and** gets an `ANALYSIS_SWEEP` entry (that is the bitwise
   sweep). A solver or `*_submit` result goes in `BOUNDED_TOOLS` with a documented
   envelope. Geometry and page-reading tools go in `NOT_YET_CLASSIFIED` with a
   comment — a last resort, and a ratchet: names come off it, not onto it.
5. **`tests/run_all.sh` *and* `tests/run_all.ps1`** — both. Adding only the first
   makes the Windows CI lane silently skip your suite.
6. **The README capability table** — the domain table under *Layer 1 — typed MCP
   tools*. One row per family. It is how anyone finds out the tool exists.
7. **`tests/test_worker.py`** — any `add_*`-prefixed tool must appear in
   `_producer_specs` or in `_ADD_NOT_SOLID`, or
   `test_every_add_command_has_a_producer_smoke` fails. Anything in
   `_producer_specs` is then asserted to come back as a watertight solid.
8. **`ankusdrive/tool_annotations.py`** — put the tool in exactly one of `READ_ONLY`,
   `ADDITIVE` or `DESTRUCTIVE` (with its reason). The server refuses to import with an
   unclassified tool, and `tests/test_tool_annotations.py` fails first. The rules are in
   the module docstring. When in doubt, pick the less permissive class: wrongly marking a
   tool read-only lets a client run a change without asking. If your handler shows a
   mutation signal but really is read-only, that exemption needs a written reason.
9. **`ankusdrive/toolsets.py`**: add the tool to exactly one family. `core` only if a
   session without it is broken (documents, modeling, measurement, status, jobs). Every
   other family can be switched off, and a disabled family costs no context. The
   server refuses to import with an unassigned tool, and `tests/test_toolsets.py`
   fails first. A tool added to `core`, `drawings` or `fem` also counts against the
   bundle default's token budget in `tests/test_toolsets_budget.py`.

Three more that apply when they apply:

- **Every optional parameter of the underlying analysis function must be exposed**
  by the wrapper, or the divergence must be listed with a written reason in the
  wrapper-drift allowlist. A silently swallowed parameter is a capability the agent
  cannot reach.
- **`escalate_to` targets** must be registered tools, and the docstring must name
  the escalation — for a screen that hands off to a heavier analysis.
- **Package data**, if the tool loads a corpus (materials, standards, rheology, an
  FSI case template). `tests/test_package_data.py` builds a real wheel and sdist and
  re-derives the expected file list *from the loaders themselves*, so an omission
  fails in CI rather than at a pip-installed user's first call.

**Conventions worth copying rather than re-deriving.** Tests here are standalone
scripts, not pytest: `_check(label, got, want)` / `_ok(label, cond, detail)` helpers
printing PASS/FAIL, and a `main()` that lists every test function and returns 1 on
failure. Test both sides — a case that must pass and a case that must fail. Every
estimator returns a `fidelity` of `"exact"` or `"correlation"`, and for a
correlation an honest `band_pct`; say in the docstring which part is exact
arithmetic and which part is convention. `ankusdrive/inspection.py` with
`tests/test_inspection.py` is the closest thing to a canonical template.

## Pull requests

- **One issue per PR.** Reference it: `Fixes #123`. If the PR does one item of a
  larger issue, write `Part of #123` and name the item, so merging does not close the
  rest.
- **Subject line style** follows what is already in the log:
  `scope: what changed (#123)`. It is not Conventional Commits and does not need to
  be. Write the *effect*, not the mechanism — `boolean_op: name the two degenerate
  cuts instead of reporting a volume` rather than `fix boolean_op`.
- **`main` is squash-merged and linear.** Force-push and deletion are blocked. Your
  PR title becomes the commit subject, so it is worth writing.
- **Merging is the maintainer's call; the timing is automatic.** `CODEOWNERS` routes
  every review request to the maintainer, who approves a PR by turning on
  auto-merge. It then lands once the required checks are green. Routine Dependabot
  bumps (action patch/minor, pip patch) turn auto-merge on themselves
  (`dependabot-automerge.yml`).
- **Add a `CHANGELOG.md` entry** under `## [Unreleased]` for anything a user would
  notice. Skip it for pure refactors and CI plumbing that changes no behaviour.
- **Explain the failure, not just the fix.** The commit log here is written on the
  assumption that the next person needs to know what was actually wrong. A PR body
  that names the failure mode is worth more than one that lists the diff.
- **Report only the checks you ran**, and name the ones you could not run (no
  FreeCAD, no API key, one OS). A gap you state is easy for a maintainer to fill.
- **AI-assisted PRs are welcome.** Much of this repo is written that way. Say which
  tool you used, read every line before you submit it, and be ready to answer review
  questions about it yourself.

Before pushing, the fast lane takes seconds and catches most of what CI would:

```bash
ruff check ankusdrive tests && python3 tests/test_contracts.py
```

### How a PR is reviewed

The same steps apply to every outside PR, so you can check your own against them first.
For the maintainer, this is the checklist:

1. **Read the whole diff before approving the workflow runs.** Approving runs the
   PR's code. Look hardest at `.github/`, `scripts/`, `tests/run_all.*`, dependency
   changes and anything that reaches the network. Repeat this after each new push.
2. **Confirm the problem on `main`.** Reproduce the bug, or show that the gap exists.
   A PR whose problem cannot be reproduced gets a question, not a merge.
3. **Confirm the change fixes it.** Run the PR in a separate worktree with no API keys
   in the environment. A new test must fail without the change. If the PR claims a
   number, check the number.
4. **Check the scope and the registries**: one issue, no unrelated edits, and every
   place in [Adding a tool](#adding-a-tool) if it adds one.
5. **Run what the contributor could not**: the heavy lanes (`heavy-solves.yml`), or
   the paid evals for a change to tool descriptions or an eval corpus. The free checks
   show that an eval case is well formed, not that a model answers it.
6. **Reply with a decision**: merge, changes requested, or closed with the reason. Say
   what was verified, and mark each comment as **blocking** or **optional**. Optional
   comments never hold up a merge.

If only a small fix is left and the PR allows maintainer edits, the maintainer may push
it to your branch instead of asking for another round. The squash commit keeps you as
its author.

## Releasing

For the maintainer, recorded here so it is not folklore:

1. Make sure `CHANGELOG.md` has a `## [Unreleased]` section that opens with the
   release's paragraph. Then run `scripts/prepare_release.py X.Y.Z`. It bumps
   `__version__` in `ankusdrive/__init__.py` (the single source; `pyproject.toml`
   reads it dynamically) and the four copies the fast lane holds to it: both
   `version` fields in `server.json`, and `version` in `mcpb/manifest.json` plus the
   `version` and `ankusdrive==` pin in `mcpb/pyproject.toml`. It also renames the
   Unreleased section to the version with today's date and moves the compare links.
   It refuses, and writes nothing, if any of that is not where it expects.
   **`ankusdrive-analysis` releases with it** (#573). `ankusdrive` pins it exactly,
   so pass `--analysis A.B.C` whenever the analysis package changed or its pin is a
   `.dev` version (the script refuses a release pinned to one, since `.dev` versions
   are never on PyPI). That also bumps `__version__` in
   `packages/ankusdrive-analysis/src/ankusdrive_analysis/__init__.py`, both `version`
   fields in `packages/ankusdrive-analysis/server.json`, and the
   `ankusdrive-analysis==` pin in `pyproject.toml`.
2. Open the result as a PR titled `release: X.Y.Z` and merge it. **Merging is the
   release:** there is no separate tag step.
3. `release-tag.yml` sees the new `__version__` on `main`, tags the merge commit
   `vX.Y.Z`, and dispatches `publish.yml` on the tag. That run verifies the tag
   matches the version and uploads to PyPI by OIDC trusted publishing — there is no
   API token to leak — then publishes `server.json` to the MCP Registry and builds
   `ankusdrive-X.Y.Z.mcpb`. Pushing a `vX.Y.Z` tag by hand still works the same way.
   `workflow_dispatch` with `target=testpypi` dry-runs the PyPI half (`package`
   picks which one).
   When the pinned `ankusdrive-analysis` version has no `analysis-vA.B.C` tag yet,
   the same run tags it too and publishes it **first**, to PyPI and as
   `io.github.gchen19/ankusdrive-analysis` on the MCP Registry. The `ankusdrive`
   upload waits up to 20 minutes for that exact version on PyPI and uploads nothing
   if it never appears, so `pip install ankusdrive` never meets a pin it cannot
   resolve. By hand, push `analysis-vA.B.C` before `vX.Y.Z`. The one-time PyPI setup
   is done: 0.1.0 was published on 2026-12-22 from a hand-pushed tag, and the `pypi`
   environment admits `analysis-v*` tags. TestPyPI has no `ankusdrive-analysis`
   project yet; a dry run there needs a pending publisher first (environment
   `testpypi`). The first `ankusdrive` that needs the package is 0.7.0.
   **Before tagging, it checks the two lanes that never run on a PR:** the latest
   completed `heavy-solves.yml` and `paid-evals.yml` runs on `main` must both have
   succeeded (`scripts/release_gate.py`). If either is red, cancelled or missing,
   nothing is tagged. Get the lane green (or re-run it), then run `release-tag.yml`
   from the Actions tab on `main`. For an emergency release, dispatch it with
   `skip_release_gate` checked and a `skip_reason`; the reason is written into the
   run's log and summary. A `vX.Y.Z` tag pushed by hand goes straight to
   `publish.yml` and is not gated.
4. The GitHub release is created by that same run, with the changelog section as its
   notes and the `.mcpb` (plus its `.sha256`) attached. The changelog is the source; the
   release page is a copy of it, not a second draft. The run titles it `X.Y.Z` — add
   the descriptive half by hand. A release you create before the run finishes keeps
   its notes; the run only attaches the bundle.
   Last, the run's `notify-site` job asks [ankusdrive.com](https://www.ankusdrive.com)
   to rebuild, which reads the new release (version, notes, `.mcpb` name) and this
   repo at the tag (README's supported FreeCAD versions, `pyproject.toml`'s Python
   classifiers, `ankusdrive/toolsets.py`'s tool counts). Keep those three in step
   with the release, and the site follows. The job needs the `SITE_DISPATCH_TOKEN`
   secret (a fine-grained token for `gchen19/ankusdrive.com` with Contents: Read
   and write); without it the job only warns and the site catches up within the hour.
5. Once PyPI has the release, run `scripts/update_plugin.py X.Y.Z` and merge the result.
   That moves `plugins/ankusdrive/` (the Claude Code and Codex plugin) to the new
   version. It cannot go in the release PR, because the plugin's `uv.lock` records the
   hash of the wheel on PyPI. Users get plugin changes, skill edits included, when this
   version moves. `tests/test_plugin.py` fails the next release PR if this step was
   skipped. After editing `skills/`, run the script with no version to refresh the
   plugin's copy.

## Code of conduct

Participation is governed by [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).
