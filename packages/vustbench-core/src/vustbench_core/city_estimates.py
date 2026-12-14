"""Пилотные показатели города. Площадные расчёты принимают единую проекцию в метрах."""

import numpy as np
from shapely import set_precision, union_all


def estimate(value, basis, **details):
    if not np.isfinite(value):
        raise ValueError("Оценка не является конечным числом")
    return {"value": float(value), "details": {"basis": basis, "is_estimated": True, **details}}


def polygons(geometry):
    if geometry.empty or geometry.isna().any() or geometry.is_empty.any():
        raise ValueError("Нет полных границ объектов.")
    if not geometry.geom_type.isin(["Polygon", "MultiPolygon", "GeometryCollection"]).all():
        raise ValueError("Для площади нужны полигоны.")
    result = union_all(set_precision(geometry.make_valid().array, 0.01))
    if result.area <= 0:
        raise ValueError("Нет положительной площади.")
    return result


def footprint(blocks, occupied):
    if not occupied.index.equals(blocks.index) or occupied.isna().any():
        raise ValueError("Неизвестна принадлежность зданий кварталам.")
    # После make_valid отдельные кварталы вырождаются в точки и линии.
    positive = blocks.area.gt(0)
    contour = polygons(blocks.geometry[positive])
    built = union_all(set_precision(blocks.geometry[occupied & positive].make_valid().array, 0.01)).intersection(contour)
    free = contour.difference(built)
    basis = "По наличию зданий в квартале. Весь квартал с постройкой учтён как застроенный."
    return contour, built, free, {
        "1.2": estimate(100 * built.area / contour.area, basis),
        "1.5": estimate(free.area / 1e6, basis),
        "1.6": estimate(built.area / 1e6, basis),
    }


def classify_zones(zones, rules):
    polygons(zones.geometry)
    classes = zones.functional_zone.map(rules)
    if classes.isna().any():
        raise ValueError("Неизвестный код функциональной зоны.")
    return zones.assign(land_use=classes)


def zone_union(zones, classes):
    return union_all(set_precision(zones.loc[zones.land_use.isin(classes)].geometry.make_valid().array, 0.01))


def potential(zones, built, free):
    eligible = zone_union(zones, ["RESIDENTIAL", "BUSINESS"])
    basis = "Потенциал по жилым и деловым зонам. Разрешения и ограничения не проверены."
    return {key: estimate(shape.intersection(eligible).area / 1e6, basis)
            for key, shape in [("1.3", free), ("1.4", built)]}


def parks(contour, layer):
    return estimate(contour.intersection(polygons(layer.geometry)).area / 1e6,
                    "По границам парков. Включено мощение, зелень вне парков не учтена.")


def pressure(contour, zones, landfill):
    sources = zone_union(zones, ["INDUSTRIAL"]).union(polygons(landfill.geometry))
    return estimate(100 * contour.intersection(sources).area / contour.area,
                    "По промзонам и полигонам отходов. Фактическое воздействие не измерено.")


def connectivity(matrix, areas, population, boarding, total_population, *, block_times=None):
    n = len(areas)
    if (matrix.shape != (n, n) or not areas.index.is_unique or not areas.index.equals(population.index)
            or not areas.index.equals(boarding.index) or boarding.isna().any()):
        raise ValueError("Несовместимые оси матрицы времени и кварталов.")
    weights = areas.to_numpy(dtype=float)
    if not (np.isfinite(weights) & (weights > 0)).all() or total_population <= 0:
        raise ValueError("Нет площади или населения.")
    times, shares, people = [], [], []
    for i in np.flatnonzero(boarding.to_numpy() & population.gt(0).to_numpy()):
        row = matrix[i]
        valid = np.isfinite(row)
        valid[i] = False
        if not valid.any():
            continue
        if (row[valid] < 0).any():
            raise ValueError("Отрицательное время маршрута.")
        times.append(np.average(row[valid], weights=weights[valid]))
        if block_times is not None:
            block_times[areas.index[i]] = times[-1]
        shares.append(weights[valid].sum() / (weights.sum() - weights[i]))
        people.append(population.iloc[i])
    if not people:
        raise ValueError("Нет достижимых пар с доступом к посадке.")
    coverage = float(sum(people) / total_population)
    area_share = float(np.average(shares, weights=people))
    return estimate(np.average(times, weights=people),
                    f"Пешком и на общественном транспорте. Охват жителей {coverage:.1%}, площади {area_share:.1%}.",
                    mode="intermodal", population_share=coverage, area_share=area_share)


def housing(frame, threshold=None):
    valid = frame.population.gt(0) & np.isfinite(frame.living_area) & frame.living_area.ge(0)
    people = frame.loc[valid, "population"]
    if people.empty:
        raise ValueError("Нет жителей домов с известной жилой площадью.")
    ratio = (frame.loc[valid, "living_area"] / people).sort_values()
    people = people.reindex(ratio.index)
    if threshold is None:
        threshold = float(ratio.iloc[people.cumsum().searchsorted(people.sum() / 2)])
    excluded = float(frame.population.sum() - people.sum())
    restored = int(frame.loc[valid, "estimated_living_area_count"].sum())
    return estimate(100 * people[ratio >= threshold].sum() / people.sum(),
                    f"По городской медиане {threshold:.2f} м²/чел. Восстановлено площадей {restored}, "
                    f"исключено жителей {excluded:g}. Это сравнение внутри города.",
                    threshold=threshold, excluded_population=excluded, estimated_count=restored)
