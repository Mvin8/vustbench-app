"""Подготовка сопоставимых состояний для фиксированных кварталов."""

from math import ceil, isclose, isfinite
from numbers import Real

import geopandas as gpd
import pandas as pd
from blocksnet.analysis.indicators.density import calculate_density_indicators
from shapely import force_2d, union_all
from shapely.errors import GEOSException
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry

from .building_inputs import AREA_ALIASES, DEFAULT_FLOORS, LIVING_RATIO
from .catalog import CAPACITY_POLICY, fallback_capacity
from .demand import allocate_demand


QUANTITIES = {
    "population": "чел.",
    "footprint_area": "м²",
    "build_floor_area": "м²",
    "living_area": "м²",
    "non_living_area": "м²",
}
SCENARIO_INPUT_VERSION = "scenario-input-v2"


def collection(layer, label):
    if (not isinstance(layer, dict) or layer.get("type") != "FeatureCollection"
            or not isinstance(layer.get("features"), list)):
        raise ValueError(f"{label}: нужна коллекция GeoJSON FeatureCollection.")
    if "crs" in layer:
        raise ValueError(f"{label}: используйте GeoJSON в WGS 84 без поля crs.")
    return layer["features"]


def geometry(raw, label, kinds):
    try:
        geom = force_2d(raw if isinstance(raw, BaseGeometry) else shape(raw))
    except (AttributeError, KeyError, ValueError, TypeError, GEOSException) as error:
        raise ValueError(f"{label}: некорректная геометрия.") from error
    if geom.is_empty or not geom.is_valid or geom.geom_type not in kinds or not all(map(isfinite, geom.bounds)):
        raise ValueError(f"{label}: нужна корректная геометрия типа {', '.join(kinds)}.")
    west, south, east, north = geom.bounds
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise ValueError(f"{label}: координаты вне WGS 84.")
    return geom


def number(value, label, *, positive=False, integer=False):
    if (isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value)
            or value < 0 or (positive and value == 0) or (integer and int(value) != value)):
        raise ValueError(f"{label}: требуется {'положительное' if positive else 'неотрицательное'} "
                         f"{'целое ' if integer else ''}число.")
    return int(value) if integer else float(value)


def feature_parts(feature, position, label):
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise ValueError(f"{label} {position}: нужна запись GeoJSON Feature.")
    props = feature.get("properties")
    if not isinstance(props, dict):
        raise ValueError(f"{label} {position}: нужно заполнить properties.")
    identifier = feature.get("id", props.get("id"))
    if identifier is not None and (isinstance(identifier, bool) or not isinstance(identifier, (str, int)) or not str(identifier).strip()):
        raise ValueError(f"{label} {position}: некорректный id.")
    return (str(identifier) if identifier is not None else None), props


def membership(frame, blocks):
    if frame.empty:
        return pd.Series(index=frame.index, dtype=object)
    points = frame[["geometry"]].copy()
    points.geometry = points.representative_point()
    candidates = blocks[["geometry"]].assign(block_id=blocks.index).sort_index()
    joined = gpd.sjoin(points, candidates, how="left", predicate="intersects").sort_values("block_id")
    return joined.loc[~joined.index.duplicated(), "block_id"].reindex(frame.index)


def as_frame(rows, columns=()):
    if not rows:
        return gpd.GeoDataFrame(columns=["id", *columns, "geometry"], geometry="geometry", crs=4326).set_index("id", drop=False)
    return gpd.GeoDataFrame(rows, geometry="geometry", crs=4326).set_index("id", drop=False, verify_integrity=True)


def import_buildings(layer, blocks, metric_crs, recovery, *, recover_areas=False, generation=False):
    boundary = union_all(blocks.geometry)
    rows, seen = [], set()
    for pos, feature in enumerate(collection(layer, "Здания"), start=1):
        identifier, props = feature_parts(feature, pos, "Здание")
        generated_id = identifier is None
        identifier = identifier if not generated_id else f"project:{pos}"
        label = f"Здание {identifier}"
        if identifier in seen:
            raise ValueError(f"{label}: повтор id.")
        seen.add(identifier)
        geom = geometry(feature.get("geometry"), f"{label}, geometry", ("Polygon", "MultiPolygon", "Point"))
        if not boundary.covers(geom):
            raise ValueError(f"{label}, geometry: здание выходит за границы задания.")
        living = props.get("is_living")
        if not isinstance(living, bool):
            raise ValueError(f"{label}, is_living: нужен логический признак.")
        aliases = {}
        if recover_areas:
            props = props.copy()
            for field, alias in {**AREA_ALIASES, "population": "population_balanced"}.items():
                if props.get(field) is None and props.get(alias) is not None:
                    props[field] = props[alias]
                    aliases[field] = alias
        floors = props.get("number_of_floors")
        sources = {"id": "generated"} if generated_id else {}
        if floors is not None or not recover_areas:
            floors = number(floors, f"{label}, number_of_floors", positive=True)
            sources["number_of_floors"] = "properties." + aliases.get("number_of_floors", "number_of_floors")
        values = {}
        for field in QUANTITIES:
            raw = props.get(field)
            values[field] = number(raw, f"{label}, {field}", positive=field in ("footprint_area", "build_floor_area"),
                                   integer=field == "population") if raw is not None else None
            if raw is not None:
                sources[field] = "properties." + aliases.get(field, field)

        def fill(field, value, source):
            values[field] = value
            sources[field] = source

        foot = values["footprint_area"]
        if foot is None and geom.geom_type != "Point":
            foot = float(gpd.GeoSeries([geom], crs=4326).to_crs(metric_crs).area.iloc[0])
            fill("footprint_area", foot, f"Площадь geometry в {metric_crs}.")
        if foot is None:
            raise ValueError(f"{label}, footprint_area: для Point нужна площадь основания.")
        floor_area = values["build_floor_area"]
        if recover_areas and floor_area is None and None not in (values["living_area"], values["non_living_area"]):
            components = values["living_area"] + values["non_living_area"]
            if components > 0:
                floor_area = components
                fill("build_floor_area", floor_area, "living_area + non_living_area")
        estimated_floors = floors is None and floor_area is None
        estimated_footprint = props.get("footprint_area") is None
        estimated_floor_area = floor_area is None and (estimated_floors or estimated_footprint)
        if floors is None:
            floors = DEFAULT_FLOORS if estimated_floors else floor_area / foot
            sources["number_of_floors"] = "BlocksNet" if estimated_floors else "build_floor_area / footprint_area"
        if floor_area is None:
            floor_area = foot * floors
            fill("build_floor_area", floor_area, "footprint_area × number_of_floors")
        if floor_area < foot:
            raise ValueError(f"{label}, build_floor_area: меньше площади основания.")
        estimated_living = False
        if values["living_area"] is None:
            if not living:
                fill("living_area", 0.0, "is_living=false")
            elif (recover_areas or generation) and values["non_living_area"] is not None:
                fill("living_area", floor_area - values["non_living_area"], "build_floor_area − non_living_area")
                estimated_living = estimated_floor_area
            elif recovery.get("living_area_ratio") is not None:
                estimated_living = True
                fill("living_area", floor_area * recovery["living_area_ratio"], "Паспорт: living_area_ratio")
            elif recover_areas:
                fill("living_area", floor_area * LIVING_RATIO, "BlocksNet")
                estimated_living = True
        if values["non_living_area"] is None and values["living_area"] is not None:
            fill("non_living_area", floor_area - values["living_area"], "build_floor_area − living_area")
        for field in ("living_area", "non_living_area"):
            value = values[field]
            if value is not None and not 0 <= value <= floor_area:
                raise ValueError(f"{label}, {field}: площадь вне диапазона от нуля до build_floor_area.")
        if not living and values["living_area"] != 0:
            raise ValueError(f"{label}, living_area: в нежилом здании должна быть нулевой.")
        if all(values[field] is not None for field in ("living_area", "non_living_area")) and (
            values["living_area"] + values["non_living_area"] > floor_area + 1e-6
        ):
            raise ValueError(f"{label}, living_area/non_living_area: сумма превышает build_floor_area.")
        if generation and None not in (values["living_area"], values["non_living_area"]):
            if not isclose(values["living_area"] + values["non_living_area"], floor_area, abs_tol=1e-6):
                raise ValueError(f"{label}: сумма площадей не совпадает с build_floor_area.")
        if generation and not living and values["population"] not in (None, 0):
            raise ValueError(f"{label}, population: в нежилом здании не может быть жителей.")
        if values["population"] is None and not living:
            fill("population", 0, "is_living=false")
        elif values["population"] is None and values["living_area"] is not None and recovery.get("population_total") is None:
            norm = recovery.get("living_m2_per_person")
            if norm:
                fill("population", ceil(values["living_area"] / norm), "Паспорт: living_area / living_m2_per_person с округлением вверх")
        rows.append({**props, **values, "id": identifier, "geometry": geom, "field_sources": sources,
                     "is_living": living, "number_of_floors": floors,
                     "estimated_footprint_count": estimated_footprint, "estimated_floors_count": estimated_floors,
                     "estimated_floor_area_count": estimated_floor_area, "estimated_living_area_count": estimated_living,
                     "estimated_non_living_area_count": props.get("non_living_area") is None and
                                                        (estimated_floor_area or estimated_living)})
    if recovery.get("population_total") is not None:
        known = sum(row["population"] for row in rows if row["population"] is not None)
        remaining = recovery["population_total"] - known
        missing = [row for row in rows if row["population"] is None]
        if remaining < 0 or (not missing and remaining != 0):
            raise ValueError("population: население зданий не согласуется с итогом паспорта.")
        weights = recovery.get("population_weights", {})
        if missing and all(row["id"] in weights for row in missing):
            denominator = sum(weights[row["id"]] for row in missing)
            if denominator <= 0 and remaining:
                raise ValueError("population_weights: для распределения населения нужна положительная сумма весов.")
            population = pd.Series({row["id"]: weights[row["id"]] for row in missing})
            allocation = allocate_demand(population, remaining * 1000 / denominator if denominator else 0)
            for row in missing:
                row["population"] = int(allocation.loc[row["id"]])
                row["field_sources"]["population"] = "Паспорт: population_total, population_weights и метод наибольших остатков"
    result = as_frame(rows, QUANTITIES)
    result["population_balanced"] = result["population"]
    result["block_id"] = membership(result, blocks)
    for row in rows:
        supplied = row.get("block_id")
        if supplied is not None and str(supplied) != result.at[row["id"], "block_id"]:
            raise ValueError(f"Здание {row['id']}, block_id: не совпадает с кварталом по геометрии.")
    return result


def import_aggregates(layer, blocks):
    if (not isinstance(layer, dict) or not isinstance(layer.get("blocks"), list)
            or not isinstance(layer.get("units"), dict)):
        raise ValueError("Агрегаты: нужны массив blocks и словарь units.")
    if set(layer["units"]) - set(QUANTITIES):
        raise ValueError("Агрегаты: неизвестная величина в словаре units.")
    for field, unit in layer["units"].items():
        if unit != QUANTITIES[field]:
            raise ValueError(f"Агрегаты, {field}: ожидается единица «{QUANTITIES[field]}».")
    items = {}
    for row in layer["blocks"]:
        if not isinstance(row, dict):
            raise ValueError("Агрегаты: строка квартала должна быть объектом.")
        identifier = str(row.get("block_id", ""))
        if identifier not in blocks.index or identifier in items:
            raise ValueError(f"Агрегаты, {identifier}: квартал вне задания или повтор ID.")
        if set(row) - {"block_id", "geometry", *layer["units"]}:
            raise ValueError(f"Агрегаты, {identifier}: есть поле без объявленной единицы.")
        if "geometry" in row:
            geom = geometry(row["geometry"], f"Квартал {identifier}, geometry", ("Polygon", "MultiPolygon"))
            if not geom.equals(blocks.at[identifier, "geometry"]):
                raise ValueError(f"Квартал {identifier}, geometry: граница отличается от задания.")
        values = {
            field: number(row[field], f"Квартал {identifier}, {field}", integer=field == "population")
            if row.get(field) is not None else None
            for field in layer["units"]
        }
        floor_area, footprint = values.get("build_floor_area"), values.get("footprint_area")
        if floor_area is not None and (
            (footprint is not None and footprint > floor_area)
            or (values.get("living_area") or 0) + (values.get("non_living_area") or 0) > floor_area + 1e-6
        ):
            raise ValueError(f"Квартал {identifier}, build_floor_area: площади не согласованы.")
        items[identifier] = values
    if set(items) != set(blocks.index):
        raise ValueError(f"Агрегаты: отсутствуют кварталы {', '.join(sorted(set(blocks.index) - set(items)))}.")
    return items


def combine_buildings(baseline, blocks, selected, project):
    source = baseline.copy()
    source["block_id"] = membership(source, blocks)
    if "footprint_area" not in source and "building_area" in source:
        source["footprint_area"] = source["building_area"]
    if "build_floor_area" not in source and "floor_area" in source:
        source["build_floor_area"] = source.floor_area
    if "build_floor_area" not in source and {"footprint_area", "storeys_count"} <= set(source.columns):
        footprint = pd.to_numeric(source["footprint_area"], errors="coerce")
        floors = pd.to_numeric(source["storeys_count"], errors="coerce")
        source["build_floor_area"] = footprint.where(footprint > 0) * floors.where(floors > 0)
    outside = source.loc[~source.block_id.isin(selected.index)]
    if project is None or project.empty:
        return source, outside
    overlap = outside.index.intersection(project.index)
    if not overlap.empty:
        raise ValueError(f"Здание {overlap[0]}: id занят исходным зданием вне задания.")
    return source, gpd.GeoDataFrame(pd.concat([outside, project]), geometry="geometry", crs=4326)


def import_services(layer, selected, buildings, norms, *, strict=False, allow_zero=False):
    boundary = union_all(selected.geometry)
    rows = []
    occupied = {}
    seen = set()
    for pos, feature in enumerate(collection(layer, "Сервисы"), start=1):
        identifier, props = feature_parts(feature, pos, "Сервис")
        identifier = identifier if identifier is not None else f"project-service:{pos}"
        if identifier in seen:
            raise ValueError(f"Сервис {identifier}: повтор id.")
        seen.add(identifier)
        kind = props.get("service_type")
        if not isinstance(kind, str) or kind not in norms:
            raise ValueError(f"Сервис {identifier}, service_type: тип отсутствует в нормативном каталоге.")
        geom = geometry(feature.get("geometry"), f"Сервис {identifier}, geometry", ("Point", "Polygon", "MultiPolygon"))
        if not boundary.covers(geom):
            raise ValueError(f"Сервис {identifier}, geometry: сервис выходит за границы задания.")
        linked = props.get("building_id")
        if linked is not None and (buildings is None or str(linked) not in buildings.index):
            raise ValueError(f"Сервис {identifier}, building_id: нет проектного здания с таким id.")
        area_estimated = strict and props.get("area") is None
        if strict:
            if area_estimated and geom.geom_type != "Point":
                props = dict(props, area=float(gpd.GeoSeries([geom], crs=4326).to_crs(selected.estimate_utm_crs()).area.iloc[0]))
            area = number(props.get("area"), f"Сервис {identifier}, area", positive=True)
            if linked is not None:
                bid = str(linked)
                if not buildings.at[bid, "geometry"].covers(geom):
                    raise ValueError(f"Сервис {identifier}: геометрия вне здания {bid}.")
                occupied[bid] = occupied.get(bid, 0) + area
                available = buildings.at[bid, "non_living_area"]
                if pd.isna(available):
                    available = buildings.at[bid, "build_floor_area"]
                if occupied[bid] > available + 1e-6:
                    raise ValueError(f"Сервис {identifier}: площадь сервисов превышает нежилую площадь здания {bid}.")
                props = dict(props, building_id=bid)
        capacity = props.get("capacity")
        if capacity is not None:
            capacity = number(capacity, f"Сервис {identifier}, capacity", integer=True, positive=strict and not allow_zero)
        estimated = capacity is None
        source = "supplied"
        if estimated:
            norm = norms[kind]
            matches = set()
            if strict and linked is not None and not area_estimated:
                for unit in norm.get("units", []):
                    value = unit.get("capacity")
                    if (unit.get("build_floor_area") == area and isinstance(value, Real)
                            and not isinstance(value, bool) and value > 0 and float(value).is_integer()):
                        matches.add(int(value))
            if len(matches) == 1:
                capacity = matches.pop()
                source = "catalog:build_floor_area"
            else:
                capacity = fallback_capacity(norm)
                source = CAPACITY_POLICY
        rows.append({**props, "id": identifier, "service_type": kind, "capacity": capacity,
                     "capacity_estimated": estimated, "capacity_source": source,
                     "area_estimated": area_estimated,
                     "geometry": geom})
    result = as_frame(rows, ("service_type", "capacity", "building_id"))
    result["block_id"] = membership(result, selected)
    return result


def replace_services(baseline, project, selected, removed_ids):
    if baseline.empty:
        return baseline.copy() if project is None else project.copy()
    inside = membership(baseline, selected).notna()
    if "building_id" in baseline:
        inside |= baseline["building_id"].astype(str).isin(removed_ids)
    outside = baseline.loc[~inside]
    if project is None or project.empty:
        return outside.copy()
    overlap = outside.index.intersection(project.index)
    if not overlap.empty:
        raise ValueError(f"Сервис {overlap[0]}: id занят исходным сервисом вне задания.")
    return gpd.GeoDataFrame(pd.concat([outside, project]), geometry="geometry", crs=4326)


def block_quantities(buildings, blocks, metric_crs, aggregates=None, compare=False):
    areas = blocks.to_crs(metric_crs).area
    measures = pd.DataFrame(index=blocks.index)
    for field in QUANTITIES:
        raw = pd.to_numeric(buildings.get(field, pd.Series(index=buildings.index, dtype=float)), errors="coerce")
        raw = raw.where(raw.ge(0) & raw.map(lambda value: pd.notna(value) and isfinite(value)))
        groups = raw.groupby(buildings.block_id)
        sums = groups.sum().where(groups.count() == groups.size()).reindex(blocks.index)
        measures[field] = sums.where(blocks.index.isin(groups.size().index), 0.0)
    for identifier, values in (aggregates or {}).items():
        if not compare:
            measures.loc[identifier, :] = pd.NA
        for field, supplied in values.items():
            built = measures.at[identifier, field]
            if compare and pd.notna(built) and supplied is not None and not isclose(built, supplied, rel_tol=1e-6, abs_tol=1e-6):
                raise ValueError(f"Квартал {identifier}, {field}: агрегат {supplied} противоречит итогу по зданиям {built}.")
            if supplied is not None:
                measures.at[identifier, field] = supplied
    fsi = measures.build_floor_area.div(areas)
    inputs = measures.assign(site_area=areas).dropna(subset=list(QUANTITIES)[1:])
    if not inputs.empty:
        fsi.loc[inputs.index] = calculate_density_indicators(inputs.reset_index(drop=True))["fsi"].to_numpy()
    return measures.assign(site_area=areas, fsi=fsi)


def replace_zones(original, selected, layer, rules):
    """Replace all zoning in the selected blocks, preserving the outside fragments."""
    if layer is None:
        return original
    features = collection(layer, "Функциональные зоны")
    if layer.get("replacement") != "full" or (not features and layer.get("empty") is not True):
        raise ValueError("Для зон нужна полная замена. Для очистки укажите empty=true.")
    if features and layer.get("empty"):
        raise ValueError("Явная очистка несовместима с непустым слоем.")
    area = union_all(selected.to_crs(4326).geometry)
    grouped = {}
    seen = set()
    for pos, feature in enumerate(features):
        identifier, props = feature_parts(feature, pos, "Зона")
        code = props.get("functional_zone")
        if not isinstance(code, str) or code not in rules:
            raise ValueError(f"Неизвестный код функциональной зоны {code}.")
        if identifier is not None and identifier in seen:
            raise ValueError(f"Повтор ID зоны {identifier}.")
        seen.add(identifier)
        part = geometry(feature.get("geometry"), "Зона", ("Polygon", "MultiPolygon")).intersection(area)
        if part.area <= 0:
            raise ValueError("Зона не пересекает выданные кварталы.")
        grouped.setdefault(code, []).append(part)
    replacements = []
    filled = union_all([])
    for code, pieces in grouped.items():
        merged = union_all(pieces)
        if merged.intersection(filled).area > 0:
            raise ValueError("Конфликт кодов функциональных зон.")
        filled = filled.union(merged)
        replacements.append(dict(geometry=merged, functional_zone=code))
    if features and area.difference(filled).area > area.area * 1e-10:
        raise ValueError("Пропуск в покрытии кварталов зонами.")
    before = original[["functional_zone", "geometry"]].to_crs(4326).copy()
    before.geometry = before.geometry.difference(area)
    result = pd.concat([before.loc[~before.geometry.is_empty], pd.DataFrame(replacements)], ignore_index=True)
    return gpd.GeoDataFrame(result, geometry="geometry", crs=4326)
