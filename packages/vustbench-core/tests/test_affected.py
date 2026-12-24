"""Границы оценки застройки, версии 12–14."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock

import geopandas as gpd
import pandas as pd
import pytest
from shapely import box

from vustbench_core import environment
from vustbench_core.block_risk import _land_assessment, _social_selection, block_comparison, validate_modules
from vustbench_core.risk import _capitalization


@pytest.fixture
def profile():
    return json.loads((Path(__file__).parents[3] / "config/scenario_risk.json").read_text())


def test_versions(profile):
    old = json.loads(Path(__file__).with_name("spatial-effects-11.json").read_text())
    current = profile["block_evaluation"]
    validate_modules(old)
    validate_modules(current)
    previous = json.loads(Path(__file__).with_name("spatial-effects-12.json").read_text())
    previous["spatial_version"] = "spatial-effects-13"
    previous["modules"][1] = dict(current["modules"][1], version="capitalization-effect-3")
    legacy = deepcopy(current)
    legacy["modules"][1] = previous["modules"][1]
    validate_modules(legacy)
    validate_modules(previous)
    for update in ({"area_weights": {"project": 1, "neighbors": 0}}, {"park_scope": "city"}):
        broken = deepcopy(current)
        broken["modules"][2].update(update)
        with pytest.raises(ValueError):
            validate_modules(broken)
    for i, module in enumerate(old["modules"]):
        mixed = deepcopy(current)
        mixed["modules"][i] = module
        with pytest.raises(ValueError):
            validate_modules(mixed)
    for tolerance in (None, float("nan"), 0, 1, True):
        with pytest.raises(ValueError):
            validate_modules(dict(current, effect_tolerance=tolerance))


def prices(profile, before, after, *, current=True, selected=("a",), version=None):
    data = dict(zone_ids=list(before), selected_ids=selected, baseline=before, scenario=after)
    return _capitalization(profile["spb_investment"]["inputs"], data, signed=True, version=version,
                           tolerance=1e-12 if current else None)[1]


def test_prices(profile):
    old, new = {"a": 100, "b": 900}, {"a": 250, "b": 900}
    assert prices(profile, old, new, current=False)[0]["value"] == pytest.approx(.15)
    total, direct, external = prices(profile, old, new)
    for row in (total, direct):
        assert row["ids"] == ["a"] and row["value"] == 1 and row["change_pct"] == 150
    assert external["ids"] == [] and external["value"] == 0
    assert external["baseline"] is external["change_pct"] is None
    canceled = prices(profile, old, {"a": 120, "b": 880})[0]
    assert canceled["value"] == 0 and canceled["count"] == 2 and canceled["baseline"] == 1000
    assert prices(profile, old, old)[0]["count"] == 0
    assert prices(profile, {"a": 1e12}, {"a": 1e12 - 1})[0]["count"] == 0
    assert prices(profile, {"a": 1e12}, {"a": 1e12 - 2})[0]["count"] == 1
    for row in (prices(profile, old, {"a": 250})[0], prices(profile, {"a": 0}, {"a": 1})[0]):
        assert row["value"] is None and row["reason"]


@pytest.mark.parametrize("before,after,expected", [
    (100, 200, .5), (200, 100, -.5), (100, 284, 184/284), (100, 600, 5/6),
    (100, 0, -1), (100, 100, 0),
])
def test_symmetric_prices(profile, before, after, expected):
    version = profile["block_evaluation"]["modules"][1]["version"]
    assert version == "capitalization-effect-4"
    row = prices(profile, {"a": before}, {"a": after}, version=version)[1]
    assert row["value"] == pytest.approx(expected)
    if before != after:
        assert row["normalization"]["denominator"] == max(before, after)
        assert row["change_pct"] == pytest.approx(100 * (after - before) / before)


def test_symmetric_prices_use_totals_before_normalization(profile):
    version = profile["block_evaluation"]["modules"][1]["version"]
    before = {"a": 100, "b": 300}
    after = {"a": 600, "b": 200}
    project = prices(profile, before, after, selected=["a", "b"], version=version)[1]
    assert project["value"] == .5
    assert project["change_pct"] == 100
    assert project["normalization"]["denominator"] == 800
    incomplete = prices(profile, before, {"a": 600}, selected=["a", "b"], version=version)[1]
    assert incomplete["value"] is None and incomplete["reason"]


def test_weighted_land(profile):
    method = profile["block_evaluation"]
    prior = json.loads(Path(__file__).with_name("spatial-effects-12.json").read_text())
    validate_modules(prior)
    module = method["modules"][1]
    assert module["area_weights"] == {"project": .7, "neighbors": .3}

    def score(a, b, version=method, base=100):
        parts = prices(profile, {"a": base, "b": 1000}, {"a": a, "b": b},
                       version=version["modules"][1]["version"])
        return _land_assessment(version, {p["id"]: p for p in parts})

    assert score(250, 900, prior)["value"] == pytest.approx(50/1100)
    legacy = deepcopy(method)
    legacy["modules"][1]["version"] = "capitalization-effect-3"
    assert score(250, 900, legacy)["value"] == pytest.approx(.67)
    assert score(250, 900)["value"] == pytest.approx(.39)
    assert score(250, 900)["change_pct"] == pytest.approx(100*50/1100)
    assert score(250, 1000)["value"] == pytest.approx(.42)
    assert score(100, 800)["value"] == pytest.approx(-.06)
    assert score(100, 1000)["value"] == 0
    assert score(1, 900, base=0)["status"] == "missing"
    assert score(1, 900, base=0)["value"] is None
    module["area_weights"] = {"project": .2, "neighbors": .8}
    assert score(250, 900)["value"] == pytest.approx(.04)
    module["area_weights"]["project"] = .9
    with pytest.raises(ValueError):
        validate_modules(method)


def test_social_selection():
    frame = pd.DataFrame({"risk:g": [.2, 0, 1e-12, None], "risk:h": [-.2, 0, 0, None]}, index=list("abcd"))
    result = _social_selection(frame, ["a", "b"], ["g", "h"], pd.Series(True, index=frame.index), 1e-12)
    assert result["project"]["ids"] == ["a"]
    assert result["impact"]["status"] == "missing"


def calculate(profile, direct, outside, *, residents=100, cache=None, extra=False):
    index = pd.Index(list("abcd"))
    method = profile["block_evaluation"]
    model = {"nodes": [
        {"id": "s", "operation": "service", "service": "s"},
        {"id": "g", "operation": "k_sd", "dependencies": [{"id": "s"}] * 4}
    ]}
    # Четыре одинаковых оси дают квадрат уровня обеспеченности.
    provisions = [(None, None, None, {"s": pd.DataFrame(
        {"demand": 1, "supplied": [a**.5, 1, b**.5, 0]}, index=index)})
        for a, b in ((.5, .5), (.5 + direct, .5 + outside))]
    land = dict(baseline=dict.fromkeys(index, 100), scenario=dict.fromkeys(index, 100))
    if extra:
        land["scenario"]["b"] = 130
    land["components"] = prices(profile, land["baseline"], land["scenario"], selected=["a", "b"],
                                version=method["modules"][1]["version"])
    env = pd.DataFrame(0., index=[*index, "project", "assessment"],
                       columns=["environment:" + k for k in ("noise", "insolation", "recreation")])
    selected = {}
    if extra:
        env.loc[["d", "assessment"], "environment:noise"] = -.3
        selected["noise"] = dict(ids=["d"], count=1)
    return block_comparison(model, method, ["g"], index, provisions, [{}, {}], ["a", "b"],
                            pd.Series([residents, 900, 20, 800], index=index),
                            scenario_population=pd.Series(5000, index=index), capitalization=land,
                            environment=env, selection=selected, cache=cache)[-1]


@pytest.mark.parametrize("a,b,value", [(.2, -.1, .11), (-.2, 0, -.14), (0, -.2, -.06), (0, 0, 0)])
def test_social_weights_and_cache(profile, a, b, value):
    scopes = calculate(profile, a, b)
    assert scopes == calculate(profile, a, b, cache=Mock())
    assert scopes["project"]["ids"] == ["a", "b"]
    assert scopes["impact"]["ids"] == (["c"] if b else [])
    assessment = scopes["assessment"]
    assert assessment["row"]["social_damage"] == pytest.approx(value)
    assert assessment["row"]["efficiency"] == pytest.approx(value / 3)
    assert assessment["selection"]["social_damage"]["project"]["ids"] == (["a"] if a else [])
    if a == b == 0:
        assert assessment["ids"] == []


def test_disjoint_and_unknown(profile):
    result = calculate(profile, .2, 0, extra=True)["assessment"]
    assert set(result["ids"]) == {"a", "b", "d"}
    assert result["row"]["efficiency"] == pytest.approx((.14 + .7 * 30/130 - .1) / 3)
    unknown = calculate(profile, .2, 0, residents=0)["assessment"]
    assert unknown["row"]["social_damage"] is unknown["row"]["efficiency"] is None
    assert unknown["selection"]["social_damage"]["project"]["reason"]


def park_trace(used, capacity, home="house"):
    return dict(assignments={"p": {home: used}}, locations=pd.Series({"p": "c", "q": "a"}),
                reachable={"a": {"p", "q"}, "b": {"p"}}, capacity=pd.Series({"p": capacity, "q": 900}),
                used=pd.Series({"p": used, "q": 10}))


def test_separate_surfaces_and_parks(profile, monkeypatch):
    params = profile["block_evaluation"]["modules"][2]["parameters"]
    blocks = gpd.GeoDataFrame(index=list("abcd"), crs=32636,
        geometry=[box(i * 20, 0, i * 20 + 20, 20) for i in range(4)])
    samples = pd.DataFrame(dict(area=[1, 3, 10, 10000], i0=[1., 9., 7., 8.], i1=[2., 4., 7., 8.],
                                h0=[6, 6, 6, 8], h1=[6, 6, 3, 8], day=12), index=blocks.index)
    monkeypatch.setattr(environment, "surfaces", lambda area, *_: samples.loc[area.index])
    selection = {}
    # Фрагмент меньше 1 м² попадает в радиус, но не представляет дополнительный двор.
    blocks.loc["sliver", "geometry"] = box(10, 21, 10.1, 21.1)
    roads = blocks.assign(source_noise_db=70)
    frame = environment.compare(blocks, ["a"], ["a", "d"], None, roads, [park_trace(40, 100), park_trace(70, 100)],
                                params, tolerance=1e-12, selection=selection,
                                changed_buildings=blocks.iloc[:1].assign(height_m=3))
    row = frame.loc["assessment"]
    assert row["environment:noise"] == pytest.approx(1/3)
    assert row["environment:insolation"] == pytest.approx(-.25)
    assert row["environment:recreation"] == pytest.approx(-.3)
    assert row["baseline.environment:recreation"] == 40
    assert row["scenario.environment:recreation"] == 70
    assert frame.loc["a", "environment:recreation"] == pytest.approx(-.03)
    assert selection["noise"]["ids"] == ["a", "b"]
    assert selection["insolation"]["ids"] == ["c"]
    assert selection["recreation"]["ids"] == ["p"]
    assert selection["recreation"]["block_ids"] == ["c"]


def test_park_identity_capacity_and_missing():
    old = park_trace(2.5, 5)
    assert not environment._changed_parks([old, park_trace(2.5, 5, "other")])["ids"]
    assert environment._changed_parks([old, park_trace(2.5, 10)])["ids"] == ["p"]
    absent = {k: v.drop("p") if isinstance(v, pd.Series) else {} for k, v in old.items()}
    for traces, score in (([absent, old], -.5), ([old, absent], .5)):
        changed = environment._changed_parks(traces)
        assert environment._park_load(traces, changed["ids"])["environment:recreation"] == score
    for invalid in [park_trace(1, None), park_trace(11, 10), park_trace(-1, 1)]:
        with pytest.raises(ValueError):
            environment._changed_parks([old, invalid])


def test_local_environment(profile):
    module = profile["block_evaluation"]["modules"][2]
    weights = module["area_weights"]
    assert weights == {"project": .7, "neighbors": .3}
    old, new = park_trace(40, 100), park_trace(70, 100)
    old["locations"] = new["locations"] = pd.Series({"p": "c", "q": "d"})
    new["used"]["q"] = 900
    traces = [old, new]
    parks = environment._changed_parks(traces, ["a", "b", "c"])
    assert parks["ids"] == ["p"] and parks["block_ids"] == ["c"]
    assert set(environment._changed_parks(traces)["ids"]) == {"p", "q"}
    samples = pd.DataFrame(dict(area=[1., 300., 100.], i0=[1., 9., 7.], i1=[2., 4., 7.],
                                h0=[6, 6, 6], h1=[6, 3, 5], day=12), index=list("abc"))
    selection = {"recreation": parks}
    row = environment._affected_totals(samples, traces, selection, 1e-12, ["a"], weights)
    assert row["environment:recreation"] == pytest.approx(-.3)
    assert row["environment:noise"] == pytest.approx(-.7/3 + .3*5/13)
    assert row["environment:insolation"] == pytest.approx(-.3*2.5/12)
    assert row["scenario.environment:insolation"] == pytest.approx(3.5)
    part = selection["insolation"]["areas"]["project"]
    assert part["count"] == part["value"] == 0 and part["baseline"] is None
    row = environment._affected_totals(samples, traces, selection, 1e-12, ["a", "b"], weights)
    assert row["environment:insolation"] == pytest.approx(-.7*3/12 - .3/12)
    assert row["scenario.environment:insolation"] == pytest.approx(3.6)
    new["locations"] = pd.Series({"p": "d", "q": "d"})
    assert environment._changed_parks(traces, ["c"])["ids"] == ["p"]
    assert environment._changed_parks(traces[::-1], ["c"])["ids"] == ["p"]


def test_empty_component_and_offsetting_effects():
    samples = pd.DataFrame(dict(area=[1, 1], i0=[1., 1.], i1=[1., 1.],
                                h0=[1., 3.], h1=[3., 1.], day=12))
    selection = {"recreation": {"ids": [], "count": 0}}
    row = environment._affected_totals(samples, [], selection, 1e-12)
    assert row["environment:insolation"] == row["environment:recreation"] == row["environment:noise"] == 0
    assert row["baseline.environment:insolation"] == row["scenario.environment:insolation"] == 2
    assert row["baseline.environment:noise"] is row["scenario.environment:recreation"] is None
