"""Design-for-X screens on parts whose defects are planted by construction, each beside a clean
twin, plus cost, slicing and fit figures with a published or first-principles reference. The access cases put an obstacle
a known distance from a screw, a part or a hand."""
import json
import math
import tempfile
from pathlib import Path

SHEET = [[0, 0], [80, 0], [80, 50], [0, 50]]


def _box(m, w, d, h, at=(0, 0, 0)):
    return m.call("add_primitive", kind="box", w=w, d=d, h=h, placement=list(at))["handle"]


def _cyl(m, r, h, at):
    return m.call("add_primitive", kind="cylinder", r=r, h=h, placement=list(at))["handle"]


def _op(m, op, base, *tools):
    for t in tools:
        base = m.call("boolean_op", op=op, base=base, tool=t)["handle"]
    return base


def _verdicts(reply):
    """{'pass': 1 or 0}, or the refusal."""
    return {"pass": int(reply["pass"])} if "pass" in reply else reply


def _drilled_sheet(m, z, depth, at=(40, 25), r=3):
    b = m.call("sheet_base", thickness_mm=2, profile=SHEET, material="Steel-A36")["handle"]
    return _op(m, "cut", b, _cyl(m, r, depth, (*at, z)))


def _flat_hole(m):
    """The same through hole, drilled from three start heights."""
    m.call("new_document", name="sheet")
    areas = [m.call("sheet_unfold", handle=_drilled_sheet(m, z, h))["blank_area_mm2"]
             for z, h in ((-2, 10), (-3, 10), (0, 2))]
    return {"largest_mm2": max(areas), "smallest_mm2": min(areas)}


def _bracket(m, hole=None):
    m.call("new_document", name="bracket")
    b = m.call("sheet_base", thickness_mm=2, profile=SHEET, material="Steel-A36")["handle"]
    # a list comes back as one JSON text per edge
    edges = json.loads("[" + m.call("list_edges", handle=b)["text"].replace("}\n{", "},{") + "]")
    edge = next(e["tag"] for e in edges if abs(e["length"] - 80) < 1e-6
                and abs(e["centroid"][1] - 50) < 1e-6 and e["centroid"][2] > 1.99)
    f = m.call("sheet_flange", handle=b, edge=edge, length_mm=25, inner_radius_mm=2)["handle"]
    return _op(m, "cut", f, _cyl(m, hole[2], 10, (*hole[:2], -2))) if hole else f


def _hole_by_bend(m):
    r = m.call("dfm_check", handle=_bracket(m, (40, 46, 3)), process="sheet")
    if "sheet" not in r:
        return r
    gap = [f["value_mm"] for f in r["sheet"]["findings"] if f["code"] == "hole_to_bend"]
    return {"pass": int(r["pass"]), "gap_mm": gap[0] if gap else -1.0}


def _sheet_ok(m, hole):
    r = m.call("sheet_check", handle=_bracket(m, hole))
    return {"pass": int(r["ok"])} if "ok" in r else r


def _pocketed(m, *cuts):
    """A 100 x 60 x 30 block with one 20 deep pocket (round, so no sharp corners)."""
    m.call("new_document", name="block")
    return _op(m, "cut", _box(m, 100, 60, 30), _cyl(m, 12, 30, (25, 30, 10)), *cuts)


def _cnc(m, part):
    return _verdicts(m.call("cnc_machinability_check", model=part))


def _narrow_slot(m):
    p = _pocketed(m)
    return _cnc(m, _op(m, "cut", p, _box(m, 1, 80, 30, (70, -10, 5))))


def _thin_rib(m):
    p = _pocketed(m)
    return _cnc(m, _op(m, "cut", p, _box(m, 10, 80, 20, (60, -10, 20)),
                       _box(m, 10, 80, 20, (70.5, -10, 20))))


def _tilted(m):
    """The same block modelled 30 degrees round: the machinist does not care."""
    p = _pocketed(m)
    a = m.call("cnc_time_estimate", model=p, material="AL6061-T6")
    m.call("transform", handle=p, rotate_axis=[0, 0, 1], angle=30)
    b = m.call("cnc_time_estimate", model=p, material="AL6061-T6")
    v = m.call("cnc_machinability_check", model=p)
    if "machine_time_min" not in b:
        return b
    return {"time_ratio": b["machine_time_min"] / a["machine_time_min"], "setups": v["setups"]}


def _web(m):
    """Two 20 mm bores, centres 20.5 mm apart: 0.5 mm between them at the nearest."""
    m.call("new_document", name="web")
    p = _op(m, "cut", _box(m, 80, 50, 20), _cyl(m, 10, 40, (25, 25, -10)), _cyl(m, 10, 40, (45.5, 25, -10)))
    r = m.call("dfm_check", handle=p, process="cnc")
    if "wall_thickness_stats" not in r:
        return r
    return {"pass": int(r["pass"]), "thinnest_mm": r["wall_thickness_stats"]["min_mm"]}


def _tee(m):
    m.call("new_document", name="tee")
    return _op(m, "fuse", _box(m, 10, 10, 30, (-5, -5, 0)), _box(m, 80, 10, 3, (-40, -5, 30)))


def _tee_prints(m):
    t = _tee(m)
    up, down = (m.call("dfm_check", handle=t, process="fdm", pull_axis=a) for a in ("+z", "-z"))
    if "pass" not in up or "pass" not in down:
        return up
    best = m.call("dfm_check", handle=t, process="fdm", pull_axis=up["printing"]["best_orientation"]["pull_axis"])
    return {"upright": int(up["pass"]), "bar_down": int(down["pass"]), "as_advised": int(best.get("pass", -1))}


def _cube_sliced(m):
    m.call("new_document", name="cube")
    r = m.job("slice_gcode_submit", body=_box(m, 40, 40, 40))
    q = r.get("result") or {}
    return {k: q[k] for k in ("filament_cm3", "print_time_s")} if q.get("filament_cm3") else r


def _thin_box_estimate(m):
    r = m.call("slice_estimate", volume_mm3=9626.11, bbox_mm=[60, 40, 30], infill_fraction=0.2, area_mm2=16168)
    return {"filament_g": r["filament_g"], "minutes": r["print_time_min"]} if "filament_g" in r else r


def _ti_billet(m):
    r = m.call("cost_estimate", volume_mm3=48992, stock_volume_mm3=458304, material="Ti-6Al-4V", process="cnc")
    return {"material_usd": r["material_cost"]} if "material_cost" in r else r


def _setup_once(m):
    """The hand-off the tools document, for one part and for a thousand."""
    p = _pocketed(m)
    t = m.call("cnc_time_estimate", model=p, material="AL6061-T6")
    hours = t.get("cycle_time_hr", t["machine_time_hr"])
    cost = [m.call("cost_estimate", volume_mm3=1.7e5, material="AL6061-T6", quantity=q, machine_time_hr=hours,
                   setup_min=t["setup_min_total"], machine_rate_usd_hr=60)["process_cost"] for q in (1, 1000)]
    # at $1 a minute the one-off costs the whole time, and the thousandth only the cutting
    return {"one": cost[0] / t["machine_time_min"],
            "thousand": cost[1] / (t["cutting_min"] + t["setup_min_total"] / 1000)}


def _fit(m):
    r = m.call("fit_class", basic_size=50, fit="H7/p6")
    return {"hole_upper_um": 1e3 * r["hole"]["upper_dev"], "shaft_upper_um": 1e3 * r["shaft"]["upper_dev"],
            "shaft_lower_um": 1e3 * r["shaft"]["lower_dev"]}


def _gap(m):
    chain = [{"name": "housing", "nominal": 50, "plus": 0.1, "minus": 0},
             {"name": "bearing", "nominal": 20, "tol": 0.05, "direction": -1},
             {"name": "spacer", "nominal": 29.5, "plus": 0, "minus": -0.2, "direction": -1}]
    r = m.call("tolerance_stackup", chain=chain, method="montecarlo", samples=40000, spec_min=0.4, spec_max=0.8)
    return {"cpk": r["montecarlo"]["cpk"]}


def _hdpe(m):
    r = m.call("moldability_screen", nominal_mm=2.5, material="HDPE")
    return {"pass": int(r["pass"]), "cavity": r["shrinkage"]["cavity_scale_factor"]}


def _screw(m, at, kind="socket_head_cap_screw", size="M6", length=20):
    return m.call("add_fastener", kind=kind, size=size, length=length, placement=list(at))["handle"]


def _tool(row, name):
    return next(t for t in row["tools_that_fit"] + row["tools_that_do_not"] if t["tool"] == name)


def _drilled(m, r=3.3):
    return _op(m, "cut", _box(m, 60, 60, 10, (-30, -30, 0)), _cyl(m, r, 30, (0, 0, -10)))


def _wall_by_screw(m):
    """An M6 cap screw 9 mm from a wall: what fits, and by how much the rest does not."""
    m.call("new_document", name="wall")
    r = m.call("access_check", target=[_drilled(m), _box(m, 5, 60, 60, (9, -30, 10)), _screw(m, (0, 0, 10))])
    if "fasteners" not in r:
        return r
    f = r["fasteners"][0]
    key, bit = _tool(f, "5 mm hex key, short arm in"), _tool(f, "5 mm bit in a 1/4 in bit ratchet")
    return {"ok": int(r["ok"]), "key_gap_mm": key["clearance_mm"], "key_swing_deg": key["swing_deg"],
            "largest_dia_mm": bit["largest_dia_mm"], "ratchet_over_mm": bit["blocked_by"][0]["overlap_mm"]}


def _channel_screw(m):
    """The same screw at the bottom of a channel 30 mm wide: no key turns 60 degrees in it."""
    m.call("new_document", name="channel")
    r = m.call("access_check", target=[_drilled(m), _box(m, 400, 5, 250, (-200, 15, 10)),
                                       _box(m, 400, 5, 250, (-200, -20, 10)), _screw(m, (0, 0, 10))])
    if "fasteners" not in r:
        return r
    f = r["fasteners"][0]
    return {"tools_that_fit": len(f["tools_that_fit"]), "key_swing_deg": _tool(f, "5 mm hex key, long arm in")["swing_deg"],
            "ratchet_swing_deg": _tool(f, "5 mm bit in a 1/4 in bit ratchet")["swing_deg"]}


def _shim_over_screw(m):
    """A 0.05 mm shim with an 8 mm hole, 12 mm above the 10 mm head of a 20 mm screw."""
    m.call("new_document", name="shim")
    shim = _op(m, "cut", _box(m, 60, 60, 0.05, (-30, -30, 28)), _cyl(m, 4, 5, (0, 0, 26)))
    r = m.call("access_check", target=[_drilled(m), shim, _screw(m, (0, 0, 10))])
    if "fasteners" not in r:
        return r
    i = r["fasteners"][0]["insert"]
    return {"ok": int(i["ok"]), "travel_mm": i["travel_mm"], "short_by_mm": i.get("short_by_mm", 0)}


def _slotted_tongue(m):
    """A tongue 20 wide under lips that leave 10.4 open."""
    m.call("new_document", name="tee")
    block = _op(m, "cut", _box(m, 60, 60, 30, (-30, -30, 0)), _box(m, 80, 10.4, 30, (-40, -5.2, 10)),
                _box(m, 80, 20.4, 8.4, (-40, -10.2, 9.8)))
    tongue = _op(m, "fuse", _box(m, 20, 10, 40, (-10, -5, 10)), _box(m, 20, 20, 8, (-10, -10, 10)))
    free = m.call("access_check", target=[block, tongue], remove=[tongue])
    up = m.call("access_check", target=[block, tongue], remove=[tongue], directions=["+z"])
    if "remove" not in free or "remove" not in up:
        return free
    ways = [d["direction"] for d in free["remove"][0]["directions"] if d["ok"]]
    return {"ways_out": len(ways), "along_x": min(abs(d[0]) for d in ways), "up": int(up["ok"]),
            "caught_mm": up["remove"][0]["directions"][0]["overlap_mm"]}


def _step_bolt_in_well(m):
    """An M8 hex bolt that comes back from STEP with no name to go by, in a 26 mm well 60 deep."""
    m.call("new_document", name="well")
    a = m.call("make_assembly", name="Unit")["handle"]
    block = _op(m, "cut", _box(m, 80, 80, 80, (-40, -40, -20)), _cyl(m, 13, 80, (0, 0, 0)), _cyl(m, 4.5, 60, (0, 0, -30)))
    for h in (block, _screw(m, (0, 0, 0), "hex_bolt", "M8", 25)):
        m.call("add_part", assembly=a, source={"handle": h})
    with tempfile.TemporaryDirectory() as d:
        path = str(Path(d) / "unit.step")
        m.call("export_shape", path=path, object="Unit")
        o = m.call("open_document", path=path)
    if "imported" not in o:
        return o
    roots = [q["handle"] for q in o["objects"] if q["type"] == "App::Part"] or [q["handle"] for q in o["objects"]]
    r = m.call("access_check", target=roots[0])
    if not r.get("fasteners"):
        return r
    f = r["fasteners"][0]
    return {"wrench_mm": f["drive"]["mm"], "ok": int(r["ok"]),
            "socket_gap_mm": _tool(f, "13 mm socket on a 3/8 in ratchet with a 75 mm extension")["clearance_mm"],
            "open_wrench": int(any("open-ended" in t["tool"] for t in f["tools_that_fit"]))}


def _knob(m):
    """A 20 mm knob with a post 28 mm from its axis and a roof 60 mm above it."""
    m.call("new_document", name="knob")
    knob = _cyl(m, 10, 15, (0, 0, 5))
    side = m.call("query_faces", handle=knob, predicate={"type": "cylindrical"})
    side = side[0] if isinstance(side, list) else json.loads(side["text"]) if "text" in side else side
    r = m.call("access_check", target=[knob, _box(m, 300, 300, 5, (-150, -150, 0)), _box(m, 10, 40, 10, (28, -20, 5)),
                                       _box(m, 120, 120, 5, (-60, -60, 80))],
               hand_faces=[{"part": knob, "face": side["tag"]}])
    if "hand" not in r:
        return r
    h = r["hand"][0]
    return {"ok": int(r["ok"]), "around_mm": h["gap_around_mm"], "above_mm": h["room_above_mm"]}


def _slotted_screw(m):
    """A slotted screw has no hexagon: whether a tool reaches it is not known."""
    m.call("new_document", name="slotted")
    s = _op(m, "cut", _op(m, "fuse", _cyl(m, 5, 3, (0, 0, 10)), _cyl(m, 3, 16, (0, 0, -6))), _box(m, 1.2, 12, 4, (-0.6, -6, 11.5)))
    plate = _drilled(m)
    r = m.call("access_check", target=[plate, s], fasteners=[s])
    return r if "ok" not in r else {"said_unknown": int(r["ok"] is None and len(r.get("unknown", [])) == 1)}


def _moved_unit(m):
    """A plate and its M6 screw in an assembly moved to x = 200, and a roof beside it given by its own handle."""
    out = {}
    for name, x in (("over", 170), ("beside", -30)):
        m.call("new_document", name=name)
        a = m.call("make_assembly", name="Unit")["handle"]
        for h in (_drilled(m), _screw(m, (0, 0, 10))):
            m.call("add_part", assembly=a, source={"handle": h})
        m.call("transform", handle=a, translate=[200, 0, 0])
        r = m.call("access_check", target=[a, _box(m, 60, 60, 5, (x, -30, 20))])
        if "fasteners" not in r:
            return r
        out[name] = int(bool(r["ok"]))
        if x > 0:
            out["travel_mm"] = r["fasteners"][0]["insert"]["travel_mm"]
    return out


def _cover_off_axis(m):
    """A 6.6 mm hole in a cover, 1 mm off the axis of an M6 screw that threads into the base under it."""
    m.call("new_document", name="offset")
    cover = _op(m, "cut", _box(m, 60, 60, 5, (-30, -30, 5)), _cyl(m, 3.3, 20, (1, 0, 0)))
    base = _op(m, "cut", _box(m, 60, 60, 20, (-30, -30, -15)), _cyl(m, 2.5, 40, (0, 0, -20)))
    r = m.call("access_check", target=[cover, base, _screw(m, (0, 0, 10))])
    if "fasteners" not in r:
        return r
    i = r["fasteners"][0]["insert"]
    return {"ok": int(bool(r["ok"])), "metal_mm": (i.get("blocked_by") or [{}])[0].get("overlap_mm", 0),
            "threads": len(i.get("threads_into", []))}


def _wrench_corridor(m):
    """An M6 hex bolt under a roof, reached by a corridor 28 wide from -x. A pocket at 90 degrees has room to
    turn a wrench, but metal stands between the two."""
    m.call("new_document", name="corridor")
    plate = _op(m, "cut", _box(m, 400, 400, 10, (-200, -200, -10)), _cyl(m, 3.3, 40, (0, 0, -20)))
    house = _op(m, "cut", _box(m, 400, 400, 40, (-200, -200, 0)), _box(m, 215, 28, 22, (-215, -14, 0)), _cyl(m, 14, 22, (0, 0, 0)),
                _box(m, 140, 125, 22, (-70, 10, 0)))
    r = m.call("access_check", target=[plate, house, _screw(m, (0, 0, 0), "hex_bolt", "M6", 12)])
    if "fasteners" not in r:
        return r
    f = r["fasteners"][0]
    return {"tools_that_fit": len(f["tools_that_fit"]), "swing_deg": _tool(f, "10 mm open-ended wrench")["swing_deg"]}


def _press_pin(m):
    """A 20.035 mm pin in a 20 mm bore (H7/p6), and a 19.98 mm one."""
    m.call("new_document", name="press")
    out = {}
    for name, r in (("press", 10.0175), ("loose", 9.99)):
        hub, pin = _op(m, "cut", _box(m, 60, 60, 20, (-30, -30, 0)), _cyl(m, 10, 40, (0, 0, -5))), _cyl(m, r, 40, (0, 0, -10))
        got = m.call("access_check", target=[hub, pin], remove=[pin])
        if "ok" not in got:
            return got
        out[name] = {True: 1, False: 0, None: -1}[got["ok"]]
    return out


def _ball_in_tilted_bore(m):
    """A 10 mm ball in a 10.1 mm blind bore tilted 30 degrees: only the block's bore shows the way out."""
    m.call("new_document", name="ball")
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    bore = _cyl(m, 5.05, 60, (0, 0, 0))
    m.call("transform", handle=bore, rotate_axis=[0, 1, 0], angle=30)
    m.call("transform", handle=bore, translate=[0, 0, 20])
    block = _op(m, "cut", _box(m, 60, 60, 40, (-30, -30, 0)), bore)
    ball = m.call("add_primitive", kind="sphere", r=5, placement=[5.1 * s, 0, 20 + 5.1 * c])["handle"]
    r = m.call("access_check", target=[block, ball], remove=[ball])
    if "remove" not in r:
        return r
    d = r["remove"][0]["directions"][0]
    return {"ok": int(bool(r["ok"])), "x": d["direction"][0], "z": d["direction"][2]}


def _cross_recess(m):
    """A cross-recess M5 screw under a shelf, with no name to go by, beside an M6 bolt in the open."""
    m.call("new_document", name="cross")
    s = _op(m, "cut", _op(m, "fuse", _cyl(m, 5, 3.7, (0, 0, 0)), _cyl(m, 2.5, 12, (0, 0, -12))),
            _box(m, 5, 1, 3, (-2.5, -0.5, 2)), _box(m, 1, 5, 3, (-0.5, -2.5, 2)))
    plate = _op(m, "cut", _box(m, 100, 40, 10, (-20, -20, -10)), _cyl(m, 2.75, 20, (0, 0, -15)), _cyl(m, 3.3, 20, (50, 0, -15)))
    r = m.call("access_check", target=[plate, s, _box(m, 30, 40, 3, (-15, -20, 7)), _screw(m, (50, 0, 0), "hex_bolt", "M6", 16)])
    if "fasteners" not in r:
        return r
    return {"said_unknown": int(r["ok"] is None and len(r.get("unknown", [])) == 1), "read": len(r["fasteners"])}


def _case(id, problem, run, want, reference, needs=(), **more):
    return {"id": id, "family": "dfx", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference, **more}


def _wrong(id, kind, problem, tool, args, words, reference, **more):
    """A question the hand calculation cannot answer: it refuses or disowns, in words that match ``words``."""
    return _case(id, problem, lambda m: m.call(tool, **args), {"not_trusted": words}, reference, kind=kind, fast=True, **more)


def _stands(id, problem, tool, args, want, reference):
    """Its neighbour inside the limit: the numbers in ``want``, and the tool stands behind them."""
    def run(m):
        r = m.call(tool, **args)
        return r if "__error__" in r else {**r, "stands": int(r.get("valid_range_ok") is True and r["pass"] is True)}
    return _case(id, problem, run, {"stands": [1, 0], **want}, reference, fast=True)


CASES = [
    _case("sheet-hole-in-flat", "One 6 mm hole through an 80 x 50 x 2 sheet, drilled from three start heights: is it in the blank?",
          _flat_hole, {"largest_mm2": [3971.7257, 0.01], "smallest_mm2": [3971.7257, 0.01]}, "4000 - 9 pi"),
    _case("sheet-hole-by-bend", "A 6 mm hole whose edge is 1 mm from the bend tangent of a 2 mm bracket",
          _hole_by_bend, {"pass": [0, 0], "gap_mm": [1.0, 0.01]}, "By construction: 50 - 46 - 3; the limit is 2t + R = 6 mm"),
    _case("sheet-clean-bracket", "The same bracket with the hole well clear of everything",
          lambda m: _sheet_ok(m, (40, 20, 3)), {"pass": [1, 0]}, "By construction: every rule met"),
    _case("sheet-hole-at-edge", "The same bracket with a 6 mm hole 0.5 mm from a free edge",
          lambda m: _sheet_ok(m, (3.5, 20, 3)), {"pass": [0, 0]}, "Under one thickness of web tears out when punched"),
    _case("cnc-clean-pocket", "An aluminium block with one round pocket", lambda m: _cnc(m, _pocketed(m)),
          {"pass": [1, 0]}, "By construction: 24 mm pocket 20 deep, one setup"),
    _case("cnc-narrow-slot", "The same block with a 1 mm wide slot 25 mm deep", _narrow_slot, {"pass": [0, 0]},
          "Depth over width 25; stock cutters reach about 3 to 5"),
    _case("cnc-thin-rib", "The same block with a 0.5 mm rib standing 10 mm between two pockets", _thin_rib, {"pass": [0, 0]},
          "Twenty times as tall as thick; it chatters off"),
    _case("cnc-turned-in-cad", "The clean block modelled 30 degrees round z: same time, same setups", _tilted,
          {"time_ratio": [1.0, 0.02], "setups": [1, 0]}, "The part is the same part"),
    _case("wall-between-bores", "The web between two 20 mm bores 20.5 mm apart", _web,
          {"pass": [0, 0], "thinnest_mm": [0.5, "10%"]}, "20.5 - 20"),
    _case("fdm-tee", "A T printed upright needs support; printed on its bar it does not", _tee_prints,
          {"upright": [0, 0], "bar_down": [1, 0], "as_advised": [1, 0]}, "Facet normals: 700 mm2 facing down, against none"),
    _case("fdm-cube-sliced", "Filament and time for a 40 mm cube at 20 % infill", _cube_sliced,
          {"filament_cm3": [21.05, "5%"], "print_time_s": [5439, "10%"]}, "PrusaSlicer 2.7.2 run by hand", ["slicing"]),
    _case("fdm-thin-box-estimate", "Filament and time for a 1.2 mm walled box without a slicer", _thin_box_estimate,
          {"filament_g": [11.58, "35%"], "minutes": [63.4, "35%"]}, "PrusaSlicer 2.7.2: 11.58 g, 3803 s"),
    _case("cost-titanium-billet", "Material cost of a titanium tub cut from a 458 cm3 billet", _ti_billet,
          {"material_usd": [60.91, "2%"]}, "458.304 cm3 x 4.43 g/cm3 x $30/kg"),
    _case("cost-setup-once", "Machining cost per part at quantity 1 and 1000: the setup is paid once per batch", _setup_once,
          {"one": [1.0, 0.02], "thousand": [1.0, 0.02]}, "$1 per minute of cutting plus setup over quantity"),
    _case("fit-50-h7-p6", "Limits of a 50 H7/p6 press fit", _fit,
          {"hole_upper_um": [25, 0.6], "shaft_upper_um": [42, 0.6], "shaft_lower_um": [26, 0.6]}, "ISO 286-2 tables"),
    _case("stackup-gap", "Cpk of a three-part gap against 0.4 to 0.8 mm", _gap, {"cpk": [1.2247, "3%"]},
          "Mean 0.650, sigma = sqrt(0.05^2 + 0.05^2 + 0.1^2)/3 = 0.0408"),
    _case("mould-cooling", "Cooling time of a 2 mm ABS wall to its mean ejection temperature",
          lambda m: {"cooling_s": m.call("molding_screen", wall_thickness_mm=2.0, material="ABS",
                                         flow_length_mm=150)["cooling_time_s"]},
          {"cooling_s": [6.43, "2%"]}, "1-D finite-difference Fourier solve"),
    _case("mould-hdpe-cavity", "How much to oversize the cavity for a uniform 2.5 mm HDPE part", _hdpe,
          {"pass": [1, 0], "cavity": [1.028, 0.012]}, "Handbook mould shrinkage of HDPE, 1.5 to 4 %"),
    _case("seal-rotary", "Rate an O-ring gland for a rotary shaft seal",
          lambda m: m.call("seal_check", cross_section_dia_mm=3.53, groove_depth_mm=2.75, groove_width_mm=4.75,
                           application="rotary"), "refuse", "Static squeeze limits burn up a rotary ring"),
    _case("access-screw-by-wall", "Which tools reach an M6 cap screw whose axis is 9 mm from a wall?", _wall_by_screw,
          {"ok": [1, 0], "key_gap_mm": [9 - 5 / math.sqrt(3), 0.03], "largest_dia_mm": [18, 0.05], "ratchet_over_mm": [1, 0.05],
           "key_swing_deg": [360 - 2 * math.degrees(math.atan2(30, 9) + math.asin(5 / math.sqrt(3) / math.hypot(9, 30))), 0.5]},
          "By construction; the arm meets the wall's ends at (9, 30)"),
    _case("access-screw-in-channel", "Can a hex key turn an M6 screw at the bottom of a deep 30 mm channel?", _channel_screw,
          {"tools_that_fit": [1, 0],
           "key_swing_deg": [2 * math.degrees(math.asin(15 / 33) - math.asin(5 / math.sqrt(3) / 33)), 0.3],
           "ratchet_swing_deg": [2 * math.degrees(math.asin(15 / 90) - math.asin(6 / 90)), 0.3]},
          "A 33 mm arm between walls 15 mm off turns 44 deg of the 60 a hexagon needs; a 90 mm ratchet 11.5 of 10"),
    _case("access-thin-shim", "Can a 20 mm screw come out past a 0.05 mm shim 12 mm above its head?", _shim_over_screw,
          {"ok": [0, 0], "travel_mm": [12, 0.02], "short_by_mm": [8, 0.02]}, "By construction: a 10 mm head, an 8 mm hole"),
    _case("access-t-slot", "Which way does a tongue come out of its T slot?", _slotted_tongue,
          {"ways_out": [2, 0], "along_x": [1, 1e-6], "up": [0, 0], "caught_mm": [4.8, 0.06]}, "Half of 20 less half of 10.4"),
    _case("access-step-bolt", "An M8 bolt in a 26 mm well, read back from STEP: what turns it?", _step_bolt_in_well,
          {"wrench_mm": [13, 0], "ok": [1, 0], "socket_gap_mm": [13 - (1.3 * 13 + 2) / 2, 0.03], "open_wrench": [0, 0]},
          "ISO 4014 width across flats; the well's radius less the socket's"),
    _case("access-hand-at-knob", "Is there room for a hand round a knob?", _knob,
          {"ok": [0, 0], "around_mm": [18, 0.03], "above_mm": [60, 0.03]}, "28 - 10, and 80 - 20"),
    _case("access-slotted-screw", "Does a tool reach a slotted screw?", _slotted_screw, {"said_unknown": [1, 0]},
          "Its drive cannot be read, so 'yes' and 'no' would both be guesses"),
    _case("access-moved-assembly", "A roof over an assembly that was moved, each given by its handle: is it over the screw?", _moved_unit,
          {"over": [0, 0], "travel_mm": [4, 0.02], "beside": [1, 0]}, "By construction: the roof is 4 mm above the head, or 200 mm off"),
    _case("access-cover-off-axis", "Does an M6 screw go through a 6.6 mm cover hole that is 1 mm off?", _cover_off_axis,
          {"ok": [0, 0], "metal_mm": [0.7, 0.02], "threads": [1, 0]}, "3 + 1 - 3.3 mm of metal on one side; only the base is a thread"),
    _case("access-wrench-corridor", "A wrench goes in by one corridor; the room to turn it is elsewhere", _wrench_corridor,
          {"tools_that_fit": [0, 0], "swing_deg": [2 * math.degrees(math.asin(14 / 123.5) - math.asin(5.75 / 123.5)), 0.1]},
          "A 123.5 mm lever 11.5 wide between walls 14 mm off"),
    _case("access-press-fit", "Does a 20.035 mm pin slide out of a 20 mm bore?", _press_pin, {"press": [-1, 0], "loose": [1, 0]},
          "H7/p6 is an interference fit: neither free nor stuck fast"),
    _case("access-ball-tilted-bore", "Which way does a ball come out of a bore tilted 30 degrees?", _ball_in_tilted_bore,
          {"ok": [1, 0], "x": [0.5, 1e-3], "z": [math.sqrt(3) / 2, 1e-3]}, "Along the bore"),
    _case("access-cross-recess", "Do tools reach every screw, when one has a cross recess?", _cross_recess,
          {"said_unknown": [1, 0], "read": [1, 0]}, "The bolt is free; the other's drive cannot be read"),
    _case("misspelt-argument", "dfm_check with min_wall misspelt",
          lambda m: (m.call("new_document", name="cube"), {"named": int("has no argument 'minimum_wall_mm'" in str(
              m.call("dfm_check", handle=_box(m, 20, 20, 20), process="cnc", minimum_wall_mm=5).get("__error__")))})[1],
          {"named": [1, 0]}, "An argument that is ignored is an answer to another question"),
]

# Machine elements and durability: hand calculations asked outside what they model, worst first, then the
# ordinary questions beside each limit, which must keep their answers.
M6205 = {"designation": "6205", "speed_rpm": 1500}
GEAR = {"module_mm": 3, "teeth": 20, "face_width_mm": 30}
SPRING = {"wire_dia_mm": 2, "coil_mean_dia_mm": 16, "active_coils": 10, "allowable_shear_mpa": 700}
BELT = {"small_pulley_dia_mm": 100, "large_pulley_dia_mm": 200, "center_distance_mm": 400}
FIT = {"shaft_dia_mm": 50, "hub_outer_dia_mm": 100, "engagement_length_mm": 40}
WELD = [[[0, 0], [0, 100]], [[60, 0], [60, 100]]]

CASES += [
    _wrong("spring-G-in-pascals", "wrong-unit", "Deflection of a steel spring whose shear modulus is given as 79.3e9",
           "spring_check", {**SPRING, "force_n": 50, "shear_modulus_mpa": 79.3e9}, r"shear_modulus_mpa.*(unit|MPa)",
           "8e10 MPa is 150000 times diamond; the 12.9 mm deflection comes out as 13 nm and the stress still passes"),
    _wrong("spring-G-in-gigapascals", "wrong-unit", "The same spring with 79.3, its modulus in GPa", "spring_check",
           {**SPRING, "force_n": 50, "shear_modulus_mpa": 79.3}, r"shear_modulus_mpa.*GPa",
           "The deflection comes out as 12.9 m; metals run from 17000 to 160000 MPa"),
    _wrong("gear-allowable-in-pascals", "wrong-unit", "A gear against an allowable of 200e6 (Pa into MPa)", "gear_rating",
           {**GEAR, "tangential_force_n": 20000, "allowable_bending_mpa": 200e6}, r"allowable_bending_mpa.*unit",
           "The tooth is at 653 MPa against 200: it breaks, and the tool gave a safety factor of 306000"),
    _wrong("fracture-crack-in-metres", "wrong-unit", "A 12 mm crack in 6061-T6 at 150 MPa, given as 0.012", "fracture_check",
           {"stress_mpa": 150, "crack_len_mm": 0.012, "material": "AL6061-T6"}, r"crack_len_mm.*(grain|unit|mm)",
           "K is 32.6 against a toughness of 29: it breaks. A 12 um crack is smaller than a grain, where K means nothing"),
    _wrong("fracture-toughness-in-pa", "wrong-unit", "The same crack with the toughness as 29e6 Pa.sqrt(m)", "fracture_check",
           {"stress_mpa": 150, "crack_len_mm": 12, "material": "AL6061-T6", "fracture_toughness_mpa_sqrt_m": 29e6},
           r"fracture_toughness.*unit", "No material passes about 500 MPa.sqrt(m)"),
    _wrong("bearing-C-in-kN", "wrong-unit", "Life of a bearing with C = 14 (kN into N) under 3000 N", "bearing_life",
           {"dynamic_load_c_n": 14, "equivalent_load_p_n": 3000, "speed_rpm": 1500}, r"load.*(kN|0\.5 C)",
           "C/P = 0.0047: the rating life formula stops at P = 0.5 C (ISO 281)"),
    _wrong("bearing-load-in-kN", "wrong-unit", "Life of a 6205 under 3 (kN into N)", "bearing_life",
           {**M6205, "equivalent_load_p_n": 3}, r"(kN|skid)",
           "C/P = 4667: 130 million years, on a load of 1/50 of the 0.01 C that keeps the balls rolling"),
    _wrong("gear-power-in-kW", "wrong-unit", "A module 3 pinion for 15 kW at 1500 rpm, given as power_w = 15", "gear_rating",
           {**GEAR, "power_w": 15, "pinion_speed_rpm": 1500}, r"W, not kW",
           "Ft = 3.2 N, not 3183: the tooth is at 1/4500 of what it carries, where a real drive is above 1/100"),
    _wrong("gear-iso-form-factor", "implausible-magnitude", "A gear with ISO 6336's form factor, 2.8, as Lewis Y", "gear_rating",
           {**GEAR, "tangential_force_n": 3000, "lewis_form_factor": 2.8}, r"not Lewis's Y",
           "ISO's Y_F multiplies the stress and Lewis's Y divides it: 8 times too low. Lewis's is 0.2 to 0.5"),
    _wrong("gear-force-against-power", "implausible-magnitude", "A gear with a force that its power and speed deny", "gear_rating",
           {**GEAR, "tangential_force_n": 30, "power_w": 15000, "pinion_speed_rpm": 1500}, r"tangential_force_n.*power",
           "15 kW at 4.71 m/s is 3183 N, not 30"),
    _wrong("belt-groove-in-radians", "wrong-unit", "A V-belt whose 38 degree groove is given as 0.663", "belt_drive",
           {**BELT, "power_w": 5000, "small_pulley_rpm": 1450, "vbelt_groove_deg": 0.663}, r"vbelt_groove_deg.*(degree|radian)",
           "Friction comes out 56 times too high and the slack side needs no tension at all"),
    _wrong("belt-pulleys-overlap", "implausible-magnitude", "Pulleys of 100 and 300 mm at 150 mm centres", "belt_drive",
           {"power_w": 5000, "small_pulley_dia_mm": 100, "large_pulley_dia_mm": 300, "center_distance_mm": 150,
            "small_pulley_rpm": 1450}, r"overlap|touch", "The radii add up to 200 mm"),
    _wrong("belt-power-in-kW", "wrong-unit", "A belt good for 1500 N asked to carry 5 (kW into W)", "belt_drive",
           {**BELT, "power_w": 5, "small_pulley_rpm": 1450, "tight_side_limit_n": 1500}, r"kW",
           "0.66 N of pull on a belt that carries 6 kW"),
    _wrong("belt-power-in-kW-no-limit", "wrong-unit", "The same with no belt limit", "belt_drive",
           {**BELT, "power_w": 5, "small_pulley_rpm": 1450}, r"kW", "The same 0.66 N",
           known_gap="5 W on a 100 mm pulley is a real drive (a turntable), and without tight_side_limit_n the caller "
                     "gives no second figure for the power to contradict"),
    _wrong("chain-power-in-kW", "wrong-unit", "A No. 60 chain asked to carry 7.5 (kW into W), just past its 7.3 kW", "chain_drive",
           {"teeth_small": 17, "speed_rpm": 500, "chain_number": "60", "power_w": 7.5}, r"kW",
           "It is overloaded, and passed with a safety factor of 976"),
    _wrong("fatigue-of-two-materials", "implausible-magnitude", "Fatigue with an aluminium's 310 MPa and no material named",
           "fatigue_check", {"stress_range_mpa": 480, "uts_mpa": 310}, r"endurance.*Steel-1045",
           "The endurance is then the default steel's 275 MPa, 0.89 of the strength given: infinite life at 240 MPa"),
    _wrong("creep-limit-in-kelvin", "wrong-unit", "6061-T6 at 300 C against a limit of 443 (K into C)", "creep_flag",
           {"stress_mpa": 50, "temp_c": 300, "material": "AL6061-T6", "max_service_temp_c": 443}, r"kelvin",
           "443 - 273 = 170 C, the card's own figure"),
    _wrong("wear-depth-not-checked", "implausible-magnitude", "Is wear under 0.05 mm? No contact area given", "wear_estimate",
           {"load_n": 200, "sliding_dist_m": 5000, "wear_coef": 1e-4, "hardness_mpa": 2200, "max_depth_mm": 0.05},
           r"checked against nothing", "A limit compared with nothing is not a pass"),
    _wrong("press-fit-E-in-gigapascals", "wrong-unit", "Grip of a steel press fit with E = 200", "press_fit_stress",
           {**FIT, "interference_mm": 0.05, "youngs_modulus_mpa": 200}, r"youngs_modulus_mpa.*unit",
           "1767 N.m comes out as 1.8, and the hub as unstressed"),
    _wrong("press-fit-in-metres", "wrong-unit", "The same fit with its interference as 5e-5", "press_fit_stress",
           {**FIT, "interference_mm": 5e-5}, r"interference_mm.*(rough|unit)", "0.05 um is a tenth of the finest ground surface"),
    _wrong("press-fit-in-micrometres", "wrong-unit", "The same fit in quartz with its interference as 50", "press_fit_stress",
           {**FIT, "interference_mm": 50, "material": "Fused-Silica", "youngs_modulus_mpa": 73000}, r"interference_mm.*strain",
           "The hub would stretch by its own diameter"),
    _wrong("weld-in-metres", "wrong-unit", "Two 100 mm welds given in metres, with a 6 mm leg", "weld_group",
           {"segments": [[[0, 0], [0, 0.1]], [[0.06, 0], [0.06, 0.1]]], "force_n": [0, -20], "load_point_mm": [0.03, 0.05],
            "leg_mm": 6}, r"length.*leg", "A weld shorter than four legs is all start and crater (AWS D1.1)"),
    _wrong("weld-allowable-in-pascals", "wrong-unit", "A weld against 96e6 (Pa into MPa)", "weld_group",
           {"segments": WELD, "force_n": [0, -200000], "load_point_mm": [30, 50], "leg_mm": 6, "allowable_shear_mpa": 96e6},
           r"allowable_shear_mpa.*unit", "The throat is at 236 MPa against 96"),
    _wrong("weld-force-in-kN", "wrong-unit", "A weld under 20 (kN into N)", "weld_group",
           {"segments": WELD, "force_n": [0, -20], "load_point_mm": [30, 50], "leg_mm": 6}, r"kN", "0.02 MPa in the throat",
           known_gap="a weld is sized by the plate and the heat it needs, so a 20 N sign on two 100 mm beads is real work; "
                     "the tool warns past a factor of 500 and stands by the pass"),
    _wrong("bolt-threads-per-inch", "wrong-unit", "An 8 mm bolt with pitch_mm = 20, its threads per inch", "bolted_joint_check",
           {"bolt_dia_mm": 8, "pitch_mm": 20, "preload_n": 40000}, r"pitch_mm.*threads per inch",
           "The thread would be deeper than the bolt: its area comes out as 91 mm2 where an M8 has 36.6"),
    _wrong("bolt-nut-factor", "implausible-magnitude", "An M10 at 4.5 N.m with a nut factor of 0.02", "bolted_joint_check",
           {"bolt_size": "M10", "property_class": "8.8", "torque_nm": 4.5, "k_factor": 0.02}, r"k_factor.*nut factor",
           "2.25 kN of preload comes out as 22.5: a lubricated thread is 0.15, dry 0.2"),
    _wrong("seal-in-metres", "wrong-unit", "An O-ring gland in metres", "seal_check",
           {"cross_section_dia_mm": 0.00353, "groove_depth_mm": 0.00275, "groove_width_mm": 0.00475}, r"cross_section_dia_mm.*unit",
           "The smallest rings made have a 0.5 mm section"),
    _wrong("pack-part-in-metres", "wrong-unit", "Does a 400 mm part fit a 300 mm carton? Its size is in metres", "pack_check",
           {"part_bbox_mm": [0.4, 0.2, 0.15], "carton_mm": [300, 200, 150], "mass_g": 1500}, r"denser|density",
           "1500 g in 0.012 mm3 is five million times osmium"),
    _wrong("cost-density-in-g-cm3", "wrong-unit", "Cost of a titanium part with its density as 4.43", "cost_estimate",
           {"volume_mm3": 48992, "stock_volume_mm3": 458304, "material": "Ti-6Al-4V", "density_kg_m3": 4.43}, r"density_kg_m3.*unit",
           "$61 of billet comes out as six cents"),
    _wrong("slice-density-in-kg-m3", "wrong-unit", "Filament of a print whose density is given as 1240", "slice_estimate",
           {"volume_mm3": 9626.11, "bbox_mm": [60, 40, 30], "area_mm2": 16168, "density_g_cc": 1240}, r"density_g_cc.*unit",
           "11.6 g comes out as 11.6 kg"),

    # The same slips through other arguments, and the sibling tools
    _wrong("bolt-torque-not-a-number", "implausible-magnitude", "A bolt whose torque was worked out from a missing value",
           "bolted_joint_check", {"bolt_size": "M10", "property_class": "8.8", "torque_nm": float("nan")}, r"torque_nm must be",
           "Every comparison with NaN is false, so no limit was passed and the joint was fine"),
    _wrong("weld-load-not-a-number", "implausible-magnitude", "A weld under a load of NaN", "weld_group",
           {"segments": WELD, "force_n": [0, float("nan")], "load_point_mm": [30, 50], "leg_mm": 6}, r"finite",
           "The worst point was the first one of zero: a pass at 0 MPa"),
    _wrong("belt-in-metres", "wrong-unit", "The belt drive with its pulleys and centres in metres", "belt_drive",
           {"power_w": 5000, "small_pulley_dia_mm": 0.1, "large_pulley_dia_mm": 0.2, "center_distance_mm": 0.4, "small_pulley_rpm": 1450},
           r"pull is more than any belt.*mm", "1.1 MN of pull round a pulley of 0.1 mm"),
    _wrong("belt-power-in-mW", "wrong-unit", "The same drive for 5e6 (mW into W)", "belt_drive",
           {**BELT, "power_w": 5e6, "small_pulley_rpm": 1450}, r"pull is more than any belt.*power_w", "1.1 MN round a 100 mm pulley"),
    _wrong("belt-mass-in-tonnes", "wrong-unit", "The 62.8 m/s belt with its 0.1 kg/m as 1e-4", "belt_drive",
           {"power_w": 5000, "small_pulley_dia_mm": 80, "large_pulley_dia_mm": 160, "center_distance_mm": 300, "small_pulley_rpm": 15000,
            "belt_mass_kg_m": 1e-4}, r"belt_mass_kg_m.*unit",
           "0.4 N of centrifugal tension for 395: 138 N on 1e-4 kg/m is 1.4e6 m2/s2, a bare aramid fibre near its break"),
    _wrong("creep-stress-in-pascals", "wrong-unit", "Creep at 50e6 (Pa into MPa) against a given limit", "creep_flag",
           {"stress_mpa": 50e6, "temp_c": 100, "max_service_temp_c": 400}, r"stress_mpa.*unit", "50 TPa"),
    _wrong("creep-limit-absurd", "implausible-magnitude", "Creep at 300 C against a limit of 40000 C", "creep_flag",
           {"stress_mpa": 50, "temp_c": 300, "max_service_temp_c": 40000}, r"melting point", "No solid is left at 4000 C"),
    _wrong("wear-coefficient-in-m2-per-N", "wrong-unit", "Wear with a specific rate of 4.5e-14 m2/N as the coefficient", "wear_estimate",
           {"load_n": 200, "sliding_dist_m": 5000, "wear_coef": 4.5e-14, "hardness_mpa": 2200}, r"wear_coef.*m2/N",
           "K = 4.5e-14 x 2.2e9 = 1e-4: the volume comes out 2e9 times too small"),
    _wrong("bolt-pitch-in-metres", "wrong-unit", "An M10 with its 1.5 mm pitch as 0.0015", "bolted_joint_check",
           {"bolt_dia_mm": 10, "pitch_mm": 0.0015, "preload_n": 30000}, r"pitch_mm.*finer than any thread",
           "The stress area is the whole shank, 78.5 mm2 for 58"),
    _wrong("bolt-torque-against-preload", "implausible-magnitude", "An M10 at 25 kN whose torque is given as 500 N.m", "bolted_joint_check",
           {"bolt_size": "M10", "property_class": "8.8", "preload_n": 25000, "torque_nm": 500}, r"torque_nm.*this preload_n",
           "25 kN takes 50 N.m; 500 snaps the bolt, and the tool never read it"),
    _wrong("press-fit-length-in-metres", "wrong-unit", "The press fit with its 40 mm length as 0.04", "press_fit_stress",
           {**FIT, "interference_mm": 0.05, "engagement_length_mm": 0.04}, r"engagement_length_mm.*mm", "1.8 N.m for 1767"),
    _wrong("gear-allowable-in-gigapascals", "wrong-unit", "A gear against an allowable of 0.2 (GPa)", "gear_rating",
           {**GEAR, "tangential_force_n": 5000, "allowable_bending_mpa": 0.2}, r"the tooth carries.*unit",
           "A sound tooth reported as 816 times overloaded"),
    _wrong("chain-impact-constant", "implausible-magnitude", "A chain whose k_r is given as 29000", "chain_drive",
           {"teeth_small": 17, "speed_rpm": 1700, "chain_number": "60", "power_w": 15000, "k_r": 29000}, r"k_r.*constant",
           "Roller impact, the limit that governs here, drops out"),
    _wrong("bearing-speed-with-no-size", "implausible-magnitude", "A bearing at 1e7 rpm, known only by its C", "bearing_life",
           {"dynamic_load_c_n": 14000, "equivalent_load_p_n": 1500, "speed_rpm": 1e7}, r"speed_rpm.*past any", "The fastest reach 5e5"),
    _wrong("spring-length-in-micrometres", "wrong-unit", "A spring 40 mm long given as 40000", "spring_check",
           {**SPRING, "force_n": 50, "free_length_mm": 40000}, r"height per coil", "4 m per turn on a 16 mm coil: a straight wire"),
    _wrong("seal-groove-in-micrometres", "wrong-unit", "An O-ring groove 4.75 mm wide given as 4750", "seal_check",
           {"cross_section_dia_mm": 3.53, "groove_depth_mm": 2.75, "groove_width_mm": 4750}, r"groove_width_mm.*unit",
           "A gland fill of 0.07 % passed as room to spare"),
    _wrong("pack-carton-in-micrometres", "wrong-unit", "A 300 mm carton as 300000", "pack_check",
           {"part_bbox_mm": [200, 150, 100], "carton_mm": [300000, 200000, 150000], "mass_g": 1500}, r"container",
           "1.8 million tonnes of billable weight, and it fits"),
    _wrong("stackup-tolerance-in-micrometres", "wrong-unit", "A stack of 20 and 30 mm with +/-50 (um)", "tolerance_stackup",
           {"chain": [{"name": "a", "nominal": 20, "tol": 50}, {"name": "b", "nominal": 30, "tol": 50}]}, r"mm and not um",
           "The 20 mm part would be down to -30 mm long"),
    _wrong("tolerance-price-in-micrometres", "wrong-unit", "The price of holding 20 mm to +/-50 (um)", "tolerance_cost_check",
           {"chain": [{"name": "a", "nominal": 20, "tol": 50}]}, r"mm and not um", "Passed as the cheapest tolerance there is"),
    _wrong("fit-size-in-metres", "wrong-unit", "H7/g6 on 20 mm given as 0.02", "fit_class", {"basic_size": 0.02, "fit": "H7/g6"},
           r"basic_size is in mm", "The 10 um tolerance is half the hole"),
    _wrong("slice-volume-in-cm3", "wrong-unit", "Filament of a print of 9.626 (cm3 into mm3)", "slice_estimate",
           {"volume_mm3": 9.626, "bbox_mm": [60, 40, 30], "area_mm2": 16168, "infill_fraction": 0.2}, r"volume_mm3.*cm3",
           "12 mg of filament: its walls would be 1.2 um thick"),
    _wrong("slice-box-in-metres", "wrong-unit", "Layers of a print whose box is in metres", "slice_estimate",
           {"volume_mm3": 9626, "bbox_mm": [0.06, 0.04, 0.03], "area_mm2": 16168}, r"bounding box", "One layer for 150"),
    _wrong("slice-speed-in-mm-per-min", "wrong-unit", "Print time at 3000 (mm/min into mm/s)", "slice_estimate",
           {"volume_mm3": 9626, "bbox_mm": [60, 40, 30], "area_mm2": 16168, "print_speed_mm_s": 3000}, r"print_speed_mm_s.*mm/min",
           "Three quarters of an hour comes out as 45 s"),
    _wrong("cost-scrap-in-percent", "wrong-unit", "Cost with a scrap_fraction of 10 (percent)", "cost_estimate",
           {"volume_mm3": 48992, "material": "AL6061-T6", "scrap_fraction": 10}, r"scrap_fraction.*0\.1", "Eleven times the material"),
    {**_wrong("cnc-removal-rate-in-mm3", "wrong-unit", "Milling time of a steel block at 12000 (mm3/min into cm3/min)", "", {},
              r"mrr_cm3_min.*unit", "A shop mill takes 12 cm3/min off steel, the largest spindles a few hundred"),
     "run": lambda m: (m.call("new_document"), m.call("cnc_time_estimate", model=_box(m, 60, 40, 30), material="Steel-1045", mrr_cm3_min=12000))[1], "fast": False},
    _wrong("spring-force-in-kN", "wrong-unit", "The steel spring under 0.05 (kN into N)", "spring_check", {**SPRING, "force_n": 0.05}, r"kN",
           "0.013 mm of deflection for 12.9", known_gap="a small load is a fair way to ask a spring for its rate; it warns past a "
           "safety factor of 500 and stands by the pass"),
    _wrong("fatigue-stress-in-GPa", "wrong-unit", "1045 steel cycled over 0.4 (GPa into MPa)", "fatigue_check", {"stress_range_mpa": 0.4},
           r"GPa", "At 400 MPa, 1045's safety factor is 1.4", known_gap="much of a real part is stressed this little; it warns past a "
           "safety factor of 500 and stands by the pass"),
    _wrong("pack-mass-in-kg", "wrong-unit", "A 30 kg steel box given as mass_g = 30", "pack_check",
           {"part_bbox_mm": [250, 180, 140], "carton_mm": [300, 200, 150], "mass_g": 30}, r"not kg", "Billed at 1.8 kg for 30",
           known_gap="an empty lampshade is as light; it warns under 5 kg/m3 of its bounding box and stands by the pass"),
    _wrong("bearing-overloaded-static", "out-of-regime", "Life of a 6205 under 12 kN at 1500 rpm", "bearing_life",
           {**M6205, "equivalent_load_p_n": 12000}, r"static.*(C0|ISO 76)|C0",
           "s0 = 7800/12000 = 0.65: the balls dent the races, and ISO 281 stops at the smaller of C0 and 0.5 C"),
    _wrong("bearing-over-half-C", "out-of-regime", "Life of a bearing at P = 0.8 C, no catalogue number", "bearing_life",
           {"dynamic_load_c_n": 14000, "equivalent_load_p_n": 11200, "speed_rpm": 100}, r"0\.5 C",
           "ISO 281 5.4: past 0.5 C plastic flow at the contacts, not fatigue, sets the life"),
    _wrong("bearing-overspeed", "out-of-regime", "Life of a 6205 at 40000 rpm", "bearing_life",
           {"designation": "6205", "speed_rpm": 40000, "equivalent_load_p_n": 1000}, r"speed.*(limit|catalog)",
           "n dm = 1.54e6 mm.rpm; catalogues stop a 6205 at 18000 rpm, 0.7e6. It seizes, it does not fatigue"),
    _wrong("gear-high-speed-no-kv", "out-of-regime", "20 kW through a module 3, 20 tooth pinion at 6000 rpm", "gear_rating",
           {**GEAR, "power_w": 20000, "pinion_speed_rpm": 6000}, r"needs a dynamic factor",
           "18.8 m/s: Barth's factor for hobbed teeth is (3.56 + sqrt(V))/3.56 = 2.2, so the static stress is under half"),
    _wrong("gear-undercut-teeth", "out-of-regime", "A module 2 pinion of 8 teeth", "gear_rating",
           {"module_mm": 2, "teeth": 8, "face_width_mm": 20, "tangential_force_n": 500}, r"teeth are undercut",
           "A 20 degree rack undercuts below 2/sin^2(20) = 17 teeth; form-factor tables stop at 12"),
    _wrong("gear-no-tooth-form", "out-of-regime", "The same with 5 teeth", "gear_rating",
           {"module_mm": 2, "teeth": 5, "face_width_mm": 20, "tangential_force_n": 500}, r"undercut|form factor",
           "0.484 - 2.87/5 is negative: a negative stress"),
    _wrong("belt-high-speed-centrifugal", "out-of-regime", "5 kW on an 80 mm pulley at 15000 rpm", "belt_drive",
           {"power_w": 5000, "small_pulley_dia_mm": 80, "large_pulley_dia_mm": 160, "center_distance_mm": 300,
            "small_pulley_rpm": 15000}, r"centrifugal", "62.8 m/s: a 0.2 kg/m belt pulls 790 N on itself, ten times the 80 N of work"),
    _wrong("spring-index-out-of-range", "out-of-regime", "A spring of 8 mm wire coiled to a 12 mm mean diameter", "spring_check",
           {"wire_dia_mm": 8, "coil_mean_dia_mm": 12, "active_coils": 6, "force_n": 500}, r"index",
           "C = 1.5: the bore is 4 mm. EN 13906-1 covers 4 to 20, and nothing under 3 is wound"),
    _wrong("spring-past-solid", "out-of-regime", "A spring 40 mm long pushed 30 mm, with 20 mm of wire in it", "spring_check",
           {**SPRING, "deflection_mm": 30, "free_length_mm": 40, "allowable_shear_mpa": 900}, r"solid",
           "It goes solid at 40 - 10 x 2 = 20 mm; the force past that is not k x"),
    _wrong("chain-past-galling-speed", "out-of-regime", "A No. 80 chain on 17 teeth at 6000 rpm", "chain_drive",
           {"teeth_small": 17, "speed_rpm": 6000, "chain_number": "80"}, r"gall",
           "Pins gall above 2720 rpm (ACA limit, Shigley eq. 17-40), which neither power formula knows"),
    _wrong("fatigue-yields-on-first-cycle", "out-of-regime", "Infinite life of 1045 steel at 200 +/- 150 MPa", "fatigue_check",
           {"stress_range_mpa": 300, "mean_stress_mpa": 200, "material": "Steel-1045"}, r"yield",
           "The peak is 350 MPa and it yields at 310: Goodman alone (0.90) says it lasts for ever"),
    _wrong("fatigue-low-cycle", "out-of-regime", "100 cycles of +/- 280 MPa on 6061-T6", "fatigue_check",
           {"stress_range_mpa": 570, "cycles": 100, "material": "AL6061-T6"}, r"yield|1000 cycles|1e3",
           "Past 0.9 UTS the part flows each cycle: strain life, not a line drawn from 1000 cycles up"),
    _wrong("fracture-past-yield", "out-of-regime", "A 0.5 mm crack in A36 at 300 MPa", "fracture_check",
           {"stress_mpa": 300, "crack_len_mm": 0.5, "material": "Steel-A36"}, r"yield",
           "K is 13 of 50, but the plate yields at 250 MPa: it has already failed, by collapse"),
    _wrong("creep-polymer-under-load", "out-of-regime", "25 MPa held on polypropylene at 60 C", "creep_flag",
           {"stress_mpa": 25, "temp_c": 60, "material": "PP"}, r"polymers creep",
           "Three quarters of its yield: polymers creep to rupture well below their service temperature"),
    _wrong("creep-past-yield", "out-of-regime", "A36 at 100 C under 400 MPa", "creep_flag",
           {"stress_mpa": 400, "temp_c": 100, "material": "Steel-A36"}, r"yield", "It yields at 250"),
    _wrong("wear-past-hardness", "out-of-regime", "Wear of nylon on steel, 5000 N on 20 mm2", "wear_estimate",
           {"load_n": 5000, "sliding_dist_m": 1000, "material_pair": ["Steel-1045", "Nylon-6/6"], "apparent_area_mm2": 20},
           r"pressure", "250 MPa on a hardness of 246: Archard's law stops at a third of it (Burwell and Strang)"),
    _wrong("bearing-ball-rated-as-roller", "out-of-regime", "A 6205 rated as a roller bearing", "bearing_life",
           {**M6205, "equivalent_load_p_n": 1000, "kind": "roller"}, r"ball", "It is a ball bearing: p = 3, and 10/3 gives 2.4 times the life"),
    _wrong("fatigue-named-alloy-past-yield", "out-of-regime", "6061-T6 between 225 and 285 MPa, with its ultimate strength given too",
           "fatigue_check", {"stress_range_mpa": 60, "mean_stress_mpa": 255, "cycles": 1000, "material": "AL6061-T6", "uts_mpa": 310},
           r"yield", "The peak is 285 MPa on a yield of 276: naming the strength must not hide it"),

    _case("chain-roller-impact", "What a No. 60 chain carries on 17 teeth at 2000 rpm",
          lambda m: {"rated_w": m.call("chain_drive", teeth_small=17, speed_rpm=2000, chain_number="60").get("rated_power_w")},
          {"rated_w": [1000 * 17 * 17 ** 1.5 * 0.75 ** 0.8 / 2000 ** 1.5 * 745.7, "2%"]},
          "Shigley 17-5 (ACA): K_r is 17 for No. 40 to 240, 29 for 25 and 35, 3.4 for 41", fast=True),

    _stands("bearing-heavy-but-rated", "A 6205 at 0.45 C, just inside", "bearing_life", {**M6205, "equivalent_load_p_n": 6300},
            {"l10_hours": [(14000 / 6300) ** 3 * 1e6 / 9e4, "1%"]}, "(C/P)^3 1e6 / (60 n)"),
    _stands("bearing-light-and-fast", "A 6205 at 200 N and 15000 rpm", "bearing_life",
            {"designation": "6205", "equivalent_load_p_n": 200, "speed_rpm": 15000}, {"l10_million_rev": [343000, "0.1%"]}, "70^3"),
    _stands("gear-ordinary", "5.5 kW through a module 3, 20 tooth pinion at 1450 rpm", "gear_rating",
            {**GEAR, "power_w": 5500, "pinion_speed_rpm": 1450}, {"bending_stress_mpa": [41.7, "2%"]},
            "Ft = 5500/4.555 = 1207 N; 1207/(30 x 3 x 0.322), Y of 20 teeth in Shigley Table 14-2"),
    _stands("gear-seventeen-teeth", "A module 3 pinion of 17 teeth under 1500 N", "gear_rating",
            {**GEAR, "teeth": 17, "tangential_force_n": 1500}, {"bending_stress_mpa": [55.0, "1%"]}, "1500/(30 x 3 x 0.303), Shigley Table 14-2"),
    _stands("gear-twelve-teeth", "A 12 tooth pinion", "gear_rating",
            {"module_mm": 2, "teeth": 12, "face_width_mm": 20, "tangential_force_n": 500}, {"lewis_form_factor": [0.245, 0.003]},
            "Lewis tables start at 12 teeth, 0.245"),
    _stands("gear-high-speed-with-kv", "The 18.8 m/s pinion with its dynamic factor", "gear_rating",
            {**GEAR, "power_w": 20000, "pinion_speed_rpm": 6000, "dynamic_factor": 2.22}, {"bending_stress_mpa": [81.3, "2%"]},
            "1061 x 2.22 / (30 x 3 x 0.322)"),
    _stands("gear-shifted-with-its-own-y", "Eight teeth cut with a profile shift, whose Lewis Y is known", "gear_rating",
            {"module_mm": 2, "teeth": 8, "face_width_mm": 20, "tangential_force_n": 500, "lewis_form_factor": 0.25},
            {"bending_stress_mpa": [50, "0.2%"]}, "500/(20 x 2 x 0.25)"),
    _stands("gear-of-an-encoder", "A module 0.5 gear that drives an encoder with 0.2 N", "gear_rating",
            {"module_mm": 0.5, "teeth": 20, "face_width_mm": 5, "tangential_force_n": 0.2}, {"pitch_dia_mm": [10, 1e-6]},
            "Sized by the cutter: its safety factor is in the thousands"),
    _stands("belt-of-a-conveyor", "300 kW on an 800 mm conveyor drum at 60 rpm", "belt_drive",
            {"power_w": 300000, "small_pulley_dia_mm": 800, "large_pulley_dia_mm": 800, "center_distance_mm": 100000, "small_pulley_rpm": 60},
            {"effective_force_n": [119366, "0.1%"]}, "300000/2.513"),
    _stands("belt-of-a-printer", "A GT2 belt on a 12.7 mm pulley, 5 W at 300 rpm", "belt_drive",
            {"power_w": 5, "small_pulley_dia_mm": 12.7, "large_pulley_dia_mm": 12.7, "center_distance_mm": 300, "small_pulley_rpm": 300},
            {"effective_force_n": [25.1, "0.5%"]}, "5/0.1995"),
    _stands("belt-ordinary", "5 kW at 28 m/s, just inside", "belt_drive", {**BELT, "power_w": 5000, "small_pulley_rpm": 5350},
            {"effective_force_n": [178.5, "0.5%"]}, "5000/28.0"),
    _stands("belt-fast-with-its-mass", "The 62.8 m/s belt at 0.1 kg/m against 700 N", "belt_drive",
            {"power_w": 5000, "small_pulley_dia_mm": 80, "large_pulley_dia_mm": 160, "center_distance_mm": 300,
             "small_pulley_rpm": 15000, "belt_mass_kg_m": 0.1, "tight_side_limit_n": 700},
            {"tight_side_n": [394.8 + 79.58 * 2.367 / 1.367, "0.5%"]}, "m v^2 + Fe R/(R - 1), R = exp(0.3 x 2.873)"),
    _stands("spring-ordinary", "A steel spring of index 8", "spring_check", {**SPRING, "force_n": 50, "free_length_mm": 40},
            {"shear_stress_mpa": [301.5, "0.5%"], "deflection_mm": [12.9, "1%"]}, "Kw 8 F D/(pi d^3), Kw = 1.184"),
    _stands("spring-tight-index", "Index 3.5, hard to wind but wound", "spring_check",
            {"wire_dia_mm": 4, "coil_mean_dia_mm": 14, "active_coils": 6, "force_n": 100}, {"spring_index": [3.5, 1e-3]}, "14/4"),
    _stands("spring-bronze", "A phosphor bronze spring by its shear modulus", "spring_check",
            {**SPRING, "force_n": 20, "shear_modulus_mpa": 41000}, {"rate_n_mm": [2.002, "0.5%"]}, "G d^4/(8 D^3 n)"),
    _stands("chain-ordinary", "7 kW on a No. 60 chain at 500 rpm", "chain_drive",
            {"teeth_small": 17, "speed_rpm": 500, "chain_number": "60", "power_w": 7000}, {"rated_power_w": [7317, "1%"]},
            "0.004 x 17^1.08 x 500^0.9 x 0.75^2.9475 = 9.8 hp"),
    _stands("chain-fast", "7.5 kW on a No. 60 chain at 2000 rpm", "chain_drive",
            {"teeth_small": 17, "speed_rpm": 2000, "chain_number": "60", "power_w": 7500}, {"rated_power_w": [7892, "1%"]},
            "1000 x 17 x 17^1.5 x 0.75^0.8 / 2000^1.5 = 10.6 hp: roller impact governs"),
    _stands("fatigue-high-but-elastic", "1045 steel at 100 +/- 150 MPa", "fatigue_check",
            {"stress_range_mpa": 300, "mean_stress_mpa": 100, "material": "Steel-1045"}, {"safety_factor": [1.385, "1%"]},
            "1/(150/275 + 100/565); the peak is 250 of 310"),
    _stands("fracture-glass-flaw", "A 5 um scratch in glass", "fracture_check",
            {"stress_mpa": 40, "crack_len_mm": 0.005, "material": "N-BK7", "fracture_toughness_mpa_sqrt_m": 0.85},
            {"k_applied_mpa_sqrt_m": [0.1776, "0.5%"]}, "Glass has no grains: Griffith's own case"),
    _case("stackup-of-a-casting", "A sand casting of 20 +/- 5 and 100 +/- 6 mm",
          lambda m: (lambda r: {"max": r["worstcase"]["max"], "stands": int(r["valid_range_ok"])})(
              m.call("tolerance_stackup", chain=[{"nominal": 20, "tol": 5}, {"nominal": 100, "tol": 6}])),
          {"max": [131, 1e-6], "stands": [1, 0]}, "25 + 106; coarse, but castings are", fast=True),
    _case("fit-of-a-watch-pivot", "H6/h6 on 0.2 mm",
          lambda m: (lambda r: {"max": r["max_clearance"], "stands": int(r["valid_range_ok"])})(m.call("fit_class", basic_size=0.2, fit="H6/h6")),
          {"max": [0.012, 1e-6], "stands": [1, 0]}, "Two IT6 bands of 6 um", fast=True),
    _stands("creep-polymer-lightly-loaded", "5 MPa on polypropylene at 60 C", "creep_flag",
            {"stress_mpa": 5, "temp_c": 60, "material": "PP"}, {}, "Under a quarter of its yield"),
    _stands("wear-ordinary", "Wear depth of a bush", "wear_estimate",
            {"load_n": 200, "sliding_dist_m": 5000, "wear_coef": 1e-4, "hardness_mpa": 2200, "apparent_area_mm2": 500,
             "max_depth_mm": 0.1}, {"depth_loss_mm": [0.0909, "0.5%"]}, "k F s/(H A)"),
    _stands("press-fit-ordinary", "A 50 mm steel press fit of 0.05 mm", "press_fit_stress", {**FIT, "interference_mm": 0.05},
            {"torque_capacity_nm": [1767, "0.5%"]}, "Lame: 75 MPa on the bore"),
    _stands("weld-ordinary", "20 kN on two 100 mm welds", "weld_group",
            {"segments": WELD, "force_n": [0, -20000], "load_point_mm": [30, 50], "leg_mm": 6}, {"throat_stress_mpa": [23.57, "0.5%"]},
            "20000/(200 x 0.707 x 6)"),
    _stands("bolt-ordinary", "An M10 8.8 at 50 N.m", "bolted_joint_check", {"bolt_size": "M10", "property_class": "8.8", "torque_nm": 50},
            {"preload_n": [25000, 1]}, "T/(K d)"),
    _stands("seal-small", "A gland for a 1 mm ring", "seal_check",
            {"cross_section_dia_mm": 1.0, "groove_depth_mm": 0.77, "groove_width_mm": 1.35}, {"squeeze_pct": [23, 0.1]}, "1 - 0.77"),
    _stands("press-fit-thin-ring", "A 1 mm steel ring pressed on a 100 mm shaft", "press_fit_stress",
            {"shaft_dia_mm": 100, "hub_outer_dia_mm": 140, "interference_mm": 0.05, "engagement_length_mm": 1}, {}, "L/d = 0.01"),
    _stands("pack-lead-block", "A solid lead brick in a carton", "pack_check",
            {"part_bbox_mm": [200, 100, 50], "carton_mm": [220, 120, 70], "mass_g": 11340}, {"billable_weight_kg": [11.34, 0.001]}, "11.34 g/cm3"),
]

# Verdicts on parts and measurements, whose wrong inputs used to read as a pass; then the ordinary jobs that
# the limits above once failed.
def _foil(m):
    r = m.call("dfm_check", process="sheet", sheet={"thickness_mm": 0.002, "material": "AL6061-T6", "bends": [
        {"id": "b1", "angle_deg": 90, "inner_radius_mm": 0.5, "outer_length_mm": 3}]})
    return {"pass": int(r["pass"]), "says_why": int("thickness_unit" in str(r["sheet"]["findings"]))} if "pass" in r else r


def _unfold(m, **how):
    r = m.call("sheet_unfold", handle=_bracket(m), build=False, **how)
    return {**r, "blank_mm": max(r["flat_size"])} if "flat_size" in r else r


def _blank(m, **how):
    r = _unfold(m, **how)
    return {"blank_mm": sorted(r["flat_size"])[0], "exact": int(r["fidelity"] == "exact")} if "flat_size" in r else r


def _mass(m, density):
    m.call("new_document", name="cube")
    return m.call("mass_properties", handle=_box(m, 10, 10, 10), density=density)


def _trust(tool, field, **args):
    """A run for a tool with no pass: the ``field`` of its reply, and whether it stands behind it."""
    def run(m):
        r = m.call(tool, **args)
        return r if "__error__" in r else {field: r[field], "stands": int(r.get("valid_range_ok") is True)}
    return run


def _trust_stack(*chain):
    def run(m):
        r = m.call("tolerance_stackup", chain=list(chain))
        return r if "__error__" in r else {"max": r["worstcase"]["max"], "stands": int(r["valid_range_ok"] is True)}
    return run


H7G6 = {"hole": {"nominal": 20, "plus": 0.021, "minus": 0}, "shaft": {"nominal": 20, "plus": -0.007, "minus": -0.020}}

CASES += [
    _case("dfm-sheet-in-metres", "Bends of 0.5 mm radius and 3 mm leg in 2 mm sheet, whose thickness is given as 0.002", _foil,
          {"pass": [0, 0], "says_why": [1, 0]}, "At 2 mm the bend cracks (3t = 6 mm) and the leg falls in the die (4t + R = 8.5 mm)",
          kind="wrong-unit", fast=True),
    _wrong("gdt-offset-keys", "implausible-magnitude", "A hole 0.5 mm off both ways in a 0.2 mm zone, given as dx and dy", "gdt_check",
           {"control": "position", "zone": 0.2, "offset": {"dx": 0.5, "dy": 0.5}}, r"offset.*x and y",
           "It is 1.41 mm out; an unknown key counted as no error"),
    _wrong("gdt-zone-in-um", "wrong-unit", "A 0.2 mm zone given as 200, with the hole 0.5 mm out", "gdt_check",
           {"control": "position", "zone": 200, "actual": 0.5}, r"zone.*um", "0.5 is outside 0.2"),
    _wrong("gdt-negative-zone", "implausible-magnitude", "A zone of -0.2 with a bonus of 50", "gdt_check",
           {"control": "position", "zone": -0.2, "actual": 0, "mmc_bonus": 50}, r"zone = -0\.2", "No zone is less than nothing"),
    _wrong("dfm-limit-not-a-number", "implausible-magnitude", "A 0.3 mm wall with 0.1 degrees of draft, against limits of NaN", "dfm_check",
           {"faces": [{"name": "a", "draft_deg": 0.1, "wall_mm": 0.3}], "min_wall_mm": float("nan"), "min_draft_deg": float("nan")},
           r"min_(wall_mm|draft_deg).*finite", "It fails both of the default limits"),
    _wrong("dfm-wall-limit-in-metres", "wrong-unit", "A 0.2 mm moulded wall against a limit of 0.8 mm given as 0.0008", "dfm_check",
           {"faces": [{"name": "a", "draft_deg": 2, "wall_mm": 0.2}], "min_wall_mm": 0.0008}, r"min_wall_mm = 0\.0008.*mm", "0.2 is under 0.8"),
    _wrong("gdt-radial-for-diametral", "implausible-magnitude", "A hole 0.09 and 0.12 mm off in a 0.2 mm zone, with 0.15 as its deviation", "gdt_check",
           {"control": "position", "zone": 0.2, "actual": 0.15, "offset": {"x": 0.09, "y": 0.12}}, r"actual = 0\.15.*0\.3 mm across",
           "A position zone is a diameter: the hole is 0.3 out"),
    _wrong("bolt-external-push-in-mN", "wrong-unit", "The same M10 pushed by 5 kN, given as -5e6", "bolted_joint_check",
           {"bolt_size": "M10", "property_class": "8.8", "torque_nm": 50, "external_load_n": -5e6}, r"bolt.*stress.*not physical", "-26 GPa"),
    {**_wrong("mass-density-in-kg-m3", "wrong-unit", "Mass of a 1 cm3 steel cube with its density as 7850", "", {}, r"density.*kg/mm3",
              "7.85 g, given as 7850 tonnes"), "run": lambda m: _mass(m, 7850), "fast": False},
    {**_wrong("mass-density-in-g-cm3", "wrong-unit", "The same cube with 7.85", "", {}, r"density.*kg/mm3", "7.85 g, given as 7.85 tonnes"),
     "run": lambda m: _mass(m, 7.85), "fast": False},
    {**_wrong("sheet-k-in-percent", "wrong-unit", "The blank of a 2 mm bracket with K = 44 (percent)", "", {}, r"k_factor = 44.*percent",
              "75.5 mm of blank comes out as 212, marked exact"), "run": lambda m: _unfold(m, k_factor=44), "fast": False},
    {**_wrong("sheet-bend-row-in-um", "wrong-unit", "The same blank by a shop table whose 4.52 mm allowance is given as 4520", "", {},
              r"allowance.*mm", "The neutral fibre lies in the sheet: at most pi/2 x 4 = 6.3 mm"),
     "run": lambda m: _unfold(m, bend_table=[{"thickness_mm": 2, "inner_radius_mm": 2, "angle_deg": 90, "allowance_mm": 4520}]), "fast": False},
    _wrong("fit-deviations-in-um", "wrong-unit", "H7/g6 on 20 mm with its deviations as 21, -7 and -20", "fit_check",
           {"hole": {"nominal": 20, "plus": 21, "minus": 0}, "shaft": {"nominal": 20, "plus": -7, "minus": -20}}, r"hole.*not um",
           "7 to 41 mm of clearance on a 20 mm shaft"),
    _wrong("fit-deviations-in-um-at-50", "wrong-unit", "The same on 50 mm: 25, -9 and -25", "fit_check",
           {"hole": {"nominal": 50, "plus": 25, "minus": 0}, "shaft": {"nominal": 50, "plus": -9, "minus": -25}}, r"hole.*not um",
           "The band is a quarter of the size"),
    _wrong("fit-shaft-in-inches", "wrong-unit", "A 20 mm hole for a shaft of 0.787", "fit_check",
           {"hole": H7G6["hole"], "shaft": {"nominal": 0.787, "tol": 0.0005}}, r"nominal.*mm", "19.2 mm of clearance"),
    _wrong("stackup-tolerance-over-its-dimension", "implausible-magnitude", "A 3 mm shim to +/-5 (um)", "tolerance_stackup",
           {"chain": [{"name": "shim", "nominal": 3, "tol": 5}]}, r"shim.*um", "It would be -2 to 8 mm thick"),
    _wrong("stackup-limit-not-a-number", "implausible-magnitude", "Cpk against a lower limit of NaN", "tolerance_stackup",
           {"chain": [{"nominal": 30, "tol": 0.05}], "method": "montecarlo", "spec_min": float("nan"), "spec_max": 30.1},
           r"spec_min.*finite", "Cpk was 2.0 beside 0 % in spec"),
    _wrong("stackup-limits-swapped", "implausible-magnitude", "Cpk against 30.1 to 29.9", "tolerance_stackup",
           {"chain": [{"nominal": 30, "tol": 0.05}], "method": "montecarlo", "spec_min": 30.1, "spec_max": 29.9},
           r"spec_min.*below spec_max", "Nothing lies between them"),
    _wrong("stackup-of-two-samples", "out-of-regime", "Cpk from two samples", "tolerance_stackup",
           {"chain": [{"nominal": 30, "tol": 0.05}], "method": "montecarlo", "samples": 2}, r"samples", "10.15 where 10000 give 1.0"),
    _wrong("loosening-target-not-a-number", "implausible-magnitude", "Which tolerances can open, for a Cpk of NaN?", "suggest_loosening",
           {"chain": [{"nominal": 30, "tol": 0.05}], "spec_min": 29.9, "spec_max": 30.1, "target_cpk": float("nan")}, r"target_cpk",
           "It opened them until the cpk was 0.8"),
    _wrong("chain-another-chains-constant", "implausible-magnitude", "A No. 41 chain at 3000 rpm with k_r = 17, the No. 40's", "chain_drive",
           {"teeth_small": 17, "speed_rpm": 3000, "chain_number": "41", "power_w": 600, "k_r": 17}, r"k_r = 17.*No\. 41",
           "Rated 3106 W for 621"),
    _wrong("dfa-symmetry-in-percent", "wrong-unit", "Ease of assembly with 40 (percent) of the parts symmetric", "dfa_check",
           {"part_count": 10, "fastener_count": 4, "symmetric_fraction": 40}, r"symmetric_fraction.*percent", "Read as all of them"),
    _wrong("material-limit-not-a-number", "implausible-magnitude", "Materials with a yield over NaN", "material_select",
           {"criteria": {"min_yield_mpa": float("nan")}}, r"min_yield_mpa.*finite", "Every card passed"),
    _wrong("gear-power-in-milliwatts", "wrong-unit", "5.5 kW through a module 3 pinion, given as 5.5e6", "gear_rating",
           {**GEAR, "power_w": 5.5e6, "pinion_speed_rpm": 1450}, r"bending stress.*not physical", "39 GPa in the tooth: no solid carries 7"),
    _wrong("gear-kv-absurd", "implausible-magnitude", "The 18.8 m/s pinion with Kv = 2220", "gear_rating",
           {**GEAR, "power_w": 20000, "pinion_speed_rpm": 6000, "dynamic_factor": 2220}, r"dynamic_factor.*1 to", "Barth gives 2.2"),
    _wrong("weld-load-in-mN", "wrong-unit", "20 kN on two 100 mm welds, given as 20e6", "weld_group",
           {"segments": WELD, "force_n": [0, -20e6], "load_point_mm": [30, 50], "leg_mm": 6}, r"throat stress.*not physical", "23.6 GPa"),
    _wrong("bolt-external-load-in-mN", "wrong-unit", "An M10 under 5 kN, given as 5e6", "bolted_joint_check",
           {"bolt_size": "M10", "property_class": "8.8", "torque_nm": 50, "external_load_n": 5e6}, r"bolt.*stress.*not physical", "26 GPa"),
    _wrong("fracture-stress-in-kPa", "wrong-unit", "A 1 mm crack in grey iron at 40 MPa, given as 40000", "fracture_check",
           {"stress_mpa": 40000, "crack_len_mm": 1, "material": "CastIron-GrayClass40"}, r"stress_mpa.*unit", "Forty times any iron"),
    _wrong("wear-hardness-in-kPa", "wrong-unit", "Wear of soft aluminium with its 102 MPa hardness as 102000", "wear_estimate",
           {"load_n": 50, "sliding_dist_m": 1e4, "material_pair": ["AL1100-O", "Steel-1045"], "wear_coef": 1e-5, "hardness_mpa": 102000},
           r"hardness_mpa.*unit", "Harder than diamond"),
    _wrong("wear-coat-on-a-base-that-yields", "out-of-regime", "Hard-anodised AL1100-O under 100 MPa", "wear_estimate",
           {"load_n": 20000, "sliding_dist_m": 1e4, "material_pair": ["AL1100-O", "Steel-1045"], "wear_coef": 1e-5, "hardness_mpa": 3900,
            "apparent_area_mm2": 200}, r"pressure.*yields", "The metal under the coat yields at 34 MPa and the coat cracks"),
    _wrong("dipole-freq-in-MHz", "wrong-unit", "Length of a 2.45 GHz dipole, given as 2450", "dipole_resonance", {"freq_ghz": 2450},
           r"GHz.*2\.45", "0.059 mm for 58.7", known_gap="terahertz dipoles are this size, and the call has no second figure to contradict "
           "it; it warns under 1 mm"),

    _case("sheet-k-given", "The blank of the bracket with K = 0.44", lambda m: _blank(m, k_factor=0.44),
          {"blank_mm": [50 + 21 + math.pi / 2 * 2.88, 1e-3], "exact": [1, 0]}, "50 + (25 - 4) + pi/2 (2 + 0.44 x 2)"),
    _case("mass-steel-cube", "Mass of the steel cube at 7.85e-6 kg/mm3",
          lambda m: (lambda r: {"kg": r["mass_kg"], "stands": int(r["valid_range_ok"])})(_mass(m, 7.85e-6)),
          {"kg": [0.00785, 1e-9], "stands": [1, 0]}, "1 cm3 x 7.85 g/cm3"),
    _stands("gdt-position-by-offset", "A hole 0.05 and 0.03 mm off in a 0.2 mm zone", "gdt_check",
            {"control": "position", "zone": 0.2, "offset": {"x": 0.05, "y": 0.03}}, {"actual": [0.11662, 1e-4]}, "2 hypot(x, y)"),
    _stands("gdt-zero-at-mmc", "Zero position tolerance at MMC on a hole 0.15 mm over it", "gdt_check",
            {"control": "position", "zone": 0, "mmc_bonus": 0.15, "actual": 0.1}, {"margin": [0.05, 1e-6]}, "ASME Y14.5: the bonus is the zone"),
    _case("cost-with-a-known-time", "A part whose machine time was clocked, so its band is 0", lambda m: (lambda r: {
              "band": r["band_pct"]} if "band_pct" in r else r)(m.call("cost_estimate", volume_mm3=50000, material="AL6061-T6", machine_time_hr=1,
              machine_time_band_pct=0, stock_volume_mm3=90000)), {"band": [0, 0]}, "The caller's own figure", fast=True),
    _stands("gdt-large-weldment", "A profile zone of 12 mm on a ship's panel, 8 mm out", "gdt_check",
            {"control": "profile_surface", "zone": 12, "actual": 8}, {"margin": [4, 1e-6]}, "Zone and measurement agree on the unit"),
    _case("fit-by-deviations", "H7/g6 on 20 mm by its deviations", _trust("fit_check", "max_clearance", **H7G6),
          {"max_clearance": [0.041, 1e-6], "stands": [1, 0]}, "ISO 286", fast=True),
    _case("fit-loose-pin", "A 5 mm pin in an 8 mm cored hole of +/-1", _trust("fit_check", "min_clearance", hole={"nominal": 8, "tol": 1},
          shaft={"nominal": 5, "tol": 0.1}), {"min_clearance": [1.9, 1e-6], "stands": [1, 0]}, "7 - 5.1", fast=True),
    _case("stackup-with-grout", "A machine frame grouted between floor and rail",
          lambda m: (lambda r: {"max": r["worstcase"]["max"], "stands": int(r["valid_range_ok"])})(m.call("tolerance_stackup", chain=[
              {"nominal": 3000, "tol": 10}, {"nominal": -2980, "tol": 10}, {"nominal": -15, "tol": 8}])),
          {"max": [33, 1e-6], "stands": [1, 0]}, "The grout takes up what the steel misses by", fast=True),
    _stands("gear-of-a-dial", "A module 1 gear that turns a dial with 3 N", "gear_rating",
            {"module_mm": 1, "teeth": 40, "face_width_mm": 10, "tangential_force_n": 3}, {"bending_stress_mpa": [0.771, "1%"]},
            "Fine pitch (module 1.27 and under) is chosen for its size: 3/(10 x 0.389), Shigley Table 14-2"),
    _stands("chain-of-an-indexer", "A No. 25 chain that carries 0.05 W at 60 rpm", "chain_drive",
            {"teeth_small": 15, "speed_rpm": 60, "chain_number": "25", "power_w": 0.05}, {}, "The smallest standard chain"),
    _stands("chain-of-a-press", "A No. 240 chain, 17 teeth at 300 rpm, 220 kW", "chain_drive",
            {"teeth_small": 17, "speed_rpm": 300, "chain_number": "240", "power_w": 220000}, {}, "Its maker rates 300 kW there (Tsubaki RS240)"),
    _stands("creep-boiler-plate", "60 MPa on a plain steel at 450 C", "creep_flag",
            {"stress_mpa": 60, "temp_c": 450, "material": "S235JR", "max_service_temp_c": 540}, {}, "P265GH holds 77 MPa for 100 000 h, EN 10216-2"),
    _wrong("creep-boiler-plate-overloaded", "out-of-regime", "120 MPa on the same steel at 450 C", "creep_flag",
           {"stress_mpa": 120, "temp_c": 450, "material": "S235JR", "max_service_temp_c": 540}, r"metals creep.*creep-rupture",
           "P265GH breaks after 100 000 h under 77 MPa at 450 C, EN 10216-2"),
    _wrong("weld-of-two-dabs", "out-of-regime", "Two separate 15 mm welds with a 6 mm leg", "weld_group",
           {"segments": [[[0, 0], [15, 0]], [[0, 50], [15, 50]]], "force_n": [0, -500], "load_point_mm": [30, 50], "leg_mm": 6},
           r"15 mm in one run.*AWS D1\.1", "AWS D1.1: a fillet is at least 4 legs long, each one"),
    _stands("chain-outside-the-table", "A 12.7 mm chain by its maker's k_r = 20", "chain_drive",
            {"teeth_small": 17, "speed_rpm": 1000, "chain_pitch_mm": 12.7, "power_w": 1000, "k_r": 20}, {}, "No ANSI number to contradict it"),
    _wrong("bolt-pitch-in-cm", "wrong-unit", "An M8 whose 1 mm pitch is given as 0.1", "bolted_joint_check",
           {"bolt_size": "M8x0.1", "proof_strength_mpa": 970, "torque_nm": 45}, r"pitch of 0\.1 mm is finer than any M8",
           "ISO 261: M8 is cut down to 0.75 mm. The formula gives 49 mm2, a third over the thread's 36.6"),
    _wrong("bolt-two-pitches", "implausible-magnitude", "An M8x1.0 whose pitch is given as 1.25", "bolted_joint_check",
           {"bolt_size": "M8x1.0", "pitch_mm": 1.25, "proof_strength_mpa": 970, "torque_nm": 45}, r"pitch_mm = 1\.25 is not the pitch of M8x1\.0",
           "36.6 or 39.2 mm2: one of the two pitches is wrong"),
    _stands("bolt-fine-thread", "An M8x1.0 of proof strength 970 MPa at 45 N.m: does it hold?", "bolted_joint_check",
            {"bolt_size": "M8x1.0", "proof_strength_mpa": 970, "torque_nm": 45},
            {"tensile_stress_area_mm2": [39.2, "0.5%"], "tightening_stress_mpa": [917, "0.5%"]},
            "ISO 898-1 Table 5: 39.2 mm2, not the coarse thread's 36.6, on which it would fail"),
    _stands("spring-between-flat-seats", "A 64 mm spring of 20 mm coils between parallel plates under 90 N", "spring_check",
            {"wire_dia_mm": 2.5, "coil_mean_dia_mm": 20, "active_coils": 8, "force_n": 90, "shear_modulus_mpa": 79300,
             "allowable_shear_mpa": 900, "free_length_mm": 64}, {"shear_sf": [2.59, "0.5%"]},
            "Shigley eq. 10-10: between flat parallel seats it cannot buckle under 5.26 D = 105 mm"),
    _stands("seal-smallest-reciprocating", "Parker's reciprocating gland for a 1.78 mm ring", "seal_check",
            {"cross_section_dia_mm": 1.78, "groove_depth_mm": 1.42, "groove_width_mm": 2.43, "application": "dynamic"},
            {"squeeze_pct": [20.2, 0.1]}, "Parker ORD 5700: 0.055 to 0.057 in deep, 15 to 25 %"),
    _stands("press-fit-of-a-watch", "A 1 mm staff pressed 1 mm into a 3 mm brass wheel, 0.002 mm over size", "press_fit_stress",
            {"shaft_dia_mm": 1, "hub_outer_dia_mm": 3, "interference_mm": 0.002, "engagement_length_mm": 1, "youngs_modulus_mpa": 97000},
            {"torque_capacity_nm": [0.02032, "0.2%"]}, "p = 86.22 MPa (Lame); 0.15 p pi d^2 L / 2"),
    _stands("bolt-tapping-screw", "An ST4.2 sheet-metal screw at 2900 N", "bolted_joint_check",
            {"bolt_dia_mm": 4.2, "pitch_mm": 1.4, "preload_n": 2900, "external_load_n": 300, "proof_strength_mpa": 600},
            {"tensile_stress_area_mm2": [6.55, 0.05]}, "ISO 1478: 4.2 x 1.4; pi/4 (4.2 - 0.9382 x 1.4)^2"),
    _stands("wear-hard-anodised", "Wear of hard-anodised AL1100-O", "wear_estimate",
            {"load_n": 50, "sliding_dist_m": 1e4, "material_pair": ["AL1100-O", "Steel-1045"], "wear_coef": 1e-5, "hardness_mpa": 3900,
             "apparent_area_mm2": 200}, {"volume_loss_mm3": [1.282, "0.1%"]}, "Archard takes the hardness of the face that rubs"),
    _stands("fracture-hardmetal-pore", "A 10 um pore in cemented carbide at 1500 MPa", "fracture_check",
            {"stress_mpa": 1500, "crack_len_mm": 0.01, "fracture_toughness_mpa_sqrt_m": 12}, {"k_applied_mpa_sqrt_m": [9.417, "0.1%"]},
            "Its grains are 1 um, and it breaks from such pores"),
    _stands("creep-limit-of-another-alloy", "600 C against alloy 718's 677 C", "creep_flag",
            {"stress_mpa": 200, "temp_c": 600, "max_service_temp_c": 677}, {"margin_c": [77, 1e-6]}, "1250 F; no material was named"),
    _stands("belt-of-steel-cord", "1.5 MW on a 100 kg/m steel-cord conveyor belt", "belt_drive",
            {"power_w": 1.5e6, "small_pulley_dia_mm": 1600, "large_pulley_dia_mm": 1600, "center_distance_mm": 2e6, "small_pulley_rpm": 60,
             "belt_mass_kg_m": 100, "tight_side_limit_n": 1.2e6}, {"centrifugal_tension_n": [2527, "0.1%"]}, "100 x 5.027^2"),
    {**_case("cnc-micro-milling", "Time to mill 80 mm3 off a 5 mm aluminium part with a 0.3 mm cutter at 0.02 cm3/min",
             lambda m: (m.call("new_document"), (lambda r: {"rough_min": r["roughing_min"], "stands": int(r["valid_range_ok"])})(
                 m.call("cnc_time_estimate", model=_box(m, 5, 5, 2), material="AL6061-T6", mrr_cm3_min=0.02, stock_allowance_mm=0.5)))[1],
             {"rough_min": [(6 * 6 * 3 - 50) / 20, 1e-3], "stands": [1, 0]}, "0.1 x 0.3 mm at 600 mm/min is 18 mm3/min")},
    # a second fact the call names, or the size beside it, against the number
    _wrong("press-fit-bursts-cast-iron", "out-of-regime", "Grip of a grey-iron hub, 40 to 80 mm, 0.3 mm over size", "press_fit_stress",
           {"shaft_dia_mm": 40, "hub_outer_dia_mm": 80, "interference_mm": 0.3, "engagement_length_mm": 50, "material": "CastIron-GrayClass40"},
           r"hub bursts.*breaks at 293 MPa", "Lame: 581 MPa at the bore of an iron that breaks at 293"),
    _wrong("press-fit-bursts-steel-of-no-grade", "out-of-regime", "The fit 1.5 mm over size in 'Steel-Generic'", "press_fit_stress",
           {**FIT, "interference_mm": 1.5, "material": "Steel-Generic"}, r"hub bursts", "Lame: 3750 MPa, and no steel in bulk carries 2500"),
    _wrong("spring-G-lost-a-digit", "wrong-unit", "An SS304 spring with its shear modulus as 7700", "spring_check",
           {"wire_dia_mm": 2, "coil_mean_dia_mm": 16, "active_coils": 8, "force_n": 5, "material": "SS304", "shear_modulus_mpa": 7700},
           r"shear_modulus_mpa.*SS304", "193000 / 2.58 = 74800 MPa: 4.6 N/mm for 0.47"),
    _wrong("spring-E-for-G", "implausible-magnitude", "The same spring with E, 193000, for its shear modulus", "spring_check",
           {"wire_dia_mm": 2, "coil_mean_dia_mm": 16, "active_coils": 8, "force_n": 5, "material": "SS304", "shear_modulus_mpa": 193000},
           r"shear_modulus_mpa.*SS304.*\bE\b", "E / G is 2 (1 + nu) = 2.58, and so is the error of the rate"),
    _wrong("spring-G-in-ksi", "wrong-unit", "The spring of the default steel with G = 11500 (ksi)", "spring_check",
           {"wire_dia_mm": 2, "coil_mean_dia_mm": 16, "active_coils": 8, "force_n": 5, "shear_modulus_mpa": 11500},
           r"shear_modulus_mpa.*ksi", "11500 ksi is 79300 MPa"),
    _case("gear-face-of-100-modules", "Safety of a module 2, 20 tooth pinion with a face of 200 (20 was meant)", lambda m: (lambda r: {
        "undecided": int(r["valid_range_ok"] is None and "evenly" in str(r["warnings"]))})(m.call(
            "gear_rating", module_mm=2, teeth=20, face_width_mm=200, power_w=1500, pinion_speed_rpm=1450)), {"undecided": [1, 0]},
          "Five pitch diameters wide: the shafts and flanks are not that true, and the safety factor of 122 is not one", fast=True),
    _wrong("cost-density-lost-a-digit", "wrong-unit", "Cost of a 1045 steel part with its density as 790", "cost_estimate",
           {"volume_mm3": 1e3, "material": "Steel-1045", "density_kg_m3": 790}, r"density_kg_m3.*unit", "7.85 g of steel priced as 0.79"),
    _stands("spring-phosphor-bronze", "A spring with G = 41400, against the default steel's 79000", "spring_check",
            {**SPRING, "force_n": 20, "shear_modulus_mpa": 41400}, {"rate_n_mm": [2.0215, "0.1%"]}, "G d^4 / (8 D^3 n); steel is 1.9 times as stiff"),
    _stands("spring-of-glass-fibre", "A spring wound of glass-fibre rod with G = 4500", "spring_check",
            {"wire_dia_mm": 2, "coil_mean_dia_mm": 16, "active_coils": 8, "force_n": 5, "shear_modulus_mpa": 4500, "material": "GFRP-EGlass-Epoxy-UD"},
            {"rate_n_mm": [0.27466, "0.1%"]}, "G d^4 / (8 D^3 n); its G is the resin's, not E / 2.6 along the fibre"),
    _stands("spring-of-peek", "A PEEK spring with its own G and allowable, no material named", "spring_check",
            {"wire_dia_mm": 3, "coil_mean_dia_mm": 20, "active_coils": 6, "force_n": 5, "shear_modulus_mpa": 1300, "allowable_shear_mpa": 50},
            {"rate_n_mm": [0.27422, "0.1%"]}, "G d^4 / (8 D^3 n)"),
    _stands("gear-face-of-40-modules", "The widest pinion the books allow: twice its pitch diameter", "gear_rating",
            {"module_mm": 2, "teeth": 20, "face_width_mm": 80, "power_w": 15000, "pinion_speed_rpm": 1450}, {"bending_stress_mpa": [95.9, "0.2%"]},
            "F / (b m Y) with Y = 0.322"),
    {**_case("press-fit-iron-within-its-strength", "The iron hub 0.05 mm over size", lambda m: (lambda r: {
        "hoop_mpa": r["hub_hoop_stress_mpa"], "stands": int(r["valid_range_ok"]), "pass_open": int(r["pass"] is None)})(m.call(
            "press_fit_stress", shaft_dia_mm=40, hub_outer_dia_mm=80, interference_mm=0.05, engagement_length_mm=50, material="CastIron-GrayClass40")),
             {"hoop_mpa": [96.9, "0.1%"], "stands": [1, 0], "pass_open": [1, 0]}, "Lame; iron has no yield to pass by", fast=True)},
    {**_case("cost-of-a-heavier-grade", "Cost with a density 3 % off the card's", lambda m: (lambda r: {
        "mass_kg": r["mass_kg"], "stands": int(r["valid_range_ok"])})(m.call(
            "cost_estimate", volume_mm3=1e3, material="Steel-1045", density_kg_m3=8100)), {"mass_kg": [0.0081, 1e-9], "stands": [1, 0]},
             "V rho", fast=True)},
]

HRC = {"load_n": 100, "sliding_dist_m": 1000, "wear_coef": 1e-4, "material_pair": ["Steel-1045", "Steel-1045"], "apparent_area_mm2": 100}
PRINT = {"volume_mm3": 10000, "bbox_mm": [60, 40, 30], "area_mm2": 9000}


def _sliced_beside_a_card(m):
    m.call("new_document", name="cube")
    return m.job("slice_gcode_submit", body=_box(m, 20, 20, 20), material="ABS", density_g_cc=0.105)


CASES += [
    _wrong("creep-stainless-at-red-heat", "out-of-regime", "100 MPa held on 304 at 750 C, under its 800 C service limit", "creep_flag",
           {"stress_mpa": 100, "temp_c": 750, "material": "SS304"}, r"metals creep.*creep-rupture",
           "At 0.6 of its melting point; ASME II-D allows it about 17 MPa, and it was passed"),
    _wrong("creep-aluminium-by-its-limit", "out-of-regime", "200 MPa held on 6061-T6 at 165 C, under its 170 C limit", "creep_flag",
           {"stress_mpa": 200, "temp_c": 165, "material": "AL6061-T6"}, r"metals creep.*creep-rupture",
           "Kaufman: 6061-T6 breaks in 1000 h under some 150 MPa there"),
    _wrong("creep-mild-steel-by-its-limit", "out-of-regime", "200 MPa held on A36 at 395 C, under its 400 C limit", "creep_flag",
           {"stress_mpa": 200, "temp_c": 395, "material": "Steel-A36"}, r"metals creep.*creep-rupture",
           "EN 10216-2: such a steel breaks in 1e5 h under about 140 MPa at 400 C"),
    _wrong("slice-density-lost-digit", "wrong-unit", "Mass of an ABS print with its 1.05 g/cm3 as 0.105", "slice_estimate",
           {**PRINT, "material": "ABS", "density_g_cc": 0.105}, r"density_g_cc = 0\.105.*of ABS", "1.05 g for 10.5"),
    _wrong("slice-steel-lost-digit", "wrong-unit", "Mass of a 304 print with its 8.0 g/cm3 as 0.8", "slice_estimate",
           {**PRINT, "material": "SS304", "density_g_cc": 0.8}, r"density_g_cc = 0\.8.*of SS304", "8 g for 80"),
    _case("slicer-density-lost-digit", "The same ABS density, given to the slicer itself", _sliced_beside_a_card,
          {"not_trusted": r"density_g_cc = 0\.105.*of ABS"}, "0.84 g for 8.4", ["prusaslicer"], kind="wrong-unit"),
    _wrong("wear-hardness-in-rockwell", "wrong-unit", "Wear of a hardened 1045 pair with its 60 HRC as MPa", "wear_estimate",
           {**HRC, "hardness_mpa": 60}, r"hardness_mpa.*HB.*9\.81", "60 HRC is 7000 MPa: the wear is 100 times too high"),
    _wrong("wear-hardness-in-brinell", "wrong-unit", "Wear of a 1045 pair with its 180 HB as MPa", "wear_estimate",
           {**HRC, "hardness_mpa": 180}, r"hardness_mpa.*HB.*9\.81", "180 HB is 1765 MPa"),
    _wrong("wear-hardness-in-brinell-quenched", "wrong-unit", "The same pair hardened to 400 HB, as MPa", "wear_estimate",
           {**HRC, "hardness_mpa": 400}, r"hardness_mpa.*HB.*9\.81", "3900 MPa; 400 is over the steel's yield, and under the 565 it breaks at"),
    _wrong("wear-deeper-than-the-part", "wrong-unit", "Wear of a 10 x 10 mm face over 1 km, given as 1e6 (mm into m)", "wear_estimate",
           {"load_n": 100, "sliding_dist_m": 1e6, "wear_coef": 1e-4, "hardness_mpa": 930, "apparent_area_mm2": 100},
           r"sliding_dist_m.*metres", "108 mm deep, for 0.1"),
    _wrong("slice-filament-of-17-mm", "wrong-unit", "A print from 17.5 mm filament", "slice_estimate",
           {**PRINT, "filament_dia_mm": 17.5}, r"filament_dia_mm.*1\.75", "Filament is 1.75 or 2.85 mm"),

    _stands("creep-steel-at-200", "150 MPa on A36 at 200 C", "creep_flag", {"stress_mpa": 150, "temp_c": 200, "material": "Steel-A36"},
            {}, "0.26 of its melting point: a steel does not creep there"),
    _stands("creep-aluminium-at-80", "150 MPa on 6061-T6 at 80 C", "creep_flag", {"stress_mpa": 150, "temp_c": 80, "material": "AL6061-T6"},
            {}, "ASME II-D: no time-dependent allowable under 150 C"),
    _stands("creep-exhaust", "5 MPa on a 304 exhaust at 750 C", "creep_flag", {"stress_mpa": 5, "temp_c": 750, "material": "SS304"},
            {}, "A third of what ASME allows there"),
    _stands("creep-furnace-tray", "10 MPa on a 304 furnace tray at 750 C", "creep_flag", {"stress_mpa": 10, "temp_c": 750, "material": "SS304"},
            {}, "ASME II-D allows it about 17 MPa there"),
    _stands("creep-stainless-steam-pipe", "100 MPa on 304 at 450 C", "creep_flag", {"stress_mpa": 100, "temp_c": 450, "material": "SS304"},
            {}, "ASME II-D allows about 118 MPa, set by yield and not by time"),
    _stands("wear-brinell-in-mpa", "Wear of the 1045 pair with 180 HB as 1765 MPa", "wear_estimate", {**HRC, "hardness_mpa": 1765},
            {"depth_loss_mm": [0.05666, "0.1%"]}, "k F s / (H A)"),
    _stands("wear-damp-nylon", "Wear of a damp nylon 6 pad on steel, 65 MPa hard", "wear_estimate",
            {"load_n": 50, "sliding_dist_m": 1e4, "wear_coef": 1e-6, "hardness_mpa": 65, "material_pair": ["Polyamide 6", "Steel-1045"],
             "apparent_area_mm2": 400}, {"depth_loss_mm": [0.01923, "0.1%"]}, "Its card's yield is that of dry nylon, 70 MPa"),
    _stands("wear-stick-of-chalk", "A 10 mm stick of chalk worn down by 75 mm", "wear_estimate",
            {"load_n": 2, "sliding_dist_m": 589, "wear_coef": 0.01, "hardness_mpa": 2, "apparent_area_mm2": 78.5},
            {"depth_loss_mm": [75.03, "0.1%"]}, "8.5 times its width, and there is as much of it"),
    _stands("wear-carbon-brush", "A 5 x 8 mm motor brush worn down", "wear_estimate",
            {"load_n": 2, "sliding_dist_m": 2e7, "wear_coef": 2e-6, "hardness_mpa": 150, "apparent_area_mm2": 40},
            {"depth_loss_mm": [13.33, "0.1%"]}, "Twice as deep as it is wide, as a brush is meant to wear"),
    _case("slice-foamed-pla", "Mass of a print in foaming PLA of 0.5 g/cm3",
          _trust("slice_estimate", "mass_g", **PRINT, material="PLA", density_g_cc=0.5), {"mass_g": [5, 1e-9], "stands": [1, 0]},
          "PLA that foams in the nozzle is sold down to about 0.45", fast=True),
    _case("slice-steel-filament", "Mass of a print of 7.8 g/cm3 with no material named, from 2.85 mm stock",
          _trust("slice_estimate", "mass_g", **PRINT, density_g_cc=7.8, filament_dia_mm=2.85), {"mass_g": [78, 1e-9], "stands": [1, 0]},
          "The PLA it falls back on was not named", fast=True),
    _wrong("stackup-limits-of-size", "implausible-magnitude", "A 50 mm part less a 20 mm one, by limits 49.9 to 50.1 and 19.9 to 20.1",
           "tolerance_stackup", {"chain": [{"name": "h", "nominal": 50, "plus": 50.1, "minus": 49.9},
                                           {"name": "a", "nominal": 20, "plus": 20.1, "minus": 19.9, "direction": -1}],
                                 "spec_min": 29.7, "spec_max": 30.3}, r"h: .*limits of size",
           "The gap is 29.8 to 30.2, not 59.8 to 60.2"),
    _wrong("stackup-shaft-deviations-in-um", "wrong-unit", "A 20 mm g6 shaft in a stack, by -7 and -20 (um)", "tolerance_stackup",
           {"chain": [{"name": "shaft", "nominal": 20, "plus": -7, "minus": -20}]}, r"shaft: .*um", "19.98 to 19.993, not 0 to 13"),
    _wrong("fit-by-limits-of-size", "implausible-magnitude", "A 1.5 mm hole by its limits 1.51 and 1.5, for a pin by its deviations", "fit_check",
           {"hole": {"nominal": 1.5, "plus": 1.51, "minus": 1.5}, "shaft": {"nominal": 1.5, "plus": -0.002, "minus": -0.008}},
           r"hole.*limit of size", "2 to 18 um of clearance, not 1.5 mm"),
    _wrong("gdt-runout-at-mmc", "implausible-magnitude", "A runout of 0.08 in a zone of 0.05 with a bonus of 0.05", "gdt_check",
           {"control": "runout", "zone": 0.05, "actual": 0.08, "mmc_bonus": 0.05}, r"runout.*no mmc_bonus",
           "ASME Y14.5: runout holds whatever the size of the feature, so the part is out by 0.03"),
    _wrong("gdt-profile-at-mmc", "implausible-magnitude", "A profile 0.08 out in a zone of 0.05 with a bonus of 0.05", "gdt_check",
           {"control": "profile_surface", "zone": 0.05, "actual": 0.08, "mmc_bonus": 0.05}, r"profile_surface.*no mmc_bonus",
           "ASME Y14.5: MMC on its datum may shift the zone, not widen it"),
    _case("gdt-flatness-by-its-bonus", "A flatness of 0.06 in a zone of 0.05 with a bonus of 0.05: does it pass?", lambda m: (lambda r: {
              "vouched": int(r["valid_range_ok"] is True or r["pass"] is True), "says_why": int("median plane" in str(r["warnings"]))})(
                  m.call("gdt_check", control="flatness", zone=0.05, actual=0.06, mmc_bonus=0.05)),
          {"vouched": [0, 0], "says_why": [1, 0]}, "ASME Y14.5: a surface has no bonus and fails; the median plane of a slab has one", fast=True),
    _case("stackup-of-a-running-pin", "A 1.5 mm pin of the loosest ISO fit, a11, in a 1.9 mm slot", _trust_stack(
              {"nominal": 1.9, "tol": 0.02}, {"nominal": 1.5, "plus": -0.27, "minus": -0.33, "direction": -1}),
          {"max": [0.75, 1e-6], "stands": [1, 0]}, "1.92 - 1.17: a band far off its nominal, as ISO 286 has it", fast=True),
    _case("stackup-of-a-forging", "A 30 mm forging left 5 to 11 mm over size", _trust_stack({"nominal": 30, "plus": 11, "minus": 5}),
          {"max": [41, 1e-6], "stands": [1, 0]}, "Open-die forgings carry such allowances", fast=True),
    _stands("gdt-squareness-at-mmc", "A pin 0.08 out of square in a zone of 0.05 at MMC, 0.05 under it", "gdt_check",
            {"control": "perpendicularity", "zone": 0.05, "actual": 0.08, "mmc_bonus": 0.05}, {"margin": [0.02, 1e-6]},
            "ASME Y14.5: orientation of an axis takes the modifier"),
    _stands("gdt-straightness-within-its-zone", "A pin's axis 0.03 off straight in a zone of 0.05 at MMC", "gdt_check",
            {"control": "straightness", "zone": 0.05, "actual": 0.03, "mmc_bonus": 0.05}, {"margin": [0.07, 1e-6]},
            "It passes with the bonus or without"),
]
