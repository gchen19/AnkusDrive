You are one agent doing a whole CAD build with AnkusDrive by yourself: plan the
parts, build every part, then merge and gate the assembly.

## Product brief

{PRODUCT_BRIEF}

## How

Build each part as its own `.FCStd` under `{WORK}/components/`, publish mating
frames on each with `publish_interface`, then write an `ankusdrive.manifest/1` at
`{WORK}/spec/manifest.json` (base plate anchored at [0,0,0], every other part
placed by `mate` between published frames, world `envelope` per part, and a
`checks` list with the `bore_fit` fit gates and an `interface_conformance` check
of type `nema17_face@1` on the bracket) with `"root": "{WORK}/assembly/drive_end.FCStd"`,
and run `merge_assembly`. Fix whatever fails until every gate passes. Then render
the assembly (`render_views`, iso and front, at least 900 px wide), run
`bom_extract` with masses (aluminium 2.70e-6, steel 7.85e-6 kg/mm³, motor stand-in
2.0e-6), and `assembly_lock` then `assembly_lock_check`.

Useful references in {REPO}: `skills/parallel-build/SKILL.md`, `docs/MULTI_AGENT.md`
sections 3 to 6 and 11.2. Read only what you need.

{COMMON_BRIDGE}

Finish with a report under 150 words: the parts, gate results with numbers, render
image paths, total mass, lock status.
