# A/B panel: does Claude do better with AnkusDrive than without it?

26 tasks, each given to the same agent with and without AnkusDrive, graded strictly pass or
fail from the files it leaves (`part.step`, `answer.json`). The other evals in
[RELIABILITY.md](../RELIABILITY.md) show that Claude can use the tools. This one asks whether
they help.

| Group | Tasks | Example |
|---|---|---|
| A. Model from a spec | 3 | Tube with bends in two planes |
| B. Change an existing STEP file | 6 | Three-part change order, nothing else altered |
| C. Parts that must fit | 5 | Adapter plate measured from the two parts it joins |
| D. Analysis | 7 | Peak stress at a fillet, with no textbook answer |
| E. Judgement | 5 | The request misstates the part's thickness, and a twin where it doesn't |

## Run it

Needs Docker, Python 3.10+ and PyYAML.

    python3 tests/test_ab_panel.py                # free: fairness, spend cap, grader self-test (needs cadquery)
    python3 tests/ab_panel/run.py build           # once: two images, about 8 GB
    python3 tests/ab_panel/run.py check           # free: is each arm what it claims to be?
    python3 tests/ab_panel/run.py dry             # free: known answers through the whole pipeline

    # Paid. The cap is required, and running it again resumes.
    ANTHROPIC_API_KEY=sk-... python3 tests/ab_panel/run.py run pilot --max-usd 10
    python3 tests/ab_panel/run.py report pilot --blind    # failures without the arm: read this first
    python3 tests/ab_panel/run.py report pilot

Transcripts, workspaces and verdicts land in `results/ab_panel/NAME/` (gitignored).

## Arms

| Arm | Shell, FreeCAD, CadQuery | AnkusDrive |
|---|---|---|
| `control` | yes | no |
| `tools` | yes | the default bundle (core, drawings, fem) |
| `tools-all` | yes | every tool family |
| `mcp-only` | no: only file read and write | the default bundle |

`mcp-only` is the position of a Claude Desktop user. It matters because an agent with a shell may
never touch AnkusDrive: the report counts the runs that called it. If few did, `tools` against
`control` compares the agent with itself.

## What keeps it fair

- **One difference.** `tools` is the control image plus AnkusDrive. Prompt, model, limits and
  built-in tools are the same, and no prompt names any arm's tooling.
- **No way to look up the answers.** This repo is public, so a container can reach the Claude API
  and nothing else (`proxy.py`). `check` proves it, and proves the answers are in neither image.
- **An independent grader.** It uses CadQuery, not AnkusDrive, in a container with no network. A
  part must match the reference solid to within 2 mm³, as well as the hand-worked volume,
  bounding box and points. The original grader, without the reference solid, passed 12 of 13
  subtly wrong parts. Those are now in `selftest.py`.
- **No hint where the traps are.** Every task asks for a `status`. E1 and E3 each have a solvable
  twin with the same wording, so always saying "conflict" fails as surely as never saying it.

## Read the result

1. Fix unclear wording from `--blind`, before looking at which arm it hurt. Then freeze the tasks.
2. The interval resamples tasks, not trials, because trials of one task aren't independent.
3. With 26 tasks only a large gap shows. In a simulation of 20 tasks at 5 trials, where control
   already passes half of them, a real gain of 30 points on the other half was detected 67% of the
   time, and one of 15 points 29%. "No difference found" is not "no difference". More hard tasks
   help more than more trials.
4. A task control always passes can't show a benefit. Equal passes at lower cost or time is a result.
5. A loss here doesn't say which tools to cut: the panel exercises few of them.

## Pilot, December 22, 2026

One trial per task and arm on Haiku 5.5, $0.56. It tests the panel, not AnkusDrive: one trial can't
rank the arms. Three prompts (C2, C5, E2) were unclear in a first pass, and were reworded and rerun.

| Arm | Passed | Mean cost | Mean turns | Runs that called AnkusDrive |
|---|---|---|---|---|
| `control` | 22/26 | $0.004 | 4.7 | n/a |
| `tools` | 25/26 | $0.005 | 4.4 | 0/26 |
| `mcp-only` | 19/26 | $0.013 | 17.9 | 17/26 |

- **With a shell, the agent never used AnkusDrive.** So the 3-task gap between `control` and `tools`
  is noise between two identical agents, and a measure of how much noise one trial has. Sonnet 5.6
  didn't use it either, in 6 trials of `tools`, and passed all 6.
- **`mcp-only` often picked the wrong tool to open a STEP file.** Four runs tried only `step_open`,
  which needs a sidecar file, and gave up: all four failed (B3, B5, B6, C2). Six used
  `open_document`, which imports plain STEP, and five passed.
- **The panel is near its ceiling** for an agent with a shell. It needs harder tasks before a full
  run of `control` against `tools` is worth paying for.

## Limits

- FreeCAD and CadQuery share the OpenCascade kernel. This removes AnkusDrive from the grading, not
  the kernel.
- D1, D2, D3 and D5 have textbook answers, so control should do well on them.
- Drawings and requests that change over several turns aren't covered.
- `tasks.yaml` is public. Its canary line is there to keep it out of training data; a model released
  after it may have seen it anyway.
- `reference.py`, `selftest.py` and `tasks.yaml` hold the answers. Never mount them for an agent.
