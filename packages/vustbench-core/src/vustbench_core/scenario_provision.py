"""Обеспеченность обоих состояний с конкуренцией за вместимость."""

import numpy as np
import objectnat
import pandas as pd

from .catalog import validate_norms
from .demand import allocate_demand
from .native import ObjectNatDistanceFrame
from .scenario_network import distance_matrix
from .social import evaluate_support


def provision_totals(buildings, services, norm, graph):
    """Распределение выполняется по всему входному контексту до отбора кварталов."""
    try:
        validate_norms(norm)
    except ValueError:
        return None, "В каталоге нет корректного норматива сервиса."
    if buildings.population.isna().any():
        return None, "Неизвестно население части зданий."
    demand = allocate_demand(buildings.population, norm["demand"])
    totals = pd.DataFrame({"demand": demand, "supplied": 0}, index=buildings.index)
    if not demand.any():
        return totals, None
    if services is None:
        return None, "Нет полного состава сервисов."
    supply = services.loc[services.capacity > 0]
    if supply.empty:
        return totals, None
    if graph is None:
        return None, "Недоступен пешеходный граф."
    consumers = buildings.loc[demand > 0].assign(demand=demand)
    threshold = float(norm["accessibility"])
    matrix = distance_matrix(graph, consumers, supply, cutoff=3 * threshold)
    allocation = objectnat.get_service_provision(
        buildings=consumers,
        services=supply,
        distance_matrix=ObjectNatDistanceFrame(matrix),
        threshold=threshold,
        buildings_demand_column="demand",
        services_capacity_column="capacity",
        seed=0,
    )
    totals["supplied"] = allocation.demand_rows["supplied_demands_within"].reindex(totals.index, fill_value=0)
    return totals, None


def service_provision(buildings, services, norms, graph, contour_ids, block_ids, *, missing_reason=None,
                      cached_totals=None, service_errors=None):
    """Reuse building-level counts only before selecting the assessment contour."""
    territory, blocks, reasons = {}, {}, {}
    member = buildings.block_id
    selected_rows = member.isin(contour_ids) if contour_ids is not None else None
    for kind, norm in norms.items():
        reason = (service_errors or {}).get(kind) or missing_reason
        layer = services.get(kind)
        if reason or layer is None:
            reasons[kind] = reason or "Нет полного состава сервисов."
            continue
        totals = cached_totals(kind, norm, buildings) if cached_totals is not None and graph is not None else None
        if totals is None:
            totals, reason = provision_totals(buildings, layer, norm, graph)
        if totals is None:
            reasons[kind] = reason
            continue
        selected = totals.loc[selected_rows] if selected_rows is not None else totals
        total = selected[["demand", "supplied"]].sum()
        territory[kind] = {"demand": int(total.demand), "supplied": int(total.supplied)}
        by_block = selected.groupby(member)[["demand", "supplied"]].sum().reindex(block_ids, fill_value=0)
        blocks[kind] = by_block["supplied"].div(by_block["demand"].where(by_block["demand"] > 0))
        if not total.demand:
            reasons[kind] = "В контуре нет спроса на сервис."
    return territory, blocks, reasons


def support_profiles(model, group_ids, territory, blocks, index, reasons):
    def ratio(total):
        return total["supplied"] / total["demand"] if total["demand"] else np.nan

    nodes = model["nodes"]
    definitions = {node["id"]: node for node in nodes}
    urban = pd.Index(["territory"])
    inputs = {service: pd.Series([ratio(total)], index=urban) for service, total in territory.items()}
    at_territory = evaluate_support(nodes, inputs, urban)
    at_blocks = evaluate_support(nodes, blocks, index)

    def visit(identifier, result, row, weight=None):
        definition = definitions[identifier]
        operation = definition["operation"]
        value = result.values.at[row, identifier]
        service = definition.get("service")
        return {
            "id": identifier, "name": definition["name"], "operation": operation,
            **({"service": service} if service else {}),
            "value": float(value) if pd.notna(value) else None,
            "coverage": float(result.coverage.at[row, identifier]),
            "unit": "б.р.", "weight": weight,
            "reason": reasons.get(service, "Нет обязательных входов.") if pd.isna(value) else None,
            "source": model.get("source"),
            "components": [visit(dep["id"], result, row, dep.get("weight")) for dep in definition.get("dependencies", [])],
        }

    def known_leaves(node):
        if not node["components"]:
            return {node["id"]} if node["value"] is not None else set()
        return set().union(*(known_leaves(child) for child in node["components"]))

    def result_at(result, row):
        profiles = {}
        for identifier in group_ids:
            node = visit(identifier, result, row)
            profiles[identifier] = {**node, "details": node["components"],
                                    "composition": [model["model_version"], *sorted(known_leaves(node))]}
        return profiles

    return result_at(at_territory, "territory"), {str(row): result_at(at_blocks, row) for row in index}
