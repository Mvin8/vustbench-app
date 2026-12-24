import json
from pathlib import Path

import pytest
from shapely import box

from vustbench_core.risk import RiskState, evaluate_risks, spb_profile, validate_passport


@pytest.fixture
def profile():
    path = Path(__file__).resolve().parents[3] / "config" / "scenario_risk.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile["block_evaluation"] = json.loads(Path(__file__).with_name("spatial-effects-10.json").read_text())
    profile["disabled"] = []  # Проверка целей в обычном сценарии.
    return profile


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
    assert result["methodology_version"] == "spb-capitalization-2"
    assert result["value"] == total["value"] == 0.25
    assert (total["baseline"], total["scenario"], total["delta"], total["change_pct"]) == (1000, 750, -250, -25)
    assert project["value"] == 0 and project["change_pct"] == 50
    assert neighbors["value"] == pytest.approx(1 / 3)
    assert profile["version"] == "scenario-risk-2"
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


def test_building_method_contract(profile):
    from copy import deepcopy
    from vustbench_core.risk import validate_building_profile

    method = profile["project_evaluation"]
    validate_building_profile(method)
    for field in ("source", "walk_source", "park_source"):
        with pytest.raises(ValueError):
            validate_building_profile({**method, field: ""})
    for value in (0, -1, True, "0.2", float("nan"), .3):
        invalid = deepcopy(method)
        invalid["risks"][0]["weight"] = value
        with pytest.raises(ValueError):
            validate_building_profile(invalid)
    for rows in (method["risks"][:-1], method["risks"] + method["risks"][:1]):
        with pytest.raises(ValueError):
            validate_building_profile({**method, "risks": rows})


def pilot(profile):
    profile = spb_profile(profile)
    return dict(profile, building=profile["project_evaluation"], disabled=["goals"])


def test_pilot_social(profile):
    def group(b, s, comp=("test-1", "school")):
        return ratings(pilot(profile), {"social_groups": ["g", "h"]},
                       RiskState(support={"g": support(b), "h": support(1)}),
                       RiskState(support={"g": support(s, comp), "h": support(.97)}))["social"]

    for b, s, expected in ((.3,.8,.03), (1,.8,.2), (.8,.2,.6)):
        assert group(b, s)["value"] == pytest.approx(expected)
        assert group(b, s)["max_groups"] == (["g"] if b > s else ["h"])
    assert group(.3, None)["value"] is None
    assert group(.3, .7, ("library",))["value"] is None
    assert group(.3, None)["components"][1]["value"] == pytest.approx(.03)


def test_pilot_projection_and_damage(profile):
    import geopandas as gpd
    from shapely import Point, union_all
    from vustbench_core.scenario_calculation import footprint_impact

    area = box(0, 0, 1000, 1000)
    nature = union_all([box(0, 0, 200, 1000), box(0, 0, 50, 900)])
    def frame(*shapes):
        return gpd.GeoDataFrame(geometry=list(shapes), crs=3857)
    before = frame(box(0, 0, 100, 300))
    after = frame(box(0, 100, 100, 700), box(0, 200, 100, 300))
    impact = footprint_impact(before, after, nature, area, 3857)
    assert impact["released_m2"] == 10000 and impact["new_m2"] == 40000
    assert impact["nature_share"] == .2
    for reference in (None, 10):
        state = RiskState(environment=dict(occupation=impact, reference_damage=reference,
                                            expected_damage=9, damage_unit="руб.", source="test"))
        group = ratings(pilot(profile), {}, scenario=state)["environment"]
        assert group["measurements"]["nature:lost"]["scenario"] == 40000
        assert group["components"][1]["value"] == (.9 if reference else None)
    assert footprint_impact(before, after, None, area, 3857) is None
    assert footprint_impact(before, frame(Point(0, 0)), nature, area, 3857) is None
    zero = footprint_impact(before, after, box(2000, 0, 3000, 100), area, 3857)
    assert zero["project_share"] == 0 and zero["nature_share"] is None


def test_pilot_transport(profile):
    settings = {m: {"source": "test", "delay_scale_minutes": 10} for m in ("walk", "car")}
    def pair(a, z, t):
        return dict(baseline=dict(minutes=10, reachable_share=1), scenario=dict(minutes=t, reachable_share=1),
                    population_baseline=dict(within_share=a), population_scenario=dict(within_share=z))
    routes = {"walk": pair(.9, .7, 12), "car": pair(.7, .7, 10)}
    def result():
        return ratings(pilot(profile), {"transport": settings}, transport=routes)["transport"]
    assert result()["components"][0]["value"] == pytest.approx(.2333333333)
    assert result()["value"] == pytest.approx(.1666666667)
    settings["walk"].pop("source")
    assert result()["value"] is None
    settings["walk"]["source"] = "test"
    routes["walk"]["scenario"]["minutes"] = None
    assert result()["value"] is None
    routes["walk"]["scenario"]["reachable_share"] = 0
    assert result()["components"][0]["value"] == 1
    del routes["car"]
    assert result()["value"] is None


def test_pilot_legal(profile):
    limits = [rule("density", "fsi", .3, "б.р."), rule("height", "number_of_floors", 5, "эт.")]
    def assess(fsi, height, rules=limits):
        def state(value, floors):
            return RiskState(buildings=[dict(id="house", block_id="1", number_of_floors=floors)],
                             block_metrics=[dict(id="1", block_id="1", fsi=value)])
        return ratings(pilot(profile), {"rules": rules}, state(.2, 4), state(fsi, height))["legal"]
    result = assess(.4, None)
    assert result["value"] == 1 and result["admissibility"] == "inadmissible"
    assert result["counts"]["scenario"]["unknown"] == 1
    assert result["components"][0]["components"][0]["violation_change"] == "new"
    assert result["measurements"]["legal:violations"]["scenario"] == 1
    assert assess(.3, 5)["value"] == 0
    assert assess(.3, None)["value"] is None
    assert assess(.2, 1, [])["value"] is None
    assert assess(.2, 1, [dict(limits[0], block_ids=["99"])])["value"] is None


def test_pilot_investment(profile):
    def result(after, before=None):
        data = dict(zone_ids=["p", "n"], selected_ids=["p"], scenario=after,
                    baseline=before if before is not None else {"p": 60, "n": 40})
        return ratings(pilot(profile), {}, capitalization=data)["investment"]
    investment = result({"p": 35, "n": 45})
    assert investment["value"] == .2
    total = investment["components"][0]
    assert (total["baseline"], total["scenario"]) == (100, 80)
    assert result({"p": 80, "n": 45})["value"] == 0
    assert result({"p": 80, "n": 45}, {"p": 0, "n": 0})["value"] is None
    missing = result({"p": 35})
    assert missing["value"] is None and missing["components"][0]["coverage"]["comparable"] == 1


def test_support_comparison(profile):
    def compare(before, after):
        return ratings(profile, {"social_groups": list(before)}, RiskState(support=before),
                       RiskState(support=after))["social"]["support_summary"]

    def groups(*values):
        return {key: support(value) for key, value in zip("abc", values)}

    row = compare(groups(.8, .8, .8), groups(.95, .9, .55))
    assert row["baseline"]["min_groups"] == row["baseline"]["max_groups"] == list("abc")
    assert row["scenario"]["mean"] == pytest.approx(.8)
    assert row["scenario"]["min_groups"] == ["c"]
    assert row["scenario"]["max_groups"] == ["a"]
    assert [row["mean_delta"], row["gap_delta"], row["loss"]] == pytest.approx([0, .4, .25])
    assert row["loss_groups"] == ["c"]
    improved = compare(groups(.4, .6), groups(.5, .7))
    assert [improved["mean_delta"], improved["gap_delta"], improved["loss"]] == pytest.approx([.1, 0, 0])
    assert improved["loss_groups"] == []
    assert compare(groups(.8, .7), groups(.6, .5))["loss_groups"] == ["a", "b"]
    missing = compare(groups(.8, .8), groups(.7, None))
    assert missing["scenario"]["mean"] == .7 and missing["scenario"]["count"] == 1
    assert missing["scenario"]["gap"] is missing["mean_delta"] is missing["loss"] is None
    assert missing["reason"] and missing["scenario"]["reason"]
    changed = compare(groups(.8, .8), dict(groups(.7, .7), b=support(.7, ("other",))))
    assert changed["scenario"]["gap"] == 0
    assert changed["mean_delta"] is changed["gap_delta"] is changed["loss"] is None
    partial = compare(groups(.8, None), groups(.7, None))
    assert partial["mean_delta"] == pytest.approx(-.1) and partial["loss"] is None
    empty = compare({}, {})
    assert empty["selected_count"] == 0 and empty["baseline"]["mean"] is empty["loss"] is None


def test_local_support_summary(profile):
    def state(project, neighbors):
        return RiskState(support={"a": support(.6)}, local_support={
            area: {"a": support(value, name="Группа")} for area, value in
            (("project", project), ("neighbors", neighbors))})

    social = ratings(profile, {"social_groups": ["a"]}, state(.8, .4), state(.5, .7))["social"]
    assert social["support_summary"]["loss"] == 0
    assert social["areas"]["project"]["support_summary"]["loss"] == pytest.approx(.3)
    assert social["areas"]["neighbors"]["support_summary"]["mean_delta"] == pytest.approx(.3)


def test_effect_method_validation(profile, monkeypatch):
    import pandas as pd
    from vustbench_core.block_risk import MODULES, evaluate_modules, validate_modules

    method = profile["block_evaluation"]
    social, investment = method["modules"]
    validate_modules(method)
    for change in (dict(scale=[0, 1]), dict(spatial_version="spatial-risks-9"),
                   dict(direction="higher_is_worse")):
        with pytest.raises(ValueError):
            validate_modules(dict(method, **change))
    for change in (dict(version="support-loss-3"), dict(direction="higher_is_worse"),
                   dict(weight=float("nan")), dict(weight=.4)):
        with pytest.raises(ValueError):
            validate_modules(dict(method, modules=[dict(social, **change), investment]))
    for value in (-1.01, 1.01):
        monkeypatch.setitem(MODULES, social["id"], (social["version"], lambda: pd.DataFrame(
            {"social_damage": [value]})))
        with pytest.raises(ValueError, match="вне диапазона"):
            evaluate_modules(dict(method, modules=[dict(social, weight=1)]))


def test_signed_efficiency_boundaries_and_incomparable_activity(profile):
    import pandas as pd
    from vustbench_core.block_risk import evaluate_modules

    before = pd.DataFrame({"g": [1., 0., .5, .5, .5, .5]})
    after = pd.DataFrame({"g": [0., 1., .3, .3, .5, .5]})
    nodes = {"g": {"dependencies": [{"id": "jobs"}] * 4}, "jobs": {"activity": "jobs"}}
    before["jobs"], after["jobs"] = before.g**.5, after.g**.5
    land = {"baseline": dict.fromkeys(before.index, 100), "scenario": dict(enumerate([0, 200, 140, 120, 100]))}
    args = (profile["block_evaluation"], before, after, ["g"], nodes)
    scores = evaluate_modules(*args, set(), land=land)
    assert list(scores.efficiency[:5]) == pytest.approx([-1, 1, .1, 0, 0])
    assert pd.isna(scores.efficiency[5])
    changed = evaluate_modules(*args, {"jobs"}, land=land)
    assert changed["risk:g"].isna().all() and changed.efficiency.isna().all()
    assert changed.investment[0] == -1


def test_paired_block_effects(profile):
    import pandas as pd
    from vustbench_core.block_risk import evaluate_modules

    groups = list("abcdefg")
    nodes, values = {}, {}
    for g in groups:
        keys = [g + str(i) for i in range(4)]
        nodes[g] = {"dependencies": [{"id": key} for key in keys]}
        for key in keys:
            nodes[key] = {}
            values[key] = [1.] * 4
        values[g] = [.7, .7, .7, None]
    before = pd.DataFrame(values)
    after = before.copy()
    after.loc[0, "a"] = .35
    after.loc[1, ["a", "b"]] = [.5, .9]
    after.loc[1, ["c0", "d0"]] = float("nan")
    after.loc[1, ["a0", "b0"]] = [.2, .8]
    table = evaluate_modules(profile["block_evaluation"], before, after, groups, nodes, set(),
                             land={"baseline": {0: 100, 1: 100, 2: 100, 3: 100},
                                   "scenario": {0: 80, 1: 120, 2: 100, 3: 0}})
    assert list(table.investment) == pytest.approx([-.2, .2, 0, -1])
    assert list(table.land_change_pct) == pytest.approx([-20, 20, 0, -100])
    assert table.known.tolist() == [7, 5, 7, 0]
    assert list(table.social_damage[:3]) == pytest.approx([-.05, 0, 0])
    assert pd.isna(table.efficiency[3]) and pd.isna(table["risk:c"][1])
    assert table["scenario:0"][1] == pytest.approx(.8)
    assert table["risk:b"][1] == pytest.approx(.2)
    assert list(table.efficiency[:3]) == pytest.approx([-.125, .1, 0])
    assert table["scenario:support"][1] == pytest.approx(.9)
    assert pd.isna(table["scenario:support"][3])


@pytest.mark.parametrize("weights", [None, {}, {"project": .8, "impact": .3},
                                      {"project": 1.1, "impact": -.1}, {"project": .7, "city": .3}])
def test_invalid_area_weights(profile, weights):
    from vustbench_core.block_risk import validate_modules

    method = profile["block_evaluation"]
    method["modules"][0]["area_weights"] = weights
    with pytest.raises(ValueError, match="веса проекта"):
        validate_modules(method)


def test_spatial_support_uses_totals_and_excludes_project_from_impact(profile):
    import pandas as pd
    from vustbench_core.block_risk import block_comparison

    method = profile["block_evaluation"]
    method["modules"] = [dict(method["modules"][0], weight=1)]
    index = pd.Index(["home", "neighbor", "other"])
    model = {"nodes": [
        {"id": "s", "operation": "service", "service": "s"},
        {"id": "g", "operation": "k_sd", "dependencies": [{"id": "s"}] * 4}
    ]}

    def calculate(after, new_population=10, before=(0, 4, 0), neighbor_population=40, cache=None):
        provisions = [(None, None, None, {"s": pd.DataFrame(
            {"demand": [1, 4, 5], "supplied": supplied}, index=index)}) for supplied in (before, after)]
        return block_comparison(model, profile["block_evaluation"], ["g"], index, provisions,
                                [{}, {}], ["home"], pd.Series([10, neighbor_population, 50], index=index),
                                scenario_population=pd.Series([new_population, 40, 50], index=index), cache=cache)[-1]

    from unittest.mock import Mock
    cache = Mock()
    scopes = calculate([1, 2, 0])
    assert calculate([1, 2, 0], cache=cache) == scopes
    cache.count.assert_called_once_with("social_blocks", 2)
    assert scopes["impact"]["ids"] == ["neighbor"]
    combined = scopes["assessment"]
    assert combined["ids"] == ["home", "neighbor"]
    assert combined["row"]["baseline:support"] == pytest.approx((4 / 5)**2)
    assert combined["row"]["scenario:support"] == pytest.approx((3 / 5)**2)
    # Улучшение на участке частично компенсирует снижение у соседей.
    assert combined["row"]["risk:g"] == pytest.approx(.475)
    assert combined["row"]["social_damage"] == pytest.approx(.475)
    assert combined["row"]["efficiency"] == pytest.approx(.475)
    assert combined["group_distributions"]["g"]["stable"]["blocks"] == 0
    grown = calculate([1, 2, 0], new_population=10000)["assessment"]
    assert grown["row"]["social_damage"] == pytest.approx(.475)
    assert grown["distribution"]["gain"]["residents"] == 10000
    assert calculate([0, 4, 0])["assessment"]["ids"] == ["home"]
    assert scopes["impact"]["row"]["social_damage"] == pytest.approx(-.75)
    assert scopes["project"]["row"]["social_damage"] == 1
    assert scopes["project"]["row"]["support_change"] == 1
    assert scopes["city"]["row"]["social_damage"] == pytest.approx((10 - .75 * 40) / 100)
    assert scopes["city"]["distribution"]["loss"] == dict(blocks=1, residents=40)
    empty = calculate([1, 4, 0])["impact"]
    assert empty["ids"] == [] and empty["row"]["efficiency"] is None
    direct = calculate([0, 4, 0], before=[1, 4, 0])
    assert direct["assessment"]["row"]["social_damage"] == pytest.approx(-.7)
    assert direct["assessment"]["row"]["efficiency"] == pytest.approx(-.7)
    missing = calculate([0, 2, 0], before=[1, 4, 0], neighbor_population=0)
    assert missing["assessment"]["row"]["efficiency"] is None
    both = calculate([0, 2, 5], before=[1, 4, 0])
    assert both["impact"]["row"]["social_damage"] == pytest.approx((50 - .75 * 40) / 90)
    assert both["assessment"]["row"]["social_damage"] == pytest.approx(-.7 + .3 * 20 / 90)
    profile["block_evaluation"]["modules"][0]["area_weights"] = {"project": .4, "impact": .6}
    assert calculate([1, 2, 0])["assessment"]["row"]["social_damage"] == pytest.approx(-.05)


def test_city_does_not_compare_different_territories(profile):
    import pandas as pd
    from vustbench_core.block_risk import block_comparison

    index = pd.Index(["home", "neighbor"])
    model = {"nodes": [
        {"id": "jobs", "operation": "activity", "activity": "jobs"},
        {"id": "g", "operation": "k_sd", "dependencies": [{"id": "jobs"}] * 4}
    ]}
    rows = {k: dict(demand=1, supplied=i) for i, k in enumerate(index)}
    activities = [dict(jobs=dict(version="1", method="test", source="fixture", blocks=blocks))
                  for blocks in (rows, {"home": rows["home"]})]
    scopes = block_comparison(model, profile["block_evaluation"], ["g"], index, [(None, None, None, {})] * 2,
                              activities, ["home"], pd.Series([1, 1], index=index))[-1]
    assert scopes["project"]["row"]["social_damage"] == 0
    assert scopes["city"]["row"]["social_damage"] is None
    assert scopes["city"]["group_distributions"]["g"]["unknown"]["blocks"] == 1


def test_city_counts_group_harm_even_when_average_support_rises(profile):
    import pandas as pd
    from vustbench_core.block_risk import block_comparison

    index = pd.Index(["home"])
    model = {"nodes": [node for g in ("a", "b") for node in (
        {"id": g, "operation": "service", "service": g},
        {"id": "group_" + g, "operation": "k_sd", "dependencies": [{"id": g}] * 4})]}
    provisions = [(None, None, None, {g: pd.DataFrame(dict(demand=[2], supplied=[n]), index=index)
                                     for g, n in values.items()}) for values in ({"a": 1, "b": 0}, {"a": 0, "b": 2})]
    scopes = block_comparison(model, profile["block_evaluation"], ["group_a", "group_b"], index,
                              provisions, [{}, {}], index, pd.Series([2], index=index))[-1]
    city = scopes["city"]
    assert city["distribution"]["gain"]["blocks"] == city["loss_any_group"] == 1
    assert city["group_distributions"]["group_a"]["loss"]["blocks"] == 1
    assert city["row"]["social_damage"] == pytest.approx(.375)
    assert city["row"]["support_change"] == pytest.approx(.1875)
