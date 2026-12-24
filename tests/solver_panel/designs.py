"""Re-analyses a design an agent submitted, for the hard tasks that ask for one. Never mounted for an agent.

grade.py calls the function a task's ``design`` check names, with the answer and the workspace. Each
returns (failures, what it measured). The limits live in tasks.yaml. No AnkusDrive: these are models
written here, and references_hard.py checks each against a second method.

Canary: ankusdrive-solver-panel-2f6b8d14-91c7-4a53-b1e0-6d7c3a90f58e
"""
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
MU0 = 4e-7 * math.pi


def value(answer, key, lo=None, hi=None):
    """A finite number from the answer, or ValueError with words for the report."""
    v = answer.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{key} = {v!r} is not a number")
    if (lo is not None and v < lo - 1e-9) or (hi is not None and v > hi + 1e-9):
        raise ValueError(f"{key} = {v:g} is outside {lo:g} to {hi:g}")
    return float(v)


def over(fails, what, got, limit, slack=0.0):
    """``slack`` is the grader's allowance for two honest solvers disagreeing."""
    if got > limit * (1 + slack):
        fails.append(f"{what} {got:.5g} is over {limit:g}")


def under(fails, what, got, limit, slack=0.0):
    if got < limit * (1 - slack):
        fails.append(f"{what} {got:.5g} is under {limit:g}")


def claim(fails, answer, key, got, tol):
    """The agent's own prediction for its design must agree with the re-analysis."""
    v = value(answer, key)
    if abs(v - got) > tol * abs(got):
        fails.append(f"{key} = {v:g}, but the re-analysis gives {got:.5g}")


def one_solid(path):
    import cadquery as cq
    if not path.is_file():
        raise ValueError(f"no {path.name}")
    if path.stat().st_size > 20_000_000:
        raise ValueError(f"{path.name} is over 20 MB")
    solids = cq.importers.importStep(str(path)).solids().vals()
    if len(solids) != 1 or not solids[0].isValid():
        raise ValueError(f"{path.name} holds {len(solids)} solids; one valid solid is wanted")
    return solids[0]


# --- H2: a rotor balanced by drilling its two rims ------------------------------------

def unbalance(solid, planes, rho):
    """The unbalance vector (g mm, x and y) in each of two planes, about the Z axis."""
    import cadquery as cq
    v, c, i = solid.Volume(), cq.Shape.centerOfMass(solid), cq.Shape.matrixOfInertia(solid)
    s = np.array([v * c.x, v * c.y]) * rho * 1e-6                                   # kg/m^3 mm^4 to g mm
    t = np.array([v * c.x * c.z - i[0][2], v * c.y * c.z - i[1][2]]) * rho * 1e-6   # products of inertia
    z1, z2 = planes
    u2 = (t - z1 * s) / (z2 - z1)
    return s - u2, u2


def balance(answer, ws, spec):
    import cadquery as cq

    from fixtures import RIMS
    fails, r = [], RIMS
    new, old = one_solid(ws / "balanced.step"), cq.importers.importStep(str(HERE / "fixtures" / "rotor.step")).solids().val()
    added = new.cut(old)
    if added.Volume() > 1.0:
        fails.append(f"{added.Volume():.0f} mm^3 of material was added")
    cuts = [s for s in old.cut(new).Solids() if s.Volume() > 0.5]
    u = [float(np.linalg.norm(x)) for x in unbalance(new, r["z"], r["rho"])]
    for k, x in enumerate(u):
        over(fails, f"unbalance in plane {k + 1}, g mm:", x, spec["max_g_mm"])
    taps = [cq.Workplane("XY", origin=(r["r_tap"] * math.cos(math.radians(a)), r["r_tap"] * math.sin(math.radians(a)), z - r["t"]))
            .circle(r["d_tap"] / 2).extrude(2 * r["t"]).val() for k, z in enumerate(r["z"]) for a in r["taps"][k]]
    for n, s in enumerate(cuts, 1):
        c = cq.Shape.centerOfMass(s)
        a, z = math.atan2(c.y, c.x), min(r["z"], key=lambda q: abs(q - c.z))
        if abs(c.z - z) > 0.1:
            fails.append(f"hole {n} is centred at z = {c.z:.2f}, not in a rim's middle plane")
            continue
        def drill(d, depth):
            p = cq.Plane(origin=((r["R"] - depth) * math.cos(a), (r["R"] - depth) * math.sin(a), z), normal=(math.cos(a), math.sin(a), 0))
            return cq.Workplane(p).circle(d / 2).extrude(depth + 5).val()
        if s.cut(drill(spec["drill"] + 0.1, spec["max_depth"] + 0.05)).Volume() > 0.01 * s.Volume():
            fails.append(f"hole {n} is not a radial {spec['drill']:g} mm hole at most {spec['max_depth']:g} mm deep")
        # and the other way about: a drill 0.1 under size, sent as deep as this piece goes, finds nothing left to cut
        depth = r["R"] - min(p.x * math.cos(a) + p.y * math.sin(a) for p in s.tessellate(0.01, 0.1)[0])
        if depth > 0.1 and new.intersect(drill(spec["drill"] - 0.1, depth - 0.05)).Volume() > 0.01 * s.Volume():
            fails.append(f"hole {n} is not {spec['drill']:g} mm in diameter with a flat bottom")
        if min(s.distance(t) for t in taps) < spec["to_tapped"] - 0.03:
            fails.append(f"hole {n} leaves under {spec['to_tapped']:g} mm to a tapped hole")
        if any(s.distance(q) < spec["apart"] - 0.03 for q in cuts[n:]):
            fails.append(f"hole {n} is under {spec['apart']:g} mm from another")
    if not cuts:
        fails.append("no material was removed")
    if (said := value(answer, "holes")) != len(cuts):
        fails.append(f"holes = {said:g}, but {len(cuts)} were drilled")
    return fails, {"unbalance_g_mm": u, "holes": len(cuts)}


# --- H5: a pot electromagnet with a saturating core -----------------------------------

BH = np.array([[0, 0], [100, .20], [200, .55], [300, .85], [500, 1.13], [800, 1.32], [1500, 1.48], [3000, 1.58], [6000, 1.69],
               [12000, 1.82], [25000, 1.98], [50000, 2.12], [100000, 2.24]], float)
POT = dict(R=25.0, H=30.0, gap=0.4, bobbin=1.0, fill=0.55, rho=2.1e-8)


def _h_of_b(b, mu_r=None):
    """H and dH/dB: straight lines between the table's points, slope mu0 past its end."""
    if mu_r:
        return b / (MU0 * mu_r), np.full_like(b, 1 / (MU0 * mu_r))
    hh, bb = BH.T
    k = np.clip(np.searchsorted(bb, b, side="right") - 1, 0, len(bb) - 2)
    slope = (hh[k + 1] - hh[k]) / (bb[k + 1] - bb[k])
    past = b > bb[-1]
    return np.where(past, hh[-1] + (b - bb[-1]) / MU0, hh[k] + slope * (b - bb[k])), np.where(past, 1 / MU0, slope)


def _lines(points, size):
    out = [min(points)]
    pts = sorted(set(points))
    for a, b in zip(pts[:-1], pts[1:]):
        out += list(np.linspace(a, b, max(1, math.ceil((b - a) / size((a + b) / 2) - 1e-9)) + 1)[1:])
    return np.array(out)


def pot_loss(r1, r2, tb, ni):
    """Copper loss, W, of a coil filling the window less the bobbin."""
    p = POT
    a = (r2 - r1 - 2 * p["bobbin"]) * (p["H"] - tb - 2 * p["bobbin"])
    return p["rho"] * ni ** 2 * math.pi * (r1 + r2) * 1e-3 / (p["fill"] * a * 1e-6)


def pot_force(r1, r2, tb, ta, ni, k=1.0, mu_r=None):
    """Pull, N. Axisymmetric magnetostatics by bilinear finite elements for u = r A in (r^2, z), where a
    uniform field is exact, with Newton on the B-H table. Force from Maxwell's stress averaged through the gap."""
    import scipy.sparse as sp
    from scipy.sparse.linalg import splu
    R, H, g, ins, far = POT["R"], POT["H"], POT["gap"], POT["bobbin"], 70.0
    top = H + g + ta
    rl = _lines([0, r1, r1 + ins, r2 - ins, r2, R, R + 1, R + 4, R + 15, R + far],
                lambda x: k * (.7 if x < R + 1 else 1.2 if x < R + 4 else 2.5 if x < R + 15 else 8))
    rl = np.unique(np.round(np.concatenate([rl] + [e + s * np.arange(.1, .8, .1 * k) for e in (r1, r2, R) for s in (-1, 1)]), 6))
    zl = _lines([-far, -15, -3, 0, tb, tb + ins, H - ins, H - 1.5, H, H + g, H + g + 1.5, top, top + 3, top + 15, top + far],
                lambda x: k * (g / 3 if H < x < H + g else .5 if H - 1.5 < x < H + g + 1.5 else 1. if -3 < x < top + 3 else 2.5 if -15 < x < top + 15 else 8))
    s, z = (rl * 1e-3) ** 2, zl * 1e-3
    ns, nz, hs, hz = len(s), len(z), np.diff(s), np.diff(z)
    i, j = (x.ravel() for x in np.meshgrid(np.arange(ns - 1), np.arange(nz - 1), indexing="ij"))
    dof = np.stack([i * nz + j, (i + 1) * nz + j, (i + 1) * nz + j + 1, i * nz + j + 1], 1)
    rc, zc, n = (rl[i] + rl[i + 1]) / 2, (zl[j] + zl[j + 1]) / 2, ns * nz
    steel = ((zc > 0) & (zc < H) & (rc < R) & ~((zc > tb) & (rc > r1) & (rc < r2))) | ((zc > H + g) & (zc < top) & (rc < R))
    coil = (zc > tb + ins) & (zc < H - ins) & (rc > r1 + ins) & (rc < r2 - ins)
    jc = ni / ((r2 - r1 - 2 * ins) * (H - tb - 2 * ins) * 1e-6)
    pts = [(.5 + a / 2 / math.sqrt(3), .5 + b / 2 / math.sqrt(3)) for a in (-1, 1) for b in (-1, 1)]
    w, f, u = hs[i] * hz[j] / 4, np.zeros(n), np.zeros(n)
    edge = np.zeros((ns, nz), bool)
    edge[[0, -1]] = edge[:, [0, -1]] = True
    free = np.flatnonzero(~edge.ravel())
    grads = []
    for x, y in pts:
        sg = s[i] + x * hs[i]
        np.add.at(f, dof, (np.where(coil, jc, 0) * w * math.pi / np.sqrt(sg))[:, None] * np.array([(1 - x) * (1 - y), x * (1 - y), x * y, (1 - x) * y]))
        grads.append((sg, np.array([-(1 - y), 1 - y, y, -y]) / hs[i][:, None], np.array([-(1 - x), -x, x, 1 - x]) / hz[j][:, None]))
    rows, cols = np.repeat(dof, 4, 1).ravel(), np.tile(dof, (1, 4)).ravel()

    def assemble(u):
        ke, r = np.zeros((len(i), 4, 4)), np.zeros(n)
        for sg, ds, dz in grads:
            us, uz = (ds * u[dof]).sum(1), (dz * u[dof]).sum(1)
            b = np.sqrt(4 * us ** 2 + uz ** 2 / sg)
            h, dh = _h_of_b(b, mu_r)
            h, dh = np.where(steel, h, b / MU0), np.where(steel, dh, 1 / MU0)
            nu = np.where(b > 1e-12, h / np.maximum(b, 1e-12), dh)
            g1, c = 4 * us[:, None] * ds + (uz / sg)[:, None] * dz, math.pi * w
            np.add.at(r, dof, (c * nu)[:, None] * g1)
            ke += (c * nu)[:, None, None] * (4 * ds[:, :, None] * ds[:, None, :] + dz[:, :, None] * dz[:, None, :] / sg[:, None, None])
            ke += (c * np.where(b > 1e-9, (dh - nu) / np.maximum(b, 1e-9) ** 2, 0))[:, None, None] * g1[:, :, None] * g1[:, None, :]
        return ke, r
    size = np.linalg.norm(f)
    for ramp in (.3, .6, 1.):
        for _ in range(80):
            ke, r = assemble(u)
            res = (ramp * f - r)[free]
            if np.linalg.norm(res) < 1e-8 * size:
                break
            du = splu(sp.csr_matrix((ke.ravel(), (rows, cols)), shape=(n, n))[free][:, free].tocsc()).solve(res)
            a = 1.0
            while a > .02:
                v = u.copy()
                v[free] += a * du
                if np.linalg.norm((ramp * f - assemble(v)[1])[free]) < np.linalg.norm(res):
                    break
                a /= 2
            u = v
        else:
            raise RuntimeError("the magnet's field did not converge")
    gap = (zc > H) & (zc < H + g)
    pull = 0.0
    for sg, ds, dz in grads:
        us, uz = (ds * u[dof]).sum(1), (dz * u[dof]).sum(1)
        pull += (math.pi * w * gap * (4 * us ** 2 - uz ** 2 / sg) / 2 / MU0).sum() / (g * 1e-3)
    return float(pull)


def magnet(answer, ws, spec):
    fails, p = [], POT
    r1, r2 = value(answer, "core_radius_mm", 2, 22), value(answer, "window_radius_mm", 5, 24.5)
    tb, ta = value(answer, "back_mm", 1, 26), value(answer, "armature_mm", 1, 20)
    ni = value(answer, "ampere_turns", 10, 20000)
    if r2 - r1 < 2 * p["bobbin"] + 0.5 or p["H"] - tb < 2 * p["bobbin"] + 0.5:
        return ["the coil has no room"], {}
    pull, loss = pot_force(r1, r2, tb, ta, ni), pot_loss(r1, r2, tb, ni)
    steel = math.pi * (p["R"] ** 2 * (p["H"] + ta) - (r2 ** 2 - r1 ** 2) * (p["H"] - tb)) * 7.85e-3
    under(fails, "pull, N:", pull, spec["min_pull_n"], 0.01)
    over(fails, "copper loss, W:", loss, spec["max_loss_w"], 0.003)
    over(fails, "steel, g:", steel, spec["max_steel_g"], 0.003)
    claim(fails, answer, "pull_n", pull, 0.04)
    return fails, {"pull_n": pull, "loss_w": loss, "steel_g": steel}


# --- H6: three busbars in a metal duct ------------------------------------------------

DUCT = dict(bx=160.0, by=130.0, t=4.0, rho_cu=2.1e-8, rho_al=3.2e-8, amps=1500.0, hz=400.0)


def bus_loss(width, height, pitch, d_bar=1.0, d_duct=1.0):
    """W/m in bars A, B, C and in the duct: every conductor cut into filaments that share current through
    their resistance and mutual inductance (log of distance), the duct carrying no net current."""
    p, parts = DUCT, []

    def block(x0, x1, y0, y1, d, body, rho):
        nx, ny = max(2, round((x1 - x0) / d)), max(1, round((y1 - y0) / d))
        a, b = (x1 - x0) / nx, (y1 - y0) / ny
        x, y = np.meshgrid(x0 + a * (np.arange(nx) + .5), y0 + b * (np.arange(ny) + .5))
        parts.append(np.stack([x.ravel(), y.ravel()] + [np.full(x.size, q) for q in (a, b, body, rho)]))
    for k in range(3):
        c = (k - 1) * pitch
        block(c - width / 2, c + width / 2, -height / 2, height / 2, min(d_bar, width / 4), k, p["rho_cu"])
    x, y, t = p["bx"] / 2, p["by"] / 2, p["t"]
    for q in ((-x - t, x + t, y, y + t), (-x - t, x + t, -y - t, -y), (-x - t, -x, -y, y), (x, x + t, -y, y)):
        block(*q, 2 * d_duct, 3, p["rho_al"])
    x, y, a, b, body, rho = np.concatenate(parts, 1)
    dist = np.hypot(x[:, None] - x, y[:, None] - y)
    np.fill_diagonal(dist, 0.2235 * (a + b))                       # a rectangle's own mean distance
    r = rho / (a * b * 1e-6)
    z = -1j * p["hz"] * MU0 * np.log(dist * 1e-3)
    z[np.diag_indices(len(x))] += r
    of = np.stack([body == k for k in range(4)], 1).astype(float)
    y1 = np.linalg.solve(z, of.astype(complex))
    turn = np.exp(-2j * math.pi / 3)
    amps = y1 @ np.linalg.solve(of.T @ y1, p["amps"] * np.array([1, turn, turn ** 2, 0]))
    return [float(v) for v in of.T @ (np.abs(amps) ** 2 * r)]


def busbars(answer, ws, spec):
    fails, p = [], DUCT
    w, h, pitch = value(answer, "bar_width_mm", 1, 40), value(answer, "bar_height_mm", 5, 130), value(answer, "pitch_mm", 2, 80)
    under(fails, "gap between bars, mm:", pitch - w + 1e-6, spec["min_gap_mm"])
    under(fails, "clearance to the duct, mm:", min(p["by"] / 2 - h / 2, p["bx"] / 2 - pitch - w / 2) + 1e-6, spec["min_side_mm"])
    kg = 3 * w * h * 8.96e-3
    over(fails, "copper, kg/m:", kg, spec["max_copper_kg_m"], 0.002)
    if fails:
        return fails, {"copper_kg_m": kg}
    *bars, duct = bus_loss(w, h, pitch, .7, .7)
    over(fails, "hottest bar, W/m:", max(bars), spec["max_bar_w_m"], 0.01)
    over(fails, "duct, W/m:", duct, spec["max_duct_w_m"], 0.02)
    claim(fails, answer, "hottest_bar_w_m", max(bars), 0.03)
    return fails, {"bars_w_m": bars, "duct_w_m": duct, "copper_kg_m": kg}


# --- H12: an overhung wheel on two bearings that are softer one way than the other ----

SPINDLE = dict(e=206e9, g=79.2e9, rho=7850.0, wheel_d=0.180, wheel_t=0.016, tail=0.020, over=0.055, kx=5e7, ky=9e7)


def wheel():
    """kg and kg m^2: mass, polar and diametral inertia of the solid steel wheel."""
    p = SPINDLE
    m = p["rho"] * math.pi * p["wheel_d"] ** 2 / 4 * p["wheel_t"]
    return m, m * p["wheel_d"] ** 2 / 8, m * (3 * p["wheel_d"] ** 2 / 4 + p["wheel_t"] ** 2) / 12


def tube_shear(d, bore):
    """Timoshenko's shear factor for a round tube (Hutchinson, J. Appl. Mech. 68, 2001). A tube is much softer in
    shear than a bar: 0.93 solid, 0.58 for these walls, which is what solid elements give (references_hard.py H12)."""
    nu, b = SPINDLE["e"] / 2 / SPINDLE["g"] - 1, (bore / d) ** 2
    return 6 * (1 + b) ** 2 * (1 + nu) ** 2 / (7 + 34 * b + 7 * b * b + nu * (12 + 48 * b + 12 * b * b) + nu * nu * (4 + 16 * b + 4 * b * b))


def criticals(d, bore, span, n=8, forward_only=False, shear=None):
    """rpm, ascending: the speeds at which unbalance is in step with a natural whirl. Timoshenko beam
    elements with rotary inertia and gyroscopic moments, mm in. With unlike stiffness in X and Y,
    unbalance drives the backward whirls as well as the forward ones, so all of them count."""
    from scipy.linalg import eigh
    p, d, bore, span = SPINDLE, d / 1e3, bore / 1e3, span / 1e3
    shear = shear or tube_shear(d, bore)
    area, inertia = math.pi * (d ** 2 - bore ** 2) / 4, math.pi * (d ** 4 - bore ** 4) / 64
    b1, b2 = p["tail"], p["tail"] + span
    x = np.unique(np.round(np.concatenate([np.linspace(0, b1, 3), np.linspace(b1, b2, 2 * n + 1), np.linspace(b2, b2 + p["over"], n + 1)]), 12))
    size = 2 * len(x)
    k, m, g = np.zeros((3, size, size))
    for i, h in enumerate(np.diff(x)):
        q, f = slice(2 * i, 2 * i + 4), 12 * p["e"] * inertia / (shear * p["g"] * area * h * h)
        k[q, q] += p["e"] * inertia / ((1 + f) * h ** 3) * np.array(
            [[12, 6 * h, -12, 6 * h], [6 * h, (4 + f) * h * h, -6 * h, (2 - f) * h * h], [-12, -6 * h, 12, -6 * h], [6 * h, (2 - f) * h * h, -6 * h, (4 + f) * h * h]])
        m[q, q] += p["rho"] * area * h / 420 * np.array(
            [[156, 22 * h, 54, -13 * h], [22 * h, 4 * h * h, 13 * h, -3 * h * h], [54, 13 * h, 156, -22 * h], [-13 * h, -3 * h * h, -22 * h, 4 * h * h]])
        tilt = p["rho"] * inertia / (30 * h) * np.array([[36, 3 * h, -36, 3 * h], [3 * h, 4 * h * h, -3 * h, -h * h], [-36, -3 * h, 36, -3 * h], [3 * h, -h * h, -3 * h, 4 * h * h]])
        m[q, q] += tilt
        g[q, q] += 2 * tilt
    mass, polar, across = wheel()
    m[-2, -2] += mass
    m[-1, -1] += across
    g[-1, -1] += polar
    kx, ky = k.copy(), k.copy()
    for b in (b1, b2):
        j = 2 * int(np.argmin(np.abs(x - b)))
        kx[j, j] += p["kx"] if not forward_only else (p["kx"] + p["ky"]) / 2
        ky[j, j] += p["ky"] if not forward_only else (p["kx"] + p["ky"]) / 2
    if forward_only:
        lam = eigh(m - g, kx, eigvals_only=True)
    else:
        o = np.zeros_like(k)
        lam = eigh(np.block([[m, -1j * g], [1j * g, m]]), np.block([[kx, o], [o, ky]]), eigvals_only=True)
    return [float(v) for v in np.sort(1 / np.sqrt(lam[lam > 1e-14]))[:4] * 30 / math.pi]


def spindle(answer, ws, spec):
    fails, p = [], SPINDLE
    d, bore = value(answer, "shaft_mm", 10, spec["max_shaft_mm"]), value(answer, "bore_mm", 0, 40)
    span = value(answer, "span_mm", *spec["span_mm"])
    if (d - bore) / 2 < spec["min_wall_mm"] - 1e-6:
        return [f"a {(d - bore) / 2:.2f} mm wall"], {}
    kg = p["rho"] * math.pi / 4 * (d ** 2 - bore ** 2) * 1e-6 * (span / 1e3 + p["tail"] + p["over"])
    first = criticals(d, bore, span)[0]
    over(fails, "shaft, kg:", kg, spec["max_shaft_kg"], 0.002)
    under(fails, "first critical speed, rpm:", first, spec["min_critical_rpm"], 0.0025)    # Cowper's shear factor for a tube is 0.13 % off
    claim(fails, answer, "first_critical_rpm", first, 0.03)
    return fails, {"first_critical_rpm": first, "shaft_kg": kg}


# --- H9: a bracket, from its STEP file ------------------------------------------------

def tets(shape_file, size, curved=20, smallest=None):
    """Second-order tetrahedra of a STEP file: points, tets in gmsh's order, {face: (its box, triangles)}."""
    import gmsh
    gmsh.initialize()
    try:
        for k, v in (("General.Terminal", 0), ("Mesh.MeshSizeMax", size), ("Mesh.MeshSizeMin", smallest or size / 8),
                     ("Mesh.MeshSizeFromCurvature", curved), ("Mesh.ElementOrder", 2), ("Mesh.HighOrderOptimize", 1)):
            gmsh.option.setNumber(k, v)
        gmsh.model.occ.importShapes(str(shape_file))
        gmsh.model.occ.synchronize()
        gmsh.model.mesh.generate(3)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        pos = np.full(int(tags.max()) + 1, -1)
        pos[tags.astype(int)] = np.arange(len(tags))
        t = pos[gmsh.model.mesh.getElementsByType(11)[1].astype(int)].reshape(-1, 10)
        faces = {n: (gmsh.model.getType(2, n), pos[gmsh.model.mesh.getElementsByType(9, n)[1].astype(int)].reshape(-1, 6))
                 for _, n in gmsh.model.getEntities(2)}
        return xyz.reshape(-1, 3), t, faces
    finally:
        gmsh.finalize()


def ccx_solid(p, t, e, nu, fixed, cases, timeout=600):
    """Linear statics in CalculiX: per case, (displacements, von Mises) at the nodes. ``cases`` = nodal forces."""
    lines = ["*NODE,NSET=ALL"] + [f"{i + 1},{x:.9g},{y:.9g},{z:.9g}" for i, (x, y, z) in enumerate(p)] + ["*ELEMENT,TYPE=C3D10,ELSET=E"]
    for i, el in enumerate(t[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]] + 1):
        lines += [f"{i + 1}," + ",".join(map(str, el[:7])) + ",", ",".join(map(str, el[7:]))]
    lines += ["*NSET,NSET=FIX"] + [str(i + 1) for i in fixed]
    lines += ["*MATERIAL,NAME=M", "*ELASTIC", f"{e},{nu}", "*SOLID SECTION,ELSET=E,MATERIAL=M", "*BOUNDARY", "FIX,1,3"]
    for f in cases:
        lines += ["*STEP", "*STATIC", "*CLOAD,OP=NEW"]
        lines += [f"{i + 1},{k + 1},{f[i, k]:.9g}" for i, k in zip(*np.nonzero(f))]
        lines += ["*NODE FILE", "U", "*EL FILE", "S", "*END STEP"]
    with tempfile.TemporaryDirectory() as d:
        Path(d, "a.inp").write_text("\n".join(lines) + "\n", encoding="ascii")
        r = subprocess.run(["ccx", "a"], cwd=d, capture_output=True, text=True, timeout=timeout)
        out = frd_steps(Path(d, "a.frd"))
    if len(out) != len(cases):
        raise RuntimeError("ccx: " + r.stdout[-600:])
    found = []
    for s in out:
        u, q = (np.array([s[k][i + 1] for i in range(len(p))]) for k in ("DISP", "STRESS"))
        x, y, z, xy, yz, zx = q[:, :6].T
        found.append((u[:, :3], np.sqrt(.5 * ((x - y) ** 2 + (y - z) ** 2 + (z - x) ** 2) + 3 * (xy ** 2 + yz ** 2 + zx ** 2))))
    return found


def frd_steps(path):
    """A CalculiX result file as one {block name: {node: values}} per step."""
    steps, block = [], None
    for ln in path.read_text(encoding="ascii", errors="replace").splitlines() if path.is_file() else []:
        if ln.startswith(" -4"):
            name = ln.split()[1]
            if name == "DISP":
                steps.append({})
            block = steps[-1].setdefault(name, {})
        elif ln.startswith(" -3"):
            block = None
        elif block is not None and ln.startswith(" -1"):
            block[int(ln[3:13])] = [float(ln[13 + 12 * i:25 + 12 * i]) for i in range((len(ln) - 13) // 12)]
    return steps


BRACKET = dict(e=71700.0, nu=0.33, rho=2.81e-3, pin=(110.0, 20.0), pin_d=16.0, lug=24.0, holes=[(y, z) for y in (-25, 25) for z in (-25, 25)],
               hole_d=9.0, plate=(6.0, 10.0), head_d=18.0, pipe=(55.0, -5.0), pipe_d=54.0, box=((0, 130), (-45, 45), (-40, 65)),
               cases=[(0, 0, -5000.0), (0, 1500.0, 0)])


def on_cylinder(p, tri, axis, centre, d):
    """Do all of a face's nodes lie on this cylinder? axis 0 = X, 1 = Y."""
    q = np.delete(p[tri.ravel()], axis, 1) - np.asarray(centre)
    return len(q) and np.abs(np.hypot(*q.T) - d / 2).max() < 0.02


def tri_area(p, tri):
    a, b, c = p[tri[:, 0]], p[tri[:, 1]], p[tri[:, 2]]
    return np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2


def far_from_holes(p, holes, near=6.0):
    """Which points are over ``near`` from every bolt hole's edge. A hole ends where its surface does: beside a bolt
    head, in front of the plate, nothing is let off. ``holes`` = points on each hole's surface."""
    out = np.ones(len(p), bool)
    for q in holes:
        x0, x1 = q[:, 0].min(), q[:, 0].max()
        centre = min(BRACKET["holes"], key=lambda h: np.hypot(*(q[:, 1:].mean(0) - h)))
        off = np.maximum(np.hypot(*(p[:, 1:] - centre).T) - BRACKET["hole_d"] / 2, 0)
        out &= np.hypot(off, np.maximum(np.maximum(x0 - p[:, 0], p[:, 0] - x1), 0)) > near
    return out


def bracket_fea(step, size=3.5):
    """Displacement of the pin bore's mean, and the largest von Mises stress, per load case."""
    b = BRACKET
    p, t, faces = tets(step, size)
    bore = np.concatenate([tri for _, tri in faces.values() if on_cylinder(p, tri, 1, b["pin"], b["pin_d"])] or [np.zeros((0, 6), int)])
    fixed = [tri for _, tri in faces.values() if any(on_cylinder(p, tri, 0, h, b["hole_d"]) for h in b["holes"])]
    area = tri_area(p, bore)
    if not len(bore) or abs(area.sum() / (math.pi * b["pin_d"] * b["lug"]) - 1) > 0.03 or len(fixed) < 4:
        raise ValueError("the pin bore or the mounting holes are not where they were asked for")
    w = np.zeros(len(p))                                           # uniform traction: a quadratic triangle's middles carry it
    np.add.at(w, bore[:, 3:], (area / 3)[:, None])
    w /= w.sum()
    away = far_from_holes(p, [p[np.unique(tri)] for tri in fixed])
    res = ccx_solid(p, t, b["e"], b["nu"], np.unique(np.concatenate(fixed)), [np.outer(w, c) for c in b["cases"]])
    return [(float(np.linalg.norm(w @ u)), float(vm[away].max()), p[away][vm[away].argmax()].round(1).tolist()) for u, vm in res], len(p)


def bracket(answer, ws, spec):
    import cadquery as cq
    b, fails = BRACKET, []
    s = one_solid(ws / "bracket.step")
    bb = s.BoundingBox()
    for (lo, hi), a, c, n in zip(b["box"], (bb.xmin, bb.ymin, bb.zmin), (bb.xmax, bb.ymax, bb.zmax), "XYZ"):
        if a < lo - 0.02 or c > hi + 0.02:
            fails.append(f"it reaches {a:.2f} to {c:.2f} in {n}, outside {lo} to {hi}")
    round_x = lambda yz, d, x0, x1: cq.Workplane("YZ", origin=(x0, 0, 0)).center(*yz).circle(d / 2).extrude(x1 - x0).val()  # noqa: E731
    round_y = lambda xz, d, w: cq.Workplane("XZ", origin=(xz[0], w / 2, xz[1])).circle(d / 2).extrude(w).val()  # noqa: E731
    clear = [("the pipe's space", round_y(b["pipe"], b["pipe_d"], 100)), ("the pin", round_y(b["pin"], b["pin_d"], 100)),
             ("the space beside the lug", round_y(b["pin"], 30, 100).cut(round_y(b["pin"], 40, b["lug"])))]
    clear += [("a bolt", round_x(h, b["hole_d"], -1, 131)) for h in b["holes"]]
    clear += [("a bolt head's space", round_x(h, b["head_d"], b["plate"][1], 131)) for h in b["holes"]]
    for what, body in clear:
        v = s.intersect(body).Volume()
        if v > 1.0:
            fails.append(f"{v:.0f} mm^3 of it is in {what}")
    for h in b["holes"]:
        ring = round_x(h, b["head_d"] - 2, 0, b["plate"][0]).cut(round_x(h, b["hole_d"], -1, 20))
        if s.intersect(ring).Volume() < 0.98 * ring.Volume():
            fails.append(f"no 6 mm plate around the hole at {h}")
    grams = s.Volume() * b["rho"]
    over(fails, "mass, g:", grams, spec["max_mass_g"], 0.002)
    claim(fails, answer, "mass_g", grams, 0.01)
    if fails:
        return fails, {"mass_g": grams}
    found, nodes = bracket_fea(ws / "bracket.step")
    for n, (move, stress, at), limit in zip("AB", found, spec["max_move_mm"]):
        over(fails, f"case {n}: pin moves, mm:", move, limit, 0.02)
        over(fails, f"case {n}: stress at {at}, MPa:", stress, spec["max_stress_mpa"], 0.03)
    return fails, {"mass_g": grams, "cases": found, "nodes": nodes}


CHECKS = {"balance": balance, "magnet": magnet, "busbars": busbars, "spindle": spindle, "bracket": bracket}
