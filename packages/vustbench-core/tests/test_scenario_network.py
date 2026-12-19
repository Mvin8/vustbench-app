import geopandas as gpd
import iduedu
import numpy as np
import pytest
from shapely.geometry import LineString, Point, box, mapping

from vustbench_core.scenario_network import distance_matrix, replace_roads, travel_comparison


def graph(roads, mode="walk"):
    points = {}
    edges = []
    for start, end, minutes, oneway in roads:
        u = points.setdefault(start, len(points))
        v = points.setdefault(end, len(points))
        line = LineString([start, end])
        edges.append({
            "u": u, "v": v, "length_meter": line.length, "time_min": minutes, "oneway": oneway, "geometry": line,
        })
    return iduedu.UrbanGraph(
        gpd.GeoDataFrame(geometry=[Point(coords) for coords in points], crs=3857),
        gpd.GeoDataFrame(edges, geometry="geometry", crs=3857),
        is_multigraph=False, is_directed=True, edge_direction_column="oneway", graph_type=mode,
    )


def locations(coords, **columns):
    return gpd.GeoDataFrame(columns, geometry=[Point(point) for point in coords], crs=3857)


def road(start, end):
    geometry = gpd.GeoSeries([LineString([start, end])], crs=3857).to_crs(4326).iloc[0]
    return {
        "type": "Feature", "geometry": mapping(geometry),
        "properties": {"modes": {
            "walk": {"direction": "both", "time_min": 2},
            "car": {"direction": "forward", "time_min": 2},
        }},
    }


def test_full_road_replacement_preserves_outside_costs_and_directions():
    graphs = {
        mode: graph([((-100, 0), (200, 0), 3, False)], mode)
        for mode in ("walk", "car")
    }
    blocks = gpd.GeoSeries([box(0, -50, 100, 50)], crs=3857)
    inherited = replace_roads(graphs, None, blocks)
    assert inherited["walk"] is graphs["walk"]
    project = {"type": "FeatureCollection", "replacement": "full", "features": [road((0, 0), (100, 0))]}
    replaced = replace_roads(graphs, project, blocks)
    addresses = locations([(-100, 0), (200, 0), (50, 0)])
    walk = distance_matrix(replaced["walk"], addresses, addresses)
    car = distance_matrix(replaced["car"], addresses, addresses)
    assert walk.loc[0, 1] == pytest.approx(4)
    assert walk.loc[1, 0] == pytest.approx(4)
    assert walk.loc[2, 0] == pytest.approx(2)
    assert walk.loc[1, 2] == pytest.approx(2)
    assert car.loc[0, 1] == pytest.approx(4)
    assert not np.isfinite(car.loc[1, 0])
    assert len(graphs["walk"].edges_gdf) == 1
    assert graphs["walk"].edges_gdf.iloc[0].time_min == 3

    empty = replace_roads(graphs, {**project, "features": []}, blocks)
    assert len(empty["walk"].edges_gdf) == 2
    assert not np.isfinite(distance_matrix(empty["walk"], addresses.iloc[:1], addresses.iloc[1:2]).iloc[0, 0])
    with pytest.raises(ValueError, match="replacement"):
        replace_roads(graphs, {**project, "replacement": None}, blocks)
    with pytest.raises(ValueError, match="граничного узла"):
        replace_roads(graphs, {**project, "features": [road((0, 10), (100, 10))]}, blocks)
    with pytest.raises(ValueError, match="выходит"):
        replace_roads(graphs, {**project, "features": [road((-10, 0), (100, 0))]}, blocks)


def test_directed_accessibility_differs_from_norm_and_uses_common_pairs():
    roads = [((0, 0), (100, 0), 1, False), ((0, 100), (100, 100), 10, False)]
    baseline = graph(roads, "car")
    scenario = graph([((100, 0), (0, 0), 1, True), ((0, 100), (100, 100), 20, True)], "car")
    origins = locations([(0, 0), (0, 100)], weight=[1, 3])
    actual = locations([(0, 0), (0, 100)], weight=[6, 2])
    targets = locations([(100, 0), (100, 100)], target_type=["school"] * 2)
    mode = {"target_types": ["school"], "threshold_minutes": 5, "delay_scale_minutes": 10}
    result = travel_comparison(
        {"car": baseline}, {"car": scenario}, origins, targets, targets, {"car": mode},
        baseline_population=actual, scenario_population=actual,
    )["car"]
    assert result["baseline"]["reachable_share"] == 1
    assert result["scenario"]["reachable_share"] == 0.75
    assert result["baseline"]["within_share"] == 0.25
    assert result["scenario"]["within_share"] == 0
    assert result["baseline"]["minutes"] == 10
    assert result["scenario"]["minutes"] == 20
    assert result["common_weight"] == 3
    assert result["population_baseline"]["minutes"] == pytest.approx(3.25)
    assert result["population_scenario"]["reachable_share"] == 0.25

    missing = travel_comparison({"car": baseline}, {}, origins, targets, targets, {"car": mode})["car"]
    assert missing["baseline"]["reachable_share"] == 1
    assert missing["scenario"]["reachable_share"] is None
    assert "Нет графа" in missing["reason"]


def test_mixed_route_requires_explicit_direction_and_transfer_time():
    graphs = {
        "walk": graph([((0, 0), (100, 0), 3, False)]),
        "car": graph([((100, 0), (200, 0), 5, False)], "car"),
    }
    origins = locations([(0, 0)], weight=[1])
    targets = locations([(200, 0)], target_type=["school"])
    settings = {
        "target_types": ["school"], "threshold_minutes": 9, "delay_scale_minutes": 10,
        "max_snap_m": 2,
    }
    modes = {mode: settings for mode in ("walk", "car", "mixed")}
    missing = travel_comparison(graphs, graphs, origins, targets, targets, modes)
    assert missing["walk"]["baseline"]["reachable_share"] == 0
    assert missing["car"]["baseline"]["reachable_share"] == 0
    assert "переходах" in missing["mixed"]["reason"]

    transfer_point = locations([(100, 0)]).to_crs(4326).geometry.iloc[0]
    transfer = {
        "from_mode": "walk", "from": [transfer_point.x, transfer_point.y],
        "to_mode": "car", "to": [transfer_point.x, transfer_point.y], "time_min": 2,
    }
    mixed = travel_comparison(graphs, graphs, origins, targets, targets, modes, transitions=[transfer])["mixed"]
    assert mixed["baseline"]["reachable_share"] == 1
    assert mixed["baseline"]["minutes"] == 10
    assert mixed["baseline"]["within_share"] == 0

    reverse = {**transfer, "from_mode": "car", "to_mode": "walk"}
    blocked = travel_comparison(graphs, graphs, origins, targets, targets, modes, transitions=[reverse])["mixed"]
    assert blocked["baseline"]["reachable_share"] == 0
    assert blocked["baseline"]["minutes"] is None


def test_pilot_targets_and_relocation():
    net = {"walk": graph([((0, 0), (100, 0), 10, False)])}
    mode = dict(target_types=["bus", "metro"], thresholds={"bus": 5, "metro": 12}, allow_partial=True)
    old, new = locations([(0, 0)], weight=[5]), locations([(100, 0)], weight=[5])
    goals = locations([(100, 0), (100, 0)], target_type=["bus", "metro"], capacity=[1, 1])
    def travel(destinations, residents, network):
        return travel_comparison(net, network, old, goals, destinations, {"walk": mode},
                                 baseline_population=old, scenario_population=residents)["walk"]

    same = travel(goals.assign(capacity=[50, 100]), old, net)
    assert same["population_baseline"] == same["population_scenario"]
    assert same["population_scenario"]["by_target"] == {"bus": 0, "metro": 1}
    moved = travel(goals, new, net)
    assert moved["population_scenario"]["within_share"] == 1
    assert moved["scenario"]["minutes"] == moved["baseline"]["minutes"]
    assert travel(goals, new, {})["population_scenario"]["within_share"] is None


def test_population_by_block_excludes_zero_demand_and_missing_network():
    net = {"walk": graph([((0, 0), (100, 0), 10, False)])}
    homes = locations([(0, 0), (100, 0), (0, 0)], weight=[3, 1, 0], block_id=["a", "a", "b"])
    stops = locations([(100, 0)], target_type=["bus_stop"])
    settings = dict(target_types=["bus_stop"], threshold_minutes=5, allow_partial=True)
    by_block = {}
    travel = travel_comparison(net, {}, homes, stops, stops, {"walk": settings},
                               baseline_population=homes, scenario_population=homes, within_by_block=by_block)
    assert travel["walk"]["population_baseline"]["by_target"]["bus_stop"] == .25
    assert set(by_block) == {("walk", "baseline")}
    shares = by_block["walk", "baseline"]["bus_stop"]
    assert shares["a"] == .25 and np.isnan(shares["b"])
