"""City indicators with observed inputs, independent of the demonstration supplement."""

from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from blocksnet.analysis.indicators.density import calculate_density_indicators
from shapely import union_all

from .aggregation import building_blocks
from .building_inputs import ESTIMATE_COUNTS, prepare_buildings
from .datasets import CityDataset
from .scenario_network import _nearest_times


def _block_areas(city: CityDataset) -> tuple[pd.Series, float]:
    area_crs = city.blocks.estimate_utm_crs()
    polygons = city.blocks.to_crs(area_crs).geometry.make_valid()
    area = union_all(polygons.array, grid_size=0.01).area
    if not np.isfinite(area) or area <= 0:
        raise ValueError("Нет положительной площади кварталов.")
    return polygons.area, area


def city_extent(city: CityDataset, artifacts_dir: Path) -> dict[str, float]:
    """Use the same footprint and spatial membership as the block statistics."""
    _, area_m2 = _block_areas(city)
    area = area_m2 / 1e6
    assigned = building_blocks(city, artifacts_dir).notna()
    population = city.buildings.population_balanced[assigned].sum()
    return {"area_km2": float(area), "population_density": float(population / area)}


def _densities(values: pd.DataFrame) -> pd.DataFrame:
    site = values.pop("site_area")
    positive = site.where(site > 0)
    values["area_km2"] = site / 1e6
    values["population_density"] = values.population / (positive / 1e6)
    values["mxi"] = values.living_area / values.floor_area.where(values.floor_area > 0)
    values["building_density"] = values.building_count / (positive / 1e4)

    # BlocksNet requires a complete split of floor area. For incomplete blocks
    # retain each ratio whose own numerator and denominator are observed.
    inputs = pd.DataFrame({
        "site_area": positive, "footprint_area": values.footprint_area,
        "build_floor_area": values.floor_area, "living_area": values.living_area,
        "non_living_area": values.non_living_area,
    })
    complete = inputs.ge(0).all(axis=1) & values.footprint_area.gt(0)
    partial = values.loc[~complete]
    values.loc[~complete, "gsi"] = (partial.footprint_area / positive.loc[~complete]).clip(0, 1)
    values.loc[~complete, "fsi"] = partial.floor_area / positive.loc[~complete]
    values.loc[~complete, "mean_storeys"] = partial.floor_area / partial.footprint_area.where(partial.footprint_area > 0)
    if complete.any():
        ratios = calculate_density_indicators(inputs.loc[complete].reset_index(drop=True))
        values.loc[complete, ["gsi", "fsi", "mean_storeys"]] = ratios[["gsi", "fsi", "l"]].to_numpy()
    return values


def block_statistics(city: CityDataset, artifacts_dir: Path, *, spatial=None) -> tuple[gpd.GeoDataFrame, dict[str, float | None]]:
    """Block totals and ratios. City denominators use the union of blocks."""
    frame = city.blocks[["id", "geometry"]].copy()
    for key, geom in frame.geometry[frame.geom_type.eq("GeometryCollection")].items():
        frame.at[key, "geometry"] = union_all(
            [part for part in geom.geoms if part.geom_type in {"Polygon", "MultiPolygon"}]
        )
    areas, union_area = _block_areas(city)
    membership = building_blocks(city, artifacts_dir)
    buildings = prepare_buildings(city.buildings, city.blocks.estimate_utm_crs())
    measured = buildings[["population", "footprint_area", "build_floor_area", "living_area", "non_living_area"]]
    measured = measured.rename(columns={"build_floor_area": "floor_area"})
    estimates = buildings.groupby(membership)[ESTIMATE_COUNTS].sum().reindex(frame.index, fill_value=0)
    groups = measured.groupby(membership, sort=False)
    counts = groups.size()
    # A missing observation invalidates its sum, while an empty block has zero.
    sums = groups.sum().where(groups.count().eq(counts, axis="index"))
    sums["building_count"] = counts
    sums = sums.reindex(frame.index, fill_value=0)
    sums["site_area"] = areas
    if spatial is not None and spatial[1] is not None:
        parcels = spatial[2].rename(columns={"build_floor_area": "floor_area"})
        for key in parcels:
            sums[key] = parcels[key].reindex(sums.index, fill_value=0)
        union_area = parcels.site_area.sum()
    fields, totals = density_statistics(sums, union_area)
    return frame.join(fields).join(estimates), totals


def density_statistics(sums, union_area):
    """Derive block and territory values using the same denominators in both states."""
    total = sums.sum(skipna=False)
    total["site_area"] = union_area
    combined = _densities(pd.concat([sums, total.to_frame().T], ignore_index=True))
    totals = {k: float(v) if pd.notna(v) else None for k, v in combined.iloc[-1].items()}
    return combined.iloc[:-1].set_axis(sums.index), totals


def walk_accessibility(
    buildings: gpd.GeoDataFrame,
    services: dict[str, gpd.GeoDataFrame],
    thresholds: dict[str, float],
    graph,
    membership: pd.Series | None = None,
) -> dict[str, dict]:
    """Fraction of residents within walking time of any site. Capacity is irrelevant."""
    if graph.type not in (None, "walk") or graph.nodes_gdf.empty or graph.edges_gdf.empty:
        raise ValueError("Нужен непустой пешеходный граф.")
    inhabited = buildings.loc[buildings.population_balanced > 0]
    weights = inhabited.population_balanced.to_numpy()
    if not weights.size:
        raise ValueError("Нет населения для расчёта доступности.")
    destinations = pd.concat(
        [layer[["geometry"]].assign(target_type=name) for name, layer in services.items()],
        ignore_index=True,
    )
    times = _nearest_times(
        {"walk": graph}, "walk", {}, inhabited.geometry, destinations, list(services), [],
    )
    results = {}
    for i, name in enumerate(services):
        limit = float(thresholds[name])
        if not np.isfinite(limit) or limit <= 0:
            raise ValueError(f"Нет положительного норматива доступности {name}.")
        within = float(weights[times[:, i] <= limit].sum())
        results[name] = {
            "value": within / float(weights.sum()),
            "details": {
                "mode": "walk", "threshold_minutes": limit, "population_within": within,
                "population": float(weights.sum()), "reachable_population": float(weights[np.isfinite(times[:, i])].sum()),
            },
        }
        if membership is not None:
            block = membership.reindex(inhabited.index)
            population = inhabited.population_balanced
            reached = population.where(times[:, i] <= limit, 0)
            results[name]["blocks"] = reached.groupby(block).sum() / population.groupby(block).sum()
    return results
