"""Замена дорожной сети и сравнение доступности в двух состояниях."""

from __future__ import annotations

from collections.abc import Iterator
from math import isfinite
from tempfile import TemporaryFile
from typing import Any

import geopandas as gpd
import iduedu
import numpy as np
import pandas as pd
from iduedu import UrbanGraph
from shapely import STRtree, force_2d, get_coordinates
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import substring

MODES = ("walk", "car")
ROUTE_BATCH_PAIRS = 8_000_000
NETWORK_VERSION = "scenario-network-v1"
STITCH_TOLERANCE_M = 0.1
CONNECTOR_SPEED_M_PER_MIN = 5000 / 60
EDGE_COLUMNS = ["u", "v", "k", "length_meter", "time_min", "oneway", "geometry"]


def _number(value: Any, label: str, *, positive: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{label}: требуется конечное число.")
    if value < 0 or (positive and value == 0):
        expected = "положительное" if positive else "неотрицательное"
        raise ValueError(f"{label}: требуется {expected} число.")
    return float(value)


def _road_features(layer: dict) -> list[tuple[str, LineString, dict]]:
    if not isinstance(layer, dict) or layer.get("type") != "FeatureCollection" or not isinstance(layer.get("features"), list):
        raise ValueError("Дороги: требуется GeoJSON FeatureCollection.")
    if layer.get("replacement") != "full":
        raise ValueError('Дороги: требуется явный режим полной замены replacement="full".')
    features = []
    for index, feature in enumerate(layer["features"]):
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError(f"Дорога {index}: требуется GeoJSON Feature.")
        name = f"Дорога {feature.get('id', index)}"
        try:
            line = force_2d(shape(feature["geometry"]))
        except (AttributeError, GEOSException, KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{name}, geometry: неверная геометрия.") from error
        if (
            line.geom_type != "LineString" or line.is_empty or not line.is_valid
            or not line.is_simple or line.length <= 0
        ):
            raise ValueError(f"{name}, geometry: требуется корректная линия LineString.")
        if not np.all(np.abs(get_coordinates(line)) <= [180, 90]):
            raise ValueError(f"{name}, geometry: ожидаются координаты WGS84.")
        props = feature.get("properties")
        modes = props.get("modes") if isinstance(props, dict) else None
        if not isinstance(modes, dict) or not modes or set(modes) - set(MODES):
            raise ValueError(f"{name}, modes: укажите доступные режимы walk и/или car.")
        for mode, travel in modes.items():
            if not isinstance(travel, dict) or travel.get("direction") not in ("forward", "backward", "both"):
                raise ValueError(f"{name}, modes.{mode}.direction: укажите forward, backward или both.")
            _number(travel.get("time_min"), f"{name}, modes.{mode}.time_min")
        features.append((name, line, modes))
    return features


def _boundary_points(geometry: BaseGeometry) -> Iterator[Point]:
    if geometry.is_empty:
        return
    if geometry.geom_type == "Point":
        yield geometry
    elif geometry.geom_type == "LineString":
        yield Point(geometry.coords[0])
        yield Point(geometry.coords[-1])
    else:
        for part in geometry.geoms:
            yield from _boundary_points(part)


def _outside_parts(line: LineString, area: BaseGeometry) -> Iterator[tuple[float, float, LineString]]:
    length = line.length
    if not area.intersects(line):
        yield 0.0, length, line
        return
    if area.covers(line):
        return
    cuts = sorted({0.0, length, *(line.project(point) for point in _boundary_points(line.intersection(area.boundary)))})
    for start, end in zip(cuts, cuts[1:]):
        if end - start > 1e-8 and not area.covers(line.interpolate((start + end) / 2)):
            yield start, end, substring(line, start, end)


def _oneway(graph: UrbanGraph) -> pd.Series:
    if graph.edge_direction_column:
        return graph.edges_gdf[graph.edge_direction_column].astype(bool)
    return pd.Series(graph.is_directed, index=graph.edges_gdf.index)


def _urban_graph(nodes: list[Point] | gpd.GeoSeries, edges: list[dict] | pd.DataFrame, crs, mode: str) -> UrbanGraph:
    node_frame = gpd.GeoDataFrame(geometry=nodes, crs=crs).reset_index(drop=True)
    edge_frame = gpd.GeoDataFrame(edges, columns=EDGE_COLUMNS, geometry="geometry", crs=crs)
    edge_frame["k"] = edge_frame.groupby(["u", "v"], sort=False).cumcount()
    return UrbanGraph(
        node_frame, edge_frame, is_multigraph=True, is_directed=True,
        edge_direction_column="oneway", graph_type={"walk": "walk", "car": "drive"}.get(mode, mode),
    )


def _append_edge(
    edges: list[dict], u: int, v: int, line: LineString, length: float, minutes: float, oneway: bool,
) -> None:
    edges.append({
        "u": u, "v": v, "geometry": line, "length_meter": length, "time_min": minutes, "oneway": oneway,
    })


def _replace_mode(graph: UrbanGraph | None, area: BaseGeometry, roads: list[tuple], crs, mode: str) -> UrbanGraph:
    points: list[Point] = []
    edges: list[dict] = []
    outside_edges = None
    old_nodes: dict = {}
    cut_nodes: dict = {}
    anchors: set[int] = set()
    boundary = area.boundary

    def node_id(point: Point, key, nodes: dict) -> int:
        if key not in nodes:
            nodes[key] = len(points)
            points.append(point)
        return nodes[key]

    if graph is not None and not graph.edges_gdf.empty:
        existing = graph.nodes_gdf.to_crs(crs).geometry
        source_edges = graph.edges_gdf.to_crs(crs)
        edge_direction = _oneway(graph)
        intersects = source_edges.sindex.query(area, predicate="intersects")
        outside = np.ones(len(source_edges), dtype=bool)
        outside[intersects] = False
        columns = ["u", "v", "length_meter", "time_min", "geometry"]
        outside_edges = source_edges.loc[outside, columns].assign(oneway=edge_direction.loc[outside].to_numpy())
        used = pd.unique(pd.concat([outside_edges["u"], outside_edges["v"]], ignore_index=True))
        points = existing.loc[used].to_list()
        old_nodes = dict(zip(used, range(len(points))))
        outside_edges = outside_edges.assign(
            u=outside_edges["u"].map(old_nodes), v=outside_edges["v"].map(old_nodes),
        )
        near_boundary = existing.sindex.query(boundary, predicate="dwithin", distance=STITCH_TOLERANCE_M)
        anchors.update(old_nodes[node] for node in existing.index[near_boundary] if node in old_nodes)
        intersecting_edges = source_edges.iloc[intersects].assign(vust_oneway=edge_direction.iloc[intersects].to_numpy())
        for edge in intersecting_edges.itertuples():
            line = force_2d(edge.geometry)
            if line.length == 0:
                # Сохраняем исходную связь между совпадающими узлами снаружи.
                if not area.covers(existing.loc[edge.u]):
                    u = node_id(existing.loc[edge.u], edge.u, old_nodes)
                    v = node_id(existing.loc[edge.v], edge.v, old_nodes)
                    _append_edge(edges, u, v, line, edge.length_meter, edge.time_min, edge.vust_oneway)
                continue
            if Point(line.coords[0]).distance(existing.loc[edge.u]) > Point(line.coords[-1]).distance(existing.loc[edge.u]):
                line = line.reverse()
            for start, end, part in _outside_parts(line, area):
                u_point, v_point = Point(part.coords[0]), Point(part.coords[-1])
                if start == 0:
                    u = node_id(existing.loc[edge.u], edge.u, old_nodes)
                else:
                    key = (frozenset((edge.u, edge.v)), line.normalize().wkb, round(u_point.x, 6), round(u_point.y, 6))
                    u = node_id(u_point, key, cut_nodes)
                if end == line.length:
                    v = node_id(existing.loc[edge.v], edge.v, old_nodes)
                else:
                    key = (frozenset((edge.u, edge.v)), line.normalize().wkb, round(v_point.x, 6), round(v_point.y, 6))
                    v = node_id(v_point, key, cut_nodes)
                if start != 0 or points[u].distance(boundary) <= STITCH_TOLERANCE_M:
                    anchors.add(u)
                if end != line.length or points[v].distance(boundary) <= STITCH_TOLERANCE_M:
                    anchors.add(v)
                ratio = (end - start) / line.length
                _append_edge(edges, u, v, part, edge.length_meter * ratio, edge.time_min * ratio, edge.vust_oneway)

    anchor_ids = sorted(anchors)
    anchor_index = STRtree([points[index] for index in anchor_ids])
    interior_nodes: dict = {}

    def project_end(point: Point, label: str) -> int:
        if point.distance(boundary) <= STITCH_TOLERANCE_M:
            matches = anchor_index.query(point, predicate="dwithin", distance=STITCH_TOLERANCE_M)
            if len(matches) != 1:
                issue = "нет соответствующего граничного узла" if not len(matches) else "подходят несколько граничных узлов"
                raise ValueError(f"{label}, {mode}: {issue} внешнего графа.")
            return anchor_ids[int(matches[0])]
        return node_id(point, (point.x, point.y), interior_nodes)

    for name, line, travel in roads:
        u, v = (project_end(Point(line.coords[index]), name) for index in (0, -1))
        coordinates = [points[u].coords[0], *list(line.coords)[1:-1], points[v].coords[0]]
        line = LineString(coordinates)
        if line.length <= 0:
            raise ValueError(f"{name}, {mode}: нулевая длина после привязки.")
        direction = travel["direction"]
        if direction == "backward":
            u, v, line = v, u, line.reverse()
        _append_edge(edges, u, v, line, line.length, travel["time_min"], direction != "both")
    if outside_edges is not None:
        edges = pd.concat([outside_edges, pd.DataFrame.from_records(edges)], ignore_index=True) if edges else outside_edges
    return _urban_graph(points, edges, crs, mode)


def replace_roads(
    graphs: dict[str, UrbanGraph], layer: dict | None, blocks: gpd.GeoSeries,
) -> dict[str, UrbanGraph]:
    """Заменяет рёбра внутри кварталов и сохраняет внешнюю топологию по режимам."""
    if layer is None:
        return graphs.copy()
    features = _road_features(layer)
    crs = blocks.crs
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]):
        crs = blocks.estimate_utm_crs()
    area = blocks.to_crs(crs).union_all()
    if features:
        projected = gpd.GeoSeries([line for _, line, _ in features], crs=4326).to_crs(crs)
        bounds = area.buffer(STITCH_TOLERANCE_M)
        for (name, _, _), line in zip(features, projected):
            if not bounds.covers(line):
                raise ValueError(f"{name}, geometry: линия выходит за выданные кварталы.")
        features = [(name, line, modes) for (name, _, modes), line in zip(features, projected)]
    return {
        mode: _replace_mode(
            graphs.get(mode), area, [(name, line, modes[mode]) for name, line, modes in features if mode in modes],
            crs, mode,
        )
        for mode in MODES if mode in graphs or any(mode in modes for _, _, modes in features)
    }


def _project_points(
    graph: UrbanGraph, points: gpd.GeoSeries, speed: float, max_snap_m: float | None,
) -> tuple[UrbanGraph, pd.Series]:
    if graph.edges_gdf.empty or points.empty:
        return graph, pd.Series(dtype=int)
    if not pd.api.types.is_integer_dtype(graph.nodes_gdf.index):
        labels = pd.Series(range(len(graph.nodes_gdf)), index=graph.nodes_gdf.index)
        edges = graph.edges_gdf.copy()
        edges["u"] = edges["u"].map(labels)
        edges["v"] = edges["v"].map(labels)
        graph = UrbanGraph(
            graph.nodes_gdf.reset_index(drop=True), edges,
            is_multigraph=graph.is_multigraph, is_directed=graph.is_directed,
            edge_direction_column=graph.edge_direction_column, graph_type=graph.type,
        )
    return graph.project_objects(gpd.GeoDataFrame(geometry=points), speed, max_dist=max_snap_m)


def _geometry_stack(first: gpd.GeoSeries, second: gpd.GeoSeries) -> gpd.GeoSeries:
    return gpd.GeoSeries(pd.concat([first, second.to_crs(first.crs)], ignore_index=True), crs=first.crs)


def sparse_travel_times(graph, origins, destinations, cutoff):
    """Keep the original axes, including unreachable rows and explicit zero costs."""
    from scipy import sparse

    points = _geometry_stack(origins.geometry, destinations.geometry)
    projected, mapping = _project_points(graph, points, CONNECTOR_SPEED_M_PER_MIN, None)
    left = mapping.loc[mapping.index < len(origins)]
    right = mapping.loc[mapping.index >= len(origins)]
    size = (len(origins), len(destinations))
    if left.empty or right.empty:
        return sparse.csc_matrix(size, dtype=np.float32)
    batch_size = max(1, ROUTE_BATCH_PAIRS // len(right))
    batches = iduedu.iter_od_matrix(
        projected, gdf_origins=left.to_frame("graph_node_id"), gdf_destinations=right.to_frame("graph_node_id"),
        weight="time_min", distance_format="sparse", cutoff=cutoff, max_workers=1, batch_size=batch_size,
    )
    if len(left) <= batch_size:
        matrix = next(batches)
    else:
        # Keep only one routing batch in RAM. Preserve explicit zero-cost pairs in CSR.
        with TemporaryFile() as values, TemporaryFile() as columns:
            offsets = [0]
            for batch in batches:
                batch = batch.tocsr()
                batch.data.astype(np.float32, copy=False).tofile(values)
                batch.indices.astype(np.int32, copy=False).tofile(columns)
                offsets.extend((batch.indptr[1:].astype(np.int64) + offsets[-1]).tolist())
                del batch
            values.seek(0)
            columns.seek(0)
            matrix = sparse.csr_matrix((np.fromfile(values, np.float32), np.fromfile(columns, np.int32),
                                        offsets), shape=(len(left), len(right)))
    del batches
    if left.index.equals(pd.RangeIndex(size[0])) and right.index.equals(pd.RangeIndex(size[0], sum(size))):
        return matrix.tocsc()
    coo = matrix.tocoo()
    return sparse.csc_matrix((coo.data, (left.index.to_numpy()[coo.row],
                                         right.index.to_numpy()[coo.col] - size[0])), shape=size)


def project_travel_times(graph, origins, destinations, cutoff, saved):
    """Reuse only unmodified pairs on the same walk graph. Reallocate all demand afterwards."""
    from scipy import sparse

    matrix, old_origins, old_destinations = saved
    oi = old_origins.get_indexer(origins.index)
    di = old_destinations.get_indexer(destinations.index)
    # Changes are appended after retained features; newly active demand can also be interleaved.
    known, added = np.flatnonzero(oi >= 0), np.flatnonzero(oi < 0)
    kept, extra = np.flatnonzero(di >= 0), np.flatnonzero(di < 0)
    if not len(known) or not len(kept):
        return sparse_travel_times(graph, origins, destinations, cutoff)
    retained = matrix
    if not np.array_equal(oi[known], np.arange(matrix.shape[0])):
        retained = retained[oi[known], :]
    if not np.array_equal(di[kept], np.arange(matrix.shape[1])):
        retained = retained[:, di[kept]]
    if len(added):
        new = sparse_travel_times(graph, origins.iloc[added], destinations.iloc[kept], cutoff)
        retained = sparse.vstack([retained, new], format="csr")[np.argsort(np.r_[known, added])]
    if len(extra):
        new = sparse_travel_times(graph, origins, destinations.iloc[extra], cutoff)
        retained = sparse.hstack([retained, new], format="csc")[:, np.argsort(np.r_[kept, extra])]
    return retained.tocsc()


def distance_matrix(
    graph: UrbanGraph,
    origins: gpd.GeoDataFrame,
    destinations: gpd.GeoDataFrame,
    *,
    cutoff: float | None = None,
    max_snap_m: float | None = None,
) -> pd.DataFrame:
    """Возвращает разреженную матрицу IduEdu с исходными ID строк и столбцов."""
    if not origins.index.is_unique or not destinations.index.is_unique:
        raise ValueError("Для матрицы расстояний нужны уникальные ID в каждом слое объектов.")
    points = _geometry_stack(origins.geometry, destinations.geometry)
    projected, mapping = _project_points(graph, points, CONNECTOR_SPEED_M_PER_MIN, max_snap_m)
    origin_nodes = mapping.loc[mapping.index < len(origins)]
    destination_nodes = mapping.loc[mapping.index >= len(origins)]
    origin_nodes.index = origins.index.take(origin_nodes.index)
    destination_nodes.index = destinations.index.take(destination_nodes.index - len(origins))
    if origin_nodes.empty or destination_nodes.empty:
        matrix = pd.DataFrame(index=origins.index)
    else:
        matrix = iduedu.od_matrix(
            projected,
            gdf_origins=origin_nodes.to_frame("graph_node_id"),
            gdf_destinations=destination_nodes.to_frame("graph_node_id"),
            cutoff=cutoff, output="distances",
        ).reindex(index=origins.index, fill_value=np.inf)
    missing = destinations.index.difference(matrix.columns)
    if len(missing):
        infinite = pd.Series(np.inf, index=origins.index, dtype=pd.SparseDtype("float32", np.inf))
        matrix = pd.concat([matrix, pd.DataFrame(dict.fromkeys(missing, infinite))], axis=1)
    return matrix.reindex(columns=destinations.index)


def _point(value: Any, label: str) -> Point:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{label}: укажите пару координат WGS84.")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) for v in value):
        raise ValueError(f"{label}: координаты должны быть конечными числами.")
    if abs(value[0]) > 180 or abs(value[1]) > 90:
        raise ValueError(f"{label}: координаты вне диапазона WGS84.")
    return Point(value)


def _transfers(raw: list[dict] | None) -> list[tuple[str, Point, str, Point, float, bool]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("Переходы между режимами должны быть списком.")
    transfers = []
    for index, row in enumerate(raw):
        label = f"Переход {index + 1}"
        if (
            not isinstance(row, dict) or row.get("from_mode") not in MODES or row.get("to_mode") not in MODES
            or row["from_mode"] == row["to_mode"]
        ):
            raise ValueError(f"{label}: требуются разные режимы from_mode и to_mode.")
        reverse = row.get("bidirectional", False)
        if not isinstance(reverse, bool):
            raise ValueError(f"{label}, bidirectional: требуется логическое значение.")
        transfers.append((
            row["from_mode"], _point(row.get("from"), f"{label}, from"),
            row["to_mode"], _point(row.get("to"), f"{label}, to"),
            _number(row.get("time_min"), f"{label}, time_min", positive=False), reverse,
        ))
    return transfers


def _mixed_graph(
    graphs: dict[str, UrbanGraph],
    origins: gpd.GeoSeries,
    destinations: gpd.GeoSeries,
    settings: dict,
    transfers: list[tuple],
    speed: float,
    max_snap_m: float | None,
) -> tuple[UrbanGraph, pd.Series]:
    points = _geometry_stack(origins, destinations)
    transfer_locations = gpd.GeoSeries([point for row in transfers for point in (row[1], row[3])], crs=4326)
    coordinates = _geometry_stack(points, transfer_locations)
    origin_mode = settings.get("origin_mode", "walk")
    destination_mode = settings.get("destination_mode", "car")
    if origin_mode not in MODES or destination_mode not in MODES:
        raise ValueError("Смешанный режим: origin_mode и destination_mode должны быть walk или car.")
    requested = {
        mode: [
            *range(len(origins) if mode == origin_mode else 0),
            *range(len(origins), len(points) if mode == destination_mode else len(origins)),
        ]
        for mode in MODES
    }
    for index, (from_mode, _, to_mode, _, _, _) in enumerate(transfers):
        requested[from_mode].append(len(points) + 2 * index)
        requested[to_mode].append(len(points) + 2 * index + 1)

    crs = next((graph.crs for graph in graphs.values() if not graph.edges_gdf.empty), graphs["walk"].crs)
    nodes, edges, mappings = [], [], []
    offset = 0
    for mode in MODES:
        graph, mapping = _project_points(graphs[mode], coordinates.loc[requested[mode]], speed, max_snap_m)
        positions = pd.Series(range(offset, offset + len(graph.nodes_gdf)), index=graph.nodes_gdf.index)
        nodes.append(graph.nodes_gdf.to_crs(crs).geometry)
        edges.append(graph.edges_gdf.to_crs(crs).assign(
            u=graph.edges_gdf["u"].map(positions), v=graph.edges_gdf["v"].map(positions), oneway=_oneway(graph),
        ))
        mappings.append(mapping.map(positions))
        offset += len(positions)
    all_nodes = gpd.GeoSeries(pd.concat(nodes, ignore_index=True), crs=crs)
    mapping = pd.concat(mappings)
    link_edges: list[dict] = []
    for index, (_, _, _, _, minutes, reverse) in enumerate(transfers):
        start = len(points) + 2 * index
        if start in mapping and start + 1 in mapping:
            u, v = int(mapping.at[start]), int(mapping.at[start + 1])
            line = LineString([all_nodes.iloc[u], all_nodes.iloc[v]])
            _append_edge(link_edges, u, v, line, line.length, minutes, not reverse)
    if link_edges:
        edges.append(pd.DataFrame.from_records(link_edges))
    graph = _urban_graph(all_nodes, pd.concat(edges, ignore_index=True), crs, "mixed")
    return graph, mapping.loc[mapping.index < len(points)]


def _nearest_times(
    graphs: dict[str, UrbanGraph],
    mode: str,
    settings: dict,
    origins: gpd.GeoSeries,
    destinations: gpd.GeoDataFrame,
    target_types: list[str],
    transfers: list[tuple],
) -> np.ndarray:
    times = np.full((len(origins), len(target_types)), np.inf)
    if origins.empty or destinations.empty:
        return times
    max_snap = settings.get("max_snap_m")
    if max_snap is not None:
        max_snap = _number(max_snap, f"{mode}, max_snap_m")
    speed = _number(settings.get("connector_speed_m_per_min", CONNECTOR_SPEED_M_PER_MIN), f"{mode}, connector_speed_m_per_min")
    if mode == "mixed":
        graph, nodes = _mixed_graph(graphs, origins, destinations.geometry, settings, transfers, speed, max_snap)
    else:
        points = _geometry_stack(origins, destinations.geometry)
        graph, nodes = _project_points(graphs[mode], points, speed, max_snap)
    origins_idx = nodes.loc[nodes.index < len(origins)].sort_index()
    if origins_idx.empty:
        return times
    for column, target in enumerate(target_types):
        positions = np.flatnonzero(destinations["target_type"].to_numpy() == target) + len(origins)
        source_nodes = nodes.reindex(positions).dropna().astype(int).unique()
        if len(source_nodes):
            # Поиск от всех целей одного типа по обратным рёбрам возвращает ближайшую цель для каждого адреса.
            times[origins_idx.index.to_numpy(dtype=int), column] = iduedu.multi_source_dijkstra(
                graph, source_nodes=source_nodes, target_nodes=origins_idx.to_numpy(dtype=int),
                reverse=True, output="distances", distance_format="dense",
            )
    return times


def walking_access(graph, buildings, baseline, scenario, norms):
    """Compare nearest services at the same occupied addresses, separately from capacity."""
    if graph is None or buildings.population.isna().any():
        return None
    homes = buildings.loc[buildings.population.gt(0)]
    if homes.empty:
        return None
    kinds = sorted(k for k in norms if baseline.get(k) is not None and scenario.get(k) is not None
                   and not baseline[k].geometry.equals(scenario[k].geometry))
    if not kinds:
        return None
    thresholds = np.array([norms[k]["accessibility"] for k in kinds], dtype=float)
    weights = homes.population.to_numpy(dtype=float)
    result = {"types": kinds, "residents": int(weights.sum())}
    for state, layers in (("baseline", baseline), ("scenario", scenario)):
        targets = pd.concat([layers[k][["geometry"]].assign(target_type=k) for k in kinds], ignore_index=True)
        times = _nearest_times({"walk": graph}, "walk", {}, homes.geometry, targets, kinds, [])
        result[state] = float((weights @ (times <= thresholds)).sum() / (weights.sum() * len(kinds)))
    result["loss"] = max(0.0, result["baseline"] - result["scenario"])
    return result


def _weights(points: gpd.GeoDataFrame, label: str) -> np.ndarray:
    if "weight" not in points:
        raise ValueError(f"{label}: требуется вес weight.")
    return np.array([_number(value, f"{label}, weight", positive=False) for value in points["weight"].tolist()])


def _weighted_stat(times: np.ndarray, weights: np.ndarray, included: np.ndarray) -> float | None:
    selected = np.broadcast_to(weights[:, None], times.shape)[included]
    return float(np.average(times[included], weights=selected)) if selected.sum() > 0 else None


def _travel_stats(
    times: np.ndarray | None, weights: np.ndarray, threshold: float, reason: str | None,
) -> dict:
    stats = {"reachable_share": None, "within_share": None, "minutes": None, "reason": reason}
    if times is None:
        return stats
    denominator = weights.sum() * times.shape[1]
    if denominator <= 0:
        return {**stats, "reason": "Нет точек происхождения с положительным весом."}
    reachable = np.isfinite(times)
    return {
        **stats,
        "reachable_share": float((weights @ reachable).sum() / denominator),
        "within_share": float((weights @ (times <= threshold)).sum() / denominator),
        "minutes": _weighted_stat(times, weights, reachable),
        "total_weight": float(denominator),
    }


def travel_comparison(
    baseline_graphs: dict[str, UrbanGraph],
    scenario_graphs: dict[str, UrbanGraph],
    origins: gpd.GeoDataFrame | None,
    baseline_destinations: gpd.GeoDataFrame | None,
    scenario_destinations: gpd.GeoDataFrame | None,
    modes: dict[str, dict],
    *,
    baseline_population: gpd.GeoDataFrame | None = None,
    scenario_population: gpd.GeoDataFrame | None = None,
    transitions: list[dict] | None = None,
) -> dict[str, dict]:
    """Сравнивает контрольные пары с фиксированными весами и фактическое размещение населения."""
    transfers = _transfers(transitions) if "mixed" in modes else []
    if origins is not None:
        control_weights = _weights(origins, "Контрольные точки")
    else:
        control_weights = np.empty(0)
    origin_count = len(control_weights)
    comparison = {}
    for mode, settings in modes.items():
        if mode not in (*MODES, "mixed") or not isinstance(settings, dict):
            raise ValueError(f"Недопустимый транспортный режим: {mode}.")
        targets = settings.get("target_types")
        if (
            not isinstance(targets, list) or not targets
            or any(not isinstance(value, str) or not value for value in targets) or len(set(targets)) != len(targets)
        ):
            raise ValueError(f"{mode}, target_types: укажите неповторяющиеся типы целей.")
        threshold = _number(settings.get("threshold_minutes"), f"{mode}, threshold_minutes")
        scale = _number(settings.get("delay_scale_minutes"), f"{mode}, delay_scale_minutes")
        required_graphs = MODES if mode == "mixed" else (mode,)
        result = {"threshold_minutes": threshold, "delay_scale_minutes": scale, "target_types": targets}
        control_times = {}
        for key, graphs, destinations, population in (
            ("baseline", baseline_graphs, baseline_destinations, baseline_population),
            ("scenario", scenario_graphs, scenario_destinations, scenario_population),
        ):
            missing = None
            if any(name not in graphs for name in required_graphs):
                missing = "Нет графа для выбранного режима."
            elif mode == "mixed" and not transfers:
                missing = "Нет данных о переходах между режимами."
            elif destinations is None or set(targets).intersection(destinations.attrs.get("unknown_target_types", ())):
                missing = "Нет полного состава транспортных целей выбранных типов."
            if missing is None:
                locations = [frame.geometry for frame in (origins, population) if frame is not None]
                all_origins = (
                    _geometry_stack(*locations) if len(locations) == 2
                    else locations[0] if locations else gpd.GeoSeries([], crs=destinations.crs)
                )
                all_times = _nearest_times(graphs, mode, settings, all_origins, destinations, targets, transfers)
                control = all_times[:origin_count]
                people = all_times[origin_count:]
            else:
                control, people = None, None
            control_reason = missing or ("Нет контрольных точек происхождения." if origins is None else None)
            population_reason = missing or ("Нет координат и численности населения по зданиям." if population is None else None)
            result[key] = _travel_stats(control if origins is not None else None, control_weights, threshold, control_reason)
            population_weights = _weights(population, "Размещение населения") if population is not None else np.empty(0)
            result[f"population_{key}"] = _travel_stats(
                people if population is not None else None, population_weights, threshold, population_reason,
            )
            result[key]["minutes_reachable"] = result[key]["minutes"]
            result[key]["minutes"] = None
            control_times[key] = control
        before, after = control_times["baseline"], control_times["scenario"]
        reason = result["baseline"]["reason"] or result["scenario"]["reason"]
        if reason is None:
            common = np.isfinite(before) & np.isfinite(after)
            result["baseline"]["minutes"] = _weighted_stat(before, control_weights, common)
            result["scenario"]["minutes"] = _weighted_stat(after, control_weights, common)
            result["common_weight"] = float((control_weights @ common).sum())
            if result["common_weight"] <= 0:
                reason = "Нет пар, достижимых в обоих состояниях."
        result["reason"] = reason
        comparison[mode] = result
    return comparison
