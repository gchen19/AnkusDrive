# ankusdrive-analysis

<!-- mcp-name: io.github.gchen19/ankusdrive-analysis -->

AnkusDrive's CAD-neutral analysis layer: engineering checks on STEP plus a sidecar
file, from any CAD. The FreeCAD server (`ankusdrive`) sits on top of it.

It holds AnkusDrive's pure-Python engineering math: hand calculations,
manufacturing screens, the materials and standards corpora, and the solver case
writers and parsers. Nothing in it imports FreeCAD or `ankusdrive`. In AnkusDrive,
`ankusdrive.analysis.X` is an alias for `ankusdrive_analysis.X`.

It also defines the analysis sidecar, `ankusdrive.sidecar/1`: a JSON file beside a
STEP export that carries what STEP cannot (materials per body, named face regions,
loads, constraints, requirements), locked to that STEP file by its SHA-256. The
format, and how its names bind to faces without guessing, is in
[docs/SIDECAR.md](https://github.com/gchen19/AnkusDrive/blob/main/docs/SIDECAR.md);
[`examples/sidecar/`](https://github.com/gchen19/AnkusDrive/tree/main/packages/ankusdrive-analysis/examples/sidecar)
has a worked pair.
`python -m ankusdrive_analysis.sidecar FILE` checks one.

It has its own MCP server, `ankusdrive-analysis mcp` (or
`python -m ankusdrive_analysis mcp`), which runs with no FreeCAD:

- the 43 hand calculations and manufacturing checks that need no geometry
  (`bolted_joint_check`, `fatigue_check`, `cost_estimate`, ...). They are written
  once, in `mcp_tools.py`: `ankusdrive mcp` serves the same tools, sending each to
  its FreeCAD worker;
- `sidecar_check` and `sidecar_requirements`, which check a sidecar file and judge
  results against its requirements;
- `geometry_backends`, which lists the installed packages that can open STEP files
  for it, and `step_check`, which opens a sidecar's STEP file with one, binds every
  body and region, measures volume, mass and clearance, and judges the requirements
  those answer. Installing `ankusdrive` (with FreeCAD) registers the FreeCAD backend.

`ankusdrive-analysis tools` lists what it serves.

Install it on its own, or run its server with no install:

```bash
pip install ankusdrive-analysis
uvx ankusdrive-analysis mcp
```

`pip install ankusdrive` installs it too, at the exact version that release pins.
From a git checkout, install both:

```bash
pip install -e packages/ankusdrive-analysis -e .
```

Why it is a separate package:
[issue #573](https://github.com/gchen19/AnkusDrive/issues/573).
