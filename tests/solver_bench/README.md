# Solver benchmark: is the answer right?

Off-design engineering questions, asked through the real `ankusdrive mcp` server over stdio and
checked against references that are neither the tool nor its own closed-form twin. Free: no model,
no API key.

    python3 tests/solver_bench/run.py                       every family whose solvers are installed
    python3 tests/solver_bench/run.py mbd cfd --jobs 2      some families, two at a time
    python3 tests/solver_bench/run.py --case impact-ball    one case
    python3 tests/solver_bench/run.py --json after.json
    python3 tests/solver_bench/run.py --compare before.json after.json

The per-solver tests ask each tool the textbook case its deck was written for, with the arguments
that make it converge. An engineer asks something else: the default arguments, a real part, a load
in the regime next door. The first run of these cases is why the benchmark exists: AnkusDrive 0.7.0,
with green tests, got 76 of 145 wrong ([the audit](../../docs/SOLVER_AUDIT.md)).

| Verdict | Meaning |
|---|---|
| `right` | Every value within its tolerance, or a refusal where refusing is right |
| `WRONG` | A value out of tolerance, or an answer where refusing is right. The worst outcome: an agent reports it |
| `no answer` | A refusal or crash on a question the tool should answer |
| `skipped` | A solver the case needs is not installed. CI's heavy lane has them all |

## Add a case

Each `FAMILY.py` holds `CASES`, a list of dicts: `id`, `family`, `problem` (one sentence an engineer
would say), `needs` (solver or family names from `solve_capabilities`), `run(m)`, `want` and `reference`.

- `run` calls tools as an agent would and returns `{name: value}`. `m.call(tool, **args)` is one call;
  `m.job(tool, **args)` submits and waits.
- `want` is `{name: [value, tolerance]}`, with the tolerance a number or `"3%"`, or `"refuse"`.
- `reference` says where the value comes from: exact mechanics, a published correlation, or another
  solver refined until it stopped moving. Never the tool under test.
- Pass only the arguments a user would. A case that needs a hidden knob to pass is a finding.
- Under a minute each.

When a tool gives a wrong answer in the field, the question belongs here.
