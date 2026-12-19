"""Сопоставимые изменения квартальных показателей для оценки проектов застройки."""

from math import fsum

from .risk import _component, _number


def _weighted(rows):
    """Перенормировать только известные сопоставимые пары внутри направления."""
    total = fsum(row["weight"] for row in rows if row["value"] is not None)
    for row in rows:
        weight = row["weight"] / total if row["value"] is not None and total else None
        row.update(weight=weight, contribution=weight * row["value"] if weight is not None else None)
    return min(1., fsum(row["contribution"] or 0 for row in rows)) if total else None


def _pair(spec, before, after):
    left, right = (side.get(spec["id"], {}) for side in (before, after))
    b, s = (_number(record.get("value")) for record in (left, right))
    reason = left.get("reason") or right.get("reason")
    if None in (b, s):
        reason = reason or "Нет сопоставимых значений до и после проекта."
    elif (left.get("unit") != spec["unit"] or right.get("unit") != spec["unit"]
          or any(left.get(k) != right.get(k) for k in (
              "composition", "threshold", "method", "period", "version", "horizon", "network_version"))):
        reason = "Различаются единицы, состав или метод расчёта."
    elif min(b, s) < 0:
        reason = "Значения не могут быть отрицательными."
    return b, s, reason


def _loss(spec, before, after):
    b, s, reason = _pair(spec, before, after)
    loss = None
    mode = spec["loss"]
    if not reason:
        if mode == "delay":
            loss = (s - b) / s if s > b else 0.
        else:
            scale = 100 if mode == "percent" else 1
            if max(b, s) <= scale:
                loss = max(0., b - s) / scale
            else:
                reason = "Значение вне шкалы доли."
    return _component(spec["id"], spec, b, s, raw=loss, reason=reason,
                      delta=None if reason else s - b, indicator_ids=[spec["id"]])


def social_dimensions(method, support, before, after):
    """Сохранить обязательность всех четырёх осей (46) и отдельных групп."""
    rows = []
    for spec in method:
        parts = [_loss(item, before, after) for item in spec.get("inputs", [])]
        value = support if spec["id"] == "support" else _weighted(parts)
        rows.append(dict(id=spec["id"], name=spec["name"], weight=spec["weight"],
                         value=value, components=parts, unit="б.р.",
                         reason=None if value is not None else "Нет сопоставимых данных."))
    value = _weighted(rows)
    return (value if support is not None else None), rows


def block_social_risk(method, support, left, right):
    """Использовать те же направления по локальным входам. Итог зоны считается независимо."""
    def records(frame):
        return {r["id"]: dict(value=frame.get(r["id"]), unit=r["unit"])
                for dim in method for r in dim.get("inputs", [])}
    return social_dimensions(method, support, records(left), records(right))[0]


def structure_change(settings, baseline, scenario, measures):
    """Суммировать модули сдвигов по фиксированным кварталам, без взаимного зачёта."""
    parts = []
    for spec in settings["inputs"]:
        key = spec["id"]
        b, s, reason = _pair(spec, baseline.indicators, scenario.indicators)
        value = None
        if not reason:
            if measures is not None and all(key in frame for frame in measures):
                left, right = measures
                area = left["indicator:1"].dropna()
                a, z = (frame[key].reindex(area.index) for frame in measures)
                if not area.empty and area.sum() > 0 and a.notna().all() and z.notna().all():
                    change = float(((z - a).abs() * area).sum())
                    base = float(((a + z) * area).sum())
                    value = (change / (100 * area.sum()) if spec["change"] == "percentage_points"
                             else change / base if base else 0.)
                else:
                    reason = "Нет сопоставимых данных по всем кварталам."
            else:
                change = abs(s - b)
                value = (change / 100 if spec["change"] == "percentage_points"
                         else change / (s + b) if s + b else 0.)
        parts.append(_component(key, spec, b, s, raw=value, reason=reason, delta=None if reason else s - b, indicator_ids=[key]))
    value = _weighted(parts)
    return dict(id="structure", name="Структура кварталов", value=value, components=parts,
                applicable=value is not None, unit="б.р.",
                reason=None if value is not None else "Нет сопоставимых квартальных показателей.")
