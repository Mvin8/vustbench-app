import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, MultiPolygon, Point, box

from vustbench_core.land_value import (
    BASE_FEATURES, METRIC_CRS, MODEL_FEATURES, land_influence_ids, predict_land_values, prepare_land_features,
)


def inputs():
    blocks = gpd.GeoDataFrame(
        geometry=[MultiPolygon([box(0, 0, 25, 100), box(25, 1, 100, 101).buffer(-0.001)]),
                  box(400, 0, 500, 100), box(4000, 0, 4100, 100), LineString([(0, 200), (0, 300)])],
        index=["b", "a", "c", "line"], crs=METRIC_CRS,
    )
    buildings = gpd.GeoDataFrame({
        "is_living": [True, False, True],
        "population_balanced": [0, 0, 21],
        "storeys_count": [None, 2, 3],
        "building_area": [100.0, 50.0, 100.0],
        "living_area": [None, None, 0.0],
    }, geometry=[Point(10, 10), Point(5, 5), Point(450, 50)], crs=METRIC_CRS)
    zones = gpd.GeoDataFrame({"functional_zone": ["shops", "houses"]},
                             geometry=[box(-10, -10, 25, 110), box(25, -10, 4200, 110)], crs=METRIC_CRS)
    return blocks, buildings, zones, {"shops": "BUSINESS", "houses": "RESIDENTIAL"}, pd.Series(
        {"a": 135.0, "b": 120.0, "c": 160.0}
    )


def test_blocksnet_input_preserves_population_and_ids():
    blocks, buildings, *rest = inputs()
    original = buildings.copy()
    result = prepare_land_features(blocks, buildings, *rest)
    pd.testing.assert_frame_equal(buildings, original)
    assert result.index.equals(blocks.index)
    assert result.loc["line", "reason"]
    assert pd.isna(result.loc["b", "reason"])
    assert result.loc["b", "land_use"] == "RESIDENTIAL"
    assert result.loc["b", "business"] == pytest.approx(2500 / blocks.area["b"])
    assert result.loc["b", "share"] == pytest.approx(result.loc["b", "residential"])
    assert result.loc["b", "living_area"] == 90
    assert result.loc["b", "non_living_area"] == 110
    assert result.loc["b", "estimated_living_area_count"] == 1
    assert result.loc["b", "estimated_floors_count"] == 1
    assert result.loc["b", "area_accessibility"] == 120
    assert result.loc["b", "fsi"] == pytest.approx(200 / blocks.area["b"])
    assert result.loc["b", "population"] == 0
    assert result.loc["a", "population"] == 21
    assert result.loc["a", "living_area"] == 0
    assert result.loc["c", "population"] == 0
    assert result.loc["c", "fsi"] == 0
    assert pd.isna(result.loc["c", "morphotype"])


def test_no_imputation_in_project_or_for_disconnected_access():
    blocks, buildings, zones, rules, accessibility = inputs()
    accessibility["a"] = np.inf
    result = prepare_land_features(blocks, buildings, zones, rules, accessibility, project_ids=["b"])
    assert result.loc["b", "estimated_living_area_count"] == 0
    assert pd.isna(result.loc["b", "living_area"])
    assert result.loc["b", "reason"]
    assert "интермодальной" in result.loc["a", "reason"]


def test_project_aggregates_and_multiple_influence_origins():
    blocks, buildings, *rest = inputs()
    values = {"population": 3, "footprint_area": 25, "build_floor_area": 150, "living_area": 145}
    result = prepare_land_features(blocks, buildings.iloc[2:], *rest, aggregates={"b": values}, project_ids=["b"])
    assert result.loc["b", "non_living_area"] == 5
    assert result.loc["b", "fsi"] == pytest.approx(150 / blocks.area["b"])
    assert land_influence_ids(blocks, ["b", "a"]).tolist() == ["b", "a"]
    assert land_influence_ids(blocks.iloc[:3], ["c"]).tolist() == ["c"]


def test_project_buildings_keep_their_own_measurements():
    blocks, buildings, *rest = inputs()
    buildings.loc[2, ["footprint_area", "build_floor_area", "living_area", "population"]] = [80, 320, 125, 10]
    result = prepare_land_features(blocks, buildings, *rest, project_ids=["a"])
    assert result.loc["a", "population"] == 10
    assert result.loc["a", "footprint_area"] == 80
    assert result.loc["a", "l"] == 4
    assert result.loc["a", "non_living_area"] == 195
    assert result.loc["a", "estimated_floors_count"] == 0
    assert result.loc["b", "estimated_floors_count"] == 1


def test_no_zoning_gives_reason_and_null_values():
    blocks, buildings, zones, rules, accessibility = inputs()
    frame = prepare_land_features(blocks, buildings, zones.iloc[0:0], rules, accessibility)
    result = predict_land_values(frame, Model())
    assert result.reason.notna().all()
    assert result.land_value.isna().all()


class Model:
    feature_names_ = MODEL_FEATURES

    def get_cat_feature_indices(self):
        return [7, 19]

    def predict(self, frame):
        assert len(frame.columns) == 101
        assert list(frame.columns) == MODEL_FEATURES
        assert frame.loc["a", "lag500_population"] == 0
        assert frame.loc["b", "lag500_population"] == 21
        assert frame.loc["a", "n_neighbors_3000"] == 1
        assert frame.loc["c", "n_neighbors_3000"] == 0
        return np.log1p(frame.site_area * 1234)


def test_incompatible_model_is_rejected():
    assert len(BASE_FEATURES) == 21
    assert len(set(MODEL_FEATURES)) == 101
    model = Model()
    model.feature_names_ = MODEL_FEATURES[::-1]
    with pytest.raises(ValueError, match="101"):
        predict_land_values(None, model)


def test_urbanomy_inverts_log_total_and_preserves_unavailable():
    pytest.importorskip("urbanomy")
    features = prepare_land_features(*inputs())
    result = predict_land_values(features, Model())
    assert result.loc["a", "land_value"] == pytest.approx(1234 * 10_000)
    assert result.loc["b", "land_value_per_sqm"] == pytest.approx(1234)
    assert pd.isna(result.loc["line", "land_value"])
    assert result.loc["line", "reason"]


def test_missing_categories_keep_block_in_urbanomy_context():
    pytest.importorskip("urbanomy")
    blocks, buildings, zones, rules, access = inputs()
    features = prepare_land_features(blocks, buildings, zones.iloc[:1], rules, access)

    class MissingModel(Model):
        def predict(self, frame):
            assert frame.loc["a", "land_use"] == "missing"
            assert frame.loc["c", "morphotype"] == "missing"
            assert pd.isna(frame.loc["a", "share"])
            assert frame.loc["b", "lag500_share"] == pytest.approx(frame.loc["b", "share"])
            return super().predict(frame)

    result = predict_land_values(features, MissingModel())
    assert result.loc["a", "missing_land_use"]
    assert result.loc["a", "land_value_per_sqm"] == pytest.approx(1234)


def test_tiny_slivers_do_not_poison_unit_price_or_neighbor_selection():
    blocks, buildings, *rest = inputs()
    blocks.loc["tiny", "geometry"] = box(55, 55, 55.5, 55.5)
    blocks.loc["unit", "geometry"] = box(58, 55, 59, 56)
    features = prepare_land_features(blocks, buildings, *rest)
    assert "меньше 1 м²" in features.loc["tiny", "reason"]
    assert "интермодальной" in features.loc["unit", "reason"]
    assert land_influence_ids(blocks, ["a"]).tolist() == ["b", "a", "unit"]
    assert land_influence_ids(blocks, ["tiny"]).tolist() == ["tiny"]


def test_disconnected_block_is_still_a_neighbor_but_gets_no_price():
    pytest.importorskip("urbanomy")
    blocks, buildings, zones, rules, access = inputs()
    access["a"] = np.inf
    features = prepare_land_features(blocks, buildings, zones, rules, access)

    class DisconnectedModel(Model):
        def predict(self, frame):
            assert pd.isna(frame.loc["a", "area_accessibility"])
            assert frame.loc["b", "lag500_area_accessibility"] == pytest.approx(140)
            return super().predict(frame)

    result = predict_land_values(features, DisconnectedModel())
    assert pd.isna(result.loc["a", "land_value"])
    assert result.loc["a", "reason"]
    assert result.loc["b", "land_value_per_sqm"] == pytest.approx(1234)


def test_zone_only_prediction_preserves_lags():
    pytest.importorskip("urbanomy")
    features = prepare_land_features(*inputs())

    class Zone(Model):
        def predict(self, frame, thread_count):
            assert list(frame.index) == ["b"] and thread_count == 1
            assert frame.loc["b", "lag500_population"] == 21
            return np.log1p(frame.site_area * 1234)

    control = predict_land_values(features, Model())
    actual = predict_land_values(features, Zone(), target=["b"])
    assert actual.loc["b", "land_value"] == control.loc["b", "land_value"]
