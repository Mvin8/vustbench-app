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


def test_batched_routes_preserve_global_allocation_and_zero_costs(territory, monkeypatch):
    from vustbench_core import scenario_network
    from vustbench_core.scenario_provision import provision_totals

    graph, buildings, locations = territory
    services = locations.assign(capacity=[8, 45])
    norm = {"demand": 1000, "accessibility": 2}
    expected, _ = provision_totals(buildings, services, norm, graph)
    matrix = scenario_network.sparse_travel_times(graph, buildings, services, 6)
    monkeypatch.setattr(scenario_network, "ROUTE_BATCH_PAIRS", 1)
    batched = scenario_network.sparse_travel_times(graph, buildings, services, 6)
    assert batched.nnz == matrix.nnz and (batched != matrix).nnz == 0
    same = scenario_network.sparse_travel_times(graph, buildings, buildings, 6)
    assert same.nnz >= 2 and (same.data == 0).sum() == 2
    for rows, cols, costs in [(buildings.index, services.index, matrix),
                              (buildings.index[:1], services.index[:1], matrix[:1, :1])]:
        actual, reason = provision_totals(buildings, services, norm, graph, (costs, rows, cols))
        assert not reason and actual.equals(expected)


def test_walk_check_uses_fixed_population_and_each_service_norm(territory):
    from vustbench_core.scenario_network import walking_access

    graph, homes, services = territory
    before = {"a": services, "b": services}
    after = {"a": services.iloc[:1], "b": services.iloc[:1]}
    norms = {"a": {"accessibility": 2}, "b": {"accessibility": 10}}
    result = walking_access(graph, homes, before, after, norms)
    assert result["baseline"] == 1
    assert result["scenario"] == pytest.approx(.55)
    assert result["loss"] == pytest.approx(.45)
    assert walking_access(graph, homes, after, before, norms)["loss"] == 0
    assert walking_access(graph, homes, before, {"a": None, "b": None}, norms) is None


def test_new_park_overlap_excludes_old_footprints_and_duplicate_parks():
    from shapely import box
    from vustbench_core.scenario_calculation import park_overlap

    def frame(*geometries):
        return gpd.GeoDataFrame(geometry=list(geometries), crs=3857)

    old = frame(box(0, 0, 2, 2))
    new = frame(box(0, 0, 6, 2))
    parks = frame(box(1, 0, 4, 2), box(2, 0, 5, 2))
    area = box(0, 0, 10, 10)
    assert park_overlap(old, new, parks, area, 3857) == {
        "project_m2": 8, "new_m2": 6, "contour_m2": 100, "share": .06,
    }
    assert park_overlap(frame(Point(1, 1)), new, parks, area, 3857) is None
    assert park_overlap(old, new, None, area, 3857) is None
    by_building = {}
    park_overlap(old, frame(box(0, 0, 2, 2), box(2, 0, 6, 2)), parks, area, 3857, per_building=by_building)
    assert by_building == {0: 0, 1: 6}


def test_zero_demand_and_cached_counts(territory):
    from vustbench_core.scenario_provision import provision_totals

    graph, buildings, locations = territory
    services = {"school": locations.loc[[3]].assign(capacity=10)}
    norms = {"school": {"demand": 1000, "accessibility": 10}}
    args = buildings, services, norms, graph, ["a"], ["a"]
    counts, _ = provision_totals(buildings, services["school"], norms["school"], graph)
    cached = service_provision(*args, cached_totals=lambda *args: counts)
    full = service_provision(*args)
    assert cached[0] == full[0] and cached[2] == full[2]
    assert cached[1]["school"].equals(full[1]["school"])
    totals, blocks, reasons = service_provision(buildings.assign(population=0), *args[1:])
    assert totals["school"]["demand"] == 0 and blocks["school"].isna().all()
    assert "нет спроса" in reasons["school"]
