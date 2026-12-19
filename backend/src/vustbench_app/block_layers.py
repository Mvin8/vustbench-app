"""Подготовка квартальных слоёв для доступных пространственных показателей города."""

from functools import cached_property
import hashlib
import logging

import geopandas as gp
import iduedu
import numpy as np
import pandas as pd
import shapely as sh

from vustbench_core import block_indicators as spatial
from vustbench_core.building_inputs import prepare_buildings
from vustbench_core.datasets import read_geometry
from .supplemental import read


def verified_file(paths, expected):
    for path in paths:
        if path.is_file():
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == expected:
                    return path
    raise ValueError("Нет проверенного источника квартальной детализации.")


def route_roads(path, crs):
    elements = read(path)["elements"]
    tags = {w["id"]: w["tags"] for w in elements if w["type"] == "way" and w.get("tags", {}).get("highway")}
    roads = {}
    for route in elements:
        if route["type"] != "relation" or route.get("tags", {}).get("route") not in {"bus", "trolleybus", "share_taxi"}:
            continue
        for member in route["members"]:
            key = member["ref"]
            if member["type"] != "way" or key in roads or key not in tags or member.get("role"):
                continue
            points = [(p["lon"], p["lat"]) for p in member.get("geometry", []) if p]
            if len(points) >= 2:
                roads[key] = dict(geometry=sh.LineString(points), lit=tags[key].get("lit"),
                                  smoothness=tags[key].get("smoothness"))
    return gp.GeoDataFrame(list(roads.values()), geometry="geometry", crs=4326).to_crs(crs)


class BlockLayers:
    def __init__(self, estimates, frame):
        self.estimates = estimates
        self.settings = estimates.settings
        self.blocks = frame.loc[frame.area_km2.gt(0)].to_crs(estimates.crs).geometry.make_valid()
        self.occupied = frame.building_count.gt(0)

    @cached_property
    def areas(self):
        return spatial.exclusive_areas(self.blocks, self.occupied)

    @cached_property
    def stops(self):
        return self.estimates.layer("services/bus_stop.geojson")

    @cached_property
    def residents(self):
        buildings = self.estimates.city.buildings
        return buildings.loc[buildings.population_balanced.gt(0)].to_crs(self.estimates.crs)

    @cached_property
    def metrics(self):
        return read(self.settings.data_dir / "supplemental/analysis/metrics.json")

    @cached_property
    def drive(self):
        root = self.settings.data_dir / "supplemental"
        year = int(read(root / "snapshot.json")["year"])
        prefix = root / "network" / f"drive-{year}"
        doc = read(prefix.with_name(prefix.name + "-results.json"))
        graph = iduedu.read_urban_graph(verified_file([prefix.with_suffix(".urbangraph")], doc["sha256"]))
        return spatial.drive_layers(graph, self.residents, self.estimates.membership, self.stops, self.blocks, doc["refs"])

    @cached_property
    def roads(self):
        osm = self.settings.artifacts_dir / "intermodal/osm"
        path = verified_file(osm.glob("routes_*.json"), self.metrics["osm_sha"])
        return spatial.road_quality(self.blocks, route_roads(path, self.estimates.crs))

    @cached_property
    def land(self):
        return spatial.land_layers(self.areas, self.occupied.reindex(self.areas.index))

    @cached_property
    def potential(self):
        return spatial.land_layers(self.areas, self.occupied.reindex(self.areas.index),
                                   self.estimates.zones)

    def calculate(self, definition, row):
        number = row["number"]
        method = definition.get("method")
        if number in ("1.3", "1.4", "1.5", "1.6") and self.estimates.spatial is not None:
            return (self.estimates.zoned if method == "potential" else self.estimates.areas)[number]
        if method == "footprint":
            return self.land[number]
        if method == "potential":
            return self.potential[number]
        if method == "parks":
            return spatial.covered_area(self.areas, self.estimates.layer("services/park.geojson").geometry) / 1e6
        if method == "pressure":
            zones = self.estimates.zones
            sources = pd.concat([zones.loc[zones.land_use.eq("INDUSTRIAL")].geometry,
                                 self.estimates.layer("services/landfill.geojson").geometry])
            return (100 * spatial.covered_area(self.areas, sources) / self.areas.area).clip(0, 100)
        if method == "housing":
            buildings = prepare_buildings(self.estimates.city.buildings, self.estimates.crs)
            return spatial.housing_share(buildings, row["details"]["threshold"], self.estimates.membership)
        if method == "connectivity":
            values = {}
            self.estimates.connectivity(block_times=values)
            return pd.Series(values, dtype=float)
        if definition["calculator"] == "service_count":
            layer = read_geometry(self.settings.data_dir / "services" / (definition["service"] + ".geojson"), "s")
            ids = spatial.membership(layer.to_crs(self.estimates.crs), self.blocks)
            return ids.value_counts().reindex(self.blocks.index, fill_value=0)
        if number == "1.9":
            return spatial.stop_equipment(self.stops, self.blocks)
        if number in {"6.1", "6.3", "6.5"}:
            return self.drive[number]
        if number in {"6.12", "7.7"}:
            return self.roads[number]
        if number == "6.10":
            path = self.settings.artifacts_dir / "intermodal" / self.metrics["intermodal"] / "intermodal.urbangraph"
            graph = iduedu.read_urban_graph(verified_file([path], self.metrics["network_sha"]))
            return spatial.airport_layer(graph, self.residents, self.estimates.membership, self.stops,
                                         self.metrics["airport"]["minutes"])


def prepare_layers(estimates, frame, previous, cached, walking, definitions):
    store = estimates.store
    layers = None
    info = {}
    rows = {r["id"]: r for r in store.publication()["items"]}
    for definition in definitions:
        key = definition["id"]
        row = rows.get(key)
        if not row:
            continue
        version = store.layer_version(definition, row)
        if not version:
            continue
        try:
            if key in cached and previous.get(key, {}).get("version") == version:
                values = cached[key]
            elif key in walking:
                values = walking[key]
            else:
                if layers is None:
                    layers = BlockLayers(estimates, frame)
                values = layers.calculate(definition, row)
            if values is None:
                continue
            values = values.reindex(frame.index).where(frame.area_km2.gt(0))
            known = values.dropna()
            if known.empty:
                continue
            if not np.isfinite(known).all() or known.min() < 0:
                raise ValueError("Некорректные квартальные значения.")
            upper = {"б.р.": 1, "%": 100}.get(row["unit"])
            if upper is None:
                upper = max(10 ** -row["precision"], float(known[known.gt(0)].quantile(0.99)) if known.max() else 0)
            frame[key] = values
            info[key] = dict(version=version, count=len(known), missing=len(known) < int(frame.area_km2.gt(0).sum()),
                             upper=upper, capped=bool(known.max() > upper))
        except Exception:
            logging.exception("Не удалось подготовить квартальный слой %s", key)
    return info
