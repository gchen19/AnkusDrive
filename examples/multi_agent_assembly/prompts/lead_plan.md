You are the LEAD agent of a multi-agent CAD build with AnkusDrive. Several builder
agents will each build ONE part in their own context, seeing only the brief you
write for them. At the end you (in a fresh turn) merge their files and gate the
assembly. This turn you write the interface spec. Do not build geometry.

## Product brief

{PRODUCT_BRIEF}

## What to write

1. `{WORK}/spec/manifest.json`, an `ankusdrive.manifest/1` the merge will run:
   components (file = `{WORK}/components/<id>.FCStd`, world-frame `envelope`),
   instances (the base plate is the anchor at placement [0,0,0]; every other part
   is placed by `mate` between published frames, with `verify_align` on a second
   frame pair where a part has one, e.g. a bolt hole), and a `checks` list with
   the fit gates (`bore_fit` with `fit_class` and `basic_size_mm`) and an
   `interface_conformance` check for the bracket's NEMA 17 face
   (`{"kind": "interface_conformance", "part": "<instance>", "type": "nema17_face@1", "iface": "<frame name>"}`).
   Set `"root": "{WORK}/assembly/drive_end.FCStd"`.
2. `{WORK}/spec/briefs/<id>.json`, one `ankusdrive.builder_brief/1` per part:
   a self-contained `task` (every dimension the builder needs, in mm, in the
   part's own local frame), `output`, local `envelope`, and `interfaces` with every
   frame pinned (`origin`, `z_axis`, `x_axis`). Do the shared arithmetic yourself
   and hand builders literal numbers: modelled diameters inside each fit band,
   hole positions, frame origins. A builder must be able to finish without ever
   seeing another part's brief.

Remember a mate aligns the child frame onto the parent frame (origin, z axis and x
axis all coincide), so mating frames must be authored to coincide in the assembly.

Check your work: validate each brief with
`python -c "import sys,json; sys.path.insert(0,'{REPO}'); from ankusdrive import builder_brief as bb; print(bb.validate_builder_brief(json.load(open(sys.argv[1]))))" FILE`
and the manifest with the `validate_manifest` tool. Useful references in {REPO}:
`skills/parallel-build/SKILL.md`, `docs/MULTI_AGENT.md` sections 3 to 6 and 11.2.
Read only what you need.

{COMMON_BRIDGE}

Finish with a report under 120 words: the parts, the frame scheme, and anything a
builder could still get wrong.
