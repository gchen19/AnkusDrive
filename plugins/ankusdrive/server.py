"""Starts the AnkusDrive MCP server for the Claude Code and Codex plugin.

The plugin ships no AnkusDrive code: ``uv run --frozen`` builds the environment in
uv.lock next to this file, and this starts the server ``ankusdrive mcp`` starts,
with the defaults a plugin needs.
"""
import os


def main() -> None:
    # `uv run --isolated` gives a throwaway environment, which prefix detection reads
    # as an ordinary venv and answers with `pip install` hints that cannot work here.
    # Releases up to 0.8.0 do not know "plugin"; "uvx" is their nearest kind.
    from ankusdrive import config, install_kind, toolsets
    os.environ.setdefault("ANKUSDRIVE_INSTALL_KIND",
                          "plugin" if "plugin" in install_kind.KINDS else "uvx")

    # uv starts this in the plugin's folder, which the next update replaces. Claude Code
    # names the user's project, so relative paths in tool calls resolve there instead.
    # Codex names none; the README tells its users to give absolute paths.
    project = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if os.path.isdir(project):
        os.chdir(project)

    # The lean default the Claude Desktop extension uses, unless the user chose their
    # own in the environment or config.toml. Set before mcp_server registers tools.
    if not (config.get(toolsets.ENV) or "").strip():
        os.environ[toolsets.ENV] = ",".join(toolsets.BUNDLE_DEFAULT)

    from ankusdrive.mcp_server import run
    run()


if __name__ == "__main__":
    main()
