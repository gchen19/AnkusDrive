# Multi-agent assembly: split a design so each part fits in a small context

An AI agent can only hold so much at once. This example splits a six-part
assembly across eight agents so that no agent has to hold the whole design:

1. A **lead agent** reads a product brief and writes the contract: one manifest
   and one builder brief per part, with every mating frame pinned.
2. **Six builder agents** run in parallel. Each gets only its own brief, builds
   its one part with AnkusDrive, publishes its mating frames and saves a file.
   None of them ever sees another part.
3. The **lead agent** comes back with a fresh context, merges the six files into
   one assembly and runs the gates: interference, envelope, frame alignment,
   fits and NEMA 17 interface conformance.

Everything here is from one real run (AnkusDrive 0.6.0, FreeCAD 1.1, Claude Code
subagents as the agents), with every AnkusDrive call logged. The same product was
also built by one agent doing all of it, as a baseline.

![The lead agent plans, six builder agents build their parts side by side, then the lead merges and checks them](run/renders/multi_agent_build.gif)

Each builder panel shows the real geometry that agent had built at that point,
replayed from its logged calls, with the call it was on and the context it had
used (the orange mark is what one agent needed for all six parts). The logs keep
each call's order but not its time, so each agent's calls are spread evenly over
its measured run time. An [MP4](run/renders/multi_agent_build.mp4) of the same
animation is beside it.

## The product

A NEMA 17 drive end for a small linear axis ([`brief.md`](brief.md)): base plate,
motor bracket, motor stand-in, Ø5 to Ø8 rigid coupler, Ø8 drive shaft and a pillow
block. It is small on purpose, so that one agent can also do it and the two runs
can be compared.

## What came out

The merge passed every gate on the first try. No part needed reworking.

| Gate | Result |
|---|---|
| Interference | 0 collisions |
| Envelope | every part inside the space the plan gave it |
| Frame alignment | all 6 mates aligned |
| Ø5 motor shaft in coupler, H7/g6 | 0.014 mm clearance (H7/g6 band 0.004 to 0.024) |
| Ø8 drive shaft in coupler, H7/g6 | 0.018 mm clearance (band 0.005 to 0.029) |
| Ø8 drive shaft in pillow block, H7/g6 | 0.018 mm clearance (band 0.005 to 0.029) |
| Bracket face conforms to `nema17_face@1` | pass |
| Mass rollup | 0.717 kg (base plate 0.343, motor stand-in 0.145, pillow block 0.100, bracket 0.065, shaft 0.041, coupler 0.023) |

The single-agent baseline also passed every gate first time and gave the same
total mass.

## Context per agent

![Work context per agent](run/renders/context_per_agent.png)

| Agent | Work context (tokens) | AnkusDrive calls | Wall time |
|---|---:|---:|---:|
| Lead: plan | 69,923 | 2 | 4 min 37 s |
| Builder: base plate | 32,201 | 33 | 48 s |
| Builder: motor bracket | 30,819 | 30 | 45 s |
| Builder: motor stand-in | 27,802 | 26 | 36 s |
| Builder: coupler | 16,480 | 14 | 37 s |
| Builder: drive shaft | 16,205 | 13 | 42 s |
| Builder: pillow block | 26,637 | 20 | 42 s |
| Lead: assemble | 21,831 | 11 | 45 s |
| **One agent does everything** | **85,821** | **217** | **4 min 50 s** |

**How it was measured.** Each agent was a Claude Code subagent, which reports its
context size when it finishes. That number is the size of the context at the end
of the run, not a running total: an agent that read the same 40 KB file three
times came out about 53k above an agent that made no tool calls at all, which
matches three copies of the file and not a growing sum. Every agent started from
the same fixed overhead (the host's own instructions and tool list, 137,645 tokens
here, measured with an agent that made no calls), so the table shows the context
each agent's own work used: its reported size minus that overhead. Raw numbers are
in [`run/metrics.json`](run/metrics.json). A leaner host has less overhead, but the
work numbers don't depend on it.

**What the numbers say.**

- **Every builder needed 16k to 32k tokens.** A builder's context depends on its
  own part, not on how many other parts the product has. A seventh part, or a
  sixtieth, would get its own builder at about the same size.
- **One agent needed 86k for all six parts.** It holds every part's calls and
  results in one context, so it grows with the product.
- **The biggest context in the split run was the lead's planning, at 70k.** The
  lead was told to read AnkusDrive's multi-agent docs before planning
  (`docs/MULTI_AGENT.md` alone is 67 KB), which is likely most of it. The
  contract it wrote is 22 KB for six parts: a 4.8 KB manifest and 1.9 to 3.8 KB
  per brief. That part of the lead's work grows with the number of parts, but
  slowly.
- **Splitting costs more in total.** The eight contexts add up to 242k against
  86k for one agent, because every agent pays to read its instructions and brief,
  and the lead plans before anyone builds. The point of the split is the size of
  the biggest context, not the total.
- **At six parts the split isn't needed.** One agent fits easily. As a rough
  estimate, not a measurement: one agent used about 14k of work context per part
  here, so a 20-part product would need on the order of 280k in one context, while
  each builder would still need about 16k to 32k.
- **It wasn't faster here.** The split run took about 6 min 10 s end to end
  (4 min 37 s planning, 48 s for the six builders in parallel, 45 s assembling)
  against 4 min 50 s for one agent. Planning dominated. The builders themselves
  finished in under a minute side by side.

Tool definitions are a context cost too. The full schemas of AnkusDrive's 287
tools come to about 479,000 characters of JSON, roughly 120k tokens. Every agent
here listed tool names first and pulled full schemas only for the tools it was
about to call. In a normal MCP host, switching off toolsets you don't need does the
same job.

## How the agents talked to AnkusDrive

Each agent had its own `ankusdrive mcp` server and its own FreeCAD worker, the
isolation `docs/MULTI_AGENT.md` recommends (one agent, one server, one file).
[`bridge.py`](bridge.py) starts that server and lets the agent call it from a
shell, and it logs every call to a transcript. `run_script` stayed off, so every
part was built with typed tools.

The contract is the only thing that crosses between agents. The lead pins each
mating frame (origin, z axis and x axis) in the part's own coordinates, and
`merge_assembly` places each part by aligning its frames to its parent's. The fits
are typed `bore_fit` checks in the manifest, and the bracket carries an
`interface_conformance` check against `nema17_face@1`.

## Checking the result

- **Independent re-merge.** The six part files were merged again from a copy of
  the manifest in a fresh server: same result, every gate clean, same volumes
  ([`run/verification/manifest_verify.json`](run/verification/manifest_verify.json),
  [`run/logs/verification_merge.jsonl`](run/logs/verification_merge.jsonl)).
- **Negative control.** A copy of the manifest with a 0.05 mm minimum clearance on
  the pillow block fit, and a NEMA 17 conformance check on the pillow block, was
  merged too. It failed as it should: clearance 0.009 mm radial is under 0.05, the
  pilot bore is Ø8.01 instead of Ø22, and none of the four mounting holes exist
  ([`run/verification/manifest_negative.json`](run/verification/manifest_negative.json)).
  This shows the typed gates run and can fail.
- **Replay.** [`replay.py`](replay.py) plays back every logged call, one fresh
  server per agent, and rebuilds all six parts and the merge with no LLM involved.
  It reproduces the passing merge and the same part volumes.

## Problems found in AnkusDrive along the way

All three are fixed in their own pull requests; the run above used AnkusDrive
as it was before those fixes.

- **A second `pocket` with `through: "wall"` in one body fails** with
  `AttributeError: 'Part.Compound' object has no attribute 'CenterOfMass'`, and
  the call is rolled back. It happened on both the base plate (call 14) and the
  bracket (call 15). The builders worked around it with an explicit depth or
  `through_all`. Issue [#564](https://github.com/gchen19/AnkusDrive/issues/564), fixed in [#567](https://github.com/gchen19/AnkusDrive/pull/567).
- **Calling `merge_assembly` a second time in the same server session fails**
  with `KeyError: "child has no published interface 'mount_a' (has [])"`. A fresh
  server merges the same manifest fine. See
  [`run/logs/verification_merge.jsonl`](run/logs/verification_merge.jsonl).
  Issue [#565](https://github.com/gchen19/AnkusDrive/issues/565), fixed in [#568](https://github.com/gchen19/AnkusDrive/pull/568).
- **`check_shape` reports `shape_type: "Compound"`** for the motor stand-in, which
  is one valid, closed solid (`solids: 1`, `watertight_solid: true`). Issue
  [#566](https://github.com/gchen19/AnkusDrive/issues/566), fixed in [#569](https://github.com/gchen19/AnkusDrive/pull/569).

The agents' own slips, like calling `fit_class` with `nominal` instead of
`basic_size`, are in the logs too.

## Run it yourself

You need FreeCAD 1.1 (`freecadcmd`), AnkusDrive installed in the same Python as
the `mcp` package, and `ANKUSDRIVE_FREECADCMD` pointing at `freecadcmd`.

**Replay the recorded run** (no LLM, under a minute):

```sh
python examples/multi_agent_assembly/replay.py /tmp/drive_end
```

On AnkusDrive as it was for the run, the two `pocket` calls that failed live fail
again, and so does one `fit_class` call with a wrong argument name. Once the
pocket fix ([#567](https://github.com/gchen19/AnkusDrive/pull/567)) is in, those
two pockets succeed, the bracket builder's later retry is the call that errors
(it cuts holes that are already there), and the merge still passes every gate.

**Run it live** with any agent host that can start subagents and give them a
shell:

1. For each agent, start a bridge: `python bridge.py serve <run>/<agent>`.
2. Fill in a prompt from [`prompts/`](prompts/) with
   `python render_prompt.py prompts/<template>.md <run>/<agent> <work dir> [component brief.json]`.
3. Run `lead_plan.md`, then one `builder.md` per part in parallel, then
   `lead_assemble.md`. For the baseline, run `single_agent.md` on its own.

**Redraw the pictures** with `python render_assembly.py run/stl run/renders` and
`python make_metrics.py`, which need numpy, matplotlib and Pillow only. The
animation needs FreeCAD for its first step:
`python make_parallel_gif.py snapshot /tmp/anim`, then
`python make_parallel_gif.py render /tmp/anim`.

## Files

| Path | What it is |
|---|---|
| [`brief.md`](brief.md) | The product brief every run started from |
| [`prompts/`](prompts/) | Prompt templates for the lead, the builders and the single agent |
| [`bridge.py`](bridge.py), [`render_prompt.py`](render_prompt.py) | Per-agent MCP bridge with call logging, and the prompt filler |
| [`replay.py`](replay.py) | Rebuilds the run from the logs, no LLM |
| [`make_parallel_gif.py`](make_parallel_gif.py) | Replays each builder to capture its part after every feature, then draws the animation |
| [`render_assembly.py`](render_assembly.py), [`make_metrics.py`](make_metrics.py) | Draw the colour renders and the context chart |
| `run/multi/spec/` | The lead's manifest, the six builder briefs, its generator script and the lock file |
| `run/multi/scripts/` | Helper scripts the agents wrote to batch their calls |
| `run/logs/` | Every AnkusDrive call, one file per agent, with private paths removed |
| `run/multi/renders/`, `run/renders/` | AnkusDrive's own renders of the merge, and the animation, colour renders and chart |
| `run/single/` | The single-agent baseline's spec, scripts and renders |
| `run/stl/` | World-placed STL of each part from the verified merge |
| [`run/metrics.json`](run/metrics.json) | Context, calls and timing per agent, with the method |

Paths in the logs are relative: `run/multi` is the split run's work folder and
`run/single` the baseline's. The bridge used for the live run mislabelled tool
errors as successes; that is fixed in `bridge.py`, and the logs' `is_error` flags
were corrected from the error text.
