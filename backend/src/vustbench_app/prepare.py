"""Prepare the file-defined baseline once, before serving the viewer."""

from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import gc
import json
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


def prepare(settings: Settings) -> int:
    runs = RunStore(settings.artifacts_dir)
    datasets = DatasetStore(settings, runs)
    indicators = IndicatorStore(settings, datasets, runs)
    criteria = CriteriaStore(settings, datasets, indicators, runs)
    definitions, criteria_services = indicators.definitions(), criteria.service_definitions()
    failures = _prepare_services(indicators, [*definitions, *criteria_services])
    synthetic_settings = settings.synthetic_settings()
    if synthetic_settings is not None:
        from vustbench_core.territory_statistics import calculate_statistics

        synthetic_runs = RunStore(synthetic_settings.artifacts_dir)
        synthetic_datasets = DatasetStore(synthetic_settings, synthetic_runs)
        synthetic_indicators = IndicatorStore(synthetic_settings, synthetic_datasets, synthetic_runs)
        failures += _prepare_services(synthetic_indicators, [*definitions, *criteria_services])
        indicators.synthetic = synthetic_indicators
        synthetic_settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
        statistics = calculate_statistics(datasets.city, settings.data_dir, synthetic_settings.data_dir, settings.artifacts_dir)
        with NamedTemporaryFile(dir=synthetic_settings.artifacts_dir, delete=False, mode="w", encoding="utf-8") as file:
            json.dump(statistics, file, ensure_ascii=False, allow_nan=False)
        Path(file.name).replace(synthetic_settings.artifacts_dir / "statistics.json")
        print(f"Prepared {len(statistics['values'])} supplementary statistics", flush=True)
    if criteria_services:
        payload = criteria.rows()
        print(f"Social support: {len(payload['items'])} dependency nodes prepared", flush=True)
    return 1 if failures else 0
