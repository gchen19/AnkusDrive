"""Turn artifacts/claude_demo/transcript.jsonl into the demo video's frames.

  python scratch/claude_demo_video.py artifacts/claude_demo FRAMES_DIR
  ffmpeg -f concat -safe 0 -i FRAMES_DIR/frames.txt -vf fps=30,format=yuv420p \
         -c:v libx264 -crf 20 -movflags +faststart artifacts/claude_demo/ankusdrive-claude-demo.mp4

Needs Pillow and the Inter + DejaVu Sans Mono fonts. Captions state Claude's reasoning
between passes; every number in them comes from the transcript.
"""
import json, os, sys, textwrap
from PIL import Image, ImageDraw, ImageFont
REC = sys.argv[1]; OUT = sys.argv[2]; FPS = 30
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H = 1280, 720
BG, GEN, CAD, LINE, PANEL = "#F2EFE7", "#2E8B84", "#1E2A2A", "#5E6A78", "#FBFAF6"
RED, OK = "#B4463C", "#2E8B84"
F = lambda w, s: ImageFont.truetype({"r": "/usr/share/fonts/opentype/inter/Inter-Regular.otf", "s": "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf", "b": "/usr/share/fonts/opentype/inter/Inter-Bold.otf", "m": "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"}[w], s)
ICON = Image.open(os.path.join(REPO, "logo/icon/ankusdrive-icon-128.png")).convert("RGBA")
WORD = Image.open(os.path.join(REPO, "logo/wordmark/ankusdrive-wordmark-1280.png")).convert("RGBA")
calls = [json.loads(l) for l in open(f"{REC}/transcript.jsonl")]
for c in calls: c["images"] = [os.path.join(REC, p) for p in c["images"]]
byn = {c["n"]: c for c in calls}

def short(c):
    a, r, t = c["args"], c["result"], c["tool"]
    def one(x): return x[0] if isinstance(x, list) and x else x
    try:
        if t == "new_document": return f'name="{a["name"]}"', ""
        if t == "make_body": return f'name="{a["name"]}"', r["handle"]
        if t == "make_sketch": return f'plane={a["plane"]}, "{a["name"]}"', r["handle"]
        if t == "add_sketch_geometry": return f'{len(a["items"])} {a["items"][0]["type"]}s', ""
        if t == "close_sketch": return "", f'{r["geometry_count"]} geometry, 0 open'
        if t == "pad": return f'length={a["length"]:g}', f'{r["volume"]:,.0f} mm³'
        if t == "pocket": return f'through="{a["through"]}"', f'-{r["removed_volume"]:.1f} mm³'
        if t == "list_edges": return "", f"{len(r)} edges"
        if t == "partdesign_fillet": return f'R{a["radius"]:g} inside corner', "valid" if r["checks"]["valid"] else "INVALID"
        if t == "check_shape": return "", "watertight solid" if r["watertight_solid"] else "NOT watertight"
        if t == "render_view": return f'view={a["view"]}', "image"
        if t == "query_faces":
            n = a["predicate"]["normal_dir"]; return ("back face" if n[0] < 0 else "tip face"), one(r)["tag"]
        if t == "material_get": return f'"{a["name"]}"', f'yield {r["yield_strength"]}'
        if t == "fem_new_analysis": return "", r["handle"]
        if t == "fem_set_solver": return f'kind="{a["kind"]}"', "CalculiX"
        if t == "fem_set_material": return a["material"]["Name"], "E 68.9 GPa"
        if t == "fem_add_constraint":
            return (f'fixed: "{a["name"]}"', "") if a["kind"] == "fixed" else (f'force {a["force"]:g} N, down', "")
        if t == "fem_mesh": return f'{a["char_length"]:g} mm, {a["element_order"]} order', f'{r["nodes"]:,} nodes'
        if t == "fem_run": return "", f'ok in {c["elapsed_s"]:.1f} s'
        if t == "fem_results": return "", f'{r["max_vonmises_mpa"]:.1f} MPa, {r["max_displacement_mm"]:.2f} mm'
        if t == "render_fem_results": return 'field="vonmises"', "image"
        if t == "mass_properties": return "density 2.70 g/cm³", f'{r["mass_kg"]*1000:.1f} g'
    except Exception:
        return "", ""
    return "", ""

def fit(im, bw, bh):
    s = min(bw / im.width, bh / im.height); return im.resize((int(im.width * s), int(im.height * s)), Image.LANCZOS)

def header(d, base):
    base.alpha_composite(ICON.resize((40, 40)), (28, 14))
    d.text((80, 20), "Claude + AnkusDrive", font=F("s", 24), fill=CAD)
    d.text((W - 28, 26), "recorded tool calls  ·  FreeCAD 1.1.3  ·  CalculiX", font=F("r", 16), fill=LINE, anchor="ra")
    d.line((28, 64, W - 28, 64), fill="#D9D4C7", width=1)

def caption(d, text, color=CAD):
    d.rounded_rectangle((28, 610, W - 28, 700), 12, fill=PANEL, outline="#D9D4C7")
    lines = textwrap.wrap(text, 96)
    y = 655 - 16 * len(lines)
    for ln in lines:
        d.text((48, y), ln, font=F("r", 22), fill=color); y += 32

def frame_main(visible, cur, img, badge, cap, cap_color=CAD, verdict=None):
    base = Image.new("RGBA", (W, H), BG); d = ImageDraw.Draw(base); header(d, base)
    # tool log
    d.rounded_rectangle((28, 80, 640, 596), 12, fill=CAD)
    d.text((48, 92), "MCP tool calls", font=F("s", 16), fill="#9FB3B0")
    shown = visible[-17:]; y = 124
    for c in shown:
        a, r = short(c); last = c["n"] == cur
        col = "#FFFFFF" if last else "#9FB3B0"
        d.text((48, y), f'{c["n"]:>2}', font=F("m", 15), fill="#5E7A77")
        d.text((80, y), c["tool"], font=F("m", 15), fill="#7FD3CA" if last else "#6FB5AD")
        tw = d.textlength(c["tool"], font=F("m", 15))
        if a: d.text((80 + tw + 8, y), a[:34 - len(c["tool"]) // 2], font=F("m", 15), fill=col)
        if r: d.text((624, y), "→ " + r, font=F("m", 15), fill="#E9C46A" if last else "#C8B98A", anchor="ra")
        y += 27
    # visual
    d.rounded_rectangle((656, 80, W - 28, 596), 12, fill=PANEL, outline="#D9D4C7")
    if img:
        im = fit(Image.open(img).convert("RGBA"), 560, 470); base.alpha_composite(im, (656 + (W - 28 - 656 - im.width) // 2, 112 + (480 - im.height) // 2))
    if badge: d.text((676, 92), badge, font=F("s", 18), fill=GEN)
    if verdict:
        txt, col = verdict; tw = d.textlength(txt, font=F("b", 20))
        d.rounded_rectangle((W - 48 - tw - 24, 88, W - 44, 120), 8, fill=col); d.text((W - 56 - tw, 92), txt, font=F("b", 20), fill="white")
    caption(d, cap, cap_color)
    return base.convert("RGB")

def card(lines, logo=False, sub=None):
    base = Image.new("RGBA", (W, H), BG); d = ImageDraw.Draw(base)
    y = 150
    if logo:
        wm = fit(WORD, 520, 140); base.alpha_composite(wm, ((W - wm.width) // 2, 130)); y = 330
    for txt, font, col in lines:
        for ln in textwrap.wrap(txt, 70 if font.size < 30 else 44):
            d.text((W // 2, y), ln, font=font, fill=col, anchor="ma"); y += int(font.size * 1.45)
        y += 10
    if sub: d.text((W // 2, 660), sub, font=F("r", 17), fill=LINE, anchor="ma")
    return base.convert("RGB")

PROMPT = ("Design a wall-mount shelf bracket in 6061-T6 aluminum: an L with 80 mm legs, 40 mm wide, a 4 mm inside fillet "
          "and two M5 clearance holes in the wall leg. Each bracket carries 250 N at the outer end of the shelf. Start at 3 mm "
          "thick to keep it light, check it with FEM, and thicken it only as much as needed for a safety factor of 2 against "
          "yield. Tell me the final stress, deflection and weight.")

def prompt_card():
    base = Image.new("RGBA", (W, H), BG); d = ImageDraw.Draw(base); header(d, base)
    d.text((80, 120), "The prompt", font=F("s", 20), fill=GEN)
    d.rounded_rectangle((80, 160, W - 80, 520), 18, fill=PANEL, outline="#D9D4C7")
    y = 190
    for ln in textwrap.wrap(PROMPT, 72):
        d.text((110, y), ln, font=F("r", 27), fill=CAD); y += 40
    d.text((80, 560), "Next: the MCP tool calls Claude made, and what AnkusDrive returned.", font=F("r", 20), fill=LINE)
    return base.convert("RGB")

frames = []  # (image, seconds)
def hold(im, s): frames.append((im, s))
hold(card([("Design a shelf bracket that passes FEM", F("b", 44), CAD), ("Claude drives FreeCAD through AnkusDrive's MCP tools", F("r", 26), LINE)], logo=True), 3.0)
hold(prompt_card(), 7.0)
img = lambda n: byn[n]["images"][0]
FAIL, PASS = RED, OK
def run_calls(lo, hi, img0, badge, cap, step=0.22, img_at=None, verdict=None):
    cur_img = img0
    for n in range(lo, hi + 1):
        if byn[n]["images"]: cur_img = byn[n]["images"][0]
        vis = [byn[k] for k in range(1, n + 1)]
        dur = max(step, min(1.2, byn[n]["elapsed_s"] * 0.25)) if byn[n]["tool"] in ("fem_run", "fem_mesh") else step
        frames.append((frame_main(vis, n, cur_img, badge, cap, verdict=None), dur))
    return cur_img
vis_to = lambda n: [byn[k] for k in range(1, n + 1)]
# pass 1
c1 = "Pass 1, 3 mm: Claude sketches the L profile, pads it 40 mm, pockets the two M5 clearance holes and fillets the inside corner."
im = run_calls(1, 14, None, "Pass 1 · 3 mm", c1)
hold(frame_main(vis_to(14), 14, im, "Pass 1 · 3 mm", "check_shape: one watertight solid. Now the FEM setup: wall face fixed, 250 N down on the shelf tip, AL6061-T6 from the materials corpus."), 2.5)
im = run_calls(15, 28, im, "Pass 1 · 3 mm", "Second-order mesh, CalculiX solve, then the results and a stress render.")
hold(frame_main(vis_to(28), 28, img(27), "Pass 1 · 3 mm", "Peak von Mises 297.7 MPa against a 276 MPa yield: safety factor 0.93. The 3 mm bracket fails.", RED, ("SF 0.93  ✗", FAIL)), 4.0)
hold(frame_main(vis_to(28), 28, img(27), "Pass 1 · 3 mm", "Claude: bending stress scales about with 1/t², so t ≥ 3·√(297.7 / 138) = 4.41 mm. Try 4.5 mm.", CAD, ("SF 0.93  ✗", FAIL)), 4.5)
# pass 2
im = run_calls(29, 56, img(27), "Pass 2 · 4.5 mm", "Pass 2, 4.5 mm: same model and load case, rebuilt at the new thickness and solved again.", step=0.12)
hold(frame_main(vis_to(56), 56, img(55), "Pass 2 · 4.5 mm", "152.6 MPa: safety factor 1.81, still short. The 4 mm fillet doesn't scale with thickness, so the 1/t² guess was optimistic.", RED, ("SF 1.81  ✗", FAIL)), 4.5)
hold(frame_main(vis_to(56), 56, img(55), "Pass 2 · 4.5 mm", "Claude: refitting the two runs gives σ ∝ t^-1.65, so t ≥ 4.78 mm. Round up to 5 mm sheet.", CAD, ("SF 1.81  ✗", FAIL)), 4.5)
# pass 3
im = run_calls(57, 84, img(55), "Pass 3 · 5 mm", "Pass 3, 5 mm: rebuild, mesh, solve.", step=0.12)
hold(frame_main(vis_to(84), 84, img(83), "Pass 3 · 5 mm", "124.2 MPa: safety factor 2.22. Tip deflection 1.20 mm, mass 83.4 g. It passes. (Deformation exaggerated for display.)", OK, ("SF 2.22  ✓", PASS)), 5.0)
hold(frame_main(vis_to(85), 85, img(85), "Pass 3 · 5 mm", "The final bracket: 5 mm 6061-T6, 4 mm inside fillet, two M5 clearance holes.", CAD, ("SF 2.22  ✓", PASS)), 3.0)
# summary
base = Image.new("RGBA", (W, H), BG); d = ImageDraw.Draw(base); header(d, base)
d.text((W // 2, 110), "Three passes, one answer", font=F("b", 38), fill=CAD, anchor="ma")
rows = [("Thickness", "Peak stress", "Safety factor", "Tip deflection", "Mass")]
for n_res, n_mass, t in ((26, 28, "3 mm"), (54, 56, "4.5 mm"), (82, 84, "5 mm")):
    r = byn[n_res]["result"]; m = byn[n_mass]["result"]["mass_kg"] * 1000
    rows.append((t, f'{r["max_vonmises_mpa"]:.1f} MPa', f'{276 / r["max_vonmises_mpa"]:.2f}', f'{r["max_displacement_mm"]:.2f} mm', f"{m:.1f} g"))
xs = [180, 400, 640, 860, 1080]; y = 200
for i, row in enumerate(rows):
    for x, v in zip(xs, row):
        col = LINE if i == 0 else (OK if (i == 3) else RED) if x == 640 else CAD
        d.text((x, y), v, font=F("s" if i == 0 else "r", 26 if i else 20), fill=col, anchor="ma")
    y += 62 if i == 0 else 58
    if i == 0: d.line((120, y - 18, W - 120, y - 18), fill="#D9D4C7", width=2)
d.text((W // 2, 470), "85 real MCP tool calls  ·  2nd-order tet mesh  ·  wall face fixed, 250 N at the tip", font=F("r", 20), fill=LINE, anchor="ma")
d.text((W // 2, 540), "pip install ankusdrive", font=F("m", 28), fill=GEN, anchor="ma")
d.text((W // 2, 590), "github.com/gchen19/AnkusDrive  ·  ankusdrive.com", font=F("s", 22), fill=CAD, anchor="ma")
d.text((W // 2, 670), "Tool calls and numbers are as AnkusDrive 0.6.0 returned them; playback is sped up.", font=F("r", 16), fill=LINE, anchor="ma")
hold(base.convert("RGB"), 6.0)

os.makedirs(OUT, exist_ok=True)
lst = open(f"{OUT}/frames.txt", "w")
for i, (im, s) in enumerate(frames):
    p = f"{OUT}/f{i:04d}.png"; im.save(p); lst.write(f"file '{p}'\nduration {s:.3f}\n")
lst.write(f"file '{OUT}/f{len(frames)-1:04d}.png'\n"); lst.close()
print(len(frames), "frames", round(sum(s for _, s in frames), 1), "s")
