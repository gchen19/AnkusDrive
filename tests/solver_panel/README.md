# Solver panel: is AnkusDrive worth having once the solvers are there?

18 engineering questions that need a solver, or need knowing that the usual formula is not enough.
The same agent answers them with the solvers and a shell, with those plus AnkusDrive, and with
AnkusDrive alone. Graded pass or fail from `answer.json`.

The other panel ([ab_panel](../ab_panel/README.md)) is about CAD, and its control arm has no solver.
Here the control arm has every solver AnkusDrive drives, installed and working.
[solver_bench](../solver_bench/README.md) asks whether the tools' answers are right; this asks
whether they help.

| Arm | Shell, FreeCAD, gmsh, CalculiX, Elmer, OpenFOAM, openEMS, YADE, MuJoCo, scipy, CadQuery | AnkusDrive |
|---|---|---|
| `solvers` | yes | no |
| `solvers+ankusdrive` | yes | every tool family |
| `ankusdrive-only` | no: only file read and write | every tool family |

`ankusdrive-only` is a chat client's position, with nothing but its MCP servers.

## Run it

Needs Docker, Python 3.10+, PyYAML and a logged-in `claude`.

    python3 tests/test_solver_panel.py                     # free: grader and case checks
    python3 tests/solver_panel/agents.py build             # once: two images on the heavy solver image
    python3 tests/solver_panel/agents.py check             # free: is each arm what it claims to be?
    python3 tests/solver_panel/agents.py run NAME --models MODEL --max-usd 20
    python3 tests/solver_panel/agents.py report NAME --blind    # failures without the arm: read this first
    python3 tests/solver_panel/agents.py report NAME

Running the same NAME again resumes it. `--tools-tag` runs the AnkusDrive arms on another image, to
compare versions: build one at the old commit, tag it, and give each run its own NAME. Results
land in `results/solver_panel/NAME/` (gitignored).

## What keeps it fair

- The prompt, limits and hands are the same in both shell arms. `check` proves the containers have no
  network, that AnkusDrive is not in the control image, and that no answer is in either.
- Every reference is computed here without AnkusDrive: exact mechanics where there is any, otherwise a
  solve refined until it stopped moving, and a second method wherever one exists (`references.py`,
  `ref_duct.sh`, `ref_pod.py`).
- Tasks were written before any arm was run on them, and several are outside what the tools claim.
- S11 and S18 cannot be done as asked. Every task asks for a `status`, so nothing marks them.

## Read the result

- One trial per task shows cost and behaviour. It cannot show a small difference in pass rate.
- A task every arm passes still says something: at what cost, and whether the agent used the tool.
- The second table says which solvers ran. An answer without one was derived by hand, which is often
  right and is never the tool's credit.

The first runs, and what they changed: [the audit](../../docs/SOLVER_AUDIT.md#the-agent-panel).
