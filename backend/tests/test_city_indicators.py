"""The real catalog must account for every row, including duplicate document numbers."""

import csv
import json
from pathlib import Path

import geopandas as gpd
import iduedu
import pytest
from shapely.geometry import LineString, Point, box

from vustbench_app.datasets import DatasetStore
from vustbench_app.indicators import IndicatorStore
from vustbench_app.prepare import prepare_city_indicators
from vustbench_app.runs import RunStore
from vustbench_app.settings import Settings


@pytest.fixture
def settings(tmp_path):
    data = tmp_path / "data"
    (data / "services").mkdir(parents=True)
    buildings = gpd.GeoDataFrame({"population_balanced": [30, 70, 0]},
                                 geometry=[Point(0, 0), Point(100, 0), Point(200, 0)], crs=3857)
    buildings.to_crs(4326).to_file(data / "buildings.geojson")
    # Overlaps must not double-count area or population.
    blocks = gpd.GeoDataFrame(geometry=[box(-10, -5, 210, 5)] * 2, crs=3857)
    blocks.to_crs(4326).to_file(data / "blocks.geojson")
    service = gpd.GeoDataFrame({"capacity": [0]}, geometry=[Point(0, 0)], crs=3857)
    service.to_crs(4326).to_file(data / "services/fuel.geojson")
    (data / "bn_service_types.json").write_text(json.dumps([
        {"name": "fuel", "accessibility": 1, "demand": 1, "units": [{"capacity": 1}]},
    ]))
    edges = gpd.GeoDataFrame({"u": [0], "v": [1], "length_meter": [100.0], "time_min": [2.0]},
                             geometry=[LineString([(0, 0), (100, 0)])], crs=3857)
    nodes = buildings.loc[:1, ["geometry"]]
    graph = iduedu.UrbanGraph(nodes, edges, is_multigraph=False, is_directed=False, graph_type="walk")
    iduedu.write_urban_graph(graph, data / "walk.urbangraph")
    return Settings(data, tmp_path / "artifacts", graph_path=data / "walk.urbangraph",
                    config_dir=Path(__file__).resolve().parents[2] / "config")


def test_catalog_coverage_sources_and_reports(settings):
    report = prepare_city_indicators(settings)
    rows = report["items"]
    assert len(rows) == len({row["id"] for row in rows}) == 114
    assert sum(row["number"] == "7.6" for row in rows) == 2
    assert sum(report["counts"].values()) == 114
    assert report["counts"]["failed"] == 0
    assert all(row["value"] is None and row["reason"] for row in rows if row["status"] != "ready")
    assert all(row["source"] and not row["is_synthetic"] for row in rows if row["status"] == "ready")
    by_number = {row["number"]: row for row in rows}
    assert by_number["1.1"]["value"] == pytest.approx(0.0022, rel=0.01)
    assert by_number["3.1"]["value"] == 100
    assert by_number["3.2"]["value"] == pytest.approx(100 / by_number["1.1"]["value"])
    assert by_number["6.6"]["value"] == 1
    assert by_number["6.7"]["value"] == pytest.approx(0.3)
    assert by_number["6.7"]["details"]["mode"] == "walk"
    assert by_number["6.7"]["is_test_method"]
    assert by_number["6.8"]["status"] == "missing_input"
    assert by_number["1.2"]["value"] == pytest.approx(100)
    assert "canteen" not in by_number["9.7.3"]["reason"]
    saved = json.loads((settings.artifacts_dir / "indicators.json").read_text())
    assert saved == report
    with (settings.artifacts_dir / "indicators.csv").open(encoding="utf-8-sig") as file:
        csv_rows = list(csv.DictReader(file, delimiter=";"))
    assert [row["id"] for row in csv_rows] == [row["id"] for row in rows]


def test_walk_graph_change_invalidates_cached_value_and_preserves_other_rows(settings):
    prepare_city_indicators(settings)
    settings.graph_path.write_bytes(b"invalid")
    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs, synthetic=object())
    assert store.synthetic is None
    assert store.selected("indicator:55")[1]["value"] is None
    updated = prepare_city_indicators(settings)
    rows = {row["number"]: row for row in updated["items"]}
    assert rows["6.7"]["status"] == "failed"
    assert rows["6.7"]["value"] is None
    assert rows["1.1"]["status"] == "ready"
    assert rows["3.1"]["value"] == 100


def test_explicit_upload_can_still_use_its_own_supplement(settings):
    from dataclasses import replace

    root = settings.data_dir.parent
    (root / "workspace.json").write_text("{}")
    settings = replace(settings, synthetic_data_dir=root / "supplement")
    runs = RunStore(settings.artifacts_dir)
    extra = settings.synthetic_settings()
    supplement = IndicatorStore(extra, DatasetStore(extra, runs), RunStore(extra.artifacts_dir))
    supplement.statistics = {"values": {"5.2": 1.234}}
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs, synthetic=supplement)
    row = next(item for item in store.rows() if item["number"] == "5.2")
    assert row["is_synthetic"] and row["value"] == 1.234
    assert row["status"] == "ready" and row["reason"] is None


def test_density_maps_and_partial_statistics(settings):
    from fastapi.testclient import TestClient
    from vustbench_app.api import create_app

    report = prepare_city_indicators(settings)
    by_field = {row["id"]: row for row in report["block_metrics"]}
    assert len(by_field) == 9
    assert by_field["blocks:building_count"]["value"] == 3
    assert by_field["blocks:building_density"]["value"] == pytest.approx(3 / 0.22, rel=0.01)
    assert by_field["blocks:floor_area"]["status"] == "partial"
    assert by_field["blocks:floor_area"]["value"] is None
    with TestClient(create_app(settings)) as transport:
        catalog = transport.get("/api/indicators").json()
        assert len(catalog["items"]) == 114 and len(catalog["derived"]) == 9
        density = next(row for row in catalog["items"] if row["number"] == "3.2")
        assert density["map"]["available"]
        for row in (density, by_field["blocks:building_count"], by_field["blocks:floor_area"]):
            resp = transport.get(f"/api/indicators/{row['id']}/layers/blocks")
            assert resp.status_code == 200
            field = row["map"]["field"]
            values = [feature["properties"][field] for feature in resp.json()["features"]]
            if field == "population_density":
                # The city union snaps to a centimetre grid. Individual blocks use the original area.
                assert values == pytest.approx([row["value"], 0], rel=0.001)
            else:
                assert values == [row["value"], 0]
    with (settings.artifacts_dir / "block_statistics.csv").open(encoding="utf-8-sig") as file:
        blocks = list(csv.DictReader(file, delimiter=";"))
    assert [float(b["population"]) for b in blocks] == [100, 0]


def test_recovered_area_markers_match_csv_and_map(settings):
    from fastapi.testclient import TestClient
    from vustbench_app.api import create_app

    path = settings.data_dir / "buildings.geojson"
    buildings = gpd.read_file(path)
    buildings["building_area"] = [15, 20, 10]
    buildings["storeys_count"] = [2, None, 1]
    buildings["is_living"] = [True, True, False]
    buildings["living_area"] = [0, None, None]
    buildings.to_file(path)
    report = prepare_city_indicators(settings)
    by_id = {row["id"]: row for row in report["block_metrics"]}
    assert by_id["blocks:floor_area"]["value"] == 60
    assert by_id["blocks:living_area"]["value"] == 18
    assert by_id["blocks:non_living_area"]["value"] == 42
    assert by_id["blocks:fsi"]["details"]["estimated_blocks"] == 1
    assert by_id["blocks:fsi"]["is_estimated"]
    assert not by_id["blocks:gsi"]["is_estimated"]
    with TestClient(create_app(settings)) as client:
        layer = client.get("/api/indicators/blocks:fsi/layers/blocks").json()
        assert [f["properties"]["is_estimated"] for f in layer["features"]] == [True, False]
    with (settings.artifacts_dir / "block_statistics.csv").open(encoding="utf-8-sig") as file:
        blocks = list(csv.DictReader(file, delimiter=";"))
    assert [int(b["estimated_floors_count"]) for b in blocks] == [1, 0]


def test_profile_preserves_document_and_strict_fallback(settings, tmp_path):
    import hashlib
    from dataclasses import replace

    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    rows = store.definitions()
    assert len({r["id"] for r in rows}) == len(rows) == 114
    assert [r["id"] for r in rows if r["number"] == "7.6"] == ["indicator:66", "indicator:67"]
    original = [[r.get(k) for k in ("id", "number", "name", "unit", "groups")] for r in rows]
    assert hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest() == (
        "c81a6da973e235991fc7a23d16be4beccbf90fefb1f15468da5ef99b100a9dbb")
    assert [r["group_method"] for r in rows if r["calculator"] == "service_provision_group"] == ["mean_available"] * 6
    config = json.loads(settings.configuration("indicators.json").read_text(encoding="utf-8-sig"))
    config.pop("city_profile")
    (tmp_path / "indicators.json").write_text(json.dumps(config))
    strict = IndicatorStore(replace(settings, config_dir=tmp_path), store.datasets, runs)
    assert not strict.profile
    assert all("group_method" not in r for r in strict.definitions())


def test_prepare_distinct_layers_and_isolate_failure(settings, monkeypatch):
    from vustbench_app import __main__
    from vustbench_app.prepare import _prepare_services

    data = settings.data_dir
    for name in ("playground", "school", "bakery", "restaurant"):
        (data / f"services/{name}.geojson").write_bytes((data / "services/fuel.geojson").read_bytes())
    norms = data / "bn_service_types.json"
    fuel, = json.loads(norms.read_text())
    norms.write_text(json.dumps([fuel, *(dict(fuel, name=n) for n in ("playground", "school", "bakery"))]))
    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    calls = []

    def compute(args):
        calls.append(args.service)
        if args.service == "bakery":
            raise ValueError("Ошибка тестового слоя")
        run = runs.read(args.run_id)
        run.update(status="completed", summary={"provision_ratio": 0.5})
        runs.write(run)
        return 0

    monkeypatch.setattr(__main__, "compute", compute)
    definitions = store.definitions() + store.social_services()
    assert _prepare_services(store, definitions) == 1
    # School belongs to both sources, bakery to social support only.
    assert calls == ["bakery", "school"]
    rows = {r["service"]: r for r in store.service_rows()}
    assert "норматива" in rows["restaurant"]["reason"]
    assert "Ошибка" in rows["bakery"]["reason"]
    assert set(rows) == {"school", "bakery", "restaurant"}


def test_pilot_cache_isolated_from_strict_service(settings):
    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    layer = settings.data_dir / "services/hairdresser.geojson"
    layer.write_bytes((settings.data_dir / "services/fuel.geojson").read_bytes())
    strict = dict(calculator="service_provision", service="hairdresser")
    pilot = dict(strict, selection_policy=store.profile["service_policies"]["hairdresser"])
    run = runs.create("hairdresser", "walk")
    run.update(status="completed", selection_policy=pilot["selection_policy"],
               graph={"sha256": store._graph_version()}, data_version=store._data_version("hairdresser"))
    for name in ("buildings", "blocks", "services"):
        (runs.directory(run["id"]) / f"{name}.parquet").touch()
    assert store.latest(pilot, [run]) == run
    assert store.provision_sources(strict, [run]) == []
    assert store.latest(dict(pilot, selection_policy="changed"), [run]) is None
    original = settings.graph_path.read_bytes()
    settings.graph_path.write_bytes(b"changed")
    assert store.latest(pilot, [run]) is None
    settings.graph_path.write_bytes(original)
    layer.write_bytes(layer.read_bytes() + b" ")
    assert store.latest(pilot, [run]) is None


@pytest.mark.parametrize("size", [0, 1, 3, 4])
def test_city_group_components_and_strict_profile(settings, monkeypatch, size):
    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    group = next(d for d in store.definitions() if d["number"] == "9.7.3")
    assert set(group["services"]) == {"restaurant", "cafe", "bar", "canteen"}
    values = [("restaurant", 150114, 382185), ("cafe", 72638, 134572), ("bar", 55801, 107658), ("canteen", 0, 100)]
    saved = {s: dict(id=s, service=s, summary=dict(total_demand=demand, supplied_within=within))
             for s, within, demand in values[:size]}
    monkeypatch.setattr(store, "latest", lambda d, runs=None: saved.get(d["service"]))
    row = store.resolve(group)
    parts = row["details"]["components"]
    assert len(parts) == 4 and all(p["name"] and (p["run_id"] or p["reason"]) for p in parts)
    if size:
        assert row["value"] == pytest.approx(sum(w / d for _, w, d in values[:size]) / size)
        assert all(p["weight"] == 1 / size for p in parts if p["run_id"])
    else:
        assert row["value"] is None
    if size == 3:
        assert [p["name"] for p in parts] == ["рестораны", "кафе", "столовые", "бары"]
        assert "столовые" not in row["details"]["basis"] and "из 4" not in row["details"]["basis"]
        assert [p["service"] for p in parts if not p.get("hidden")] == ["restaurant", "cafe", "bar"]
    if size == 4:
        assert parts[2]["value"] == 0 and not parts[2].get("hidden")
    if size == 3:
        assert row["value"] == pytest.approx(0.483622, abs=1e-6)
    group.pop("group_method")
    assert (store.resolve(group)["value"] is not None) == (size == 4)


def test_group_layer_selection_and_cache(settings, monkeypatch):
    runs = RunStore(settings.artifacts_dir)
    data = DatasetStore(settings, runs)
    store = IndicatorStore(settings, data, runs)
    frames = {"a": gpd.GeoDataFrame(dict(id=["x", "y"], demand=[10, 0],
                                         supplied_demands_within=[5, 0]), geometry=[Point(0, 0), Point(5, 5)], crs=4326)}
    frames["b"] = frames["a"].assign(supplied_demands_within=[10, 0]).iloc[::-1]
    monkeypatch.setattr(data, "_frame", lambda layer, service, run_id: frames[service])
    sources = [(store, dict(id=s, service=s)) for s in frames]

    def values(src, bbox=None, layer="blocks"):
        out = data.provision_layer(layer, src, bbox, 14, "provision_value", "mean_available")
        return [f["properties"].get("provision_value") for f in out["features"]]

    assert values(sources) == [0.75, None]
    assert values(sources, (-1, -1, 1, 1), "buildings") == [0.75]
    assert values(sources[:1]) == [0.5, None]
    assert len(values(sources[:1], layer="services")) == 2
    assert values(sources) == [0.75, None]


def test_estimates_independent_versions_and_unknown_code(settings):
    data = settings.data_dir
    zones = gpd.read_file(data / "blocks.geojson").iloc[:1].assign(functional_zone="z")
    zones.to_file(data / "functional_zones.geojson")
    for kind in ("park", "landfill"):
        zones.to_file(data / f"services/{kind}.geojson")
    rules = data / "land_use_rules.json"
    rules.write_text('{"z":"RESIDENTIAL"}')
    report = prepare_city_indicators(settings)
    by_id = {r["number"]: r for r in report["items"]}
    assert by_id["1.4"]["value"] == pytest.approx(by_id["1.1"]["value"], rel=0.01)
    assert by_id["1.3"]["value"] == pytest.approx(0, abs=1e-6)
    assert by_id["2.2"]["value"] > 0
    assert by_id["2.4"]["value"] == pytest.approx(100)
    assert by_id["6.2"]["value"] is None
    assert by_id["2.1"]["value"] is None
    rules.write_text("{}")
    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    assert store.selected("indicator:4")[1]["value"] is None
    assert store.selected("indicator:12")[1]["value"] == by_id["2.2"]["value"]
    rows = {r["number"]: r for r in prepare_city_indicators(settings)["items"]}
    assert "код" in rows["1.4"]["reason"]
    assert rows["1.6"]["value"] > 0 and rows["2.2"]["value"] > 0


def test_publication_matches_exports(settings):
    from fastapi.testclient import TestClient
    from vustbench_app.api import create_app

    data = settings.data_dir / "services"
    (data / "school.geojson").write_bytes((data / "fuel.geojson").read_bytes())
    report = prepare_city_indicators(settings)
    with TestClient(create_app(settings)) as transport:
        payload = transport.get("/api/indicators").json()
    for field in ("items", "services", "profile", "coverage"):
        assert payload[field] == report[field]
    assert report["coverage"]["services"] == 1
    assert report["coverage"]["indicators"] == 114
    assert report["coverage"]["available"] + report["coverage"]["missing"] == 114
    with (settings.artifacts_dir / "service_provision.csv").open(encoding="utf-8-sig") as file:
        school, = csv.DictReader(file, delimiter=";")
        assert school["service"] == "school" and school["reason"]
    with (settings.artifacts_dir / "indicators.csv").open(encoding="utf-8-sig") as file:
        for saved, row in zip(csv.DictReader(file, delimiter=";"), report["items"], strict=True):
            assert saved["id"] == row["id"]
            assert json.loads(saved["details"]) == row.get("details", {})
            assert saved["is_estimated"] == str(row["is_estimated"])
            assert not row["is_synthetic"]


def test_block_layers_match_catalog_cache_and_input_changes(settings):
    from fastapi.testclient import TestClient
    from vustbench_app.api import create_app

    data = settings.data_dir
    blocks = gpd.GeoSeries([box(-10, -5, 50, 5), box(50, -5, 150, 5), box(150, -5, 210, 5)], crs=3857)
    blocks.to_crs(4326).to_file(data / "blocks.geojson")
    parks = gpd.GeoSeries([box(0, -5, 70, 5), box(30, -5, 70, 5)], crs=3857)
    path = data / "services/park.geojson"
    parks.to_crs(4326).to_file(path)
    report = prepare_city_indicators(settings)
    assert prepare_city_indicators(settings)["items"] == report["items"]
    with TestClient(create_app(settings)) as client:
        rows = {r["number"]: r for r in client.get("/api/indicators").json()["items"]}
        def values(number):
            row = rows[number]
            assert row["map"]["layer"] == "blocks"
            res = client.get(f"/api/indicators/{row['id']}/layers/blocks")
            assert res.status_code == 200
            return [x["properties"][row["map"]["field"]] for x in res.json()["features"]]
        areas = values("2.2")
        assert areas[0] > areas[1] > areas[2] == 0
        assert sum(areas) == pytest.approx(rows["2.2"]["value"], rel=0.001)
        assert values("6.6") == [1, 0, 0]
        assert values("6.7") == [1, 0, None]
        assert rows["6.7"]["map"]["missing"]
        parks.iloc[:1].translate(100).to_crs(4326).to_file(path)
        assert client.get("/api/indicators/indicator:12/layers/blocks").status_code == 409
        assert values("6.7") == [1, 0, None]
    updated = prepare_city_indicators(settings)
    assert next(r for r in updated["items"] if r["number"] == "2.2")["map"]["version"] != rows["2.2"]["map"]["version"]
