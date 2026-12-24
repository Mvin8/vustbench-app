"""Версия локальной модели Петербурга, неизменяемые прогнозы и слои карты."""

from functools import lru_cache
import hashlib
from importlib.metadata import version
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import pandas as pd

from vustbench_core.building_inputs import BLOCK_STATISTICS_VERSION
from vustbench_core.datasets import read_geometry
from vustbench_core.intermodal import prepare_accessibility, public_transport_path, METHOD
from vustbench_core.land_value import land_influence_ids, prepare_land_features, predict_land_values
from vustbench_core.scenario import membership
from .workspaces import _json, _save

logger = logging.getLogger(__name__)
LAND_LAYERS = ("land_value", "land_value_per_sqm", "land_change_pct")


@lru_cache(maxsize=32)
def _digest(path, mtime, ctime, size):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _sha(path):
    stat = path.stat()
    return _digest(path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


def configuration(settings):
    path = settings.configuration("land_value.json")
    return _json(path) if path.is_file() else None


def applies_to_city(settings):
    cfg = configuration(settings)
    blocks = settings.data_dir / "blocks.geojson"
    return bool(cfg and blocks.is_file() and _sha(blocks) == cfg["blocks_sha256"])


def scenario_inputs(settings, blocks):
    inputs = land_inputs(settings, blocks)
    if inputs:
        try:
            path = settings.artifacts_dir / "land" / _version(inputs)
            if (path / "summary.json").is_file() and (path / "blocks.parquet").is_file():
                inputs["prepared"] = path.name
        except ImportError:
            pass  # The rest of the scenario works without optional model packages.
    return inputs


def land_inputs(settings, blocks, *, download=False):
    """Bind the model to the original SPb block file. Never load a model from an upload."""
    config = configuration(settings)
    data = settings.data_dir
    if not applies_to_city(settings):
        return {}
    files = {name: data / name for name in (
        "blocks.geojson", "buildings.geojson", "functional_zones.geojson", "land_use_rules.json", config["model"]
    )}
    files["walk"] = settings.graph_path or data / "walk.urbangraph"
    files["config"] = settings.configuration("land_value.json")
    if download and all(p.is_file() for p in files.values()):
        download = _sha(files[config["model"]]) == config["model_sha256"]
    else:
        download = False
    files["public_transport"] = public_transport_path(blocks, data, settings.artifacts_dir, allow_download=download)
    return {k: _sha(path) if path and path.is_file() else None for k, path in files.items()}


def _version(inputs):
    versions = {key: version(key) for key in ("blocksnet", "iduedu", "catboost", "libpysal", "urbanomy")}
    key = json.dumps([inputs, METHOD, BLOCK_STATISTICS_VERSION, versions], sort_keys=True)
    return hashlib.sha256(key.encode()).hexdigest()


def _predict(settings, city, buildings, accessibility, *, project_ids=(), aggregates=None, zones=None, target=None):
    from catboost import CatBoostRegressor

    config = configuration(settings)
    model = CatBoostRegressor()
    model.load_model(str(settings.data_dir / config["model"]))
    features = prepare_land_features(
        city.blocks, buildings, zones if zones is not None else read_geometry(settings.data_dir / "functional_zones.geojson", "zone"),
        _json(settings.data_dir / "land_use_rules.json"), accessibility,
        project_ids=project_ids, aggregates=aggregates,
    )
    return predict_land_values(features, model, target=target)


def _paths(settings, blocks, download=False):
    config = configuration(settings)
    inputs = land_inputs(settings, blocks, download=download)
    if not inputs:
        raise ValueError("Модель применима только к исходным кварталам Санкт-Петербурга.")
    missing = [key for key, value in inputs.items() if not value]
    if missing:
        raise ValueError("Нет данных для прогноза земли: " + ", ".join(missing) + ".")
    if inputs[config["model"]] != config["model_sha256"]:
        raise ValueError("Версия файла модели не совпадает с паспортом.")
    return settings.artifacts_dir / "land" / _version(inputs), inputs


def _review(buildings, result):
    outside = buildings.loc[buildings.block_id.isna(), ["population_balanced"]].rename(
        columns={"population_balanced": "population"}
    )
    outside["reason"] = "Точка здания вне кварталов."
    outside["kind"] = "building"
    rows = result[["reason", "population", "site_area", "land_value_per_sqm"]].copy()
    # Quality check only. This flag does not change model eligibility or prices.
    rows.loc[rows.reason.isna() & rows.site_area.lt(10), "reason"] = "Проверить цену за м² на участке меньше 10 м²."
    rows["kind"] = "block"
    return pd.concat([outside, rows.loc[rows.reason.notna()]])


def prepare_land(settings):
    from .scenario_routes import Baseline

    base = Baseline("city", settings)
    blocks = base.blocks()
    path, inputs = _paths(settings, blocks, download=True)
    if all((path / name).is_file() for name in ("summary.json", "blocks.parquet", "blocks.csv", "review.csv")):
        return _json(path / "summary.json")
    access, network = prepare_accessibility(blocks, settings.data_dir, settings.artifacts_dir, walk_path=settings.graph_path)
    city = base.city()
    buildings = city.buildings.assign(block_id=membership(city.buildings, city.blocks))
    result = _predict(settings, city, buildings, access)
    review = _review(buildings, result)
    outside = review.loc[review.kind == "building"]
    if land_inputs(settings, blocks) != inputs:
        raise ValueError("Во время прогноза изменились исходные данные.")
    known = result.land_value.notna()
    amount = float(result.land_value.sum()) if known.any() else None
    summary = {
        "version": path.name, "inputs": inputs, "network": network, "total": len(result),
        "ready": int(known.sum()), "reasons": result.reason.value_counts().to_dict(),
        "unassigned_buildings": len(outside), "unassigned_population": int(outside.population.sum()),
        "area_review": int(review.land_value_per_sqm.notna().sum()),
        "estimated_floors": int(result.estimated_floors_count.sum()),
        "estimated_living_area": int(result.estimated_living_area_count.sum()),
        "land_value": amount,
        "land_value_per_sqm": amount / float(result.loc[known, "site_area"].sum()) if amount is not None else None,
        "ranges": {k: [0, max(1., float(result[k].quantile(.99)))] for k in ("land_value", "land_value_per_sqm")},
    }
    path.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        tmp = Path(tmp)
        result.to_parquet(tmp / "blocks.parquet")
        result.drop(columns="geometry").to_csv(tmp / "blocks.csv", index_label="block_id", encoding="utf-8-sig")
        review.to_csv(tmp / "review.csv", index_label="id", encoding="utf-8-sig")
        _save(tmp / "summary.json", summary, indent=2)
        if not path.exists():
            tmp.rename(path)
        else:
            for name in ("blocks.parquet", "blocks.csv", "review.csv", "summary.json"):
                (tmp / name).replace(path / name)
    return summary


def _prepared(settings, blocks):
    path, _ = _paths(settings, blocks)
    if not (path / "summary.json").is_file() or not (path / "blocks.parquet").is_file():
        raise ValueError("Для этой версии входных данных нет подготовленного прогноза земли.")
    return path, _json(path / "summary.json")


def city_metrics(settings):
    from .scenario_routes import Baseline

    cfg = configuration(settings)
    if not applies_to_city(settings):
        return []
    reason = None
    try:
        _, summary = _prepared(settings, Baseline("city", settings).blocks())
    except (ValueError, OSError, ImportError) as error:
        summary = {}
        reason = str(error) if isinstance(error, ValueError) else "Недоступны входы модели земли."
    rows = []
    for key in ("land_value", "land_value_per_sqm"):
        value = summary.get(key)
        partial = summary.get("ready", 0) < summary.get("total", 0)
        metric = cfg["metrics"][key].copy()
        if partial and value is not None:
            metric["name"] += f" ({summary['ready']} из {summary['total']} кварталов)"
        rows.append({
            **metric, "id": key, "criterion_id": "investment", "number": "", "groups": cfg["groups"],
            "scale": 1, "value": value, "run_id": summary.get("version"),
            "status": ("partial" if partial else "ready") if value is not None else "missing_input",
            "source": "Urbanomy, CatBoost, BlocksNet и IduEdu", "is_test_method": True,
            "reason": (reason or "Нет доступных прогнозов.") if value is None else None,
            "map": {"layer": "blocks", "field": key, "available": True, "colors": cfg["colors"],
                    "range": summary["ranges"][key]} if value is not None else None,
        })
    return rows


@lru_cache(maxsize=2)
def _saved_frame(path: Path):
    return gpd.read_parquet(path / "blocks.parquet")


def city_layer(settings, datasets, key, bounds, zoom):
    from .scenario_routes import Baseline

    path, summary = _prepared(settings, Baseline("city", settings).blocks())
    values = _saved_frame(path)
    layer = values.loc[values.site_area.gt(0), [key, "geometry"]].to_crs(4326)
    layer["id"] = layer.index
    result = datasets.frame_collection(layer, "blocks", bounds, zoom, key)
    result["metadata"].update(version=summary["version"], is_test_method=True)
    return result


def _numbers(series):
    return {str(k): float(v) if pd.notna(v) else None for k, v in series.items()}


def project_land(base, selected, buildings, aggregates, walk, road_version, *, zones=None, block_inputs=None, pilot_land=None, local=False):
    """Reuse the city weights' spatial context, even for one selected block."""
    settings = base.settings
    blocks = base.blocks()
    zone = land_influence_ids(blocks, selected.index)
    comparison = {"selected_ids": list(selected.index), "zone_ids": list(zone)}
    try:
        path, summary = _prepared(settings, blocks)
        before = _saved_frame(path) if pilot_land is None else pilot_land
        if pilot_land is not None:
            comparison["estimated_access_ids"] = list(before.loc[zone].connector_m.dropna().index)
        access, network = before.area_accessibility, summary["network"]
        comparison.update(baseline=_numbers(before.land_value.loc[zone]), version=path.name,
                          area=_numbers(before.site_area.loc[zone]))
        if road_version:
            if walk is None:
                raise ValueError("Нет проектной пешеходной сети.")
            access, network = prepare_accessibility(
                blocks, settings.data_dir, settings.artifacts_dir, walk_path=settings.graph_path,
                scenario_walk=walk, scenario_version=road_version,
            )
        after = _predict(settings, base.city(), buildings, access, project_ids=selected.index, aggregates=aggregates,
                         zones=zones, target=zone if local and block_inputs is None else None)
        comparison.update(scenario=_numbers(after.land_value.loc[zone]),
                          network_version=network["version"])
        for label, frame in (("baseline", before), ("scenario", after)):
            comparison[label + "_reasons"] = frame.reason.loc[zone].dropna().to_dict()
            if block_inputs is not None:
                block_inputs[label] = pd.DataFrame(frame.drop(columns="geometry"))
    except Exception as error:
        # A missing optional model or a broken network must not suppress the other five groups.
        logger.exception("Land prediction unavailable")
        comparison["reason"] = str(error) if isinstance(error, ValueError) else "Ошибка прогноза стоимости земли."
    return comparison


def append_land_layers(cfg, evaluation, indicators, layers, block_layers):
    data = evaluation["capitalization"]
    group = next(group for group in evaluation["criteria"] if group["id"] == "investment")
    total = group["components"][0]
    ids = data["zone_ids"]
    area = data.get("area", {})
    total_area = sum(area.values()) if area else None

    def comparison(key, before, after, size):
        if key == "land_change_pct":
            after = 100 * (after - before) / before if before and after is not None else None
            before = 0. if before else None
        elif key == "land_value_per_sqm":
            before = before / size if size and before is not None else None
            after = after / size if size and after is not None else None
        return {"baseline": before, "scenario": after,
                "delta": after - before if before is not None and after is not None else None}

    for key, metric in cfg["metrics"].items():
        rows = {i: comparison(key, data.get("baseline", {}).get(i), data.get("scenario", {}).get(i), area.get(i))
                for i in ids}
        values = [r[k] for r in rows.values() for k in ("baseline", "scenario") if r[k] is not None]
        if values:
            spread = max(abs(r["delta"] or 0.) for r in rows.values()) or 1.
            layers.append({**metric, "id": key, "range": [min(0., min(values)), max(1., max(values))],
                           "delta_range": [-spread, spread], "colors": cfg["colors"]})
            block_layers[key] = rows
        indicators.append({**metric, "id": key, "groups": cfg["groups"], "number": "",
                           **comparison(key, total["baseline"], total["scenario"], total_area),
                           "estimated": dict(baseline=True, scenario=True, delta=True),
                           "layer_id": key if values else None, "reason": total["reason"], "source": group["source"]})
    if "land_value" in block_layers:
        group["layer_id"] = "land_value"
        for component in group["components"]:
            component["layer_id"] = "land_value"
