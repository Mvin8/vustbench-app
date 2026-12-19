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


def _assert_pilot_damage(result):
    damage = next(group for group in result["criteria"] if group["id"] == "damage")
    estimate = damage["damage_estimate"]
    assert damage["is_estimated"] and estimate["radius_m"] == 500
    assert estimate["method"] and estimate["source"] and estimate["version"]
    parts = damage["damage_parts"]
    norm = damage["normalization"]
    assert norm["unit"] == "м²" and norm["denominator"] > 0
    assert norm["numerator"] == pytest.approx(parts["project"] + parts["neighbors"])
    assert damage["value"] == pytest.approx(min(1, norm["numerator"] / norm["denominator"]))
    components = {row["id"]: row for row in damage["components"]}
    for key, quantity in (("expected_damage", "numerator"), ("reference_damage", "denominator")):
        assert components[key]["is_estimated"] and components[key]["unit"] == "м²"
        assert components[key]["scenario"] == pytest.approx(norm[quantity])

    layer = result["block_layers"]["expected_damage"]
    selected = set(result["passport"]["block_ids"])
    assert selected <= layer.keys()
    assert all(row["delta"] >= 0 if key in selected else row["delta"] > 0 for key, row in layer.items())
    assert sum(layer[key]["delta"] for key in selected) == pytest.approx(parts["project"])
    assert sum(layer[key]["delta"] for key in layer.keys() - selected) == pytest.approx(parts["neighbors"])
    assert sum(row["delta"] for row in layer.values()) == pytest.approx(norm["numerator"])

    summary = result["management_efficiency"]
    assert summary["status"] == "ready" and 0 <= summary["score"] <= 1
    assert summary["value"] == pytest.approx(1 - summary["score"])


def _run_spb_example(client, task, path):
    response = client.post("/api/scenarios", data={
        "assignment_id": task["id"], "assignment_version": task["version"], "name": path.stem,
    }, files={"buildings": (path.name, path.read_bytes(), "application/geo+json")})
    assert response.status_code == 201, response.text
    result = response.json()
    if task["management_version"] == "project-3":
        assert [row["id"] for row in result["criteria"]] == ["social_damage", "investment"]
        overall = result["scopes"]["assessment"]["row"]
        total, project, neighbors = result["criteria"][1]["components"]
        assert total["baseline"] == pytest.approx(project["baseline"] + neighbors["baseline"])
        assert total["scenario"] == pytest.approx(project["scenario"] + neighbors["scenario"])
        assert overall["investment"] == pytest.approx(max(0, -total["change_pct"] / 100))
        assert overall["efficiency"] == pytest.approx(1 - (overall["social_damage"] + overall["investment"]) / 2)
        assert len(result["block_ids"]) == result["city"]["blocks_count"]
        for key in task["block_ids"]:
            detail = client.get(f"/api/scenarios/{result['id']}/blocks/{key}").json()
            assert len(detail["groups"]) == 7
            risks = [row["risk"] for row in detail["groups"] if row["risk"] is not None]
            assert detail["known"] == len(risks)
            if risks:
                assert detail["risk"] == pytest.approx(sum(risks) / len(risks))
                assert detail["efficiency"] == pytest.approx(1 - (detail["risk"] + detail["investment"]) / 2)
    elif "spb_pilot" in task["passport"]:
        _assert_pilot_damage(result)
    return result


@pytest.mark.skipif(os.getenv("VUSTBENCH_TEST_CITY") != "1", reason="Requires local prepared SPb data")
def test_block_5479_buildings_fit_residential_zone(tmp_path):
    path = CONFIG.parent / "frontend/public/block-5479.geojson"
    project = json.loads(path.read_bytes())
    assert project["is_synthetic"] and project["block_ids"] == ["block:5479"]
    with TestClient(create_app(Settings.from_env())) as client:
        client.app.state.scenarios.root = tmp_path / "scenarios"
        response = client.post("/api/scenario-assignments", json={
            "baseline_id": "city", "block_ids": project["block_ids"], "generation": True,
        })
        response.raise_for_status()
        task = response.json()
        zones = task["generation"]["zones"]["features"]
        _run_spb_example(client, task, path)
    residential = union_all([
        shape(zone["geometry"]) for zone in zones
        if zone["properties"]["functional_zone"] == "Т3ЖД3" and zone["properties"]["land_use"] == "residential"
    ])
    from vustbench_core.generation import building_services, check_placement

    check_placement(building_services(project), task["generation"])
    catalog = {row["name"]: row for row in json.loads((Settings.from_env().data_dir / "bn_service_types.json").read_text())}
    buildings = []
    for feature in project["features"]:
        footprint = shape(feature["geometry"])
        assert footprint.is_valid and footprint.area > 0 and residential.covers(footprint)
        assert all(footprint.disjoint(other) for other in buildings)
        props = feature["properties"]
        assert props["non_living_area"] + props["living_area"] == props["build_floor_area"] == pytest.approx(
            props["footprint_area"] * props["number_of_floors"])
        service, = props["services"]
        assert service["area"] <= props["non_living_area"]
        norm = catalog[service["service_type"]]
        assert "residential" in norm["land_use"]
        assert any(unit["capacity"] == service["capacity"] and unit["build_floor_area"] == service["area"]
                   for unit in norm["units"])
        buildings.append(footprint)
    assert len(buildings) == 5
    assert max(f["properties"]["number_of_floors"] for f in project["features"]) == 6


@pytest.mark.skipif(os.getenv("VUSTBENCH_TEST_CITY") != "1", reason="Requires local prepared SPb data")
def test_warehouse_preservation_stress_case(tmp_path, monkeypatch):
    from vustbench_core.generation import building_services, check_buildings, check_placement

    path = Path(__file__).parent / "fixtures/warehouses-4671.geojson"
    project = json.loads(path.read_bytes())
    assert project["is_synthetic"] and project["block_ids"] == ["block:4671"]
    with TestClient(create_app(Settings.from_env())) as client:
        client.app.state.scenarios.root = tmp_path / "scenarios"
        # Исторический контроль пяти потерь выполняется с методикой project-2.
        store = client.app.state.scenarios
        original = store.profile_definition
        def historical_profile():
            profile = original()
            return dict(profile, block_evaluation=profile["project_evaluation"])
        monkeypatch.setattr(store, "profile_definition", historical_profile)
        body = {"baseline_id": "city", "block_ids": project["block_ids"], "generation": True}
        normal = client.post("/api/scenario-assignments", json=body).json()
        task = client.post("/api/scenario-assignments", json={**body, "test_profile": project["test_profile"]}).json()
        assert normal["id"] != task["id"] and task["is_synthetic"]
        assert "test_profile" not in normal["passport"]
        if "spb_pilot" in task["passport"]:
            assert normal["passport"]["rules"][0]["id"] == "zoned-placement"
            assert task["graphs"]["car"] and task["graphs"]["walk"]
        blocks = gpd.GeoDataFrame.from_features(task["blocks"], crs=4326)
        check_buildings(project, blocks)
        check_placement(building_services(project), task["generation"])
        zones = union_all([shape(f["geometry"]) for f in task["generation"]["zones"]["features"]
                           if f["properties"]["functional_zone"] == "ТК1"])
        buildings = [shape(f["geometry"]) for f in project["features"]]
        assert len(buildings) == 20 and all(zones.covers(g) for g in buildings)
        assert all(g.disjoint(other) for i, g in enumerate(buildings) for other in buildings[:i])
        result = _run_spb_example(client, task, path)
        groups = {r["id"]: r for r in result["criteria"]}
        assert list(groups) == ["land_take", "damage", "social", "changes", "investment"]
        summary = result["management_efficiency"]
        assert summary["version"] == task["management_version"] == "project-2"
        checks = {r["id"]: r for r in summary["diagnostics"]}
        assert checks["legal"]["value"] == 1
        assert checks["legal"]["counts"]["scenario"]["violated"] == 20
        assert summary["admissibility"] == "inadmissible"
        rows = {r["id"]: r for r in result["indicators"]}
        if "spb_pilot" in task["passport"]:
            assert all(groups[k]["value"] is not None for k in ("land_take", "social", "changes", "investment"))
            catalog = client.get("/api/indicators").json()
            excluded = {r["id"] for r in catalog["assessment"] if not r["dependencies"]}
            assert len(excluded) == 75
            assert excluded == {k for k, r in result["lineage"]["indicators"].items() if not r["dependencies"]}
            assert all(r["value"] is not None for r in catalog["items"] if r["id"] not in excluded)
        parks = groups["land_take"]["occupation"]
        assert 0.8 < parks["project_share"] < 1
        assert parks["share"] == pytest.approx(parks["project_share"])
        assert task["contour_block_ids"] == task["block_ids"]
        for key in ("floor_area", "fsi", "blocks:building_count", "land_take", "land_take_ratio"):
            assert set(result["block_layers"][key]) == set(task["block_ids"])
        # В контур попадают также части соседних зданий, пересекающих границу.
        assert rows["construction"]["scenario"] == pytest.approx(
            sum(f["properties"]["build_floor_area"] for f in project["features"]))
        assert rows["floor_area"]["delta"] == pytest.approx(
            rows["construction"]["scenario"] - rows["demolition"]["scenario"])
        for layer_rows in result["block_layers"].values():
            assert all(i in task["block_ids"] or row["delta"] not in (0, None) for i, row in layer_rows.items())
        if "spb_pilot" in task["passport"]:
            assert set(result["impact_block_ids"]) - set(task["block_ids"])
            assert set(result["block_layers"]["land_value"]) - set(task["block_ids"])
            layer = client.get(f"/api/scenarios/{result['id']}/layers/blocks?metric=floor_area&state=scenario")
            assert [f["properties"]["id"] for f in layer.json()["features"]] == task["block_ids"]
        available, free, built = (rows[f"indicator:{k}"]["scenario"] for k in (3, 5, 6))
        assert groups["land_take"]["available_ratio"]["scenario"] == pytest.approx(available / (free + built))
        assert groups["land_take"]["value"] == pytest.approx(parks["new_m2"] / (rows["indicator:12"]["baseline"] * 1e6))
        assert rows["nature:lost"]["scenario"] == pytest.approx(parks["new_m2"])
        block = task["block_ids"][0]
        assert result["block_layers"]["land_take_ratio"][block]["scenario"] == pytest.approx(groups["land_take"]["value"])
        assert result["block_layers"]["land_take"][block]["scenario"] == pytest.approx(parks["new_m2"])


@pytest.mark.skipif(os.getenv("VUSTBENCH_TEST_CITY") != "1", reason="Requires local prepared SPb data")
def test_spb_control_and_project(tmp_path):
    settings = Settings.from_env()
    block = "block:9"
    with TestClient(create_app(settings)) as client:
        client.app.state.scenarios.root = tmp_path / "scenarios"
        catalog = client.get("/api/indicators").json()
        assert len(catalog["items"]) == 114
        fsi = next(row for row in catalog["derived"] if row["id"] == "blocks:fsi")
        area = next(row for row in catalog["items"] if row["number"] == "1.1")
        assert fsi["details"]["ready"] == fsi["details"]["total"] == area["details"]["ready"]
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
