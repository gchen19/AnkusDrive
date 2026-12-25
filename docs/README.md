# AnkusDrive docs — index

Orientation for the `docs/` tree. The top-level [`README.md`](../README.md)
describes what AnkusDrive *is*; these docs go deep on individual subsystems and
record the design decisions behind shipped work.

Docs fall into two kinds:

- **Living reference** — describes current behavior; keep it accurate as the
  code changes.
- **Design record (shipped)** — a kickoff/plan/scoping doc for work that has
  since landed. Kept as a decision/rationale record (and referenced from code
  and tests), not a to-do list. Don't read these as a description of what's
  *missing* — check git log / the README for current state.

---

## Living reference

| Doc | What it covers |
|---|---|
| [`ROADMAP.md`](ROADMAP.md) | The Phase 1/2 slice record (Slices 1–6, all shipped; Status sections frozen at 2026-04-25). Read as a changelog — current state is the top-level README, and what's next is the issue tracker. Kept because the slice vocabulary is cited from code and tests. |
| [`DESIGN_HIERARCHY.md`](DESIGN_HIERARCHY.md) | The design-control / PLM layer — recipes, relations, families, items, lifecycle, ECO/change, interface registry, projects. Scoping + rationale. |
| [`MULTI_AGENT.md`](MULTI_AGENT.md) | Agent-team partition + merge architecture; the merge primitives and gates. |
| [`SIMULATION_TOOLS.md`](SIMULATION_TOOLS.md) | The analysis-family catalog + result schemas (pure-Python oracle vs external-solver split). |
| [`SIMULATION_EXAMPLES.md`](SIMULATION_EXAMPLES.md) | Per-family proof harness (toy problems with known answers). Every family in it has shipped; the tier tags now record build cost, not status. |
| [`SIMULATION_NEXT.md`](SIMULATION_NEXT.md) | The normative `fidelity`/`band_pct` + escalation contract (asserted by `tests/test_cost.py`, `test_dfx.py`, `test_convection.py`), plus the Tier A/B record of why each family was built. Its own sequence is fully executed. |
| [`SOLVER_AUDIT.md`](SOLVER_AUDIT.md) | December 2026: every solver family asked off-design questions, what was wrong, what is still weak, and which other open-source solvers are worth adding. |
| [`CONTAINER_SUBSTRATE.md`](CONTAINER_SUBSTRATE.md) | Running the OpenFOAM-backed families (CFD, FSI, molding fill, meshbridge) inside the prebuilt solver container: `ANKUSDRIVE_SUBSTRATE=container`, the same-path scratch mount, in-container paths. |
| [`REVIEWER_GUIDE.md`](REVIEWER_GUIDE.md) | For anyone evaluating the Claude Desktop extension, including directory reviewers: install, a `setup_status` check, three example prompts with expected results (each run as `tests/test_reviewer_scenarios.py`), the default configuration, troubleshooting. |
| [`OCP_FIXTURES.md`](OCP_FIXTURES.md) | The two pinned Open Compute Project designs used as third-party fixtures (Discovery enclosure, Evenstar radio unit): how to fetch them, what they found, measured import scaling, and open follow-ups. |
| [`MOLDING_FILL_SOLVER.md`](MOLDING_FILL_SOLVER.md) | Injection-molding fill/pack/cool/warp solver reference + gotchas. |
| [`RENDERING.md`](RENDERING.md) | Render support matrix, install, limitations. |
| [`RENDER_WORKBENCH.md`](RENDER_WORKBENCH.md) | Photoreal rendering architecture + operator guide. |
| [`RENDER_RENDERER_INSTALL.md`](RENDER_RENDERER_INSTALL.md) | Per-renderer provisioning detail (6 backends). |
| [`RENDER_TEXTURE_CHECK.md`](RENDER_TEXTURE_CHECK.md) | Manual QA runbook for POV-Ray textures. |
| [`SIDECAR.md`](SIDECAR.md) | The `ankusdrive.sidecar/1` format: the file beside a STEP export that carries materials, named face regions, loads, constraints and requirements, and how its names bind to faces. |
| [`freecad-addon/`](freecad-addon/README.md) | The FreeCAD workbench for the Addon Manager: how it is built, published and tested, screenshots from FreeCAD 1.1.3, and the steps to list it in FreeCAD's addon index. |

## Design records (work shipped)

Archived under [`archive/`](archive/) — kickoff/plan/scoping docs whose work has
landed. Useful for *why* something was built the way it was; not a description of
current gaps.

| Doc | Shipped work it scoped |
|---|---|
| [`PHASE_2_PLAN.md`](archive/PHASE_2_PLAN.md) | Core mechanical-design surface (PartDesign, FEM decomposition, multi-doc, transactions). |
| [`SIMULATION_SPRINTS.md`](archive/SIMULATION_SPRINTS.md) | The P0–P3 simulation tiers (marked ✅ complete). |
| [`SIMULATION_P2_KICKOFF.md`](archive/SIMULATION_P2_KICKOFF.md) | P2 solver provisioning. |
| [`SIMULATION_P3_KICKOFF.md`](archive/SIMULATION_P3_KICKOFF.md) / [`SIMULATION_P3_GEOMETRY_DRIVEN.md`](archive/SIMULATION_P3_GEOMETRY_DRIVEN.md) | P3 geometry-driven solves + optics. |
| [`ADVANCED_TOYS_KICKOFF.md`](archive/ADVANCED_TOYS_KICKOFF.md) / [`ADVANCED_TOYS_PLAN.md`](archive/ADVANCED_TOYS_PLAN.md) | The advanced toy-problem batches. |
| [`KICKOFF_techdraw_export.md`](archive/KICKOFF_techdraw_export.md) | Headless TechDraw PDF/SVG/DXF export. |
| [`KICKOFF_drawing_manufacturable.md`](archive/KICKOFF_drawing_manufacturable.md) | Drawing completeness + legibility gates. |
| [`KICKOFF_validate_the_artifact.md`](archive/KICKOFF_validate_the_artifact.md) | The validate-the-artifact oracle + sim-from-CAD items. |
| [`KICKOFF_simulation_video_capture.md`](archive/KICKOFF_simulation_video_capture.md) | Review-video capture (motion → GIF, modal/thermal/CFD fields). |
| [`KICKOFF_molding_pack_cool_warp.md`](archive/KICKOFF_molding_pack_cool_warp.md) | Molding packing/cooling/warpage stages (see `MOLDING_FILL_SOLVER.md` for the live reference). |
| [`DESIGN_TO_SPEC_KICKOFF.md`](archive/DESIGN_TO_SPEC_KICKOFF.md) | Epic #222, closed 2026-08-03 — wind tunnel, trust layer, performance contracts. Also carries the CFD gotchas worth not rediscovering. |
| [`VALIDATE_THE_ARTIFACT.md`](archive/VALIDATE_THE_ARTIFACT.md) | RFC §11.10 geometry-realizes-declaration, delivered — the companion record to `KICKOFF_validate_the_artifact.md`. |
| [`AIRTIGHT_INVARIANTS_PLAN.md`](archive/AIRTIGHT_INVARIANTS_PLAN.md) | Issue #19, closed — functional-invariant checks for enclosed-flow parts (`declare_intent`/`verify_intent`). |
| [`PUBLISHING_PLAN.md`](archive/PUBLISHING_PLAN.md) | Getting to a pip-installable package and an MCP listing. Phases A/B shipped (`ankusdrive` on PyPI); C (Smithery) is closed, the service shut down; D is tracked in epic #303. |

> **Note:** several of these are cited from source code and tests (e.g.
> `ankusdrive/realize.py`, `ankusdrive/solvers.py`, `ankusdrive/worker.py`, `tests/`)
> via their `docs/archive/…` path. If you relocate one again, update the
> referencing code in the same change.

## Galleries

The render galleries live in [`../artifacts/rendering/`](../artifacts/rendering/)
alongside the rest of the showcase — `render_gallery*.png` (the material library,
one grid per renderer) and `render_renderers_gallery.png` (the same part in Gold
across all six backends). The `RENDER*` docs above embed them inline.
