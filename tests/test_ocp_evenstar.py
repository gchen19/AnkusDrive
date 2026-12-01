"""OCP Evenstar 8T8R radio unit (issue #498) — real STEP assemblies, at real size.

Evenstar is an open 4G/5G radio unit published as SolidWorks exports: STEP files
from 24 kB to 200 MB. They are the import-scaling fixture — and they are how three
defects were found (no STEP import at all; placements applied twice;
interference_check quadratic in the part count). The small regressions for those
live in tests/test_step_import.py; this file runs the real designs.

  * the RFSoC board ships TWICE — a detailed model (3,773 solids) and a thermal
    simplification (67 solids) of the same board. Both import with their product
    structure, and the pair is consistent: the simplification sits inside the
    detailed envelope and keeps the heat-relevant packages;
  * interference_check FINISHES on 3,773 parts (7.1 million pairs) in seconds;
  * the BOM groups an imported assembly's instances by congruent geometry;
  * a first thermal screen runs on the real RFSoC package, with every assumption
    stated — and says plainly that the bare package cannot shed its power;
  * with ANKUSDRIVE_OCP_HEAVY=1, the full 200 MB radio-unit assembly; =2 adds its
    hour-long interference_check.

Opt-in: needs `scripts/fetch-ocp-fixtures.sh evenstar`. Skips (exit 0) otherwise.

Run: python3 tests/test_ocp_evenstar.py
"""
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import _ocp_fixtures  # noqa: E402
from ankusdrive import Worker  # noqa: E402

_PASS = _FAIL = 0

COMPONENTS = Path("CAD") / "EvenStar_8T8R_ASM_OFTI-SOLIDWORKS"
THERMAL = COMPONENTS / "evenstar_rfsoc_components_120821_Thermal.stp"
DETAILED = COMPONENTS / "evenstar_rfsoc_components_120821.stp"
ASSEMBLY = Path("CAD") / "EvenStar_8T8R_ASM_OFTI-STEP.STEP"

# --- thermal assumptions, stated because the repo does not state them -----------
# The Icepak archives beside the CAD are SETUP ONLY (no solution files; the model's
# object properties are Ansys-encoded), so no component power can be read from them.
# What they do give, in plain text: ambient 45 C, 0.5 m/s side wind, steady,
# laminar, radiation on. The power below is an ASSUMPTION for a screening run — a
# Zynq UltraScale+ RFSoC in an 8T8R radio is a few tens of watts; 30 W is a round
# number in that range, not a datum from this design.
T_AMBIENT_C = 45.0
WIND_M_S = 0.5
RFSOC_POWER_W = 30.0
T_JUNCTION_LIMIT_C = 100.0


def _check(label, cond, detail=""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS {label}")
    else:
        _FAIL += 1
        print(f"  FAIL {label}  {detail}")


def _import(w, path, timeout=3600.0):
    started = time.time()
    doc = w.call("open_document", path=str(path), _timeout=timeout)
    root = w.call("register_handle", object=doc["imported"]["roots"][0]["name"])
    return doc, root["handle"], time.time() - started


def test_thermal_model(w, base):
    print("\n[1] the thermal simplification of the RFSoC board")
    doc, asm, secs = _import(w, base / THERMAL)
    imp = doc["imported"]
    _check(f"67 solids in 2 assembly levels ({secs:.1f}s)",
           imp["parts"] == 67 and imp["solids"] == 67 and imp["assemblies"] == 2,
           str(imp))
    hits = w.call("interference_check", assembly=asm)
    # every instance is placed (rotated 180 deg about Z); a placement applied twice
    # stacks all four identical BGAs on one spot and reports 122 mm^3 clashes
    _check("no interference between the simplified packages", hits == [], str(hits)[:300])
    bom = w.call("bom_extract", assembly=asm)
    rows = {r["part"]: r["count"] for r in bom}
    _check("BOM: 67 instances collapse to 13 distinct packages",
           len(bom) == 13 and sum(rows.values()) == 67, str(rows))
    _check("BOM: 24 of the 2x2 QFN, 4 of the 96-ball BGA, 1 RFSoC",
           rows.get("QFN_D5X2D_8SP_2WL_G35X63") == 24
           and rows.get("BGA_D8_16C_96SP_7D5W13D5L") == 4
           and rows.get("BGA_1D_20C_1156SP_35WL4D01H") == 1, str(rows))
    bb = w.call("bounding_box", handle=asm)
    soc = next(o for o in doc["objects"]
               if o["label"].startswith("BGA_1D_20C_1156SP"))
    return bb, soc


def test_rfsoc_thermal_screen(w, soc):
    print("\n[2] a first thermal screen on the real RFSoC package")
    h = w.call("register_handle", object=soc["name"])["handle"]
    size = sorted(w.call("bounding_box", handle=h)["size"])
    mp = w.call("mass_properties", handle=h)
    _check("the package is the 35 x 35 x 4.01 mm 1156-ball BGA",
           all(abs(a - b) < 1e-3 for a, b in zip(size, (4.01, 35.0, 35.0))), str(size))
    area = mp["surface_area_mm2"]
    film = w.call("h_estimate", geometry="flat_plate", characteristic_mm=35.0,
                  t_surface_c=T_JUNCTION_LIMIT_C, t_ambient_c=T_AMBIENT_C,
                  velocity_m_s=WIND_M_S, emissivity=0.9)
    _check("h from the forced flat-plate correlation, radiation included",
           film["mode"] == "forced" and 15.0 < film["h_total_w_m2k"] < 35.0,
           str(film["h_total_w_m2k"]))
    # mould compound ~1.9 g/cm^3, ~900 J/kg/K: only the time constant depends on it
    bare = w.call("thermal_lumped", mass_g=mp["volume_mm3"] * 1.9e-3,
                  power_w=RFSOC_POWER_W, h_conv=film["h_total_w_m2k"],
                  area_mm2=area, c_p=900.0, t_ambient_c=T_AMBIENT_C)
    want = T_AMBIENT_C + RFSOC_POWER_W / (film["h_total_w_m2k"] * area * 1e-6)
    _check("lumped steady state is P/(hA) above ambient",
           abs(bare["t_steady_c"] - want) < 1e-3 * want, f"{bare['t_steady_c']} vs {want}")
    _check(f"the bare package cannot shed {RFSOC_POWER_W:g} W "
           f"(steady {bare['t_steady_c']:.0f} C against a {T_JUNCTION_LIMIT_C:g} C limit)",
           bare["t_steady_c"] > 4 * T_JUNCTION_LIMIT_C, str(bare["t_steady_c"]))
    need_ha = RFSOC_POWER_W / (T_JUNCTION_LIMIT_C - T_AMBIENT_C)
    spread = need_ha / film["h_total_w_m2k"] * 1e6 / area
    print(f"       -> needs h*A >= {need_ha:.3f} W/K: about {spread:.1f}x the "
          f"package's own surface at this h — i.e. the die-cast heatsink housing")
    _check("the heatsink must present several times the package's own surface",
           spread > 5.0, f"{spread:.1f}x")


def test_detailed_model(w, base, thermal_bb):
    print("\n[3] the detailed RFSoC board: 3,773 solids")
    doc, asm, secs = _import(w, base / DETAILED)
    imp = doc["imported"]
    _check(f"3,773 solids, 17 assembly levels, imported in {secs:.1f}s (< 120s)",
           imp["parts"] == 3773 and imp["assemblies"] == 17 and secs < 120.0, str(imp))
    _check("the listing is capped, the counts are not",
           len(doc["objects"]) == 200 and doc.get("objects_truncated")
           and imp["object_count"] == 3790)
    started = time.time()
    hits = w.call("interference_check", assembly=asm, _timeout=600.0)
    took = time.time() - started
    _check(f"interference_check over 7.1M pairs finishes in {took:.1f}s (< 120s)",
           took < 120.0)
    _check("what it finds are sub-mm^3 footprint overlaps, each named by label",
           hits and max(h["interference_mm3"] for h in hits) < 5.0
           and all("a_label" in h for h in hits[:20]),
           str(hits[:2]))
    bb = w.call("bounding_box", handle=asm)
    inside = all(bb["min"][i] - 1e-3 <= thermal_bb["min"][i]
                 and thermal_bb["max"][i] <= bb["max"][i] + 1e-3 for i in range(3))
    _check("the thermal simplification sits inside the detailed envelope", inside,
           f"{thermal_bb['min']}..{thermal_bb['max']} vs {bb['min']}..{bb['max']}")
    bom = w.call("bom_extract", assembly=asm)
    _check(f"BOM: 3,773 instances collapse to {len(bom)} distinct parts (< 400)",
           len(bom) < 400 and sum(r["count"] for r in bom) == 3773, str(len(bom)))


HEAVY_ROOT = "EvenStar_8T8R_ASM_OFTI_STEP"


def test_full_assembly(w, base):
    """The 200 MB radio unit. Opt-in twice over: the fixture AND ANKUSDRIVE_OCP_HEAVY=1.

    The STEP translation is about 40 minutes on one core, so it is done ONCE: the
    imported document is saved as a .FCStd beside the fixture cache and every later
    run reopens that in seconds. `interference_check` takes 54 minutes on this
    assembly (#528; it used not to finish at all), so it has its own switch:
    ANKUSDRIVE_OCP_HEAVY=2.
    """
    print("\n[4] the full radio unit: 200 MB of STEP")
    converted = _ocp_fixtures.root() / "converted" / "EvenStar_8T8R_ASM_OFTI.FCStd"
    if not converted.is_file():
        doc, _asm, secs = _import(w, base / ASSEMBLY, timeout=3 * 3600.0)
        imp = doc["imported"]
        _check(f"STEP import: 7,060 parts, 7,050 solids, 103 assemblies ({secs / 60:.0f} min)",
               imp["parts"] == 7060 and imp["solids"] == 7050 and imp["assemblies"] == 103
               and imp["roots"][0]["name"] == HEAVY_ROOT, str(imp)[:400])
        converted.parent.mkdir(parents=True, exist_ok=True)
        started = time.time()
        w.call("save_document", path=str(converted), _timeout=1800.0)
        _check(f"saved as a native document in {time.time() - started:.0f}s "
               f"({converted.stat().st_size / 1e6:.0f} MB, a quarter of the STEP)",
               converted.stat().st_size < 0.5 * (base / ASSEMBLY).stat().st_size)
        w.call("close_document")
    started = time.time()
    doc = w.call("open_document", path=str(converted), _timeout=1800.0)
    secs = time.time() - started
    _check(f"the converted document reopens in {secs:.0f}s (< 120s) and remembers "
           "it was imported",
           secs < 120.0 and str(doc.get("imported_from", "")).lower().endswith(".step"),
           str({k: v for k, v in doc.items() if k != "objects"})[:300])
    asm = w.call("register_handle", object=HEAVY_ROOT)["handle"]
    bb = w.call("bounding_box", handle=asm, _timeout=1800.0)
    _check("envelope 459.6 x 668.3 x 300.0 mm",
           all(abs(a - b) < 0.1 for a, b in zip(bb["size"], (459.642, 668.325, 299.996))),
           str(bb["size"]))
    mass = w.call("mass_properties", handle=asm, _timeout=3600.0)
    _check("solid volume 7.434e6 mm^3 (the chassis halves dominate)",
           abs(mass["volume_mm3"] - 7434043.7) < 1.0, str(mass["volume_mm3"]))
    bom = w.call("bom_extract", assembly=asm, _timeout=3600.0)
    # summed over rows, not over names: distinct geometries can share a label
    total = sum(r["count"] for r in bom)
    _check(f"BOM: {total} instances collapse to {len(bom)} distinct parts (< 1000)",
           total == 7060 and len(bom) < 1000, f"{total} in {len(bom)} rows")
    _check("BOM: the commonest part is the 0402 resistor, 2,028 of them",
           bom[0]["count"] == 2028 and "0402" in bom[0]["part"], str(bom[:2]))
    if os.environ.get("ANKUSDRIVE_OCP_HEAVY") == "2":
        clash = w.call("interference_check", assembly=asm, budget_s=3 * 3600.0,
                       _timeout=8 * 3600.0)
        summary = {k: v for k, v in clash.items() if k != "hits"}
        _check(f"interference_check completes on 7,060 parts in "
               f"{clash['seconds'] / 60:.0f} min (was: never), every pair tested",
               clash["complete"] and clash["pairs_remaining"] == 0
               and clash["untested"] == [] and clash["candidate_pairs"] > 29000,
               str(summary))
        top = clash["hits"][0]
        _check(f"{len(clash['hits'])} overlaps; the largest is the chassis-top gasket, "
               "drawn uncompressed (41,499 mm^3)",
               800 < len(clash["hits"]) < 900
               and abs(top["interference_mm3"] - 41499.05) < 1.0
               and "Gasket" in top.get("a_label", "") + top.get("b_label", ""),
               str(top))
    w.call("close_document")


def main():
    base = _ocp_fixtures.evenstar()
    if base is None or _ocp_fixtures.evenstar(THERMAL) is None:
        _ocp_fixtures.skip("evenstar")
        return 0
    with Worker() as w:
        thermal_bb, soc = test_thermal_model(w, base)
        test_rfsoc_thermal_screen(w, soc)
        w.call("close_document")
        test_detailed_model(w, base, thermal_bb)
        if os.environ.get("ANKUSDRIVE_OCP_HEAVY") in ("1", "2"):
            if _ocp_fixtures.evenstar(ASSEMBLY) is None:
                print("\nSKIP [4]: the 200 MB assembly STEP is not materialised")
            else:
                w.call("close_document")
                test_full_assembly(w, base)
    print(f"\n{_PASS} passed, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
