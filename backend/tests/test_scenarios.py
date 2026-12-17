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


def submit(client, task, files, *, revision=None, name="Контроль", keep=False):
    return client.post("/api/scenarios", data={
        "assignment_id": task["id"], "assignment_version": task["version"] if revision is None else revision, "name": name,
        **({"keep_services": "true"} if keep else {}),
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
            "value": None, "status": "disabled" if row["id"] == "goals" else "missing", "components": [],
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
    assert groups[0]["status"] == "disabled" and groups[0]["components"] == []
    assert all(groups[0][key] is None for key in ("baseline", "scenario", "value", "delta"))
    assert [entry["value"] for entry in groups[1:]] == pytest.approx([.2, .2, .1, 1, .15], abs=1e-6)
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
    trace = result["lineage"]
    assert trace["active"] == 5 and trace["missing"] == 0
    assert len(trace["indicators"]) == 114 and "goals" not in trace["criteria"]
    assert trace["indicators"]["indicator:36"]["context_reason"]
    assert trace["indicators"]["indicator:67"]["number"] == trace["indicators"]["indicator:66"]["number"]
    for group in groups[1:]:
        assert group["indicator_links"] == trace["criteria"][group["id"]]
        for link in group["indicator_links"]:
            assert any(r["criterion"] == group["id"] and r["path"] == link["path"]
                       for r in trace["indicators"][link["indicator"]]["dependencies"])
        if group["aggregation"] == "weighted_mean":
            assert sum(p["contribution"] for p in group["components"]) == pytest.approx(group["value"])
    assert trace["external"]["service:library"]["scenario"] == result["service_totals"]["scenario"]["library"]
    assert groups[1]["max_groups"]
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


def test_zones_only_and_combined(client):
    from vustbench_core.scenario_calculation import calculate_scenario
    from vustbench_core.scenario import replace_zones

    store = client.app.state.scenarios
    demo = store.baseline("demo")
    city, passport, support, norms, services, files = demo.demo()
    blocks = city.blocks
    selected = blocks.iloc[:1]
    zones = blocks[["geometry"]].assign(functional_zone="r")
    rules = {"r": "RESIDENTIAL", "i": "INDUSTRIAL"}
    layer = json.loads(selected[["geometry"]].assign(functional_zone="i").to_json())
    layer["replacement"] = "full"
    revised = replace_zones(zones, selected, layer, rules)
    definitions = json.loads((CONFIG / "indicators.json").read_text(encoding="utf-8-sig"))["indicators"]
    for inputs in [{"zones": layer}, {"zones": layer, "buildings": files["buildings"]}]:
        result = calculate_scenario(city, selected, blocks, passport, store.profile_definition(), support, norms,
                                    services, demo.graphs(), inputs, definitions, is_synthetic=True,
                                    zoning=(zones, revised, rules))
        before, after = result["records"]
        assert before.indicators["indicator:4"]["value"] > after.indicators["indicator:4"]["value"]
        assert before.indicators["indicator:6"]["value"] == after.indicators["indicator:6"]["value"]
        if "buildings" not in inputs:
            assert before.indicators["population"]["value"] == after.indicators["population"]["value"]
            assert result["service_totals"][0] == result["service_totals"][1]


def test_assignment_snapshot_and_old_result(client, monkeypatch):
    from vustbench_app.scenario_routes import Baseline
    original = Baseline.profile_inputs
    variation = {}

    def modified(self, support):
        passport, model, norms = original(self, support)
        return {**passport, **variation}, model, norms

    monkeypatch.setattr(Baseline, "profile_inputs", modified)
    settings = client.app.state.scenarios.settings
    file = settings.configuration("scenario_risk.json")
    current = json.loads(file.read_text())
    legacy = dict(current, version="scenario-risk-1")
    del legacy["lineage"], legacy["disabled"]
    file.write_text(json.dumps(legacy))
    old = assign(client)
    files = load_files(client, "buildings", "roads", "services", "assessment")
    previous = submit(client, old, files).json()
    assert previous["criteria"][0]["value"] == pytest.approx(.5)
    file.write_text(json.dumps(current))
    first = assign(client)
    result = submit(client, first, files).json()
    variation["horizon"] = 2
    second = assign(client)
    assert first["id"] != second["id"]
    variation["rules"] = [{**r, "version":"revision2"} for r in second["passport"]["rules"]]
    third = assign(client)
    assert second["id"] != third["id"]
    path = settings.configuration("indicators.json")
    catalog = json.loads(path.read_text(encoding="utf-8-sig"))
    catalog["calculations"]["indicator:111"]["services"].pop()
    path.write_text(json.dumps(catalog))
    assert assign(client)["id"] != third["id"]
    for snapshot in (result, previous):
        assert client.get(f"/api/scenarios/{snapshot['id']}").json() == snapshot


def generation(client):
    old = assign(client)
    task = client.post("/api/scenario-assignments", json={"baseline_id": "demo", "block_ids": old["block_ids"],
                                                        "generation": True})
    assert task.status_code == 201, task.text
    return task.json()


def test_generation_admission(client, monkeypatch):
    from vustbench_app import scenario_routes
    task = generation(client)
    rules = task["generation"]
    assert {f["properties"]["land_use"] for f in rules["zones"]["features"]} >= {"industrial", "residential"}
    for feature in rules["zones"]["features"]:
        props = feature["properties"]
        assert props["allowed_services"] == rules["services_by_class"].get(props["land_use"], [])
    assert "school" in rules["services_by_class"]["residential"]
    assert "school" not in rules["services_by_class"].get("industrial", [])
    files = load_files(client, "buildings", "services", "assessment")
    item = files["services"]["features"][0]
    good = item["geometry"]
    item["properties"].update(service_type="school", land_use="residential")
    item["geometry"] = files["buildings"]["features"][0]["geometry"]
    with monkeypatch.context() as m:
        m.setattr(scenario_routes, "calculate_scenario", lambda *a, **k: pytest.fail("unexpected calculation"))
        for extra in ("roads", "zones", "aggregates"):
            assert submit(client, task, {**files, extra: {}}).status_code == 422
        assert submit(client, task, {"services": files["services"]}).status_code == 422
        rejected = submit(client, task, files)
        assert rejected.status_code == 422
        assert all(t in rejected.json()["detail"] for t in (item['id'], 'school', 'ТП1', 'industrial', 'residential'))
    item["geometry"] = good
    repaired = submit(client, task, files)
    assert repaired.status_code == 201, repaired.text
    assert repaired.json()['layer_status']['zones'] == 'inherited'


def test_generation_complete_and_partial(client):
    task = generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['lineage']['active'] == 6
    buildings = result["building_layers"]
    assert buildings["bounds"] == list(shape(task["blocks"]["features"][0]["geometry"]).bounds)
    assert [f["properties"]["id"] for f in buildings["baseline"]["features"]] == ["old:a"]
    assert [f["geometry"] for f in buildings["scenario"]["features"]] == [
        f["geometry"] for f in files["buildings"]["features"]]
    files["buildings"]["block_ids"] = ["block:wrong"]
    assert submit(client, task, files).status_code == 422
    del files["buildings"]["block_ids"]
    assert result['criteria'][1]['layer_id'] == 'social'
    assert result['criteria'][1]['value'] == pytest.approx(.2)
    assert result['block_layers']['social'] != result['block_layers']['demo:children']
    partial = submit(client, task, {'buildings': files['buildings']}).json()
    assert partial['criteria'][1]['value'] is None
    assert partial['criteria'][1]['components'][0]['components']
    assert client.get('/api/scenarios/' + result['id']).json() == result


def test_efficiency_and_preservation(client):
    task = generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    result = submit(client, task, files).json()
    summary = result["management_efficiency"]
    assert summary["value"] == pytest.approx(.72, abs=1e-6), summary["components"]
    assert summary["score"] == pytest.approx(.28, abs=1e-6)
    assert result["criteria"][0]["value"] == pytest.approx(.2)
    assert not summary["target_objects"][0]["present"]
    assert summary["finance"]["values"]["npv"] == 10
    assert summary["is_synthetic"] and len(result["criteria"]) == 6
    assert len(result["lineage"]["indicators"]) == 114
    files["services"]["features"][0]["geometry"] = files["buildings"]["features"][0]["geometry"]
    assert submit(client, task, files).status_code == 422
    assert client.get("/api/scenarios/" + result["id"]).json() == result


def test_generation_population(client):
    task = generation(client)
    files = load_files(client, "buildings", "assessment")
    building = files["buildings"]["features"][0]
    files["buildings"]["features"] = [building]
    assert submit(client, task, files, keep=True).status_code == 422
    building["id"] = "old:a"

    def run(population, name, keep=True):
        building["properties"]["population"] = population
        response = submit(client, task, files, name=name, keep=keep)
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["routing_mode"] == result["layer_status"]["zones"] == "inherited"
        assert result["passport"]["generation"] == task["generation"]
        assert result["service_totals"]["baseline"]["school"] == dict(demand=100, supplied=100)
        return result

    first = run(20, "Исходное")
    second = run(60, "Дополнительные жители")
    assert first["block_layers"]["indicator:16"] == first["block_layers"]["population"]
    assert first["management_efficiency"]["value"] == pytest.approx(.82)
    assert second["service_totals"]["scenario"]["school"] == dict(demand=140, supplied=100)
    assert second["criteria"][1]["value"] == pytest.approx(.3918367347)
    assert second["management_efficiency"]["value"] == pytest.approx(.6281632653)
    assert run(60, "Дополнительные жители") == second
    other = run(60, "Повторный расчёт")
    for key in ("indicators", "criteria", "block_layers", "management_efficiency", "service_reasons"):
        assert second[key] == other[key]
    services = load_files(client, "services")["services"]
    files["services"] = services
    for feature in services["features"]:
        feature["properties"]["capacity"] = 140
    services["features"].append(dict(services["features"][0], id="project:school",
                                     properties=dict(area=1, capacity=60, service_type="school")))
    final = run(60, "Больше мест", keep=False)
    assert final["service_totals"]["scenario"]["school"] == dict(demand=140, supplied=140)
    assert final["criteria"][1]["value"] == 0
    assert final["management_efficiency"]["value"] == pytest.approx(.82)
    assert final["management_efficiency"]["target_objects"][0]["present"]
    assert client.get("/api/scenarios/" + first["id"]).json() == first
    assert client.get("/api/scenarios/" + second["id"]).json() == second


def test_generation_with_services_in_buildings(client):
    task = generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    building = files["buildings"]["features"][0]
    files["buildings"]["features"] = [building]
    services = files.pop("services")["features"]
    building["geometry"] = services[0]["geometry"]
    embedded = [dict(f["properties"], id=f["id"], capacity=140) for f in services]
    school = dict(id="project:school", service_type="school", capacity=20, area=1)
    embedded.append(school)
    building["properties"].update(services=embedded, population=60)
    assert submit(client, task, files, keep=True).status_code == 422

    def calculate():
        response = submit(client, task, files)
        assert response.status_code == 201, response.text
        result = response.json()
        features = result["building_layers"]["services"]["features"]
        assert len(features) == len(embedded)
        assert all(f["properties"]["building_id"] == building["id"] for f in features)
        indicator = next(row for row in result["indicators"] if row["id"] == "provision:school")
        assert indicator["scenario"] == pytest.approx((80 + school["capacity"]) / 140)
        return result

    first = calculate()
    school["capacity"] = 60
    second = calculate()
    assert first["id"] != second["id"]
    assert first["criteria"][0]["value"] > second["criteria"][0]["value"] == 0
    assert first["criteria"][1]["value"] == second["criteria"][1]["value"] == 0
    assert first["management_efficiency"]["value"] < second["management_efficiency"]["value"]
    next(f for f in embedded if f["service_type"] == "library")["capacity"] = 1
    third = calculate()
    assert third["criteria"][1]["value"] > 0
    assert third["management_efficiency"]["value"] < second["management_efficiency"]["value"]
    for change in (dict(area=1e6), dict(building_id="other"), dict(id=embedded[0]["id"]),
                   dict(geometry={"type": "Point", "coordinates": [0, 0]})):
        embedded[-1] = {**school, **change}
        assert submit(client, task, files).status_code == 422


def test_city_passport_is_scoped_without_changing_original():
    from vustbench_app.scenario_routes import _scope_city_passport

    rules = [{"id": "all"}, {"id": "one", "block_ids": ["a", "b"]}, {"id": "two", "block_ids": ["b"]}]
    activities = {"jobs": {"blocks": {"a": {"demand": 3}, "b": {"demand": 2}}}}
    passport = {"rules": rules, "baseline_assessment": {"activities": activities}}
    result = _scope_city_passport(passport, ["a", "b"], ["a"])
    assert result["rules"] == [{"id": "all"}, {"id": "one", "block_ids": ["a"]}]
    assert list(result["baseline_assessment"]["activities"]["jobs"]["blocks"]) == ["a"]
    assert rules[1]["block_ids"] == ["a", "b"]
    with pytest.raises(ValueError):
        _scope_city_passport(passport, ["a"], ["a"])


def test_generation_versions(client, monkeypatch):
    from vustbench_app.scenario_routes import Baseline

    task = generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    result = submit(client, task, files).json()
    path = client.app.state.scenarios.settings.configuration("scenario_risk.json")
    config = json.loads(path.read_text())
    config["management"]["control_example"]["weights"].update(time=.1, social=.4)
    path.write_text(json.dumps(config))
    changed = generation(client)
    assert changed["id"] != task["id"]
    assert submit(client, changed, files).json()["management_efficiency"]["value"] == pytest.approx(.75)
    data = {"assignment_id": task["id"], "assignment_version": task["version"]}
    duplicate = [("buildings", ("file", json.dumps(files["buildings"])))] * 2
    assert client.post("/api/scenarios", data=data, files=duplicate).status_code == 422
    assert submit(client, task, files, revision="stale").status_code == 422
    assert submit(client, task, files, keep=True).status_code == 422
    assert submit(client, task, {**files, "blocks": task["blocks"]}).status_code == 422
    original = Baseline.inputs
    monkeypatch.setattr(Baseline, "inputs", lambda self: {**original(self), "land_use_rules.json": "updated"})
    assert generation(client)["baseline_version"] != task["baseline_version"]
    assert submit(client, task, files).status_code == 422
    assert client.get("/api/scenarios/" + result["id"]).json() == result


def test_generation_environment_and_services(client):
    task = generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    service = files["services"]["features"][0]
    for field, value in (("area", 0), ("capacity", 0), ("capacity", 1.5), ("service_type", "unknown")):
        original = service["properties"][field]
        service["properties"][field] = value
        assert submit(client, task, files).status_code == 422
        service["properties"][field] = original
    del service["properties"]["capacity"]
    env = files["assessment"]["environment"]
    del env["expected_damage"]
    env.update(damage_parts=dict(project=2, neighbors=4), reference_damage=20)
    del files["assessment"]["finance"]["cash_flows"]
    result = submit(client, task, files).json()
    assert result["estimated_service_capacity"][0]["id"] == service["id"]
    land, damage = result["criteria"][2]["components"]
    assert land["value"] == pytest.approx(.1) and damage["value"] == pytest.approx(.3)
    assert damage["damage_parts"] == env["damage_parts"]
    assert result["criteria"][5]["value"] == pytest.approx(.15)
    for conflict in ({"reference_damage": 0}, {"reference_damage_unit": "other"}, {"reference_period": 7}):
        env.update(conflict)
        missing = submit(client, task, files).json()["criteria"][2]["components"]
        assert missing[0]["value"] == pytest.approx(.1) and missing[1]["value"] is None
        env.pop(next(iter(conflict)))
        env["reference_damage"] = 20
    files["services"]["features"] = []
    empty = submit(client, task, files).json()
    assert empty["layer_status"]["services"] == "empty"
    assert empty["service_totals"]["scenario"]["school"] == dict(demand=100, supplied=80)
