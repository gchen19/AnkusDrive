"""Render the merged drive end from per-part STL exports.

Makes a coloured still (one colour per builder) and a GIF of the parts
arriving in merge order. Needs numpy, matplotlib and Pillow only; no FreeCAD.

    python render_assembly.py run/stl renders/

The STLs are world-placed exports of the merged assembly (export_shape on
each link of assembly/drive_end.FCStd), so they already sit in place.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from mpl_toolkits.mplot3d.art3d import Poly3DCollection  # noqa: E402

# Merge order, label, colour (one colour per builder agent).
PARTS = [
    ("base_plate", "base plate", "#9aa5b1"),
    ("motor_bracket", "motor bracket", "#e07a5f"),
    ("motor", "motor stand-in", "#3d405b"),
    ("coupler", "coupler", "#f2cc8f"),
    ("drive_shaft", "drive shaft", "#81b29a"),
    ("pillow_block", "pillow block", "#5b8def"),
]
LIGHT = np.array([0.45, -0.55, 0.70])
LIGHT = LIGHT / np.linalg.norm(LIGHT)


def read_stl(path: Path) -> np.ndarray:
    """Return (n, 3, 3) triangles from a binary or ASCII STL."""
    data = path.read_bytes()
    if data[:5].lower() == b"solid" and b"facet" in data[:400]:
        verts = [
            [float(v) for v in line.split()[1:4]]
            for line in data.decode(errors="ignore").splitlines()
            if line.strip().startswith("vertex")
        ]
        return np.array(verts, dtype=float).reshape(-1, 3, 3)
    (n,) = struct.unpack_from("<I", data, 80)
    rec = np.frombuffer(data, dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]),
                        count=n, offset=84)
    return rec["v"].astype(float).reshape(-1, 3, 3)


def subdivide(tris: np.ndarray, max_edge: float = 4.0) -> np.ndarray:
    """Split long triangles so painter's-algorithm depth sorting behaves."""
    out, todo = [], tris
    while len(todo):
        e = np.stack([np.linalg.norm(todo[:, i] - todo[:, (i + 1) % 3], axis=1)
                      for i in range(3)], axis=1)
        small = e.max(1) <= max_edge
        out.append(todo[small])
        big, eb = todo[~small], e[~small]
        if not len(big):
            break
        i = eb.argmax(1)
        a = big[np.arange(len(big)), i]
        b = big[np.arange(len(big)), (i + 1) % 3]
        c = big[np.arange(len(big)), (i + 2) % 3]
        m = (a + b) / 2
        todo = np.concatenate([np.stack([a, m, c], 1), np.stack([m, b, c], 1)])
    return np.concatenate(out)


def shade(tris: np.ndarray, colour: str) -> np.ndarray:
    base = np.array(matplotlib.colors.to_rgb(colour))
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    norm = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.divide(n, norm, out=np.zeros_like(n), where=norm > 0)
    lam = np.abs(n @ LIGHT)  # two-sided
    k = (0.45 + 0.55 * lam)[:, None]
    rgb = np.clip(base * k, 0, 1)
    return np.hstack([rgb, np.ones((len(rgb), 1))])


def draw(meshes, shown, out: Path, title: str, elev=24, azim=-58, size=(9, 6.2)):
    fig = plt.figure(figsize=size, dpi=110)
    ax = fig.add_subplot(111, projection="3d")
    allv = np.concatenate([m.reshape(-1, 3) for m, _, _ in meshes.values()])
    lo, hi = allv.min(0), allv.max(0)
    # One collection so matplotlib depth-sorts faces across parts.
    tris = [m for k, (m, _, _) in meshes.items() if k in shown]
    cols = [shade(m, c) for k, (m, _, c) in meshes.items() if k in shown]
    pc = Poly3DCollection(np.concatenate(tris), facecolors=np.concatenate(cols),
                          edgecolors="none", linewidths=0)
    ax.add_collection3d(pc)
    ax.set_xlim(lo[0], hi[0])
    ax.set_ylim(lo[1], hi[1])
    ax.set_zlim(lo[2], hi[2])
    ax.set_box_aspect(hi - lo)
    ax.view_init(elev=elev, azim=azim)
    ax.set_axis_off()
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for k, (_, _, c) in meshes.items()
               if k in shown]
    labels = [lab for k, (_, lab, _) in meshes.items() if k in shown]
    ax.legend(handles, labels, loc="lower left", frameon=False, fontsize=10)
    fig.suptitle(title, fontsize=13, y=0.95)
    fig.subplots_adjust(left=0, right=1, bottom=0, top=1)
    fig.savefig(out, facecolor="white")
    plt.close(fig)


def main(stl_dir: str, out_dir: str) -> None:
    stl, out = Path(stl_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    meshes = {k: (subdivide(read_stl(stl / f"{k}.stl")), lab, c) for k, lab, c in PARTS}
    keys = [k for k, _, _ in PARTS]
    draw(meshes, keys, out / "assembly_colour_iso.png",
         "Merged drive end: one colour per builder agent")
    draw(meshes, keys, out / "assembly_colour_front.png", "Front view", elev=0, azim=-90)

    from PIL import Image

    frames = []
    tmp = out / "_frame.png"
    for i in range(1, len(keys) + 1):
        name = PARTS[i - 1][1]
        draw(meshes, keys[:i], tmp, f"Lead agent merges part {i} of {len(keys)}: {name}")
        frames.append(Image.open(tmp).convert("P", palette=Image.ADAPTIVE, colors=128))
    tmp.unlink()
    durations = [900] * (len(frames) - 1) + [2500]
    frames[0].save(out / "assembly_merge.gif", save_all=True, append_images=frames[1:],
                   duration=durations, loop=0, optimize=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
