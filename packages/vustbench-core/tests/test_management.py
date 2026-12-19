import json
from pathlib import Path

import geopandas as gpd
import pytest
from shapely import box
from shapely.geometry import mapping

from vustbench_core.development import project_changes
from vustbench_core.management import aggregate_project, project_efficiency
from vustbench_core.risk import RiskState, evaluate_risks, spb_profile, validate_building_profile


@pytest.fixture
def profile():
    raw = json.loads((Path(__file__).parents[3] / "config/scenario_risk.json").read_text())
    return dict(spb_profile(raw), building=raw["project_evaluation"], generation=True)


def stock(*buildings):
    return gpd.GeoDataFrame(
        [{"geometry": geom, "build_floor_area": area, "living_area": living} for _, geom, area, living in buildings],
        columns=["geometry", "build_floor_area", "living_area"], index=[r[0] for r in buildings],
        crs=3857, geometry="geometry",
    )


def by_id(rows):
    return {item["id"]: item for item in rows}


def run(profile, *, limits=None, reference=20, groups=(.6, .9), prices=None, changes=None, **extra):
    method = profile["building"]
    if limits is not None:
        method["limits"] = limits
    contour = box(0, 0, 100, 10)
    footprint = box(0, 0, 10, 10)
    baseline, scenario = stock(("a", footprint, 200, 150)), stock(("a", footprint, 400, 300))
    def state(values, groups):
        indicators = {f"indicator:{k}": dict(value=v, unit="кв.км.") for k, v in zip((3, 5, 6), values)}
        support = {k: dict(value=v, composition=["school"]) for k, v in zip(("a","b"), groups)}
        return RiskState(indicators=indicators, support=support)
    b = state([.2, .5, .5], [.8, .7])
    s = state([.12, .4, .6], groups)
    s.environment = dict(source="test", damage_unit="ед.", expected_damage=6, reference_damage=reference,
                         occupation=dict(new_m2=2, natural_m2=10, baseline_m2=4, project_m2=6, nature_share=.2,
                                         released_m2=0, project_area_m2=1000), **extra)
    passport = dict(social_groups=["a","b"])
    if prices is None:
        prices = {"project":35, "neighbor":45}
    capitalization = dict(selected_ids=["project"], zone_ids=["project","neighbor"],
                          baseline={"project":60,"neighbor":40}, scenario=prices)
    raw = evaluate_risks(profile, passport, b, s, {}, contour, capitalization=capitalization)
    records, summary = project_efficiency(method, raw, b, s, contour, baseline, scenario, 3857,
                                           dict(plan=changes or {}), contour=contour)
    json.dumps([records, summary], allow_nan=False)
    return by_id(records), summary


def test_project_formulas(profile):
    groups, total = run(profile)
    assert list(groups) == ["land_take", "damage", "social", "changes", "investment"]
    assert [g["weight"] for g in groups.values()] == [.2] * 5
    assert [part["weight"] for part in total["components"]] == [.2] * 5
    assert total["value"] == pytest.approx(1 - sum(g["value"] for g in groups.values()) / 5)
    assert [g["id"] for g in total["diagnostics"]] == ["legal", "transport"]
    assert total["admissibility"] == total["diagnostics"][0]["admissibility"]
    assert total["checks"] == [] and total["version"] == "project-2"
    assert groups["land_take"]["available_ratio"] == {"baseline": .2, "scenario": .12}
    assert groups["land_take"]["baseline"] == 0
    assert groups["land_take"]["value"] == pytest.approx(2 / (10 - 4))
    assert groups["land_take"]["measurements"]["nature:lost"]["scenario"] == 2
    assert groups["damage"]["value"] == .3
    assert groups["social"]["value"] == pytest.approx(.2)
    assert groups["investment"]["value"] == .2
    assert groups["changes"]["value"] > 0
    assert total["score"] == pytest.approx(sum(g["value"] * g["weight"] for g in groups.values()))
    assert total["value"] == 1 - total["score"]
    assert by_id(total["components"])["investment"]["contribution"] == pytest.approx(.04)


def test_control_example_five_weights_and_bounds(profile):
    method = profile["building"]
    criteria = {}
    for spec, value, weight in zip(method["risks"], [.1, .2, .3, .4, .5], [.1, .2, .3, .2, .2]):
        spec["weight"] = weight
        criteria[spec["id"]] = dict(value=value)
    result = aggregate_project(method, criteria, [])
    assert result["score"] == pytest.approx(.32)
    assert result["value"] == pytest.approx(.68)
    assert by_id(result["components"])["investment"]["contribution"] == .1
    for value in (0., 1.):
        for row in criteria.values():
            row["value"] = value
        assert aggregate_project(method, criteria, [])["score"] == value
    del method["risks"][0]["weight"]
    assert aggregate_project(method, criteria, [])["score"] is None
    assert result["components"][0]["weight"] == .1


def test_missing_required_and_threshold_precedence(profile):
    records, partial = run(profile, reference=0, prices={"project":60})
    assert records["damage"]["value"] is records["investment"]["value"] is partial["value"] is None
    assert by_id(partial["components"])["land_take"]["contribution"] == pytest.approx(2 / 6 * .2)
    records, total = run(profile, limits={"damage": 6}, reference=0)
    assert total["value"] == 0 and total["forced"]
    assert total["checks"][0]["actual"] == 6
    records, total = run(profile, limits={"support": .6}, groups=(.6, None))
    assert total["forced"] and total["score"] == 1
    records, total = run(profile, limits={"support": .59}, groups=(.6, None))
    assert total["checks"][0]["status"] == "unknown"
    assert records["social"]["value"] is total["score"] is None
    records, total = run(profile, limits={"support": None})
    assert total["weighted"] is not None and total["value"] is None
    records, total = run(profile, limits={}, reference=3, prices={"project":90,"neighbor":45})
    assert records["damage"]["value"] == 1 and records["damage"]["raw_value"] == 2
    assert records["investment"]["value"] == 0
    records, total = run(profile, reference_damage_unit="литры")
    assert records["damage"]["value"] is total["score"] is None


def test_invalid_profile(profile):
    method = profile["building"]
    for field in ("goals","investment","time"):
        with pytest.raises(ValueError):
            validate_building_profile(dict(method, limits={field:1}))
    method["changes"]["class_weights"]["free"] = .01
    with pytest.raises(ValueError):
        validate_building_profile(method)


def test_add_storeys_and_change_mix(profile):
    area, foot = box(0, 0, 100, 10), box(0, 0, 10, 10)
    settings = profile["building"]["changes"]
    two, four = stock(("a", foot, 200, 100)), stock(("a", foot, 400, 200))
    result = project_changes(settings, area, two, four, 3857, {})
    assert result["measurements"]["construction"]["scenario"] == 200
    assert result["measurements"]["demolition"]["scenario"] == 0
    free, built = result["components"]
    assert free["value"] == 0 and built["value"] > 0
    indices = by_id(built["components"])
    assert indices["fsi"]["delta"] == 2
    assert indices["gsi"]["delta"] == indices["changed_share"]["scenario"] == 0
    before, after = stock(("a", foot, 1000, 800)), stock(("a", foot, 1000, 500))
    result = project_changes(settings, area, before, after, 3857, {})
    free, built = result["components"]
    assert by_id(free["components"])["mxi"]["applicable"] is False
    mxi = by_id(built["components"])["mxi"]
    assert mxi["delta"] == pytest.approx(-.3) and mxi["value"] == pytest.approx(.3)
    assert result["value"] > 0


def test_same_site_replacement_and_no_reliable_ids(profile):
    area = box(0, 0, 10, 10)
    settings = profile["building"]["changes"]
    old = stock(("a", area, 600, 400))
    new = stock(("b", area, 600, 400))
    new["field_sources"] = [{"id":"generated"}]
    assert project_changes(settings, area, old, new, 3857, {})["value"] is None
    plan = dict(works=dict(demolition={"a":600}, construction={"b":600}), source="Ведомость")
    result = project_changes(settings, area, old, new, 3857, plan)
    assert [p["scenario"] for p in result["measurements"].values()] == [600,600]
    assert result["value"] > 0
    assert sum(p.get("changed_m2", 0) for p in result["components"]) == 100
    assert project_changes({**settings, "empty_class":None}, area, old, new, 3857, plan)["value"] is None
    assert project_changes(settings, None, old, new, 3857, plan)["value"] is None
    for invalid in (dict(plan,source=""), dict(plan, works=dict(demolition={"a":300}, construction={"b":600}))):
        with pytest.raises(ValueError):
            project_changes(settings, area, old, new, 3857, invalid)


def test_fixed_classes_and_changes_limit(profile):
    area, foot = box(0, 0, 20, 1), box(10, 0, 20, 1)
    settings = profile["building"]["changes"]
    weights = dict.fromkeys(settings["weights"], 0)
    settings.update(weights={**weights, "changed_share":1}, class_weights=dict(free=.25, built=.75))
    before = stock(("a", foot, 20, 10))
    after = stock(("a", foot, 20, 10), ("b", box(7, 0, 10, 1), 6, 2))
    shapes = gpd.GeoSeries([box(6,0,11,1), box(7,0,9,1)], crs=3857).to_crs(4326)
    plan = dict(changes=[mapping(geom) for geom in shapes], source="Границы")
    result = project_changes(settings, area, before, after, 3857, plan)
    assert [p["changed_m2"] for p in result["components"]] == pytest.approx([4.,1.])
    assert result["value"] == pytest.approx(.175)
    assert result["measurements"]["construction"]["scenario"] == 6
    assert project_changes(settings, area, stock(), stock(), 3857, {})["value"] == 0
    result = project_changes(settings, foot, before, after, 3857, {}, contour=area)
    assert result["outside_eligible_m2"] == 3 and result["value"] == 0
    assert result["measurements"]["construction"]["scenario"] == 6
    no_zones = project_changes(settings, None, before, after, 3857, {}, contour=area)
    assert no_zones["value"] is None and no_zones["measurements"] == result["measurements"]


def test_block_modules(monkeypatch):
    import pandas as pd
    from vustbench_core.block_risk import MODULES, evaluate_modules, validate_modules

    method = json.loads((Path(__file__).parents[3] / "config/scenario_risk.json").read_text())["block_evaluation"]
    validate_modules(method)
    social, investment = method["modules"]
    assert social["id"] == "social_damage" and investment["id"] == "investment"
    assert social["weight"] == investment["weight"] == .5
    with pytest.raises(ValueError):
        validate_modules(dict(method, modules=[social, dict(investment, missing_policy="ignore")]))
    method["modules"] = [dict(social, weight=1)]
    for invalid in ([], [dict(social, id="unknown")], [dict(social, weight=-1)], [dict(social, weight=.5)] * 2,
                    [dict(social, weight=.3)], [dict(social, version="old")]):
        with pytest.raises(ValueError):
            validate_modules(dict(method, modules=invalid))
    monkeypatch.setitem(MODULES, social["id"], (social["version"], lambda: pd.DataFrame(
        {"social_damage": [0., 1., .2, None]})))
    scores = evaluate_modules(method).efficiency
    assert list(scores[:3]) == [1, 0, .8] and pd.isna(scores[3])
    monkeypatch.setitem(MODULES, "test", ("v1", lambda: pd.DataFrame({"test": [.6] * 4})))
    method["modules"] = [dict(social, weight=.75), dict(social, id="test", version="v1", weight=.25)]
    result = evaluate_modules(method)
    assert result.efficiency[2] == pytest.approx(.7) and pd.isna(result.efficiency[3])
