"""Повторное использование путей после привязки обеих сцен к дорожному графу."""
import numpy as np
import pandas as pd
from scipy import sparse
from scipy.sparse.csgraph import dijkstra


def _topology(graph, left, right, batch):
    nodes = graph.nodes_gdf
    adjacency = graph.to_csr(weight="time_min").tocoo()
    reverse = np.empty(len(left), dtype=bool)
    stops = right.nunique()
    # IduEdu выбирает направление поиска для каждого пакета. В float32 порядок важен.
    for i in range(0, len(left), batch):
        reverse[i:i + batch] = left.iloc[i:i + batch].nunique() > stops
    return dict(x=nodes.geometry.x.to_numpy(), y=nodes.geometry.y.to_numpy(),
                u=adjacency.row, v=adjacency.col, time=adjacency.data.astype(np.float32),
                homes=nodes.index.get_indexer(left), sites=nodes.index.get_indexer(right), reverse=reverse)


def _nodes(data):
    coords = pd.DataFrame({"x": data["x"], "y": data["y"]})
    coords["copy"] = coords.groupby(["x", "y"], sort=False).cumcount()
    return pd.MultiIndex.from_frame(coords)


def _affected(old, new, cutoff):
    # После разбиения рёбер номера узлов могут измениться. Сопоставляем их взаимно однозначно.
    source = _nodes(old)
    ids = source.get_indexer(_nodes(new))
    added = ids < 0
    ids[added] = len(source) + np.arange(added.sum())
    size = len(source) + added.sum()

    def edges(data, labels):
        # Отличаем ребро нулевой длины от отсутствующего.
        weights = data["time"].view(np.uint32).astype(np.int64) + 1
        return sparse.csr_matrix((weights, (labels[data["u"]], labels[data["v"]])), shape=(size, size))

    difference = edges(old, np.arange(len(source))) - edges(new, ids)
    changed = np.unique(difference.nonzero()[0])
    affected = added.copy()
    if len(changed):
        # До первого изменённого ребра пути совпадают. Ищем все возможные начала таких путей.
        graph = sparse.csr_matrix((new["time"], (new["v"], new["u"])), shape=(len(ids), len(ids)))
        starts = np.flatnonzero(np.isin(ids, changed)).astype(np.int32)
        if len(starts):
            # Запас на округление при суммировании не более N рёбер в float32.
            bound = 1 - len(ids) * np.finfo(np.float32).eps
            limit = float(np.float32(cutoff)) / bound if bound > 0 else np.inf
            affected |= np.isfinite(dijkstra(graph, indices=starts, limit=limit, min_only=True))
    return ids, affected


def _reuse(old, new, cutoff):
    ids, affected = _affected(old, new, cutoff)
    # Объекты с одинаковой сетевой привязкой имеют одинаковое время пути.
    def match(axis):
        index = pd.Index(old[axis])
        unique = ~index.duplicated()
        pos = index[unique].get_indexer(ids[new[axis]])
        pos[pos >= 0] = np.flatnonzero(unique)[pos[pos >= 0]]
        return pos

    rows, cols = match("homes"), match("sites")
    rows[affected[new["homes"]] | (old["reverse"][rows] != new["reverse"])] = -1
    matrix = sparse.csr_matrix((old["values"], old["columns"], old["offsets"]),
                               shape=(len(old["homes"]), len(old["sites"])))
    return rows, cols, matrix


def local_batches(graph, left, right, cutoff, batch, calculate, cache, key, pending):
    current = _topology(graph, left, right, batch)
    old = cache.read(key, [*current, "values", "columns", "offsets"])
    if old is None:
        pending.update(current)
        cache.count("routed_rows", len(left))
        yield from calculate(left)
        return
    rows, cols, matrix = _reuse(old, current, cutoff)
    missing = cols < 0
    stops = right.nunique()
    for i in range(0, len(left), batch):
        positions = rows[i:i + batch]
        group = left.iloc[i:i + batch]
        dirty = positions < 0
        reverse = current["reverse"][i]
        # При смене направления суммирования нужен исходный пакет целиком.
        if dirty.any() and (group[dirty].nunique() > stops) != reverse:
            dirty[:] = True
        if missing.any() and (group[~dirty].nunique() > right[missing].nunique()) != reverse:
            dirty[:] = True
        cache.count("routed_rows", int(dirty.sum()))
        cache.count("reused_rows", int((~dirty).sum()))
        if dirty.all():
            yield next(calculate(group))
            continue
        known = matrix[positions[~dirty]][:, cols[~missing]]
        if missing.any():
            cache.count("routed_extra_pairs", int(missing.sum() * (~dirty).sum()))
            extra = next(calculate(group[~dirty], right[missing]))
            known = sparse.hstack([known, extra], format="csr")[:, missing.argsort(kind="stable").argsort()]
        if dirty.any():
            updated = next(calculate(group[dirty]))
            known = sparse.vstack([known, updated], format="csr")[dirty.argsort(kind="stable").argsort()]
        yield known
