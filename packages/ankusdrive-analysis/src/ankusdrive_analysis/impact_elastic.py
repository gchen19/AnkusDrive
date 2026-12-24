"""Elastic drop solver: a meshed part against a rigid floor, one matrix factorisation.

CalculiX re-solves a nonlinear contact problem every increment, minutes for a small part.
An elastic part in a drop is linear except for two things: where it touches, and that it
turns as a whole. So the stiffness is written in a frame that turns with the part,
``f = R K (R^T x - X)``. With a lumped mass the implicit matrix ``M/(b dt^2) + K`` is then the
same at every step whatever R is, and it is factorised once. The floor is a penalty on the
surface nodes, solved implicitly; its stiffness is set from that same matrix
so the contact layer stays stiffer than a layer of elements and a few back-substitutions
find the force.

Time integration is generalised-alpha with mild damping of what the mesh cannot resolve. The run
ends when the part has left the floor, not at a guessed duration.

Needs numpy and scipy. Units: mm, tonne, s, MPa. Ten-node tets.
"""

from __future__ import annotations

import math

G0 = 9806.65
_GP_A, _GP_B = 0.5854101966249685, 0.1381966011250105


def _shape(np):
    """Shape functions and gradients of the ten-node tet at its four Gauss points."""
    pts = [[_GP_B] * 3] + [[_GP_A if j == i else _GP_B for j in range(3)] for i in range(3)]
    dl = np.array([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float)
    edges = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
    n, dn = np.zeros((4, 10)), np.zeros((4, 10, 3))
    for g, p in enumerate(pts):
        lam = np.array([1 - sum(p), *p])
        n[g, :4] = lam * (2 * lam - 1)
        dn[g, :4] = (4 * lam - 1)[:, None] * dl
        for k, (i, j) in enumerate(edges):
            n[g, 4 + k] = 4 * lam[i] * lam[j]
            dn[g, 4 + k] = 4 * (lam[i] * dl[j] + lam[j] * dl[i])
    return n, dn


def _extrapolate(np):
    """Gauss point values to the ten nodes (linear through the four points)."""
    inv = np.linalg.inv(np.array([[_GP_A if i == g else _GP_B for i in range(4)]
                                  for g in range(4)]))
    # Gauss point 0 is nearest corner 0, and so on: _shape lists them in that order
    corner = inv
    mids = [(corner[i] + corner[j]) / 2
            for i, j in ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))]
    return np.vstack([corner, mids])


def assemble(x, tets, e, nu, rho):
    """Sparse stiffness, lumped nodal mass (HRZ), and each element's gradient at the Gauss points."""
    import numpy as np
    import scipy.sparse as sp
    n, dn = _shape(np)
    lam, mu = e * nu / (1 + nu) / (1 - 2 * nu), e / 2 / (1 + nu)
    ne, nn = len(tets), len(x)
    ke = np.zeros((ne, 10, 3, 10, 3))
    me, vol, grads = np.zeros((ne, 10)), np.zeros(ne), []
    eye = np.eye(3)
    for g in range(4):
        jac = np.einsum("ni,enj->eij", dn[g], x[tets])
        det = np.linalg.det(jac)
        if (det <= 0).any() and (det >= 0).any():
            raise ValueError("the mesh has inverted elements; mesh it finer or with straight edges")
        b = np.einsum("eji,ni->enj", np.linalg.inv(jac), dn[g])
        w = np.abs(det) / 24
        bb = np.einsum("e,eni,emj->enimj", w, b, b, optimize=True)
        ke += lam * bb + mu * np.swapaxes(bb, 2, 4)
        ke += mu * np.einsum("e,enk,emk,ij->enimj", w, b, b, eye, optimize=True)
        me += w[:, None] * n[g] ** 2
        vol += w
        grads.append(b)
    me *= (rho * vol / me.sum(1))[:, None]
    dof = (tets[:, :, None] * 3 + np.arange(3)).reshape(ne, 30)
    k = sp.csc_matrix((ke.reshape(ne, -1).ravel(),
                       (np.repeat(dof, 30, 1).ravel(), np.tile(dof, (1, 30)).ravel())),
                      shape=(3 * nn, 3 * nn))
    return k, np.bincount(tets.ravel(), me.ravel(), nn), grads, float(vol.sum())


def _rotation(np, x, x0, mass):
    """The rotation that best carries the undeformed part onto x (mass-weighted)."""
    u, _, vt = np.linalg.svd((mass[:, None] * x).T @ x0)
    return u @ np.diag([1, 1, np.sign(np.linalg.det(u @ vt))]) @ vt


def _strikes(ts, fs, gap):
    """``[(start, end, impulse), ...]`` of each time the part is on the floor. A lift shorter than
    ``gap``, or than 15 % of the strike so far, is chatter within one strike."""
    out = []
    for i in range(1, len(ts)):
        if fs[i] > 0:
            push = float(fs[i] * (ts[i] - ts[i - 1]))
            if out and ts[i - 1] - out[-1][1] <= max(gap, 0.15 * (out[-1][1] - out[-1][0])):
                out[-1] = (out[-1][0], float(ts[i]), out[-1][2] + push)
            else:
                out.append((float(ts[i]), float(ts[i]), push))
    return out


def drop(x, tets, surface, *, youngs_mpa, poisson, density_kg_m3, velocity_m_s, direction,
         duration_s=None, gravity=True, frames=300, rho_inf=0.8, stiff=2.0, max_steps=40000,
         should_stop=None, history=False, grow=500):
    """Fly the part into a rigid floor and follow it until it leaves.

    ``x`` (n,3) mm, ``tets`` (m,10) node indices in CalculiX order, ``surface`` a list of
    (tet index, three corner nodes, three mid nodes) for the boundary faces. Returns headline
    numbers and ``force_history``."""
    import numpy as np
    from scipy.sparse import diags
    from scipy.sparse.linalg import splu

    x0 = np.asarray(x, float)
    tets = np.asarray(tets, int)
    d = np.asarray(direction, float) / np.linalg.norm(direction)
    e, nu, rho = float(youngs_mpa), float(poisson), density_kg_m3 * 1e-12
    v0 = velocity_m_s * 1e3
    kmat, mass, grads, vol = assemble(x0, tets, e, nu, rho)
    total = float(mass.sum())
    x0 = x0 - (mass @ x0) / total
    ext = float(np.ptp(x0 @ d))
    c = math.sqrt(e * (1 - nu) / (1 + nu) / (1 - 2 * nu) / rho)
    h = (6 * math.sqrt(2) * vol / len(tets)) ** (1 / 3)      # edge of the mean tet

    am = (2 * rho_inf - 1) / (rho_inf + 1)
    af = rho_inf / (rho_inf + 1)
    gam, beta = 0.5 - am + af, 0.25 * (1 - am + af) ** 2
    m3 = np.repeat(mass, 3)

    # the floor: a spring per surface node in proportion to the skin area it carries
    area = np.zeros(len(x0))
    for _, corner, mid in surface:
        a = np.linalg.norm(np.cross(x0[corner[1]] - x0[corner[0]], x0[corner[2]] - x0[corner[0]])) / 2
        area[list(corner)] += a / 30
        area[list(mid)] += a * 0.3
    skin = np.where(area > 0)[0]
    w = area[skin]

    def prepare(dt):
        """Factor the step matrix, and size the floor springs (N/mm per skin node) from it."""
        lu = splu((diags(m3 * (1 - am) / (beta * dt * dt)) + (1 - af) * kmat).tocsc(),
                  permc_spec="MMD_AT_PLUS_A", diag_pivot_thresh=0.0,
                  options={"SymmetricMode": True})
        q = np.random.default_rng(0).random(len(skin))
        for _ in range(12):
            full = np.zeros_like(x0)
            full[skin] = (w * q)[:, None] * d
            q = lu.solve(full.ravel()).reshape(-1, 3)[skin] @ d
            big = np.abs(q).max()
            q /= big
        return lu, stiff / big / (1 - af) * w

    # half an element per step, what the mesh can carry; and a plate landing flat is one wave there
    # and back, however large its elements
    dt = min(0.5 * h, ext / 20) / c
    lu, kn = prepare(dt)
    steps_at_dt = 0

    floor = (x0 @ d).max()
    pos, vel = x0.copy(), np.tile(d * v0, (len(x0), 1))
    acc = np.tile(d * (G0 if gravity else 0.0), (len(x0), 1))
    grav = mass[:, None] * d * (G0 if gravity else 0.0)
    fel = np.zeros_like(x0)

    def touch(p):
        return kn * np.maximum(p[skin] @ d - floor, 0.0)
    fc = touch(pos)
    ts, fs, t, first, last = [0.0], [0.0], 0.0, None, None
    limit = duration_s or math.inf
    ext_mat = _extrapolate(np)
    lam, mu = e * nu / (1 + nu) / (1 - 2 * nu), e / 2 / (1 + nu)
    count = np.bincount(tets.ravel(), minlength=len(x0))
    peak = {"vm": 0.0}
    away = {"vm": 0.0}
    hit = np.zeros(len(x0), bool)
    turn = 0.0
    energy0 = 0.5 * total * v0 ** 2
    every = 1

    def stress(p, rot):
        nonlocal turn
        ue = (p @ rot - x0)[tets]
        out = np.zeros((len(x0), 6))
        gp = []
        for b in grads:
            g = np.einsum("eni,enj->eij", ue, b)
            s = (g + np.swapaxes(g, 1, 2)) / 2
            turn = max(turn, float(np.abs(g - s).max()))
            tr = lam * np.trace(s, axis1=1, axis2=2)
            gp.append(np.stack([tr + 2 * mu * s[:, 0, 0], tr + 2 * mu * s[:, 1, 1],
                                tr + 2 * mu * s[:, 2, 2], 2 * mu * s[:, 0, 1],
                                2 * mu * s[:, 1, 2], 2 * mu * s[:, 0, 2]], 1))
        nodal = np.einsum("ng,gek->enk", ext_mat, np.array(gp))
        for k in range(6):
            out[:, k] = np.bincount(tets.ravel(), nodal[:, :, k].ravel(), len(x0)) / count
        a, b_, c_, q1, q2, q3 = out.T
        return np.sqrt(0.5 * ((a - b_) ** 2 + (b_ - c_) ** 2 + (c_ - a) ** 2)
                       + 3 * (q1 ** 2 + q2 ** 2 + q3 ** 2))

    kx0 = (1 - af) * (kmat @ x0.ravel()).reshape(-1, 3)
    solves = 0
    step, stopped = 0, "left the floor"
    frames_vm = []
    while True:
        pred = pos + dt * vel + dt * dt / 2 * acc
        rot = _rotation(np, pred, x0, mass)
        # generalised-alpha, unknown: the new position, in the turning frame
        base = pos + dt * vel + dt * dt * (0.5 - beta) * acc
        rhs = (mass[:, None] * ((1 - am) / (beta * dt * dt) * base - am * acc)
               + grav - af * fel) @ rot + kx0
        d_b = d @ rot
        contact = touch(pred)
        for it in range(20):                                 # the floor force, found implicitly
            full = rhs.copy()
            full[skin] -= ((1 - af) * contact + af * fc)[:, None] * d_b
            new = lu.solve(full.ravel()).reshape(-1, 3)
            miss = kn * np.maximum(new[skin] @ d_b - floor, 0.0) - contact
            size = np.abs(miss).sum()
            if size == 0 or size < 5e-3 * contact.sum():
                break
            contact = np.maximum(contact + miss * 2 / (2 + stiff), 0.0)
            solves += 1
        fel = (kmat @ (new - x0).ravel()).reshape(-1, 3) @ rot.T
        new = new @ rot.T
        a_new = (new - base) / (beta * dt * dt)
        vel = vel + dt * ((1 - gam) * acc + gam * a_new)
        pos, acc, fc = new, a_new, contact
        t += dt
        step += 1
        steps_at_dt += 1
        force = float(fc.sum())
        ts.append(t)
        fs.append(force)
        if force > 0:
            hit[skin[fc > 0]] = True
            first = t if first is None else first
            last = t
        if step % every == 0:
            vm = stress(pos, rot)
            frames_vm.append(t)
            i = int(vm.argmax())
            if vm[i] > peak["vm"]:
                peak = {"vm": float(vm[i]), "node": i, "t": t}
            far = np.where(hit, 0.0, vm)
            j = int(far.argmax())
            if far[j] > away["vm"]:
                away = {"vm": float(far[j]), "node": j, "t": t}
            if len(frames_vm) > 2 * frames:                  # contact is long: look less often
                every *= 2
                frames_vm = frames_vm[::2]
        if last is not None and steps_at_dt > grow and dt < limit / 400:
            # a long contact is bending, not a wave: longer steps still resolve it
            dt, steps_at_dt = 2 * dt, 0
            lu, kn = prepare(dt)
        if t >= limit:
            stopped = "duration_s reached"
            break
        if (duration_s is None and last is not None
                and t - last > max(0.15 * (last - first), 4 * ext / c)
                and float((mass @ vel) @ d) < 0):
            # a part still bending more than it has risen will slap down again: stay with it
            bend = (pos - (mass @ pos) / total) @ rot - x0
            if floor - (pos @ d).max() > np.abs(bend @ (d @ rot)).max():
                break
        if step >= max_steps:
            stopped = "step limit"
            break
        if should_stop and step % 50 == 0 and should_stop():
            stopped = "cancelled"
            break

    ts, fs = np.array(ts), np.array(fs)
    impulse = float(np.sum(np.diff(ts) * fs[1:]))
    vcm = (mass @ vel) / total
    # a tilted part lands twice: the flight between is not contact, and must not widen the filter
    strikes = _strikes(ts, fs, 4 * ext / c)
    main = max(strikes, key=lambda q: q[2], default=(0.0, 0.0, 0.0))
    span = main[1] - main[0]
    # force on the part as a whole: a 5 % window drops the click of the first nodes landing
    even = np.linspace(0, t, max(2, min(200000, int(t / np.diff(ts).min()))))
    win = max(1, int(round(0.05 * span / (even[1] - even[0]))))
    smooth = np.convolve(np.interp(even, ts, fs), np.ones(win) / win, "same")
    rel = pos - (mass @ pos) / total
    vrel = vel - vcm
    inertia = np.einsum("n,nij->ij", mass, np.einsum("nk,nk,ij->nij", rel, rel, np.eye(3))
                        - np.einsum("ni,nj->nij", rel, rel))
    omega = np.linalg.solve(inertia, (mass[:, None] * np.cross(rel, vrel)).sum(0))
    u = pos @ rot - x0
    e_end = 0.5 * float(mass @ (vel ** 2).sum(1)) + 0.5 * float(u.ravel() @ (kmat @ u.ravel()))
    work = total * (G0 if gravity else 0.0) * float((mass @ pos) @ d / total)
    # will the turning part come down on another corner? follow it as a rigid body for one length
    again = False
    if last is not None and stopped == "left the floor":
        speed = np.linalg.norm(omega)
        horizon = min(math.pi / 2 / speed if speed > 1e-9 else 0.0, 0.25)
        axis = omega / speed if speed > 1e-9 else d
        for tau in np.linspace(0, horizon, 60)[1:]:
            th = speed * tau
            turned = (rel * math.cos(th) + np.cross(axis, rel) * math.sin(th)
                      + np.outer(rel @ axis, axis) * (1 - math.cos(th)))
            com = float((mass @ pos) @ d) / total + float(vcm @ d) * tau
            com += 0.5 * (G0 if gravity else 0.0) * tau * tau
            # barely turned, it is only falling back after a bounce: the same strike, slower
            if th > 0.1 and float((turned @ d).max()) + com > floor + 1e-6:
                again = True
                break
    stride = max(1, len(ts) // 100)
    # each bin keeps its largest force, so the listed history still shows the peak
    hist = [[float(ts[i]), round(float(fs[i:i + stride].max()), 4)]
            for i in range(0, len(ts), stride)]
    out = {"ts": ts, "fs": fs} if history else {}
    return {
        **out, "mass_g": total * 1e6, "volume_mm3": vol, "extent_mm": ext, "time_step_s": float(np.diff(ts).min()),
        "steps": step, "solves": step + solves, "stopped": stopped, "duration_s": t,
        "peak_force_n": float(fs.max()), "peak_force_filtered_n": float(smooth.max()),
        "peak_g": float(smooth.max()) / total / G0, "peak_g_window_s": win * float(even[1]),
        "impulse_n_s": impulse, "contact_duration_s": span, "strikes": len(strikes),
        "contact_samples": int(((ts >= main[0]) & (ts <= main[1]) & (fs > 0)).sum()),
        "separated": last is not None and t - last > 2 * dt,
        "arrested": bool(vcm @ d <= 0),
        "rebound_velocity_m_s": -float(vcm @ d) / 1e3,
        "restitution": -float(vcm @ d) / v0, "spin_rad_s": float(np.linalg.norm(omega)),
        "second_hit_expected": again,
        "energy_end_ratio": float((e_end - work) / energy0),
        "peak_von_mises_mpa": peak["vm"], "peak_stress_time_s": peak.get("t"), "steps_longest_s": dt,
        "peak_stress_node": peak.get("node"),
        "peak_von_mises_off_contact_mpa": away["vm"], "off_contact_node": away.get("node"),
        "local_turn_rad": turn, "force_history": hist,
        "contact_layer_mm": float(smooth.max() / max(kn[hit[skin]].sum(), 1e-30)) if hit.any() else None,
    }


def boundary(tets) -> list:
    """The faces that belong to one element only: ``[(tet, corners, mids), ...]``."""
    faces: dict = {}
    for i, t in enumerate(tets):
        for q in ((0, 1, 2, 4, 5, 6), (0, 1, 3, 4, 8, 7), (1, 2, 3, 5, 9, 8), (2, 0, 3, 6, 7, 9)):
            key = tuple(sorted(int(t[k]) for k in q[:3]))
            faces.setdefault(key, []).append((i, [int(t[k]) for k in q[:3]],
                                              [int(t[k]) for k in q[3:]]))
    return [v[0] for v in faces.values() if len(v) == 1]


def _pieces(np, nodes, tets) -> int:
    """How many parts of the mesh share no node."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    a, b = np.repeat(tets[:, 0], 9), tets[:, 1:].ravel()
    _, label = connected_components(coo_matrix((np.ones(len(a)), (a, b)), shape=(nodes, nodes)), directed=False)
    return len(np.unique(label[tets[:, 0]]))


def drop_mesh(mesh: dict, **kw) -> dict:
    """:func:`drop` on what ``impact_case.parse_mesh_inp`` returns; nodes come back as mm."""
    import numpy as np
    if mesh["etype"] != "C3D10":
        raise ValueError(f"needs ten-node tets, got {mesh['etype']}")
    index = {n: i for i, n in enumerate(mesh["nodes"])}
    x = np.array(list(mesh["nodes"].values()), float)
    tets = np.array([[index[n] for n in t] for t in mesh["elements"].values()])
    n = _pieces(np, len(x), tets)
    if n > 1:
        raise ValueError(f"the body is {n} separate pieces, which would fall through each other: fuse them, "
                         "or drop them one at a time")
    r = drop(x, tets, boundary(tets), **kw)
    for key, out in (("peak_stress_node", "peak_stress_location_mm"),
                     ("off_contact_node", "off_contact_location_mm")):
        i = r.pop(key)
        r[out] = None if i is None else [round(float(v), 3) for v in x[i]]
    return r
