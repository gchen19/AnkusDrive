# AnkusDrive plugin

Lets your coding agent design mechanical parts in [FreeCAD](https://www.freecad.org/):
model parts, make drawings, and check strength with FEM. It works in Claude Code and Codex
and includes the AnkusDrive MCP server plus three skills:

- `design-modularly`: decide where to split a design before you split it.
- `parallel-build`: have several agents build one assembly.
- `release-control`: decide between a new revision and a new part number.

## Before you install

You need these on your computer:

- [FreeCAD](https://www.freecad.org/) 1.1 or 26.3
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Python 3.10 or newer

## Install

Claude Code:

```bash
claude plugin marketplace add gchen19/AnkusDrive
claude plugin install ankusdrive@ankusdrive
```

Codex: run this, then install AnkusDrive from the plugin list.

```bash
codex plugin marketplace add gchen19/AnkusDrive
```

If you added AnkusDrive by hand before (`claude mcp add ankusdrive ...`), remove that
entry, or every tool shows up twice.

The first start downloads the server's Python packages, so it needs a network connection
and takes longer. On a slow connection it can time out, and restarting may not help. Then
download the packages first, and start your agent again when this finishes (macOS and Linux;
for Codex, replace `~/.claude` with `~/.codex`):

```bash
for p in ~/.claude/plugins/cache/ankusdrive/ankusdrive/*/; do
  uv run --project "$p" --frozen --isolated --no-dev --no-build --no-config \
    --no-python-downloads python -c ""
done
```

## Turn on more tools

The plugin starts with modeling, drawings and FEM. To add more, put a `toolsets` line in
`~/.config/ankusdrive/config.toml` (`%APPDATA%\ankusdrive\config.toml` on Windows) and
restart your agent:

```toml
toolsets = "core,drawings,fem,assembly,plm"
```

Use `"all"` for everything. The
[main README](https://github.com/gchen19/AnkusDrive#wiring-it-into-an-mcp-host) lists the
toolsets.

A few tools need an extra Python package, such as MuJoCo for mechanism simulation. The
plugin's environment is locked, so it cannot take them. For those, remove the plugin,
install AnkusDrive with the extra you need, and register that server instead:

```bash
uv tool install 'ankusdrive[mbd]'
claude mcp add ankusdrive -- ankusdrive mcp
```

`setup_status` names the extra a missing tool needs.

## File paths

In Claude Code, a relative path such as `bracket.FCStd` is read from and saved to your
project folder. In Codex, give full paths: a relative one lands in the plugin's own folder,
which the next update replaces.

Don't start a path with `~` in either one. AnkusDrive 0.8.0 does not read it as your home
folder: it saves into a folder named `~`, which in Codex is inside the plugin's folder.

## If something is wrong

**FreeCAD is not found:** if it is installed in an unusual place, put its path at the top of
the same `config.toml`, above any `[section]`, and restart your agent:

```toml
freecadcmd = '/path/to/freecadcmd'
```

Use the file rather than the `ANKUSDRIVE_FREECADCMD` variable: Codex does not pass it
from your shell to the server.

Ask your agent to run `setup_status`. It reports whether FreeCAD was found and how to fix
what is missing. Report problems at
[github.com/gchen19/AnkusDrive/issues](https://github.com/gchen19/AnkusDrive/issues), and
see the [privacy policy](https://github.com/gchen19/AnkusDrive/blob/main/PRIVACY.md).
