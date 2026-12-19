"""Подготовка независимых оценок по файлам исходного города."""

from functools import cached_property
import json
import logging

import geopandas as gp
import numpy as np
import pandas as pd

from vustbench_core import city_estimates as est, footprints
from vustbench_core.aggregation import building_blocks
from vustbench_core.scenario_provision import METHOD as PROVISION_METHOD
from vustbench_core.building_inputs import prepare_buildings
from vustbench_core.intermodal import prepare_accessibility, public_transport_path


def network_blocks(settings):
    # Те же геометрии, что использовались для подготовки осей IduEdu.
    from .scenario_routes import _file_signature, _source_blocks
    return _source_blocks(_file_signature(settings.data_dir / "blocks.geojson"))


def transit_path(settings):
    return public_transport_path(network_blocks(settings), settings.data_dir, settings.artifacts_dir)


class CityEstimates:
    def __init__(self, store):
        self.store = store
        self.settings = store.settings
        self.city = store.datasets.city
        self.crs = self.city.blocks.estimate_utm_crs()

    @cached_property
    def membership(self):
        return building_blocks(self.city, self.settings.artifacts_dir)

    @cached_property
    def footprint(self):
        blocks = self.city.blocks.to_crs(self.crs)
        occupied = pd.Series(blocks.index.isin(self.membership.dropna()), index=blocks.index)
        return est.footprint(blocks, occupied)

    def layer(self, name):
        return gp.read_file(self.settings.data_dir / name).to_crs(self.crs)

    @cached_property
    def zones(self):
        rules = json.loads((self.settings.data_dir / "land_use_rules.json").read_text(encoding="utf-8-sig"))
        return est.classify_zones(self.layer("functional_zones.geojson"), rules)

    @cached_property
    def spatial(self):
        if self.store.profile.get("provision_method") != PROVISION_METHOD:
            return None
        return footprints.building_areas(self.city.blocks.to_crs(self.crs).geometry,
                                         prepare_buildings(self.city.buildings, self.crs))

    @cached_property
    def areas(self):
        return footprints.spatial_indicators(self.spatial)[0]

    @cached_property
    def zoned(self):
        path = self.settings.data_dir / "scenario_passport.json"
        rules = json.loads(path.read_text(encoding="utf-8-sig")).get("rules", []) if path.is_file() else []
        from vustbench_core.scenario_calculation import restricted_areas
        return footprints.spatial_indicators(self.spatial, self.zones, restricted_areas(rules, self.crs))[0]

    @cached_property
    def potential(self):
        return est.potential(self.zones, self.footprint[1], self.footprint[2])

    def connectivity(self, block_times=None):
        settings = self.settings
        blocks = network_blocks(settings)
        _, meta = prepare_accessibility(blocks, settings.data_dir, settings.artifacts_dir, walk_path=settings.graph_path)
        folder = settings.artifacts_dir / "intermodal" / meta["version"]
        frame = pd.read_parquet(folder / "blocks.parquet")
        matrix = np.load(folder / "time_min.npy", mmap_mode="r")
        areas = blocks.to_crs(32636).area
        areas = areas[areas.gt(0)]
        pop = self.city.buildings.population_balanced
        weights = pop.groupby(self.membership).sum().reindex(areas.index, fill_value=0)
        result = est.connectivity(matrix, areas, weights, frame.can_board, pop.sum(), block_times=block_times)
        result["details"]["network"] = meta["version"]
        return result

    def calculate(self, method, field):
        if field in ("1.3", "1.4", "1.5", "1.6") and self.spatial is not None:
            potential = method == "potential"
            total = (self.zoned if potential else self.areas)[field].sum(skipna=False)
            if pd.isna(total):
                raise ValueError("Нет полных полигонов зданий для расчёта площади.")
            basis = footprints.POTENTIAL if potential else footprints.BASIS
            excluded = self.spatial[2].attrs.get("excluded_count", 0)
            if excluded:
                basis += f" Исключено вырожденных контуров зданий без площади: {excluded}."
            return est.estimate(total, basis, excluded_count=excluded)
        if method == "footprint":
            return self.footprint[3][field]
        if method == "potential":
            return self.potential[field]
        if method == "parks":
            return est.parks(self.footprint[0], self.layer("services/park.geojson"))
        if method == "pressure":
            return est.pressure(self.footprint[0], self.zones, self.layer("services/landfill.geojson"))
        if method == "connectivity":
            return self.connectivity()
        if method == "housing":
            return est.housing(prepare_buildings(self.city.buildings, self.crs))
        raise ValueError("Неизвестный метод оценки.")

    def prepare(self, definition):
        version = self.store.city_input_version(definition)
        previous = self.store.statistics.get("items", {}).get(definition["id"], {})
        if previous.get("version") == version and previous.get("value") is not None:
            return previous
        missing = [name for name, value in version["files"].items() if not value]
        if missing:
            return dict(version=version, reason="Нет источников " + ", ".join(missing))
        try:
            result = self.calculate(definition["method"], definition["result_field"])
            return dict(version=version, **result)
        except (ValueError, FileNotFoundError) as error:
            return dict(version=version, reason=str(error))
        except Exception:
            logging.exception("Ошибка оценки %s", definition["id"])
            return dict(version=version, reason="Ошибка обработки исходных слоёв.", status="failed")


def scenario_connectivity(settings, blocks, evaluation):
    """Use the fixed city matrix, changing only the residential origins inside the contour."""
    version = (evaluation["capitalization"] or {}).get("network_version")
    key = "indicator:50"
    try:
        folder = settings.artifacts_dir / "intermodal" / (version or "missing")
        boarding = pd.read_parquet(folder / "blocks.parquet").can_board
        matrix = np.load(folder / "time_min.npy", mmap_mode="r")
        areas = blocks.to_crs(32636).area
        areas = areas[areas.gt(0)]
    except (OSError, ValueError, AttributeError):
        for state in evaluation["records"]:
            state.indicators[key]["reason"] = "Нет совместимой матрицы интермодальных маршрутов."
        return
    for state, measures in zip(evaluation["records"], evaluation["measures"]):
        times = {}
        weights = measures.population.reindex(areas.index, fill_value=0)
        try:
            if weights.isna().any():
                raise ValueError("Нет данных о населении части кварталов.")
            result = est.connectivity(matrix, areas, weights, boarding, weights.sum(), block_times=times)
        except ValueError as error:
            state.indicators[key]["reason"] = str(error)
            continue
        state.indicators[key].update(value=result["value"], is_estimated=True, reason=None,
                                     source=result["details"]["basis"], network_version=version)
        measures[key] = pd.Series(times, dtype=float)
