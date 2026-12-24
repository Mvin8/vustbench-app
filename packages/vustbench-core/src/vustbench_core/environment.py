"""Сопоставимые открытые поверхности и загрузка парков в двух состояниях города."""
import hashlib
from math import radians, tan

import numpy as np
import objectnat
import pandas as pd
import shapely as sh

from .block_indicators import exclusive_areas


def obstacles(buildings, crs, params):
    data = buildings.to_crs(crs)[["geometry"]].copy()
    data["height_m"] = buildings.number_of_floors * params["storey_height_m"]
    if not np.isfinite(data.height_m).all() or not data.height_m.gt(0).all():
        raise ValueError("Для инсоляции нужна высота каждого здания.")
    points = data.geom_type.eq("Point")
    if points.any():
        radius = np.sqrt(buildings.loc[points, "footprint_area"] / np.pi)
        data.loc[points, "geometry"] = data.loc[points].geometry.buffer(radius, quad_segs=32)
    return data


def _grid_values(layer, column):
    values = layer[column].to_numpy()
    if not np.isfinite(values).all():
        raise ValueError(f"Ошибка расчёта {column}.")
    index = pd.MultiIndex.from_arrays([layer.geometry.x.round(4), layer.geometry.y.round(4)])
    return pd.Series(values, index=index)


def _near(frame, box, distance):
    ids = frame.sindex.query(box, predicate="dwithin", distance=distance)
    return frame.iloc[ids].sort_index()


def _noise_grid(roads, buildings, params, step, threads):
    floor = params["target_noise_db"]
    grid = objectnat.simulate_noise_grid(
        source_points=roads, obstacles=buildings, grid_step=step, target_noise_db=floor,
        source_spacing=params["source_spacing_m"], reflections=params["reflections"],
        diffraction=params["diffraction"], output="receivers", max_workers=threads)
    return _grid_values(grid, "noise_level")


def _noise(roads, buildings, points, params, step):
    floor = params["target_noise_db"]
    if roads.empty:
        return np.full(len(points), 10 ** (floor / 10))
    levels = _noise_grid(roads, buildings, params, step, 2).reindex(points, fill_value=floor)
    return 10 ** (levels.to_numpy() / 10)


def _signature(layer):
    digest = hashlib.sha256(str(layer.crs).encode())
    digest.update(pd.util.hash_pandas_object(layer).to_numpy().tobytes())
    return digest.hexdigest()


def _field(kind, box, sources, buildings, params, step, cache, threads):
    if cache is not None:
        key = [kind, box.bounds, step, params, _signature(buildings),
               _signature(sources) if kind == "noise" else None]
        record = cache.read(key, ["x", "y", "values", "day"])
        if record is not None:
            index = pd.MultiIndex.from_arrays([record["x"], record["y"]])
            return pd.Series(record["values"], index=index), record["day"].item()
    if kind == "noise":
        values = _noise_grid(sources, buildings, params, step, threads)
        day = 0.
    else:
        grid = objectnat.get_insolation(
            buildings=buildings, date=params["date"], area=box, height_column="height_m", grid_step=step,
            time_step_min=params["time_step_min"], min_sun_elevation=params["min_sun_elevation"], max_workers=threads)
        values, day = _grid_values(grid, "sun_hours"), grid.attrs["day_length_hours"]
        if not day > 0:
            raise ValueError("Не удалось определить световой день.")
    if cache is not None:
        cache.write(key, x=values.index.get_level_values(0), y=values.index.get_level_values(1),
                    values=values.to_numpy(), day=day)
    return values, day


def _tile(areas, scenes, roads, params, step, cache=None, pool=None, threads=2):
    box = sh.box(*areas.total_bounds)
    # Верхняя граница дальности линейного источника без поглощения воздухом.
    reach = 10 ** ((roads.source_noise_db.max() - params["target_noise_db"]) / 10)
    sources = _near(roads, box, reach)
    distances = 10 ** ((sources.source_noise_db - params["target_noise_db"]) / 10)
    sources = sources.loc[sources.distance(box) <= distances]
    height = max(scene.height_m.max() for scene in scenes)
    margin = max(reach, height / tan(radians(params["min_sun_elevation"])))
    local = [_near(scene, box, margin) for scene in scenes]
    same = local[0].equals(local[1])
    def fields(kind):
        return [_field(kind, box, sources, buildings, params, step, cache, threads)
                for buildings in local[:1 if same else 2]]

    job = pool.submit(fields, "noise") if pool and len(sources) else None
    grids = fields("sun")
    day = grids[0][1]
    if grids[-1][1] != day:
        raise ValueError("Не удалось сопоставить световой день.")
    sun = [g[0] for g in grids]
    levels = job.result() if job else None
    points = sun[0].index.intersection(sun[-1].index)
    coords = sh.points(points.get_level_values(0), points.get_level_values(1))
    i, j = areas.sindex.query(coords, predicate="within")
    if not len(i):
        return pd.DataFrame()
    sample = points.take(i)
    floor = params["target_noise_db"]
    if sources.empty:
        noise = [np.full(len(sample), 10 ** (floor / 10))]
    else:
        noise = [10 ** (grid.reindex(sample, fill_value=floor).to_numpy() / 10)
                 for grid, _ in levels or fields("noise")]
    rows = pd.DataFrame(dict(i0=noise[0], i1=noise[-1], h0=sun[0].loc[sample].to_numpy(),
                             h1=sun[-1].loc[sample].to_numpy(), day=day), index=areas.index.take(j))
    return rows.groupby(level=0).mean()


def surfaces(blocks, scenes, roads, params, progress=None, cache=None, pool=None, threads=2):
    if roads.empty or not np.isfinite(roads[["source_noise_db", "geometric_mean_freq_hz"]]).all().all():
        raise ValueError("Нет данных об источниках дорожного шума.")
    shapes = exclusive_areas(blocks.geometry.make_valid(), pd.Series(True, index=blocks.index))
    if len(shapes) != len(blocks):
        raise ValueError("Не удалось выделить площадь квартала.")
    # Каждая точка представляет равную долю общей открытой площади своего квартала.
    footprints = pd.concat([s.geometry for s in scenes]).drop_duplicates()
    index = footprints.sindex
    for key, polygon in shapes.items():
        ids = index.query(polygon, predicate="intersects")
        if len(ids):
            shapes.at[key] = polygon.difference(sh.union_all(footprints.iloc[ids].array))
    if not shapes.area.gt(0).all():
        raise ValueError("Нет общей открытой площади для сравнения.")
    results = []
    step = params["grid_step_m"]
    pending = shapes
    while not pending.empty:
        centers = pending.centroid
        for _, group in pending.groupby([centers.x // 4000, centers.y // 4000]):
            if progress:
                done = len(shapes) - len(pending)
                progress(58 + int(33 * done / len(shapes)), f"Шум и инсоляция · {done} из {len(shapes)} кварталов")
            rows = _tile(group, scenes, roads, params, step, cache, pool, threads)
            if not rows.empty:
                results.append(rows)
                pending = pending.drop(rows.index)
        if step <= 1 and not pending.empty:
            raise ValueError(f"Нет общих точек сетки для кварталов {list(pending.index)}.")
        step /= 2
    return pd.concat(results).assign(area=shapes.area)


def physical_effects(samples):
    means = samples.mul(samples.area, axis=0).sum(skipna=False) / samples.area.sum()
    return {"baseline.environment:noise": 10 * np.log10(means.i0),
            "scenario.environment:noise": 10 * np.log10(means.i1),
            "environment:noise": (means.i0 - means.i1) / (means.i0 + means.i1),
            "baseline.environment:insolation": means.h0, "scenario.environment:insolation": means.h1,
            "environment:insolation": (means.h1 - means.h0) / means.day}


def park_effects(traces, ids):
    sites = set()
    for trace in traces:
        for block in ids:
            sites.update(trace["reachable"].get(block, ()))
    return _park_load(traces, sites)


def _park_load(traces, sites):
    fractions = []
    for trace in traces:
        keys = trace["capacity"].index.intersection(sorted(sites))
        capacity = trace["capacity"].loc[keys].sum(skipna=False)
        used = trace["used"].loc[keys].sum(skipna=False)
        if not 0 <= used <= capacity:
            raise ValueError("Некорректная загрузка парков.")
        fractions.append(used / capacity if capacity else 0.)
    old, new = fractions
    return {"baseline.environment:recreation": 100 * old, "scenario.environment:recreation": 100 * new,
            "environment:recreation": old - new}


def _changed_parks(traces, zone=None):
    """Проверяем все пары до отбора, в том числе при чтении исходных назначений из кеша."""
    states = []
    for trace in traces:
        capacity, used = trace["capacity"], trace["used"]
        if (not capacity.index.is_unique or not capacity.index.equals(used.index)
                or not np.isfinite(capacity).all() or not used.between(0, capacity).all()):
            raise ValueError("Некорректная загрузка парков.")
        states.append(pd.DataFrame({"capacity": capacity, "used": used}))
    old, new = states[0].align(states[1])
    different = (old != new).any(axis=1)
    if zone is not None:
        # Удалённый или добавленный парк может иметь квартал только в одном состоянии.
        inside = [trace["locations"].reindex(old.index).isin(zone) for trace in traces]
        different &= inside[0] | inside[1]
    ids = sorted(old.index[different])
    locations = set()
    values = {}
    for side, state, trace in zip(("baseline", "scenario"), states, traces):
        rows = state.loc[state.index.intersection(ids)].copy()
        rows["block_id"] = trace["locations"].reindex(rows.index)
        locations.update(rows.block_id.dropna())
        values[side] = rows.astype(object).where(rows.notna(), None).to_dict("index")
    return dict(ids=ids, count=len(ids), block_ids=sorted(locations), **values)


def _weighted_surface(subset, kind, selected, weights, item):
    key = "environment:" + kind
    inside = subset.index.isin(selected)
    parts = item["areas"] = {}
    scaled = subset.area.astype(float)
    score = 0.
    for name, mask in (("project", inside), ("neighbors", ~inside)):
        rows = subset.loc[mask]
        weight = weights[name]
        values = physical_effects(rows) if len(rows) else {}
        parts[name] = dict(count=len(rows), weight=weight, value=values.get(key, 0.),
                           baseline=values.get("baseline." + key), scenario=values.get("scenario." + key))
        score += weight * parts[name]["value"]
        if len(rows):
            scaled.loc[mask] *= weight / rows.area.sum()
    # Для колонок «Было» и «Стало» усредняем интенсивности до перехода к дБ.
    values = physical_effects(subset.assign(area=scaled)) if len(subset) else {}
    values[key] = score
    return values


def _affected_totals(samples, traces, selection, tolerance, selected=(), weights=None):
    changes = {"noise": (samples.i0 - samples.i1) / (samples.i0 + samples.i1),
               "insolation": (samples.h1 - samples.h0) / samples.day}
    result = {}
    for kind, delta in changes.items():
        subset = samples.loc[delta.abs() > tolerance]
        selection[kind] = dict(ids=subset.index.tolist(), count=len(subset))
        if weights is not None or not subset.empty:
            values = (_weighted_surface(subset, kind, selected, weights, selection[kind])
                      if weights is not None else physical_effects(subset))
            result.update({k: v for k, v in values.items() if k.endswith(":" + kind)})
    sites = selection["recreation"]["ids"]
    if sites:
        result.update(_park_load(traces, sites))
    for kind in ("noise", "insolation", "recreation"):
        if not selection[kind]["count"]:
            result["environment:" + kind] = 0.
            for side in ("baseline", "scenario"):
                result[side + ".environment:" + kind] = None
    return result


def compare(blocks, selected, zone, scenes, roads, traces, params, progress=None, cache=None, pool=None, threads=2,
            *, selection=None, tolerance=None, changed_buildings=None, area_weights=None, park_scope=None):
    old, new = traces
    sites = old["assignments"].keys() | new["assignments"].keys()
    changed = [key for key in sites if old["assignments"].get(key) != new["assignments"].get(key)]
    ids = set(zone) | set(selected)
    for trace in traces:
        ids.update(trace["locations"].reindex(changed).dropna())
    if selection is not None:
        selection["recreation"] = _changed_parks(traces, zone if park_scope == "capitalization_zone" else None)
        ids.update(selection["recreation"]["block_ids"])
        if changed_buildings is not None and len(changed_buildings):
            # Дальность тени и экранирования определяется изменёнными зданиями обоих состояний.
            reach = 10 ** ((roads.source_noise_db.max() - params["target_noise_db"]) / 10)
            shadow = changed_buildings.height_m.max() / tan(radians(params["min_sun_elevation"]))
            metric = blocks.to_crs(roads.crs)
            _, near = metric.sindex.query(changed_buildings.geometry, predicate="dwithin", distance=max(reach, shadow))
            # За пределами основной зоны отсекаем обрезки геометрии по правилу городской модели.
            from .land_value import MIN_SITE_AREA_M2
            candidates = metric.iloc[np.unique(near)]
            ids.update(candidates.index[candidates.area >= MIN_SITE_AREA_M2])
    area = blocks.loc[sorted(ids)].to_crs(roads.crs)
    samples = surfaces(area, scenes, roads, params, progress, cache, pool, threads)
    if progress:
        progress(91, "Рекреационная нагрузка и сводная оценка")

    def evaluate(keys):
        return {**physical_effects(samples.loc[keys]), **park_effects(traces, keys)}

    rows = {key: evaluate([key]) for key in samples.index}
    rows["project"] = evaluate(list(selected))
    if selection is None:
        rows["assessment"] = evaluate(list(samples.index))
        return pd.DataFrame.from_dict(rows, orient="index")
    rows["assessment"] = _affected_totals(samples, traces, selection, tolerance, selected, area_weights)
    return pd.DataFrame.from_dict(rows, orient="index").join(samples.add_prefix("surface."))
