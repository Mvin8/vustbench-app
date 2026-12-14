import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import GeometryCollection, Point, box

from vustbench_core.city_statistics import block_statistics, city_extent
from vustbench_core.datasets import CityDataset


@pytest.fixture
def city():
    x, y = 500_000, 6_600_000
    blocks = gpd.GeoDataFrame(
        {"id": ["first", "next", "empty"]},
        index=pd.Index(["block:2", "block:1", "block:0"], name="feature_id"),
        geometry=[
            GeometryCollection([box(x, y, x + 100, y + 100), Point(x, y - 10)]),
            box(x + 80, y, x + 280, y + 100),
            box(x + 300, y, x + 400, y + 100),
        ],
        crs=32636,
    )
    # The second building lies in two blocks. The last sits outside the city.
    buildings = gpd.GeoDataFrame(
        {
            "population_balanced": [30, 0, 130, 500],
            "building_area": [100, 300, 400, None],
            "storeys_count": [2, 4, 1, None],
            "is_living": [True, False, True, True],
            "living_area": [150, None, 200, None],
        },
        geometry=[Point(x + dx, y + 50) for dx in (10, 90, 150, 500)],
        crs=blocks.crs,
    )
    return CityDataset(buildings, blocks, list(blocks.total_bounds), {"data_version": "fixture"})


def test_block_and_union_ratios(city, tmp_path):
    source = city.buildings.copy()
    frame, totals = block_statistics(city, tmp_path)
    assert frame.id.equals(city.blocks.id)
    assert frame.crs == city.blocks.crs
    assert frame.geometry.iloc[0].geom_type == "Polygon"
    assert city.blocks.geometry.iloc[0].geom_type == "GeometryCollection"
    pd.testing.assert_frame_equal(city.buildings, source)
    assert frame.population.tolist() == [30, 130, 0]
    assert frame.building_count.tolist() == [2, 1, 0]
    assert frame.population_density.tolist() == pytest.approx([3000, 6500, 0])
    assert frame.building_density.tolist() == pytest.approx([2, 0.5, 0])
    assert frame.gsi.tolist() == pytest.approx([0.04, 0.02, 0])
    assert frame.fsi.tolist() == pytest.approx([0.14, 0.02, 0])
    assert frame.mean_storeys.iloc[0] == 3.5
    assert pd.isna(frame.mean_storeys.iloc[2])
    assert frame.living_area.tolist() == [150, 200, 0]
    assert totals == pytest.approx({
        "area_km2": 0.038, "population": 160, "population_density": 160 / 0.038,
        "building_count": 3, "building_density": 3 / 3.8, "footprint_area": 800,
        "floor_area": 1800, "living_area": 350, "gsi": 800 / 38_000, "fsi": 1800 / 38_000,
        "mean_storeys": 1800 / 800,
    })
    assert city_extent(city, tmp_path).items() <= totals.items()


def test_missing_observation_invalidates_only_dependent_metrics(city, tmp_path):
    city.buildings.loc[1, "storeys_count"] = None
    city.buildings.loc[2, "living_area"] = None
    frame, totals = block_statistics(city, tmp_path)
    first, second = frame.iloc[:2].to_dict("records")
    assert first["gsi"] == pytest.approx(0.04)
    assert first["living_area"] == 150
    assert second["fsi"] == pytest.approx(0.02)
    assert second["mean_storeys"] == 1
    assert pd.isna(second["living_area"])
    assert totals["living_area"] is None
    assert totals["gsi"] == pytest.approx(800 / 38_000)
    for field in ("floor_area", "fsi", "mean_storeys"):
        assert pd.isna(first[field])
        assert totals[field] is None


def test_population_only_and_zero_area_site(city, tmp_path):
    city.buildings = city.buildings[["population_balanced", "geometry"]]
    city.blocks.at["block:0", "geometry"] = Point(500_300, 6_600_000)
    frame, totals = block_statistics(city, tmp_path)
    assert totals["population"] == 160
    assert totals["area_km2"] == pytest.approx(0.028)
    assert totals["population_density"] == pytest.approx(160 / 0.028)
    assert totals["building_count"] == 3
    assert totals["building_density"] == pytest.approx(3 / 2.8)
    assert totals["footprint_area"] is None
    assert totals["living_area"] is None
    assert frame.footprint_area.iloc[-1] == 0
    assert pd.isna(frame.population_density.iloc[-1])
    assert pd.isna(frame.building_density.iloc[-1])
