"""CAD into NGSolve: load the BREP the worker wrote and give its solids and faces their names.

Runs where the ``ngsolve`` wheel (LGPL-2.1) is, never inside FreeCAD: both carry their own
OpenCASCADE. NGSolve is imported lazily, so the module loads without it.
"""
from __future__ import annotations

import math
import os


def threads() -> int:
    """Threads for a solve: ANKUSDRIVE_NGSOLVE_THREADS, else the idle cores, up to four. NGSolve's
    threads spin while they wait: with two on a machine whose cores were all taken, a cavity took
    eight times as long as with one."""
    if os.environ.get("ANKUSDRIVE_NGSOLVE_THREADS"):
        return max(1, int(os.environ["ANKUSDRIVE_NGSOLVE_THREADS"]))
    try:
        busy = os.getloadavg()[0]
    except (AttributeError, OSError):       # Windows
        busy = 0.0
    return max(1, min(4, int((os.cpu_count() or 1) - busy)))


def load(brep: str, solids: list, faces: list = ()):
    """The compound in ``brep`` with every solid and face named.

    ``solids`` and ``faces`` are {name, size (mm3 or mm2), center}. They are matched by position,
    not by order: the two kernels need not number a shape alike. A solid or face without a
    match is an error, since a material or a wall on the wrong one would go unnoticed."""
    from netgen.occ import OCCGeometry
    shape = OCCGeometry(brep).shape
    diag = _diagonal(shape)
    _name(list(shape.solids), solids, diag, "solid")
    if faces:
        _name(list(shape.faces), faces, diag, "face")
    return shape


def _diagonal(shape) -> float:
    lo, hi = shape.bounding_box
    return math.dist(tuple(lo), tuple(hi))


def _name(parts, wanted, diag, what):
    used = set()
    for part in parts:
        c, size = tuple(part.center), part.mass
        best = min(range(len(wanted)), key=lambda i: math.dist(c, wanted[i]["center"]) / diag
                   + abs(size / wanted[i]["size"] - 1.0))
        w = wanted[best]
        if math.dist(c, w["center"]) > 1e-4 * diag or abs(size / w["size"] - 1.0) > 1e-3:
            raise RuntimeError(f"a {what} of {size:.6g} at {c} came through the CAD transfer changed")
        used.add(best)
        part.name = w["name"]
    if len(used) != len(wanted):
        raise RuntimeError(f"{len(wanted) - len(used)} {what}s were lost in the CAD transfer")


def size_of(solid, elements: float) -> float:
    """Element size that puts about ``elements`` across the thinnest section of ``solid``."""
    area = sum(f.mass for f in solid.faces)
    return 2.0 * solid.mass / area / elements


def change(old: float, new: float) -> float:
    """Relative change between two answers."""
    return abs(new - old) / max(abs(new), abs(old), 1e-300)


SHAPE_LIMIT = 0.2


def element_shape(mesh):
    """(worst element's smallest over largest Jacobian, [(point, element size)] of the bad ones).
    1 is undistorted, 0 folded flat, below 0 turned inside out.

    A coarse mesh of a round body has tetrahedra with several faces on one curved wall. Curving
    presses them flat: the volume stays right to 1e-5 while a sphere's Q comes out 12 % off."""
    import ngsolve as ng
    import numpy as np
    points = mesh.MapToAllElements(ng.IntegrationRule(ng.TET, 6), ng.VOL)
    det = ng.Det(ng.specialcf.JacobianMatrix(3))(points).reshape(mesh.ne, -1)
    ratio = det.min(axis=1) / np.abs(det).max(axis=1)
    bad = []
    for i in np.nonzero(ratio < 2 * SHAPE_LIMIT)[0]:
        v = np.array([mesh[k].point for k in mesh[ng.ElementId(ng.VOL, int(i))].vertices])
        bad.append((v.mean(axis=0), max(np.linalg.norm(p - q) for p in v for q in v)))
    return float(ratio.min()), bad


class Mesher:
    """Curved meshes of one model, each checked before anything is solved on it.

    ``shape_of(factor)`` returns the netgen shape with every element size divided by ``factor``,
    its overall element size and grading, and [(point, size)] where it must be finer.

    A smaller size cap alone may return nearly the same mesh, and then two answers agree because
    they are the same answer: the cap shrinks until there are twice as many elements. Where
    curving pressed an element flat the mesh is made finer there, then at every curved wall."""

    def __init__(self, shape_of, safety=1.0):
        self.shape_of, self.safety = shape_of, safety   # elements per radius of curvature

    def _one(self, order, factor, small, *args):
        import ngsolve as ng
        from netgen.meshing import MeshingParameters
        from netgen.occ import OCCGeometry
        shape, maxh, grading, points = self.shape_of(factor, *args)
        # the size on a curved wall follows the factor too: left alone it is the same on every mesh,
        # and a coax's rod gave a Q 1.6 % off that two meshes agreed on to 0.02 %
        mp = MeshingParameters(maxh=maxh, grading=grading, curvaturesafety=self.safety * factor)
        for p, h in [*points, *small]:
            mp.RestrictH(float(p[0]), float(p[1]), float(p[2]), float(h))
        mesh = ng.Mesh(OCCGeometry(shape).GenerateMesh(mp=mp))
        mesh.Curve(order)
        return mesh

    def mesh(self, order, factor, before, *args):
        """(mesh, factor used, worst element shape) with at least twice ``before`` elements."""
        from netgen.meshing import NgException
        small, why, turn = [], "", 0
        for _ in range(24):
            try:
                mesh = self._one(order, factor, small, *args)
            except NgException as e:    # coarse facets of close walls can cut through each other
                factor, small, why = factor * 1.1, [], f"Netgen says {str(e).strip()!r}"
                continue
            if mesh.ne < 2 * before:
                factor, small = factor * 1.15, []
                continue
            shape, bad = element_shape(mesh)
            if shape >= SHAPE_LIMIT:
                return mesh, factor, shape
            why, turn = "elements at a curved wall come out folded", turn + 1
            if turn % 6:
                small += [(p, 0.5 * h) for p, h in bad]
            else:
                self.safety, factor, small = 1.5 * self.safety, 1.1 * factor, []
        raise RuntimeError(f"no usable mesh of these solids: {why}. Very thin gaps, walls or slivers may need to go")
