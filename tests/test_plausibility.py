"""The magnitude bands every solver tool shares (ankusdrive_analysis.plausibility): wide enough for
each material AnkusDrive ships, narrow enough for the unit slips they are there for. Pure Python.

Run:  python3 tests/test_plausibility.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages" / "ankusdrive-analysis" / "src"))
from ankusdrive_analysis import materials, plausibility as P  # noqa: E402

CARD_BANDS = {"youngs_mpa": "youngs_mpa", "yield_mpa": "strength_mpa", "uts_mpa": "strength_mpa",
              "density_kg_m3": "density_kg_m3", "thermal_conductivity_w_mk": "conductivity_w_mk",
              "specific_heat_j_kgk": "specific_heat_j_kgk", "cte_per_k": "cte_per_k",
              "refractive_index": "refractive_index", "electrical_conductivity_s_m": "metal_conductivity_s_m"}


def _cards():
    names = materials.list_materials()["materials"]
    return [materials.get(n["name"] if isinstance(n, dict) else n) for n in names]


def test_every_material_card_is_in_band():
    n = 0
    for card in _cards():
        for accessor, quantity in CARD_BANDS.items():
            value = materials.numeric(card, accessor)
            n += value is not None
            assert P.outside(quantity, value) is None, (card["name"], P.outside(quantity, value))
    assert n > 700, n
    print(f"    {n} values")


def test_cards_in_other_units_read_the_same():
    """These cards are written in GPa, in µm/m/K and in kJ/kg/K."""
    for name, accessor, want in (("Copper Generic", "youngs_mpa", 119e3), ("Aluminum Generic", "cte_per_k", 23.1e-6),
                                 ("Graphite", "specific_heat_j_kgk", 720), ("Graphite", "youngs_mpa", 11700),
                                 ("AL6061-T6", "youngs_mpa", 68900), ("AL6061-T6", "youngs_gpa", 68.9)):
        got = materials.numeric(materials.get(name), accessor)
        assert abs(got / want - 1) < 1e-9, (name, accessor, got)


def test_unit_slips_are_out_of_band():
    for quantity, right, factors in (("youngs_mpa", 210e3, (1e-9, 1e3, 1e6)), ("strength_mpa", 350, (1e-6, 1e6)),
                                     ("density_kg_m3", 7850, (1e-6, 1e3)), ("bulk_density_kg_m3", 1400, (1e-3, 1e3)),
                                     ("cte_per_k", 8e-5, (1e6,)), ("specific_heat_j_kgk", 480, (1e-3,)),
                                     ("metal_conductivity_s_m", 5.8e7, (1e-7, 1e-6, 1e2)), ("shear_modulus_mpa", 79.3e3, (1e6,)),
                                     ("hardness_mpa", 2000, (1e-4, 1e6)), ("fracture_toughness_mpa_sqrt_m", 50, (31.6, 1e6)),
                                     ("bore_mm", 13, (1e4,)), ("flow_pressure_pa", 6.5e8, (1e3,)),
                                     ("relative_permittivity", 1, (8.854e-12,)), ("refractive_index", 1.5, (1 / 3, 4)),
                                     ("film_coefficient_w_m2k", 10, (1e6,)), ("film_coefficient_w_m2k", 1e5, (10,)),
                                     ("thermal_diffusivity_m2_s", 1.3e-5, (1e6,)), ("current_density_a_mm2", 5, (1e4,)),
                                     ("flux_density_t", 1.5, (1e3,)), ("steady_flux_density_t", 0.1, (1e3,)), ("steady_flux_density_t", 45, (100,)),
                                     ("temperature_c", 25, (-12, 1e3)),
                                     ("electric_field_v_m", 3e6, (1e6,)), ("relative_permeability", 100, (1.257e-6, 1e6)),
                                     ("conductor_frequency_hz", 1e10, (1e9,)), ("size_mm", 10, (1e-9, 1e9)),
                                     ("thermal_resistance_m2k_w", 1e-5, (1e10,)), ("expansion_per_k", 2.1e-4, (1e6,)),
                                     ("heat_per_volume_j_m3k", 3.8e6, (1e-9, 10))):
        assert P.outside(quantity, right) is None, (quantity, right)
        for f in factors:
            why = P.outside(quantity, right * f, "arg")
            assert why and why.startswith("arg = ") and "unit" in why, (quantity, right * f, why)
    # real materials at the ends: molten gold, Toray T1200 fibre, pure diamond, ALLVAR alloy 30, lead telluride, melamine foam
    for quantity, real in (("fluid_density_kg_m3", 17300), ("strength_mpa", 8000), ("conductivity_w_mk", 3320), ("cte_per_k", -3e-5),
                           ("refractive_index", 5.9), ("density_kg_m3", 6)):
        assert P.outside(quantity, real) is None, (quantity, real)
    # steel in g/cm3 is that foam's density: only its stiffness tells
    assert "7.85 g/cm3" in P.feather(7.85) and "not physical" in P.feather(7.85, "density_kg_m3", 210000.0)
    assert P.feather(9, youngs_mpa=0.1) is None and P.feather(30) is None and P.feather(None) is None
    assert P.outside("youngs_mpa", None) is None and P.outside("youngs_mpa", float("nan"))
    try:
        P.require("refractive_index", 0.5, "n_refractive")
    except ValueError as e:
        assert "n_refractive = 0.5" in str(e)
    else:
        raise AssertionError("0.5 was let through")


def test_positive():
    P.positive(a=1, b=None, c=1e-30)
    for bad in (0, -1, float("nan"), float("inf")):
        try:
            P.positive(a=1, load_n=bad)
        except ValueError as e:
            assert "load_n must be > 0" in str(e)
        else:
            raise AssertionError(f"{bad} was let through")


def test_limit():
    for good, smallest in ((0, 0.01), (0.01, 0.01), (0.8, 0.01), (0.001, 0.0)):
        P.limit("wall", good, smallest)
    for bad in (-1, float("nan"), float("inf"), 0.0008):
        try:
            P.limit("wall", bad, 0.01)
        except ValueError as e:
            assert "wall" in str(e), e
        else:
            raise AssertionError(f"a limit of {bad}")


def test_fluids():
    for mu, rho in ((1.002e-3, 998.2), (1.81e-5, 1.204), (1.41, 1261), (0.29, 891), (1.55e-3, 13550), (3.4e-5, .3),
                    (8.8e-6, .084), (1.9e-5, .166), (6.7e-5, 700), (1.3e-4, 1200), (5e4, 1400),
                    (1.3e-5, 71), (3e-6, 125), (3e-5, 299), (2.7e-5, 344)):
        assert P.fluid(mu, rho) == [], (mu, rho)     # water, air, glycerin, oil, mercury, hot gas, H2, He, CO2, R134a, a melt; liquid H2, liquid He, CO2 at 90 bar, argon at 200
    assert P.fluid(0.05, 100, mixture=True) == [] and P.fluid(0.05, 1.2, mixture=True) and P.fluid(0.05, 100)   # a foam
    for mu, rho in ((1.002e-3, 1.0), (1.002e-3, 62.4), (1.0e-6, 998), (1.8e-5, 998), (1.0e-3, 9.98e5), (1.002e-9, 998), (float("nan"), 998)):
        assert len(P.fluid(mu, rho)) == 1, (mu, rho)


def test_mach_and_contradictions():
    assert P.compressible(200, 1.2).startswith("Mach 0.58") and P.compressible(-200, 1.2)
    assert P.compressible(100, 1.2) is None and P.compressible(200, 998) is None
    assert P.compressible(200, 115) and P.compressible(200, 300) is None              # nitrogen at 100 bar
    assert P.far_from("k", 3.98, 398, "Copper") and P.far_from("k", 350, 398, "Copper") is None
    for ref, slip, real in ((7850, 790, 6400), (2.7, 27, 2.8), (205000, 21000, 100000), (29, 290, 40), (2400, 240, 400), (2000, 200, 16800)):
        assert P.far_from("x", slip, ref, "it") and P.far_from("x", real, ref, "it") is None, ref    # a digit lost; aerated concrete, nylon with glass
    assert P.far_from("k", None, 398, "Copper") is None and P.far_from("k", 5, None, "Copper") is None


def test_solids():
    # beside magnesium and the metals: filled rubber and bronze-filled PTFE are as dense and soft, gold and tungsten carbide stiffer
    for e, rho in ((210e3, 7850), (800, 3900), (1400, 3900), (10, 3700), (500, 2200), (5, 9000), (580e3, 15600)):
        assert P.solid("it", e, rho) == [], (e, rho, P.solid("it", e, rho))
    for e, rho in ((210, 7850), (380, 3900), (110, 4500), (70, 2700), (450, 3200), (460, 2520), (411, 19300), (700, 15600)):
        assert "nothing as dense" in P.solid("it", e, rho)[0] and "filled" in P.solid("it", e, rho)[0], (e, rho)
    # polyethylene fibre sold and in the laboratory, carbon fibres, beryllium, diamond, boron carbide, balsa, spruce, honeycomb, aluminium foam;
    # as solids of their stiffness and weight: a carbon-fibre tube and two sandwich panels, an aluminium tube and panel
    for e, rho in ((170e3, 970), (264e3, 970), (590e3, 1940), (965e3, 2200), (287e3, 1844), (1220e3, 3515), (460e3, 2520), (6e3, 160), (14e3, 400),
                   (2.4e3, 130), (5e3, 270), (46.4e3, 294), (59e3, 300), (9.4e3, 78), (24e3, 510), (17.4e3, 318)):
        assert P.solid("it", e, rho) == [], (e, rho, P.solid("it", e, rho))
    # a digit lost, and lb/ft3: steel, aluminium, titanium, magnesium, glass, molybdenum, tungsten
    for e, rho in ((210e3, 785), (210e3, 790), (205e3, 490), (69e3, 270), (114e3, 443), (45e3, 174), (70e3, 250), (329e3, 1022), (400e3, 1204)):
        assert "sound would run" in P.solid("it", e, rho)[0] and P.solid("it", e, rho, weighs=False) == [], (e, rho)
    assert P.solid("it", 210e3, 0.0) == []                  # nobody gave one


def test_undecided():
    assert P.undecided({"valid_range_ok": True, "warnings": []}, None) == {"valid_range_ok": True, "warnings": []}
    assert P.undecided({"valid_range_ok": True, "warnings": ["a"]}, "b") == {"valid_range_ok": None, "warnings": ["a", "b"]}
    assert P.disown({"valid_range_ok": None}, [])["valid_range_ok"] is None and P.disown({"valid_range_ok": None}, ["c"])["valid_range_ok"] is False
    assert P.undecided({"valid_range_ok": False}, "b") == {"valid_range_ok": False, "warnings": ["b"]}


def test_disown():
    assert P.disown({"x": 1}, [None]) == {"x": 1, "warnings": [], "valid_range_ok": True}
    assert P.disown({"valid_range_ok": False}, []) == {"valid_range_ok": False, "warnings": []}
    assert P.disown({"valid_range_ok": None}, [])["valid_range_ok"] is None and P.disown({"valid_range_ok": None}, ["b"])["valid_range_ok"] is False
    assert P.disown({"pass": None}, ["b"])["pass"] is None        # nobody gave a limit, so none was missed
    assert P.disown({"pass": True, "warnings": ["a"]}, ["b", None]) == {
        "pass": False, "warnings": ["a", "b"], "valid_range_ok": False}
    assert P.disown({"gated": True}, ["b"]) == {"gated": False, "warnings": ["b"]}
    assert P.disown({"gated": True, "trust": {"trusted": True, "reasons": ["a"]}}, ["b"]) == {
        "gated": False, "trust": {"trusted": False, "reasons": ["a", "b"]}}


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:                      # noqa: BLE001 - report each test
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(bool(failed))
