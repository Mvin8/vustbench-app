"""Расчёт ObjectNat по зданиям, агрегация по кварталам и поддержка прежнего квартального метода."""

from functools import cached_property
import hashlib
from importlib.metadata import version
import json
import logging
from pathlib import Path
from statistics import mean
from tempfile import NamedTemporaryFile

import geopandas as gpd
import iduedu
import pandas as pd

from vustbench_core.block_provision import METHOD, WALK_MATRIX_VERSION, block_population, block_capacity, competitive_counts, walk_matrix
from vustbench_core.scenario_provision import METHOD as BUILDING_METHOD, provision_totals, provision_values
from vustbench_core.catalog import CAPACITY_POLICY, fallback_capacity, read_catalog, service_path, validate_norms
from vustbench_core.datasets import load_services, service_capacities
from vustbench_core.scenario import membership
from vustbench_core.spb_pilot import ACCESS_SOURCE, ACCESS_TYPES, access_counts

from . import land, spb_pilot
from .datasets import DatasetStore
from .indicators import IndicatorStore, provision_services
from .runs import RunStore


class BlockProvision:
    @classmethod
    def for_settings(cls, settings):
        runs = RunStore(settings.artifacts_dir)
        return cls(IndicatorStore(settings, DatasetStore(settings, runs), runs))

    def __init__(self, store, method=BUILDING_METHOD):
        self.store = store
        settings = store.settings
        data = settings.data_dir
        self.method = method
        self.root = settings.artifacts_dir / method
        self.walk = settings.graph_path or data / "walk.urbangraph"
        self.blocks = store.datasets.city.blocks
        self.norms = {row["name"]: row for row in read_catalog(data)}
        for kind, source in store.profile.get("norm_aliases", {}).items():
            if source in self.norms:
                self.norms[kind] = dict(self.norms[source], name=kind, norm_source=source, pilot=True)
        self.model = None
        supplement = {}
        if land.applies_to_city(settings) and (spb_pilot.folder(settings) / "model.json").is_file():
            from .scenario_routes import Baseline
            prepared = land.scenario_inputs(settings, Baseline("city", settings).blocks()).get("prepared")
            self.model = spb_pilot.snapshot(settings, prepared)
            if self.model:
                supplement = dict(iter(spb_pilot.service_layers(spb_pilot.folder(settings))))
        definitions = store.definitions() + store.social_services()
        required = {s for d in definitions for s in provision_services(d)}
        self.layers, self.errors, self.sources = {}, {}, {}
        hashes = {}
        for kind in sorted(required):
            path = service_path(data, kind)
            if not path.is_file() and kind not in supplement:
                continue
            if path.is_file():
                hashes[kind] = land._sha(path)
            self.sources[kind] = []
            try:
                norm = self.norms.get(kind)
                if kind not in ACCESS_TYPES:
                    if not norm:
                        raise ValueError("Нет местного норматива спроса и доступности.")
                    validate_norms(norm)
                parts = []
                if path.is_file():
                    policy = store.profile.get("service_policies", {}).get(kind)
                    parts.append(load_services(data, kind, policy=policy, norm=norm))
                    self.sources[kind].append(f"services/{path.name}")
                if kind in supplement:
                    extra = supplement[kind].to_crs(4326)
                    parts.append(extra if kind in ACCESS_TYPES else service_capacities(extra, kind, norm))
                    self.sources[kind].append(f"supplemental/{spb_pilot.VERSION}/services.parquet")
                layer = parts[0] if len(parts) == 1 else pd.concat(parts)
                if "ref" in layer or "source_id" in layer:
                    refs = layer.get("ref", pd.Series(index=layer.index, dtype="string"))
                    if "source_id" in layer:
                        refs = refs.combine_first(layer["source_id"].astype("string"))
                    layer = layer.loc[refs.isna() | ~refs.duplicated()]
                layer = layer.loc[~layer.index.duplicated()]
                layer = layer.assign(block_id=membership(layer, self.blocks))
                if not layer.block_id.notna().any():
                    raise ValueError("В кварталах нет пригодных объектов.")
                self.layers[kind] = layer
            except (TypeError, KeyError, ValueError, OSError, RuntimeError) as exc:
                self.errors[kind] = str(exc)
        self.available = sorted(self.layers.keys() - ACCESS_TYPES)
        self.inputs = dict(method=method, mode="walk", iduedu=iduedu.__version__,
                           city=store.datasets.city.metadata["data_version"], layers=hashes,
                           walk=land._sha(self.walk) if self.walk.is_file() else None,
                           supplement=self.model, policies=store.profile.get("service_policies"),
                           norms=self.norms, available=self.available)
        if method == METHOD:
            self.inputs.update(blocksnet=version("blocksnet"), allocation=METHOD)
        else:
            self.inputs.update(objectnat=version("objectnat"))
        self.version = hashlib.sha256(json.dumps(self.inputs, sort_keys=True).encode()).hexdigest()
        self.directory = self.root / self.version
        # Общий каталог зависит от исходных данных. Масштаб разделяет файлы одного сервиса.
        scales = store.profile.get("demand_scales", {})
        if method == BUILDING_METHOD and scales:
            self.norms = {k: dict(v, demand_scale=scales[k]) if k in scales else v
                          for k, v in self.norms.items()}
            self.version = hashlib.sha256(json.dumps([self.version, scales], sort_keys=True).encode()).hexdigest()

    def _filename(self, key):
        scale = self.norms.get(key.split(".")[0], {}).get("demand_scale", 1)
        return f"{key}.units-{scale}.parquet" if scale != 1 else f"{key}.parquet"

    def configure(self, passport, norms):
        norms.update({s: self.norms[s] for s in self.available})
        passport.update(provision_method=self.method, provision_version=self.version, provision_types=self.available,
                        service_types=sorted(set(self.available) | (self.layers.keys() & ACCESS_TYPES & norms.keys())))

    @cached_property
    def detail(self):
        return BlockProvision(self.store, BUILDING_METHOD)

    def building_counts(self, kind, norm, buildings):
        if self.method == METHOD:
            if norm != self.norms.get(kind):
                return None
            return self.detail.building_counts(kind, self.detail.norms[kind], buildings)
        path = self.directory / self._filename(f"{kind}.buildings")
        if norm != self.norms.get(kind) or not path.is_file():
            return None
        counts = pd.read_parquet(path)
        return counts if counts.index.equals(buildings.index) else None

    @cached_property
    def matrix(self):
        if not self.walk.is_file():
            raise ValueError("Нет пешеходного графа.")
        return walk_matrix(self.blocks, None, directory=self.store.settings.artifacts_dir / WALK_MATRIX_VERSION,
                           walk_path=self.walk)

    def allocate(self, kind, population, capacity, norm, **trace):
        """One fixed city matrix. Only blocks with a polygon participate in the benchmark."""
        if norm != self.norms.get(kind) or not population.index.equals(capacity.index):
            raise ValueError("Несовместимые входы квартальной обеспеченности.")
        ids = self.blocks.index
        if not population.index.isin(ids).all():
            raise ValueError("Неизвестный квартал.")
        # Align both states on the same matrix, excluding points with no polygonal boundary.
        demand_inputs = population.reindex(ids, fill_value=0).astype(float)
        seats = capacity.reindex(ids, fill_value=0)
        if trace:
            # В кэше города нет связей конкретного проекта с поставщиками.
            return competitive_counts(demand_inputs, seats, self.matrix, norm, **trace).reindex(population.index)
        facts = pd.DataFrame(dict(population=demand_inputs, capacity=seats))
        digest = hashlib.sha256(pd.util.hash_pandas_object(facts).values.tobytes()).hexdigest()
        folder = self.directory / "allocations" / digest
        path = folder / self._filename(kind)
        if path.is_file():
            data = pd.read_parquet(path)
            if data.index.equals(ids):
                return data.reindex(population.index)
        data = competitive_counts(demand_inputs, seats, self.matrix, norm)
        self._save(kind, data, folder)
        return data.reindex(population.index)

    def project_calculator(self, block_ids, input_hashes, keep_services, recovery=None, *, cache=None):
        """Reuse matching service inputs for either state of the benchmark."""
        if self.method == METHOD:
            return self.allocate
        inputs = [sorted(block_ids), input_hashes, keep_services]
        if recovery:
            inputs.append(recovery)
        signature = json.dumps(inputs, sort_keys=True)
        folder = self.directory / "projects" / hashlib.sha256(signature.encode()).hexdigest()

        def calculate(kind, buildings, layer, norm, graph, *, project_ids=(), contributions=None):
            trace = dict(project_ids=project_ids, contributions=contributions) if contributions is not None else {}
            if (graph is None or norm != self.norms.get(kind) or kind not in self.available
                    or (trace and set(project_ids) != set(block_ids))):
                return provision_totals(buildings, layer, norm, graph, **trace)
            # Для карты сохраняем назначения вместе с числами того же запуска.
            key = f"{kind}.providers" if trace else kind
            path = folder / self._filename(key)
            if path.is_file():
                counts = pd.read_parquet(path, use_threads=False)
                if counts.index.equals(buildings.index) and (not trace or "providers" in counts.attrs):
                    if trace:
                        contributions.update(counts.attrs.pop("providers"))
                    return counts, None
            if cache is not None:
                trace["routes"] = (cache, [kind, norm], not input_hashes)
            counts, reason = provision_totals(buildings, layer, norm, graph, **trace)
            if counts is not None:
                if trace:
                    counts.attrs["providers"] = list(contributions.items())
                self._save(key, counts, folder)
                counts.attrs.pop("providers", None)
            return counts, reason

        return calculate

    def counts(self):
        output = {}
        for kind in self.layers:
            file = self.directory / self._filename(kind)
            if file.is_file() and (self.method == METHOD or kind in ACCESS_TYPES or (self.directory / self._filename(f"{kind}.buildings")).is_file()):
                counts = pd.read_parquet(file)
                if counts.index.equals(self.blocks.index):
                    output[kind] = counts
        return output

    def _save(self, kind, counts, folder=None):
        folder = folder or self.directory
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=folder, delete=False) as tmp:
            counts.to_parquet(tmp.name)
        Path(tmp.name).replace(folder / self._filename(kind))

    @cached_property
    def buildings(self):
        homes = self.store.datasets.city.buildings
        return homes.assign(block_id=membership(homes, self.blocks))

    def prepare(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "inputs.json").write_text(json.dumps(self.inputs, ensure_ascii=False))
        self.__dict__.pop("totals", None)
        self.__dict__.pop("support_inputs", None)
        if self.method == METHOD:
            # The independent building layer never supplies inputs to the benchmark.
            failures = self.detail.prepare()
        else:
            failures = 0
        done = self.counts()
        if self.layers.keys() <= done.keys():
            return failures
        buildings = self.buildings
        needs_graph = self.method == BUILDING_METHOD or bool((self.layers.keys() & ACCESS_TYPES) - done.keys())
        graph = iduedu.read_urban_graph(self.walk) if needs_graph and self.walk.is_file() else None
        if self.method == METHOD:
            from .scenario_routes import Baseline
            polygons = Baseline("city", self.store.settings).blocks()
            population = block_population(buildings, polygons)
        for kind in self.available:
            if kind in done:
                continue
            try:
                if self.method == METHOD:
                    print(f"BlocksNet: {kind}", flush=True)
                    capacity = block_capacity(self.layers[kind], polygons)
                    counts = self.allocate(kind, population, capacity, self.norms[kind])
                    self._save(kind, counts.reindex(self.blocks.index, fill_value=0))
                    continue
                print(f"ObjectNat: {kind}", flush=True)
                counts, reason = provision_totals(buildings, self.layers[kind], self.norms[kind], graph)
                if counts is None:
                    raise ValueError(reason)
                self._save(f"{kind}.buildings", counts)
                grouped = counts.groupby(buildings.block_id).sum().reindex(self.blocks.index, fill_value=0)
                self._save(kind, grouped)
            except Exception:
                logging.exception("Ошибка расчёта обеспеченности %s", kind)
                failures += 1
        if self.model and (self.layers.keys() & ACCESS_TYPES) - done.keys():
            graphs = dict(walk=graph,
                          car=iduedu.read_urban_graph(spb_pilot.drive_path(self.store.settings)))
            layers = {k: v for k, v in self.layers.items() if k in ACCESS_TYPES}
            for kind, counts in access_counts(buildings, layers, graphs, self.model["calibration"]):
                self._save(kind, counts.reindex(self.blocks.index, fill_value=0))
        return failures

    @cached_property
    def totals(self):
        return self.counts()

    @cached_property
    def support_inputs(self):
        counts = dict(self.totals)
        if self.model:
            from vustbench_core.spb_pilot import activities
            frame = gpd.read_parquet(spb_pilot.folder(self.store.settings) / "land.parquet")
            derived = activities(frame, frame, self.model["version"])
            for key, activity in derived.items():
                counts[key] = pd.DataFrame.from_dict(activity["blocks"], orient="index")
        return counts

    def component(self, kind, *, access=False):
        norm = self.norms.get(kind, {})
        label = self.store.profile.get("service_labels", {}).get(kind, norm.get("name_ru", kind))
        layer = self.layers.get(kind)
        counts = self.totals.get(kind)
        demand = supplied = value = None
        reason = self.errors.get(kind)
        minutes = norm.get("accessibility")
        if access and self.model:
            minutes = self.model["calibration"][kind]["p90"]
        available = kind in self.available if not access else layer is not None
        if not available:
            if kind in ACCESS_TYPES and not access:
                reason = "Нет норматива спроса и вместимости BlocksNet."
            reason = reason or "Нет пригодного слоя объектов."
        elif counts is None:
            reason = "Нет совместимого расчёта доступности." if access else "Нет совместимого расчёта обеспеченности для этих входов."
        else:
            demand, supplied = counts[["demand", "supplied"]].sum().tolist()
            if demand:
                value = supplied / demand
            else:
                reason = "Нет положительного спроса."
        metadata = self.store.city_catalog.get(kind, {})
        excluded = int(layer.block_id.isna().sum()) if layer is not None else 0
        notes = [metadata.get("exclusion_reason"), "Вне кварталов" if excluded else None]
        estimated = count = 0
        if layer is not None:
            inside = layer.loc[layer.block_id.notna()]
            count = len(inside)
            if not access and "capacity_estimated" in inside:
                estimated = int(inside.capacity_estimated.sum())
        return dict(service=kind, name=label, available=available, value=value, demand=demand,
                    within=supplied, minutes=minutes, reason=reason, count=count,
                    method_version=spb_pilot.VERSION if access else self.method,
                    fallback_capacity=fallback_capacity(norm) if available and not access and norm.get("units") else None,
                    source=", ".join(self.sources.get(kind, [])), capacity_policy=None if access else CAPACITY_POLICY,
                    estimated_count=estimated, excluded_count=excluded + metadata.get("excluded_count", 0),
                    exclusion_reason=", ".join(filter(None, notes)) or None,
                    norm_source=norm.get("norm_source", kind) if not access else None,
                    is_estimated=bool(estimated or access or norm.get("pilot")), run_id=self.version if value is not None else None)

    def services(self):
        return [self.component(kind) for kind in sorted(self.sources.keys() - ACCESS_TYPES)]

    def fire_access(self):
        return self.row(dict(id="access:fire", name="Автомобильная доступность пожарных частей и постов",
                             calculator="service_provision_group", services=["fire_station", "fire_rescue_post"],
                             group_method="mean_available", unit="б.р.", precision=3), access=True)

    def row(self, definition, *, access=False):
        parts = [self.component(kind, access=access) for kind in provision_services(definition)]
        available = any(p["available"] for p in parts)
        known = [p for p in parts if p["value"] is not None]
        if len(known) < len(parts) and definition.get("group_method") != "mean_available":
            known = []
        for part in parts:
            part["weight"] = 1 / len(known) if part in known else None
        value = mean(p["value"] for p in known) if known else None
        basis = ACCESS_SOURCE if access else "Кварталы BlocksNet, пешеходная матрица IduEdu, долевое распределение мест"
        if not access and self.method == BUILDING_METHOD:
            basis = "ObjectNat по зданиям и сервисам, пешеходная сеть IduEdu, нормативы BlocksNet"
        if len(parts) > 1:
            basis += f". Среднее по типам ({len(known)} из {len(parts)})"
        if any(p["norm_source"] != p["service"] for p in parts) and not access:
            basis += ". Пилотная оценка по общему нормативу social_facility для детских учреждений"
        reason = None if known else " ".join(dict.fromkeys(p["reason"] for p in parts if p["reason"]))
        estimated = bool(known) and (len(known) < len(parts) or any(p["is_estimated"] for p in known))
        visible = available or access
        colors = definition.get("map", {}).get("colors", ["#ff4d4f", "#ffc53d", "#52c41a"])
        return dict(id=definition["id"], number=definition.get("number", ""), name=definition["name"],
                    groups=definition.get("groups", []), unit=definition.get("unit", "б.р."),
                    precision=definition.get("precision", 3), scale=1, value=value,
                    status="ready" if value is not None else "missing_input", reason=reason, visible=visible,
                    source=basis, is_synthetic=False, is_estimated=estimated, is_test_method=access or estimated,
                    run_id=self.version if known else None,
                    map=dict(layer="blocks" if access else "buildings", overview_layer="blocks",
                             provision_levels=not access, missing=True, field="provision_value", range=[0, 1], colors=colors,
                             available=bool(known), version=self.version),
                    details=dict(method=definition.get("group_method", "provision"), basis=basis, components=parts,
                                 method_version=spb_pilot.VERSION if access else self.method,
                                 composition=[p["service"] for p in known], is_estimated=estimated,
                                 **({"related_id": "indicator:113", "mode": "car"} if access else {})))

    def block_values(self, row):
        return provision_values({kind: self.totals[kind] for kind in row["details"]["composition"]})

    def layer(self, row, bbox, zoom, layer="blocks"):
        frame = self.blocks if layer == "blocks" else self.buildings
        counts = {kind: self.totals[kind] if layer == "blocks" else self.building_counts(kind, self.norms[kind], frame)
                  for kind in row["details"]["composition"]}
        if any(data is None for data in counts.values()):
            raise ValueError("Нет совместимых данных по зданиям.")
        frame = frame.assign(provision_value=provision_values(counts), is_estimated=row["is_estimated"])
        if len(counts) == 1:
            data = next(iter(counts.values()))
            frame["demand"], frame["supplied_demands_within"] = data.demand, data.supplied
        return self.store.datasets.frame_collection(frame, layer, bbox, zoom, "provision_value", ["is_estimated", "block_id"])
