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
    assert len(by_field) == 10 and "blocks:mxi" in by_field
    assert by_field["blocks:building_count"]["value"] == 3
    assert by_field["blocks:building_density"]["value"] == pytest.approx(3 / 0.22, rel=0.01)
    assert by_field["blocks:floor_area"]["status"] == "partial"
    assert by_field["blocks:floor_area"]["value"] is None
    with TestClient(create_app(settings)) as transport:
        catalog = transport.get("/api/indicators").json()
        assert len(catalog["items"]) == 114
        assert {r["id"] for r in catalog["derived"]} == set(by_field) | {
            "demolition", "construction", "expected_damage", "reference_damage"}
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
    from vustbench_app import block_provision
    from vustbench_app.prepare import _prepare_services

    data = settings.data_dir
    for name in ("playground", "school", "bakery", "restaurant"):
        (data / f"services/{name}.geojson").write_bytes((data / "services/fuel.geojson").read_bytes())
    norms = data / "bn_service_types.json"
    fuel, = json.loads(norms.read_text())
    norms.write_text(json.dumps([fuel, *(dict(fuel, name=n, demand=10) for n in ("playground", "school", "bakery"))]))
    runs = RunStore(settings.artifacts_dir)
    store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    calls = []
    actual = block_provision.provision_totals

    def compute(buildings, services, norm, graph):
        calls.append(norm["name"])
        if norm["name"] == "bakery":
            raise ValueError("Ошибка тестового слоя")
        return actual(buildings, services, norm, graph)

    monkeypatch.setattr(block_provision, "provision_totals", compute)
    definitions = store.definitions() + store.social_services()
    assert _prepare_services(store, definitions) == 1
    assert calls == ["bakery", "school"]
    rows = {r["service"]: r for r in store.service_rows()}
    assert "норматива" in rows["restaurant"]["reason"]
    assert rows["bakery"]["reason"] and rows["bakery"]["available"]
    assert rows["school"]["value"] == 0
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
    assert set(group["services"]) == {"restaurant", "cafe", "bar", "bakery"}
    values = [("restaurant", 150114, 382185), ("cafe", 72638, 134572), ("bar", 55801, 107658), ("bakery", 0, 100)]
    import pandas as pd

    bp = store.block_provision
    bp.available = [name for name, *_ in values[:size]]
    bp.totals = {name: pd.DataFrame(dict(demand=[d], supplied=[w])) for name, w, d in values[:size]}
    for name in bp.available:
        bp.norms[name] = dict(name=name, units=[{"capacity": 10}])
    monkeypatch.setattr(store, "latest", lambda *_: pytest.fail("Запуски ObjectNat не должны использоваться"))
    row = store.resolve(group)
    parts = row["details"]["components"]
    assert len(parts) == 4 and all(p["name"] and (p["run_id"] or p["reason"]) for p in parts)
    if size:
        assert row["value"] == pytest.approx(sum(w / d for _, w, d in values[:size]) / size)
        assert all(p["weight"] == 1 / size for p in parts if p["run_id"])
    else:
        assert row["value"] is None
    if size == 3:
        assert [p["name"] for p in parts] == ["рестораны", "кафе", "пекарни", "бары"]
        assert "столовые" not in row["details"]["basis"] and "3 из 4" in row["details"]["basis"]
        assert [p["service"] for p in parts if p["weight"]] == ["restaurant", "cafe", "bar"]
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
    points = prepare_city_indicators(settings)
    assert all(r["value"] is None for r in points["items"] if r["number"] in {"1.3", "1.4", "1.5", "1.6"})
    path = data / "buildings.geojson"
    buildings = gpd.read_file(path).to_crs(3857)
    buildings.geometry = buildings.buffer(2)
    buildings.to_crs(4326).to_file(path)
    report = prepare_city_indicators(settings)
    by_id = {r["number"]: r for r in report["items"]}
    assert 0 < by_id["1.4"]["value"] < by_id["1.1"]["value"]
    assert by_id["1.4"]["value"] == pytest.approx(by_id["1.6"]["value"])
    assert by_id["1.3"]["value"] + by_id["1.4"]["value"] == pytest.approx(by_id["1.1"]["value"], rel=0.01)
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


def test_city_and_blocks_use_objectnat_building_counts(settings, monkeypatch):
    from fastapi.testclient import TestClient
    from vustbench_app.api import create_app
    from vustbench_app.block_provision import BlockProvision

    data = settings.data_dir
    path = data / "services/school.geojson"
    catalog = data / "bn_service_types.json"
    school = dict(name="school", accessibility=15, demand=120, units=[dict(capacity=100)])
    catalog.write_text(json.dumps([school]))
    assert "school" not in BlockProvision.for_settings(settings).available
    path.write_text("{")
    bad = BlockProvision.for_settings(settings)
    assert "school" in bad.errors and not bad.available
    layer = json.loads((data / "services/fuel.geojson").read_text())
    obj = layer["features"][0]
    obj["id"] = "school_1"
    obj["properties"]["capacity"] = 6
    layer["features"].append(obj)
    path.write_text(json.dumps(layer))
    bp = BlockProvision.for_settings(settings)
    assert bp.available == ["school"] and bp.layers["school"].capacity.sum() == 6
    assert bp.prepare() == 0
    definition, row = bp.store.selected("provision:school")
    assert row["visible"] and row["value"] == .5
    assert row["details"]["components"][0]["demand"] == 12
    homes = bp.store.datasets.city.buildings
    assert bp.building_counts("school", school, homes).demand.sum() == 12
    assert bp.building_counts("school", dict(school, demand=50), homes) is None
    assert bp.building_counts("school", school, homes.iloc[::-1]) is None
    with TestClient(create_app(settings)) as transport:
        url = "/api/indicators/provision:school/layers/"
        assert row["map"]["layer"] == "buildings" and row["map"]["overview_layer"] == "blocks"
        assert row["details"]["method_version"] == "objectnat-buildings-1"
        assert bp.directory.parent.name == "objectnat-buildings-1"
        buildings = [f["properties"] for f in transport.get(url + "buildings").json()["features"]]
        assert sum(b["demand"] for b in buildings) == 12
        assert sum(b["supplied_demands_within"] for b in buildings) == 6
        for b in buildings:
            assert b["provision_value"] == (b["supplied_demands_within"] / b["demand"] if b["demand"] else None)
        features = transport.get(url + "blocks").json()["features"]
        assert [x["properties"]["provision_value"] for x in features] == [.5, None]
    # Карта и таблица должны переживать повторное чтение с диска вместе.
    ids = [bp.blocks.index[0]]
    compute = bp.project_calculator(ids, {}, False)
    graph = iduedu.read_urban_graph(settings.graph_path)
    trace = {}
    counts, reason = compute("school", bp.buildings, bp.layers["school"], school, graph,
                             project_ids=ids, contributions=trace)
    assert reason is None and sum(trace.values()) == 6
    with monkeypatch.context() as patch:
        def unexpected(*args, **kwargs):
            pytest.fail("Повторное распределение готового слоя")
        patch.setattr("vustbench_app.block_provision.provision_totals", unexpected)
        restored = {}
        cached, _ = compute("school", bp.buildings, bp.layers["school"], school, graph,
                            project_ids=ids, contributions=restored)
        assert trace == restored and cached.equals(counts)
    settings.graph_path.write_bytes(b"other walk")
    fresh = BlockProvision.for_settings(settings)
    assert fresh.version != bp.version
    assert fresh.row(definition)["value"] is None and fresh.row(definition)["visible"]


def test_supplement_pilot_access_and_stale_snapshot(settings, monkeypatch):
    from vustbench_app.block_provision import BlockProvision
    from vustbench_app import land, spb_pilot
    from vustbench_app.scenario_routes import Baseline
    import pandas as pd

    model = {"version": spb_pilot.VERSION, "land_version": "test", "targets": {},
             "walk_sha256": land._sha(settings.graph_path), "calibration": {
                "fire_station": {"p90": 6}, "fire_rescue_post": {"p90": 12}}}
    monkeypatch.setattr(land, "applies_to_city", lambda _: True)
    monkeypatch.setattr(land, "scenario_inputs", lambda *_: {"prepared": "test"})
    monkeypatch.setattr(Baseline, "blocks", lambda *_: None)
    root = spb_pilot.folder(settings)
    root.mkdir(exist_ok=True, parents=True)
    drive = spb_pilot.drive_path(settings)
    drive.parent.mkdir()
    drive.write_bytes(b"drive")
    model["car_sha256"] = land._sha(drive)
    (root / "land.parquet").touch()
    kinds = ["orphanage"] * 15 + ["fire_station", "fire_rescue_post"]
    frame = gpd.GeoDataFrame(dict(service_type=kinds, ref=list(map(str, range(len(kinds))))),
                              geometry=[Point(0, 0)] * len(kinds), crs=4326)
    frame.to_parquet(root / "services.parquet")
    model["hashes"] = {name: land._sha(root / name) for name in ("services.parquet", "land.parquet")}
    (root / "model.json").write_text(json.dumps(model))
    norm = dict(name="social_facility", accessibility=60, demand=2, units=[dict(capacity=c) for c in (77,130,288)])
    (settings.data_dir / "bn_service_types.json").write_text(json.dumps([norm]))
    bp = BlockProvision.for_settings(settings)
    assert bp.available == ["orphanage"]
    assert bp.layers["orphanage"].capacity.tolist() == [130] * 15
    assert bp.layers["orphanage"].capacity_estimated.all()
    fire = bp.fire_access()
    assert fire["value"] is None and len(fire["details"]["components"]) == 2
    bp.totals = {name: pd.DataFrame(dict(demand=[100], supplied=[90])) for name in kinds}
    assert bp.fire_access()["value"] == .9
    rows = {r["number"]: bp.row(r) for r in bp.store.definitions() if r["number"] in {"9.6.1","9.6.2","9.8.1"}}
    assert rows["9.6.1"]["visible"] and rows["9.6.1"]["is_estimated"]
    assert not rows["9.6.2"]["visible"]
    assert rows["9.8.1"]["value"] is None and "норматива" in rows["9.8.1"]["reason"]
    (root / "land.parquet").write_bytes(b"outdated")
    stale = BlockProvision.for_settings(settings)
    assert not stale.available and stale.version != bp.version


def test_typology_uses_same_city_totals_as_project():
    from types import SimpleNamespace
    import pandas as pd
    from vustbench_app.criteria import city_profiles
    from vustbench_core.risk import support_risk
    from vustbench_core.scenario_provision import support_profiles

    model = json.loads((Path(__file__).parents[2] / "config/social_support.json").read_text(encoding="utf-8-sig"))
    model["support_limits"] = [.2, .5]
    groups = [n["id"] for n in model["nodes"] if n["operation"] == "k_sd"]
    keys = [n[n["operation"]] for n in model["nodes"] if n["operation"] in ("activity", "service")]
    counts = pd.DataFrame(dict(supplied=[8, 45], demand=[10, 90]), index=["a", "b"])
    bp = SimpleNamespace(support_inputs=dict.fromkeys(keys, counts), version="test")
    city = city_profiles(model, bp)
    totals = dict.fromkeys(keys, counts.sum().to_dict())
    ratios = dict.fromkeys(keys, counts.supplied / counts.demand)
    args = (model, groups, totals, ratios, counts.index, {})
    classified, _ = support_profiles(*args, limits=model["support_limits"])
    unclassified, _ = support_profiles(*args)
    assert len(city) == len(groups) == 7
    for row in city:
        key = row["id"]
        assert row["baseline"] == classified[key]["typology"]
        assert row["baseline"]["axes"] == pytest.approx([.53] * 4)
        assert row["baseline"]["type_id"] == "6"
        assert unclassified[key]["typology"]["reason"]
        assert unclassified[key]["composition"] == classified[key]["composition"]
        assert support_risk(classified[key], unclassified[key]) == 0
