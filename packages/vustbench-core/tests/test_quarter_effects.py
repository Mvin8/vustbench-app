import json
from pathlib import Path

import pandas as pd
import pytest

from vustbench_core.quarter_effects import block_social_risk, social_dimensions, structure_change
from vustbench_core.risk import RiskState


@pytest.fixture
def method():
    path = Path(__file__).parents[3] / "config/scenario_risk.json"
    return json.loads(path.read_text(encoding="utf-8"))["project_evaluation"]


def by_id(rows):
    return {row["id"]: row for row in rows}


def test_social_losses_use_original_units_and_average_within_each_dimension(method):
    dimensions = method["social_dimensions"]
    pairs = {
        "provision:kindergarten": (.8, .2, "б.р."),
        "provision:multifunctional_center": (.1, .5, "б.р."),
        "indicator:74": (75, 55, "%"),
        "indicator:50": (30, 50, "мин."),
        "indicator:56": (.7, .5, "б.р."),
        "indicator:57": (.4, .7, "б.р."),
    }
    before = {k: dict(value=b, unit=u) for k, (b, _, u) in pairs.items()}
    after = {k: dict(value=s, unit=u) for k, (_, s, u) in pairs.items()}
    value, rows = social_dimensions(dimensions, .1, before, after)
    assert {r["id"]: r["value"] for r in rows} == pytest.approx(
        dict(support=.1, services=.3, housing=.2, mobility=.2))
    assert value == pytest.approx((.1 + .3 + .2 + .2) / 4)
    assert sum(r["contribution"] for r in rows) == pytest.approx(value)
    inputs = by_id(part for row in rows for part in row["components"])
    assert inputs["indicator:74"]["delta"] == -20
    assert inputs["indicator:50"]["value"] == pytest.approx(20 / 50)
    assert inputs["indicator:57"]["value"] == inputs["provision:multifunctional_center"]["value"] == 0
    left = {key: pair[0] for key, pair in pairs.items()}
    right = {key: pair[1] for key, pair in pairs.items()}
    assert block_social_risk(dimensions, .1, left, right) == pytest.approx(value)
    # При сокращении времени поездки и росте обеспеченности риск равен нулю.
    assert block_social_risk(dimensions, 0, {"indicator:50": 50, "indicator:74": 55},
                             {"indicator:50": 30, "indicator:74": 75}) == 0


@pytest.mark.parametrize("change", [
    {"unit": "%"}, {"composition": ["other"]}, {"threshold": 20}, {"method": "other"},
    {"network_version": "other"}, {"period": 2}, {"version": 2}, {"horizon": 3},
    {"value": None}, {"value": 1.1}, {"value": -.1}, {"value": float("nan")},
])
def test_incomparable_pair_is_excluded_from_both_weight_levels(method, change):
    before = {"indicator:56": dict(value=.8, unit="б.р."), "indicator:57": dict(value=.9, unit="б.р.")}
    after = {"indicator:56": {**before["indicator:56"], "value": .3, **change},
             "indicator:57": dict(value=.5, unit="б.р.")}
    value, rows = social_dimensions(method["social_dimensions"], .2, before, after)
    mobility = by_id(rows)["mobility"]
    parts = by_id(mobility["components"])
    assert value == pytest.approx(.3)
    assert mobility["weight"] == .5 and parts["indicator:57"]["weight"] == 1
    for row in (parts["indicator:56"], parts["indicator:50"], by_id(rows)["housing"]):
        assert row["value"] is row["weight"] is row["contribution"] is None
        assert row["reason"]


def test_missing_group_prevents_score_even_with_housing_data(method):
    dimensions = method["social_dimensions"]
    before = {"indicator:74": dict(value=80, unit="%")}
    after = {"indicator:74": dict(value=40, unit="%")}
    risk, rows = social_dimensions(dimensions, None, before, after)
    assert risk is None and by_id(rows)["support"]["reason"]
    assert by_id(rows)["housing"]["value"] == .4
    assert block_social_risk(dimensions, None, {"indicator:74": 80}, {"indicator:74": 40}) is None
    assert social_dimensions(dimensions, .3, {}, {})[0] == .3


def test_opposing_density_changes_are_retained_by_area_and_block_id(method):
    settings = method["changes"]["structure"]
    density = {"indicator:17": dict(value=175, unit="чел./ кв.км."),
               "blocks:building_density": dict(value=1.25, unit="зданий/га")}
    before = RiskState(indicators={**density, "indicator:2": dict(value=75, unit="%")})
    after = RiskState(indicators={**density, "indicator:2": dict(value=100, unit="%")})
    left = pd.DataFrame({"indicator:1": [1, 3], "indicator:2": [0, 100],
                         "indicator:17": [400, 100], "blocks:building_density": [.5, 1.5]}, index=["a", "b"])
    right = pd.DataFrame({"indicator:1": [3, 1], "indicator:2": [100, 100],
                          "indicator:17": [200, 100], "blocks:building_density": [1, 2]}, index=["b", "a"])
    result = structure_change(settings, before, after, (left, right))
    parts = by_id(result["components"])
    assert parts["indicator:17"]["delta"] == parts["blocks:building_density"]["delta"] == 0
    assert parts["indicator:17"]["value"] == pytest.approx(600 / 1400)
    assert parts["blocks:building_density"]["value"] == pytest.approx(3 / 10)
    assert parts["indicator:2"]["value"] == .25
    assert result["value"] == pytest.approx((600 / 1400 + .3 + .25) / 3)


def test_missing_block_measurement_is_not_an_unchanged_quarter(method):
    settings = method["changes"]["structure"]
    state = RiskState(indicators={"indicator:17": dict(value=0, unit="чел./ кв.км.")})
    known = pd.DataFrame({"indicator:1": [1, 2], "indicator:17": [0, 0]})
    unknown = known.copy()
    unknown.loc[1, "indicator:17"] = float("nan")
    missing = structure_change(settings, state, state, (known, unknown))
    assert missing["value"] is None and not missing["applicable"] and missing["reason"]
    assert all(p["value"] is None and p["reason"] for p in missing["components"])
    unchanged = structure_change(settings, state, state, (known, known))
    assert unchanged["value"] == 0 and unchanged["applicable"]
