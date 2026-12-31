#!/usr/bin/env bash
# Run the full AnkusDrive test suite. Two interpreters:
#   - system python3 for FreeCAD-loading tests (worker, integration, etc.)
#   - .venv python3 for tests that need Pillow + numpy (render, integration)
# Both are wired so the same test files just work under either.
#
# Reliability suites (Layers A-D, real models) are GATED behind RUN_RELIABILITY=1
# because they cost API credits. See tests/RELIABILITY.md. The Layer D *harness
# validator* (grader negative control + scripted stub) runs unconditionally — it
# needs no API, so a broken harness fails CI before any paid run.
#
# Usage:  bash tests/run_all.sh
set -e
cd "$(dirname "$0")/.."

# FEM scratch sweep. tests/fem_scratch.py removes each ccx working directory on
# normal interpreter exit, but atexit does not run when a solve gets SIGKILLed
# (earlyoom, a runner cancel), and those directories are not small -- a modal
# solve leaves an 8 MB Mesh.frd. So sweep once more on the way out. Named
# directories ONLY, and only on EXIT: TMPDIR is shared by the nine self-hosted
# runners on this box, so a glob (or a sweep on entry) would delete scratch
# belonging to a concurrent run. The worker's own mkdtemp gate scratch cleans
# itself up and is deliberately not touched here.
FEM_SCRATCH_NAMES="modal buckle thermal fem_decomp nl_tension nl_elastica \
integration_fem probe_det_fem edit_baseline edit_edited neg_fem"
_fem_scratch_sweep() {
    [ -n "$ANKUSDRIVE_KEEP_SCRATCH" ] && return 0
    for n in $FEM_SCRATCH_NAMES; do
        rm -rf "${TMPDIR:-/tmp}/ankusdrive_$n"
    done
    return 0
}
trap _fem_scratch_sweep EXIT

# The repo .venv when present (the AppImage two-interpreter split), else the
# running python3 — a machine where ONE env satisfies every import (hosted CI's
# conda env, a dev box with global deps) runs the whole suite under it. Without
# the fallback, every unguarded $VENV_PY line dies with exit 127 on a tree that
# simply has no .venv.
VENV_PY=".venv/bin/python3"
[ -x "$VENV_PY" ] || VENV_PY="python3"

# Lint first — mirrors the CI "Fast checks" workflow (.github/workflows/fast-checks.yml)
# so a ruff E9/pyflakes error (unused name, bad import, syntax) is caught locally
# before it reaches CI. Same command + pyproject.toml config CI uses. Resolve ruff
# from the venv, else PATH; if it isn't installed, warn loudly and continue (so the
# suite still runs) rather than silently passing the lint gate.
echo "== Lint (ruff E9,F — mirrors CI fast-checks; config in pyproject.toml) =="
if [ -x ".venv/bin/ruff" ]; then RUFF=".venv/bin/ruff"
elif command -v ruff >/dev/null 2>&1; then RUFF="ruff"
else RUFF=""; fi
if [ -n "$RUFF" ]; then
    "$RUFF" check ankusdrive packages tests
else
    echo "  WARNING: ruff not found — 'pip install ruff==0.15.15' to lint locally as CI does (skipping)"
fi

echo
echo "== Static contracts (registry parity + docstrings + escalate_to integrity + determinism-class coverage; no FreeCAD) =="
python3 tests/test_contracts.py

echo
echo "== Workspace (ankusdrive on top of ankusdrive-analysis; live half needs freecadcmd) =="
python3 tests/test_workspace.py

echo
echo "== Sidecar format ankusdrive.sidecar/1 (#573; live half needs freecadcmd) =="
python3 tests/test_sidecar.py

echo
echo "== Analysis MCP server: ankusdrive-analysis mcp serves the pure tools as ankusdrive does (#573) =="
# Static parity runs anywhere; the live tier needs the mcp SDK and probes for an
# interpreter that has it (#317), SKIPping only if none does.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_analysis_mcp.py; else python3 tests/test_analysis_mcp.py; fi

echo
echo "== Naming: the pre-rename name stays gone (#295; no FreeCAD) =="
# Greps every tracked file and path for the old project name against a small,
# self-validating allowlist. Cheap insurance against a pre-rename branch merging
# a second name for one thing back in.
python3 tests/test_naming.py

echo
echo "== PII: nobody's machine gets into the tree (#303; no FreeCAD) =="
# gitleaks hunts credentials, so a home directory or runner hostname sails
# through it (#320 did). Structural rules catch ANY contributor's shared local
# paths and tailnet hosts; SHA-256 fingerprints catch the known identifiers.
python3 tests/test_pii.py

echo
echo "== CI parity diff: a green job's untested coverage is reported (#342; no FreeCAD) =="
# The gate on retiring the self-hosted runners (#343). A parser that matched
# nothing would report perfect parity, so the vacuous log is asserted too.
python3 tests/test_ci_parity_diff.py

echo
echo "== CI runner capacity: a nightly that never got a runner is not a failure (#515; no FreeCAD) =="
# heavy-solves-retry.yml re-runs a red heavy-solves run only when every non-passing
# job never reached a runner. Calling a real failure "capacity" would hide it.
python3 tests/test_ci_runner_capacity.py

echo
echo "== Rename leftovers: old spellings ignored + named by doctor, DP_* props kept (#295, #519) =="
# 0.6 removed the env / config / solver-dir / CLI shims. Each removal fails
# SILENTLY on an unmigrated box (an unset override auto-discovers), so doctor
# naming them is asserted, as is the DP_* property fallback that stays.
python3 tests/test_compat_rename.py

echo
echo "== Packaging: the BUILT wheel/sdist carries every runtime corpus (no FreeCAD) =="
# Builds a real distribution into a temp dir and re-derives the expected data-file
# list from the loaders themselves, so a package-data omission (#234, #249) fails
# here instead of at a pip-installed user's first thread()/pipe()/write_fsi_case().
# Picks its own backend: `python -m build` when importable, else setuptools' PEP 517
# hooks (what the system python3 has), else `pip wheel`; SKIPs if none is available.
python3 tests/test_package_data.py

echo
echo "== Cross-platform FreeCAD discovery + doctor + the Windows core installer (no FreeCAD) =="
# Fakes each OS's discovery branch, so the Windows/macOS paths are covered from Linux —
# including the static contract on scripts/install-core.ps1 and pyproject's Python
# range (#279), which must fail HERE rather than on a user's first run.
python3 tests/test_windows_support.py

echo
echo "== MCP server boots over stdio with FreeCAD unresolved (#279) =="
# Needs the `mcp` SDK, not FreeCAD. $VENV_PY may be FreeCAD's bundled python (no mcp);
# the test probes for an interpreter that has it (#317) and SKIPs only if none does.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_mcp_boot.py; else python3 tests/test_mcp_boot.py; fi

echo
echo "== Toolset token budget: the bundle default's real tools/list (#377) =="
# Starts the server over stdio with the Claude Desktop default families and with
# `all`; needs the `mcp` SDK, not FreeCAD, and SKIPs when mcp is importable nowhere.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_toolsets_budget.py; else python3 tests/test_toolsets_budget.py; fi

echo
echo "== run_script gate: unregistered when off, worker refuses agent code (#378) =="
# All three tiers: static, the real server's tool list, and the FreeCAD worker refusing
# an origin="mcp" call while package-internal run_script still executes.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_run_script_gate.py; else python3 tests/test_run_script_gate.py; fi

echo
echo "== Renders as MCP image content, not base64 text (review item 10) =="
# Static, the real server module with a stubbed worker (image blocks, base64 mode, the
# journal digest over what the client got), and a real FreeCAD box over stdio.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_image_results.py; else python3 tests/test_image_results.py; fi

echo
echo "== One structured error for every failed tool call (review item 11) =="
# Static, the real server module with a stubbed worker (each failure's code over the
# MCP call path, journal error_code), and real FreeCAD failures over stdio.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_structured_errors.py; else python3 tests/test_structured_errors.py; fi

echo
echo "== Session journal: every tool call recorded, no result changed (#407) =="
# Static wrapper contract, every registered tool journaled through FastMCP, and a real
# worker build (handles, transaction depth, a new worker pid after restart_worker).
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_session_journal.py; else python3 tests/test_session_journal.py; fi

echo
echo "== Multi-agent safety + a lost worker call: concurrency, workspaces, timeouts (#167, #516) =="
# Fake-worker tier (plain-Python stand-in for freecadcmd: a timed-out call kills and
# replaces its worker, journal order = execution order), the server pool with that
# fake (respawn after a timeout, the idle reaper spares a busy workspace), and the
# real-FreeCAD tier. Was in no runner before; it guards exactly this area.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_mcp_concurrency.py; else python3 tests/test_mcp_concurrency.py; fi

echo
echo "== Replay: journal -> script that regenerates the session (#408) =="
# Exporter on synthetic journals, Session against a stub server, and a real round trip:
# record through the MCP tool layer, export, run in a fresh interpreter, compare.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_replay.py; else python3 tests/test_replay.py; fi

echo
echo "== Geometry fingerprints: a replay that builds another shape fails (review item 7) =="
# Static tier (the fingerprint, the comparison, the client hook, the journal entry, the
# exported s.geometry line, Session.geometry); the worker tier records a real session
# and replays it unchanged (passes), with a hole moved and with a box reproportioned to
# the same volume (both fail), and reports the cost per call.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_geometry_fp.py; else python3 tests/test_geometry_fp.py; fi

echo
echo "== Rationale and requirement ids on model changes (review item 8) =="
# Static tier (validation, what a note explains, the journal's attachment rules, the
# script comments, both ledgers, redaction, registration); the worker tier records a
# real session with the on-disk journal on, replays the annotated script, and reads the
# notes back from the journal file's ledger and from the saved .FCStd.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_rationale.py; else python3 tests/test_rationale.py; fi

echo
echo "== FreeCAD workbench for the Addon Manager (#571) =="
# Static tier (both package.xml files, icons, config merging, discovery, the publish
# script); the FreeCAD tier reads both package.xml files with FreeCAD's own parser.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_freecad_addon.py; else python3 tests/test_freecad_addon.py; fi

echo
echo "== session_transcript tool: read-only, writes nothing, no replay-as-tool (#409) =="
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_session_transcript.py; else python3 tests/test_session_transcript.py; fi

echo
echo "== Durable journal: opt-in on-disk record, retention, redaction, export (#433) =="
# Stub-tool tier (off by default, header + one line per call, run_script verbatim +
# hashed, unwritable dir never breaks a call, caps, redaction, file -> same script) and
# a server tier: journal_export of the live session equals session_transcript.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_journal_durable.py; else python3 tests/test_journal_durable.py; fi

echo
echo "== Provenance attached to a saved .FCStd: which calls, reopen, redaction (#462) =="
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_fcstd_provenance.py; else python3 tests/test_fcstd_provenance.py; fi

echo
echo "== Solver case directories: one root, a stated retention (#437) =="
# Static tier (the reaping policy, the grace window, the GPL runner's boundary, and
# that no handler still strands a directory); the worker tier needs FreeCAD and runs a
# real solve to check its case_dir lands under the root and survives the job.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_case_cleanup.py; else python3 tests/test_case_cleanup.py; fi

echo
echo "== Solver decks: a drifted replay says which input file moved (#437) =="
# Static tier (the manifest, once-per-job snapshots, the transcript comparison, and
# an AST sweep that every solver launch records its deck); the worker tier runs a real
# CalculiX FEM solve, and the solver tier Elmer plus a recorded transcript replayed
# with one input changed.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_case_deck.py; else python3 tests/test_case_deck.py; fi

echo
echo "== Analysis provenance: a transcript that audits simulations and solvers (#433) =="
# Static tier (the environment record, home-collapsed solver paths, drift, and the
# exporter keeping/checking analysis and solve results); the server tier needs mcp and
# the solver tier a real Elmer, both SKIP with a reason when absent.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_audit_provenance.py; else python3 tests/test_audit_provenance.py; fi

echo
echo "== Regeneration round trip: record CAD+FEM, export, replay fresh, compare (#410) =="
# Needs mcp + FreeCAD (SKIPs without); the FEM half needs CalculiX and says so if absent.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_regeneration_roundtrip.py; else python3 tests/test_regeneration_roundtrip.py; fi

echo
echo "== MCP tool suite over stdio, driving the real worker (#288) =="
# The other half of the MCP surface: test_mcp_boot proves the server SPEAKS, this
# proves the tools WORK — documents, primitives, restart-clears-state, a CalculiX
# cantilever through the MCP layer. Needs FreeCAD as well as the `mcp` SDK, which
# is why it is here and not in the hosted core-install lane. It resolves its own
# interpreter (#288) and SKIPs, saying so, when `mcp` is importable nowhere.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_mcp.py; else python3 tests/test_mcp.py; fi

echo
echo "== Reviewer scenarios: docs/REVIEWER_GUIDE.md's three example prompts (#368) =="
# The plate, the cantilever-vs-beam-theory FEM, and the drawing + manufacturability
# gate, driven over MCP in the extension's default configuration; the guide quotes
# these numbers. Needs FreeCAD and the mcp SDK.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_reviewer_scenarios.py; else python3 tests/test_reviewer_scenarios.py; fi

echo
echo "== A/B panel — fair arms, honest grader (free; SKIPs without pyyaml / cadquery) =="
python3 tests/test_ab_panel.py

echo
echo "== Solver panel and benchmark: honest marking (free) =="
python3 tests/test_solver_panel.py

echo
echo "== Magnitude bands: no shipped material outside, no unit slip inside =="
python3 tests/test_plausibility.py

echo
echo "== Small parts: an answer keeps its digits =="
python3 tests/test_digits.py

echo
echo "== Solver benchmark, fast tier: impossible input to the hand calculations (no solver) =="
if $VENV_PY -c "import mcp" 2>/dev/null; then
    $VENV_PY tests/solver_bench/run.py --fast
else
    echo "    SKIP: no mcp"
fi

echo
echo "== Scenario panel — harder parts on the real tool surface, replayed (free, review item 9) =="
# Each scenario's correct build, replayed through the paid run's agent loop and the
# real server, must PASS its geometry checker and a wrong build must FAIL it. No
# model is called (RUN_RELIABILITY forced off). Needs FreeCAD and the mcp SDK.
if [ -x "$VENV_PY" ]; then RUN_RELIABILITY= "$VENV_PY" tests/test_reliability_scenarios.py; else RUN_RELIABILITY= python3 tests/test_reliability_scenarios.py; fi

echo
echo "== Typed units / quantity layer (pure-Python; no FreeCAD) =="
python3 tests/test_units.py

echo
echo "== Materials DB toys (pure-Python; no FreeCAD) =="
python3 tests/test_materials.py

echo
echo "== Machine-element rating toys (pure-Python; no FreeCAD) =="
python3 tests/test_machine_elements.py

echo
echo "== Tolerance & GD&T toys (pure-Python; no FreeCAD) =="
python3 tests/test_tolerance.py

echo
echo "== Standard reference tables: threads/fasteners, bearings, ISO 286 fits, stock (pure-Python; no FreeCAD) =="
python3 tests/test_standards.py

echo
echo "== Wear / fatigue / fracture toys (pure-Python; no FreeCAD) =="
python3 tests/test_durability.py

echo
echo "== Lumped transient thermal toys (pure-Python; no FreeCAD) =="
python3 tests/test_thermal.py

echo
echo "== Convection-coefficient screening toys (pure-Python; no FreeCAD) =="
python3 tests/test_convection.py

echo
echo "== Fluid thermophysical corpus — CoolProp (oracle always; EOS leg gated) =="
python3 tests/test_fluids.py

echo
echo "== Tier A screening toys (acoustics · plates · buckling · molding · impact) =="
python3 tests/test_acoustics.py
python3 tests/test_plates.py
python3 tests/test_buckling.py
python3 tests/test_molding.py
python3 tests/test_molding_fill.py
# Seconds-long smoke of the same two molding solvers; lane D runs it where the full
# fill cannot fit under emulation (#386).
python3 tests/test_molding_relay.py
python3 tests/test_impact.py
# Impact dynamics (#311): deck/parsers/gate always; the live St-Venant ccx gates
# under RUN_HEAVY_SOLVES=1.
python3 tests/test_impact_case.py
python3 tests/test_impact_elastic.py
python3 tests/test_hull.py

echo
echo "== Design-for-X toys (DfM/DfA/packaging; pure-Python; no FreeCAD) =="
python3 tests/test_dfx.py

echo
echo "== Design-for-Cost toys (pure-Python; no FreeCAD) =="
python3 tests/test_cost.py

echo
echo "== Tolerance-cost coupling (issue #235 — IT-grade cost curves, loosen-to-save) =="
python3 tests/test_tolerance_cost.py

echo
echo "== CNC machinability + machining time (issue #231 — pure core) =="
python3 tests/test_machining.py

echo
echo "== Tool, screw, part and hand access (pure core; needs numpy) =="
python3 tests/test_access.py

echo
echo "== FDM slice-estimate toys (pure-Python; no FreeCAD) =="
python3 tests/test_slicing.py

echo
echo "== Async job-registry toys (pure-Python; no FreeCAD) =="
python3 tests/test_jobs.py
python3 tests/test_solve_cache.py
python3 tests/test_solve_deck.py
# Pure-parser corpus + mutation-fuzz regression for the four deck/case code scanners
# (foam/elmer/ccx/su2); no heavy solvers. Opt-in full upstream Elmer suite via
# ANKUSDRIVE_SOLVE_DECK_CORPUS_FULL=1 (needs network; SKIPs otherwise).
python3 tests/test_solve_deck_corpus.py

echo
echo "== SU2 plane-channel case (#237 item 3; live gate when SU2 resolves) =="
# The NATIVE CFD path: builds its own .su2 mesh + config and solves plane Poiseuille
# against the exact closed form. Needs no OpenFOAM and, on Apple Silicon, no Multipass
# VM — which is what makes docs/MACOS.md's "CFD degrades to SU2" true. SKIPs the live
# leg when the SU2 binary is absent; the construction tests always run.
python3 tests/test_su2_case.py

echo
echo "== Main-thread work queue (#260; pure-Python; no FreeCAD) =="
# The primitive under adaptive SHAPE search: a background job asking the request loop
# to run FreeCAD work. The load-bearing test is the failure mode the design accepts —
# nobody drains the queue -> a loud, correctly-diagnosed timeout, never a silent hang.
python3 tests/test_mainthread.py

echo
echo "== Random-vibration toys (Miles; pure-Python; no FreeCAD) =="
python3 tests/test_vibration.py

echo
echo "== P2 solver degradation contract (pure-Python; no FreeCAD) =="
python3 tests/test_solve_degradation.py

echo
echo "== Blender studio-render contract (#335; appearance/selection/install advice; no Blender) =="
python3 tests/test_blender_render.py

echo
echo "== WSL routing for the OpenFOAM families (#193; monkeypatched, runs anywhere) =="
python3 tests/test_wsl_routing.py

echo
echo "== Container substrate + substrate selection (#361; monkeypatched, runs anywhere) =="
python3 tests/test_container_substrate.py

echo
echo "== macOS Multipass relay path against a stub multipass (#364; fakes Darwin off-Mac) =="
python3 tests/test_macos_relay_shim.py

echo
echo "== Extracted-AppImage FreeCAD: discovery + installer script (#280; no network, no FreeCAD) =="
python3 tests/test_freecad_appimage.py

echo
echo "== Persistent config layer (env -> config.toml -> auto; pure-Python; no FreeCAD) =="
python3 tests/test_config.py

echo
echo "== doctor's MCP preflight (#278; injects the mcp-2.0.0 break, spawns the server) =="
# The mcp-2.0.0 failure path is INJECTED (fake module + version), never installed —
# this test must not touch the interpreter it runs in. The live half spawns
# `ankusdrive mcp` over stdio for one initialize+ping, and self-skips without an mcp SDK.
python3 tests/test_doctor_mcp.py

echo
echo "== doctor's macOS Gatekeeper diagnosis (#310; xattr/spctl injected; any platform) =="
python3 tests/test_doctor_gatekeeper.py

echo
echo "== Container substrate on Windows: Docker in WSL, container setup, scratch ACLs (faked; any platform) =="
python3 tests/test_windows_container.py

echo
echo "== Worker sys.path: host venv wheels never shadow FreeCAD's PySide6/numpy (#468; no FreeCAD) =="
python3 tests/test_worker_venv_shadowing.py

echo
echo "== Planar-kinematics toys (Grashof / stroke / DOF; pure-Python; no FreeCAD) =="
python3 tests/test_kinematics.py

echo
echo "== Internal-flow / Hagen-Poiseuille toys (pure-Python; no FreeCAD) =="
python3 tests/test_cfd.py

echo
echo "== Optics toys (Snell/Fresnel/TIR oracle always; rayoptics gate when present) =="
# Run under the venv so the rayoptics gate actually exercises the wheel (the optics
# extra installs into .venv); falls back to system python3 if the venv is absent.
if [ -x "$VENV_PY" ]; then "$VENV_PY" tests/test_optics.py; else python3 tests/test_optics.py; fi

echo
echo "== Elmer transient-thermal (case gen always; ElmerSolver gate when present) =="
python3 tests/test_elmer.py

echo
echo "== Acoustic FEM / HelmholtzSolve (case gen always; ElmerSolver gate when present) =="
python3 tests/test_acoustic_fem.py

echo
echo "== Harmonic FRF / StressSolve (case gen always; ElmerSolver gate when present) =="
python3 tests/test_harmonic_fem.py

echo
echo "== OpenFOAM pipe CFD (case gen always; blockMesh+simpleFoam gate when present) =="
python3 tests/test_openfoam.py

echo
echo "== SU2 native runner (bash-free chain always; live SU2_CFD gate when present) =="
python3 tests/test_su2_native.py

echo
echo "== Geometry bridge (case gen always; ElmerGrid/snappyHexMesh gates when present) =="
python3 tests/test_meshbridge.py

echo
echo "== Performance contracts (three-state verdict; live contract on a part) =="
python3 tests/test_performance.py

echo
echo "== Solution verification (Richardson/GCI on constructed sequences; no solver) =="
python3 tests/test_verification.py

echo
echo "== DOE studies (sampling; swept Hagen-Poiseuille D^-4 oracle; async fan-out) =="
python3 tests/test_study.py

echo
echo "== How a verdict travels (failed or unsure solve -> reply -> verify/study/optimize; stand-in solver, no FreeCAD) =="
python3 tests/test_trust_plumbing.py

echo
echo "== A diverged OpenFOAM solve is stopped and says when (stand-in solver, container and VM; no FreeCAD) =="
python3 tests/test_foam_divergence.py

echo
echo "== Optimize-to-spec (bounded Nelder-Mead; closed-form binding-constraint oracle) =="
python3 tests/test_optimize.py

echo
echo "== Virtual wind tunnel + CFD trust layer (screen always; solves when present) =="
python3 tests/test_wind_tunnel.py

echo
echo "== Internal flow through CAD bodies (live OpenFOAM solves, RUN_HEAVY_SOLVES) =="
python3 tests/test_cfd_body.py

echo
echo "== Conjugate heat transfer (composite-wall oracle always; Elmer gate when present) =="
python3 tests/test_cht.py

echo
echo "== Low-frequency EM (skin/DC oracles always; Elmer gates when present) =="
python3 tests/test_em.py

echo
echo "== Mechanism dynamics (MuJoCo; skip if the mbd extra is absent) =="
$VENV_PY tests/test_mbd.py

echo
echo "== Mechanisms with flexible links (Exudyn; skip if the mbd_flex extra is absent) =="
$VENV_PY tests/test_mbd_flex.py

echo
echo "== Cavities and magnetostatics on CAD (NGSolve; solves skip if the em extra is absent) =="
$VENV_PY tests/test_em_ngsolve.py

echo "== Wheel solvers through the worker (host interpreter; a missing wheel skips its leg) =="
$VENV_PY tests/test_worker_wheels.py


echo "== Topology-optimization toys (SIMP 2-D + 3-D; needs numpy) =="
$VENV_PY tests/test_topology.py

echo
echo "== Advanced cross-family toys (exact-identity limit probes; needs numpy) =="
$VENV_PY tests/test_toys_advanced.py

echo
echo "== Worker / FreeCAD-side tests =="
python3 tests/test_worker.py

echo
echo "== Heat, current and electrostatics in CAD solids (CalculiX; Elmer solves gated) =="
python3 tests/test_body_conduction.py

echo
echo "== CLI: python3 -m ankusdrive ping/version/box/export/run/fem/setup (spawns the worker) =="
# Each command is a subprocess of the same interpreter, so it runs where test_worker
# does; the `setup` tests need no FreeCAD, the rest SKIP only where freecadcmd is absent.
python3 tests/test_cli.py

echo
echo "== Drawing-is-manufacturable gates (issue #85/#108 — completeness, legibility, curved/periodic) =="
python3 tests/test_drawing_gate.py
python3 tests/test_drawing_gate_worker.py
python3 tests/test_drawing_gate_curved.py
python3 tests/test_drawing_thumbnail_section.py
python3 tests/test_drawing_legibility_regression.py

echo
echo "== Sheet metal (issue #230 — K-factor unfold, flat pattern, layered DXF, press-brake screen) =="
python3 tests/test_sheetmetal.py
python3 tests/test_sheetmetal_worker.py

echo
echo "== Interchange import + assembly scaling (issue #498 — STEP/IGES/BREP import, placements, broad phase) =="
python3 tests/test_step_import.py

echo
echo "== STEP + sidecar (#573 step 5 — step_open binds bodies and regions, refuses rather than guesses, FEM refs by region; the FreeCAD backend behind step_check) =="
python3 tests/test_step_open.py
python3 tests/test_step_backend.py

echo
echo "== STEP round trip (#573 step 6 — the eval panel's parts exported and reopened: mass properties, every face by fingerprint, a bracket FEM native vs from STEP) =="
python3 tests/test_step_roundtrip.py

echo
echo "== OCP third-party fixtures (issues #497/#498 — opt-in: scripts/fetch-ocp-fixtures.sh; skip when absent) =="
python3 tests/test_ocp_discovery.py
python3 tests/test_ocp_evenstar.py

echo
echo "== Inspection artifacts (issue #232 — balloons, inspection plan, AS9102-shaped FAI report) =="
python3 tests/test_inspection.py
python3 tests/test_inspection_worker.py

echo
echo "== Tight bounding box (issue #284 — the analytic BoundBox over-estimates a trimmed face) =="
python3 tests/test_bbox_tight.py

echo
echo "== CNC machinability screen + tolerance-cost handle path (issue #231/#235 — worker) =="
python3 tests/test_machining_worker.py

echo
echo "== Design-for-X screens on planted defects and clean twins (worker) =="
python3 tests/test_dfx_worker.py

echo "== Tool, screw, part and hand access on assemblies (worker) =="
python3 tests/test_access_worker.py



echo "== Release packages (issue #233 — vendor/RFQ bundle, lifecycle/ECO/title-block gates, byte-identical re-release) =="
python3 tests/test_release_package.py
python3 tests/test_release_package_worker.py
echo "== Orderable standard parts (issue #234 — designations + the off-the-shelf catalog) =="
python3 tests/test_orderable.py
python3 tests/test_orderable_worker.py

echo
echo "== Nonlinear structural FEM (plastic/elastica/Hertz oracles always; ccx gate when present) =="
python3 tests/test_fem_nonlinear.py

echo
echo "== FEM answers against hand calculations (thermal, prestress, buckling, contact, loads; deck and .dat text always) =="
python3 tests/test_fem_answers.py

echo
echo "== Bolt preload, bearing loads, springs and ties (deck edits always; joints against hand calculations with ccx) =="
python3 tests/test_fem_joints.py


echo "== Injection-molding warpage (#113: free-plate bow / deck / .frd parser / gate always; live ccx thermo-elastic solve under RUN_HEAVY_SOLVES=1) =="
# The live half builds its own hex mesh in pure Python (no FreeCAD) and runs ccx; it
# is gated like the other live solves, so heavy-solves.yml (whose paths filter already
# names this file) runs it and the per-push suite runs the oracle half.
python3 tests/test_warpage.py

echo
echo "== fem_run_submit — CalculiX off the MCP channel (#308; slow-ccx wrapper proves the channel stays free) =="
python3 tests/test_fem_run_submit.py

echo
echo "== Laminate / composite stack (CLT/transformed-section/Timoshenko oracles always; layered FEM gate when present) =="
python3 tests/test_laminate.py

echo
echo "== Exterior acoustics BEM (monopole/Mie oracles always; bempp solve gated when present) =="
python3 tests/test_acoustics_bem.py
echo "== Granular DEM (RCP/Beverloo/repose oracles always; live YADE solve gated when present) =="
python3 tests/test_granular.py
echo "== Full-wave EM (waveguide-cutoff/dipole oracles always; openEMS FDTD solve gated when present) =="
python3 tests/test_em_fullwave.py

echo
echo "== FSI via preCICE (plate-deflection/interface-balance oracles always; coupled OpenFOAM<->CalculiX solve gated when present) =="
python3 tests/test_fsi.py

echo
echo "== Golden fixtures (issue #19 real adapters) =="
python3 tests/test_golden_issue19.py

echo
echo "== Mating-dimension golden table =="
python3 tests/test_mating_dims.py

echo
echo "== Render tests =="
$VENV_PY tests/test_render.py

echo
echo "== Photoreal render tests (skip if Render addon / renderer absent) =="
$VENV_PY tests/test_render_photoreal.py

echo
echo "== Cross-slice integration =="
$VENV_PY tests/test_integration.py

echo
echo "== Determinism (geometry bitwise + table-driven analysis-tool sweep + bounded submits; see determinism_registry.py) =="
$VENV_PY tests/test_determinism.py

echo
echo "== Edit stability =="
python3 tests/test_edit_stability.py

echo
echo "== Fillet/chamfer post-apply validation (issue #283: OCC's silent corruption) =="
$VENV_PY tests/test_fillet_validation.py

echo
echo "== Negative paths =="
$VENV_PY tests/test_negative_paths.py

echo
echo "== File arguments: ~ is the home folder, results report the full path =="
$VENV_PY tests/test_user_paths.py

echo
echo "== Degenerate subtractions (issue #282 — cut that ate the base / cut that missed; warnings + strict) =="
python3 tests/test_boolean_degenerate.py

echo
echo "== Default shape selection + interchange geometry (issues #414, #434 — consumed base picked, crash after FEM mesh, assembly STEP with no geometry) =="
python3 tests/test_export_shape_default.py

echo
echo "== Multi-agent partition+merge (Layer M1) =="
$VENV_PY tests/test_multiagent_m1.py

echo
echo "== Manifest resolve step (RFC 11.1, pure python) =="
$VENV_PY tests/test_manifest_resolve.py

echo
echo "== Relations: driving/driven parameter DAG (issue #137, arithmetic+lookup, no key) =="
$VENV_PY tests/test_relations.py

echo
echo "== Typed-interface merge gates (RFC 11.2, scripted, no key) =="
$VENV_PY tests/test_typed_interfaces.py

echo
echo "== Liskov substitutability gate (§7.1, #147 — F3 as code; same-interface swap stays green, off-interface fails naming the broken gate; no key) =="
$VENV_PY tests/test_substitutability.py

echo
echo "== verify_contract self-check (RFC 11.3, scripted, no key) =="
$VENV_PY tests/test_verify_contract.py

echo
echo "== Hierarchical manifests (RFC 11.4, nested merge/gate/lock, no key) =="
$VENV_PY tests/test_hierarchical_manifests.py

echo
echo "== Standard / library parts (RFC 11.5, generate/gate/lock, no key) =="
$VENV_PY tests/test_standard_parts.py

echo
echo "== Requirements gates (RFC 11.6, mass / CG over the merged product, no key) =="
$VENV_PY tests/test_requirements_gates.py

echo
echo "== Merge-time physics gate (RFC 11.6 physics tier, #172 — min_first_mode_hz via FEM modal, live ccx) =="
python3 tests/test_merge_modal_gate.py

echo
echo "== Manifest schema + validation (RFC 11.7, contract-drift detection, no key) =="
$VENV_PY tests/test_manifest_schema.py

echo
echo "== Item model + part numbering (C1, #140 — items.json identity, no key, no FreeCAD) =="
python3 tests/test_items.py

echo
echo "== Atomic sidecar writes + cross-process registry lock (items.json can't tear or race; no key, no FreeCAD) =="
python3 tests/test_atomic_io.py

echo
echo "== Part recipes (issue #136 — declared-input build templates: contract + door + determinism, no key) =="
$VENV_PY tests/test_recipes.py

echo
echo "== Interface-type registry + conformance gate (issue #146 — implements + bus + unknown-is-loud, no key) =="
$VENV_PY tests/test_iface_registry.py
echo "== Project / workspace container (D1, #143 — scaffold + ref-integrity guard + master-skeleton, no key) =="
$VENV_PY tests/test_project_container.py
echo "== Feature templates (issue #139 B2 — PowerCopy/UDF: ref-by-name + door + determinism, no key) =="
$VENV_PY tests/test_feature_templates.py
echo "== Design tables / variant families (issue #138, B1 — a gear family + a bearing catalog from one table each, no key) =="
$VENV_PY tests/test_families.py
echo "== Revision + lifecycle state machine + F3 predicate (C2, #141 — state machine, immutability, rename-vs-revise; no key, no FreeCAD) =="
python3 tests/test_lifecycle.py
echo "== Modularity eval ladder (E1, #148 — Layer M1: family regen / substitutability / encapsulation / interface-break, each vs. its negative control; no key) =="
$VENV_PY tests/test_modularity_eval.py
echo "== Change orders + where-used impact + baselines (C3, #142 — ECO record + §9 blast radius + reproducible-rebuild baseline; no key, no FreeCAD) =="
python3 tests/test_change.py

echo
echo "== Host-agnostic builder contract (RFC 11.11, #169 — builder brief + component_contract_check, no key) =="
$VENV_PY tests/test_component_contract_check.py
$VENV_PY examples/design/host_agnostic_builder_demo.py

echo
echo "== Orchestration coordinator (RFC 11.8 — round-0 review, pipelined fan-in, isolation) =="
$VENV_PY -m orchestration.selftest
$VENV_PY -m orchestration.dryrun
$VENV_PY tests/test_coordinator.py

echo
echo "== Shared Claude tool-use loop (#518 — agentkit.tool_loop; M2 + Layer D run it, no key) =="
# One copy of the loop serves the coordinator, M2 and Layer D. The unit checks use
# a fake worker; the M2 dry run drives the real worker through M2's own wiring.
$VENV_PY tests/test_agentkit_loop.py
M2_DRYRUN=1 $VENV_PY tests/test_multiagent_m2.py

echo
echo "== Motion oracle (RFC 11.9 — mobility/ratio gate; rigid lock vs selective, no key) =="
$VENV_PY tests/test_mechanism.py

echo
echo "== Geometry-realizes-declaration (RFC 11.10 — does the metal back the claim?, needs FreeCAD) =="
$VENV_PY tests/test_realize.py

echo
echo "== Experiment-readiness gate (free GO/NO-GO for a billed emergent-property run) =="
$VENV_PY tests/test_experiment_readiness.py

echo
echo "== Reliability Layer D — harness validator (free, scripted stub) =="
# The real Layer D benchmark needs an API key; this runs its grader negative
# control + scripted-stub plumbing check, which require no API, so the harness
# itself is guarded on every CI run. Force dry mode even when RUN_RELIABILITY=1.
RUN_RELIABILITY= $VENV_PY tests/test_reliability_tasks.py

echo
echo "== Tool selection — corpus, descriptions, paid path vs a fake client (free, #508) =="
RUN_RELIABILITY= $VENV_PY tests/test_tool_selection.py

echo
echo "== Paid-eval summary — scheduled run's gate: crash or drop past baseline (free, #517) =="
python3 tests/test_paid_eval_report.py

echo
echo "== FreeCAD-weekly lane — build picker (free, no network) =="
python3 tests/test_freecad_build.py

echo
if [[ "$RUN_PERF" == "1" ]]; then
    echo "== Perf baselines =="
    $VENV_PY tests/test_perf.py
else
    echo "(Skipping perf suite — set RUN_PERF=1 to enable. See tests/TEST_PLAN.md tier 5.)"
fi

echo
if [[ "$RUN_RELIABILITY" == "1" ]]; then
    echo "== Reliability Layer A (classification) =="
    $VENV_PY tests/test_reliability.py
    echo
    echo "== Reliability Layer B (diff detection) =="
    $VENV_PY tests/test_reliability_diff.py
    echo
    echo "== Reliability Layer C (agent-loop closure) =="
    $VENV_PY tests/test_reliability_agent_loop.py
    echo
    echo "== Reliability Layer D (LLM-drives-MCP, real models) =="
    $VENV_PY tests/test_reliability_tasks.py
    echo
    echo "== Scenario panel (harder parts, real tool surface, real models) =="
    $VENV_PY tests/test_reliability_scenarios.py
    echo
    echo "== Tool selection (does each description make Claude pick its tool? #508) =="
    $VENV_PY tests/test_tool_selection.py
else
    echo "(Skipping reliability suites — set RUN_RELIABILITY=1 to enable. See tests/RELIABILITY.md)"
fi

echo
echo "== ALL DONE =="
