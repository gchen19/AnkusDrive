# AnkusDrive for FreeCAD

A small FreeCAD workbench that connects AI apps to FreeCAD through
[AnkusDrive](https://github.com/gchen19/AnkusDrive), an MCP server that drives
FreeCAD's Python API for mechanical design, drawings and FEM.

AnkusDrive itself is a separate program: your AI app starts it, and it runs
FreeCAD (`freecadcmd`) in the background. This workbench helps you set it up from
inside FreeCAD. It adds no Python packages to FreeCAD.

## What it does

The **AnkusDrive** workbench has one toolbar and one menu with three commands:

- **Check setup** finds the `ankusdrive` program (on PATH, or in pipx's and uv's
  default folders), shows the FreeCAD it will drive, and runs `ankusdrive doctor`
  against this FreeCAD, which lists each check and the exact fix for anything
  missing. If AnkusDrive is not installed, it shows the one install step.
- **Connect an AI app** shows the MCP entry for Claude Desktop, Claude Code or
  Cursor with full paths, pointed at this FreeCAD's `freecadcmd`. It can add the
  entry to Claude Desktop's or Cursor's config file (the old file is kept as a
  `.bak-<time>` copy, and every other server in it is kept) or run Claude Code's
  `claude mcp add` for you. The dialog says up front that the AI app will use
  AnkusDrive with your full permissions: keep the app's approval prompt on and read
  each tool call before you allow it.
- **AnkusDrive website** opens the documentation.

## Requirements

- FreeCAD 1.1.x or 26.3.
- AnkusDrive installed on the same computer: `pipx install ankusdrive`
  (Python 3.10 or newer).

On Linux, a FreeCAD AppImage runs from a folder that changes every time it starts,
so the workbench leaves the FreeCAD path out of the AI app's config there and lets
AnkusDrive find FreeCAD itself. AnkusDrive's README explains how to extract the
AppImage for a fixed path.

## Install

Open **Tools > Addon Manager**, search for **AnkusDrive** and install it, then
restart FreeCAD and pick **AnkusDrive** in the workbench selector.

## Source and issues

The workbench is developed in the `freecad-addon/` folder of
[gchen19/AnkusDrive](https://github.com/gchen19/AnkusDrive) and published to that
repository's `freecad-addon` branch, which is what the Addon Manager installs.
Report problems at <https://github.com/gchen19/AnkusDrive/issues>.

License: Apache-2.0.
