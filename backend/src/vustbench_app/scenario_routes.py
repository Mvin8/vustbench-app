"""Паспорта заданий, отдельные файлы сценариев и неизменяемые результаты."""

from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import re
from threading import RLock
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
import geopandas as gpd
from iduedu.graph.io import read_urban_graph
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
from shapely import union_all
from shapely.geometry import mapping
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from vustbench_core.building_inputs import BLOCK_STATISTICS_VERSION
from vustbench_core.catalog import read_catalog
from vustbench_core.datasets import fingerprint, load_city, read_geometry
from vustbench_core.risk import spb_profile, SPB_VERSION
from vustbench_core.indicator_links import annotate, validate_links, resolve_reference
from vustbench_core.scenario import SCENARIO_INPUT_VERSION, replace_zones
from vustbench_core.scenario_calculation import calculate_scenario, validate_assignment
from vustbench_core.scenario_network import NETWORK_VERSION

from . import scenario_demo, land
from .datasets import DatasetStore
from .indicators import IndicatorStore, provision_services
from .scenario_baseline import cached_provision, load_baseline_services
from .runs import RunStore
from .settings import Settings
from .workspaces import MAX_UPLOAD_BYTES, Workspaces, _json, _save

ROLES = ("buildings", "aggregates", "services", "roads", "assessment", "zones")
HASH_ID = re.compile(r"[0-9a-f]{64}")
VERSIONS = {name: version(name) for name in ("vustbench-app", "vustbench-core", "blocksnet", "iduedu", "objectnat", "geopandas", "shapely")}


def _hash(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _file_signature(path):
    stat = path.stat()
    return (path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=256)
def _file_digest(signature):
    return fingerprint([signature[0]])


@lru_cache(maxsize=2)
def _city_snapshot(buildings, blocks, territory):
    return load_city(buildings[0].parent)


@lru_cache(maxsize=3)
def _graph_snapshot(signature):
    return read_urban_graph(signature[0])


def _geojson(frame):
    return json.loads(frame.to_json(drop_id=True, na="null"))


def _identifier(value):
    if not HASH_ID.fullmatch(value):
        raise FileNotFoundError(value)
    return value


def _strict_json(raw):
    def invalid(value):
        raise ValueError(f"Недопустимое числовое значение {value}.")

    result = json.loads(raw.decode("utf-8-sig"), parse_constant=invalid)
    if not isinstance(result, dict):
        raise ValueError("Ожидается объект JSON.")
    return result


@dataclass(frozen=True)
class Baseline:
    identifier: str
    settings: Settings
    name: str | None = None

    @property
    def synthetic(self):
        return self.identifier == "demo"

    def demo(self):
        return _demo_snapshot(_file_signature(self.settings.data_dir / "blocks.geojson"))

    def blocks(self):
        if self.synthetic:
            return self.demo()[0].blocks
        return _source_blocks(_file_signature(self.settings.data_dir / "blocks.geojson"))

    def city(self):
        if self.synthetic:
            return self.demo()[0]
        data = self.settings.data_dir
        territory = data / "territory.json"
        return _city_snapshot(_file_signature(data / "buildings.geojson"), _file_signature(data / "blocks.geojson"),
                              _file_signature(territory) if territory.is_file() else None)

    def inputs(self):
        if self.synthetic:
            signature = _file_signature(self.settings.data_dir / "blocks.geojson")
            return {"synthetic": scenario_demo.VERSION, "blocks.geojson": _file_digest(signature)}
        source = self.settings.data_dir
        inputs = {name: source / name for name in (
            "blocks.geojson", "buildings.geojson", "territory.json", "bn_service_types.json",
            "scenario_passport.json", "assessment.json", "functional_zones.geojson", "land_use_rules.json",
        )}
        inputs.update({f"services/{path.name}": path for path in (source / "services").glob("*.geojson")})
        inputs.update({f"graph:{mode}": path for mode, path in self.graph_paths().items()})
        hashes = {name: _file_digest(_file_signature(path)) for name, path in sorted(inputs.items()) if path.is_file()}
        if self.identifier == "city":
            hashes["building_recovery"] = BLOCK_STATISTICS_VERSION
            hashes.update({f"land:{k}": value for k, value in land.scenario_inputs(self.settings, self.blocks()).items()})
        return hashes

    def graph_paths(self):
        data = self.settings.data_dir
        configured = self.settings.graph_path
        return {"walk": configured or data / "walk.urbangraph", "car": data / "car.urbangraph"}

    def graphs(self):
        if self.synthetic:
            signature = _file_signature(self.settings.data_dir / "blocks.geojson")
            return {mode: _demo_graph(signature, mode) for mode in ("walk", "car")}
        return {mode: _graph_snapshot(_file_signature(path)) for mode, path in self.graph_paths().items() if path.is_file()}

    def profile_inputs(self, default_support):
        if self.synthetic:
            _, passport, support, norms, _, _ = self.demo()
            return dict(passport), support, norms
        source = self.settings.data_dir
        support_path = self.settings.configuration("social_support.json")
        support = _json(support_path) if support_path.is_file() else default_support
        path = source / "scenario_passport.json"
        passport = _json(path) if path.is_file() else {"source": "Подготовленные входы исходной территории"}
        if not isinstance(passport, dict):
            raise ValueError("Паспорт сценария должен быть объектом JSON.")
        norms = {row["name"]: row for row in read_catalog(source)} if (source / "bn_service_types.json").is_file() else {}
        passport.setdefault("social_groups", [row["id"] for row in support["nodes"] if row["operation"] == "k_sd"])
        if self.identifier == "city" and "service_types" not in passport:
            definitions = IndicatorStore(self.settings, None, None).definitions()
            used = {name for row in definitions for name in provision_services(row)}
            used.update(node["service"] for node in support["nodes"] if node["operation"] == "service")
            passport["service_types"] = sorted(used.intersection(norms))
        passport.setdefault("service_types", list(norms))
        raw_assessment = source / "assessment.json"
        if raw_assessment.is_file() and "baseline_assessment" not in passport:
            environment = _json(raw_assessment)
            passport["baseline_assessment"] = {"environment": {**environment, "source": "data/assessment.json"}}
        return passport, support, norms


@lru_cache(maxsize=3)
def _source_blocks(signature):
    frame = read_geometry(signature[0], "block")
    collections = frame.geom_type.eq("GeometryCollection")
    for key, geom in frame.loc[collections, "geometry"].items():
        frame.at[key, "geometry"] = union_all([part for part in geom.geoms if part.geom_type in {"Polygon", "MultiPolygon"}])
    return frame.loc[frame.geom_type.isin({"Polygon", "MultiPolygon"})]


@lru_cache(maxsize=2)
def _demo_snapshot(signature):
    return scenario_demo.example(_source_blocks(signature))


@lru_cache(maxsize=4)
def _demo_graph(signature, mode):
    return scenario_demo.baseline_graph(mode, _source_blocks(signature))


def _block_selection(blocks, block_ids):
    bad = sorted(set(block_ids) - set(blocks.index))
    if bad:
        raise ValueError(f"Кварталы отсутствуют в исходной территории: {', '.join(bad)}.")
    selected = blocks.loc[block_ids, ["id", "geometry"]]
    if not selected.geom_type.isin({"Polygon", "MultiPolygon"}).all():
        raise ValueError("Выбранные кварталы должны иметь полигональную геометрию.")
    return selected


def _comparison(before, after):
    return {"baseline": before, "scenario": after, "delta": after - before if before is not None and after is not None else None}


def _estimated(before, after):
    return {"baseline": bool(before), "scenario": bool(after), "delta": bool(before or after)}


def _optional_number(value):
    return float(value) if pd.notna(value) else None


def _statistics(result, blocks, definitions, profile):
    base, project = result["records"]
    baseline, scenario = result["measures"]
    before_support, after_support = result["support_blocks"]
    definitions = {row["id"]: row for row in definitions}
    population = next((row for row in definitions.values() if row.get("result_field") == "population"), {})
    definitions["population"] = population
    for field in ("floor_area", "fsi"):
        if f"blocks:{field}" in definitions:
            definitions[field] = definitions[f"blocks:{field}"]
    names = {"population": "Численность населения", "floor_area": "Поэтажная площадь",
             "fsi": "Коэффициент интенсивности застройки (FSI)", "green_area": "Площадь природных территорий"}
    block_columns = {"floor_area": "build_floor_area"}
    layers, block_layers, indicators = [], {}, []

    def add_layer(identifier, name, unit, columns, bounds=None, metadata=None):
        rows = {str(key): _comparison(_optional_number(columns[0].loc[key]), _optional_number(columns[1].loc[key]))
                for key in blocks.index}
        numbers = [value for row in rows.values() for value in (row["baseline"], row["scenario"]) if value is not None]
        if not numbers:
            return None
        spread = max((abs(row["delta"]) for row in rows.values() if row["delta"] is not None), default=0) or 1
        lower, upper = bounds or (min(0, min(numbers)), max(0, max(numbers)))
        layers.append({"id": identifier, "name": name, "unit": unit, "range": [lower, upper if upper > lower else lower + 1],
                       "delta_range": [-spread, spread], **(metadata or {})})
        block_layers[identifier] = rows
        return identifier

    keys = dict.fromkeys([*base.indicators, *project.indicators])
    for key in keys:
        left = base.indicators.get(key, {})
        right = project.indicators.get(key, {})
        definition = definitions.get(key, {})
        name = definition.get("name", names.get(key, key))
        unit = right.get("unit") or left.get("unit") or ""
        column = block_columns.get(key, key)
        views = definition.get("map", {})
        meta = {field: definition[field] for field in ("number", "groups", "precision") if field in definition}
        layer_id = None
        if column in baseline or column in scenario:
            empty = pd.Series(index=blocks.index, dtype=float)
            layer_id = add_layer(key, name, unit, (baseline.get(column, empty), scenario.get(column, empty)),
                                 views.get("range"), {**({"colors": views["colors"]} if "colors" in views else {}),
                                                      **({"precision": meta["precision"]} if "precision" in meta else {})})
        flag = f"{key}_estimated"
        if layer_id and (flag in baseline or flag in scenario):
            default = pd.Series(False, index=blocks.index)
            left_flags, right_flags = baseline.get(flag, default), scenario.get(flag, default)
            for block_id in blocks.index:
                row = block_layers[layer_id][str(block_id)]
                row["estimated"] = _estimated(left_flags.at[block_id], right_flags.at[block_id])
        if left.get("is_estimated") or right.get("is_estimated"):
            meta["estimated"] = _estimated(left.get("is_estimated"), right.get("is_estimated"))
        mismatch = left.get("composition") != right.get("composition") or left.get("unit") != right.get("unit")
        comparison = _comparison(left.get("value"), right.get("value"))
        if mismatch:
            comparison["delta"] = None
            if layer_id:
                for block in block_layers[layer_id].values():
                    block["delta"] = None
        indicators.append({"id": key, "name": name, "unit": unit, **meta, "layer_id": layer_id,
                           **comparison,
                           "reason": "Несопоставимые единицы или состав." if mismatch else right.get("reason") or left.get("reason"),
                           "source": {"baseline": left, "scenario": right},
                           "definition": profile["territory_aggregation"].get(key, definition)})

    by_indicator = {row["id"]: row for row in indicators}
    for group in result["criteria"]:
        if group["id"] == "social":
            for row in group["components"]:
                identifier = row["id"]
                sides = [
                    pd.Series({key: support[key].get(identifier, {}).get("value") for key in blocks.index}, dtype=float)
                    for support in (before_support, after_support)
                ]
                row["layer_id"] = add_layer(identifier, row["name"], "б.р.", sides, (0, 1))
            group["layer_id"] = next((row["layer_id"] for row in group["components"] if row.get("layer_id")), None)
        elif group["id"] == "environment" and "land_take" in baseline:
            for row in group["components"]:
                if row["id"] == "land_take":
                    row["layer_id"] = add_layer("land_take", "Площадь новой утраты", "м²",
                                                (baseline["land_take"], scenario["land_take"]))
                    group["layer_id"] = row["layer_id"]
        elif group["id"] == "goals":
            for row in group["components"]:
                metric = row.get("indicator")
                row["layer_id"] = by_indicator.get(metric, {}).get("layer_id")
            group["layer_id"] = next((row["layer_id"] for row in group["components"] if row.get("layer_id")), None)
    return indicators, layers, block_layers


class ScenarioStore:
    def __init__(self, settings: Settings, workspaces: Workspaces):
        self.settings = settings
        self.workspaces = workspaces
        self.root = settings.artifacts_dir / "scenarios"
        self.lock = RLock()

    def baseline(self, identifier):
        if identifier in {"demo", "city"}:
            return Baseline(identifier, self.settings)
        try:
            state = self.workspaces.read(identifier)
        except ValueError as error:
            raise FileNotFoundError(identifier) from error
        if state.get("status") != "completed" or state.get("kind") != "territory":
            raise FileNotFoundError(identifier)
        return Baseline(identifier, self.workspaces.sources(identifier), state.get("name"))

    def baselines(self):
        items = []
        ids = ["city", "demo", *(path.parent.name for path in sorted(self.workspaces.base.glob("*/workspace.json")))]
        for identifier in ids:
            try:
                base = self.baseline(identifier)
                if not base.synthetic and not (base.settings.data_dir / "buildings.geojson").is_file():
                    continue
                bounds = list(base.blocks().total_bounds)
            except (FileNotFoundError, ValueError):
                continue
            items.append({"id": identifier, "name": (scenario_demo.NAME if base.synthetic else base.name or "Санкт-Петербург"),
                          "is_synthetic": base.synthetic, "bounds": bounds,
                          **({"example_block_ids": [base.demo()[1]["contour_block_ids"][0]]} if base.synthetic else {})})
        return {"items": items}

    def block_view(self, identifier, bbox, zoom):
        base = self.baseline(identifier)
        return DatasetStore(self.settings, RunStore(self.settings.artifacts_dir)).frame_collection(base.blocks(), "blocks", bbox, zoom)

    def read_assignment(self, identifier):
        return _json(self.root / "assignments" / _identifier(identifier) / "passport.json")

    def profile_definition(self):
        return _json(self.settings.configuration("scenario_risk.json"))

    def create_assignment(self, baseline_id, block_ids):
        base = self.baseline(baseline_id)
        signatures = base.inputs()
        blocks = base.blocks()
        selected = _block_selection(blocks, sorted(block_ids))
        default_support = _json(self.settings.configuration("social_support.json"))
        passport, support, norms = base.profile_inputs(default_support)
        profile = self.profile_definition()
        if baseline_id == "city" and "land:config" in signatures:
            profile = spb_profile(profile)
        ids = passport.get("contour_block_ids")
        if ids is None:
            rows = blocks.sindex.query(union_all(selected.geometry), predicate="intersects")
            ids = sorted(blocks.iloc[rows].index)
        if (not isinstance(ids, list) or any(not isinstance(identifier, str) for identifier in ids)
                or not set(selected.index) <= set(ids) or len(set(ids)) != len(ids)):
            raise ValueError("Контур оценки должен включать все выданные кварталы и уникальные ID.")
        contour = _block_selection(blocks, ids)
        validate_assignment(profile, passport, contour.index, support)
        kinds = passport["service_types"]
        if not isinstance(kinds, list) or any(not isinstance(kind, str) or kind not in norms for kind in kinds):
            raise ValueError("Паспорт: service_types должен содержать известные типы из каталога.")
        baseline_version = _hash(signatures)
        inputs = {
            "schema_version": SCENARIO_INPUT_VERSION, "baseline_id": baseline_id, "baseline_version": baseline_version,
            "is_synthetic": base.synthetic or passport.get("is_synthetic") is True, "blocks": _geojson(selected),
            "quarter_geometry_source": "data/blocks.geojson", "contour": mapping(union_all(contour.geometry)),
            "block_ids": list(selected.index), "contour_block_ids": list(contour.index),
            "method_version": profile["version"], "support_version": support["model_version"],
            "network_version": NETWORK_VERSION, "passport": passport, "input_hashes": signatures,
        }
        definition_store = IndicatorStore(self.settings, None, None)
        definitions = definition_store.definitions()
        if profile["version"] == SPB_VERSION:
            definitions.extend(definition_store.block_definitions())
        models = {"risk": profile, "support": support, "norms": norms, "indicators": definitions}
        if profile.get("lineage"):
            models["calculations"] = _json(self.settings.configuration("indicators.json"))["calculations"]
            validate_links(passport, definitions, models["calculations"])
            inputs["links_version"] = profile["lineage"]["version"]
        revision = _hash({"assignment": inputs, "models": models})
        folder = self.root / "assignments" / revision
        assignment = {**inputs, "id": revision, "version": revision}
        with self.lock:
            folder.mkdir(parents=True, exist_ok=True)
            if not (folder / "passport.json").is_file():
                _save(folder / "models.json", models)
                _save(folder / "passport.json", assignment)
        return assignment

    def result_file(self, identifier):
        path = self.root / "runs" / _identifier(identifier) / "result.json"
        if not path.is_file():
            raise FileNotFoundError(identifier)
        return path

    def calculate(self, assignment_id, assignment_version, name, uploaded):
        assignment = self.read_assignment(assignment_id)
        if assignment["version"] != assignment_version:
            raise ValueError("Версия задания не совпадает с версией паспорта.")
        parts = {}
        for role, raw in uploaded.items():
            try:
                data = _strict_json(raw)
                for key in ("assignment_id", "assignment_version", "baseline_version"):
                    expected = assignment["id" if key == "assignment_id" else "version" if key == "assignment_version" else key]
                    if key in data and data[key] != expected:
                        raise ValueError(f"{key} не совпадает с паспортом.")
            except (ValueError, UnicodeError) as error:
                raise ValueError(f"Файл «{role}»: {error}") from error
            parts[role] = data
        if not set(parts) & {"buildings", "aggregates", "zones"}:
            raise ValueError("Приложите застройку, квартальные агрегаты или функциональные зоны.")
        base = self.baseline(assignment["baseline_id"])
        if _hash(base.inputs()) != assignment["baseline_version"]:
            raise ValueError("Исходные данные задания изменились. Сформируйте новый паспорт.")
        name = (name or "").strip() or "Сценарий"
        input_hashes = {role: hashlib.sha256(raw).hexdigest() for role, raw in uploaded.items()}
        computation = {"assignment": assignment_version, "inputs": input_hashes,
                       "network": NETWORK_VERSION, "schema": SCENARIO_INPUT_VERSION, "versions": VERSIONS,
                       "calculation_revision": "indicator-scenario-2"}
        scenario_version = _hash(computation)
        run_id = _hash({"scenario_version": scenario_version, "name": name})
        target = self.root / "runs" / run_id
        with self.lock:
            if (target / "result.json").is_file():
                return _json(target / "result.json")
            models = _json(self.root / "assignments" / assignment_id / "models.json")
            if models["risk"].get("lineage"):
                for assessment in (assignment["passport"].get("baseline_assessment", {}), parts.get("assessment", {})):
                    external = assessment.get("indicators", {})
                    resolved = {}
                    for ref, row in external.items():
                        key = resolve_reference(ref, models["indicators"])
                        if key in resolved or key not in models["calculations"]:
                            raise ValueError(f"Повтор или неизвестный ID {ref}.")
                        if not isinstance(row, dict) or row.get("unit") != models["calculations"][key]["unit"]:
                            raise ValueError(f"Некорректная единица {ref}.")
                        resolved[key] = row
                    if external:
                        assessment["indicators"] = resolved
            city = replace(base.city(), blocks=base.blocks())
            selected = _block_selection(city.blocks, assignment["block_ids"])
            contour = _block_selection(city.blocks, assignment["contour_block_ids"])
            specs = assignment["passport"]
            roles = {
                role: ("missing" if role not in parts else "empty"
                       if parts[role].get("features") == [] else "provided") for role in ROLES
            }
            requested = set(specs.get("service_types", []))
            if "goals" not in models["risk"].get("disabled", []):
                requested.update(goal["indicator"].split(":", 1)[1] for goal in specs.get("goals", [])
                                 if goal["indicator"].startswith("provision:"))
            requested.update(kind for mode in specs.get("transport", {}).values() for kind in mode.get("target_types", []))
            is_synthetic = assignment["is_synthetic"] or any(data.get("is_synthetic") is True for data in parts.values())

            zoning = None
            source = base.settings.data_dir
            has_zoning = not base.synthetic and all((source / f).is_file() for f in
                                                    ("land_use_rules.json", "functional_zones.geojson"))
            if "zones" in parts and not has_zoning:
                raise ValueError("Для замены зон нужны исходные зоны и справочник кодов.")
            if has_zoning:
                rules = _json(source / "land_use_rules.json")
                existing = read_geometry(source / "functional_zones.geojson", "zone")
                revised = replace_zones(existing, selected, parts.get("zones"), rules)
                waste = source / "services/landfill.geojson"
                zoning = existing, revised, rules, read_geometry(waste, "waste") if waste.is_file() else None

            def land_evaluator(buildings, aggregates, walk):
                return land.project_land(base, selected, buildings, aggregates, walk,
                                         scenario_version if "roads" in parts else None, **({"zones": zoning[1]} if zoning else {}))

            with_land = assignment["method_version"] == SPB_VERSION
            services, errors = ((base.demo()[4], {}) if base.synthetic else
                                load_baseline_services(base.settings, models["norms"], requested))
            cached = cached_provision(base.settings) if base.identifier == "city" and not assignment["is_synthetic"] else None
            evaluation = calculate_scenario(
                city, selected, contour, specs, models["risk"], models["support"], models["norms"],
                services, base.graphs(), parts, models["indicators"],
                cached_totals=cached, service_errors=errors, zoning=zoning,
                is_synthetic=is_synthetic, land_evaluator=land_evaluator if with_land else None,
            )
            indicators, layers, block_layers = _statistics(evaluation, contour, models["indicators"], models["risk"])
            if with_land:
                land.append_land_layers(land.configuration(self.settings), evaluation, indicators, layers, block_layers)
            project = evaluation["project_buildings"]
            output = {
                "schema_version": SCENARIO_INPUT_VERSION, "id": run_id, "name": name, "is_synthetic": is_synthetic,
                "assignment_id": assignment_id, "assignment_version": assignment_version,
                "baseline_id": base.identifier, "baseline_version": assignment["baseline_version"],
                "scenario_version": scenario_version, "method_version": assignment["method_version"],
                "support_version": assignment["support_version"], "network_version": NETWORK_VERSION, "versions": VERSIONS,
                "input_hashes": input_hashes, "baseline_input_hashes": assignment["input_hashes"],
                "passport": assignment, "layers": layers, "block_layers": block_layers, "blocks": _geojson(contour),
                "city": {**city.metadata, "bounds": list(contour.total_bounds)},
                "criteria": evaluation["criteria"], "indicators": indicators, "layer_status": roles,
                "routing_mode": evaluation["routing_mode"], "transport": evaluation["transport"],
                "service_totals": dict(zip(("baseline", "scenario"), evaluation["service_totals"])),
                "service_reasons": dict(zip(("baseline", "scenario"), evaluation["service_reasons"])),
                "retained_service_counts": evaluation["external_service_counts"],
                "building_field_sources": (project["field_sources"].to_dict() if project is not None and "field_sources" in project else {}),
                "estimated_service_capacity": evaluation["estimated_service_capacity"],
                "service_norms": {
                    kind: {"demand_per_1000": norm.get("demand"), "threshold_minutes": norm.get("accessibility"),
                           "source": norm.get("source") or "data/bn_service_types.json"}
                    for kind, norm in models["norms"].items() if kind in requested
                },
                "block_support": dict(zip(("baseline", "scenario"), evaluation["support_blocks"])),
            }
            if with_land:
                values = evaluation["capitalization"]
                output["capitalization"] = values
                output["land_blocks"] = _geojson(city.blocks.loc[values["zone_ids"], ["id", "geometry"]])
            if models["risk"].get("lineage"):
                output["lineage"] = annotate(output, models)
            if _hash(base.inputs()) != assignment["baseline_version"]:
                raise ValueError("Исходные данные изменились во время расчёта. Сформируйте новый паспорт.")
            target.mkdir(parents=True, exist_ok=True)
            _save(target / "inputs.json", parts)
            _save(target / "result.json", output)
            return output

    def layer(self, identifier, metric, state, bbox, zoom):
        result = _json(self.result_file(identifier))
        metrics = result["block_layers"]
        if metric not in metrics:
            raise FileNotFoundError(metric)
        rows = metrics[metric]
        geometry = result["land_blocks"] if "land_blocks" in result and metric in land.LAND_LAYERS else result["blocks"]
        frame = gpd.GeoDataFrame.from_features(geometry, crs=4326)
        frame["value"] = frame["id"].map(lambda key: rows[key][state])
        frame["is_estimated"] = frame.value.notna() & frame.id.map(
            lambda key: rows[key].get("estimated", {}).get(state, False)
        )
        response = DatasetStore(self.settings, RunStore(self.settings.artifacts_dir)).frame_collection(
            frame, "blocks", bbox, zoom, "value", extra_fields=["is_estimated"]
        )
        response["metadata"]["is_synthetic"] = result["is_synthetic"]
        return response


class AssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_id: str = Field(min_length=1, max_length=64)
    block_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(min_length=1)


def attach_scenario_routes(app: FastAPI, settings: Settings, workspaces: Workspaces, parse_bbox):
    store = ScenarioStore(settings, workspaces)
    app.state.scenarios = store

    def resolve(operation, *args):
        try:
            return operation(*args)
        except FileNotFoundError as error:
            raise HTTPException(404, "Задание, исходная территория или слой не найдены.") from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/risk-profile", tags=["scenarios"])
    def risk_profile():
        profile = resolve(store.profile_definition)
        if land.applies_to_city(settings):
            profile = spb_profile(profile)
        criteria = [{
            "id": identifier, "name": group["name"], "unit": profile["unit"], "scale": profile["scale"],
            "value": None, "status": "disabled" if identifier in profile.get("disabled", []) else "missing", "components": [],
        } for identifier, group in profile["groups"].items()]
        return {"criteria": criteria, "method_version": profile["version"]}

    @app.get("/api/scenario-baselines", tags=["scenarios"])
    def baselines():
        return resolve(store.baselines)

    @app.get("/api/scenario-baselines/{identifier}/blocks", tags=["scenarios"])
    def blocks(identifier: str, bbox: str | None = None, zoom: Annotated[float, Query(ge=0, le=22)] = 12):
        return resolve(store.block_view, identifier, parse_bbox(bbox), zoom)

    @app.get("/api/scenario-baselines/demo/example/{role}", tags=["scenarios"])
    def example_file(role: Literal["buildings", "aggregates", "services", "roads", "assessment"]):
        return resolve(lambda: store.baseline("demo").demo()[-1][role])

    @app.post("/api/scenario-assignments", status_code=201, tags=["scenarios"])
    def create_assignment(body: AssignmentRequest):
        if len(set(body.block_ids)) != len(body.block_ids):
            raise HTTPException(422, "В задании повторяются ID кварталов.")
        return resolve(store.create_assignment, body.baseline_id, body.block_ids)

    @app.get("/api/scenario-assignments/{identifier}", tags=["scenarios"])
    def assignment(identifier: str, download: bool = False):
        item = resolve(store.read_assignment, identifier)
        if download:
            return FileResponse(store.root / "assignments" / identifier / "passport.json",
                                media_type="application/json", filename=f"vustbench-assignment-{identifier}.json")
        return item

    @app.post("/api/scenarios", status_code=201, tags=["scenarios"])
    async def create_scenario(request: Request):
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type != "multipart/form-data":
            raise HTTPException(415, "Файлы сценария передаются через multipart/form-data.")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError as error:
            raise HTTPException(422, "Некорректный размер запроса.") from error
        if length > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Размер файлов превышает 512 МБ.")
        async with request.form(max_files=len(ROLES), max_fields=3, max_part_size=4096) as form:
            uploaded, fields, size = {}, {}, 0
            for key, value in form.multi_items():
                if key in ROLES and isinstance(value, UploadFile) and key not in uploaded:
                    size += value.size or 0
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(413, "Размер файлов превышает 512 МБ.")
                    uploaded[key] = await value.read()
                elif key in {"assignment_id", "assignment_version", "name"} and isinstance(value, str) and key not in fields:
                    fields[key] = value
                else:
                    raise HTTPException(422, f"Неверное или повторяющееся поле «{key}».")
            if not fields.get("assignment_id") or not fields.get("assignment_version") or len(fields.get("name", "")) > 100:
                raise HTTPException(422, "Нужны ID и версия задания. Название может содержать до 100 символов.")
        return await run_in_threadpool(resolve, store.calculate, fields["assignment_id"], fields["assignment_version"],
                                       fields.get("name"), uploaded)

    @app.get("/api/scenarios/{identifier}", tags=["scenarios"])
    def result(identifier: str, download: bool = False):
        path = resolve(store.result_file, identifier)
        if download:
            return FileResponse(path, media_type="application/json", filename=f"vustbench-{identifier}.json")
        return FileResponse(path, media_type="application/json")

    @app.get("/api/scenarios/{identifier}/layers/blocks", tags=["scenarios"])
    def layer(identifier: str, metric: str, state: Literal["baseline", "scenario", "delta"] = "scenario",
              bbox: str | None = None, zoom: Annotated[float, Query(ge=0, le=22)] = 12):
        return resolve(store.layer, identifier, metric, state, parse_bbox(bbox), zoom)
