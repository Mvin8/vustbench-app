"""Проверка локального набора для экологического модуля Петербурга."""
from base64 import b64encode
from functools import lru_cache
import json
from importlib.metadata import version

import geopandas as gpd
import numpy as np
import pandas as pd

from .land import _sha

DATASET = "ecology-spb-1"
INPUTS = ("blocks.geojson", "buildings.geojson", "services/park.geojson", "bn_service_types.json",
          "walk.urbangraph", "supplemental/network/drive-2024.urbangraph")
LAYERS = {"buildings.parquet": "building_row", "parks.parquet": "park_row", "road_sources.parquet": "edge_row"}


def snapshot(data):
    folder = data / "supplemental" / DATASET
    path = folder / "manifest.json"
    try:
        manifest = json.loads(path.read_text())
        if (manifest["id"] != DATASET or manifest["objectnat"] != version("objectnat")
                or manifest["crs"] != "EPSG:32636"):
            raise ValueError("Несовместимая версия экологических данных.")
        for name in INPUTS:
            if _sha(data / name) != manifest["inputs_sha256"][name]:
                raise ValueError(f"Изменён исходный файл экологической модели {name}.")
        for name in (*LAYERS, "osm_lanes.parquet", "excluded_buildings.csv"):
            if _sha(folder / name) != manifest["files"][name]["sha256"]:
                raise ValueError(f"Повреждён экологический слой {name}.")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Недоступны данные {DATASET}: {exc}") from exc
    return dict(id=DATASET, sha256=_sha(path), manifest=manifest)


def load(data, source, buildings, parks):
    if snapshot(data) != source:
        raise ValueError("Изменились экологические данные. Создайте новое задание.")
    folder = data / "supplemental" / DATASET
    manifest = source["manifest"]

    def layer(filename):
        table = gpd.read_parquet(folder / filename).set_index(LAYERS[filename], verify_integrity=True)
        if (len(table) != manifest["files"][filename]["rows"] or table.crs != manifest["crs"]
                or table.empty or not table.geometry.is_valid.all() or table.geometry.is_empty.any()):
            raise ValueError(f"Неверный слой {filename}.")
        return table

    homes = layer("buildings.parquet")
    homes.index = "b:" + homes.index.astype(str)
    excluded = pd.read_csv(folder / "excluded_buildings.csv")
    omitted = "b:" + excluded.building_row.astype(str)
    if (set(buildings.index) != set(homes.index) | set(omitted) or not homes.index.intersection(omitted).empty
            or not homes.population_balanced.eq(buildings.loc[homes.index, "population_balanced"]).all()
            or not np.isfinite(homes.height_m).all() or not homes.height_m.gt(0).all()):
        raise ValueError("Здания экологического слоя не совпадают с исходными.")
    sites = layer("parks.parquet")
    sites.index = "s:park:" + sites.index.astype(str)
    if parks is None or not sites.capacity.eq(parks.capacity.reindex(sites.index)).all():
        raise ValueError("Парки экологического слоя не совпадают с исходными.")
    roads = layer("road_sources.parquet")
    if not np.isfinite(roads[["source_noise_db", "geometric_mean_freq_hz"]]).all().all():
        raise ValueError("Не заданы характеристики дорожного шума.")
    return homes[["height_m", "geometry"]], roads


def map_detail(data, result, metric, state, lon, lat):
    from pyproj import Transformer

    passport = result["passport"]
    source = passport.get("environment_source")
    if not source or source.get("id") != DATASET or "environment" not in result:
        raise FileNotFoundError(metric)
    if snapshot(data) != source:
        raise ValueError("Экологические данные изменились с момента расчёта.")
    west, south, east, north = result["environment"]["bounds"]
    if not (west <= lon <= east and south <= lat <= north):
        raise ValueError("За пределами зоны оценки. Вернитесь к проекту.")
    x, y = Transformer.from_crs(4326, source["manifest"]["crs"], always_xy=True).transform(lon, lat)
    params = next(m["parameters"] for m in passport["building_evaluation"]["modules"] if m["id"] == "environment")
    return _detail(data / "supplemental" / DATASET, source["sha256"], json.dumps(params),
                   json.dumps(result["building_layers"][state]["features"]) if state == "scenario" else "[]",
                   tuple(f["properties"]["id"] for f in result["building_layers"]["baseline"]["features"])
                   if state == "scenario" else (), metric, (round(x/96)*96, round(y/96)*96))


@lru_cache(maxsize=1)
def _layers(folder, signature):
    homes = gpd.read_parquet(folder / "buildings.parquet", columns=["geometry", "height_m", "building_row"])
    homes.index = "b:" + homes.pop("building_row").astype(str)
    return homes, gpd.read_parquet(folder / "road_sources.parquet")


@lru_cache(maxsize=8)
def _detail(folder, signature, parameters, additions, removed, metric, center):
    from pyproj import Transformer
    from vustbench_core.environment import obstacles
    from vustbench_core.environment_detail import detail

    homes, roads = _layers(folder, signature)
    params = json.loads(parameters)
    if removed:
        homes = homes.drop(list(removed), errors="ignore")
    features = json.loads(additions)
    if features:
        project = gpd.GeoDataFrame.from_features(features, crs=4326).set_index("id")
        homes = pd.concat([homes, obstacles(project, roads.crs, params)])
    buildings, corners, values, times, frames = detail(homes, roads, params, center, metric)
    buildings["id"] = buildings.index
    transform = Transformer.from_crs(homes.crs, 4326, always_xy=True)
    # Сетка в десятых долях дБ сверх порога или в десятых долях часа.
    low = params["target_noise_db"] if metric == "noise" else 0
    pixels = np.rint((values - low) * 10).astype("<u2")
    return dict(buildings=json.loads(buildings.to_crs(4326).to_json(drop_id=True)),
                coordinates=[transform.transform(*p) for p in corners], size=len(values),
                pixels=b64encode(pixels.tobytes()).decode(), low=low,
                date=params["date"], times=[str(t) + "Z" for t in times],
                frames=[b64encode(frame.tobytes()).decode() for frame in frames])
