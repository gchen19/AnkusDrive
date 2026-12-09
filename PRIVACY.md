# Privacy Policy

_Effective 2026-11-23. Applies to AnkusDrive: the PyPI package `ankusdrive`, the
`ankusdrive-<version>.mcpb` desktop extension, and the MCP server they run._

AnkusDrive is software you run on your own computer. It drives your local FreeCAD
installation. It has no accounts, no servers of its own, and no telemetry.

## What AnkusDrive collects

**Nothing.** AnkusDrive does not collect, transmit, sell or share personal data, usage data,
analytics, crash reports, or the contents of your models. The maintainer receives no
information about you or how you use it. The one way model content can leave your machine is
a `visual_review` call you have explicitly enabled, which sends rendered images of a part to
Anthropic (see [Network access](#network-access)).

## Network access

By default the AnkusDrive code makes **no network requests**: no telemetry and no update check.
The single exception is the opt-in `visual_review` tool, described below. Otherwise network
traffic happens only in these cases, each one run by other software and each one started by you:

- **Installing or updating.** `pip`, `pipx` or `uv` download AnkusDrive and its dependencies
  from PyPI. Claude Desktop may download `uv` from GitHub to set up the extension. These are
  governed by those services' own policies.
- **`ankusdrive setup`**, when you choose to install optional solver packages. It runs `pip` in
  your environment.
- **Your MCP host.** The application you connect AnkusDrive to, such as Claude Desktop, another
  AI client, or an IDE, sends your prompts together with AnkusDrive's tool inputs and results
  to its AI model provider. That transfer is governed by the host's and the provider's privacy
  policies, not this one. AnkusDrive itself sends nothing anywhere.
- **`visual_review`, only if you turn it on.** This tool asks Anthropic's Claude for an
  independent visual check of a part. It runs only when all three hold: `ANKUSDRIVE_VISUAL_REVIEW=1`
  is set, `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is set, and the optional `anthropic`
  package is installed (`pip install 'ankusdrive[review]'`). Otherwise it returns a "disabled"
  result and sends nothing. When it does run, each call sends the **Anthropic API**
  (api.anthropic.com, or the `ANTHROPIC_BASE_URL` you set) a few rendered PNG views of the one
  part you named, at 512 px, plus the intent text: what you passed, or the part's
  `declare_intent` contract. No model file, document, file path or other tool data is sent.
  Your own Anthropic account carries the request, and Anthropic's commercial terms and privacy
  policy govern it (https://www.anthropic.com/legal/privacy). The result's request ID is
  logged to the server's stderr.
- **Third-party software you install** alongside AnkusDrive: FreeCAD, CalculiX, Gmsh, OpenFOAM,
  Elmer, SU2 and the other optional solvers. It runs locally under its own terms.

## Data AnkusDrive stores on your computer

Everything below stays on your machine:

| What | Where | How long |
|---|---|---|
| Configuration: paths to FreeCAD and optional solvers | `~/.config/ankusdrive/config.toml` (Windows: `%APPDATA%\ankusdrive\config.toml`), or the path in `ANKUSDRIVE_CONFIG` | until you delete it |
| Files you ask it to write: saved documents, exports, drawings, reports, lockfiles, project and item registries | the paths or directories you pass to a tool | until you delete them |
| Solver working directories and renders | `<system temp>/ankusdrive-cases` (`ANKUSDRIVE_CASE_ROOT` to move it), or a `workdir` / `case_dir` you pass | kept so you can inspect the deck a result names, then reaped oldest-first past 64 directories or 4 GB, never within an hour of last being written (`ANKUSDRIVE_CASE_KEEP` / `ANKUSDRIVE_CASE_MAX_GB` / `ANKUSDRIVE_CASE_GRACE_S`; `ANKUSDRIVE_KEEP_SCRATCH=1` keeps everything). A directory you supply is never touched |
| Background job results and open documents | the running server's memory | until the job is discarded or the server exits |
| A journal of this session's tool calls (tool names, arguments, trimmed results), kept so the session can be exported as a script | the running server's memory | until the server exits |
| Alongside a call that reached an external solver, where that solver resolved: its path or module and the substrate it ran through | the same in-memory journal | until the server exits |
| **Only if you turn it on** (`ANKUSDRIVE_JOURNAL_DIR`, or `journal_dir` in the config file; off by default): the same journal on disk — one file per server session holding the environment header (AnkusDrive / Python / FreeCAD versions, OS and machine architecture, install kind, substrate) and, per call, the tool name, full arguments (including `run_script` code), the trimmed result, a SHA-256 digest of the full result, the path and SHA-256 of each input file a call opened, a numeric fingerprint of each shape a call built (counts, volume, area, a hash of its vertex positions), the agent's `note_rationale` text and requirement ids on the call it explains, solver paths, and timestamps; and, when AnkusDrive runs from a git clone, its commit hash and whether the checkout had local changes | `session-*.jsonl` files in the directory you name, readable only by your user account where the OS supports it | kept up to 50 files / 512 MB, oldest deleted first — or, with `ANKUSDRIVE_JOURNAL_FORMAL=1` (formal mode), never deleted by AnkusDrive at all — never the running session's file or one written in the last hour (`ANKUSDRIVE_JOURNAL_KEEP` / `ANKUSDRIVE_JOURNAL_MAX_MB` / `ANKUSDRIVE_JOURNAL_GRACE_S`); a single session past 64 MB keeps arguments and digests but not result bodies (`ANKUSDRIVE_JOURNAL_FILE_MAX_MB`). Delete the files any time |
| **Only for a save you ask it for** (`save_document(..., attach_provenance=True)`; off by default, per call, no journal directory needed): the record `journal_export` gives for that document — the replay script with the tool arguments of the calls that built it (file paths, document and object names, title-block fields, `run_script` code), the environment (AnkusDrive / Python / FreeCAD versions, OS and machine architecture, install kind, substrate), each solver it reached with its path (under your home collapsed to `~/…`) and version, and a SHA-256 digest of each result. `ANKUSDRIVE_JOURNAL_REDACT=1` hashes paths and names in it as in the on-disk journal | inside the saved `.FCStd` (the document's `Meta` property), so it goes wherever you send the file. Read it with `ankusdrive journal export file.FCStd` | until the file is saved again without the flag, which removes it. FreeCAD keeps it if it re-saves the file |

A transcript you export with `session_transcript` carries that environment with it —
AnkusDrive / FreeCAD / Python versions, your OS and machine architecture, and each
solver's path and version — so that the analysis in it can be audited. Absolute paths
are rewritten relative to `WORKDIR` and a solver path under your home directory is
collapsed to `~/…`, so the script says which install ran without naming you. It is
still a description of your machine: read it before sharing, or export with
`provenance=False`. AnkusDrive never sends it anywhere; where it goes is your choice.

The on-disk journal is not rewritten that way: it is your own record on your own disk,
so it keeps absolute paths, document names and whatever else your tool arguments
contained. If those are sensitive — a client's name in a file path or a title block —
set `ANKUSDRIVE_JOURNAL_REDACT=1` too. String values that look like paths, and names
and labels (document names, title-block fields and the like), are then stored as
SHA-256 hashes in arguments, results and error messages, as are `note_rationale` text and
requirement ids, and solver paths under your
home directory as `~/…`. `run_script` code is never redacted, because it is the
analysis being recorded. A redacted journal still proves *which* file or result was
used — hash the candidate and compare — but it can no longer be replayed, and a short,
guessable name can be recovered from its unsalted hash by trying candidates: redaction
keeps names out of a file you share, it is not encryption.

## Sharing and retention

AnkusDrive shares no data with the maintainer or any third party, apart from what an
opted-in `visual_review` call sends to Anthropic, as described above. It keeps no records beyond
the local files listed above, which you control and can delete at any time.

## Children

AnkusDrive is a developer and engineering tool. It collects no data from anyone, including
children.

## Changes

Changes to this policy are made in this file. Its history on GitHub is the change log:
https://github.com/gchen19/AnkusDrive/commits/main/PRIVACY.md

## Contact

Questions about this policy: open an issue at https://github.com/gchen19/AnkusDrive/issues.
For a security or privacy vulnerability, use GitHub's private vulnerability reporting, as
described in [`SECURITY.md`](SECURITY.md), not a public issue.
