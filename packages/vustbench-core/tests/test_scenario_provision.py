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
    from vustbench_core.scenario_provision import sparse_supply
    units = sparse_supply(batched, buildings.population.to_numpy(), services.capacity.to_numpy(), 2)
    assert units.tolist() == expected.supplied.tolist()


def test_providers_use_only_project_flows_within_threshold(territory):
    graph, homes, sites = territory
    services = sites.assign(capacity=[4, 90])
    providers = {}
    totals, _, _ = service_provision(
        homes, {"library": services}, {"library": {"demand": 1000, "accessibility": 2, "demand_scale": 500}},
        graph, ["a"], ["a", "b"], project_ids=["a"], providers=providers)
    assert providers["library"].index.tolist() == [1]
    assert providers["library"].capacity.tolist() == [4]
    assert providers["library"].supplied.tolist() == [totals["library"]["supplied"]] == [4]


def test_sparse_trace_omits_allocation_beyond_threshold():
    import numpy as np
    from scipy.sparse import csc_matrix
    from vustbench_core.scenario_provision import sparse_supply

    trace = []
    supplied = sparse_supply(csc_matrix([[1., 3.]]), np.array([10]), np.array([3, 7]), 2,
                             trace=lambda r, c, u: trace.extend(zip(r, c, u)))
    assert supplied.tolist() == [3]
    assert trace == [(0, 0, 3)]


def test_new_park_overlap_excludes_old_footprints_and_duplicate_parks():
    from shapely import box
    from vustbench_core.scenario_calculation import footprint_impact

    def frame(*geometries):
        return gpd.GeoDataFrame(geometry=list(geometries), crs=3857)

    old = frame(box(0, 0, 2, 2))
    new = frame(box(0, 0, 6, 2))
    parks = frame(box(1, 0, 4, 2), box(2, 0, 5, 2))
    area = box(0, 0, 10, 10)
    nature = parks.geometry.union_all()
    impact = footprint_impact(old, new, nature, area, 3857)
    assert impact["project_m2"] == 8 and impact["new_m2"] == 6
    assert impact["project_area_m2"] == 100 and impact["project_share"] == .06
    assert footprint_impact(frame(Point(1, 1)), new, nature, area, 3857) is None
    assert footprint_impact(old, new, None, area, 3857) is None
    separate = frame(box(0, 0, 2, 2), box(2, 0, 6, 2))
    assert footprint_impact(old, separate, nature, area, 3857)["by_building"] == {0: 0, 1: 6}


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


def test_pilot_park_fallback():
    from types import SimpleNamespace
    from shapely import box
    from vustbench_core.scenario_calculation import _building_environment

    def frame(*shapes):
        return gpd.GeoDataFrame(geometry=list(shapes), crs=3857)

    left, right = [(SimpleNamespace(environment={}, indicators={}), {}) for _ in range(2)]
    park = box(0, 0, 5, 5)
    site = frame(box(0, 0, 10, 10))
    _building_environment(left, right, frame(box(0, 0, 1, 1)), frame(park), frame(park, park),
                          site, site.geometry, 3857, {"park_source": "test", "park_fallback": True})
    impact = right[0].environment["occupation"]
    assert impact["is_estimated"] and impact["project_share"] == .24
    assert right[1]["land_take"].sum() == 24


def test_pilot_access_counts_people_without_creating_capacity(territory):
    from vustbench_core.spb_pilot import access_counts

    graph, homes, facilities = territory
    layers = {"womens_clinic": facilities.iloc[:1]}
    calibration = {"womens_clinic": {"p90": 2}}
    providers = {}
    rows = dict(access_counts(homes, layers, {"walk": graph}, calibration,
                              project_ids=["a"], providers=providers))
    assert providers["womens_clinic"].supplied.tolist() == [10]
    assert providers["womens_clinic"].geometry.iloc[0].equals(facilities.geometry.iloc[0])
    assert rows.keys() == dict(access_counts(homes, layers, {"walk": graph}, calibration)).keys()
    assert rows["womens_clinic"].to_dict("index") == {
        "a": {"demand": 10, "supplied": 10}, "b": {"demand": 90, "supplied": 0}}
    assert not dict(access_counts(homes, {}, {"walk": graph}, calibration))
    assert not dict(access_counts(homes, layers, {}, calibration))


def test_pilot_jobs_use_original_city_reference_and_nearby_blocks():
    from vustbench_core.spb_pilot import activities

    city = gpd.GeoDataFrame(dict(population=[20, 80, 100], non_living_area=[0, 100, 300],
                                 business=[0, 0, 1]), geometry=[Point(x, 0) for x in (0, 1000, 8000)],
                            index=["a", "b", "c"], crs=32636)
    measures = city.loc[["a"], ["population", "non_living_area"]].copy()
    baseline = activities(city, measures, "test")
    assert baseline["jobs"]["blocks"]["a"] == {"demand": 20, "supplied": 10}
    assert baseline["business"]["blocks"]["a"]["supplied"] == 0
    measures.at["a", "non_living_area"] = 100
    assert activities(city, measures, "test")["jobs"]["blocks"]["a"]["supplied"] == 20
    assert city.at["a", "non_living_area"] == 0
    measures.at["a", "population"] = float("nan")
    assert activities(city, measures, "test") == {}


def test_impact_requires_a_changed_comparable_ratio():
    import pandas as pd
    from vustbench_core.scenario_impact import service_impacts

    before = pd.DataFrame({"demand": [10, 90], "supplied": [5, 15]}, index=["a", "b"])
    after = before.copy()
    after.loc["b", "supplied"] = 20

    def affected():
        return service_impacts(pd.Index(["a"]), {"school": before}, {"school": after})

    assert affected() == {"school": {"b"}}
    after.loc["b"] = [180, 30]
    assert affected() == {}  # Same provision ratio, different totals.
    after.loc["b"] = [0, 0]
    assert affected() == {}  # Missing demand does not establish an effect.


def test_block_ratio_uses_building_demand_not_average(territory):
    graph, buildings, locations = territory
    detail = {}
    totals, blocks, _ = service_provision(
        buildings.assign(block_id="a"), {"school": locations.assign(capacity=[10, 0])},
        {"school": {"demand": 1000, "accessibility": 2}}, graph, None, ["a"], building_inputs=detail,
    )
    assert detail["school"].demand.tolist() == [10, 90]
    assert detail["school"].supplied.tolist() == [10, 0]
    assert totals["school"] == {"demand": 100, "supplied": 10}
    assert blocks["school"].loc["a"] == .1


def test_all_block_inputs_before_profile(territory):
    import pandas as pd
    from vustbench_core.social import evaluate_support

    graph, homes, services = territory
    homes["block_id"] = "neighbor"
    index = pd.Index(["neighbor", "empty", "far"])
    facts = {}
    _, ratios, _ = service_provision(homes, {"x": services}, {"x": {}}, graph, ["empty"], index,
        block_inputs=facts, cached_totals=lambda *_: pd.DataFrame(
            {"demand": [1, 9], "supplied": [1, 0]}, index=homes.index))
    assert facts["x"].loc["neighbor", "demand"] == 10
    assert ratios["x"]["neighbor"] == .1 and pd.isna(ratios["x"]["empty"])
    nodes = [dict(id=k, operation="service", service=k) for k in ("x", "y")]
    nodes.append(dict(id="axis", operation="weighted_mean", dependencies=[dict(id="x"), dict(id="y")]))
    nodes.append(dict(id="group", operation="k_sd", dependencies=[dict(id="axis")] * 4))
    result = evaluate_support(nodes, ratios, index)
    assert result.values.at["neighbor", "group"] == pytest.approx(.01)
    assert result.coverage.at["neighbor", "axis"] == .5
    assert pd.isna(result.values.at["far", "group"])


def test_fractional_library_units(territory):
    graph, homes, services = territory
    homes = homes.assign(population=[119, 440])
    norms = {"library": {"demand": 2, "accessibility": 2, "demand_scale": 500}}
    totals, ratios, _ = service_provision(
        homes, {"library": services.assign(capacity=[1, 1])}, norms, graph, None, ["a", "b"])
    assert totals["library"] == pytest.approx(dict(demand=1.118, supplied=1.118))
    assert ratios["library"].tolist() == [1, 1]


def test_park_trace_counts_external_homes_once(territory, monkeypatch):
    from vustbench_core import scenario_provision as provision
    from vustbench_core.environment import park_effects

    graph, homes, sites = territory
    parks = sites.iloc[:1].assign(capacity=200)
    norm = dict(demand=1000, accessibility=6, demand_scale=10)

    def trace(layer, population):
        result = {}
        counts, reason = provision.provision_totals(homes.assign(population=population), layer, norm,
                                                   graph, park_trace=result)
        assert not reason and counts is not None
        return result

    old = trace(parks, [10, 70])
    new = trace(parks, [70, 70])
    assert old["used"].iloc[0] == 80
    assert old["reachable"] == {"a": {1}, "b": {1}}
    both = park_effects([old, new], ["a", "b"])
    assert park_effects([old, new], ["a"]) == both
    assert both == pytest.approx({"baseline.environment:recreation": 40,
                                 "scenario.environment:recreation": 70, "environment:recreation": -.3})
    empty = trace(parks.iloc[:0], [10, 70])
    assert park_effects([empty, empty], ["a"])["environment:recreation"] == 0
    monkeypatch.setattr(provision, "DENSE_LIMIT", 0)
    sparse = trace(parks, [10, 70])
    assert old["assignments"] == sparse["assignments"]
    assert old["reachable"] == sparse["reachable"]
    assert park_effects([sparse, new], ["a", "b"]) == both
