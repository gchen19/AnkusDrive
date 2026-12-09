"""A small synchronous MCP client that runs AnkusDrive's real server over stdio.

The scenario panel (tests/test_reliability_scenarios.py) gives the model the
server's REAL ``tools/list`` and sends every call through the real server, so a
change to a tool's description, schema, validation or error text moves the score.
Layer D and M2 use hand-written schemas dispatched straight to the worker, which
a change to the server can't reach (review item 9).

Plain JSON-RPC over the server's stdin/stdout, so it needs no ``mcp`` package in
the client (the server's interpreter needs one) and no asyncio: agentkit's tool
loop is synchronous. The same pattern as tests/test_toolsets_budget.py and the
FreeCAD tier of tests/test_structured_errors.py.

    with McpStdio(env={"ANKUSDRIVE_TOOLSETS": "all"}) as s:
        tools = s.tools_list()
        r = s.call("new_document", {"name": "part"})
        r.ok, r.data, r.text
"""
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROTOCOL = "2025-06-18"


class ToolCallError(RuntimeError):
    """A tools/call that came back with ``isError``. The message is the server's
    error text, which since review item 11 ends with a structured JSON line."""

    def __init__(self, tool, text):
        super().__init__(text)
        self.tool = tool
        self.text = text


class Result:
    """One tools/call result.

    ok    : not ``isError``
    data  : the text blocks parsed as JSON. One block gives the value; several give
            a list (mcp 1.x sends a list result as one block per item, 2.x as one
            JSON list, so ``as_list`` evens that out); none gives None.
    text  : the text blocks joined, for an error or a non-JSON answer
    images: (mimeType, base64 length) per image block (render tools, #548)
    """

    def __init__(self, raw):
        self.raw = raw
        self.ok = not (raw.get("isError") or raw.get("is_error"))
        texts, parsed, self.images = [], [], []
        for b in raw.get("content") or []:
            if b.get("type") == "text":
                texts.append(b.get("text", ""))
                try:
                    parsed.append(json.loads(b.get("text", "")))
                except ValueError:
                    parsed.append(b.get("text", ""))
            elif b.get("type") == "image":
                self.images.append((b.get("mimeType"), len(b.get("data") or "")))
        self.text = "\n".join(texts)
        self.data = parsed[0] if len(parsed) == 1 else (parsed or None)

    def as_list(self):
        """The result as a list, whichever SDK line served it."""
        if self.data is None:
            return []
        return self.data if isinstance(self.data, list) else [self.data]

    def for_model(self):
        """What the agent sees: the parsed JSON, with each image block replaced by a
        short note. The scenario panel grades geometry, not vision, and a base64
        PNG in a tool result would cost its full length in tokens."""
        notes = [f"[image content block: {m}, {n} base64 chars, not shown]" for m, n in self.images]
        if not notes:
            return self.data
        return {"result": self.data, "images": notes}


class McpStdio:
    """``python -m ankusdrive mcp`` as a child process, spoken to over stdio.

    env     : added to os.environ for the server (``ANKUSDRIVE_TOOLSETS`` and so on)
    python  : the server's interpreter; it must import ``mcp`` (default: this one)
    timeout : seconds to wait for one reply. fem_run blocks for up to 600 s.
    """

    def __init__(self, env=None, python=None, timeout=900.0, cwd=None):
        self.env = {**os.environ, **(env or {})}
        self.python = str(python or sys.executable)
        self.timeout = timeout
        self.cwd = str(cwd or REPO)
        self._p = None
        self._q = queue.Queue()
        self._next_id = 0

    # -- lifecycle ---------------------------------------------------------------
    def start(self):
        self._p = subprocess.Popen([self.python, "-m", "ankusdrive", "mcp"], cwd=self.cwd, env=self.env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                   encoding="utf-8")
        threading.Thread(target=self._pump, daemon=True).start()
        self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                 "clientInfo": {"name": "ankusdrive-scenarios", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def close(self):
        p, self._p = self._p, None
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    # -- protocol ----------------------------------------------------------------
    def _pump(self):
        p = self._p
        for line in p.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._q.put(json.loads(line))
            except ValueError:
                continue   # not a JSON-RPC frame; the server logs to stderr, not here
        self._q.put(None)  # EOF

    def _send(self, msg):
        self._p.stdin.write(json.dumps(msg) + "\n")
        self._p.stdin.flush()

    def _rpc(self, method, params):
        if self._p is None:
            raise RuntimeError("McpStdio is not started")
        self._next_id += 1
        i = self._next_id
        self._send({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
        while True:
            try:
                msg = self._q.get(timeout=self.timeout)
            except queue.Empty:
                raise TimeoutError(f"no reply to {method} within {self.timeout:.0f}s") from None
            if msg is None:
                raise RuntimeError(f"the server exited before answering {method}")
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg["result"]
            # anything else is a notification or a reply to an earlier, abandoned call

    def tools_list(self):
        """Every tool the server lists (follows ``nextCursor``)."""
        tools, cursor = [], None
        while True:
            res = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(res.get("tools") or [])
            cursor = res.get("nextCursor")
            if not cursor:
                return tools

    def call(self, name, args=None):
        """One tools/call. Returns a :class:`Result`; never raises for a tool error."""
        return Result(self._rpc("tools/call", {"name": name, "arguments": args or {}}))

    def call_ok(self, name, args=None):
        """One tools/call that must succeed: its parsed value, or :class:`ToolCallError`."""
        r = self.call(name, args)
        if not r.ok:
            raise ToolCallError(name, r.text)
        return r.data


def to_anthropic_tools(tools, keep=None):
    """tools/list entries -> Anthropic tool definitions, in the server's order.

    keep: optional set of names; others are dropped (a family subset of an
    ``all`` server equals what a server started with only those families serves,
    which tests/test_toolsets_budget.py asserts for the bundle default)."""
    return [{"name": t["name"], "description": t.get("description") or "",
             "input_schema": t.get("inputSchema") or {"type": "object", "properties": {}}}
            for t in tools if keep is None or t["name"] in keep]


def dispatcher(session):
    """A ``dispatch`` for :func:`orchestration.agentkit.tool_loop` that sends each call
    through the real server. A tool error raises, so the loop hands the model the
    server's own error text (structured line included) with ``is_error``."""
    def dispatch(_w, _save_path, name, args):
        r = session.call(name, args)
        if not r.ok:
            raise ToolCallError(name, r.text)
        return r.for_model()
    return dispatch
