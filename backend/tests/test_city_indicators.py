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
    assert by_number["1.2"]["status"] == "missing_method"
    assert "canteen" in by_number["9.7.3"]["reason"]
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
