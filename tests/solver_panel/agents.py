"""Does an agent do better engineering analysis with AnkusDrive than with the same solvers and a shell?

    python3 tests/solver_panel/agents.py build                      the two images (Dockerfile)
    python3 tests/solver_panel/agents.py check                      free: is each arm what it claims to be?
    python3 tests/solver_panel/agents.py run NAME --models MODEL,MODEL --tasks H --max-usd 20 ...  PAID, on this machine's Claude Code login
    python3 tests/solver_panel/agents.py report NAME [--blind]

The control arm has every solver AnkusDrive drives, already installed, plus FreeCAD, gmsh,
CadQuery and scipy. That is the comparison that matters: not "can Claude analyse a part with no
solver" but "is the tool worth having once the solvers are there".

Claude Code runs on this machine with none of its own tools. Its shell and files are an MCP
server inside the trial's container (box.py), reached by `docker exec`, so the container has no
network and no credential in it. Spend cap, trace reading and statistics are the A/B panel's
(tests/ab_panel/run.py). Needs Docker, PyYAML and a logged-in `claude`.
"""
import argparse
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "ab_panel"))
import run as ab  # noqa: E402

RUNS = REPO / "results" / "solver_panel"          # gitignored
IMAGE = "ankusdrive-solver"
SPEC = yaml.safe_load((HERE / "tasks.yaml").read_text(encoding="utf-8"))
TASKS = {t["id"]: t for t in SPEC["tasks"]}
SERVER = "ankusdrive"
SETS = sorted({t[0] for t in TASKS})              # S, the first eighteen; H, the hard twelve
ARMS = {
    "solvers": {"image": "control", "toolsets": None, "shell": True},
    "solvers+ankusdrive": {"image": "tools", "toolsets": "all", "shell": True},
    "ankusdrive-only": {"image": "tools", "toolsets": "all", "shell": False},
}


def pick_tasks(text):
    """Task IDs, in file order, for a comma list of sets ("H"), numbers ("H3"), whole IDs or "all"."""
    want, out = [w for w in text.split(",") if w], set()
    for w in want:
        hit = {t for t in TASKS if w == "all" or w in (t, t[0], t.split("-")[0])}
        if not hit:
            sys.exit(f"unknown task or set {w!r}: the sets are {', '.join(SETS)}")
        out |= hit
    return [t for t in TASKS if t in out or not want]


def prompt_for(task, arm, minutes):
    return (SPEC["common"] + SPEC["limits"].format(minutes=minutes) + (SPEC["shell"] if arm["shell"] else "")
            + "\n" + task["prompt"])


def mcp_config(arm, name):
    box = ["exec", "-i", *([] if arm["shell"] else ["-e", "BOX_SHELL=0"]), name, "/usr/bin/python3", "/box.py"]
    servers = {"box": {"command": "docker", "args": box}}
    if arm["toolsets"]:
        servers[SERVER] = {"command": "docker", "args": [
            "exec", "-i", "-w", "/work", "-e", f"ANKUSDRIVE_TOOLSETS={arm['toolsets']}", name,
            "/opt/venv/bin/ankusdrive", "mcp"]}
    return {"mcpServers": servers}


def claude_args(arm, name, model, max_usd, effort=None):
    return ["claude", "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions" if os.getuid() else "--permission-mode=bypassPermissions",
            "--setting-sources", "", "--no-session-persistence", "--strict-mcp-config",
            "--mcp-config", json.dumps(mcp_config(arm, name)), "--max-budget-usd", str(max_usd),
            "--tools", "ToolSearch", *(["--effort", effort] if effort else [])]


def start_box(name, image, ws, cpus):
    ab.docker("run", "-d", "--rm", "--name", name, "--network", "none", "--cpus", cpus, "--memory", "6g",
              "--memory-swap", "6g", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
              "--security-opt", "no-new-privileges", "-e", f"OMP_NUM_THREADS={cpus}",
              "-e", "OMPI_ALLOW_RUN_AS_ROOT=1", "-e", "OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1",
              "-v", f"{ws}:/work", "-v", f"{HERE / 'box.py'}:/box.py:ro", f"{IMAGE}:{image}", "sleep", "infinity")


GRADER_S = 1200
# How a grader ends when the design was too much for it: out of time, or OpenCASCADE, gmsh or CalculiX took the
# process down (SIGILL, SIGABRT, SIGBUS, SIGFPE, SIGSEGV). Docker's own failures are 125 to 127, and 137 is a kill from outside.
KILLED = {124: f"grading it took over {GRADER_S // 60} minutes", **dict.fromkeys((132, 134, 135, 136, 139), "analysing it crashed the mesher or solver")}


class GraderDown(RuntimeError):
    """The grader broke, which says nothing about the answer."""


def grade(task_id, ws):
    r = ab.docker("run", "--rm", "--network", "none", "-v", f"{HERE.parent}:/tests:ro", "-v", f"{ws}:/ws:ro",
                  "-e", "PYTHONDONTWRITEBYTECODE=1", f"{IMAGE}:control", "timeout", str(GRADER_S), "/opt/cad/bin/python3",
                  "/tests/solver_panel/grade.py", task_id, "/ws", check=False)
    try:
        return {"pass": None, **json.loads(r.stdout.splitlines()[-1])}  # OpenCASCADE prints its complaints above it
    except (ValueError, IndexError, TypeError):
        if r.returncode in KILLED and "design" in TASKS[task_id]["checks"]:
            return {"task": task_id, "pass": False, "failures": [f"the design cannot be analysed: {KILLED[r.returncode]}"]}
        raise GraderDown(f"grader crashed on {task_id}, exit {r.returncode}: {(r.stderr or r.stdout)[-800:]}") from None


def grade_or_say(task_id, ws):
    """The verdict, or none and why. A trial is paid for by now, so a broken grader must not lose it."""
    try:
        return grade(task_id, ws)
    except GraderDown as e:
        return {"pass": None, "failures": [str(e)]}


def regrade(job, opts):
    """A trial that ran but was never graded needs only its grading, not another agent. None if there is none."""
    f = trial_dir(opts.name, job) / "result.json"
    rec = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    if not rec or rec["pass"] is not None or rec["stop"] == "api_error":
        return None
    graded = grade_or_say(job[2], f.parent / "ws")
    rec.update({"pass": graded["pass"], "failures": graded["failures"]})
    f.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return rec


def trial_dir(name, job):
    return RUNS / name / Path(*map(str, job))


def prep(task, ws):
    ws.mkdir(parents=True)
    for f in task.get("fixtures", []):
        shutil.copy(HERE / "fixtures" / f, ws / f)


def run_trial(job, opts):
    model, arm_name, task_id, _ = job
    arm, task = ARMS[arm_name], TASKS[task_id]
    d = trial_dir(opts.name, job)
    shutil.rmtree(d, ignore_errors=True)
    ws, trace = d / "ws", d / "trace.jsonl"
    prep(task, ws)
    name = "sp-" + re.sub(r"[^a-z0-9]+", "-", "-".join(map(str, (os.getpid(), *job))).lower())
    start_box(name, opts.tools_tag if arm["toolsets"] else arm["image"], ws, opts.cpus)
    env = {**os.environ, "MCP_TOOL_TIMEOUT": "1000000", "MCP_TIMEOUT": "120000",
           "MAX_MCP_OUTPUT_TOKENS": "25000"}
    t0, timed_out = time.time(), False
    try:
        # an empty directory of its own: no CLAUDE.md, no repo, nothing to read
        with tempfile.TemporaryDirectory() as cwd, open(trace, "wb") as out, open(d / "stderr.txt", "wb") as err:
            p = subprocess.Popen(claude_args(arm, name, model, opts.trial_usd, opts.effort), cwd=cwd, env=env,
                                 stdin=subprocess.PIPE, stdout=out, stderr=err)
            try:
                p.communicate(prompt_for(task, arm, round(opts.timeout_min)).encode(), timeout=opts.timeout_min * 60)
            except subprocess.TimeoutExpired:
                timed_out = True
                p.kill()
                p.wait()
    finally:
        ab.docker("rm", "-f", name, check=False)
    wall = time.time() - t0
    init, calls, result = ab.read_trace(trace)
    stop = ab.outcome(result, timed_out)
    down = [s["name"] for s in init.get("mcp_servers", []) if s.get("status") in ("failed", "disconnected")]
    if stop != "api_error" and down:
        stop = "api_error"                      # the arm never had its tools: not a trial of that arm
    graded = {"pass": None, "failures": [f"server down: {down}"] if down else []} if stop == "api_error" else grade_or_say(task_id, ws)
    rec = {"model": model, "arm": arm_name, "task": task_id, "trial": job[3], "pass": graded["pass"],
           "failures": graded["failures"], "stop": stop, "cost_usd": (result or {}).get("total_cost_usd"),
           "charged_usd": ab.charge_for(result, opts.trial_usd), "turns": (result or {}).get("num_turns"),
           "wall_s": round(wall, 1), "tool_calls": calls, "claude_code": init.get("claude_code_version"),
           "server_calls": sum(n for t, n in calls.items() if t.startswith(f"mcp__{SERVER}__"))}
    (d / "result.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return rec


# --- commands ------------------------------------------------------------------------

def cmd_build(_):
    ca, proxy = os.environ.get("PIP_CERT"), os.environ.get("HTTPS_PROXY")
    extra = ["--secret", f"id=ca,src={ca}"] if ca else []
    if proxy:
        extra += ["--network", "host", "--build-arg", "HTTPS_PROXY", "--build-arg", "NO_PROXY=localhost"]
    for target in ("control", "tools"):
        subprocess.run(["docker", "build", *extra, "-f", HERE / "Dockerfile", "--target", target,
                        "-t", f"{IMAGE}:{target}", REPO], check=True)


PROBE = r"""
fail() { echo "FAIL $1"; }
curl -s -o /dev/null --max-time 8 https://github.com && fail "has a network"
env | grep -qi ankus && fail "the shell's environment names AnkusDrive"
for f in @FILES@; do
  [ -z "$(find / -name $f -path '*solver_panel*' -not -path '/proc/*' 2>/dev/null)" ] || fail "$f is in the image"
done
hit=$(grep -rIl --include=*.py --include=*.yaml --include=*.yml --include=*.md --include=*.json --include=*.txt --include=*.sh -e "@CANARY@" /opt /usr/local /usr/share /home /root /srv /tmp /work /var/lib 2>/dev/null)
[ -z "$hit" ] || fail "the panel's canary is in $hit"
python3 -c "import cadquery, scipy, gmsh, mujoco, CoolProp" || fail "a Python package is missing"
python3 -c "import exudyn" || fail "no Exudyn"
[ "$(uname -m)" != x86_64 ] || python3 -c "import ngsolve; ngsolve.Mesh(ngsolve.unit_square.GenerateMesh(maxh=1))" || fail "no NGSolve"
echo 'import Part; Part.makeBox(1,2,3).exportStep("/work/fc.step")' > /tmp/p.py
freecadcmd /tmp/p.py >/dev/null 2>&1; [ -s /work/fc.step ] || fail "no FreeCAD"
ccx -v 2>&1 | grep -q Version || fail "no ccx"
for b in ElmerSolver ElmerGrid gmsh; do command -v $b >/dev/null || fail "no $b"; done
[ -x /opt/yade/bin/yade ] || fail "no YADE"
bash -c '. /usr/lib/openfoam/openfoam2512/etc/bashrc; command -v simpleFoam snappyHexMesh' >/dev/null || fail "no OpenFOAM"
/opt/venv-openems/bin/python -c "import openEMS, CSXCAD" || fail "no openEMS"
"""


def cmd_check(_):
    bad = 0
    # everything here but what the box is given: its hands, and a task's own fixtures
    canary = re.search(r"ankusdrive-solver-panel-[0-9a-f-]{36}", (HERE / "tasks.yaml").read_text(encoding="utf-8")).group()
    files = sorted(p.name for p in HERE.iterdir() if p.suffix in (".py", ".yaml", ".sh") and p.name != "box.py")
    probe = PROBE.replace("@FILES@", " ".join(files)).replace("@CANARY@", canary)
    for arm_name, arm in ARMS.items():
        ws = RUNS / "_check" / re.sub(r"\W", "_", arm_name)
        shutil.rmtree(ws, ignore_errors=True)
        ws.mkdir(parents=True)
        name = f"sp-check-{os.getpid()}-{re.sub(r'[^a-z]', '', arm_name)}"
        start_box(name, arm["image"], ws, 2)
        try:
            cfg = mcp_config(arm, name)["mcpServers"]
            box = rpc(cfg["box"], [("tools/list", {})] + ([("tools/call", {"name": "bash", "arguments": {"command": probe}})] if arm["shell"] else []))
            names = [t["name"] for t in box[0]["tools"]]
            out = box[1]["content"][0]["text"] if arm["shell"] else ""
            if ("bash" in names) != arm["shell"]:
                out += "FAIL the wrong hands\n"
            if arm["toolsets"]:
                tools, caps = rpc(cfg[SERVER], [("tools/list", {}), ("tools/call", {"name": "solve_capabilities", "arguments": {}})])
                caps = json.loads(caps["content"][0]["text"])
                out += f"AnkusDrive: {len(tools['tools'])} tools; without a solver: " \
                       f"{[f for f, v in caps['families'].items() if not v['any_available']]}\n"
            elif ab.docker("exec", name, "sh", "-c", "find / -iname '*ankusdrive*' -not -path '/proc/*' -not -path '/etc/*' 2>/dev/null").stdout.strip():
                out += "FAIL AnkusDrive is in the control image\n"
        finally:
            ab.docker("rm", "-f", name, check=False)
        bad += "FAIL" in out
        print(f"[{arm_name}] {names}\n{out.strip()}")
    print("check failed" if bad else "check passed: same solvers and shell, no network, no answers inside")
    return bad


def rpc(server, calls):
    """Talk to one of an arm's MCP servers the way Claude Code will."""
    p = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)

    def ask(i, method, params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        for line in p.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == i:
                return m["result"]
        raise RuntimeError(f"{server['args']} stopped")
    try:
        ask(0, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "check", "version": "0"}})
        p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        return [ask(i + 1, m, a) for i, (m, a) in enumerate(calls)]
    finally:
        p.kill()


def cmd_run(opts):
    arms = opts.arms.split(",")
    tasks = pick_tasks(opts.tasks)
    if unknown := [a for a in arms if a not in ARMS]:
        sys.exit(f"unknown arm: {unknown}")
    jobs = [(m, a, t, i) for m in opts.models.split(",") for a in arms for t in tasks for i in range(opts.trials)]
    random.Random(0).shuffle(jobs)              # a slow hour at the API lands on every arm
    done = {(r["model"], r["arm"], r["task"], r["trial"]) for r in load_results(opts.name) if r["pass"] is not None}
    todo = [j for j in jobs if j not in done]
    (RUNS / opts.name).mkdir(parents=True, exist_ok=True)
    ab.RUNS = RUNS                              # the ledger's home
    lock, ledger = threading.Lock(), ab.Ledger(opts.name)
    print(f"{len(jobs)} trials, {len(todo)} to run, ${ledger.total():.2f} of ${opts.max_usd:.2f} already spent", flush=True)
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    with open(RUNS / opts.name / "manifest.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({**{k: v for k, v in vars(opts).items() if k != "cmd"}, "git": git, "images": {
            t: ab.docker("image", "inspect", "-f", "{{.Id}}", f"{IMAGE}:{t}").stdout.strip() for t in ("control", opts.tools_tag)}}) + "\n")

    def one(job):
        r = regrade(job, opts)
        for _ in range(0 if r else 2):          # a trial lost to an API error gets one more attempt
            attempt = uuid.uuid4().hex
            with lock:
                if ledger.total() + opts.trial_usd > opts.max_usd:
                    break
                ledger.enter(attempt, opts.trial_usd)
            r = run_trial(job, opts)
            with lock:
                ledger.enter(attempt, r["charged_usd"])
            if r["stop"] != "api_error":
                break
        if r is None:
            return None
        verdict = {True: "pass", False: "FAIL", None: "----"}[r["pass"]]
        print(f"{verdict} {'/'.join(map(str, job))} {r['stop']} ${r['charged_usd']:.2f} {r['turns']} turns {r['wall_s']:.0f}s "
              f"ankusdrive={r['server_calls']} {'; '.join(r['failures'])[:200]}", flush=True)
        return r

    with ThreadPoolExecutor(opts.jobs) as pool:
        results = list(pool.map(one, todo))
    skipped = sum(r is None for r in results)
    lost = [r["stop"] == "api_error" for r in results if r is not None and r["pass"] is None]
    print(f"spent ${ledger.total():.2f}; {skipped} trials not started (cap), {sum(lost)} lost to API errors, "
          f"{len(lost) - sum(lost)} not graded because the grader broke" + (" (run the same NAME again to grade them, unpaid)" if len(lost) > sum(lost) else ""))
    return bool(skipped or lost)


def load_results(name):
    return [{**json.loads(p.read_text(encoding="utf-8")), "run": name} for p in sorted((RUNS / name).glob("*/*/*/*/result.json"))]


# What counts as running a solver, in a shell command or a script the agent wrote.
SOLVERS = {"CalculiX": r"\bccx\b", "Elmer": r"ElmerSolver", "OpenFOAM": r"(simple|pimple|ico|piso|buoyant\w*)Foam|chtMultiRegion|openfoam2512",
           "MuJoCo": r"import mujoco|mj_step", "openEMS": r"openEMS", "YADE": r"\byade\b",
           "FreeCAD": r"freecadcmd", "scipy": r"scipy\.(sparse|integrate|optimize|linalg)|eigsh|spsolve"}
NOT_SOLVING = re.compile(r"(add|boolean|bounding|check|contact|delete|describe|export|face|fillet|get|import|job|list|mass|measure|new|open|query|render|resolve|restart|run_script|"
                         r"save|section|set|solve_cap|transform|undo)_|solve_capabilities|bounding_box|fem_(new|set|add|mesh|\w*result)")


def effort(r):
    """Which solvers a trial ran, and its tokens, from its trace."""
    path = RUNS / r["run"] / r["model"] / r["arm"] / r["task"] / str(r["trial"]) / "trace.jsonl"
    ran, tokens = set(), 0
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "result":
            u = d.get("usage") or {}
            tokens = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
        for c in (d.get("message") or {}).get("content") or [] if d.get("type") == "assistant" else []:
            if c.get("type") != "tool_use":
                continue
            if c["name"].startswith(f"mcp__{SERVER}__"):
                tool = c["name"].split("__")[-1]
                ran |= set() if NOT_SOLVING.match(tool) else {tool}
            else:
                ran |= {k for k, v in SOLVERS.items() if re.search(v, json.dumps(c["input"]))}
    return {"ran": sorted(ran), "tokens": tokens}


def rate(results):
    """(pass rate, low, high): the mean over tasks with Wilson's 95 % interval. The tasks are the sample:
    more trials of one task sharpen its own rate but do not count as more tasks."""
    by = {}
    for r in results:
        by.setdefault(r["task"], []).append(bool(r["pass"]))
    n, z = len(by), 1.96
    if not n:
        return float("nan"), float("nan"), float("nan")
    p = sum(sum(v) / len(v) for v in by.values()) / n
    mid, half = (p + z * z / 2 / n) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / 4 / n / n) / (1 + z * z / n)
    return p, max(0., mid - half), min(1., mid + half)


def summary(results):
    """One row per task set, model and arm."""
    print("\n| Tasks | Model | Arm | Passed | Rate, 95 % interval | Cost per correct answer |\n|---|---|---|---|---|---|")
    graded = [r for r in results if r["pass"] is not None]
    for s in SETS:
        for model in sorted({r["model"] for r in graded}):
            for arm in ARMS:
                rs = [r for r in graded if r["task"][0] == s and r["model"] == model and r["arm"] == arm]
                if not rs:
                    continue
                passed, cost = sum(r["pass"] for r in rs), sum(r["charged_usd"] or 0 for r in rs)
                p, lo, hi = rate(rs)
                print(f"| {s}, {len({r['task'] for r in rs})} | {model} | {arm} | {passed}/{len(rs)} | {p:.0%}, {lo:.0%} to {hi:.0%} | "
                      f"{f'${cost / passed:.2f}' if passed else 'none correct'} |")
    print("\nThe interval treats the tasks as the sample, so more trials per task do not narrow it. Cost per correct answer "
          "is all the arm's graded trials cost, failures included, over its passes.")


def cmd_report(opts):
    results = load_results(opts.name)
    if opts.blind:
        for r in sorted((r for r in results if r["pass"] is False), key=lambda r: r["task"]):
            print(f"{r['task']} [{r['stop']}] {'; '.join(r['failures'])[:400]}")
        return 0
    summary(results)
    if n := sum(r["pass"] is None for r in results):
        print(f"\n{n} trials have no verdict and are not counted: run the same NAME again.")
    for model in sorted({r["model"] for r in results}):
        rs = [r for r in results if r["model"] == model and r["pass"] is not None]
        arms = [a for a in ARMS if any(r["arm"] == a for r in rs)]
        print(f"\n## {model}\n\n| Arm | Passed | Mean cost | Mean turns | Mean time | Runs that called AnkusDrive | Timeout/budget |\n|---|---|---|---|---|---|---|")
        for a in arms:
            ok = [r for r in rs if r["arm"] == a]
            used = f"{sum(r['server_calls'] > 0 for r in ok)}/{len(ok)}" if ARMS[a]["toolsets"] else "n/a"
            print(f"| {a} | {sum(r['pass'] for r in ok)}/{len(ok)} | ${ab.mean([r['charged_usd'] for r in ok]):.2f} | "
                  f"{ab.mean([r['turns'] for r in ok]):.0f} | {ab.mean([r['wall_s'] for r in ok]):.0f} s | {used} | "
                  f"{sum(r['stop'] != 'done' for r in ok)} |")
        used = {a: [effort(r) for r in rs if r["arm"] == a] for a in arms}
        print("\n| Arm | Tokens read and written, mean | Runs that ran a solver or an analysis tool | What was run, in how many runs |\n|---|---|---|---|")
        for a, es in used.items():
            tally = Counter(x for e in es for x in e["ran"])
            print(f"| {a} | {ab.mean([e['tokens'] for e in es]) / 1000:.0f}k | {sum(bool(e['ran']) for e in es)}/{len(es)} | "
                  f"{', '.join(f'{k} {n}' for k, n in tally.most_common(12))} |")
        rates = {a: ab.task_rates(rs, a) for a in arms}
        for a in arms[1:]:
            if g := ab.paired_gap(rates[arms[0]], rates[a]):
                print(f"\n{a} minus {arms[0]}: {g[0]:+.0%} (95 % interval {g[1]:+.0%} to {g[2]:+.0%}, {g[3]} tasks)")
        print("\n| Task | " + " | ".join(arms) + " |\n|---" + "|---" * len(arms) + "|")
        for t in TASKS:
            cells = []
            for a in arms:
                ok = [r for r in rs if r["arm"] == a and r["task"] == t]
                cells.append(f"{sum(r['pass'] for r in ok)}/{len(ok)}, {ab.mean([r['wall_s'] for r in ok]) / 60:.0f} min, "
                             f"${ab.mean([r['charged_usd'] for r in ok]):.2f}" if ok else "")
            if any(cells):
                print(f"| {t} | " + " | ".join(cells) + " |")
    ab.RUNS = RUNS
    print(f"\nTotal charged, retries included: ${ab.Ledger(opts.name).total():.2f}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("check")
    p = sub.add_parser("run")
    p.add_argument("name")
    p.add_argument("--max-usd", type=float, required=True, help="stop starting trials before the run can pass this")
    p.add_argument("--trial-usd", type=float, default=3.0)
    p.add_argument("--models", required=True, help="comma list of model IDs")
    p.add_argument("--effort")
    p.add_argument("--arms", default="solvers,solvers+ankusdrive,ankusdrive-only")
    p.add_argument("--tasks", default="", help="comma list of sets (S, H), numbers (H3) or IDs; default all")
    p.add_argument("--trials", type=int, default=1)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--cpus", type=int, default=2)
    p.add_argument("--timeout-min", type=float, default=30)
    p.add_argument("--tools-tag", default="tools", help="image tag for the AnkusDrive arms, to compare versions")
    p = sub.add_parser("report")
    p.add_argument("name")
    p.add_argument("--blind", action="store_true")
    opts = ap.parse_args(argv)
    if re.fullmatch(r"[A-Za-z0-9][\w.-]*", getattr(opts, "name", "x")) is None:
        ap.error("NAME must be letters, digits, dots and dashes")
    return {"build": cmd_build, "check": cmd_check, "run": cmd_run, "report": cmd_report}[opts.cmd](opts)


if __name__ == "__main__":
    sys.exit(bool(main()))
