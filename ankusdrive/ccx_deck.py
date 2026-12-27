"""What FreeCAD's CalculiX writer and reader leave out: deck edits, and the .dat tables.

FreeCAD writes one step, reads the .frd and rounds what it reads. Prestressed modal, a
buckling solve at a load ccx can shift past, and a check that the solve balances all need
the text of the deck or of the .dat. Units are FreeCAD's: mm, N, tonne, s, K. No FreeCAD
import, so this is tested on its own."""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile

import numpy as np

# Local corner and mid-edge nodes of each C3D4/C3D10 face, in ccx's order.
_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4), 3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}


# --- the deck -----------------------------------------------------------------

def _cards(text):
    """Yield (keyword, params, data lines) for each card of a deck."""
    key, par, data = None, {}, []
    for line in text.splitlines():
        if line.startswith("**") or not line.strip():
            continue
        if line.startswith("*"):
            if key:
                yield key, par, data
            head = [w.strip() for w in line[1:].split(",")]
            key, data = head[0].upper(), []
            par = {k.strip().upper(): v.strip() for k, _, v in (w.partition("=") for w in head[1:])}
        else:
            data.append([w.strip() for w in line.split(",") if w.strip()])
    if key:
        yield key, par, data


def read(text):
    """The parts of a tet deck the checks here need. `solid` is False when it holds anything
    but tets, for which they are skipped."""
    nodes, elems, elsets, nsets = {}, {}, {}, {}
    surfaces, density, sections, loads = {}, {}, {}, {"CLOAD": [], "DLOAD": []}
    solid, material = True, None
    for key, par, data in _cards(text):
        if key == "NODE" and "NSET" in par:
            for w in data:
                nodes[int(w[0])] = [float(x) for x in w[1:4]]
        elif key == "ELEMENT" and par.get("TYPE", "").upper() == "SPRING1":
            continue                                # a spring to ground, see ccx_joint
        elif key == "ELEMENT":
            solid = solid and par.get("TYPE", "").upper() in ("C3D4", "C3D10")
            flat = [int(x) for w in data for x in w]
            step = 11 if par.get("TYPE", "").upper() == "C3D10" else 5
            if solid:
                for i in range(0, len(flat), step):
                    elems[flat[i]] = flat[i + 1:i + step]
                elsets[par.get("ELSET", "").upper()] = {flat[i] for i in range(0, len(flat), step)}
        elif key in ("ELSET", "NSET"):
            sets = elsets if key == "ELSET" else nsets
            out = sets.setdefault(par[key].upper(), set())
            for w in data:
                for x in w:
                    out.update([int(x)] if x.isdigit() else sets.get(x.upper(), ()))
        elif key == "SURFACE":
            surfaces[par["NAME"]] = [(int(w[0]), int(w[1][1:])) for w in data]
        elif key == "MATERIAL":
            material = par.get("NAME", "").upper()
        elif key == "DENSITY":
            density[material] = float(data[0][0])
        elif key == "SOLID SECTION":
            sections[par["ELSET"].upper()] = par["MATERIAL"].upper()
        elif key in loads:
            loads[key] += data
    return {"nodes": nodes, "elems": elems, "elsets": elsets, "nsets": nsets, "surfaces": surfaces,
            "density": density, "sections": sections, "loads": loads, "solid": solid and bool(elems)}


def whole_forces(text, newtons, warn=None):
    """Make each force load add up to what was asked, `newtons` in the deck's order. FreeCAD shares
    a force out by the area of flat facets, so on a face with round edges up to 1% went missing.

    When the deck's force cards do not line up with `newtons`, the deck is returned unchanged (so
    a mis-scaling never happens), and, if a `warn` list is given, a line saying the rescaling was
    skipped is appended to it — otherwise the ~1% shortfall comes back with nothing to show for it."""
    head, title, rest = text.partition("** constraints force node loads\n")
    block, end, tail = rest.partition("\n****")
    cards = re.split(r"(?m)^(?=\*CLOAD)", block)
    if len(cards) != len(newtons) + 1:
        if warn is not None:
            found, asked = len(cards) - 1, len(newtons)
            warn.append(
                f"The applied forces were not rescaled to balance exactly: the deck holds {found} force "
                f"load card{'' if found == 1 else 's'} but {asked} force{' was' if asked == 1 else 's were'} "
                "given. Up to ~1% of each force can be lost to FreeCAD's area-weighted sharing on "
                "round-edged faces, so the reaction totals may read that low")
        return text
    for i, want in enumerate(newtons, 1):
        lines = [ln.split(",") for ln in cards[i].split("\n")]
        total = [sum(float(w[2]) for w in lines if len(w) == 3 and w[1] == axis) for axis in "123"]
        size = math.hypot(*total)
        if size > 0:
            cards[i] = "\n".join(",".join(w if len(w) != 3 else [w[0], w[1], f"{float(w[2]) * want / size:.13G}"])
                                 for w in lines)
    return head + title + "".join(cards) + end + tail


def keep_parts(text, elems, sets, refs):
    """Take the other part's nodes and faces out of the supports and loads of a deck whose parts
    touch but share no nodes. FreeCAD finds them by where they are, so fixing the rim of one
    plate also fixed the plate it lies on, and a load on a joint face went on both sides.

    `sets` is {node set: nodes of the parts it belongs on}; `refs` the same by (object, 'FaceN'),
    as in the comments FreeCAD writes above each face's loads."""
    out, card, on = [], None, None
    for line in text.split("\n"):
        if line.startswith("**"):
            m = re.search(r"([^\s:.]+)[:.]((?:Face|Edge|Vertex)\d+)\s*$", line)
            on = refs.get((m[1], m[2])) if m else None
        elif line.startswith("*"):
            card = line[1:].split(",")[0].strip().upper()
            if card == "NSET":
                on = sets.get(line.partition("NSET=")[2].strip())
        elif on is not None and line.split(",")[0].strip().isdigit():
            i = int(line.split(",")[0])
            if card in ("NSET", "CLOAD") and i not in on or card in (
                    "DLOAD", "DFLUX", "FILM", "RADIATE") and not on.issuperset(elems.get(i, ())):
                continue
        out.append(line)
    return "\n".join(out)


def shared_contact_nodes(deck):
    """{contact name: how many nodes both of its faces hold}: parts that are bonded there,
    whatever the contact card says."""
    def on(name):
        return {deck["elems"][e][i] for e, f in deck["surfaces"][name]
                for i in _FACES[f] if i < len(deck["elems"][e])}
    if not deck["solid"]:
        return {}
    out = {}
    for name in deck["surfaces"]:
        if name.startswith("DEP") and "IND" + name[3:] in deck["surfaces"]:
            n = len(on(name) & on("IND" + name[3:]))
            if n:
                out[name[3:]] = n
    return out


def _tet_shape(r, s, t, quadratic):
    u = 1.0 - r - s - t
    if not quadratic:
        return np.array([u, r, s, t]), np.array([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float)
    n = [u * (2 * u - 1), r * (2 * r - 1), s * (2 * s - 1), t * (2 * t - 1),
         4 * u * r, 4 * r * s, 4 * s * u, 4 * u * t, 4 * r * t, 4 * s * t]
    d = [[1 - 4 * u] * 3, [4 * r - 1, 0, 0], [0, 4 * s - 1, 0], [0, 0, 4 * t - 1],
         [4 * (u - r), -4 * r, -4 * r], [4 * s, 4 * r, 0], [-4 * s, 4 * (u - s), -4 * s],
         [-4 * t, -4 * t, 4 * (u - t)], [4 * t, 0, 4 * r], [0, 4 * t, 4 * s]]
    return np.array(n), np.array(d, float)


def _tri_shape(r, s, quadratic):
    u = 1.0 - r - s
    if not quadratic:
        return np.array([u, r, s]), np.array([[-1, -1], [1, 0], [0, 1]], float)
    return (np.array([u * (2 * u - 1), r * (2 * r - 1), s * (2 * s - 1), 4 * u * r, 4 * r * s, 4 * s * u]),
            np.array([[1 - 4 * u] * 2, [4 * r - 1, 0], [0, 4 * s - 1],
                      [4 * (u - r), -4 * r], [4 * s, 4 * r], [-4 * s, 4 * (u - s)]], float))


def applied_loads(deck):
    """{node: force vector, N} equivalent to the deck's *CLOAD and *DLOAD cards, on the
    undeformed shape. Raises ValueError on a load it does not know."""
    out = {}

    def add(ids, forces):
        for i, f in zip(ids, forces):
            out[i] = out.get(i, 0.0) + f

    # a rigid body's rotation node takes its moment on axes 1 to 3; a bolt's node takes its preload
    turning = {n for name, ns in deck["nsets"].items()
               if name.endswith("_ROTNODE") or name.startswith("ADPULL_") for n in ns}
    for w in deck["loads"]["CLOAD"]:
        dof = int(w[1])
        if dof <= 3 and int(w[0]) not in turning:
            f = np.zeros(3)
            f[dof - 1] = float(w[2])
            add([int(w[0])], [f])
    faces, body = {}, []
    for w in deck["loads"]["DLOAD"]:
        if re.fullmatch(r"P[1-4]", w[1]):
            faces.setdefault(int(w[1][1]), []).append((int(w[0]), float(w[2])))
        elif w[1] in ("GRAV", "CENTRIF"):
            body.append((w[0].upper(), w[1], [float(x) for x in w[2:]]))
        else:
            raise ValueError(f"unknown load {w[1]!r}")
    for f, rows in faces.items():
        for size in (4, 10):
            part = [(e, p) for e, p in rows if len(deck["elems"][e]) == size]
            if not part:
                continue
            local = _FACES[f][:3 if size == 4 else 6]
            ids = np.array([[deck["elems"][e][i] for i in local] for e, _ in part])
            xyz = np.array([[deck["nodes"][n] for n in row] for row in ids])
            total = np.zeros(xyz.shape)
            for r, s in ((1 / 6, 1 / 6), (2 / 3, 1 / 6), (1 / 6, 2 / 3)):
                n, d = _tri_shape(r, s, size == 10)
                g = np.einsum("eni,nj->eij", xyz, d)
                # the face numbering turns towards the element, so pressure acts along +normal
                push = np.cross(g[:, :, 0], g[:, :, 1]) / 6.0 * np.array([p for _, p in part])[:, None]
                total += n[None, :, None] * push[:, None, :]
            add(ids.ravel().tolist(), total.reshape(-1, 3))
    rho = {}
    for name, mat in deck["sections"].items():
        for e in deck["elsets"].get(name, ()):
            rho[e] = deck["density"].get(mat, 0.0)
    for name, kind, v in body:
        for size in (4, 10):
            es = [e for e in deck["elsets"].get(name, ()) if len(deck["elems"][e]) == size]
            if not es:
                continue
            ids = np.array([deck["elems"][e] for e in es])
            xyz = np.array([[deck["nodes"][n] for n in row] for row in ids])
            dens = np.array([rho.get(e, 0.0) for e in es])
            total = np.zeros(xyz.shape)
            a, b = 0.5854101966249685, 0.1381966011250105
            for q in ((b, b, b), (a, b, b), (b, a, b), (b, b, a)):
                n, d = _tet_shape(*q, size == 10)
                jac = np.abs(np.linalg.det(np.einsum("eni,nj->eij", xyz, d))) / 24.0
                if kind == "GRAV":
                    acc = np.tile(v[0] * np.array(v[1:4]), (len(es), 1))
                else:
                    axis = np.array(v[4:7]) / np.linalg.norm(v[4:7])
                    arm = np.einsum("n,eni->ei", n, xyz) - np.array(v[1:4])
                    acc = v[0] * (arm - (arm @ axis)[:, None] * axis)
                total += n[None, :, None] * (acc * (jac * dens)[:, None])[:, None, :]
            add(ids.ravel().tolist(), total.reshape(-1, 3))
    return out


def mass(deck):
    """Mass of the meshed parts, tonnes: what 1 mm/s^2 pushes with."""
    if not deck["solid"]:
        return 0.0
    pull = [[name, "GRAV", "1", "1", "0", "0"] for name in deck["sections"]]
    return float(sum(f[0] for f in applied_loads({**deck, "loads": {"CLOAD": [], "DLOAD": pull}}).values()))


def print_forces(text, supports):
    """Ask ccx for the nodal forces the balance check needs: every mesh node's total, and
    each supported node's own."""
    add = "*NODE PRINT, NSET=Nall, TOTALS=ONLY\nRF\n"
    if supports:
        text = text.replace("*STEP", "*NSET, NSET=ADSUPPORTS\n" + ",\n".join(supports) + "\n*STEP", 1)
        add += "*NODE PRINT, NSET=ADSUPPORTS\nRF\n"
    head, end, tail = text.rpartition("*END STEP")
    return head + add + end + tail


def balance(deck, dat, supports, springs=None, others=None):
    """What the supports push back with, against what was applied.

    `supports` is {constraint name: [held axes]}, `springs` {constraint name: force on the part}, and
    others(nodal forces, loads) gives {node: force} of what else acts on a supported node. Returns
    {applied_force_n, reaction_force_n, reactions_n: {support: [x, y, z]}, unbalanced_n, scale_n,
    noise_n}. unbalanced_n is the sum of ccx's internal forces over the whole mesh, which is zero in
    any solve that is in equilibrium: a contact spring that pushes one side only shows up there."""
    every, own = _force_tables(dat)
    if every is None:
        return None
    load = applied_loads(deck)
    # ccx prints internal force: the reaction, plus the load on that same node
    true = {n: f - load.get(n, 0.0) for n, f in own.items()}
    zero = np.zeros(3)
    for n, f in (others(own, load) if others else {}).items():
        true[n] = true[n] - f
    per = {s: np.array([sum(true[n][i] for n in deck["nsets"].get(s.upper(), ()) if n in true)
                        if i in axes else 0.0 for i in range(3)]) for s, axes in supports.items()}
    per.update({s: np.array(f) for s, f in (springs or {}).items()})
    total = sum((np.array(f) for f in (springs or {}).values()), sum(true.values(), zero))
    applied = sum(load.values(), zero)
    scale = max(np.linalg.norm(applied), max((np.linalg.norm(f) for f in per.values()), default=0.0))
    return {"applied_force_n": applied.tolist(), "reaction_force_n": total.tolist(),
            "reactions_n": {s: f.tolist() for s, f in per.items()},
            "unbalanced_n": float(np.linalg.norm(every)), "scale_n": float(scale),
            # a heated part held at one end has large nodal forces that sum to zero, up to
            # ccx's own convergence tolerance
            "noise_n": 1e-3 * float(sum(np.abs(f).sum() for f in own.values())) + 1e-9}


def in_equilibrium(b):
    return b["unbalanced_n"] <= 0.01 * b["scale_n"] + b["noise_n"]


def node_contact(text):
    """The deck with its contact solved node to surface, or None when it has no face contact.
    ccx crashes when asked to print the forces of such a contact, so that goes too."""
    out, n = re.subn(r"(?im)^(\*CONTACT PAIR.*TYPE\s*=\s*)SURFACE TO SURFACE", r"\1NODE TO SURFACE", text)
    return re.sub(r"(?im)^\*CONTACT PRINT.*\n(?:[^*\n].*\n)*", "", out) if n else None


def _with_material(text):
    """The cards of a deck, each naming the material it belongs to."""
    name = ""
    for key, par, data in _cards(text):
        name = par["NAME"] if key == "MATERIAL" else name
        yield key, {**par, "NAME": name}, data


def prestressed_modal(modal, static):
    """FreeCAD's static deck, which has the sets its loads name, followed by its modal step."""
    head, _, loads = static.partition("*STEP")
    loads = loads.partition("*NODE FILE")[0]
    modal, _, step = modal.partition("*STEP")
    # only a modal deck always has densities
    density = {par["NAME"]: data[0][0] for name, par, data in _with_material(modal) if name == "DENSITY"}
    has = {par["NAME"] for name, par, _ in _with_material(head) if name == "DENSITY"}
    for name in set(density) - has:
        head = re.sub(rf"(\*MATERIAL, NAME={re.escape(name)}\n)", rf"\g<1>*DENSITY\n{density[name]}\n", head)
    # supports carry over from the first step
    step = re.sub(r"\*BOUNDARY\n[^*]*", "", step.partition("\n")[2])
    return f"{head}*STEP{loads}*END STEP\n\n*STEP, PERTURBATION\n{step}"


def scale_loads(text, factor):
    """The deck with every load and prescribed displacement of its step multiplied."""
    column = {"*CLOAD": 2, "*DLOAD": 2, "*BOUNDARY": 3}
    head, mark, step = text.partition("*STEP")
    out, col = [], None
    for line in step.split("\n"):
        if line.startswith("*") and not line.startswith("**"):
            col = column.get(line.split(",")[0].strip().upper())
        elif col is not None and line.strip() and not line.startswith("**"):
            w = line.split(",")
            if len(w) > col and w[col].strip():
                w[col] = f"{float(w[col]) * factor:.13G}"
                line = ",".join(w)
        out.append(line)
    return head + mark + "\n".join(out)


def environment(threads):
    """The environment to launch ccx in: `threads` for assembly and stresses, one for the
    equation solver.

    ccx's threaded SPOOLES solve is a race. The same 9,334-node deck run 700 times on a busy
    4-core machine with Ubuntu's ccx 2.21 came back wrong 9 times, stresses off by up to half
    the peak and exit code 0; on one thread, never. A build with another solver can be given
    its threads back with CCX_NPROC_EQUATION_SOLVER."""
    return {"CCX_NPROC_EQUATION_SOLVER": "1", **os.environ, "OMP_NUM_THREADS": str(threads)}


def run(ccx, inp, omp_threads):
    """Run ccx on a written .inp and wait: {returncode, stdout, stderr}. Touches no cwd or
    environment but the child's own."""
    proc = subprocess.run([ccx, "-i", os.path.splitext(os.path.basename(inp))[0]],
                          cwd=os.path.dirname(inp), env=environment(omp_threads), capture_output=True, text=True)
    return {"returncode": proc.returncode, "stdout": proc.stdout or "", "stderr": proc.stderr or ""}


def _hinged_column(k):
    """The deck of a rigid 40 mm column on a hinge, 1 N on top and a spring to hold it there:
    it falls over at 40 k newtons."""
    ids, bricks = {}, []
    corner = ((0, 0), (2, 0), (2, 2), (0, 2))
    side = ((1, 0), (2, 1), (1, 2), (0, 1))
    for z in (0, 2, 4, 6):
        at = [(*c, z + up) for level in (corner, side) for up in (0, 2) for c in level] + [(*c, z + 1) for c in corner]
        bricks.append([ids.setdefault(p, len(ids) + 1) for p in at])
    top = [ids[0, y, 8] for y in range(3)]
    return ("*NODE\n" + "".join(f"{n},{5 * x},{5 * y},{5 * z}\n" for (x, y, z), n in ids.items())
            + "*ELEMENT, TYPE=C3D20, ELSET=E1\n"
            + "".join(f"{i}," + ",".join(map(str, b[:12])) + ",\n" + ",".join(map(str, b[12:])) + "\n"
                      for i, b in enumerate(bricks, 1))
            + f"*ELEMENT, TYPE=SPRING1, ELSET=S\n9,{top[0]}\n*SPRING, ELSET=S\n1\n{k}\n"
            "*MATERIAL, NAME=M\n*ELASTIC\n1E9,0\n*SOLID SECTION, ELSET=E1, MATERIAL=M\n*BOUNDARY\n"
            + "".join(f"{n},2,2\n" for n in ids.values())
            + "".join(f"{n},1,3\n" for (x, _y, z), n in ids.items() if x == z == 0)
            + "*STEP\n*BUCKLE\n3\n*CLOAD\n" + "".join(f"{n},3,-{w}\n" for n, w in zip(top, ("0.1666667", "0.6666667", "0.1666667")))
            + "*NODE FILE\nU\n*END STEP\n")


def _springs_in_buckling(text, ccx):
    """The deck with its springs as this ccx needs them in *BUCKLE. 2.21 and 2.23 put a SPRING1's
    stiffness in twice there, and only there, so a sprung column read up to 55% too strong. A
    column with a known answer says how often the installed one counts it."""
    if "*SPRING" not in text:
        return text
    with tempfile.TemporaryDirectory(prefix="ankusdrive_spring_") as d:
        inp = os.path.join(d, "column.inp")
        with open(inp, "w", encoding="utf-8") as f:
            f.write(_hinged_column(1.0))
        probe = run(ccx, inp, 1)
        found = [r[0] for r in tables(read_dat(inp)).get("BUCKLINGFACTOROUTPUT", {}).values()]
    if probe["returncode"] != 0 or not found:
        raise RuntimeError(f"the spring-in-buckling calibration probe did not solve (CalculiX exit "
                           f"{probe['returncode']}, no buckling factor returned), so a sprung part in a "
                           "buckling step cannot be calibrated here. Replace the springs by supports, or "
                           "use CalculiX 2.21 or 2.23")
    times = min((x for x in found if x > 0), default=0.0) / 40.0
    if not any(abs(times - n) < 0.01 for n in (1, 2)):
        raise RuntimeError(f"this CalculiX counts a spring {times:.3g} times in a buckling step, so its answer "
                           "for a sprung part cannot be used. Replace the springs by supports, or use "
                           "CalculiX 2.21 or 2.23")
    return re.sub(r"(?m)^(\*SPRING,[^\n]*\n1\n)(\S+)$",
                  lambda m: f"{m[1]}{float(m[2]) / round(times):.12G}", text)


def run_buckling(ccx, inp, omp_threads):
    """Solve *BUCKLE well below the critical load, and give the factors on the load asked for.

    ccx shifts its eigen solve to a factor of 1, so once the applied load is near or past
    critical it returns higher roots as if they were the lowest: a column loaded to 2.3 x
    critical read 1.72. So shrink the load until the lowest factor is in the thousands (past
    a million digits are lost). With no positive root at all (the load only stiffens) its
    roots mean nothing, so the reversed load is solved instead and its factors carry a
    minus sign. Asked for one factor only, ccx can skip the lowest (1.70 where asking for two
    gives 1.18), so ask for three more than wanted.
    Adds `factors` to run()'s dict; the deck on disk is the one last solved."""
    with open(inp, encoding="utf-8") as f:
        text = f.read()
    head, mark, tail = _springs_in_buckling(text, ccx).partition("*BUCKLE")
    line, wanted, tail = re.split(r"(\d+)", tail, maxsplit=1)
    text = f"{head}{mark}{line}{int(wanted) + 3}{tail}"
    scale, sign = 1.0, 1.0
    for _ in range(12):
        with open(inp, "w", encoding="utf-8") as f:
            f.write(scale_loads(text, sign * scale))
        out = run(ccx, inp, omp_threads)
        if out["returncode"] != 0:
            return out
        found = [r[0] for r in tables(read_dat(inp)).get("BUCKLINGFACTOROUTPUT", {}).values()]
        good = sorted(x for x in found if x > 0)
        if found and not good and sign > 0:
            sign = -1.0
        elif good and good[0] < 1e3 and scale > 1e-14:
            scale *= 1e-3
        elif good and good[0] > 1e6:
            scale *= good[0] / 1e4
        else:
            break
    else:
        good = []                               # never settled: no answer
    out["factors"] = [sign * scale * x for x in good[:int(wanted)]]
    return out


def static_twin(text):
    """A buckling or prestressed modal deck with its loads as one static step: the stress under them as applied."""
    head, mark, step = text.partition("*STEP")
    if ", PERTURBATION" in step:
        return head + mark + step.partition("*END STEP")[0] + "*NODE FILE\nU\n*EL FILE\nS\n*END STEP\n"
    step = re.sub(r"(?im)^\*BUCKLE.*\n(?:[^*\n].*\n)*", "*STATIC\n", step)
    return head + mark + step


# --- the .frd and the .dat ----------------------------------------------------

def read_frd(inp):
    """[{"DISP": (node ids, values), "STRESS": (ids, xx yy zz xy xz yz), "NDTEMP": (ids, K)}, ...] of
    the .frd beside a deck, one entry per step or mode, in the order written."""
    path = os.path.splitext(inp)[0] + ".frd"
    width = {"DISP": 3, "STRESS": 6, "NDTEMP": 1}
    out, name, at, ids, rows = [], None, None, [], []
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            key = line[:3]
            if key == " -1" and name:
                ids.append(int(line[3:13]))
                rows.append([float(line[i:i + 12]) for i in range(13, 13 + 12 * width[name], 12)])
            elif key == " -4":
                name = line.split()[1] if line.split()[1] in width else None
                ids, rows = [], []
            elif key == " -3" and name:
                values = np.array(rows)
                if name == "STRESS":                    # ccx writes xy yz zx
                    values = values[:, [0, 1, 2, 3, 5, 4]]
                if at is None or name in at:
                    out.append(at := {})
                at[name], name = (np.array(ids), values), None
    return out


def read_dat(inp):
    path = os.path.splitext(inp)[0] + ".dat"
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def tables(dat):
    """{title without spaces: {mode: [numbers]}} for ccx's letter-spaced mode tables. ccx
    2.2x has six: eigenvalues, participation factors, modal masses, buckling factors."""
    out, rows = {}, None
    for line in dat.splitlines():
        if re.fullmatch(r"\s*(?:[A-Z] +){5,}.*", line):
            rows = out.setdefault(re.sub(r"\s+", "", line), {})
            continue
        w = line.split()
        if rows is not None and len(w) > 1 and w[0].isdigit():
            try:
                rows.setdefault(int(w[0]), [float(x) for x in w[1:]])
            except ValueError:
                pass
        elif line.lstrip().startswith("total force") or line.lstrip().startswith("forces"):
            rows = None
    return out


def modes(dat):
    """[{mode, frequency_hz, participation: [x, y, z]}] from a *FREQUENCY .dat. A mode with a
    negative eigenvalue has a participation row but no frequency row; it is listed at 0 Hz:
    a rigid motion's round-off on a free part, a buckled shape on a held one."""
    t = tables(dat)
    freq, part = t.get("EIGENVALUEOUTPUT", {}), t.get("PARTICIPATIONFACTORS", {})
    return [{"mode": k, "frequency_hz": freq[k][2] if k in freq else 0.0,
             "participation": part.get(k, [])[:3]} for k in sorted({*freq, *part})]


def _force_tables(dat):
    """(total over every mesh node, {supported node: force}) at the last increment."""
    every, own = None, {}
    lines = iter(dat.splitlines())
    for line in lines:
        m = re.match(r"\s*(total force|forces) \(fx,fy,fz\) for set (\S+) and time", line)
        if not m:
            continue
        next(lines, None)
        if m[1] == "total force":
            row = next(lines, "").split()
            if m[2].upper() == "NALL" and len(row) == 3:
                every = np.array([float(x) for x in row])
        elif m[2].upper() == "ADSUPPORTS":
            own = {}
            for row in lines:
                w = row.split()
                if len(w) != 4:
                    break
                own[int(w[0])] = np.array([float(x) for x in w[1:]])
    return every, own
