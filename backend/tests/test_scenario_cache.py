import numpy as np
import pytest

from vustbench_app.scenario_cache import ScenarioCache


def test_atomic_cache(tmp_path, monkeypatch):
    inputs = dict(graph="v1", source="city", mode="walk", version=1)
    key = ["service", {"demand_scale": 500}]
    cache = ScenarioCache(tmp_path, inputs)
    cache.write(key, ids=["a", "b"], cost=[0., 1.])
    fields = ("ids", "cost")
    assert ScenarioCache(tmp_path, inputs).read(key, fields)["cost"].tolist() == [0., 1.]
    for changed in [dict(graph="v2"), dict(mode="car"), dict(source="demo"), dict(version=2)]:
        assert ScenarioCache(tmp_path, inputs | changed).read(key, fields) is None
    assert cache.read(["service", {"demand_scale": 1}], fields) is None
    assert cache.read(key, ("wrong",)) is None
    with monkeypatch.context() as patch:
        def interrupt(file, **data):
            file.write(b"incomplete")
            raise InterruptedError()
        patch.setattr(np, "savez", interrupt)
        cache.write(key, ids=["c"], cost=[2.])
    path, = cache.root.iterdir()
    assert cache.read(key, fields)["ids"].tolist() == ["a", "b"]
    with np.load(path) as old:
        checksum = old["checksum"]
    np.savez(path, checksum=checksum, cost=[0., 1.], ids=["a", "c"])
    assert cache.read(key, fields) is None
    path.write_bytes(b"partial")
    assert cache.read(key, fields) is None
    with pytest.raises(TypeError):
        cache.write(key, ids=[object()])


@pytest.fixture
def network():
    import geopandas as gpd
    from iduedu import UrbanGraph
    from shapely import LineString, Point

    nodes = gpd.GeoDataFrame(geometry=[Point(i*100, 0) for i in range(7)], crs=3857)
    edges = gpd.GeoDataFrame([dict(u=i, v=i+1, oneway=False, time_min=float(t), length_meter=100,
                                 geometry=LineString([nodes.geometry[i], nodes.geometry[i+1]]))
                             for i, t in enumerate([1, 1, 1, 1, 60, 1])], crs=3857)
    graph = UrbanGraph(nodes, edges, is_multigraph=False, is_directed=True,
                       edge_direction_column="oneway", graph_type="walk")
    homes = nodes.loc[[0, 2, 4, 6]].assign(population=[53, 32, 90, 55], block_id=list("abcd"))
    sites = nodes.loc[[1, 3, 5]].assign(capacity=[4, 5, 6])
    return graph, homes, sites


@pytest.mark.parametrize("limit", [0, 1000000])
def test_city_parks_reused_for_another_site(network, tmp_path, monkeypatch, limit):
    import pandas as pd
    from vustbench_core import scenario_provision as provision
    graph, homes, sites = network
    monkeypatch.setattr(provision, "DENSE_LIMIT", limit)
    norm = dict(demand=100, accessibility=3, demand_scale=10)

    def evaluate(buildings, services, cache, baseline, selected):
        trace, providers, counts = {}, {}, {}
        provision.service_provision(buildings, {"park": services}, {"park": norm}, graph, None, list("abcd"),
                                    project_ids=[selected], providers=providers, park_kind="park",
                                    park_trace=trace, cache=cache, baseline=baseline, building_inputs=counts)
        return counts["park"], trace, providers["park"]

    def compare(result, expected):
        pd.testing.assert_frame_equal(result[0], expected[0], check_exact=True)
        for k in ("assignments", "reachable"):
            assert result[1][k] == expected[1][k]
        for k in ("capacity", "used"):
            pd.testing.assert_series_equal(result[1][k], expected[1][k], check_names=False)
        pd.testing.assert_frame_equal(result[2], expected[2], check_exact=True)

    original = evaluate(homes, sites, ScenarioCache(tmp_path, "city"), True, "a")
    compare(original, evaluate(homes, sites, None, True, "a"))
    other = evaluate(homes, sites, None, True, "d")
    cache = ScenarioCache(tmp_path, "city")
    with monkeypatch.context() as patch:
        patch.setattr(provision, "sparse_travel_times", lambda *a, **k: pytest.fail("Повторный поиск"))
        compare(evaluate(homes, sites, cache, True, "d"), other)
    assert set(original[2].index).isdisjoint(other[2].index)
    changed = homes.assign(population=[1, 32, 90, 55])
    projected = evaluate(changed, sites, cache, False, "a")
    compare(projected, evaluate(changed, sites, None, False, "a"))
    assert cache.stats["reused_rows"] == 4
    assert projected[1]["assignments"] != original[1]["assignments"]


@pytest.mark.parametrize("change", ["add", "remove", "move", "inherit", "move_home", "remove_home", "zero"])
def test_snap_and_paths_match_full_matrix(network, tmp_path, change, monkeypatch):
    from shapely import Point
    from vustbench_core import scenario_network as net
    graph, homes, sites = network
    monkeypatch.setattr(net, "ROUTE_BATCH_PAIRS", 6)
    cache = ScenarioCache(tmp_path, "city")
    net.sparse_travel_times(graph, homes, sites, 8, routes=(cache, "walk", True))
    if change == "add":
        sites.loc[10, "geometry"] = Point(150, 0)
    if change == "remove":
        sites = sites.drop(1)
    if change == "move":
        sites.loc[1, "geometry"] = Point(141, 5)
    if change == "move_home":
        homes.loc[0, "geometry"] = Point(122, 8)
    if change == "remove_home":
        homes = homes.drop(2)
    if change == "zero":
        homes.loc[10, "geometry"] = sites.geometry[1]
    expected = net.sparse_travel_times(graph, homes, sites, 8)
    result = net.sparse_travel_times(graph, homes, sites, 8, routes=(cache, "walk", False))
    for k in ("data", "indices", "indptr"):
        np.testing.assert_array_equal(getattr(result, k), getattr(expected, k))
    if change in {"move_home", "remove_home", "inherit", "zero"}:
        assert cache.stats["reused_rows"] > 0


def test_fields_across_boundary_reuse_grid_and_reselect_points(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import json
    from pathlib import Path
    from threading import Barrier
    import geopandas as gpd
    import pandas as pd
    from shapely import box, LineString
    from vustbench_core import environment as env

    config = json.loads((Path(__file__).parents[2] / "config/scenario_risk.json").read_text())
    params = config["block_evaluation"]["modules"][2]["parameters"]
    x, y = 352000, 6650000
    yards = gpd.GeoDataFrame(geometry=[box(x-42, y+1, x-1, y+42), box(x+1, y+1, x+42, y+42),
                                      box(x+43, y+4, x+48, y+9)], crs=32636)
    road = gpd.GeoDataFrame(dict(source_noise_db=[82.], geometric_mean_freq_hz=[1000.]),
        geometry=[LineString([(x-100, y-15), (x+100, y-15)])], crs=32636)
    tall = gpd.GeoDataFrame(dict(height_m=[10., 60.]),
                            geometry=[box(x+85, y, x+95, y+10), box(x-90, y-10, x+90, y)], crs=32636)
    low = tall.iloc[:1]
    reference = env.surfaces(yards, [tall, low], road, params)
    assert (reference.loc[[0, 1], "h1"] > reference.loc[[0, 1], "h0"]).all()
    np.testing.assert_array_equal(reference.area.sort_index(), yards.area)
    cache = ScenarioCache(tmp_path, "city")
    barrier = Barrier(2, timeout=5)
    field = env._field
    first = set()

    def overlap(kind, *args):
        if kind not in first:
            first.add(kind)
            barrier.wait()
        return field(kind, *args)

    with ThreadPoolExecutor(1) as pool, monkeypatch.context() as patch:
        patch.setattr(env, "_field", overlap)
        result = env.surfaces(yards, [tall, low], road, params, cache=cache, pool=pool, threads=1)
    pd.testing.assert_frame_equal(reference, result, check_exact=True)
    assert cache.stats["sun_writes"] > 4
    warm = ScenarioCache(tmp_path, "city")
    again = env.surfaces(yards, [tall, low], road, params, cache=warm)
    pd.testing.assert_frame_equal(again, reference, check_exact=True)
    assert warm.stats["sun_hits"] and warm.stats["noise_hits"] and not warm.stats["sun_writes"]
    for options, buildings in [(dict(grid_step_m=10), tall), (dict(date="2026-03-22"), tall),
                               ({}, tall.assign(height_m=[10., 35.]))]:
        other = ScenarioCache(tmp_path, "city")
        env.surfaces(yards, [buildings, low], road, params | options, cache=other)
        assert other.stats["sun_writes"]


def test_resource_limits(tmp_path, monkeypatch):
    from vustbench_app import scenario_cache
    from vustbench_app.settings import Settings

    monkeypatch.setattr(scenario_cache, "_limit", lambda name: 8 * 1024**3 if name == "memory.max" else None)
    monkeypatch.setattr(scenario_cache.os, "sched_getaffinity", lambda _: range(8), raising=False)
    assert scenario_cache.resources({}) == (True, 2)
    assert scenario_cache.resources({"cpu": 2}) == (True, 1)
    assert scenario_cache.resources({"cpu": 1}) == (False, 1)
    assert not scenario_cache.resources({"memory_mib": 4096})[0]
    assert not scenario_cache.resources({"workers": 1})[0]
    (tmp_path / "scenario_execution.json").write_text('{"enabled":false}')
    with scenario_cache.execution(Settings(tmp_path, tmp_path), ["city"]) as settings:
        assert settings == (None, None, 2)
