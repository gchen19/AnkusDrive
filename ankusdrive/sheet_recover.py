"""
Sheet-metal recovery from a solid (issue #497): unfold parts AnkusDrive did not author.

``ankusdrive.sheetmetal`` develops a flat pattern from its OWN feature model — a base
profile plus a tree of rectangular flanges. That is the right design for parts the
sheet_* tools build, and it cannot describe the parts people actually draw: FreeCAD's
SheetMetal addon interleaves bends with pockets and holes, auto-mitres neighbouring
flanges, cuts reliefs, and bends several edges in one feature. Replaying that from the
addon's stored properties would mean re-implementing the addon.

So this module reads the one thing that is always there — the finished solid:

* **Trace one skin.** A constant-thickness sheet has two skins, and each skin is a
  tangent-continuous chain ``plane - cylinder - plane - ...``. Edge faces meet a skin
  at 90 degrees, and so do drilled holes, so tangency alone separates "bend" from
  everything else. Starting from the largest planar face, a breadth-first walk over
  tangent neighbours yields the bend tree.

* **Unbend by rigid motions.** Every planar face gets a rigid transform into the flat
  plane: its parent's transform, composed with a rotation about the bend axis (which
  lays it into the parent's plane) and a translation by the bend allowance
  ``BA = theta * (R + K*t)``. Rigid transforms keep circles circular and slots
  slot-shaped, so the flat pattern carries the real cut-outs. The bend strip itself
  is mapped by developing the cylinder at the neutral radius.

* **Check the answer against physics, not against itself.** At ``K = 0.5`` the
  neutral fibre is the mid-surface and unfolding conserves volume exactly, so
  ``flat_area(K=0.5) * t`` must equal the solid's volume. That is an independent
  gate: a missed flange, a wrong thickness or a wrong radius all show up in it.

* **Use the addon's numbers as declarations to verify, never as geometry.** The
  SheetMetal addon's FeaturePython objects lose their proxy headless, but their
  properties (thickness, radius, angle, K-factor) are still in the document.
  :func:`addon_declared` reads them WITHOUT importing the addon; :func:`recover`
  compares them with what the solid says and reports any disagreement.

Out of scope, and reported rather than faked: formed features (dimples, louvres,
countersinks aside), conical or rolled bends, a zero-radius crease on BOTH skins,
and non-uniform thickness. They show up as a failed volume gate or a warning.

This module needs FreeCAD (``Part``); it is imported lazily by the worker, exactly
like ``realize.py``.
"""

import math

from ankusdrive import sheetmetal as sm

# Geometry tolerances. Lengths in mm; the angular one is 1 - cos(angle).
LIN_TOL = 1e-4
TANGENT_TOL = 1e-6
VOLUME_GATE_PCT = 0.5       # flat_area(K=0.5)*t vs solid volume
DEFLECTION_MM = 0.01        # chord error when a curved flat edge becomes a polyline
FUSE_TOL = 1e-5


# --- 1. addon declarations ----------------------------------------------------

def _prop(obj, name, default=None):
    try:
        return getattr(obj, name) if name in obj.PropertiesList else default
    except Exception:
        return default


def _num(v):
    """A Quantity or a float as a plain float (mm / degrees)."""
    return float(getattr(v, "Value", v))


def _feature_chain(obj):
    """The objects whose history produced ``obj``: the PartDesign Body's features up
    to the Tip, or the BaseFeature chain of a lone feature."""
    group = _prop(obj, "Group")
    if obj.TypeId == "PartDesign::Body" and group is not None:
        return list(group)
    for parent in getattr(obj, "InList", []):
        if parent.TypeId == "PartDesign::Body":
            return list(_prop(parent, "Group") or [])
    chain, seen, cur = [], set(), obj
    while cur is not None and cur.Name not in seen:
        seen.add(cur.Name)
        chain.append(cur)
        nxt = _prop(cur, "BaseFeature")
        if nxt is None:
            base = _prop(cur, "baseObject")
            nxt = base[0] if base else None
        cur = nxt
    return chain[::-1]


def addon_declared(obj):
    """What FreeCAD's SheetMetal addon stored about ``obj``, read off the document.

    The addon's features are FeaturePython objects; without the addon installed
    their proxy is gone but their properties persist, and a property signature is
    enough to recognise them: a *base bend* carries ``BendSketch`` + ``thickness``,
    a *wall* carries ``BendType`` + ``radius`` + ``kfactor``. Nothing is imported.

    Returns ``None`` when no addon feature is in the history, else
    ``{thickness_mm, k_factors, k_factor, radii_mm, walls: [...], base: {...},
    wall_bend_count}``. ``k_factor`` is the single K every wall agrees on, or None
    when they disagree. ``wall_bend_count`` counts one bend per selected edge."""
    base, walls = None, []
    for o in _feature_chain(obj):
        if not o.TypeId.endswith("FeaturePython"):
            continue
        props = set(o.PropertiesList)
        if {"BendSketch", "thickness"} <= props:
            base = {"name": o.Name, "label": o.Label,
                    "thickness_mm": _num(o.thickness),
                    "radius_mm": _num(_prop(o, "radius", 0.0)),
                    "bend_side": str(_prop(o, "BendSide", ""))}
        elif {"BendType", "radius", "kfactor"} <= props:
            link = _prop(o, "baseObject")
            edges = list(link[1]) if link else []
            walls.append({
                "name": o.Name, "label": o.Label,
                "radius_mm": _num(o.radius), "angle_deg": _num(o.angle),
                "length_mm": _num(_prop(o, "length", 0.0)),
                "k_factor": float(o.kfactor),
                "bend_type": str(o.BendType), "edges": len(edges),
                "auto_miter": bool(_prop(o, "AutoMiter", False)),
            })
    if base is None and not walls:
        return None
    ks = sorted({w["k_factor"] for w in walls})
    radii = sorted({w["radius_mm"] for w in walls}
                   | ({base["radius_mm"]} if base else set()))
    return {
        "thickness_mm": base["thickness_mm"] if base else None,
        "k_factors": ks,
        "k_factor": ks[0] if len(ks) == 1 else None,
        "radii_mm": radii,
        "base": base,
        "walls": walls,
        "wall_bend_count": sum(max(1, w["edges"]) for w in walls),
    }


# --- 2. face classification ---------------------------------------------------

def _kind(face):
    name = type(face.Surface).__name__
    if name == "Plane":
        return "plane"
    if name == "Cylinder":
        return "cylinder"
    return "other"


def _normal_at(face, point):
    """Outward (solid-exterior) unit normal of ``face`` at ``point``."""
    u, v = face.Surface.parameter(point)
    return face.normalAt(u, v)


def _edge_mid(edge):
    return edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))


def _is_line(edge):
    return type(edge.Curve).__name__ in ("Line", "LineSegment")


def _radial(axis_point, axis_dir, point):
    """(unit radial vector, axial coordinate) of ``point`` about an axis."""
    rel = point - axis_point
    s = rel.dot(axis_dir)
    rad = rel - axis_dir * s
    length = rad.Length
    if length < 1e-12:
        raise ValueError("point lies on the bend axis")
    return rad * (1.0 / length), s


def _adjacency(faces):
    """edge hash -> [(face index, edge)], verified with isSame so a hash collision
    cannot weld two unrelated faces together."""
    table = {}
    for i, f in enumerate(faces):
        for e in f.Edges:
            table.setdefault(e.hashCode(), []).append((i, e))
    return table


def _neighbours(table, i, edge):
    return [j for j, other in table.get(edge.hashCode(), ())
            if j != i and other.isSame(edge)]


def detect_thickness(faces, kinds, root):
    """Sheet thickness: the nearest planar face BEHIND the root skin, facing the
    other way. A hem's return leg is further back, so the minimum is the far skin."""
    f = faces[root]
    n = _normal_at(f, f.CenterOfMass)
    p0 = f.CenterOfMass
    best = None
    for i, g in enumerate(faces):
        if i == root or kinds[i] != "plane":
            continue
        ng = _normal_at(g, g.CenterOfMass)
        if ng.dot(n) > -1.0 + TANGENT_TOL:
            continue
        d = (p0 - g.CenterOfMass).dot(n)
        if d > LIN_TOL and (best is None or d < best):
            best = d
    return best


def opposite_skin(faces, kinds, root, t):
    """The largest planar face one thickness behind ``root`` — the other skin."""
    f = faces[root]
    n = _normal_at(f, f.CenterOfMass)
    p0 = f.CenterOfMass
    best = None
    for i, g in enumerate(faces):
        if i == root or kinds[i] != "plane":
            continue
        if _normal_at(g, g.CenterOfMass).dot(n) > -1.0 + TANGENT_TOL:
            continue
        if abs((p0 - g.CenterOfMass).dot(n) - t) > 10 * LIN_TOL:
            continue
        if best is None or g.Area > faces[best].Area:
            best = i
    return best


# --- 3. the skin walk ---------------------------------------------------------

class _Bend:
    """One cylindrical skin face, entered across a straight edge.

    ``entry`` is the flattening transform of the plane TANGENT to the cylinder at
    the entry line — the parent's own transform when the parent is planar, a
    virtual one when two bend faces follow each other directly."""

    def __init__(self, App, face, entry, entry_point, t, k):
        surf = face.Surface
        self.axis_dir = App.Vector(surf.Axis)
        self.axis_point = App.Vector(surf.Center)
        self.face_radius = float(surf.Radius)
        self.entry = entry
        self.rho1, _ = _radial(self.axis_point, self.axis_dir, entry_point)
        mid = face.valueAt(*[0.5 * (a + b) for a, b in
                             zip(face.ParameterRange[0::2], face.ParameterRange[1::2])])
        d = self.axis_dir.cross(self.rho1)
        rho_m, _ = _radial(self.axis_point, self.axis_dir, mid)
        self.d = d if rho_m.dot(d) >= 0 else d * -1.0
        # the outward normal points AT the axis on a concave skin: this face is the
        # inside of the bend, so its radius is the inner radius R.
        concave = _normal_at(face, mid).dot(rho_m) < 0
        self.direction = "up" if concave else "down"
        self.inner_radius = self.face_radius if concave else self.face_radius - t
        self.t = t
        self.set_k(k)

    def set_k(self, k):
        self.k = k
        self.neutral_radius = self.inner_radius + k * self.t

    def phi(self, point):
        rho, s = _radial(self.axis_point, self.axis_dir, point)
        a = math.atan2(rho.dot(self.d), rho.dot(self.rho1))
        if a < -1e-7:
            a += 2.0 * math.pi
        return max(a, 0.0), s

    def flat(self, point):
        """Develop a point of the cylinder into the flat plane."""
        a, s = self.phi(point)
        on_entry = self.axis_point + self.axis_dir * s + self.rho1 * self.face_radius
        return self.entry.multVec(on_entry + self.d * (a * self.neutral_radius))

    def exit_transform(self, App, point):
        """Flattening transform of the plane tangent at the line through ``point``."""
        theta, s = self.phi(point)
        target = self.axis_point + self.axis_dir * s + self.rho1 * self.face_radius
        rot = None
        for sign in (-1.0, 1.0):
            cand = App.Placement(App.Vector(0, 0, 0),
                                 App.Rotation(self.axis_dir, sign * math.degrees(theta)),
                                 self.axis_point)
            if (cand.multVec(point) - target).Length < 1e-5 * max(1.0, self.face_radius):
                rot = cand
                break
        if rot is None:
            raise ValueError("bend exit line does not rotate onto its entry line")
        shift = App.Placement(self.d * (theta * self.neutral_radius), App.Rotation())
        return self.entry.multiply(shift.multiply(rot)), theta


def _same_cylinder(a, b):
    sa, sb = a.Surface, b.Surface
    if abs(sa.Radius - sb.Radius) > LIN_TOL:
        return False
    if abs(abs(sa.Axis.dot(sb.Axis)) - 1.0) > TANGENT_TOL:
        return False
    rel = sb.Center - sa.Center
    return (rel - sa.Axis * rel.dot(sa.Axis)).Length < LIN_TOL


def trace_skin(shape, thickness=None, k=0.5, k_by_face=None, root=None):
    """Walk one skin of a sheet-metal solid and return its bend tree.

    Returns ``{thickness, root, faces, kinds, planes: {face index: Placement},
    bends: {face index: _Bend}, links: [...]}``. ``links`` records which bend face
    joins which two faces and through what angle. A flange this skin cannot reach
    (a zero-radius crease) is simply absent — :func:`recover` catches that with
    the volume gate and tries the other skin.
    ``k_by_face`` overrides ``k`` per bend face index (placements chain through
    bends, so a mixed-K part must be walked with every K known up front)."""
    import FreeCAD as App
    k_by_face = k_by_face or {}
    faces = list(shape.Faces)
    kinds = [_kind(f) for f in faces]
    planar = [i for i, kd in enumerate(kinds) if kd == "plane"]
    if not planar:
        raise ValueError("no planar face: this is not a bent flat sheet")
    if root is None:
        root = max(planar, key=lambda i: faces[i].Area)
    t = float(thickness) if thickness else detect_thickness(faces, kinds, root)
    if not t or t <= 0:
        raise ValueError("could not determine the sheet thickness; pass thickness_mm")
    table = _adjacency(faces)

    f0 = faces[root]
    n0 = _normal_at(f0, f0.CenterOfMass)
    rot0 = App.Rotation(n0, App.Vector(0, 0, 1))
    z0 = rot0.multVec(f0.CenterOfMass).z
    planes = {root: App.Placement(App.Vector(0, 0, -z0), rot0)}
    bends, links = {}, []
    queue = [root]
    while queue:
        i = queue.pop(0)
        f = faces[i]
        for e in f.Edges:
            for j in _neighbours(table, i, e):
                if j in planes or j in bends or kinds[j] == "other":
                    continue
                g = faces[j]
                pm = _edge_mid(e)
                if kinds[i] == "plane":
                    if _normal_at(f, pm).dot(_normal_at(g, pm)) < 1.0 - TANGENT_TOL:
                        continue                      # an edge face or a hole wall
                    if kinds[j] == "plane":
                        planes[j] = planes[i]         # a split of the same flat
                    else:
                        if not _is_line(e):
                            continue
                        bends[j] = _Bend(App, g, planes[i], pm, t, k_by_face.get(j, k))
                        links.append({"bend": j, "from": i})
                    queue.append(j)
                    continue
                # leaving a bend face
                bend = bends[i]
                if kinds[j] == "cylinder" and _same_cylinder(f, g) and not _is_line(e):
                    # the same bend, split across its width by a relief or a hole
                    twin = _Bend(App, g, bend.entry, pm, t, k_by_face.get(j, k))
                    twin.rho1, twin.d = bend.rho1, bend.d
                    bends[j] = twin
                    links.append({"bend": j, "from": i, "split": True})
                    queue.append(j)
                    continue
                if not _is_line(e):
                    continue
                if _normal_at(f, pm).dot(_normal_at(g, pm)) < 1.0 - TANGENT_TOL:
                    continue
                theta, _ = bend.phi(pm)
                if theta < 1e-6:
                    continue                          # back across the entry line
                placement, theta = bend.exit_transform(App, pm)
                if kinds[j] == "plane":
                    planes[j] = placement
                else:
                    bends[j] = _Bend(App, g, placement, pm, t, k_by_face.get(j, k))
                links.append({"bend": i, "to": j, "angle_rad": theta,
                              "exit_point": pm})
                queue.append(j)

    return {"thickness": t, "root": root, "faces": faces, "kinds": kinds,
            "planes": planes, "bends": bends, "links": links}


# --- 4. the flat pattern ------------------------------------------------------

def _flat_plane_face(face, placement):
    out = face.copy()
    out.transformShape(placement.toMatrix())
    return out


def _flat_bend_face(Part, App, face, bend):
    """Develop a bend face. Axis-parallel edges stay straight and circumferential
    arcs become straight, so the common rectangular strip is exact; anything else
    (a hole drilled through the bend) is developed point by point."""
    wires = []
    for wire in [face.OuterWire] + [w for w in face.Wires
                                    if not w.isSame(face.OuterWire)]:
        pts = []
        for edge in wire.OrderedEdges:
            sample = (edge.discretize(2) if _is_line(edge)
                      else edge.discretize(Deflection=DEFLECTION_MM))
            if edge.Orientation == "Reversed":
                sample = sample[::-1]
            flat = [bend.flat(p) for p in sample]
            if pts and (pts[-1] - flat[0]).Length > 1e-6:
                # OrderedEdges is head-to-tail but an edge can be stored backwards
                if (pts[-1] - flat[-1]).Length < (pts[-1] - flat[0]).Length:
                    flat = flat[::-1]
            pts.extend(flat if not pts else flat[1:])
        pts = [App.Vector(p.x, p.y, 0.0) for p in pts]
        if (pts[0] - pts[-1]).Length > 1e-7:
            pts.append(pts[0])
        else:
            pts[-1] = pts[0]
        wires.append(Part.makePolygon(pts))
    return Part.Face(wires) if len(wires) > 1 else Part.Face(wires[0])


def _wire_polygon(wire):
    pts = []
    for edge in wire.OrderedEdges:
        sample = (edge.discretize(2) if _is_line(edge)
                  else edge.discretize(Deflection=DEFLECTION_MM))
        if pts and (pts[-1] - sample[0]).Length > (pts[-1] - sample[-1]).Length:
            sample = sample[::-1]
        elif not pts and len(wire.OrderedEdges) > 1:
            nxt = wire.OrderedEdges[1]
            ends = (nxt.valueAt(nxt.FirstParameter), nxt.valueAt(nxt.LastParameter))
            if min((sample[0] - q).Length for q in ends) < \
                    min((sample[-1] - q).Length for q in ends):
                sample = sample[::-1]
        pts.extend(sample if not pts else sample[1:])
    if len(pts) > 1 and (pts[0] - pts[-1]).Length < 1e-6:
        pts.pop()
    return [[p.x, p.y] for p in pts]


def _as_circle(wire):
    """(x, y, diameter) when the wire is one full circle, else None."""
    edges = wire.Edges
    if not edges or any(type(e.Curve).__name__ != "Circle" for e in edges):
        return None
    c0 = edges[0].Curve
    for e in edges[1:]:
        if (e.Curve.Center - c0.Center).Length > 1e-5 or \
                abs(e.Curve.Radius - c0.Radius) > 1e-5:
            return None
    if abs(sum(e.Length for e in edges) - 2.0 * math.pi * c0.Radius) > 1e-4:
        return None
    return c0.Center.x, c0.Center.y, 2.0 * c0.Radius


def _group_bends(trace):
    """Merge the faces of one physical bend (split by reliefs, or walked as several
    faces) into a record. Key: the entry transform's parent face set + the axis."""
    faces, bends = trace["faces"], trace["bends"]
    exits = {}
    for link in trace["links"]:
        if "to" in link:
            exits.setdefault(link["bend"], []).append(link)
    groups = []
    for idx, bend in bends.items():
        placed = None
        for grp in groups:
            other = bends[grp["faces"][0]]
            if _same_cylinder(faces[idx], faces[grp["faces"][0]]) and \
                    (other.entry.multVec(other.axis_point)
                     - bend.entry.multVec(bend.axis_point)).Length < 1e-4 and \
                    abs(other.d.dot(bend.d) - 1.0) < 1e-6:
                placed = grp
                break
        if placed is None:
            placed = {"faces": [], "angle_rad": 0.0, "children": []}
            groups.append(placed)
        placed["faces"].append(idx)
        for link in exits.get(idx, []):
            placed["angle_rad"] = max(placed["angle_rad"], link["angle_rad"])
            placed["children"].append(link["to"])
    return groups


def recover(shape, thickness=None, k=None, material=None, declared=None,
            name_prefix="Bend"):
    """Develop a sheet-metal SOLID into its flat pattern — see :func:`_develop`
    for the returned dict.

    A zero-radius bend or a closed hem is a sharp crease on one skin and a proper
    cylinder on the other, so one skin can see a flange the other cannot. The
    largest face's skin is tried first; if its volume gate fails the opposite skin
    is walked too and the better development wins. ``skin`` in the result says
    which one that was ("primary" / "opposite") — the opposite skin's flat pattern
    is the mirror image, with up/down labelled as seen from that side."""
    first = _develop(shape, thickness, k, material, declared, name_prefix, None)
    first["skin"] = "primary"
    if first["volume_gate"]["ok"]:
        return first
    faces = list(shape.Faces)
    kinds = [_kind(f) for f in faces]
    planar = [i for i, kd in enumerate(kinds) if kd == "plane"]
    root = max(planar, key=lambda i: faces[i].Area)
    other = opposite_skin(faces, kinds, root, first["thickness"])
    if other is None:
        return first
    try:
        second = _develop(shape, first["thickness"], k, material, declared,
                          name_prefix, other)
    except Exception:
        return first
    second["skin"] = "opposite"
    if second["volume_gate"]["error_pct"] < first["volume_gate"]["error_pct"]:
        return second
    return first


def _develop(shape, thickness, k, material, declared, name_prefix, root):
    """Develop a sheet-metal SOLID into its flat pattern.

    ``k`` pins the K-factor; else the addon's stored K (``declared["k_factor"]``)
    is used; else the press-brake corpus picks one per bend from material and r/t.
    ``declared`` is :func:`addon_declared`'s dict, used for K and thickness and
    then compared with what the solid shows.

    Returns the same shape of dict ``sheetmetal.unfold`` does — ``outline``,
    ``holes``, ``bend_lines``, ``bends``, ``flat_size``, ``blank_area_mm2``,
    ``fidelity`` ... — so the DXF writer and the DFM screen take it unchanged, plus:

    * ``cutouts``: non-circular inner loops as polygons;
    * ``source``: ``"recovered_from_solid"``;
    * ``volume_gate``: ``{flat_volume_k05_mm3, solid_volume_mm3, error_pct, ok}``;
    * ``declared``: the addon comparison, when an addon history was found.

    ``fidelity`` is "exact" only when every K was supplied (argument or addon) AND
    the volume gate passes AND nothing the addon declared is contradicted."""
    import FreeCAD as App
    import Part

    warnings = []
    t_declared = declared.get("thickness_mm") if declared else None
    trace = trace_skin(shape, thickness=thickness or t_declared, root=root)
    t = trace["thickness"]
    faces, bends = trace["faces"], trace["bends"]
    groups = _group_bends(trace)

    # --- K per bend ---
    k_pinned = k if k is not None else (declared or {}).get("k_factor")
    k_note = ("supplied" if k is not None else
              "SheetMetal addon stored kfactor" if k_pinned is not None else None)
    exact = True
    for grp in groups:
        radius = max(bends[grp["faces"][0]].inner_radius, 0.0)
        info = sm.k_factor(t, radius, material=material, k=k_pinned)
        if k_note:
            info = dict(info, source=k_note if k is None else info["source"])
        if info["fidelity"] != "exact":
            exact = False
        grp["kinfo"] = info
        for idx in grp["faces"]:
            bends[idx].set_k(info["k"])
    # exit transforms were computed at the placeholder K; rebuild the placements
    # now that each bend knows its own.
    trace = trace_skin(shape, thickness=t, root=root,
                       k_by_face={idx: bends[idx].k for idx in bends})
    planes, bends = trace["planes"], trace["bends"]

    # --- flat faces ---
    flat_faces, area_planes, strip_area, strip_area_k05 = [], 0.0, 0.0, 0.0
    for idx, placement in planes.items():
        ff = _flat_plane_face(faces[idx], placement)
        flat_faces.append(ff)
        area_planes += ff.Area
    for idx, bend in bends.items():
        try:
            ff = _flat_bend_face(Part, App, faces[idx], bend)
        except Exception as exc:
            warnings.append(f"bend face {idx + 1} could not be developed: {exc}")
            continue
        flat_faces.append(ff)
        strip_area += ff.Area
        if bend.neutral_radius > 1e-9:
            strip_area_k05 += ff.Area * (bend.inner_radius + 0.5 * t) / bend.neutral_radius

    fused = flat_faces[0] if len(flat_faces) == 1 else \
        flat_faces[0].fuse(flat_faces[1:], FUSE_TOL)
    try:
        fused = fused.removeSplitter()
    except Exception:
        pass
    out_faces = list(fused.Faces)
    if len(out_faces) != 1:
        warnings.append(
            f"the flat pattern came out as {len(out_faces)} separate pieces, not "
            "one blank — the skin walk did not connect the whole part")
    blank = max(out_faces, key=lambda f: f.Area)
    sum_area = area_planes + strip_area
    fused_area = sum(f.Area for f in out_faces)
    if fused_area < sum_area * (1.0 - 1e-4) - 1e-3:
        warnings.append(
            "the flat pattern overlaps itself (developed regions cover "
            f"{sum_area - fused_area:.2f} mm2 twice): this part cannot be cut "
            "from one flat blank as modelled")

    outline = _wire_polygon(blank.OuterWire)
    if sm._signed_area([tuple(p) for p in outline]) < 0:
        outline = outline[::-1]
    holes, cutouts = [], []
    for wire in blank.Wires:
        if wire.isSame(blank.OuterWire):
            continue
        circ = _as_circle(wire)
        if circ:
            holes.append({"x": circ[0], "y": circ[1],
                          "diameter_mm": round(circ[2], 6),
                          "id": f"h_{len(holes) + 1}"})
        else:
            cutouts.append(_wire_polygon(wire))
    holes.sort(key=lambda h: (round(h["x"], 4), round(h["y"], 4)))

    # --- bend records ---
    records, bend_lines = [], []
    for n, grp in enumerate(sorted(
            groups, key=lambda g: min(g["faces"])), start=1):
        bend = bends[grp["faces"][0]]
        theta = grp["angle_rad"]
        if theta <= 0:
            # no planar child: take the developed extent of the strip itself
            theta = max(bend.phi(v.Point)[0] for i in grp["faces"]
                        for v in faces[i].Vertexes)
        s_vals = [bend.phi(v.Point)[1] for i in grp["faces"]
                  for v in faces[i].Vertexes]
        s0, s1 = min(s_vals), max(s_vals)
        ba = theta * bend.neutral_radius

        def line(offset, _b=bend, _s0=s0, _s1=s1):
            pts = []
            for s in (_s0, _s1):
                p3 = _b.axis_point + _b.axis_dir * s + _b.rho1 * _b.face_radius \
                    + _b.d * offset
                q = _b.entry.multVec(p3)
                pts.append([q.x, q.y])
            return pts

        outward = bend.entry.Rotation.multVec(bend.d)
        leg = 0.0
        end_a = line(ba)
        for child in grp["children"]:
            if child not in planes:
                continue
            for v in faces[child].Vertexes:
                q = planes[child].multVec(v.Point)
                leg = max(leg, (q.x - end_a[0][0]) * outward.x
                          + (q.y - end_a[0][1]) * outward.y)
        angle = math.degrees(theta)
        radius = max(bend.inner_radius, 0.0)
        ossb = sm.outside_setback(angle, radius, t)
        kinfo = grp["kinfo"]
        name = f"{name_prefix}{n}"
        rec = {
            "id": n, "name": name, "kind": "bend", "faces": [i + 1 for i in grp["faces"]],
            "angle_deg": round(angle, 6), "inner_radius_mm": round(radius, 6),
            "direction": bend.direction, "span_mm": round(s1 - s0, 6),
            "leg_tangent_mm": round(leg, 6),
            "outer_length_mm": None if ossb is None else round(leg + ossb, 6),
            "k_factor": kinfo["k"], "k_source": kinfo["source"],
            "bend_class": kinfo["bend_class"], "r_over_t": kinfo["r_over_t"],
            "bend_allowance_mm": round(ba, 6),
            "bend_deduction_mm": (None if ossb is None else
                                  round(2.0 * ossb - ba, 6)),
            "outside_setback_mm": None if ossb is None else round(ossb, 6),
            "fidelity": kinfo["fidelity"], "band_pct": kinfo["band_pct"],
            "tangent_start": line(0.0), "tangent_end": end_a,
            "bend_line": line(ba / 2.0),
            "flat_outward": [outward.x, outward.y],
        }
        records.append(rec)
        bend_lines.append({
            "name": name,
            "layer": sm.LAYER_BEND_UP if bend.direction == "up" else sm.LAYER_BEND_DOWN,
            "direction": bend.direction, "angle_deg": rec["angle_deg"],
            "points": rec["bend_line"]})

    # --- gates ---
    flat_vol_k05 = (area_planes + strip_area_k05) * t
    solid_vol = float(shape.Volume)
    vol_err = abs(flat_vol_k05 - solid_vol) / solid_vol * 100.0 if solid_vol else 100.0
    volume_gate = {"flat_volume_k05_mm3": round(flat_vol_k05, 3),
                   "solid_volume_mm3": round(solid_vol, 3),
                   "error_pct": round(vol_err, 4), "tolerance_pct": VOLUME_GATE_PCT,
                   "ok": vol_err <= VOLUME_GATE_PCT}
    if not volume_gate["ok"]:
        warnings.append(
            f"volume gate failed: the flat pattern at K=0.5 holds "
            f"{flat_vol_k05:.0f} mm3 but the solid holds {solid_vol:.0f} mm3 "
            f"({vol_err:.2f}% apart) — part of this solid is not a constant-"
            "thickness bent sheet (a formed feature, a missed flange, or the "
            "wrong thickness)")
    # A cone whose axis is a skin normal and which fits inside the thickness is a
    # countersink: machined after cutting, absent from the blank by design, and
    # already accounted for by the volume gate. Anything else non-developable is a
    # formed feature this method cannot flatten.
    countersinks, untraced = [], []
    normals = [planes[i].Rotation.inverted().multVec(App.Vector(0, 0, 1))
               for i in planes]
    for j, kd in enumerate(trace["kinds"]):
        if kd != "other":
            continue
        surf = faces[j].Surface
        if type(surf).__name__ == "Cone":
            axis = surf.Axis
            bb = faces[j].BoundBox
            depth = abs(bb.XLength * axis.x) + abs(bb.YLength * axis.y) \
                + abs(bb.ZLength * axis.z)
            if depth <= t + 10 * LIN_TOL and any(
                    abs(abs(axis.dot(n)) - 1.0) < TANGENT_TOL for n in normals):
                countersinks.append(j + 1)
                continue
        if faces[j].Area > t * t:
            untraced.append(j + 1)
    if untraced:
        warnings.append(
            f"{len(untraced)} non-planar, non-cylindrical face(s) are not "
            "developable by this method (formed features or conical bends): "
            f"faces {untraced[:8]}")

    comparison = None
    if declared:
        comparison = _compare_declared(declared, t, records)
        warnings.extend(comparison["mismatches"])
        if comparison["mismatches"]:
            exact = False
    if not volume_gate["ok"] or untraced:
        exact = False

    xs = [p[0] for p in outline]
    ys = [p[1] for p in outline]
    area = abs(sm._signed_area([tuple(p) for p in outline]))
    net_area = float(blank.Area)
    return {
        "ok": not warnings,
        "source": "recovered_from_solid",
        "outline": outline, "holes": holes, "cutouts": cutouts,
        "bend_lines": bend_lines, "bends": records, "regions": {},
        "flat_bbox": [min(xs), min(ys), max(xs), max(ys)],
        "flat_size": [max(xs) - min(xs), max(ys) - min(ys)],
        "flat_area_mm2": round(area, 6),
        "blank_area_mm2": round(net_area, 6),
        "blank_volume_mm3": round(net_area * t, 6),
        "thickness": t, "material": material,
        "fidelity": "exact" if exact else "correlation",
        "band_pct": 0.0 if exact else sm.K_BAND_PCT,
        "developed_band_mm": [0.0, 0.0],
        "volume_gate": volume_gate,
        "countersink_faces": countersinks,
        "declared": comparison,
        "warnings": warnings,
    }


def _compare_declared(declared, t, records):
    """Hold the addon's stored numbers against the recovered ones."""
    mismatches = []
    td = declared.get("thickness_mm")
    if td is not None and abs(td - t) > 10 * LIN_TOL:
        mismatches.append(
            f"the addon declares thickness {td:g} mm but the solid measures {t:g} mm")
    radii = declared.get("radii_mm") or []
    seen = sorted({round(r["inner_radius_mm"], 4) for r in records})
    stray = [r for r in seen
             if radii and min(abs(r - d) for d in radii) > 10 * LIN_TOL]
    # A base bend is extruded from a sketch, and a sketch that draws its own corner
    # arcs overrides the feature's `radius` property — so with a base bend in the
    # history an undeclared radius is expected, not a contradiction.
    if stray and not declared.get("base"):
        mismatches.append(
            f"the solid has bend radius {stray} mm that no addon feature declares "
            f"(declared: {radii})")
    return {
        "thickness_mm": td, "k_factor": declared.get("k_factor"),
        "k_factors": declared.get("k_factors"),
        "radii_mm": radii, "recovered_radii_mm": seen,
        "undeclared_radii_mm": stray,
        "wall_bend_count": declared.get("wall_bend_count"),
        "recovered_bend_count": len(records),
        "walls": len(declared.get("walls") or []),
        "mismatches": mismatches,
    }
