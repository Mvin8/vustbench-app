import geopandas as gpd
import pytest
from shapely.geometry import Point, MultiPolygon, box, mapping
from vustbench_core.generation import check_placement, generation_rules


def test_service_placement():
    blocks = gpd.GeoDataFrame(geometry=[box(0, 0, 3, 1)], crs=4326)
    zones = gpd.GeoDataFrame({"functional_zone": ["Т3Ж1", "ТД2", "ТП1"]},
                             geometry=[box(i, 0, i+1, 1) for i in range(3)], crs=4326)
    rules = {"Т3Ж1": "RESIDENTIAL", "ТД2": "Business", "ТП1": "INDUSTRIAL"}
    norms = {"school": {"land_use": ["residential", "business"]}}
    spec = generation_rules(blocks, zones, rules, norms)

    def verify(g):
        check_placement({"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": mapping(g), "properties": {"service_type": "school"}}]}, spec)

    for g in (Point(.5, .5), Point(1, .5), Point(1.5, .5), box(1, 0, 2, 1)):
        verify(g)
    for g in (Point(2, .5), Point(2.5, .5), box(.5, .2, 2.01, .5),
              MultiPolygon([box(.5, .3, 1, .5), box(2.5, .1, 2.6, .3)])):
        with pytest.raises(ValueError, match="ТП1"):
            verify(g)
    spec = generation_rules(blocks, zones.iloc[:2], {}, norms)
    for x in (.5, 2.5):
        with pytest.raises(ValueError, match="недостаточно"):
            verify(Point(x, .5))
