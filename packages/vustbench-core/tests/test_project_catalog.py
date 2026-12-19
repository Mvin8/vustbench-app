"""Проверка состава приложения 1, пространственных балансов и таблицы 11."""

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pytest
from shapely import box

from vustbench_core.footprints import building_areas, spatial_indicators
from vustbench_core.indicator_links import catalog_assessment, project_catalog
from vustbench_core.social import compare_profiles, settlement


def config(name):
    path = Path(__file__).resolve().parents[3] / "config" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))


def test_document_inventory_and_dependency_expansion():
    catalog, model = config("indicators"), config("social_support")
    method = config("scenario_risk")["project_evaluation"]
    groups = [n["id"] for n in model["nodes"] if n["operation"] == "k_sd"]
    rows = catalog["indicators"]
    assert len(rows) == len({r["id"] for r in rows}) == 114
    assert [r["id"] for r in rows if r["number"] == "7.6"] == ["indicator:66", "indicator:67"]
    # Снимок сверенных реквизитов приложения, независимо от настраиваемых вычислителей.
    keys = ("id", "number", "name", "unit", "groups")
    values = json.dumps([[r[k] for k in keys] for r in rows], ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(values.encode()).hexdigest() == "4ee3805f383b89c93f13a52f0702745bdea963af9fbb60ca33bca0de2e02c0e9"
    absent = {"9.1.5", "9.2.3", "9.2.5", "9.2.6", "9.4.8", "9.5.1", "9.6.2", "9.6.3", "9.7.2", "9.8.1"}
    available = {kind for row in rows if row["number"] not in absent
                 for kind in catalog["calculations"][row["id"]].get("services", [])}
    assert len(available) == 28 and len(groups) == 7

    def assess():
        table = project_catalog(catalog, model, available, groups, method)
        return catalog_assessment(rows, table)

    roles = assess()
    hidden = [r for r in roles if not r["visible"]]
    assert len(hidden) == 19 and all(r["exclusion_reason"] for r in hidden)
    assert all(r["number"].startswith("4.") or r["number"] in absent for r in hidden)
    assert sum(r["comparison_only"] for r in roles) == 56
    assert sum(r["visible"] and bool(r["dependencies"]) for r in roles) == 39
    for number, group in (("9.1.1", "social"), ("9.3.3", "social"), ("2.2", "land_take"),
                          ("2.4", "damage"), ("3.2", "changes"), ("6.2", "social"), ("8.6", "social")):
        row = next(r for r in roles if r["number"] == number)
        assert {"criterion": group} in row["dependencies"]
    stats = {"9.1.6", "9.5.5", "9.6.4", "9.7.4"}
    assert all(r["comparison_only"] for r in roles if r["number"] in stats)
    catalog["project_inputs"]["changes"].extend(["indicator:7"] * 2)
    rows[6]["value"] = None
    assert assess()[6]["dependencies"] == [{"criterion": "changes"}]
    assert sum(r["comparison_only"] for r in assess()) == 55


def test_union_across_boundary_with_duplicate_hole_and_restriction():
    blocks = gpd.GeoSeries([box(0, 0, 100, 10), box(100, 0, 200, 10)], crs=3857)
    a, b = box(88, 0, 112, 10), box(80, 0, 90, 10)
    buildings = gpd.GeoDataFrame(dict(build_floor_area=[480, 100]), geometry=[a, b], crs=3857)
    zones = gpd.GeoDataFrame(dict(land_use=["BUSINESS"]), geometry=[box(0, 0, 200, 10)], crs=3857)
    spatial = building_areas(blocks, buildings)
    assert spatial[2].build_floor_area.tolist() == pytest.approx([340, 240])
    values, _ = spatial_indicators(spatial, zones, [box(90, 0, 110, 10)])
    assert values["1.6"].tolist() == pytest.approx([.0002, .00012])
    assert values["1.5"].tolist() == pytest.approx([.0008, .00088])
    assert (values["1.4"] + values["1.3"]).tolist() == pytest.approx([.0009, .0009])
    assert values["1.4"].tolist() == pytest.approx([.0001, .00002])
    assert (values["1.5"] + values["1.6"]).tolist() == pytest.approx(values["1.1"].tolist())
    duplicated = building_areas(blocks, buildings.iloc[[0, 1, 0]])
    assert duplicated[2].footprint_area.tolist() == [200, 120]
    buildings.at[0, "geometry"] = a.difference(box(92, 1, 96, 5))
    assert building_areas(blocks, buildings)[2].footprint_area.tolist() == [184, 120]


def test_empty_unknown_and_verified_are_distinct():
    blocks = gpd.GeoSeries([box(0, 0, 100, 10)], crs=3857)
    empty = gpd.GeoDataFrame(geometry=[], crs=3857)
    known, _ = spatial_indicators(building_areas(blocks, empty))
    assert known["1.6"][0] == 0 and known["1.5"][0] == known["1.1"][0]
    for missing in (None, gpd.GeoDataFrame(geometry=[None], crs=3857)):
        unknown, _ = spatial_indicators(building_areas(blocks, missing))
        assert unknown[["1.3", "1.4", "1.5", "1.6"]].isna().all().all()
    checked, _ = spatial_indicators(building_areas(blocks, None, verified=pd.Series([100])))
    assert checked["1.5"][0] == .0009 and checked["1.6"][0] == .0001
    assert checked[["1.3", "1.4"]].isna().all().all()


def test_table_eleven_boundary_and_comparison():
    model = config("social_support")
    low, high = limits = [.3, .7]
    for code, mask in enumerate(("HHLH", "LHHH", "HLHH", "LLHL", "HHHL", "HHHH"), 1):
        row = settlement([low if x == "L" else high for x in mask], model, limits)
        assert row["type_id"] == str(code) and row["type_name"] and row["reason"] is None
    invalid = [settlement(axes, model, bounds) for axes, bounds in (
        ([low]*4, limits), ([high]*4, None), ([high]*4, [high, low]), ([high]*3+[None], limits))]
    assert all(r["type_id"] is None for r in invalid) and len({r["reason"] for r in invalid}) == 4
    before = dict(name="Группа", composition=["s"], typology=settlement([high, low, high, high], model, limits))
    after = dict(before, typology=row)
    pair, = compare_profiles({"g": before}, {"g": after}, ["a"])
    assert pair["delta"] == pytest.approx([0, .4, 0, 0])
    after["composition"] = ["other"]
    pair, = compare_profiles({"g": before}, {"g": after}, ["a"])
    assert pair["delta"] == [None]*4 and pair["reason"]


def test_block_inputs_are_unique_and_reachable():
    from vustbench_core.indicator_links import block_catalog

    model = config("social_support")
    groups = [n["id"] for n in model["nodes"] if n["operation"] == "k_sd"]
    links = block_catalog(model, groups, ["school"], config("indicators"))
    items = {r["id"]: r for r in links["inputs"]}
    assert len(items) == len(links["inputs"])
    assert any(len(row["dependencies"]) > 1 for row in items.values())
    assert any(row["layer_id"] is None for row in items.values())
    assert {dep["path"][0] for row in items.values() for dep in row["dependencies"]} == set(groups)
    assert set(links["criteria"]) == {"social_damage"}
