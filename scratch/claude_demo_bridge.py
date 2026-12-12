"""Claude demo recorder: keep one AnkusDrive MCP stdio session open and log every call.

Writes artifacts/claude_demo/transcript.jsonl (via `RUN/transcript.jsonl`; scrub local
paths before committing). The agent (Claude, in a Claude Code session) issues tool
calls through `call`, one at a time or a design pass at a time, and reads each result
before choosing the next step.

  python scratch/claude_demo_bridge.py serve RUN_DIR          # start the session
  python scratch/claude_demo_bridge.py call RUN_DIR TOOL '{"arg": 1}'

Needs the `mcp` package and a resolvable freecadcmd ($ANKUSDRIVE_FREECADCMD).
run_script stays off, as in every default install.
"""
import asyncio, base64, json, os, socket, sys, time
from pathlib import Path


async def serve(run: Path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    run.mkdir(parents=True, exist_ok=True)
    sock, log, n = str(run / "bridge.sock"), run / "transcript.jsonl", [0]
    params = StdioServerParameters(command=sys.executable, args=["-m", "ankusdrive", "mcp"],
                                   env={**os.environ, "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "false"})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            lock = asyncio.Lock()

            async def handle(reader, writer):
                req = json.loads((await reader.read(10_000_000)).decode())
                async with lock:
                    n[0] += 1
                    t0 = time.time()
                    res = await s.call_tool(req["tool"], req.get("args", {}))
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
                           "result": blocks[0] if len(blocks) == 1 else blocks, "images": imgs,
                           "elapsed_s": round(time.time() - t0, 2)}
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


def call(run: str, tool: str, args: dict) -> dict:
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(Path(run) / "bridge.sock"))
    s.sendall(json.dumps({"tool": tool, "args": args}).encode())
    s.shutdown(socket.SHUT_WR)
    data = b""
    while chunk := s.recv(1 << 20):
        data += chunk
    return json.loads(data)


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        asyncio.run(serve(Path(sys.argv[2])))
    else:
        print(json.dumps(call(sys.argv[2], sys.argv[3], json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}), indent=1))
