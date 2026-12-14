import io
import json
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient

from vustbench_app.api import create_app
from vustbench_app.settings import Settings
from vustbench_app import workspaces


def collection(population=None):
    if population is not None:
        geometry = {"type": "Point", "coordinates": [15.02, 46.02]}
        properties = {"population_balanced": population}
    else:
        geometry = {"type": "Polygon", "coordinates": [[[15, 46], [15.1, 46], [15.1, 46.1], [15, 46.1], [15, 46]]]}
        properties = {}
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": geometry, "properties": properties},
    ]})


def test_territory_uses_an_isolated_model(tmp_path, monkeypatch):
    base = tmp_path / "source"
    base.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    (base / "buildings.geojson").write_text(collection(80))
    (base / "blocks.geojson").write_text(collection())
    (base / "bn_service_types.json").write_text("[]")
    catalog = Path(__file__).resolve().parents[2] / "config" / "social_support.json"
    (config / "social_support.json").write_bytes(catalog.read_bytes())
    (config / "indicators.json").write_text(json.dumps({"version": 1, "indicators": [
        {"id": "population", "name": "Население", "calculator": "city_statistic", "result_field": "population"},
    ]}))

    class Process:
        def __init__(self, args, **kwargs):
            self.code = workspaces.calculate_workspace(Path(args[-1]))

        def poll(self):
            return self.code

    monkeypatch.setattr(workspaces.subprocess, "Popen", Process)
    synthetic = tmp_path / "synthetic"
    synthetic.mkdir()
    (synthetic / "assessment.json").write_text(json.dumps({
        "land_take_m2": 5, "territory_area_m2": 50, "expected_damage": 25, "reference_damage": 100,
    }))
    settings = Settings(base, tmp_path / "artifacts", synthetic_data_dir=synthetic, config_dir=config)
    archive = io.BytesIO()
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("Territory/buildings.geojson", collection(120))
        zipped.writestr("Territory/blocks.geojson", collection())
        zipped.writestr("Territory/bn_service_types.json", '[]\n')
        zipped.writestr("__MACOSX/Territory/._blocks.geojson", "metadata")

    with TestClient(create_app(settings)) as client:
        criteria = {item["id"]: item for item in client.get("/api/criteria").json()["items"]}
        assert [(criteria[key]["value"], criteria[key]["is_synthetic"]) for key in ("ktw", "ked")] == [
            (0.1, True), (0.25, True),
        ]
        result = client.post("/api/workspaces/territory?name=New+territory", content=archive.getvalue())
        assert result.status_code == 202
        territory = result.json()["id"]
        assert client.get(f"/api/workspaces/{territory}").json()["status"] == "completed"
        view = f"/api/workspace-view/{territory}"
        city = client.get(f"{view}/city").json()
        assert city["name"] == "New territory"
        assert city["population"] == 120
        assert client.get(f"{view}/layers/blocks").json()["features"][0]["properties"]["population"] == 120

        result = client.get(f"/api/workspaces/{territory}/result").json()
        assert result["mode"] == "baseline"
        assert [(row["id"], row["status"]) for row in result["criteria"]] == [
            ("ktw", "not_applicable"), ("ked", "not_applicable"), ("ksd", "missing"),
        ]
        assert result["coverage"] == {
            "criteria_calculated": 0, "criteria_applicable": 1,
            "indicators_calculated": 1, "indicators_total": 1,
        }
        assert result["indicators"][0]["value"] == 120

        response = client.get(f"/api/workspaces/{territory}/result?download=true")
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.json() == result
        assert client.post("/api/workspaces/scenario", json={}).status_code == 405
        assert client.get(f"{view}/city").json()["population"] == 120
        assert client.get("/api/city").json()["population"] == 80

        with ZipFile(archive, "a") as zipped:
            zipped.writestr("Territory/assessment.json", json.dumps({
                "land_take_m2": 15, "territory_area_m2": 50,
                "expected_damage": 0, "reference_damage": 100,
            }))
        response = client.post("/api/workspaces/territory?name=New+assessment", content=archive.getvalue())
        assert response.status_code == 202
        identifier = response.json()["id"]
        result = client.get(f"/api/workspaces/{identifier}/result").json()
        assert [(row["value"], row["status"], row["is_synthetic"]) for row in result["criteria"]] == [
            (0.3, "ready", False), (0.0, "ready", False), (None, "missing", False),
        ]
        assert result["coverage"]["criteria_calculated"] == 2
    assert (base / "bn_service_types.json").read_text() == "[]"
