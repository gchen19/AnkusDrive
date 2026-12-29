"""Starts the AnkusDrive MCP server for the Claude Code and Codex plugin.

The plugin ships no AnkusDrive code: ``uv run --frozen`` builds the environment in
uv.lock next to this file, and this starts the server ``ankusdrive mcp`` starts,
with two defaults a plugin needs.
"""
import os


def main() -> None:
    # `uv run --isolated` gives a throwaway environment, which prefix detection reads
    # as an ordinary venv and answers with `pip install` hints that cannot work here.
    # "uvx" is the install kind with the right advice.
    os.environ.setdefault("ANKUSDRIVE_INSTALL_KIND", "uvx")

    from ankusdrive import config, toolsets
    # The lean default the Claude Desktop extension uses, unless the user chose their
    # own in the environment or config.toml. Set before mcp_server registers tools.
    if not (config.get(toolsets.ENV) or "").strip():
        os.environ[toolsets.ENV] = ",".join(toolsets.BUNDLE_DEFAULT)

    from ankusdrive.mcp_server import run
    run()


if __name__ == "__main__":
    main()
