"""Fill a prompt template for one agent of the multi-agent assembly example.

  python render_prompt.py TEMPLATE RUN_DIR WORK_DIR [COMPONENT BRIEF_JSON_PATH]

Prints the prompt the agent was given. {RUN} is that agent's own bridge directory.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def render(template, run, work, component="", brief_path=""):
    text = (HERE / "prompts" / template).read_text()
    text = text.replace("{COMMON_BRIDGE}", (HERE / "prompts" / "common_bridge.md").read_text())
    text = text.replace("{PRODUCT_BRIEF}", (HERE / "brief.md").read_text().split("\n", 2)[2].strip())
    brief = json.dumps(json.load(open(brief_path)), indent=1) if brief_path else ""
    for k, v in {"{BRIEF_JSON}": brief, "{COMPONENT}": component, "{RUN}": run,
                 "{WORK}": work, "{BRIDGE}": str(HERE / "bridge.py"),
                 "{BRIDGE_DIR}": str(HERE), "{REPO}": str(REPO)}.items():
        text = text.replace(k, v)
    return text


if __name__ == "__main__":
    print(render(*sys.argv[1:]))
