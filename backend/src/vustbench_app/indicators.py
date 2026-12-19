"""File-defined indicators and their saved results, independent of the UI."""

import hashlib
import json
import math
import re
from functools import cached_property
from pathlib import Path
from typing import Any

from vustbench_core.scenario_provision import METHOD as PROVISION_METHOD
from vustbench_core.building_inputs import BLOCK_STATISTICS_VERSION
from vustbench_core.datasets import fingerprint
from vustbench_core.aggregation import mean_available, provision_ratios

from .datasets import DatasetStore
from .runs import RunStore
from .settings import Settings


IDENTIFIER = re.compile(r"^[a-z][a-z0-9_:-]*$")
LAYERS = {"buildings", "blocks", "services"}
SERVICE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def provision_services(definition: dict) -> list[str]:
    calculator = definition["calculator"]
    if calculator == "service_provision":
        return [definition["service"]]
    if calculator == "service_provision_group":
        return definition["services"]
    return []


class IndicatorStore:
    def __init__(
        self, settings: Settings, datasets: DatasetStore, runs: RunStore,
        synthetic: "IndicatorStore | None" = None,
    ):
        self.settings, self.datasets, self.runs = settings, datasets, runs
        self.synthetic = None if synthetic is not None and self.city_only else synthetic
        self._base_hash = None
        self._input_signature = None
        self._versions: dict[str, str] = {}
        self._graph_signature = None
        self._graph_hash = None
        self._file_versions = {}

    @cached_property
    def city_only(self) -> bool:
        # A ZIP workspace can explicitly provide its own statistical supplement.
        if self.settings.synthetic_data_dir and (self.settings.data_dir.parent / "workspace.json").is_file():
            return False
        path = self.settings.configuration("indicators.json")
        return path.is_file() and json.loads(path.read_text(encoding="utf-8-sig")).get("city_only") is True

    @cached_property
    def profile(self) -> dict:
        if not self.city_only or (self.settings.data_dir.parent / "workspace.json").is_file():
            return {}
        path = self.settings.configuration("indicators.json")
        profile = json.loads(path.read_text(encoding="utf-8-sig")).get("city_profile", {})
        if profile and (profile.get("version") != "city-estimates-1" or profile.get("group_method") != "mean_available"):
            raise ValueError("Неизвестный городской профиль")
        return profile

    def definitions(self) -> list[dict[str, Any]]:
        path = self.settings.configuration("indicators.json")
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        if config.get("version") != 1 or not isinstance(config.get("indicators"), list):
            raise ValueError("indicators.json requires version=1 and an indicators list")
        result = []
        for item in config["indicators"]:
            if not isinstance(item, dict) or not IDENTIFIER.fullmatch(item.get("id", "")):
                raise ValueError("Invalid indicator identifier")
            if not all(isinstance(item.get(key), str) and item[key] for key in ("name", "calculator", "result_field")):
                raise ValueError(f"Incomplete indicator definition: {item['id']}")
            scale = float(item.get("scale", 1))
            if not math.isfinite(scale):
                raise ValueError("Indicator scale must be finite")
            if item["calculator"] in {"service_provision", "service_count", "walk_accessibility"} and not item.get("for_each"):
                if not SERVICE_NAME.fullmatch(item.get("service", "")):
                    raise ValueError(f"Invalid indicator service: {item['id']}")
            if item["calculator"] == "service_provision_group":
                if self.profile:
                    item["group_method"] = self.profile["group_method"]
                    item["labels"] = self.profile.get("service_labels", {})
                services = item.get("services")
                if (not isinstance(services, list) or len(services) < 2
                        or not all(isinstance(name, str) and SERVICE_NAME.fullmatch(name) for name in services)
                        or len(services) != len(set(services))):
                    raise ValueError("An indicator needs at least two distinct service types")
            view = item.get("map")
            if view is not None:
                layers = {view.get("layer"), view.get("overview_layer", view.get("layer")), *view.get("overlays", [])}
                if not layers <= LAYERS or not isinstance(view.get("field"), str):
                    raise ValueError("Invalid indicator map definition")
                domain, colors = view.get("range", [0, 1]), view.get("colors", [])
                if len(domain) != 2 or not all(math.isfinite(float(x)) for x in domain) or domain[0] >= domain[1] or len(colors) < 2:
                    raise ValueError("Indicator maps require an increasing range and at least two colors")
            estimate = self.profile.get("estimates", {}).get(item["id"])
            if estimate:
                item.update(estimate, calculator="city_estimate")
                item.pop("missing_method", None)
            if item.get("for_each") == "available_service_types":
                for service in self.datasets.catalog():
                    if service.get("available") and service.get("service_count", 0) > 0:
                        result.append({**item, "id": f"{item['id']}:{service['name']}", "name": item["name"].format(**service), "service": service["name"]})
            elif item.get("for_each") is not None:
                raise ValueError("Unknown indicator expansion")
            else:
                result.append(dict(item))
        ids = [item["id"] for item in result]
        if len(ids) != len(set(ids)):
            raise ValueError("Indicator identifiers must be unique")
        return result

    @cached_property
    def city_catalog(self):
        from vustbench_core.catalog import load_catalog

        if not self.profile:
            return {row["name"]: row for row in self.datasets.catalog()}
        return {row["name"]: row for row in load_catalog(
            self.settings.data_dir, policies=self.profile["service_policies"])}

    @cached_property
    def block_provision(self):
        if self.profile.get("provision_method") == PROVISION_METHOD:
            from .block_provision import BlockProvision
            return BlockProvision(self)
        return None

    def social_services(self) -> list[dict[str, Any]]:
        path = self.settings.configuration("social_support.json")
        if not path.is_file():
            return []
        config = json.loads(path.read_text(encoding="utf-8-sig"))
        return [{"calculator": "service_provision", "service": n["service"], "name": n["name"]}
                for n in config["nodes"] if n["operation"] == "service"]

    def service_definitions(self):
        if not self.profile:
            return []
        required = {name for d in [*self.definitions(), *self.social_services()] for name in provision_services(d)}
        return [{"calculator": "service_provision", "service": p.stem,
                 "name": self.city_catalog.get(p.stem, {}).get("name_ru", p.stem),
                 "selection_policy": self.profile["service_policies"].get(p.stem)}
                for p in sorted((self.settings.data_dir / "services").glob("*.geojson"))
                if p.stem in required and SERVICE_NAME.fullmatch(p.stem)]

    def _component(self, definition, run, runs):
        name = definition["service"]
        item = self.city_catalog.get(name, {})
        reason = None
        if not run:
            if not item and (self.settings.data_dir / "services" / f"{name}.geojson").exists():
                reason = "Нет местного норматива спроса и доступности."
            elif item.get("error"):
                reason = item["error"]
            elif item.get("available") and item.get("service_count") == 0:
                reason = "Пустой слой."
            else:
                _, reason = self._service_gap(definition, runs)
        summary = run["summary"] if run else {}
        demand, within = summary.get("total_demand"), summary.get("supplied_within")
        value = None
        if run:
            if demand is None or within is None:
                reason = "В запуске нет сумм спроса."
            elif not demand:
                reason = "Нет положительного спроса."
            else:
                value = float(provision_ratios(within, demand))
        label = self.profile.get("service_labels", {}).get(name)
        if label and reason:
            reason = reason.replace(name, f"«{label}»")
        return dict(service=name, name=label or item.get("name_ru") or (run or {}).get("service_name_ru") or name,
                    value=value, demand=demand, within=within, minutes=item.get("accessibility"),
                    fallback_capacity=item.get("fallback_capacity"), source=f"services/{name}.geojson",
                    capacity_policy=item.get("capacity_estimation_policy"),
                    estimated_count=summary.get("estimated_capacity_count", item.get("estimated_capacity_count")),
                    count=summary.get("services_count", item.get("service_count")),
                    excluded_count=item.get("excluded_count", 0), exclusion_reason=item.get("exclusion_reason"),
                    policy=definition.get("selection_policy"), reason=reason,
                    run_id=run["id"] if run else None)

    def service_rows(self):
        if self.block_provision is not None:
            return self.block_provision.services()
        runs = self.runs.list()
        return [self._component(d, self.latest(d, runs), runs) for d in self.service_definitions()]

    def _data_version(self, service: str) -> str:
        paths = [self.settings.data_dir / name for name in ("buildings.geojson", "blocks.geojson", "bn_service_types.json")]
        signature = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
        if signature != self._input_signature:
            digest = hashlib.sha256()
            for path in paths:
                digest.update(path.name.encode("utf8"))
                with path.open("rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
            self._base_hash, self._input_signature, self._versions = digest, signature, {}
        path = self.settings.data_dir / "services" / f"{service}.geojson"
        stamp = f"{service}:{path.stat().st_mtime_ns}:{path.stat().st_size}"
        if stamp not in self._versions:
            digest = self._base_hash.copy()
            digest.update(path.name.encode("utf8"))
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
            self._versions[stamp] = digest.hexdigest()
        return self._versions[stamp]

    def _graph_version(self) -> str | None:
        path = self.settings.graph_path
        if path is None or not path.is_file():
            return None
        signature = (path, path.stat().st_mtime_ns, path.stat().st_size)
        if signature != self._graph_signature:
            self._graph_hash, self._graph_signature = fingerprint([path]), signature
        return self._graph_hash

    def latest(self, definition: dict[str, Any], runs: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        service = definition.get("service")
        if not service or definition["calculator"] != "service_provision":
            return None
        if not (self.settings.data_dir / "services" / f"{service}.geojson").is_file():
            return None
        expected, graph = self._data_version(service), self._graph_version()
        if self.settings.graph_path is not None and graph is None:
            return None
        for run in runs if runs is not None else self.runs.list(service):
            if run.get("scenario") or run.get("status") != "completed" or run.get("service") != service or run.get("mode") != "walk":
                continue
            if run.get("selection_policy") != definition.get("selection_policy"):
                continue
            run_graph = run.get("graph", {})
            if run.get("data_version") != expected or (graph and run_graph.get("sha256") != graph):
                continue
            if graph is None and run_graph.get("source") == "provided_archive":
                continue
            directory = self.runs.directory(run["id"])
            if all((directory / f"{layer}.parquet").is_file() for layer in ("buildings", "blocks", "services")):
                return run
        return None

    @cached_property
    def statistics(self) -> dict:
        path = self.settings.artifacts_dir / "statistics.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    @cached_property
    def block_metrics(self):
        path = self.settings.configuration("indicators.json")
        return json.loads(path.read_text(encoding="utf-8-sig")).get("block_metrics", {})

    def block_definitions(self):
        return [
            {**spec, "id": f"blocks:{field}", "number": "", "result_field": field,
             "groups": [{"name": self.block_metrics["group"], "number": ""}], "calculator": "city_extent"}
            for field, spec in self.block_metrics.get("metrics", {}).items()
        ]

    def _file_version(self, path):
        if not path or not path.is_file():
            return None
        stat = path.stat()
        key = (path, stat.st_mtime_ns, stat.st_size)
        if key not in self._file_versions:
            self._file_versions[key] = fingerprint([path])
        return self._file_versions[key]

    def city_input_version(self, definition: dict) -> dict:
        version = {"method": "city-statistics-1", "city": self.datasets.city_metadata()["data_version"]}
        if definition["calculator"] == "city_estimate":
            from .city_estimates import transit_path
            from vustbench_core.intermodal import METHOD

            version.update(method=definition["method"], profile=self.profile["version"], files={})
            for name in definition["inputs"]:
                path = self.settings.data_dir / name
                if name == "walk":
                    path = self.settings.graph_path
                elif name == "public_transport":
                    path = transit_path(self.settings)
                    version["network_method"] = METHOD
                version["files"][name] = self._file_version(path)
            if definition["method"] == "housing":
                version["buildings"] = BLOCK_STATISTICS_VERSION
        if definition["calculator"] == "city_extent":
            version["method"] = BLOCK_STATISTICS_VERSION
        if definition["calculator"] == "walk_accessibility":
            service = definition["service"]
            path = self.settings.data_dir / "services" / f"{service}.geojson"
            version.update(mode="walk", graph=self._graph_version(),
                           data=self._data_version(service) if path.is_file() else None)
        if self.profile.get("provision_method") == PROVISION_METHOD and (
                definition["calculator"] == "city_extent" or definition.get("result_field") in ("1.3", "1.4", "1.5", "1.6")):
            from vustbench_core.footprints import VERSION
            version["areas"] = VERSION
            if definition.get("method") == "potential":
                version["restrictions"] = self._file_version(self.settings.data_dir / "scenario_passport.json")
        return version

    def _service_gap(self, definition: dict, runs: list[dict] | None) -> tuple[str, str]:
        names = provision_services(definition) or [definition["service"]]
        catalog = self.city_catalog if definition.get("selection_policy") else {row["name"]: row for row in self.datasets.catalog()}
        layers = [s for s in names if not (self.settings.data_dir / "services" / f"{s}.geojson").is_file()]
        norms = [s for s in names if s not in catalog or catalog[s].get("error")]
        issues = []
        if layers:
            issues.append("Нет слоёв " + ", ".join(layers) + ".")
        if norms and definition["calculator"] != "service_count":
            issues.append("Нет корректных нормативов или вместимости для " + ", ".join(norms) + ".")
        if issues:
            return "missing_input", " ".join(issues)
        if self.settings.graph_path is not None and self._graph_version() is None:
            return "missing_input", "Нет пешеходного графа."
        for name in names:
            latest = next((r for r in (runs if runs is not None else self.runs.list(name))
                           if not r.get("scenario") and r.get("service") == name and r.get("mode") == "walk"), None)
            if latest and latest["status"] == "failed":
                return "failed", f"Ошибка расчёта сервиса {name}."
        return "missing_input", "Нет расчёта по текущим данным для " + ", ".join(names) + "."

    def provision_sources(self, definition: dict, runs=None, synthetic_runs=None) -> list[tuple["IndicatorStore", dict]]:
        covered = []
        for service in provision_services(definition):
            spec = {"calculator": "service_provision", "service": service}
            source = self
            if self.synthetic is not None and not (self.settings.data_dir / "services" / f"{service}.geojson").is_file():
                source = self.synthetic
            run = source.latest(spec, runs if source is self else synthetic_runs)
            if definition.get("group_method") == "mean_available":
                if not run or not run["summary"].get("total_demand") or run["summary"].get("supplied_within") is None:
                    continue
            elif run is None:
                return []
            covered.append((source, run))
        return covered

    def resolve(self, definition: dict[str, Any], runs=None, synthetic_runs=None) -> dict[str, Any]:
        calculator = definition["calculator"]
        if provision_services(definition) and self.block_provision is not None:
            return self.block_provision.row(definition)
        sources = self.provision_sources(definition, runs, synthetic_runs)
        run = sources[0][1] if len(sources) == 1 else None
        is_synthetic = any(source is self.synthetic for source, _ in sources)
        is_test_method = calculator in {"city_estimate", "service_provision_group", "city_extent", "walk_accessibility"}
        status = "missing_method" if "missing_method" in definition or calculator == "unavailable" else "missing_input"
        reason = definition.get(status)
        source = definition.get("source")
        services = provision_services(definition)
        if services:
            source = "buildings.geojson, bn_service_types.json, walk, " + ", ".join(f"services/{s}.geojson" for s in services)
        elif calculator == "city_statistic":
            source = "buildings.geojson (population_balanced)"
        elif calculator == "service_count":
            source = f"services/{definition['service']}.geojson"
        value = None
        details = None
        view = definition.get("map")
        if definition.get("group_method") == "mean_available":
            included = {r["service"]: r for _, r in sources}
            parts = []
            for name in services:
                spec = {"calculator": "service_provision", "service": name}
                match = included.get(name) or self.latest(spec, runs)
                component = self._component(spec, match, runs)
                component["weight"] = 1 / len(included) if name in included else None
                if name in definition.get("hide_unavailable", ()) and name not in included:
                    component["hidden"] = True
                parts.append(component)
            if included:
                value = float(mean_available([p["value"] for p in parts if p["weight"]]))
            visible = [p for p in parts if not p.get("hidden")]
            missing = [p["name"] for p in visible if not p["weight"]]
            label = (f"Среднее по типам ({len(included)} из {len(visible)})" if missing
                     else f"Среднее по типам ({len(included)})")
            if missing:
                label += ". Нет данных по типам " + ", ".join(f"«{name}»" for name in missing)
            details = dict(method="mean_available", components=parts, basis=label, is_estimated=True)
        elif run:
            value = run.get("summary", {}).get(definition["result_field"])
            if self.profile:
                component = self._component(definition, run, runs)
                if component["demand"] is not None:
                    value = component["value"]
                estimated = component["estimated_count"] or 0
                basis = f"В пределах норматива {component['minutes']} мин"
                if estimated:
                    basis += f". Восстановлена вместимость {estimated} из {component['count']} объектов"
                details = dict(method="provision", components=[component], basis=basis, is_estimated=bool(estimated))
        elif sources:
            summaries = [item["summary"] for _, item in sources]
            demand = sum(item["total_demand"] for item in summaries)
            value = sum(item["supplied_within"] for item in summaries) / demand if demand else None
        elif calculator == "city_statistic":
            value = self.datasets.city_metadata().get(definition["result_field"])
        elif calculator == "service_count":
            item = next((row for row in self.datasets.catalog() if row["name"] == definition["service"]), {})
            if item.get("available"):
                value = item.get(definition["result_field"])
        elif calculator in {"city_extent", "walk_accessibility", "city_estimate"}:
            if calculator == "city_estimate":
                source = ", ".join(["blocks.geojson", "buildings.geojson", *definition["inputs"]])
            elif calculator == "city_extent":
                source = "blocks.geojson"
                if definition["result_field"] != "area_km2":
                    source += ", buildings.geojson"
                if definition["result_field"] == "population_density":
                    source += " (population_balanced)"
            else:
                source = f"buildings.geojson, services/{definition['service']}.geojson, bn_service_types.json, walk"
            entry = self.statistics.get("items", {}).get(definition["id"])
            if entry and entry.get("version") == self.city_input_version(definition):
                value = entry.get("value")
                details = entry.get("details")
                status, reason = entry.get("status", status), entry.get("reason")
                if calculator == "city_extent" and details and details["ready"] and self.block_metrics:
                    view = {"field": definition["result_field"], "layer": "blocks",
                            "range": [0, details["upper"]], "colors": self.block_metrics["colors"]}
                    if value is None:
                        status = "partial"
                        reason = (definition.get("missing", "Недостаточно данных.") +
                                  f" На карте доступны {details['ready']} из {details['total']} кварталов.")
            else:
                reason = "Нет расчёта по текущим данным."
        elif calculator == "supplement_statistic" and self.synthetic is not None:
            stats = self.synthetic.statistics
            field = definition["result_field"]
            value = stats.get("values", {}).get(field)
            details = stats.get("details", {}).get(field)
            is_test_method = definition.get("input_origin") == "city_test_method"
            is_synthetic = not is_test_method
            if value is not None:
                source = "supplement"
        if isinstance(value, (int, float)) and math.isfinite(value):
            value = value * float(definition.get("scale", 1))
        else:
            value = None
        if value is not None:
            status, reason = "ready", None
        elif sources:
            reason = "Нет положительного спроса для расчёта обеспеченности."
        elif services or calculator == "service_count":
            gap = definition
            if definition.get("group_method") == "mean_available" and definition.get("hide_unavailable"):
                gap = {**definition, "services": [s for s in services if s not in definition["hide_unavailable"]]}
            status, reason = self._service_gap(gap, runs)
        elif not reason:
            reason = "Методика не определена." if status == "missing_method" else "Нет обязательных данных."
        if value is not None and self.profile:
            details = details or {}
            details.setdefault("method", definition.get("method", calculator))
            details["method_version"] = self.profile["version"]
            if calculator == "walk_accessibility":
                details["basis"] = f"Пешком до {definition['service']}, норматив {details['threshold_minutes']:g} мин"
            elif calculator == "city_extent":
                details["basis"] = ("По объединению кварталов" if definition["result_field"] == "area_km2"
                                    else "По зданиям, привязанным к кварталам")
                if details.get("estimated_blocks"):
                    details["basis"] += f". С восстановленными данными {details['estimated_blocks']} кварталов"
        return {
            "id": definition["id"], "number": definition.get("number", ""),
            "groups": definition.get("groups", []),
            "name": definition["name"], "value": value,
            "unit": definition.get("unit", ""), "precision": definition.get("precision", 1),
            "scale": float(definition.get("scale", 1)),
            "status": status, "reason": reason, "source": source,
            "is_synthetic": is_synthetic and value is not None,
            "is_estimated": bool(value is not None and details and (details.get("estimated_blocks") or details.get("is_estimated"))),
            "is_test_method": is_test_method and (value is not None or status == "partial"),
            "map": {**view, "available": status in {"ready", "partial"}} if view else None,
            "run_id": "+".join(item["id"] for _, item in sources) or None,
            **({"details": details} if details is not None else {}),
        }

    def rows(self) -> list[dict[str, Any]]:
        runs = self.runs.list()
        synthetic_runs = self.synthetic.runs.list() if self.synthetic is not None else None
        return [self.resolve(item, runs, synthetic_runs) for item in self.definitions()]

    def layer_version(self, definition, row):
        if row["value"] is None:
            return None
        calculator = definition["calculator"]
        if calculator in {"city_estimate", "walk_accessibility"}:
            version = self.city_input_version(definition)
        elif calculator == "service_count":
            version = self._data_version(definition["service"])
        elif (row.get("details") or {}).get("origin") == "model":
            version = [row["details"], self._file_version(self.settings.data_dir / "supplemental/snapshot.json")]
        else:
            return None
        revision = "block-layers-2"
        identity = [revision, self.datasets.city_metadata()["data_version"], row["id"], version]
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def attach_layers(self, items, definitions):
        layers = self.statistics.get("block_layers", {})
        if not layers or not self.datasets.block_statistics_path().is_file():
            return
        for row in items:
            key = row["id"]
            layer = layers.get(key)
            if layer and layer["version"] == self.layer_version(definitions[key], row):
                row["map"] = dict(layer="blocks", field=key, available=True, colors=self.block_metrics["colors"],
                                  range=[0, layer["upper"]], missing=layer["missing"],
                                  capped=layer.get("capped", False), version=layer["version"])
                row["details"] = {**row.get("details", {}), "mapped_blocks": layer["count"]}

    def publication(self):
        items = self.rows()
        if not self.profile:
            return {"items": items}
        from .supplemental import supplement
        supplemental = supplement(self, items)
        from vustbench_core.indicator_links import block_catalog, catalog_assessment, dependencies, project_catalog
        from .criteria import city_profiles
        from . import land

        definitions = {d["id"]: d for d in self.definitions()}
        self.attach_layers(items, definitions)
        assessment, derived, typology = [], [], []
        assessment_groups, versions = {}, {}
        paths = [self.settings.configuration(name) for name in
                 ("indicators.json", "social_support.json", "scenario_risk.json")]
        if all(path.is_file() for path in paths):
            catalog, support, profile = [json.loads(p.read_text(encoding="utf-8-sig")) for p in paths]
            bp = self.block_provision
            if bp and catalog.get("project_inputs") and profile.get("project_evaluation"):
                from vustbench_core.footprints import VERSION as area_version
                versions = dict(provision_method=bp.inputs["method"], provision_version=bp.version,
                                area_version=area_version, assessment_version=profile["project_evaluation"]["version"])
                assessment_groups = catalog.get("assessment_groups", {})
                groups = [n["id"] for n in support["nodes"] if n["operation"] == "k_sd"]
                active = block_catalog(support, groups, bp.layers, catalog)["inputs"]
                versions["profile_services"] = sorted({row["service"] for row in active if row["service"]})
                comparison = project_catalog(catalog, support, bp.available, groups, profile["project_evaluation"])
                assessment = catalog_assessment(items, comparison)
                typology = city_profiles(support, bp)
                derived = land.city_metrics(self.settings) + [self.resolve(d) for d in self.block_definitions()]
                fire = bp.fire_access()
                if any(c["available"] for c in fire["details"]["components"]):
                    fire["groups"] = [dict(name="Доступность служб", number="")]
                    derived.append(fire)
                for key, (section, name, unit, _) in profile["project_evaluation"]["measurements"].items():
                    derived.append(dict(id=key, name=name, unit=unit, groups=[dict(name=section, number="")],
                                        number="", precision=3, scale=1, map=None, run_id=None, value=None,
                                        status="not_applicable", reason="Для сравнения нужен проект."))
                for row in derived:
                    row["dependencies"] = dependencies(comparison, row["id"])
        services = self.service_rows()
        return dict(items=items, derived=derived, typology=typology, assessment=assessment, assessment_groups=assessment_groups,
                    services=services, profile=self.profile["version"], supplemental=supplemental, **versions,
                    coverage={"indicators": len(items), "available": sum(r["value"] is not None for r in items),
                              "estimated": sum(r["is_estimated"] for r in items),
                              "missing": sum(r["value"] is None for r in items), "services": len(services),
                              "services_available": sum(r["value"] is not None for r in services)})

    def selected(self, identifier: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if identifier == "access:fire" and self.block_provision is not None:
            return {"calculator": "access"}, self.block_provision.fire_access()
        definition = next((item for item in self.definitions() + self.block_definitions() if item["id"] == identifier), None)
        if definition is None:
            raise KeyError(identifier)
        row = self.resolve(definition)
        if self.profile and identifier in self.statistics.get("block_layers", {}):
            if definition["calculator"] == "supplement_statistic":
                from .supplemental import supplement
                network = [self.resolve(d) for d in self.definitions() if d.get("method") == "connectivity"]
                supplement(self, [row, *network])
            self.attach_layers([row], {identifier: definition})
        return definition, row
