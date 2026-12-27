"""The analysis package's own MCP server, ``ankusdrive-analysis mcp`` (#573, steps 4-5).

``ankusdrive_analysis.mcp_tools`` writes 43 tools once (the hand calculations and
manufacturing checks whose worker handler is one call into the analysis package).
The analysis server runs them in-process with no FreeCAD; ``ankusdrive mcp``
registers ``mcp_tools.bound(...)`` copies that send the same arguments to its FreeCAD
worker instead. Two tiers:

  * **static** (stdlib; runs everywhere, fast-checks included) —
      - ``ankusdrive/mcp_server.py`` writes none of these tools itself and registers
        the bound copies before annotations and toolsets apply; each tool's body
        reaches its handler only through ``_run("its own name", ...)``;
      - ``TARGETS`` names the function the worker's handler of that name calls, and
        it exists;
      - every hand-calc or manufacturing tool whose handler is one such call is
        written here, not in mcp_server.py, so a new one cannot be left off the
        analysis server;
      - ``bound(call)`` copies have each tool's signature, annotations and docstring,
        hand ``call`` the tool's name and arguments, and leave the originals running
        in-process;
      - titles match ankusdrive's, and every tool is read-only and closed-world there;
      - the server's own modules import neither FreeCAD nor ankusdrive, and the
        server module imports with numpy, mcp, pydantic, FreeCAD and ankusdrive all
        blocked;
      - backend discovery: a good backend, a factory, a failed import, a missing
        method and a backend that cannot run are each reported, none hides another;
      - the sidecar tools on the worked example: a clean check, a changed STEP file,
        a broken sidecar, and requirements (failed, passed; unanswered, no
        requirements at all and a changed STEP file are never a pass; a value that is
        not a finite number is refused in either row order);
      - the command line (``version``, ``tools``).
  * **live** (needs the ``mcp`` SDK; SKIPs without it) —
      - ``python -m ankusdrive_analysis mcp`` serves exactly those tools over stdio,
        each titled and read-only, inside its tools/list budget;
      - ``ankusdrive mcp`` serves each of them too, with the same description and
        input schema, less its per-call ``workspace``;
      - a call returns what the analysis function returns, a bad call returns the
        function's own error message, and the sidecar check runs end to end.

Run:  python3 tests/test_analysis_mcp.py
"""
import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MEMBER_SRC = REPO / "packages" / "ankusdrive-analysis" / "src"
PKG = MEMBER_SRC / "ankusdrive_analysis"
MCP_TOOLS = PKG / "mcp_tools.py"
SERVER = PKG / "mcp_server.py"
HOST_SERVER = REPO / "ankusdrive" / "mcp_server.py"
WORKER = REPO / "ankusdrive" / "worker.py"
EXAMPLE = REPO / "packages" / "ankusdrive-analysis" / "examples" / "sidecar"

sys.path.insert(0, str(MEMBER_SRC))
sys.path.insert(0, str(REPO / "tests"))      # the shared _mcp_python helper

# What the analysis server's whole tools/list may cost, in JSON characters (the unit
# test_toolsets_budget.py uses). Measured at 80,824 for 46 tools on 2026-12-15, 82,842 for 47 on 2026-12-17.
BUDGET_CHARS = 90_000

SERVED_FAMILIES = ("hand_calcs", "manufacturing")


# --- parsing (no imports of the code under test) ------------------------------------

def _tree(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def _host_tools():
    """{name: FunctionDef} for every @mcp.tool() written in ankusdrive/mcp_server.py."""
    return {n.name: n for n in _tree(HOST_SERVER).body
            if isinstance(n, ast.FunctionDef)
            and any(ast.unparse(d) == "mcp.tool()" for d in n.decorator_list)}


def _literal_dict(path, name):
    for node in _tree(path).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name
                                                for t in node.targets):
            return node.value
    raise AssertionError(f"{path.name} has no {name} = {{...}}")


def _copies():
    """{name: FunctionDef} for each tool in mcp_tools.TOOLS, plus TOOLS' titles."""
    funcs = {n.name: n for n in _tree(MCP_TOOLS).body if isinstance(n, ast.FunctionDef)}
    table = _literal_dict(MCP_TOOLS, "TOOLS")
    out, titles = {}, {}
    for k, v in zip(table.keys, table.values):
        name = k.value
        fn, title = v.elts
        assert fn.id == name, f"TOOLS[{name!r}] points at {fn.id}"
        out[name] = funcs[name]
        titles[name] = title.value
    return out, titles


def _targets():
    table = _literal_dict(MCP_TOOLS, "TARGETS")
    return {k.value: tuple(e.value for e in v.elts) for k, v in zip(table.keys, table.values)}


def _splat_handlers():
    """{handler name: (module, function)} for worker handlers whose whole body (past
    the docstring) is one import from the analysis package and one call that splats
    the request into a function of it."""
    out = {}
    for node in _tree(WORKER).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        names = [d.args[0].value for d in node.decorator_list
                 if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "handler"
                 and d.args and isinstance(d.args[0], ast.Constant)]
        if not names:
            continue
        body = [b for b in node.body
                if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
        if len(body) != 2:
            continue
        imp, ret = body
        if not (isinstance(imp, ast.ImportFrom) and len(imp.names) == 1
                and imp.module in ("ankusdrive.analysis", "ankusdrive_analysis")):
            continue
        if not (isinstance(ret, ast.Return) and isinstance(ret.value, ast.Call)
                and isinstance(ret.value.func, ast.Attribute)):
            continue
        call, pname = ret.value, node.args.args[0].arg
        alias = imp.names[0].asname or imp.names[0].name
        if (call.args or len(call.keywords) != 1 or call.keywords[0].arg is not None
                or getattr(call.keywords[0].value, "id", None) != pname
                or getattr(call.func.value, "id", None) != alias):
            continue
        for n in names:
            out[n] = (imp.names[0].name, call.func.attr)
    return out


def _families():
    """ankusdrive.toolsets.FAMILIES, read without importing ankusdrive."""
    src = (REPO / "ankusdrive" / "toolsets.py").read_text(encoding="utf-8")
    for node in ast.parse(src).body:
        # FAMILIES: dict = {"core": """...""", ...}, split into frozensets afterwards
        if (isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "FAMILIES"
                and isinstance(node.value, ast.Dict)):
            return {k.value: set(v.value.split())
                    for k, v in zip(node.value.keys, node.value.values)}
    raise AssertionError("ankusdrive/toolsets.py has no FAMILIES")


def _host_annotations():
    """ankusdrive.tool_annotations, run from its source (it imports nothing)."""
    ns = {"__name__": "tool_annotations_probe"}
    exec(compile((REPO / "ankusdrive" / "tool_annotations.py").read_text(encoding="utf-8"),
                 "tool_annotations.py", "exec"), ns)
    return ns


def _calls_named(fn, names):
    return [n for n in ast.walk(fn)
            if isinstance(n, ast.Call) and getattr(n.func, "id", None) in names]


# --- static tier --------------------------------------------------------------------

def test_ankusdrive_registers_these_tools():
    host = _host_tools()
    copies, _ = _copies()
    targets = _targets()
    assert len(copies) >= 40, f"only {len(copies)} tools parsed"
    assert set(targets) == set(copies), f"TARGETS and TOOLS differ: {sorted(set(targets) ^ set(copies))}"
    twice = sorted(set(host) & set(copies))
    assert not twice, f"written both in ankusdrive/mcp_server.py and in mcp_tools.py: {twice}"
    modules = {m for m, _ in targets.values()}
    for name, fn in copies.items():
        runs = _calls_named(fn, {"_run"})
        assert len(runs) == 1 and runs[0].args and getattr(runs[0].args[0], "value", None) == name \
            and len(runs[0].args) == 1, f"{name}: the body must reach its handler through one _run({name!r}, ...)"
        assert not _calls_named(fn, {"_call"}), f"{name}: calls _call; use _run"
        direct = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", None) in modules]
        assert not direct, f"{name}: calls an analysis module directly, which ankusdrive would run outside its worker"
    src = HOST_SERVER.read_text(encoding="utf-8")
    assert "from .analysis import mcp_tools as _analysis_tools" in src, \
        "ankusdrive/mcp_server.py does not import the analysis package's tools"
    at = src.find("_analysis_tools.bound(")
    assert at != -1, "ankusdrive/mcp_server.py never registers the analysis package's tools"
    for later in ("_tool_annotations.apply(mcp)", "TOOLSETS = _toolsets.apply(mcp)"):
        assert at < src.find(later), f"the analysis tools are registered after {later}"


def test_targets_are_what_the_worker_calls():
    handlers = _splat_handlers()
    for name, (module, function) in _targets().items():
        assert handlers.get(name) == (module, function), (
            f"{name}: ankusdrive's worker handler calls {handlers.get(name)}, "
            f"the analysis server calls {(module, function)}")
        src = PKG / f"{module}.py"
        assert src.is_file(), f"{name}: no module {src}"
        defs = {n.name for n in _tree(src).body if isinstance(n, ast.FunctionDef)}
        assert function in defs, f"{name}: {module}.py defines no {function}"


def test_every_pure_tool_is_served():
    """A hand-calc or manufacturing tool whose worker handler is one call into the
    analysis package runs fine without FreeCAD, so it belongs in mcp_tools.py, where
    both servers take it from. Move a new one there (signature and docstring as they
    are; its ``_call("name", ...)`` becomes ``_run("name", ...)``) and add it to TOOLS
    and TARGETS."""
    fams = _families()
    host = _host_tools()
    handlers = _splat_handlers()
    copies, _ = _copies()
    pure_here = []
    for fam in SERVED_FAMILIES:
        for name in fams[fam]:
            fn = host.get(name)
            if fn is None or name not in handlers:
                continue
            calls = _calls_named(fn, {"_call"})
            if len(calls) == 1 and calls[0].args and getattr(calls[0].args[0], "value", None) == name:
                pure_here.append(name)
    assert not pure_here, f"pure tools still written in ankusdrive/mcp_server.py: {sorted(pure_here)}"
    served = set().union(*(fams[f] for f in SERVED_FAMILIES))
    stray = sorted(n for n in copies if n not in served or n not in handlers)
    assert not stray, f"tools in mcp_tools.py that are not pure {SERVED_FAMILIES} tools: {stray}"


def test_bound_copies_send_to_the_worker():
    import inspect
    from ankusdrive_analysis import mcp_tools as m
    from ankusdrive_analysis import machine_elements
    sent = []
    bound = m.bound(lambda name, **params: sent.append((name, params)) or {"sent": name})
    assert list(bound) == list(m.TOOLS)
    for name, (copy, title) in bound.items():
        fn, want_title = m.TOOLS[name]
        assert copy is not fn and title == want_title, name
        assert inspect.signature(copy) == inspect.signature(fn), name
        assert copy.__doc__ == fn.__doc__ and copy.__name__ == name, name
        assert copy.__annotations__ == fn.__annotations__, name
    args = {"bolt_size": "M8", "property_class": "8.8", "torque_nm": 25}
    assert bound["bolted_joint_check"][0](**args) == {"sent": "bolted_joint_check"}
    assert sent == [("bolted_joint_check", {**args, "k_factor": 0.2, "external_load_n": 0.0,
                                            "joint_stiffness_ratio": 0.3,
                                            "material": "Steel-4140-QT",
                                            "preload_target_pct": 0.75})], sent
    assert m.bolted_joint_check(**args) == machine_elements.bolted_joint_check(**args), \
        "binding a copy changed the in-process original"


def test_titles_and_hints_match_ankusdrive():
    ta = _host_annotations()
    _, titles = _copies()
    for name, title in titles.items():
        assert title == ta["title_for"](name), f"{name}: title {title!r}, ankusdrive {ta['title_for'](name)!r}"
        assert ta["hints_for"](name) == {"readOnlyHint": True, "openWorldHint": False}, \
            f"{name}: ankusdrive does not class it read-only and closed-world"


def test_server_modules_import_no_cad():
    for path in (MCP_TOOLS, SERVER, PKG / "backends.py", PKG / "__main__.py"):
        for node in ast.walk(_tree(path)):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                mods = [node.module or ""]
            for m in mods:
                top = m.split(".")[0]
                assert top not in ("FreeCAD", "FreeCADGui", "Part", "ankusdrive"), \
                    f"{path.name} imports {m}"
    probe = r'''
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("numpy", "mcp", "pydantic", "FreeCAD", "Part", "ankusdrive"):
            raise ImportError("blocked " + name)
sys.meta_path.insert(0, Block())
import ankusdrive_analysis.mcp_server as m
print("TOOLS", len(m.all_tools()))
# the formulas behind them, which only reach for numpy in a call that needs it
import importlib
from ankusdrive_analysis import mcp_tools
for module in sorted({target[0] for target in mcp_tools.TARGETS.values()}):
    importlib.import_module("ankusdrive_analysis." + module)
'''
    env = {**os.environ, "PYTHONPATH": str(MEMBER_SRC)}
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                         timeout=120, env=env, cwd=tempfile.gettempdir())
    assert out.returncode == 0 and "TOOLS " in out.stdout, out.stdout + out.stderr


class _EP:
    """Enough of importlib.metadata.EntryPoint for discover()."""
    def __init__(self, name, value, obj=None, exc=None):
        self.name, self.value, self._obj, self._exc = name, value, obj, exc

    def load(self):
        if self._exc:
            raise self._exc
        return self._obj


def _fake_backend(ok=True, drop=None):
    methods = {m: (lambda self, *a, **k: None) for m in (
        "open_step", "solids", "faces", "mass_properties", "clearance", "close")}
    methods["status"] = (lambda self: {"ok": True, "version": "1.1.3"} if ok
                         else {"ok": False, "reason": "freecadcmd not found"})
    methods["name"] = "fake"
    if drop:
        methods.pop(drop)
    return type("Fake", (), methods)


def test_backend_discovery():
    from ankusdrive_analysis import backends
    good = _fake_backend()
    rows = backends.discover([
        _EP("zz_class", "pkg:Good", good),
        _EP("factory", "pkg:make", lambda: good()),
        _EP("instance", "pkg:inst", good()),
        _EP("broken", "pkg:Broken", exc=ImportError("no module named pkg")),
        _EP("partial", "pkg:Partial", _fake_backend(drop="faces")),
        _EP("offline", "pkg:Offline", _fake_backend(ok=False)),
    ])
    by = {r["name"]: r for r in rows}
    assert [r["name"] for r in rows] == sorted(by), "rows are not in name order"
    for name in ("zz_class", "factory", "instance"):
        assert by[name]["ok"] and isinstance(by[name]["backend"], backends.GeometryBackend), by[name]
        assert by[name]["version"] == "1.1.3"
    assert not by["broken"]["ok"] and "ImportError" in by["broken"]["reason"]
    assert not by["partial"]["ok"] and "missing faces" in by["partial"]["reason"]
    assert not by["offline"]["ok"] and by["offline"]["reason"] == "freecadcmd not found"
    plain = backends.describe(rows)
    assert all("backend" not in r for r in plain)
    json.dumps(plain)                                 # a tool result must serialize
    assert backends.discover([]) == []


def test_sidecar_tools():
    from ankusdrive_analysis import mcp_server as m
    side = EXAMPLE / "cantilever_block.sidecar.json"
    r = m.sidecar_check(str(side))
    assert r["ok"] and r["step_checked"] and r["problems"] == [], r
    assert r["bodies"] == ["block"] and "tip" in r["regions"], r
    json.dumps(r)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shutil.copy(side, tmp / side.name)
        (tmp / "cantilever_block.step").write_bytes(
            (EXAMPLE / "cantilever_block.step").read_bytes() + b"\n")
        r = m.sidecar_check(str(tmp / side.name))
        assert not r["ok"] and r["problems"][0]["path"] == "/geometry/sha256", r
        r = m.sidecar_check(str(tmp / side.name), check_step=False)
        assert r["ok"] and not r["step_checked"], r
        doc = json.loads(side.read_text(encoding="utf-8"))
        del doc["regions"]
        (tmp / "bad.json").write_text(json.dumps(doc), encoding="utf-8")
        r = m.sidecar_check(str(tmp / "bad.json"))
        assert not r["ok"] and r["problems"] and "bodies" not in r, r
    doc = json.loads(side.read_text(encoding="utf-8"))
    reqs = doc["requirements"]
    first, rest = reqs[0], reqs[1:]
    over = {"quantity": first["quantity"], "value": first["limit"] * 2 if first["comparison"] == "<="
            else first["limit"] / 2}
    for k in ("region", "body", "load_case"):
        if k in first:
            over[k] = first[k]
    r = m.sidecar_requirements(str(side), [over])
    assert r["passed"] is False and r["failed"] == [first["id"]], r
    assert set(r["unanswered"]) == {q["id"] for q in rest}, r
    rows = []
    for q in reqs:
        row = {"quantity": q["quantity"], "value": q["limit"]}
        for k in ("region", "body", "load_case"):
            if k in q:
                row[k] = q[k]
        rows.append(row)
    r = m.sidecar_requirements(str(side), rows)
    assert r["passed"] is True and not r["failed"] and not r["unanswered"], r
    r = m.sidecar_requirements(str(side), [])
    assert r["passed"] is None and len(r["unanswered"]) == len(reqs), r
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shutil.copy(EXAMPLE / "cantilever_block.step", tmp / "cantilever_block.step")
        none = dict(doc)
        none.pop("requirements")
        (tmp / "none.json").write_text(json.dumps(none), encoding="utf-8")
        r = m.sidecar_requirements(str(tmp / "none.json"), rows)
        assert r["passed"] is None and r["requirements"] == [], \
            f"no requirements checked is not a pass: {r}"
        (tmp / "cantilever_block.step").write_bytes(
            (EXAMPLE / "cantilever_block.step").read_bytes() + b"\n")
        shutil.copy(side, tmp / side.name)
        r = m.sidecar_requirements(str(tmp / side.name), rows)
        assert r["passed"] is None and r["step_problems"], \
            f"a changed STEP file still passed: {r}"
        r = m.sidecar_requirements(str(tmp / side.name), rows, check_step=False)
        assert r["passed"] is True and r["step_problems"] == [], r
    good = dict(rows[0])
    for bad in ({"value": 1}, {**good, "value": float("nan")}, {**good, "value": float("inf")},
                {**good, "value": "120 MPa"}, {**good, "value": True}, {**good, "value": None}):
        for order in ([bad, good], [good, bad]):
            try:
                m.sidecar_requirements(str(side), order)
            except ValueError as e:
                assert f"results[{order.index(bad)}]" in str(e), str(e)
            else:
                raise AssertionError(f"a result row {bad!r} was accepted")


class _StandIn:
    """A geometry backend that reports the example block's solid and faces from the
    sidecar's own fingerprints, plus whatever solids a test adds, and measures by
    table. It records what is open so a test can see every model closed."""
    name = "stand-in"

    def __init__(self, extra_solids=(), gaps=None):
        doc = json.loads((EXAMPLE / "cantilever_block.sidecar.json").read_text(encoding="utf-8"))
        block = doc["geometry"]["bodies"][0]
        self._solids = [{"index": "S1", "volume": block["volume_mm3"],
                         "centroid": block["centroid"]}, *extra_solids]
        self._faces = [{"index": f"S1/F{i}", "solid": "S1", **r["faces"][0]["fingerprint"]}
                       for i, r in enumerate(doc["regions"].values(), 1)]
        self._gaps = gaps or {}
        self.open, self.calls = set(), []

    def status(self):
        return {"ok": True}

    def open_step(self, path):
        self.open.add("m1")
        return "m1"

    def solids(self, model):
        return [dict(x) for x in self._solids]

    def faces(self, model):
        return [dict(x) for x in self._faces]

    def mass_properties(self, model, solid, density_kg_m3=None):
        v = next(x["volume"] for x in self._solids if x["index"] == solid)
        out = {"volume_mm3": v, "area_mm2": 1.0, "centroid": [0, 0, 0]}
        if density_kg_m3 is not None:
            out["mass_kg"] = v * density_kg_m3 * 1e-9
        return out

    def clearance(self, model, first, second):
        self.calls.append((tuple(first), tuple(second)))
        gap = min(self._gaps[(f.split("/")[0], s)] for f in first for s in second)
        if gap < 0:
            return {"status": "interference", "clearance_mm": 0.0,
                    "overlap_volume_mm3": -gap}
        return {"status": "clear" if gap else "contact", "clearance_mm": float(gap)}

    def close(self, model):
        self.open.discard(model)


def test_step_check_with_a_stand_in_backend():
    """step_check's binding, measuring and judging, with no CAD program."""
    from ankusdrive_analysis import mcp_server as m
    from ankusdrive_analysis import step_geometry as geo
    side = EXAMPLE / "cantilever_block.sidecar.json"
    real_pick = geo.pick_backend
    try:
        be = _StandIn()
        geo.pick_backend = lambda name=None: be
        r = m.step_check(str(side))
        assert r["ok"] and r["backend"] == "stand-in" and r["bodies"]["block"]["solid"] == "S1", r
        assert abs(r["bodies"]["block"]["mass_kg"] - 0.054) < 1e-12, r["bodies"]
        assert {"quantity": "volume", "value": 20000.0, "body": "block"} in r["results"], r
        assert r["pairs"] == [] and any("one body" in n for n in r["notes"]), r
        assert r["failed"] == [] and r["passed"] is None, r          # FEM still unanswered
        assert sorted(r["unanswered"]) == ["REQ-DEF-01", "REQ-STR-01"], r
        assert not be.open, "the model was left open"
        json.dumps(r)

        # a second solid the sidecar does not claim: refused, and closed
        be = _StandIn(extra_solids=[{"index": "S2", "volume": 5.0, "centroid": [0, 0, 50]}])
        r = m.step_check(str(side))
        assert not r["ok"] and r["stage"] == "bodies" and not be.open, r

        # a region that no longer matches: refused at regions, and closed
        be = _StandIn()
        be._faces = be._faces[1:]
        r = m.step_check(str(side))
        assert not r["ok"] and r["stage"] == "regions" and not be.open, r

        # a changed STEP file never reaches the backend
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(side, tmp / side.name)
            (tmp / "cantilever_block.step").write_bytes(
                (EXAMPLE / "cantilever_block.step").read_bytes() + b"\n")
            be = _StandIn()
            r = m.step_check(str(tmp / side.name))
            assert not r["ok"] and r["stage"] == "step_file" and not be.calls, r

        # two bodies: pairs, per-body and overall clearance, a region's clearance
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(EXAMPLE / "cantilever_block.step", tmp / "cantilever_block.step")
            doc = json.loads(side.read_text(encoding="utf-8"))
            doc["geometry"]["bodies"].append({"id": "pin", "volume_mm3": 100.0,
                                              "centroid": [200.0, 0.0, 0.0],
                                              "material": "AL6061-T6"})
            for reg in doc["regions"].values():
                reg["body"] = "block"
            doc["requirements"] = [
                {"id": "TIP-GAP", "quantity": "min_clearance", "comparison": ">=",
                 "limit": 5.0, "unit": "mm", "region": "tip"},
                {"id": "PIN-GAP", "quantity": "min_clearance", "comparison": ">=",
                 "limit": 5.0, "unit": "mm", "body": "pin"},
                {"id": "TOTAL", "quantity": "mass", "comparison": "<=", "limit": 1.0,
                 "unit": "kg"}]
            (tmp / "two.json").write_text(json.dumps(doc), encoding="utf-8")
            be = _StandIn(extra_solids=[{"index": "S2", "volume": 100.0,
                                         "centroid": [200.0, 0.0, 0.0]}],
                          gaps={("S1", "S2"): 3.0})
            r = m.step_check(str(tmp / "two.json"))
            assert r["ok"], r
            assert r["pairs"] == [{"a": "block", "b": "pin", "status": "clear",
                                   "clearance_mm": 3.0}], r["pairs"]
            by = {q["id"]: q for q in r["requirements"]}
            assert by["PIN-GAP"]["value"] == 3.0 and by["PIN-GAP"]["passed"] is False, by
            assert by["TIP-GAP"]["value"] == 3.0 and by["TIP-GAP"]["passed"] is False, by
            assert (("S1/F2",), ("S2",)) in be.calls, be.calls        # tip's faces vs pin
            assert by["TOTAL"]["passed"] is True and r["passed"] is False, r
            assert not be.open

            be = _StandIn(extra_solids=[{"index": "S2", "volume": 100.0,
                                         "centroid": [200.0, 0.0, 0.0]}],
                          gaps={("S1", "S2"): -40.0})
            r = m.step_check(str(tmp / "two.json"))
            assert r["interfering"] == [["block", "pin"]], r
            assert {"quantity": "min_clearance", "value": 0.0} in r["results"], r["results"]
    finally:
        geo.pick_backend = real_pick


def test_no_backend_is_named_in_the_error():
    from ankusdrive_analysis import backends
    from ankusdrive_analysis import step_geometry as geo
    real = backends._entry_points
    try:
        backends._entry_points = lambda: []
        try:
            geo.pick_backend()
        except RuntimeError as e:
            assert "no geometry backend is installed" in str(e) and "ankusdrive" in str(e), e
        else:
            raise AssertionError("pick_backend() found a backend in an empty list")
        backends._entry_points = lambda: [_EP("offline", "pkg:Offline", _fake_backend(ok=False))]
        try:
            geo.pick_backend()
        except RuntimeError as e:
            assert "offline: freecadcmd not found" in str(e), e
        else:
            raise AssertionError("pick_backend() used a backend that cannot run")
    finally:
        backends._entry_points = real


def test_freecad_backend_is_registered():
    """ankusdrive registers its backend, and the class has every protocol method
    (parsed, so no FreeCAD and no ankusdrive import is needed)."""
    from ankusdrive_analysis import backends
    import tomllib
    meta = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    eps = meta["project"]["entry-points"][backends.ENTRY_POINT_GROUP]
    assert eps == {"freecad": "ankusdrive.backend:FreeCADBackend"}, eps
    cls = next(n for n in _tree(REPO / "ankusdrive" / "backend.py").body
               if isinstance(n, ast.ClassDef) and n.name == "FreeCADBackend")
    have = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
    have |= {t.id for n in cls.body if isinstance(n, ast.Assign) for t in n.targets
             if isinstance(t, ast.Name)}
    want = [n for n in backends.GeometryBackend.__dict__
            if not n.startswith("_") and callable(backends.GeometryBackend.__dict__[n])]
    assert set(want) | {"name"} <= have, sorted(set(want) | {"name"} - have)


def test_own_tool_docstrings():
    from ankusdrive_analysis import mcp_server as m
    for name, (fn, title) in m.OWN_TOOLS.items():
        doc = fn.__doc__ or ""
        assert "Returns" in doc and len(doc) > 120, f"{name}: docstring has no Returns"
        assert title and title[0].isupper(), name


def test_command_line():
    env = {**os.environ, "PYTHONPATH": str(MEMBER_SRC)}
    ver = (PKG / "__init__.py").read_text(encoding="utf-8")
    out = subprocess.run([sys.executable, "-m", "ankusdrive_analysis", "version"],
                         capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0 and f'"{out.stdout.strip()}"' in ver, out.stdout + out.stderr
    out = subprocess.run([sys.executable, "-m", "ankusdrive_analysis", "tools"],
                         capture_output=True, text=True, timeout=60, env=env)
    names = [ln.split()[0] for ln in out.stdout.splitlines() if ln.strip()]
    copies, _ = _copies()
    assert out.returncode == 0 and set(copies) | {"sidecar_check"} <= set(names), out.stderr
    pyproject = (REPO / "packages" / "ankusdrive-analysis" / "pyproject.toml").read_text(encoding="utf-8")
    assert 'ankusdrive-analysis = "ankusdrive_analysis.mcp_server:main"' in pyproject


# --- live tier (mcp) ----------------------------------------------------------------

def _serve(argv, env_extra=None):
    """tools/list from a stdio MCP server, plus a function to call tools on it."""
    env = {**os.environ, **(env_extra or {})}
    p = subprocess.Popen(argv, cwd=REPO, env=env, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
    ids = iter(range(1, 10_000))

    def rpc(method, params):
        i = next(ids)
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method,
                                  "params": params}) + "\n")
        p.stdin.flush()
        deadline = time.time() + 120
        while time.time() < deadline:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError(f"server exited before answering {method}")
            msg = json.loads(line)
            if msg.get("id") == i:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg["result"]
        raise TimeoutError(method)

    rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test_analysis_mcp", "version": "1"}})
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    p.stdin.flush()
    tools = rpc("tools/list", {})["tools"]
    return p, tools, lambda name, args: rpc("tools/call", {"name": name, "arguments": args})


def _stop(p):
    p.stdin.close()
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()


def _analysis_env():
    return {"PYTHONPATH": os.pathsep.join([str(MEMBER_SRC), os.environ.get("PYTHONPATH", "")])}


def test_live_tools_list_and_calls():
    from ankusdrive_analysis import mcp_server as m
    from ankusdrive_analysis import machine_elements
    p, tools, call = _serve([sys.executable, "-m", "ankusdrive_analysis", "mcp"], _analysis_env())
    try:
        names = {t["name"] for t in tools}
        assert names == set(m.all_tools()), f"served {sorted(names ^ set(m.all_tools()))}"
        for t in tools:
            ann = t.get("annotations") or {}
            assert ann.get("readOnlyHint") is True and ann.get("openWorldHint") is False, t["name"]
            assert t.get("title") == m.all_tools()[t["name"]][1], t["name"]
            assert "workspace" not in t["inputSchema"].get("properties", {}), t["name"]
        chars = len(json.dumps(tools))
        print(f"    analysis server: {len(tools)} tools, {chars} chars (~{chars // 4} tokens), "
              f"budget {BUDGET_CHARS}")
        assert chars <= BUDGET_CHARS, f"tools/list is {chars} chars, over {BUDGET_CHARS}"

        args = {"bolt_size": "M8", "property_class": "8.8", "torque_nm": 25}
        res = call("bolted_joint_check", args)
        assert not res.get("isError") and not res.get("is_error"), res
        got = res.get("structuredContent")
        if got is None:
            got = json.loads(res["content"][0]["text"])
        got = got.get("result", got) if isinstance(got, dict) and set(got) == {"result"} else got
        want = machine_elements.bolted_joint_check(
            bolt_size="M8", property_class="8.8", torque_nm=25)
        assert json.loads(json.dumps(want)) == got, (got, want)

        res = call("bolted_joint_check", {"bolt_size": "M8"})       # no torque, no preload
        assert res.get("isError") or res.get("is_error"), res
        text = res["content"][0]["text"]
        try:
            machine_elements.bolted_joint_check(bolt_size="M8")
        except Exception as e:
            assert str(e) in text, f"the error lost its message: {text!r} vs {e}"
        else:
            raise AssertionError("bolted_joint_check(bolt_size='M8') did not raise")

        res = call("sidecar_check", {"sidecar_path": str(EXAMPLE / "cantilever_block.sidecar.json")})
        body = res.get("structuredContent") or json.loads(res["content"][0]["text"])
        assert body.get("ok") is True, body
    finally:
        _stop(p)


def test_live_schemas_match_ankusdrive():
    """Each of these tools is served by ankusdrive mcp too, and a client sees the same
    there, less the per-call workspace argument that only ankusdrive has."""
    copies, _ = _copies()
    p, ours, _call_a = _serve([sys.executable, "-m", "ankusdrive_analysis", "mcp"], _analysis_env())
    _stop(p)
    env = {"ANKUSDRIVE_TOOLSETS": "all", "ANKUSDRIVE_ALLOW_RUN_SCRIPT": "false",
           "ANKUSDRIVE_CONFIG": str(REPO / "tests" / "no-such-config.toml")}
    p, theirs, _call_h = _serve([sys.executable, "-m", "ankusdrive", "mcp"], env)
    _stop(p)
    ours = {t["name"]: t for t in ours}
    theirs = {t["name"]: t for t in theirs}
    missing = sorted(set(copies) - set(theirs))
    assert not missing, f"ankusdrive mcp does not serve {missing}"
    for name in copies:
        a, h = ours[name], json.loads(json.dumps(theirs[name]))
        h["inputSchema"].get("properties", {}).pop("workspace", None)
        if "workspace" in h["inputSchema"].get("required", []):
            h["inputSchema"]["required"].remove("workspace")
        for key in ("description", "inputSchema", "title", "outputSchema"):
            assert a.get(key) == h.get(key), (
                f"{name}: {key} differs from ankusdrive's\n  ours:   {json.dumps(a.get(key))[:300]}"
                f"\n  theirs: {json.dumps(h.get(key))[:300]}")


# --- runner -------------------------------------------------------------------------

STATIC = [test_ankusdrive_registers_these_tools, test_targets_are_what_the_worker_calls,
          test_every_pure_tool_is_served, test_bound_copies_send_to_the_worker, test_titles_and_hints_match_ankusdrive,
          test_server_modules_import_no_cad, test_backend_discovery, test_sidecar_tools,
          test_step_check_with_a_stand_in_backend, test_no_backend_is_named_in_the_error,
          test_freecad_backend_is_registered, test_own_tool_docstrings, test_command_line]
LIVE = [test_live_tools_list_and_calls, test_live_schemas_match_ankusdrive]


def main():
    from _mcp_python import HOST_DEPS, ensure_mcp_interpreter, mcp_skip_reason
    # The live tier needs mcp and ankusdrive's host deps (its server is compared
    # against); re-exec into an interpreter that has them, or SKIP that tier.
    ensure_mcp_interpreter(__file__, needs=HOST_DEPS)
    have_mcp = all(importlib.util.find_spec(m) is not None for m in HOST_DEPS)
    failures = []
    for fn in STATIC + (LIVE if have_mcp else []):
        t0 = time.time()
        try:
            fn()
            print(f"  PASS {fn.__name__} ({time.time() - t0:.1f}s)")
        except Exception:
            failures.append(fn.__name__)
            print(f"  FAIL {fn.__name__}")
            traceback.print_exc()
    if not have_mcp:
        print(f"  SKIP live tier ({', '.join(f.__name__ for f in LIVE)}) — {mcp_skip_reason()}")
    print(f"{len(STATIC) + (len(LIVE) if have_mcp else 0) - len(failures)} passed, "
          f"{len(failures)} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
