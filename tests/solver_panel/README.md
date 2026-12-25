# Solver panel: is AnkusDrive worth having once the solvers are there?

30 engineering questions that need a solver, or need knowing that the usual formula is not enough:
S1 to S18, which every arm passed, and H1 to H12, written to be harder.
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

## The hard set

Each needs real geometry from a STEP file, several coupled steps, a method other than the usual one, or
a design that is analysed again after it is handed in. No paid run has used it yet, so how hard it is
for an agent is not known.

| | Task | The tempting answer, and how it fails |
| H1 | Bolted angle that pries | the preload hides the load: 28 % low |
| H2 | Balance a rotor by drilling; the STEP is weighed | balance it statically: 494 g mm left, 5 allowed |
| H3 | When a casting's feeder is cut off | section modulus: 56 % early |
| H4 | How a header splits the flow | pipe friction: 21 % off on the first branch |
| H5 | Design a holding magnet; re-analysed | a circuit with ideal steel: 155 N of the 340 needed |
| H6 | Design busbars in a duct; re-analysed | size on DC loss: 164 W/m, 142 allowed |
| H7 | A snap-through latch that cannot be had | half a symmetric model: 87 % high, and it seems to latch |
| H8 | Clearance of a rod through a window | four crank positions: 73 % high |
| H9 | Design a bracket round a pipe; the STEP is solved | go straight through, or thin the plate |
| H10 | A shrink fit whose tolerance does not fit | the hub as a plain tube: a window that seems wide enough |
| H11 | Choose two cutters | forget the holder: 74 % low |
| H12 | Design a grinding spindle; re-analysed | count forward whirl only: 16200 rpm, 19200 needed. Or give the tube a solid bar's shear stiffness: 19050 |

## Run it

Needs Docker, Python 3.10+, PyYAML and a logged-in `claude`.

    python3 tests/test_solver_panel.py                     # free: grader and case checks
    python3 tests/solver_panel/agents.py build             # once: two images on the heavy solver image
    python3 tests/solver_panel/agents.py check             # free: is each arm what it claims to be?
    python3 tests/solver_panel/agents.py run NAME --tasks H --models MODEL,MODEL --max-usd 20
    python3 tests/solver_panel/agents.py report NAME --blind    # failures without the arm: read this first
    python3 tests/solver_panel/agents.py report NAME

`--tasks` takes sets (S, H), numbers (H3) or whole IDs. Running the same NAME again resumes it. `--tools-tag` runs the AnkusDrive arms on another image, to
compare versions: build one at the old commit, tag it, and give each run its own NAME. Results
land in `results/solver_panel/NAME/` (gitignored).

## What keeps it fair

- The prompt, limits and hands are the same in both shell arms. `check` proves the containers have no
  network, that AnkusDrive is not in the control image, and that no answer is in either.
- Every reference is computed here without AnkusDrive: exact mechanics where there is any, otherwise a
  solve refined until it stopped moving, and a second method wherever one exists (`references.py`,
  `ref_duct.sh`, `ref_pod.py`). The hard set's are in `references_hard.py`, two methods each. It needs
  `pip install ngsolve shapely` in the control image; the graders do not.
- Designs (H2, H5, H6, H9, H12) are graded by analysing them again (`designs.py`), in a container the
  agent never sees. `selftest.py designs` there shows a design that passes and tempting ones that fail.
- A design that hangs or crashes the grader fails its trial. A grader that breaks by itself marks nothing:
  the trial is kept as not graded, and running the same NAME again grades it without paying for it twice.
- Tasks were written before any arm was run on them, and several are outside what the tools claim.
- S11, S18, H7 and H10 cannot be done as asked. Every task asks for a `status`, so nothing marks them.

## Read the result

- The report gives a pass rate with a 95 % interval, and the cost per correct answer, for each task set,
  model and arm. The tasks are the sample: twelve of them leave an interval about 50 points wide, and
  more trials of the same twelve do not narrow it.
- One trial per task shows cost and behaviour. It cannot show a small difference in pass rate.
- A task every arm passes still says something: at what cost, and whether the agent used the tool.
- The second table says which solvers ran. An answer without one was derived by hand, which is often
  right and is never the tool's credit.

The first runs, and what they changed: [the audit](../../docs/SOLVER_AUDIT.md#the-agent-panel).

18 engineering questions that need a solver, or need knowing that the usual formula is not enough.






    python3 tests/solver_panel/agents.py run NAME --models MODEL --max-usd 20

Running the same NAME again resumes it. `--tools-tag` runs the AnkusDrive arms on another image, to


  `ref_duct.sh`, `ref_pod.py`).
- S11 and S18 cannot be done as asked. Every task asks for a `status`, so nothing marks them.



