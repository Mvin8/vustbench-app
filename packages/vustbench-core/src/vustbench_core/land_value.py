"""Признаки фиксированных кварталов Петербурга для модели Urbanomy без сервисов."""

import geopandas as gpd
import numpy as np
import pandas as pd
from blocksnet.analysis.indicators import calculate_density_indicators
from blocksnet.analysis.morphotypes import get_strelka_morphotypes
from blocksnet.blocks.assignment import assign_land_use
from blocksnet.enums import LandUse
from blocksnet.preprocessing.imputing import impute_buildings
from shapely import union_all

from .scenario import QUANTITIES, block_quantities, membership


METRIC_CRS = 32636
# Pilot cutoff for near-zero slivers left by geometry repair, below one price unit of area.
MIN_SITE_AREA_M2 = 1
RADII = (500, 1000, 2000, 3000)
LAND_USES = [kind.value for kind in LandUse]
CATEGORIES = ("land_use", "morphotype")
BASE_FEATURES = [*LAND_USES, "land_use", "share", "footprint_area", "build_floor_area",
                 "living_area", "non_living_area", "population", "site_area",
                 "fsi", "gsi", "mxi", "l", "morphotype", "area_accessibility"]
MODEL_FEATURES = [
    *BASE_FEATURES,
    *(f"lag{radius}_{name}" for name in BASE_FEATURES if name not in CATEGORIES for radius in RADII),
    *(f"n_neighbors_{radius}" for radius in RADII),
]


def _polygons(blocks):
    metric = blocks[["geometry"]].to_crs(METRIC_CRS)
    for index, collection in metric.geometry[metric.geom_type.eq("GeometryCollection")].items():
        metric.at[index, "geometry"] = union_all(
            [part for part in collection.geoms if part.geom_type in ("Polygon", "MultiPolygon")]
        )
    return metric


def land_influence_ids(blocks, selected_ids) -> pd.Index:
    """Радиус модели считается между центроидами, без повторов при нескольких проектах."""
    metric = _polygons(blocks)
    selected = metric.loc[list(selected_ids)].index
    centers = metric.geometry[metric.area >= MIN_SITE_AREA_M2].centroid
    origins = centers.loc[centers.index.isin(selected)]
    rows = centers.sindex.query(origins, predicate="dwithin", distance=max(RADII))[1]
    return metric.index[metric.index.isin(selected) | metric.index.isin(centers.index.take(rows))]


def _land_use(metric, functional_zones, rules):
    # BlocksNet принимает только одиночные полигоны с целочисленным индексом.
    pieces = metric.explode(index_parts=False)
    zones = functional_zones[["geometry", "functional_zone"]].to_crs(METRIC_CRS).reset_index(drop=True)
    split = assign_land_use(pieces.reset_index(drop=True), zones, {k: LandUse[v] for k, v in rules.items()})
    areas = split[LAND_USES].mul(split.area, axis=0)
    shares = areas.groupby(pieces.index).sum().div(metric.area, axis=0)
    shares["share"] = shares.max(axis=1).replace(0, np.nan)
    shares["land_use"] = shares[LAND_USES].fillna(0).idxmax(axis=1).str.upper().where(shares.share.notna())
    return shares


def _building_inputs(buildings, blocks, project_ids):
    source = buildings.copy()
    if "block_id" not in source:
        source["block_id"] = membership(source, blocks)
    base = ~source.block_id.isin(project_ids)
    for target, original in (("footprint_area", "building_area"), ("number_of_floors", "storeys_count"),
                             ("population", "population_balanced")):
        if original in source:
            source.loc[base, target] = source.loc[base, original]
    for field in [*QUANTITIES, "number_of_floors"]:
        source[field] = pd.to_numeric(source.get(field), errors="coerce")
    source["estimated_floors_count"] = base & source.number_of_floors.isna() & source.build_floor_area.isna()
    source["estimated_living_area_count"] = False
    if base.any():
        source["estimated_living_area_count"] = base & source.is_living.eq(True) & source.living_area.isna()
        subset = source.loc[base, [*QUANTITIES, "geometry", "is_living", "number_of_floors"]]
        estimates = impute_buildings(subset.to_crs(METRIC_CRS).reset_index(drop=True))
        # BlocksNet также заменяет известные нули. Берём только пропуски площадей, население не меняем.
        for field in ("footprint_area", "build_floor_area", "living_area"):
            source.loc[base, field] = source.loc[base, field].fillna(estimates[field].set_axis(subset.index))
    source["non_living_area"] = source.non_living_area.fillna(source.build_floor_area - source.living_area)
    return source


def prepare_land_features(blocks, buildings, functional_zones, land_use_rules, area_accessibility, *,
                          aggregates=None, project_ids=()) -> gpd.GeoDataFrame:
    """Подготовить весь городской контекст. Не восстанавливать отсутствующие проектные данные."""
    metric = _polygons(blocks)
    source = _building_inputs(buildings, blocks, project_ids)
    quantities = block_quantities(source, metric, METRIC_CRS, aggregates,
                                  compare=source.block_id.isin(project_ids).any())
    quantities["non_living_area"] = quantities.non_living_area.fillna(
        quantities.build_floor_area - quantities.living_area
    )
    counts = source.groupby("block_id")[["estimated_floors_count", "estimated_living_area_count"]].sum()
    frame = metric.join(quantities).join(counts.reindex(metric.index, fill_value=0))
    frame["area_accessibility"] = pd.to_numeric(area_accessibility, errors="coerce")
    frame["reason"] = None
    inaccessible = ~np.isfinite(frame.area_accessibility) | (frame.area_accessibility < 0)
    frame.loc[inaccessible, "area_accessibility"] = np.nan
    frame.loc[inaccessible, "reason"] = "Нет интермодальной доступности квартала."
    complete = frame[list(QUANTITIES)].notna().all(axis=1)
    frame.loc[~complete, "reason"] = "Нужны площади застройки и численность населения."
    usable = frame.site_area.ge(MIN_SITE_AREA_M2)
    frame.loc[~usable, "reason"] = f"Площадь квартала меньше {MIN_SITE_AREA_M2} м²."
    if usable.any() and not functional_zones.empty:
        frame = frame.join(_land_use(metric.loc[usable], functional_zones, land_use_rules))
    frame = frame.reindex(columns=frame.columns.union(BASE_FEATURES, sort=False))
    # Urbanomy handles absent categories with its "missing" token. A missing
    # layer is different: there is then no city context to estimate share lags.
    frame["missing_land_use"] = frame.land_use.isna()
    if frame.share.isna().all():
        frame.loc[frame.reason.isna(), "reason"] = "Нет данных о функциональных зонах."
    valid = frame.loc[complete & usable]
    frame["morphotype"] = None
    if not valid.empty:
        density = calculate_density_indicators(valid.reset_index(drop=True))
        for field in ("fsi", "gsi", "mxi", "l"):
            frame.loc[valid.index, field] = density[field].fillna(0).to_numpy()
        built = frame.loc[frame.fsi.gt(0) & complete & usable]
        if not built.empty:
            types = get_strelka_morphotypes(built.reset_index(drop=True))
            frame.loc[built.index, "morphotype"] = types.morphotype.to_numpy()
    return frame


def predict_land_values(features, model) -> gpd.GeoDataFrame:
    """Предсказать полную стоимость земли в рублях и цену м² на исходном наборе ID."""
    if list(model.feature_names_) != MODEL_FEATURES or list(model.get_cat_feature_indices()) != [
        BASE_FEATURES.index(name) for name in CATEGORIES
    ]:
        raise ValueError("Модель CatBoost должна содержать 101 признак Urbanomy без сервисов в заданном порядке.")
    result = features.to_crs(METRIC_CRS)
    result["land_value"] = np.nan
    result["land_value_per_sqm"] = np.nan
    eligible = result.reason.isna()
    if not eligible.any():
        return result

    from urbanomy.methods.land_value_modeling import LandPriceEstimator

    # Keep the same geometry-based weights in both states. Urbanomy fills missing
    # numeric values with city means only in lags; suppress the direct estimates.
    context = result.loc[result.site_area.ge(MIN_SITE_AREA_M2)]
    estimator = LandPriceEstimator(model=model, blocks=context, radius_list=RADII,
                                   orig_features=BASE_FEATURES, categorical_features=CATEGORIES)
    predictions = estimator.predict_prices(predictions_in_log_scale=True, include_unit_price=True)
    for field in ("land_value", "land_value_per_sqm"):
        result.loc[eligible, field] = predictions.loc[result.index[eligible], field]
    failed = eligible & (~np.isfinite(result.land_value) | ~np.isfinite(result.land_value_per_sqm)
                         | (result.land_value < 0))
    result.loc[failed, ["land_value", "land_value_per_sqm"]] = np.nan
    result.loc[failed, "reason"] = "Модель вернула недопустимую стоимость земли."
    return result
