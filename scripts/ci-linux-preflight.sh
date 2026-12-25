#!/usr/bin/env bash
#
# ci-linux-preflight.sh — assert the Linux heavy-solve stack is COMPLETE before any
# solve runs (#339 / #340). The Linux counterpart of ci-macos-preflight.sh.
#
# WHY THIS EXISTS
#   Every live heavy test SKIPs when its solver does not resolve. That is the right
#   contract on a partly provisioned dev box, and the wrong one for the heavy lane:
#   an image that lost YADE, or a job whose env dropped an override, would report a
#   green run having silently stopped testing that solver (the #316 shape). This
#   script turns "absent" into a named failure, using the SAME predicates the tests
#   gate on (ankusdrive.solvers), never a separate re-implementation of discovery.
#
# WHAT IT CHECKS
#   1. no legacy DRIFTPIN_* vars in the environment (renamed in 0.5, #295)
#   2. freecadcmd resolves to an executable file
#   3. every solver in REQUIRED resolves with status ok (not absent, not unwired),
#      except those this platform's image explicitly excludes (ANKUSDRIVE_HEAVY_EXCLUSIONS,
#      #363) — which are reported, and fail if they turn out to resolve after all;
#      dedicated-interpreter solvers (bempp, openems, kraken) probed in that interpreter
#   4. the four-part FSI stack resolves (fsi_stack_status().ok)
#   5. openInjMoldSim and its OpenFOAM-7 bashrc resolve
#   6. the FreeCAD Render workbench imports in the worker, POV-Ray resolves, and a tiny
#      render through both returns a PNG (#421) — resolving is not enough: without
#      povray-includes the binary is found and every scene fails to parse
#
#   All checks run; the exit is non-zero if any failed, and each failure names itself.
#
# NOT REQUIRED here, deliberately: su2 (covered natively by the macOS and Windows
# lanes).
#
# USAGE
#   bash scripts/ci-linux-preflight.sh     # from a checkout, ankusdrive importable
set -uo pipefail
cd "$(dirname "$0")/.."

PY="${PY:-python3}"
"$PY" - <<'PYEOF'
import os
import sys

sys.path.insert(0, os.getcwd())

GHA = os.environ.get("GITHUB_ACTIONS") == "true"
failed = 0


def ok(msg):
    print(f"  ok    {msg}")


def fail(msg):
    global failed
    failed += 1
    print(f"{'::error::' if GHA else 'error: '}{msg}")


print("== Environment naming ==")
legacy = sorted(k for k in os.environ if k.startswith("DRIFTPIN_"))
if legacy:
    fail(f"legacy DRIFTPIN_* vars set: {', '.join(legacy)} — renamed to ANKUSDRIVE_* in 0.5 (#295)")
else:
    ok("no legacy DRIFTPIN_* vars")

from ankusdrive import client, solvers  # noqa: E402  (after the path insert)

print("\n== FreeCAD ==")
fc = client.FREECADCMD
if not (os.path.isfile(fc) and os.access(fc, os.X_OK)):
    fail(f"freecadcmd does not resolve to an executable (got {fc!r}) — set ANKUSDRIVE_FREECADCMD")
else:
    ok(f"freecadcmd -> {fc}")
    # export_drawing's PDF leg runs in FreeCAD's BUNDLED Python; without svglib +
    # reportlab there, test_worker SKIPs it (#340). Probe that interpreter, not this one.
    import subprocess  # noqa: E402
    fc_py = os.path.join(os.path.dirname(os.path.realpath(fc)), "python")
    probe = "import svglib, reportlab"
    if os.path.isfile(fc_py):
        r = subprocess.run([fc_py, "-c", probe], capture_output=True, timeout=60)
        if r.returncode == 0:
            ok(f"svglib + reportlab importable in {fc_py} (drawing PDF export)")
        else:
            fail(f"svglib/reportlab not importable in FreeCAD's Python ({fc_py}) — "
                 "export_drawing's PDF test would SKIP; pip install 'svglib<1.6' reportlab there")
    else:
        fail(f"no bundled python beside {os.path.realpath(fc)} to probe for svglib/reportlab")

# Every solver the Linux heavy lane runs live. Adding a heavy family means adding
# its solver here, or its live tests can go absent without anything turning red.
# bempp, kraken and openems run under dedicated interpreters; find_solver resolves
# them through solvers.solver_python() (the resolver the worker and the live tests
# use), so ok here means the override / .venv-<x> interpreter really imports them.
# blender is the studio render backend (#335), whose live photoreal tests the image
# once silently SKIPped while the self-hosted box ran them (#342).
REQUIRED = (
    "bempp", "blender", "calculix", "elmer", "exudyn", "kraken", "mujoco", "ngsolve", "openems", "openfoam",
    "optiland", "precice", "prusaslicer", "rayoptics", "topopt", "yade",
    "bempp", "blender", "calculix", "elmer", "kraken", "mujoco", "openems", "openfoam",
)
# Per-platform exclusions (#363): the image lists, one "<solver><TAB><reason>" per line,
# what THIS architecture deliberately lacks (e.g. Blender on arm64 — no build exists). An
# excluded solver is reported, not failed; an exclusion for an unknown solver, or for
# one that DOES resolve, fails as stale — so the list can never quietly widen.
EXCLUDED = {}
excl_file = os.environ.get("ANKUSDRIVE_HEAVY_EXCLUSIONS")
if excl_file:
    try:
        with open(excl_file, encoding="utf-8") as fh:
            for line in fh:
                if line.strip() and not line.startswith("#"):
                    name, _, reason = line.rstrip("\n").partition("\t")
                    EXCLUDED[name.strip()] = reason.strip() or "no reason given"
    except OSError as e:
        fail(f"ANKUSDRIVE_HEAVY_EXCLUSIONS={excl_file!r} is set but unreadable: {e}")
for name in EXCLUDED:
    if name not in REQUIRED:
        fail(f"exclusion for {name!r}, which is not a required heavy solver — stale entry")

print("\n== Solvers ==")
caps = solvers.capabilities()["solvers"]
for name in REQUIRED:
    info = caps.get(name)
    if info is None:
        fail(f"{name}: not a known solver — REQUIRED is stale against ankusdrive.solvers")
        continue
    status = info.get("status", "ok" if info["available"] else "absent")
    where = info.get("path") or info.get("module") or info.get("found_at") or ""
    if name in EXCLUDED:
        if status == "ok" and info["available"]:
            fail(f"{name}: excluded ({EXCLUDED[name]}) but it resolves at {where} — "
                 "remove the stale exclusion so it is tested")
        else:
            print(f"  excl  {name:11s} {EXCLUDED[name]}")
        continue
    if status == "ok" and info["available"]:
        ok(f"{name:11s} {where}")
    elif status == "unwired":
        fail(f"{name}: installed but unwired at {info.get('found_at')} — {info.get('wire_hint')}")
    else:
        fail(f"{name}: absent — {info.get('install') or 'see scripts/install-solvers.sh'}")

# The driver venv is not where a tool call lands. The worker runs in FreeCAD's Python and
# must reach the same solvers, or every wheel family is dead over MCP while this list
# is green.
print("\n== The same solvers, asked in the worker ==")
try:
    with client.Worker() as w:
        wcaps = w.call("solve_capabilities", _timeout=180.0)["solvers"]
except Exception as e:  # noqa: BLE001
    fail(f"solve_capabilities did not answer in the worker: {e!r}")
else:
    lost = [n for n in REQUIRED if n not in EXCLUDED
            and caps.get(n, {}).get("available") and not wcaps.get(n, {}).get("available")]
    for name in lost:
        fail(f"{name}: resolves here but not in the FreeCAD worker, so its tools answer "
             "'solver not installed'")
    if not lost:
        ok("the worker resolves every one of them")

print("\n== FSI stack ==")
fsi = solvers.fsi_stack_status()
if fsi["ok"]:
    for k in ("ccx_precice", "precice_lib", "openfoam_adapter_lib", "openfoam_bashrc"):
        ok(f"{k:21s} {fsi[k]}")
else:
    fail(f"FSI stack incomplete, missing: {', '.join(fsi['missing'])}")

print("\n== openInjMoldSim ==")
oims, oims_rc = solvers.openinjmoldsim_bin(), solvers.openinjmoldsim_bashrc()
if oims and oims_rc:
    ok(f"openInjMoldSim -> {oims}")
    ok(f"OpenFOAM-7 bashrc -> {oims_rc}")
else:
    fail(f"openInjMoldSim does not resolve (bin={oims!r}, bashrc={oims_rc!r}) — "
         "set ANKUSDRIVE_OPENINJMOLDSIM / ANKUSDRIVE_OPENINJMOLDSIM_BASHRC")

print("\n== Render workbench add-on ==")
# The add-on renderers are not solvers.py entries: the worker imports the add-on and
# resolves each renderer binary itself, so ask it. POV-Ray is the one renderer the
# image bundles; the other five add-on renderers are not required (#421).
try:
    with client.Worker() as w:
        rcaps = w.call("render_capabilities", _timeout=180.0)
except Exception as e:  # noqa: BLE001 — any failure to get the report is the failure
    fail(f"render_capabilities did not answer: {e!r}")
else:
    if rcaps["addon_importable"]:
        ok("FreeCAD Render workbench importable in the worker")
    else:
        fail(f"FreeCAD Render workbench not importable — {rcaps.get('addon_error')}; "
             "scripts/install-renderers.sh render-addon")
    povray = rcaps["renderers"].get("Povray", {})
    if povray.get("available"):
        ok(f"Povray      {povray.get('path')}")
    else:
        fail(f"Povray: absent — {povray.get('install_hint')}")
    if rcaps["addon_importable"] and povray.get("available"):
        import base64
        try:
            with client.Worker() as w:
                w.call("new_document", name="preflight_render")
                box = w.call("add_primitive", kind="box", w=20, d=20, h=10)["handle"]
                res = w.call("render_photoreal", handle=box, renderer="Povray",
                             width=48, height=36, _timeout=180.0)
            if base64.b64decode(res["png_base64"])[:8] != b"\x89PNG\r\n\x1a\n":
                fail("Povray render through the add-on returned something that is not a PNG")
            else:
                ok("Povray render through the add-on returned a PNG")
        except Exception as e:  # noqa: BLE001
            fail(f"Povray render through the add-on failed: {e}")

if failed:
    print(f"\nPreflight FAILED: {failed} check(s). The heavy suite would have SKIPped these, not failed.")
    sys.exit(1)
print("\nPreflight passed.")
PYEOF
