import json
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, MultiPolygon, box, mapping

from vustbench_core.scenario import (
    block_quantities, combine_buildings, import_aggregates, import_buildings, import_services, replace_services,
)
from vustbench_core.block_provision import competitive_counts
from vustbench_core.scenario_calculation import calculate_scenario


def feature(geom, identifier, **fields):
    return {"type": "Feature", "id": identifier, "geometry": mapping(geom), "properties": fields}


def collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


@pytest.fixture
def blocks():
    return gpd.GeoDataFrame(
        geometry=[box(500000, 6600000, 500020, 6600050), box(500020, 6600000, 500040, 6600050)],
        index=["a", "b"], crs=32636,
    ).to_crs(4326)


def wgs(geom):
    return gpd.GeoSeries([geom], crs=32636).to_crs(4326).iloc[0]


def building(geom, identifier, **kwargs):
    fields = dict(is_living=True, number_of_floors=2.5, footprint_area=100,
                  build_floor_area=200, living_area=170, population=8)
    return feature(wgs(geom), identifier, **(fields | kwargs))


@pytest.mark.parametrize("old,new,effect", [
    ([100, 100], [100, 100], 0), ([100, 100], [70, 110], -.1),
    ([100, 300], [70, 350], .05), ([100, 900], [250, 900], .15),
    ([100, 100], [250, 250], 1), ([100, 100], [0, 0], -1), ([100, 300], [70, None], None), ([0, 0], [1, 1], None),
])
def test_unchanged_project_uses_same_block_allocation_on_both_sides(blocks, old, new, effect):
    profile = json.loads((Path(__file__).parents[3] / "config/scenario_risk.json").read_text())
    profile.update(building=json.loads(Path(__file__).with_name("spatial-effects-10.json").read_text()), generation=True)
    passport = dict(provision_method="blocksnet-proportional-2", social_groups=["group"])
    model = dict(nodes=[dict(id="school", operation="service", service="school"),
                        dict(id="group", operation="k_sd", dependencies=[dict(id="school")] * 4)])
    norm = dict(name="school", demand=100, accessibility=10, units=[dict(capacity=10)])
    buildings = collection(building(Point(500010, 6600010), "home", population=4),
                           building(Point(500030, 6600010), "other", population=4))
    city = SimpleNamespace(blocks=blocks, buildings=import_buildings(buildings, blocks, 32636, {}))
    sites = gpd.GeoDataFrame(dict(capacity=[1]), geometry=[wgs(Point(500030, 6600010))], crs=4326)
    matrix = pd.DataFrame([[0, 5], [5, 0]], index=blocks.index, columns=blocks.index)

    def compute(kind, population, capacity, rule, **trace):
        return competitive_counts(population, capacity, matrix, rule, **trace)

    result = calculate_scenario(
        city, blocks.loc[["a"]], blocks, passport, profile, model, {"school": norm}, {"school": sites},
        {"walk": object()}, {"buildings": collection(buildings["features"][0]), "keep_services": True},
        [], is_synthetic=True, project_calculator=compute,
        land_evaluator=lambda *_: dict(selected_ids=["a"], zone_ids=["a", "b", "b"],
                                       baseline=dict(zip(blocks.index, old)), scenario=dict(zip(blocks.index, new))),
    )
    inputs = result["block_inputs"]
    pd.testing.assert_frame_equal(inputs["baseline"], inputs["scenario"])
    assert inputs["baseline"]["school"].demand.tolist() == [1, 1]
    assert result["comparison"].social_damage.eq(0).all()
    assert result["scopes"]["city"]["row"]["support_change"] == 0
    area = result["scopes"]["assessment"]
    assert area["ids"] == ["a"]
    total, project, neighbors = result["capitalization"]["components"]
    assert total["value"] == area["row"]["investment"] == effect
    assert total["baseline"] == sum(old)
    if effect is None:
        assert total["reason"] and area["row"]["efficiency"] is None
    else:
        assert area["row"]["efficiency"] == pytest.approx(effect / 2)
        assert total["raw_value"] == pytest.approx((sum(new) - sum(old)) / sum(old))
        assert area["row"]["land_change_pct"] == pytest.approx((sum(new) - sum(old)) / sum(old) * 100)
    if old[0]:
        assert project["value"] == result["comparison"].at["a", "investment"]
        assert project["delta"] == new[0] - old[0]
        if new[0] == 250:
            assert project["value"] == 1 and project["change_pct"] == 150
    assert not result["building_provision"]


def test_external_buildings_and_aggregates(blocks):
    selected = blocks.loc[["a"]]
    data = collection(
        building(box(500001, 6600001, 500003, 6600003), "polygon", footprint_area=None, build_floor_area=None),
        building(MultiPolygon([box(500006, 6600006, 500008, 6600008),
                               box(500010, 6600010, 500012, 6600012)]), "multi", build_floor_area=400, population=12),
        building(Point(500014, 6600014), "point", is_living=False, living_area=0, population=0),
    )
    data["features"][0]["properties"]["living_area"] = None
    frame = import_buildings(data, selected, 32636, {"living_area_ratio": .5})
    assert frame.at["polygon", "footprint_area"] == pytest.approx(4)
    assert frame.at["polygon", "build_floor_area"] == pytest.approx(10)
    assert frame.at["polygon", "non_living_area"] == pytest.approx(5)
    assert "geometry" in frame.at["polygon", "field_sources"]["footprint_area"]

    data["features"][0]["properties"]["build_floor_area"] = 200
    frame = import_buildings(collection(*data["features"][:2]), selected, 32636, {"living_area_ratio": .5})
    areas = block_quantities(frame, selected, 32636)
    assert areas.at["a", "population"] == 20
    assert areas.at["a", "fsi"] == pytest.approx(.6)
    assert frame.at["multi", "population_balanced"] == 12

    aggregate = {"blocks": [{"block_id": "a", "build_floor_area": 600}], "units": {"build_floor_area": "м²"}}
    imported = import_aggregates(aggregate, selected)
    assert block_quantities(frame.iloc[0:0], selected, 32636, imported).at["a", "fsi"] == pytest.approx(.6)
    assert block_quantities(frame, selected, 32636, imported, compare=True).at["a", "fsi"] == pytest.approx(.6)
    aggregate["blocks"][0]["build_floor_area"] = 500
    with pytest.raises(ValueError, match="a, build_floor_area"):
        block_quantities(frame, selected, 32636, import_aggregates(aggregate, selected), compare=True)


def test_geometry_attributes_empty_and_boundaries(blocks):
    selected = blocks.loc[["a"]]
    inside = Point(500003, 6600010)
    for candidate, error in (
        (building(inside, "X", footprint_area=None), "X, footprint_area"),
        (building(inside, "X", is_living=1), "X, is_living"),
        (building(inside, "X", population=1.5), "X, population"),
        (building(Point(500025, 6600010), "X"), "X, geometry"),
    ):
        with pytest.raises(ValueError, match=error):
            import_buildings(collection(candidate), selected, 32636, {})
    with pytest.raises(ValueError, match="граница отличается"):
        import_aggregates({"blocks": [{"block_id": "a", "geometry": mapping(blocks.loc["b", "geometry"])}],
                           "units": {}}, selected)
    assert import_buildings(collection(), selected, 32636, {}).empty


def test_replacement_retains_neighbours_and_excludes_demolished_service(blocks):
    selected = blocks.loc[["a"]]
    a, b = Point(500004, 6600010), Point(500025, 6600010)
    baseline = import_buildings(collection(building(a, "old"), building(b, "neighbour")), blocks, 32636, {})
    project = import_buildings(collection(building(a, "new")), selected, 32636, {})
    source, scenario = combine_buildings(baseline, blocks, selected, project)
    assert set(source.index) == {"old", "neighbour"}
    assert set(scenario.index) == {"new", "neighbour"}
    norms = {"school": {"units": [{"capacity": 40}, {"capacity": 30}]}}
    buildings = collection(feature(wgs(a), "old-school", service_type="school", capacity=8, building_id="old"),
                           feature(wgs(b), "outside-school", service_type="school"))
    services = import_services(buildings, blocks, baseline, norms)
    assert services.at["outside-school", "capacity"] == 30
    assert services.at["outside-school", "capacity_estimated"]
    assert list(replace_services(services, None, selected, {"old"}).index) == ["outside-school"]
    assert len(services) == 2
    with pytest.raises(ValueError, match="building_id"):
        import_services(collection(buildings["features"][0]), selected, project, norms)
    _, empty = combine_buildings(baseline, blocks, selected, project.iloc[0:0])
    assert list(empty.index) == ["neighbour"]


def test_recovered_population_uses_integer_largest_remainders(blocks):
    selected = blocks.loc[["a"]]
    data = collection(*(building(Point(500003, 6600010), identifier, population=None)
                        for identifier in ("a", "b", "c")))
    result = import_buildings(data, selected, 32636,
                              {"population_total": 7, "population_weights": {"a": 1, "b": 1, "c": 1}})
    assert result.population.to_dict() == {"a": 3, "b": 2, "c": 2}
    assert "наибольших остатков" in result.at["a", "field_sources"]["population"]


def test_baseline_floor_area_uses_known_footprint_and_storeys(blocks):
    selected = blocks.loc[["a"]]
    source = gpd.GeoDataFrame({"id": ["old"], "population": [10], "population_balanced": [10],
                               "building_area": [150.0], "storeys_count": [3]},
                              geometry=[wgs(Point(500003, 6600010))], index=["old"], crs=4326)
    baseline, _ = combine_buildings(source, blocks, selected, None)
    values = block_quantities(baseline, selected, 32636)
    assert values.at["a", "fsi"] == pytest.approx(.45)
    assert "build_floor_area" not in source


def test_spb_project_recovery_preserves_observations_and_passport(blocks):
    geom = Point(500003, 6600010)
    data = collection(
        building(geom, "default", number_of_floors=None, build_floor_area=None, living_area=None, population=0),
        building(geom, "measured", number_of_floors=None, living_area=0),
        building(geom, "split", number_of_floors=None, build_floor_area=None, non_living_area=80),
    )
    frame = import_buildings(data, blocks, 32636, {}, recover_areas=True)
    assert frame.build_floor_area.tolist() == [100, 200, 250]
    assert frame.living_area.tolist() == [90, 0, 170]
    assert frame.number_of_floors.tolist() == [1, 2, 2.5]
    assert frame.population.tolist() == [0, 8, 8]
    assert frame.estimated_floors_count.tolist() == [True, False, False]
    assert frame.estimated_living_area_count.tolist() == [True, False, False]
    custom = import_buildings(data, blocks, 32636, {"living_area_ratio": .75}, recover_areas=True)
    assert custom.living_area.tolist() == [75, 0, 170]


def test_spb_import_reads_city_field_names(blocks):
    item = feature(wgs(Point(500003, 6600010)), "city", building_area=100, storeys_count=4,
                   is_living=True, living_area=0, population_balanced=0)
    frame = import_buildings(collection(item), blocks, 32636, {}, recover_areas=True)
    assert frame.at["city", "build_floor_area"] == 400
    assert frame.at["city", "population"] == frame.at["city", "living_area"] == 0
    assert frame.at["city", "field_sources"]["footprint_area"] == "properties.building_area"
    assert not frame.at["city", "estimated_floor_area_count"]


def test_generation_recovery(blocks):
    from vustbench_core.generation import check_buildings

    data = collection(*(building(Point(500003, 6600010), identifier, population=pop, number_of_floors=2.5,
                                footprint_area=100, build_floor_area=None)
                        for identifier, pop in zip("abc", (4, None, None))))
    check_buildings(data, blocks)
    result = import_buildings(data, blocks, 32636,
                              {"population_total": 11, "population_weights": {"b": 2, "c": 1}})
    assert result.population.tolist() == [4, 5, 2]
    assert result.build_floor_area.tolist() == [250] * 3
    data["features"][0]["properties"]["population"] = None
    result = import_buildings(data, blocks, 32636, {"living_m2_per_person": 30})
    assert result.population.iloc[0] == 6


def test_generation_recovered_floor_balance_and_population(blocks):
    item = building(Point(500003, 6600010), "home", build_floor_area=None, non_living_area=10)
    with pytest.raises(ValueError, match="home.*build_floor_area"):
        import_buildings(collection(item), blocks, 32636, {}, generation=True)
    item["properties"].update(is_living=False, living_area=0, non_living_area=250)
    with pytest.raises(ValueError, match="home.*population"):
        import_buildings(collection(item), blocks, 32636, {}, generation=True)


def test_service_floor_unit_and_ambiguity(blocks):
    geom = Point(500003, 6600010)
    buildings = import_buildings(collection(building(geom, "home")), blocks, 32636, {})
    item = feature(wgs(geom), "unit", building_id="home", area=30, service_type="shop")
    units = [dict(build_floor_area=a, capacity=c) for a, c in [(10, 5), (20, 10), (30, 20)]]

    def read():
        return import_services(collection(item), blocks, buildings, {"shop": {"units": units}}, strict=True).iloc[0]

    row = read()
    assert row.capacity == 20 and row.capacity_estimated and row.capacity_source == "catalog:build_floor_area"
    units.append(dict(build_floor_area=30, capacity=40))
    assert read().capacity == 10
    item["properties"]["capacity"] = 17
    assert read().capacity == 17 and not read().capacity_estimated
