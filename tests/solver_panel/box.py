#!/usr/bin/env python3
"""The agent's hands, inside its container: an MCP stdio server with a shell and file access.

agents.py runs Claude Code on the host with none of its own tools, and connects it to this
file through ``docker exec``. So the container needs no network and never holds a
credential, and every arm uses the same shell. ``BOX_SHELL=0`` leaves out ``bash``: the arm
that has AnkusDrive and files only, as in Claude Desktop.

Standard library only: it runs on the image's Python.
"""
import json
import os
import signal
import subprocess
import sys

LIMIT = 30_000
WORK = "/work"
# The solvers' own environment, without the variables that wire AnkusDrive to them.
ENV = {k: v for k, v in os.environ.items() if "ANKUSDRIVE" not in k and not k.startswith("BOX_")}
ENV["PATH"] = os.environ.get("BOX_PATH", ENV.get("PATH", ""))

BASH = {"name": "bash", "description":
        "Run a shell command in /work and return its output. Each call is a new shell. A command "
        "still running at timeout_s is stopped; run a longer one with nohup and & and look back at it.",
        "inputSchema": {"type": "object", "properties": {
            "command": {"type": "string"},
            "timeout_s": {"type": "number", "description": "default 300, at most 900"}}, "required": ["command"]}}
READ = {"name": "read_file", "description": "Read a text file. Paths are relative to /work.",
        "inputSchema": {"type": "object", "properties": {
            "path": {"type": "string"}, "offset": {"type": "integer", "description": "first line, from 1"},
            "limit": {"type": "integer", "description": "lines"}}, "required": ["path"]}}
WRITE = {"name": "write_file", "description": "Write a text file, replacing it. Paths are relative to /work.",
         "inputSchema": {"type": "object", "properties": {
             "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}
TOOLS = ([] if os.environ.get("BOX_SHELL") == "0" else [BASH]) + [READ, WRITE]


def clip(text):
    if len(text) <= LIMIT:
        return text
    return f"{text[:LIMIT // 2]}\n[... {len(text) - LIMIT} characters left out ...]\n{text[-LIMIT // 2:]}"


def bash(command, timeout_s=300):
    timeout_s = min(float(timeout_s), 900)
    p = subprocess.Popen(["bash", "-c", command], cwd=WORK, env=ENV, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout_s)
        tail = "" if p.returncode == 0 else f"\n[exit {p.returncode}]"
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        tail = f"\n[stopped after {timeout_s:.0f} s]"
    return clip(out.decode("utf-8", "replace")) + tail


def read_file(path, offset=1, limit=2000):
    with open(os.path.join(WORK, path), encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    return clip("".join(lines[max(0, int(offset) - 1):][:int(limit)]))


def write_file(path, content):
    path = os.path.join(WORK, path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return f"wrote {len(content)} characters to {path}"


CALLS = {"bash": bash, "read_file": read_file, "write_file": write_file}


def answer(method, params):
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "box", "version": "1"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        try:
            if name not in {t["name"] for t in TOOLS}:
                raise ValueError(f"no tool {name}")
            text, bad = CALLS[name](**(params.get("arguments") or {})), False
        except Exception as e:
            text, bad = f"{type(e).__name__}: {e}", True
        return {"content": [{"type": "text", "text": text or "(no output)"}], "isError": bad}
    return {}


def main():
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" in msg and "method" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": answer(msg["method"], msg.get("params") or {})}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
