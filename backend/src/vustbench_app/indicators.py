"""File-defined indicators and their saved results, independent of the UI."""

import hashlib
import json
import math
import re
from functools import cached_property
from pathlib import Path
from typing import Any

from vustbench_core.building_inputs import BLOCK_STATISTICS_VERSION
from vustbench_core.datasets import fingerprint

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

    @cached_property
    def city_only(self) -> bool:
        # A ZIP workspace can explicitly provide its own statistical supplement.
        if self.settings.synthetic_data_dir and (self.settings.data_dir.parent / "workspace.json").is_file():
            return False
        path = self.settings.configuration("indicators.json")
        return path.is_file() and json.loads(path.read_text(encoding="utf-8-sig")).get("city_only") is True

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

    def city_input_version(self, definition: dict) -> dict:
        version = {"method": "city-statistics-1", "city": self.datasets.city_metadata()["data_version"]}
        if definition["calculator"] == "city_extent":
            version["method"] = BLOCK_STATISTICS_VERSION
        if definition["calculator"] == "walk_accessibility":
            service = definition["service"]
            path = self.settings.data_dir / "services" / f"{service}.geojson"
            version.update(mode="walk", graph=self._graph_version(),
                           data=self._data_version(service) if path.is_file() else None)
        return version

    def _service_gap(self, definition: dict, runs: list[dict] | None) -> tuple[str, str]:
        names = provision_services(definition) or [definition["service"]]
        catalog = {row["name"]: row for row in self.datasets.catalog()}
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
            if run is None:
                return []
            covered.append((source, run))
        return covered

    def resolve(self, definition: dict[str, Any], runs=None, synthetic_runs=None) -> dict[str, Any]:
        calculator = definition["calculator"]
        sources = self.provision_sources(definition, runs, synthetic_runs)
        run = sources[0][1] if len(sources) == 1 else None
        is_synthetic = any(source is self.synthetic for source, _ in sources)
        is_test_method = calculator in {"service_provision_group", "city_extent", "walk_accessibility"}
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
        if run:
            value = run.get("summary", {}).get(definition["result_field"])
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
        elif calculator in {"city_extent", "walk_accessibility"}:
            if calculator == "city_extent":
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
            status, reason = self._service_gap(definition, runs)
        elif not reason:
            reason = "Методика не определена." if status == "missing_method" else "Нет обязательных данных."
        return {
            "id": definition["id"], "number": definition.get("number", ""),
            "groups": definition.get("groups", []),
            "name": definition["name"], "value": value,
            "unit": definition.get("unit", ""), "precision": definition.get("precision", 1),
            "scale": float(definition.get("scale", 1)),
            "status": status, "reason": reason, "source": source,
            "is_synthetic": is_synthetic and value is not None,
            "is_estimated": bool(value is not None and details and details.get("estimated_blocks")),
            "is_test_method": is_test_method and (value is not None or status == "partial"),
            "map": {**view, "available": status in {"ready", "partial"}} if view else None,
            "run_id": "+".join(item["id"] for _, item in sources) or None,
            **({"details": details} if details is not None else {}),
        }

    def rows(self) -> list[dict[str, Any]]:
        runs = self.runs.list()
        synthetic_runs = self.synthetic.runs.list() if self.synthetic is not None else None
        return [self.resolve(item, runs, synthetic_runs) for item in self.definitions()]

    def selected(self, identifier: str) -> tuple[dict[str, Any], dict[str, Any]]:
        definition = next((item for item in self.definitions() + self.block_definitions() if item["id"] == identifier), None)
        if definition is None:
            raise KeyError(identifier)
        return definition, self.resolve(definition)
