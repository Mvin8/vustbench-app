import json
from pathlib import Path
import shutil

from fastapi.testclient import TestClient
import geopandas as gpd
from shapely.geometry import box, shape
import pytest

from vustbench_app.api import create_app
from vustbench_app.settings import Settings


CONFIG = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture
def client(tmp_path):
    configuration = tmp_path / "config"
    shutil.copytree(CONFIG, configuration)
    data = tmp_path / "data"
    data.mkdir()
    # Только тестовый вход для CI. Продуктовый сценарий читает фиксированные кварталы из набора территории.
    source_blocks = gpd.GeoDataFrame(
        geometry=[box(345000, 6655000, 345020, 6655050), box(345020, 6655000, 345120, 6655050)],
        crs=32636,
    ).to_crs(4326)
    source_blocks.to_file(data / "blocks.geojson", driver="GeoJSON")
    settings = Settings(data, tmp_path / "artifacts", config_dir=configuration)
    with TestClient(create_app(settings)) as transport:
        yield transport


def assign(client):
    baseline = next(row for row in client.get("/api/scenario-baselines").json()["items"] if row["id"] == "demo")
    response = client.post("/api/scenario-assignments", json={"baseline_id": "demo", "block_ids": baseline["example_block_ids"]})
    assert response.status_code == 201, response.text
    return response.json()


def load_files(client, *roles):
    return {role: client.get(f"/api/scenario-baselines/demo/example/{role}").json() for role in roles}


def submit(client, task, files, *, revision=None, name="Контроль"):
    return client.post("/api/scenarios", data={
        "assignment_id": task["id"], "assignment_version": task["version"] if revision is None else revision, "name": name,
    }, files={role: (f"{role}.json", json.dumps(content), "application/json") for role, content in files.items()})


def test_risk_profile_available_without_territory_or_run(tmp_path):
    settings = Settings(tmp_path / "data", tmp_path / "artifacts", config_dir=CONFIG)
    with TestClient(create_app(settings)) as transport:
        response = transport.get("/api/risk-profile")
    assert response.status_code == 200
    result = response.json()
    profile = json.loads((CONFIG / "scenario_risk.json").read_text(encoding="utf-8"))
    assert result["method_version"] == profile["version"]
    assert [row["id"] for row in result["criteria"]] == ["goals", "social", "environment", "transport", "legal", "investment"]
    for row in result["criteria"]:
        assert row == {
            "id": row["id"], "name": profile["groups"][row["id"]]["name"],
            "unit": profile["unit"], "scale": profile["scale"],
            "value": None, "status": "missing", "components": [],
        }


def test_buildings_only_and_aggregate_results(client):
    assert [item["id"] for item in client.get("/api/scenario-baselines").json()["items"]] == ["demo"]
    available = client.get("/api/scenario-baselines/demo/blocks").json()
    assert {row["properties"]["id"] for row in available["features"]} == {"block:0", "block:1"}
    task = assign(client)
    chosen, neighbour = task["contour_block_ids"]
    assert task["blocks"]["features"][0]["properties"]["id"] == chosen
    assert task["quarter_geometry_source"] == "data/blocks.geojson"
    original = json.loads((client.app.state.scenarios.settings.data_dir / "blocks.geojson").read_text())
    source_geometry = shape(original["features"][int(chosen.split(":")[1])]["geometry"])
    assert shape(task["blocks"]["features"][0]["geometry"]).equals(source_geometry)
    assert client.get(f"/api/scenario-assignments/{task['id']}?download=true").json() == task
    for role in ("buildings", "aggregates"):
        response = submit(client, task, load_files(client, role))
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["layer_status"]["services"] == "missing"
        assert result["routing_mode"] == "inherited"
        assert result["retained_service_counts"]["school"] == 1
        assert result["block_layers"]["population"][task["block_ids"][0]]["scenario"] == 20
        assert result["block_layers"]["fsi"][task["block_ids"][0]]["scenario"] == pytest.approx(.6, abs=1e-6)
        assert result["block_layers"]["population"][neighbour]["delta"] == 0
        assert result["criteria"][1]["value"] is None
        placed = result["transport"]["walk"]["population_scenario"]
        assert (placed["reachable_share"] is None) == (role == "aggregates")


def test_full_synthetic_result_and_export(client):
    task = assign(client)
    files = load_files(client, "buildings", "services", "roads", "assessment", "aggregates")
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    result = response.json()
    groups = result["criteria"]
    assert [entry["value"] for entry in groups] == pytest.approx([.5, .2, .2, .1, 1, .15], abs=1e-6)
    assert all(entry["is_synthetic"] for entry in groups)
    assert len(result["input_hashes"]) == 5
    assert result["method_version"] and result["network_version"]
    assert result["routing_mode"] == "replacement"
    assert result["transport"]["walk"]["scenario"]["minutes"] == pytest.approx(13)
    assert result["service_totals"]["scenario"]["school"] == {"demand": 100, "supplied": 80}
    assert next(row for row in result["indicators"] if row.get("number") == "9.1.2")["scenario"] == pytest.approx(.8)
    assert groups[4]["admissibility"] == "inadmissible"
    run = result["id"]
    exported = client.get(f"/api/scenarios/{run}?download=true")
    assert result == exported.json()
    assert exported.headers["Content-Disposition"].startswith("attachment;")
    for state, expected in (("baseline", .3), ("scenario", .6), ("delta", .3)):
        layer = client.get(f"/api/scenarios/{run}/layers/blocks", params={"metric": "fsi", "state": state}).json()
        row = next(feature for feature in layer["features"] if feature["properties"]["id"] == task["block_ids"][0])
        assert row["properties"]["value"] == pytest.approx(expected, abs=1e-6)
        assert layer["metadata"]["is_synthetic"]


def test_rejects_mismatched_assignment_and_geometry(client):
    task = assign(client)
    files = load_files(client, "buildings", "aggregates", "roads")
    assert submit(client, task, files, revision="another-revision").status_code == 422
    files["roads"]["assignment_version"] = "another-revision"
    assert submit(client, task, files).status_code == 422
    del files["roads"]["assignment_version"]
    files["buildings"]["features"][0]["geometry"]["coordinates"] = [0, 0]
    assert "границы задания" in submit(client, task, files).json()["detail"]
    files.pop("buildings")
    candidates = client.get("/api/scenario-baselines/demo/blocks").json()["features"]
    files["aggregates"]["blocks"][0]["geometry"] = next(
        item["geometry"] for item in candidates if item["properties"]["id"] not in task["block_ids"]
    )
    assert "граница отличается" in submit(client, task, files).json()["detail"]


def test_result_identity_tracks_files_and_passport(client):
    task = assign(client)
    files = load_files(client, "buildings", "roads")
    first = submit(client, task, files).json()
    assert submit(client, task, files).json() == first
    files["buildings"]["features"][0]["properties"]["population"] += 1
    second = submit(client, task, files).json()
    assert second["scenario_version"] != first["scenario_version"]
    files["roads"]["features"][0]["properties"]["modes"]["walk"]["time_min"] += 1
    third = submit(client, task, files).json()
    assert third["scenario_version"] != second["scenario_version"]

    model = client.app.state.scenarios.settings.configuration("scenario_risk.json")
    profile = json.loads(model.read_text())
    profile["version"] += "-test"
    model.write_text(json.dumps(profile))
    next_task = assign(client)
    assert task["version"] != next_task["version"]
    newer = submit(client, next_task, files).json()
    assert newer["method_version"] == profile["version"]
    assert newer["scenario_version"] != third["scenario_version"]
    assert client.get(f"/api/scenarios/{first['id']}").json() == first


def test_explicit_empty_keeps_outside_objects(client):
    task = assign(client)
    empty = {"type": "FeatureCollection", "features": []}
    response = submit(client, task, {"buildings": empty, "services": empty})
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["layer_status"]["services"] == "empty"
    assert result["layer_status"]["buildings"] == "empty"
    assert result["block_layers"]["population"][task["block_ids"][0]]["scenario"] == 0
    neighbour = next(identifier for identifier in task["contour_block_ids"] if identifier not in task["block_ids"])
    assert result["block_layers"]["population"][neighbour]["scenario"] == 80
    assert result["service_totals"]["scenario"]["school"] == {"demand": 80, "supplied": 80}


def test_demo_requires_fixed_source_quarters(client):
    source = client.app.state.scenarios.settings.data_dir / "blocks.geojson"
    source.unlink()
    assert client.get("/api/scenario-baselines").json()["items"] == []
    assert client.get("/api/scenario-baselines/demo/example/buildings").status_code == 404
