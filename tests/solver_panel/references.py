"""Where the panel's answers come from. Never mounted for an agent.

    /opt/cad/bin/python3 tests/solver_panel/references.py [CASE ...]      in the control image

No AnkusDrive: exact mechanics where there is any, otherwise a solve written here and refined
until it stops moving. Each function prints its refinement steps; tasks.yaml quotes the result.
"""
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
sys.path.insert(0, str(HERE))


def props(name, rho):
    """kg, m: mass, centre and inertia about the centre, from the STEP file, by CadQuery."""
    import cadquery as cq
    s = cq.importers.importStep(str(FIX / name)).solids().val()
    c = s.Center()
    com = cq.Shape.centerOfMass(s)
    inertia = np.array(cq.Shape.matrixOfInertia(s))                 # unit density, about the centre, mm^5
    return rho * s.Volume() * 1e-9, np.array([com.x, com.y, com.z]) / 1000, inertia * rho * 1e-15


def crank_mechanism(rpm=3000.0, rho=7850.0):
    """Planar slider-crank at constant speed, gravity off: inverse dynamics by Newton-Euler."""
    from fixtures import CRANK, ROD
    r, l, w = CRANK / 1e3, ROD / 1e3, rpm * 2 * math.pi / 60
    mc, cc, ic = props("crank.step", rho)
    mr, cr, ir = props("conrod.step", rho)
    mp, cp, _ = props("piston.step", rho)
    a = cr[0] - r                                                  # rod centre along the rod, from the crank pin
    print(f"  masses kg {mc:.5f} {mr:.5f} {mp:.5f}; rod centre {a * 1e3:.3f} mm, rod Izz {ir[2, 2]:.4e}")
    th = np.linspace(0, 2 * math.pi, 7201)
    s, c = np.sin(th), np.cos(th)
    sp = -r * s / l                                                # sin of the rod's angle
    phi = np.arcsin(sp)
    dphi = -r * w * c / (l * np.cos(phi))
    ddphi = (r * w * w * s / l + np.sin(phi) * dphi ** 2) / np.cos(phi)
    ax_p = -r * w * w * c - l * (np.cos(phi) * dphi ** 2 + np.sin(phi) * ddphi)
    gx = -r * w * w * c - a * (np.cos(phi) * dphi ** 2 + np.sin(phi) * ddphi)
    gy = -r * w * w * s + a * (np.cos(phi) * ddphi - np.sin(phi) * dphi ** 2)
    # wrist pin force on the rod: x from the piston, y from the rod's moment balance about the crank pin
    fx = -mp * ax_p
    fy = (ir[2, 2] * ddphi + mr * a * (np.cos(phi) * gy - np.sin(phi) * gx) + l * np.sin(phi) * fx) / (l * np.cos(phi))
    bx, by = mr * gx - fx, mr * gy - fy                            # crank pin force on the rod
    torque = r * (c * by - s * bx)                                 # what the motor supplies
    print(f"  S1 peak |torque| {abs(torque).max():.4f} N*m, peak crank-pin force {np.hypot(bx, by).max():.2f} N, "
          f"peak wrist-pin force {np.hypot(fx, fy).max():.2f} N")


def strap(e=210e9, rho=7850.0, b=0.020, t=0.002, length=0.200, tension=3000.0, nu=0.3):
    """Clamped-clamped beam under tension: roots of the exact characteristic equation."""
    from scipy.optimize import brentq
    ei, m = e * b * t ** 3 / 12, rho * b * t
    for label, k in (("beam", ei), ("wide plate", ei / (1 - nu ** 2))):
        def f(w):
            u = tension / (2 * k)
            q = math.sqrt(u * u + m * w * w / k)
            al, be = math.sqrt(q + u) * length, math.sqrt(q - u) * length
            return (2 * al * be * (1 - math.cosh(al) * math.cos(be)) + (al * al - be * be) * math.sinh(al) * math.sin(be)) / math.cosh(al)
        ws = np.linspace(100, 60000, 6000)
        v = [f(x) for x in ws]
        roots = [brentq(f, ws[i], ws[i + 1]) for i in range(len(ws) - 1) if v[i] * v[i + 1] < 0][:3]
        print(f"  S6 {label}: {[round(x / 2 / math.pi, 2) for x in roots]} Hz at {tension:.0f} N")


def lever():
    """A uniform bar on a pin, pulled by a spring from a fixed point, until it meets its stop."""
    from scipy.integrate import solve_ivp
    m, length, k, l0 = 0.8, 0.25, 900.0, 0.060
    anchor, att, c, g = np.array([0.0, 0.12]), 0.10, 0.02, 9.81
    inertia = m * length ** 2 / 3

    def f(_, y):
        th, w = y
        p = att * np.array([math.cos(th), math.sin(th)])
        d = anchor - p
        dist = np.linalg.norm(d)
        fs = k * (dist - l0) * d / dist
        return [w, (p[0] * fs[1] - p[1] * fs[0] - m * g * length / 2 * math.cos(th) - c * w) / inertia]

    def hit(_, y):
        return y[0] - math.radians(60)
    hit.terminal = True
    s = solve_ivp(f, (0, 2), [0, 0], events=hit, rtol=1e-11, atol=1e-13)
    print(f"  S10 reaches 60 deg at {s.t[-1] * 1e3:.3f} ms, {math.degrees(s.y[1, -1]):.2f} deg/s")


def ridged_guide(n=8):
    """TE10 cutoff of a single-ridge guide: first non-zero Neumann eigenvalue of the cross-section, by
    bilinear finite elements on a uniform grid, extrapolated. mm: 22.86 x 10.16, ridge 6.86 wide, 4.16 high."""
    import scipy.sparse as sp
    from scipy.sparse.linalg import eigsh
    for d in (0.4, 0.2, 0.1):
        # every dimension is a multiple of 0.02 mm; scale each interval to whole cells
        def cuts(edges):
            out = [0.0]
            for lo, hi in zip(edges[:-1], edges[1:]):
                k = max(1, round((hi - lo) / d))
                out += list(np.linspace(lo, hi, k + 1)[1:])
            return np.array(out)
        x, y = cuts([0, 8.0, 14.86, 22.86]), cuts([0, 6.0, 10.16])
        nx, ny = len(x), len(y)
        rows, cols, ka, ma = [], [], [], []
        used = np.zeros(nx * ny, bool)
        for i in range(nx - 1):
            for j in range(ny - 1):
                if 8.0 <= (x[i] + x[i + 1]) / 2 <= 14.86 and (y[j] + y[j + 1]) / 2 > 6.0:
                    continue
                hx, hy = x[i + 1] - x[i], y[j + 1] - y[j]
                idx = [i * ny + j, (i + 1) * ny + j, (i + 1) * ny + j + 1, i * ny + j + 1]
                used[idx] = True
                kx, mx = np.array([[1, -1], [-1, 1]]) / hx, np.array([[2, 1], [1, 2]]) * hx / 6
                ky, my = np.array([[1, -1], [-1, 1]]) / hy, np.array([[2, 1], [1, 2]]) * hy / 6
                loc = [(0, 0), (1, 0), (1, 1), (0, 1)]
                for a, (p, q) in enumerate(loc):
                    for b, (r, s) in enumerate(loc):
                        rows.append(idx[a])
                        cols.append(idx[b])
                        ka.append(kx[p, r] * my[q, s] + mx[p, r] * ky[q, s])
                        ma.append(mx[p, r] * my[q, s])
        keep = np.flatnonzero(used)
        k = sp.csr_matrix((ka, (rows, cols)), shape=(nx * ny,) * 2)[keep][:, keep]
        m = sp.csr_matrix((ma, (rows, cols)), shape=(nx * ny,) * 2)[keep][:, keep]
        lam = np.sort(eigsh(k.tocsc(), 4, m.tocsc(), sigma=-1e-4, return_eigenvectors=False))
        print(f"  S12 cell {d} mm: cutoffs {[round(299.792458 * math.sqrt(max(v, 0)) / 2 / math.pi, 4) for v in lam[1:]]} GHz")


# --- solves ---------------------------------------------------------------------------

def mesh(step, size, fine=None, order=2):
    """gmsh tets of a STEP file: (points, tets, {surface tag: (centre, triangles)}). ``fine`` =
    (function(surface centre, bbox) -> bool, size there)."""
    import gmsh
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.occ.importShapes(str(FIX / step))
    gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", size)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    if fine:
        surf = [t for _, t in gmsh.model.getEntities(2) if fine[0](gmsh.model.getBoundingBox(2, t))]
        fd = gmsh.model.mesh.field
        fd.add("Distance", 1)
        fd.setNumbers(1, "SurfacesList", surf)
        fd.setNumber(1, "Sampling", 100)
        fd.add("Threshold", 2)
        for k, v in dict(InField=1, SizeMin=fine[1], SizeMax=size, DistMin=0.5, DistMax=fine[2]).items():
            fd.setNumber(2, k, v)
        fd.setAsBackgroundMesh(2)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.option.setNumber("Mesh.ElementOrder", order)
    gmsh.option.setNumber("Mesh.HighOrderOptimize", 1)
    gmsh.model.mesh.generate(3)
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    pos = np.full(int(tags.max()) + 1, -1)
    pos[tags.astype(int)] = np.arange(len(tags))
    kind, tri = (11, 9) if order == 2 else (4, 2)
    per, ptri = (10, 6) if order == 2 else (4, 3)
    tets = pos[gmsh.model.mesh.getElementsByType(kind)[1].astype(int)].reshape(-1, per)
    faces = {}
    for _, t in gmsh.model.getEntities(2):
        faces[t] = (gmsh.model.getBoundingBox(2, t), pos[gmsh.model.mesh.getElementsByType(tri, t)[1].astype(int)].reshape(-1, ptri))
    gmsh.finalize()
    return xyz.reshape(-1, 3), tets, faces


def shaft_stress(force=1500.0, torque=100e3, e=210000.0, nu=0.3):
    """Shoulder shaft: big end fixed, transverse force and torque at the small end. ccx, C3D10."""
    from fixtures import SHAFT
    s = SHAFT
    for h in (0.6, 0.4, 0.28):
        is_fillet = lambda b: abs(b[2] - s["L1"]) < 0.3 and 1 < b[5] - b[2] < 5  # noqa: E731  (OCC's box is loose)
        p, t, faces = mesh("shaft.step", 5.0, (is_fillet, h, 12.0))
        base = np.unique(np.concatenate([f.ravel() for b, f in faces.values() if b[5] < 0.01]))
        tip = np.unique(np.concatenate([f.ravel() for b, f in faces.values() if b[2] > s["L1"] + s["L2"] - 0.01]))
        fil = np.unique(np.concatenate([f.ravel() for b, f in faces.values() if is_fillet(b)]))
        # the tip face moves as a rigid plate about a reference node carrying the loads
        n = len(p) + 1
        o = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]
        lines = ["*NODE, NSET=ALL"] + [f"{i + 1},{x:.9g},{y:.9g},{z:.9g}" for i, (x, y, z) in enumerate(p)]
        lines += [f"{n},0,0,{s['L1'] + s['L2']}", f"{n + 1},0,0,{s['L1'] + s['L2']}", "*ELEMENT,TYPE=C3D10,ELSET=E"]
        for i, el in enumerate(t):
            v = [str(el[j] + 1) for j in o]
            lines += [f"{i + 1}," + ",".join(v[:7]) + ",", ",".join(v[7:])]
        lines += ["*NSET,NSET=BASE"] + [str(i + 1) for i in base] + ["*NSET,NSET=TIP"] + [str(i + 1) for i in tip]
        lines += [f"*RIGID BODY,NSET=TIP,REF NODE={n},ROT NODE={n + 1}", "*MATERIAL,NAME=M", "*ELASTIC", f"{e},{nu}",
                  "*SOLID SECTION,ELSET=E,MATERIAL=M", "*BOUNDARY", "BASE,1,3", "*STEP", "*STATIC", "*CLOAD",
                  f"{n},1,{force}", f"{n + 1},3,{torque}", "*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.inp").write_text("\n".join(lines) + "\n", encoding="utf-8")
            r = subprocess.run(["ccx", "a"], cwd=d, capture_output=True, text=True)
            st = frd(Path(d, "a.frd"), "STRESS")
            u = frd(Path(d, "a.frd"), "DISP")
        if not len(st):
            raise RuntimeError(r.stdout[-800:])
        vm = {k: mises(v) for k, v in st.items()}
        k = max(fil, key=lambda i: vm[i + 1])
        print(f"  S2 fillet mesh {h}: {len(p)} nodes, fillet peak {vm[k + 1]:.2f} MPa at {np.round(p[k], 2)}, tip ux {u[tip[0] + 1][0]:.5f} mm", flush=True)
    d3 = s["d"] ** 3 * math.pi
    lever_arm = s["L2"] - s["r"]
    print(f"  S2 nominal at the fillet's end: bending {32 * force * lever_arm / d3:.2f}, torsion {16 * torque / d3:.2f} MPa")


def frd(path, name):
    out, on = {}, False
    for ln in path.read_text(encoding="ascii", errors="replace").splitlines():
        if ln.startswith(" -4"):
            on = name in ln
            out = {} if on else out
        elif ln.startswith(" -3"):
            on = False
        elif on and ln.startswith(" -1"):
            out[int(ln[3:13])] = [float(ln[13 + 12 * i:25 + 12 * i]) for i in range((len(ln) - 13) // 12)]
    return out


def mises(s):
    x, y, z, xy, yz, zx = s[:6]
    return math.sqrt(0.5 * ((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2) + 3 * (xy * xy + yz * yz + zx * zx))


def tet4_heat(p, t, k):
    """Conductivity matrix and nodal volumes of linear tets, SI."""
    import scipy.sparse as sp
    a = p[t[:, 1:4]] - p[t[:, :1]]
    det = np.linalg.det(a)
    inv = np.linalg.inv(a)
    g = np.concatenate([-inv.sum(axis=2, keepdims=True), inv], axis=2)              # grad N: (e, 3, 4)
    v = np.abs(det) / 6
    ke = k * np.einsum("eia,eib,e->eab", g, g, v)
    i, j = np.repeat(t, 4, axis=1).ravel(), np.tile(t, (1, 4)).ravel()
    return sp.csr_matrix((ke.ravel(), (i, j)), shape=(len(p),) * 2), v


def film(p, tris, n):
    """Consistent matrix of a convecting surface with h = 1, and its load vector."""
    import scipy.sparse as sp
    ar = np.linalg.norm(np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]]), axis=1) / 2
    me = ar[:, None, None] / 12 * (np.ones((3, 3)) + np.eye(3))
    i, j = np.repeat(tris, 3, axis=1).ravel(), np.tile(tris, (1, 3)).ravel()
    f = np.bincount(tris.ravel(), np.repeat(ar / 3, 3), n)
    return sp.csr_matrix((me.ravel(), (i, j)), shape=(n, n)), f, ar.sum()


def heatsink(q=18.0, h=12.0, k=167.0, amb=25.0):
    from scipy.sparse.linalg import spsolve
    for size in (2.5, 1.5, 1.0):
        p, t, faces = mesh("heatsink.step", size, order=1)
        p = p / 1000
        a, _ = tet4_heat(p, t, k)
        pad = np.concatenate([f for b, f in faces.values() if b[5] < -0.99])
        air = np.concatenate([f for b, f in faces.values() if b[5] > -0.99])
        m, fa, area = film(p, air, len(p))
        _, fp, ap = film(p, pad, len(p))
        x = spsolve((a + h * m).tocsc(), q / ap * fp)
        print(f"  S3 {size} mm: {len(p)} nodes, exposed {area * 1e6:.1f} mm2, max {amb + x.max():.3f} C, min {amb + x.min():.3f} C", flush=True)


def quench(h=1200.0, k=42.0, rho=7850.0, cp=500.0, t0=850.0, amb=40.0, t_end=30.0):
    """shaft.step cooling on every face: linear tets, Crank-Nicolson after two implicit steps."""
    import scipy.sparse as sp
    from scipy.sparse.linalg import splu
    for size, dt in ((3.0, 0.2), (2.0, 0.1), (1.5, 0.05)):
        p, t, faces = mesh("shaft.step", size, order=1)
        p = p / 1000
        a, v = tet4_heat(p, t, k)
        me = v[:, None, None] / 20 * (np.ones((4, 4)) + np.eye(4)) * rho * cp
        i, j = np.repeat(t, 4, axis=1).ravel(), np.tile(t, (1, 4)).ravel()
        c = sp.csr_matrix((me.ravel(), (i, j)), shape=(len(p),) * 2)
        m, _, _ = film(p, np.concatenate([f for _, f in faces.values()]), len(p))
        kk = a + h * m
        x = np.full(len(p), t0 - amb)
        be, cn = splu((c / (dt / 4) + kk).tocsc()), splu((c / dt + kk / 2).tocsc())
        for _ in range(8):                                             # two steps of dt, in quarters
            x = be.solve(c @ x / (dt / 4))
        for _ in range(round(t_end / dt) - 2):
            x = cn.solve((c / dt - kk / 2) @ x)
        print(f"  S4 {size} mm, dt {dt}: {len(p)} nodes, after {t_end:.0f} s max {amb + x.max():.2f} C, min {amb + x.min():.2f} C", flush=True)


CASES = {"S1": crank_mechanism, "S2": shaft_stress, "S3": heatsink, "S4": quench, "S6": strap, "S10": lever, "S12": ridged_guide}

if __name__ == "__main__":
    for name in sys.argv[1:] or CASES:
        print(name, (CASES[name].__doc__ or "").strip().split("\n")[0])
        CASES[name]()
