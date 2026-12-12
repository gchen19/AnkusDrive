"""MCP bridge for the multi-agent assembly example: one AnkusDrive MCP stdio session
per agent, every call logged.

Each agent in the example (the lead and every builder) gets its OWN bridge, so its
OWN `ankusdrive mcp` server and freecadcmd worker: one agent = one server = one
file, the isolation docs/MULTI_AGENT.md §7 recommends. The agent (a Claude Code
subagent) reaches its server through this script from its shell, reads each
result, and chooses the next call. Every call is appended to RUN/transcript.jsonl.

  python bridge.py serve RUN_DIR                       # start this agent's server
  python bridge.py tools RUN_DIR                       # one line per tool
  python bridge.py tools RUN_DIR pad pocket            # full schemas for some tools
  python bridge.py call RUN_DIR TOOL '{"arg": 1}'      # one tool call

Needs the `mcp` package and a resolvable freecadcmd ($ANKUSDRIVE_FREECADCMD).
run_script stays off, as in every default install, so agents build with tools.
"""
import asyncio
import base64
import json
import os
import socket
import sys
import time
from pathlib import Path


async def serve(run: Path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    run.mkdir(parents=True, exist_ok=True)
    sock, log, n = str(run / "bridge.sock"), run / "transcript.jsonl", [0]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "ankusdrive", "mcp"],
        env={**os.environ, "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "false"})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            lock = asyncio.Lock()

            async def handle(reader, writer):
                req = json.loads((await reader.read()).decode())  # client shuts down its write side, so read to EOF
                if req.get("op") == "tools":
                    want = req.get("names") or []
                    if want:
                        out = [{"name": t.name, "description": t.description,
                                "inputSchema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)}
                               for t in tools if t.name in want]
                    else:
                        out = [f"{t.name}: {(t.description or '').strip().splitlines()[0][:110]}"
                               for t in tools]
                    writer.write(json.dumps(out).encode())
                    await writer.drain()
                    writer.close()
                    return
                async with lock:
                    n[0] += 1
                    t0 = time.time()
                    try:
                        res = await s.call_tool(req["tool"], req.get("args", {}))
                    except Exception as e:  # report it instead of closing with no reply
                        out = {"n": n[0], "tool": req["tool"], "args": req.get("args", {}),
                               "is_error": True, "result": f"{type(e).__name__}: {e}",
                               "images": [], "elapsed_s": round(time.time() - t0, 2)}
                        with log.open("a") as f:
                            f.write(json.dumps(out) + "\n")
                        writer.write(json.dumps(out).encode())
                        await writer.drain()
                        writer.close()
                        return
                    blocks, imgs = [], []
                    for i, c in enumerate(res.content):
                        if getattr(c, "type", "") == "image":
                            p = run / f"img_{n[0]:03d}_{i}.png"
                            p.write_bytes(base64.b64decode(c.data))
                            imgs.append(str(p))
                        else:
                            try:
                                blocks.append(json.loads(c.text))
                            except Exception:
                                blocks.append(getattr(c, "text", str(c)))
                    out = {"n": n[0], "tool": req["tool"], "args": req.get("args", {}),
                           "is_error": bool(getattr(res, "is_error", getattr(res, "isError", False))),
                           "result": blocks[0] if len(blocks) == 1 else blocks,
                           "images": imgs, "elapsed_s": round(time.time() - t0, 2)}
                    with log.open("a") as f:
                        f.write(json.dumps(out) + "\n")
                writer.write(json.dumps(out).encode())
                await writer.drain()
                writer.close()

            if os.path.exists(sock):
                os.unlink(sock)
            server = await asyncio.start_unix_server(handle, path=sock, limit=50_000_000)
            print("ready", flush=True)
            async with server:
                await server.serve_forever()


def _send(run: str, req: dict):
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(Path(run) / "bridge.sock"))
    s.sendall(json.dumps(req).encode())
    s.shutdown(socket.SHUT_WR)
    data = b""
    while chunk := s.recv(1 << 20):
        data += chunk
    return json.loads(data)


def call(run: str, tool: str, args: dict) -> dict:
    return _send(run, {"tool": tool, "args": args})


if __name__ == "__main__":
    op, run = sys.argv[1], sys.argv[2]
    if op == "serve":
        asyncio.run(serve(Path(run)))
    elif op == "tools":
        out = _send(run, {"op": "tools", "names": sys.argv[3:]})
        print("\n".join(out) if out and isinstance(out[0], str) else json.dumps(out, indent=1))
    else:
        args = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}
        print(json.dumps(call(run, sys.argv[3], args), indent=1))
