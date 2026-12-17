"""Read-only city service inputs and lazy reuse of compatible building totals."""

from dataclasses import replace
from importlib.metadata import version
import logging
import json

import pandas as pd
import pyarrow.parquet as pq
from scipy import sparse

from vustbench_core.catalog import CAPACITY_POLICY, fallback_capacity, load_catalog, validate_norms
from vustbench_core.datasets import load_services
from vustbench_core.scenario import as_frame
from vustbench_core.scenario_network import CONNECTOR_SPEED_M_PER_MIN

from .indicators import IndicatorStore
from .runs import RunStore
from .settings import Settings


def load_baseline_services(settings: Settings, norms, requested):
    """Distinguish unavailable layers from intentionally empty service inventories."""
    layers, errors = {}, {}
    kinds = set(norms).intersection(requested)
    if not kinds:
        return layers, errors
    catalog = {row["name"]: row for row in load_catalog(settings.data_dir)}
    for kind in sorted(kinds):
        item = catalog.get(kind)
        if item is None:
            continue
        try:
            validate_norms(norms[kind])
        except ValueError:
            errors[kind] = f"Нет корректного норматива сервиса {kind}."
            continue
        if item.get("error"):
            reason = "Некорректная вместимость" if "capacity" in item["error"].lower() else "Ошибка данных"
            errors[kind] = f"{reason} в слое {kind}."
            continue
        if not item["available"]:
            continue
        if not item["source_count"]:
            layers[kind] = as_frame([], ["capacity", "service_type", "building_id"])
            continue
        try:
            layers[kind] = load_services(settings.data_dir, kind)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            logging.warning("Invalid service layer %s: %s", kind, exc)
            errors[kind] = f"Некорректные данные слоя {kind}."
    return layers, errors


def _matches_method(run, norm, versions):
    """Check the method signature recorded by vustbench_core.pipeline.run_baseline."""
    if run.get("schema_version") != 1 or run.get("versions") != versions or run.get("is_synthetic"):
        return False
    threshold = float(norm["accessibility"])
    expected = {
        "demand_per_1000": norm["demand"], "threshold_minutes": threshold,
        "routing_cutoff_minutes": 3 * threshold, "routing_weight": "time_min",
        "walk_speed_m_per_min": CONNECTOR_SPEED_M_PER_MIN, "seed": 0,
        "demand_rounding": "largest_remainders; total_half_up; stable_id_ties",
        "capacity_estimation_policy": CAPACITY_POLICY, "fallback_capacity": fallback_capacity(norm),
        "projection": "IduEdu project_objects; representative points; explicit walking connector edges",
    }
    parameters = run.get("parameters", {})
    return all(parameters.get(key) == value for key, value in expected.items())


def cached_provision(settings: Settings, *, distances=False):
    """Read counts or sparse travel times only for a compatible, versioned city run."""
    graph_path = settings.graph_path or settings.data_dir / "walk.urbangraph"
    if not graph_path.is_file():
        return None
    store = RunStore(settings.artifacts_dir)
    indicators = IndicatorStore(replace(settings, graph_path=graph_path), None, store)
    versions = {name: version(name) for name in ("vustbench-core", "iduedu", "objectnat", "geopandas", "shapely")}
    runs = store.list()

    def read(kind, norm, buildings):
        definition = {"calculator": "service_provision", "service": kind}
        run = indicators.latest(definition, runs)
        if run is None:
            return None
        try:
            if not _matches_method(run, norm, versions):
                return None
            directory = store.directory(run["id"])
            if distances:
                axes = json.loads((directory / "distances.axes.json").read_bytes())
                if (axes["cutoff"] != 3 * norm["accessibility"] or axes["unit"] != "minutes"
                        or axes["absent_value"] != "infinity" or axes["orientation"] != "buildings_by_services"):
                    return None
                rows, cols = pd.Index(axes["origins"]), pd.Index(axes["destinations"])
                if not rows.is_unique or not cols.is_unique or not run["graph"].get("sha256"):
                    return None
                matrix = sparse.load_npz(directory / "distances.npz")
                if matrix.shape != (len(rows), len(cols)):
                    return None
                return matrix, rows, cols
            path = directory / "buildings.parquet"
            table = pq.read_table(path, columns=["id", "population", "demand", "supplied_demands_within"],
                                  use_threads=False)
            totals = table.to_pandas(ignore_metadata=True).set_index("id", verify_integrity=True)
            if len(totals) != len(buildings):
                return None
            totals = totals.reindex(buildings.index)
            if not totals.population.eq(buildings.population).all() or totals.isna().any().any():
                return None
            totals = totals[["demand", "supplied_demands_within"]].rename(columns={"supplied_demands_within": "supplied"})
            if (not all(pd.api.types.is_integer_dtype(dtype) for dtype in totals.dtypes)
                    or (totals.supplied < 0).any() or (totals.supplied > totals.demand).any()
                    or totals.demand.sum() != run["summary"]["total_demand"]
                    or totals.supplied.sum() != run["summary"]["supplied_within"]):
                return None
            return totals
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logging.warning("Cannot reuse building totals for %s: %s", kind, exc)
            return None

    return read
