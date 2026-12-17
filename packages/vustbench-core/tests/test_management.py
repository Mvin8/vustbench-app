import pytest
from shapely.geometry import box, mapping

from vustbench_core.development import calendar, transformations, check_objects
from vustbench_core.management import aggregate, financial_metrics

SETTINGS = dict(source="test", periods=1, rate=0, currency="rub", price_basis="test")


def test_finance():
    result = financial_metrics(dict(source="test", capex=[100, 0], opex=[0, 20], revenue=[0, 140]), SETTINGS)
    values = result["values"]
    assert values["npv"] == 20 and values["pi"] == 1.2 and values["pp"] == 1
    assert values["irr"] == pytest.approx(.2)
    assert values["roi"] == .2 and values["arr"] is None
    data = dict(source="test", cash_flows=[-100, 230, -132], annual_profit=20, average_investment=50)
    values = financial_metrics(data, dict(SETTINGS, periods=2))["values"]
    assert values["irr"] is None and values["arr"] == .4
    values = financial_metrics(dict(source="test", cash_flows=[-100, 90]), SETTINGS)["values"]
    assert values["pp"] is None
    assert financial_metrics(dict(source="test", cash_flows=[0, 0]), SETTINGS)["values"]["pi"] is None
    with pytest.raises(ValueError):
        financial_metrics(dict(source="test", cash_flows=[-1, 1], capex=[1, 0], opex=[0, 0], revenue=[0, 5]), SETTINGS)


def test_changes():
    contour = box(0, 0, 20, 1)
    areas = dict(free=[mapping(box(0, 0, 10, 1))], built=[mapping(box(10, 0, 20, 1))], excluded=[])
    settings = dict(areas=areas, source="test", area_weights=dict(free=.25, built=.75))
    plan = dict(source="test", changes=[mapping(box(6, 0, 11, 1)), mapping(box(7, 0, 9, 1))])
    assert transformations(settings, plan, contour, 4326)["value"] == pytest.approx(.175)
    areas["excluded"] = [mapping(box(6, 0, 8, 1))]
    with pytest.raises(ValueError):
        transformations(settings, plan, contour, 4326)
    areas.update(free=[], built=[mapping(contour)], excluded=[])
    assert transformations(settings, plan, contour, 4326)["value"] is None
    areas.update(free=[mapping(contour)])
    with pytest.raises(ValueError):
        transformations(settings, plan, contour, 4326)
    assert transformations({}, {}, contour, 4326)["value"] is None


def test_calendar_and_target():
    def run(effects):
        return calendar(dict(source="test", periods=[dict(period=i, events=["test"], effect=x)
                                                     for i, x in enumerate(effects, 1)]), 2, [])
    assert run([2, 0])["value"] == run([0, 2])["value"] == .5
    assert run([2, 0])["periods"][0]["cumulative"] == 2
    for series in ([0], [1, -1], [0, 0]):
        assert run(series)["value"] is None
    with pytest.raises(ValueError):
        run([0, 1, 2])
    assert not check_objects([dict(id="school", type="service")], [], [])[0]["present"]


def test_limits():
    values = dict(goals=.2, land_take=.1, damage=.3, social=.2, changes=.4, time=.5)
    weights = dict(goals=.2, land_take=.1, damage=.1, social=.3, changes=.1, time=.2)
    limits = dict(goals=.2, damage=100, support=.1, investment=1)
    params = dict(weights=weights, limits=limits)
    actual = dict(goals=.2, damage=99, support=.11, investment=1)
    result = aggregate(values, params, actual)
    assert result["value"] == pytest.approx(.72) and result["score"] == pytest.approx(.28)
    assert result["components"][3]["contribution"] == .06
    for key, threshold in (("goals", .21), ("damage", 100), ("support", .1), ("investment", .99)):
        assert aggregate(dict(values, time=None), params, {**actual, key:threshold})["value"] == 0
    assert aggregate(dict(values, time=None), params, actual)["value"] is None
    assert aggregate(values, params, dict(actual, investment=None))["value"] is None
    assert aggregate(values, dict(params, investor=False), dict(actual, investment=None))["value"] == pytest.approx(.72)
    assert aggregate(dict.fromkeys(values, 0), params, actual)["value"] == 1
    with pytest.raises(ValueError):
        aggregate(values, dict(params, weights=dict(weights, time=-1)), actual)


def test_calendar_declarations_and_deadlines():
    goals = [dict(id="places", direction="min", threshold=.9, indicator="provision:school"),
             dict(id="height", direction="max", threshold=20, indicator="height"),
             dict(id="density", direction="range", threshold=[1, 2], indicator="fsi")]
    first = dict(period=1, events=["school"], objects=["s"], effect=0,
                 indicators={"provision:school": .8, "height": 25})
    second = dict(period=2, events=[], effect=2, indicators={"provision:school": .9, "height": 22, "fsi": 1})
    plan = dict(source="test", periods=[second, first])
    result = calendar(plan, 2, goals)
    assert result["first_reached"] == {"places": 2, "density": 2}
    assert [row["achieved"] for row in result["deadlines"]] == [True, False, True]
    assert result["periods"][0]["objects"] == ["s"] and result["periods"][0]["cumulative"] == 0
    with pytest.raises(ValueError):
        calendar(dict(plan, periods=[first, first]), 2, goals)


def test_finance_currency_and_period():
    data = dict(source="test", cash_flows=[-100, 120])
    for key in ("currency", "price_basis"):
        assert financial_metrics({**data, key: "different"}, SETTINGS)["values"]["npv"] is None
    with pytest.raises(ValueError):
        financial_metrics(data, dict(SETTINGS, periods=2))
    result = financial_metrics(data, dict(SETTINGS, rate=.2))
    assert result["values"]["npv"] == pytest.approx(0)
    assert result["discounted"] == [-100, 100]
