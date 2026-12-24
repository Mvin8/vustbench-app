import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely

from vustbench_core.block_risk import environmental_effect, evaluate_modules, validate_modules


@pytest.fixture
def method():
    return json.loads((Path(__file__).parents[3] / "config/scenario_risk.json").read_text())["block_evaluation"]


def test_weights_and_mandatory_components(method):
    validate_modules(method)
    social, investment, env = method["modules"]
    with pytest.raises(ValueError):
        validate_modules(dict(method, modules=[dict(social, weight=.5), dict(investment, weight=1/6), env]))
    with pytest.raises(ValueError):
        validate_modules(dict(method, modules=[social, investment, dict(env, component_weights=dict(
            noise=.5, insolation=.25, recreation=.25))]))
    frame = pd.DataFrame({"environment:noise": [.3], "environment:insolation": [0.], "environment:recreation": [-.6]})
    assert environmental_effect(frame.index, frame, env).environment[0] == pytest.approx(-.1)
    for invalid in [frame.iloc[:, :2], frame.replace(0., np.nan), frame.replace(0., 1.1)]:
        with pytest.raises(ValueError):
            environmental_effect(frame.index, invalid, env)


def test_three_effects(method):
    before = pd.DataFrame({"g": [1., 0., .5, .5]})
    after = pd.DataFrame({"g": [0., 1., .3, .5]})
    nodes = {"g": {"dependencies": [{"id": "jobs"}] * 4}, "jobs": {"activity": "jobs"}}
    before["jobs"], after["jobs"] = before.g**.5, after.g**.5
    land = {"baseline": dict.fromkeys(before.index, 100), "scenario": dict(enumerate([0, 200, 140]))}
    env = pd.DataFrame({"environment:"+k: [-1., 1., .1, .2] for k in ("noise", "insolation", "recreation")})
    scores = evaluate_modules(method, before, after, ["g"], nodes, set(), land=land, environment=env)
    assert list(scores.investment[:3]) == pytest.approx([-1, .5, 40/140])
    assert list(scores.land_change_pct[:3]) == pytest.approx([-100, 100, 40])
    assert list(scores.efficiency[:3]) == pytest.approx([-1, 2.5/3, (-.2 + 40/140 + .1)/3])
    assert pd.isna(scores.efficiency[3]) and scores.environment[3] == pytest.approx(.2)


def test_common_grid_and_shadow(method):
    from vustbench_core.environment import surfaces, obstacles, physical_effects

    params = method["modules"][2]["parameters"]
    crs = 32636
    x, y = 350000, 6650000
    yard = gpd.GeoDataFrame(geometry=[shapely.box(x-38, y+1, x+38, y+39)], crs=crs)
    road = gpd.GeoDataFrame(dict(source_noise_db=[82.], geometric_mean_freq_hz=[1000.]),
        geometry=[shapely.LineString([(x-100, y-15), (x+100, y-15)])], crs=crs)
    buildings = gpd.GeoDataFrame(dict(number_of_floors=[2, 20], footprint_area=[50, 1800]),
        geometry=[shapely.Point(x+85, y+40), shapely.box(x-90, y-10, x+90, y)], crs=crs)
    new = obstacles(buildings, crs, params)
    assert new.area.iloc[0] == pytest.approx(50, rel=.001)
    assert buildings.geom_type.iloc[0] == "Point"
    old = new.iloc[:1]
    result = surfaces(yard, [old, new], road, params)
    assert result.i0[0] > result.i1[0] and result.h0[0] > result.h1[0]
    pd.testing.assert_frame_equal(result, surfaces(yard, [old, new.iloc[::-1]], road, params))
    same = physical_effects(surfaces(yard, [old, old], road, params))
    assert same["environment:noise"] == same["environment:insolation"] == 0


def test_area_means_and_darkness():
    from vustbench_core.environment import physical_effects

    samples = pd.DataFrame(dict(area=[1, 3], i0=[1., 9.], i1=[2., 4.], h0=[6, 6], h1=[0, 4], day=[12, 12]))
    row = physical_effects(samples)
    assert row["baseline.environment:noise"] == pytest.approx(10*np.log10(7))
    assert row["environment:noise"] == pytest.approx(1/3)
    assert row["environment:insolation"] == -.25
    assert physical_effects(samples.iloc[:1])["scenario.environment:insolation"] == 0


def test_external_park_and_shared_surface(method, monkeypatch):
    from vustbench_core import environment
    samples = pd.DataFrame(dict(area=[1, 3], i0=[1., 9.], i1=[1., 9.], h0=[6, 6], h1=[6, 6],
                                day=[12, 12]), index=["a", "b"])
    blocks = gpd.GeoDataFrame(index=samples.index, crs=32636,
        geometry=[shapely.box(0, 0, 20, 20), shapely.box(20, 0, 40, 20)])
    monkeypatch.setattr(environment, "surfaces", lambda area, *_: samples.loc[area.index])
    old = dict(assignments={"p": {"home": 40}}, locations=pd.Series({"p": "b"}),
               reachable={"a": {"p"}, "b": {"p"}}, capacity=pd.Series({"p": 100}), used=pd.Series({"p": 40}))
    module = method["modules"][2]

    def compare(after):
        frame = environment.compare(blocks, ["a"], ["a"], None, blocks, [old, after], module["parameters"])
        return environmental_effect(frame.index, frame, module)

    assert compare(old).environment.eq(0).all()
    samples.at["b", "h1"] = 2.
    result = compare(dict(old, assignments={"p": {"home": 70}}, used=pd.Series({"p": 70})))
    assert result.loc["assessment", "environment:insolation"] == pytest.approx(-.25)
    assert result.loc["assessment", "environment"] == pytest.approx((-.25-.3)/3)
    assert result.loc["a", "environment"] == result.loc["project", "environment"] == pytest.approx(-.1)
    assert result.loc["b", "environment"] < result.loc["assessment", "environment"]


def test_map_frames_and_building_values(method):
    import objectnat
    from vustbench_core.environment_detail import detail

    params = method["modules"][2]["parameters"]
    x, y = 350016, 6650016
    homes = gpd.GeoDataFrame({"height_m": [48.]}, index=["house"],
        geometry=[shapely.box(x-30, y-15, x+30, y)], crs=32636)
    road = gpd.GeoDataFrame(dict(source_noise_db=[82.], geometric_mean_freq_hz=[1000.]),
        geometry=[shapely.LineString([(x-100, y-26), (x+100, y-26)])], crs=32636)
    buildings, corners, hours, times, frames = detail(homes, road, params, (x, y), "insolation")
    assert 0 < buildings.loc["house", "value"] < 12
    assert len(times) == len(frames) and times[0] < times[-1]
    sunlight = np.unpackbits(frames, axis=1).reshape(len(times), *hours.shape)
    np.testing.assert_allclose(sunlight.sum(axis=0) / 3, hours)
    check = objectnat.get_insolation(homes, params["date"], height_column="height_m",
        area=shapely.box(x-40, y-40, x+40, y+40), grid_step=2,
        time_step_min=params["time_step_min"], min_sun_elevation=params["min_sun_elevation"])
    left, top = corners[0]
    np.testing.assert_allclose(hours[((top-check.geometry.y)/2).astype(int),
                                     ((check.geometry.x-left)/2).astype(int)], check.sun_hours)
    assert hours[180, 192] < hours[210, 192]
    buildings, _, db, times, frames = detail(homes, road, params, (x, y), "noise")
    assert buildings.loc["house", "value"] > params["target_noise_db"]
    assert db[90, 96] < db[102, 96] and not frames and not times


def test_noise_map_across_utm_boundary(method):
    from vustbench_core.environment_detail import detail

    params = method["modules"][2]["parameters"]
    x, y = 310080, 6650016
    homes = gpd.GeoDataFrame({"height_m": [12.]}, index=["house"],
        geometry=[shapely.box(x-30, y-15, x+30, y)], crs=32636)
    road = gpd.GeoDataFrame(dict(source_noise_db=[82.], geometric_mean_freq_hz=[1000.]),
        geometry=[shapely.LineString([(x-100, y-26), (x+100, y-26)])], crs=32636)
    assert homes.estimate_utm_crs().to_epsg() == 32635
    buildings, _, db, _, _ = detail(homes, road, params, (x, y), "noise")
    assert buildings.loc["house", "value"] > params["target_noise_db"]
    assert db[90, 96] < db[102, 96]
