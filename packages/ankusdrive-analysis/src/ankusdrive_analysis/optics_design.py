"""Sequential lens-design analysis and optimization, backed by optiland (MIT).

FreeCAD-free; optiland is permissively licensed, so it needs no subprocess isolation.
Pure numpy underneath; never touches a display (no ``.draw*()``). The worker handlers ``optics_lens_design`` and
``optics_lens_optimize`` are thin wrappers over ``analyze`` / ``optimize`` here.

A *system* is a JSON-friendly dict::

    {
      "surfaces": [                      # object->image, object plane implicit
        {"radius": 50.0, "thickness": 4.0, "material": "N-BK7", "stop": true},
        {"radius": -50.0, "thickness": 45.0, "material": "air"}
      ],
      "epd": 10.0,                       # entrance-pupil diameter (or "fno")
      "wavelengths_um": [0.5876],        # first is primary
      "field_angles_deg": [0.0],
      "image_solve": true                # solve last gap to paraxial focus
    }

optiland is gated against the analytic thick-lens oracle (lensmaker) so a wrong
build shows up as an EFL deviation, not a silent number.
"""
from __future__ import annotations

import functools
import math

from . import plausibility


def dist_version(dist: str, module=None) -> str:
    """Installed version of distribution ``dist``, read from its metadata. A module's
    ``__version__`` is only the fallback: optiland 0.6.2 ships ``__version__ =
    "0.6.1"``, so the attribute misreports the build that actually ran (#468)."""
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:
        return getattr(module, "__version__", "unknown")


# ---- analytic oracle (no optiland needed) ------------------------------------


def thick_lens_efl(n: float, r1: float, r2: float, t: float) -> float:
    """Effective focal length of a single thick lens in air (lensmaker's
    equation with the thickness term): 1/f = (n-1)[1/R1 - 1/R2 + (n-1)t/(n R1 R2)].
    Sign convention: R>0 if the center of curvature is to the right. Returns +inf
    for a null-power configuration."""
    power = (n - 1.0) * (1.0 / r1 - 1.0 / r2 + (n - 1.0) * t / (n * r1 * r2))
    return math.inf if abs(power) < 1e-15 else 1.0 / power


# ---- optiland builders -------------------------------------------------------


_SURFACE_KEYS = {"radius", "thickness", "material", "stop", "conic"}
_SYSTEM_KEYS = {"surfaces", "epd", "fno", "wavelengths_um", "field_angles_deg", "image_solve"}


@functools.lru_cache(maxsize=64)
def _glass_range(glass: str):
    """(shortest, longest) wavelength in um the catalogue measured this glass at."""
    from optiland.materials import Material
    try:
        data = Material(glass).material_data
    except (ValueError, KeyError) as e:
        raise ValueError(f"glass {glass!r} is not in optiland's catalogue: {e}") from None
    return float(data.get("min_wavelength") or 0.0), float(data.get("max_wavelength") or math.inf)


def _check_glass(glass: str, wavelengths_um) -> None:
    """optiland extrapolates: 550 (nm meant) gives N-BK7 an index of 1.81."""
    low, high = _glass_range(glass)
    for wl in wavelengths_um:
        if not low <= float(wl) <= high:
            raise ValueError(f"no index on file for {glass} at {float(wl):g} um, only {low:g} to {high:g} um "
                             "(wavelengths are in micrometres)")


def _build(system: dict):
    """Construct an optiland ``Optic`` from a system dict. Imported lazily so the
    module stays import-cheap and degrades only at call time."""
    import numpy as np
    from optiland.materials import IdealMaterial
    from optiland.optic import Optic

    surfaces = system.get("surfaces") or []
    if not surfaces:
        raise ValueError("system needs a non-empty 'surfaces' list")
    if unknown := set(system) - _SYSTEM_KEYS:
        raise ValueError(f"unknown system key(s) {sorted(unknown)}; known: {sorted(_SYSTEM_KEYS)}")
    if system.get("epd") is not None and system.get("fno") is not None:
        raise ValueError("give either epd or fno, not both")
    if sum(bool(s.get("stop")) for s in surfaces) != 1:
        raise ValueError("exactly one surface must set 'stop': true")
    wls = system.get("wavelengths_um") or [0.5876]
    fields = system.get("field_angles_deg") or [0.0]
    plausibility.positive(epd=system.get("epd"), fno=system.get("fno"))
    for wl in wls:
        plausibility.positive(wavelengths_um=wl)

    lens = Optic()
    lens.add_surface(index=0, thickness=np.inf)          # object at infinity
    for i, s in enumerate(surfaces, start=1):
        if unknown := set(s) - _SURFACE_KEYS:
            raise ValueError(f"surface {i}: unknown key(s) {sorted(unknown)}; known: {sorted(_SURFACE_KEYS)}")
        radius = float(s.get("radius", math.inf))
        if radius == 0:
            raise ValueError(f"surface {i}: radius 0; leave radius out for a flat surface")
        material = s.get("material", "air")
        if isinstance(material, (int, float)):
            plausibility.require("refractive_index", material, f"surface {i}: the index given as material")
            material = IdealMaterial(n=float(material))
        elif str(material).lower() not in ("air", "mirror"):
            _check_glass(material, wls)
        lens.add_surface(index=i, radius=radius, thickness=float(s.get("thickness", 0.0)),
                         material=material, is_stop=bool(s.get("stop", False)),
                         conic=float(s.get("conic", 0.0)))
    lens.add_surface(index=len(surfaces) + 1)            # image plane

    if system.get("fno") is not None:
        lens.set_aperture(aperture_type="imageFNO", value=float(system["fno"]))
    else:
        epd = system.get("epd")
        lens.set_aperture(aperture_type="EPD", value=10.0 if epd is None else float(epd))
    lens.set_field_type(field_type="angle")
    for fy in fields:
        lens.add_field(y=float(fy))
    for j, wl in enumerate(wls):
        lens.add_wavelength(value=float(wl), is_primary=(j == 0))
    if system.get("image_solve", True):
        lens.image_solve()                               # last gap -> paraxial focus
    return lens, wls, fields


def _spot(lens, field, fields, wls):
    """(n, 2) landing points in mm about their centroid, all wavelengths together, for rays
    spread evenly over the pupil's area. Refuses when rays miss a surface."""
    import numpy as np
    rings, arms = np.meshgrid(np.sqrt((np.arange(12) + 0.5) / 12), np.arange(24) * math.pi / 12)
    px, py = (rings * np.cos(arms)).ravel(), (rings * np.sin(arms)).ravel()
    top = max(abs(f) for f in fields)
    hy = np.full(px.size, field / top if top else 0.0)
    pts = []
    for wl in wls:
        rays = lens.trace_generic(np.zeros(px.size), hy, px, py, float(wl))
        pts.append(np.column_stack([rays.x, rays.y]))
    pts = np.concatenate(pts)
    lost = int((~np.isfinite(pts).all(axis=1)).sum())
    if lost:
        raise ValueError(f"{100 * lost / len(pts):.0f} % of the rays at field {field} deg miss a surface or are "
                         "totally reflected: the aperture is too large for these radii")
    return pts - pts.mean(axis=0)


def _doubts(system: dict, wls, lens, spot: bool) -> list:
    """Why this lens's figures do not hold: colours an index says nothing of, an impossible cone, glass
    of no thickness, or a pupil so narrow that light does not go to the focus in rays."""
    why, fno, epd = [], float(lens.paraxial.FNO()), float(lens.paraxial.EPD())
    fresnel = 250.0 * epd / (abs(fno) * float(wls[0])) if fno else 0.0     # (epd/2)^2 / (wavelength f)
    if fresnel < 1.0 and abs(fno) * epd < 1e3:        # over 1 m it is a weak lens, a spectacle's or a window, whose f holds
        why.append(f"diffraction, not the lens, says where this light goes: a {epd:.3g} mm pupil at f = {abs(fno) * epd:.3g} mm has a "
                   f"Fresnel number of {fresnel:.2g}, and rays hold well above 1. Check the units: radius, thickness and epd are in mm, "
                   "wavelengths_um in um")
    if epd > 1e5:                                     # the largest telescope mirror is 39 m
        why.append(f"a pupil of {epd:.3g} mm is over 100 m wide: no optic is. Check the unit: radius, thickness and epd are in mm")
    way = 1.0                                         # which way light runs: a mirror turns it
    for i, s in enumerate(system["surfaces"][:-1], start=1):     # the last gap may be solved for
        material = str(s.get("material", "air")).lower()
        way = -way if material == "mirror" else way
        if material not in ("air", "mirror", "1", "1.0") and not way * float(s.get("thickness", 0.0)) > 0.0:
            why.append(f"surface {i}: glass {s.get('thickness', 0.0):.3g} mm thick cannot be made: its faces cross. Give a thickness over 0"
                       + ("" if way > 0 else ", negative here, after a mirror"))
    if spot and len({float(w) for w in wls}) > 1 and any(
            isinstance(s.get("material"), (int, float)) and s["material"] != 1 for s in system["surfaces"]):
        why.append("a material given as an index has no dispersion, so the spot over several wavelengths leaves out the "
                   "colour error: name the glass, such as 'N-BK7'")
    if abs(fno) < 0.5:
        why.append(f"f/{abs(fno):.2g} is wider than light allows: a lens in air ends at f/0.5, a cone of 90 degrees to each side. "
                   "Take a smaller epd")
    return why


def _rms(pts) -> float:
    return float((pts ** 2).sum(axis=1).mean() ** 0.5)


def _bfl(lens) -> float:
    """Last vertex to the paraxial focus (optiland counts F2 from the image plane)."""
    z = lens.surface_group.positions.ravel()
    return float(lens.paraxial.F2()) + float(z[-1] - z[-2])


# ---- public API --------------------------------------------------------------


def analyze(system: dict, want_spot: bool = True) -> dict:
    """First-order + (optional) spot analysis of a sequential system.

    Returns {ok, backend:'optiland', optiland_version, efl_mm, bfl_mm, fno,
    rms_spot_um:[per field, every wavelength together], oracle_efl_mm (single-lens
    only), oracle_dev_pct}."""
    import optiland
    lens, wls, fields = _build(system)
    efl = float(lens.paraxial.f2())
    surfaces = system["surfaces"]
    out = {
        "ok": True,
        "backend": "optiland",
        "optiland_version": dist_version("optiland", optiland),
        "efl_mm": round(efl, 6),
        "bfl_mm": round(_bfl(lens), 6),
        "fno": round(float(lens.paraxial.FNO()), 6),
        "n_surfaces": len(surfaces),
    }
    if want_spot:
        out["rms_spot_um"] = [round(1000 * _rms(_spot(lens, f, fields, wls)), 4) for f in fields]

    # Oracle gate: only meaningful for a single lens in air.
    if (len(surfaces) == 2 and surfaces[0].get("material", "air") != "air"
            and surfaces[1].get("material", "air") == "air"):
        n = float(lens.n(wls[0])[1])
        oracle = thick_lens_efl(n, float(surfaces[0].get("radius", math.inf)),
                                float(surfaces[1].get("radius", math.inf)), float(surfaces[0].get("thickness", 0.0)))
        if math.isfinite(oracle):
            out["oracle_efl_mm"] = round(oracle, 6)
            out["oracle_dev_pct"] = round(100.0 * (efl - oracle) / oracle, 6)
    return plausibility.disown(out, _doubts(system, wls, lens, want_spot))


def optimize(system: dict, variables: list, targets: list,
             maxiter: int = 200) -> dict:
    """Least-squares optimization of a sequential system. ``variables`` is a list of
    {type:'radius'|'thickness'|'conic', surface:<1-based int>, min?, max?} (a radius keeps
    the sign of its limits); ``targets`` a list
    of {operand, target, weight?}: 'f2' (or 'efl'), 'bfl', 'fno', 'rms_spot_size' (mm, every
    field and wavelength), or another optiland operand with its own arguments. Every trial
    rebuilds the system, so image_solve keeps it in focus.

    Returns {ok, converged, n_fev, before, after, targets (value reached), surfaces}; ok is
    false when a target is missed by more than 1 % (a spot may be smaller than its target,
    and a spot target of 0 only means as small as it gets)."""
    import numpy as np
    from optiland.optimization.operand.operand import operand_registry
    from scipy.optimize import least_squares

    surfaces = [dict(s) for s in system.get("surfaces") or []]
    _build(system)                                       # a bad system is refused by name
    first = {"efl": "f2", "back_focal_length": "bfl"}
    known = {"f2": lambda o: float(o.paraxial.f2()), "bfl": _bfl, "fno": lambda o: float(o.paraxial.FNO())}
    names = [first.get(t.get("operand", "f2"), t.get("operand", "f2")) for t in targets]
    for name in names:
        if name not in known and name != "rms_spot_size" and operand_registry.get(name) is None:
            raise ValueError(f"unknown operand {name!r}: use f2, bfl, fno, rms_spot_size or an optiland operand")

    for t, name in zip(targets, names, strict=True):
        if "target" not in t and name != "rms_spot_size":
            raise ValueError(f"target {name!r} has no 'target' value")

    x0, lo, hi = [], [], []
    for v in variables:
        if unknown := set(v) - {"type", "surface", "min", "max"}:
            raise ValueError(f"variable: unknown key(s) {sorted(unknown)}; known: type, surface, min, max")
        kind, i = v.get("type", "radius"), int(v["surface"])
        if kind not in ("radius", "thickness", "conic"):
            raise ValueError(f"unknown variable type {kind!r}: use radius, thickness or conic")
        if not 1 <= i <= len(surfaces):
            raise ValueError(f"variable surface {i} is outside 1..{len(surfaces)}")
        if kind == "thickness" and i == len(surfaces) and system.get("image_solve", True):
            raise ValueError("the last thickness is set by image_solve; pass image_solve=false to vary it")
        s, low, high = surfaces[i - 1], v.get("min"), v.get("max")
        if kind == "radius":                             # curvature passes smoothly through flat
            ends = [float(q) for q in (low, high) if q is not None]
            if ends and min(ends) * max(ends) <= 0:
                raise ValueError(f"variable surface {i}: a radius range cannot reach or cross 0")
            if ends and ends[0] < 0:
                low, high = (-np.inf if high is None else 100.0 / high), (0.0 if low is None else 100.0 / low)
            elif ends:
                low, high = (0.0 if high is None else 100.0 / high), (np.inf if low is None else 100.0 / low)
            else:
                low, high = -np.inf, np.inf
            x0.append(100.0 / float(s.get("radius", math.inf)))
        elif kind == "thickness":
            x0.append(float(s.get("thickness", 0.0)) / 10.0)
            low, high = (0.0 if low is None else low / 10.0), (np.inf if high is None else high / 10.0)
        else:
            x0.append(float(s.get("conic", 0.0)))
            low, high = -np.inf if low is None else low, np.inf if high is None else high
        lo.append(low)
        hi.append(high)

    def built(x):
        out = [dict(s) for s in surfaces]
        for v, q in zip(variables, x, strict=True):
            kind = v.get("type", "radius")
            out[int(v["surface"]) - 1][kind] = float(
                {"radius": 100.0 / q if q else math.inf, "thickness": 10.0 * q, "conic": q}[kind])
        return out, *_build({**system, "surfaces": out})

    def value(t, name, lens, wls, fields):
        if name in known:
            return known[name](lens)
        if name == "rms_spot_size":
            return max(_rms(_spot(lens, f, fields, wls)) for f in fields)
        extra = {k: v for k, v in t.items() if k not in ("operand", "target", "weight", "surface")}
        if "surface" in t:
            extra["surface_number"] = int(t["surface"])
        return float(np.ravel(operand_registry.get(name)(optic=lens, **extra))[0])

    def residuals(x):
        _, lens, wls, fields = built(x)
        out = []
        for t, name in zip(targets, names, strict=True):
            w, goal = float(t.get("weight", 1.0)), float(t.get("target", 0.0))
            if name == "rms_spot_size" and goal == 0:    # each ray, a true least-squares sum
                try:
                    out.append(np.concatenate([(p / len(p) ** 0.5).ravel() for p in
                                               (_spot(lens, f, fields, wls) for f in fields)]) * w)
                except ValueError:                       # a trial too steep for its rays
                    out.append(np.full(2 * 288 * len(wls) * len(fields), 10.0 * w))
            else:
                out.append([w * (value(t, name, lens, wls, fields) - goal)])
        return np.clip(np.nan_to_num(np.concatenate(out), nan=1e6), -1e6, 1e6)

    r0 = residuals(x0)
    x0 = np.clip(x0, lo, hi)
    fit = least_squares(residuals, x0, bounds=(lo, hi), max_nfev=int(maxiter), xtol=1e-12, ftol=1e-12)
    best, lens, wls, fields = built(fit.x)
    if system.get("image_solve", True):
        best[-1]["thickness"] = _bfl(lens)
    for s in best:
        s.update({k: round(s[k], 6) for k in ("radius", "thickness", "conic") if k in s})
        if math.isinf(s.get("radius", 0.0)):
            del s["radius"]                              # flat
    reached = [{"operand": name, "target": float(t.get("target", 0.0)),
                "value": round(value(t, name, lens, wls, fields), 6)}
               for t, name in zip(targets, names, strict=True)]
    missed = [r for r in reached if (0 < 1.01 * r["target"] < r["value"] if r["operand"] == "rms_spot_size"
                                     else abs(r["value"] - r["target"]) > 0.01 * max(abs(r["target"]), 1e-3))]
    out = {
        "ok": not missed,
        "backend": "optiland",
        "converged": bool(fit.success) and not missed,
        "n_fev": int(fit.nfev),
        "before": {"efl_mm": round(float(_build(system)[0].paraxial.f2()), 6),
                   "rss": round(float(np.linalg.norm(r0)), 9)},
        "after": {"efl_mm": round(float(lens.paraxial.f2()), 6),
                  "rss": round(float(np.linalg.norm(fit.fun)), 9)},
        "targets": reached,
        "surfaces": best,
    }
    if missed:
        out["reason"] = ("these variables do not reach " + ", ".join(
            f"{r['operand']} = {r['target']:g} (best {r['value']:g})" for r in missed)
            + ": free another radius or thickness, or start closer")
    return plausibility.disown(out, _doubts({"surfaces": best}, wls, lens, "rms_spot_size" in names))


def glass_index(glass: str, wavelength_um: float) -> float:
    """Refractive index of a catalogue glass at one wavelength."""
    from optiland.materials import Material
    _check_glass(glass, [wavelength_um])
    return float(Material(glass).n(wavelength_um).item())


def rayoptics_flat_trace(n1, n2, angles_deg) -> dict:
    """Trace each incidence angle (deg) through a single flat n1→n2 interface with
    rayoptics: {angles_deg: refraction angles, version}. n1 is air-side (the object
    space); rayoptics owns the geometry so this validates Snell against the analytic
    oracle. Imported lazily, once the solver is known to be there."""
    import math as _math

    import numpy as np
    from rayoptics.environment import OpticalModel
    from rayoptics.raytr import raytrace
    from rayoptics.raytr.opticalspec import FieldSpec, PupilSpec, WvlSpec

    opm = OpticalModel(radius_mode=True)
    sm, osp = opm["seq_model"], opm["optical_spec"]
    osp["pupil"] = PupilSpec(osp, key=["object", "epd"], value=2.0)
    osp["fov"] = FieldSpec(osp, key=["object", "angle"], value=[0.0], is_relative=False)
    osp["wvls"] = WvlSpec([("d", 1.0)], ref_wl=0)
    sm.gaps[0].thi = 100.0
    sm.add_surface([1e10, 10.0, n2 / n1, 57.4])      # flat interface, relative index
    sm.add_surface([1e10, 0.0])
    sm.gaps[-1].thi = 10.0
    sm.set_stop()
    opm.update_model()
    wvl = sm.central_wavelength()
    path = list(sm.path(wl=wvl))

    out = []
    for th in angles_deg:
        t = _math.radians(th)
        dir0 = np.array([0.0, _math.sin(t), _math.cos(t)])
        pt0 = np.array([0.0, 0.0, 0.0])
        ray, _opd, _w = raytrace.trace_raw(iter(path), pt0, dir0, wvl)
        after = ray[1][1]
        nrm = float(np.linalg.norm(after))
        out.append(_math.degrees(_math.acos(min(1.0, abs(after[2] / nrm)))))
    import rayoptics
    return {"angles_deg": out, "version": dist_version("rayoptics", rayoptics)}
