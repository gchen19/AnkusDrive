"""STEP round trip: the eval panel's parts, exported and opened again (#573, step 6).

Each reference build of the scenario panel (tests/reliability_scenarios.py: plate,
flange, L-bracket, enclosure, spacer, cantilever bar) is built natively in the FreeCAD
worker, exported to STEP, and given a sidecar written from what was measured BEFORE
the export (tests/step_fixtures.py): the body's volume and centroid, and one region
per face, by its list_faces fingerprint. Then the STEP file is opened again both ways
the split offers, and this pins:

  * step_open (the FreeCAD server): the body binds, and its mass properties (volume,
    area, centre of mass, inertia tensor) match the native part's; every face binds
    to exactly one face of the reopened solid, by fingerprint, no two regions to the
    same face, and the solid has no face the native part did not;
  * step_check (the analysis server, FreeCAD backend): the same body and regions
    bind, and it measures the native volume, centroid and mass;
  * the bracket under load: fixed on its underside and pushed toward -Y on the top
    of its upright, the native run (faces by tag) and the STEP run (faces by sidecar
    region name) give the same answer, close to beam theory for the upright, and
    sidecar_requirements judges the sidecar's deflection limit from the STEP run.

Needs freecadcmd. Run: python3 tests/test_step_roundtrip.py
"""
import math
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(REPO / "packages" / "ankusdrive-analysis" / "src"))

from ankusdrive import Worker  # noqa: E402
from ankusdrive.backend import FreeCADBackend  # noqa: E402
from ankusdrive_analysis import mcp_server, step_geometry  # noqa: E402
import reliability_scenarios as rs  # noqa: E402
import step_fixtures as fx  # noqa: E402

_PASS = _FAIL = 0


def _check(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _rel(a, b, tol):
    return abs(a - b) <= tol * max(1.0, abs(b))


def _pct(a, b, tol):
    """Strictly relative: |a - b| <= tol * |b|, for small values like mm deflections."""
    return b != 0 and abs(a - b) <= tol * abs(b)


def _vec(a, b, tol):
    return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


# Which reference builds, and the tool call each one stops before (the spacer's
# drawing and the bar's FEM set-up are not geometry).
PARTS = {
    "plate": (rs.ref_plate, None),
    "flange": (rs.ref_flange, None),
    "bracket": (rs.ref_bracket, None),
    "enclosure": (rs.ref_enclosure, None),
    "spacer": (rs.ref_drawing, "make_drawing_page"),
    "bar": (rs.ref_fem, "fem_new_analysis"),
}


def _call(w):
    """The worker as step_fixtures calls it, with room for a slow import or solve."""
    # positional-only: tools such as new_document and close_document take a 'name' argument
    return lambda _tool, /, **args: w.call(_tool, _timeout=900.0, **args)


def build(w, reference, stop, out):
    """Replay a scenario's correct reference build against the worker, as the eval's
    free tier does over MCP. Returns the handle of the last shape it made."""
    return fx.replay(_call(w), reference, {"out": str(out)}, stop)


def export(w, handle, step):
    """Export the native part; return its mass properties and faces."""
    # By name: a part can leave an unconsumed helper solid beside its final shape
    # (the enclosure keeps its Box), and export_shape then refuses to guess.
    name = w.call("get_object", handle=handle)["name"]
    w.call("export_shape", path=str(step), object=name)
    return w.call("mass_properties", handle=handle), w.call("list_faces", handle=handle)


def _restore_after(fn):
    real = step_geometry.pick_backend

    def run(*a, **kw):
        try:
            return fn(*a, **kw)
        finally:
            step_geometry.pick_backend = real
    run.__name__ = fn.__name__
    return run


def roundtrip(w, be, part, tmp):
    print(f"test_roundtrip[{part}]")
    reference, stop = PARTS[part]
    handle = build(w, reference, stop, tmp)
    if handle is None:
        _check(f"{part}: the reference build made a shape", False)
        return
    step = tmp / f"{part}.step"
    mp, faces = export(w, handle, step)
    regions = {f"face_{i}": [f] for i, f in enumerate(faces, 1)}
    side = fx.write(fx.sidecar(step, part, mp, fx.STEEL, regions),
                    tmp / f"{part}.sidecar.json")

    res = w.call("step_open", _timeout=600.0, sidecar=str(side))
    _check(f"{part}: step_open binds the exported file", res.get("ok") is True,
           {k: res.get(k) for k in ("stage", "problems")})
    if not res.get("ok"):
        return
    body = res["bodies"][part]["handle"]
    got = w.call("mass_properties", handle=body)
    _check(f"{part}: volume {mp['volume_mm3']:.1f} mm3 survives",
           _rel(got["volume_mm3"], mp["volume_mm3"], 1e-6), (got["volume_mm3"], mp["volume_mm3"]))
    _check(f"{part}: surface area survives",
           _rel(got["surface_area_mm2"], mp["surface_area_mm2"], 1e-6),
           (got["surface_area_mm2"], mp["surface_area_mm2"]))
    _check(f"{part}: centre of mass survives",
           _vec(got["center_of_mass_mm"], mp["center_of_mass_mm"], 1e-5),
           (got["center_of_mass_mm"], mp["center_of_mass_mm"]))
    scale = max(abs(x) for row in mp["inertia_tensor"] for x in row)
    _check(f"{part}: inertia tensor survives",
           all(abs(a - b) <= 1e-6 * scale for ra, rb in zip(got["inertia_tensor"],
                                                           mp["inertia_tensor"])
               for a, b in zip(ra, rb)), (got["inertia_tensor"], mp["inertia_tensor"]))

    reopened = w.call("list_faces", handle=body)
    _check(f"{part}: the reopened solid has the native {len(faces)} faces",
           len(reopened) == len(faces), (len(reopened), len(faces)))
    by_tag = {f["tag"]: f for f in reopened}
    bound, wrong = set(), []
    for name, want in regions.items():
        r = res["regions"].get(name, {})
        refs = r.get("faces", [])
        if len(refs) != 1 or r.get("bound_by") != ["fingerprint"]:
            wrong.append((name, r))
            continue
        f = by_tag.get(refs[0]["tag"])
        w0 = want[0]
        if (f is None or f["kind"] != w0["kind"] or not _rel(f["area"], w0["area"], 1e-6)
                or not _vec(f["centroid"], w0["centroid"], 1e-5)):
            wrong.append((name, f, fx.fingerprint(w0)))
        bound.add(refs[0]["tag"])
    _check(f"{part}: every face binds once, by fingerprint, to the same face", not wrong,
           wrong[:3])
    _check(f"{part}: no two faces bind to one", len(bound) == len(regions),
           (len(bound), len(regions)))
    w.call("close_document", name=res["doc"])

    step_geometry.pick_backend = lambda name=None: be
    chk = mcp_server.step_check(str(side))
    _check(f"{part}: step_check binds it too", chk.get("ok") is True,
           {k: chk.get(k) for k in ("stage", "problems")})
    if chk.get("ok"):
        b = chk["bodies"][part]
        _check(f"{part}: step_check measures the native volume and centroid",
               _rel(b["volume_mm3"], mp["volume_mm3"], 1e-6)
               # step_check's centroid is rounded to 3 decimals (worker _vec3)
               and _vec(b["centroid"], mp["center_of_mass_mm"], 1e-3), b)
        _check(f"{part}: and its mass, {mp['volume_mm3'] * 7.85e-6:.4f} kg of steel",
               _rel(b["mass_kg"], mp["volume_mm3"] * 7.85e-6, 1e-9), b)
        _check(f"{part}: every region binds in step_check",
               len(chk["regions"]) == len(regions)
               and all(len(r["faces"]) == 1 for r in chk["regions"].values()),
               len(chk["regions"]))


@_restore_after
def test_roundtrips():
    tmp = Path(tempfile.mkdtemp(prefix="step_roundtrip_"))
    be = FreeCADBackend()
    try:
        with Worker() as w:
            for part in PARTS:
                try:
                    roundtrip(w, be, part, tmp)
                except Exception as e:  # one part's error must not hide the others'
                    _check(f"{part}: the round trip ran", False, f"{type(e).__name__}: {e}")
    finally:
        be._shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


# --- the bracket under load ----------------------------------------------------------

# Beam theory for the upright alone: a 60 x 6 mm section cantilevered 44 mm up from
# the top of the base. The base and the joint add compliance, so FEM lands above it.
UPRIGHT_L, UPRIGHT_I = 44.0, 60.0 * 6.0 ** 3 / 12
BEAM_DELTA = fx.BRACKET_PUSH_N * UPRIGHT_L ** 3 / (3 * fx.STEEL["youngs_modulus_MPa"] * UPRIGHT_I)


@_restore_after
def test_bracket_fem_native_vs_step():
    print("test_bracket_fem_native_vs_step")
    tmp = Path(tempfile.mkdtemp(prefix="step_bracket_"))
    be = FreeCADBackend()
    try:
        with Worker() as w:
            h = build(w, rs.ref_bracket, None, tmp)
            step = tmp / "bracket.step"
            mp, faces = export(w, h, step)
            side = fx.write(fx.bracket_sidecar(step, mp, faces), tmp / "bracket.sidecar.json")
            named = fx.bracket_regions(faces)

            def ref(name):
                return [{"handle": h, "tag": named[name][0]["tag"]}]
            n_mesh, native = fx.solve_bracket(_call(w), "Native", h, ref("base_underside"), ref("upright_top"),
                                    ref("upright_front")[0])

            res = w.call("step_open", _timeout=600.0, sidecar=str(side))
            _check("the bracket's sidecar binds", res.get("ok") is True,
                   {k: res.get(k) for k in ("stage", "problems")})
            if not res.get("ok"):
                return
            _check("its bolt holes bind as two faces",
                   len(res["regions"]["bolt_holes"]["faces"]) == 2, res["regions"]["bolt_holes"])
            front = res["regions"]["upright_front"]["faces"][0]
            s_mesh, via_step = fx.solve_bracket(_call(w), "FromStep", res["bodies"]["bracket"]["handle"],
                                      [{"region": "base_underside"}], [{"region": "upright_top"}],
                                      {"handle": front["handle"], "tag": front["tag"]})

            dn, ds = native["max_displacement_mm"], via_step["max_displacement_mm"]
            sn, ss = native["max_vonmises_mpa"], via_step["max_vonmises_mpa"]
            print(f"    native: {n_mesh.get('nodes')} nodes, {dn:.5f} mm, {sn:.1f} MPa; "
                  f"STEP: {s_mesh.get('nodes')} nodes, {ds:.5f} mm, {ss:.1f} MPa; "
                  f"beam theory {BEAM_DELTA:.5f} mm")
            _check("the STEP run's max displacement is the native run's (within 2%)",
                   _pct(ds, dn, 0.02) and dn > 0, (ds, dn))
            _check("and its max von Mises (within 10%: the joint's sharp corner is "
                   "mesh-sensitive)", _pct(ss, sn, 0.10) and sn > 0, (ss, sn))
            _check(f"the deflection is plausible against beam theory for the upright "
                   f"({BEAM_DELTA:.4f} mm; joint compliance adds to it)",
                   BEAM_DELTA * 0.8 <= ds <= BEAM_DELTA * 4, (ds, BEAM_DELTA))
            vec = via_step.get("max_displacement_vector")
            print(f"    max displacement vector (STEP run): {vec}")
            _check("the load pushes toward -Y, as the sidecar's vector_N says",
                   isinstance(vec, list) and len(vec) == 3 and vec[1] < 0
                   and abs(vec[1]) >= 0.9 * math.sqrt(sum(v * v for v in vec)), vec)

            step_geometry.pick_backend = lambda name=None: be
            chk = mcp_server.step_check(str(side))
            _check("step_check leaves the deflection limit unanswered",
                   chk.get("ok") is True and chk.get("unanswered") == ["REQ-DEF-01"]
                   and chk.get("passed") is None,
                   {k: chk.get(k) for k in ("ok", "unanswered", "passed", "problems")})
            verdict = mcp_server.sidecar_requirements(str(side), chk.get("results", []) + [
                {"quantity": "max_displacement", "value": ds, "load_case": "push"}])
            row = next((r for r in verdict["requirements"] if r["id"] == "REQ-DEF-01"), {})
            _check(f"sidecar_requirements passes REQ-DEF-01 from the STEP run "
                   f"({ds:.4f} <= {fx.BRACKET_DEFLECTION_LIMIT_MM} mm)",
                   verdict["passed"] is True and row.get("passed") is True, verdict)
    finally:
        be._shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    for fn in (test_roundtrips, test_bracket_fem_native_vs_step):
        fn()
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
