"""``python -m ankusdrive_analysis``: the same command line as ``ankusdrive-analysis``."""
import sys

from .mcp_server import main

if __name__ == "__main__":
    sys.exit(main())
