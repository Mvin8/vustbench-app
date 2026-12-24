"""Локальные поля для карты. Они не входят в оценку сценария."""
from datetime import date
from math import radians, tan

import numpy as np
import objectnat
import pandas as pd
from pyproj import Transformer
import shapely as sh

from .environment import _near, _noise


def _sun(homes, area, xy, params):
    # ObjectNat 3.1.0 группирует отсчёты за день. Для анимации оставляем каждый отдельно.
    from objectnat.methods.insolation._sun import day_samples, solar_position
    from objectnat.methods.insolation.insolation import _day_stats
    from objectnat.methods.utils.scene import grid_north_azimuth, prepare_scene

    scene = prepare_scene(homes, area, None, "height", 2, "height_m", None, params["storey_height_m"], None)
    cx, cy = area.centroid.coords[0]
    lon, lat = Transformer.from_crs(homes.crs, 4326, always_xy=True).transform(cx, cy)
    times = day_samples(date.fromisoformat(params["date"]), lon, params["time_step_min"])
    az, el = solar_position(times, lat, lon)
    up = el > params["min_sun_elevation"]
    angle = np.radians(az[up] - grid_north_azimuth(scene.local_crs, lon, lat))
    rays = np.column_stack([np.sin(angle), np.cos(angle), np.tan(np.radians(el[up]))])
    if not len(rays):
        raise ValueError("Нет положений солнца для выбранной даты.")
    x, y = Transformer.from_crs(homes.crs, scene.local_crs, always_xy=True).transform(*xy.T)
    xyz = np.column_stack([x, y, np.zeros(len(x))])
    counts = _day_stats(scene, xyz, rays, list(range(len(rays) + 1)), max_workers=2)[0]
    return counts.astype(bool), times[up]


def detail(homes, roads, params, center, metric):
    """Сетка с севера на юг и показатели домов в окне 768 м."""
    x, y = center
    area = sh.box(x-384, y-384, x+384, y+384)
    solar = metric == "insolation"
    if solar:
        margin = homes.height_m.max() / tan(radians(params["min_sun_elevation"]))
        step = 2
    else:
        margin = 10 ** ((roads.source_noise_db.max() - params["target_noise_db"]) / 10)
        sources = _near(roads, area, margin)
        reach = 10 ** ((sources.source_noise_db - params["target_noise_db"]) / 10)
        sources = sources.loc[sources.distance(area) <= reach]
        # ObjectNat строит также сетку вокруг удалённых источников.
        step = 8 if len(sources) and np.ptp(sources.total_bounds.reshape(2, 2), axis=0).max() > 3000 else 4
    local = _near(homes, area, margin)
    visible = _near(local, area, 0).copy()
    offsets = np.arange(-384, 384, step)
    xx, yy = np.meshgrid(x + offsets, y + offsets[::-1])
    xy = np.column_stack([xx.ravel(), yy.ravel()])
    times, frames = [], []
    if solar:
        lit, times = _sun(local, area, xy, params)
        frames = np.packbits(lit.T, axis=1)
        values = lit.sum(axis=1) * params["time_step_min"] / 60
        if not visible.empty:
            facades = objectnat.get_facade_insolation(
                buildings=local, area=area, date=params["date"], height_column="height_m",
                storey_height=params["storey_height_m"], time_step_min=params["time_step_min"],
                min_sun_elevation=params["min_sun_elevation"], max_workers=2)
            visible["value"] = facades.groupby("building").sun_hours.mean()
    else:
        # На западе Петербурга ObjectNat строит сетку в соседней зоне UTM.
        receivers = xy.T
        if len(sources):
            crs = (local if len(local) else sources).estimate_utm_crs()
            if crs != homes.crs:
                local, sources = local.to_crs(crs), sources.to_crs(crs)
                grid = Transformer.from_crs(homes.crs, crs, always_xy=True).transform(*xy.T)
                receivers = np.rint(np.array(grid) / step) * step
        energy = _noise(sources, local, pd.MultiIndex.from_arrays(receivers), params, step)
        points = sh.points(xy)
        inside, _ = visible.sindex.query(points, predicate="within")
        outside = np.ones(len(points), dtype=bool)
        outside[inside] = False
        values = 10 * np.log10(energy)
        i, j = visible.sindex.query(points[outside], predicate="dwithin", distance=5)
        means = pd.Series(energy[outside][i], index=visible.index.take(j)).groupby(level=0).mean()
        visible["value"] = 10 * np.log10(means)
        visible.loc[~visible.geometry.within(area.buffer(-5)), "value"] = np.nan
    # Центры крайних ячеек отстоят от края изображения на полшага.
    left, top = xx.min() - step/2, yy.max() + step/2
    corners = [(left, top), (left+768, top), (left+768, top-768), (left, top-768)]
    return visible, corners, values.reshape(xx.shape), times, frames
