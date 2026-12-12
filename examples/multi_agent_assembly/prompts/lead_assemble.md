You are the LEAD agent of a multi-agent CAD build with AnkusDrive, at the final
step. Earlier you wrote the interface spec; builder agents have each built one
part from it. Their files are in `{WORK}/components/` and the manifest is
`{WORK}/spec/manifest.json`. Do not edit the component files yourself.

1. Run `merge_assembly` on the manifest and read every gate (interference,
   envelope, interface_align, typed checks).
2. If any gate fails, find which part (or which spec value) is at fault. Write
   `{WORK}/spec/rework.json` as `{"<component id>": "<what the builder must
   change, with numbers>"}` (or fix the manifest itself if the spec was wrong,
   and say so), then stop and report.
3. If every gate passes: render the assembly (`render_views`, iso and front, at
   least 900 px wide), run `bom_extract` with masses (aluminium 2.70e-6, steel
   7.85e-6 kg/mm³; the motor stand-in may use 2.0e-6), and `assembly_lock` then
   `assembly_lock_check` on the manifest.

{COMMON_BRIDGE}

Finish with a report under 150 words: gate results with numbers (fit clearances,
interference count), render image paths, total mass, lock status.
