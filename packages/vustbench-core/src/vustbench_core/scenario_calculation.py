"""Расчёт сценария на одном наборе фиксированных кварталов."""

from math import isfinite
from numbers import Real

import geopandas as gpd
import pandas as pd
from shapely import union_all

from .building_inputs import ESTIMATE_COUNTS, estimated_mask, prepare_buildings
from .city_statistics import density_statistics
from .risk import SPB_VERSION, RiskState, evaluate_risks, validate_passport
from .scenario import (
    QUANTITIES, as_frame, block_quantities, collection, combine_buildings, feature_parts, geometry,
    import_aggregates, import_buildings, import_services, number, replace_services,
)
from .scenario_network import replace_roads, travel_comparison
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
    known = {"environment", "finance", "indicators", "assignment_id", "assignment_version", "baseline_version", "is_synthetic"}
    if set(raw) - known:
        raise ValueError(f"Неизвестный раздел оценочных входов: {', '.join(sorted(set(raw) - known))}.")
    for section in ("environment", "finance", "indicators"):
        if not isinstance(raw.get(section, {}), dict):
            raise ValueError(f"{section}: ожидается объект JSON.")
    values = raw.get("indicators", {})
    for key, row in values.items():
        if not isinstance(row, dict) or _scalar(row.get("value")) is None or not row.get("unit") or not row.get("source"):
            raise ValueError(f"Показатель {key}: нужны численное значение, единица и источник.")
    return _environment(raw.get("environment", {}), metric_crs), raw.get("finance", {}), values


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


def calculate_scenario(city, selected, contour, passport, profile, support_model, norms, baseline_services,
                       baseline_graphs, inputs, indicator_definitions, *, is_synthetic, land_evaluator=None,
                       cached_totals=None, service_errors=None, zoning=None):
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
    supplemental = import_services(inputs["services"], selected, project, norms) if "services" in inputs else None
    after_services = {
        kind: replace_services(layer, supplemental.loc[supplemental.service_type.eq(kind)] if supplemental is not None else None,
                               selected, removed)
        for kind, layer in baseline_services.items() if layer is not None
    }
    availability = after_services if supplemental is not None else (baseline_services if inherit else dict.fromkeys(after_services))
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
        service_totals, service_blocks, reasons = service_provision(
            buildings, layers, needed_norms, graphs.get("walk"), scope, contour_index,
            cached_totals=None if is_project else cached_totals, service_errors=service_errors,
            missing_reason="Для агрегатов нет координат проектных зданий." if aggregates_only else None,
        )
        support, support_blocks = support_profiles(support_model, support_ids, service_totals, service_blocks, contour_index, reasons)
        env, finance, indicators = _assessment(raw, metric_crs)
        indicators = dict(indicators)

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
    criteria = evaluate_risks(profile, passport, left[0], right[0], transport, contour_geometry,
                              is_synthetic=is_synthetic, capitalization=capitalization)
    if all("natural_areas" in state.environment for state in (left[0], right[0])):
        old, new = (union_all(state.environment["natural_areas"]).intersection(contour_geometry) for state in (left[0], right[0]))
        right[1]["land_take"] = metric_blocks.intersection(old.difference(new)).area
        left[1]["land_take"] = 0.0
    return {
        "capitalization": capitalization, "criteria": criteria, "records": [left[0], right[0]], "measures": [left[1], right[1]],
        "support_blocks": [left[2], right[2]], "service_totals": [left[3], right[3]],
        "service_reasons": [left[4], right[4]], "transport": transport,
        "project_buildings": project,
        "estimated_service_capacity": (
            supplemental.loc[supplemental.capacity_estimated, ["id", "service_type", "capacity", "capacity_source"]].to_dict("records")
            if supplemental is not None and not supplemental.empty else []
        ),
        "external_service_counts": {kind: len(frame) for kind, frame in after_services.items()},
        "routing_mode": "replacement" if "roads" in inputs else "inherited",
    }
