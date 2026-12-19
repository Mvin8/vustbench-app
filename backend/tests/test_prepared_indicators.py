"""Contract checks shared by the independent prepared indicator fixtures."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "config/indicators.json").read_text(encoding="utf-8-sig"))
METHODS = CATALOG["calculations"]


def test_registry():
    items = CATALOG["indicators"]
    assert list(METHODS) == [r["id"] for r in items]
    assert len(METHODS) == 114 and len({r["groups"][0]["number"] for r in items}) == 9
    assert [r["id"] for r in items if r["number"] == "7.6"] == ["indicator:66", "indicator:67"]
    assert sum(m["method"] == "provision" for m in METHODS.values()) == 35
    for r in items:
        rule = METHODS[r["id"]]
        assert all(rule[k] for k in ("required", "basis", "method", "role", "version", "period", "update", "level"))
        assert r["unit"] == rule["unit"]
        if rule["method"] == "provision":
            assert rule["services"] == (r.get("services") or [r["service"]])
            assert list(rule["components"]) == rule["services"]


def test_delivery(tmp_path):
    from vustbench_app.prepared import load_delivery
    spec = dict(table="demography", file="people.json", source="register", revision="v1",
                units={"births": "people"}, year=2024)
    header = dict(dataset="check", version="a", year=2024, territory="test", boundary="A",
                  state="B", synthetic=True, crs="EPSG:32636", files=[spec])

    def read():
        (tmp_path / "manifest.json").write_text(json.dumps(header))
        return load_delivery(tmp_path, synthetic=True)

    def write(rows):
        (tmp_path / "people.json").write_text(json.dumps(rows))

    data = {"id": 1, "births": 30}
    write([data])
    assert read().tables == {"demography": [data]}
    with pytest.raises(ValueError):
        load_delivery(tmp_path)
    for change in (dict(year=2025), dict(boundary="other"), dict(units={}), dict(units={"births":"m"}), dict(source=""),
                   dict(synthetic=False), dict(file="../people.json")):
        header["files"] = [dict(spec, **change)]
        assert "demography" in read().errors
    header["files"] = [spec]
    write([data, data])
    assert "повтор" in read().errors["demography"]
    header["files"] = [dict(spec, table="blocks", crs=header["crs"], units={"geometry": "m"})]
    write(dict(type="FeatureCollection", features=[dict(properties={"id": 1},
          geometry=dict(type="Polygon", coordinates=[[[0,0],[1,0],[1,1],[0,0]]]))]))
    assert read().tables["blocks"][0]["geometry"].area == 0.5


from shapely.geometry import Point, box
from vustbench_core.indicator_methods import calculate


def records(*rows):
    return [dict(id=i, **r) for i, r in enumerate(rows)]


def one(**fields):
    return records(fields)


@pytest.fixture
def control():
    square = box(0, 0, 1000, 1000)
    data = dict(
        blocks=records(*[dict(geometry=box(i*1000, 0, (i+1)*1000, 1000), boarding=True) for i in range(3)]),
        buildings=records(dict(block_id=0, geometry=box(0,0,500,1000), population=10, workers=5, living_area=100, wear=.4,
                               emergency=True, repair=False, node=0, municipality="a"),
                          dict(block_id=1, geometry=box(1000,0,1250,1000), population=30, workers=5, living_area=900, wear=.2,
                               emergency=False, repair=True, node=1, municipality="b")),
        classes=[dict(id="r", land_use="RESIDENTIAL"), dict(id="i", land_use="INDUSTRIAL")],
        zones=records(dict(geometry=square, code="i"), dict(geometry=box(1000,0,3000,1000), code="r")),
        environment_poll=one(satisfied=3, responses=4), sport_poll=one(satisfied=1, responses=4),
        construction=records(dict(year=2024, floor_area=42), dict(year=2023, floor_area=4)),
        spaces=one(compliant=2, examined=5), limits=one(pollutant="p", period="day", maximum=5),
        samples=records(*[dict(pollutant="p", period="day", value=v) for v in (5, 6)]),
        protected=records(dict(geometry=square),dict(geometry=box(-100,0,500,1000))),
        green=one(geometry=box(0,0,1500,1000)), harm=one(geometry=square),
        impact=one(geometry=box(0,0,300,1000)), species=records(dict(count=1), dict(count=1)),
        demography=one(start=900, end=1100, births=30, deaths=10, arrivals=5, departures=10),
        life=records(*[dict(sex=sex, age=0, end="open", person_years=y, cohort=10)
                       for sex, y in (("all",700),("m",650),("f",750))]),
        cohort=one(start=100, remaining=95),
        settlements=records(*[dict(urban=b, anchor=b, center=b, satellite=not b, suburb=not b, member=b,
                                   population=p, gas=b) for b,p in [(True,120),(False,50)]]),
        trips=records(dict(person=3, origin="a", destination="b"), dict(person=3, origin="b", destination="a")),
        accounts=one(population=100, investment=200e6, grp=300e6, budget=8e6, payroll=1200000, employees=10,
                     poor=7, income=2000, full=2000, residual=400, deflator=2, creative=5, total=50, tourism=4,
                     regional_cpi=110, national_cpi=100, basket="a", national_basket="a"),
        previous_accounts=one(income=1000, population=100, investment=80e6, deflator=1),
        companies=records(dict(kind="company",active=True,size="small"),dict(kind="company",active=True,size="large"),
                          dict(kind="individual",active=True,size="micro"),dict(kind="company",active=False,size="small")),
        towns=one(jobs=10, employees=50, taxes=4, budget=10),
        nodes=records(*[dict(geometry=Point(i*100,0)) for i in range(3)]),
        centers=records(dict(node=0),dict(node=1)), capital=one(node=0), raw=one(node=1),
        municipal=records(dict(node=1,municipality="a"), dict(node=0,municipality="b")),
        exits=records(dict(node=0,allowed=False),dict(node=1,allowed=True)),
        car=records(dict(u=0,v=1,minutes=4), dict(u=1,v=0,minutes=8), dict(u=2,v=1,minutes=2)),
        walk=records(dict(u=0,v=1,minutes=2), dict(u=1,v=0,minutes=3), dict(u=2,v=1,minutes=1)),
        transit=records(dict(origin=0,destination=1,minutes=12),dict(origin=1,destination=0,minutes=16)),
        lamps=one(examined=20,working=15), market=one(price=100,area=45,annual_income=500,household_size=3),
        education=one(qualified=8,adults=10), volunteers=records(dict(person=4),dict(person=4),dict(person=2)))
    for table,amount in [("sme", 120), ("previous_sme", 100)]:
        data[table] = records(*[dict(revenue=amount, employees=1, size=s) for s in ("micro","small","medium")])
    for key in ["roads","water","sewer","heat","storm","electric","gas"]:
        a,b = (5000,15000) if key == "gas" else (8000,2000)
        data[key] = records(dict(length_m=a,compliant=True),dict(length_m=b,compliant=False))
    for target,node in [("fuel",0),("train_station",1),("bus_stop",2),("international",1),("domestic",2),("raw",1)]:
        data.setdefault(target,one(node=node,geometry=Point(node*100,0)))
        data["norm_"+target] = one(minutes=1, mode="car")
    for rule in METHODS.values():
        for k in rule.get("services", []):
            data["norm_"+k] = one(demand=1000,accessibility=10)
            data["service_"+k] = one(node=1,capacity=20)
    return data


# Independent reference results in source document order.
EXPECTED = [
    3, 200/3, 1.75, .25, 2.25, .75, .75, 42, .4, .5,
    100/3, 1.5, 1, 10, .5,
    40, 40/3, .03, .01, -.005, 70, 1/7, .95,
    120, 50, 120, 120, 50, 50, 1, 1, 1,
    2, 3, 8, 10, 7, 200, 1.6, 2, 1, 1, 120, .5, 125, 10, 30, 1.1,
    6, 15, 6, 7, 1, 1, .25, .75, 0, .75, 0, 80,
    1, .8, .8, .8, .8, .8, .25, .75,
    .22, 10, 30, 90, 10, 75, 3,
    .5, .5, .5, .5, .5, 80, .5, .5, .5, .5, .5, .5, .5,
    .5, .5, .5, .5, .5, .5, .5, .5, .5, .5, .5,
    .5, .5, .5, .5, .25, .5, .5, .5, 2, .5, .5, .5, 8, .5, .5,
]


def compute(i, data):
    key = CATALOG["indicators"][i-1]["id"]
    return calculate(key, METHODS[key], data, 2024, crs="EPSG:32636")


@pytest.mark.parametrize("i", range(1, 115))
def test_reference(i, control):
    assert len(EXPECTED) == len(METHODS)
    result = compute(i, control)
    assert result["value"] == pytest.approx(EXPECTED[i-1]), result
    key = CATALOG["indicators"][i-1]["id"]
    from vustbench_core.indicator_methods import dependencies
    for table in dependencies(METHODS[key], control):
        missing = compute(i, {k:v for k,v in control.items() if k != table})
        assert missing["value"] is None and missing["reason"], (table, missing)


def test_footprints_clipped_and_restricted(control):
    from vustbench_app.prepared import evaluate
    control["buildings"][0]["geometry"] = box(-100, 0, 1100, 1000)
    # Объединение двух пятен с перекрытием 0,10 км² и внешней частью 0,10 км².
    assert [compute(i, control)["value"] for i in (3, 4, 5, 6)] == [1.75, .25, 1.75, 1.25]
    rules = {f"indicator:{i}": METHODS[f"indicator:{i}"] for i in range(2, 7)}
    original = evaluate(delivery(control), rules)
    control["restrictions"] = one(geometry=box(1100, 0, 1300, 1000))
    updated = evaluate(delivery(control), rules, previous=original)["rows"]
    assert updated["indicator:3"]["value"] == pytest.approx(1.7)
    assert updated["indicator:4"]["value"] == pytest.approx(.1)
    assert updated["indicator:4"]["details"]["coverage"]["restrictions"] == 1
    assert updated["indicator:6"]["action"] == "reused"
    control["buildings"][0]["geometry"] = Point(0, 0)
    assert compute(2, control)["value"] == pytest.approx(200/3)
    assert all(compute(i, control)["value"] is None for i in (3, 4, 5, 6))
    control["buildings"] = []
    assert [compute(i, control)["value"] for i in (3, 4, 5, 6)] == [1.8, 0, 3, 0]


def test_backups(control):
    square = control["blocks"][0]["geometry"]
    control.update(parks=one(geometry=square), landfills=one(geometry=square))
    for i, source, expected in [(12,"green",1), (14,"impact",100/3)]:
        assert not compute(i,control)["details"].get("is_estimated")
        del control[source]
        r = compute(i,control)
        assert r["details"]["is_estimated"] and r["value"] == pytest.approx(expected)


def test_independent_inputs(control):
    del control["demography"][0]["deaths"]
    assert compute(18,control)["value"] == .03 and compute(19,control)["value"] is None
    control["demography"][0]["deaths"] = 0
    assert compute(19,control)["value"] == 0
    control["life"][0]["end"] = 10
    assert compute(21,control)["value"] is None
    control["buildings"][0]["block_id"] = -1
    assert compute(16,control)["value"] == 40 and compute(17,control)["value"] == 10
    control["previous_sme"].pop()
    assert compute(43,control)["value"] is None
    control["accounts"][0]["basket"] = "b"
    assert compute(48,control)["value"] is None
    control["housing_norm"] = one(threshold=10)
    assert compute(74,control)["value"] == 100
    control["market"][0]["annual_income"] = 0
    assert compute(75,control)["value"] is None
    del control["norm_school"]
    assert compute(77,control)["value"] is None
    assert compute(59,control)["details"]["reached"] == 0
    del control["car"]
    assert compute(49,control)["value"] is None and compute(55,control)["value"] == .25


def test_evaluate_partial(tmp_path):
    from vustbench_app.prepared import Delivery, evaluate, save_report
    source = Delivery(dict(territory="X", boundary="Z", dataset="test", year=2024, state="B", synthetic=True,
                           version="v1"), dict(demography=one(start=900, end=1100, births=30)))
    b = evaluate(source, METHODS)
    assert b["rows"]["indicator:18"]["value"] == .03
    assert b["rows"]["indicator:19"]["reason"]
    path = save_report(tmp_path, b)
    assert json.loads(path.read_text())["header"]["synthetic"]
    source.tables["demography"][0]["births"] = 0
    with pytest.raises(ValueError):
        save_report(tmp_path, evaluate(source, METHODS))


def test_zoning_replacement():
    import geopandas as gp
    from shapely.geometry import mapping
    from vustbench_core.scenario import replace_zones
    selected = gp.GeoDataFrame(geometry=[box(1,0,2,1)], crs=4326)
    old = gp.GeoDataFrame({"functional_zone":["r"]},geometry=[box(0,0,3,1)], crs=4326)
    rules = {"r":"RESIDENTIAL","i":"INDUSTRIAL"}

    def feature(code, end):
        return dict(type="Feature", properties=dict(functional_zone=code), geometry=mapping(box(0,0,end,1)))

    def replace(*features, empty=False):
        layer = dict(type="FeatureCollection", replacement="full", features=list(features), empty=empty)
        return replace_zones(old, selected, layer, rules)

    assert replace_zones(old, selected, None, rules) is old
    assert replace(empty=True).geometry.iloc[0].area == 2
    new = replace(feature("i", 3))
    assert [g.area for g in new.geometry] == [2,1]
    assert old.geometry.iloc[0].area == 3
    for args in [(), (feature("i", 1.5),), (feature("x", 3),), (feature("i", 3),feature("r", 3))]:
        with pytest.raises(ValueError):
            replace(*args)


def delivery(tables, **overrides):
    from vustbench_app.prepared import Delivery
    info = dict(territory="X", boundary="Z", dataset="control-114", year=2024, state="B", synthetic=True,
                version="v1", crs="EPSG:32636")
    return Delivery({**info, **overrides}, tables)


def test_full_reference_export(control,tmp_path):
    from vustbench_app.prepared import evaluate, save_report
    result = evaluate(delivery(control), METHODS)
    file = save_report(tmp_path, result)
    assert "test" in file.parts and not (tmp_path / "city").exists()
    report = json.loads(file.read_text())
    assert report["header"]["dataset"] == "control-114"
    for r, reference in zip(report["rows"].values(), EXPECTED, strict=True):
        assert r["synthetic"] and r["value"] == pytest.approx(reference)


def test_recompute_every_id(control):
    from copy import deepcopy
    from vustbench_app.prepared import evaluate
    base = evaluate(delivery(control), METHODS)
    snapshot = deepcopy(base)
    cases = [
        ("buildings", "living_area", 300), ("buildings","population",40), ("zones","code","r"),
        ("service_school","node",0), ("service_school","capacity",5), ("walk","minutes",50),
        ("norm_school","demand",100), ("car","minutes",50), ("classes","land_use","INDUSTRIAL"),
        ("buildings","node",1), ("year", None, 2025),
    ]
    for table, field, value in cases:
        new = deepcopy(control)
        if field:
            new[table][0][field] = value
        for state in ("B","S"):
            data = delivery(new, state=state, version="v2", base_version="v1", year=2024 if field else value)
            b = base if state == "S" else None
            partial = evaluate(data, METHODS, previous=base, base=b)
            full = evaluate(data, METHODS, base=b)
            for key, row in partial["rows"].items():
                expected = full["rows"][key]
                for k in ("value","reason","details","origin","stamp"):
                    assert row[k] == expected[k], (table, field, state, key, k)
            if field:
                assert partial["rows"]["indicator:1"]["action"] == "reused"
            if table == "service_school":
                assert partial["rows"]["provision:school"]["action"] == "computed"
                assert partial["rows"]["provision:hospital"]["action"] == "reused"
            if table == "zones":
                assert partial["rows"]["indicator:4"]["value"] == .75
                assert partial["rows"]["indicator:16"]["action"] == "reused"
        assert base == snapshot


def test_comparison(control):
    from vustbench_app.prepared import compare_reports, evaluate
    base = evaluate(delivery(control), METHODS)
    control["accounts"][0]["payroll"] *= 2
    control["buildings"][0]["population"] *= 2
    del control["green"]
    control["parks"] = one(geometry=box(0,0,100,100))
    info = dict(state="S",version="v2",base_version="v1",confirmed={"indicator:35":"Бюджет утверждён"},
                forecasts={"indicator:36":dict(source="forecast",version="f1",horizon=1)})
    project = evaluate(delivery(control, **info), METHODS, base=base)
    check = compare_reports(base, project)
    assert check["indicator:36"]["delta"] == 10
    assert check["indicator:35"]["delta"] == 0
    assert check["indicator:16"]["delta"] == 10
    assert check["indicator:12"]["delta"] is None
    assert check["indicator:18"]["scenario"]["value"] is None
    assert check["indicator:18"]["baseline"]["value"] == .03
    assert check["indicator:74"]["scenario"]["details"]["threshold"] == 30
    for change in (dict(base_version="other"),dict(boundary="other"),dict(dataset="other")):
        with pytest.raises(ValueError):
            compare_reports(base,dict(project,header={**project["header"],**change}))


def test_refs():
    from vustbench_core.indicator_links import resolve_reference
    definitions = CATALOG["indicators"]
    assert resolve_reference("indicator:67", definitions) == "indicator:67"
    with pytest.raises(ValueError,match="indicator:66.*indicator:67"):
        resolve_reference("7.6", definitions)
    with pytest.raises(ValueError):
        resolve_reference("indicator:0", definitions)


def test_food_membership(control):
    from vustbench_app.prepared import evaluate, compare_reports
    code = "indicator:111"
    rules = {code:METHODS[code]}
    extra = control.pop("service_bakery")
    base = evaluate(delivery(control), rules)
    project = delivery(control, state="S", base_version="v1", version="v2")
    match = compare_reports(base, evaluate(project, rules, base=base))[code]
    assert match["delta"] == 0 and match["baseline"]["value"] == .5
    control["service_bakery"] = extra
    mismatch = compare_reports(base, evaluate(project, rules, base=base))[code]
    assert mismatch["delta"] is None and mismatch["reason"]
    for field in ("unit",):
        updated = evaluate(project, rules, base=base)
        updated["rows"][code][field] = "%"
        assert compare_reports(base,updated)[code]["delta"] is None
    project.header["year"] += 1
    assert compare_reports(base,evaluate(project, rules, base=base))[code]["delta"] is None


def test_observation_period_and_source():
    from vustbench_app.supplemental import observations
    row = dict(id="indicator:67", unit="б.р.", year=2024, value=.485, estimated=True, source_ids=["a"],
               basis="Охват жилья, исправность неизвестна",origin="approximation")
    doc = dict(territory="city",year=2024,retrieved="2026-12-14",revision="1",
               sources={"a":"https://78.rosstat.gov.ru/"},rows=[row])
    manifest = dict(territory="city",year=2024,series=["indicator:67"])
    result = observations(doc, manifest, METHODS)
    assert result["indicator:67"]["value"] == .485 and "indicator:66" not in result
    row["year"] += 1
    assert observations(doc, manifest, METHODS)["indicator:67"]["value"] is None
    doc["synthetic"] = True
    with pytest.raises(ValueError):
        observations(doc, manifest, METHODS)
