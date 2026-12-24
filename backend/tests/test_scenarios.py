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
        assert result["criteria"][1]["support_summary"]["loss"] is None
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


def test_assignment_snapshot_tracks_rules_and_catalog(client, monkeypatch):
    from vustbench_app.scenario_routes import Baseline
    original = Baseline.profile_inputs
    variation = {}

    def modified(self, support):
        passport, model, norms = original(self, support)
        return {**passport, **variation}, model, norms

    monkeypatch.setattr(Baseline, "profile_inputs", modified)
    settings = client.app.state.scenarios.settings
    files = load_files(client, "buildings", "roads", "services", "assessment")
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
    assert client.get(f"/api/scenarios/{result['id']}").json() == result


def legacy_generation(client):
    # Регрессии предыдущей методики выполняются с её собственным паспортом.
    path = client.app.state.scenarios.settings.configuration("scenario_risk.json")
    config = json.loads(path.read_text())
    config["block_evaluation"] = config["project_evaluation"]
    path.write_text(json.dumps(config))
    return generation(client)


def generation(client):
    old = assign(client)
    task = client.post("/api/scenario-assignments", json={"baseline_id": "demo", "block_ids": old["block_ids"],
                                                        "generation": True})
    assert task.status_code == 201, task.text
    return task.json()


def test_generation_admission(client, monkeypatch):
    from vustbench_app import scenario_routes
    task = legacy_generation(client)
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
    task = legacy_generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['lineage']['active'] == 5
    buildings = result["building_layers"]
    assert buildings["bounds"] == list(shape(task["blocks"]["features"][0]["geometry"]).bounds)
    assert [f["properties"]["id"] for f in buildings["baseline"]["features"]] == ["old:a"]
    assert [f["geometry"] for f in buildings["scenario"]["features"]] == [
        f["geometry"] for f in files["buildings"]["features"]]
    files["buildings"]["block_ids"] = ["block:wrong"]
    assert submit(client, task, files).status_code == 422
    del files["buildings"]["block_ids"]
    assert result['criteria'][2]['layer_id'] == 'social'
    social = result['criteria'][2]
    dimensions = {d["id"]: d for d in social["dimensions"]}
    assert social["support_summary"]["loss"] == dimensions["support"]["value"]
    assert dimensions["support"]["value"] == pytest.approx(.2)
    assert dimensions["housing"]["value"] == 0
    assert dimensions["housing"]["weight"] == .5
    assert social["value"] == pytest.approx(.1)
    assert result['block_layers']['social'] != result['block_layers']['demo:children']
    partial = submit(client, task, {'buildings': files['buildings']}).json()
    assert partial['criteria'][2]['value'] is None
    assert partial['criteria'][2]['components'][0]['components']
    assert client.get('/api/scenarios/' + result['id']).json() == result


def test_efficiency_and_preservation(client, monkeypatch):
    task, files = pilot_example(client, monkeypatch)
    result = submit(client, task, files).json()
    summary = result["management_efficiency"]
    assert summary["is_synthetic"] and summary["checks"] == []
    land_take, damage, social, changes, investment = result["criteria"]
    indicators = {row["id"]: row for row in result["indicators"]}
    for state in ("baseline", "scenario"):
        available, free, built = (indicators["indicator:" + key][state] for key in ("3","5","6"))
        assert land_take["available_ratio"][state] == pytest.approx(available / (free + built))
        assert free + built == pytest.approx(indicators["indicator:1"][state])
    assert [damage["value"], social["value"], investment["value"]] == pytest.approx([.3, .1, .2])
    expected = (land_take["value"] + .3 + .1 + changes["value"] + .2) / 5
    assert summary["score"] == pytest.approx(expected)
    assert summary["value"] == pytest.approx(1 - expected)
    assert summary["admissibility"] == "inadmissible"
    assert [g["id"] for g in summary["diagnostics"]] == ["legal", "transport"]
    assert indicators["expected_damage"]["unit"] == files["assessment"]["environment"]["damage_unit"]
    assert indicators["expected_damage"]["scenario"] == 30
    assert indicators["reference_damage"]["scenario"] == 100
    assert len(result["lineage"]["indicators"]) == 114
    files["services"]["features"][0]["geometry"] = files["buildings"]["features"][0]["geometry"]
    assert submit(client, task, files).status_code == 422
    assert client.get("/api/scenarios/" + result["id"]).json() == result


def test_generation_population(client):
    task = legacy_generation(client)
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
    assert first["criteria"][2]["value"] == 0
    assert second["service_totals"]["scenario"]["school"] == dict(demand=140, supplied=100)
    dimensions = {d["id"]: d for d in second["criteria"][2]["dimensions"]}
    assert dimensions["support"]["value"] == pytest.approx(.3918367347)
    assert dimensions["housing"]["value"] == pytest.approx(80/100 - 80/140)
    assert second["criteria"][2]["value"] == pytest.approx((.3918367347 + 80/100 - 80/140)/2)
    assert second["management_efficiency"]["value"] is None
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
    # Дополнительные места восстанавливают поддержку, обеспеченность жильём всё ещё ниже.
    assert final["criteria"][2]["dimensions"][0]["value"] == 0
    assert final["criteria"][2]["value"] == pytest.approx((80/100 - 80/140)/2)
    assert final["management_efficiency"]["components"][2]["contribution"] == pytest.approx((80/100 - 80/140)/10)
    assert client.get("/api/scenarios/" + first["id"]).json() == first
    assert client.get("/api/scenarios/" + second["id"]).json() == second


def test_generation_with_services_in_buildings(client):
    task = legacy_generation(client)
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
    extra = {"type": "Feature", "id": school["id"], "geometry": building["geometry"],
             "properties": dict(school, building_id=building["id"])}
    files["services"] = {"type": "FeatureCollection", "features": [extra]}
    assert submit(client, task, files).status_code == 422
    embedded.pop()
    mixed = submit(client, task, files)
    assert mixed.status_code == 201, mixed.text
    assert mixed.json()["service_totals"] == first["service_totals"]
    del files["services"]
    embedded.append(school)
    school["capacity"] = 60
    second = calculate()
    assert first["id"] != second["id"]
    assert first["criteria"][2]["value"] == second["criteria"][2]["value"] == pytest.approx((80/100 - 80/140)/2)
    assert first["criteria"][1]["value"] == second["criteria"][1]["value"] == .3
    assert first["service_totals"]["scenario"]["school"]["supplied"] == 100
    assert second["service_totals"]["scenario"]["school"]["supplied"] == 140
    next(f for f in embedded if f["service_type"] == "library")["capacity"] = 1
    third = calculate()
    assert third["criteria"][2]["value"] > second["criteria"][2]["value"]
    assert third["management_efficiency"]["components"][2]["contribution"] > 0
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

    task = legacy_generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    result = submit(client, task, files).json()
    path = client.app.state.scenarios.settings.configuration("scenario_risk.json")
    config = json.loads(path.read_text())
    risks = config["project_evaluation"]["risks"]
    risks[1]["weight"], risks[2]["weight"] = .1, .3
    path.write_text(json.dumps(config))
    changed = legacy_generation(client)
    assert changed["id"] != task["id"]
    revised = submit(client, changed, files).json()["management_efficiency"]
    assert revised["components"][1]["contribution"] == pytest.approx(.03)
    assert revised["components"][2]["contribution"] == pytest.approx(.03)
    assert result["management_efficiency"]["components"][1]["contribution"] == pytest.approx(.06)
    data = {"assignment_id": task["id"], "assignment_version": task["version"]}
    duplicate = [("buildings", ("file", json.dumps(files["buildings"])))] * 2
    assert client.post("/api/scenarios", data=data, files=duplicate).status_code == 422
    assert submit(client, task, files, revision="stale").status_code == 422
    assert submit(client, task, files, keep=True).status_code == 422
    assert submit(client, task, {**files, "blocks": task["blocks"]}).status_code == 422
    original = Baseline.inputs
    monkeypatch.setattr(Baseline, "inputs", lambda self: {**original(self), "land_use_rules.json": "updated"})
    assert legacy_generation(client)["baseline_version"] != task["baseline_version"]
    assert submit(client, task, files).status_code == 422
    assert client.get("/api/scenarios/" + result["id"]).json() == result


def test_generation_environment_and_services(client):
    task = legacy_generation(client)
    files = load_files(client, "buildings", "services", "assessment")
    service = files["services"]["features"][0]
    for field, value in (("area", 0), ("capacity", -1), ("capacity", 1.5), ("service_type", "unknown")):
        original = service["properties"][field]
        service["properties"][field] = value
        assert submit(client, task, files).status_code == 422
        service["properties"][field] = original
    service["properties"]["capacity"] = 0
    zero = submit(client, task, files)
    assert zero.status_code == 422 and "capacity" in zero.text
    del service["properties"]["capacity"]
    env = files["assessment"]["environment"]
    del env["expected_damage"]
    env.update(damage_parts=dict(project=2, neighbors=4), reference_damage=20)
    files["assessment"].pop("finance")
    result = submit(client, task, files).json()
    assert result["estimated_service_capacity"][0]["id"] == service["id"]
    land, damage = result["criteria"][:2]
    assert land["value"] is None and damage["value"] == pytest.approx(.3)
    assert damage["damage_parts"] == env["damage_parts"]
    assert result["criteria"][4]["value"] is None
    for conflict in ({"reference_damage": 0}, {"reference_damage_unit": "other"}, {"reference_period": 7}):
        env.update(conflict)
        missing = submit(client, task, files).json()["criteria"][1]
        assert missing["value"] is None and missing["reason"]
        env.pop(next(iter(conflict)))
        env["reference_damage"] = 20
    files["services"]["features"] = []
    empty = submit(client, task, files).json()
    assert empty["layer_status"]["services"] == "empty"
    assert empty["service_totals"]["scenario"]["school"] == dict(demand=100, supplied=80)


def test_building_assignment_version(client):
    task = legacy_generation(client)
    assert task["management_version"] == task["building_evaluation"]["version"] == "project-2"
    assert set(task["graphs"]) == {"walk", "car"}
    assert "goals" not in task["passport"] and "management" not in task["passport"]
    assert client.app.state.scenarios.read_assignment(task["id"]) == task
    assert task["passport"]["provision_method"] == "objectnat-buildings-1"
    assert [r["id"] for r in task["building_evaluation"]["risks"]] == [
        "land_take", "damage", "social", "changes", "investment"]


def test_pilot_catalog_and_measurements(client):
    task = legacy_generation(client)
    files = load_files(client, "buildings", "services")
    files["buildings"]["features"] = files["buildings"]["features"][:1]
    def run():
        response = submit(client, task, files)
        assert response.status_code == 201, response.text
        result = response.json()
        rows = {r["id"]: r for r in result["indicators"]}
        assert len(rows) == len(result["indicators"])
        assert len(result["lineage"]["indicators"]) == 114
        assert result["lineage"]["indicators"]["indicator:30"]["context_reason"]
        assert rows["indicator:30"]["visible"] is False
        assert not any(r["visible"] and r.get("number", "").startswith("4.") for r in rows.values())
        for key in ("indicator:1", "indicator:12", "indicator:16", "indicator:17", "indicator:50",
                    "indicator:56", "indicator:57", "indicator:74", "provision:pharmacy"):
            orig = result["lineage"]["indicators"][key]
            assert rows[key]["visible"] and rows[key]["number"] == orig["number"]
            assert rows[key]["unit"] == orig["unit"] and rows[key]["groups"]
        assert rows["indicator:74"]["source"]["baseline"]["threshold"] == rows["indicator:74"]["source"]["scenario"]["threshold"] > 0
        assert rows["fsi"]["delta"] == pytest.approx(rows["fsi"]["scenario"] - rows["fsi"]["baseline"])
        for key in ("fsi", "blocks:gsi", "blocks:mxi", "demolition", "construction"):
            assert rows[key]["visible"]
            assert "changes" in {r["criterion"] for r in rows[key]["dependencies"]}
        for key in ("indicator:1","indicator:3","indicator:4","indicator:5","indicator:6"):
            assert rows[key]["visible"] and rows[key]["dependencies"]
        assert len([r for r in rows.values() if r.get("number") == "7.6" and r["visible"]]) == 2
        return result, rows

    first, items = run()
    building = files["buildings"]["features"][0]["properties"]
    building.update(number_of_floors=4, build_floor_area=4*building["footprint_area"])
    second, revised = run()
    bid = task["block_ids"][0]
    for result, expected in ((first, .2), (second, .4)):
        assert result["block_layers"]["fsi"][bid]["scenario"] == pytest.approx(expected)
        assert "blocks:gsi" not in result["block_layers"]  # Точки зданий не задают объединение пятен.
    assert first["service_totals"] == second["service_totals"]
    assert revised["indicator:74"]["source"]["scenario"]["threshold"] == items["indicator:74"]["source"]["baseline"]["threshold"]


@pytest.mark.parametrize("occupied", [True, False])
def test_pilot_resident_layers_before_criteria(client, monkeypatch, occupied):
    from functools import partial
    import numpy as np
    import pandas as pd
    from vustbench_core import management
    from vustbench_core.scenario_calculation import calculate_scenario
    from vustbench_app.city_estimates import scenario_connectivity
    from vustbench_app.scenario_routes import _statistics

    store = client.app.state.scenarios
    task = legacy_generation(client)
    models = json.loads((store.root / "assignments" / task["id"] / "models.json").read_text())
    demo = store.baseline("demo")
    city, _, support, norms, services, files = demo.demo()
    blocks, spec = city.blocks, task["passport"]
    chosen, neighbor = blocks.index
    first = files["buildings"]["features"][0]
    first["properties"]["population"] = 3
    targets = spec["transport_targets"]["features"]
    targets.extend([dict(feature, id=kind, properties={"target_type": kind})
                    for kind, feature in [("train_station", first), ("bus_stop", targets[0])]])
    if not occupied:
        files["buildings"]["features"] = []
    spec["transport"]["walk"] = dict(target_types=["bus_stop", "train_station"],
                                    thresholds={"bus_stop": 5, "train_station": 5}, source="test")
    folder = store.settings.artifacts_dir / "intermodal" / "test"
    folder.mkdir(parents=True)
    pd.DataFrame({"can_board": True}, index=blocks.index).to_parquet(folder / "blocks.parquet")
    np.save(folder / "time_min.npy", [[0, 20], [10, 0]])
    observed = {}
    compute = management.project_efficiency

    def capture(method, criteria, baseline, scenario, *args, **kwargs):
        observed.update({k: scenario.indicators[k]["value"] for k in (
            "indicator:50", "indicator:56", "indicator:57", "indicator:74")})
        return compute(method, criteria, baseline, scenario, *args, **kwargs)

    monkeypatch.setattr(management, "project_efficiency", capture)
    evaluation = calculate_scenario(
        city, blocks.loc[[chosen]], blocks, spec, models["risk"], support, norms, services,
        demo.graphs(), {"buildings": files["buildings"]}, models["indicators"], is_synthetic=True,
        land_evaluator=lambda *_: {"network_version": "test"},
        connectivity_evaluator=partial(scenario_connectivity, store.settings, blocks),
    )
    expected = (1100 / 95, 3 / 95, 80 / 95, 100 * 83 / 95) if occupied else (10, 0, 1, 100)
    assert tuple(observed.values()) == pytest.approx(expected)
    rows, _, layers = _statistics(evaluation, blocks, models["indicators"], models["risk"])
    assert {r["id"]: r["scenario"] for r in rows if r["id"] in observed} == observed
    assert layers["indicator:50"][chosen]["baseline"] == 20
    if not occupied:
        assert all(layers[key][chosen]["scenario"] is None and layers[key][chosen]["delta"] is None
                   for key in observed)
        return
    assert layers["indicator:56"][chosen]["scenario"] == pytest.approx(3 / 15)
    assert layers["indicator:57"][chosen]["scenario"] == 0
    assert layers["indicator:57"][neighbor]["scenario"] == 1
    assert layers["indicator:74"][chosen]["scenario"] == 20
    assert layers["indicator:74"][neighbor]["scenario"] == 100


def test_pilot_different_compositions():
    from types import SimpleNamespace
    import pandas as pd
    from vustbench_app.scenario_routes import _statistics

    states = [SimpleNamespace(indicators={"service": dict(value=.5, composition=types, unit="б.р.")})
              for types in (["a"], ["a", "b"])]
    result = dict(records=states, measures=[{}, {}], support_blocks=[{}, {}], criteria=[])
    rows, _, _ = _statistics(result, pd.DataFrame(), [], {"building": True, "territory_aggregation": {}})
    assert rows[0]["delta"] is None and "Несопоставимые" in rows[0]["reason"]


def test_pilot_resident_layers_keep_only_comparable_changed_neighbors():
    from types import SimpleNamespace
    import pandas as pd
    from vustbench_app.scenario_routes import _statistics

    blocks = pd.DataFrame(index=["chosen", "same", "changed"])
    frames = [pd.DataFrame({"indicator:56": [0., .2, value]}, index=blocks.index) for value in (0., .4)]
    states = [SimpleNamespace(indicators={"indicator:56": {"value": value}}) for value in (.1, .3)]
    profile = {"building": True, "territory_aggregation": {}}
    evaluation = dict(records=states, measures=frames, support_blocks=[{}, {}], criteria=[], project_ids=["chosen"])
    layers = _statistics(evaluation, blocks, [], profile)[2]
    assert set(layers["indicator:56"]) == {"chosen", "changed"}
    states[1].indicators["indicator:56"]["composition"] = ["other"]
    layers = _statistics(evaluation, blocks, [], profile)[2]
    assert set(layers["indicator:56"]) == {"chosen"}
    assert layers["indicator:56"]["chosen"]["delta"] is None


def test_pilot_export(client):
    task = legacy_generation(client)
    response = submit(client, task, load_files(client, "buildings", "services"))
    assert response.status_code == 201, response.text
    result = response.json()
    assert result == client.get(f"/api/scenarios/{result['id']}?download=true").json()
    summary = result["management_efficiency"]
    assert summary["version"] == task["management_version"]
    assert summary["is_synthetic"] and summary["score"] is summary["value"] is None
    assert summary["admissibility"] == "inadmissible"
    assert len(result["criteria"]) == len(summary["components"]) == 5
    for part, criterion in zip(summary["components"], result["criteria"]):
        assert part["criterion_path"] == [criterion["id"]] and part["weight"] == .2
        for key in ("id", "name", "value", "source", "reason", "is_synthetic"):
            assert part[key] == criterion[key]
        if part["value"] is None:
            assert part["reason"] and part["contribution"] is None
        else:
            assert part["contribution"] == .2 * criterion["value"]
    assert "ущерб" in summary["components"][1]["reason"]
    assert "квартал" in summary["components"][4]["reason"]
    assert set(result["criteria"][2]["areas"]) == {"project", "neighbors"}


def pilot_example(client, monkeypatch):
    """Provide polygonal geometry and paired land predictions for the synthetic two-block city."""
    from dataclasses import replace
    from shapely.geometry import mapping
    from vustbench_app import scenario_routes

    task = legacy_generation(client)
    project, neighbor = task["contour_block_ids"]
    original = scenario_routes.calculate_scenario

    def footprints(points):
        return points.to_crs(32636).buffer(.5, cap_style="square").to_crs(4326)

    def evaluate(city, *args, **kwargs):
        buildings = city.buildings.copy()
        buildings.geometry = footprints(buildings.geometry)
        kwargs["land_evaluator"] = lambda *_: dict(
            selected_ids=[project], zone_ids=[project, neighbor],
            baseline={project: 60, neighbor: 40}, scenario={project: 35, neighbor: 45})
        return original(replace(city, buildings=buildings), *args, **kwargs)

    monkeypatch.setattr(scenario_routes, "calculate_scenario", evaluate)
    files = load_files(client, "buildings", "services")
    for feature in files["buildings"]["features"]:
        point = gpd.GeoSeries([shape(feature["geometry"])], crs=4326)
        feature["geometry"] = mapping(footprints(point).iloc[0])
        props = feature["properties"]
        floors = props["number_of_floors"]
        props.update(footprint_area=1, build_floor_area=floors, living_area=floors * .8, non_living_area=floors * .2)
    files.update(load_files(client, "assessment"))
    return task, files


def test_project_replaces_one_building_with_ten(client, monkeypatch):
    from shapely.geometry import mapping
    from vustbench_app import scenario_demo

    def residential(selected, files):
        return selected[["geometry"]].assign(functional_zone="r"), {"r": "RESIDENTIAL"}

    monkeypatch.setattr(scenario_demo, "generation_zones", residential)
    task, files = pilot_example(client, monkeypatch)
    project, neighbor = task["contour_block_ids"]
    template = files["buildings"]["features"][0]
    footprints = gpd.GeoSeries([box(345002, 6655002 + i * 4, 345003, 6655003 + i * 4)
                                for i in range(10)], crs=32636).to_crs(4326)
    files["buildings"]["features"] = [
        dict(template, id=f"new:{i}", geometry=mapping(foot)) for i, foot in enumerate(footprints)]
    files["assessment"].pop("plan")
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    result = response.json()
    rows = {r["id"]: r for r in result["indicators"]}
    layers = result["block_layers"]
    for key, delta in (("indicator:3", -9), ("indicator:4", 9), ("indicator:5", -9), ("indicator:6", 9)):
        assert rows[key]["delta"] * 1e6 == pytest.approx(delta)
        assert layers[key][project]["delta"] == pytest.approx(rows[key]["delta"])
        assert layers[key][neighbor]["delta"] == 0
    assert layers["blocks:gsi"][project]["baseline"] == pytest.approx(.001)
    assert layers["blocks:gsi"][project]["scenario"] == pytest.approx(.01)
    assert rows["construction"]["scenario"] == pytest.approx(20)
    assert rows["demolition"]["scenario"] == pytest.approx(300)
    assert result["criteria"][3]["value"] > 0
    assert result["management_efficiency"]["score"] is not None
    assert client.get(f"/api/scenarios/{result['id']}?download=true").json() == result


def test_pilot_recalculation(client, monkeypatch):
    from vustbench_core import scenario_calculation
    from vustbench_app import scenario_routes

    task, files = pilot_example(client, monkeypatch)
    def run(name):
        response = submit(client, task, files, name=name)
        assert response.status_code == 201, response.text
        return response.json()

    original_provision = scenario_calculation.service_provision

    def uncached(*args, **kwargs):
        return original_provision(*args, **{**kwargs, "cached_totals": None, "calculator": None})

    def compare(name):
        selective = run(name)
        with monkeypatch.context() as fresh:
            fresh.setattr(scenario_calculation, "service_provision", uncached)
            full = run(name + " заново")
        for key in ("indicators", "criteria", "block_layers", "layers", "management_efficiency", "service_reasons",
                    "transport", "service_totals", "block_support", "lineage"):
            assert full[key] == selective[key]
        return selective

    first = compare("Исходный проект")
    url = f"/api/scenarios/{first['id']}/layers/buildings"
    assert client.get(url, params={"metric": "population"}).status_code == 404
    for state in ("baseline", "scenario", "delta"):
        response = client.get(url, params={"metric": "provision:school", "state": state})
        assert response.status_code == 200, response.text
        homes = [f["properties"] for f in response.json()["features"]]
        assert homes
        if state != "delta":
            for bid, row in first["block_layers"]["provision:school"].items():
                local = [b for b in homes if b["block_id"] == bid]
                demand = sum(b["demand"] for b in local)
                supplied = sum(b["supplied_demands_within"] for b in local)
                assert row[state] == (supplied / demand if demand else None)
    total = first["management_efficiency"]
    assert total["value"] == pytest.approx(1 - sum(c["contribution"] for c in total["components"]))
    assert total["admissibility"] == "inadmissible"
    areas = first["criteria"][2]["areas"]
    for state in ("baseline", "scenario"):
        assert sum(a["service_totals"][state]["school"]["demand"] for a in areas.values()) == 100
    building, second = files["buildings"]["features"]
    building["geometry"] = second["geometry"]
    moved = compare("Перенос")
    assert moved["id"] != first["id"]
    building["properties"]["population"] = 48
    more = compare("Жители")
    assert more["service_totals"]["scenario"]["school"]["demand"] == 140
    files["services"]["features"].append(dict(files["services"]["features"][0], id="project:school",
                                               properties=dict(area=1, capacity=60, service_type="school")))
    final = compare("Вместимость")
    assert more["transport"] == final["transport"]
    for area in final["criteria"][2]["areas"].values():
        counts = area["service_totals"]["scenario"]["school"]
        assert area["provision"]["school"]["scenario"] == counts["supplied"] / counts["demand"]
    assert final["service_totals"]["scenario"]["school"]["supplied"] == 140
    assert final["service_totals"]["baseline"] == first["service_totals"]["baseline"]
    assert final["block_support"]["baseline"] == first["block_support"]["baseline"]
    original = scenario_routes.Baseline.inputs
    monkeypatch.setattr(scenario_routes.Baseline, "inputs", lambda self: {**original(self), "graph:walk": "next"})
    assert legacy_generation(client)["graphs"] != task["graphs"]
    assert submit(client, task, files).status_code == 422
    for result in (first, moved, more, final):
        assert client.get("/api/scenarios/" + result["id"]).json() == result


def test_pilot_restricted_area_and_estimates(client, monkeypatch):
    from vustbench_app.scenario_routes import Baseline
    original = Baseline.profile_inputs

    def restrict(self, support):
        passport, model, norms = original(self, support)
        passport["rules"] = [dict(id="reserve", field="restricted_m2", unit="м²", operator="max", limit=0,
                                  source="test", version="test", block_ids=passport["contour_block_ids"][:1],
                                  restricted_areas=passport["baseline_assessment"]["environment"]["natural_areas"])]
        return passport, model, norms

    monkeypatch.setattr(Baseline, "profile_inputs", restrict)
    task, files = pilot_example(client, monkeypatch)
    for service in files["services"]["features"]:
        service["properties"].pop("capacity", None)
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    result = response.json()
    legal = result["management_efficiency"]["diagnostics"][0]
    assert legal["value"] == 1
    assert legal["components"][0]["counts"]["scenario"]["violated"] == 2
    assert result["criteria"][2]["is_estimated"]
    assert result["management_efficiency"]["components"][2]["is_estimated"]


def test_city_project_cache_survives_restart(client, monkeypatch):
    from vustbench_app import scenario_routes
    from vustbench_app.block_provision import BlockProvision

    settings = client.app.state.scenarios.settings
    config = settings.configuration("scenario_risk.json")
    profile = json.loads(config.read_text())
    profile["block_evaluation"] = json.loads((Path(__file__).parents[2] /
        "packages/vustbench-core/tests/spatial-effects-10.json").read_text())
    config.write_text(json.dumps(profile))
    data = settings.data_dir
    blocks = gpd.read_file(data / "blocks.geojson")
    buildings = gpd.GeoDataFrame({"population_balanced": [5, 10]}, geometry=blocks.representative_point())
    buildings.to_file(data / "buildings.geojson")
    (data / "bn_service_types.json").write_text("[]")
    request = dict(baseline_id="city", block_ids=["block:1", "block:0"], generation=True)
    response = client.post("/api/scenario-assignments", json=request)
    assert response.status_code == 201, response.text
    task = response.json()
    files = load_files(client, "buildings")
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    first = response.json()

    def unexpected(*args, **kwargs):
        pytest.fail("Повторная подготовка паспорта, проверка геометрии или расчёт проекта")

    request["block_ids"].reverse()
    with monkeypatch.context() as guard:
        guard.setattr(BlockProvision, "for_settings", unexpected)
        guard.setattr(scenario_routes, "check_buildings", unexpected)
        guard.setattr(scenario_routes, "calculate_scenario", unexpected)
        assert client.post("/api/scenario-assignments", json=request).json() == task
        assert submit(client, task, files).json() == first
        scenario_routes._project_runtime.cache_clear()
        scenario_routes._file_digest.cache_clear()
        scenario_routes._source_blocks.cache_clear()
        with TestClient(create_app(settings)) as restarted:
            assert restarted.post("/api/scenario-assignments", json=request).json() == task
            assert submit(restarted, task, files).json() == first

    assert submit(client, task, files, name="Другой проект").json()["id"] != first["id"]
    files["buildings"]["features"][0]["properties"]["population"] += 1
    assert submit(client, task, files).json()["id"] != first["id"]
    assert client.post("/api/scenario-assignments", json={**request, "generation": False}).json()["id"] != task["id"]
    assert client.post("/api/scenario-assignments", json={**request, "test_profile": "park-preservation-1"}).status_code == 422
    with monkeypatch.context() as changed:
        changed.setitem(scenario_routes.VERSIONS, "blocksnet", "other")
        assert submit(client, task, files).status_code == 422
        assert client.post("/api/scenario-assignments", json=request).json()["id"] != task["id"]
    assert client.post("/api/scenario-assignments", json=request).json() == task
    for path in (settings.configuration("scenario_risk.json"), settings.configuration("social_support.json"),
                 settings.configuration("indicators.json"), data / "bn_service_types.json", data / "buildings.geojson"):
        path.write_bytes(path.read_bytes() + b"\n")
        assert submit(client, task, files).status_code == 422
        new = client.post("/api/scenario-assignments", json=request).json()
        assert new["id"] != task["id"]
        task = new
    (data / "walk.urbangraph").write_bytes(b"new graph snapshot")
    assert submit(client, task, files).status_code == 422
    assert client.post("/api/scenario-assignments", json=request).json()["graphs"] != task["graphs"]


@pytest.mark.parametrize("version,score", [("spatial-support-8", .83), ("spatial-risks-9", .865), ("spatial-effects-10", .135),
                                           ("spatial-effects-11", .09)])
def test_saved_block_results_keep_original_scores(client, version, score):
    from vustbench_core.datasets import fingerprint

    folder = client.app.state.scenarios.root / "runs" / ("a" * 64)
    folder.mkdir(parents=True)
    social = dict(id="social_damage", value=.17, weight=1 if version == "spatial-support-8" else .5)
    modules = [social] if social["weight"] == 1 else [social, dict(id="investment", value=.1, weight=.5)]
    saved = dict(schema_version="block-assessment-1", id=folder.name, criteria=modules,
                 passport=dict(building_evaluation=dict(spatial_version=version, modules=modules)),
                 scopes=dict(assessment=dict(row=dict(efficiency=score, social_damage=.17))))
    if version == "spatial-effects-11":
        modules.append(dict(id="environment", value=0))
        for module in modules:
            module["weight"] = 1/3
    if version in ("spatial-effects-10", "spatial-effects-11"):
        saved["layers"] = [dict(id="efficiency")]
    path = folder / "result.json"
    path.write_text(json.dumps(saved))
    for name in ("blocks", "block-inputs", "assessment"):
        (folder / (name + ".parquet")).write_bytes(b"fixture")
    manifest = {f.name: fingerprint([f]) for f in folder.iterdir()}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    url = "/api/scenarios/" + folder.name
    assert client.get(url).json() == saved
    path.write_text("{}")
    assert client.get(url).status_code == 422


def test_efficiency_layer_for_existing_result():
    from vustbench_app.block_assessment import with_efficiency_layer

    method = dict(spatial_version="spatial-effects-10", scale=[-1, 1])
    stored = dict(passport=dict(building_evaluation=method), layers=[dict(id="investment")])
    result = with_efficiency_layer(stored)
    assert [layer["id"] for layer in result["layers"]] == ["investment", "efficiency"]
    assert with_efficiency_layer(result) is result
    assert stored["layers"] == [dict(id="investment")]
    method["spatial_version"] = "spatial-risks-9"
    assert with_efficiency_layer(stored) is stored


def test_stale_effect_assignment(client, monkeypatch):
    store = client.app.state.scenarios
    task = generation(client)
    profile = store.profile_definition()
    assert task["building_evaluation"]["spatial_version"] == "spatial-effects-14"
    profile["block_evaluation"]["spatial_version"] = "spatial-risks-9"
    monkeypatch.setattr(store, "profile_definition", lambda: profile)
    response = submit(client, task, load_files(client, "buildings", "services"))
    assert response.status_code == 422 and "Устаревшая методика" in response.text


@pytest.mark.parametrize("price,expected", [(99999, -.00001), (250000, .6)])
def test_signed_land_export(client, monkeypatch, price, expected):
    from vustbench_app import scenario_routes

    calculate = scenario_routes.calculate_scenario

    def with_land(city, selected, *args, **kwargs):
        kwargs["land_evaluator"] = lambda *_: dict(
            selected_ids=list(selected.index), zone_ids=list(city.blocks.index),
            baseline=dict.fromkeys(city.blocks.index, 100000), scenario=dict.fromkeys(city.blocks.index, price))
        return calculate(city, selected, *args, **kwargs)

    monkeypatch.setattr(scenario_routes, "calculate_scenario", with_land)
    result = submit(client, generation(client), load_files(client, "buildings", "services")).json()
    url = "/api/scenarios/" + result["id"]
    row = result["scopes"]["assessment"]["row"]
    assert result["passport"]["building_evaluation"]["modules"][1]["version"] == "capitalization-effect-4"
    assert row["land_change_pct"] == pytest.approx((price - 100000) / 1000)
    assert row["investment"] == result["criteria"][1]["value"] == pytest.approx(expected)
    assert row["efficiency"] == pytest.approx((row["social_damage"] + row["investment"] + row["environment"]) / 3)
    from runpy import run_path
    exported_result = client.get(url + "?download=true").json()
    verify = run_path(str(Path(__file__).parents[2] / "scripts/verify_affected.py"))["verify"]
    assert verify(exported_result) == pytest.approx(row["efficiency"])
    table = exported_result["assessment"]
    ecology = result["criteria"][2]
    assert [r["unit"] for r in ecology["components"]] == ["дБ", "ч/день", "%"]
    keys = ["environment:noise", "environment:insolation", "environment:recreation"]
    assert [c["id"] for c in ecology["components"]] == keys
    assert row["environment"] == pytest.approx(sum(row[key] for key in keys) / 3)
    for part in ecology["components"]:
        assert part["weight"] == 1/3 and part["value"] == row[part["id"]]
        if part["id"] == "environment:recreation":
            assert "components" not in part
        else:
            parts = part["components"]
            assert [child["weight"] for child in parts] == [.7, .3]
            assert all(child["layer_id"] == part["id"] for child in parts)
            assert part["value"] == pytest.approx(sum(child["weight"] * child["value"] for child in parts))
        for side in ("baseline", "scenario"):
            assert part[side] == row[side + "." + part["id"]]
    exported = {r[table["columns"].index("block_id")]:dict(zip(table["columns"],r)) for r in table["rows"]}
    selected = result["scopes"]["assessment"]["selection"]
    assert client.get(url + "/blocks/scope:assessment").json()["selection"] == selected
    assert exported_result["scopes"]["assessment"]["selection"] == selected
    assert set(selected["investment"]["ids"]) == set(exported)
    assert selected["investment"]["count"] == len(exported)
    for name in ("noise", "insolation"):
        assert set(selected[name]["ids"]) == {i for i, r in exported.items() if abs(r["environment:" + name]) > 1e-12}
    assert set(result["environment"]["zone_ids"]) == set(exported)
    for key in ["environment", *keys]:
        features = client.get(url + "/layers/blocks", params={"metric":key}).json()["features"]
        assert len(features) == len(exported)
        for feature in features:
            props = feature["properties"]
            detail = client.get(url + "/blocks/" + props["id"]).json()
            assert props["value"] == detail[key] == pytest.approx(exported[props["id"]][key])
    assert all(r[table["columns"].index("investment")] == pytest.approx(expected) for r in table["rows"])
    assert [l["range"] for l in result["layers"] if l["id"] == "efficiency"] == [[-1, 1]]
    scores = client.get(url + "/layers/blocks?metric=efficiency").json()["features"]
    assert len(scores) == len(result["block_ids"])
    for feature in scores:
        props = feature["properties"]
        detail = client.get(url + "/blocks/" + props["id"]).json()
        assert props["value"] == detail["efficiency"] == pytest.approx((detail["risk"] + detail["investment"] + detail["environment"]) / 3)
    assert client.get(url + "/layers/blocks?metric=efficiency&state=delta").status_code == 422
    for feature in client.get(url + "/layers/blocks?metric=investment").json()["features"]:
        props = feature["properties"]
        detail = client.get(url + "/blocks/" + props["id"]).json()
        assert props["value"] == detail["investment"] == pytest.approx(expected)


def test_block_assessment(client, monkeypatch):
    from vustbench_core import scenario_calculation

    def unexpected(*args, **kwargs):
        pytest.fail("Запущена прежняя оценка")

    monkeypatch.setattr(scenario_calculation, "evaluate_risks", unexpected)
    task = generation(client)
    assert task["management_version"] == "project-3"
    assert client.post("/api/scenario-assignments", json=dict(baseline_id="demo", generation=True,
        management_version="project-2", block_ids=task["block_ids"])).status_code == 422
    files = load_files(client, "buildings", "services")
    response = submit(client, task, files)
    assert response.status_code == 201, response.text
    result = response.json()
    url = "/api/scenarios/" + result["id"]
    assert [r["id"] for r in result["criteria"]] == ["social_damage", "investment", "environment"]
    assert result["passport"]["building_evaluation"] == task["building_evaluation"]
    layers = {item["id"]: item for item in result["layers"]}
    for item in result["criteria"]:
        assert item["value"] == result["scopes"]["assessment"]["row"][item["id"]]
        assert item["direction"] == "higher_is_better"
        assert layers[item["id"]]["range"] == [-1, 1]
    for group in task["passport"]["social_groups"]:
        assert layers["risk:" + group]["range"] == [-1, 1]
    economic = result["criteria"][1]
    assert economic["value"] is None and economic["reason"]
    assert result["capitalization"]["bounds"] == result["scopes"]["project"]["bounds"]
    assert result["scopes"]["assessment"]["row"]["efficiency"] is None
    for metric in ("investment", "land_change_pct", "efficiency"):
        layer = client.get(url + "/layers/blocks", params={"metric": metric})
        assert layer.status_code == 200
        assert all(f["properties"].get("value") is None for f in layer.json()["features"])
    assert len(result["block_ids"]) == 2
    assert set(result["scopes"]) == {"project", "impact", "city", "assessment"}
    selection = result["scopes"]["assessment"]["selection"]
    assert selection["investment"]["status"] == "missing"
    assert selection["social_damage"]["impact"]["ids"] == result["scopes"]["impact"]["ids"]
    assert set(result["scopes"]["assessment"]["ids"]) == set().union(
        *(group["ids"] for group in selection["social_damage"].values()),
        selection["noise"]["ids"], selection["insolation"]["ids"], selection["recreation"]["block_ids"])
    assert task["passport"]["provision_method"] == "objectnat-buildings-1"
    pharmacy = next(layer for layer in result["layers"] if layer["id"] == "service:pharmacy")
    neighboring = client.get(url + "/layers/buildings?metric=footprints&zoom=16").json()["features"]
    assert neighboring and all(f["properties"]["block_id"] not in task["block_ids"] for f in neighboring)
    park = next(layer for layer in result["layers"] if layer["id"] == "service:park")
    for state, prefix in [("baseline", "old"), ("scenario", "project")]:
        assert pharmacy["providers"][state]["features"] == []
        assert result["scopes"]["project"]["row"][state + ".service:pharmacy"] == 0
        marker, = park["providers"][state]["features"]
        assert marker["geometry"]["type"] == "Point"
        assert marker["properties"]["id"] == prefix + ":park"
        homes = client.get(url + "/layers/buildings", params={"metric":"service:park","state":state,"zoom":16})
        assert homes.status_code == 200
        served = sum(f["properties"]["supplied_demands_within"] for f in homes.json()["features"]
                     if f["properties"]["block_id"] in task["block_ids"])
        assert served == marker["properties"]["supplied"] == 20
        assert 0 < marker["properties"]["supplied"] <= marker["properties"]["capacity"]
    city = result["scopes"]["city"]
    assert set(city["group_distributions"]) == set(task["passport"]["social_groups"])
    assert city["loss_any_group"] >= city["distribution"]["loss"]["blocks"]
    for name, scope in result["scopes"].items():
        area = client.get(url + "/blocks/scope:" + name).json()
        assert area["efficiency"] == scope["row"]["efficiency"]
        assert area["risk"] == scope["row"]["social_damage"]
        assert area["support"]["delta"] == scope["row"]["support_change"]
        assert sum(d["blocks"] for d in scope["distribution"].values()) == scope["count"]
    assert client.get(url + "/blocks/scope:unknown").status_code == 404
    assert client.get(url + "/layers/blocks?metric=support_change").status_code == 200
    assert client.get(url + "/blocks/no").status_code == 404
    layer = client.get(url + "/layers/blocks?metric=social_damage").json()
    values = {row["properties"]["id"]: row["properties"]["value"] for row in layer["features"]}
    download = client.get(url + "?download=true").json()
    export = {row["block_id"]: row for row in
              [dict(zip(download["assessment"]["columns"], data)) for data in download["assessment"]["rows"]]}
    assert set(values) == set(export) == set(result["block_ids"])
    impact_url = url + "/blocks/scope:impact"
    assert "changes" not in client.get(impact_url).json()
    assert client.get(url + "/layers/blocks?metric=social_damage&axis=0").status_code == 422
    assert client.get(url + "/layers/blocks?metric=support_change&axis=4").status_code == 422
    assert client.get(impact_url, params={"group": "unknown"}).status_code == 404
    for group in ["", *result["passport"]["passport"]["social_groups"]]:
        impact = client.get(impact_url, params={"group": group}).json()
        assert impact["change_group"] == group
        assert {r["id"] for r in impact["changes"]} == set(result["scopes"]["impact"]["ids"])
        for row in impact["changes"]:
            key = "change:" + group if group else "support_change"
            assert row["delta"] == export[row["id"]][key]
    for key in values:
        detail = client.get(url + "/blocks/" + key).json()
        assert detail["risk"] == values[key] == pytest.approx(export[key]["social_damage"])
        assert detail["efficiency"] is detail["investment"] is None
        assert detail["known"] == len(detail["groups"]) == 2
        for i, axis in enumerate(detail["axes"]):
            for state in ("baseline", "scenario"):
                assert axis[state] == pytest.approx(export[key][f"{state}:{i}"])
        for group in detail["groups"]:
            assert group["risk"] == group["delta"] == pytest.approx(export[key]["risk:" + group["id"]])
            assert group["children"][0]["children"][0]["baseline_weight"] == 1
        layers = {"support_change": detail["axes"]}
        layers.update({"change:" + g["id"]: g["children"] for g in detail["groups"]})
        for metric, axes in layers.items():
            for position, axis in enumerate(axes):
                response = client.get(url + "/layers/blocks", params={"metric": metric, "axis": position})
                assert response.status_code == 200
                by_id = {f["properties"]["id"]: f["properties"]["value"] for f in response.json()["features"]}
                assert by_id[key] == pytest.approx(axis["delta"])
    assert submit(client, task, files).json() == result
    path = client.app.state.scenarios.result_file(result["id"]).with_name("assessment.parquet")
    path.write_bytes(b"broken")
    assert client.get(url).status_code == 422
    assert submit(client, task, files).json() == result


def test_project_inventory_is_local_and_preserves_external_supply(tmp_path):
    import pandas as pd
    from vustbench_app.block_assessment import _project_inventory

    table = pd.DataFrame([
        ["baseline", "a", 1, 50, 5, 5], ["baseline", "b", 1, 300, 9, 9],
        ["scenario", "a", 0, 0, 6, 6], ["scenario", "b", 1, 300, 9, 9],
    ], columns=["state", "block_id", "shop.facilities", "shop.capacity", "shop.demand", "shop.supplied"])
    table.to_parquet(tmp_path / "block-inputs.parquet")
    rows = [dict(id="service:shop", service="shop"), dict(id="other", service="unknown")]
    _project_inventory(tmp_path / "result.json", ["a"], rows)
    assert rows[0]["local"]["baseline"]["capacity"] == 50
    assert rows[0]["local"]["scenario"] == dict(facilities=0, capacity=0, demand=6, supplied=6)
    assert "local" not in rows[1]


def test_scenario_progress(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from vustbench_app import scenario_routes

    task = generation(client)
    files = load_files(client, "buildings", "services")
    token = "b" * 32
    url = "/api/scenario-progress/" + token
    data = dict(assignment_id=task["id"], assignment_version=task["version"], name="Прогресс")
    payload = {key: (key+".json", json.dumps(content), "application/json") for key, content in files.items()}
    stages = []
    waiting, resume = Event(), Event()
    calculate = scenario_routes.calculate_scenario

    def observe(*args, **kwargs):
        progress = kwargs["progress"]

        def report(percent, stage, criterion=None):
            stages.append((percent, stage, criterion))
            progress(percent, stage, criterion)
            if percent == 55:
                waiting.set()
                assert resume.wait(10)
        return calculate(*args, **dict(kwargs, progress=report))

    monkeypatch.setattr(scenario_routes, "calculate_scenario", observe)

    def start(key=token):
        return client.post("/api/scenarios", params=dict(progress_id=key), data=data, files=payload)

    assert client.get(url).json() is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(start)
        try:
            assert waiting.wait(10)
            active = dict(stage="Капитализация земли", criterion="Экономический эффект")
            assert client.get(url).json() == dict(active, percent=55)
            assert client.get("/api/scenario-progress/" + "a"*32).json() is None
            assert start().status_code == 409
            queued = pool.submit(start, "c"*32)
            for _ in range(100):
                pending = client.get("/api/scenario-progress/" + "c"*32).json()
                if pending and pending.get("current"):
                    break
            assert pending == dict(percent=4, stage="Ожидание расчёта", criterion=None, current=active)
        finally:
            resume.set()
        result = future.result()
        assert queued.result().status_code == 201
    assert result.status_code == 201, result.text
    assert stages == sorted(stages, key=lambda pair: pair[0])
    assert any("Шум и инсоляция" in stage and criterion == "Экологический эффект"
               for _, stage, criterion in stages)
    assert any(criterion == "Социальный эффект" for _, _, criterion in stages)
    assert client.app.state.scenarios.active_stage is None
    assert client.get(url).json() is None
    assert start().json()["id"] == result.json()["id"]
    data["assignment_version"] = "invalid"
    assert start().status_code == 422
    assert client.get(url).json() is None


def test_failed_parallel_field_does_not_publish_run(client, monkeypatch):
    from contextlib import contextmanager
    from concurrent.futures import ThreadPoolExecutor
    from vustbench_app import scenario_routes
    from vustbench_core import environment

    @contextmanager
    def parallel(*args):
        with ThreadPoolExecutor(1, thread_name_prefix="scenario") as pool:
            yield None, pool, 1

    def fail(*args):
        from threading import current_thread
        assert current_thread().name.startswith("scenario")
        raise ValueError("Ошибка расчёта шума")

    monkeypatch.setattr(scenario_routes, "execution", parallel)
    monkeypatch.setattr(environment, "_noise_grid", fail)
    task = generation(client)
    files = load_files(client, "buildings", "services")
    token = "e" * 32
    result = client.post("/api/scenarios", params=dict(progress_id=token),
                         data=dict(assignment_id=task["id"], assignment_version=task["version"]),
                         files={k: (k+".json", json.dumps(v), "application/json") for k, v in files.items()})
    assert result.status_code == 422 and "Ошибка расчёта шума" in result.text
    store = client.app.state.scenarios
    assert not list((store.root / "runs").glob("*/result.json"))
    assert store.active_stage is None and client.get("/api/scenario-progress/" + token).json() is None


def test_new_variant_reuses_city_without_reopening_run(client, monkeypatch):
    from vustbench_app import scenario_cache, scenario_routes

    task = generation(client)
    files = load_files(client, "buildings", "services")
    payload = {key: (key+".json", json.dumps(content), "application/json") for key, content in files.items()}
    stages = []
    calculate = scenario_routes.calculate_scenario

    def observe(*args, **kwargs):
        def report(*event):
            stages.append(event)
        return calculate(*args, **dict(kwargs, progress=report))

    def launch(name):
        stages.clear()
        data = dict(assignment_id=task["id"], assignment_version=task["version"], name=name)
        response = client.post("/api/scenarios", data=data, files=payload)
        assert response.status_code == 201, response.text
        return response.json()

    monkeypatch.setattr(scenario_routes, "calculate_scenario", observe)
    control = launch("Контроль")
    monkeypatch.setattr(scenario_routes, "execution", lambda settings, _: scenario_cache.execution(settings, "demo"))
    for workers in [1, 2]:
        monkeypatch.setattr(scenario_cache, "resources", lambda options: (workers == 2, 1))
        actual = launch(str(workers))
        for key in ["criteria", "scopes", "layers", "checks", "environment"]:
            assert actual[key] == control[key]
        assert stages and [r[0] for r in stages] == sorted(r[0] for r in stages)
        path = client.app.state.scenarios.result_file(actual["id"]).with_name("execution.json")
        stats = json.loads(path.read_text())
        assert stats["workers"] == workers
        if workers == 2:
            assert stats["operations"]["parks_hits"] == 1
            assert stats["operations"]["sun_hits"]
            assert launch(str(workers))["id"] == actual["id"] and not stages
