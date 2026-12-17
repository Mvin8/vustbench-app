"""Сводка управления. Балл (47) минимизируется, на экране эффективность растёт."""

from math import fsum, isfinite
from operator import ge, gt, le, lt

import numpy as np

from .development import calendar, check_objects, distribution, transformations
from .risk import _number, _positive, _share


def financial_metrics(data, settings):
    metrics = {}
    reasons = {}
    keys = ("capex", "opex", "revenue", "npv", "irr", "pi", "pp", "roi", "arr")
    compatible = all(settings.get(k) and data.get(k, settings[k]) == settings[k] for k in ("currency", "price_basis"))
    n, rate = settings.get("periods"), _number(settings.get("rate"))
    if (not compatible or not settings.get("source") or not data.get("source") or rate is None or rate <= -1
            or not isinstance(n, int) or n < 1):
        return dict(values=dict.fromkeys(keys), reasons=dict.fromkeys(keys, "Нужны сопоставимые цены, срок, ставка и источники."))

    def series(key, positive=False):
        values = data.get(key)
        if values is None:
            return None
        if not isinstance(values, list) or len(values) != n + 1 or any(
                _number(v) is None or (positive and v < 0) for v in values):
            raise ValueError(f"{key}: проверьте суммы за периоды от 0 до {n}.")
        return values

    flows = series("cash_flows")
    arrays = [series(k, True) for k in keys[:3]]
    for key, values in zip(keys, arrays):
        if values is not None:
            metrics[key] = fsum(values)
    if all(v is not None for v in arrays):
        calculated = [r - o - c for c, o, r in zip(*arrays)]
        if flows is not None and not np.allclose(flows, calculated, rtol=1e-9, atol=1e-8):
            raise ValueError("Денежные потоки расходятся с доходами и затратами.")
        flows = calculated
    if flows:
        try:
            discounted = [v / ((1 + rate) ** i) for i, v in enumerate(flows)]
            metrics["npv"] = fsum(discounted)
        except (OverflowError, ZeroDivisionError, ValueError):
            raise ValueError("Ставка и горизонт выходят за диапазон дисконтирования.") from None
        costs = -fsum(v for v in discounted if v < 0)
        if costs > 0:
            metrics["pi"] = fsum(v for v in discounted if v > 0) / costs
        if flows[0] < 0:
            running = flows[0]
            for t, amount in enumerate(flows[1:], 1):
                running += amount
                if running >= 0:
                    metrics["pp"] = t
                    break
            if len(flows) <= 361:
                roots = np.polynomial.polynomial.polyroots(flows)
                rates = [1 / float(z.real) - 1 for z in roots if abs(z.imag) < 1e-8 and z.real > 0]
                if len(rates) == 1 and isfinite(rates[0]):
                    metrics["irr"] = rates[0]
        if metrics.get("capex"):
            metrics["roi"] = fsum(flows) / metrics["capex"]
    profit, assets = _number(data.get("annual_profit")), _positive(data.get("average_investment"))
    if profit is not None and assets:
        metrics["arr"] = profit / assets
    missing = {"pp": "Нет окупаемости в срок или начальных вложений.", "irr": "Нет единственной ставки или срок более 360 периодов.",
               "pi": "Нет дисконтированных вложений.", "roi": "Нужны положительные капитальные затраты и потоки.",
               "arr": "Нужны среднегодовая прибыль и средние инвестиции."}
    for key in keys:
        if _number(metrics.get(key)) is None:
            metrics[key] = None
            reasons[key] = missing.get(key, "Нет подтверждённого ряда.")
    return dict(values=metrics, reasons=reasons, currency=settings["currency"], source=data["source"], flows=flows,
                periods=n, rate=rate, price_basis=settings["price_basis"], discounted=discounted if flows else None)


def aggregate(values, settings, measurements):
    weights = settings.get("weights")
    limits = settings.get("limits", {})
    if not isinstance(limits, dict) or any(_number(v) is None for v in limits.values()):
        raise ValueError("Пороги должны быть объектом.")
    if weights is not None:
        distribution(weights, values)
    parts = []
    for key, value in values.items():
        w = weights.get(key) if weights else None
        parts.append(dict(id=key, value=value, weight=w, contribution=(
            0 if w == 0 else w * value if w is not None and _share(value) is not None else None)))
    checks = []
    for key, operator, sign in (("goals", gt, ">"), ("damage", ge, "≥"), ("support", le, "≤"), ("investment", lt, "<")):
        actual, limit = _number(measurements.get(key)), _number(limits.get(key))
        applicable = key != "investment" or settings.get("investor") is not False
        hit = None if actual is None or limit is None else operator(actual, limit)
        status = "not_applicable" if not applicable else "unknown" if hit is None else "triggered" if hit else "passed"
        checks.append(dict(id=key, actual=actual, limit=limit, sign=sign, status=status))
    complete = all(p["contribution"] is not None for p in parts)
    weighted = min(1., fsum(p["contribution"] for p in parts)) if complete else None
    forced = any(c["status"] == "triggered" for c in checks)
    pending = any(c["status"] == "unknown" for c in checks) or measurements.get("support_incomplete", False)
    score = 1. if forced else None if pending else weighted
    return dict(value=None if score is None else 1 - score, score=score, weighted=weighted,
                components=parts, checks=checks, forced=forced,
                status="missing" if score is None else "ready",
                reason="Недостаточно данных для слагаемых, весов или пороговых проверок." if score is None else None)


def evaluate_management(passport, criteria, plan, contour, crs, project, services, synthetic):
    settings = passport.get("management", {})
    if not isinstance(plan, dict) or not isinstance(settings, dict):
        raise ValueError("Нужны корректные параметры оценки управления и план.")
    groups = {r["id"]: r for r in criteria}
    env = {r["id"]: r for r in groups["environment"]["components"]}
    social = groups["social"]
    supports = [r["scenario"] for r in social["components"] if r["scenario"] is not None]
    area = transformations(settings, plan, contour, crs)
    time = calendar(plan, passport.get("horizon"), passport.get("goals", []))
    finance = financial_metrics(project.finance, passport.get("finance", {}))
    metric = settings.get("investment_metric")
    if metric is not None and metric not in ("npv", "irr", "pi", "roi", "arr"):
        raise ValueError("Задайте показатель привлекательности с направлением роста.")
    finance["metric"] = metric
    values = dict(goals=groups["goals"]["value"], land_take=env["land_take"]["value"],
                  damage=env["damage"]["value"], social=social["value"] if settings.get("social") == "max_loss" else None,
                  changes=area["value"], time=time["value"])
    result = aggregate(values, settings, dict(
        goals=values["goals"], damage=env["damage"]["normalization"]["numerator"],
        support=min(supports, default=None), support_incomplete=len(supports) != len(social["components"]),
        investment=finance["values"].get(metric)))
    details = dict(goals=groups["goals"], land_take=env["land_take"], damage=env["damage"], social=social,
                   changes=area, time=time)
    for part in result["components"]:
        detail = details[part["id"]]
        part.update(reason=detail.get("reason") if part["value"] is None else None,
                    source=detail.get("source") or settings.get("source"))
        if part["value"] is None and not part["reason"]:
            part["reason"] = "Нет подтверждённого входа или правила расчёта."
    links = {
        "goals": [g["indicator"] for g in passport.get("goals", [])],
        "social": list(passport.get("social_groups", [])),
        "land_take": ["environment.natural_areas", "environment.land_take_m2", "contour"],
        "damage": ["environment.expected_damage", "environment.reference_damage"],
        "changes": ["management.areas", "plan.changes"],
        "time": ["plan.periods", "horizon"],
    }
    paths = dict(goals=["goals"], social=["social"], land_take=["environment", "land_take"],
                 damage=["environment", "damage"], changes=[], time=[])
    for part in result["components"]:
        key = part["id"]
        part.update(inputs=links[key], criterion_path=paths[key], is_synthetic=synthetic,
                    normalization=details[key].get("normalization") or {"scale": [0, 1]},
                    applicable=part["weight"] != 0)
    for check in result["checks"]:
        key = check["id"]
        check.update(source=settings.get("source"), is_synthetic=synthetic,
                     inputs=([f"finance.{metric}"] if metric else ["finance"]) if key == "investment"
                     else links["social" if key == "support" else key],
                     unit=(finance.get("currency") if metric == "npv" else "б.р.") if key == "investment"
                     else env["damage"]["normalization"].get("unit") if key == "damage" else "б.р.",
                     applicable=check["status"] != "not_applicable")
    checks = check_objects(passport.get("target_objects", []), project.buildings or [], services)
    return dict(**result, direction="higher_is_better", scale=[0, 1], version="management-1",
                changes=area, calendar=time, finance=finance, target_objects=checks,
                horizon=passport.get("horizon"), source=settings.get("source"), is_synthetic=synthetic)
