"""Intermodal block travel times for the land-price model."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import iduedu
import numpy as np
import pandas as pd
from blocksnet.analysis.network.accessibility import area_accessibility
from shapely import GeometryCollection

from .datasets import fingerprint

# Same connection radius as IduEdu 3.4 get_intermodal_graph.
PLATFORM_DISTANCE_M = 30
METHOD = "area-time-pt-walk-1"


def _key(inputs):
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def _pt_path(blocks, root):
    hull = GeometryCollection(list(blocks.to_crs(4326).geometry)).convex_hull
    config = iduedu.config
    modes = sorted(iduedu.DEFAULT_REGISTRY.list_modes())
    source = (fingerprint([Path(config.pbf_path)]) if config.osm_source == "pbf"
              else [config.overpass_url, config.overpass_date])
    key = _key([iduedu.__version__, hull.wkb_hex, modes, source])
    return root / f"pt-{key}.urbangraph", hull, modes


def public_transport_path(
    blocks: gpd.GeoDataFrame, data_dir: Path, artifacts_dir: Path, *, allow_download: bool = False,
) -> Path | None:
    """Resolve the PT snapshot for a passport, fetching it only on explicit preparation."""
    root = Path(artifacts_dir) / "intermodal"
    supplied = Path(data_dir) / "public_transport.urbangraph"
    if supplied.is_file():
        return supplied
    if iduedu.config.osm_source == "pbf" and not Path(iduedu.config.pbf_path or "").is_file():
        if allow_download:
            raise ValueError("Нет локального файла OSM для подготовки общественного транспорта.")
        return None
    path, hull, modes = _pt_path(blocks, root)
    if not path.is_file():
        if not allow_download:
            return None
        graph = iduedu.get_public_transport_graph(territory=hull, transport_types=modes, crs=32636)
        if graph.type != "public_transport" or graph.edges_gdf.empty:
            raise ValueError("В данных OSM не найдено маршрутов общественного транспорта.")
        root.mkdir(exist_ok=True, parents=True)
        with TemporaryDirectory(dir=root) as tmp:
            archive = Path(tmp) / path.name
            iduedu.write_urban_graph(graph, archive)
            archive.replace(path)
    return path


def _join(walk, pt):
    if walk.type != "walk" or pt.type != "public_transport" or pt.edges_gdf.empty:
        raise ValueError("Нужны пешеходная сеть и маршруты общественного транспорта.")
    graph = iduedu.join_pt_walk_graph(pt, walk, max_dist=PLATFORM_DISTANCE_M, keep_largest_subgraph=False)
    edges = graph.edges_gdf
    kinds = edges["type"].fillna("walk")
    walking = edges.loc[kinds.eq("walk"), ["u", "v"]]
    walk_nodes = pd.unique(walking.to_numpy().ravel())
    boarding = edges.loc[kinds.eq("boarding") & edges.u.isin(walk_nodes)]
    alighting = edges.loc[kinds.eq("alighting") & edges.v.isin(walk_nodes)]
    has_routes = kinds.isin(iduedu.DEFAULT_REGISTRY_W_TRAIN.list_modes()).any()
    if graph.type != "intermodal" or boarding.empty or alighting.empty or not has_routes:
        raise ValueError("Нет переходов между пешеходной сетью и общественным транспортом.")
    return graph, {"boarding": len(boarding), "alighting": len(alighting),
                   "nodes": len(graph.nodes_gdf), "edges": len(edges)}


def _can_board(graph, nodes):
    # A disconnected pedestrian component can have local routes but cannot use PT.
    stops = graph.edges_gdf.loc[graph.edges_gdf["type"].eq("boarding"), "u"]
    unique = nodes.unique()
    minutes = iduedu.multi_source_dijkstra(
        graph, source_nodes=stops.unique(), target_nodes=unique, reverse=True,
        output="distances", distance_format="dense",
    )
    return nodes.isin(unique[np.isfinite(minutes)])


def _calculate(graph, locations, areas, path):
    n = len(locations)
    matrix = np.lib.format.open_memmap(path, mode="w+", dtype=np.float32, shape=(n, n))
    result = np.full(n, np.nan)
    coverage = np.zeros(n)
    offset = 0
    for times in iduedu.iter_od_matrix(
        graph, gdf_origins=locations, gdf_destinations=locations, weight="time_min",
        distance_format="dense", batch_size=256, max_workers=4,
    ):
        end = offset + len(times)
        matrix[offset:end] = times
        # The denominator must include exactly the areas reachable from each origin.
        finite = np.isfinite(times)
        coverage[offset:end] = finite @ areas / areas.sum()
        available = np.where(finite, times, 0)
        values = area_accessibility(pd.DataFrame(available), pd.DataFrame({"site_area": areas}))
        result[offset:end] = values.area_accessibility.to_numpy() / coverage[offset:end]
        result[offset:end][finite.sum(axis=1) < 2] = np.nan
        offset = end
    if offset != n:
        raise ValueError("Матрица времени не покрывает все исходные кварталы.")
    matrix.flush()
    can_board = _can_board(graph, locations.graph_node_id)
    result[~can_board] = np.nan
    return pd.DataFrame({"area_accessibility": result, "reachable_area_share": coverage,
                         "can_board": can_board}, index=locations.index)


def prepare_accessibility(
    blocks: gpd.GeoDataFrame, data_dir: Path, artifacts_dir: Path, *,
    walk_path: Path | None = None, scenario_walk=None, scenario_version: str | None = None,
    allow_download: bool = False,
) -> tuple[pd.Series, dict]:
    """Compute minutes from each block to the city, weighted by reachable destination area.

    Pass a content version of the road replacement together with its walk graph.
    Network downloads are restricted to explicit baseline preparation.
    """
    if (scenario_walk is None) != (scenario_version is None) or scenario_version == "":
        raise ValueError("Для проектной сети требуется граф и версия дорожного слоя.")
    root = Path(artifacts_dir) / "intermodal"
    root.mkdir(exist_ok=True, parents=True)
    data_dir = Path(data_dir)
    walk_path = Path(walk_path or data_dir / "walk.urbangraph")
    if not walk_path.is_file():
        raise ValueError("Нет исходного пешеходного графа для интермодальных маршрутов.")
    pt_path = public_transport_path(blocks, data_dir, artifacts_dir, allow_download=allow_download)
    if pt_path is None:
        raise ValueError("Нет графа общественного транспорта. Требуется подготовка исходной территории.")
    projected = blocks[["geometry"]].to_crs(32636)
    projected = projected.loc[projected.area.gt(0)]
    areas = projected.area.to_numpy()
    if not blocks.index.is_unique or not len(areas) or not np.all(np.isfinite(areas) & (areas > 0)):
        raise ValueError("Для доступности нужны уникальные кварталы с положительной площадью.")
    metadata = {
        "mode": "intermodal", "method": METHOD, "iduedu": iduedu.__version__,
        "public_transport": fingerprint([pt_path]), "walk": fingerprint([walk_path]),
        "platform_distance_m": PLATFORM_DISTANCE_M, "scenario": scenario_version,
        "blocks": hashlib.sha256(pd.util.hash_pandas_object(projected.geometry.to_wkb()).values.tobytes()).hexdigest(),
    }
    version = _key(metadata)
    folder = root / version
    if not folder.exists():
        walk = scenario_walk if scenario_walk is not None else iduedu.read_urban_graph(walk_path)
        # Match only to the walking network, not to an on-board transit stop.
        locations = iduedu.nearest_nodes(walk, projected).to_frame()
        graph, stats = _join(walk, iduedu.read_urban_graph(pt_path))
        del walk
        metadata.update(stats, version=version)
        with TemporaryDirectory(dir=root) as tmp:
            directory = Path(tmp)
            iduedu.write_urban_graph(graph, directory / "intermodal.urbangraph")
            frame = _calculate(graph, locations, areas, directory / "time_min.npy")
            frame.to_parquet(directory / "blocks.parquet")
            (directory / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            if not folder.exists():
                directory.rename(folder)
    frame = pd.read_parquet(folder / "blocks.parquet")
    return frame.area_accessibility.reindex(blocks.index), json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
