"""FDM slice estimate — first-order print time / filament / mass from geometry.

Pure-Python, FreeCAD-free. Simulation family 9 (Design for X / slicing,
``docs/SIMULATION_TOOLS.md``): a standalone *analytic* estimator for an FDM
print. Feed it an explicit volume + bounding box (from ``mass_properties`` or a
hand number) plus a filament material and it returns deposited mass, filament
weight, layer count and a print-time estimate that drops into a DfM/cost gate.

Two tiers live here:

* the closed-form first-order estimate (:func:`slice_estimate`) — the FreeCAD-free
  standalone that needs no slicer installed; and
* the **external-CLI upgrade** (the Sprint 4 follow-on): :func:`slicer_cmd` builds
  a headless PrusaSlicer invocation on an exported STL — real perimeters, infill
  patterns, supports, travel/acceleration — and :func:`parse_gcode_stats` reads the
  sliced G-code's footer (filament used, estimated print time, the echoed config)
  plus the layer-change markers. The CLI runs behind the ``prusaslicer`` solver
  registration with the standard graceful degradation; the parser is pure-Python
  and testable on synthetic G-code text. CLI quirk handled here: PrusaSlicer's
  default fill pattern REJECTS 100 % density ("not supposed to work at 100%"), so
  full infill switches to ``rectilinear``. Validated live: a 20 mm cube at 100 %
  infill slices to 8.06 cm³ vs the exact 8.00 cm³ (the excess is the skirt).

Filament density is read from the Materials DB
(``ankusdrive_analysis.materials``) by name, with an explicit ``density_g_cc``
override and a documented fallback; an unknown material with no override raises
ValueError (no silent default).

Volumes are mm³, lengths mm, masses grams, speeds mm/s — matching the rest of
``analysis/``. See ``docs/SIMULATION_EXAMPLES.md`` §9 for the worked toy.
"""
from __future__ import annotations

import math

from . import materials, plausibility


# --- shared helper ------------------------------------------------------------

def _mat_value(material: str | None, accessor: str):
    """Pull a canonical numeric (e.g. 'density_g_cc') from the Materials DB, or
    None if the material/property is unknown. Never raises on a missing material."""
    if not material:
        return None
    try:
        card = materials.get(material)
    except materials.MaterialNotFound:
        return None
    try:
        return materials.numeric(card, accessor)
    except KeyError:
        return None


def density_doubt(material: str | None, density_g_cc: float | None) -> str | None:
    """Why this is no density, or not that of the ``material`` named beside it. None if it is, or either is not given."""
    if density_g_cc is None:
        return None
    what = "density_g_cc (in kg/m3)"
    return plausibility.outside("density_kg_m3", density_g_cc * 1e3, what) or plausibility.feather(density_g_cc * 1e3, what, 1e3) or plausibility.far_from(
        "density_g_cc", density_g_cc, _mat_value(material, "density_g_cc"), str(material), "g/cm3")


# --- FDM slice estimate -------------------------------------------------------

def slice_estimate(
    volume_mm3: float,
    bbox_mm: list,
    material: str | None = None,
    infill_fraction: float = 1.0,
    layer_height_mm: float = 0.2,
    wall_fraction: float = 0.35,
    print_speed_mm_s: float = 50.0,
    nozzle_mm: float = 0.4,
    filament_dia_mm: float = 1.75,
    density_g_cc: float | None = None,
    area_mm2: float | None = None,
) -> dict:
    """First-order FDM slice estimate: deposited mass, filament, layers, time.

    `bbox_mm` is the part's axis-aligned bounding box [x, y, z] in mm; build
    height is bbox_mm[2]. Filament density is read from the Materials DB
    (`density_g_cc` canonical) by name (PLA if none is given), or taken from the explicit `density_g_cc`
    override; an unknown material with no override raises ValueError.

    Solid mass is the part filled 100%::

        mass_g = volume_mm3 * 1e-3 * density_g_cc          (mm^3 -> cm^3 is *1e-3)

    The deposited volume scales the solid volume by the perimeter walls (always
    solid) plus the infilled interior::

        deposited_volume_mm3 = volume_mm3 * (wall_fraction
                                             + infill_fraction*(1 - wall_fraction))
        filament_g           = deposited_volume_mm3 * 1e-3 * density_g_cc

    At infill_fraction=1.0 the bracket is 1.0, so deposited == solid and
    filament_g == mass_g (a solid print weighs its density·volume). Lower infill
    deposits strictly less filament.

    Layers and time::

        layer_count      = ceil(bbox_mm[2] / layer_height_mm)
        volumetric_flow  = nozzle_mm * layer_height_mm * print_speed_mm_s  (mm^3/s)
        print_time_min   = deposited_volume_mm3 / volumetric_flow / 60

    **Pass the part's surface ``area_mm2``** (mass_properties gives it) and the
    solid share is computed instead of guessed: a shell three perimeters thick over the
    whole surface, ``min(volume, area · 3 · 1.125 · nozzle)``, printed at 0.6 of
    ``print_speed_mm_s`` and the infill at 1.6 of it, as slicer profiles do. That is
    usually within 35 % of PrusaSlicer (65 % on a wide flat slab); ``wall_fraction`` alone is
    half or double for anything thin-walled, and says so (``band_pct`` 100).

    A finer layer_height raises layer_count and (with flow ∝ layer_height) the
    print time, monotonically.

    Returns {mass_g, filament_g, deposited_volume_mm3, layer_count,
    print_time_min, infill_fraction, fidelity, band_pct, warnings, valid_range_ok};
    the last is false when volume, box, area, nozzle, filament and density cannot belong to one print."""
    plausibility.positive(layer_height_mm=layer_height_mm, nozzle_mm=nozzle_mm, print_speed_mm_s=print_speed_mm_s,
                          area_mm2=area_mm2, filament_dia_mm=filament_dia_mm)
    if not 0.0 <= volume_mm3 < math.inf:
        raise ValueError("volume_mm3 must be >= 0")
    if not bbox_mm or len(bbox_mm) < 3:
        raise ValueError("bbox_mm must be [x, y, z] in mm")
    for side in bbox_mm[:3]:
        plausibility.positive(bbox_mm=side)
    why = []
    if volume_mm3 > 1.01 * bbox_mm[0] * bbox_mm[1] * bbox_mm[2]:
        why.append(f"a part of {volume_mm3:.4g} mm3 does not fit in its own bounding box, {bbox_mm} mm: check that both are in mm")
    if area_mm2 is not None:
        # a sphere has the least surface for its volume
        if area_mm2 ** 3 < 0.97 * 36.0 * math.pi * volume_mm3 ** 2:
            why.append(f"area_mm2 = {area_mm2:.4g} cannot enclose {volume_mm3:.4g} mm3: check that both are in mm")
        elif 0.0 < 2.0 * volume_mm3 / area_mm2 < 0.01:
            why.append(f"{volume_mm3:.4g} mm3 behind {area_mm2:.4g} mm2 of surface is a wall of "
                       f"{2000.0 * volume_mm3 / area_mm2:.2g} um: check that volume_mm3 is mm3, not cm3")
    if layer_height_mm < 0.01 or nozzle_mm > 25.0 or max(bbox_mm[:3]) > 20000.0:
        why.append(f"layers of {layer_height_mm:g} mm from a {nozzle_mm:g} mm nozzle over {bbox_mm} mm are no filament print: "
                   "check that each is in mm (0.2 and 0.4 usually)")
    elif layer_height_mm > nozzle_mm:
        why.append(f"layer_height_mm = {layer_height_mm:g} is more than the {nozzle_mm:g} mm nozzle, so the layers do not touch: it "
                   "is mm, 0.2 usually")
    if not 0.1 <= print_speed_mm_s <= 2000.0:       # the fastest hobby machines reach 1000
        why.append(f"print_speed_mm_s = {print_speed_mm_s:g} is no print speed: it is mm/s, not mm/min or m/s, 50 to 300 usually")
    if not (0.0 <= wall_fraction <= 1.0):
        raise ValueError("wall_fraction must be in [0, 1]")
    if not (0.0 <= infill_fraction <= 1.0):
        raise ValueError("infill_fraction must be in [0, 1]")

    if density_g_cc is not None and (plausibility.outside("density_kg_m3", density_g_cc * 1e3) or plausibility.feather(density_g_cc * 1e3)):
        raise ValueError(f"density_g_cc = {density_g_cc:g} is no filament's density: PLA is 1.24 g/cm3, metal-filled ones up "
                         "to 8. Check the unit: 1240 kg/m3 is 1.24")
    why.append(density_doubt(material, density_g_cc))
    if not 1.0 <= filament_dia_mm <= 4.0:
        why.append(f"filament_dia_mm = {filament_dia_mm:g} is no filament's: they are 1.75 or 2.85 mm")
    material = material or "PLA"
    rho = density_g_cc if density_g_cc is not None else _mat_value(material, "density_g_cc")
    if not rho:
        # Both exits, or the instruction is unfollowable (#264, the sibling of #238):
        # the override, AND a real card — 'polymer' is a CATEGORY and 'nylon' is one
        # hop from a card, and neither is something the caller can guess from
        # "pass density_g_cc".
        raise ValueError(
            f"no density for {material!r} — pass density_g_cc, "
            + materials.exit_hint(material, "density_g_cc")
        )

    # solid (100%-fill) mass: density * volume.
    mass_g = volume_mm3 * 1e-3 * rho

    # deposited material: solid perimeter walls + infilled interior.
    warnings = []
    if area_mm2 is not None:
        shell = min(volume_mm3, area_mm2 * 3 * 1.125 * nozzle_mm)
    else:
        shell = volume_mm3 * wall_fraction
        if infill_fraction < 1.0:
            warnings.append(
                f"the solid shell is taken as {wall_fraction:.0%} of the volume, which is "
                "half the truth for a thin-walled part; pass area_mm2, or run "
                "slice_gcode_submit")
    infill = infill_fraction * (volume_mm3 - shell)
    deposited_volume_mm3 = shell + infill
    filament_g = deposited_volume_mm3 * 1e-3 * rho

    layer_count = math.ceil(bbox_mm[2] / layer_height_mm)

    # volumetric throughput at the nozzle -> deposition time.
    volumetric_flow = nozzle_mm * layer_height_mm * print_speed_mm_s
    paced = shell / 0.6 + infill / 1.6 if area_mm2 is not None else deposited_volume_mm3
    print_time_min = (paced / volumetric_flow / 60.0
                      if volumetric_flow > 0 else float("inf"))

    return plausibility.disown({
        "mass_g": round(mass_g, 3),
        "filament_g": round(filament_g, 3),
        "deposited_volume_mm3": round(deposited_volume_mm3, 2),
        "layer_count": layer_count,
        "print_time_min": (round(print_time_min, 2)
                           if math.isfinite(print_time_min) else None),
        "infill_fraction": infill_fraction,
        "fidelity": "correlation",
        "band_pct": 65.0 if area_mm2 is not None else 100.0,
        "warnings": warnings,
    }, why)


# --- external-CLI upgrade (Sprint 4 follow-on): PrusaSlicer on a real STL ------

def slicer_cmd(
    stl_path: str,
    gcode_path: str,
    *,
    layer_height_mm: float = 0.2,
    infill_fraction: float = 0.2,
    supports: bool = False,
    extra_args: list | None = None,
) -> list:
    """The headless PrusaSlicer argv slicing ``stl_path`` into ``gcode_path``.

    ``--export-gcode`` with ``--layer-height`` and ``--fill-density`` (percent);
    ``supports`` adds ``--support-material``. PrusaSlicer's default fill pattern
    refuses 100 % density, so ``infill_fraction >= 0.99`` switches the pattern to
    ``rectilinear`` (which supports it). ``extra_args`` append verbatim (e.g.
    ``--filament-diameter``). The binary name is NOT included — the worker prepends
    the resolved ``prusaslicer`` solver path. Raises ValueError on bad inputs."""
    if not stl_path or not gcode_path:
        raise ValueError("stl_path and gcode_path are required")
    if layer_height_mm <= 0:
        raise ValueError("layer_height_mm must be > 0")
    if not 0.0 < infill_fraction <= 1.0:
        raise ValueError("infill_fraction must be in (0, 1]")
    argv = ["--export-gcode", "--output", gcode_path,
            "--layer-height", f"{layer_height_mm:g}",
            "--fill-density", f"{round(infill_fraction * 100)}%"]
    if infill_fraction >= 0.99:
        argv += ["--fill-pattern", "rectilinear"]
    if supports:
        argv.append("--support-material")
    argv += [str(a) for a in (extra_args or [])]
    argv.append(stl_path)
    return argv


def parse_gcode_time(text: str) -> int:
    """PrusaSlicer's footer duration ('19m 21s', '1h 2m 3s', '2d 1h …') in
    seconds. Raises ValueError when no d/h/m/s token parses."""
    import re
    total, found = 0, False
    for value, unit in re.findall(r"(\d+)\s*([dhms])", text):
        total += int(value) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
        found = True
    if not found:
        raise ValueError(f"unparseable duration {text!r}")
    return total


def slicer_warnings(log: str) -> list:
    """The slicer's own ``print warning:`` blocks, one string each: the lines up to the
    next progress step ('89 => ...')."""
    import re
    blocks = re.findall(r"^print warning:\s*(.*?)(?=^\d+ =>|^Slicing result|\Z)", log,
                        re.M | re.S)
    return [" ".join(b.split()) for b in blocks]


def _walk_moves(gcode_text):
    """(support filament mm, lowest and highest [x, y, z] printed) over the extruding
    moves, for absolute (M82) and relative (M83) extrusion."""
    kind, relative, last_e = "", False, 0.0
    at, lo, hi, support = [None] * 3, None, None, 0.0
    for line in gcode_text.splitlines():
        if line.startswith(";TYPE:"):
            kind = line[6:]
        elif line.startswith("M83"):
            relative = True
        elif line.startswith("M82"):
            relative = False
        elif line.startswith("G92") and "E" in line:
            last_e = float(line.split("E", 1)[1].split()[0])
        elif line.startswith("G1 "):
            word = {w[0]: float(w[1:]) for w in line.split(";", 1)[0].split()[1:]
                    if w[0] in "XYZE"}
            for i, axis in enumerate("XYZ"):
                at[i] = word.get(axis, at[i])
            if "E" in word:
                fed = word["E"] if relative else word["E"] - last_e
                last_e = word["E"]
                if fed > 0 and ("X" in word or "Y" in word) and None not in at:
                    if kind.startswith("Support"):
                        support += fed
                    if kind != "Custom":
                        lo = list(map(min, lo, at)) if lo else list(at)
                        hi = list(map(max, hi, at)) if hi else list(at)
    return support, lo, hi


def parse_gcode_stats(gcode_text: str, density_g_cc: float | None = None) -> dict:
    """Statistics of a PrusaSlicer G-code file (pass the TEXT — read the file
    first): the footer's filament length/volume, the estimated print time, the
    layer count (``;LAYER_CHANGE``/``AFTER_LAYER_CHANGE`` markers), and the echoed
    slicing config. PrusaSlicer reports 0 g unless a filament density was
    configured, so ``filament_g`` is recomputed from the volume when
    ``density_g_cc`` is given.

    ``support_cm3`` sums the extrusion under the support ``;TYPE:`` markers.
    ``warnings`` names a print that leaves the profile's bed or height.

    Returns {filament_mm, filament_cm3, filament_g, support_cm3, print_time_s,
    print_time_text, layer_count, printer: {profile, bed_mm, max_height_mm}, warnings,
    config: {layer_height_mm, first_layer_height_mm,
    fill_density_pct, perimeters, nozzle_mm, filament_dia_mm}} (missing footer
    entries are None). Raises ValueError when the text has no filament footer at
    all (not a PrusaSlicer G-code)."""
    import re

    def footer(pattern, cast=float):
        m = re.search(pattern, gcode_text, re.M)
        return cast(m.group(1)) if m else None

    filament_mm = footer(r"^; filament used \[mm\]\s*=\s*([\d.]+)")
    filament_cm3 = footer(r"^; filament used \[cm3\]\s*=\s*([\d.]+)")
    if filament_mm is None and filament_cm3 is None:
        raise ValueError("no '; filament used' footer — not a PrusaSlicer G-code")

    time_m = re.search(r"^; estimated printing time \(normal mode\)\s*=\s*(.+)$",
                       gcode_text, re.M)
    print_time_text = time_m.group(1).strip() if time_m else None
    print_time_s = parse_gcode_time(print_time_text) if print_time_text else None

    layer_count = gcode_text.count(";LAYER_CHANGE")
    if not layer_count:
        layer_count = gcode_text.count("AFTER_LAYER_CHANGE")

    filament_g = footer(r"^; total filament used \[g\]\s*=\s*([\d.]+)")
    if density_g_cc is not None and filament_cm3 is not None:
        filament_g = round(filament_cm3 * density_g_cc, 3)

    config = {
        "layer_height_mm": footer(r"^; layer_height\s*=\s*([\d.]+)"),
        "first_layer_height_mm": footer(r"^; first_layer_height\s*=\s*([\d.]+)"),
        "fill_density_pct": footer(r"^; fill_density\s*=\s*([\d.]+)%"),
        "perimeters": footer(r"^; perimeters\s*=\s*(\d+)", int),
        "nozzle_mm": footer(r"^; nozzle_diameter\s*=\s*([\d.]+)"),
        "filament_dia_mm": footer(r"^; filament_diameter\s*=\s*([\d.]+)"),
    }
    filament_dia = config["filament_dia_mm"] or 1.75
    support_mm, lo, hi = _walk_moves(gcode_text)
    bed_text = re.search(r"^; bed_shape\s*=\s*(.+)$", gcode_text, re.M)
    corners = ([tuple(float(c) for c in p.split("x")) for p in bed_text[1].split(",")]
               if bed_text else [])
    # Only the name of a real profile: with none loaded the slicer uses its defaults.
    name = re.search(r"^; printer_settings_id[ \t]*=[ \t]*(.*)$", gcode_text, re.M)
    printer = {"profile": (name[1].strip() if name else "") or "slicer default",
               "bed_mm": [max(c) - min(c) for c in zip(*corners)] if corners else None,
               "max_height_mm": footer(r"^; max_print_height\s*=\s*([\d.]+)")}
    warnings = []
    if corners and lo and any(
            a < min(c) - 1e-6 or b > max(c) + 1e-6
            for a, b, c in zip(lo, hi, zip(*corners))):
        warnings.append(
            "the print, skirt included, is {:.0f} x {:.0f} mm and does not fit the {:g} x {:g} mm bed of "
            "the {} profile".format(hi[0] - lo[0], hi[1] - lo[1], *printer["bed_mm"],
                                    printer["profile"]))
    if printer["max_height_mm"] and lo and hi[2] > printer["max_height_mm"]:
        warnings.append(f"the print is {hi[2]:.0f} mm tall and the profile stops at "
                        f"{printer['max_height_mm']:g} mm")
    return {
        "filament_mm": filament_mm,
        "filament_cm3": filament_cm3,
        "filament_g": filament_g,
        "support_cm3": round(support_mm * math.pi / 4.0 * filament_dia ** 2 / 1000.0, 3),
        "printer": printer,
        "warnings": warnings,
        "print_time_s": print_time_s,
        "print_time_text": print_time_text,
        "layer_count": layer_count,
        "config": config,
    }
