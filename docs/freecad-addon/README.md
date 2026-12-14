# The AnkusDrive workbench for FreeCAD's Addon Manager

Living reference for `freecad-addon/` (issue #571): what it is, how it is published,
how it was tested, and what listing it in FreeCAD's addon index takes.

## What it is

AnkusDrive itself is a separate program (`pipx install ankusdrive`) that an AI app
starts; it runs FreeCAD's `freecadcmd` in the background. The workbench is the part
a FreeCAD user can find in the Addon Manager. It has one toolbar and one menu with
three commands:

- **Check setup** finds the `ankusdrive` program (on PATH, and in pipx's and uv's
  default folders, which a FreeCAD started from a desktop icon may not have on PATH),
  shows this FreeCAD's version and `freecadcmd`, and runs `ankusdrive --version` and
  `ankusdrive doctor` with that `freecadcmd` pinned. When AnkusDrive is missing it
  shows the one install command.
- **Connect an AI app** shows the MCP entry for Claude Desktop, Claude Code or Cursor
  with full paths. For the apps that read a JSON file it can add the entry to that
  file, keeping every other key and server and saving the old file as
  `<name>.bak-<time>` first; for Claude Code it shows (and can run) `claude mcp add`.
- **AnkusDrive website** opens the docs.

It uses the standard library and FreeCAD's own PySide only, so the Addon Manager
installs no Python packages for it. The Python logic that needs no GUI lives in
`ankusdrive_wb_setup.py` and is tested in `tests/test_freecad_addon.py`.

On Linux, a FreeCAD AppImage runs from a folder that changes on every start, so the
workbench leaves the FreeCAD path out of the entry there and lets AnkusDrive find
FreeCAD itself.

## How it is published

The Addon Manager installs a whole branch and needs `package.xml` at that branch's
root. `freecad-addon/` on main is the source; `scripts/publish-freecad-addon.sh`
makes one commit whose tree is exactly that folder and pushes it to the
`freecad-addon` branch (about 20 KB). Run it after a change to `freecad-addon/` is
merged:

```bash
git switch main && git pull
scripts/publish-freecad-addon.sh --dry-run   # shows the commit it would push
scripts/publish-freecad-addon.sh
```

The branch only moves forward, so installed copies update normally. Bump
`<version>` and `<date>` in `freecad-addon/package.xml` (and the same two lines in the
root `package.xml`) when the workbench changes, so the Addon Manager offers the
update.

### Why main has a package.xml too

With git installed, the Addon Manager (2026.2.19, the one bundled with FreeCAD 1.1.3,
and its current main branch) checks a zip-installed addon for updates by cloning the
repository into its folder, and that clone takes the repository's default branch,
not the branch it was installed from. In testing, the second time the Addon Manager
was opened, `Mod/AnkusDrive` was replaced by a clone of main and the workbench was
gone. The root `package.xml` is a copy of `freecad-addon/package.xml` with its two
paths pointing into `freecad-addon/`, so after that clone the workbench still loads
and the Addon Manager shows it as up to date (screenshot 17). The test checks the two
files agree. Addons whose index entry uses another branch, such as freecad-mcp-bridge
(`release`), are exposed to the same behaviour; reporting it to FreeCAD's
AddonManager project is worth doing.

## How it was tested

FreeCAD 1.1.3 (conda-forge, Qt 6) on Linux under a virtual display, with a clean
user profile, driven from a script inside FreeCAD so every screenshot is the real
window:

1. Added `https://github.com/gchen19/AnkusDrive`, branch `freecad-addon`, as a custom
   repository, opened the Addon Manager, found AnkusDrive, opened its page and
   installed it (screenshots 01 to 10).
2. Restarted FreeCAD: AnkusDrive is in the workbench selector, and its toolbar and
   menu show the three commands. Ran both dialogs without AnkusDrive installed
   (11 to 15).
3. Reopened the Addon Manager, which re-cloned the repository with git as described
   above; restarted again with the main-branch layout and AnkusDrive installed: the
   workbench loads, Check setup runs `--version` and `doctor`, and Connect wrote
   `~/.cursor/mcp.json`, then replaced the entry and kept a backup on the second
   press (`-installed` screenshots, 16 and 17).

The sandbox could not reach `addons.freecad.org` or `freecad.org`, so the Addon
Manager's own catalog and download counts did not load, and only AnkusDrive is
listed. Its connection check was pointed at a reachable address for the test.

What the screenshots show and don't show:

- Before install, a custom repository is listed with a plain icon and no description,
  because the Addon Manager has not read its `package.xml` yet. Once it is in the
  index, the listing has the AnkusDrive icon, description and tags from the catalog.
- The Claude Desktop entry is shown for reference on Linux, which has no Claude
  Desktop release; the Add button works on macOS and Windows, which were not tested
  here.

| | |
|---|---|
| ![](screenshots/01-preferences-addon-manager.png) Addon Manager preferences | ![](screenshots/02-add-custom-repository.png) Adding the custom repository |
| ![](screenshots/05-addon-manager-listing.png) Listing before install | ![](screenshots/07-addon-details.png) The addon's page (its README) |
| ![](screenshots/08-install-result.png) Installed | ![](screenshots/09-addon-details-installed.png) The page after install |
| ![](screenshots/11-workbench-selector.png) Workbench selector | ![](screenshots/13-workbench-menu.png) The AnkusDrive menu |
| ![](screenshots/14-check-setup.png) Check setup, AnkusDrive missing | ![](screenshots/14-check-setup-installed.png) Check setup running `doctor` |
| ![](screenshots/15-connect-claude-code-installed.png) Connect: Claude Code | ![](screenshots/16-connect-cursor-written-installed.png) Connect: Cursor config written |

All 23 screenshots are in [`screenshots/`](screenshots/).

## Listing it in FreeCAD's addon index

Submitting is the maintainer's to do. FreeCAD's index is `Data/Index.json` in the
[FreeCAD/Addons](https://github.com/FreeCAD/Addons) repository; an entry is added
by pull request there. The proposed entry:

```json
"AnkusDrive": [
  {
    "repository": "https://github.com/gchen19/AnkusDrive",
    "git_ref": "freecad-addon",
    "branch_display_name": "freecad-addon",
    "freecad_min": "1.1.0",
    "zip_url": "https://github.com/gchen19/AnkusDrive/archive/refs/heads/freecad-addon.zip"
  }
]
```

Before submitting, read that repository's current contribution notes, which decide
the exact fields and whether new entries start as `"curated": false`. Attach the
screenshots above if the pull request template asks for them.
