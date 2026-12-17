"""Контрольный вариант с синтетическими входами в исходных кварталах."""

from dataclasses import dataclass
from itertools import product
from math import hypot

import geopandas as gpd
from iduedu import UrbanGraph
from pyproj import Transformer
from shapely import get_parts, transform
from shapely.geometry import LineString, Point, Polygon, box, mapping
from vustbench_core.datasets import CityDataset
from vustbench_core.scenario import as_frame, import_buildings

VERSION = "demo-scenario-3"
BLOCK = "block:4524"
NEIGHBOUR = "block:4528"
NAME = "Контрольный пример (синтетический)"
SOURCE = "Синтетический контрольный пример OpenSpec scenario-risk-mvp"


@dataclass(frozen=True)
class _Layout:
    blocks: gpd.GeoDataFrame
    metric: gpd.GeoDataFrame
    anchor: Point
    outward: tuple[float, float]
    tangent: tuple[float, float]
    to_wgs: Transformer

    def xy(self, x, y):
        ax, ay = self.outward
        tx, ty = self.tangent
        return (self.anchor.x + (x - 20) * ax + (y - 2) * tx,
                self.anchor.y + (x - 20) * ay + (y - 2) * ty)

    def wgs(self, geometry):
        return transform(geometry, self.to_wgs.transform, interleaved=False)

    def feature(self, identifier, geometry, **properties):
        return {
            "type": "Feature", "id": identifier, "geometry": mapping(self.wgs(geometry)), "properties": properties,
        }

    def point(self, x, y):
        return Point(self.xy(x, y))


def _place(pair):
    crs = pair.iloc[:1].estimate_utm_crs()
    if crs is None:
        return None
    metric = pair.to_crs(crs)
    inside, outside = metric.geometry
    if inside.area <= 0 or outside.area <= 0 or inside.intersection(outside).area > .001:
        return None
    shared = inside.boundary.intersection(outside.boundary)
    to_wgs = Transformer.from_crs(crs, 4326, always_xy=True)
    buffered_inside, buffered_outside = inside.buffer(.001), outside.buffer(.001)
    # Локальная ось X пересекает общую границу у узла (20, 2).
    for boundary in get_parts(shared):
        if boundary.geom_type != "LineString":
            continue
        vertices = list(boundary.coords)
        for start, end in zip(vertices, vertices[1:]):
            dx, dy = end[0] - start[0], end[1] - start[1]
            length = hypot(dx, dy)
            if length <= .001:
                continue
            for step, position, outward, along in product((1, .5, .25, .1), (.25, .5, .75), (1, -1), (1, -1)):
                tx, ty = dx / length * step, dy / length * step
                anchor = Point(start[0] + dx * position, start[1] + dy * position)
                layout = _Layout(pair, metric, anchor, (ty * outward, -tx * outward), (tx * along, ty * along), to_wgs)
                footprint = Polygon([layout.xy(x, y) for x, y in ((2, 2), (17, 2), (17, 47), (2, 47))])
                if (inside.covers(footprint) and outside.contains(layout.point(23, 2))
                        and buffered_inside.covers(LineString([layout.point(17, 2), anchor]))
                        and buffered_outside.covers(LineString([anchor, layout.point(23, 2)]))):
                    return layout
    return None


def _layout(blocks):
    if BLOCK in blocks.index and NEIGHBOUR in blocks.index:
        layout = _place(blocks.loc[[BLOCK, NEIGHBOUR]])
        if layout is not None:
            return layout
    for identifier, geometry in blocks.geometry.items():
        neighbours = blocks.index.take(blocks.sindex.query(geometry, predicate="touches"))
        for neighbour in sorted(neighbours):
            layout = _place(blocks.loc[[identifier, neighbour]])
            if layout is not None:
                return layout
    raise ValueError("Для контрольного примера нужны два смежных полигональных квартала из исходной территории.")


def collection(features, **metadata):
    return {"type": "FeatureCollection", "features": list(features), **metadata}


def buildings(layout, rows):
    return collection(
        layout.feature(identifier, layout.point(*point), is_living=True, number_of_floors=floors,
                       footprint_area=footprint, build_floor_area=floors * footprint,
                       living_area=floors * footprint * .8, population=population, height=height, land_use="жилое")
        for identifier, point, floors, footprint, population, height in rows
    )


KINDS = {
    "school": ("Школа", 100, 80),
    "library": ("Библиотека", 80, 60),
    "museum": ("Музей", 80, 60),
    "pharmacy": ("Аптека", 50, 60),
    "theatre": ("Театр", 50, 60),
    "park": ("Парк", 100, 100),
    "polyclinic": ("Поликлиника", 100, 100),
}


def road_segments(scenario):
    for i in range(10):
        y = 2 + i * 5
        a, b = (2, y), (17, y)
        if i:
            yield (17, y - 5), b, {"walk": .05, "car": .05}
        if scenario and i == 9:
            yield a, b, {"car": 8 - .05 * i}
            yield a, (3, y), {"walk": 1}
        else:
            walk = (10 if i < 6 else 19) if scenario else (17 if i in (7, 8) else 8)
            yield a, b, {"walk": walk - .05 * i, "car": 8 - .05 * i}
    if scenario:
        yield (17, 2), (20, 2), {"walk": .03, "car": .03}


def baseline_graph(mode, blocks):
    layout = _layout(blocks)
    nodes, edges = {}, []
    for a, b, times in [*road_segments(False), ((17, 2), (23, 2), {"walk": .06, "car": .06})]:
        for point in (a, b):
            if point not in nodes:
                nodes[point] = len(nodes)
        line = LineString([layout.xy(*a), layout.xy(*b)])
        edges.append({"u": nodes[a], "v": nodes[b], "k": 0, "time_min": times[mode],
                      "length_meter": line.length, "oneway": False, "geometry": line})
    crs = layout.metric.crs
    points = gpd.GeoDataFrame(geometry=[layout.point(*coordinates) for coordinates in nodes], crs=crs)
    return UrbanGraph(points, gpd.GeoDataFrame(edges, geometry="geometry", crs=crs),
                      is_multigraph=True, is_directed=True, edge_direction_column="oneway",
                      graph_type="walk" if mode == "walk" else "drive")


def social_model():
    nodes = {
        f"service:{kind}": {"id": f"service:{kind}", "name": label, "operation": "service", "service": kind}
        for kind, (label, _, _) in KINDS.items()
    }
    groups = []
    for group, label, work, leisure in (
        ("demo:children", "Семьи с детьми", "library", "museum"),
        ("demo:adults", "Работающие взрослые", "pharmacy", "theatre"),
    ):
        axes = []
        for field, name, kind in (
            ("work", "Основная деятельность", work), ("leisure", "Досуг", leisure),
            ("development", "Развитие", "park"), ("risks", "Риски", "polyclinic"),
        ):
            axis = f"{group}:{field}"
            situation = f"{axis}:situation"
            nodes[situation] = {"id": situation, "name": KINDS[kind][0], "operation": "weighted_mean",
                                "dependencies": [{"id": f"service:{kind}", "weight": 1}]}
            nodes[axis] = {"id": axis, "name": name, "operation": "weighted_mean",
                           "dependencies": [{"id": situation, "weight": 1}]}
            axes.append({"id": axis})
        nodes[group] = {"id": group, "name": label, "operation": "k_sd", "dependencies": axes}
        groups.append(group)
    return {"model_version": VERSION, "source": SOURCE, "nodes": list(nodes.values())}, groups


def _retained_green(geometry, fraction=.9):
    west, south, east, north = geometry.bounds
    low, high = west, east
    target = geometry.area * fraction
    for _ in range(45):
        middle = (low + high) / 2
        retained = geometry.intersection(box(west - 1, south - 1, middle, north + 1))
        if retained.area < target:
            low = middle
        else:
            high = middle
    return retained


def example(source_blocks):
    layout = _layout(source_blocks)
    blocks = layout.blocks
    selected, neighbour = blocks.index
    entire = layout.metric.geometry.union_all()
    full_green_ha = entire.area / 10000
    green_baseline = mapping(layout.wgs(entire))
    green_scenario = mapping(layout.wgs(_retained_green(entire)))
    footprint, neighbouring_footprint = layout.metric.geometry.area * .1
    source_buildings = import_buildings(buildings(layout, [
        ("old:a", (2, 2), 3, footprint, 20, 12),
        ("outside:b", (23, 2), 8, neighbouring_footprint, 80, 18),
    ]), blocks, layout.metric.crs, {})
    bounds = list(blocks.total_bounds)
    source = CityDataset(source_buildings, blocks, bounds, {
        "name": NAME, "population": 100, "building_count": 2, "blocks_count": 2,
        "bounds4326": bounds, "data_version": VERSION, "is_synthetic": True,
    })
    support, groups = social_model()
    norms = {
        kind: {"name": kind, "name_ru": label, "land_use": ["residential", "business"], "demand": 1000, "accessibility": 30,
               "units": [{"capacity": 100}], "source": SOURCE}
        for kind, (label, _, _) in KINDS.items()
    }
    source_services = {
        kind: as_frame([{"id": f"old:{kind}", "service_type": kind,
                         "capacity": 20 if kind == "school" else initial, "building_id": "old:a",
                         "geometry": layout.wgs(layout.point(17, 2))},
                        *([{"id": "outside:school", "service_type": kind, "capacity": 80,
                            "building_id": "outside:b", "geometry": layout.wgs(layout.point(23, 2))}] if kind == "school" else [])])
        for kind, (_, initial, _) in KINDS.items()
    }
    mode_settings = {"target_types": ["demo_destination"], "threshold_minutes": 12,
                     "delay_scale_minutes": 10, "max_snap_m": 1, "source": SOURCE}
    passport = {
        "source": SOURCE, "version": VERSION, "horizon": 1, "contour_block_ids": [selected, neighbour],
        "social_groups": groups, "service_types": list(KINDS),
        "goals": [
            {"id": "school", "name": "Обеспеченность школами", "indicator": "provision:school", "unit": "б.р.", "direction": "min",
             "threshold": .9, "scale": .2, "source": SOURCE},
            {"id": "green", "name": "Площадь озеленения", "indicator": "green_area", "unit": "га", "direction": "min",
             "threshold": full_green_ha, "scale": full_green_ha * .2, "source": SOURCE},
        ],
        "transport": {"walk": mode_settings, "car": mode_settings},
        "transport_origins": collection(layout.feature(f"origin:{i}", layout.point(2, 2 + i * 5), weight=1)
                                        for i in range(10)),
        "transport_targets": collection([layout.feature("destination", layout.point(17, 2), target_type="demo_destination")]),
        "rules": [
            {"id": "height", "name": "Предельная высота", "field": "height", "unit": "м", "operator": "max",
             "limit": 20, "version": VERSION, "source": SOURCE, "block_ids": [selected]},
            {"id": "land_use", "name": "Разрешённое использование", "field": "land_use", "unit": "вид",
             "operator": "in", "limit": ["жилое"], "version": VERSION, "source": SOURCE, "block_ids": [selected]},
        ],
        "finance": {"budget": 100, "npv_target": 20, "npv_scale": 100, "rate": 0, "periods": 1,
                    "currency": "условная единица", "price_basis": "цены контрольного примера", "source": SOURCE},
        "baseline_assessment": {
            "environment": {"natural_areas": [green_baseline], "green_areas": [green_baseline], "source": SOURCE},
            "finance": {"cost": 100, "cash_flows": [-100, 120], "source": SOURCE},
        },
    }
    files = {
        "buildings": buildings(layout, [
            ("project:one", (2, 2), 2, footprint, 8, 12),
            ("project:two", (2, 7), 4, footprint, 12, 24),
        ]),
        "aggregates": {"blocks": [{"block_id": selected, "population": 20, "build_floor_area": 6 * footprint}],
                       "units": {"population": "чел.", "build_floor_area": "м²"}},
        "services": collection(
            layout.feature(f"project:{kind}", layout.point(17, 2), service_type=kind, capacity=capacity, area=1)
            for kind, (_, _, capacity) in KINDS.items() if kind != "school"
        ),
        "roads": collection((
            layout.feature(f"road:{idx}", LineString([layout.xy(*a), layout.xy(*b)]),
                           modes={mode: {"direction": "both", "time_min": time} for mode, time in times.items()})
            for idx, (a, b, times) in enumerate(road_segments(True))
        ), replacement="full"),
        "assessment": {
            "plan": {"source": SOURCE, "changes": [mapping(layout.wgs(_retained_green(entire, .4)))],
                     "periods": [{"period": 1, "events": ["Ввод жилых домов"], "effect": 2},
                                 {"period": 2, "events": ["Проверка обеспеченности"], "effect": 0}]},
            "environment": {"natural_areas": [green_scenario], "green_areas": [green_scenario],
                            "expected_damage": 30, "reference_damage": 100, "damage_unit": "условная единица",
                            "source": SOURCE},
            "finance": {"cost": 120, "cash_flows": [-120, 130], "capex": [120, 0], "opex": [0, 0], "revenue": [0, 130], "source": SOURCE},
        },
    }
    return source, passport, support, norms, source_services, files


def generation_zones(selected, files):
    """Фрагмент вокруг контрольных услуг разрешает их, остальная часть нужна для проверки отказа."""
    from shapely.geometry import shape

    crs = selected.estimate_utm_crs()
    point = shape(files["services"]["features"][0]["geometry"])
    area = selected.to_crs(crs).geometry.union_all()
    inner = gpd.GeoSeries([point], crs=4326).to_crs(crs).buffer(1).iloc[0]
    zones = gpd.GeoDataFrame({"functional_zone": ["Т3Ж1", "ТП1"]},
                             geometry=[inner, area.difference(inner)], crs=crs).to_crs(4326)
    return zones, {"Т3Ж1": "RESIDENTIAL", "ТП1": "INDUSTRIAL"}
