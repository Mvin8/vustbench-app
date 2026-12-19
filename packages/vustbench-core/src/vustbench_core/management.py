"""Пять критериев проекта и адаптация формулы (47)."""

from math import fsum, isclose
from operator import ge, le

from .development import _combine, project_changes
from .quarter_effects import social_dimensions, structure_change
from .risk import _delta, _number, _share, validate_building_profile


def _measurement(key, name, unit, before, after, source, reason=None):
    return dict(id=key, name=name, unit=unit, baseline=before, scenario=after, source=source,
                delta=_delta(before, after), reason=reason, value=None)


def _land_take(baseline, scenario, environment):
    """Прямое занятие свободной зелёной территории. Без геометрии сравниваем (4)."""
    parts = []
    for key, name in (("indicator:3", "Доступные свободные территории"),
                      ("indicator:5", "Свободные территории"), ("indicator:6", "Урбанизированные территории")):
        b, s = (state.indicators.get(key, {}) for state in (baseline, scenario))
        parts.append(_measurement(key, name, "кв.км.", _number(b.get("value")), _number(s.get("value")),
                                  s.get("source"), s.get("reason") or b.get("reason")))

    def ratio(side):
        available, free, built = (p[side] for p in parts)
        if (None not in (available, free, built) and min(available, free, built) >= 0 and free + built > 0
                and (available <= free or isclose(available, free, abs_tol=1e-12))):
            return min(available, free) / (free + built)

    before, after = ratio("baseline"), ratio("scenario")
    measurements = environment.get("measurements", {})
    lost = measurements.get("nature:lost", {})
    parts.append(_measurement("nature:lost", "Новое занятие природной территории", "м²",
                              lost.get("baseline"), lost.get("scenario"), lost.get("source"),
                              None if lost else "Нет границ природных участков или пятен зданий."))
    impact = environment.get("occupation")
    value = None
    if impact:
        free_m2 = max(0., impact["natural_m2"] - impact["baseline_m2"])
        impact["free_before_m2"] = free_m2
        # Освобождение другого участка не компенсирует новое занятие.
        value = land_loss(impact["new_m2"], free_m2)
        basis = "new_green_occupation"
    else:
        basis = "available_land_loss"
        if before is not None and after is not None:
            value = max(0., before - after)
    return dict(value=value, baseline=0. if value is not None else None, is_estimated=True,
                aggregation=basis, available_ratio=dict(baseline=before, scenario=after),
                components=parts, measurements=measurements, occupation=impact,
                reason="Нет границ природных участков или сопоставимых площадей 1.3, 1.5 и 1.6."
                if value is None else None)


def land_loss(occupied, free):
    if occupied is None or free is None or occupied < 0 or free < 0:
        return None
    if free > 0:
        return min(1., occupied / free)
    return 0. if occupied == 0 else None


def _damage(environment):
    damage = next(row for row in environment["components"] if row["id"] == "damage")
    inputs = damage["normalization"]
    source = damage.get("source")
    unit = inputs["unit"] or "ед. ущерба"
    expected, reference = inputs["numerator"], inputs["denominator"]
    parts = [
        _measurement("expected_damage", "Ожидаемый экологический ущерб", unit,
                     0 if expected is not None else None, expected, source),
        _measurement("reference_damage", "База экологического ущерба", inputs["reference_unit"] or unit,
                     reference, reference, source),
    ]
    estimate = damage.get("damage_estimate")
    if estimate:
        for part in parts:
            part.update(is_estimated=True, is_pilot=True)
        parts[0]["layer_id"] = "expected_damage"
    return dict(value=damage["value"], baseline=damage["baseline_value"], raw_value=damage["raw_value"],
                normalization=inputs, aggregation="damage_ratio", reason=damage["reason"],
                measurements={p["id"]: p for p in parts}, components=parts,
                damage_estimate=estimate, is_estimated=bool(estimate),
                damage_parts=damage.get("damage_parts"), is_synthetic=damage["is_synthetic"])


def _checks(method, damage, social):
    thresholds = method.get("limits", {})
    supports = [r["scenario"] for r in social["components"] if r["scenario"] is not None]
    minimum = min(supports, default=None)
    incomplete = len(supports) != len(social["components"])
    inputs = damage["normalization"]
    checks = []
    for key, actual, unit, sign, compare in (
        ("damage", inputs["numerator"], inputs["unit"], "≥", ge),
        ("support", minimum, "б.р.", "≤", le),
    ):
        if key not in thresholds:
            continue
        limit = thresholds[key]
        status = "unknown"
        compatible = (key != "damage" or (method.get("damage_unit", unit) == unit and
                      (not damage.get("damage_estimate") or method.get("damage_unit") == unit)))
        if compatible and actual is not None and limit is not None:
            if compare(actual, limit):
                status = "triggered"
            elif key != "support" or not incomplete:
                status = "passed"
        checks.append(dict(id=key, actual=actual, unit=unit, sign=sign, limit=limit, status=status,
                           source=method["source"], version=method["version"]))
    return checks


def aggregate_project(method, criteria, checks):
    """Сохранить известные вклады, даже когда обычный итог неполон."""
    validate_building_profile(method)
    components = []
    for spec in method["risks"]:
        group = criteria[spec["id"]]
        value, weight = _share(group["value"]), spec.get("weight")
        components.append(dict(
            spec, value=value, weight=weight, criterion_path=[spec["id"]],
            contribution=weight * value if value is not None and weight is not None else None,
            **{k: group.get(k) for k in ("unit", "reason", "status", "source", "is_synthetic", "is_estimated")},
        ))
    complete = all(c["contribution"] is not None for c in components)
    weighted = min(1., fsum(c["contribution"] for c in components)) if complete else None
    forced = any(check["status"] == "triggered" for check in checks)
    pending = any(check["status"] == "unknown" for check in checks)
    score = 1. if forced else None if pending else weighted
    return dict(name=method["name"], version=method["version"], source=method["source"],
                calibrated=method["calibrated"], components=components, weighted=weighted,
                checks=checks, forced=forced, score=score, value=None if score is None else 1 - score,
                direction="higher_is_better", scale=[0, 1], status="missing" if score is None else "ready",
                reason="Недостаточно данных для критериев, весов или предельных проверок." if score is None else None,
                is_synthetic=any(p["is_synthetic"] for p in components),
                is_estimated=any(p["is_estimated"] for p in components))


def project_efficiency(method, criteria, baseline, scenario, eligible, baseline_buildings, scenario_buildings,
                       crs, assessment, *, contour=None, measures=None):
    """Разделить измерения и проверки допустимости, применить единую версию весов."""
    raw = {item["id"]: item for item in criteria}
    changes = project_changes(method.get("changes", {}), eligible, baseline_buildings, scenario_buildings,
                              crs, assessment.get("plan", {}), contour)
    settings = method["changes"]
    if changes["value"] is not None:
        structure = structure_change(settings["structure"], baseline, scenario, measures)
        if structure["applicable"]:
            changes["components"].append(structure)
            weights = dict(settings["class_weights"], structure=settings["structure"]["weight"])
            changes["value"] = _combine(changes["components"], weights)
    social = raw["social"]
    value, dimensions = social_dimensions(method["social_dimensions"], social["value"],
                                          baseline.indicators, scenario.indicators)
    social = dict(social, dimensions=dimensions, aggregation="weighted_social_loss", value=value)
    changes.update(aggregation="weighted_changes", is_estimated=True,
                   baseline=0 if changes["value"] is not None else None)
    groups = dict(land_take=_land_take(baseline, scenario, raw["environment"]),
                  damage=_damage(raw["environment"]), social=social,
                  changes=changes, investment=raw["investment"])
    for spec in method["risks"]:
        group = groups[spec["id"]]
        before, value = group["baseline"], group["value"]
        group.update(spec, unit="б.р.", methodology_version=method["version"], source=method["source"],
                     pilot=not method["calibrated"], direction="higher_is_worse", scale=[0, 1],
                     status="ready" if value is not None else "missing", baseline_value=before,
                     scenario=value, scenario_value=value, delta=_delta(before, value),
                     is_synthetic=bool(group.get("is_synthetic") or raw["social"]["is_synthetic"]))
    checks = _checks(method, groups["damage"], groups["social"])
    summary = aggregate_project(method, groups, checks)
    summary.update(admissibility=raw["legal"].get("admissibility"),
                   admissibility_label=raw["legal"].get("admissibility_label"),
                   diagnostics=[raw["legal"], raw["transport"]])
    return list(groups.values()), summary
