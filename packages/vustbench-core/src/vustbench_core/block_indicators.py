"""Локальные значения для карты. Все расстояния и площади в метрической проекции."""

import numpy as np
import pandas as pd
import shapely as sh


def membership(objects, blocks):
    """Пограничная точка принадлежит первому кварталу в исходном порядке."""
    obj, block = blocks.sindex.query(objects.geometry.representative_point(), predicate="intersects", sort=True)
    links = pd.Series(blocks.index.take(block), index=objects.index.take(obj))
    return links[~links.index.duplicated()].reindex(objects.index)


def by_population(values, population, block):
    """Пропущенные измерения не входят в знаменатель. Известный ноль входит."""
    weights = population.where(np.isfinite(values) & population.gt(0))
    return (weights * values).groupby(block).sum() / weights.groupby(block).sum().replace(0, np.nan)


def exclusive_areas(blocks, occupied):
    """Только для расчёта площадей. Застроенная часть имеет приоритет как в городском контуре."""
    shapes = blocks.set_precision(0.01).set_precision(0)
    shapes = shapes[shapes.area.gt(0)]
    shapes = shapes.loc[occupied.reindex(shapes.index).sort_values(ascending=False, kind="stable").index]
    i, j = shapes.sindex.query(shapes, predicate="intersects")
    i, j = i[i > j], j[i > j]
    overlap = sh.area(sh.intersection(shapes.array[i], shapes.array[j])) > 0
    i, j = i[overlap], j[overlap]
    result = shapes.copy()
    for pos in np.unique(i):
        result.iloc[pos] = shapes.iloc[pos].difference(sh.union_all(shapes.array[j[i == pos]]))
    return result[result.area.gt(0)]


def covered_area(blocks, polygons):
    """Площадь объединения пересечений в каждом квартале без дублей внутри слоя."""
    polygons = polygons.make_valid().set_precision(0.01).set_precision(0)
    i, j = blocks.sindex.query(polygons, predicate="intersects")
    clips = sh.intersection(blocks.array[j], polygons.array[i])
    areas = pd.Series(clips).groupby(j).agg(lambda group: sh.union_all(group.array).area)
    return pd.Series(areas.reindex(range(len(blocks)), fill_value=0).to_numpy(), index=blocks.index)


def road_quality(blocks, roads):
    road, block = blocks.sindex.query(roads.geometry, predicate="intersects")
    lengths = sh.length(sh.intersection(blocks.array[block], roads.geometry.array[road]))
    weights = pd.Series(lengths)
    result = {}
    for key, tag, good, other, scale in [
        ("6.12", "smoothness", ["excellent", "very_good", "good"],
         ["intermediate", "bad", "very_bad", "horrible", "very_horrible", "impassable"], 100),
        ("7.7", "lit", ["yes", "24/7"], ["no"], 1),
    ]:
        labels = roads[tag].iloc[road].reset_index(drop=True)
        measured = weights.where(labels.isin(good + other)).groupby(block).sum()
        yes = weights.where(labels.isin(good)).groupby(block).sum()
        ratio = scale * yes / measured.replace(0, np.nan)
        ratio.index = blocks.index.take(ratio.index)
        result[key] = ratio
    return result


def stop_equipment(stops, blocks):
    tags = stops[["shelter", "bench", "bin"]]
    known = tags.isin(["yes", "no"]).all(axis=1)
    return tags.eq("yes").all(axis=1).where(known).groupby(membership(stops, blocks)).mean().astype(float)


def snap(nodes, objects):
    i, j = nodes.sindex.nearest(objects.geometry.representative_point(), return_all=False)
    if len(i) != len(objects):
        raise ValueError("Не все объекты привязаны к сети.")
    return nodes.index.to_numpy()[j[np.argsort(i)]]


def minutes(graph, targets, origins):
    import iduedu
    sources = np.unique(targets)
    if not len(sources):
        raise ValueError("Нет целевых узлов.")
    times = iduedu.multi_source_dijkstra(graph, source_nodes=sources, target_nodes=origins, reverse=True,
                                       weight="time_min", output="distances", distance_format="dense", dtype=np.float64)
    return np.where(np.isfinite(times), times, np.nan)


def drive_layers(graph, buildings, block, stops, blocks, refs):
    nodes, edges = graph.nodes_gdf, graph.edges_gdf
    origins, positions = np.unique(snap(nodes, buildings), return_inverse=True)
    targets = snap(nodes, stops)
    fed = edges.ref.isin(refs)
    outgoing = set(edges.loc[fed, "u"]) | set(edges.loc[fed & ~edges.oneway, "v"])
    incoming = set(edges.loc[~fed, "v"]) | set(edges.loc[~fed & ~edges.oneway, "u"])
    result = {}
    for key, destinations in [("6.3", targets[stops.name.eq("Дворцовая площадь")]),
                              ("6.5", sorted(incoming & outgoing))]:
        times = minutes(graph, destinations, origins)[positions]
        result[key] = by_population(times, buildings.population_balanced, block)

    names = stops.name.fillna("").str.lower().str.extract(r"^пос[её]лок ([^,(]+)", expand=False).str.strip()
    centers = []
    for _, group in stops.loc[names.notna()].groupby(names):
        point = sh.Point(group.geometry.x.median(), group.geometry.y.median())
        centers.append(group.geometry.distance(point).idxmin())
    if centers:
        selected = stops.loc[centers]
        nodes = targets[stops.index.get_indexer(centers)]
        pairs = np.stack([minutes(graph, [node], nodes) for node in nodes], axis=1)
        np.fill_diagonal(pairs, np.nan)
        origins = membership(selected, blocks)
        trips = pd.DataFrame(pairs, index=selected.index)
        count = trips.count(axis=1).groupby(origins).sum()
        result["6.1"] = trips.sum(axis=1).groupby(origins).sum() / count.replace(0, np.nan)
    return result


def airport_layer(graph, buildings, block, stops, limit):
    nodes = graph.nodes_gdf
    walk = nodes.loc[nodes["type"].fillna("walk").eq("walk")]
    targets = stops[stops.name.fillna("").str.startswith("Аэропорт «Пулково-1»")]
    origins, positions = np.unique(snap(walk, buildings), return_inverse=True)
    within = minutes(graph, snap(walk, targets), origins)[positions] <= limit
    return by_population(within, buildings.population_balanced, block)


def land_layers(blocks, occupied, zones=None):
    """Площади участков в км², доля застроенной территории в процентах."""
    area = blocks.area / 1e6
    result = {"1.2": occupied.astype(float) * 100, "1.5": area.where(~occupied, 0), "1.6": area.where(occupied, 0)}
    if zones is not None:
        eligible = zones.loc[zones.land_use.isin(["RESIDENTIAL", "BUSINESS"])].geometry
        potential = covered_area(blocks, eligible) / 1e6
        result.update({"1.3": potential.where(~occupied, 0), "1.4": potential.where(occupied, 0)})
    return result


def housing_share(frame, threshold, block):
    people = frame.population
    area = frame.living_area
    qualifies = (area / people.where(people.gt(0)) >= threshold).astype(float).where(np.isfinite(area) & area.ge(0))
    return 100 * by_population(qualifies, people, block)
