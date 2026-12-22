"""Run the A/B panel: the same agent, the same tasks, with and without AnkusDrive.

    python3 tests/ab_panel/run.py build                       the control and tools images
    python3 tests/ab_panel/run.py check                       free: is each arm what it claims to be?
    python3 tests/ab_panel/run.py dry                         free: good and bad solutions through the pipeline
    python3 tests/ab_panel/run.py run NAME --max-usd 10 ...   PAID: needs ANTHROPIC_API_KEY or --key-file
    python3 tests/ab_panel/run.py report NAME [--blind]       tables; --blind hides which arm failed

Needs Docker, Python 3.10+ and PyYAML. Each trial gets a new container that sees only its own
workspace and can reach only the Claude API (proxy.py). The grader runs afterwards in a second
container with no network. `run` resumes: finished trials are kept, API failures are run again.
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNS = REPO / "results" / "ab_panel"  # gitignored; outside tests/, whose lints read every .py an agent leaves
IMAGE = "ankusdrive-ab"
NET = f"ankusdrive-ab-net-{os.getpid()}"  # one per process, so two runs don't take each other's down
PROXY = f"ankusdrive-ab-proxy-{os.getpid()}"
SPEC = yaml.safe_load((HERE / "tasks.yaml").read_text(encoding="utf-8"))
TASKS = {t["id"]: t for t in SPEC["tasks"]}

# image: the Dockerfile target. toolsets: AnkusDrive's ANKUSDRIVE_TOOLSETS, None = no AnkusDrive.
# builtin: Claude Code's own tools. Only the ones the work needs: left with the full set, one
# trial called ScheduleWakeup and sat idle. ToolSearch is how Claude Code loads MCP tools.
# To compare another MCP server (#572), add a Dockerfile target and an arm with its own `server`.
SHELL = "Bash,Read,Write,Edit,ToolSearch"
ARMS = {
    "control": {"image": "control", "toolsets": None, "builtin": SHELL},
    "tools": {"image": "tools", "toolsets": "drawings,fem", "builtin": SHELL},
    "tools-all": {"image": "tools", "toolsets": "all", "builtin": SHELL},
    # AnkusDrive with no shell, as a Claude Desktop user has it.
    "mcp-only": {"image": "tools", "toolsets": "drawings,fem", "builtin": "Read,Write,ToolSearch"},
}
SERVER = "ankusdrive"


def docker(*args, check=True, **kw):
    r = subprocess.run(["docker", *map(str, args)], capture_output=True, text=True, **kw)
    if check and r.returncode:
        raise RuntimeError(f"docker {args[0]}: {r.stderr.strip()[-800:]}")
    return r


def has_shell(arm):
    return "Bash" in arm["builtin"].split(",")


def prompt_for(task, arm, minutes=20):
    limits = SPEC["limits"].format(minutes=minutes)
    return SPEC["common"] + limits + (SPEC["shell"] if has_shell(arm) else "") + "\n" + task["prompt"]


def prep(task, ws):
    ws.mkdir(parents=True)  # must be new: leftovers would contaminate the run
    for f in task.get("fixtures", []):
        name, source = next(iter(f.items())) if isinstance(f, dict) else (f, f)
        shutil.copy(HERE / "fixtures" / source, ws / name)


def mcp_config(arm):
    if arm["toolsets"] is None:
        return {"mcpServers": {}}
    return {"mcpServers": {SERVER: arm.get("server") or {
        "command": "/opt/ankusdrive/bin/ankusdrive", "args": ["mcp"],
        "env": {"ANKUSDRIVE_TOOLSETS": arm["toolsets"]}}}}


def claude_args(arm, model, max_usd):
    return ["claude", "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions", "--setting-sources", "", "--no-session-persistence",
            "--strict-mcp-config", "--mcp-config", json.dumps(mcp_config(arm)),
            "--max-budget-usd", str(max_usd), "--tools", arm["builtin"],
            "--disallowedTools", "WebSearch,WebFetch"]


def user():
    """Claude Code refuses --dangerously-skip-permissions as root."""
    uid = getattr(os, "getuid", lambda: 1000)()
    return f"{uid or 1000}:{getattr(os, 'getgid', lambda: 1000)() or 1000}"


def sandbox(name, image, ws, env=()):
    """docker run arguments for an agent container: its workspace, the proxy, nothing else."""
    return ["run", "--rm", "-i", "--name", name, "--network", NET, "--user", user(),
            "--memory", "4g", "--memory-swap", "4g", "--cpus", "4", "-e", "OMP_NUM_THREADS=4", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "-v", f"{ws}:/work", "-v", f"{RUNS / '_passwd'}:/etc/passwd:ro", "-e", "HOME=/tmp/home",
            "-e", f"HTTPS_PROXY=http://{PROXY}:3128", "-e", f"HTTP_PROXY=http://{PROXY}:3128",
            *[x for e in env for x in ("-e", e)], f"{IMAGE}:{image}",
            "sh", "-c", 'mkdir -p "$HOME"; exec "$@"', "sh"]


class Network:
    """The no-way-out network and the proxy, for the length of a `with`."""

    def __enter__(self):
        self.__exit__()
        # FreeCAD won't start for a user with no passwd entry, and the host's uid has none in the image.
        uid, gid = user().split(":")
        RUNS.mkdir(exist_ok=True)
        (RUNS / "_passwd").write_text(f"root:x:0:0::/root:/bin/bash\nagent:x:{uid}:{gid}::/tmp/home:/bin/bash\n", encoding="utf-8")
        docker("network", "create", "--internal", NET)
        docker("run", "-d", "--rm", "--name", PROXY, "-v", f"{HERE / 'proxy.py'}:/proxy.py:ro",
               f"{IMAGE}:control", "python3", "/proxy.py")
        docker("network", "connect", NET, PROXY)
        return self

    def __exit__(self, *exc):
        docker("rm", "-f", PROXY, check=False)
        docker("network", "rm", NET, check=False)


def in_grader(ws, *cmd, mode="ro"):
    return docker("run", "--rm", "--network", "none", "--user", user(), "-v", f"{HERE}:/panel:ro",
                  "-v", f"{ws}:/ws:{mode}", "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
                  f"{IMAGE}:control", "python3", *cmd, check=False)


def grade(task_id, ws):
    r = in_grader(ws, "/panel/grade.py", task_id, "/ws")
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"grader crashed on {task_id}: {(r.stderr or r.stdout)[-800:]}") from None


# --- one trial -----------------------------------------------------------------------

def redact(path, key):
    """The key is in the agent's environment, so `env` would print it into the trace."""
    for f in [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file() and not p.is_symlink()]:
        data = f.read_bytes()
        if key.encode() in data:
            f.write_bytes(data.replace(key.encode(), b"<redacted>"))


def read_trace(path):
    """What happened, from Claude Code's event stream."""
    calls, result, init = {}, None, {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "system" and e.get("subtype") == "init":
            init = e
        elif e.get("type") == "result":
            result = e
        elif e.get("type") == "assistant":
            for b in e["message"].get("content") or []:
                if b.get("type") == "tool_use":
                    calls[b["name"]] = calls.get(b["name"], 0) + 1
    return init, calls, result


def outcome(result, timed_out):
    """How the agent stopped. Only `api_error` is not the agent's own doing, so only it is rerun."""
    if timed_out:
        return "timeout"
    if result is None:
        return "api_error"
    if result.get("subtype") == "success":
        return "api_error" if result.get("is_error") else "done"
    return "budget" if "budget" in result.get("subtype", "") else result.get("subtype") or "api_error"


def run_trial(job, opts, key):
    model, arm_name, task_id, trial = job
    arm, task = ARMS[arm_name], TASKS[task_id]
    d = trial_dir(opts.name, job)
    if d.exists():
        shutil.rmtree(d)
    ws, trace = d / "ws", d / "trace.jsonl"
    prep(task, ws)
    name = "ab-" + re.sub(r"[^a-z0-9]+", "-", "-".join(map(str, (os.getpid(), *job))).lower())
    cmd = ["docker", *sandbox(name, arm["image"], ws, env=["ANTHROPIC_API_KEY"]), *claude_args(arm, model, opts.trial_usd)]
    t0, timed_out = time.time(), False
    with open(trace, "wb") as out, open(d / "stderr.txt", "wb") as err:
        # The key goes by name (-e ANTHROPIC_API_KEY), so it is never in a process list.
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=out, stderr=err, env={**os.environ, "ANTHROPIC_API_KEY": key})
        try:
            p.communicate(prompt_for(task, arm, round(opts.timeout_min)).encode(), timeout=opts.timeout_min * 60)
        except subprocess.TimeoutExpired:
            timed_out = True
            docker("kill", name, check=False)
            p.wait()
    wall = time.time() - t0
    redact(d, key)
    init, calls, result = read_trace(trace)
    stop = outcome(result, timed_out)
    mcp = [s for s in init.get("mcp_servers", []) if s.get("name") == SERVER]
    if arm["toolsets"] and stop != "api_error" and (not mcp or mcp[0].get("status") in ("failed", "disconnected")):
        stop = "api_error"  # the arm never had its tools: not a trial of that arm
    graded = {"pass": None, "failures": []} if stop == "api_error" else grade(task_id, ws)
    cost = (result or {}).get("total_cost_usd")
    rec = {"model": model, "arm": arm_name, "task": task_id, "trial": trial, "pass": graded["pass"],
           "failures": graded["failures"], "stop": stop, "cost_usd": cost,
           "charged_usd": charge_for(result, opts.trial_usd),
           "turns": (result or {}).get("num_turns"), "wall_s": round(wall, 1), "tool_calls": calls,
           "server_calls": sum(n for t, n in calls.items() if t.startswith(f"mcp__{SERVER}__")),
           "claude_code": init.get("claude_code_version"), "mcp": mcp}
    (d / "result.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return rec


def charge_for(result, trial_usd):
    """What an attempt counts toward the cap. One that ended without reporting its cost (killed,
    timed out, crashed) counts as the most it could have spent."""
    cost = (result or {}).get("total_cost_usd")
    return trial_usd if cost is None else cost


class Ledger:
    """Every attempt's charge, on disk. The cap reads this and not the results: an attempt lost to
    an API error is run again and its result replaced, but its money is still spent. An attempt is
    entered at its full limit before it starts, so a run that is killed can't lose it either."""

    def __init__(self, name):
        self.path = RUNS / name / "charges.jsonl"
        self.charges = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                e = json.loads(line)
                self.charges[e["attempt"]] = e["usd"]  # the later line for an attempt is the actual cost

    def total(self):
        return sum(self.charges.values())

    def enter(self, attempt, usd):
        self.charges[attempt] = usd
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"attempt": attempt, "usd": usd}) + "\n")


def trial_dir(name, job):
    return RUNS / name / Path(*map(str, job))


# --- commands ------------------------------------------------------------------------

def cmd_build(_):
    for target in ("control", "tools"):
        subprocess.run(["docker", "build", "-f", HERE / "Dockerfile", "--target", target,
                        "-t", f"{IMAGE}:{target}", REPO], check=True)


PROBE = r"""
fail() { echo "FAIL $1"; }
curl -s -o /dev/null --max-time 20 https://api.anthropic.com/v1/models || fail "cannot reach the Claude API"
curl -s -o /dev/null --max-time 8 https://github.com && fail "can reach github.com"
curl -s -o /dev/null --max-time 8 --noproxy '*' https://github.com && fail "can reach github.com without the proxy"
pip download -q --no-deps -d /tmp/x ankusdrive 2>/dev/null && fail "can download from PyPI"
for f in tasks.yaml reference.py selftest.py grade.py; do
  [ -z "$(find / -name $f -not -path '/proc/*' -not -path '*/site-packages/*' 2>/dev/null)" ] || fail "$f is in the image"
done
cd /work
python3 -c "import cadquery as cq; assert abs(cq.Workplane().box(1,2,3).val().Volume()-6)<1e-9" || fail "no CadQuery"
echo 'import Part; Part.makeBox(1,2,3).exportStep("/work/fc.step")' > /tmp/p.py
freecadcmd /tmp/p.py >/dev/null 2>&1; [ -s /work/fc.step ] || fail "no FreeCAD"
ccx -v 2>&1 | grep -q Version || fail "no ccx"
gmsh --version >/dev/null 2>&1 || fail "no gmsh"
echo "claude $(claude --version)"
"""
NO_TOOL = r"""
[ -z "$(find / -iname '*ankus*' -not -path '/proc/*' 2>/dev/null)" ] || fail "AnkusDrive is in the control image"
"""
HAS_TOOL = r"""
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"0"}}}' '{"jsonrpc":"2.0","method":"notifications/initialized"}' '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"new_document","arguments":{"name":"P"}}}' '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"add_primitive","arguments":{"kind":"box","w":1,"d":2,"h":3}}}' '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"export_shape","arguments":{"path":"/work/ad.step"}}}' > /tmp/in
(while read -r l; do echo "$l"; sleep 6; done < /tmp/in; sleep 6) | /opt/ankusdrive/bin/ankusdrive mcp >/tmp/out 2>/tmp/err
[ -s /work/ad.step ] || { fail "AnkusDrive cannot build and export a box"; tail -c 600 /tmp/out /tmp/err; }
"""


def cmd_check(_):
    """Prove the arms differ by AnkusDrive and nothing else, and that neither can find the answers."""
    bad = 0
    with Network():
        def probe(image):
            ws = RUNS / "_check" / image
            shutil.rmtree(ws, ignore_errors=True)
            ws.mkdir(parents=True)
            script = PROBE + (NO_TOOL if image == "control" else HAS_TOOL)
            env = ["ANKUSDRIVE_TOOLSETS=drawings,fem"] if image == "tools" else []
            r = docker(*sandbox(f"ab-check-{os.getpid()}-{image}", image, ws, env), "bash", "-s", input=script, check=False)
            return image, r.stdout + (f"FAIL probe exited {r.returncode}: {r.stderr[-400:]}\n" if r.returncode else "")
        with ThreadPoolExecutor(2) as pool:
            for image, out in pool.map(probe, ("control", "tools")):
                bad += "FAIL" in out
                print(f"[{image}]\n{out.strip()}")
    print("check failed" if bad else "check passed: same tools in both images, API-only network, no answers inside")
    return bad


def cmd_dry(opts):
    """Good, bad and empty workspaces through prep, the grader container and the verdict. No model."""
    def one(job):
        task_id, kind = job
        d = RUNS / "_dry" / task_id / kind
        shutil.rmtree(d, ignore_errors=True)
        prep(TASKS[task_id], d)
        if kind != "empty":
            r = in_grader(d, "/panel/reference.py", "emit", task_id, kind, "/ws", mode="rw")
            if r.returncode:
                raise RuntimeError(r.stderr[-800:])
        return task_id, kind, grade(task_id, d)
    wrong = 0
    with ThreadPoolExecutor(opts.jobs) as pool:
        for task_id, kind, r in pool.map(one, [(t, k) for t in TASKS for k in ("good", "bad", "empty")]):
            if r["pass"] != (kind == "good"):
                wrong += 1
                print("WRONG", task_id, kind, r["failures"])
    print(f"{len(TASKS)} tasks x good/bad/empty: {wrong} wrong verdicts")
    return wrong


def cmd_run(opts):
    key = (Path(opts.key_file).expanduser().read_text(encoding="utf-8") if opts.key_file else os.environ.get("ANTHROPIC_API_KEY", "")).strip()
    if not key:
        sys.exit("a paid run needs ANTHROPIC_API_KEY or --key-file")
    arms, tasks, models = opts.arms.split(","), (opts.tasks.split(",") if opts.tasks else list(TASKS)), opts.models.split(",")
    unknown = [a for a in arms if a not in ARMS] + [t for t in tasks if t not in TASKS]
    if unknown:
        sys.exit(f"unknown arm or task: {unknown}")
    jobs = [(m, a, t, i) for m in models for a in arms for t in tasks for i in range(opts.trials)]
    # Shuffled, so a slow hour at the API or a warm cache doesn't land on one arm.
    random.Random(0).shuffle(jobs)
    kept = [r for r in load_results(opts.name) if r["pass"] is not None]
    done = {(r["model"], r["arm"], r["task"], r["trial"]) for r in kept}
    todo = [j for j in jobs if j not in done]
    lock, ledger = threading.Lock(), Ledger(opts.name)
    print(f"{len(jobs)} trials, {len(todo)} to run, ${ledger.total():.2f} of ${opts.max_usd:.2f} already spent")
    (RUNS / opts.name).mkdir(parents=True, exist_ok=True)
    write_manifest(opts, models)

    def one(job):
        r = None
        for _ in range(2):  # a trial lost to an API error gets one more attempt
            attempt = uuid.uuid4().hex
            with lock:
                # Entered at its limit while it runs, so parallel trials can't pass the cap together.
                if ledger.total() + opts.trial_usd > opts.max_usd:
                    break
                ledger.enter(attempt, opts.trial_usd)
            r = run_trial(job, opts, key)
            with lock:
                ledger.enter(attempt, r["charged_usd"])
            if r["stop"] != "api_error":
                break
        if r is None:
            return None
        verdict = {True: "pass", False: "FAIL", None: "----"}[r["pass"]]
        print(f"{verdict} {'/'.join(map(str, job))} {r['stop']} ${r['charged_usd']:.3f} {r['turns']} turns "
              f"{r['wall_s']:.0f}s server_calls={r['server_calls']} {'; '.join(r['failures'])[:160]}", flush=True)
        return r

    with Network(), ThreadPoolExecutor(opts.jobs) as pool:
        results = list(pool.map(one, todo))
    skipped, broken = sum(r is None for r in results), sum(r is not None and r["pass"] is None for r in results)
    print(f"spent ${ledger.total():.2f}; {skipped} trials not started (cap), {broken} lost to API errors")
    return bool(skipped or broken)


def write_manifest(opts, models):
    """What this run was, so its numbers can be reproduced."""
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    images = {t: docker("image", "inspect", "-f", "{{.Id}}", f"{IMAGE}:{t}").stdout.strip() for t in ("control", "tools")}
    entry = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "git": git, "images": images, "models": models,
             "arms": opts.arms, "trials": opts.trials, "trial_usd": opts.trial_usd, "timeout_min": opts.timeout_min}
    with open(RUNS / opts.name / "manifest.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def load_results(name):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((RUNS / name).glob("*/*/*/*/result.json"))]


# --- report --------------------------------------------------------------------------

def task_rates(results, arm):
    by = {}
    for r in results:
        if r["arm"] == arm and r["pass"] is not None:
            by.setdefault(r["task"], []).append(r["pass"])
    return {t: sum(v) / len(v) for t, v in by.items()}


def paired_gap(a, b, draws=10000, seed=0):
    """Mean of (b - a) over the tasks both arms ran, with a 95 % interval from resampling TASKS.
    Trials of one task are not independent, so resampling trials would claim too much."""
    d = [b[t] - a[t] for t in sorted(a.keys() & b.keys())]
    if not d:
        return None
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(d, k=len(d))) / len(d) for _ in range(draws))
    return sum(d) / len(d), means[int(0.025 * draws)], means[int(0.975 * draws) - 1], len(d)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else float("nan")


def cmd_report(opts):
    results = load_results(opts.name)
    if opts.blind:
        # For wording fixes: read these before looking at the arms, so a prompt can't be
        # "clarified" only where it hurt the arm we like.
        fails = [r for r in results if r["pass"] is False]
        random.Random(1).shuffle(fails)
        for r in sorted(fails, key=lambda r: r["task"]):
            print(f"{r['task']} [{r['stop']}] {'; '.join(r['failures'])[:400]}")
        return 0
    for model in sorted({r["model"] for r in results}):
        rs = [r for r in results if r["model"] == model]
        arms = [a for a in ARMS if any(r["arm"] == a for r in rs)]
        print(f"\n## {model}\n\n| Arm | Passed | Mean cost | Mean turns | Mean time | Runs that called AnkusDrive | Timeout/budget |\n|---|---|---|---|---|---|---|")
        for a in arms:
            ok = [r for r in rs if r["arm"] == a and r["pass"] is not None]
            if not ok:
                continue
            used = f"{sum(r['server_calls'] > 0 for r in ok)}/{len(ok)}" if ARMS[a]["toolsets"] else "n/a"
            print(f"| {a} | {sum(r['pass'] for r in ok)}/{len(ok)} | ${mean([r['cost_usd'] for r in ok]):.3f} | "
                  f"{mean([r['turns'] for r in ok]):.1f} | {mean([r['wall_s'] for r in ok]):.0f} s | {used} | "
                  f"{sum(r['stop'] != 'done' for r in ok)} |")
        rates = {a: task_rates(rs, a) for a in arms}
        for a in arms:
            if a != "control" and "control" in rates and (g := paired_gap(rates["control"], rates[a])):
                print(f"\n{a} minus control: {g[0]:+.0%} (95 % interval {g[1]:+.0%} to {g[2]:+.0%}, {g[3]} tasks)")
        print("\n| Task | " + " | ".join(arms) + " |\n|---" + "|---" * len(arms) + "|")
        for t in TASKS:
            if any(t in rates[a] for a in arms):
                print(f"| {t} | " + " | ".join(f"{rates[a][t]:.0%}" if t in rates[a] else "" for a in arms) + " |")
        lost = sum(r["pass"] is None for r in rs)
        if lost:
            print(f"\n{lost} trial(s) lost to API errors and not counted.")
    print(f"\nTotal charged, retries included: ${Ledger(opts.name).total():.2f}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("check")
    p = sub.add_parser("dry")
    p.add_argument("--jobs", type=int, default=4)
    p = sub.add_parser("run")
    p.add_argument("name")
    p.add_argument("--max-usd", type=float, required=True, help="stop starting trials before the run can pass this")
    p.add_argument("--trial-usd", type=float, default=1.0, help="Claude Code's --max-budget-usd for one trial")
    p.add_argument("--models", default="claude-haiku-5-5")
    p.add_argument("--arms", default="control,tools,mcp-only")
    p.add_argument("--tasks", default="", help="comma list; default all")
    p.add_argument("--trials", type=int, default=1)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--timeout-min", type=float, default=20)
    p.add_argument("--key-file", help="file holding the API key; default the ANTHROPIC_API_KEY variable")
    p = sub.add_parser("report")
    p.add_argument("name")
    p.add_argument("--blind", action="store_true")
    opts = ap.parse_args(argv)
    if re.fullmatch(r"[A-Za-z0-9][\w.-]*", getattr(opts, "name", "x")) is None:
        ap.error("NAME must be letters, digits, dots and dashes")
    return {"build": cmd_build, "check": cmd_check, "dry": cmd_dry, "run": cmd_run, "report": cmd_report}[opts.cmd](opts)


if __name__ == "__main__":
    sys.exit(bool(main()))
