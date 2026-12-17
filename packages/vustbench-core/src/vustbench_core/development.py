"""Пилотная оценка преобразований, календаря и целей внешнего проекта."""

from math import fsum, isclose

import geopandas as gpd
from shapely import union_all

from .risk import _number
from .scenario import geometry, number


def distribution(weights, keys):
    if (not isinstance(weights, dict) or set(weights) != set(keys)
            or any(_number(w) is None or not 0 <= w <= 1 for w in weights.values())
            or not isclose(fsum(weights.values()), 1, abs_tol=1e-9)):
        raise ValueError(f"Веса {', '.join(keys)} должны быть неотрицательными с суммой 1.")


def _polygons(obj, key, crs):
    values = obj.get(key)
    if not isinstance(values, list):
        raise ValueError(f"{key}: ожидается список полигонов.")
    shapes = [geometry(value, key, ("Polygon", "MultiPolygon")) for value in values]
    return union_all(gpd.GeoSeries(shapes, crs=4326).to_crs(crs).array)


def transformations(settings, plan, contour, crs):
    """Доступные территории задаёт заказчик. Пересечения внутри класса считаются один раз."""
    weights = settings.get("area_weights")
    areas = settings.get("areas")
    if areas is None or not weights or not settings.get("source"):
        return dict(value=None, reason="Нет подтверждённых участков, ограничений или весов изменений.")
    distribution(weights, ("free", "built"))
    if not isinstance(areas, dict) or not {"free", "built", "excluded"} <= areas.keys():
        raise ValueError("Нужны свободные, застроенные и исключённые территории.")
    free, built, excluded = (_polygons(areas, k, crs) for k in ("free", "built", "excluded"))
    if (free.intersection(built).area > 1e-5 or
            free.union(built).symmetric_difference(contour).area > max(1e-5, contour.area * 1e-8)):
        raise ValueError("Разбиение на свободную и застроенную части не соответствует контуру.")
    changes = _polygons(plan, "changes", crs) if "changes" in plan and plan.get("source") else None
    if changes is not None and changes.difference(contour.difference(excluded)).area > 1e-5:
        raise ValueError("Преобразование выходит за доступную территорию.")
    parts = []
    for key, base, name in (("free", free, "Свободные участки"), ("built", built, "Застроенные участки")):
        eligible = base.difference(excluded)
        used = eligible.intersection(changes).area if changes is not None else None
        value = used / eligible.area if eligible.area and used is not None else None
        parts.append(dict(id=key, name=name, weight=weights[key], value=value,
                          source=settings["source"], original_m2=base.area, excluded_m2=base.area - eligible.area,
                          available_m2=eligible.area, changed_m2=used,
                          contribution=value * weights[key] if value is not None else (None if weights[key] else 0)))
    missing = any(p["weight"] and p["value"] is None for p in parts)
    return dict(value=None if missing else fsum(p["contribution"] for p in parts if p["weight"]),
                components=parts, source=plan.get("source"),
                reason="Нет контуров преобразований или положительной базы площади." if missing else None)


def calendar(plan, horizon, goals):
    rows = plan.get("periods", [])
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Периоды должны быть списком записей.")
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0 or not plan.get("source"):
        return dict(value=None, reason="Не задан горизонт или источник плана.")
    periods = {}
    for row in rows:
        t = number(row.get("period"), "period", integer=True, positive=True)
        if t in periods or t > horizon or not isinstance(row.get("events"), list) or not all(
                isinstance(s, str) and s.strip() for s in row["events"]):
            raise ValueError("Проверьте уникальность периодов, горизонт и перечень мероприятий.")
        periods[t] = row
    if len(periods) != horizon:
        missing = next(i for i in range(1, len(periods) + 2) if i not in periods)
        return dict(value=None, reason=f"В плане отсутствует период {missing}.")
    effects, details, first = [], [], {}
    for t, row in sorted(periods.items()):
        x = _number(row.get("effect"))
        if x is None or x < 0:
            return dict(value=None, reason=f"Нужен неотрицательный нормированный эффект за период {t}.")
        effects.append(x)
        metrics = row.get("indicators", {})
        objects = row.get("objects", [])
        if not isinstance(objects, list) or not all(isinstance(obj, str) and obj.strip() for obj in objects):
            raise ValueError("Укажите ID объектов мероприятий списком.")
        if not isinstance(metrics, dict) or any(_number(value) is None for value in metrics.values()):
            raise ValueError("Ожидаются значения показателей по периодам.")
        for goal in goals:
            value = _number(metrics.get(goal["indicator"]))
            bound = goal["threshold"]
            if t <= goal.get("horizon", horizon) and value is not None and (value >= bound if goal["direction"] == "min" else
                                      value <= bound if goal["direction"] == "max" else bound[0] <= value <= bound[1]):
                first.setdefault(goal["id"], t)
        details.append(dict(period=t, events=row["events"], objects=objects, indicators=metrics,
                            effect=x, cumulative=x + (details[-1]["cumulative"] if details else 0)))
    total = fsum(effects)
    deadlines = []
    for goal in goals:
        deadline = goal.get("horizon", horizon)
        complete = deadline <= horizon and all(goal["indicator"] in row["indicators"] for row in details[:deadline])
        reached = first.get(goal["id"])
        deadlines.append(dict(id=goal["id"], name=goal.get("name", goal["id"]), deadline=deadline,
                              first_reached=reached, achieved=True if reached else False if complete else None))
    if not total:
        return dict(value=None, periods=details, deadlines=deadlines, reason="Средний эффект равен нулю.")
    # Sorted pair differences compute the double sum in (12) without a quadratic matrix.
    difference = fsum((2 * i + 1 - horizon) * v for i, v in enumerate(sorted(effects)))
    return dict(value=1 - difference / (horizon * total), periods=details, deadlines=deadlines, first_reached=first, source=plan["source"])


def check_objects(expected, buildings, services):
    objects = {"building": {str(item["id"]): item for item in buildings},
               "service": {str(item["id"]): item for item in services}}
    checks = []
    for row in expected:
        if (not isinstance(row, dict) or row.get("type") not in ("building", "service")
                or not row.get("id") or not isinstance(row.get("properties", {}), dict)):
            raise ValueError("Проверьте тип, ID и свойства целевого объекта.")
        found = objects[row["type"]].get(str(row["id"]))
        mismatches = [k for k, v in row.get("properties", {}).items() if found is None or found.get(k) != v]
        checks.append(dict(id=row["id"], type=row["type"], present=found is not None, differences=mismatches))
    return checks
