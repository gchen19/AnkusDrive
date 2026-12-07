# Open Compute Project fixtures

AnkusDrive's own test parts are parts AnkusDrive drew. They prove the tools agree
with themselves. Two published [Open Compute Project](https://www.opencompute.org/)
hardware designs are used to test the other thing: that the tools work on what
people actually make, in CAD systems and addons AnkusDrive does not control.

| Fixture | Upstream (pinned) | Licence | What it is | Issue |
|---|---|---|---|---|
| Discovery | [`opencomputeproject/Discovery`](https://github.com/opencomputeproject/Discovery) @ `08f154a` | MIT | A rack enclosure drawn natively in FreeCAD: 26 `.FCStd` files, 12 of them sheet-metal parts built with the SheetMetal addon, assembled with the A2plus addon | [#497](https://github.com/gchen19/AnkusDrive/issues/497) |
| Evenstar | [`opencomputeproject/OCP-Telco-Open_3GPP_RU`](https://github.com/opencomputeproject/OCP-Telco-Open_3GPP_RU) @ `53c42e3` | MIT | An 8T8R 4G/5G radio unit exported from SolidWorks: STEP files from 24 kB to 200 MB, plus two Ansys Icepak archives | [#498](https://github.com/gchen19/AnkusDrive/issues/498) |

Nothing is vendored. The files are fetched into a cache outside the repo, and the
tests that use them skip when the cache is absent.

## Fetching

```bash
scripts/fetch-ocp-fixtures.sh                 # discovery + evenstar  (~250 MB)
scripts/fetch-ocp-fixtures.sh discovery       # 40 MB, git only
scripts/fetch-ocp-fixtures.sh evenstar        # 210 MB, needs git-lfs
scripts/fetch-ocp-fixtures.sh icepak          # +260 MB, only to inspect the archives
```

The cache root is `$ANKUSDRIVE_OCP_FIXTURES`, defaulting to
`${XDG_CACHE_HOME:-~/.cache}/ankusdrive/ocp`. The script is idempotent and re-checks
the pin on every run.

```bash
python3 tests/test_ocp_discovery.py           # ~1 min
python3 tests/test_ocp_evenstar.py            # ~20 s
ANKUSDRIVE_OCP_HEAVY=1 python3 tests/test_ocp_evenstar.py   # + the 200 MB assembly
ANKUSDRIVE_OCP_HEAVY=2 python3 tests/test_ocp_evenstar.py   # + its interference_check, ~1 h
python3 tests/test_step_import.py             # no fixture needed: the regressions
```

## What the fixtures found

Every item below was a defect or a missing capability that no self-authored fixture
could have shown.

### Discovery (#497)

**The sheet tools only worked on parts they had built.** `sheet_unfold`,
`sheet_flat_export` and `sheet_check` develop a flat pattern from a feature model: a
base polygon plus a tree of rectangular flanges. Discovery's parts interleave bends
with pockets and holes, auto-mitre neighbouring flanges, cut reliefs, bend four
edges in one feature and carry closed hems. Rebuilding that from the addon's stored
properties would mean re-implementing the addon.

`ankusdrive/sheet_recover.py` reads the finished solid instead. A constant-thickness
sheet has two skins, each a tangent-continuous chain of planes and cylinders; edge
faces and hole walls meet a skin at 90°, so tangency alone tells a bend from
everything else. Each planar face is unbent by a rigid motion, so real cut-outs
arrive in the flat pattern unchanged.

The addon's stored `thickness`, `radius` and `kfactor` are read off the document
without importing the addon, and are treated as declarations to check, not as
geometry.

The check that makes this trustworthy is independent of the unfolder: at K = 0.5 the
neutral fibre is the mid-surface, so unfolding conserves volume exactly. The flat
blank must hold the material the solid holds.

| Part | t (mm) | Bends | Flat blank (mm) | Holes / cut-outs | Volume error |
|---|---|---|---|---|---|
| Back_wall | 2.0 | 4 hems | 272.91 × 632.91 | 12 / 0 | 0.05 % (6 countersinks) |
| Bottom | 3.0 | 6 | 1051.41 × 285.75 | 12 / 0 | 0.00 % |
| Door_metalsheet | 1.5 | 7 | 273.65 × 646.00 | 4 / 51 | 0.00 % |
| Horizontal_support_busbar | 3.0 | 2 | 82.58 × 237.90 | 1 / 0 | 0.00 % |
| PSU_Support | 1.5 | 6 | 362.42 × 262.25 | 9 / 0 | 0.00 % |
| Side_wall | 2.0 | 2 + 2 hems | 606.08 × 590.71 | 4 / 1 | 0.00 % |
| Top | 3.0 | 6 | 1052.41 × 285.75 | 1 / 0 | 0.00 % |
| support_power_board_sheet | 1.0 | 2 | 160.00 × 160.71 | 8 / 4 | 0.00 % |
| wall_back_left / right | 2.0 | 7 | 297.01 × 603.00 | 26 / 42 | 0.00 % |
| wall_front_left / right | 2.0 | 7 | 333.01 × 603.00 | 37 or 25 / 35 | 0.00 % |

All twelve develop into one blank. Two details worth knowing:

- `wall_front_left` and `wall_front_right` carry a closed, zero-radius hem. That is a
  sharp crease on one skin and a proper half-cylinder on the other, so the first skin
  misses the hem and fails the volume gate by 4.15 %. The opposite skin is then
  walked and passes. The result says which skin was used.
- The addon's `radius` on a base bend is overridden when the sketch draws its own
  corner arcs, so an undeclared radius is reported but is not a contradiction.

**Fidelity.** The issue asked for the addon's feature model to be rebuilt and for
recovery from the solid to be the lower-fidelity fallback. That is inverted here on
purpose: recovery from the solid is the only path, and it reports `exact` only when
every K was supplied (by the caller or by the addon), the volume gate passes, and
nothing the addon declared is contradicted. Otherwise it reports `correlation`.

**Against the addon's own unfolder (#530).** The addon's unfolder module
(`SheetMetalUnfolder.getUnfold`, v0.8.30 @ `fdb37c3`) imports and runs under
`freecadcmd`, so no GUI was needed. It was run once on the 12 parts at K = 0.5 and
its results are recorded in `tests/fixtures/ocp_discovery_addon_unfold.json`;
`scripts/addon-unfold-reference.py` regenerates the file. AnkusDrive still never
imports the addon. `tests/test_ocp_discovery.py` compares the two:

| | Result |
|---|---|
| Parts the addon unfolds | 7 of 12 |
| Blank area, those 7 | equal to within 4e-7 mm² |
| Flat size | equal to within 0.01 mm |
| Outline length | within 0.04 mm (our arcs are polygons, the addon's are exact) |
| Openings | same count on every part (1 to 55), cut length within 0.02 mm |
| Bend lines | identical on 4 parts; on 3 the addon splits them (below) |

- **Bend lines differ in form on three parts.** On `Bottom`, `PSU_Support` and
  `support_power_board_sheet` the addon emits more, shorter fold edges than
  AnkusDrive draws bend lines (for example 20 + 90 + 20 mm against one 160 mm
  line). That is consistent with the addon drawing one edge per stretch of material
  and AnkusDrive drawing one line the full length of the bend, across any opening
  in it. Only lengths were compared, not positions.
- **The addon produces nothing for five parts**: `Back_wall` and the four corner
  walls stop with "sheet thickness invalid for this face", from each of the six
  largest faces. All five carry a 180° hem, but so does `Side_wall`, which the
  addon unfolds, so the cause is not established. For these five the only check on
  AnkusDrive's flat pattern remains the volume gate.
- **No K-factor difference to report.** Both sides used K = 0.5, the value the parts
  declare. The comparison says nothing about other K values.
- The addon's flat solid for `PSU_Support` is reported invalid by OCC and is 8 mm³
  short of the source; its blank face still matches ours.

**The A2plus assembly.** `Discovery_asm.FCStd` holds 52 placed parts and 112
constraint objects loose in the document, with no container, so no assembly tool
could take it. `open_document` now groups the parts under a view container and
reports it. What A2plus support took: recognising a placed part by its `sourceFile`
and `a2p_Version` properties, and using the source file as the part's identity in
the BOM. Constraints are not solved; the cached placements are used as saved.

*The 10 invalid shapes are not a headless artefact.* Nine are A2plus's own doing: it
stores a multi-solid source part (the busbar is 9 solids, a caster 2, a hinge leaf 5)
as one solid with several shells, which OCC rejects. Every one of those source parts
is valid in its own file. The tenth, the Southco handle, is bad at source: its part
file holds 978 faces, no solid, and a negative volume. Interference results that
involve these ten should not be trusted, and `open_document` names them.

*BOM against the shipped spreadsheet* (`mechanical/Discovery_BOM.xlsx`, 37 rows):

- 21 of the 22 modelled rows agree in quantity.
- **Hinge F6 leaf door: the spreadsheet says 2, the model places 3.** Two of the three
  occupy exactly the same place. `interference_check` reports it as a 7,456 mm³
  clash, which is one leaf's entire volume. This is a real error in the published CAD.
- The model has 4 `aluminum nut_pmm` the spreadsheet does not name (it lists 4 door
  "Rivet").
- 4 standoffs are in the spreadsheet and in the CAD, but inside the power-board
  sub-assembly, which A2plus imported as one part.
- 14 spreadsheet rows are not modelled at all: the PSU, the power board, foam pad,
  cubby parts, cable, and five rows of screws (54 pieces).

*Other tools on the assembly:* `bounding_box` gives 1036 × 248 × 712 mm in 0.8 s;
`mass_properties` 12 s; `interference_check` 61 s for 52 parts and 40 hits, most of
them the expected press-fit overlaps of clinch nuts (12.2 mm³ each) and casters.

*`dfm_check` never answered on the assembly* ([#529](https://github.com/gchen19/AnkusDrive/issues/529)).
The handle's shape is one compound of all 52 parts, 11,123 faces, and the screen
runs three OCC booleans per face against the whole shape it is given. That measured
23 s per face, roughly three days for the call. It is now refused at once, naming
the assembly and its parts. Fanning out per part was rejected: draft and undercut
are relative to one pull axis and scored for one process, and the enclosure's parts
share neither. It would also not have finished, because the cost of one part grows
with the square of its face count (0.03 s per face at 104 faces, 1.2 s per face on
the 2,534-face busbar, about 50 minutes for that part alone). A part of a few
hundred faces is the practical size for a `dfm_check` handle.

### Evenstar (#498)

**There was no STEP import.** The issue set out to measure how the import path
scales. There was none: `open_document` handed a `.stp` to FreeCAD's document
reader, which answered "Invalid project file ... iostream error". `open_document`
now imports STEP, IGES and BREP through FreeCAD's OCAF reader, headless, keeping the
product structure.

**Placements were applied twice.** `interference_check` transformed each directly
held part by its own placement, on top of a shape that already carried it. Nothing
AnkusDrive builds places a part that way, so no test saw it. Every instance of an
imported assembly is placed that way. On the thermal model four identical BGAs,
each rotated 180°, all landed on one spot and were reported as four full-volume
clashes.

**`interference_check` was quadratic.** One OCC boolean per pair: 7.1 million for the
detailed RFSoC board. It was stopped after 10 minutes with no result. With a
bounding-box broad phase it takes about a second.

**The BOM had a row per instance.** An importer creates one object per placement.
Imported instances are now grouped by congruent geometry.

Measured on FreeCAD 1.1.0, one core, 2026-11-27:

| File | Size | Solids | Import | Peak RSS | `interference_check` | BOM rows |
|---|---|---|---|---|---|---|
| RFSoC thermal model | 188 kB | 67 | 0.2 s | 133 MB | < 0.1 s, 0 hits | 13 |
| RFSoC detailed model | 3.6 MB | 3,773 | 6–8 s | 510 MB | 1.0 s (was: never) | 92 |
| PAM board | 5.0 MB | 0 (4,284 surface bodies) | 2.7 s | 339 MB | — | — |
| Full radio unit | 200 MB | 7,050 (7,060 parts, 103 assemblies, 119,466 faces) | 36–40 min | 1.1 GB at import, 4.0 GB during the BOM | 54 min, 859 hits (was: never) | 236 |

**The 200 MB assembly imports, slowly, and should be imported once.** The time is
OpenCASCADE's STEP translator, not AnkusDrive: a bare `Part.read` of the same file
takes 2,226 s against 2,155 s through `open_document`. It is single-threaded and
superlinear in file size (3.6 MB takes 6 s). Saved as a native `.FCStd` the same
assembly is 49 MB, writes in 17 s and reopens in 5 s, and the saved file remembers
it was imported, so the BOM still groups its instances. The heavy test does exactly
this: it converts on the first run, into `converted/` under the cache root, and
reopens afterwards.

On the open assembly: `list_assembly_parts` 57 s, `bounding_box` 9 s
(459.6 × 668.3 × 300.0 mm), `mass_properties` 163 s (7,434,044 mm³ of solid),
`bom_extract` 145 s. The commonest part is an 0402 resistor, 2,028 of them.

**`interference_check` on the full unit: 54 minutes, was never.** With only the
bounding-box broad phase it was stopped at 3 hours with no result
([#528](https://github.com/gchen19/AnkusDrive/issues/528)). The machined chassis
bottom encloses nearly everything, so its box overlaps 6,960 of the 7,060 parts and
29,600 candidate pairs survive. A box test cannot separate a part from the housing
it sits inside. Two further steps make it finish:

- *A middle phase.* If no face of the larger part comes near the smaller part's box,
  their surfaces cannot cross, so the small part is either clear or buried whole,
  and one point decides which. That settles 16,100 of the pairs with no boolean at
  all, including every part that merely sits inside the chassis.
- *Grouped booleans.* The 13,500 pairs left are mostly components seated on a board.
  The main board is one solid with 24,514 faces, and a boolean against it costs
  about 6 s however small the other part is. A large part now takes its small
  neighbours a group at a time, one boolean against parts whose boxes are disjoint:
  1,762 components against that board in about 11 minutes instead of about 3 hours.

The result is complete: 29,599 pairs checked, none failed, 859 overlaps. 414 are
under 1 mm³ (footprints touching), 372 are 1 to 100 mm³, and 73 are larger. The
largest are gaskets drawn uncompressed (41,499 mm³ between the chassis top and its
gasket) and thermal pads drawn through the components they sit on. The volumes match
one-boolean-per-pair runs on every case compared, and the hit lists on the RFSoC
board and the Discovery enclosure are unchanged.

`budget_s` bounds the call: it stops starting booleans after that many seconds and
returns the hits so far with `complete`, the pairs remaining, and the pairs whose
boolean failed. A boolean already running is not interrupted.

**The detailed / thermal pair.** The two RFSoC files are the same board at two levels
of detail: 3,773 solids against 67. The simplification sits inside the detailed
envelope and keeps the 13 package types that carry heat. It is a ready-made case for
checking that a simplified thermal model still represents its detailed parent.

**The Icepak archives hold no results.** Each `.tzr` is a gzipped tar of 13 files,
1.36 GB unpacked: the model, the problem definition, materials, and PCB trace
conductivity maps. There is no solution file, and `main.ice.xml` has an empty
`<results>` block. The model file's object properties are Ansys-encoded, so
component powers cannot be read either. What is readable: ambient 45 °C, 0.5 m/s
side wind, steady, laminar, natural convection by Boussinesq, discrete-ordinates
radiation, solar loading on. The only trace of a solved run is a saved contour
range on the detailed PCB, 58.6 to 100.8 °C, identical in both archives. That is a
colour-bar setting, not a result set. **The Icepak comparison is dropped.**

**Thermal screen.** With no power data in the design, the run states its
assumption: 30 W in the RFSoC, a round number for this class of part, not a datum.
The package is measured off the STEP (35 × 35 × 4.01 mm, 3,011 mm² of surface).
`h_estimate` gives 23.2 W/m²K for a 35 mm plate in 0.5 m/s air at 45 °C with
radiation. `thermal_lumped` then puts the bare package at 474 °C steady. The
conclusion is the useful part: the package needs h·A ≥ 0.545 W/K to stay under
100 °C, about 7.8 times its own surface at that h, which is the job of the
die-cast heatsink housing. A conjugate solve of that housing is the next step and
needs the full assembly.

## How this helps AnkusDrive

- **It finds the bugs self-made fixtures cannot.** Five of the changes above (no
  import, doubled placements, quadratic interference, per-instance BOM, sheet tools
  refusing foreign parts) were invisible to a suite of several thousand passing
  checks, because every one of those checks ran on geometry AnkusDrive had built.
- **It is ground truth with a paper trail.** Discovery ships a human-maintained BOM
  and Evenstar ships a simplified thermal model beside its detailed one. Both are
  independent answers to hold a tool's output against. The BOM comparison already
  found a real error in published CAD.
- **It sets honest performance numbers.** "How big an assembly can I open" now has a
  measured answer per file size, and worker timeouts can be set from data.
- **It is the interop story.** Most real mechanical work arrives as STEP from
  SolidWorks or as FreeCAD files built with addons. Both now have a pinned,
  reproducible, licensed example to regress against.
- **It is evaluation material for agents.** These are realistic tasks with
  checkable answers: unfold this enclosure wall and report the blank size, find the
  duplicated part, reconcile the CAD with the BOM, decide whether this package needs
  a heatsink. They fit the reliability and tool-selection evals better than
  synthetic parts do.
- **It is demo material.** A real rack enclosure flat-patterned to DXF and a real
  radio unit opened and checked are more persuasive than a bracket.

## Open follow-ups

- Bend lines appear to be drawn across openings in a bend, where the SheetMetal
  addon splits them. Bend-line positions are not yet compared, and it is not decided whether `sheet_flat_export` should do the same.
- Five Discovery parts have no second opinion: the addon's unfolder fails on them.
- Zero-radius creases on both skins of one part: the opposite-skin fallback handles
  a crease on one side only. The volume gate reports the other case; it does not
  solve it.
- Formed features (louvres, dimples, embosses) are reported as not developable.
- `interference_check` reports a failed boolean only when called with `budget_s`
  (under `untested`); the bare list still cannot say a pair was not tested.
- `interference_check` on the full radio unit still takes 54 minutes on one core.
  The time is now a few dozen grouped booleans against very large parts.
- `dfm_check` on one very large part is still slow: the screen is quadratic in face
  count, so the 2,534-face busbar takes about 50 minutes (extrapolated from 10
  faces). `optics_moldability_check` and `moldability_check` share the per-face
  machinery and the same limit on a large part; they refuse an assembly as
  `dfm_check` does.
- Solving A2plus constraints is out of scope; cached placements are used.
- A conjugate heat-transfer run of the Evenstar heatsink housing, once component
  powers are available from a source other than the Icepak archives.
