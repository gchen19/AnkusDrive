"""Test the grader before trusting it. Free, no agent, needs cadquery + pyyaml (about 30 s).

  1. a known-good solution to every task must PASS
  2. a plausible wrong solution to every task must FAIL, and so must an empty workspace
  3. SUBTLE: wrong parts with a small or badly placed defect must FAIL. All but one of the first
     13 passed the original bounding-box / 0.2 % volume / point checks
  4. correct parts that use the freedom a prompt leaves must PASS
  5. the committed fixtures are the shapes reference.py describes

Keep this file away from the agent: it holds the answers.
"""
import math
import multiprocessing
import os
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cadquery as cq

import reference as ref
from grade import TASKS, grade, load, same_shape
from reference import box, cyl, rbox


def fill(p, d, z0, z1, x, y):
    return p.union(cyl(d, z0, z1, x, y))


def flange_mixed_holes():
    f = cyl(120, 0, 12).union(cyl(60, 0, 40)).cut(cyl(40, -1, 41))
    for i in range(6):
        a = math.pi * i / 3
        f = f.cut(cyl(11 if i in (0, 1, 3) else 10.8, -1, 13, 50 * math.cos(a), 50 * math.sin(a)))
    return f


def lid_no_corners():
    p = ref.lid()
    for x in (0, 100):
        for y in (0, 60):
            p = p.cut(box(x, y, 35, x + 20, y + 20, 40))
    return p


def lid_inner(r):
    inner = box(4.7, 4.7, 35, 115.3, 75.3, 40)
    ring = rbox(2.7, 2.7, 36, 117.3, 77.3, 40, 3.3).cut(inner.edges("|Z").fillet(r) if r else inner)
    return rbox(0, 0, 40, 120, 80, 43, 6).union(ring)


def shaft_one_chamfer():
    s = cyl(20, 0, 100).faces("<Z").edges().chamfer(1).union(cyl(30, 30, 70))
    return s.rotate((0, 0, 0), (0, 1, 0), 90).cut(box(40, -3, 11.5, 60, 3, 20))


SUBTLE = [
    ("A2-shaft", "no chamfer on the X=100 end", shaft_one_chamfer),
    ("A3-manifold", "second passage 7.6, not 8", lambda: ref.box(0, 0, 0, 60, 40, 30).cut(
        cq.Workplane("YZ").center(20, 15).circle(4).extrude(60)).cut(cyl(7.6, 15, 31, 30, 20))),
    ("B1-move-bolt-circle", "bore changed from 40 to 39.8",
     lambda: ref.flange(100).union(cyl(40, 0, 40).cut(cyl(39.8, -1, 41)))),
    ("B1-move-bolt-circle", "three holes 10.8, not 11", flange_mixed_holes),
    ("B2-thicken-walls", "one boss hole filled in", lambda: fill(ref.enclosure(3, 3), 3, 4.5, 12.5, 108, 12)),
    ("B3-opposite-hand", "hole 8.6, not 9", lambda: box(0, 0, 0, 80, 50, 6).union(box(0, 0, 0, 80, 6, 50))
     .cut(box(-1, 35, -1, 20, 51, 7)).cut(cyl(8.6, -1, 7, 65, 25))),
    ("B4-m8-clearance", "one hole 8.8, not 9", lambda: ref.plate(9).union(
        cyl(9, 0, 8, 10, 50).cut(cyl(8.8, -1, 9, 10, 50)))),
    ("B5-change-order", "one boss hole filled in", lambda: fill(ref.change_order(), 3, 6.5, 14.5, 108, 12)),
    ("B5-change-order", "one boss hole left at the old depth", lambda: ref.change_order().cut(cyl(3, 4.5, 7, 12, 68))),
    ("C1-lid", "lip missing at all four corners", lid_no_corners),
    ("C1-lid", "lip left only near the middle of each side", lambda: ref.lid().cut(
        box(10, 0, 35, 50, 80, 40)).cut(box(70, 0, 35, 110, 80, 40))),
    ("C4-pcb-tray", "one pilot hole missing", lambda: fill(ref.pcb_tray(), 2, 1, 6, 56, 4)),
    ("C4-pcb-tray", "one pilot hole through the floor", lambda: ref.pcb_tray().cut(cyl(2, -1, 2, 56, 4))),
    ("B6-tilted-bracket", "second hole 0.5 off", lambda: ref.tilt(
        ref.handed().cut(cyl(11, -1, 7, 15, 25)).cut(cyl(11, -1, 7, 65, 25.5)))),
    ("C5-adapter-plate", "one hole taken as centred", lambda: ref.adapter().union(
        cyl(5.5, 20, 32, -35, -33.5)).cut(cyl(5.5, 19, 33, -35, -35))),
    ("E3b-file-agrees", "one counterbore 5.9 deep", lambda: fill(ref.plate(t=10, bore_floor=4), 12, 4, 4.1, 90, 50)
     .cut(cyl(6.6, -1, 11, 90, 50))),
]
ALLOWED = [
    ("C1-lid", "square inside corners on the lip", lambda: lid_inner(0)),
    ("C1-lid", "3.3 radius inside corners on the lip", lambda: lid_inner(3.3)),
]


def run(case):
    """(label, task, expected, result) for one case. Rebuilt in the worker: OCC shapes don't pickle."""
    kind, i, task = case
    with tempfile.TemporaryDirectory() as d:
        if kind in ("good", "bad"):
            ref.write(ref.solutions()[task][kind == "bad"], d)
        elif kind in ("subtle", "allowed"):
            make = (SUBTLE if kind == "subtle" else ALLOWED)[i][2]
            ref.write((make(), ref.solutions()[task][0][1]), d)
        return kind, i, task, kind in ("good", "allowed"), grade(task, d)


def main():
    assert ref.solutions().keys() == TASKS.keys(), ref.solutions().keys() ^ TASKS.keys()
    wrong = 0
    for name, make in ref.FIXTURES.items():
        ok, msg = same_shape(load(ref.FIX / f"{name}.step")[0], make().val(), 0.01)
        if not ok:
            wrong += 1
            print(f"WRONG fixture {name}.step: {msg}")
    cases = [(kind, 0, t) for t in TASKS for kind in ("good", "bad", "empty")]
    cases += [("subtle", i, c[0]) for i, c in enumerate(SUBTLE)] + [("allowed", i, c[0]) for i, c in enumerate(ALLOWED)]
    # spawn, not Linux's default fork: the fixture check above has started OpenCascade's threads,
    # and a forked copy of a threaded process deadlocks in its first boolean.
    spawn = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=min(6, os.cpu_count() or 1), mp_context=spawn) as pool:
        for kind, i, task, expect, r in pool.map(run, cases):
            ok = r["pass"] == expect
            wrong += not ok
            note = {"subtle": SUBTLE, "allowed": ALLOWED}[kind][i][1] + ": " if kind in ("subtle", "allowed") else ""
            if kind != "empty" or not ok:
                print(f"{'ok   ' if ok else 'WRONG'} {task:24} {kind:8}{note}{'; '.join(r['failures'])[:150]}")
    print(f"\n{len(TASKS)} tasks, {len(cases)} graded cases, {wrong} grader errors")
    return wrong


if __name__ == "__main__":
    sys.exit(bool(main()))
