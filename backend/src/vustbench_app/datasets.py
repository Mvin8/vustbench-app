"""Cached geospatial input/result views; no evaluation model lives here."""

from collections import OrderedDict
import json
from threading import RLock
from typing import Any

import geopandas as gpd
import pandas as pd
from shapely.geometry import box
from vustbench_core.building_inputs import BLOCK_STATISTICS_VERSION, estimated_mask
from vustbench_core.aggregation import building_blocks, combined_provision

from .runs import RunStore
from .settings import Settings


MIN_BUILDING_ZOOM = 12


class DatasetStore:
    def __init__(self, settings: Settings, runs: RunStore):
        self.settings = settings
        self.runs = runs
        self._city = None
        self._catalog: list[dict[str, Any]] | None = None
        self._frames: OrderedDict[tuple, gpd.GeoDataFrame] = OrderedDict()
        self._lock = RLock()

    @property
    def city(self):
        with self._lock:
            if self._city is None:
                from vustbench_core import load_city

                self._city = load_city(self.settings.data_dir)
            return self._city

    def city_metadata(self) -> dict[str, Any]:
        return {**self.city.metadata, "bounds": list(self.city.bounds4326)}

    def catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._catalog is None:
                from vustbench_core import load_catalog

                self._catalog = load_catalog(self.settings.data_dir)
            return self._catalog

    def _frame(self, layer: str, service: str, run_id: str | None) -> gpd.GeoDataFrame:
        # Result records are immutable after completion; only cache completed frames.
        key = (layer, service if layer == "services" else None, run_id)
        with self._lock:
            if key in self._frames:
                self._frames.move_to_end(key)
                return self._frames[key]
            if run_id and (layer != "blocks" or (self.runs.directory(run_id) / "blocks.parquet").is_file()):
                frame = gpd.read_parquet(self.runs.directory(run_id) / f"{layer}.parquet")
            elif layer == "buildings":
                frame = self.city.buildings
            elif layer == "blocks":
                city = self.city
                population = city.buildings.population.groupby(building_blocks(city, self.settings.artifacts_dir)).sum()
                frame = city.blocks.assign(population=population.reindex(city.blocks.index, fill_value=0))
            else:
                from vustbench_core import load_services

                frame = load_services(self.settings.data_dir, service)
            frame = frame.to_crs(4326).copy()
            if "id" not in frame:
                frame["id"] = frame.index.astype(str)
            if layer == "buildings" and "population" not in frame and "population_balanced" in frame:
                frame["population"] = frame["population_balanced"]
            # Index construction is cached, rather than repeated per viewport.
            _ = frame.sindex
            self._frames[key] = frame
            while len(self._frames) > 8:
                self._frames.popitem(last=False)
            return frame

    def layer(
        self, layer: str, service: str, run_id: str | None, bbox: tuple[float, float, float, float] | None,
        zoom: float,
        value_field: str | None = None,
    ) -> dict[str, Any]:
        if layer == "buildings" and zoom < MIN_BUILDING_ZOOM:
            return self._collection([], 0, zoom, min_zoom=MIN_BUILDING_ZOOM)
        frame = self._frame(layer, service, run_id)
        return self.frame_collection(frame, layer, bbox, zoom, value_field)

    def block_statistics_path(self):
        return self.settings.artifacts_dir / "inputs" / self.city.metadata["data_version"] / f"{BLOCK_STATISTICS_VERSION}.parquet"

    def block_statistics_layer(self, field, bbox, zoom, *, estimated=False):
        path = self.block_statistics_path()
        key = ("block_statistics", path, path.stat().st_mtime_ns)
        with self._lock:
            if key not in self._frames:
                frame = gpd.read_parquet(path).to_crs(4326)
                self._frames[key] = frame.loc[frame.geom_type.isin(["Polygon", "MultiPolygon"]) & frame.area_km2.gt(0)]
                while len(self._frames) > 8:
                    self._frames.popitem(last=False)
            frame = self._frames[key]
        if field not in frame:
            raise ValueError("Нет квартальных значений.")
        layer = frame.assign(is_estimated=frame[field].notna() if estimated else estimated_mask(frame, field))
        return self.frame_collection(layer, "blocks", bbox, zoom, field, extra_fields=["is_estimated"])

    def provision_layer(self, layer, sources, bbox, zoom, value_field, method=None):
        if layer == "buildings" and zoom < MIN_BUILDING_ZOOM:
            return self._collection([], 0, zoom, min_zoom=MIN_BUILDING_ZOOM)
        key = ("provision_group", method, layer, tuple(run["id"] for _, run in sources))
        with self._lock:
            if key not in self._frames:
                frames = [source.datasets._frame(layer, run["service"], run["id"]) for source, run in sources]
                combined = (pd.concat(frames, ignore_index=True) if layer == "services" else combined_provision(frames, method))
                _ = combined.sindex
                self._frames[key] = combined
            self._frames.move_to_end(key)
            frame = self._frames[key]
            while len(self._frames) > 8:
                self._frames.popitem(last=False)
        return self.frame_collection(frame, layer, bbox, zoom, value_field)

    def frame_collection(self, frame: gpd.GeoDataFrame, layer: str, bbox, zoom: float,
                         value_field: str | None = None, extra_fields: list[str] | None = None) -> dict[str, Any]:
        if bbox is not None:
            indices = frame.sindex.query(box(*bbox), predicate="intersects")
            frame = frame.iloc[indices]
        matched = len(frame)
        frame = frame.iloc[: self.settings.max_layer_features]
        fields = {
            "buildings": ["id", "population", "demand", "provision_value", "supplied_demands_within", "demand_left"],
            "services": ["id", "capacity", "capacity_estimated", "capacity_source", "service_load", "load_ratio"],
            "blocks": ["id", "population", "demand", "supplied_demands_within", "demand_left", "provision_value"],
        }[layer]
        if value_field and value_field not in fields:
            fields.append(value_field)
        fields.extend(extra_fields or [])
        frame = frame[[column for column in fields if column in frame] + [frame.geometry.name]].copy()
        if layer == "services":
            # Facilities can be footprints; the map displays service markers.
            # Keep the original source/result geometries in the cache and on disk.
            frame.geometry = frame.geometry.representative_point()
        result = json.loads(frame.to_json(na="null", drop_id=True))
        result["metadata"] = self._metadata(len(result["features"]), matched, zoom)
        return result

    def _metadata(self, returned: int, matched: int, zoom: float, **extra) -> dict[str, Any]:
        return {
            "returned_count": returned,
            "matched_count": matched,
            "limit": self.settings.max_layer_features,
            "truncated": matched > returned,
            "zoom": zoom,
            **extra,
        }

    def _collection(self, features: list, matched: int, zoom: float, **extra) -> dict[str, Any]:
        return {
            "type": "FeatureCollection", "features": features,
            "metadata": self._metadata(len(features), matched, zoom, **extra),
        }
