"""Animate the run: six builder agents working in parallel, then the lead's assembly.

Two steps:

    python make_parallel_gif.py snapshot OUT_DIR   # needs FreeCAD + mcp
    python make_parallel_gif.py render OUT_DIR     # needs numpy, matplotlib, Pillow

`snapshot` replays each builder's logged calls (run/logs/builder_*.jsonl) in a
fresh AnkusDrive session, as replay.py does, and after every feature that changes
the part (pad, pocket, revolve) exports the part as it stands to an STL. So every
shape in the animation is the real intermediate geometry the agent built.

`render` draws the frames and writes OUT_DIR/multi_agent_build.gif and .mp4 (if
ffmpeg is on PATH). Each builder panel follows that agent's own calls in their
real order. The logs record each call's order but not when the agent made it, so
each agent's calls are spread evenly across its measured run time. Context bars
fill evenly over each agent's calls and end at the measured value from
run/metrics.json.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = HERE / "run"
sys.path.insert(0, str(HERE))

# builder log, label, colour (matches render_assembly.py), azim, elev
BUILDERS = [
    ("base_plate", "base plate", "#9aa5b1", -60, 58),
    ("motor_bracket", "motor bracket", "#e07a5f", -50, 22),
    ("motor", "motor stand-in", "#3d405b", -55, 28),
    ("coupler", "coupler", "#f2cc8f", -55, 25),
    ("drive_shaft", "drive shaft", "#81b29a", -55, 25),
    ("pillow_block", "pillow block", "#5b8def", -55, 22),
]
SHAPE_TOOLS = {"pad", "pocket", "revolve"}
FPS = 6


def load_log(name: str) -> list[dict]:
    path = RUN / "logs" / f"{name}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------- snapshot
async def snapshot_builder(key: str, out: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from replay import rewrite

    snap = out / "snap" / key
    snap.mkdir(parents=True, exist_ok=True)
    work = out / "work"
    (work / "components").mkdir(parents=True, exist_ok=True)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "ankusdrive", "mcp"],
        env={**os.environ, "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "false"})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for c in load_log(f"builder_{key}"):
                res = await s.call_tool(c["tool"], rewrite(c["args"], work))
                err = bool(getattr(res, "is_error", getattr(res, "isError", False)))
                if c["tool"] in SHAPE_TOOLS and not err:
                    await s.call_tool("export_shape", {"handle": "body_1",
                                                       "path": str(snap / f"{c['n']:03d}.stl")})
    print(f"{key}: {len(list(snap.glob('*.stl')))} snapshots")


def snapshot(out: Path) -> None:
    for key, *_ in BUILDERS:
        asyncio.run(snapshot_builder(key, out))


# ------------------------------------------------------------------ render
def sketch_segments(call: dict) -> list:
    """3D polylines of a sketch from add_sketch_geometry args, on its plane."""
    import numpy as np

    plane = call.get("_plane", "XY")

    def to3(u, v):
        return {"XY": (u, v, 0.0), "XZ": (u, 0.0, v), "YZ": (0.0, u, v)}[plane]

    segs = []
    for it in call["args"].get("items", []):
        if it["type"] == "line":
            segs.append([to3(*it["start"]), to3(*it["end"])])
        elif it["type"] == "circle":
            (cu, cv), rr = it["center"], it["radius"]
            t = np.linspace(0, 2 * np.pi, 40)
            segs.append([to3(cu + rr * np.cos(a), cv + rr * np.sin(a)) for a in t])
    return segs


def describe(c: dict) -> str:
    a, t = c["args"], c["tool"]
    if t in ("pad", "pocket", "revolve"):
        extra = a.get("name", "")
    elif t == "publish_interface":
        extra = a.get("name", "")
    elif t == "make_sketch":
        extra = f"{a.get('name', '')} on {a.get('plane', '')}"
    elif t == "add_sketch_geometry":
        extra = f"{len(a.get('items', []))} items"
    elif t == "save_document":
        extra = Path(a.get("path", "")).name
    else:
        extra = ""
    return f"{t} {extra}".strip()


def render(out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection
    from PIL import Image

    from render_assembly import read_stl, shade, subdivide

    metrics = json.loads((RUN / "metrics.json").read_text())
    by_agent = {a["agent"]: a for a in metrics["agents"]}

    # Per-builder timeline: snapshots and sketches keyed by call index.
    tracks = []
    for key, label, colour, azim, elev in BUILDERS:
        calls = load_log(f"builder_{key}")
        planes, plane = {}, "XY"
        for c in calls:
            if c["tool"] == "make_sketch":
                planes[c["result"]["handle"] if isinstance(c["result"], dict) else ""] = \
                    c["args"].get("plane", "XY")
            if c["tool"] == "add_sketch_geometry":
                c["_plane"] = planes.get(c["args"]["sketch"], plane)
        snaps = {int(p.stem): subdivide(read_stl(p), 3.0)
                 for p in sorted((out / "snap" / key).glob("*.stl"))}
        final = read_stl(RUN / "stl" / f"{key}.stl")
        agent = by_agent[f"builder_{key}"]
        allv = np.concatenate([m.reshape(-1, 3) for m in snaps.values()])
        tracks.append(dict(key=key, label=label, colour=colour, azim=azim, elev=elev,
                           calls=calls, snaps=snaps, lo=allv.min(0), hi=allv.max(0),
                           dur=agent["wall_s"], ctx=agent["work_context_tokens"],
                           final_vol=len(final)))
    lead_ctx = by_agent["lead_plan"]["work_context_tokens"]
    asm_ctx = by_agent["lead_assemble"]["work_context_tokens"]
    single_ctx = by_agent["single_agent"]["work_context_tokens"]

    frames_dir = out / "frames"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True)
    frame_paths: list[Path] = []

    def save(fig):
        p = frames_dir / f"{len(frame_paths):04d}.png"
        fig.savefig(p, facecolor="white")
        plt.close(fig)
        frame_paths.append(p)

    def new_fig():
        return plt.figure(figsize=(12.8, 7.2), dpi=100)

    def header(fig, title, sub):
        fig.text(0.03, 0.955, title, fontsize=19, weight="bold", color="#1d2433", va="top")
        fig.text(0.03, 0.905, sub, fontsize=11.5, color="#5a6372", va="top")

    def ctx_bar(fig, x, y, w, frac, ctx, colour, label="context"):
        ax = fig.add_axes([x, y, w, 0.014])
        ax.barh([0], [1], color="#e8ebef", height=1)
        ax.barh([0], [frac * ctx / single_ctx], color=colour, height=1)
        ax.axvline(1.0, color="#f47230", lw=1.5)
        ax.set_xlim(0, 1.02)
        ax.set_axis_off()
        fig.text(x, y - 0.006, f"{label} {frac * ctx / 1000:.0f}k of {single_ctx / 1000:.0f}k",
                 fontsize=8.5, color="#5a6372", va="top")

    # --- Phase 1: lead plans (title cards) --------------------------------
    for i in range(int(2.5 * FPS)):
        fig = new_fig()
        header(fig, "1. The lead agent plans",
               "It reads the product brief and writes a contract: one manifest and a brief per part.")
        frac = min(1.0, (i + 1) / (1.6 * FPS))
        names = [b[1] for b in BUILDERS]
        fig.text(0.5, 0.74, "product brief (one page)", fontsize=13, ha="center", va="center",
                 color="#1d2433", bbox=dict(boxstyle="round,pad=0.7", fc="#f3f5f8", ec="#5a6372"))
        for j, n in enumerate(names):
            shown = j < frac * len(names) + 0.5
            if not shown:
                continue
            xj = 0.095 + 0.162 * j
            fig.add_artist(matplotlib.patches.FancyArrowPatch(
                (0.5, 0.70), (xj, 0.575), transform=fig.transFigure, arrowstyle="-|>",
                mutation_scale=12, color="#9aa5b1", lw=1.2))
            fig.text(xj, 0.52, f"brief:\n{n}", fontsize=12, ha="center", va="center",
                     color="#1d2433", bbox=dict(boxstyle="round,pad=0.6", fc=BUILDERS[j][2] + "33",
                                                ec=BUILDERS[j][2]))
        fig.text(0.03, 0.33, "Every mating frame is pinned in each part's own coordinates,\n"
                 "and the three H7/g6 fits and the NEMA 17 face are written as checks.",
                 fontsize=12, color="#1d2433")
        ctx_bar(fig, 0.03, 0.16, 0.5, frac, lead_ctx, "#257de0", "lead context")
        save(fig)

    # --- Phase 2: builders in parallel ------------------------------------
    t_end = max(t["dur"] for t in tracks)
    step = 1.0  # seconds of run time per frame
    times = list(np.arange(0, t_end + step, step)) + [t_end] * int(1.5 * FPS)
    pos = [(0.03 + 0.325 * (k % 3), 0.47 - 0.42 * (k // 3)) for k in range(6)]
    for t in times:
        fig = new_fig()
        header(fig, "2. Six builder agents work in parallel",
               f"Each sees only its own brief and has its own AnkusDrive server.   "
               f"Run time {t:4.0f} s")
        for k, tr in enumerate(tracks):
            x0, y0 = pos[k]
            n = len(tr["calls"])
            done = min(n, int(np.floor(t / tr["dur"] * n + 1e-9)))
            finished = t >= tr["dur"]
            if finished:
                done = n
            shape_ns = [i for i in tr["snaps"] if i <= done]
            ax = fig.add_axes([x0 + 0.01, y0 + 0.025, 0.29, 0.27], projection="3d")
            if shape_ns:
                tris = tr["snaps"][max(shape_ns)]
                ax.add_collection3d(Poly3DCollection(tris, facecolors=shade(tris, tr["colour"]),
                                                     edgecolors="none", linewidths=0,
                                                     antialiased=False))
            sk = [c for c in tr["calls"][:done] if c["tool"] == "add_sketch_geometry"]
            if sk and (not shape_ns or sk[-1]["n"] > max(shape_ns)):
                ax.add_collection3d(Line3DCollection(sketch_segments(sk[-1]), colors="#d62f6b",
                                                     linewidths=1.6))
            lo, hi = tr["lo"], tr["hi"]
            span = np.maximum(hi - lo, 1e-3)
            ax.set_xlim(lo[0], hi[0])
            ax.set_ylim(lo[1], hi[1])
            ax.set_zlim(lo[2], hi[2])
            ax.set_box_aspect(np.maximum(span, span.max() * 0.12))
            ax.view_init(elev=tr["elev"], azim=tr["azim"])
            ax.set_axis_off()
            fig.patches.append(plt.Rectangle((x0, y0 - 0.03), 0.31, 0.40, transform=fig.transFigure,
                                             fc="none", ec=tr["colour"], lw=1.4))
            fig.text(x0 + 0.008, y0 + 0.355, f"builder: {tr['label']}", fontsize=12,
                     weight="bold", color="#1d2433", va="top")
            if finished:
                status = "saved, contract check passed"
                scol = "#0b7a2a"
            elif done:
                c = tr["calls"][done - 1]
                status = f"call {done}/{n}: {describe(c)}" + ("  (error, retrying)" if c["is_error"] else "")
                scol = "#b3261e" if c["is_error"] else "#1d2433"
            else:
                status, scol = "reading its brief", "#5a6372"
            fig.text(x0 + 0.008, y0 + 0.325, status[:46], fontsize=9.5, color=scol, va="top",
                     family="monospace")
            ctx_bar(fig, x0 + 0.008, y0 - 0.005, 0.29, done / n, tr["ctx"], tr["colour"])
        fig.text(0.97, 0.905, "orange line = what one agent needed for all six parts",
                 fontsize=9, color="#f47230", ha="right", va="top")
        save(fig)

    # --- Phase 3: lead assembles ------------------------------------------
    parts = [(b[0], b[1], b[2]) for b in BUILDERS]
    meshes = {k: subdivide(read_stl(RUN / "stl" / f"{k}.stl")) for k, _, _ in parts}
    allv = np.concatenate([m.reshape(-1, 3) for m in meshes.values()])
    lo, hi = allv.min(0), allv.max(0)
    gates = ["Interference: 0 collisions", "Envelope: all parts inside budget",
             "Frame alignment: 6 of 6 mates", "Fit Ø5 H7/g6: 0.014 mm clearance",
             "Fits Ø8 H7/g6: 0.018 mm clearance", "NEMA 17 face: conforms",
             "Mass: 0.717 kg"]
    seq = [(i, 0) for i in range(1, 7) for _ in range(int(0.7 * FPS))] + \
          [(6, g) for g in range(1, len(gates) + 1) for _ in range(int(0.5 * FPS))] + \
          [(6, len(gates))] * int(3.5 * FPS)
    for n_parts, n_gates in seq:
        fig = new_fig()
        header(fig, "3. The lead agent merges and checks",
               "A fresh context: it reads the six part files and the manifest, nothing else.")
        ax = fig.add_axes([0.0, 0.05, 0.62, 0.82], projection="3d")
        shown = [k for k, _, _ in parts[:n_parts]]
        tris = np.concatenate([meshes[k] for k in shown])
        cols = np.concatenate([shade(meshes[k], c) for k, _, c in parts[:n_parts]])
        ax.add_collection3d(Poly3DCollection(tris, facecolors=cols, edgecolors="none",
                                             linewidths=0, antialiased=False))
        ax.set_xlim(lo[0], hi[0])
        ax.set_ylim(lo[1], hi[1])
        ax.set_zlim(lo[2], hi[2])
        ax.set_box_aspect(hi - lo)
        ax.view_init(elev=24, azim=-58)
        ax.set_axis_off()
        fig.text(0.64, 0.80, f"merge_assembly: {n_parts} of 6 parts placed", fontsize=13,
                 color="#1d2433", weight="bold")
        for g in range(n_gates):
            fig.text(0.65, 0.73 - 0.055 * g, "✓  " + gates[g], fontsize=12.5, color="#0b7a2a")
        if n_gates == len(gates):
            fig.text(0.64, 0.25, "Biggest builder context: "
                     f"{max(t['ctx'] for t in tracks) / 1000:.0f}k\n"
                     f"Lead: {lead_ctx / 1000:.0f}k to plan, {asm_ctx / 1000:.0f}k to assemble\n"
                     f"One agent doing everything: {single_ctx / 1000:.0f}k",
                     fontsize=12.5, color="#1d2433", linespacing=1.6)
        ctx_bar(fig, 0.64, 0.12, 0.33, 1.0 if n_gates else n_parts / 6, asm_ctx, "#257de0",
                "lead context")
        save(fig)

    imgs = [Image.open(p).convert("RGB") for p in frame_paths]
    pal = imgs[len(imgs) // 2].quantize(colors=160, method=Image.Quantize.MEDIANCUT)
    gif = [im.quantize(palette=pal, dither=Image.Dither.NONE) for im in imgs]
    gif[0].save(out / "multi_agent_build.gif", save_all=True, append_images=gif[1:],
                duration=int(1000 / FPS), loop=0, optimize=True)
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS),
                        "-i", str(frames_dir / "%04d.png"), "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                        str(out / "multi_agent_build.mp4")], check=True)
    print(f"{len(frame_paths)} frames -> {out / 'multi_agent_build.gif'}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("snapshot", "render"):
        sys.exit(__doc__)
    out_dir = Path(sys.argv[2]).resolve()
    snapshot(out_dir) if sys.argv[1] == "snapshot" else render(out_dir)
