"""Reusing baseline counts must preserve the allocation across the entire city."""

import json

import geopandas as gpd
import iduedu
import pytest
from shapely import LineString, Point, box

from vustbench_app.scenario_baseline import cached_provision, load_baseline_services
from vustbench_app.settings import Settings
from vustbench_core import load_city, run_baseline
from vustbench_core import scenario_provision


@pytest.fixture
def inputs(tmp_path):
    data = tmp_path / "data"
    (data / "services").mkdir(parents=True)
    buildings = gpd.GeoDataFrame({"population_balanced": [10, 90]}, geometry=[Point(0, 0), Point(100, 0)], crs=3857)
    buildings.to_crs(4326).to_file(data / "buildings.geojson")
    blocks = gpd.GeoDataFrame(geometry=[box(-50, -10, 50, 10), box(50, -10, 150, 10)], crs=3857)
    blocks.to_crs(4326).to_file(data / "blocks.geojson")
    norms = {name: {"name": name, "name_ru": name, "demand": 1000, "accessibility": 5, "units": [{"capacity": 10}]}
             for name in ("school", "hairdresser", "empty")}
    (data / "bn_service_types.json").write_text(json.dumps(list(norms.values())))
    for kind, value in [("school", 10), ("hairdresser", "shop=hairdresser")]:
        layer = gpd.GeoDataFrame({"capacity": [value]}, geometry=[Point(90, 0)], crs=3857)
        layer.to_crs(4326).to_file(data / "services" / f"{kind}.geojson")
    (data / "services/empty.geojson").write_text('{"type":"FeatureCollection","features":[]}')
    edges = gpd.GeoDataFrame({"u": [0], "v": [1], "length_meter": [100.0], "time_min": [2.0]},
                             geometry=[LineString([(0, 0), (100, 0)])], crs=3857)
    graph = iduedu.UrbanGraph(buildings[["geometry"]], edges, is_multigraph=False, is_directed=False, graph_type="walk")
    iduedu.write_urban_graph(graph, data / "walk.urbangraph")
    settings = Settings(data, tmp_path / "artifacts", graph_path=data / "walk.urbangraph")
    run_baseline(data, settings.artifacts_dir, graph_path=settings.graph_path, run_id="ready", export_geojson=False)
    buildings = load_city(data).buildings.assign(block_id=["a", "b"])
    return settings, graph, buildings, norms


def test_reuse_full_city_demand_within_contour_and_isolate_bad_capacity(inputs, monkeypatch):
    settings, graph, buildings, norms = inputs
    layers, errors = load_baseline_services(settings, norms, norms)
    assert set(layers) == {"empty", "school"} and layers["empty"].empty
    assert "вместимость" in errors["hairdresser"]
    args = buildings, layers, norms, graph, ["a"], ["a"]
    original = scenario_provision.service_provision(*args, service_errors=errors)
    assert original[0]["school"]["demand"] == 10
    assert original[0]["school"]["supplied"] < 10
    assert "hairdresser" not in original[0]
    assert original[2] == errors
    monkeypatch.setattr(scenario_provision, "distance_matrix", lambda *a, **k: pytest.fail("unnecessary routing"))
    reused = scenario_provision.service_provision(buildings.iloc[::-1], *args[1:], cached_totals=cached_provision(settings),
                                                  service_errors=errors)
    assert reused[0] == original[0]
    assert reused[1]["school"].equals(original[1]["school"])
    assert reused[2] == errors


def test_reject_stale_city_graph_norms_and_versions(inputs):
    settings, _, buildings, norms = inputs
    school = norms["school"]
    cache = cached_provision(settings)
    assert cache("school", school, buildings) is not None
    assert cache("school", {**school, "accessibility": 6}, buildings) is None
    assert cache("school", school, buildings.assign(population=42)) is None
    assert cache("school", school, buildings.rename(index={"b:0": "not-a-building"})) is None
    path = settings.artifacts_dir / "runs/ready/manifest.json"
    manifest = json.loads(path.read_text())
    for key, value in [
        ("mode", "car"), ("scenario", {"id": 1}), ("is_synthetic", True),
        ("parameters", {**manifest["parameters"], "seed": 1}),
        ("versions", {**manifest["versions"], "objectnat": "outdated"}),
    ]:
        path.write_text(json.dumps({**manifest, key: value}))
        assert cached_provision(settings)("school", school, buildings) is None
    path.write_text(json.dumps(manifest))
    for file in [settings.graph_path, settings.data_dir / "services/school.geojson", settings.data_dir / "blocks.geojson"]:
        previous = file.read_bytes()
        file.write_bytes(previous + b"\n")
        assert cached_provision(settings)("school", school, buildings) is None
        file.write_bytes(previous)
    path.with_name("buildings.parquet").write_bytes(b"damaged")
    assert cached_provision(settings)("school", school, buildings) is None
