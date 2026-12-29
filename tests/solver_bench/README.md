# Solver benchmark: is the answer right?

Off-design engineering questions, asked through the real `ankusdrive mcp` server over stdio and
checked against references that are neither the tool nor its own closed-form twin. Free: no model,
no API key.

    python3 tests/solver_bench/run.py                       every family whose solvers are installed
    python3 tests/solver_bench/run.py mbd cfd --jobs 2      some families, two at a time
    python3 tests/solver_bench/run.py --case impact-ball    one case
    python3 tests/solver_bench/run.py --adversarial         only the questions no tool should answer
    python3 tests/solver_bench/run.py --fast                no FreeCAD and no solver, in seconds
    python3 tests/solver_bench/run.py --json after.json
    python3 tests/solver_bench/run.py --compare before.json after.json

The per-solver tests ask each tool the textbook case its deck was written for, with the arguments
that make it converge. An engineer asks something else: the default arguments, a real part, a load
in the regime next door. The first run of these cases is why the benchmark exists: AnkusDrive 0.7.0,
with green tests, got 76 of 145 wrong ([the audit](../../docs/SOLVER_AUDIT.md)).

| Verdict | Meaning |
|---|---|
| `right` | Every value within its tolerance, or a refusal where refusing is right, or an answer disowned for the right reason |
| `WRONG` | A value out of tolerance, an answer where refusing is right, or one the tool stands behind on impossible input. The worst outcome: an agent reports it |
| `no answer` | A refusal or crash on a question the tool should answer, or a refusal that does not name what is wrong |
| `known gap` | A `WRONG` that the case explains (`known_gap`) and that stays for now. Does not fail the run. A crash is still `no answer` |
| `skipped` | A solver the case needs is not installed. CI's heavy lanes have them all between them |

## Questions no tool should answer

Most cases ask a good question and check the number. The adversarial ones, marked with a `kind`, ask a
bad one and check that no number comes back with the tool's word behind it:

- `out-of-regime`: the model's assumption is broken. Turbulent flow in a laminar solve, stress past
  yield in a linear one, Mach 0.6 in an incompressible one.
- `wrong-unit`: a value a factor 1e3 to 1e9 off. Viscosity in cP, density in g/cm3, a modulus in Pa.
- `implausible-magnitude`: no such thing exists. A 2 T magnet, a refractive index of 0.5.

The contract for all of them: the tool **refuses**, or it **disowns** the answer. Disowned means a trust
field (`gated`, `trust.trusted`, `valid_range_ok` or `in_band`) is false, none that reads as a yes (the
first three, or `pass`) is true, and the words beside it name what is wrong. A warning beside `gated:
true` is a failure: an agent reads the flag. The limits on plausible magnitudes come from one
table, `ankusdrive_analysis.plausibility`, which `tests/test_plausibility.py` holds to every material
AnkusDrive ships. The rest come from the correlations and standards each tool uses
([the audit](../../docs/SOLVER_AUDIT.md#questions-no-tool-should-answer)). A guard that fires on good
input is a fault too, so each has a unit test just inside its limit.

`--fast` runs the hand calculations through the real server and worker with only FreeCAD's modules left
out, so every pull request checks them. The rest need the solvers and run on the heavy lanes: on
Linux, and on macOS for the few that need SU2, which the Linux image does not have (`--needs su2`).

## Chains of solvers

Every other family asks one solver. `tandem.py` uses several on one problem. Most cases pass one solver's
answer to the next, as an agent does, and check the end of the chain: MuJoCo's joint force, Elmer's
temperatures, OpenFOAM's drag and NGSolve's pull into CalculiX, and an optimised layout solved again as a
solid. Others put one question to several solvers, run one study over two, or hold seven solves running at
once in one server to what each says alone. The moulding solve takes minutes, so its hand-off to CalculiX
is in `tests/test_molding_fill.py`.

## Add a case

Each `FAMILY.py` holds `CASES`, a list of dicts: `id`, `family`, `problem` (one sentence an engineer
would say), `needs` (solver or family names from `solve_capabilities`), `run(m)`, `want` and `reference`.

- `run` calls tools as an agent would and returns `{name: value}`. `m.call(tool, **args)` is one call;
  `m.job(tool, **args)` submits and waits.
- `want` is `{name: [value, tolerance]}`, with the tolerance a number or `"3%"`, or `"refuse"`.
- For a question no tool should answer, `want` is `{"not_trusted": REGEX}` and `run` returns the tool's
  whole reply (`return m.job(...)`). The regex names the physical problem ("mach|compressib"), so that a
  refusal over a misspelt argument does not count. Add `kind`, and `fast=True` if it needs no solver and
  no CAD. If a tool cannot tell the input from a good one, say why in `known_gap`.
- `reference` says where the value comes from: exact mechanics, a published correlation, or another
  solver refined until it stopped moving. Never the tool under test.
- Pass only the arguments a user would. A case that needs a hidden knob to pass is a finding.
- Under a minute each.

When a tool gives a wrong answer in the field, the question belongs here.
