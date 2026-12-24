"""Пилотная методика сравнения исходного и проектного состояний."""

from dataclasses import dataclass, field
from math import fsum, isclose, isfinite
from numbers import Real

from shapely import union_all

from .territory_effects import territory_effects


SPB_VERSION = "spb-capitalization-2"
SYMMETRIC_LAND_VERSION = "capitalization-effect-4"
SUPPORT_SUMMARY_VERSION = 1
PROJECT_VERSION = "project-2"
PROJECT_CRITERIA = ("land_take", "damage", "social", "changes", "investment")


def spb_profile(profile: dict) -> dict:
    """Профиль Петербурга сохраняет пять групп и меняет только инвестиционную оценку."""
    investment = profile["spb_investment"]
    return {
        **profile, "version": SPB_VERSION, "pilot": True, "source": investment["source"],
        "groups": {**profile["groups"], "investment": investment},
    }


@dataclass
class RiskState:
    indicators: dict = field(default_factory=dict)
    support: dict = field(default_factory=dict)
    buildings: list[dict] | None = None
    local_support: dict = field(default_factory=dict)
    block_metrics: list[dict] = field(default_factory=list)
    environment: dict = field(default_factory=dict)
    finance: dict = field(default_factory=dict)
    missing_building_blocks: set[str] = field(default_factory=set)


def _number(value):
    if not isinstance(value, Real) or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if isfinite(value) else None


def _positive(value):
    value = _number(value)
    return value if value is not None and value > 0 else None


def _share(value):
    value = _number(value)
    return value if value is not None and 0 <= value <= 1 else None


def _delta(before, after):
    before, after = _number(before), _number(after)
    return _number(after - before) if before is not None and after is not None else None


def _clip(value):
    return None if value is None else min(1.0, max(0.0, value))


def _validate_weights(weights, label):
    values = [_number(weight) for weight in weights]
    if not values or any(value is None or value < 0 for value in values) or not 0 < sum(values) < float("inf"):
        raise ValueError(f"{label}: веса должны быть неотрицательными, с положительной конечной суммой.")


def _input_definitions(profile, passport, group):
    overrides = passport.get("weights", {}).get(group, {})
    return {identifier: {**definition, "weight": overrides.get(identifier, definition.get("weight"))}
            for identifier, definition in profile["groups"][group]["inputs"].items()}


def validate_building_profile(settings):
    if settings.get("version") == "project-3":
        from .block_risk import validate_modules
        return validate_modules(settings)
    risks = _entries(settings, "risks")
    if (settings.get("version") != PROJECT_VERSION
            or not isinstance(settings.get("calibrated"), bool)
            or tuple(r["id"] for r in risks) != PROJECT_CRITERIA
            or not all(r.get("name") and r.get("formula") for r in risks)
            or settings.get("modes") != ["walk", "car"]
            or not all(isinstance(settings.get(k), str) and settings[k].strip()
                       for k in ("name", "source", "walk_source", "park_source"))):
        raise ValueError("Проверьте версию, состав критериев, режимы и источники методики застройки.")
    weights = [row.get("weight") for row in risks]
    # Неустановленные веса оставляют частные измерения доступными.
    if (any(w is not None and (_positive(w) is None or w > 1) for w in weights)
            or (None not in weights and abs(fsum(weights) - 1) > 1e-9)):
        raise ValueError("Нужны положительные веса критериев с суммой 1.")
    park = settings.get("park_pressure")
    if park is not None and (not isinstance(park, dict) or park.get("version") != "park-pressure-2"
                             or _positive(park.get("radius_m")) is None
                             or not all(park.get(k) for k in ("method", "source", "radius_source"))):
        raise ValueError("Для пилотной оценки нагрузки нужны версия, радиус и источник.")
    limits = settings.get("limits", {})
    if (not isinstance(limits, dict) or set(limits) - {"damage", "support"}
            or (limits.get("damage") is not None and
                (_number(limits["damage"]) is None or limits["damage"] < 0))
            or (limits.get("support") is not None and _share(limits["support"]) is None)):
        raise ValueError("Проверьте пороги ущерба и социальной поддержки.")
    changes = settings.get("changes", {})
    if not isinstance(changes, dict) or not isinstance(changes.get("normalization", {}), dict):
        raise ValueError("Проверьте параметры масштаба преобразований.")
    dimensions = _entries(settings, "social_dimensions")
    if {r["id"] for r in dimensions} != {"support", "services", "housing", "mobility"}:
        raise ValueError("Проверьте направления социальной оценки.")
    structure = changes.get("structure")
    if not isinstance(structure, dict) or _positive(structure.get("weight")) is None:
        raise ValueError("Проверьте вес структуры кварталов.")
    for group in [*dimensions, structure]:
        if _positive(group.get("weight")) is None:
            raise ValueError("Для направлений нужны положительные веса.")
        if group.get("id") == "support":
            continue
        if not group.get("inputs"):
            raise ValueError("Нужны входные показатели направления.")
        for row in _entries(group, "inputs"):
            mode = (row.get("change") in ("relative", "percentage_points") if group is structure
                    else row.get("loss") in ("share", "percent", "delay"))
            if not mode or _positive(row.get("weight")) is None or not row.get("unit") or not row.get("name"):
                raise ValueError("Проверьте веса, единицы и нормировки квартальных показателей.")
    for key, names in (("class_weights", {"free", "built"}),
                       ("weights", {"changed_share", "fsi", "gsi", "mxi", "demolition", "construction"})):
        if key in changes:
            weights = changes[key]
            if not isinstance(weights, dict) or set(weights) != names:
                raise ValueError("Проверьте состав весов преобразований.")
            _validate_weights(weights.values(), "Масштаб преобразований")
            if key == "class_weights" and abs(fsum(weights.values()) - 1) > 1e-9:
                raise ValueError("Веса двух классов должны иметь сумму 1.")


def validate_profile(profile: dict) -> None:
    expected = {
        "goals": ("weighted_mean", {"goal"}),
        "social": ("max", {"support"}),
        "environment": ("weighted_mean", {"land_take", "damage"}),
        "transport": ("weighted_mean", {"reachable", "within", "time"}),
        "legal": ("mandatory_violation", {"rule"}),
        "investment": ("weighted_mean", {"cost", "npv"}),
    }
    if profile.get("building"):
        validate_building_profile(profile["building"])
    if profile.get("version") == SPB_VERSION or profile.get("building"):
        expected["investment"] = ("capitalization_loss", {"total", "project", "neighbors"})
    groups = profile.get("groups", {})
    if (not profile.get("version") or profile.get("scale") != [0, 1] or set(groups) != set(expected)
            or profile.get("direction") != "higher_is_worse" or profile.get("missing_policy") != "require_mandatory_inputs"):
        raise ValueError("Неполный или некорректный профиль рисков.")
    for identifier, (aggregation, names) in expected.items():
        group = groups[identifier]
        if set(group["inputs"]) != names or group.get("aggregation") != aggregation:
            raise ValueError(f"Некорректный состав входов или метод агрегации группы «{group['name']}».")
        if aggregation == "weighted_mean" and identifier not in profile.get("disabled", []):
            _validate_weights((item.get("weight") for item in group["inputs"].values()), group["name"])
    _validate_weights((mode.get("weight") for mode in groups["transport"]["modes"].values()), "Режимы транспорта")


def _entries(passport, key):
    rows = passport.get(key, [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError(f"{key}: ожидается список записей.")
    ids = [row.get("id") for row in rows]
    if any(not isinstance(identifier, str) or not identifier.strip() for identifier in ids) or len(set(ids)) != len(ids):
        raise ValueError(f"{key}: записи должны иметь разные непустые ID.")
    return rows


def validate_passport(profile: dict, passport: dict) -> None:
    """Проверить заданные правила и шкалы до расчёта объектов."""
    validate_profile(profile)
    weights = passport.get("weights", {})
    if not isinstance(weights, dict) or set(weights) - {"environment", "transport", "investment"}:
        raise ValueError("Веса паспорта должны относиться к экологическим, транспортным или инвестиционным входам.")
    for group, overrides in weights.items():
        if group == "investment" and (profile["version"] == SPB_VERSION or profile.get("building")):
            raise ValueError("Для риска снижения капитализации веса не применяются.")
        if not isinstance(overrides, dict) or set(overrides) - profile["groups"][group]["inputs"].keys():
            raise ValueError(f"Неизвестный вход во взвешивании критерия «{group}».")
        _validate_weights((item["weight"] for item in _input_definitions(profile, passport, group).values()), group)
    goals = [] if "goals" in profile.get("disabled", []) else _entries(passport, "goals")
    if goals:
        default = profile["groups"]["goals"]["inputs"]["goal"]["weight"]
        _validate_weights((goal.get("weight", default) for goal in goals), "Цели")
    for goal in goals:
        direction = goal.get("direction")
        threshold = goal.get("threshold")
        if direction == "range":
            valid = (isinstance(threshold, (list, tuple)) and len(threshold) == 2
                     and all(_number(bound) is not None for bound in threshold) and threshold[0] <= threshold[1])
        else:
            valid = direction in ("min", "max") and _number(threshold) is not None
        if not (valid and _positive(goal.get("scale")) and isinstance(goal.get("indicator"), str)
                and goal["indicator"] and isinstance(goal.get("unit"), str) and goal["unit"] and goal.get("source")):
            raise ValueError(f"Некорректная цель «{goal['id']}»: проверьте порог, шкалу, единицу и источник.")
    groups = passport.get("social_groups", [])
    if (not isinstance(groups, list) or any(not isinstance(group, str) or not group for group in groups)
            or len(set(groups)) != len(groups)):
        raise ValueError("Социальные группы должны иметь разные непустые ID.")
    for rule in _entries(passport, "rules"):
        operation, limit = rule.get("operator"), rule.get("limit")
        blocks = rule.get("block_ids")
        if operation == "in":
            valid = isinstance(limit, list) and bool(limit) and all(isinstance(item, (str, bool, int)) for item in limit)
        else:
            valid = operation in ("min", "max") and _number(limit) is not None
        if blocks is not None and (not isinstance(blocks, list) or not blocks
                                   or any(not isinstance(item, (str, int)) or isinstance(item, bool) for item in blocks)
                                   or len(set(map(str, blocks))) != len(blocks)):
            raise ValueError(f"Некорректные границы правила «{rule['id']}».")
        if not (valid and isinstance(rule.get("field"), str) and rule["field"]
                and all(rule.get(key) for key in ("unit", "version", "source"))
                and isinstance(rule.get("mandatory", True), bool)):
            raise ValueError(f"Некорректное правило «{rule['id']}»: проверьте предел, единицу, редакцию и источник.")
    modes = passport.get("transport", {})
    mode_definitions = profile["groups"]["transport"]["modes"]
    if not isinstance(modes, dict) or any(mode not in mode_definitions or not isinstance(settings, dict)
                                         for mode, settings in modes.items()):
        raise ValueError("Некорректный список режимов транспорта.")
    if modes:
        _validate_weights((settings.get("weight", mode_definitions[mode]["weight"])
                           for mode, settings in modes.items()), "Режимы транспорта")
    if profile["version"] == SPB_VERSION or profile.get("building"):
        return
    finance = passport.get("finance", {})
    if not isinstance(finance, dict):
        raise ValueError("Финансовый паспорт должен быть объектом.")
    for key in ("budget", "npv_scale"):
        if key in finance and _positive(finance[key]) is None:
            raise ValueError(f"Финансовый паспорт: {key} должен быть положительным числом.")
    if "npv_target" in finance and _number(finance["npv_target"]) is None:
        raise ValueError("Финансовый паспорт: целевой доход должен быть конечным числом.")
    if "rate" in finance and (_number(finance["rate"]) is None or finance["rate"] <= -1):
        raise ValueError("Финансовый паспорт: ставка за период должна быть больше −1.")
    if "periods" in finance and (type(finance["periods"]) is not int or finance["periods"] < 0):
        raise ValueError("Финансовый паспорт: число периодов должно быть целым неотрицательным числом.")


def _component(identifier, definition, before=None, after=None, *, raw=None, original_raw=None, reason=None, **details):
    raw, original_raw = _number(raw), _number(original_raw)
    row = {
        **definition, "id": identifier, "baseline": before, "scenario": after, "delta": _delta(before, after),
        "value": _clip(raw), "baseline_value": _clip(original_raw), "raw_value": raw,
        "baseline_raw_value": original_raw, "status": "ready" if raw is not None else "missing",
        "reason": (reason or "Не удалось получить конечное значение входа.") if raw is None else None, **details,
    }
    return row


def _mean(rows, field):
    if not rows or any(row["required"] and row[field] is None for row in rows):
        return None
    available = [row for row in rows if row[field] is not None and row["weight"] > 0]
    return (sum(row[field] * row["weight"] for row in available) / sum(row["weight"] for row in available)
            if available else None)


def _summary(rows, empty_reason):
    return _mean(rows, "value"), _mean(rows, "baseline_value"), _missing_reason(rows, empty_reason)


def _missing_reason(rows, empty_reason):
    if not rows:
        return empty_reason
    missing = [row["name"] for row in rows if row.get("required", True) and row["value"] is None]
    return "Нет обязательных входов: " + ", ".join(missing) + "." if missing else None


def _goals(definition, passport, baseline, scenario):
    rows = []
    for goal in passport.get("goals", []):
        horizon = goal.get("horizon", passport.get("horizon"))
        threshold, scale, direction = goal["threshold"], goal["scale"], goal["direction"]
        metrics = [state.indicators.get(goal["indicator"], {}) for state in (baseline, scenario)]
        before, after = [
            _number(metric.get("value"))
            if horizon is not None and horizon == passport.get("horizon")
            and metric.get("horizon", horizon) == horizon and metric.get("unit") == goal["unit"] else None
            for metric in metrics
        ]

        def deviation(value):
            if value is None:
                return None
            if direction == "min":
                return (threshold - value) / scale
            if direction == "max":
                return (value - threshold) / scale
            return max(threshold[0] - value, value - threshold[1], 0) / scale

        spec = {**definition, "name": goal.get("name", metrics[1].get("name", goal["indicator"])),
                "unit": goal["unit"], "weight": goal.get("weight", definition["weight"]), "direction": direction}
        rows.append(_component(
            goal["id"], spec, before, after, raw=deviation(after), original_raw=deviation(before),
            reason="Нет сопоставимого значения показателя на горизонте задания.",
            normalization={"type": direction, "threshold": threshold, "scale": scale, "horizon": horizon},
            indicator=goal["indicator"], source=goal["source"], achieved=deviation(after) <= 0 if after is not None else None,
            input_sources={key: metric.get("source") for key, metric in zip(("baseline", "scenario"), metrics)},
            is_synthetic=goal.get("is_synthetic", False) or any(metric.get("is_synthetic", False) for metric in metrics),
        ))
    return _summary(rows, "В паспорте отсутствуют измеримые цели."), rows, {}


def _profile_components(before, after):
    old = {row["id"]: row for row in before}
    new = {row["id"]: row for row in after}
    results = []
    for identifier in dict.fromkeys((*old, *new)):
        left, right = old.get(identifier, {}), new.get(identifier, {})
        reference = right or left
        baseline, scenario = _share(left.get("value")), _share(right.get("value"))
        results.append({
            **reference, "is_estimated": bool(left.get("is_estimated") or right.get("is_estimated")),
            "baseline": baseline, "scenario": scenario, "delta": _delta(baseline, scenario),
            "value": scenario, "status": "ready" if scenario is not None else "missing",
            "reason": (reference.get("reason") or "Проектное значение отсутствует.") if scenario is None else None,
            "components": _profile_components(left.get("components", []), right.get("components", [])),
        })
    return results


def support_loss(old, new):
    before, after = _share(old.get("value")), _share(new.get("value"))
    if before is None or after is None or old.get("composition") is None or old["composition"] != new.get("composition"):
        return None
    return before - after


def support_risk(old, new):
    loss = support_loss(old, new)
    if loss is None:
        return None
    return max(0, loss)


def _support_summary(rows, loss):
    def matching(values, target):
        return [key for key, value in values.items() if isclose(value, target, rel_tol=0, abs_tol=1e-14)]

    def snapshot(side):
        values = {row["id"]: v for row in rows if (v := _share(row[side])) is not None}
        count = len(values)
        low, high = min(values.values(), default=None), max(values.values(), default=None)
        return dict(count=count, mean=fsum(values.values()) / count if count else None,
                    gap=high - low if count >= 2 else None,
                    min_groups=matching(values, low), max_groups=matching(values, high),
                    reason=None if count >= 2 else ("Для разрыва нужны две группы." if count
                                                    else "Нет полных профилей."))

    before, after = snapshot("baseline"), snapshot("scenario")
    comparable = all(row["value"] is not None for row in rows
                     if row["baseline"] is not None or row["scenario"] is not None)
    losses = {row["id"]: row["value"] for row in rows if row["value"]}
    return dict(version=SUPPORT_SUMMARY_VERSION, baseline=before, scenario=after,
                selected_count=len(rows), loss=loss,
                loss_groups=matching(losses, loss) if loss else [],
                mean_delta=_delta(before["mean"], after["mean"]) if comparable else None,
                gap_delta=_delta(before["gap"], after["gap"]) if comparable else None,
                reason=None if loss is not None else (
                    "Не выбраны группы." if not rows else
                    "Различаются группы или состав входов." if not comparable else
                    "Нет полных профилей всех выбранных групп."))


def _social(definition, passport, baseline, scenario):
    rows = []
    for identifier in passport.get("social_groups", []):
        old, new = baseline.support.get(identifier, {}), scenario.support.get(identifier, {})
        before, after = _share(old.get("value")), _share(new.get("value"))
        composition = old.get("composition")
        loss = support_loss(old, new)
        details = [state.get("details", []) for state in (old, new)]
        rows.append(_component(
            identifier, {**definition, "name": new.get("name", old.get("name", identifier))}, before, after,
            raw=loss,
            original_raw=0 if before is not None else None,
            loss=max(0, loss) if loss is not None else None,
            delta=_delta(before, after) if loss is not None else None,
            is_estimated=bool(old.get("is_estimated") or new.get("is_estimated")),
            reason=("Нужны все четыре компонента поддержки в обоих состояниях." if before is None or after is None
                    else "Состав входов поддержки двух состояний различается или неизвестен."),
            normalization={"type": "baseline_minus_scenario"}, is_synthetic=any(
                state.get("is_synthetic", False) for state in (old, new)),
            operation="k_sd", source=new.get("source", old.get("source", definition["source"])),
            coverage={"baseline": old.get("coverage"), "scenario": new.get("coverage")},
            composition={"baseline": composition, "scenario": new.get("composition")},
            deficit={"baseline": 1 - before if before is not None else None,
                     "scenario": 1 - after if after is not None else None},
            settlement={"baseline": old.get("settlement"), "scenario": new.get("settlement")},
            components=_profile_components(*details),
        ))
    before = (max(row["baseline_value"] for row in rows)
              if rows and all(row["baseline_value"] is not None for row in rows) else None)
    value = max(row["value"] for row in rows) if rows and all(row["value"] is not None for row in rows) else None
    winners = [row["id"] for row in rows if value is not None and row["value"] == value]
    extra = {"max_groups": winners, "support_summary": _support_summary(rows, value)}
    if baseline.local_support:
        extra["areas"] = {}
        for area, old in baseline.local_support.items():
            current = scenario.local_support[area]
            groups = [{"id": key, "name": item["name"], "baseline": item["value"],
                       "scenario": current[key]["value"], "delta": _delta(item["value"], current[key]["value"])
                       if support_loss(item, current[key]) is not None else None,
                       "value": support_risk(item, current[key])}
                      for key, item in old.items()]
            scores = [item["value"] for item in groups]
            area_loss = max(scores) if scores and None not in scores else None
            extra["areas"][area] = {"groups": groups, "value": area_loss,
                                    "support_summary": _support_summary(groups, area_loss)}
    return (value, before, _missing_reason(rows, "В задании не выбраны социальные группы.")), rows, extra


def _environment(inputs, baseline, scenario, contour, pilot=False):
    old, new = baseline.environment, scenario.environment
    area = float(contour.area) if contour is not None else None
    polygons_supplied = "natural_areas" in old and "natural_areas" in new and area is not None
    impact = new.get("occupation") if pilot else None
    if impact:
        take, area, take_source = (impact.get(k) for k in ("new_m2", "project_area_m2", "source"))
    elif polygons_supplied:
        existing, preserved = (union_all(state["natural_areas"]).intersection(contour) for state in (old, new))
        take = float(existing.difference(preserved).area)
        take_source = {"baseline": old.get("source"), "scenario": new.get("source"), "method": "разность природных территорий"}
    else:
        take = _number(new.get("land_take_m2")) if new.get("source") else None
        if take is not None and take < 0:
            take = None
        take_source = new.get("source")
    damage_unit = new.get("damage_unit")
    units_match = damage_unit and damage_unit == new.get("reference_damage_unit", damage_unit)
    same_period = new.get("period") == new.get("reference_period", new.get("period"))
    damage = _number(new.get("expected_damage")) if new.get("source") and damage_unit else None
    if damage is not None and damage < 0:
        damage = None
    reference = _number(new.get("reference_damage"))
    ratios = territory_effects(take, area, damage if units_match and same_period else None, reference)
    is_synthetic = new.get("is_synthetic", False)
    rows = [
        _component(
            "land_take", inputs["land_take"], 0 if ratios["ktw"] is not None else None, ratios["ktw"],
            raw=ratios["ktw"], original_raw=0 if ratios["ktw"] is not None else None,
            reason="Нужны площадь новой утраты с источником и положительная площадь контура.",
            normalization={"numerator": take, "denominator": area, "unit": "м²"}, source=take_source,
            is_synthetic=is_synthetic or (polygons_supplied and old.get("is_synthetic", False)),
        ),
        _component(
            "damage", inputs["damage"], 0 if ratios["ked"] is not None else None, ratios["ked"],
            raw=ratios["ked"], original_raw=0 if ratios["ked"] is not None else None,
            reason=("Нет положительной исходной нагрузки на парки." if new.get("damage_estimate")
                    else "Нужны дополнительный ущерб, источник и положительная база в сопоставимых единицах."),
            damage_estimate=new.get("damage_estimate"),
            normalization={"numerator": damage, "denominator": reference, "unit": damage_unit,
                           "reference_unit": new.get("reference_damage_unit", damage_unit)},
            source=new.get("source"), damage_parts=new.get("damage_parts"), is_synthetic=is_synthetic,
        ),
    ]
    if pilot:
        def pair(b, s):
            return dict(baseline=b, scenario=s, source=take_source, is_estimated=bool(impact and impact.get("is_estimated")))
        extra = {"occupation": impact, "measurements": {}}
        if impact:
            extra["measurements"] = {
                "nature:area": pair(impact["natural_m2"], impact["natural_m2"]),
                "nature:occupied": pair(impact["baseline_m2"], impact["project_m2"]),
                "nature:lost": dict(pair(0, take), layer_id="land_take"),
                "nature:released": pair(0, impact["released_m2"]),
                "nature:share": pair(0 if impact["natural_m2"] else None, impact["nature_share"])}
        elif take is not None:
            extra["measurements"]["nature:lost"] = pair(0, take)
        # В профиле проекта (4) и (5) входят в итог независимо.
        return (None, None, None), rows, extra
    return _summary(rows, "Отсутствуют экологические входы."), rows, {}


def _building_transport(definition, inputs, passport, transport, method):
    rows, measurements = [], {}
    for mode in method["modes"]:
        cfg = passport.get("transport", {}).get(mode, {})
        pair = transport.get(mode, {})
        b, s = (pair.get(k, {}) for k in ("baseline", "scenario"))
        pb, ps = (pair.get("population_" + k, {}) for k in ("baseline", "scenario"))
        a, z = _share(pb.get("within_share")), _share(ps.get("within_share"))
        change = _delta(b.get("minutes"), s.get("minutes"))
        scale = _positive(cfg.get("delay_scale_minutes"))
        source = cfg.get("source")
        delay = _clip(change / scale) if change is not None and scale and source else None
        isolated = (b.get("reachable_share") == 1 and s.get("reachable_share") == 0
                    and a is not None and z is not None and source)
        reason = pair.get("reason") or pb.get("reason") or ps.get("reason")
        if not cfg:
            reason = "В задании нет параметров режима."
        elif not source or not scale:
            reason = reason or "Нужны положительная шкала задержки и источник параметров."
        components = []
        for key, left, right, score in (
            ("reachable", pb.get("reachable_share"), ps.get("reachable_share"), None),
            ("within", a, z, 1-z if z is not None else None),
            ("time", b.get("minutes"), s.get("minutes"), delay),
        ):
            spec = {**inputs[key], "weight": None, "required": key != "reachable"}
            if key == "reachable":
                score = 1-right if right is not None else None
            if key == "within":
                spec["name"] = "Доступность жителям за заданное время"
            components.append(_component(key, spec, left, right, raw=score, reason=reason,
                                         normalization={"threshold_minutes": pair.get("threshold_minutes"),
                                                        "scale": scale if key == "time" else None}))
            measurements[f"{mode}:{key}"] = dict(baseline=left, scenario=right, reason=reason, source=source,
                                                 is_estimated=bool(cfg.get("delay_source")))
        loss = max(0., a-z) if a is not None and z is not None else None
        value = (1. if isolated else (1-z + loss + delay)/3
                 if loss is not None and delay is not None else None)
        rows.append(_component(mode, {**definition["modes"][mode], "unit": "б.р.", "required": True,
                                     "weight": 1 / len(method["modes"])},
                               (1-a)/3 if a is not None else None, value, raw=value,
                               original_raw=(1-a)/3 if a is not None else None, loss=loss, delay=delay,
                               reason=reason or "Нет сопоставимых маршрутов или жителей.",
                               components=components, comparison=pair, source=source, is_estimated=bool(cfg.get("delay_source"))))
    value, before, _ = _summary(rows, "Нет режимов транспорта.")
    missing = [f"{row['name']}: {row['reason']}" for row in rows if row["value"] is None]
    return (value, before, " ".join(missing) or None), rows, {"measurements": measurements}


def _transport(definition, inputs, passport, transport):
    rows = []
    for mode, settings in passport.get("transport", {}).items():
        comparison = transport.get(mode, {})
        left, right = (comparison.get(state, {}) for state in ("baseline", "scenario"))
        components = []
        reason = comparison.get("reason")
        for key, metric, read, sign in (
            ("reachable", "reachable_share", _share, -1), ("within", "within_share", _share, -1),
            ("time", "minutes", _number, 1),
        ):
            before, after = read(left.get(metric)), read(right.get(metric))
            change = _delta(before, after)
            scale = _positive(comparison.get("delay_scale_minutes", settings.get("delay_scale_minutes"))) if key == "time" else 1
            raw = sign * change / scale if change is not None and scale is not None else None
            components.append(_component(
                key, inputs[key], before, after, raw=raw, original_raw=0 if before is not None else None,
                reason=reason or ("Нет пар, достижимых в обоих состояниях, или шкалы задержки."
                                  if key == "time" else "Нет сопоставимых маршрутов режима."),
                normalization={"type": "signed_difference", "sign": sign, "scale": scale,
                               "threshold_minutes": comparison.get("threshold_minutes")},
                is_synthetic=comparison.get("is_synthetic", False),
            ))
        full_loss = components[0]["baseline"] == 1 and components[0]["scenario"] == 0
        value = 1 if full_loss else _mean(components, "value")
        defaults = definition["modes"][mode]
        rows.append(_component(
            mode, {**defaults, "unit": "б.р.", "required": True, "weight": settings.get("weight", defaults["weight"])},
            0 if full_loss else _mean(components, "baseline_value"), value,
            raw=value, original_raw=0 if full_loss else _mean(components, "baseline_value"),
            reason=reason or _missing_reason(components, "Нет данных режима."), components=components,
            normalization={"type": "full_loss" if full_loss else "weighted_mean"},
            source=settings.get("source") or "Графы и контрольные пары задания",
            is_synthetic=comparison.get("is_synthetic", False) or settings.get("is_synthetic", False),
            comparison=comparison,
        ))
    return _summary(rows, "В задании не определены режимы и параметры сравнения маршрутов."), rows, {}


def _rule_status(rule, obj, block, unknown):
    scope = rule.get("block_ids")
    if scope and (obj is not None or unknown):
        if block is None:
            return "unknown", None
        if str(block) not in scope:
            return "not_applicable", None
    if unknown:
        return "unknown", None
    if obj is None:
        return "not_applicable", None
    value = obj.get(rule["field"])
    if rule["operator"] == "in":
        if not isinstance(value, (str, bool, int)):
            return "unknown", None
        matches = any(type(value) is type(candidate) and value == candidate for candidate in rule["limit"])
    else:
        value = _number(value)
        if value is None:
            return "unknown", None
        matches = value <= rule["limit"] if rule["operator"] == "max" else value >= rule["limit"]
    return ("compliant" if matches else "violated"), value


def _rule_summary(statuses, available):
    verified = statuses.count("compliant") + statuses.count("violated")
    violations = statuses.count("violated")
    unknown = statuses.count("unknown")
    value = 1 if violations else (0 if available and not unknown else None)
    return value, {"violated": violations, "unknown": unknown, "checked": verified,
                   "applicable": verified + unknown if available else None,
                   "violation_ratio": violations / verified if verified else None}


def _legal(definition, passport, baseline, scenario, pilot):
    rows = []
    all_states = [[], []]
    all_complete = [True, True]
    included = [set(), set()]
    rules = passport.get("rules", [])
    mandatory_rules = any(rule.get("mandatory", True) for rule in rules)
    states = (baseline, scenario)
    buildings = [{str(obj["id"]): obj for obj in state.buildings or []} for state in states]
    missing = [set(map(str, state.missing_building_blocks)) for state in states]
    for data in rules:
        block_rule = pilot and (data.get("level") == "block" or data["field"] in {"fsi", "gsi"})
        objects = ([{str(row["id"]): row for row in state.block_metrics} for state in states]
                   if block_rule else buildings)
        scope = set(map(str, data.get("block_ids") or []))
        rule = {**data, "block_ids": scope}
        if pilot and rule["field"] == "restricted_m2":
            rule["field"] += ":" + rule["id"]
        mandatory = data.get("mandatory", True)
        incomplete = [blocks & scope if scope else blocks for blocks in missing]
        complete = [state.buildings is not None and not blocks for state, blocks in zip(states, incomplete)]
        checks, statuses = [], [[], []]
        for identifier in dict.fromkeys((*objects[0], *objects[1])):
            old, new = (state.get(identifier) for state in objects)
            results = []
            for state, obj, other, unknown_blocks in zip(states, (old, new), (new, old), missing):
                block = (obj or other or {}).get("block_id")
                unknown = state.buildings is None or (obj is None and str(block) in unknown_blocks)
                results.append(_rule_status(rule, obj, block, unknown))
            left, right = results
            if left[0] == right[0] == "not_applicable":
                continue
            for state_statuses, status in zip(statuses, (left[0], right[0])):
                state_statuses.append(status)
            checks.append(_component(
                identifier, {"name": identifier, "unit": rule["unit"], "required": mandatory}, left[1], right[1],
                raw={"compliant": 0, "violated": 1}.get(right[0]),
                original_raw={"compliant": 0, "violated": 1}.get(left[0]),
                reason="Недостаточно данных проверки." if right[0] == "unknown" else "Правило неприменимо к объекту.",
                rule=rule["id"], normalization={"type": rule["operator"], "limit": rule["limit"]},
                baseline_check=left[0], scenario_check=right[0], present_in_baseline=left[0] == "violated",
                violation_change=("persistent" if left[0] == right[0] == "violated" else
                                  "new" if right[0] == "violated" and left[0] in {"compliant", "not_applicable"} else
                                  "resolved" if left[0] == "violated" and right[0] in {"compliant", "not_applicable"} else None),
                version=rule["version"], source=rule["source"], is_synthetic=rule.get("is_synthetic", False),
            ))
        if pilot:
            for index in range(len(states)):
                if not any(s != "not_applicable" for s in statuses[index]):
                    complete[index] = False
        if mandatory:
            for index in range(len(states)):
                all_states[index].extend(statuses[index])
                all_complete[index] &= complete[index]
                included[index].update(incomplete[index])
        (old_value, old_counts), (new_value, new_counts) = (
            _rule_summary(status, known) for status, known in zip(statuses, complete)
        )
        rows.append(_component(
            rule["id"], {**definition, "name": rule.get("name", rule["id"]), "unit": "б.р.", "required": mandatory},
            old_counts["violation_ratio"], new_counts["violation_ratio"], raw=new_value, original_raw=old_value,
            reason="Не все применимые проверки обеспечены данными.", components=checks,
            normalization={"type": rule["operator"], "limit": rule["limit"], "unit": rule["unit"]},
            scope=data.get("block_ids"), version=rule["version"], source=rule["source"],
            field=data["field"], level="block" if block_rule else "building",
            counts={"baseline": old_counts, "scenario": new_counts}, is_synthetic=rule.get("is_synthetic", False),
            missing_building_blocks={key: sorted(blocks) for key, blocks in zip(("baseline", "scenario"), incomplete)},
        ))
    (old_value, old_counts), (new_value, new_counts) = (
        _rule_summary(status, mandatory_rules and known) for status, known in zip(all_states, all_complete)
    )
    admissibility, label = {
        1: ("inadmissible", "Недопустим"),
        0: ("admissible", "Допустим по проверенным правилам задания"),
        None: ("unknown", "Допустимость не установлена"),
    }[new_value]
    reason = ("В паспорте отсутствуют обязательные правила." if not mandatory_rules
              else "Не все обязательные проверки обеспечены данными.")
    measurements = {}
    if pilot:
        measurements["legal:violations"] = dict(
            baseline=old_counts["violated"] if old_counts["checked"] else None,
            scenario=new_counts["violated"] if new_counts["checked"] else None,
            reason=reason, source=", ".join(dict.fromkeys(r["source"] for r in rules)))
    return (new_value, old_value, reason), rows, {
        "measurements": measurements, "admissibility": admissibility, "admissibility_label": label,
        "counts": {"baseline": old_counts, "scenario": new_counts},
        "missing_building_blocks": {key: sorted(blocks) for key, blocks in zip(("baseline", "scenario"), included)},
    }


def _financial_value(data, settings, metric):
    keys = ("currency", "price_basis")
    if (not settings.get("source") or not data.get("source") or
            any(not settings.get(key) or data.get(key, settings[key]) != settings[key] for key in keys)):
        return None
    if metric == "cost":
        cost = _number(data.get("cost"))
        return cost if cost is not None and cost >= 0 else None
    periods, rate, flows = settings.get("periods"), settings.get("rate"), data.get("cash_flows")
    if (periods is None or rate is None or not isinstance(flows, list)
            or len(flows) != periods + 1 or any(_number(flow) is None for flow in flows)):
        return None
    try:
        # Обратная свёртка даёт ту же сумму без явного возведения в степень.
        total = 0.0
        for flow in reversed(flows):
            total = flow + total / (1 + rate)
        return _number(total)
    except OverflowError:
        return None


def _investment(inputs, passport, baseline, scenario):
    settings = passport.get("finance", {})
    rows = []
    for metric, threshold, scale, sign in (
        ("cost", settings.get("budget"), settings.get("budget"), 1),
        ("npv", settings.get("npv_target"), settings.get("npv_scale"), -1),
    ):
        before, after = (_financial_value(state.finance, settings, metric) for state in (baseline, scenario))
        raw_before, raw_after = (
            sign * (value - threshold) / scale if value is not None and threshold is not None and scale else None
            for value in (before, after)
        )
        rows.append(_component(
            metric, {**inputs[metric], "unit": settings.get("currency", inputs[metric]["unit"])},
            before, after, raw=raw_after, original_raw=raw_before,
            reason=("Нужны сопоставимые затраты и положительный бюджет." if metric == "cost"
                    else "Нужны потоки за весь горизонт, ставка, целевой доход и положительная шкала потерь."),
            normalization={"threshold": threshold, "scale": scale, "sign": sign, "rate": settings.get("rate"),
                           "periods": settings.get("periods"), "currency": settings.get("currency"),
                           "price_basis": settings.get("price_basis")},
            source={"passport": settings.get("source"), "baseline": baseline.finance.get("source"),
                    "scenario": scenario.finance.get("source")},
            cash_flows={"baseline": baseline.finance.get("cash_flows"), "scenario": scenario.finance.get("cash_flows")}
            if metric == "npv" else None,
            is_synthetic=any(data.get("is_synthetic", False) for data in (settings, baseline.finance, scenario.finance)),
        ))
    return _summary(rows, "Нет финансового паспорта."), rows, {}


def _capitalization(inputs, data, *, signed=False, tolerance=None, version=None):
    symmetric = signed and version == SYMMETRIC_LAND_VERSION

    def prices(state):
        numbers = {i: _number(value) for i, value in data.get(state, {}).items()}
        return {i: value for i, value in numbers.items() if value is not None and value >= 0}

    def total_for(prices, ids):
        if not ids or not ids.issubset(prices):
            return None
        try:
            return fsum(prices[i] for i in ids)
        except OverflowError:
            return None

    baseline, scenario = prices("baseline"), prices("scenario")
    selected = set(data.get("selected_ids", ()))
    zone = selected.union(data.get("zone_ids", ()), data.get("baseline", {}), data.get("scenario", {}))
    rows = []
    for key, area in (("total", zone), ("project", selected), ("neighbors", zone - selected)):
        paired = area.intersection(baseline, scenario)
        ids = area
        extra = {}
        if tolerance is not None:
            ids = {i for i in paired if not isclose(baseline[i], scenario[i], rel_tol=tolerance)}
            extra = dict(ids=sorted(ids), count=len(ids))
        before, after = total_for(baseline, ids), total_for(scenario, ids)
        comparable = paired if tolerance is None else ids
        known_before, known_after = total_for(baseline, comparable), total_for(scenario, comparable)
        reason = change = None
        if tolerance is not None and (data.get("reason") or paired != area):
            reason = data.get("reason") or "Нет сопоставимого прогноза по всем кварталам."
            before = after = None
        elif tolerance is not None and selected and not ids:
            change = 0.
        elif not selected or not area:
            reason = data.get("reason") or ("Нет соседних кварталов." if selected else "Нет выбранных кварталов.")
        elif before is None or after is None:
            reason = data.get("reason") or "Нет сопоставимого прогноза по всем кварталам."
        elif before == 0:
            reason = "Исходная стоимость земли равна нулю."
        else:
            change = _number((after - before) / before)
        raw = change if signed or change is None else -change
        denominator = before
        if symmetric and before and after is not None:
            denominator = max(before, after)
            raw = (after - before) / denominator
        rows.append(_component(
            key, inputs[key], before, after, raw=raw, original_raw=0 if before else None, reason=reason,
            change_pct=_number(100 * change) if change is not None and ids else None,
            normalization={"type": ("Изменение относительно большей стоимости земли" if symmetric else
                                    "Изменение стоимости земли" if signed else "Доля потери исходной стоимости земли"),
                           "denominator": denominator},
            coverage={"comparable": len(paired), "total": len(area), "share": len(paired) / len(area) if area else None}, **extra,
            comparable={"baseline": known_before, "scenario": known_after, "delta": _delta(known_before, known_after)},
        ))
        if signed and raw is not None:
            rows[-1]["value"] = max(-1.0, min(1.0, raw))
    total = rows[0]
    return (total["value"], total["baseline_value"], total["reason"]), rows, {
        "is_estimated": total["value"] is not None}


def _mark_synthetic(rows, synthetic):
    for row in rows:
        row["is_synthetic"] = bool(synthetic or row.get("is_synthetic"))
        _mark_synthetic(row.get("components", []), row["is_synthetic"])


def evaluate_risks(profile: dict, passport: dict, baseline: RiskState, scenario: RiskState,
                   transport: dict, contour, *, is_synthetic: bool = False, capitalization: dict | None = None) -> list[dict]:
    """Рассчитать оценки единым профилем. Контур и природные территории заданы в метрах."""
    validate_passport(profile, passport)
    disabled = profile.get("disabled", [])
    inputs = {group: _input_definitions(profile, passport, group) for group in profile["groups"] if group not in disabled}
    results = {
        "goals": (((None, None, None), [], {"status": "disabled"}) if "goals" in disabled
                  else _goals(inputs["goals"]["goal"], passport, baseline, scenario)),
        "social": _social(inputs["social"]["support"], passport, baseline, scenario),
        "environment": _environment(inputs["environment"], baseline, scenario, contour, profile.get("building")),
        "transport": (_building_transport(profile["groups"]["transport"], inputs["transport"], passport,
                                          transport, profile["building"]) if profile.get("building")
                      else _transport(profile["groups"]["transport"], inputs["transport"], passport, transport)),
        "legal": _legal(inputs["legal"]["rule"], passport, baseline, scenario, bool(profile.get("building"))),
        "investment": (_capitalization(inputs["investment"], capitalization or {}) if profile["version"] == SPB_VERSION or profile.get("building")
                       else _investment(inputs["investment"], passport, baseline, scenario)),
    }
    rows = []
    for identifier, ((value, before, reason), components, extra) in results.items():
        synthetic = is_synthetic or bool(passport.get("is_synthetic"))
        _mark_synthetic(components, synthetic)
        rows.append({
            "id": identifier, "name": profile["groups"][identifier]["name"], "unit": profile["unit"],
            "value": value, "baseline": before, "scenario": value, "baseline_value": before, "scenario_value": value,
            "delta": _delta(before, value),
            "status": "ready" if value is not None else "missing", "reason": reason if value is None else None,
            "scale": profile["scale"], "direction": profile["direction"], "source": profile["source"],
            "aggregation": profile["groups"][identifier]["aggregation"], "components": components,
            "is_estimated": any(row.get("is_estimated") for row in components),
            "methodology_version": profile.get("building", profile)["version"], "pilot": bool(profile.get("pilot")),
            "is_synthetic": synthetic or any(row["is_synthetic"] for row in components), **extra,
        })
    return rows
