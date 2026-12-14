# ankusdrive-analysis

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
[docs/SIDECAR.md](../../docs/SIDECAR.md); `examples/sidecar/` has a worked pair.
`python -m ankusdrive_analysis.sidecar FILE` checks one.

The split is happening in steps; see
[issue #573](https://github.com/gchen19/AnkusDrive/issues/573) for the plan. The
package is not published yet, so from a clone install it next to AnkusDrive:

```bash
pip install -e packages/ankusdrive-analysis -e .
```
