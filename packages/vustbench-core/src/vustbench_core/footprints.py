"""Площади застройки в неперекрывающихся частях фиксированных кварталов."""

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely as sh

from .block_indicators import exclusive_areas

VERSION = "building-footprints-2"
BASIS = "По объединению пятен зданий внутри кварталов."
POTENTIAL = "Жилые и деловые зоны за вычетом известных ограничений. Разрешение на строительство не подтверждено."


def clipped_unions(blocks, shapes):
    """Пересечения в проекции кварталов. Пустое пересечение имеет площадь ноль."""
    shapes = shapes.to_crs(blocks.crs).make_valid()
    i, j = blocks.sindex.query(shapes, predicate="intersects")
    clips = sh.intersection(blocks.array[j], shapes.array[i])
    areas = sh.area(clips)
    positive = areas > 0
    i, j = i[positive], j[positive]
    unions = pd.Series(clips[positive]).groupby(j).agg(lambda parts: sh.union_all(parts.array))
    result = gpd.GeoSeries(unions.reindex(range(len(blocks)), fill_value=sh.Polygon()).array,
                           index=blocks.index, crs=blocks.crs)
    return result, i, j, areas[positive] / shapes.area.to_numpy()[i]


def building_areas(blocks, buildings, *, verified=None):
    """Здания на границе делят поэтажные площади пропорционально частям пятна."""
    if blocks.crs is None or not blocks.crs.is_projected:
        raise ValueError("Для расчёта площадей нужна метрическая проекция.")
    cells = exclusive_areas(blocks.make_valid(), pd.Series(False, index=blocks.index))
    frame = pd.DataFrame(dict(site_area=cells.area))
    # При восстановлении невалидного полигона он может выродиться в линию.
    if buildings is not None:
        degenerate = buildings.geom_type.isin(["LineString", "MultiLineString"])
        frame.attrs["excluded_count"] = int(degenerate.sum())
        buildings = buildings.loc[~degenerate]
    known = (buildings is not None and buildings.geometry.notna().all()
             and not buildings.is_empty.any() and buildings.geom_type.isin(
                 ["Polygon", "MultiPolygon", "GeometryCollection"]).all())
    if not known:
        frame["footprint_area"] = np.nan
        if verified is not None:
            area = verified.reindex(cells.index)
            frame["footprint_area"] = area.where(area.between(0, frame.site_area))
        return cells, None, frame
    footprints, i, j, share = clipped_unions(cells, buildings.geometry)
    frame["footprint_area"] = np.minimum(footprints.area, cells.area)
    for field in ("build_floor_area", "living_area", "non_living_area"):
        if field in buildings:
            quantities = pd.Series(buildings[field].to_numpy(dtype=float)[i] * share)
            groups = quantities.groupby(j)
            sums = groups.sum().where(groups.count().eq(groups.size()))
            frame[field] = sums.reindex(range(len(frame)), fill_value=0).to_numpy()
    return cells, footprints, frame


def spatial_indicators(spatial, zones=None, restrictions=()):
    cells, footprints, frame = spatial
    values = pd.DataFrame(index=cells.index)
    values["1.1"] = frame.site_area
    values["1.6"] = frame.footprint_area
    values["1.5"] = frame.site_area - frame.footprint_area
    eligible = None
    if zones is not None and footprints is not None:
        selected = zones.loc[zones.land_use.isin(["RESIDENTIAL", "BUSINESS"])]
        eligible = clipped_unions(cells, selected.geometry)[0]
        if restrictions:
            eligible = eligible.difference(sh.union_all(restrictions))
        values["1.4"] = np.minimum(eligible.intersection(footprints).area, eligible.area)
        values["1.3"] = eligible.area - values["1.4"]
    else:
        values["1.3"] = values["1.4"] = np.nan
    return values / 1e6, eligible
