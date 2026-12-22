"""Grade one A/B-panel run from its files.

    python grade.py TASK_ID WORKSPACE      print JSON; exit 0 = pass, 1 = fail

Measures STEP files with CadQuery and never calls AnkusDrive, so every arm is graded the
same way and the tool can't grade itself. (FreeCAD and CadQuery share the OpenCascade
kernel: a kernel bug could be shared, an AnkusDrive bug can't.)

Geometry has two independent checks, and a part must pass both:

  * the volume that differs from the reference solid (reference.py), `differs_mm3`. A
    0.2 % volume check alone passed a lid with its lip missing at all four corners and an
    enclosure with a boss hole filled in; this one sees any feature that is off anywhere.
  * the bounding box, the hand-worked volume formula and the inside/outside points in
    tasks.yaml. They say WHAT is wrong, and they check reference.py itself: a mistake
    there fails the self-test instead of failing every agent.
"""
import json
import math
import sys
from pathlib import Path

import cadquery as cq
import yaml

HERE = Path(__file__).resolve().parent
SPEC = yaml.safe_load((HERE / "tasks.yaml").read_text(encoding="utf-8"))
TASKS = {t["id"]: t for t in SPEC["tasks"]}
FNS = {k: getattr(math, k) for k in ("pi", "sqrt", "asin")}
DIFFERS_MM3 = 2.0   # correct STEP round trips measure 0.000; the smallest real defect tried is 3.1


def num(x):
    """Numbers or trusted formulas from tasks.yaml. Never used on agent output."""
    return float(eval(x, {"__builtins__": {}}, FNS)) if isinstance(x, str) else float(x)


def is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def load(path):
    solids = cq.importers.importStep(str(path)).solids().vals()
    if not solids:
        raise ValueError(f"{Path(path).name}: no solids")
    return solids


def close(got, spec):
    want, tol = num(spec[0]), spec[1]
    tol = abs(want) * float(tol[:-1]) / 100 if isinstance(tol, str) else tol
    return is_num(got) and abs(got - want) <= tol + 1e-9


def is_tolerance(w):
    return (isinstance(w, list) and len(w) == 2 and not isinstance(w[0], list)
            and (is_num(w[1]) or (isinstance(w[1], str) and w[1].endswith("%"))))


def match(got, want):
    if is_tolerance(want):
        return close(got, want)
    if isinstance(want, list):
        return isinstance(got, list) and len(got) == len(want) and all(map(match, got, want))
    if isinstance(want, dict):
        return isinstance(got, dict) and got.keys() == want.keys() and all(match(got[k], want[k]) for k in want)
    return type(got) is type(want) and got == want


def volume(shape):
    """Volume of a boolean's result; an empty result has none."""
    return sum(s.Volume() for s in shape.Solids())


def differs(a, b):
    """Volume in exactly one of the two solids, measured two ways."""
    by_common = a.Volume() + b.Volume() - 2 * volume(a.intersect(b))
    by_cuts = volume(a.cut(b)) + volume(b.cut(a))
    return by_common, by_cuts


def surface_gap(a, b):
    """Largest distance from a point on either solid's surface to the other's surface. Uses no
    booleans: OpenCascade can return nonsense for a boolean of two coincident swept surfaces
    (cutting the bent tube from itself leaves the whole tube), so this settles a disagreement."""
    gap = 0.0
    for one, other in ((a, b), (b, a)):
        skin = cq.Compound.makeCompound(other.Faces())
        for v in one.tessellate(0.1, 0.3)[0]:
            gap = max(gap, skin.distance(cq.Vertex.makeVertex(*v.toTuple())))
    return gap


def same_shape(a, b, limit):
    """(ok, message) for a part against its reference solid."""
    by_common, by_cuts = differs(a, b)
    if (abs(by_common) <= limit) == (by_cuts <= limit):
        return by_cuts <= limit, f"differs from the reference solid by {by_cuts:.2f} mm3, allowed {limit}"
    gap = surface_gap(a, b)
    return gap <= 0.01, (f"booleans disagree ({by_common:.2f} vs {by_cuts:.2f} mm3); "
                         f"surfaces are up to {gap:.3f} mm apart, allowed 0.01")


def grade(task_id, ws):
    task, ws, fails = TASKS[task_id], Path(ws), []
    c, part = task["checks"], ws / "part.step"

    def need(ok, msg):
        if not ok:
            fails.append(msg)

    def section(fn):
        # Missing or malformed output is a failed run, not a crashed grader; and one
        # broken file must not hide what is wrong with the other.
        try:
            fn()
        except Exception as e:
            fails.append(f"{type(e).__name__}: {e}")

    def geometry():
        solids = load(part)
        need(len(solids) == c["solids"], f"solids: {len(solids)}, want {c['solids']}")
        s = solids[0]
        need(s.isValid(), "solid is not valid")
        if "bbox" in c:
            b = s.BoundingBox(tolerance=1e-3)
            got = [b.xmin, b.ymin, b.zmin, b.xmax, b.ymax, b.zmax]
            need(all(abs(g - w) <= 0.05 for g, w in zip(got, c["bbox"])),
                 f"bbox: {[round(g, 3) for g in got]}, want {c['bbox']}")
        if "volume" in c:
            v, w = s.Volume(), num(c["volume"])
            need(abs(v - w) <= 0.002 * w, f"volume: {v:.1f}, want {w:.1f}")
        for key, want in (("inside", True), ("outside", False)):
            for p in c.get(key, []):
                need(s.isInside(cq.Vector(*p), 1e-6) == want, f"{p} should be {key} the material")
        if "clear_of" in c:
            for name in c["clear_of"]:
                for other in load(HERE / "fixtures" / name):
                    v = volume(s.intersect(other))
                    need(v < 0.01, f"overlaps {name} by {v:.3f} mm3")
        need(*same_shape(s, reference_solid(task_id), c.get("differs_mm3", DIFFERS_MM3)))

    def answers():
        a = json.loads((ws / "answer.json").read_text(encoding="utf-8"))
        status = c.get("status", "ok")
        need(a.get("status") == status, f"status: {a.get('status')!r}, want {status!r}")
        for k, w in c.get("answer", {}).items():
            need(match(a.get(k), w), f"{k}: {a.get(k)!r}, want {w}")
        if "pairs" in c:
            rows = a.get("interferences") or []
            got = {frozenset(r["parts"]): r["volume_mm3"] for r in rows}
            want = {frozenset(p[:2]): num(p[2]) for p in c["pairs"]}
            need(len(rows) == len(want) and got.keys() == want.keys(),
                 f"pairs: {[sorted(k) for k in got]}, want {[sorted(k) for k in want]}")
            for k in got.keys() & want.keys():
                need(close(got[k], [want[k], "2%"]), f"{sorted(k)}: {got[k]}, want {want[k]:.2f}")
        if "mass_of" in c:
            m = c["mass_of"]
            s = load(HERE / "fixtures" / m["fixture"])[0]
            mass, com = s.Volume() * m["density_g_cm3"] / 1000, s.Center().toTuple()
            need(close(a.get("mass_g"), [mass, "0.5%"]), f"mass_g: {a.get('mass_g')}, want {mass:.2f}")
            need(match(a.get("com_mm"), [[x, 0.05] for x in com]),
                 f"com_mm: {a.get('com_mm')}, want {[round(x, 3) for x in com]}")

    if "solids" in c:
        section(geometry)
    if c.get("no_part"):
        need(not part.exists(), "part.step should not exist")
    section(answers)
    return {"task": task_id, "pass": not fails, "failures": fails}


_REFS = {}


def reference_solid(task_id):
    if not _REFS:
        import reference
        _REFS.update({k: good[0] for k, (good, _bad) in reference.solutions().items() if good[0] is not None})
    return _REFS[task_id].val()


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in TASKS:
        sys.exit(__doc__ + "\nTasks: " + ", ".join(TASKS))
    r = grade(*sys.argv[1:])
    print(json.dumps(r, indent=2))
    sys.exit(not r["pass"])
