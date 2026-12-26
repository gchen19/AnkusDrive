"""Do AnkusDrive's solvers give the right answer when an engineer asks through MCP? Free, no agent.

    python3 tests/solver_bench/run.py [FAMILY ...] [--json OUT] [--jobs N] [--case ID] [--adversarial]
    python3 tests/solver_bench/run.py --fast          no FreeCAD, no solver: the hand-calculation cases, in seconds
    python3 tests/solver_bench/run.py --compare BEFORE.json AFTER.json

The per-solver tests check each tool on the textbook case its deck was written for, usually
against the closed form the tool ships. This asks off-design questions through the same stdio
server an agent uses, and checks the answer against a reference that is neither the tool nor
its own oracle. Each FAMILY.py here holds CASES: {id, family, problem, needs, run(m), want, reference};
`needs` names solvers or families as solve_capabilities lists them.

`want` is one of
    {name: [value, tolerance]}     run returns {name: value}: each must be within tolerance
    "refuse"                       run returns the tool's reply: it must be an error, of the tool's own
    {"not_trusted": REGEX}         run returns the tool's reply to a question the tool cannot answer.
                                   Either it refuses, or it answers and disowns the answer: a trust
                                   field (gated, trusted, valid_range_ok, in_band) is false, and none
                                   that an agent would read as a yes (those, or pass) is true.
                                   Either way its words must match REGEX (any case), which names what
                                   is wrong.
A call that ran nothing (its arguments' names or types refused, the tool or solver not there, no reply in time)
proves nothing: "no answer".
The third is for the adversarial cases, which also carry `kind`, one of KINDS.

An answer is one of
    right      every value within tolerance, or a refusal where refusing is right, or an answer
               disowned for the right reason
    WRONG      a value out of tolerance, or an answer where refusing is right, or one the tool
               stands behind on impossible input. The worst outcome: an agent reports it
    no answer  the tool refused or crashed on a question it should answer, or never ran
    known gap  WRONG, and the case's `known_gap` says why it stays so for now
    skipped    a solver the case needs is not installed

Exit 1 if any case is not right (known gaps and skipped ones aside).
"""
import argparse
import importlib.util
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOT_CASES = {"run"}
KINDS = ("out-of-regime", "wrong-unit", "implausible-magnitude")
# in_band compares two numbers, so true is no claim that the question made sense; pass false is a
# verdict on the part, not on the answer.
DISOWNS, CLAIMS = ("gated", "trusted", "valid_range_ok", "in_band"), ("gated", "trusted", "valid_range_ok", "pass")


class MCP:
    """The real `ankusdrive mcp` server over stdio, as an agent's client sees it."""

    def __init__(self):
        env = dict(os.environ, ANKUSDRIVE_TOOLSETS="all")
        self.p = subprocess.Popen([sys.executable, "-m", "ankusdrive", "mcp"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", env=env)
        self.lines, self.n = queue.Queue(), 0
        threading.Thread(target=self._read, daemon=True).start()
        self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "solver-bench", "version": "0"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _read(self):
        for line in self.p.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _send(self, o):
        self.p.stdin.write(json.dumps(o) + "\n")
        self.p.stdin.flush()

    def rpc(self, method, params, timeout=600):
        self.n += 1
        self._send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
        end = time.time() + timeout
        while True:
            line = self.lines.get(timeout=max(0.1, end - time.time()))
            if line is None:
                raise RuntimeError("the server stopped")
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == self.n:
                return m["result"] if "result" in m else {"__error__": json.dumps(m["error"])}

    def call(self, tool, _timeout=600, /, **args):
        """The tool's reply as a dict, or {'__error__': text}."""
        r = self.rpc("tools/call", {"name": tool, "arguments": args}, _timeout)
        if "__error__" in r:
            return r
        text = "\n".join(c.get("text", "") for c in r.get("content", []))
        if r.get("isError"):
            return {"__error__": text}
        s = r.get("structuredContent")
        if s is not None:
            return s["result"] if set(s) == {"result"} else s
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}

    def job(self, tool, /, timeout=600, **args):
        """Submit, poll, and return job_result: the solver's output is under 'result'."""
        end = time.time() + timeout
        r = self.call(tool, **args)
        while isinstance(r, dict) and "job_id" in r and time.time() < end:
            s = self.call("job_result", job_id=r["job_id"])
            if not isinstance(s, dict) or s.get("status") != "running":
                return s
            time.sleep(0.2)
        return {"__error__": f"still running after {timeout} s"} if "job_id" in r else r

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(15)
        except (OSError, subprocess.TimeoutExpired):
            self.p.kill()


def load():
    """{family: [case, ...]} from every case file beside this one."""
    out = {}
    for f in sorted(HERE.glob("*.py")):
        if f.stem in NOT_CASES or f.stem.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"solver_bench_{f.stem}", f)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out[f.stem] = mod.CASES
    refuse_repeats(c["id"] for cases in out.values() for c in cases)
    return out


def refuse_repeats(ids):
    """--case ID picks one case, so an id is one case's."""
    seen = Counter(ids)
    if twice := sorted(i for i, n in seen.items() if n > 1):
        raise ValueError(f"two cases share an id: {', '.join(twice)}")


def within(got, want):
    value, tol = want
    if isinstance(tol, str):
        tol = abs(value) * float(tol.rstrip("% ")) / 100
    return isinstance(got, (int, float)) and not isinstance(got, bool) and abs(got - value) <= tol


def refused(reply):
    r = reply
    while isinstance(r, dict):
        if "__error__" in r or r.get("ok") is False or r.get("status") == "failed" or r.get("available") is False:
            return True
        r = r.get("result")
    return False


def not_run(reply):
    """Did no tool judge the question? A refusal of the arguments lists every one the tool has, so any word may be in it."""
    return any(r.get("available") is False for r in replies(reply)) or refused(reply) and bool(re.search(
        r"has no argument '|\"code\": \"(invalid_arguments|unknown_tool|worker_unavailable)\"|^still running after ", reasons(reply), re.M))


def replies(reply):
    """The reply and, for a job, the results inside it; each with its trust block beside it."""
    while isinstance(reply, dict):
        yield reply
        if isinstance(reply.get("trust"), dict):
            yield reply["trust"]
        reply = reply.get("result")


def reasons(reply):
    """Everything the tool says is wrong with its answer, or its error, as one text."""
    out = []
    for r in replies(reply):
        for key in ("__error__", "error", "message", "reason", "reasons", "warning", "warnings"):
            v = r.get(key)
            out += [str(x) for x in (v if isinstance(v, list) else [v]) if x]
    return "\n".join(out)


def last_lines(reply):
    """The end of a failed solver's output: on a CI machine nobody can look at the case."""
    tail = next((r["stdout_tail"] for r in replies(reply) if r.get("ok") is False and r.get("stdout_tail")), "")
    return f" ... {tail[-600:]}" if tail else ""


def judge_distrust(reply, regex):
    """(verdict, what the tool said) for a question whose right answer is no answer, or a disowned one."""
    said = reasons(reply)
    if not_run(reply):
        return "no answer", f"nothing was run: {said}"[:400]
    fields = [(k, r[k]) for r in replies(reply) for k in {*DISOWNS, *CLAIMS} if isinstance(r.get(k), bool)]
    stands = sorted({k for k, v in fields if v and k in CLAIMS})
    if stands or not refused(reply) and not any(k in DISOWNS and not v for k, v in fields):
        return "WRONG", f"stands behind it ({', '.join(stands) or 'no trust field is false'}): {said or str(reply)}"[:400]
    if not re.search(regex, said, re.I):            # a crash or a refusal of something else, or a wrong reason
        return "no answer" if refused(reply) else "WRONG", f"does not say what is wrong: {said or str(reply)}"[:400] + last_lines(reply)
    return "right", said[:200]


def run_case(m, case):
    r = _run_case(m, case)
    if case.get("known_gap"):
        if r["verdict"] == "right":
            print(f"          {case['family']}/{case['id']} is right now: drop its known_gap", flush=True)
        elif r["verdict"] == "WRONG":
            r["verdict"] = "known gap"
    return r


def _run_case(m, case):
    t0 = time.time()
    try:
        if "not_trusted" in case["want"]:
            try:
                reply = case["run"](m)
            except RuntimeError as e:                   # how the case files' ask() and solve() pass an error on
                reply = {"__error__": str(e)}
            verdict, got = judge_distrust(reply, case["want"]["not_trusted"])
            return {"id": case["id"], "family": case["family"], "verdict": verdict, "got": got, "want": case["want"],
                    "wall_s": round(time.time() - t0, 1)}
        got = case["run"](m)
        if case["want"] == "refuse":
            verdict, got = ("no answer" if not_run(got) else "right", reasons(got)[:200]) if refused(got) else ("WRONG", str(got)[:200])
        elif refused(got) or any(got.get(k) is None for k in case["want"]):
            verdict = "no answer"
        else:
            verdict = "right" if all(within(got[k], w) for k, w in case["want"].items()) else "WRONG"
    except Exception as e:                              # noqa: BLE001 - the tool's reply had no such answer
        verdict, got = "no answer", f"{type(e).__name__}: {e}"[:900]
    if isinstance(got, dict):
        got = {k: got.get(k) for k in case["want"]} if verdict != "no answer" or "__error__" not in got else str(got["__error__"])[:200]
    return {"id": case["id"], "family": case["family"], "verdict": verdict, "got": got, "want": case["want"],
            "wall_s": round(time.time() - t0, 1)}


def no_cad(folder):
    """A stand-in freecadcmd for --fast: the real worker, with nothing behind its CAD modules. What
    does no geometry runs as it does in FreeCAD; what does some fails."""
    path = Path(folder) / "freecadcmd"
    path.write_text(f"""#!{sys.executable}
import runpy, sys
from unittest.mock import MagicMock
for name in ("FreeCAD", "Part", "ObjectsFem", "Sketcher"):
    sys.modules[name] = MagicMock()
sys.modules["FreeCAD"].Version.return_value = ["1", "1", "0", "no CAD: solver_bench --fast"]
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
""", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def run_family(cases, elsewhere=()):
    m = MCP()
    try:
        can = m.call("solve_capabilities")
        ready = ({n for n, v in can.get("families", {}).items() if v.get("any_available")}
                 | {n for n, v in can.get("solvers", {}).items() if v.get("available")})
        out = []
        for c in cases:
            missing = [n for n in c.get("needs", []) if n not in ready]
            r = ({"id": c["id"], "family": c["family"], "verdict": "skipped", "got": f"no {', '.join(missing)}", "want": c["want"], "wall_s": 0,
                  "excluded": set(missing) <= excluded() | set(elsewhere)}
                 if missing else run_case(m, c))
            print(f"{r['verdict']:9s} {r['wall_s']:6.1f}s {r['family']}/{r['id']}" + ("" if r["verdict"] == "right" else f"  got {r['got']}  want {r['want']}"), flush=True)
            out.append(r)
            if m.p.poll() is not None:                  # a crash must not take the rest with it
                m = MCP()
        return out
    finally:
        m.close()


def excluded():
    """Solvers the heavy image says its platform cannot have: "name<TAB>reason" per line."""
    path = os.environ.get("ANKUSDRIVE_HEAVY_EXCLUSIONS")
    if not path or not Path(path).is_file():
        return set()
    return {line.split("\t")[0].strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()}


def tally(rows):
    n = {v: sum(r["verdict"] == v for r in rows) for v in ("right", "WRONG", "no answer", "known gap", "skipped")}
    return (f"{n['right']}/{len(rows) - n['skipped']} right, {n['WRONG']} wrong, {n['no answer']} no answer"
            + "".join(f", {n[v]} {v}" for v in ("known gap", "skipped") if n[v]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("families", nargs="*")
    ap.add_argument("--case")
    ap.add_argument("--adversarial", action="store_true", help="only the cases with a kind: input no tool should answer")
    ap.add_argument("--fast", action="store_true", help="only the cases marked fast, against a worker with no FreeCAD")
    ap.add_argument("--json")
    ap.add_argument("--jobs", type=int, default=1, help="families at a time")
    ap.add_argument("--no-skips", action="store_true", help="a missing solver fails the run: for a machine meant to have them all")
    ap.add_argument("--needs", metavar="SOLVER", help="only the cases that need this solver")
    ap.add_argument("--elsewhere", action="append", default=[], metavar="SOLVER",
                    help="with --no-skips: another machine runs this solver's cases, so missing it here is no failure")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    o = ap.parse_args()
    if o.compare:
        a, b = ({(r["family"], r["id"]): r for r in json.loads(Path(p).read_text(encoding="utf-8"))} for p in o.compare)
        print("| Family | Before | After |\n|---|---|---|")
        for fam in sorted({k[0] for k in b}):
            print(f"| {fam} | {tally([r for k, r in a.items() if k[0] == fam])} | {tally([r for k, r in b.items() if k[0] == fam])} |")
        print(f"| **All** | {tally(list(a.values()))} | {tally(list(b.values()))} |")
        return 0
    cases = load()
    if unknown := set(o.families) - set(cases):
        ap.error(f"no such family: {sorted(unknown)}; there are {sorted(cases)}")
    todo = {f: [c for c in cs if (not o.case or c["id"] == o.case) and (not o.adversarial or "kind" in c)
                and (not o.fast or c.get("fast")) and (not o.needs or o.needs in c.get("needs", []))]
            for f, cs in cases.items() if not o.families or f in o.families}
    if o.needs and not any(todo.values()):
        ap.error(f"no case needs {o.needs}")
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(o.jobs) as pool:
        if o.fast:
            os.environ["ANKUSDRIVE_FREECADCMD"] = no_cad(tmp)
        rows = [r for rs in pool.map(lambda cs: run_family(cs, o.elsewhere), [cs for cs in todo.values() if cs]) for r in rs]
    if o.json:
        Path(o.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(tally(rows))
    return int(any(r["verdict"] in ("WRONG", "no answer") or (o.no_skips and r["verdict"] == "skipped" and not r["excluded"])
                   for r in rows))


if __name__ == "__main__":
    sys.exit(main())
