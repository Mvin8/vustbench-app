import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely import box

from vustbench_core.block_provision import block_capacity, block_population, competitive_counts, scenario_counts
from vustbench_core.scenario import import_services


NORM = {"name": "school", "demand": 120, "accessibility": 15, "units": [{"capacity": 100}]}


@pytest.mark.parametrize("minutes, expected", [(15., .75), (15.01, .5), (np.inf, .5)])
def test_matches_blocksnet_at_boundary_and_outside(minutes, expected):
    ids = pd.Index(["home", "neighbour", "empty"])
    population = pd.Series([1000, 1000, 0], index=ids)
    capacity = pd.Series([0, 180, 0], index=ids)
    time = pd.DataFrame([[0, minutes, np.inf], [1, 0, np.inf], [np.inf, np.inf, 0]], index=ids, columns=ids)
    totals = competitive_counts(population, capacity, time, NORM)
    assert totals.demand.tolist() == [120, 120, 0]
    assert totals.supplied.tolist() == [60 if minutes <= 15 else 0, 120, 0]
    assert totals.supplied.sum() / totals.demand.sum() == expected
    assert totals.index.equals(ids)
    with pytest.raises(ValueError, match="ID кварталов"):
        competitive_counts(population, capacity, time.iloc[::-1], NORM)


@pytest.mark.parametrize("ids", [[2, 10, 11], ["block:2", "block:10", "block:11"]])
def test_equal_travel_times_and_one_seat_ignore_input_order(ids):
    population = pd.Series([1, 1, 0], index=ids)
    capacity = pd.Series([0, 0, 1], index=ids)
    matrix = pd.DataFrame([[0, 30, 5], [30, 0, 5], [30, 30, 0]], index=ids, columns=ids)
    original = competitive_counts(population, capacity, matrix, NORM)
    reordered = competitive_counts(population[::-1], capacity[::-1], matrix.iloc[::-1, ::-1], NORM)
    assert original.supplied.tolist() == [.5, .5, 0]
    pd.testing.assert_frame_equal(original, reordered.loc[ids])


def test_new_service_cannot_break_a_tie_in_a_disconnected_area():
    population = pd.Series([1] * 8 + [0, 1, 1, 0])
    capacity = pd.Series([0] * 11 + [1])
    times = np.full((12, 12), np.inf)
    np.fill_diagonal(times, 0)
    matrix = pd.DataFrame(times)
    matrix.loc[0:7, 8] = 1
    matrix.loc[9:10, 11] = 2
    norm = dict(NORM, demand=1000, accessibility=10)
    before = competitive_counts(population, capacity, matrix, norm)
    capacity[8] = 1
    after = competitive_counts(population, capacity, matrix, norm)
    assert before.supplied.sum() == 1 and after.supplied.sum() == 2
    pd.testing.assert_frame_equal(before.loc[9:], after.loc[9:])


def test_quarterly_rounding_and_unknown_service_inventory():
    ids = pd.Index(["home", "neighbour", "empty"])
    blocks = pd.DataFrame(index=ids)
    buildings = pd.DataFrame(dict(block_id=["home", "home", "neighbour", None], population=[2, 2, 4, 1000]))
    sites = pd.DataFrame(dict(block_id=["neighbour", None], capacity=[1, 100]))
    norm = dict(NORM, demand=100)
    assert block_population(buildings, blocks).tolist() == [4, 4, 0]
    assert block_capacity(sites, blocks).tolist() == [0, 1, 0]
    matrix = pd.DataFrame(0, index=ids, columns=ids)

    def evaluate(layer, contour):
        return scenario_counts(
            buildings, {"school": layer}, {"school": norm}, object(), blocks, contour,
            compute=lambda kind, pop, cap, rule: competitive_counts(pop, cap, matrix, rule))

    sums, ratios, errors = evaluate(sites, ids)
    assert not errors and sums["school"] == dict(demand=2, supplied=1)
    assert ratios["school"].isna().tolist() == [False, False, True]
    assert evaluate(sites, ["home"])[0]["school"] == dict(demand=1, supplied=0)
    assert evaluate(sites.assign(capacity=[2,100]), ["home"])[0]["school"] == dict(demand=1, supplied=1)
    assert evaluate(sites.iloc[:0], ids)[0]["school"] == dict(demand=2, supplied=0)
    assert "состава" in evaluate(None, ids)[2]["school"]
    assert "спроса" in evaluate(sites, ["empty"])[2]["school"]


def test_project_capacity_zero_and_lower_median():
    norm = dict(NORM, units=[dict(capacity=n) for n in (10, 20, 20, 30, 40)])
    blocks = gpd.GeoDataFrame(geometry=[box(-1, -1, 1, 1)], index=["a"], crs=4326)
    points = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": str(i), "geometry": {"type": "Point", "coordinates": [0, 0]},
         "properties": dict(service_type="school", capacity=capacity, area=10)}
        for i, capacity in enumerate([0, None])]}
    services = import_services(points, blocks, None, {"school": norm}, strict=True, allow_zero=True)
    assert services.capacity.tolist() == [0, 20]
    assert services.capacity_estimated.tolist() == [False, True]


def test_equal_priority_per_person_when_population_grows():
    times = pd.DataFrame([[0, 20, 5], [20, 0, 5], [20, 20, 0]])
    seats = pd.Series([0, 0, 60])
    for residents in (1000, 10000):
        result = competitive_counts(pd.Series([residents, 1000, 0]), seats, times, NORM)
        ratios = result.supplied / result.demand
        assert ratios[0] == pytest.approx(ratios[1])
        assert ratios[0] == pytest.approx(60 / (120 + residents * .12))
        assert result.supplied.sum() == pytest.approx(60)


def test_limited_capacity_favors_short_walk_and_reuses_surplus():
    norm = dict(NORM, demand=1000)
    times = pd.DataFrame([[0, 20, 4, 4], [20, 0, 9, 20], [20]*4, [20]*4])
    homes = pd.Series([10, 10, 0, 0])
    def allocate(first, second):
        return competitive_counts(homes, pd.Series([0, 0, first, second]), times, norm).supplied
    assert allocate(6, 0).tolist() == pytest.approx([4, 2, 0, 0])
    # Оба поставщика покрывают первый квартал. Остаток первого доступен второму.
    assert allocate(14, 8).tolist() == pytest.approx([10, 9, 0, 0])
    assert allocate(20, 20).tolist() == pytest.approx([10, 10, 0, 0])


def test_only_positive_project_flows_are_split_by_site_capacity():
    ids = pd.Index(["home", "neighbor", "busy", "far"])
    blocks = pd.DataFrame(index=ids)
    homes = pd.DataFrame(dict(block_id=["home", "busy"], population=[100, 100]))
    sites = pd.DataFrame(dict(block_id=["home", "neighbor", "neighbor", "neighbor", "busy", "far"],
                              capacity=[2, 10, 30, 0, 5, 120], geometry=[None]*6))
    times = pd.DataFrame(5., index=ids, columns=ids)
    times.loc["home", "far"] = 20
    providers = {}
    def compute(kind, population, capacity, rule, **trace):
        return competitive_counts(population, capacity, times, rule, **trace)

    totals, _, errors = scenario_counts(homes, {"school": sites}, {"school": NORM}, object(),
                                        blocks, ["home"], compute=compute, project_ids=["home"], providers=providers)
    assert not errors
    assert providers["school"].supplied.to_dict() == pytest.approx({0: 2, 1: 2.5, 2: 7.5})
    assert providers["school"].supplied.sum() == pytest.approx(totals["school"]["supplied"])
