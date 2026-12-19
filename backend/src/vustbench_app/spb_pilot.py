"""Optional, immutable Petersburg inputs. Resolve local paths only from server configuration."""

import json
from statistics import mean

import geopandas as gpd
from vustbench_core.spb_pilot import ACCESS_SOURCE, ACCESS_TYPES

from . import land

VERSION = "spb-building-1"


def folder(settings):
    return settings.data_dir / "supplemental" / VERSION


def drive_path(settings):
    return settings.data_dir / "supplemental/network/drive-2024.urbangraph"


def snapshot(settings, prepared):
    root = folder(settings)
    if not (root / "model.json").is_file():
        return None
    model = json.loads((root / "model.json").read_text())
    files = {settings.graph_path: model["walk_sha256"], drive_path(settings): model["car_sha256"]}
    files.update({settings.data_dir / "services" / (k + ".geojson"): v for k, v in model["targets"].items()})
    files.update({root / name: model["hashes"][name] for name in ("services.parquet", "land.parquet")})
    if (model["version"] != VERSION or model["land_version"] != prepared
            or any(not p or not p.is_file() or land._sha(p) != digest for p, digest in files.items())):
        return None
    return model


def configure(passport, norms, model, selected):
    passport["spb_pilot"] = model
    times = model["calibration"]
    modes = passport["transport"]
    source = "IduEdu, среднее время до ближайших целей по населению Петербурга, " + VERSION
    modes.setdefault("car", dict(target_types=["hospital"], thresholds={"hospital": times["hospital"]["p90"]},
                                 source=source, threshold_source="90-й процентиль времени до больницы по городу"))
    for mode in modes.values():
        kinds = mode.get("target_types", [])
        if kinds and all(k in times for k in kinds) and "delay_scale_minutes" not in mode:
            mode.update(delay_scale_minutes=mean(times[k]["mean"] for k in kinds), delay_source=source)
    for kind in sorted(ACCESS_TYPES):
        norms[kind] = dict(name=kind, accessibility=times[kind]["p90"], source=ACCESS_SOURCE)
    passport["service_types"] = sorted(set(passport["service_types"]) | set(model["services"]))
    if not passport.get("rules"):
        passport["rules"] = [dict(id="zoned-placement", name="Размещение в квартале и функциональной зоне",
                                  field="zoned_placement", operator="in", limit=[True], unit="да/нет",
                                  mandatory=True, version=VERSION, block_ids=list(selected.index),
                                  source="Условие задания по границам кварталов и функциональных зон. Проверка не является правовым заключением.")]


def service_layers(root):
    frame = gpd.read_parquet(root / "services.parquet")
    frame.index = "osm:" + frame.ref
    frame["id"] = frame.index
    return frame.groupby("service_type")
