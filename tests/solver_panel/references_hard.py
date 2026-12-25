"""Where the hard set's answers come from (H1 to H12). Never mounted for an agent.

    /opt/cad/bin/python3 tests/solver_panel/references.py H5 [H7 ...]

No AnkusDrive. Every case is worked by two methods that share nothing but the numbers in the prompt,
and prints what the tempting wrong method gives. The second method is NGSolve for several cases: it is
not in the panel's images, so ``pip install ngsolve shapely`` first. Times are for one busy core.

Canary: ankusdrive-solver-panel-2f6b8d14-91c7-4a53-b1e0-6d7c3a90f58e
"""
import itertools
import math
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np

import designs
import fixtures
from references import FIX, frd

SI_MU0 = 4e-7 * math.pi


def say(case, text):
    print(f"  {case} {text}", flush=True)


def run_ccx(lines, timeout=1800, exe="ccx", partial=False):
    """Run a CalculiX deck: (steps of the .frd, the .dat's text). `partial` keeps what a run that stopped early wrote."""
    with tempfile.TemporaryDirectory() as d:
        Path(d, "a.inp").write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run([exe, "a"], cwd=d, capture_output=True, text=True, timeout=timeout)
        steps, dat = designs.frd_steps(Path(d, "a.frd")), Path(d, "a.dat")
        if not steps or "*ERROR" in r.stdout and not partial:
            raise RuntimeError("ccx: " + r.stdout[-800:])
        return steps, dat.read_text(encoding="ascii") if dat.exists() else ""


# --- H1: a bolted angle that pries ----------------------------------------------------

H1 = dict(e=210000.0, nu=0.3, preload=18000.0, load=20000.0, z=-15.0)


def pried_joint():
    """Half the joint. NGSolve: penalty contact on the seat, Newton. CalculiX: surface-to-surface contact."""
    p, j = H1, fixtures.ANGLE
    arm, back = j["xb"] - j["t"] / 2, j["a"] - j["xb"]
    say("H1", f"no prying, the larger of preload and load share: {max(p['preload'], p['load'] / 2):.0f} N; preload plus share {p['preload'] + p['load'] / 2:.0f} N; "
              f"lever about the toe {p['load'] / 2 * (arm + back) / back:.0f} N")
    for h, hb in ((8, 3), (5, 2)):
        say("H1", "NGSolve %.0f/%.0f mm: bolt %.0f N, peak at z=-15 %.1f MPa, heel lifts %.4f mm (balance %.1e)" % (h, hb, *_joint_ngsolve(h, hb)))
    say("H1", "CalculiX: bolt %.0f N, peak at z=-15 %.1f MPa, heel lifts %.4f mm" % _joint_ccx(8, 2.8))


def _joint_ngsolve(h, hb, pen=1e6):
    import ngsolve as ng
    from netgen.occ import Box, Glue, OCCGeometry, Pnt
    p, j = H1, fixtures.ANGLE
    ng.SetNumThreads(1)
    half = Box(Pnt(-1, 0, -40), Pnt(80, 60, 100))
    sh = Glue([s * half for s in OCCGeometry(str(FIX / "angle_joint.step")).shape.solids if s.center.y > -1])
    for s in sh.solids:
        s.maxh = hb if s.bounding_box[0][2] < -5 else h
    for f in sh.faces:
        lo, hi = f.bounding_box
        f.name = ("sym" if hi[1] < 1e-4 else "end" if hi[2] < j["zb"] + .1 else "seat" if abs(lo[2]) + abs(hi[2]) < 1e-3 and hi[0] > 70
                  else "top" if lo[2] > j["h"] - .1 else "other")
    m = ng.Mesh(OCCGeometry(sh).GenerateMesh(maxh=h, grading=.4)).Curve(2)
    v = ng.H1(m, order=2, dirichlet="end") * ng.H1(m, order=2, dirichlet="end|sym") * ng.H1(m, order=2, dirichlet="end")
    a, b = v.TnT()
    mu, lam = p["e"] / 2 / (1 + p["nu"]), p["e"] * p["nu"] / (1 + p["nu"]) / (1 - 2 * p["nu"])

    def strain(q):
        g = ng.CF(tuple(ng.grad(x) for x in q), dims=(3, 3))
        return .5 * (g + g.trans)

    def stress(e):
        return 2 * mu * e + lam * ng.Trace(e) * ng.Id(3)
    u = ng.GridFunction(v)
    elastic = ng.BilinearForm(v, symmetric=True)
    elastic += ng.InnerProduct(stress(strain(a)), strain(b)) * ng.dx
    elastic.Assemble()
    pull = ng.GridFunction(v)
    pull.components[2].Set(ng.CF(1), definedon=m.Boundaries("end"))

    def solve(down, load):
        for c in range(3):
            u.components[c].Set(ng.CF(-down if c == 2 else 0), definedon=m.Boundaries("end"))
        f = ng.LinearForm(max(load, 1e-9) / 2 / (j["t"] * j["b"] / 2) * b[2] * ng.ds("top")).Assemble()
        for it in range(50):
            on = ng.IfPos(-u.components[2], 1., 0.) if it else ng.CF(1.)
            k = ng.BilinearForm(v, symmetric=True)
            k += ng.InnerProduct(stress(strain(a)), strain(b)) * ng.dx
            k += pen * on * a[2] * b[2] * ng.ds("seat", intrules={ng.TRIG: ng.IntegrationRule(ng.TRIG, 6)})
            k.Assemble()
            r, d = u.vec.CreateVector(), u.vec.CreateVector()
            r.data = f.vec - k.mat * u.vec
            d.data = k.mat.Inverse(v.FreeDofs(), inverse="sparsecholesky") * r
            u.vec.data += d
            if ng.Norm(d) < 1e-7 * ng.Norm(u.vec):
                break
        r.data = elastic.mat * u.vec
        return -ng.InnerProduct(r, pull.vec)
    t1, t2 = solve(.02, 0), solve(.04, 0)
    down = .02 + (p["preload"] - t1) * .02 / (t2 - t1)
    solve(down, 0)
    bolt = solve(down, p["load"])
    s = stress(strain(tuple(u.components)))[2, 2]
    peak = max(s(m(j["xb"] + 4.98 * math.cos(q), j["yb"] + 4.98 * math.sin(q), p["z"] + .01)) for q in np.radians(np.arange(0, 360, 5)))
    seat = ng.Integrate(pen * ng.IfPos(-u.components[2], -u.components[2], 0) * ng.ds("seat"), m)
    return bolt, peak, u.components[2](m(1e-6, 1e-6, 1e-6)), bolt - seat - p["load"] / 2


def _joint_ccx(h, hb):
    import gmsh
    p, j = H1, fixtures.ANGLE
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    occ = gmsh.model.occ
    occ.intersect(occ.importShapes(str(FIX / "angle_joint.step")), [(3, occ.addBox(-1, 0, -40, 90, 60, 150))])
    occ.synchronize()
    vols = gmsh.model.getEntities(3)
    occ.fragment(vols[:1], vols[1:])
    occ.synchronize()
    for k, v in (("Mesh.MeshSizeMax", h), ("Mesh.ElementOrder", 2), ("Mesh.HighOrderOptimize", 1), ("Mesh.MeshSizeFromCurvature", 20)):
        gmsh.option.setNumber(k, v)
    near = [(0, v) for _, v in gmsh.model.getEntities(0) if math.dist(gmsh.model.getValue(0, v, [])[:2], (j["xb"], j["yb"])) < 8.5]
    gmsh.model.mesh.setSize(near, hb)
    gmsh.model.mesh.generate(3)
    tag, xyz, _ = gmsh.model.mesh.getNodes()
    x = xyz.reshape(-1, 3)
    pos = np.full(int(tag.max()) + 1, -1)
    pos[tag.astype(int)] = np.arange(len(tag))
    t = pos[gmsh.model.mesh.getElementsByType(11)[1].astype(int)].reshape(-1, 10)
    gmsh.finalize()
    n, m = len(x), len(t)
    plate = [(-5, -2, -2), (80, -2, -2), (80, 55, -2), (-5, 55, -2), (-5, -2, 0), (80, -2, 0), (80, 55, 0), (-5, 55, 0)]
    out = ["*NODE,NSET=ALL"] + [f"{i + 1},{a:.9g},{b:.9g},{c:.9g}" for i, (a, b, c) in enumerate([*x, *plate])] + ["*ELEMENT,TYPE=C3D10,ELSET=E"]
    for i, el in enumerate(t[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]] + 1):
        out += [f"{i + 1}," + ",".join(map(str, el[:7])) + ",", ",".join(map(str, el[7:]))]
    out += ["*ELEMENT,TYPE=C3D8,ELSET=PL", f"{m + 1}," + ",".join(str(n + 1 + i) for i in range(8)), "*NSET,NSET=PLN", ",".join(str(n + 1 + i) for i in range(8))]
    for name, on in (("SYM", abs(x[:, 1]) < 1e-5), ("END", x[:, 2] < j["zb"] + 1e-5), ("HEEL", np.linalg.norm(x, axis=1) < 1e-4)):
        out += [f"*NSET,NSET={name}"] + [str(i + 1) for i in np.flatnonzero(on)]
    sides = [(0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3)]
    seat = (abs(x[:, 2]) < 1e-5) & (np.hypot(x[:, 0] - j["xb"], x[:, 1] - j["yb"]) > 5.3)
    top = x[:, 2] > j["h"] - 1e-5
    out += ["*SURFACE,NAME=SL"] + [f"{i + 1},S{k + 1}" for k, f in enumerate(sides) for i in np.flatnonzero(seat[t[:, f]].all(1))]
    out += ["*SURFACE,NAME=MA", f"{m + 1},S2", "*MATERIAL,NAME=M", "*ELASTIC", f"{p['e']},{p['nu']}",
            "*SOLID SECTION,ELSET=E,MATERIAL=M", "*SOLID SECTION,ELSET=PL,MATERIAL=M", "*SURFACE INTERACTION,NAME=I",
            "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR", "2e5", "*CONTACT PAIR,INTERACTION=I,TYPE=SURFACE TO SURFACE", "SL,MA",
            "*BOUNDARY", "PLN,1,3", "SYM,2,2", "END,1,2"]
    push = [f"{i + 1},P{k + 1},{-p['load'] / (j['t'] * j['b'])}" for k, f in enumerate(sides) for i in np.flatnonzero(top[t[:, f]].all(1))]

    def bolt(dat):
        rows = dat.splitlines()
        return [-float(rows[i + 2].split()[2]) for i, r in enumerate(rows) if "total force" in r]
    down = .0544
    head = ["*STEP", "*STATIC", "1.,1.", "*BOUNDARY"]
    ask = ["*NODE PRINT,NSET=END,TOTALS=ONLY", "RF"]
    _, dat = run_ccx([*out, *head, f"END,3,3,{-down}", *ask, "*NODE FILE", "U", "*END STEP"])
    down *= p["preload"] / bolt(dat)[-1]                            # the seat closes at once, so this is a straight line
    steps, dat = run_ccx([*out, *head, f"END,3,3,{-down}", *ask, "*NODE FILE", "U", "*END STEP",
                          "*STEP", "*STATIC", ".5,1.", "*DLOAD", *push, *ask, "*NODE FILE", "U", "*EL FILE", "S", "*END STEP"])
    rim = np.flatnonzero((np.abs(np.hypot(x[:, 0] - j["xb"], x[:, 1] - j["yb"]) - 5) < .01) & (np.abs(x[:, 2] - p["z"]) < 1.6))
    s = steps[-1]["STRESS"]
    side = [i for i in rim if x[i, 0] < j["xb"] - 4.6]              # the tension side; the stress is linear in z here
    fit = np.polyfit(x[side, 2] - p["z"], [s[i + 1][2] for i in side], 1)[1]
    heel = int(np.argmin(np.linalg.norm(x, axis=1)))
    return bolt(dat)[-1], fit, steps[-1]["DISP"][heel + 1][2]


# --- H2: balance ----------------------------------------------------------------------

H2 = dict(drill=8.0, max_depth=10.0, apart=3.0, to_tapped=2.0)


def drill_cut(k, deg, depth, drill=H2["drill"], point=0.0):
    """A radial hole in rim k, as a solid to take away: flat-bottomed, or with a drill's point that much longer."""
    import cadquery as cq
    r, a = fixtures.RIMS, math.radians(deg)
    x = (r["R"] - depth) * np.array([math.cos(a), math.sin(a), 0])
    hole = cq.Workplane(cq.Plane(origin=(x[0], x[1], r["z"][k]), normal=(math.cos(a), math.sin(a), 0))).circle(drill / 2).extrude(depth + 5)
    if point:
        tip = [q - point * c for q, c in zip(x, (math.cos(a), math.sin(a)))]
        hole = hole.union(cq.Workplane(obj=cq.Solid.makeCone(0, drill / 2, point, cq.Vector(*tip, r["z"][k]), cq.Vector(math.cos(a), math.sin(a), 0))))
    return hole


def balancing_holes(one_plane=False):
    """[(rim, angle, depth)]: the fewest holes that cancel each rim's unbalance and miss the tapped holes."""
    from scipy.optimize import least_squares

    import cadquery as cq
    r = fixtures.RIMS
    body = cq.importers.importStep(str(FIX / "rotor.step")).solids().val()
    u = np.array(designs.unbalance(body, r["z"], r["rho"]))
    if one_plane:
        u = np.array([u.sum(0), [0, 0]])                            # static balance only
    g = (H2["drill"] / 2 + r["d_tap"] / 2 + H2["to_tapped"]) / r["r_tap"]
    out = []
    for k in range(2):
        heavy = math.degrees(math.atan2(u[k][1], u[k][0]))
        free = [a for a in np.arange(0, 360, .5) if all(abs((a - t + 180) % 360 - 180) > math.degrees(math.asin(g)) + .3 for t in r["taps"][k])]
        # a hole's pull, from its solid: volume times the radius of its centre
        depths = np.linspace(1, H2["max_depth"], 7)
        ring = cq.Workplane("XY", origin=(0, 0, r["z"][k] - r["t"] / 2)).circle(r["R"]).extrude(r["t"]).val()
        pulls = []
        for d in depths:
            c = ring.intersect(drill_cut(k, 0, d).val())
            pulls.append(c.Volume() * cq.Shape.centerOfMass(c).x * r["rho"] * 1e-6)
        pull = np.poly1d(np.polyfit(depths, pulls, 4))
        step = math.degrees(2 * math.asin((H2["drill"] + H2["apart"] + .3) / 2 / (r["R"] - H2["max_depth"])))
        size, best = float(np.hypot(*u[k])), None
        for n in range(0 if size < 1 else 1, 6):
            for trial in itertools.combinations(sorted(free, key=lambda a: abs((a - heavy + 180) % 360 - 180))[:200:4], n):
                if any(abs((a - b + 180) % 360 - 180) < step for a, b in itertools.combinations(trial, 2)):
                    continue
                c, s = np.cos(np.radians(trial)), np.sin(np.radians(trial))
                fit = least_squares(lambda d: [pull(d) @ c - u[k][0], pull(d) @ s - u[k][1]], np.full(n, 7.), bounds=(1, H2["max_depth"])) if n else None
                miss = math.sqrt(2 * fit.cost) if n else size
                if best is None or miss < best[0]:
                    best = (miss, [(k, a, float(d)) for a, d in zip(trial, fit.x if n else [])])
                if miss < .05:
                    break
            if best and best[0] < .5:
                break
        out += best[1]
    return out


def balanced(holes):
    import cadquery as cq
    s = cq.importers.importStep(str(FIX / "rotor.step"))
    for h in holes:
        s = s.cut(drill_cut(*h))
    return s


def balancing():
    """OCC's mass properties, and the same sums over a triangulated surface."""
    import cadquery as cq
    r = fixtures.RIMS
    body = cq.importers.importStep(str(FIX / "rotor.step")).solids().val()

    def by_triangles(s):
        v, t = s.tessellate(.002, .02)
        q = np.array([p.toTuple() for p in v])[np.array(t)]
        det = np.einsum("ij,ij->i", q[:, 0], np.cross(q[:, 1], q[:, 2]))
        tot = q.sum(1)
        first = (det[:, None] * tot[:, :2]).sum(0) / 24
        second = [(det * (np.einsum("ij,ij->i", q[:, :, a], q[:, :, 2]) + tot[:, a] * tot[:, 2])).sum() / 120 for a in (0, 1)]
        u2 = (np.array(second) - r["z"][0] * first) / (r["z"][1] - r["z"][0])
        return (first - u2) * r["rho"] * 1e-6, u2 * r["rho"] * 1e-6
    for how, u in (("OCC", designs.unbalance(body, r["z"], r["rho"])), ("triangles", by_triangles(body))):
        say("H2", f"{how}: " + "; ".join(f"plane {k + 1} {np.hypot(*x):.2f} g mm at {math.degrees(math.atan2(x[1], x[0])):.2f} deg" for k, x in enumerate(u)))
    for name, one in (("both planes", False), ("static balance only", True)):
        holes = balancing_holes(one)
        u = designs.unbalance(balanced(holes).solids().val(), r["z"], r["rho"])
        say("H2", f"{name}: {[(k + 1, round(a, 1), round(d, 2)) for k, a, d in holes]} leaves {np.hypot(*u[0]):.2f} and {np.hypot(*u[1]):.2f} g mm")


# --- H3: freezing ---------------------------------------------------------------------

H3 = dict(h=900.0, k=30.0, rho=7200.0, cp=700.0, latent=270e3, liquidus=1500.0, solidus=1450.0, pour=1550.0, mould=50.0)


def _half_tets(size):
    import gmsh
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    occ = gmsh.model.occ
    occ.intersect(occ.importShapes(str(FIX / "casting.step")), [(3, occ.addBox(-500, 0, -500, 1000, 500, 1000))])
    occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.option.setNumber("Mesh.MeshSizeMin", size * .7)
    gmsh.model.mesh.generate(3)
    tag, xyz, _ = gmsh.model.mesh.getNodes()
    pos = np.full(int(tag.max()) + 1, -1)
    pos[tag.astype(int)] = np.arange(len(tag))
    t, tri = (pos[gmsh.model.mesh.getElementsByType(k)[1].astype(int)].reshape(-1, n) for k, n in ((4, 4), (2, 3)))
    gmsh.finalize()
    return xyz.reshape(-1, 3), t, tri


class Pool:
    """Reads the still-liquid regions off a temperature field on tetrahedra."""

    def __init__(self, p, t):
        self.p, self.t, self.sol = p, t, H3["solidus"]
        self.vol = np.abs(np.linalg.det(p[t[:, 1:]] - p[t[:, :1]])) / 6
        self.edges = np.unique(np.sort(np.concatenate([t[:, list(c)] for c in itertools.combinations(range(4), 2)]), 1), axis=0)
        self.at = [int(np.argmin(np.linalg.norm(p - q, axis=1))) for q in ([0, 0, 30], [170, 0, 100])]
        self.share = np.random.default_rng(0).dirichlet(np.ones(4), 64).T
        self.boss = p[:, 0] < 85

    def neck(self, temp):
        """Hottest point of the coldest slice between boss and feeder: the last moments of the link."""
        x = self.p[:, 0]
        return min(temp[(x > a) & (x < a + 8)].max() for a in range(38, 128, 4))

    def joined(self, temp):
        import scipy.sparse as sp
        from scipy.sparse.csgraph import connected_components
        e = self.edges[np.minimum(temp[self.edges[:, 0]], temp[self.edges[:, 1]]) > self.sol]
        g = sp.csr_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(len(temp),) * 2)
        c = connected_components(g, directed=False)[1]
        return c[self.at[0]] == c[self.at[1]]

    def volume(self, temp):
        """mm^3 above the solidus on the boss side, both halves."""
        m = self.p[self.t][:, :, 0].mean(1) < 85
        return 2 * (self.vol[m] * ((temp[self.t[m]] @ self.share) > self.sol).mean(1)).sum()


def _freeze_explicit(size):
    """Linear tets, lumped, enthalpy marched with a stable step."""
    import scipy.sparse as sp
    c = H3
    p, t, tri = _half_tets(size)
    x = p * 1e-3
    inv = np.linalg.inv(x[t[:, 1:]] - x[t[:, :1]]).transpose(0, 2, 1)
    g = np.concatenate([-inv.sum(1, keepdims=True), inv], 1)
    pool, n = Pool(p, t), len(p)
    vol = pool.vol * 1e-9
    k = sp.csr_matrix((((c["k"] * vol)[:, None, None] * np.einsum("eia,eja->eij", g, g)).ravel(),
                       (np.repeat(t, 4, 1).ravel(), np.tile(t, (1, 4)).ravel())), shape=(n, n))
    mass = c["rho"] * np.bincount(t.ravel(), np.repeat(vol / 4, 4), n)
    q = x[tri[~(np.abs(p[tri][:, :, 1]) < 1e-6).all(1)]]
    out = tri[~(np.abs(p[tri][:, :, 1]) < 1e-6).all(1)]
    film = c["h"] * np.bincount(out.ravel(), np.repeat(np.linalg.norm(np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]), axis=1) / 6, 3), n)
    dt = 1.6 * (mass * c["cp"] / (np.asarray(abs(k).sum(1)).ravel() + film)).min()
    ce = c["cp"] + c["latent"] / (c["liquidus"] - c["solidus"])
    h1, h2 = c["cp"] * c["solidus"], c["cp"] * c["solidus"] + ce * (c["liquidus"] - c["solidus"])
    h, temp, now, step, cut = np.full(n, h2 + c["cp"] * (c["pour"] - c["liquidus"])), np.full(n, c["pour"]), 0., 0, None
    while cut is None or temp[pool.boss].max() > c["solidus"]:
        h -= dt * (k @ temp + film * (temp - c["mould"])) / mass
        temp = np.where(h < h1, h / c["cp"], np.where(h < h2, c["solidus"] + (h - h1) / ce, c["liquidus"] + (h - h2) / c["cp"]))
        now, step = now + dt, step + 1
        if cut is None and step % max(1, int(.05 / dt)) == 0 and pool.neck(temp) < c["solidus"] + 4 and not pool.joined(temp):
            cut = (now, pool.volume(temp))
    return n, *cut, now


def _freeze_ngsolve(size, dt):
    """Quadratic tets, backward Euler, Newton on the enthalpy; read at the vertices."""
    import ngsolve as ng
    from netgen.occ import Box, OCCGeometry, Pnt
    c = H3
    ng.SetNumThreads(1)
    s = OCCGeometry(str(FIX / "casting.step")).shape * Box(Pnt(-500, 0, -500), Pnt(500, 500, 500))
    for f in s.faces:
        f.name = "sym" if f.bounding_box[1][1] < 1e-4 else "out"
    m = ng.Mesh(OCCGeometry(s).GenerateMesh(maxh=size)).Curve(2)
    v = ng.H1(m, order=2)
    a, b = v.TnT()
    u, old = ng.GridFunction(v), ng.GridFunction(v)
    u.Set(c["pour"])
    ce = c["latent"] / (c["liquidus"] - c["solidus"])

    def heat(q):
        return c["cp"] * q + ng.IfPos(q - c["solidus"], ng.IfPos(q - c["liquidus"], c["latent"], ce * (q - c["solidus"])), 0)

    def slope(q):
        return c["cp"] + ng.IfPos(q - c["solidus"], ng.IfPos(q - c["liquidus"], 0, ce), 0)
    p = np.array([q.point for q in m.vertices])
    pool = Pool(p, np.array([[q.nr for q in e.vertices] for e in m.Elements(ng.VOL)]))
    now, cut, last = 0., None, 1e9
    r, d = u.vec.CreateVector(), u.vec.CreateVector()
    while True:
        old.vec.data = u.vec
        for _ in range(30):
            res = ng.LinearForm(v)                                  # mm: k/1e3, h/1e6, rho/1e9
            res += (c["rho"] * 1e-9 / dt * (heat(u) - heat(old)) * b + c["k"] * 1e-3 * ng.grad(u) * ng.grad(b)) * ng.dx(bonus_intorder=2)
            res += c["h"] * 1e-6 * (u - c["mould"]) * b * ng.ds("out")
            res.Assemble()
            k = ng.BilinearForm(v, symmetric=True)
            k += (c["rho"] * 1e-9 / dt * slope(u) * a * b + c["k"] * 1e-3 * ng.grad(a) * ng.grad(b)) * ng.dx(bonus_intorder=2)
            k += c["h"] * 1e-6 * a * b * ng.ds("out")
            k.Assemble()
            d.data = k.mat.Inverse(v.FreeDofs(), inverse="sparsecholesky") * res.vec
            u.vec.data -= d
            if ng.Norm(d) < 1e-6 * ng.Norm(u.vec):
                break
        now += dt
        temp = np.array(u.vec[:len(p)])
        if cut is None and pool.neck(temp) < c["solidus"] + 15 and not pool.joined(temp):
            # the link and the pool both shrink steadily: step back to when the coldest slice froze
            f = (last - c["solidus"]) / max(last - pool.neck(temp), 1e-9)
            f = min(max(f, 0), 1)
            cut = (now - dt + f * dt, pool.volume(np.array(old.vec[:len(p)]) * (1 - f) + temp * f))
        last = pool.neck(temp)
        if cut and temp[pool.boss].max() < c["solidus"]:
            return v.ndof, *cut, now


def freezing():
    """Lumped linear tets marched explicitly, and quadratic tets with implicit steps. Both give the two times;
    the implicit volume is still rising at 5 mm (52700, 55200 mm^3), so the volume rests on the explicit meshes."""
    c = H3
    for size in (3.5, 2.5, 1.8):
        say("H3", "explicit %.1f mm: %d nodes, link freezes at %.2f s, %.0f mm^3 trapped, boss solid at %.1f s" % (size, *_freeze_explicit(size)))
    for size, dt in ((7, .5), (5, .5)):
        say("H3", f"implicit {size} mm, {dt} s: " + "%d unknowns, link freezes at %.2f s, %.0f mm^3 trapped, boss solid at %.1f s" % _freeze_ngsolve(size, dt))
    # section modulus: each section as a body that loses heat through its surface with no gradient inside
    q = c["rho"] * (c["latent"] + c["cp"] * (c["pour"] - c["solidus"])) / (c["h"] * (1500 - c["mould"]))
    link = (60 * 22 + 18 * 22) / (2 * 60 + 2 * 22 + 2 * 22)
    say("H3", f"by modulus, bar with rib {q * link / 1e3:.1f} s, boss {q * (math.pi * 36 ** 2 * 62 / (2 * math.pi * 36 ** 2 + 72 * math.pi * 62)) / 1e3:.1f} s")


# --- H4: flow split in a header -------------------------------------------------------

H4 = dict(rho=1000.0, mu=0.005, q=12e-6)


def _split_ngsolve(size, rho_steps=(0, .25, .5, .75, 1, 1, 1, 1, 1, 1)):
    """Taylor-Hood tets on half the header; Newton, bringing the density up from creeping flow."""
    import ngsolve as ng
    from netgen.occ import Box, OCCGeometry, Pnt
    c, um = H4, H4["q"] / (math.pi * 36e-6)
    ng.SetNumThreads(1)
    s = (OCCGeometry(str(FIX / "manifold.step")).shape * Box(Pnt(-1, 0, -100), Pnt(200, 50, 50))).Scale(Pnt(0, 0, 0), 1e-3)
    for f in s.faces:
        lo, hi = f.bounding_box
        f.name = "sym" if hi.y < 1e-5 else "in" if hi.x < 1e-5 else "wall"
        for i, (_, length) in enumerate(fixtures.BRANCH):
            if abs(hi.z + (6 + length) * 1e-3) < 1e-5:
                f.name = f"out{i}"
    for e in s.edges:                                               # where each branch leaves the header
        lo, hi = e.bounding_box
        if lo.z > -6.1e-3 and hi.z < -1e-3 and hi.x - lo.x < 7e-3 and lo.x > .02:
            e.maxh = .4 * size * 1e-3
    m = ng.Mesh(OCCGeometry(s).GenerateMesh(maxh=size * 1e-3, grading=.3)).Curve(2)
    w = ng.VectorH1(m, order=2, dirichlet="in|wall", dirichlety="sym") * ng.H1(m, order=1)
    (u, p), (v, q) = w.TnT()
    sol, given = ng.GridFunction(w), ng.GridFunction(w)
    vel, pr = sol.components
    given.components[0].Set(ng.CF((2 * um * (1 - (ng.y ** 2 + ng.z ** 2) / 36e-6), 0, 0)), definedon=m.Boundaries("in"))
    n, was = ng.specialcf.normal(3), sol.vec.CreateVector()
    for part in rho_steps:
        for _ in range(2 if 0 < part < 1 else 1):
            rho = part * c["rho"]
            a, f = ng.BilinearForm(w), ng.LinearForm(w)
            a += (c["mu"] * ng.InnerProduct(ng.Grad(u), ng.Grad(v)) - p * ng.div(v) - q * ng.div(u) - 1e-12 * p * q) * ng.dx
            f += 1e-300 * v[0] * ng.dx
            if part:
                a += rho * (ng.Grad(u) * vel + ng.Grad(vel) * u) * v * ng.dx
                f += rho * (ng.Grad(vel) * vel) * v * ng.dx
            a.Assemble()
            f.Assemble()
            was.data = sol.vec
            f.vec.data -= a.mat * given.vec
            sol.vec.data = given.vec + a.mat.Inverse(w.FreeDofs(), inverse="umfpack") * f.vec
            was.data -= sol.vec
        if part in (0, 1):
            split = [2 * ng.Integrate(vel * n * ng.ds(f"out{i}"), m) / c["q"] for i in range(3)]
            drop = ng.Integrate(pr * ng.ds("in"), m) / ng.Integrate(ng.CF(1) * ng.ds("in"), m)
            if not part:
                creeping = (split, drop)
            elif ng.Norm(was) < 1e-6 * ng.Norm(sol.vec):
                return w.ndof, split, drop, creeping
    raise RuntimeError("the flow did not converge")


def _split_openfoam(size):
    """simpleFoam on a hex mesh with wall layers, by cartesianMesh from the STEP file's own triangles."""
    import re

    import cadquery as cq
    c, um = H4, H4["q"] / (math.pi * 36e-6)
    s = cq.importers.importStep(str(FIX / "manifold.step")).intersect(cq.Workplane("XY").box(400, 50, 400, centered=(True, False, True)))
    patches = {}
    for f in s.val().Faces():
        b = f.BoundingBox()
        name = "sym" if b.ymax < 1e-4 else "in" if b.xmax < 1e-4 else "wall"
        for i, (_, length) in enumerate(fixtures.BRANCH):
            if abs(b.zmax + 6 + length) < 1e-4:
                name = f"out{i}"
        v, t = f.tessellate(.004, .05)
        patches.setdefault(name, []).append(np.array([p.toTuple() for p in v])[np.array(t)] * 1e-3)

    def dic(name, body, cls="dictionary"):
        return "FoamFile{version 2.0;format ascii;class %s;object %s;}\n%s\n" % (cls, name, body)
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for k in ("0", "constant", "system"):
            (d / k).mkdir()
        with open(d / "g.stl", "w", encoding="ascii") as o:
            for name, tris in patches.items():
                o.write(f"solid {name}\n")
                for t in np.concatenate(tris):
                    o.write("facet normal 0 0 0\nouter loop\n" + "".join("vertex %.9g %.9g %.9g\n" % tuple(p) for p in t) + "endloop\nendfacet\n")
                o.write(f"endsolid {name}\n")
        outs = "".join("%s{type surfaceFieldValue;libs (fieldFunctionObjects);writeControl timeStep;writeInterval 10;writeFields false;log true;"
                       "operation %s;regionType patch;name %s;fields (%s);}\n" % q
                       for q in [("Fin", "areaAverage", "in", "p")] + [(f"F{i}", "sum", f"out{i}", "phi") for i in range(3)])
        for path, text in {
            "0/U": dic("U", 'dimensions [0 1 -1 0 0 0 0];internalField uniform (0 0 0);boundaryField{sym{type symmetryPlane;}wall{type noSlip;}'
                       '"out.*"{type zeroGradient;}in{type exprFixedValue;value uniform (0 0 0);'
                       'valueExpr "vector(%.9g*(1-(sqr(pos().y())+sqr(pos().z()))/36e-6),0,0)";}}' % (2 * um), "volVectorField"),
            "0/p": dic("p", 'dimensions [0 2 -2 0 0 0 0];internalField uniform 0;boundaryField{sym{type symmetryPlane;}'
                       'wall{type zeroGradient;}in{type zeroGradient;}"out.*"{type fixedValue;value uniform 0;}}', "volScalarField"),
            "constant/transportProperties": dic("transportProperties", f"transportModel Newtonian;nu {c['mu'] / c['rho']};"),
            "constant/turbulenceProperties": dic("turbulenceProperties", "simulationType laminar;"),
            "system/meshDict": dic("meshDict", 'surfaceFile "g.stl";maxCellSize %g;boundaryLayers{patchBoundaryLayers{wall{nLayers 3;thicknessRatio 1.2;}}}'
                                   "renameBoundary{newPatchNames{wall{newName wall;type wall;}sym{newName sym;type symmetryPlane;}}}" % (size * 1e-3)),
            "system/controlDict": dic("controlDict", "application simpleFoam;startFrom startTime;startTime 0;stopAt endTime;endTime 1500;deltaT 1;"
                                      "writeControl timeStep;writeInterval 1500;functions{%s}" % outs),
            "system/fvSchemes": dic("fvSchemes", "ddtSchemes{default steadyState;}gradSchemes{default Gauss linear;}divSchemes{default none;"
                                    "div(phi,U) bounded Gauss linearUpwind default;div((nuEff*dev2(T(grad(U))))) Gauss linear;}"
                                    "laplacianSchemes{default Gauss linear corrected;}interpolationSchemes{default linear;}snGradSchemes{default corrected;}"),
            "system/fvSolution": dic("fvSolution", "solvers{p{solver GAMG;smoother GaussSeidel;tolerance 1e-8;relTol 0.05;}U{solver smoothSolver;"
                                     "smoother symGaussSeidel;tolerance 1e-9;relTol 0.1;}}SIMPLE{nNonOrthogonalCorrectors 1;consistent yes;"
                                     "residualControl{p 1e-5;U 1e-6;}}relaxationFactors{equations{U 0.8;}}"),
        }.items():
            (d / path).write_text(text, encoding="ascii")
        r = subprocess.run(["bash", "-c", ". /usr/lib/openfoam/openfoam2512/etc/bashrc; cartesianMesh > mesh.log 2>&1; checkMesh | grep -E '^ +cells:'; simpleFoam"],
                           cwd=d, capture_output=True, text=True, timeout=3000)
    got = [[float(q) for q in re.findall(name + r"\) of \w+ = (\S+)", r.stdout)][-1] for name in ("in", "out0", "out1", "out2")]
    total = sum(got[1:])
    return int(re.findall(r"cells: +(\d+)", r.stdout)[0]), [g / total for g in got[1:]], got[0] * c["rho"]


def header():
    c = H4
    r = [8 * c["mu"] * (length + 6) * 1e-3 / (math.pi * 81e-12) for _, length in fixtures.BRANCH]
    share = [1 / x / sum(1 / y for y in r) for x in r]
    say("H4", f"pipe friction alone splits it {np.round(share, 3)}, {c['q'] / sum(1 / x for x in r):.1f} Pa before the header's own")
    for size in (2, 1.4, 1):
        n, split, drop, slow = _split_ngsolve(size)
        say("H4", f"NGSolve {size} mm, {n} unknowns: {np.round(split, 4)}, {drop:.2f} Pa; creeping flow {np.round(slow[0], 4)}, {slow[1]:.2f} Pa")
    for size in (.8, .55, .4):
        n, split, drop = _split_openfoam(size)
        say("H4", f"OpenFOAM {size} mm, {n} cells: {np.round(split, 4)}, {drop:.2f} Pa")


# --- H5: electromagnet ----------------------------------------------------------------

def _pot_ngsolve(r1, r2, tb, ta, ni, size=1.0):
    """The same magnet on cubic triangles, with the B-H table in NGSolve's own spline; force by Maxwell's stress in the gap."""
    import ngsolve as ng
    from netgen.occ import Glue, MoveTo, OCCGeometry
    c = designs.POT
    ng.SetNumThreads(1)
    top = c["H"] + c["gap"] + ta

    def rect(r0, r1_, z0, z1, name, h):
        f = MoveTo(r0, z0).Rectangle(r1_ - r0, z1 - z0).Face()
        f.faces.name, f.faces.maxh = name, h
        return f
    pot = rect(0, c["R"], 0, c["H"], "steel", size) - MoveTo(r1, tb).Rectangle(r2 - r1, c["H"]).Face()
    pot.faces.name = "steel"
    arm = rect(0, c["R"], c["H"] + c["gap"], top, "steel", size)
    coil = rect(r1 + c["bobbin"], r2 - c["bobbin"], tb + c["bobbin"], c["H"] - c["bobbin"], "coil", 2)
    gap = rect(0, c["R"] + 20, c["H"], c["H"] + c["gap"], "gap", c["gap"] / 2)
    air = MoveTo(0, -150).Rectangle(180, 330).Face() - pot - arm - coil - gap
    air.faces.name = "air"
    g = Glue([pot, arm, coil, gap, air])
    for e in g.edges:
        lo, hi = e.bounding_box
        if hi.x < 1e-6 or lo.x > 179.9 or hi.y < -149.9 or lo.y > 179.9:
            e.name = "zero"
    m = ng.Mesh(OCCGeometry(g, dim=2).GenerateMesh(maxh=15, grading=.25))
    v = ng.H1(m, order=3, dirichlet="zero")                         # a = r A, in mm: B = grad(a)/r
    u, w = v.TnT()
    a = ng.GridFunction(v)
    hh, bb = designs.BH.T
    r = ng.x

    def nu(b):                                                      # H/B, piecewise linear H(B)
        e = hh[-1] + (b - bb[-1]) / SI_MU0
        for k in reversed(range(len(bb) - 1)):
            e = ng.IfPos(bb[k + 1] - b, hh[k] + (hh[k + 1] - hh[k]) / (bb[k + 1] - bb[k]) * (b - bb[k]), e)
        return e / b
    jc = ni / ((r2 - r1 - 2 * c["bobbin"]) * (c["H"] - tb - 2 * c["bobbin"]))
    f = ng.LinearForm(jc * w * ng.dx("coil")).Assemble()
    relax, was = 1., None
    for it in range(400):
        b = ng.sqrt(ng.grad(a) * ng.grad(a) / r ** 2 + 1e-12)
        mat = m.MaterialCF({"steel": nu(b) if it else 1 / (SI_MU0 * 1000)}, default=1 / SI_MU0)
        k = ng.BilinearForm(v, symmetric=True)
        k += mat * 1e-3 / r * ng.grad(u) * ng.grad(w) * ng.dx(bonus_intorder=3)
        k.Assemble()
        new = a.vec.CreateVector()
        new.data = k.mat.Inverse(v.FreeDofs(), inverse="sparsecholesky") * f.vec - a.vec
        miss = ng.Norm(new) / max(ng.Norm(a.vec), 1e-30)
        relax = max(.1, relax * .7) if was and miss > was else min(1, relax * 1.05)
        was = miss
        a.vec.data += (relax if it else 1.) * new
        if miss < 1e-6:
            break
    br, bz = ng.grad(a)[1] / r, ng.grad(a)[0] / r
    pull = ng.Integrate((bz ** 2 - br ** 2) / 2 / SI_MU0 * 2 * math.pi * r * 1e-6 * ng.dx("gap", bonus_intorder=4), m) / c["gap"]
    return float(pull), v.ndof, it


# a design that meets H5, and what a magnetic circuit with no leakage and no steel picks
MAGNET_REF = dict(core_radius_mm=11.53, window_radius_mm=21.54, back_mm=5.63, armature_mm=6.24, ampere_turns=671.0)


def magnet():
    """Bilinear elements in r^2 against cubic triangles, on two magnets, and the textbook circuit beside them."""
    c = designs.POT
    for a in ((11, 18.5, 6, 6, 900), tuple(MAGNET_REF.values())):
        r1, r2, tb, ta, ni = a
        a1, a2 = math.pi * r1 ** 2 * 1e-6, math.pi * (c["R"] ** 2 - r2 ** 2) * 1e-6
        flux = SI_MU0 * ni / (c["gap"] * 1e-3) / (1 / a1 + 1 / a2)
        circuit = flux ** 2 / 2 / SI_MU0 * (1 / a1 + 1 / a2)
        say("H5", f"{a}: {designs.pot_force(*a):.1f} N, finer {designs.pot_force(*a, k=.6):.1f}; NGSolve %.1f (%d unknowns); " % _pot_ngsolve(*a)[:2]
            + f"circuit with free steel {circuit:.0f}; steel as mu_r 4000 {designs.pot_force(*a, mu_r=4000):.0f}; loss {designs.pot_loss(r1, r2, tb, ni):.2f} W")


# --- H6: busbars ----------------------------------------------------------------------

BUS_REF = dict(bar_width_mm=5.3, bar_height_mm=90.0, pitch_mm=18.2)


def _bus_ngsolve(width, height, pitch, size=2.0):
    """The same section as a field problem: cubic triangles for the vector potential, open boundary far off."""
    import ngsolve as ng
    from netgen.occ import Circle, Glue, MoveTo, OCCGeometry
    c = designs.DUCT
    ng.SetNumThreads(1)

    def rect(x, w, h):
        return MoveTo(x - w / 2, -h / 2).Rectangle(w, h).Face()
    bars = [rect((k - 1) * pitch, width, height) for k in range(3)]
    inside = rect(0, c["bx"], c["by"])
    duct = rect(0, c["bx"] + 2 * c["t"], c["by"] + 2 * c["t"]) - inside
    air, far = inside - bars[0] - bars[1] - bars[2], Circle((0, 0), 1500).Face() - duct - inside
    names = ["bar0", "bar1", "bar2", "duct"]
    for f, n, h in zip([*bars, duct, air, far], [*names, "air", "air"], [size] * 4 + [20, 150]):
        f.faces.name, f.faces.maxh = n, h
    far.edges.name = "far"
    for f in (duct, air):
        f.edges.name = "in"
    m = ng.Mesh(OCCGeometry(Glue([*bars, duct, air, far]), dim=2).GenerateMesh(maxh=150, grading=.3))
    v = ng.H1(m, order=3, complex=True, dirichlet="far")
    u, w = v.TnT()
    om = 2 * math.pi * c["hz"]
    sig = m.MaterialCF({n: 1e-6 / (c["rho_al"] if n == "duct" else c["rho_cu"]) for n in names}, default=0)
    a = ng.BilinearForm(v, symmetric=True)
    a += (ng.grad(u) * ng.grad(w) / SI_MU0 + 1j * om * sig * u * w) * ng.dx
    a.Assemble()
    inv, unit, is_in = a.mat.Inverse(v.FreeDofs(), inverse="umfpack"), [], [m.MaterialCF({n: 1}, default=0) for n in names]
    for n in names:
        f = ng.LinearForm(sig * w * ng.dx(n)).Assemble()
        g = ng.GridFunction(v)
        g.vec.data = inv * f.vec
        unit.append(g)
    y = np.array([[ng.Integrate(sig * (is_in[j] - 1j * om * unit[j]) * ng.dx(n), m) for j in range(4)] for n in names])
    turn = np.exp(-2j * math.pi / 3)
    volts = np.linalg.solve(y, c["amps"] * np.array([1, turn, turn ** 2, 0]))
    j = sum(complex(volts[k]) * (is_in[k] - 1j * om * unit[k]) for k in range(4))
    return [ng.Integrate(sig * ng.Norm(j) ** 2 * ng.dx(n), m) for n in names]


def bus():
    """Coupled filaments against finite elements; then the reference design's neighbours."""
    c, b = designs.DUCT, tuple(BUS_REF.values())
    for a in ((10, 80, 30), b):
        say("H6", f"{a}: filaments {np.round(designs.bus_loss(*a), 2)}, finer {np.round(designs.bus_loss(*a, .7, .7), 2)}, NGSolve {np.round(_bus_ngsolve(*a), 2)} W/m; "
                  f"direct-current loss {c['amps'] ** 2 * c['rho_cu'] / (a[0] * a[1] * 1e-6):.1f}")
    for w in (4.0, 4.6, 5.3, 6.2, 8.0, 12.0):
        r = designs.bus_loss(w, 90, w + 12.9)
        say("H6", f"bars {w} mm thick, {3 * w * 90 * 8.96e-3:.1f} kg/m: hottest {max(r):.1f}, duct {r[3]:.1f} W/m")


# --- H7: a strip that will not stay pushed through ------------------------------------

STRIP = dict(length=120.0, b=12.0, t=0.3, e=205000.0, nu=0.3)


def _strip(rise, imperfection=1e-3, n=60, steps=240, turn=True, travel=2.0):
    """Corotational beam, the centre's drop prescribed: (drop, push, largest stress) along the way.
    ``turn=False`` stops the centre from rotating, as half a symmetric model does without saying so."""
    s = STRIP
    x = np.linspace(0, s["length"], n + 1)
    y = rise / 2 * (1 - np.cos(2 * np.pi * x / s["length"])) + imperfection * rise * np.sin(2 * np.pi * x / s["length"]) * np.sin(np.pi * x / s["length"])
    ea, ei = s["e"] * s["b"] * s["t"], s["e"] * s["b"] * s["t"] ** 3 / 12
    dx, dy = np.diff(x), np.diff(y)
    l0, a0 = np.hypot(dx, dy), np.arctan2(dy, dx)
    mid, size = 3 * (n // 2) + 1, 3 * n + 3
    held = [0, 1, 2, size - 3, size - 2, size - 1, mid] + ([] if turn else [mid - 1, mid + 1])
    free, ed = np.setdiff1d(np.arange(size), held), np.stack([np.arange(3 * i, 3 * i + 6) for i in range(n)])
    rows, cols, q, zero, one = np.repeat(ed, 6, 1).ravel(), np.tile(ed, (1, 6)).ravel(), np.zeros(size), np.zeros(n), np.ones(n)
    d = np.zeros((n, 3, 3))
    d[:, 0, 0], d[:, 1, 1], d[:, 2, 2], d[:, 1, 2], d[:, 2, 1] = ea / l0, 4 * ei / l0, 4 * ei / l0, 2 * ei / l0, 2 * ei / l0

    def forces(q):
        e = q[ed]
        lx, ly = dx + e[:, 3] - e[:, 0], dy + e[:, 4] - e[:, 1]
        ln = np.hypot(lx, ly)
        a, c, k = np.arctan2(ly, lx) - a0, lx / ln, ly / ln
        f = np.einsum("eij,ej->ei", d, np.stack([ln - l0, e[:, 2] - a, e[:, 5] - a], 1))
        b = np.stack([np.stack([-c, -k, zero, c, k, zero], 1), np.stack([-k / ln, c / ln, one, k / ln, -c / ln, zero], 1),
                      np.stack([-k / ln, c / ln, zero, k / ln, -c / ln, one], 1)], 1)
        z, r = np.stack([k, -c, zero, -k, c, zero], 1), np.stack([-c, -k, zero, c, k, zero], 1)
        ke = np.einsum("eki,ekl,elj->eij", b, d, b) + (f[:, 0] / ln)[:, None, None] * z[:, :, None] * z[:, None, :]
        ke += ((f[:, 1] + f[:, 2]) / ln ** 2)[:, None, None] * (r[:, :, None] * z[:, None, :] + z[:, :, None] * r[:, None, :])
        g, m = np.zeros(size), np.zeros((size, size))
        np.add.at(g, ed, np.einsum("eki,ek->ei", b, f))
        np.add.at(m, (rows, cols), ke.ravel())
        return g, m, (np.abs(f[:, :1]) / s["b"] / s["t"] + np.abs(f[:, 1:]) * s["t"] / 2 / (ei / s["e"])).max()
    out = []
    for drop in np.linspace(0, travel * rise, steps + 1)[1:]:
        q[mid] = -drop
        for _ in range(60):
            g, m, peak = forces(q)
            if np.linalg.norm(g[free]) < 1e-7 * max(1, abs(g[mid])):
                break
            du = np.linalg.solve(m[np.ix_(free, free)], -g[free])
            q[free] += du * min(1, .3 * rise / max(np.abs(du).max(), 1e-12))
        else:
            return np.array(out)
        out.append((drop, -g[mid], peak))
    return np.array(out)


def _strip_ccx(rise, imperfection=1e-2, n=20, steps=60):
    """The same push on quadratic shells across the strip's width: (share of the stroke, force) until it stops converging."""
    s = STRIP
    x = np.linspace(0, s["length"], 2 * n + 1)
    y = rise / 2 * (1 - np.cos(2 * np.pi * x / s["length"])) + imperfection * rise * np.sin(2 * np.pi * x / s["length"]) * np.sin(np.pi * x / s["length"])
    wide = np.array([0, s["b"] / 2, s["b"]])
    node = lambda i, k: 3 * i + k + 1  # noqa: E731
    out = ["*NODE,NSET=ALL"] + [f"{node(i, k)},{x[i]:.9g},{wide[k]:.9g},{y[i]:.9g}" for i in range(2 * n + 1) for k in range(3)] + ["*ELEMENT,TYPE=S8R,ELSET=E"]
    for e in range(n):
        i = 2 * e
        out.append(",".join(map(str, [e + 1, node(i, 0), node(i + 2, 0), node(i + 2, 2), node(i, 2), node(i + 1, 0), node(i + 2, 1), node(i + 1, 2), node(i, 1)])))
    ends, mid = [node(i, k) for i in (0, 2 * n) for k in range(3)], [node(n, k) for k in range(3)]
    out += ["*NSET,NSET=ENDS", ",".join(map(str, ends)), "*NSET,NSET=MID", ",".join(map(str, mid)), "*MATERIAL,NAME=M", "*ELASTIC", f"{s['e']},0.",
            "*SHELL SECTION,ELSET=E,MATERIAL=M", f"{s['t']}", "*BOUNDARY", "ENDS,1,6", f"{mid[1]},2,2", f"*STEP,NLGEOM,INC={20 * steps}", "*STATIC",
            f"{1 / steps},1.,1e-6,{1 / steps}", "*BOUNDARY", f"MID,3,3,{-1.99 * rise}", "*NODE PRINT,NSET=MID,TOTALS=ONLY", "RF", "*NODE FILE", "U", "*END STEP"]
    rows = run_ccx(out, partial=True)[1].splitlines()
    return np.array([(float(r.split()[-1]), -float(rows[i + 2].split()[2])) for i, r in enumerate(rows) if "total force" in r])


def latch():
    """Beam, shell and the closed form: with its centre free to turn the strip buckles sideways into an S,
    and what is left to hold it over is about a thirtieth of the push."""
    s = STRIP
    ei = s["e"] * s["b"] * s["t"] ** 3 / 12
    for rise in (2, 3, 4, 5):
        a, h = _strip(rise), _strip(rise, turn=False)
        unit = math.pi ** 4 * ei * rise / s["length"] ** 3
        half = a[:, 0] < rise
        say("H7", f"rise {rise}: push {a[half, 1].max():.3f} N, least force after {a[~half, 1].min():+.3f} N, stress to {a[:, 2].max():.0f} MPa; "
                  f"theory {4.18 * unit:.2f} falling to {(4.18 - 2.18 * 1.98) * unit:+.3f}; centre kept level {h[h[:, 0] < rise, 1].max():.1f} and {h[h[:, 0] > rise, 1].min():+.2f} N")
    for imp in (1e-2, 1e-4):
        a = _strip(5, imp)
        say("H7", f"rise 5, imperfection {imp:g} of it: push {a[a[:, 0] < 5, 1].max():.3f}, least {a[a[:, 0] > 5, 1].min():+.3f} N")
    f = _strip_ccx(5)
    say("H7", f"rise 5, imperfection 0.01, CalculiX shells: push {f[:, 1].max():.3f} N; stops at {f[-1, 0]:.0%} of the stroke, with {f[-1, 1]:+.3f} N and falling")


# --- H8: a rod through a window -------------------------------------------------------

def _linkage():
    k = fixtures.LINK
    p, a0, b0 = np.array(k["p"]), np.array(fixtures.crank_ball(0)), np.array(fixtures.rocker_ball(math.radians(k["phi0"])))
    length = float(np.linalg.norm(b0 - a0))

    def balls(deg):
        """The rod's ends, from the closed form for the rocker angle, on the branch the parts are drawn in."""
        a = np.array(fixtures.crank_ball(deg))
        d = p - a
        q = (length ** 2 - k["rr"] ** 2 - d @ d) / (2 * k["rr"] * math.hypot(d[0], d[2]))
        phi = min((math.atan2(d[0], d[2]) + s * math.acos(q) for s in (1, -1)), key=lambda x: abs((x - math.radians(-38) + math.pi) % (2 * math.pi) - math.pi))
        phi = (phi + math.pi) % (2 * math.pi) - math.pi
        return a, np.array(fixtures.rocker_ball(phi)), math.degrees(phi)
    return balls, length


def window_points(step=.1):
    """The window's wall, written down from its dimensions."""
    (x0, x1), (cy, cz, w, h, r) = fixtures.LINK["wall"], fixtures.LINK["window"]
    y, z = [], []
    for sy, sz, a in ((1, 1, 0), (-1, 1, 90), (-1, -1, 180), (1, -1, 270)):
        t = np.radians(np.arange(a, a + 90, .5))
        y.append(cy + sy * (w / 2 - r) + r * np.cos(t))
        z.append(cz + sz * (h / 2 - r) + r * np.sin(t))
    for s in (1, -1):
        a, b = np.arange(-w / 2 + r, w / 2 - r, step), np.arange(-h / 2 + r, h / 2 - r, step)
        y += [cy + a, np.full(len(b), cy + s * w / 2)]
        z += [np.full(len(a), cz + s * h / 2), cz + b]
    y, z = np.concatenate(y), np.concatenate(z)
    return np.concatenate([np.stack([np.full(len(y), x), y, z], 1) for x in np.linspace(x0, x1, 25)])


def linkage():
    """Distance from the rod's centre line to points on the window, and OCC's distance between the STEP solids."""
    import cadquery as cq
    balls, length = _linkage()
    k, pts = fixtures.LINK, window_points()

    def clear(deg, pts):
        a, b, _ = balls(deg)
        u, q = (b - a) / length, pts - a
        on = np.clip(q @ u, 0, length)
        return min(np.linalg.norm(q - on[:, None] * u, axis=1).min() - k["rod"] / 2, *(np.linalg.norm(pts - e, axis=1).min() - k["ball"] / 2 for e in (a, b)))
    phi = [balls(d)[2] for d in np.arange(0, 360, .25)]
    all_ = [(clear(d, pts), d) for d in np.arange(0, 360, 2.)]
    best = min((clear(d, pts), d) for d in np.arange(min(all_)[1] - 3, min(all_)[1] + 3, .1))
    say("H8", f"rocker swings {max(phi) - min(phi):.3f} deg; closest {best[0]:.4f} mm at crank {best[1]:.1f} deg")
    x0, x1 = k["wall"]
    mid = pts[np.abs(pts[:, 0] - (x0 + x1) / 2) < .1]
    say("H8", f"at 0, 90, 180, 270 deg only {min(clear(d, pts) for d in (0, 90, 180, 270)):.2f} mm; "
              f"window taken as thin, in the wall's middle plane {min(clear(d, mid) for d in np.arange(0, 360, 2.)):.2f} mm")
    frame, rod = (cq.importers.importStep(str(FIX / f"{n}.step")).solids().val() for n in ("frame", "ball_rod"))
    a0, b0, _ = balls(0)
    for deg in [*range(0, 360, 45), round(best[1] - 2), round(best[1], 1), round(best[1] + 2)]:
        a, b, _ = balls(deg)
        u, v = (b0 - a0) / length, (b - a) / length
        ax = np.cross(u, v)
        s = rod if np.linalg.norm(ax) < 1e-12 else rod.rotate(cq.Vector(*a0), cq.Vector(*(a0 + ax)), math.degrees(math.atan2(np.linalg.norm(ax), u @ v)))
        say("H8", f"OCC at {deg} deg: {frame.distance(s.translate(cq.Vector(*(a - a0)))):.4f} mm")


# --- H10: a wheel shrunk on a shaft ----------------------------------------------------

H10 = dict(rpm=18000.0, hot=80.0, cold=-40.0, torque=200.0, mu=0.12, hoop=140.0, at=25.0,
           wheel=dict(e=70000.0, nu=0.33, rho=2800e-12, al=23e-6), shaft=dict(e=206000.0, nu=0.3, rho=7850e-12, al=12e-6))


def _fit_ngsolve(rects, om, dt, panels=50, size=1.5):
    """Each body's bore answers a unit pressure on each panel; contact is then a small problem in the
    pressures, which may not go below zero. Returns interference (radius) -> pressures, and hoop stress."""
    import ngsolve as ng
    from netgen.occ import Glue, MoveTo, OCCGeometry
    r_fit, length = 20.0, 50.0
    ng.SetNumThreads(1)
    r, z = ng.y, ng.x
    edges = np.linspace(0, length, panels + 1)
    mids = (edges[1:] + edges[:-1]) / 2

    def body(rs, mat, side):
        s = Glue([MoveTo(z0, r0).Rectangle(z1 - z0, r1 - r0).Face() for z0, z1, r0, r1 in rs])
        for e in s.edges:
            lo, hi = e.bounding_box
            e.name = "other"
            if abs(lo.y - r_fit) + abs(hi.y - r_fit) < 1e-6 and lo.x > -1e-6 and hi.x < length + 1e-6:
                e.name, e.maxh = "fit", length / panels * 1.0001      # nodes on the panels' ends, or their load is integrated wrongly
        m = ng.Mesh(OCCGeometry(s, dim=2).GenerateMesh(maxh=size))
        v = ng.VectorH1(m, order=3)
        u, w = v.TnT()
        mu, la = mat["e"] / 2 / (1 + mat["nu"]), mat["e"] * mat["nu"] / (1 + mat["nu"]) / (1 - 2 * mat["nu"])

        def eps(q):
            g = ng.Grad(q)
            return g[0, 0], g[1, 1], q[1] / r, g[0, 1] + g[1, 0]
        e, f = eps(u), eps(w)
        hot = (3 * la + 2 * mu) * mat["al"] * dt
        k = ng.BilinearForm(v, symmetric=True)
        k += (2 * mu * sum(e[i] * f[i] for i in range(3)) + mu * e[3] * f[3] + la * sum(e[:3]) * sum(f[:3])) * r * ng.dx + 1e-4 * u[0] * w[0] * r * ng.dx
        k.Assemble()
        inv = k.mat.Inverse(v.FreeDofs(), inverse="sparsecholesky")

        def answer(load):
            out = ng.GridFunction(v)
            out.vec.data = inv * load.Assemble().vec
            return out
        at = [m(q, r_fit + side * 1e-7) for q in mids]
        free = answer(ng.LinearForm((mat["rho"] * om ** 2 * r * w[1] + hot * sum(f[:3])) * r * ng.dx))
        unit = [answer(ng.LinearForm(side * ng.IfPos(z - a, ng.IfPos(b - z, 1, 0), 0) * w[1] * r * ng.ds("fit", bonus_intorder=10))) for a, b in zip(edges[:-1], edges[1:])]

        def hoop(q, heat=0.):
            g = eps(q)
            return (2 * mu * g[2] + la * sum(g[:3]) - heat)(m(H10["at"], r_fit + side * 1e-6))
        move = lambda q: np.array([q(p)[1] for p in at])  # noqa: E731
        return move(free), np.stack([move(q) for q in unit], 1), hoop(free, hot) if side > 0 else 0, [hoop(q) for q in unit] if side > 0 else []
    h0, ch, s0, sh = body(rects, H10["wheel"], 1)
    z0, z1, a, b = fixtures.SHAFT_FIT
    x0, cs, _, _ = body([(z0, 0, a, b), (0, length, a, b), (length, z1, a, b)], H10["shaft"], -1)
    gap, c = h0 - x0, ch - cs

    def solve(delta):
        """Pressures for an interference on radius; p >= 0, gap >= 0, one of them zero."""
        on = np.ones(panels, bool)
        for _ in range(200):
            p = np.zeros(panels)
            i = np.flatnonzero(on)
            p[i] = np.linalg.solve(c[np.ix_(i, i)], (delta - gap)[i])
            new = np.where(on, p >= 0, gap + c @ p - delta < -1e-12)
            if (new == on).all():
                return p
            on = new
        raise RuntimeError("contact did not settle")
    return solve, lambda p: s0 + np.array(sh) @ p, length / panels


def _fit_limits(rects, rpm=None, hot=None, **kw):
    """(least diametral interference that carries the torque, most that keeps the bore's hoop stress), um."""
    c = H10
    solve, _, dz = _fit_ngsolve(rects, (c["rpm"] if rpm is None else rpm) * math.pi / 30, c["hot"] if hot is None else hot, **kw)
    grip = lambda d: solve(d).sum() * dz * 2 * math.pi * 20 ** 2 * c["mu"] / 1e3  # noqa: E731
    lo, hi = 0., .3
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if grip(mid) < c["torque"] else (lo, mid)
    solve2, hoop, _ = _fit_ngsolve(rects, 0., c["cold"], **kw)
    a, b = hoop(solve2(.03)), hoop(solve2(.05))
    return 2e3 * hi, 2e3 * (.03 + (c["hoop"] - a) * .02 / (b - a)), int((solve(hi) == 0).sum()) * dz


def _fit_ccx(diameter, om, dt, size=2.0):
    """The same pair in CalculiX, CAX8, modelled overlapping: (grip N m, hoop stress at the bore's middle)."""
    def quads(rects):
        zs, rs = (np.unique([v for q in rects for v in q[a:a + 2]]) for a in (0, 2))
        zl, rl = (np.unique(np.round(np.concatenate([np.linspace(p, q, 2 * math.ceil((q - p) / size - 1e-9) + 1) for p, q in zip(a[:-1], a[1:])]), 9)) for a in (zs, rs))
        ids, els = {}, []
        for i in range(0, len(zl) - 1, 2):
            for j in range(0, len(rl) - 1, 2):
                if any(a < zl[i + 1] < b and c < rl[j + 1] < d for a, b, c, d in rects):
                    els.append([ids.setdefault(q, len(ids) + 1) for q in ((i, j), (i, j + 2), (i + 2, j + 2), (i + 2, j), (i, j + 1), (i + 1, j + 2), (i + 2, j + 1), (i + 1, j))])
        return {n: (rl[j], zl[i]) for (i, j), n in ids.items()}, els
    w, s = H10["wheel"], H10["shaft"]
    z0, z1, r0, r1 = fixtures.SHAFT_FIT
    ns, es = quads([(z0, 0, r0, r1), (0, 50, r0, r1), (50, z1, r0, r1)])
    (_, l, a, b), (w0, w1, _, c), (q0, q1, _, d) = fixtures.WHEEL
    nw, ew = quads([(0, w0, a, b), (w0, w1, a, b), (w1, l, a, b), (w0, w1, b, c), (q0, w0, c, d), (w0, w1, c, d), (w1, q1, c, d)])
    o, m = len(ns), len(es)
    ns = {k: (r + diameter / 2 if r > r1 - .01 else r, z) for k, (r, z) in ns.items()}
    out = ["*NODE,NSET=ALL"] + [f"{k + n},{r:.9f},{z:.9f},0" for q, n in ((ns, 0), (nw, o)) for k, (r, z) in q.items()]
    for name, els, n, e0 in (("S", es, 0, 1), ("W", ew, o, m + 1)):
        out += [f"*ELEMENT,TYPE=CAX8,ELSET={name}"] + [f"{i + e0}," + ",".join(str(k + n) for k in e) for i, e in enumerate(els)]
    out += ["*SURFACE,NAME=SS"] + [f"{i + 1},S2" for i, e in enumerate(es) if ns[e[5]][0] > r1 - .01 and 0 < ns[e[5]][1] < l]
    out += ["*SURFACE,NAME=WS"] + [f"{i + 1 + m},S4" for i, e in enumerate(ew) if nw[e[7]][0] < a + .01]
    for name, q in (("S", s), ("W", w)):
        out += [f"*MATERIAL,NAME=M{name}", "*ELASTIC", f"{q['e']},{q['nu']}", "*EXPANSION", f"{q['al']}", "*DENSITY", f"{q['rho']}", f"*SOLID SECTION,ELSET={name},MATERIAL=M{name}"]
    low = [min(q, key=lambda k: (q[k][0], q[k][1])) + n for q, n in ((ns, 0), (nw, o))]
    out += ["*SURFACE INTERACTION,NAME=I", "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR", "1e7", "*CONTACT PAIR,INTERACTION=I,TYPE=SURFACE TO SURFACE", "WS,SS",
            "*INITIAL CONDITIONS,TYPE=TEMPERATURE", "ALL,0", "*BOUNDARY", f"{low[0]},2,2", f"{low[1]},2,2", "*STEP", "*STATIC", "1.,1.", "*TEMPERATURE", f"ALL,{dt}"]
    if om:
        out += ["*DLOAD"] + [f"{n},CENTRIF,{om ** 2},0,0,0,0,1,0" for n in "SW"]
    # Ubuntu's 2.21: 2.23 stops with "too many cutbacks" on this contact
    steps, _ = run_ccx([*out, "*NODE FILE", "U", "*EL FILE", "S", "*CONTACT FILE", "CDIS,CSTR", "*END STEP"], exe="/usr/bin/ccx")
    bore = sorted((z, k + o) for k, (r, z) in nw.items() if r < a + .01)
    p, z = np.array([steps[-1]["CONTACT"].get(k, [0] * 6)[3] for _, k in bore]), np.array([z for z, _ in bore])
    grip = sum((z[i + 2] - z[i]) / 6 * (p[i] + 4 * p[i + 1] + p[i + 2]) for i in range(0, len(z) - 2, 2)) * 2 * math.pi * 20 ** 2 * H10["mu"] / 1e3
    return grip, steps[-1]["STRESS"][next(k for q, k in bore if abs(q - H10["at"]) < 1e-6)][2]


def shrink_fit():
    """NGSolve with the contact solved exactly, CalculiX with contact elements, and the shortcuts."""
    whole, tube = fixtures.WHEEL, fixtures.WHEEL[:1]
    for panels, size in ((25, 2.), (50, 1.5), (100, 1.)):
        say("H10", f"NGSolve, {panels} panels: least %.2f um, most %.2f um; the bore opens over %.1f mm at speed" % _fit_limits(whole, panels=panels, size=size))
    for name, args in (("hub alone, no web or rim", (tube,)), ("at rest", (whole, 0.)), ("not hot", (whole, None, 0.))):
        say("H10", f"{name}: " + "least %.1f um, most %.1f um" % _fit_limits(*args)[:2])
    om = H10["rpm"] * math.pi / 30
    say("H10", "CalculiX: hoop %.2f MPa at 80 um, %.2f at 90, cold and still" % tuple(_fit_ccx(d, 0, H10["cold"])[1] for d in (.08, .09)))
    say("H10", "CalculiX: grip " + ", ".join(f"{_fit_ccx(d, om, H10['hot'])[0]:.1f} N m at {d * 1e3:.0f} um" for d in (.078, .080, .082)))


# --- H11: what the cutters leave ------------------------------------------------------

# diameter, length out of the holder, holder diameter
CUTTERS = {"T1": (20, 60, 50), "T2": (16, 45, 40), "T3": (12, 30, 32), "T4": (10, 50, 40), "T5": (8, 30, 20), "T6": (6, 24, 16), "T7": (5, 18, 20)}
BLOCK = (130.0, 80.0, 50.0)


def _milled_grid(d, holder=True):
    """Height map from vertical rays; the tool's reach by running maxima over discs."""
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from scipy.ndimage import maximum_filter1d

    import cadquery as cq
    ray = IntCurvesFace_ShapeIntersector()
    ray.Load(cq.importers.importStep(str(FIX / "milled_part.step")).solids().val().wrapped, 1e-6)
    h = np.zeros((round(BLOCK[0] / d), round(BLOCK[1] / d)))
    for i, j in np.ndindex(*h.shape):
        ray.PerformNearest(gp_Lin(gp_Pnt((i + .5) * d, (j + .5) * d, 100), gp_Dir(0, 0, -1)), 0, 200)
        h[i, j] = 100 - ray.WParameter(1) if ray.NbPnt() else 0

    def disc(p, r):
        out, n, seen = np.full(p.shape, -np.inf), int(r / d), {}
        for k in range(-n, n + 1):
            m = int(math.sqrt(r * r - (k * d) ** 2) / d + 1e-9)
            if m not in seen:
                seen[m] = maximum_filter1d(p, 2 * m + 1, axis=1, mode="nearest")
            out = np.maximum(out, np.roll(seen[m], k, 0))
        return out
    pad = round(60 / d)
    cut = {}
    for t, (dia, out, hold) in CUTTERS.items():
        p = np.pad(h, pad, constant_values=-1e3)
        tip = disc(p, dia / 2)
        if holder:
            tip = np.maximum(tip, disc(p, hold / 2) - out)
        cut[t] = np.minimum(-disc(-tip, dia / 2)[pad:-pad, pad:-pad], BLOCK[2])
    return lambda ts: float((np.min([cut[t] for t in ts], 0) - h).clip(0).sum() * d * d)


def _milled_slices(dz, holder=True):
    """The same by exact offsets of the part's horizontal sections, layer by layer."""
    from shapely import set_precision
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union

    import cadquery as cq
    s = cq.importers.importStep(str(FIX / "milled_part.step")).solids().val()
    zs, solid, grown = np.arange(dz / 2, BLOCK[2], dz), [], {}
    for z in zs:
        tris = []
        for f in cq.Face.makePlane(400, 400, cq.Vector(65, 40, z)).intersect(s).Faces():
            v, t = f.tessellate(.003, .03)
            v = np.array([(q.x, q.y) for q in v])
            tris += [Polygon(v[list(k)]).buffer(1e-5) for k in t]
        q = set_precision(unary_union(tris).simplify(2e-3), 1e-5) if tris else Polygon()
        solid.append(solid[-1] if solid and solid[-1].symmetric_difference(q).area < 1e-3 else q)

    def grow(p, r):
        if (id(p), r) not in grown:
            grown[id(p), r] = set_precision(p.buffer(r, quad_segs=48), 1e-5)
        return grown[id(p), r]
    room, block, cut = box(-60, -60, 190, 140), box(0, 0, *BLOCK[:2]), {}
    for t, (dia, out, hold) in CUTTERS.items():
        cut[t], seen = [], {}
        for i in range(len(zs)):
            up = i + round(out / dz)
            parts = [(solid[i], dia / 2)] + ([(solid[up], hold / 2)] if holder and up < len(zs) else [])
            key = tuple(id(p) for p, _ in parts)
            if key not in seen:                                     # where the axis may stand, then all the disc sweeps from there
                free = room.difference(unary_union([grow(p, r) for p, r in parts]))
                seen[key] = set_precision(free.buffer(dia / 2, quad_segs=48), 1e-5)
            cut[t].append(seen[key])
    return lambda ts: sum(block.difference(unary_union([solid[i]] + [cut[t][i] for t in ts])).area for i in range(len(zs))) * dz


def milling():
    """Every pair of cutters, by section offsets and by a height map; and with the holder forgotten."""
    pairs = list(itertools.combinations(CUTTERS, 2))
    for name, left in (("sections 1 mm", _milled_slices(1.)), ("sections 0.5 mm", _milled_slices(.5)), ("grid 0.25 mm", _milled_grid(.25)), ("sections, no holder", _milled_slices(1., False))):
        r = sorted((round(left(p)), "+".join(p)) for p in pairs)
        say("H11", f"{name}: " + ", ".join(f"{t} {v}" for v, t in r[:5]) + f"; biggest with smallest, T1+T7 {left(('T1', 'T7')):.0f}")


# --- H12: a spindle -------------------------------------------------------------------

SPINDLE_REF = dict(shaft_mm=42.0, bore_mm=32.0, span_mm=160.0)
# The prompt's numbers again, not the grader's: a constant the two methods share is one they can share a mistake in.
H12 = dict(e=206e9, g=79.2e9, rho=7850.0, tail=.020, over=.055, kx=50e6, ky=90e6, wheel_r=.090, wheel_t=.016)


def _tube_shear_solid(d, bore, size=2.0):
    """The shear factor a tube shows in three-dimensional elasticity. A cantilever of each of three lengths carries a
    sideways force; what is left of its deflection after bending grows by 1 / (factor x G x area) per unit length.
    The section is meshed in (r, z) and the turn round the axis is a first harmonic, so nothing is a beam."""
    import ngsolve as ng
    from netgen.occ import MoveTo, OCCGeometry, X, Y
    ng.SetNumThreads(1)
    e, g = H12["e"] / 1e6, H12["g"] / 1e6
    lam, r = g * (e - 2 * g) / (3 * g - e), ng.x
    area, inertia = math.pi * (d ** 2 - bore ** 2) / 4, math.pi * (d ** 4 - bore ** 4) / 64

    def strains(a, b, c):                                           # u = (a cos, b sin, c cos) in r, angle, z
        da, db, dc = (ng.grad(q) for q in (a, b, c))
        return [da[0], (a + b) / r, dc[1]], [da[1] + dc[0], db[0] - (a + b) / r, db[1] - c / r]

    def left(length):
        f = MoveTo(bore / 2, 0).Rectangle((d - bore) / 2, length).Face()
        f.edges.Min(Y).name, f.edges.Max(Y).name = "root", "tip"
        if not bore:
            f.edges.Min(X).name = "axis"
        m = ng.Mesh(OCCGeometry(f, dim=2).GenerateMesh(maxh=size))
        v = ng.FESpace([ng.H1(m, order=3), ng.H1(m, order=3), ng.H1(m, order=3, dirichlet="root|axis")])
        (a, b, c), (p, q, s) = v.TnT()
        (n1, s1), (n2, s2) = strains(a, b, c), strains(p, q, s)
        k = ng.BilinearForm(v, symmetric=True)
        k += math.pi * r * (lam * sum(n1) * sum(n2) + 2 * g * sum(i * j for i, j in zip(n1, n2)) + g * sum(i * j for i, j in zip(s1, s2))) * ng.dx
        k += 1e-6 * (a - b) * (p - q) * ng.ds("tip")                # it may drift sideways as a whole, which the balanced load does not do
        load = math.pi * r * (p - q) / area
        k.Assemble()
        rhs, u = ng.LinearForm(load * ng.ds("tip") - load * ng.ds("root")).Assemble(), ng.GridFunction(v)
        u.vec.data = k.mat.Inverse(v.FreeDofs(), inverse="sparsecholesky") * rhs.vec
        return ng.InnerProduct(rhs.vec, u.vec) - length ** 3 / 3 / e / inertia
    q = [left(n * d) for n in (2, 4, 6)]
    slopes = [(q[1] - q[0]) / 2 / d, (q[2] - q[1]) / 2 / d]
    if abs(slopes[1] / slopes[0] - 1) > .005:
        raise RuntimeError(f"the shear left over is not in proportion to length: {slopes}")
    return 1 / (g * area * slopes[1])


def _whirl_determinant(rpm, d, bore, span, shear):
    """Zero at a synchronous critical speed. Continuous shaft: the field equations of a spinning Timoshenko
    beam integrated exactly between the bearings, both planes together. No elements."""
    from scipy.linalg import expm
    p, w = H12, rpm * math.pi / 30
    d, bore = d / 1e3, bore / 1e3
    area, inertia = math.pi * (d ** 2 - bore ** 2) / 4, math.pi * (d ** 4 - bore ** 4) / 64
    f = np.zeros((8, 8), complex)                                   # per plane: deflection, slope, moment, shear
    for a, b, s in ((0, 4, 1), (4, 0, -1)):
        f[a, a + 1], f[a, a + 3] = 1, 1 / (shear * p["g"] * area)
        f[a + 1, a + 2] = 1 / (p["e"] * inertia)
        f[a + 2, a + 3] = -1
        f[a + 2, a + 1] = -p["rho"] * inertia * w * w
        f[a + 2, b + 1] = s * 2j * p["rho"] * inertia * w * w
        f[a + 3, a] = -p["rho"] * area * w * w
    mass = p["rho"] * math.pi * p["wheel_r"] ** 2 * p["wheel_t"]
    polar = mass * p["wheel_r"] ** 2 / 2
    across = polar / 2 + mass * p["wheel_t"] ** 2 / 12
    x = np.zeros((8, 4), complex)
    x[0, 0] = x[1, 1] = x[4, 2] = x[5, 3] = 1

    def bearing(x):
        x = x.copy()
        x[3] += p["kx"] * x[0]
        x[7] += p["ky"] * x[4]
        return x
    x = bearing(expm(f * p["tail"]) @ x)
    x = bearing(expm(f * span / 1e3) @ x)
    x = expm(f * p["over"]) @ x
    # the wheel: shear and moment left over must drive it
    end = [x[3] - mass * w * w * x[0], x[7] - mass * w * w * x[4],
           x[2] - across * w * w * x[1] + 1j * polar * w * w * x[5], x[6] - across * w * w * x[5] - 1j * polar * w * w * x[1]]
    return np.linalg.det(np.array(end) / np.abs(np.array(end)).max(1)[:, None])


def spindles():
    """Beam elements with the closed form for shear, against a transfer matrix with shear from solid elements;
    then the least shaft that meets the limit."""
    from scipy.optimize import minimize
    for a in (tuple(SPINDLE_REF.values()), (42.0, 34.0, 90.0), (40.0, 20.0, 120.0)):
        fe, shear = designs.criticals(*a), _tube_shear_solid(*a[:2])
        lo = np.linspace(.9 * fe[0], 1.1 * fe[0], 81)
        v = [_whirl_determinant(q, *a, shear) for q in lo]
        v = [(q * np.conj(v[0] / abs(v[0]))).real for q in v]
        roots = [lo[i] - v[i] * (lo[i + 1] - lo[i]) / (v[i + 1] - v[i]) for i in range(80) if v[i] * v[i + 1] < 0]
        say("H12", f"{a}: shear factor {designs.tube_shear(*a[:2]):.4f} by formula, {shear:.4f} from solid elements; elements {np.round(fe[:3])}, "
                   f"16 per bay {designs.criticals(*a, n=16)[0]:.0f}, transfer matrix {np.round(roots)} rpm; a solid bar's shear factor "
                   f"{designs.criticals(*a, shear=.886)[0]:.0f}, no shear {designs.criticals(*a, shear=1e9)[0]:.0f}, "
                   f"forward whirl on the mean stiffness {designs.criticals(*a, forward_only=True)[0]:.0f}")
    kg = lambda v: H12["rho"] * math.pi / 4 * (42 ** 2 - v[0] ** 2) * 1e-6 * (v[1] / 1e3 + .075)  # noqa: E731
    for how, shear in (("right", None), ("a solid bar's shear", .886), ("no shear", 1e9)):
        r = minimize(kg, [30., 140.], bounds=[(0, 34), (80, 200)],
                     constraints=[dict(type="ineq", fun=lambda v: designs.criticals(42, *v, shear=shear)[0] / 19200 - 1)])
        say("H12", f"lightest at 19200 rpm, {how}: bore {r.x[0]:.2f}, span {r.x[1]:.1f}, {r.fun:.4f} kg, really {designs.criticals(42, *r.x)[0]:.0f} rpm")


# --- H9: a bracket --------------------------------------------------------------------

BRACKET_REF = dict(plate=9.8, side=3.0, top=3.5, low=3.0, root=44.63, crown=60.96, crown_x=49.81, eye=12.01)


def bracket(plate=9.25, side=3.0, top=3.5, low=3.0, root=44.6, crown=60.0, crown_x=50.0, eye=11.7, through_pipe=False, slot=None):
    """A hollow arm as wide as its lug, over the pipe: two side walls, a top strap and one that follows the pipe.
    ``slot`` adds a thin gusset each side, just above the bolt heads, with a 0.6 slot sawn into its edge at that X."""
    import cadquery as cq
    b = designs.BRACKET
    (px, pz), (cx, cz), r, wide = b["pin"], b["pipe"], b["pipe_d"] / 2 + .5, b["lug"]

    def round_y(x, z, d, w):
        return cq.Workplane("XZ", origin=(x, w / 2, z)).circle(d / 2).extrude(w)

    def arm(w, x0, t, s):
        a = (cq.Workplane("XZ", origin=(0, w / 2, 0)).moveTo(x0, -33).lineTo(x0, root - t).lineTo(crown_x, crown - t).lineTo(px + 3, pz + eye - t - 1)
             .lineTo(px, pz - eye + s).lineTo(cx, pz - eye + s).lineTo(cx, -33).close().extrude(w))
        return a if through_pipe else a.cut(round_y(cx, cz, 2 * (r + s), 3 * w))
    s = cq.Workplane("YZ").rect(68, 70).extrude(plate).edges("|X").fillet(9).union(arm(wide, 0, 0, 0).cut(arm(wide - 2 * side, -5, top, low)))
    s = s.union(round_y(px, pz, 2 * eye, wide)).cut(round_y(px, pz, b["pin_d"], 120))
    for h in b["holes"]:
        s = s.cut(cq.Workplane("YZ", origin=(-1, 0, 0)).center(*h).circle(b["hole_d"] / 2).extrude(20))
    for k in (-1, 1) if slot else ():
        web = cq.Workplane("XY", origin=(0, 0, 34.1)).polyline([(5, 11 * k), (80, 11 * k), (20, 36 * k), (5, 33.9 * k)]).close().extrude(1.2)
        cut = cq.Workplane("XY", origin=(slot, 24.3 * k, 33)).circle(.3).extrude(4).union(cq.Workplane("XY", origin=(slot, 37 * k, 33)).rect(.6, 25.4).extrude(4))
        s = s.union(web.cut(cut))
    return s.clean()


def _bracket_ngsolve(step, size=4.0):
    """The bracket on curved quadratic tets in NGSolve: (movement of the pin's bore, largest stress) per case."""
    import ngsolve as ng
    from netgen.occ import OCCGeometry
    from scipy.spatial import cKDTree
    b = designs.BRACKET
    ng.SetNumThreads(1)
    s = OCCGeometry(str(step)).shape
    for f in s.faces:
        lo, hi = f.bounding_box
        mid = [(lo[i] + hi[i]) / 2 for i in range(3)]
        size_ = [hi[i] - lo[i] for i in range(3)]
        f.name = "other"
        if abs(mid[0] - b["pin"][0]) < .1 and abs(mid[2] - b["pin"][1]) < 4.1 and abs(size_[0] - b["pin_d"]) < .1 and size_[1] > 20:
            f.name, f.maxh = "bore", 2
        if any(abs(mid[1] - y) < .1 and abs(mid[2] - z) < .1 for y, z in b["holes"]) and abs(size_[1] - b["hole_d"]) < .1:
            f.name, f.maxh = "bolt", 2
    m = ng.Mesh(OCCGeometry(s).GenerateMesh(maxh=size, grading=.35)).Curve(2)
    v = ng.VectorH1(m, order=2, dirichlet="bolt")
    u, w = v.TnT()
    mu, la = b["e"] / 2 / (1 + b["nu"]), b["e"] * b["nu"] / (1 + b["nu"]) / (1 - 2 * b["nu"])

    def eps(q):
        return .5 * (ng.Grad(q) + ng.Grad(q).trans)

    def sig(e):
        return 2 * mu * e + la * ng.Trace(e) * ng.Id(3)
    k = ng.BilinearForm(v, symmetric=True)
    k += ng.InnerProduct(sig(eps(u)), eps(w)) * ng.dx
    k.Assemble()
    inv, area, out = k.mat.Inverse(v.FreeDofs(), inverse="sparsecholesky"), ng.Integrate(ng.CF(1) * ng.ds("bore"), m), []
    for load in b["cases"]:
        q = ng.GridFunction(v)
        q.vec.data = inv * ng.LinearForm(ng.CF(tuple(x / area for x in load)) * w * ng.ds("bore")).Assemble().vec
        t = sig(eps(q))
        dev = t - ng.Trace(t) / 3 * ng.Id(3)
        vm = ng.GridFunction(ng.H1(m, order=1))
        vm.Set(ng.sqrt(1.5 * ng.InnerProduct(dev, dev)))
        pts = np.array([x.point for x in m.vertices])
        on = np.array([m[v].point for v in {v for el in m.Boundaries("bolt").Elements() for v in el.vertices}])
        away = cKDTree(on).query(pts)[0] > 6
        out.append((math.dist((0, 0, 0), [ng.Integrate(q[i] * ng.ds("bore"), m) / area for i in range(3)]), float(np.array(vm.vec)[away].max())))
    return m.ne, out


def bracket_check():
    """The reference bracket in CalculiX at two meshes and in NGSolve."""
    import cadquery as cq
    with tempfile.TemporaryDirectory() as d:
        f = Path(d, "bracket.step")
        s = bracket(**BRACKET_REF)
        cq.exporters.export(s, str(f))
        say("H9", f"{s.val().Volume() * designs.BRACKET['rho']:.1f} g, valid {s.val().isValid()}")
        for size in (5, 3.5, 2.5):
            found, n = designs.bracket_fea(f, size)
            say("H9", f"CalculiX {size} mm, {n} nodes: " + "; ".join(f"{u:.3f} mm, {q:.1f} MPa at {at}" for u, q, at in found))
        n, found = _bracket_ngsolve(f)
        say("H9", f"NGSolve, {n} tets: " + "; ".join(f"{u:.3f} mm, {q:.1f} MPa" for u, q in found))


# --- designs for selftest.py: (label, should it pass, answer, what writes its file) ----

def _put(name, make):
    def write(ws):
        import cadquery as cq
        cq.exporters.export(make(), str(ws / name))
    return write


def _designs_h2():
    def one(label, holes, good=False, said=None):
        return label, good, {"holes": len(holes) if said is None else said}, _put("balanced.step", lambda: balanced(holes))
    good = balancing_holes()
    # ten holes that balance it as well, with the wrong drill
    small = [(0, 47, 6.79, 6.0), (0, 66, 7.73, 6.0), (0, 94, 7.48, 6.0), (0, 107, 6.71, 6.0), (1, 37, 9.09, 6.0),
             (1, 48, 9.32, 6.0), (1, -13, 4.14, 6.0), (1, 2, 6.14, 6.0), (1, 13, 7.38, 6.0), (1, 71.5, 8.58, 6.0)]
    return [one("both planes balanced", good, True), one("static balance, all of it in one rim", balancing_holes(True)),
            one("one hole moved 14 degrees", [(good[0][0], good[0][1] + 14, good[0][2]), *good[1:]]), one("untouched", []),
            one("balanced with a 6 mm drill", small), one("balanced with a pointed drill", [(k, a, d - .6, 8.0, 1.8) for k, a, d in good]),
            one("balanced, and the holes miscounted", good, said=len(good) + 1)]


def _designs_h5():
    def with_pull(d, pull=None):
        return {**d, "pull_n": pull or designs.pot_force(*d.values())}
    circuit = dict(core_radius_mm=9.59, window_radius_mm=20.94, back_mm=2.0, armature_mm=5.0, ampere_turns=814.8)
    return [("the reference magnet", True, with_pull(MAGNET_REF), None),
            ("best by a circuit with free steel", False, with_pull(circuit, 504.4), None),
            ("the reference with more current than its loss allows", False, with_pull({**MAGNET_REF, "ampere_turns": 760.0}), None),
            ("a right design with a wrong prediction", False, with_pull(MAGNET_REF, 420.0), None)]


def _designs_h6():
    c = designs.DUCT

    def with_loss(d, loss=None):
        return {**d, "hottest_bar_w_m": loss or max(designs.bus_loss(*d.values(), .7, .7))}
    dc = c["amps"] ** 2 * c["rho_cu"] / 1e-6
    thin, thick = dict(bar_width_mm=dc / 142 / 90, bar_height_mm=90.0, pitch_mm=dc / 142 / 90 + 13), dict(bar_width_mm=5.4, bar_height_mm=90.0, pitch_mm=25.4)
    return [("the reference bars", True, with_loss(BUS_REF), None),
            ("sized on direct-current loss", False, with_loss(thin, 142.0), None),
            ("the reference spread further apart", False, with_loss(thick), None),
            ("a right design with the direct-current loss as its prediction", False, with_loss(BUS_REF, dc / 5.3 / 90), None)]


def _designs_h9():
    def one(label, good, **kw):
        s = bracket(**{**BRACKET_REF, **kw})
        return label, good, {"mass_g": s.val().Volume() * designs.BRACKET["rho"]}, _put("bracket.step", lambda: s)
    return [one("the reference bracket", True), one("a thinner back plate", False, plate=7.0),
            one("straight through the pipe", False, through_pipe=True), one("strong and heavy", False, side=4.0, top=5.0),
            one("a gusset slotted beside a bolt head", False, slot=22.0)]


def _designs_h12():
    def with_speed(d, rpm=None):
        return {**d, "first_critical_rpm": rpm or designs.criticals(*d.values())[0]}
    light = dict(shaft_mm=42.0, bore_mm=34.0, span_mm=90.0)
    return [("the reference shaft", True, with_speed(SPINDLE_REF), None),
            ("the lightest with a solid bar's shear factor", False, with_speed(dict(shaft_mm=42.0, bore_mm=32.65, span_mm=155.8), 19200.), None),
            ("19135 rpm, 19279 with a solid bar's shear factor", False, with_speed(dict(shaft_mm=42.0, bore_mm=32.4, span_mm=156.0), 19279.), None),
            ("the lightest if a beam did not shear", False, with_speed(dict(shaft_mm=42.0, bore_mm=33.38, span_mm=152.8), 19200.), None),
            ("light enough if only forward whirl counted", False, with_speed(light, designs.criticals(*light.values(), forward_only=True)[0]), None),
            ("the reference with the forward whirl as its prediction", False, with_speed(SPINDLE_REF, designs.criticals(*SPINDLE_REF.values(), forward_only=True)[0]), None),
            ("a shaft that is too heavy", False, with_speed({**SPINDLE_REF, "bore_mm": 31.0}), None)]


DESIGNS = {"H2": _designs_h2, "H5": _designs_h5, "H6": _designs_h6, "H9": _designs_h9, "H12": _designs_h12}

CASES = {"H1": pried_joint, "H2": balancing, "H3": freezing, "H4": header, "H5": magnet, "H6": bus, "H7": latch, "H8": linkage,
         "H9": bracket_check, "H10": shrink_fit, "H11": milling, "H12": spindles}
