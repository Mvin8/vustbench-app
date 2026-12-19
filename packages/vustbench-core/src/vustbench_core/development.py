"""Формула (8) в профиле проекта. Обе маски земли определяются до застройки."""

from math import fsum, isclose

import geopandas as gpd
from shapely import union_all

from .risk import _component, _number
from .scenario import geometry, number


NAMES = {
    "changed_share": "Доля изменённой площади", "fsi": "Интенсивность застройки",
    "gsi": "Доля застроенной поверхности", "mxi": "Доля жилья",
    "demolition": "Поэтажная площадь сноса", "construction": "Поэтажная площадь строительства",
}


def _polygons(obj, key, crs):
    values = obj.get(key)
    if not isinstance(values, list):
        raise ValueError(f"{key}: ожидается список полигонов.")
    shapes = [geometry(value, key, ("Polygon", "MultiPolygon")) for value in values]
    return union_all(gpd.GeoSeries(shapes, crs=4326).to_crs(crs).array)


def _stock(buildings, crs):
    if buildings is None or not buildings.index.is_unique:
        return None
    local = buildings.to_crs(crs)
    if not local.geom_type.isin(["Polygon", "MultiPolygon", "GeometryCollection"]).all() or not local.area.gt(0).all():
        return None
    return {str(row.Index): row for row in local.itertuples()}


def _works(plan, old, new):
    """Проверить ведомость в м² по ID объектов B и S до деления по классам."""
    if "works" not in plan:
        return None
    works = plan["works"]
    if not isinstance(works, dict) or set(works) != {"demolition", "construction"} or not plan.get("source"):
        raise ValueError("Для ведомости работ нужны источник, снос и строительство по ID зданий.")
    for key, stock in (("demolition", old), ("construction", new)):
        if not isinstance(works[key], dict) or works[key].keys() - stock.keys():
            raise ValueError(f"{key}: проверьте ID зданий ведомости работ.")
        for bid, value in works[key].items():
            if number(value, f"{key} {bid}") > stock[bid].build_floor_area + 1e-6:
                raise ValueError(f"{key}: объём работ превышает поэтажную площадь здания {bid}.")
    return works


def _retained(old, new, works):
    # Сохраняться могут только этажи одного объекта в пределах общего пятна.
    retained, changed = [], []
    for bid in sorted(old.keys() | new.keys()):
        b, s = old.get(bid), new.get(bid)
        floor_b = b.build_floor_area if b else 0
        floor_s = s.build_floor_area if s else 0
        common = b.geometry.intersection(s.geometry) if b and s else None
        keep = (common.area * min(floor_b / b.geometry.area, floor_s / s.geometry.area)
                if common is not None else 0)
        if works is not None:
            left = floor_b - works["demolition"].get(bid, 0)
            right = floor_s - works["construction"].get(bid, 0)
            if not isclose(left, right, abs_tol=1e-6) or left > keep + 1e-6:
                raise ValueError(f"Здание {bid}: ведомость работ не согласуется с площадями до и после.")
            keep = max(0, left)
        if keep > 0 and common is not None and common.area > 0:
            retained.append((common, keep / common.area))
        if not b or not s:
            changed.append((b or s).geometry)
        elif not keep:
            changed.append(b.geometry.union(s.geometry))
    return retained, union_all(changed)


def _metrics(stock, footprint, mask):
    shares = [(row, row.geometry.intersection(mask).area / row.geometry.area) for row in stock.values()]
    floor = fsum(row.build_floor_area * share for row, share in shares)
    living = [_number(getattr(row, "living_area", None)) for row, share in shares if share > 0]
    housing = fsum(row.living_area * share for row, share in shares if share > 0) if None not in living else None
    return dict(floor=floor, gsi=footprint.intersection(mask).area / mask.area, fsi=floor / mask.area,
                mxi=housing / floor if floor and housing is not None and 0 <= housing <= floor else None)


def _normalize(value, method, area):
    if value is not None:
        if method == "share":
            return min(value, 1.)
        if method == "x/(1+x)":
            return value / (1 + value)
        if method == "x/(area+x)":
            return value / (area + value)
    return None


def _combine(parts, weights):
    """Исключать только явно неприменимые величины. Пропуски не дают новых весов."""
    if not weights:
        return None
    used = [p for p in parts if p["applicable"] and weights[p["id"]] > 0]
    total = fsum(weights[p["id"]] for p in used)
    if not total:
        return None
    for part in used:
        part["weight"] = weight = weights[part["id"]] / total
        part["contribution"] = weight * part["value"] if part["value"] is not None else None
    if all(p["contribution"] is not None for p in used):
        return min(1., fsum(p["contribution"] for p in used))


def _class_change(key, name, mask, old, new, footprints, changed, retained, settings, source):
    part = dict(id=key, name=name, unit="б.р.", source=source, components=[], available_m2=mask.area,
                applicable=True, value=None, reason=None)
    if not mask.area:
        part.update(applicable=settings.get("empty_class") != "exclude", reason="Нет участков этого класса.")
        return part
    b, s = (_metrics(stock, footprint, mask) for stock, footprint in zip((old, new), footprints))
    kept = fsum(shape.intersection(mask).area * density for shape, density in retained)
    part["changed_m2"] = changed.intersection(mask).area
    before = dict(b, changed_share=0., demolition=0., construction=0.)
    after = dict(s, changed_share=part["changed_m2"] / mask.area,
                 demolition=_volume(b["floor"], kept), construction=_volume(s["floor"], kept))
    for k, label in NAMES.items():
        applicable = not (k == "mxi" and not (b["floor"] and s["floor"])
                          and settings.get("mxi_without_buildings") == "exclude")
        delta = abs(after[k] - before[k]) if None not in (before[k], after[k]) else None
        method = settings.get("normalization", {}).get(k)
        part["components"].append(_component(
            k, dict(name=label, unit="м²" if k in ("demolition", "construction") else "б.р."),
            before[k], after[k], raw=_normalize(delta, method, mask.area), source=source,
            applicable=applicable, normalization=dict(type=method, magnitude=delta, area_m2=mask.area),
            reason="Нет суммарной поэтажной площади." if not applicable else "Нет измерения или нормировки.",
        ))
    part["value"] = _combine(part["components"], settings.get("weights"))
    if part["value"] is None:
        part["reason"] = "Отсутствуют входы или веса преобразований."
    return part


def _volume(floor, kept):
    return 0. if isclose(floor, kept, rel_tol=1e-12, abs_tol=1e-6) else max(0., floor - kept)


def project_changes(settings, eligible, baseline, scenario, crs, plan, contour=None):
    """Сравнить одно состояние земли с другим на двух непересекающихся масках."""
    missing = dict(value=None, components=[], measurements={})
    old, new = _stock(baseline, crs), _stock(scenario, crs)
    if old is None or new is None or any(
        _number(getattr(row, "build_floor_area", None)) is None or row.build_floor_area <= 0
        for stock in (old, new) for row in stock.values()
    ):
        return dict(missing, reason="Нужны полные пятна, поэтажные площади и уникальные ID зданий.")
    works = _works(plan, old, new)
    footprints = [union_all([r.geometry for r in state.values()]) for state in (old, new)]
    if works is None and any(
        isinstance(getattr(row, "field_sources", None), dict) and row.field_sources.get("id") == "generated"
        and row.geometry.intersection(footprints[0]).area
        for row in new.values()
    ):
        return dict(missing, reason="Для совпадающих пятен нужны устойчивые ID зданий или ведомость работ.")
    retained, work_sites = _retained(old, new, works)
    source = plan.get("source") or "Сопоставление пятен и поэтажных площадей зданий по ID"
    # В таблицу входят объёмы работ всего контура. В (8) учитываем только доступные участки.
    extent = contour if contour is not None else eligible
    measurements = {}
    if extent is not None and extent.area:
        kept = fsum(shape.intersection(extent).area * density for shape, density in retained)
        for key, stock in (("demolition", old), ("construction", new)):
            floor = fsum(row.build_floor_area * row.geometry.intersection(extent).area / row.geometry.area
                         for row in stock.values())
            measurements[key] = dict(baseline=0., scenario=_volume(floor, kept), source=source,
                                     unit="м²", is_estimated=works is None)
    if eligible is None:
        return dict(missing, measurements=measurements, reason="Нет границ доступной территории.")
    changed = footprints[0].symmetric_difference(footprints[1]).union(work_sites)
    if "changes" in plan:
        if not plan.get("source"):
            return dict(missing, measurements=measurements, reason="Нет источника границ изменений.")
        supplied = _polygons(plan, "changes", crs)
        if contour is not None and supplied.difference(contour).area > 1e-5:
            raise ValueError("Границы изменений выходят за пределы контура оценки.")
        changed = changed.union(supplied)
    free = eligible.difference(footprints[0])
    built = eligible.intersection(footprints[0])
    parts = [_class_change(k, name, mask, old, new, footprints, changed, retained, settings, source)
             for k, name, mask in (("free", "Свободные участки", free), ("built", "Урбанизированные участки", built))]
    result = _combine(parts, settings.get("class_weights"))
    if contour is not None:
        changed = changed.intersection(contour)
    return dict(value=result, components=parts, measurements=measurements, source=source,
                outside_eligible_m2=changed.difference(eligible).area,
                reason=None if result is not None else "Нет применимого класса, обязательного входа или весов.")
