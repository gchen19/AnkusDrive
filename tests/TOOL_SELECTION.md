# Tool selection eval (#508)

A client model picks an AnkusDrive tool from its name and description alone. With
280+ tools, several of them look alike: `fem_modal` / `beam_modal` /
`fem_modal_results`, `section_view` / `add_section_view`, `render_view` /
`render_photoreal`, and every `*_screen` / `*_submit` pair.
`test_tool_annotations.py` checks that annotations exist and
`test_toolsets_budget.py` checks the list's size. Neither checks whether a
description tells two tools apart. This eval does.

- Corpus: `tests/tool_selection_cases.py`. `CLUSTERS` groups the tools that are
  easy to confuse. `CASES` holds about 60 plain-language requests, each with the
  tool(s) that count as a correct first call. The `controls` cluster holds
  unambiguous requests.
- Harness: `tests/test_tool_selection.py`.

## Free mode (default; runs in fast-checks)

```bash
python3 tests/test_tool_selection.py
```

No FreeCAD, no API key, under a second. It checks:

- The corpus is well formed. Ids are unique, each `accept` tool belongs to its
  cluster, and no request names its answer.
- Every tool the corpus names is a registered `@mcp.tool()` in exactly one
  toolset family. This parses `mcp_server.py` with `ast` and doesn't import it.
- No tool description is empty or shorter than 40 characters.
- Every case's accepted tools are in the toolset the paid run would expose.
- The paid path runs offline against a fake client. The checks cover the request
  shape (tools sent as `name`/`description`/`input_schema` only, in `tools/list`
  order, `cache_control` on the last tool only, `tool_choice: auto`), grading,
  confusion counting, cost math, and response-cache keying.
- When `mcp` is importable (locally, via `run_all.sh`), the same checks run against
  the **live** `tools/list` served over stdio. This tier also prints the size of
  each tool block the paid run will send.

## Paid mode

```bash
ANTHROPIC_API_KEY=sk-... RUN_RELIABILITY=1 .venv/bin/python3 tests/test_tool_selection.py
```

Each case makes one `messages.create` call with these inputs:

- the server's real `tools/list` schemas;
- a short system prompt that frames a CAD assistant and says the named objects
  exist;
- the request as the user message;
- `tool_choice: auto` and `max_tokens` 4096. Current models think before they
  call a tool.

The grade is the **first `tool_use` block's name**. It is `pass` if that name is in
`accept` and `wrong` otherwise. `no_tool` means the model answered in text.
`refusal` and `max_tokens` stop reasons are recorded as their own outcomes.

| Env | Meaning |
|---|---|
| `TOOL_SELECTION_MODEL` | alias (`opus`/`sonnet`/`haiku`) or full ID; default `sonnet` (via `orchestration/claude_models.resolve_model`) |
| `TOOL_SELECTION_TOOLSETS` | `bundle` (default) or `all`. See below |
| `TOOL_SELECTION_CASES` | comma list of case ids and/or cluster names |
| `TOOL_SELECTION_TRIALS` | queries per case (default 1); n = cases × trials, each trial its own cache entry. Costs roughly trials × the output and cache reads |
| `TOOL_SELECTION_LOADING` | `eager` (default), `search_bm25`, `search_regex` or `client_search`. See [Deferred loading](#deferred-loading-514) |
| `TOOL_SELECTION_MIN` | exit 1 if overall accuracy is below this (e.g. `0.8`) |
| `TOOL_SELECTION_REFRESH=1` | ignore cached responses |

### Which tools the model sees

The default, `bundle`, sends the Claude Desktop extension's default families
(`toolsets.BUNDLE_DEFAULT`: core, drawings, fem) **plus the family of every tool in
the case's cluster**. This is the lean surface a directory user actually gets, and
adding the cluster's families means every confusable member is on screen together.
`beam_modal` (hand_calcs) is therefore visible next to `fem_modal` (fem) even when
the case expects `fem_modal`. Without that, a confusion could never show up. Each
family set is the server's `tools/list` filtered by family, which is what the
server serves with only those families enabled. `test_toolsets_budget.py` asserts
that equality for the bundle default.

`all` sends every family. That is what a pip/uvx/clone install serves by default,
and the hardest case: every distractor from every family is present. Run both
before and after a description rewrite. `bundle` matches most users. `all` is the
worst case.

### Cost

The tool block is large: 115–208 tools, about 31k–86k tokens per family set in
`bundle` mode, and about 128k tokens in `all`. The last tool carries
`cache_control: {"type": "ephemeral"}`, so the block is written to the prompt
cache once per distinct family set and read back by every later case that uses it.
Cases that share a family set run back to back, so they land inside the 5-minute
cache window.

Rough cost of a fresh full run (63 cases) at list prices, with about 1k
output/thinking tokens per case:

| Model | `bundle` (10 tool blocks) | `all` (1 tool block) |
|---|---|---|
| Sonnet 5.5 | ~$2.2 | ~$1.8 |
| Haiku 5.5 | ~$0.1 | ~$0.1 |
| Opus 5.5 | ~$4.5 | ~$3.5 |

Without caching, `bundle` on Sonnet would cost about 3–4× as much. The report
prints both numbers. A rerun with unchanged descriptions is free, because
responses are cached on disk.

### Response cache

Responses are saved under `tests/tool_selection_cache/` (gitignored) as
`<case>.<hash>.<model>.json`. The hash covers the whole request: model, system
prompt, user message, and every tool schema in the block. Editing a description
therefore re-queries exactly the clusters whose block contains that tool. Changing
a tool outside a cluster's families leaves that cluster cached. A run where every
response is already cached never constructs an API client.

## Deferred loading (#514)

`eager` sends every schema up front. That gives an upper bound, not what an agent
user gets. An agent hosting 300+ tools (Claude Code, for one) defers them: the
model sees little or nothing of each tool, calls a search, and only the
definitions the search returns are loaded. Two failures appear that eager mode
cannot show:

- **Never surfaced.** The search doesn't return the right tool, so the model picks
  the best of what it found. The fix is in the description's *search keywords*.
- **Narrowed confusion.** The search returns `beam_modal` but not `fem_modal`, so
  the model never compares the two.

| `TOOL_SELECTION_LOADING` | What the model sees | Mechanism |
|---|---|---|
| `eager` | every schema in the family set | #508, unchanged; its cached responses stay valid |
| `search_bm25` | only the search tool; every MCP tool `defer_loading: true` | Anthropic server-side `tool_search_tool_bm25_20251119` (natural-language queries) |
| `search_regex` | same | server-side `tool_search_tool_regex_20251119` (regex patterns) |
| `client_search` | every deferred tool's **name** in the system prompt, plus a client `tool_search` tool | Claude-Code-shaped. `select:a,b` loads exact names, and other text is a keyword search (top 5). Results go back as `tool_reference` blocks in a `tool_result`, which the API expands into the definitions |

The grade is still the first `tool_use` that isn't a search. Each case also
records every search query, the tools it returned, and `surfaced`: whether any
accepted tool appeared in any result. The report adds discovery recall, per-cluster
recall, searches per case, and a split of the misses:

- **surfaced but picked wrong**: a disambiguation problem. Fix it as in eager mode.
- **never surfaced**: a discoverability problem. Put the words a user would type
  into the right tool's name or description early. Both server variants search
  names, descriptions, argument names and argument descriptions.

A case is capped at 6 calls (`MAX_TURNS`). A `pause_turn` is resumed by sending the
assistant content back. A deferred tool can't carry `cache_control`, so the cache
breakpoint sits on the system prompt instead. With no tool block in context, a
deferred-mode case costs a few thousand tokens plus whatever definitions the
search loads, much less than an eager case.

Run the same corpus three ways and compare them: `eager` vs `search_bm25` vs
`client_search`, with `TOOL_SELECTION_TOOLSETS=all`, since `all` is the case where
deferral matters. Reports are written as `report.<toolsets>.<loading>.<model>.json`.

Limits: this reproduces deferred loading through the API, not a specific agent.
Claude Code's own system prompt, its exact ToolSearch ranking, and its
`mcp__<server>__` name prefix aren't modelled, and neither is how Codex or
OpenCode load tools.

## Reading the report

The run prints the following, and writes the same data to
`tests/tool_selection_cache/report.<toolsets>.<model>.json`:

- overall accuracy and the outcome counts;
- per-cluster accuracy, worst first;
- a **confusion list**: `asked for X -> picked Y  xN  [case ids]`;
- token usage, cost via `orchestration/claude_models.cost_of`, the cost without
  prompt caching, the saving, and what this run actually billed.

## Using the confusion list to rewrite descriptions

1. Start with the confusion row that has the highest count. `fem_modal -> beam_modal x2`
   means `fem_modal`'s description fails to say when it is the right choice. It can
   also mean `beam_modal`'s description claims too much.
2. Read both descriptions side by side, as the model sees them. Find the
   distinguishing fact the user's request carried, such as "no meshing", "already
   solved", "on the drawing" or "don't block". Make that fact appear **early** in
   the right tool's description. Add a "use X instead when …" line to the wrong
   one. The `beam_buckling` → `fem_buckling` cross-reference ("the closed-form twin
   … as `beam_modal` is to `fem_modal`") is the pattern.
3. `<no_tool>` rows mean the model answered in text or asked a question. The text
   is in the report's `cases[].text`. That usually points at the request, not the
   description: the request was ambiguous, so rewrite the case.
4. A miss in `controls` means the harness or the system prompt is wrong. Fix that
   before you trust any other number. The scheduled run (`paid-evals.yml`) fails on
   any `controls` miss, whatever the overall rate (`must_pass_clusters` in
   `tests/paid_eval_baseline.json`).
5. Rerun. Only the clusters whose tool block changed are re-queried. Check that
   `test_toolsets_budget.py` still passes, because longer descriptions spend the
   bundle's token budget.
6. When a new confusable pair turns up, add a cluster and two or more cases to the
   corpus. Write each request as a user would. Don't use the tool's name or copy
   its description's wording.

## Naming check, December 2026

The December 2026 review suggested renaming tools whose names look alike, keeping
the old names as aliases for one minor version. The pairs it named:

- `fillet_edges` / `chamfer_edges` (Part) against `partdesign_fillet` /
  `partdesign_chamfer` (PartDesign);
- `molding_screen`, `moldability_screen`, `moldability_check` and
  `optics_moldability_check`;
- `fem_results` against `fem_modal_results`, `fem_buckling_results` and
  `fem_thermal_results`;
- the `verify_*` tools against `check_shape` and the other `*_check` tools.

A rename is a breaking change: agents, prompts and docs call tools by name, and
journals record the name of every call, so a replay of an old journal depends on
it. So the pairs were measured before anything was renamed.

**Runs.** Both on Haiku 5.5 with eager loading, graded as above. Every figure in
this section comes from the "Tool selection" job log of the run named in the
table: the per-case lines, the per-cluster table, the confusion list and the cost
line. The 12-07 run was dispatched by hand with `suites=tool_selection`,
`model=haiku`, `tool_selection_trials=3`, `tool_selection_toolsets=all` and
`spend_cap_usd=5`. GitHub keeps Actions logs for 90 days by default, so the
numbers are copied here in full.

| Run | Exposure | Trials | n | Accuracy | Misses |
|---|---|---|---|---|---|
| 2026-12-01, [`paid-evals.yml` run 46576170510](https://github.com/gchen19/AnkusDrive/actions/runs/46576170510) | `bundle` | 1 | 63 | 96.8% (61/63) | `cat_browse`, `fdm_quick` |
| 2026-12-07, [`paid-evals.yml` run 47782325903](https://github.com/gchen19/AnkusDrive/actions/runs/47782325903) | `all` (every family, about 128k tokens) | 3 | 189 | 96.8% (183/189) | `fdm_quick` ×3, `chamfer_part` ×2, `modal_psd` ×1 |

The 12-07 run is the hard case: every tool from every family on screen, three
samples per request. The 12-01 run is the lean surface most users get.

**The named pairs.** On the 12-07 run, every case that separates the named pairs
passed:

| Cluster | 12-07 result |
|---|---|
| `molding` | 9/9 |
| `fem_run_results` | 9/9 |
| `shape_checks` | 6/6 |
| `buckling` | 6/6 |
| `fillet_chamfer` | 10/12; no Part/PartDesign mix-up (see below) |
| `modal` | 11/12; no tool mix-up (see below) |

The model never picked a PartDesign tool for a Part request or the other way round,
and never mixed up the molding screens, the FEM result readers, or the
verify and check tools.

**The six misses.** None is a naming confusion:

- `fdm_quick` (×3 on 12-07, ×1 on 12-01) picked `mass_properties`, not
  `slice_estimate`. `slice_estimate` takes `volume_mm3` and `bbox_mm`, not a
  handle, and the request names the object 'Bracket'. `mass_properties` is the only
  tool that returns that volume and bounding box, so it is the necessary first
  call. The grade looks at the first call only, so it counts as a miss.
- `chamfer_part` (×2) picked `list_edges`, not `chamfer_edges`. `chamfer_edges`
  needs edge tags, and the request says "the outer edges" without naming them, so
  listing the edges first is the right move. The third trial called
  `chamfer_edges` straight away.
- `modal_psd` (×1) answered in text with no tool call; the other two trials
  called `random_vibration`.
- `cat_browse` missed once on 12-01 (`catalog_nearest`) and passed 3/3 on 12-07.

**Decision.** No rename. The evidence does not show agents confusing the named
tools, and a rename would break existing agents and journal replays for no
measured gain.

**Follow-ups, not done here:**

- `fdm_quick` and `chamfer_part` score a correct first step as a miss. Either
  rewrite the requests to supply what the tool needs (a volume and box; edge tags),
  or let `slice_estimate` take a handle. Either one changes the `bundle` baseline
  and needs a paid run to re-baseline.
- Rerun this check when a tool family is added or a description in these clusters
  is rewritten.

**Cost.** The 12-07 run reported $0.43 at list prices. The `all` tool block is past
Haiku 5.5's 100K-token price tier, which the cost figure does not model, so the real
bill is up to about 5× that, around $2 (see the `paid-evals.yml` header).
