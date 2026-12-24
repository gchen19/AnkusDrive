"""The numpy convex hull against exact volumes and areas. No FreeCAD, no scipy.

Run:  python3 tests/test_hull.py
"""
import math
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packages" / "ankusdrive-analysis" / "src"))

import numpy as np  # noqa: E402

from ankusdrive_analysis.hull import convex_hull  # noqa: E402

GRID = np.stack(np.meshgrid(*[np.linspace(0, 1, 7)] * 3), -1).reshape(-1, 3)


def _prism(n, r, h):
    return np.array([[r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), z]
                     for i in range(n) for z in (0, h)])


def _check(points, volume, area):
    points = np.asarray(points, dtype=float)
    tri, normals, got = convex_hull(points)
    q = points[tri]
    n = np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0])
    assert abs(got / volume - 1) < 1e-9, (got, volume)
    assert abs(np.linalg.norm(n, axis=1).sum() / 2 / area - 1) < 1e-9
    edges = Counter((int(t[i]), int(t[j])) for t in tri for i, j in ((0, 1), (1, 2), (2, 0)))
    assert all(c == 1 and edges[(b, a)] == 1 for (a, b), c in list(edges.items())), "not closed"
    # every point is behind every face
    assert (normals @ points.T - np.einsum("ij,ij->i", normals, q[:, 0])[:, None]).max() < 1e-6 * np.ptp(points)


def test_box_full_of_points():
    _check(GRID * [30, 20, 10] + 1e4, 6000, 2200)
    _check(np.vstack([GRID, GRID]), 1, 6)


def test_l_shape_is_filled_in():
    ell = [[x, y, z] for x, y in ((0, 0), (5, 0), (5, 1), (1, 1), (1, 5), (0, 5)) for z in (0, 2)]
    _check(ell, 2 * (25 - 8), 2 * (25 - 8) + 2 * (5 + 5 + 1 + 1 + 4 * math.sqrt(2)))


def test_disc_and_rod():
    for n, r, h in ((200, 100, 0.02), (60, 0.5, 1000)):
        base, side = n / 2 * r * r * math.sin(2 * math.pi / n), 2 * n * r * math.sin(math.pi / n) * h
        _check(_prism(n, r, h), base * h, 2 * base + side)


def test_flat_is_refused():
    for flat in (GRID * [1, 1, 0], GRID[:3], np.zeros((9, 3)), [[i, i, i] for i in range(9)]):
        try:
            convex_hull(flat)
        except ValueError:
            continue
        raise AssertionError("a flat cloud has no hull")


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
