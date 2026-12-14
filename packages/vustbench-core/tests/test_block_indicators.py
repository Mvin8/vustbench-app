import geopandas as gp
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, box

from vustbench_core import block_indicators as spatial


def test_intersections_and_partial_road_measurements():
    blocks = gp.GeoSeries([box(0, 0, 10, 10), box(10, 0, 20, 10), box(20, 0, 30, 10)],
                          index=["a", "b", "c"], crs=32636)
    parks = gp.GeoSeries([box(-10, 0, 5, 10), box(3, 0, 12, 10)], crs=blocks.crs)
    assert spatial.covered_area(blocks, parks).tolist() == [100, 20, 0]
    assert spatial.covered_area(blocks, parks.iloc[:0]).tolist() == [0, 0, 0]
    roads = gp.GeoDataFrame({"smoothness": ["good", "bad", None], "lit": [None, "no", "yes"]},
                            geometry=[LineString([(0, 1), (12, 1)]), LineString([(10, 2), (18, 2)]),
                                      LineString([(14, 3), (22, 3)])], crs=blocks.crs)
    result = spatial.road_quality(blocks, roads)
    assert result["6.12"].loc[["a", "b"]].tolist() == [100, 20]
    assert pd.isna(result["6.12"]["c"]) and pd.isna(result["7.7"]["a"])
    assert result["7.7"]["b"] == pytest.approx(6 / 14)
    assert result["7.7"]["c"] == 1
    stops = gp.GeoDataFrame({"shelter": ["yes", "no", None], "bench": ["yes"]*3, "bin": ["yes"]*3},
                            geometry=[Point(10, 4), Point(5, 1), Point(15, 2)], crs=blocks.crs)
    equipment = spatial.stop_equipment(stops, blocks)
    assert equipment["a"] == .5 and pd.isna(equipment["b"])


def test_housing_uses_city_threshold_and_known_population():
    units = pd.DataFrame({"population": [1, 3, 5, 0], "living_area": [30, 30, None, 1]})
    shares = spatial.housing_share(units, 20, pd.Series(["a", "a", "a", "b"]))
    assert shares["a"] == 25 and pd.isna(shares["b"])


def test_overlap_counted_once_without_editing_boundaries():
    shapes = gp.GeoSeries([box(0, 0, 10, 10), box(5, 0, 15, 10)], index=["a", "b"], crs=32636)
    owned = spatial.exclusive_areas(shapes, pd.Series({"a": False, "b": True}))
    assert owned.area.to_dict() == {"a": 50, "b": 100}
    assert shapes.area.to_dict() == {"a": 100, "b": 100}
