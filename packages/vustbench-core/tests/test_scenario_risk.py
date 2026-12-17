import json
from pathlib import Path

import pytest
from shapely import box

from vustbench_core.risk import RiskState, evaluate_risks, spb_profile, validate_passport


@pytest.fixture
def profile():
    path = Path(__file__).resolve().parents[3] / "config" / "scenario_risk.json"
    # Explicit compatibility profile for the original six-group examples.
    legacy = json.loads(path.read_text(encoding="utf-8"))
    legacy.pop("disabled", None)
    legacy.pop("lineage", None)
    legacy["version"] = "scenario-risk-1"
    return legacy


def ratings(profile, passport, baseline=None, scenario=None, transport=None, contour=None, **options):
    return {row["id"]: row for row in evaluate_risks(
        profile, passport, baseline or RiskState(), scenario or RiskState(), transport or {},
        contour if contour is not None else box(0, 0, 1000, 1000), **options,
    )}


def goal(identifier, unit, threshold, scale, direction="min"):
    return {"id": identifier, "indicator": identifier, "unit": unit, "threshold": threshold, "scale": scale,
            "direction": direction, "source": "Контрольные значения", "horizon": 2030}


def rule(identifier, field, limit, unit, operator="max", **scope):
    return {"id": identifier, "field": field, "limit": limit, "unit": unit, "operator": operator,
            "source": "Тестовое правило", "version": "test-1", **scope}


def finance_terms(**updates):
    return {"budget": 100, "npv_target": 20, "npv_scale": 100, "rate": 0, "periods": 1,
            "currency": "усл. ед.", "price_basis": "цены контрольного примера", "source": "Тестовый паспорт", **updates}


def measure(value, unit, **details):
    return {"value": value, "unit": unit, **details}


def support(value, composition=("test-1", "school"), **details):
    return {"value": value, "composition": composition, **details}


def routes(before, after):
    def metrics(values):
        return dict(zip(("reachable_share", "within_share", "minutes"), values))

    return {"baseline": metrics(before), "scenario": metrics(after),
            "delay_scale_minutes": 10, "threshold_minutes": 15}


def test_control_assessment_has_six_results(profile):
    passport = {
        "horizon": 2030, "goals": [goal("9.1.2", "б.р.", 0.9, 0.2), goal("green_area", "га", 100, 20)],
        "social_groups": ["families", "students"], "transport": {"walk": {}, "car": {}},
        "rules": [rule("height", "height", 20, "м"), rule("use", "land_use", ["housing"], "б.р.", "in")],
        "finance": finance_terms(),
    }
    baseline = RiskState(
        indicators={"9.1.2": measure(0.9, "б.р."), "green_area": measure(100, "га")},
        support={"families": support(0.8), "students": support(0.5)},
        buildings=[{"id": "house", "height": 20, "land_use": "housing"}],
        finance={"cost": 100, "cash_flows": [-100, 120], "source": "Тестовый поток B"},
    )
    scenario = RiskState(
        indicators={"9.1.2": measure(0.8, "б.р."), "green_area": measure(90, "га")},
        support={"families": support(0.6), "students": support(0.6)},
        buildings=[{"id": "house", "height": 24, "land_use": "housing"}],
        environment={"land_take_m2": 100_000, "expected_damage": 30, "reference_damage": 100,
                     "damage_unit": "усл. ед.", "source": "Тестовый экологический вход"},
        finance={"cost": 120, "cash_flows": [-120, 130], "source": "Тестовый поток S"},
    )
    result = ratings(profile, passport, baseline, scenario, {
        "walk": routes((1, 0.8, 10), (0.9, 0.6, 13)), "car": routes((1, 0.9, 7), (1, 0.9, 7)),
    }, is_synthetic=True)
    assert [row["value"] for row in result.values()] == pytest.approx([0.5, 0.2, 0.2, 0.1, 1, 0.15], abs=1e-6)
    assert [row["baseline"] for row in result.values()] == pytest.approx([0] * 6)
    for row in result.values():
        assert row["is_synthetic"]
        assert row["status"] == "ready"
        assert all(component["is_synthetic"] for component in row["components"])
    assert result["goals"]["components"][0]["indicator"] == "9.1.2"
    assert result["social"]["components"][1]["raw_value"] < 0
    assert result["legal"]["admissibility"] == "inadmissible"
    assert result["investment"]["components"][1]["scenario"] == 10
    json.dumps(result, ensure_ascii=False, allow_nan=False)


def test_required_missing_is_not_reweighted_and_zero_total_is_rejected(profile):
    partial = RiskState(environment={"land_take_m2": 100_000, "source": "Тестовый обмер"})
    method = {"weights": {"environment": {"damage": 0}}}
    result = ratings(profile, method, scenario=partial)
    assert result["environment"]["value"] is None
    assert result["environment"]["components"][0]["value"] == pytest.approx(0.1)
    assert result["environment"]["components"][1]["reason"]
    assert result["investment"]["value"] is None
    assert result["investment"]["reason"]
    with pytest.raises(ValueError, match="веса"):
        validate_passport(profile, {"weights": {"environment": {"land_take": 0, "damage": 0}}})
    with pytest.raises(ValueError, match="веса"):
        validate_passport(profile, {"goals": [{**goal("a", "га", 2, 1), "weight": 0}]})
    with pytest.raises(ValueError, match="веса"):
        validate_passport(profile, {"transport": {"walk": {"weight": 0}}})


def test_goals_check_direction_unit_and_horizon(profile):
    passport = {"horizon": 2030, "goals": [
        goal("over", "м", 20, 10, "max"), goal("inside", "га", [5, 10], 2, "range"),
        goal("outside", "га", [5, 10], 2, "range"), goal("dated", "га", 5, 5), goal("units", "га", 5, 5),
    ]}
    scenario = RiskState(indicators={
        "over": measure(17, "м"), "inside": measure(7, "га"), "outside": measure(4, "га"),
        "dated": measure(5, "га", horizon=2040), "units": measure(1, "м²"),
    })
    result = ratings(profile, passport, scenario=scenario)["goals"]
    assert result["value"] is None
    assert [row["value"] for row in result["components"]] == [0, 0, 0.5, None, None]
    assert result["components"][0]["raw_value"] == pytest.approx(-0.3)


def test_social_profiles_compare_inputs_in_addition_to_coverage(profile):
    passport = {"social_groups": ["a", "b", "c"]}
    old = RiskState(support={"a": support(0.8, coverage=0.8), "b": support(0.8, coverage=0.8), "c": support(0.5)})
    new = RiskState(support={"a": support(0.6, coverage=0.8), "b": support(0.6, ("other",), coverage=0.8),
                             "c": support(None)})
    result = ratings(profile, passport, old, new)["social"]
    assert result["value"] is None
    assert result["components"][0]["value"] == pytest.approx(0.2)
    assert result["components"][0]["operation"] == "k_sd"
    assert result["components"][1]["scenario"] == 0.6
    assert result["components"][1]["value"] is None
    assert "различается" in result["components"][1]["reason"]
    assert "четыре" in result["components"][2]["reason"]


def test_environment_unions_polygons_and_preserves_unclipped_damage(profile):
    old = RiskState(environment={"natural_areas": [box(0, 0, 100, 500), box(25, 0, 130, 500)], "source": "Слой B"})
    new = RiskState(environment={"natural_areas": [box(0, 0, 30, 500), box(150, 100, 160, 120)], "source": "Слой S",
                                 "expected_damage": 150, "reference_damage": 100, "damage_unit": "усл. ед.",
                                 "is_synthetic": True})
    result = ratings(profile, {}, old, new)["environment"]
    take, damage = result["components"]
    assert take["normalization"]["numerator"] == 50_000
    assert take["normalization"]["unit"] == "м²"
    assert damage["scenario"] == 1.5
    assert damage["value"] == 1
    assert result["value"] == pytest.approx(0.525)
    assert result["is_synthetic"]
    new.environment["reference_damage"] = 0
    missing = ratings(profile, {}, old, new, contour=box(0, 0, 0, 0))["environment"]
    assert missing["value"] is None
    assert all(row["value"] is None for row in missing["components"])
    new.environment.update(reference_damage=100, reference_damage_unit="м²")
    assert ratings(profile, {}, old, new)["environment"]["components"][1]["value"] is None


def test_transport_distinguishes_full_loss_missing_graph_and_isolation(profile):
    modes = {"walk": {}, "car": {}}
    result = ratings(profile, {"transport": modes}, transport={
        "walk": routes((1, 1, None), (0, 0, None)),
        "car": {"reason": "Недоступен автомобильный граф."},
    })["transport"]
    walk, drive = result["components"]
    assert result["value"] is None
    assert walk["value"] == 1
    assert walk["components"][2]["value"] is None
    assert drive["value"] is None
    assert drive["reason"] == "Недоступен автомобильный граф."
    isolated = ratings(profile, {"transport": {"walk": {}}},
                       transport={"walk": routes((0, 0, None), (0, 0, None))})["transport"]
    assert isolated["value"] is None
    assert isolated["components"][0]["components"][0]["scenario"] == 0


def test_legal_confirmed_violation_precedes_incomplete_check(profile):
    height = rule("height", "height", 20, "м", block_ids=["A"])
    use = rule("use", "land_use", ["housing"], "б.р.", "in")
    base = RiskState(buildings=[{"id": "house", "block_id": "A", "height": 22, "land_use": "housing"}])
    scenario = RiskState(buildings=[
        {"id": "house", "block_id": "A", "height": 24}, {"id": "other", "block_id": "B", "height": 40},
    ])
    result = ratings(profile, {"rules": [height, use]}, base, scenario)["legal"]
    assert result["value"] == 1
    assert result["admissibility"] == "inadmissible"
    assert result["counts"]["scenario"] == {"violated": 1, "unknown": 2, "checked": 1,
                                            "applicable": 3, "violation_ratio": 1}
    check = result["components"][0]["components"][0]
    assert check["normalization"]["limit"] == 20
    assert check["version"] == "test-1"
    assert check["present_in_baseline"]
    assert check["scenario"] == 24
    assert ratings(profile, {}, base, scenario)["legal"]["value"] is None
    assert ratings(profile, {"rules": [use]}, base, RiskState(buildings=[]))["legal"]["value"] == 0
    assert ratings(profile, {"rules": [height]}, base, RiskState())["legal"]["value"] is None


def test_legal_preserves_known_neighbor_checks_with_an_aggregate(profile):
    neighbor = {"id": "neighbor", "block_id": "B", "height": 24}
    old = RiskState(buildings=[{"id": "demolished", "block_id": "A", "height": 12}, neighbor])
    new = RiskState(buildings=[neighbor], missing_building_blocks={"A"})
    inside = rule("inside", "height", 20, "м", block_ids=["A"])
    outside = rule("outside", "height", 20, "м", block_ids=["B"])
    result = ratings(profile, {"rules": [inside, outside]}, old, new)["legal"]
    assert result["value"] == 1
    assert result["components"][0]["value"] is None
    assert result["components"][0]["components"][0]["scenario_check"] == "unknown"
    assert result["components"][1]["value"] == 1
    assert result["missing_building_blocks"]["scenario"] == ["A"]
    outside["limit"] = 30
    assert ratings(profile, {"rules": [outside]}, old, new)["legal"]["value"] == 0
    unscoped = rule("all", "height", 30, "м")
    assert ratings(profile, {"rules": [unscoped]}, old, new)["legal"]["value"] is None


def test_investment_discounts_and_keeps_known_budget_component(profile):
    passport = {"finance": finance_terms(rate=0.1, npv_target=-10)}
    scenario = RiskState(finance={"cost": 120, "cash_flows": [-120, 110], "source": "Тестовый поток S"})
    result = ratings(profile, passport, scenario=scenario)["investment"]
    assert result["components"][1]["scenario"] == pytest.approx(-20)
    assert result["components"][1]["normalization"]["rate"] == 0.1
    assert result["value"] == pytest.approx(0.15)
    scenario.finance["cash_flows"] = [-120]
    result = ratings(profile, passport, scenario=scenario)["investment"]
    assert result["value"] is None
    assert result["components"][0]["value"] == pytest.approx(0.2)
    assert result["components"][1]["reason"]


def test_spb_risk_is_loss_of_total_capitalization_with_separate_area_details(profile):
    data = {"selected_ids": ["A"], "baseline": {"A": 100, "B": 900}, "scenario": {"A": 150, "B": 600}}
    city = spb_profile(profile)
    result = ratings(city, {}, capitalization=data)["investment"]
    total, project, neighbors = result["components"]
    assert result["methodology_version"] == "spb-capitalization-1"
    assert result["value"] == total["value"] == 0.25
    assert (total["baseline"], total["scenario"], total["delta"], total["change_pct"]) == (1000, 750, -250, -25)
    assert project["value"] == 0 and project["change_pct"] == 50
    assert neighbors["value"] == pytest.approx(1 / 3)
    assert profile["version"] == "scenario-risk-1"
    assert ratings(profile, {}, capitalization=data)["investment"]["value"] is None
    with pytest.raises(ValueError, match="веса"):
        validate_passport(city, {"weights": {"investment": {"total": 0.5}}})


@pytest.mark.parametrize("price, risk", [(100, 0), (0, 1), (250, 0)])
def test_spb_empty_neighbor_area_does_not_block_score(profile, price, risk):
    data = {"selected_ids": ["A"], "baseline": {"A": 100}, "scenario": {"A": price}}
    result = ratings(spb_profile(profile), {}, capitalization=data)["investment"]
    assert result["value"] == risk
    assert result["components"][2]["value"] is None
    assert result["components"][2]["reason"]


@pytest.mark.parametrize("missing", [None, -1, float("inf"), float("nan")])
def test_spb_partial_zone_only_exports_comparable_sums(profile, missing):
    data = {"selected_ids": ["A"], "baseline": {"A": 100, "B": 300}, "scenario": {"A": 80, "B": missing}}
    result = ratings(spb_profile(profile), {}, capitalization=data)["investment"]
    total, project, neighbors = result["components"]
    assert result["value"] is total["value"] is neighbors["value"] is None
    assert total["baseline"] == 400
    assert total["scenario"] is total["delta"] is total["change_pct"] is None
    assert total["coverage"] == {"comparable": 1, "total": 2, "share": 0.5}
    assert total["comparable"] == {"baseline": 100, "scenario": 80, "delta": -20}
    assert project["value"] == pytest.approx(0.2)
    json.dumps(result, allow_nan=False)


def test_spb_zero_baseline_unmatched_ids_and_missing_source(profile):
    city = spb_profile(profile)
    data = {"selected_ids": ["A"], "baseline": {"A": 0}, "scenario": {"A": 50}}
    result = ratings(city, {}, capitalization=data)["investment"]
    assert result["value"] is None and result["components"][0]["change_pct"] is None
    assert result["components"][0]["delta"] == 50
    data.update(selected_ids=["A", "B"], baseline={"B": 10})
    result = ratings(city, {}, capitalization=data)["investment"]
    assert result["value"] is None and result["components"][0]["coverage"]["comparable"] == 0
    error = {"reason": "Недоступен граф."}
    assert ratings(city, {}, capitalization=error)["investment"]["reason"] == error["reason"]


def test_disabled_goals_skip_evaluation(monkeypatch):
    from vustbench_core import risk
    current = json.loads((Path(__file__).resolve().parents[3] / "config/scenario_risk.json").read_text())
    monkeypatch.setattr(risk, "_goals", lambda *args: pytest.fail("disabled goals were evaluated"))
    result = ratings(current, {"goals": [goal("9.1.2", "б.р.", .9, .2)]})
    assert result == ratings(current, {})
    assert result["goals"]["status"] == "disabled"
    assert result["goals"]["value"] is result["goals"]["delta"] is None


def test_equal_area_shift_and_violation_history(profile):
    original = RiskState(buildings=[{"id":"a","height":25},{"id":"b","height":10}],
                         environment={"natural_areas":[box(0,0,500,1000)], "source":"B"})
    project = RiskState(buildings=[{"id":"a","height":25},{"id":"b","height":21}],
                        environment={"natural_areas":[box(100,0,600,1000)], "source":"S",
                                     "expected_damage":30,"damage_unit":"unit","reference_damage":100})
    result = ratings(profile, {"rules":[rule("height","height",20,"м")]}, original, project)
    env = result["environment"]
    assert [r["value"] for r in env["components"]] == pytest.approx([.1,.3])
    assert env["value"] == pytest.approx(.2)
    checks = result["legal"]["components"][0]["components"]
    assert [r["violation_change"] for r in checks] == ["persistent","new"]
    del project.environment["reference_damage"]
    assert ratings(profile, {}, original, project)["environment"]["value"] is None


def test_social_deficit_and_loss(profile):
    old = RiskState(support={"a": support(.8), "b": support(.4)})
    new = RiskState(support={"a": support(.6), "b": support(.5)})
    result = ratings(profile, {"social_groups": ["a", "b"]}, old, new)["social"]
    assert result["value"] == pytest.approx(.2)
    a, b = result["components"]
    assert a["deficit"]["scenario"] == .4
    assert b["deficit"]["scenario"] == .5 and b["value"] == 0
