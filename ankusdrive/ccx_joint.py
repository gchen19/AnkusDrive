"""Bolts, pins, springs and ties: the deck edits that neither FreeCAD's writer nor a CalculiX card
gives right on tets. Text and numpy only, so it is tested on its own.

CalculiX has *PRE-TENSION SECTION, but on a tet mesh it moves only the elements that have a whole
face on the section to the new nodes. Every tet that touches it with an edge or a corner still holds
both halves together: a 10 kN bolt came out at 741 N. So the shank is cut here: each node of the cut
gets a twin, and equations give all twins one common jump along the axis, driven by one extra node.
A force on that node tightens the bolt; holding it afterwards locks the nut."""
from __future__ import annotations

import re

import numpy as np

from .ccx_deck import _FACES, _cards, _tri_shape

# 7 points, exact to degree 5: (r, s, weight), the weights summing to a half
_A, _B = 0.470142064105115, 0.101286507323456
_QUAD = [(1 / 3, 1 / 3, 0.1125)] + [
    (r, s, 0.0661970763942531) for r, s in ((_A, _A), (1 - 2 * _A, _A), (_A, 1 - 2 * _A))] + [
    (r, s, 0.0629695902724136) for r, s in ((_B, _B), (1 - 2 * _B, _B), (_B, 1 - 2 * _B))]


def _face_nodes(deck, faces):
    return [[deck["elems"][e][i] for i in _FACES[f] if i < len(deck["elems"][e])] for e, f in faces]


def _push(deck, faces):
    """(node ids [face, node], [(shape values, area vectors into the material)] per point)."""
    ids = np.array(_face_nodes(deck, faces))
    xyz = np.array([[deck["nodes"][n] for n in row] for row in ids])
    out = []
    for r, s, w in _QUAD:
        n, d = _tri_shape(r, s, ids.shape[1] == 6)
        g = np.einsum("eni,nj->eij", xyz, d)
        out.append((n, np.cross(g[:, :, 0], g[:, :, 1]) * w))
    return ids, out


def bearing_loads(deck, faces, force):
    """{node: force} of a pin that pushes a cylindrical face with `force`: pressure that goes with
    the cosine of the angle to the load over the half it presses, and is zero on the other."""
    force = np.asarray(force, float)
    ids, points = _push(deck, faces)
    area = np.array([p for _, p in points])                                 # [point, face, xyz]
    into = area / np.linalg.norm(area, axis=2, keepdims=True)
    a = force.copy()
    for _ in range(100):
        # the resultant is linear in `a` while the same points stay pressed
        k = np.einsum("pei,pej->ij", area * (into @ a > 0)[:, :, None], into)
        new = np.linalg.pinv(k, rcond=1e-4) @ force
        done, a = np.linalg.norm(new - a) < 1e-10 * np.linalg.norm(new), new
        if done:
            break
    press = np.maximum(into @ a, 0.0)
    total = np.einsum("pe,pei->i", press, area)
    bent = a @ force / (np.linalg.norm(a) * np.linalg.norm(force) + 1e-300)
    if np.linalg.norm(total - force) > 0.02 * np.linalg.norm(force) or bent < 0.97:
        raise ValueError("these faces do not cover the half of the hole that the pin presses: "
                         "give every face of the hole")
    out = {}
    for (n, p), pr in zip(points, press):
        f = np.einsum("n,ei->eni", n, p * pr[:, None])
        for i, v in zip(ids.ravel().tolist(), f.reshape(-1, 3)):
            out[i] = out.get(i, 0.0) + v
    # a faceted hole leaves a trace along its axis; the total has to be the force asked for
    left = (force - sum(out.values())) / len(out)
    return {n: f + left for n, f in out.items()}


def spring_nodes(deck, faces, direction=None):
    """[(node, share of the area, unit vector)] of an elastic bed on one CAD face. The shares are
    those that turn a rigid motion of the face into the exact force and moment: on a quadratic
    face the three mid-edge nodes carry a third each and the corners none."""
    ids, points = _push(deck, faces)
    normal = sum(p for _, p in points)
    size = np.linalg.norm(normal, axis=1)
    carry = ids[:, 3:] if ids.shape[1] == 6 else ids
    share, way = {}, {}
    for row, a, n in zip(carry.tolist(), size, normal):
        for i in row:
            share[i] = share.get(i, 0.0) + a / 3.0
            way[i] = way.get(i, 0.0) + n
    whole = sum(share.values())
    fixed = None if direction is None else np.asarray(direction, float) / np.linalg.norm(direction)
    return [(i, share[i] / whole, fixed if fixed is not None else way[i] / np.linalg.norm(way[i]))
            for i in sorted(share)]


def tie_nodes(deck, slave, master, reach):
    """({slave node: [(master node, weight)]}, nodes of the slave face): each node of the slave face
    on the point of the master face next to it, if that is no farther than `reach`."""
    s_ids = sorted({n for row in _face_nodes(deck, slave) for n in row})
    m_ids = np.array(_face_nodes(deck, master))
    quad = m_ids.shape[1] == 6
    xyz = np.array([[deck["nodes"][n] for n in row] for row in m_ids])
    a, u, v = xyz[:, 0], xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]
    uu, uv, vv = (np.einsum("ei,ei->e", p, q) for p, q in ((u, u), (u, v), (v, v)))
    det = uu * vv - uv * uv
    out = {}
    for n in s_ids:
        p = np.array(deck["nodes"][n], float)
        d = p - a
        du, dv = np.einsum("ei,ei->e", d, u), np.einsum("ei,ei->e", d, v)
        r, s = (vv * du - uv * dv) / det, (uu * dv - uv * du) / det
        inside = np.minimum(np.minimum(r, s), 1.0 - r - s)
        far = np.linalg.norm(d - r[:, None] * u - s[:, None] * v, axis=1)
        near = np.flatnonzero((inside > -0.05) & (far < reach + 0.1 * np.sqrt(uu)))
        best = None
        for e in near:
            q = np.array([r[e], s[e]])
            for _ in range(4 if quad else 1):
                w, g = _tri_shape(*q, quad)
                step = np.linalg.lstsq(xyz[e].T @ g, p - w @ xyz[e], rcond=None)[0]
                q = q + step
            w, _ = _tri_shape(*q, quad)
            out_by = max(0.0, -min(q[0], q[1], 1.0 - q[0] - q[1]))
            gap = np.linalg.norm(p - w @ xyz[e])
            if out_by < 0.02 and gap <= reach and (best is None or (out_by, gap) < best[0]):
                best = ((out_by, gap), e, w)
        if best:
            out[n] = [(int(i), float(x)) for i, x in zip(m_ids[best[1]], best[2]) if abs(x) > 1e-9]
    return out, s_ids


class _Mesh:
    """Which tets are neighbours, to cut a bolt and to see what still holds together."""

    def __init__(self, deck):
        self.deck = deck
        self.ids = np.array(sorted(deck["elems"]))
        self.at = {int(e): i for i, e in enumerate(self.ids)}
        corners = np.array([deck["elems"][int(e)][:4] for e in self.ids])
        self.xyz = np.array([[deck["nodes"][int(n)] for n in row] for row in corners])
        self.mid = self.xyz.mean(axis=1)
        local = [_FACES[f][:3] for f in (1, 2, 3, 4)]
        tris = np.sort(np.concatenate([corners[:, c] for c in local]), axis=1)
        order = np.lexsort(tris.T[::-1])
        same = (tris[order[:-1]] == tris[order[1:]]).all(axis=1)
        a, b = order[:-1][same], order[1:][same]
        n = len(self.ids)
        self.pairs = np.stack([a % n, b % n], axis=1)
        self.face = a // n + 1                                 # of the first of the pair
        lone = np.ones(len(tris), bool)
        lone[a] = lone[b] = False
        self.skin = {frozenset((int(t[i]), int(t[j]))) for t in tris[lone] for i, j in ((0, 1), (1, 2), (0, 2))}
        self.open = np.ones(len(a), bool)                      # pairs no cut has separated

    def pieces(self, without=None):
        """The piece number of each element."""
        keep = self.open.copy()
        if without is not None:
            keep[without] = False
        near = [[] for _ in self.ids]
        for i, j in self.pairs[keep].tolist():
            near[i].append(j)
            near[j].append(i)
        out, k = np.full(len(self.ids), -1), 0
        for start in range(len(self.ids)):
            if out[start] >= 0:
                continue
            stack = [start]
            out[start] = k
            while stack:
                for j in near[stack.pop()]:
                    if out[j] < 0:
                        out[j] = k
                        stack.append(j)
            k += 1
        return out


def _joined(piece, links):
    """{piece: cluster} once every set of pieces in `links` counts as one."""
    root = {int(p): int(p) for p in np.unique(piece)}
    root["ground"] = "ground"

    def top(p):
        while root[p] != p:
            p = root[p]
        return p
    for link in links:
        link = [top(p) for p in link]
        for p in link[1:]:
            root[top(p)] = top(link[0])
    return {p: top(p) for p in root}


def _free_motions(deck, body_of, rows):
    """How many rigid motions `rows` leave to the bodies: [(node, direction, node or None)], where
    the first node's motion along the direction is held, or tied to the second one's."""
    bodies = sorted({body_of(n) for a, _, b in rows for n in (a, b) if n is not None}, key=str)
    if not bodies:
        return 0
    at = {b: 6 * i for i, b in enumerate(bodies)}
    xyz = np.array([deck["nodes"][a] for a, _, _ in rows])
    mid, size = xyz.mean(axis=0), np.ptp(xyz, axis=0).max() or 1.0
    m = np.zeros((len(rows), 6 * len(bodies)))
    for k, (a, way, b) in enumerate(rows):
        for n, sign in ((a, 1.0), (b, -1.0)):
            if n is not None:
                i = at[body_of(n)]
                m[k, i:i + 3] += sign * np.asarray(way)
                m[k, i + 3:i + 6] += sign * np.cross((xyz[k] - mid) / size, way)
    return 6 * len(bodies) - int(np.linalg.matrix_rank(m, tol=1e-6 * len(m) ** 0.5))


def _cut(mesh, bolt, taken, links_of):
    """Where to cut a shank, and what the cut separates: (up elements, cut nodes, pair numbers)."""
    deck = mesh.deck
    axis = np.asarray(bolt["axis"], float)
    axis = axis / np.linalg.norm(axis)
    along = (mesh.mid - bolt["point"]) @ axis
    off = np.linalg.norm(mesh.mid - bolt["point"] - along[:, None] * axis, axis=1)
    core = off < 1.02 * bolt["radius"]
    lo, hi = bolt["span"]
    why = {}
    for t in (0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.18, 0.82, 0.1, 0.9):
        up = along > lo + t * (hi - lo)
        a, b = mesh.pairs.T
        crossing = up[a] != up[b]
        cut = np.flatnonzero(crossing & core[a] & core[b] & mesh.open)
        # another bolt on the same axis, a U-bolt's far leg: only what is near this height
        if not len(cut):
            why["empty"] = True
            continue
        rows = _face_nodes(deck, [(int(mesh.ids[a[k]]), int(mesh.face[k])) for k in cut])
        nodes = {n for row in rows for n in row}
        edges = {}
        for row in rows:
            for i, j in ((0, 1), (1, 2), (0, 2)):
                key = frozenset((row[i], row[j]))
                edges[key] = edges.get(key, 0) + 1
        if nodes & taken or any(e not in mesh.skin for e, k in edges.items() if k == 1):
            why["joined"] = True
            continue
        beside = np.array([bool(nodes & set(deck["elems"][int(e)])) for e in mesh.ids]) & up
        loose = crossing & mesh.open & (beside[a] | beside[b])
        loose[cut] = False
        if loose.any():
            why["joined"] = True
            continue
        piece = mesh.pieces(without=cut)
        group = _joined(piece, links_of(piece))
        sides = {group[int(p)] for k in cut for p in piece[mesh.pairs[k]]}
        if len(sides) > 1:
            why["loose"] = True
            continue
        return mesh.ids[beside], sorted(nodes), cut, axis
    if "loose" in why:
        raise ValueError(f"{bolt['name']}: the bolt cannot be tightened, because one end of it is held by "
                         "nothing. Join its head and its nut (or thread) to the parts they press, each with a "
                         "'tie' or a contact_setup pair")
    if "joined" in why:
        raise ValueError(f"{bolt['name']}: the shank is joined to something along its whole length, so there "
                         "is nowhere to tighten it. Give its hole clearance, and tie only the thread")
    raise ValueError(f"{bolt['name']}: no element lies inside this shank")


def _lines(ids, per=10):
    ids = list(ids)
    return "".join(",".join(map(str, ids[i:i + per])) + ",\n" for i in range(0, len(ids), per))


def _equation(terms):
    rows = [",".join(f"{n},{dof},{c:.12G}" for n, dof, c in terms[i:i + 4]) for i in range(0, len(terms), 4)]
    return f"*EQUATION\n{len(terms)}\n" + "\n".join(rows) + "\n"


def edit(text, deck, items, held, loads, thermal=False, grounded=True):
    """Put `items` into a one-step deck. Returns (text, info) with the info `read_back` needs.

    items: dicts of kind 'bolt_preload' {name, force, axis, point, radius, span}, 'bearing' {name, force,
    faces}, 'spring' {name, stiffness, direction, faces: [one list per CAD face]} and 'tie' {name,
    slave, master, reach}. Faces are (element, face number). `held` is {node set: [axes]} of the
    supports. `loads` says whether anything but the bolts loads the parts: then the bolts are
    tightened in a first step and locked in a second, which has the loads."""
    of = {"bolt_preload": [], "bearing": [], "spring": [], "tie": []}
    for item in items:
        of[item["kind"]].append(item)
    info = {"bolts": [], "springs": [], "ties": [], "warnings": [],
            "loose": 0, "contacts": {k[3:].upper(): k[3:] for k in deck["surfaces"] if k.startswith("DEP")}}
    top = max(int(w[0]) for key, _, data in _cards(text) if key == "NODE" for w in data)
    last = max(int(w[0]) for key, _, data in _cards(text) if key == "ELEMENT" for w in data if w[0].isdigit())
    model, in_step, prints = [], [], []
    fixed = {}                                    # node -> axes held by a support
    for name, axes in held.items():
        for n in deck["nsets"].get(name.upper(), ()):
            fixed.setdefault(n, set()).update(axes)
    warm = {n for w in _step_rows(text, "BOUNDARY") if len(w) > 1 and w[1] == "11"
            for n in ([int(w[0])] if w[0].isdigit() else deck["nsets"].get(w[0].upper(), ()))}

    depends = {}                                  # tied node -> [(node, weight)]

    def rests_on(n, goal):
        return n == goal or any(rests_on(m, goal) for m, _ in depends.get(n, ()))
    for tie in of["tie"]:
        found, face = tie_nodes(deck, tie["slave"], tie["master"], tie["reach"])
        if any(n in dict(on) for n, on in found.items()):
            raise ValueError(f"{tie['name']}: the two faces share mesh nodes, so they are bonded already. "
                             "Drop this tie, or mesh with fem_mesh(bonded=false)")
        done = 0
        for n, on in found.items():
            if n in depends or any(rests_on(m, n) for m, _ in on):
                done += 1                          # another tie has it
                continue
            depends[n] = on
            done += 1
            free = [float(i not in fixed.get(n, ())) for i in range(3)]
            info["ties"].append((n, on, np.array(free)))
            dofs = [i + 1 for i in range(3) if free[i]] + [11] * (thermal and n not in warm)
            model += [_equation([(n, d, 1.0)] + [(m, d, -w) for m, w in on]) for d in dofs]
        if done < 3:
            raise ValueError(f"{tie['name']}: the two faces do not touch where the mesh has nodes: "
                             f"{done} of the {len(face)} on the smaller one lie on the other")
        if done < 0.4 * len(face):
            info["warnings"].append(f"{tie['name']}: only {done} of the {len(face)} mesh nodes on the smaller "
                                    "face lie on the other one; the rest is not joined")
    if depends and fixed:
        model.append("*NSET, NSET=ADTIED\n" + _lines(sorted(depends)))
        prints.append("*NODE PRINT, NSET=ADTIED\nRF\n")

    new_nodes, twins = [], []
    for spring in of["spring"]:
        rows = [r for face in spring["faces"] for r in _weighted(deck, spring["faces"], face, spring["direction"])]
        mean = 1.0 / len(rows)
        first = top + 1
        for n, share, way in rows:
            top += 1
            new_nodes.append((top, deck["nodes"][n]))
            # one stiffness for all, with each node's share in its equation
            pull = [(n, i + 1, float(-(share / mean) ** 0.5 * c)) for i, c in enumerate(way) if abs(c) > 1e-9]
            model.append(_equation([(top, 1, 1.0)] + pull))
        name = f"ADSPRING{len(info['springs']) + 1}"
        model.append(f"*ELEMENT, TYPE=SPRING1, ELSET={name}\n"
                     + "".join(f"{last + i + 1},{first + i}\n" for i in range(len(rows)))
                     + f"*SPRING, ELSET={name}\n1\n{spring['stiffness'] * mean:.12G}\n"
                     + f"*NSET, NSET={name}\n" + _lines(range(first, top + 1))
                     # the element wakes all three of its node's axes, and only the first has a spring
                     + f"*BOUNDARY\n{name},2,3\n" + f"{name},11,11\n" * thermal)
        last += len(rows)
        prints.append(f"*NODE PRINT, NSET={name}\nRF\n")
        info["springs"].append({"name": spring["name"], "set": name, "at": {
            first + i: (n, ((share / mean) ** 0.5 * way).tolist()) for i, (n, share, way) in enumerate(rows)}})

    for pin in of["bearing"]:
        push = bearing_loads(deck, pin["faces"], pin["force"])
        in_step.append("*CLOAD\n" + "".join(f"{n},{i + 1},{f[i]:.12G}\n" for n, f in sorted(push.items())
                                            for i in range(3) if abs(f[i]) > 1e-12))

    mesh = _Mesh(deck)
    sprung = {n for s in info["springs"] for n, _ in s["at"].values()}
    faces = {k: {n for row in _face_nodes(deck, v) for n in row} for k, v in deck["surfaces"].items()}
    pairs = [(k, "IND" + k[3:]) for k in faces if k.startswith("DEP") and "IND" + k[3:] in faces]
    at_rest = sprung | set(fixed)
    where = {}
    for i, e in enumerate(mesh.ids):
        for n in deck["elems"][int(e)]:
            where.setdefault(n, []).append(i)

    def of_pieces(piece, ns):
        return {int(piece[i]) for n in ns for i in where.get(n, ())}

    def ties_of(piece):
        return [list(t) for t in {(int(piece[where[n][0]]), int(piece[where[on[0][0]][0]]))
                                  for n, on in depends.items()}]

    def links_of(piece):
        return ([sorted(of_pieces(piece, faces[a] | faces[b])) for a, b in pairs] + ties_of(piece)
                + [["ground", *of_pieces(piece, at_rest)]] + [sorted(of_pieces(piece, ns)) for ns in rigid])
    rigid = [ns for name, ns in deck["nsets"].items() if name + "_REFNODE" in deck["nsets"]]
    taken = at_rest | set(depends) | {m for on in depends.values() for m, _ in on}
    taken |= set().union(*faces.values(), *(ns for k, ns in deck["nsets"].items() if k != "NALL"))

    swap, tighten, lock = {}, "", ""
    for bolt in of["bolt_preload"]:
        up, nodes, cut, axis = _cut(mesh, bolt, taken, links_of)
        mesh.open[cut] = False
        taken |= set(nodes)
        twin = {n: top + 1 + i for i, n in enumerate(nodes)}
        top += len(nodes) + 1
        twins += [(m, deck["nodes"][n]) for n, m in twin.items()]
        new_nodes.append((top, bolt["point"]))
        for e in up.tolist():
            swap[e] = [twin.get(n, n) for n in swap.get(e, deck["elems"][e])]
        for n, m in twin.items():
            for i, c in enumerate(axis):
                model.append(_equation([(m, i + 1, 1.0), (n, i + 1, -1.0)]
                                       + ([(top, 1, float(c))] if abs(c) > 1e-9 else [])))
            if thermal:
                model.append(_equation([(m, 11, 1.0), (n, 11, -1.0)]))
        name = f"ADBOLT{len(info['bolts']) + 1}"
        model.append(f"*NSET, NSET={name}\n" + _lines(twin.values()) + f"*NSET, NSET=ADPULL_{name}\n{top}\n")
        tighten += f"*CLOAD\n{top},1,{bolt['force']:.12G}\n"
        lock += f"*BOUNDARY, FIXED\n{top},1,1\n"
        prints.append(f"*NODE PRINT, NSET={name}, TOTALS=ONLY\nRF\n")
        info["bolts"].append({"name": bolt["name"], "set": name, "axis": axis.tolist(), "force": bolt["force"]})

    if grounded:
        piece = mesh.pieces()
        group = _joined(piece, links_of(piece))
        for p in np.unique(piece):
            if group[int(p)] != group["ground"]:
                info["adrift"] = [int(e) for e in mesh.ids[piece == p]]
                break
        info["loose"] = _held_by_contact(text, deck, piece, where, pairs, faces, held, info, [
            *([int(p) for p in piece[mesh.pairs[k]]] for k in np.flatnonzero(~mesh.open)),
            *ties_of(piece), *(sorted(of_pieces(piece, ns)) for ns in rigid)]) if pairs else 0
    if swap:
        text = _soften_contact(_replace_elements(text, swap), min(b["span"][1] - b["span"][0] for b in of["bolt_preload"]))
    nodes = "".join(f"{n},{x:.12G},{y:.12G},{z:.12G}\n" for n, (x, y, z) in twins)
    nodes = (f"*NODE, NSET=Nall\n{nodes}" if nodes else "") + (
        "*NODE\n" + "".join("{},{:.12G},{:.12G},{:.12G}\n".format(n, *x) for n, x in new_nodes) if new_nodes else "")
    head, mark, step = text.partition("*STEP")
    body, frd, out = step.partition("*NODE FILE")
    if in_step:
        body += "".join(in_step)
    out, end, foot = out.rpartition("*END STEP")
    out += "\n" * (not out.endswith("\n")) + "".join(prints)
    step = f"{mark}{body}{frd}{out}{end}{foot}"
    if tighten:
        # the first step is without heat: every part as warm as it was at the start
        warmth = "".join("*TEMPERATURE\n" + "\n".join(map(",".join, data)) + "\n" for key, par, data in _cards(head)
                         if key == "INITIAL CONDITIONS" and par.get("TYPE", "").upper() == "TEMPERATURE")
        step = _two_steps(step, warmth + tighten, lock, "".join(prints), loads)
    return head + nodes + "".join(model) + step, info


def _held_by_contact(text, deck, piece, where, pairs, faces, held, info, joined):
    """How many motions the supports, springs and contacts leave free, a contact counting as if it
    held along its normal, and in every direction with friction."""
    root = _joined(piece, joined)

    def body_of(n):
        return root[int(piece[where[n][0]])]

    def some(ns):
        ns = sorted(n for n in ns if n in where)
        return ns[::max(1, len(ns) // 40)]
    rough, name = set(), ""
    for key, par, _ in _cards(text):
        name = par.get("NAME", "") if key == "SURFACE INTERACTION" else name
        if key == "FRICTION":
            rough.add(name[3:])
    every = np.eye(3)
    rows = [(n, every[i], None) for name, axes in held.items()
            for n in some(deck["nsets"].get(name.upper(), ())) for i in axes]
    rows += [(n, way, None) for s in info["springs"] for n, way in list(s["at"].values())[::max(1, len(s["at"]) // 40)]]
    for a, b in pairs:
        other = min(faces[b])
        ids, points = _push(deck, deck["surfaces"][a])
        push = sum(p for _, p in points)
        for row, n in list(zip(ids.tolist(), push))[::max(1, len(ids) // 40)]:
            ways = every if a[3:] in rough else [n / np.linalg.norm(n)]
            rows += [(i, way, other) for i in row[:3] for way in ways]
    return _free_motions(deck, body_of, rows)


def _weighted(deck, faces, face, direction):
    """spring_nodes of one CAD face, its shares scaled to the area of all of them."""
    def area(fs):
        return sum(np.linalg.norm(p, axis=1).sum() for _, p in _push(deck, fs)[1])
    part = area(face) / sum(area(f) for f in faces)
    return [(n, share * part, way) for n, share, way in spring_nodes(deck, face, direction)]


def _step_rows(text, card):
    return [w for key, _, data in _cards(text.partition("*STEP")[2]) for w in data if key == card] if text else []


def _replace_elements(text, swap):
    out, inside = [], False
    for line in text.split("\n"):
        if line.startswith("*") and not line.startswith("**"):
            inside = line.upper().startswith("*ELEMENT")
        elif inside:
            w = line.split(",")
            new = swap.get(int(w[0])) if w[0].strip().isdigit() else None
            if new:
                if len([x for x in w if x.strip()]) != len(new) + 1:
                    raise RuntimeError("an element of the bolt is written over several lines")
                line = ", ".join(map(str, [w[0].strip(), *new]))
        out.append(line)
    return "\n".join(out)


def _soften_contact(text, length):
    """Give contacts without a stiffness of their own one that suits a bolted joint: each acts as 1%
    more bolt length. With ccx's own, 50 E per mm, a joint that opens at its rim took 35 iterations
    where this takes 20, for the same bolt force."""
    stiff = max((float(data[0][0]) for key, _, data in _cards(text) if key == "ELASTIC"), default=0.0)
    slope = stiff * min(50.0, max(1.0, 100.0 / length))
    return re.sub(r"(\*SURFACE BEHAVIOR,\s*PRESSURE-OVERCLOSURE=LINEAR\n)\s*0(?:\.0*)?\s*\n",
                  lambda m: f"{m[1]}{slope:.6G}\n", text)


def _two_steps(step, tighten, lock, prints, loads):
    """Tighten with the supports in place, then lock the bolts and apply the loads."""
    head, analysis, rest = re.split(r"^(\*(?:STATIC|COUPLED|UNCOUPLED)[^\n]*\n[^\n]*\n)", step, maxsplit=1, flags=re.M)
    if not loads:
        return f"{head}{analysis}{tighten}{rest}"
    hold = ""
    for key, _, data in _cards(rest.partition("*NODE FILE")[0]):
        if key == "BOUNDARY":
            # a support that moves does so with the loads
            rows = [",".join((w + w[1:2])[:3]) for w in data if w[1] != "11"]
            hold += "*BOUNDARY\n" + "\n".join(rows) + "\n" if rows else ""
    first = re.sub(r"^\*(COUPLED|UNCOUPLED)[^\n]*", "*STATIC", analysis)
    return (f"{head}{first}{hold}{tighten}{prints}*END STEP\n"
            f"{head}{analysis}*CLOAD, OP=NEW\n{lock}{rest}")


# --- the .dat -----------------------------------------------------------------

def _tables(dat):
    """[{(what, set): total, or {node: force}}] at the end of each step."""
    steps, step, lines = [], None, iter(dat.splitlines())
    for line in lines:
        m = re.match(r"\s*S T E P\s+(\d+)", line)
        if m:
            if m[1] != step:
                steps.append({})
            step = m[1]
            continue
        m = re.match(r"\s*(total force|forces) \(fx,fy,fz\) for set (\S+) and time", line)
        if m and steps:
            next(lines, None)
            rows = {}
            for row in lines:
                w = row.split()
                if len(w) not in (3, 4):
                    break
                rows[int(w[0]) if len(w) == 4 else 0] = np.array([float(x) for x in w[-3:]])
            steps[-1][m[1], m[2].upper()] = rows[0] if m[1] == "total force" and 0 in rows else rows
        m = re.match(r"\s*statistics for slave set DEP(\S+), master", line)
        if m and steps:
            wanted = steps[-1].setdefault(("contact", m[1]), [])
            for row in lines:
                if row.lstrip().startswith("area,"):
                    next(lines, None)
                    wanted.append([float(x) for x in next(lines, "").split()])
                    break
    return steps


def read_back(info, dat):
    """{bolts: [{name, preload_n, force_n, shear_n}], contacts_n: {name: N pressing it together},
    springs: {name: force on the part}, at: {node: force of the springs on it}, tied: {node: ccx's
    nodal force}} of a run."""
    steps = _tables(dat)
    out = {"bolts": [], "contacts_n": {}, "springs": {}, "at": {}, "tied": {}}
    if not steps:
        return out
    out["tied"] = steps[-1].get(("forces", "ADTIED"), {})
    for b in info["bolts"]:
        axis = np.array(b["axis"])
        pull = [-s["total force", b["set"]] for s in steps if ("total force", b["set"]) in s]
        if pull:
            along = [float(p @ axis) for p in pull]
            out["bolts"].append({"name": b["name"], "preload_n": along[0], "force_n": along[-1],
                                 "shear_n": float(np.linalg.norm(pull[-1] - along[-1] * axis))})
    for s in info["springs"]:
        forces = steps[-1].get(("forces", s["set"]), {})
        total = np.zeros(3)
        for q, (n, way) in s["at"].items():
            f = -forces[q][0] * np.array(way) if q in forces else np.zeros(3)
            out["at"][n] = out["at"].get(n, 0.0) + f
            total += f
        out["springs"][s["name"]] = total.tolist()
    for key, rows in steps[-1].items():
        # each increment prints three tables: the whole force, its normal and its shear part
        rows = [r for r in (rows[-3:] if key[0] == "contact" else []) if len(r) == 3]
        if rows:
            press = -rows[0][1]                   # not a number once nothing touches
            out["contacts_n"][info["contacts"].get(key[1], key[1])] = press + 0.0 if press == press else 0.0
    return out


def other_forces(info, seen, own, load):
    """{supported node: force its springs and ties put on it}, from ccx's nodal forces `own`, the
    applied ones and what read_back found. ccx leaves equations out of its nodal forces, so without this a support that
    shares a node with a tie or a spring would claim their force as its own."""
    ties = {n: (row, mask) for n, row, mask in info["ties"]}
    users = {}
    for n, (row, _) in ties.items():
        for m, w in row:
            users.setdefault(m, []).append((n, w))
    zero, at, every = np.zeros(3), seen["at"], {**seen["tied"], **own}

    def given(n):
        """What hangs on n, and its springs."""
        return sum((-w * taken(s) for s, w in users.get(n, ())), zero) + at.get(n, zero)

    def taken(n):
        if n not in ties:
            return zero
        return ties[n][1] * (every.get(n, zero) - load.get(n, 0.0) - given(n))
    return {n: given(n) + taken(n) for n in own if n in users or n in ties or n in at}
