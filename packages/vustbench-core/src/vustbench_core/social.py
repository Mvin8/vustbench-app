"""Configurable social support dependency graph, independent of the application.

Missing inputs stay NaN. Weighted means renormalize available weights, retaining
their original coverage; formula (46) requires all four time-use dimensions.
"""

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


@dataclass
class SupportResult:
    values: pd.DataFrame
    coverage: pd.DataFrame


def support_index(income, spending, development, risks):
    """Формула (46) для четырёх осей профиля, включая пропуски."""
    return (income + spending) * (development + risks) / 4


def evaluate_support(nodes: list[dict[str, Any]], inputs: dict[str, pd.Series], index: pd.Index) -> SupportResult:
    definitions = {node["id"]: node for node in nodes}
    if len(definitions) != len(nodes):
        raise ValueError("Social support node ids must be unique")
    values, coverage, visiting = {}, {}, set()

    def evaluate(identifier: str):
        if identifier in values:
            return
        if identifier in visiting:
            raise ValueError("Cyclic social support dependencies")
        if identifier not in definitions:
            raise ValueError(f"Unknown social support dependency: {identifier}")
        visiting.add(identifier)
        node = definitions[identifier]
        operation = node["operation"]
        if operation == "service":
            value = inputs.get(node["service"], pd.Series(np.nan, index=index)).reindex(index).astype(float)
            if ((value.dropna() < 0) | (value.dropna() > 1)).any() or np.isinf(value).any():
                raise ValueError("Service support must be finite and within [0, 1], or NaN")
            available = value.notna().astype(float)
        elif operation == "activity":
            value = inputs.get(node["activity"], pd.Series(np.nan, index=index)).reindex(index).astype(float)
            available = value.notna().astype(float)
        elif operation == "unavailable":
            value, available = pd.Series(np.nan, index=index), pd.Series(0.0, index=index)
        elif operation in {"weighted_mean", "k_sd"}:
            dependencies = node["dependencies"]
            if not dependencies:
                raise ValueError("Composite support nodes require dependencies")
            for dependency in dependencies:
                evaluate(dependency["id"])
            weights = np.array([float(d.get("weight", 1)) for d in dependencies])
            if not np.isfinite(weights).all() or (weights <= 0).any():
                raise ValueError("Support weights must be finite and positive")
            components = pd.concat([values[d["id"]] for d in dependencies], axis=1)
            covered = pd.concat([coverage[d["id"]] for d in dependencies], axis=1)
            if operation == "weighted_mean":
                denominator = components.notna().mul(weights, axis=1).sum(axis=1)
                value = components.mul(weights, axis=1).sum(axis=1).div(denominator.where(denominator > 0))
                available = covered.mul(weights, axis=1).sum(axis=1) / weights.sum()
            else:
                if len(dependencies) != 4:
                    raise ValueError("K_SD requires work, leisure, development and risk, in this order")
                value = support_index(*(components.iloc[:, i] for i in range(4)))
                available = covered.mean(axis=1)
        else:
            raise ValueError(f"Unknown support operation: {operation}")
        values[identifier], coverage[identifier] = value, available
        visiting.remove(identifier)

    for identifier in definitions:
        evaluate(identifier)
    return SupportResult(pd.DataFrame(values, index=index), pd.DataFrame(coverage, index=index))


def summarize_support(nodes: list[dict[str, Any]], service_totals: dict[str, tuple[float, float]]) -> dict[str, dict[str, float | None]]:
    """Evaluate the graph at the target territory scale from (demand, supplied) sums.

Never average block provision ratios or block criteria. The same graph is
evaluated separately for each spatial scale using that scale's service totals.
"""
    index = pd.Index(["territory"])
    inputs = {}
    for service, (demand, supplied) in service_totals.items():
        if not np.isfinite([demand, supplied]).all() or not 0 <= supplied <= demand:
            raise ValueError("Service totals require finite 0 <= supplied <= demand")
        inputs[service] = pd.Series([supplied / demand if demand > 0 else np.nan], index=index)
    result = evaluate_support(nodes, inputs, index)
    return {identifier: {
        "value": float(result.values.loc["territory", identifier]) if pd.notna(result.values.loc["territory", identifier]) else None,
        "coverage": float(result.coverage.loc["territory", identifier]),
    } for identifier in result.values}


def settlement(axes, model, limits):
    """Таблица 11. Границы берутся из версии методики без округления значений."""
    names = ("доход и деятельность", "траты и досуг", "развитие", "поддержка при рисках")
    result = dict(axes=axes, type_id=None, type_name=None, reason=None,
                  limits=limits, version=model.get("model_version"), source=model.get("source"))
    if len(axes) != 4 or None in axes:
        missing = [name for name, value in zip(names, axes) if value is None]
        return dict(result, reason="Нет значений осей. " + ", ".join(missing))
    if limits is None:
        return dict(result, reason="Пороги типизации не заданы.")
    if (not isinstance(limits, list) or len(limits) != 2 or not all(type(v) in (float, int) for v in limits)
            or not 0 <= limits[0] < limits[1] <= 1):
        return dict(result, reason="Неверные границы типизации поддержки.")
    low, high = limits
    mask = "".join("L" if v <= low else "H" if v >= high else "-" for v in axes)
    code = {"HHLH": "1", "LHHH": "2", "HLHH": "3", "LLHL": "4", "HHHL": "5", "HHHH": "6"}.get(mask)
    name = next((t["name"] for t in model.get("settlement_types", []) if t["id"] == code), None)
    if name is None:
        return dict(result, reason="Сочетание осей не определяет однозначный тип.")
    return dict(result, type_id=code, type_name=name)


def compare_profiles(baseline, scenario, contour):
    rows = []
    for key, original in baseline.items():
        current = scenario[key]
        left, right = original["typology"], current["typology"]
        comparable = (original["composition"] == current["composition"] and
                      left["version"] == right["version"] and left["limits"] == right["limits"])
        delta = [s - b if comparable and b is not None and s is not None else None
                 for b, s in zip(left["axes"], right["axes"])]
        rows.append(dict(id=key, name=original["name"], baseline=left, scenario=right, delta=delta,
                         contour=contour, composition=dict(baseline=original["composition"], scenario=current["composition"]),
                         reason=None if comparable else "Различаются состав входов или версия типизации."))
    return rows
