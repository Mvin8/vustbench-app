"""Расчёт сценария на одном наборе фиксированных кварталов."""

from math import isfinite
from numbers import Real

import geopandas as gpd
import pandas as pd
from shapely import union_all

from .building_inputs import ESTIMATE_COUNTS, estimated_mask, prepare_buildings
from .city_statistics import density_statistics
from .management import evaluate_management, financial_metrics
from .risk import SPB_VERSION, RiskState, evaluate_risks, validate_passport
from .scenario import (
    QUANTITIES, as_frame, block_quantities, collection, combine_buildings, feature_parts, geometry,
    import_aggregates, import_buildings, import_services, membership, number, replace_services,
)
from .scenario_network import replace_roads, travel_comparison, walking_access
from .scenario_provision import service_provision, support_profiles


def _scalar(value):
    return float(value) if isinstance(value, Real) and not isinstance(value, bool) and isfinite(value) else None


def _point_layer(layer, field, label):
    rows = []
    for pos, feature in enumerate(collection(layer, label), start=1):
        identifier, properties = feature_parts(feature, pos, label)
        geom = geometry(feature.get("geometry"), f"{label} {identifier or pos}", ("Point",))
        value = properties.get(field)
        if field == "weight":
            value = number(value, f"{label} {identifier or pos}, weight", positive=True)
        elif not isinstance(value, str) or not value:
            raise ValueError(f"{label} {identifier or pos}: нужен target_type.")
        rows.append({"id": identifier or f"{label}:{pos}", "geometry": geom, field: value})
    return as_frame(rows, [field])


def validate_assignment(profile, passport, block_ids, support_model):
    validate_passport(profile, passport)
    fixed = set(block_ids)
    model = {node["id"] for node in support_model["nodes"] if node["operation"] == "k_sd"}
    if not set(passport.get("social_groups", [])) <= model:
        raise ValueError("В паспорте есть социальная группа, отсутствующая в методике поддержки.")
    for rule in passport.get("rules", []):
        if not set(map(str, rule.get("block_ids") or [])) <= fixed:
            raise ValueError(f"Правило {rule['id']}: указана область вне контура оценки.")
    for field in ("transport_origins", "transport_targets"):
        if field in passport:
            _point_layer(passport[field], "weight" if field == "transport_origins" else "target_type", field)
    recovery = passport.get("building_recovery", {})
    if not isinstance(recovery, dict) or set(recovery) - {
        "living_area_ratio", "living_m2_per_person", "population_total", "population_weights", "source",
    }:
        raise ValueError("Паспорт: неизвестный параметр восстановления застройки.")
    if recovery and not recovery.get("source"):
        raise ValueError("Паспорт: нужен источник параметров восстановления застройки.")
    if "living_area_ratio" in recovery and number(recovery["living_area_ratio"], "living_area_ratio") > 1:
        raise ValueError("living_area_ratio: значение должно быть от 0 до 1.")
    if "living_m2_per_person" in recovery:
        number(recovery["living_m2_per_person"], "living_m2_per_person", positive=True)
    if "population_total" in recovery:
        number(recovery["population_total"], "population_total", integer=True)
    if "population_weights" in recovery:
        if not isinstance(recovery["population_weights"], dict):
            raise ValueError("population_weights: нужен словарь весов по ID зданий.")
        for identifier, weight in recovery["population_weights"].items():
            number(weight, f"population_weights, {identifier}")


def _environment(data, metric_crs):
    result = dict(data)
    for key in ("natural_areas", "green_areas"):
        if key in result:
            raw = result[key]
            if not isinstance(raw, list):
                raise ValueError(f"{key}: укажите массив полигональных геометрий WGS 84.")
            areas = [geometry(value, key, ("Polygon", "MultiPolygon")) for value in raw]
            result[key] = list(gpd.GeoSeries(areas, crs=4326).to_crs(metric_crs))
    return result


def _assessment(raw, metric_crs):
    if not isinstance(raw, dict):
        raise ValueError("Оценочные входы должны быть объектом JSON.")
    known = {"activities", "plan", "environment", "finance", "indicators", "assignment_id", "assignment_version", "baseline_version", "is_synthetic"}
    if set(raw) - known:
        raise ValueError(f"Неизвестный раздел оценочных входов: {', '.join(sorted(set(raw) - known))}.")
    for section in ("environment", "finance", "indicators", "activities", "plan"):
        if not isinstance(raw.get(section, {}), dict):
            raise ValueError(f"{section}: ожидается объект JSON.")
    values = raw.get("indicators", {})
    for key, row in values.items():
        if not isinstance(row, dict) or _scalar(row.get("value")) is None or not row.get("unit") or not row.get("source"):
            raise ValueError(f"Показатель {key}: нужны численное значение, единица и источник.")
    env = _environment(raw.get("environment", {}), metric_crs)
    if "damage_parts" in env:
        parts = env["damage_parts"]
        if not isinstance(parts, dict) or set(parts) != {"project", "neighbors"} or "expected_damage" in env:
            raise ValueError("Задайте единый ущерб или две непересекающиеся части проекта и соседей.")
        env["expected_damage"] = sum(number(v, "Ущерб") for v in parts.values())
    return env, raw.get("finance", {}), values


def _legal_rows(frame, area_ids):
    subset = frame.loc[frame.block_id.isin(area_ids)].drop(columns=["geometry", "field_sources"], errors="ignore")
    return subset.astype(object).where(subset.notna(), None).to_dict("records")


def _transport(before, after, baseline_graphs, scenario_graphs, before_services, after_services, passport, detailed):
    modes = passport.get("transport", {})
    if not modes:
        return {}
    origin_layer = passport.get("transport_origins")
    origins = _point_layer(origin_layer, "weight", "Точки происхождения") if origin_layer is not None else None
    fixed_layer = passport.get("transport_targets")
    fixed = (_point_layer(fixed_layer, "target_type", "Контрольные цели") if fixed_layer
             else as_frame([], ["target_type"]))
    fixed_kinds = set(fixed.target_type)

    def targets(layers, types):
        if any(layers.get(kind) is None for kind in types - fixed_kinds):
            return None
        frames = [fixed.loc[fixed.target_type.isin(types)]]
        for kind in types - fixed_kinds:
            service = layers[kind]
            frames.append(service[["geometry"]].assign(target_type=kind).rename(index=lambda identifier: f"service:{identifier}"))
        return gpd.GeoDataFrame(pd.concat(frames), geometry="geometry", crs=4326)

    def population(buildings, available):
        if not available or buildings.population.isna().any():
            return None
        current = buildings.loc[buildings.population.gt(0)]
        return current[["geometry"]].assign(weight=current.population)

    baseline_population = population(before, True)
    project_population = population(after, detailed)
    result = {}
    for mode, settings in modes.items():
        kinds = settings.get("target_types", [])
        if not isinstance(kinds, list) or not kinds or any(not isinstance(kind, str) for kind in kinds):
            result[mode] = {"reason": "В паспорте не заданы типы целей поездок."}
            continue
        result.update(travel_comparison(
            baseline_graphs, scenario_graphs, origins, targets(before_services, set(kinds)),
            targets(after_services, set(kinds)), {mode: settings},
            baseline_population=baseline_population, scenario_population=project_population,
            transitions=passport.get("transitions"),
        ))
    return result


def park_overlap(existing, project, parks, contour, crs, *, per_building=None):
    """Report new footprint on mapped parks only, not the total loss of natural areas."""
    if (parks is None or parks.empty or project is None or contour.area <= 0
            or any(not buildings.geom_type.isin(["Polygon", "MultiPolygon"]).all()
                   for buildings in (existing, project))):
        return None
    local = parks.iloc[parks.sindex.query(union_all(project.to_crs(parks.crs).geometry), predicate="intersects")]
    if not local.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        return None
    old = union_all(existing.to_crs(crs).geometry)
    footprints = project.to_crs(crs).geometry
    available = union_all(local.to_crs(crs).geometry).intersection(contour)
    if per_building is not None:
        per_building.update(footprints.intersection(available.difference(old)).area.to_dict())
    overlap = union_all(footprints).intersection(available)
    added = float(overlap.difference(old).area)
    return {"project_m2": float(overlap.area), "new_m2": added, "contour_m2": float(contour.area),
            "share": added / contour.area}


def calculate_scenario(city, selected, contour, passport, profile, support_model, norms, baseline_services,
                       baseline_graphs, inputs, indicator_definitions, *, is_synthetic, land_evaluator=None,
                       cached_totals=None, service_errors=None, zoning=None, project_cache=None):
    blocks = city.blocks
    contour_index = contour.index
    metric_crs = selected.estimate_utm_crs()
    if metric_crs is None:
        raise ValueError("Не удалось выбрать метрическую проекцию задания.")
    metric_blocks = contour.to_crs(metric_crs).geometry
    contour_geometry = union_all(metric_blocks)
    inherit = "zones" in inputs and not ({"buildings", "aggregates"} & inputs.keys())
    detailed = "buildings" in inputs or inherit
    recover_areas = profile["version"] == SPB_VERSION
    project = import_buildings(
        inputs["buildings"], selected, metric_crs, passport.get("building_recovery", {}), recover_areas=recover_areas,
    ) if "buildings" in inputs else None
    aggregates = import_aggregates(inputs["aggregates"], selected) if "aggregates" in inputs else None
    before, after = combine_buildings(city.buildings, blocks, selected, project)
    if inherit:
        after = before.copy()
    removed = [] if inherit else before.index[before.block_id.isin(selected.index)]
    keep_services = inputs.get("keep_services", False)
    if keep_services:
        for layer in baseline_services.values():
            if layer is None or "building_id" not in layer:
                continue
            linked = layer.loc[layer.building_id.astype(str).isin(removed)]
            for sid, service in linked.iterrows():
                bid = str(service.building_id)
                if bid not in project.index or not before.at[bid, "geometry"].equals(project.at[bid, "geometry"]):
                    raise ValueError(f"Сервис {sid}: здание {bid} удалено или перемещено. Передайте слой сервисов.")
    supplemental = import_services(inputs["services"], selected, project, norms,
                                   strict=profile.get("generation", False)) if "services" in inputs else None
    after_services = {
        kind: replace_services(layer, supplemental.loc[supplemental.service_type.eq(kind)] if supplemental is not None else None,
                               selected, removed)
        for kind, layer in baseline_services.items() if layer is not None
    }
    availability = after_services if supplemental is not None else (
        baseline_services if inherit or keep_services else dict.fromkeys(after_services))
    requested = set(passport.get("service_types", norms))
    if "goals" not in profile.get("disabled", []):
        requested.update(goal["indicator"].split(":", 1)[1] for goal in passport.get("goals", [])
                         if goal["indicator"].startswith("provision:"))
    needed_norms = {kind: norm for kind, norm in norms.items() if kind in requested}
    scenario_graphs = replace_roads(baseline_graphs, inputs.get("roads"), selected.geometry)
    support_ids = passport.get("social_groups", [])
    all_city = set(contour_index) == set(blocks.index)
    scope = None if all_city else contour_index
    values = []
    block_inputs = {}
    for buildings, layers, graphs, raw, aggregate in [
        (before, baseline_services, baseline_graphs, passport.get("baseline_assessment", {}), None),
        (after, availability, scenario_graphs, inputs.get("assessment", {}), aggregates),
    ]:
        is_project = buildings is after
        aggregates_only = is_project and not detailed
        observations = buildings
        if recover_areas:
            observations = prepare_buildings(
                buildings.loc[buildings.block_id.isin(contour_index)], metric_crs, selected.index if is_project else (),
            )
        measures = block_quantities(observations, contour, metric_crs, aggregate, compare=is_project and detailed)
        counts_by_kind = {}
        service_totals, service_blocks, reasons = service_provision(
            buildings, layers, needed_norms, graphs.get("walk"), scope, contour_index,
            cached_totals=None if is_project else cached_totals, service_errors=service_errors,
            project_cache=project_cache if is_project else None, block_inputs=counts_by_kind,
            missing_reason="Для агрегатов нет координат проектных зданий." if aggregates_only else None,
        )
        if counts_by_kind and profile.get("generation"):
            for kind, counts in counts_by_kind.items():
                layer = layers[kind]
                local = layer.capacity.groupby(membership(layer, blocks)).agg(["size", "sum"])
                facts = counts.reindex(blocks.index, fill_value=0)
                facts["facilities"] = local["size"].reindex(blocks.index, fill_value=0)
                facts["capacity"] = local["sum"].reindex(blocks.index, fill_value=0)
                counts_by_kind[kind] = facts
        env, finance, indicators = _assessment(raw, metric_crs)
        if profile.get("generation") and "cash_flows" not in finance and "capex" in finance:
            computed = financial_metrics(finance, passport.get("finance", {}))
            if computed.get("flows"):
                finance = dict(finance, cash_flows=computed["flows"])
        support, support_blocks = support_profiles(support_model, support_ids, service_totals, service_blocks, contour_index,
                                                    reasons, raw.get("activities"), passport.get("support_limits"),
                                                    city_counts=counts_by_kind if profile.get("generation") else None)
        if counts_by_kind and profile.get("generation"):
            block_inputs["scenario" if is_project else "baseline"] = pd.concat(counts_by_kind, axis=1)
        indicators = dict(indicators)

        if "goals" not in profile.get("disabled", []):
            for kind, total in service_totals.items():
                indicators["provision:" + kind] = {
                    "value": total["supplied"] / total["demand"] if total["demand"] else None,
                    "source": "Обеспеченность по спросу", "unit": "б.р.", **total}

        def put(identifier, value, unit, source, reason=None, **extra):
            indicators[identifier] = {"value": value, "unit": unit, "source": source, "reason": reason, **extra}

        for key, column in (("population", "population"), ("floor_area", "build_floor_area"), ("fsi", "fsi")):
            definition = profile["territory_aggregation"][key]
            total = (measures.build_floor_area.sum(skipna=False) / measures.site_area.sum() if key == "fsi"
                     else measures[column].sum(skipna=False))
            value = _scalar(total)
            put(key, value, definition["unit"], definition["source"],
                "Нет обязательных данных по одному или нескольким кварталам." if value is None else None)
        if recover_areas:
            measures["non_living_area"] = measures.non_living_area.fillna(measures.build_floor_area - measures.living_area)
            areas = measures[[*QUANTITIES, "site_area"]].rename(
                columns={"build_floor_area": "floor_area"}
            )
            areas["building_count"] = buildings.groupby("block_id").size().reindex(contour_index, fill_value=0)
            if aggregates_only:
                areas.loc[selected.index, "building_count"] = float("nan")
            fields, totals = density_statistics(areas.astype(float), contour_geometry.area)
            counts = observations.groupby("block_id")[ESTIMATE_COUNTS].sum().reindex(contour_index, fill_value=0)
            fields = fields.join(counts)
            for spec in indicator_definitions:
                if spec["calculator"] != "city_extent":
                    continue
                field = spec["result_field"]
                key = field if field in {"floor_area", "fsi"} else spec["id"]
                measures[key] = fields[field]
                estimated = estimated_mask(fields, field)
                if estimated.any():
                    measures[f"{key}_estimated"] = estimated
                missing = "Недостаточно исходных данных по кварталам."
                if aggregates_only and field in {"building_count", "building_density"}:
                    missing = "Агрегаты не содержат количества проектных зданий."
                put(key, totals[field], spec["unit"], "Застройка в фиксированных кварталах",
                    missing if totals[field] is None else None,
                    is_estimated=totals[field] is not None and bool(estimated.any()))
        if profile.get("lineage"):
            put(profile["lineage"]["contour"], contour_geometry.area / 1e6, "кв.км.", "Контур задания")
        if all_city:
            unassigned = buildings.loc[~buildings.block_id.isin(contour_index), "population"].sum(skipna=False)
            recorded = indicators["population"]["value"]
            count = _scalar(recorded + unassigned) if recorded is not None else None
            indicators["population"]["value"] = count

        for definition in indicator_definitions:
            calculator = definition.get("calculator")
            types = ([definition["service"]] if calculator == "service_provision" else definition.get("services", [])
                     if calculator == "service_provision_group" else [])
            if not types or not any(kind in requested for kind in types):
                continue
            available = [service_totals[kind] for kind in types if kind in service_totals]
            complete = len(available) == len(types)
            demand = sum(entry["demand"] for entry in available)
            supplied = sum(entry["supplied"] for entry in available)
            reason = None if demand and complete else "; ".join(dict.fromkeys(
                reasons.get(kind, "Нет подтверждённых входных данных сервиса.") for kind in types if not demand or kind not in service_totals
            ))
            put(definition["id"], (supplied / demand if demand and complete else None),
                definition.get("unit") or "б.р.", "Нормативный каталог, IduEdu и ObjectNat", reason,
                demand=demand if complete else None, supplied=supplied if complete else None)
            if definition.get("group_method") == "mean_available":
                from .aggregation import mean_available
                parts = []
                for kind in types:
                    entry = service_totals.get(kind, {})
                    quantity = entry.get("demand")
                    value = entry["supplied"] / quantity if quantity else None
                    parts.append(dict(service=kind, name=definition.get("labels", {}).get(kind) or norms.get(kind, {}).get("name_ru") or kind,
                                      hidden=value is None and kind in definition.get("hide_unavailable", []),
                                      value=value, demand=quantity, within=entry.get("supplied"),
                                      minutes=norms.get(kind, {}).get("accessibility"),
                                      reason=None if value is not None else reasons.get(kind, "Нет данных типа.")))
                known = [p for p in parts if p["value"] is not None]
                for part in known:
                    part["weight"] = 1 / len(known)
                put(definition["id"], float(mean_available([p["value"] for p in known])) if known else None,
                    definition["unit"], "Среднее доступных сервисов", None if known else reason,
                    components=parts, composition=[p["service"] for p in known], is_estimated=not complete,
                    method="mean_available", basis=f"Среднее по типам ({len(known)})")
                if known:
                    measures[definition["id"]] = pd.DataFrame(
                        {p["service"]: service_blocks[p["service"]] for p in known}).mean(axis=1)
            if len(types) == 1 and types[0] in service_blocks:
                measures[definition["id"]] = service_blocks[types[0]]

        if "green_areas" in env and "green_area" not in indicators:
            green = union_all(env["green_areas"])
            area = green.intersection(contour_geometry).area
            put("green_area", area / 10000, "га", env.get("source"), area_m2=area)
            measures["green_area"] = metric_blocks.intersection(green).area / 10000
        legal = buildings
        if zoning:
            from .city_estimates import classify_zones, footprint, potential
            zones = zoning[int(is_project)].to_crs(metric_crs)
            zones = classify_zones(zones, zoning[2]) if not zones.empty else zones.assign(land_use=None)
            legal = buildings.loc[buildings.block_id.isin(contour_index)].copy()
            points = legal.to_crs(metric_crs).geometry.representative_point()
            left_ids, right_ids = zones.sindex.query(points, predicate="intersects")
            matches = pd.Series(zones.functional_zone.iloc[right_ids].values, index=legal.index.take(left_ids))
            legal["functional_zone"] = matches.loc[~matches.index.duplicated(keep=False)]
            legal["zone_class"] = legal.functional_zone.map(zoning[2])
            occupied = pd.Series(contour_index.isin(legal.block_id), index=contour_index)
            if aggregates_only:
                occupied.loc[selected.index] = measures.footprint_area.loc[selected.index].gt(0)
            _, built, free, areas = footprint(contour.to_crs(metric_crs), occupied)
            areas.update(potential(zones, built, free))
            for definition in indicator_definitions:
                number = definition.get("number")
                if number in areas:
                    entry = areas[number]
                    put(definition["id"], entry["value"], definition["unit"], entry["details"]["basis"],
                        is_estimated=True)
            if len(zoning) > 3 and zoning[3] is not None:
                from .city_estimates import pressure
                impact = pressure(contour_geometry, zones, zoning[3].to_crs(metric_crs))
                put("indicator:14", impact["value"], "%", impact["details"]["basis"], is_estimated=True)
        if profile.get("generation"):
            indicators["indicator:16"] = indicators["population"]
            for row in indicator_definitions:
                if row["id"].startswith("indicator:"):
                    indicators.setdefault(row["id"], dict(value=None, unit=row["unit"], source="Каталог показателей",
                                                          reason="Нет расчёта или прогноза для этого контура."))
        risk_state = RiskState(indicators=indicators, support=support, buildings=_legal_rows(legal, contour_index),
                               environment=env, finance=finance,
                               missing_building_blocks=set(selected.index) if aggregates_only else set())
        values.append((risk_state, measures, support_blocks, service_totals, reasons))

    left, right = values
    before_origins = before if all_city else before.loc[before.block_id.isin(contour_index)]
    after_origins = after if all_city else after.loc[after.block_id.isin(contour_index)]
    transport = _transport(before_origins, after_origins, baseline_graphs, scenario_graphs,
                           baseline_services, availability, passport, detailed)
    capitalization = land_evaluator(after, aggregates, scenario_graphs.get("walk")) if land_evaluator else None
    checks = profile.get("partial_checks")
    parks = None
    if profile.get("generation") and checks and recover_areas:
        preservation = passport.get("test_profile") == "park-preservation-1"
        areas = {} if preservation else None
        parks = park_overlap(before.loc[removed], project, baseline_services.get(checks["parks"]),
                             contour_geometry, metric_crs, per_building=areas)
        if parks is not None:
            # Compare the selected block separately from the larger assessment contour.
            area = float(union_all(selected.to_crs(metric_crs).geometry).area)
            parks.update(project_area_m2=area, project_share=parks["new_m2"] / area)
        if preservation:
            if parks is None:
                raise ValueError("Для теста нужны полигональные контуры зданий и исходных парков.")
            for row in left[0].buildings:
                row["new_park_m2"] = 0.0
            for row in right[0].buildings:
                row["new_park_m2"] = areas.get(row["id"])
    criteria = evaluate_risks(profile, passport, left[0], right[0], transport, contour_geometry,
                              is_synthetic=is_synthetic, capitalization=capitalization)
    efficiency = None
    if profile.get("generation"):
        if checks and recover_areas:
            # Partial observations must never replace a missing mandatory input in (47).
            missing = {row["id"]: row for row in criteria if row["value"] is None}
            if "social" in missing:
                group = missing["social"]
                known = [r["value"] for r in group["components"] if r["value"] is not None]
                if known:
                    group["observed_loss"] = {"maximum": max(known), "groups": len(known)}
            if "environment" in missing and not any(r["value"] is not None for r in missing["environment"]["components"]):
                missing["environment"]["parks"] = parks
            if "transport" in missing and not passport.get("transport"):
                access = walking_access(baseline_graphs.get("walk"), before_origins, baseline_services,
                                        availability, needed_norms)
                if access:
                    missing["transport"]["walk_access"] = {**access, "source": checks["walk"]}
        plan = inputs.get("assessment", {}).get("plan", {})
        targets = {str(o["id"]) for o in passport.get("target_objects", []) if o.get("type") == "service"}
        services = [item for frame in availability.values() if frame is not None
                    for item in frame.loc[frame.index.isin(targets)].to_dict("records")] if targets else []
        efficiency = evaluate_management(passport, criteria, plan, contour_geometry, metric_crs,
                                         right[0], services, is_synthetic)
        definition = profile["management"]
        efficiency.update(name=definition["name"], version=definition["version"], contour_block_ids=list(contour_index))
        for part in efficiency["components"]:
            part["name"] = definition["components"][part["id"]]
    if all("natural_areas" in state.environment for state in (left[0], right[0])):
        old, new = (union_all(state.environment["natural_areas"]).intersection(contour_geometry) for state in (left[0], right[0]))
        right[1]["land_take"] = metric_blocks.intersection(old.difference(new)).area
        left[1]["land_take"] = 0.0
    return {
        "management_efficiency": efficiency, "capitalization": capitalization, "criteria": criteria, "records": [left[0], right[0]], "measures": [left[1], right[1]],
        "support_blocks": [left[2], right[2]], "service_totals": [left[3], right[3]],
        "service_reasons": [left[4], right[4]], "transport": transport,
        "baseline_buildings": before.loc[removed] if profile.get("generation") else None,
        "project_buildings": project,
        "project_services": supplemental,
        "block_inputs": block_inputs,
        "estimated_service_area": (
            supplemental.loc[supplemental.area_estimated, ["id", "area"]].to_dict("records")
            if supplemental is not None and not supplemental.empty and supplemental.area_estimated.any() else []
        ),
        "estimated_service_capacity": (
            supplemental.loc[supplemental.capacity_estimated, ["id", "service_type", "capacity", "capacity_source"]].to_dict("records")
            if supplemental is not None and not supplemental.empty else []
        ),
        "external_service_counts": {kind: len(frame) for kind, frame in after_services.items()},
        "routing_mode": "replacement" if "roads" in inputs else "inherited",
    }
