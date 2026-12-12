"""Replay the recorded multi-agent run without an LLM.

Every AnkusDrive call each agent made is in run/logs/<agent>.jsonl. This script
plays them back, in order, one fresh `ankusdrive mcp` session per agent (the
same isolation the live run had), into a new output folder, then prints the
lead's merge result. It proves the logged run is the whole story: the parts
and the passing merge come from those calls alone.

    python replay.py OUT_DIR

Needs the `mcp` package and a resolvable freecadcmd ($ANKUSDRIVE_FREECADCMD).
Builders replay one after another here; in the live run they ran in parallel.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = HERE / "run"
ORDER = [
    "lead_plan",
    "builder_base_plate",
    "builder_motor_bracket",
    "builder_motor",
    "builder_coupler",
    "builder_drive_shaft",
    "builder_pillow_block",
    "lead_assemble",
]


def rewrite(obj, out: Path):
    """Map the scrubbed run/multi/... paths onto OUT_DIR."""
    if isinstance(obj, str):
        return obj.replace("run/multi", str(out))
    if isinstance(obj, list):
        return [rewrite(x, out) for x in obj]
    if isinstance(obj, dict):
        return {k: rewrite(v, out) for k, v in obj.items()}
    return obj


async def replay_agent(name: str, out: Path) -> dict | None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    calls = [json.loads(line) for line in (RUN / "logs" / f"{name}.jsonl").read_text().splitlines()
             if line.strip()]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "ankusdrive", "mcp"],
        env={**os.environ, "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "false"})
    last_merge = None
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for c in calls:
                res = await s.call_tool(c["tool"], rewrite(c["args"], out))
                err = bool(getattr(res, "is_error", getattr(res, "isError", False)))
                text = next((b.text for b in res.content if getattr(b, "type", "") == "text"), "")
                if c["tool"] == "merge_assembly":
                    try:
                        last_merge = json.loads(text)
                    except ValueError:
                        last_merge = {"raw": text}
                if err:
                    print(f"  [{name}] call {c['n']} {c['tool']} returned an error: {text[:160]}")
    print(f"{name}: replayed {len(calls)} calls")
    return last_merge


async def main(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    for sub in ("components", "assembly", "renders"):
        (out / sub).mkdir(exist_ok=True)
    spec_src, spec_dst = RUN / "multi" / "spec", out / "spec"
    shutil.copytree(spec_src, spec_dst, dirs_exist_ok=True)
    for f in spec_dst.rglob("*.json"):
        f.write_text(f.read_text().replace("run/multi", str(out)))
    (spec_dst / "manifest.lock.json").unlink(missing_ok=True)  # the lead re-writes it
    merge = None
    for name in ORDER:
        merge = await replay_agent(name, out) or merge
    ok = bool(merge and merge.get("ok"))
    print("merge ok:", ok)
    if merge:
        for gate in ("interference", "envelope", "interface_align", "typed"):
            v = (merge.get("gates") or {}).get(gate, [])
            print(f"  {gate} violations: {len(v)}")
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(Path(sys.argv[1]).resolve())))
