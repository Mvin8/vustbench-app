import geopandas as gp
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

from vustbench_core import city_estimates as est


def areas(*ranges):
    return gp.GeoDataFrame(geometry=[box(a * 1000, 0, b * 1000, 1000) for a, b in ranges], crs=32636)


def test_urban_footprint_and_redevelopment():
    blocks = areas((0, 6), (0, 6), (5, 10))
    original = blocks.copy()
    contour, built, free, values = est.footprint(blocks, pd.Series([True, True, False]))
    assert [values[k]["value"] for k in ("1.2", "1.5", "1.6")] == [60, 4, 6]
    assert built.area + free.area == contour.area
    assert blocks.equals(original)
    mixed = blocks.copy()
    mixed.at[1, "geometry"] = Point(0, 0)
    assert est.footprint(mixed, pd.Series([True, False, False]))[3]["1.2"]["value"] == 60
    zones = areas((4, 7)).assign(functional_zone="r")
    with pytest.raises(ValueError):
        est.classify_zones(zones, {})
    with pytest.raises(ValueError):
        est.classify_zones(zones.iloc[:0], {})
    result = est.potential(est.classify_zones(zones, {"r": "BUSINESS"}), built, free)
    assert [r["value"] for r in result.values()] == [1, 2]
    assert "ограничения" in result["1.4"]["details"]["basis"]
    with pytest.raises(ValueError):
        est.footprint(areas((0, 0)), pd.Series([False]))


def test_environment():
    contour = box(0, 0, 10000, 1000)
    assert est.parks(contour, areas((-1, 3), (2, 4)))["value"] == 4
    assert est.parks(contour, areas((12, 14)))["value"] == 0
    zones = areas((0, 0.4)).assign(land_use="INDUSTRIAL")
    assert est.pressure(contour, zones, areas((0.3, 0.5)))["value"] == 5
    with pytest.raises(ValueError):
        est.parks(contour, areas())
    with pytest.raises(ValueError):
        est.polygons(gp.GeoSeries([Point(0, 0)]))


def test_intermodal():
    mat = np.array([[999, 10, np.inf], [5, 999, 25], [2, 3, 999]])
    area = pd.Series([1, 1, 3])
    pop = pd.Series([10, 10, 5])
    board = pd.Series([True, True, False])
    out = est.connectivity(mat, area, pop, board, 25)
    assert out["value"] == 15
    assert out["details"]["population_share"] == 0.8
    assert out["details"]["area_share"] == 0.625
    assert est.connectivity(mat, area, pd.Series([30, 10, 0]), board, 40)["value"] == 12.5
    with pytest.raises(ValueError):
        est.connectivity(mat, area, pop, ~board & False, 25)
    with pytest.raises(ValueError):
        est.connectivity(mat, area, pop, board.iloc[::-1], 25)


def test_housing():
    homes = pd.DataFrame(dict(population=[2, 5, 3, 0, 1], living_area=[20, 100, 120, 22, np.nan],
                              estimated_living_area_count=[0, 1, 0, 0, 0]))
    result = est.housing(homes)
    assert result["value"] == 80
    assert result["details"]["threshold"] == 20
    assert result["details"]["estimated_count"] == result["details"]["excluded_population"] == 1
    assert est.housing(homes, 35)["value"] == 30
    with pytest.raises(ValueError):
        est.housing(homes.tail(2))
