"""Write run/metrics.json and run/renders/context_per_agent.png from the measured numbers.

subagent_tokens is the final context size each Claude Code subagent reported at the
end of its run (checked: it is the end-of-run context, not a running total). Every
agent here started from the same fixed harness overhead, measured with an agent
that made no tool calls. Work context = subagent_tokens - that overhead.
"""
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HERE = Path(__file__).resolve().parent / "run"
BASELINE = 137_645  # agent that made no tool calls
CALIBRATION = {"no_tools": 137_645, "read_40kB_file_3x": 190_600}
RUNS = [  # agent, subagent_tokens, agent tool uses, wall seconds, role
    ("lead_plan", 207_568, 16, 277, "multi"),
    ("builder_base_plate", 169_846, 7, 48, "multi"),
    ("builder_motor_bracket", 168_464, 7, 45, "multi"),
    ("builder_motor", 165_447, 5, 36, "multi"),
    ("builder_coupler", 154_125, 6, 37, "multi"),
    ("builder_drive_shaft", 153_850, 8, 42, "multi"),
    ("builder_pillow_block", 164_282, 6, 42, "multi"),
    ("lead_assemble", 159_476, 9, 45, "multi"),
    ("single_agent", 223_466, 32, 290, "single"),
]


def mcp_calls(agent):
    return sum(1 for line in (HERE / "logs" / f"{agent}.jsonl").read_text().splitlines() if line.strip())


rows = [{"agent": a, "role": r, "final_context_tokens": t, "work_context_tokens": t - BASELINE,
         "agent_tool_uses": u, "ankusdrive_calls": mcp_calls(a), "wall_s": s}
        for a, t, u, s, r in RUNS]
multi = [x for x in rows if x["role"] == "multi"]
builders = [x for x in multi if x["agent"].startswith("builder_")]
summary = {
    "single_agent_work_context": rows[-1]["work_context_tokens"],
    "largest_multi_agent_work_context": max(x["work_context_tokens"] for x in multi),
    "largest_builder_work_context": max(x["work_context_tokens"] for x in builders),
    "sum_of_multi_agent_work_contexts": sum(x["work_context_tokens"] for x in multi),
    "multi_ankusdrive_calls": sum(x["ankusdrive_calls"] for x in multi),
    "single_ankusdrive_calls": rows[-1]["ankusdrive_calls"],
    "multi_wall_s_critical_path": 277 + max(x["wall_s"] for x in builders) + 45,
    "single_wall_s": 290,
}
(HERE / "metrics.json").write_text(json.dumps(
    {"method": __doc__.strip(), "harness_baseline_tokens": BASELINE,
     "calibration": CALIBRATION, "agents": rows, "summary": summary}, indent=2) + "\n")

BLUE, ORANGE = "#257de0", "#f47230"
labels = [x["agent"].replace("builder_", "builder: ").replace("_", " ") for x in rows]
vals = [x["work_context_tokens"] / 1000 for x in rows]
cols = [BLUE if x["role"] == "multi" else ORANGE for x in rows]
fig, ax = plt.subplots(figsize=(8, 4.6), dpi=120)
y = list(range(len(rows)))[::-1]
ax.barh(y, vals, color=cols, height=0.62, edgecolor="white", linewidth=2)
for yi, v in zip(y, vals):
    ax.text(v + 1.2, yi, f"{v:.0f}k", va="center", fontsize=9, color="#333333")
ax.set_yticks(y, labels, fontsize=9, color="#333333")
ax.set_xlabel("Context the agent's own work used (thousand tokens)", fontsize=9, color="#555555")
ax.set_xlim(0, max(vals) * 1.15)
for s in ("top", "right", "left"):
    ax.spines[s].set_visible(False)
ax.spines["bottom"].set_color("#bbbbbb")
ax.tick_params(axis="x", colors="#555555", labelsize=8)
ax.tick_params(axis="y", length=0)
ax.grid(axis="x", color="#eeeeee")
ax.set_axisbelow(True)
ax.legend([plt.Rectangle((0, 0), 1, 1, color=BLUE), plt.Rectangle((0, 0), 1, 1, color=ORANGE)],
          ["multi-agent run (8 separate contexts)", "one agent does everything"],
          loc="center right", frameon=False, fontsize=9)
ax.set_title("Each builder needed 16k to 32k tokens; one agent needed 86k", fontsize=11,
             loc="left", color="#222222")
fig.tight_layout()
(HERE / "renders").mkdir(exist_ok=True)
fig.savefig(HERE / "renders" / "context_per_agent.png", facecolor="white")
print(json.dumps(summary, indent=1))
