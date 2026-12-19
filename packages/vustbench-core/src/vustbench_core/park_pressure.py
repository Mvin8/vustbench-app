"""Пилотная оценка нагрузки на парки в пределах одного контура до и после проекта."""

from math import fsum

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely as sh

from .block_indicators import exclusive_areas
from .building_inputs import prepare_buildings
from .city_estimates import pressure
from .footprints import clipped_unions


def _near(frame, region, crs):
    boundary = gpd.GeoSeries([region], crs=crs).to_crs(frame.crs).iloc[0]
    positions = frame.sindex.query(boundary, predicate="intersects", sort=True)
    return frame.iloc[positions].to_crs(crs)


def _loads(buildings, parks, radius):
    """Каждый м² этажа распределяем пропорционально доле парков в буфере здания."""
    if buildings.empty:
        return pd.Series(0., index=parks.index)
    buffers = buildings.geometry.make_valid().buffer(radius)
    i, j = parks.sindex.query(buffers, predicate="intersects")
    areas = sh.area(sh.intersection(buffers.array[i], parks.array[j]))
    weights = areas / buffers.area.to_numpy()[i]
    loads = np.bincount(j, weights=buildings.build_floor_area.to_numpy()[i] * weights, minlength=len(parks))
    return pd.Series(loads, index=parks.index)


def pressure_shares(cells, zones, landfill):
    """Доля по 2.4 относится ко всему кварталу, даже если в буфер попала только часть парка."""
    if (zones is None or zones.empty or "land_use" not in zones or zones.land_use.isna().any()
            or zones.geometry.isna().any() or zones.is_empty.any() or landfill is None or landfill.empty):
        return None
    try:
        zones = zones.to_crs(cells.crs)
        landfill = landfill.to_crs(cells.crs)
        shares = [pressure(cell, zones.iloc[zones.sindex.query(cell)], landfill)["value"] / 100
                  for cell in cells]
    except ValueError:
        return None
    return pd.Series(shares, index=cells.index).clip(0, 1)


def park_pressure(blocks, selected, before, project, parks, crs, method, *, zones=None, landfill=None):
    """Базовая нагрузка учитывает окружающую застройку. Меняются только здания проекта."""
    radius = method["radius_m"]
    area = selected.to_crs(crs).geometry.union_all().buffer(radius)
    local = _near(parks, area, crs)
    if local.empty or not local.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        return None
    local_blocks = _near(blocks, area, crs)
    priority = pd.Series(local_blocks.index.isin(selected.index), index=local_blocks.index)
    cells = exclusive_areas(local_blocks.geometry.make_valid(), priority)
    # Один и тот же участок парка не должен давать вклад дважды.
    green = clipped_unions(cells, local.geometry)[0].intersection(area)
    green = green[green.area > 0]
    if green.empty:
        return None

    existing = prepare_buildings(_near(before, area.buffer(radius), crs), crs)
    proposed = project.to_crs(crs)
    if any(not np.isfinite(frame.build_floor_area).all() for frame in (existing, proposed) if not frame.empty):
        return None
    base = _loads(existing, green, radius)
    removed = existing if existing.empty else existing[existing.block_id.isin(selected.index)]
    previous = _loads(removed, green, radius)
    current = _loads(proposed, green, radius) if not proposed.empty else previous * 0
    shares = pressure_shares(cells.loc[green.index], zones, landfill)
    if shares is not None:
        factor = 1 + shares
        base *= factor
        previous *= factor
        current *= factor
    change = (current - previous).clip(lower=0)
    change[np.isclose(current, previous, rtol=1e-12, atol=1e-9)] = 0
    inside = change.index.isin(selected.index)
    parts = dict(project=fsum(change[inside]), neighbors=fsum(change[~inside]))
    estimate = dict(method, park_area_m2=fsum(green.area), block_ids=green.index.tolist(),
                    pressure_2_4=shares.to_dict() if shares is not None else None)
    estimate["method"] = method["method"].replace("{radius_m}", str(radius))
    if shares is None:
        estimate["method"] += " Данных для показателя 2.4 недостаточно. Поправка на уязвимость не применялась."
    else:
        estimate["method"] += (" В каждом квартале с парком множитель для обеих нагрузок равен"
                               " 1 + доля площади с антропогенной нагрузкой (показатель 2.4).")
        estimate["source"] += ", промышленные зоны и полигоны отходов (2.4)"
    return dict(expected_damage=fsum(parts.values()), reference_damage=fsum(base),
                damage_unit="м²", damage_parts=parts, source=estimate["source"], damage_estimate=estimate), change
