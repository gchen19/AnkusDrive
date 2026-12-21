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

### FreeCAD 26.3 (December 21, 2026)

Repeated on FreeCAD 26.3.0 (conda-forge, Python 3.14, bundled Addon Manager
2026.9.26) on Linux under a virtual display, with a clean user profile, driving the
real windows from a script inside FreeCAD. Screenshots are in
[`screenshots/26.3/`](screenshots/26.3/).

- **Listing.** With `https://github.com/gchen19/AnkusDrive`, branch `freecad-addon`,
  added as a custom repository, the Addon Manager lists AnkusDrive with its icon,
  version, tags, description and maintainer. This Addon Manager reads a custom
  repository's `package.xml` before install, which 1.1.3's did not.
- **Install.** The addon's page shows this README; Install downloads the branch zip
  and reports "AnkusDrive was installed successfully". `Mod/AnkusDrive` then holds
  only the branch: `package.xml`, `LICENSE`, `README.md`, `AnkusDriveWorkbench/`.
- **Workbench.** After a restart AnkusDrive is first in the workbench selector, and
  its toolbar and menu show the three commands. Check setup without AnkusDrive shows
  FreeCAD 26.3.0, its `freecadcmd`, "ankusdrive ✗ not found" and
  `pipx install ankusdrive`. Connect fills in all three apps' entries, with the bare
  `ankusdrive` command and the write and run buttons turned off.
- **With AnkusDrive 0.6.0 installed** (`uv tool install ankusdrive` from PyPI):
  Check setup finds it in `~/.local/bin` and runs `--version` and `doctor`. Doctor
  reports FreeCAD 26.3.0 from the pinned `ANKUSDRIVE_FREECADCMD`, and "served …
  287 tools over stdio". Connect wrote `~/.cursor/mcp.json` (mode 0600). A second
  press replaced the entry and kept a 0600 `.bak-<time>` copy. "Run it now" for
  Claude Code turns on once `claude` is on PATH (not run here).
- **The re-clone is still there.** When the Addon Manager closes, it replaces the
  zip install with a `git clone` of the default branch (`main`, 226 MB on disk). In
  `addonmanager_workers_startup.py`, `check_workbench()` calls
  `git_manager.repair(wb.url, clone_dir)` for any installed addon without `.git`,
  and `repair()` clones without a branch. After a restart the workbench still loaded
  from the clone (through the root `package.xml`), and Check setup and Connect
  worked.
- `python tests/test_freecad_addon.py`: 24/24 passed on workbench 0.1.0, and 26/26
  on 0.1.1 with the permissions-warning tests. Bandit (the scanner behind
  FreeCAD's public addon reports) found one Low note, `import subprocess`.

Two problems in the test setup, not in the addon: the conda-forge `freecad=26.3`
build lacks `defusedxml`, which the Addon Manager needs to start (fixed with
`conda install defusedxml`), and the sandbox could not reach `freecad.org`, so the
connection check was pointed at a reachable URL.

| | |
|---|---|
| ![](screenshots/26.3/01-addon-manager-listing.png) Listing from the custom repository | ![](screenshots/26.3/02-addon-details.png) The addon's page |
| ![](screenshots/26.3/04-workbench-selector.png) Workbench selector | ![](screenshots/26.3/05-workbench-menu.png) The AnkusDrive menu |
| ![](screenshots/26.3/07-check-setup-doctor.png) Check setup running `doctor` | ![](screenshots/26.3/09-connect-cursor-written.png) Connect: Cursor config replaced, backup kept (0.1.0) |
| ![](screenshots/26.3/10-connect-permissions-warning.png) Connect with the permissions warning (0.1.1) | |

## Listing it in FreeCAD's addon index

Submitting is the maintainer's to do. The rules are in FreeCAD's Addon Academy
(source: [FreeCAD/Addon-Academy](https://github.com/FreeCAD/Addon-Academy),
`Source/Guides/Publishing/Indexed.md` and
`Source/Topics/Addon-Index/Index/Qualities.md`, read December 21, 2026).

### How submission works

Nobody opens a pull request against `Data/Index.json`. The addon author opens an
issue in [FreeCAD/Addons](https://github.com/FreeCAD/Addons/issues/new/choose) with
the **Addon - Addition** template, which asks for the repository URL and optional
notes. (The Codeberg mirror and the forum's Addons subforum are the other two
routes.) A FreeCAD team member reviews the addon against the *Qualities* page and
works through anything missing with the author. Once it complies, the author is
asked to make a new release or tag, and the team adds the entry. The Addon Manager
shows it about a day later; its cache refreshes every four hours.

The entry they would add, in the shape of the three MCP addons already listed
(`freecad-mcp-bridge` on `release`, `RobustMCPBridge` on `released`,
`freecad-mcp-plus` on `main`, all `"curated": false`):

```json
"AnkusDrive": [
  {
    "repository": "https://github.com/gchen19/AnkusDrive",
    "git_ref": "freecad-addon",
    "branch_display_name": "freecad-addon",
    "freecad_min": "1.1.0",
    "zip_url": "https://github.com/gchen19/AnkusDrive/archive/refs/heads/freecad-addon.zip",
    "curated": false
  }
]
```

### Checked against the Qualities page

Met:

- Repository public and older than 30 days (created April 24, 2026), with an
  active maintainer and issue tracker.
- Python 3, FreeCAD's PySide only, no Python dependencies, so no allow-list request.
- A valid `package.xml`: workbench content, `classname` matches `InitGui.py`,
  Apache-2.0 matches `LICENSE`, `freecadmin` 1.1.0. Works on the latest FreeCAD
  (26.3, above).
- Its commands, toolbar and menu stay in its own workbench. Nothing runs at import
  except registering the workbench. No network access until a command is used.
- AI-agent rules: the addon sends nothing to any AI service and runs no listener;
  AnkusDrive talks to the AI app over stdio only. The config it writes has no
  auto-approve setting. The MCP `run_script` tool is off by default and takes code
  inline, so the agent's approval prompt shows the code. Config files and backups
  are written 0600. The name and icon don't suggest an official Anthropic, Cursor
  or FreeCAD product.

To fix or decide before submitting:

1. **Done in workbench 0.1.1:** the AI-agent rules ask a bridge to warn, inside
   FreeCAD, that connected agents act with the user's full permissions. The Connect
   dialog now opens with that warning, in the dialog rather than a tooltip. It says
   the AI app's approval prompt is the check and not to auto-approve AnkusDrive's
   tools (screenshot `26.3/10-connect-permissions-warning.png`, checked in FreeCAD
   26.3). Publish it to the `freecad-addon` branch after merge.
2. **The root `package.xml` breaks one rule.** Qualities requires the
   `<url type="repository">` `branch` to match the branch the manifest lives on,
   and main's copy says `freecad-addon`. The re-clone above is why main has it, and
   that clone also puts 226 MB of the whole repository into users' `Mod` folders.
   The clean fix is a separate repository (for example `ankusdrive-freecad-addon`)
   whose default branch is the addon: then a re-clone fetches only the addon, main
   needs no `package.xml`, and the branch rule holds. Otherwise, keep this layout
   and explain it in the submission notes.
3. **Show user testing.** The guide says an addon "with no evidence of user testing
   … is not yet suitable for inclusion". Ask a few users to install it as a custom
   repository (a forum, Discord or Reddit post) and link their feedback.
4. **Add the `addon` topic** to the GitHub repository. It already has `freecad`, and
   the guide recommends both.
5. **Release the branch.** Bump `<version>` and `<date>` in both `package.xml` files
   with every change (see "How it is published"), and tag the release the reviewer
   asks for.
6. Optional: report the branch-less `repair()` clone to
   [FreeCAD/AddonManager](https://github.com/FreeCAD/AddonManager). The three listed
   MCP addons on non-default branches are affected the same way. Add SPDX headers
   (`# SPDX-License-Identifier: Apache-2.0`) to the three Python files. The legacy
   `InitGui.py` layout is permitted, but the guide prefers `freecad/<ModName>/`.

Then open the **Addon - Addition** issue with the repository URL. In the notes,
give the `freecad-addon` branch, what AnkusDrive is and that it is installed
separately (`pipx install ankusdrive`), link to this page's test results, and attach
the screenshots.
