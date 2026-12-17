# The analysis sidecar: `ankusdrive.sidecar/1`

A STEP file carries geometry and nothing else. To analyse a part exported from any
CAD tool, an analysis also needs to know what the part is made of, which faces are
bolted to the wall, where the load goes, and what the result has to meet. A sidecar
is a JSON file beside the STEP file that carries those, bound to that one STEP file.

- Code: [`ankusdrive_analysis.sidecar`](../packages/ankusdrive-analysis/src/ankusdrive_analysis/sidecar/)
  (stdlib only, no FreeCAD).
- JSON Schema: [`schema.json`](../packages/ankusdrive-analysis/src/ankusdrive_analysis/sidecar/schema.json),
  draft 2020-12. It is the source of truth for the document's shape; the validator
  walks it instead of restating it.
- Examples: [`examples/sidecar/`](../packages/ankusdrive-analysis/examples/sidecar/),
  a generated 100 x 20 x 10 mm block and two sidecars for it, one binding faces by
  STEP id and fingerprint and one by geometric rules.
- Tests: [`tests/test_sidecar.py`](../tests/test_sidecar.py).

This is step 3 of [#573](https://github.com/gchen19/AnkusDrive/issues/573).

## Opening a STEP file with its sidecar

`ankusdrive`'s `step_open` tool takes the sidecar's path, opens the STEP file it
names, and binds every name, refusing rather than guessing:

1. the sidecar must validate;
2. the STEP file must still have the SHA-256 in `geometry.sha256` (pass
   `check_step: false` to open a changed file on purpose);
3. every solid must bind to exactly one body by volume and centroid;
4. every region must bind to exactly the faces it declares.

Any problem returns `{"ok": false, "stage", "problems"}` (stage `sidecar`,
`step_file`, `bodies` or `regions`) and opens nothing. On success a new document
holds one object per body, named after it, at the file's own coordinates, and the
reply gives each body's handle and each region's faces as `{handle, tag, face}`
refs. In the FEM tools, `{"region": "<name>"}` stands for every face of that region
(for example `fem_add_constraint(kind="fixed", refs=[{"region": "root"}])`).
Each face is found again by its tag on the body's current shape, as a tag ref is,
so an edit that renumbers the faces keeps the region on its own faces, and one that
removes a face makes the region an error instead of moving it. The journal records
the STEP file as well as the sidecar, with both hashes, and a replay lists both as
prerequisites.

FreeCAD's STEP reader does not report STEP entity ids, so through FreeCAD a listed
face binds by its fingerprint alone, and the `step_id` entries are not compared. A
fingerprint that fits two faces is refused as ambiguous, as it is without ids.
Tests: [`tests/test_step_open.py`](../tests/test_step_open.py) (needs FreeCAD).

## Checking a STEP file with no CAD session: `step_check`

The `ankusdrive-analysis` MCP server's `step_check` tool takes the same sidecar path
and binds it the same way, through a *geometry backend*: a package registered under
the `ankusdrive_analysis.backends` entry point. Installing `ankusdrive` registers
FreeCAD's (`ankusdrive.backend`), which runs a FreeCAD worker of its own; the
server's `geometry_backends` tool lists what is installed. It refuses on the same
four stages, and never leaves the model open.

Once every name binds, it answers what geometry alone can, as result rows
`sidecar_requirements` takes, and judges the requirements with them:

- `volume` (mm3) and `mass` (kg, from the material's density: the material object's
  `density_kg_m3`, or the library card's) per body, and for the whole model in rows
  with no `body`;
- `min_clearance` (mm) when there are two or more bodies. With `body`, it is how
  close any other body comes to that body; with `region`, how close any body other
  than the region's own comes to its faces (measured for each region a
  `min_clearance` requirement names); with neither, how close any two bodies come.
  Overlapping bodies have clearance 0 and are listed under `interfering`. A model
  with one body leaves its clearance requirements unanswered.

FEM quantities stay unanswered, so `passed` is null until they are answered: pass
`step_check`'s `results` with the FEM results to `sidecar_requirements`.
Tests: [`tests/test_step_backend.py`](../tests/test_step_backend.py) (needs FreeCAD)
and, with a stand-in backend, [`tests/test_analysis_mcp.py`](../tests/test_analysis_mcp.py).

## Units

Lengths are millimetres everywhere (`length_unit` must say `"mm"`). Every other
quantity carries its unit in its field name: `vector_N`, `pressure_MPa`,
`vector_Nmm`, `acceleration_mm_s2`, `density_kg_m3`, `youngs_modulus_MPa`. A
requirement states its unit, and a unit other than the one its quantity is stated
in is refused rather than converted.

## The document

```json
{
  "format": "ankusdrive.sidecar/1",
  "length_unit": "mm",
  "geometry": {
    "file": "cantilever_block.step",
    "sha256": "<SHA-256 of the STEP file's bytes>",
    "bodies": [{"id": "block", "step_id": 168, "volume_mm3": 20000.0,
                "centroid": [50, 10, 5], "material": "AL6061-T6"}]
  },
  "tolerance": {"length_mm": 0.01, "area_rel": 0.001, "angle_deg": 0.1, "volume_rel": 0.0001},
  "regions": {
    "root": {"faces": [{"step_id": 106, "fingerprint": {"kind": "planar", "area": 200.0,
                        "centroid": [0, 10, 5], "normal": [-1, 0, 0]}}]},
    "top":  {"rule": {"kind": "planar", "normal": [0, 0, 1], "extreme": "max"}, "count": 1}
  },
  "loads": [{"id": "tip_load", "type": "force", "region": "tip",
             "vector_N": [0, 0, -200], "load_case": "tip"}],
  "constraints": [{"id": "wall", "type": "fixed", "region": "root"}],
  "requirements": [{"id": "REQ-STR-01", "quantity": "max_von_mises", "comparison": "<=",
                    "limit": 120, "unit": "MPa", "load_case": "tip"}],
  "source": {"tool": "my-exporter", "version": "1.0", "data": {}}
}
```

| Key | What it holds |
|---|---|
| `geometry.file` | The STEP file, relative to the sidecar. |
| `geometry.sha256` | The lock: the SHA-256 of that file's bytes. |
| `geometry.bodies[]` | One entry per solid: `id`, optional `step_id` (its `MANIFOLD_SOLID_BREP`), `volume_mm3`, `centroid`, and `material`, either a name from the material library or `{name, youngs_modulus_MPa, poisson_ratio, density_kg_m3, yield_strength_MPa, ultimate_strength_MPa}`, of which the first four are required (a solver cannot run without stiffness, Poisson's ratio and density). |
| `tolerance` | Optional; overrides the defaults shown above. |
| `regions` | Named sets of faces, each either listed (`faces`) or described (`rule` + `count`), optionally limited to one `body`. |
| `loads[]` | `force` (`vector_N`), `pressure` (`pressure_MPa`, positive into the face), `moment` (`vector_Nmm`), all on a region; `gravity` (`acceleration_mm_s2`, optionally one `body`). Each may name a `load_case`; one that names none is in case `"default"`. |
| `constraints[]` | `fixed` and `displacement` (`x_mm`, `y_mm`, `z_mm`, at least one) on a region; `contact` between two `regions` with `behavior` `bonded`, `frictionless` or `friction` (which takes `friction_coefficient`). Constraints apply to every load case. |
| `requirements[]` | `id`, `quantity`, `comparison` (`<=` or `>=`), `limit`, `unit`, and optionally `region`, `body`, `load_case`, `note`. Quantities and their units: `mass` kg, `volume` mm3, `max_von_mises` MPa, `max_displacement` mm, `min_safety_factor` 1, `first_mode` Hz, `min_clearance` mm. `mass`, `volume` and `min_clearance` come from geometry alone and take no load case. |
| `source` | Optional, for the exporting tool's own data (feature history, configuration names). Carried, never read. |

Names (body ids, region names, load and constraint ids, load cases) start with a
letter or `_` and use letters, digits, `_`, `.` and `-`, up to 64 characters.
Requirement ids may start with a digit, and also allow `:`, so `REQ-STR-01` and
`3.2.1` both work.

## Binding names to geometry

A sidecar describes geometry it did not produce, so every binding is checked and
none is guessed.

1. **Hash lock.** The STEP file's SHA-256 must equal `geometry.sha256`. A STEP file
   re-exported after any change gets a new hash and is refused: the faces the
   sidecar names may have moved. Export the sidecar with the STEP file, every time.
2. **Bodies.** Each body binds to the one solid whose volume and centroid match its
   own (or, when the reader sees STEP ids, to the solid with its `step_id`, which
   must also match). A solid no body claims is refused, since it would have no
   material.
3. **Listed faces are bound twice.** A face in `faces[]` gives a fingerprint, the
   surface `kind`, `area`, `centroid`, and where they apply the outward `normal`,
   the `axis` (a line: its sign does not matter) and the `radius`. It may also give
   its STEP `step_id`, the number of its `ADVANCED_FACE` entity. When the reader
   sees STEP ids, the face with that id must also match the fingerprint, otherwise
   the two disagree and the face is refused. When the reader does not, or no id is
   given, the fingerprint must match exactly one face.
4. **Rules.** A `rule` matches faces by `kind`, and any of `normal`, `axis`,
   `radius`, `area` and a centroid `box` (`[min corner, max corner]`). `extreme`
   (`max` or `min`) then keeps the faces furthest along `along` (default: the rule's
   `normal`). The rule must match exactly `count` faces.
5. **Nothing is guessed.** A face that matches nothing is refused with the nearest
   candidates and the reason each missed; two matches are refused as ambiguous. A
   region limited to one `body` of several is refused while the reader has not said
   which body each face is on, rather than searched across every body. The other
   regions still bind, so one moved face does not hide the rest.

Two parts that are symmetric, or a pattern of identical holes, defeat a fingerprint
alone; that is what the STEP id is for, and a rule with a `box` is the way to name
a pattern without listing it.

## Checking a sidecar

```bash
python -m ankusdrive_analysis.sidecar part.sidecar.json   # schema, cross-references, STEP hash
```

From Python:

```python
from ankusdrive_analysis import sidecar
doc = sidecar.load("part.sidecar.json")          # raises SidecarError listing every problem
sidecar.check_step_file(doc, sidecar.step_path(doc, "part.sidecar.json"))
sidecar.resolve_bodies(doc, solids)              # solids/faces as a CAD backend reports them
sidecar.resolve_regions(doc, faces)
sidecar.check_requirements(doc, results)         # no result is not a pass; of several, the worst counts
```

`validate()` checks what the schema cannot: that every region, body and load case a
load, constraint or requirement names exists; that ids are unique; that a library
material exists; that directions, forces and pressures are not zero; that a
requirement's unit is its quantity's unit; and that some load is in the load case a
result requirement reads (case `"default"` when it names none; `first_mode` with no
load case needs no load).

## Changing the format

The format string carries the version. A change that an older reader would
misread (a new required key, a new meaning for an old one) is
`ankusdrive.sidecar/2`; a reader refuses a format it does not know.
