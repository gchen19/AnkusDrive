"""Convex hull of a point cloud with numpy alone.

scipy has one, but conda-forge's FreeCAD comes without scipy, and a radiating pocket solved
without its hull came back at 186 C instead of 454 C.
"""
import numpy as np


def convex_hull(points):
    """(triangles, normals, volume): point indices of each hull triangle, its outward unit normal,
    and the hull's volume. ValueError when the points lie in a plane.

    Points are added one at a time. Each is first moved at random by 1e-7 of the size (always the
    same way), so that no four are in one plane and the faces of a box or disc need no special case."""
    pts = np.unique(np.asarray(points, dtype=float), axis=0, return_index=True)[1]
    exact = np.asarray(points, dtype=float)
    size = float(np.ptp(exact, axis=0).max()) if len(exact) else 0.0
    if len(pts) < 4 or size <= 0:
        raise ValueError("a hull needs four points that are not in one plane")
    p = exact + np.random.default_rng(0).uniform(-1e-7, 1e-7, exact.shape) * size

    # a first tetrahedron as large as can be found cheaply
    a = pts[np.argmin(p[pts, 0])]
    b = pts[np.argmax(np.linalg.norm(p[pts] - p[a], axis=1))]
    ab = p[b] - p[a]
    c = pts[np.argmax(np.linalg.norm(np.cross(p[pts] - p[a], ab), axis=1))]
    n = np.cross(ab, p[c] - p[a])
    height = (p[pts] - p[a]) @ n / max(np.linalg.norm(n), 1e-300)
    d = pts[np.argmax(np.abs(height))]
    if np.abs(height).max() < 1e-5 * size:
        raise ValueError("a hull needs four points that are not in one plane")
    middle = p[[a, b, c, d]].mean(axis=0)

    def planes(tri):
        n = np.cross(p[tri[:, 1]] - p[tri[:, 0]], p[tri[:, 2]] - p[tri[:, 0]])
        n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
        return n, np.einsum("ij,ij->i", n, p[tri[:, 0]])

    tri = np.array([[a, b, c], [a, b, d], [a, c, d], [b, c, d]])
    n, off = planes(tri)
    inward = n @ middle > off
    tri[inward] = tri[inward][:, ::-1]
    n, off = planes(tri)
    # far points first: they make most of the others interior at once
    for i in pts[np.argsort(-np.linalg.norm(p[pts] - middle, axis=1), kind="stable")]:
        seen = n @ p[i] - off > 1e-12 * size
        if not seen.any() or i in (a, b, c, d):
            continue
        edges = tri[seen][:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
        # the rim of the part it sees: edges whose other side is not seen
        key = edges[:, 0] * len(p) + edges[:, 1]
        rim = edges[~np.isin(key, edges[:, 1] * len(p) + edges[:, 0])]
        new = np.column_stack([rim, np.full(len(rim), i)])
        new_n, new_off = planes(new)
        tri = np.vstack([tri[~seen], new])
        n, off = np.vstack([n[~seen], new_n]), np.concatenate([off[~seen], new_off])
    q = exact[tri] - exact[a]
    return tri, n, float(np.einsum("ij,ij->i", q[:, 0], np.cross(q[:, 1], q[:, 2])).sum() / 6.0)
