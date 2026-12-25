"""A background solve is reused only when nothing it reads has changed (needs FreeCAD).

The body solves used to be keyed on volume, area, bounding box and face count, so moving a
hole returned the previous design's temperatures with ok:true; the prepared-case solves were
keyed on the directory's path, so editing the deck did too.
"""
import re
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker  # noqa: E402

KEY = """
import sys
w = next(m for m in list(sys.modules.values()) if hasattr(m, '_solve_key') and hasattr(m, 'HANDLERS'))
__result__ = w._solve_key({p!r}, 'k', {derived!r})
"""


def key(w, p, derived=None):
    return w.call("run_script", code=KEY.format(p=p, derived=derived or {}))["result"]


def drilled(w, x):
    b = w.call("add_primitive", kind="box", w=100, d=20, h=10)["handle"]
    c = w.call("add_primitive", kind="cylinder", r=3, h=10)["handle"]
    w.call("transform", handle=c, translate=[x, 10, 0])
    return w.call("boolean_op", op="cut", base=b, tool=c)["handle"]


def test_a_moved_hole_is_a_different_part():
    with Worker() as w:
        w.call("new_document", name="c")
        a, b = drilled(w, 20), drilled(w, 50)
        assert key(w, {"body": a, "h": 5}) == key(w, {"body": a, "h": 5})
        assert key(w, {"body": a, "h": 5}) != key(w, {"body": b, "h": 5})
        before = key(w, {"loads": [{"body": a}]})
        w.call("transform", handle=a, translate=[0, 0, 5])
        assert key(w, {"loads": [{"body": a}]}) != before, "the same handle, edited in place"


def test_every_argument_counts():
    with Worker() as w:
        assert key(w, {"element_order": "1st"}) != key(w, {"element_order": "2nd"})
        assert key(w, {}, {"rho": 1}) != key(w, {}, {"rho": 2}), "a material card's value"


def test_files_and_cases_are_read():
    with Worker() as w, tempfile.TemporaryDirectory() as d:
        sif = Path(d, "case.sif")
        sif.write_text("eps = 1\n", encoding="utf-8")
        a = [key(w, {"case_dir": d}), key(w, {"stl": str(sif)})]
        assert a == [key(w, {"case_dir": d}), key(w, {"stl": str(sif)})]
        sif.write_text("eps = 3\n", encoding="utf-8")
        b = [key(w, {"case_dir": d}), key(w, {"stl": str(sif)})]
        assert a[0] != b[0] and a[1] != b[1]


def test_no_handler_keys_a_solve_by_hand():
    src = (REPO / "ankusdrive" / "worker.py").read_text(encoding="utf-8")
    by_hand = [ln.strip() for ln in src.splitlines() if re.search(r"key ?= ?jobs\.content_key\(", ln)]
    assert all("async_demo" in ln for ln in by_hand), by_hand


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:                      # noqa: BLE001 - report each test
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(bool(failed))
