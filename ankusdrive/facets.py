"""One tessellation, many rays: the geometry the DfX screens share.

A shape is tessellated once and every question a screen asks of it ("how thick is
the wall here", "can a straight pull free this point", "how wide is this slot") is a
ray against the triangles, cast in bulk through a bounding-box tree. Asking the same
of the B-rep costs one boolean of the whole solid per ray.

FreeCAD-free (numpy only). Lengths are in the caller's units.
"""
from __future__ import annotations

import numpy as np

_CHUNK = 8192
# A ray through a wall leaves it roughly along the far face's normal. One that grazes
# out of the side of a rim or an edge does not, and its length is not a thickness.
OPPOSED = 0.82


def _cross(a, b):
    """np.cross for (N, 3) arrays, without its overhead."""
    ax, ay, az, bx, by, bz = *a.T, *b.T
    return np.stack((ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx), 1)


class Facets:
    """Outward-facing triangles ``tris`` (T,3,3), each tagged with the index of its
    B-rep face. ``tol`` is the chord error; ``curved`` flags the faces that have one."""

    def __init__(self, tris, face, tol=0.0, curved=()):
        tris = np.asarray(tris, float).reshape(-1, 3, 3)
        cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        size = np.linalg.norm(cross, axis=1)
        keep = size > 1e-14 * max(float(size.max(initial=0.0)), 1e-300)
        if not keep.any():
            raise ValueError("the shape has no surface to sample")
        self.tris, self.face = tris[keep], np.asarray(face, int)[keep]
        self.area = size[keep] / 2.0
        self.normal = cross[keep] / size[keep, None]
        self.lo, self.hi = self.tris.min((0, 1)), self.tris.max((0, 1))
        self.diag = float(np.linalg.norm(self.hi - self.lo))
        self.eps = self.diag * 1e-6
        self.tol, self.curved = tol, np.asarray(curved, bool)
        self._points = None
        self._build()

    # --- the tree: a complete binary tree over triangles sorted by median splits ---

    def _build(self):
        n = len(self.tris)
        self.depth = max(0, int(np.floor(np.log2(n / 4.0)))) if n >= 8 else 0
        centre, order = self.tris.mean(1), np.arange(n)
        for level in range(self.depth):
            cut = (np.arange(2 ** level + 1) * n) // 2 ** level
            node = np.repeat(np.arange(2 ** level), np.diff(cut))
            c = centre[order]
            span = (np.maximum.reduceat(c, cut[:-1]) - np.minimum.reduceat(c, cut[:-1]))
            key = c[np.arange(n), span.argmax(1)[node]]
            order = order[np.lexsort((key, node))]
        self.order = order
        self.cut = (np.arange(2 ** self.depth + 1) * n) // 2 ** self.depth
        lo = np.minimum.reduceat(self.tris[order].min(1), self.cut[:-1]) - self.eps
        hi = np.maximum.reduceat(self.tris[order].max(1), self.cut[:-1]) + self.eps
        self.boxes = [(lo, hi)]
        for _ in range(self.depth):
            lo = np.minimum(lo[0::2], lo[1::2])
            hi = np.maximum(hi[0::2], hi[1::2])
            self.boxes.insert(0, (lo, hi))

    def hits(self, origin, direction, reach=np.inf):
        """Every (ray, triangle, distance) crossing with 0 < distance <= ``reach``."""
        origin = np.asarray(origin, float).reshape(-1, 3)
        direction = np.broadcast_to(np.asarray(direction, float), origin.shape)
        out = [self._hits(origin[i:i + _CHUNK], direction[i:i + _CHUNK], i, reach)
               for i in range(0, len(origin), _CHUNK)]
        if not out:
            return np.zeros(0, int), np.zeros(0, int), np.zeros(0)
        return tuple(np.concatenate(c) for c in zip(*out))

    def _hits(self, o, d, offset, reach):
        with np.errstate(over="ignore", divide="ignore"):
            inv = 1.0 / np.where(np.abs(d) < 1e-300, 1e-300, d)
        ray, node = np.arange(len(o)), np.zeros(len(o), int)
        for level, (lo, hi) in enumerate(self.boxes):
            if level:
                ray = np.repeat(ray, 2)
                node = np.repeat(node * 2, 2)
                node[1::2] += 1
            with np.errstate(over="ignore"):
                a = (lo[node] - o[ray]) * inv[ray]
                b = (hi[node] - o[ray]) * inv[ray]
            near, far = np.minimum(a, b).max(1), np.maximum(a, b).min(1)
            keep = (far >= near) & (far >= 0.0) & (near <= reach)
            ray, node = ray[keep], node[keep]
        count = self.cut[node + 1] - self.cut[node]
        ray = np.repeat(ray, count)
        first = np.repeat(self.cut[node] - np.concatenate(([0], np.cumsum(count)[:-1]))
                          if len(count) else count, count)
        tri = self.order[first + np.arange(len(ray))]
        v0 = self.tris[tri, 0]
        e1, e2 = self.tris[tri, 1] - v0, self.tris[tri, 2] - v0
        dr = d[ray]
        p = _cross(dr, e2)
        det = np.einsum("ij,ij->i", e1, p)
        ok = np.abs(det) > 1e-9 * 2.0 * self.area[tri]       # parallel: never a crossing
        s = o[ray] - v0
        with np.errstate(divide="ignore", invalid="ignore"):
            u = np.einsum("ij,ij->i", s, p) / det
            q = _cross(s, e1)
            v = np.einsum("ij,ij->i", dr, q) / det
            t = np.einsum("ij,ij->i", e2, q) / det
            ok &= (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1.0 + 1e-9) & (t > 0.0) & (t <= reach)
        return ray[ok] + offset, tri[ok], t[ok]

    def blocked(self, origin, direction):
        """Whether each ray meets the solid at all."""
        out = np.zeros(len(origin), bool)
        out[self.hits(origin, direction)[0]] = True
        return out

    def first(self, origin, direction, leaving=False):
        """(distance, triangle) of the nearest crossing, (inf, -1) for none.
        ``leaving`` counts only crossings out of the material."""
        origin = np.asarray(origin, float).reshape(-1, 3)
        d = np.broadcast_to(np.asarray(direction, float), origin.shape)
        dist, which = np.full(len(origin), np.inf), np.full(len(origin), -1)
        # Most answers are near: look there first, then follow the rays still flying.
        for reach in (0.05 * self.diag, np.inf):
            left = np.flatnonzero(which < 0)
            ray, tri, t = self.hits(origin[left], d[left], reach)
            ray = left[ray]
            if leaving:
                k = np.einsum("ij,ij->i", d[ray], self.normal[tri]) > 0.0
                ray, tri, t = ray[k], tri[k], t[k]
            order = np.lexsort((t, ray))
            ray, tri, t = ray[order], tri[order], t[order]
            lead = np.concatenate((np.ones(min(1, len(ray)), bool), ray[1:] != ray[:-1]))
            dist[ray[lead]], which[ray[lead]] = t[lead], tri[lead]
        return dist, which

    # --- where to look ---

    def spread(self, tri, count):
        """``count`` points spread evenly by area over the triangles ``tri``.
        Deterministic (a low-discrepancy sequence). Returns (points, triangles)."""
        cum = np.cumsum(self.area[tri])
        i = np.arange(count)
        t = tri[np.minimum(np.searchsorted(cum, (i + 0.5) / count * cum[-1]), len(tri) - 1)]
        a, b = (0.5 + i * 0.7548776662466927) % 1.0, (0.5 + i * 0.5698402909980532) % 1.0
        flip = a + b > 1.0
        a, b = np.where(flip, 1.0 - a, a), np.where(flip, 1.0 - b, b)
        v = self.tris[t]
        return v[:, 0] + a[:, None] * (v[:, 1] - v[:, 0]) + b[:, None] * (v[:, 2] - v[:, 0]), t

    @property
    def samples(self):
        """(points, triangle, interior): per B-rep face, points spread by area plus one
        at its middle (``interior`` True) and one just inside each vertex, because a
        tapered wall is thinnest at an edge."""
        if self._points is None:
            self._points = self._sample()
        return self._points

    def _sample(self):
        faces = np.unique(self.face)
        per = int(np.clip(4000 // len(faces), 8, 32))
        corners = 4 * per
        pts, tri, inner = [], [], []
        for f in faces:
            idx = np.flatnonzero(self.face == f)
            p, t = self.spread(idx, per)
            v = self.tris[idx]
            mid = (v.mean(1) * self.area[idx, None]).sum(0) / self.area[idx].sum()
            j = idx[self._holds(idx, mid)]
            if len(j):
                p, t = np.vstack((mid, p)), np.concatenate((j[:1], t))
            flat = v.reshape(-1, 3)
            _, pick = np.unique(np.round(flat / (self.eps * 10)), axis=0, return_index=True)
            pick = pick[::max(1, len(pick) // corners)]
            corner, c = flat[pick], v[pick // 3].mean(1)
            step = np.minimum(0.1, 2e-4 * self.diag
                              / np.maximum(np.linalg.norm(c - corner, axis=1), 1e-300))
            pts += [p, corner + step[:, None] * (c - corner)]
            tri += [t, idx[pick // 3]]
            inner += [np.ones(len(p), bool), np.zeros(len(pick), bool)]
        return np.vstack(pts), np.concatenate(tri), np.concatenate(inner)

    def _holds(self, idx, p):
        v, n = self.tris[idx], self.normal[idx]
        on = np.abs(np.einsum("ij,ij->i", p - v[:, 0], n)) <= self.eps
        for k in range(3):
            edge = v[:, (k + 1) % 3] - v[:, k]
            on &= np.einsum("ij,ij->i", np.cross(edge, p - v[:, k]), n) >= 0.0
        return on

    # --- what to measure ---

    def walls(self, pts, tri):
        """Wall thickness under each point: how far straight in until the FIRST way out,
        inf where that way out is not a wall's other side (see OPPOSED)."""
        n = self.normal[tri]
        t, out = self.first(pts - self.eps * n, -n, leaving=True)
        facing = -np.einsum("ij,ij->i", n, self.normal[out])
        return np.where((out >= 0) & (facing >= OPPOSED), t + self.eps, np.inf)

    def balls(self, pts, tri, cloud=8000):
        """Diameter of the largest ball that touches the surface at each point and stays
        inside. A rim or an end face reads its width here, where a ray reads its height."""
        # At least 32 points a face: a small one bounds the ball as well as a large one.
        share = self.area / self.area.sum() * cloud
        q, qt = (np.concatenate(c) for c in zip(*(
            self.spread(idx, max(32, int(share[idx].sum())))
            for idx in (np.flatnonzero(self.face == f) for f in np.unique(self.face)))))
        qn, n = self.normal[qt], self.normal[tri]
        out = np.empty(len(pts))
        for i in range(0, len(pts), 256):
            gap = pts[i:i + 256, None] - q[None]
            deep = np.einsum("ijk,ik->ij", gap, n[i:i + 256])
            # The point's own face and its smooth neighbours do not bound the ball.
            other = (n[i:i + 256] @ qn.T < 0.3) & (deep > self.eps)
            with np.errstate(divide="ignore", invalid="ignore"):
                d = np.where(other, np.einsum("ijk,ijk->ij", gap, gap) / deep, np.inf)
            out[i:i + 256] = d.min(1)
        return out

    def free(self, pts, tri, direction):
        """Whether a straight line from just off the surface along ``direction`` gets
        clear of the solid."""
        return ~self.blocked(pts + self.eps * self.normal[tri], direction)

    # --- what the screens ask, one answer per B-rep face index ---

    def thinnest(self, limit=None):
        """{face: (wall, point)} at the thinnest wall found under each face. A chord
        error either side of ``limit`` is the tessellation, not the part, and reads as
        the limit."""
        pts, tri, _ = self.samples
        t, face, out = self.walls(pts, tri), self.face[tri], {}
        for f in np.unique(face):
            k = np.flatnonzero(face == f)
            k = k[t[k].argmin()]
            if np.isfinite(t[k]):
                wall = float(t[k])
                if limit and self.curved.any() and abs(wall - limit) <= 2 * self.tol:
                    wall = float(limit)
                out[int(f)] = (wall, pts[k])
        return out

    def sections(self):
        """{face: (thickness, point)}: the typical section under each face that has a
        wall behind it, and under key None the thickest place in the part. Rims and
        ends are not walls and are left out."""
        pts, tri, inner = self.samples
        pts, tri = pts[inner], tri[inner]
        n, face = self.normal[tri], self.face[tri]
        ray = self.first(pts - self.eps * n, -n, leaving=True)[0]
        ball = np.minimum(self.balls(pts, tri), ray)
        wall = np.isfinite(self.walls(pts, tri)) & (ball >= 0.9 * ray)
        out = {}
        for f in np.unique(face[wall]):
            k = np.flatnonzero(wall & (face == f))
            k = k[np.argsort(ball[k], kind="stable")[len(k) // 2]]
            out[int(f)] = (float(ball[k]), pts[k])
        k = int(np.where(wall, ball, 0.0).argmax()) if wall.any() else int(ball.argmax())
        out[None] = (float(ball[k]), pts[k])
        return out

    def trapped(self, pull):
        """{face: (blocked fraction, point)} for each face a straight pull along
        ``pull`` frees in neither direction. A wall standing along the pull is only
        trapped when most of it is: a ledge above it shadows part, and the ledge is the
        face to name."""
        pull = np.asarray(pull, float)
        pts, tri, inner = self.samples
        pts, tri = pts[inner], tri[inner]
        held = ~(self.free(pts, tri, pull) | self.free(pts, tri, -pull))
        lean, face, out = np.abs(self.normal[tri] @ pull), self.face[tri], {}
        for f in np.unique(face[held]):
            k = np.flatnonzero(face == f)
            share = float(held[k].mean())
            if share > (0.05 if np.median(lean[k]) > 0.17 else 0.5):
                out[int(f)] = (share, pts[k[held[k]][0]])
        return out

    def approaches(self, directions, axes):
        """{face: [[direction, ...], ...]}: how a straight tool gets at each face. One
        inner list when a single approach does it (any of those named), several when the
        face needs more than one, none when nothing reaches it. ``axes`` gives the axis
        of each concave cylinder: a closed bore is only drilled along its own."""
        pts, tri, inner = self.samples
        pts, tri = pts[inner], tri[inner]
        n, face = self.normal[tri], self.face[tri]
        names, seen = list(directions), {}
        for d in names:
            v = np.asarray(directions[d], float)
            ok = n @ v >= -1e-6
            ok[ok] = self.free(pts[ok], tri[ok], v)
            seen[d] = ok
        across = self.first(pts + self.eps * n, n)[0]
        out = {}
        for f in np.unique(face):
            k = np.flatnonzero(face == f)
            use = names
            if f in axes:
                axis, radius = axes[f]
                if (across[k] <= 2.02 * radius).mean() > 0.5:
                    use = [d for d in names
                           if abs(np.dot(axis, directions[d])) > 1.0 - 1e-6]
            see = {d: seen[d][k] for d in use}
            share = {d: float(see[d].mean()) for d in use}
            best = max(share.values(), default=0.0)
            every = np.any(list(see.values()), axis=0).mean() if see else 0.0
            if best < 0.05 or (every < 0.9 and self._self_shaded(
                    f, pts[k], n[k], ~np.any(list(see.values()), axis=0),
                    [directions[d] for d in use])):
                out[int(f)] = []
            elif best >= 0.9 or every < 0.9:
                # What stays shadowed from everywhere is under a face with no approach
                # at all, and that face is the finding.
                out[int(f)] = [[d for d in use if share[d] >= min(0.9, 0.9 * best)]]
            else:
                parts, left = [], np.ones(len(k), bool)
                while left.mean() > 0.1:
                    d = max(use, key=lambda d: (see[d] & left).sum())
                    parts.append([d])
                    left &= ~see[d]
                out[int(f)] = parts
        return out

    def _self_shaded(self, face, pts, n, unseen, directions):
        """Whether the face hides over a tenth of itself (a ball cavity behind a narrow
        mouth), so that no other face will be named for it."""
        own = np.zeros(len(pts), bool)
        for v in np.asarray(directions, float):
            k = np.flatnonzero(unseen & (n @ v >= -1e-6))
            hit = self.first(pts[k] + self.eps * n[k], v)[1]
            own[k] |= (hit >= 0) & (self.face[hit] == face)
        return own.mean() > 0.1

    def slots(self, reach, directions):
        """Facing walls a cutter must fit between: [(face, width, depth, point)], depth
        along the shortest approach in ``reach`` ({face: [direction, ...]})."""
        pts, tri, _ = self.samples
        n, face = self.normal[tri], self.face[tri]
        gap, hit = self.first(pts + self.eps * n, n)
        gap = gap + self.eps
        facing = -np.einsum("ij,ij->i", n, self.normal[hit])
        gap = np.where((hit >= 0) & (facing >= OPPOSED), gap, np.inf)
        out, done = [], set()
        for f, dirs in reach.items():
            k = np.flatnonzero((face == f) & np.isfinite(gap))
            if not len(k) or (len(self.curved) and self.curved[f]):
                continue
            j = k[gap[k].argmin()]
            k = k[gap[k] <= 1.5 * gap[j]]
            depth = min((float(np.ptp(pts[k] @ np.asarray(directions[d], float)))
                         for d in dirs
                         if abs(np.dot(n[j], directions[d])) < 0.26), default=0.0)
            other = int(self.face[hit[j]])
            if depth > 0 and (other, f) not in done:
                done.add((f, other))
                out.append((f, float(gap[j]), depth, pts[j]))
        return out

    # --- printing ---

    def overhang(self, up, angle_deg=45.0, bridge=0.0, count=2000):
        """What hangs in the air when built along ``up``. A down-facing surface flatter
        than ``angle_deg`` from horizontal needs support unless it is on the bed or
        spans no more than ``bridge`` between two anchored ends. Returns {area,
        bridge_area, support_volume (the column down to whatever is below), height,
        bed_area, faces: {face: area}, at}."""
        up = np.asarray(up, float) / np.linalg.norm(up)
        z, nz = self.tris @ up, self.normal @ up
        floor = float(z.min())
        flat = max(self.eps, self.tol) * 2
        down = nz < -np.cos(np.radians(angle_deg)) - 1e-9
        bed = down & (z.max(1) <= floor + flat)
        out = {"area": 0.0, "bridge_area": 0.0, "support_volume": 0.0, "faces": {},
               "at": None, "height": float(z.max()) - floor,
               "bed_area": float(self.area[bed].sum())}
        air = np.flatnonzero(down & ~bed)
        if not len(air):
            return out
        pts, tri = self.spread(air, count)
        each = float(self.area[air].sum()) / count
        fall = self.first(pts - self.eps * up, -up)[0]
        held = np.zeros(count, bool)
        if bridge > 0:
            side = np.cross(up, np.eye(3)[np.abs(up).argmin()])
            side /= np.linalg.norm(side)
            turn = np.arange(8) * np.pi / 8
            # A flat ceiling is anchored where it is; a vault or the top of a bore is
            # as wide as the opening a little way down.
            sag = np.where(nz[tri] < -0.98, 0.005, 0.25) * bridge
            low = pts - np.minimum(sag, 0.5 * fall)[:, None] * up
            for a in np.outer(np.cos(turn), side) + np.outer(np.sin(turn), np.cross(up, side)):
                held |= self.first(low, a)[0] + self.first(low, -a)[0] <= bridge
        drop = np.minimum(fall, pts @ up - floor)
        tall = np.where(held, 0.0, drop * -nz[tri])
        for f in np.unique(self.face[tri[~held]]):
            out["faces"][int(f)] = float((~held & (self.face[tri] == f)).sum() * each)
        out.update(area=float((~held).sum() * each), bridge_area=float(held.sum() * each),
                   support_volume=float(tall.sum() * each))
        if not held.all():
            out["at"] = pts[tall.argmax()]
        return out
