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


def _case(id, problem, run, want, reference, needs=()):
    return {"id": id, "family": "dfx", "problem": problem, "needs": list(needs), "run": run,
            "want": want, "reference": reference}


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
          lambda m: (m.call("new_document", name="cube"),
                     m.call("dfm_check", handle=_box(m, 20, 20, 20), process="cnc", minimum_wall_mm=5))[1],
          "refuse", "An argument that is ignored is an answer to another question"),
]
