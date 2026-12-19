"""Подготовка площадей для показателей кварталов и модели земли."""

import geopandas as gpd
import numpy as np
import pandas as pd
from blocksnet.preprocessing.imputing import impute_buildings


BLOCK_STATISTICS_VERSION = "block-statistics-2"
DEFAULT_FLOORS = 1
LIVING_RATIO = 0.9
AREA_ALIASES = {"footprint_area": "building_area", "build_floor_area": "floor_area", "number_of_floors": "storeys_count"}
ESTIMATE_COUNTS = [
    "estimated_footprint_count", "estimated_floors_count", "estimated_floor_area_count",
    "estimated_living_area_count", "estimated_non_living_area_count",
]


def estimated_mask(frame, field):
    area = {"gsi": "footprint", "footprint_area": "footprint", "fsi": "floor_area",
            "mean_storeys": "floor_area"}.get(field, field)
    count = f"estimated_{area}_count"
    result = frame[count].gt(0) if count in frame else False
    if field == "mxi":
        result = frame.estimated_living_area_count.gt(0) | frame.estimated_floor_area_count.gt(0)
    if field == "mean_storeys":
        result |= frame.estimated_footprint_count.gt(0)
    return frame[field].notna() & result


def prepare_buildings(buildings: gpd.GeoDataFrame, metric_crs, project_ids=()) -> gpd.GeoDataFrame:
    """Заполнить пропуски исходных зданий. Проект уже проверен при импорте."""
    source = buildings.copy()
    base = ~source.block_id.isin(project_ids) if "block_id" in source else pd.Series(True, index=source.index)

    def numeric(field, positive=False):
        values = pd.to_numeric(source.get(field, pd.Series(index=source.index, dtype=float)), errors="coerce").astype(float)
        return values.where(np.isfinite(values) & (values.gt(0) if positive else values.ge(0)))

    for field, alias in AREA_ALIASES.items():
        source[field] = numeric(field, True).fillna(numeric(alias, True).where(base))
    source["population"] = numeric("population_balanced").where(base).fillna(numeric("population"))
    source["living_area"] = numeric("living_area")
    source["non_living_area"] = numeric("non_living_area")
    source["non_living_area"] = source.non_living_area.fillna(
        (source.build_floor_area - source.living_area).where(~base)
    )
    for key in ESTIMATE_COUNTS:
        source[key] = ~base & source[key].eq(True) if key in source else False
    if not base.any():
        return source

    cols = ["footprint_area", "build_floor_area", "number_of_floors", "living_area", "non_living_area", "population"]
    raw = source.loc[base, [*cols, "geometry"]].copy()
    usage = source.get("is_living", pd.Series(index=source.index, dtype=object)).loc[base]
    raw["is_living"] = usage.eq(True).fillna(False).astype(bool)
    components = raw.living_area + raw.non_living_area
    raw["build_floor_area"] = raw.build_floor_area.fillna(components.where(components > 0))
    estimates = impute_buildings(raw.to_crs(metric_crs).reset_index(drop=True), DEFAULT_FLOORS, LIVING_RATIO)
    estimates.index = raw.index
    # BlocksNet заменяет и нули. Берём только недостающие площади, население сохраняем.
    footprint = estimates.footprint_area.where(estimates.footprint_area > 0)
    floor = estimates.build_floor_area.where(estimates.build_floor_area > 0)
    living = raw.living_area.fillna((floor - raw.non_living_area).where(raw.non_living_area <= floor))
    living = living.mask(living.isna() & usage.eq(False).fillna(False), 0)
    estimate_living = living.isna() & raw.is_living & floor.notna()
    living = living.mask(estimate_living, estimates.living_area)
    non_living = raw.non_living_area.fillna((floor - living).where(living <= floor))
    footprint_est = raw.footprint_area.isna() & footprint.notna()
    floors_est = raw.number_of_floors.isna() & raw.build_floor_area.isna() & floor.notna()
    area_est = floors_est | (footprint_est & raw.build_floor_area.isna())
    living_est = estimate_living | (area_est & raw.living_area.isna() & raw.non_living_area.notna() & living.notna())
    source.loc[base, "footprint_area"] = footprint
    source.loc[base, "build_floor_area"] = floor
    source.loc[base, "number_of_floors"] = raw.number_of_floors.fillna(floor / footprint)
    source.loc[base, "living_area"] = living
    source.loc[base, "non_living_area"] = non_living
    source.loc[base, "estimated_footprint_count"] = footprint_est
    source.loc[base, "estimated_floors_count"] = floors_est
    source.loc[base, "estimated_floor_area_count"] = area_est
    source.loc[base, "estimated_living_area_count"] = living_est
    source.loc[base, "estimated_non_living_area_count"] = (
        raw.non_living_area.isna() & non_living.notna() & (area_est | living_est)
    )
    return source
