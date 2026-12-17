import geopandas as gpd
import pytest
from shapely.geometry import Point, MultiPolygon, box, mapping

from vustbench_core.scenario import (
    block_quantities, combine_buildings, import_aggregates, import_buildings, import_services, replace_services,
)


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
