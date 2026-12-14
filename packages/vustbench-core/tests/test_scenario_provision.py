import geopandas as gpd
from iduedu import UrbanGraph
import pytest
from shapely import LineString, Point

from vustbench_core.scenario_provision import service_provision, support_profiles


@pytest.fixture
def territory():
    coordinates = [(0, 0), (10, 0), (100, 0), (110, 0)]
    points = gpd.GeoDataFrame(geometry=[Point(point) for point in coordinates], crs=3857)
    edges = gpd.GeoDataFrame([
        {"u": start, "v": end, "time_min": minutes, "length_meter": abs(coordinates[start][0] - coordinates[end][0]),
         "oneway": False, "geometry": LineString([coordinates[start], coordinates[end]])}
        for start, end, minutes in [(0, 1, 1), (1, 2, 5), (2, 3, 1)]
    ], crs=3857)
    graph = UrbanGraph(points, edges, is_multigraph=False, is_directed=True,
                       edge_direction_column="oneway", graph_type="walk")
    buildings = points.loc[[0, 2]].assign(population=[10, 90], block_id=["a", "b"])
    return graph, buildings, points.loc[[1, 3]]


def test_scenario_support_uses_territory_totals_before_computing_profile(territory):
    graph, buildings, locations = territory
    services = locations.assign(capacity=[8, 45])
    norms = {key: {"demand": 1000, "accessibility": 2} for key in ("school", "library")}
    model = {
        "model_version": "test-profile",
        "nodes": [
            {"id": "school", "name": "Школы", "operation": "service", "service": "school"},
            {"id": "library", "name": "Библиотеки", "operation": "service", "service": "library"},
            {"id": "group", "name": "Контрольная группа", "operation": "k_sd",
             "dependencies": [{"id": name} for name in ("school", "school", "school", "library")]},
        ],
    }
    block_ids = ["a", "b"]
    totals, blocks, reasons = service_provision(
        buildings, {"school": services, "library": services}, norms, graph, None, block_ids,
    )
    actual, layers = support_profiles(model, ["group"], totals, blocks, block_ids, reasons)
    assert totals["school"] == {"demand": 100, "supplied": 53}
    assert layers["a"]["group"]["value"] == pytest.approx(0.8**2)
    assert layers["b"]["group"]["value"] == pytest.approx(0.5**2)
    assert actual["group"]["value"] == pytest.approx(0.53**2)
    assert actual["group"]["details"][0]["value"] == pytest.approx(0.53)

    totals, blocks, reasons = service_provision(buildings, {"school": services}, norms, graph, None, block_ids)
    partial, _ = support_profiles(model, ["group"], totals, blocks, block_ids, reasons)
    assert partial["group"]["value"] is None
    assert partial["group"]["coverage"] == 0.75
    assert partial["group"]["details"][-1]["reason"] == "Нет полного состава сервисов."


def test_scenario_retains_competition_outside_assessment_contour(territory):
    graph, buildings, locations = territory
    services = {"school": locations.loc[[3]].assign(capacity=10)}
    norms = {"school": {"demand": 1000, "accessibility": 10}}
    both, both_blocks, _ = service_provision(buildings, services, norms, graph, None, ["a", "b"])
    selected, selected_blocks, _ = service_provision(buildings, services, norms, graph, ["a"], ["a"])
    without_neighbor, _, _ = service_provision(buildings.iloc[:1], services, norms, graph, ["a"], ["a"])
    assert both["school"] == {"demand": 100, "supplied": 10}
    assert selected["school"]["demand"] == 10
    assert selected["school"]["supplied"] < without_neighbor["school"]["supplied"]
    assert without_neighbor["school"]["supplied"] == 10
    assert selected_blocks["school"].loc["a"] == both_blocks["school"].loc["a"]
