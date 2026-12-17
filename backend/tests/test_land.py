"""API contracts for the local SPb model and the separate land influence area."""

import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import geopandas as gpd
import pytest
from shapely import union_all
from shapely.geometry import box, shape

from vustbench_core.scenario import QUANTITIES
from vustbench_core.risk import SPB_VERSION
from vustbench_app import land
from vustbench_app.api import create_app
from vustbench_app.settings import Settings

CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_no_foreign_model_and_no_stale_assignment(tmp_path, monkeypatch):
    s = Settings(tmp_path, tmp_path / "artifacts", config_dir=tmp_path)
    cfg = json.loads((CONFIG / "land_value.json").read_text())
    blocks = gpd.GeoDataFrame(geometry=[box(30, 59, 30.1, 59.1)], crs=4326)
    blocks.to_file(tmp_path / "blocks.geojson")
    config = tmp_path / "land_value.json"
    config.write_text(json.dumps(cfg))
    assert land.city_metrics(s) == []
    assert not land.scenario_inputs(s, blocks)
    cfg["blocks_sha256"] = land._sha(tmp_path / "blocks.geojson")
    config.write_text(json.dumps(cfg))
    rows = land.city_metrics(s)
    assert all(r["value"] is None and r["reason"] and r["map"] is None for r in rows)
    monkeypatch.setattr(land, "_version", lambda inputs: "sample")
    assert "prepared" not in land.scenario_inputs(s, blocks)
    root = s.artifacts_dir / "land" / "sample"
    root.mkdir(parents=True)
    (root / "summary.json").write_text("{}")
    blocks.to_parquet(root / "blocks.parquet")
    assert land.scenario_inputs(s, blocks)["prepared"] == "sample"


def test_land_layers_use_area_weighting_and_relative_changes():
    cfg = json.loads((CONFIG / "land_value.json").read_text())
    data = {"zone_ids": ["one", "two"], "area": {"one": 1, "two": 9},
            "baseline": {"one": 10, "two": 90}, "scenario": {"one": 20, "two": 60}}
    group = {"id": "investment", "source": "test",
             "components": [{"baseline": 100, "scenario": 80, "reason": None}]}
    rows, layers, values = [], [], {}
    land.append_land_layers(cfg, {"capitalization": data, "criteria": [group]}, rows, layers, values)
    metrics = {row["id"]: row for row in rows}
    assert metrics["land_value_per_sqm"]["scenario"] == 8
    assert metrics["land_change_pct"]["scenario"] == -20
    assert values["land_change_pct"]["one"]["delta"] == 100
    assert values[group["layer_id"]]["two"]["delta"] == -30
    assert set(values) == {layer["id"] for layer in layers} == set(land.LAND_LAYERS)


@pytest.mark.skipif(os.getenv("VUSTBENCH_TEST_CITY") != "1", reason="Requires local prepared SPb data")
def test_admiralty_buildings_fit_business_zone():
    project = json.loads((CONFIG.parent / "frontend/public/admiralty.geojson").read_text())
    assert project["is_synthetic"] and project["block_ids"] == ["block:4528"]
    with TestClient(create_app(Settings.from_env())) as client:
        response = client.post("/api/scenario-assignments", json={
            "baseline_id": "city", "block_ids": project["block_ids"], "generation": True,
        })
        response.raise_for_status()
        zones = response.json()["generation"]["zones"]["features"]
    business = union_all([
        shape(zone["geometry"]) for zone in zones
        if zone["properties"]["functional_zone"] == "ТД2" and zone["properties"]["land_use"] == "business"
    ])
    from vustbench_core.generation import building_services, check_placement

    check_placement(building_services(project), response.json()["generation"])
    catalog = {row["name"]: row for row in json.loads((Settings.from_env().data_dir / "bn_service_types.json").read_text())}
    buildings = []
    for feature in project["features"]:
        footprint = shape(feature["geometry"])
        assert not feature["properties"]["is_living"]
        assert footprint.is_valid and footprint.area > 0 and business.covers(footprint)
        assert all(footprint.disjoint(other) for other in buildings)
        props = feature["properties"]
        assert props["non_living_area"] == props["build_floor_area"] == pytest.approx(
            props["footprint_area"] * props["number_of_floors"])
        service, = props["services"]
        assert footprint.covers(shape(service["geometry"])) and service["area"] <= props["non_living_area"]
        norm = catalog[service["service_type"]]
        assert "business" in norm["land_use"]
        assert any(unit["capacity"] == service["capacity"] and unit["build_floor_area"] == service["area"]
                   for unit in norm["units"])
        buildings.append(footprint)
    assert len(buildings) == 12
    assert max(f["properties"]["number_of_floors"] for f in project["features"]) == 5


@pytest.mark.skipif(os.getenv("VUSTBENCH_TEST_CITY") != "1", reason="Requires local prepared SPb data")
def test_warehouse_preservation_stress_case():
    from vustbench_core.generation import building_services, check_buildings, check_placement

    path = CONFIG.parent / "frontend/public/warehouses-4671.geojson"
    project = json.loads(path.read_bytes())
    assert project["is_synthetic"] and project["block_ids"] == ["block:4671"]
    with TestClient(create_app(Settings.from_env())) as client:
        body = {"baseline_id": "city", "block_ids": project["block_ids"], "generation": True}
        normal = client.post("/api/scenario-assignments", json=body).json()
        task = client.post("/api/scenario-assignments", json={**body, "test_profile": project["test_profile"]}).json()
        assert normal["id"] != task["id"] and task["is_synthetic"]
        assert "test_profile" not in normal["passport"]
        blocks = gpd.GeoDataFrame.from_features(task["blocks"], crs=4326)
        check_buildings(project, blocks)
        check_placement(building_services(project), task["generation"])
        zones = union_all([shape(f["geometry"]) for f in task["generation"]["zones"]["features"]
                           if f["properties"]["functional_zone"] == "ТК1"])
        buildings = [shape(f["geometry"]) for f in project["features"]]
        assert len(buildings) == 20 and all(zones.covers(g) for g in buildings)
        assert all(g.disjoint(other) for i, g in enumerate(buildings) for other in buildings[:i])
        response = client.post("/api/scenarios", data={
            "assignment_id": task["id"], "assignment_version": task["version"],
            "name": "Квартал 4671 · складская застройка",
        }, files={"buildings": (path.name, path.read_bytes(), "application/geo+json")})
        assert response.status_code == 201, response.text
        groups = {r["id"]: r for r in response.json()["criteria"]}
        assert groups["legal"]["value"] == 1
        assert groups["legal"]["counts"]["scenario"]["violated"] == 20
        parks = groups["environment"]["parks"]
        assert 0.8 < parks["project_share"] < 1 and parks["share"] < parks["project_share"]
        assert groups["environment"]["value"] is None


@pytest.mark.skipif(os.getenv("VUSTBENCH_TEST_CITY") != "1", reason="Requires local prepared SPb data")
def test_spb_control_and_project():
    settings = Settings.from_env()
    block = "block:9"
    with TestClient(create_app(settings)) as client:
        catalog = client.get("/api/indicators").json()
        assert len(catalog["items"]) == 114
        fsi = next(row for row in catalog["derived"] if row["id"] == "blocks:fsi")
        assert fsi["details"]["ready"] == fsi["details"]["total"] == 9311
        assert fsi["is_estimated"] and fsi["details"]["estimated_blocks"] == 5342
        version = catalog["derived"][0]["run_id"]
        frame = gpd.read_parquet(settings.artifacts_dir / "land" / version / "blocks.parquet")
        assert frame.index.is_unique and len(frame) == 9368
        assert frame.reason.notna().equals(frame.land_value.isna())
        summary = json.loads((settings.artifacts_dir / "land" / version / "summary.json").read_text())
        population = next(r["value"] for r in catalog["items"] if r["number"] == "3.1")
        assert frame.population.sum() + summary["unassigned_population"] == population
        assert client.get("/api/risk-profile").json()["method_version"] == SPB_VERSION
        task = client.post("/api/scenario-assignments", json={"baseline_id": "city", "block_ids": [block]}).json()
        assert task["method_version"] == SPB_VERSION
        for multiplier in [1, 2, 0]:
            row = {k: float(frame.at[block, k]) for k in QUANTITIES}
            row["population"] = int(row["population"])
            for name in ("build_floor_area", "living_area", "non_living_area"):
                row[name] *= multiplier
            if multiplier == 0:
                row = dict.fromkeys(QUANTITIES, 0)
            payload = {"units": QUANTITIES, "is_synthetic": True, "blocks": [{"block_id": block, **row}]}
            response = client.post("/api/scenarios", data={
                "assignment_id": task["id"], "assignment_version": task["version"], "name": f"Сверка {multiplier}",
            }, files={"aggregates": ("test.json", json.dumps(payload), "application/json")})
            assert response.status_code == 201, response.text
            result = response.json()
            assert result["is_synthetic"] and len(result["criteria"]) == 6
            density = next(r for r in result["indicators"] if r.get("number") == "3.2")
            assert density["delta"] == 0 if multiplier else density["delta"] < 0
            counts = next(r for r in result["indicators"] if r["id"] == "blocks:building_count")
            assert counts["baseline"] > 0 and counts["scenario"] is None and counts["reason"]
            group = next(r for r in result["criteria"] if r["id"] == "investment")
            total, project, neighbors = group["components"]
            assert total["coverage"]["total"] == neighbors["coverage"]["total"] + 1
            assert total["delta"] == pytest.approx(project["delta"] + neighbors["delta"])
            if multiplier == 1:
                intensity = next(row for row in result["indicators"] if row["id"] == "fsi")
                assert intensity["delta"] == pytest.approx(0)
                assert intensity["estimated"]["baseline"]
                data = client.get(f"/api/scenarios/{result['id']}/layers/blocks?metric=fsi&state=baseline").json()
                props = next(f["properties"] for f in data["features"] if f["properties"]["id"] == block)
                assert props["is_estimated"] and props["value"] == pytest.approx(frame.at[block, "fsi"])
                assert total["delta"] == group["value"] == 0
            else:
                assert project["delta"] != 0 and neighbors["delta"] != 0
                assert group["value"] == pytest.approx(max(0, -total["change_pct"] / 100))
                if multiplier == 0:
                    assert group["value"] > 0
            layer = client.get(f"/api/scenarios/{result['id']}/layers/blocks?metric=land_value&state=delta").json()
            assert len(layer["features"]) == total["coverage"]["total"]
            assert sum(f["properties"]["value"] for f in layer["features"]) == pytest.approx(total["delta"])
