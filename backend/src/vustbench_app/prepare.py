"""Prepare the file-defined baseline once, before serving the viewer."""

from argparse import Namespace
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import csv
import gc
import json
import logging
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

from .datasets import DatasetStore
from .criteria import CriteriaStore
from .indicators import IndicatorStore, provision_services
from .runs import RunStore
from .settings import Settings


def _prepare_services(indicators: IndicatorStore, definitions: list[dict]) -> int:
    from .__main__ import compute

    settings, datasets, runs = indicators.settings, indicators.datasets, indicators.runs
    jobs = {}
    available = {item["name"] for item in datasets.catalog() if item.get("available") is not False}
    for definition in definitions:
        for service in provision_services(definition):
            source = settings.data_dir / "services" / f"{service}.geojson"
            if source.is_file() and service in available:
                jobs.setdefault(service, {**definition, "calculator": "service_provision", "service": service})
    failures = 0
    for index, definition in enumerate(jobs.values(), 1):
        prefix = f"[{index}/{len(jobs)}] {definition['name']}"
        if indicators.latest(definition):
            print(f"{prefix}: cached", flush=True)
            continue
        print(f"{prefix}: computing", flush=True)
        run = runs.create(definition["service"], "walk", owner="prepare")
        with (runs.directory(run["id"]) / "worker.log").open("w", encoding="utf8") as log:
            with redirect_stdout(log), redirect_stderr(log):
                code = compute(Namespace(
                    data_dir=settings.data_dir, artifacts_dir=settings.artifacts_dir,
                    service=definition["service"], mode="walk", run_id=run["id"],
                    graph_path=settings.graph_path, osm_id=settings.osm_id, no_geojson=True,
                ))
        saved = runs.read(run["id"])
        if code:
            failures += 1
            print(f"{prefix}: failed ({saved.get('error', {}).get('details', '')})", flush=True)
        else:
            print(f"{prefix}: {saved['summary']['provision_ratio']:.4%}", flush=True)
        gc.collect()
    return failures


def _save_json(path: Path, value: dict) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, allow_nan=False, indent=2)
    Path(file.name).replace(path)


def _save_report(store: IndicatorStore) -> dict:
    directory = store.settings.artifacts_dir
    items = store.rows()
    counts = Counter(dict.fromkeys(("ready", "missing_input", "missing_method", "failed"), 0))
    counts.update(item["status"] for item in items)
    report = {"data_version": store.datasets.city_metadata()["data_version"], "counts": counts, "items": items}
    if store.block_metrics:
        report["block_metrics"] = [store.resolve(row) for row in store.block_definitions()]
    _save_json(directory / "indicators.json", report)
    fields = ["id", "number", "name", "unit", "value", "status", "reason", "source",
              "is_test_method", "is_synthetic", "run_id"]
    with NamedTemporaryFile(dir=directory, delete=False, mode="w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore", delimiter=";")
        writer.writeheader()
        writer.writerows(items)
    Path(file.name).replace(directory / "indicators.csv")
    print(f"City indicators: {counts['ready']}/{len(items)} ready, {counts['failed']} failed", flush=True)
    return report


def prepare_city_indicators(settings: Settings, store: IndicatorStore | None = None) -> dict:
    """Refresh city-only statistics and report the current state of every catalog row."""
    from iduedu import read_urban_graph
    from vustbench_core.building_inputs import ESTIMATE_COUNTS, estimated_mask
    from vustbench_core.city_statistics import block_statistics, walk_accessibility
    from vustbench_core.datasets import read_geometry

    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    if store is None:
        runs = RunStore(settings.artifacts_dir)
        store = IndicatorStore(settings, DatasetStore(settings, runs), runs)
    entries = {}
    pending = {}
    targets, limits = {}, {}
    catalog = {row["name"]: row for row in store.datasets.catalog()}
    definitions = store.definitions() + store.block_definitions()
    for definition in definitions:
        calculator = definition["calculator"]
        if calculator not in {"city_extent", "walk_accessibility"}:
            continue
        key = definition["id"]
        version = store.city_input_version(definition)
        previous = store.statistics.get("items", {}).get(key, {})
        if calculator == "walk_accessibility" and previous.get("version") == version and previous.get("value") is not None:
            entries[key] = previous
            continue
        entry = entries[key] = {"version": version}
        if calculator == "city_extent":
            pending[key] = definition["result_field"]
            continue
        name = definition["service"]
        minutes = catalog.get(name, {}).get("accessibility")
        if not version["graph"]:
            entry["reason"] = "Нет пешеходного графа."
        elif not version["data"]:
            entry["reason"] = f"Нет слоя {name}."
        elif not isinstance(minutes, (float, int)) or not math.isfinite(minutes) or minutes <= 0:
            entry["reason"] = f"Нет норматива времени для {name}."
        elif catalog[name].get("source_count") == 0:
            entry["reason"] = f"Пустой слой {name}."
        else:
            try:
                targets[name] = read_geometry(settings.data_dir / "services" / f"{name}.geojson", f"s:{name}")
                limits[name] = minutes
            except Exception:
                logging.exception("Cannot read %s", name)
                entry.update(status="failed", reason=f"Ошибка чтения слоя {name}.")
    if pending:
        try:
            frame, values = block_statistics(store.datasets.city, settings.artifacts_dir)
            for key, field in pending.items():
                known = frame.loc[frame.area_km2.gt(0), field].dropna()
                entries[key].update(value=values[field], details={
                    "estimated_blocks": int(estimated_mask(frame, field).loc[known.index].sum()),
                    "ready": len(known), "total": int(frame.area_km2.gt(0).sum()),
                    "upper": max(0.001, float(known.quantile(0.99))) if len(known) else None,
                })
            path = store.datasets.block_statistics_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                frame.to_parquet(tmp)
            Path(tmp.name).replace(path)
            with NamedTemporaryFile(dir=settings.artifacts_dir, delete=False, mode="w", encoding="utf-8-sig", newline="") as tmp:
                frame[["id", "population", *pending.values(), *ESTIMATE_COUNTS]].to_csv(tmp, index=False, sep=";")
            Path(tmp.name).replace(settings.artifacts_dir / "block_statistics.csv")
        except Exception:
            logging.exception("Block statistics failed")
            for key in pending:
                entries[key].update(value=None, details=None, status="failed", reason="Ошибка расчёта по кварталам.")
    if targets:
        try:
            graph = read_urban_graph(settings.graph_path)
            result = walk_accessibility(store.datasets.city.buildings, targets, limits, graph)
        except Exception:
            logging.exception("Walking accessibility failed")
            result = {name: {"status": "failed", "reason": "Ошибка расчёта пешеходной доступности."}
                      for name in targets}
        for definition in definitions:
            if definition["calculator"] == "walk_accessibility" and definition["service"] in result:
                entries[definition["id"]].update(result[definition["service"]])
    store.statistics = {"items": entries}
    _save_json(settings.artifacts_dir / "statistics.json", store.statistics)
    return _save_report(store)


def prepare(settings: Settings) -> int:
    runs = RunStore(settings.artifacts_dir)
    datasets = DatasetStore(settings, runs)
    indicators = IndicatorStore(settings, datasets, runs)
    criteria = CriteriaStore(settings, datasets, indicators, runs)
    definitions, criteria_services = indicators.definitions(), criteria.service_definitions()
    failures = _prepare_services(indicators, [*definitions, *criteria_services])
    report = prepare_city_indicators(settings, indicators)
    failures += report["counts"]["failed"]
    if indicators.city_only and settings.configuration("land_value.json").is_file():
        from .land import prepare_land
        try:
            summary = prepare_land(settings)
            print(f"Land: {summary['ready']}/{summary['total']} ready", flush=True)
        except Exception as error:
            logging.exception("Прогноз земли недоступен: %s", error)
    synthetic_settings = None if indicators.city_only else settings.synthetic_settings()
    if synthetic_settings is not None:
        from vustbench_core.territory_statistics import calculate_statistics

        synthetic_runs = RunStore(synthetic_settings.artifacts_dir)
        synthetic_datasets = DatasetStore(synthetic_settings, synthetic_runs)
        synthetic_indicators = IndicatorStore(synthetic_settings, synthetic_datasets, synthetic_runs)
        failures += _prepare_services(synthetic_indicators, [*definitions, *criteria_services])
        indicators.synthetic = synthetic_indicators
        synthetic_settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
        statistics = calculate_statistics(datasets.city, settings.data_dir, synthetic_settings.data_dir, settings.artifacts_dir)
        _save_json(synthetic_settings.artifacts_dir / "statistics.json", statistics)
        print(f"Prepared {len(statistics['values'])} supplementary statistics", flush=True)
    if criteria_services:
        payload = criteria.rows()
        print(f"Social support: {len(payload['items'])} dependency nodes prepared", flush=True)
    return 1 if failures else 0
