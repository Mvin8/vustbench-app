"""Неизменяемые условия задания для внешней генерации застройки."""

from shapely import get_parts, make_valid, union_all
from shapely.geometry import mapping, shape

from .scenario import collection, feature_parts, geometry, number


def generation_rules(selected, zones, rules, norms):
    allowed = {}
    for kind, norm in norms.items():
        values = norm.get("land_use")
        if isinstance(values, list) and values and all(isinstance(v, str) and v.strip() for v in values):
            allowed[kind] = sorted({v.strip().lower() for v in values})
    fragments = []
    for bid, block in selected.to_crs(4326).geometry.items():
        covered = []
        if zones is not None:
            for i in sorted(zones.sindex.query(block, predicate="intersects")):
                row = zones.iloc[i]
                code = row.functional_zone
                raw = rules.get(code)
                zone_class = raw.strip().lower() if isinstance(raw, str) else None
                for part in get_parts(make_valid(row.geometry).intersection(block)):
                    if part.area > 0:
                        fragments.append(_fragment(part, bid, code, zone_class))
                        covered.append(part)
        for part in get_parts(block.difference(union_all(covered))):
            if part.area > 0:
                fragments.append(_fragment(part, bid, None, None))
    services_by_class = {value: sorted(k for k, v in allowed.items() if value in v)
                         for value in sorted({v for values in allowed.values() for v in values})}
    for feature in fragments:
        props = feature["properties"]
        props["allowed_services"] = services_by_class.get(props["land_use"], [])
    return {
        "version": "buildings-1", "fixed": ["blocks", "zones", "roads"],
        "allowed": allowed,
        "services_by_class": services_by_class,
        "zones": {"type": "FeatureCollection", "features": fragments},
    }


def _fragment(geom, bid, code, zone_class):
    return {"type": "Feature", "geometry": mapping(geom),
            "properties": {"block_id": str(bid), "functional_zone": code, "land_use": zone_class}}


def building_services(layer):
    """Extract one complete project inventory from the buildings GeoJSON."""
    services = []
    declared = False
    for pos, feature in enumerate(collection(layer, "Здания"), 1):
        bid, props = feature_parts(feature, pos, "Здание")
        if "services" not in props:
            continue
        declared = True
        bid = bid or f"project:{pos}"
        if not isinstance(props["services"], list):
            raise ValueError(f"Здание {bid}: services должен быть списком.")
        footprint = geometry(feature.get("geometry"), f"Здание {bid}", ("Point", "Polygon", "MultiPolygon"))
        for i, item in enumerate(props["services"], 1):
            if not isinstance(item, dict):
                raise ValueError(f"Здание {bid}: сервис {i} должен быть объектом.")
            attrs = dict(item)
            sid = attrs.pop("id", f"{bid}:service:{i}")
            if str(attrs.get("building_id", bid)) != bid:
                raise ValueError(f"Сервис {sid}: building_id не соответствует зданию {bid}.")
            point = attrs.pop("geometry", None)
            services.append({"type": "Feature", "id": sid,
                             "geometry": mapping(footprint.representative_point()) if point is None else point,
                             "properties": {**attrs, "building_id": bid}})
    return {"type": "FeatureCollection", "features": services} if declared else None


def check_placement(layer, constraints):
    zones = [(shape(f["geometry"]), f["properties"]) for f in constraints["zones"]["features"]]
    errors = []
    for pos, feature in enumerate(collection(layer, "Сервисы"), 1):
        identifier, props = feature_parts(feature, pos, "Сервис")
        kind = props.get("service_type")
        label = f"Сервис {identifier or pos} ({kind})"
        geom = geometry(feature.get("geometry"), label, ("Point", "Polygon", "MultiPolygon"))
        point = geom.geom_type == "Point"
        # Test topology in the source CRS to preserve boundary contacts after clipping.
        hits = [(zone, p) for zone, p in zones if (zone.covers(geom) if point else
                zone.intersects(geom) and zone.intersection(geom).area > 0)]
        allowed = constraints["allowed"].get(kind) if isinstance(kind, str) else None
        classes = {p["land_use"] for _, p in hits}
        where = ", ".join(sorted({f"{p['functional_zone']} ({p['land_use']})" for _, p in hits}))
        if not allowed:
            errors.append(f"{label}: неизвестен тип или список land_use. Проверьте каталог задания.")
        elif not hits or not all(classes) or (not point and geom.difference(union_all([z for z, _ in hits])).area > 0):
            errors.append(f"{label}: недостаточно данных о зоне {where}. Проверьте покрытие и код зоны.")
        elif classes.difference(allowed):
            ambiguous = point and classes.intersection(allowed) or any(
                a.intersection(b).intersection(geom).area > 0
                for a, p in hits for b, q in hits if p["land_use"] in allowed and q["land_use"] not in allowed)
            reason = "неоднозначная граница" if ambiguous else "размещение запрещено"
            errors.append(f"{label}: {reason}, зона {where}. Перенесите сервис в разрешённую зону "
                          + ", ".join(allowed) + ".")
    if errors:
        raise ValueError("\n".join(errors))


def check_buildings(layer, selected):
    from math import isclose
    from pyproj import Transformer
    from shapely import transform

    project = Transformer.from_crs(4326, selected.estimate_utm_crs(), always_xy=True)
    for pos, feature in enumerate(collection(layer, "Здания"), 1):
        identifier, props = feature_parts(feature, pos, "Здание")
        label = f"Здание {identifier or pos}"
        number(props.get("number_of_floors"), f"{label}, number_of_floors", positive=True)
        geom = geometry(feature.get("geometry"), label, ("Point", "Polygon", "MultiPolygon"))
        if geom.geom_type != "Point" and props.get("footprint_area") is not None:
            area = transform(geom, project.transform, interleaved=False).area
            if not isclose(number(props["footprint_area"], label), area, abs_tol=.01, rel_tol=1e-6):
                raise ValueError(f"{label}: footprint_area не совпадает с площадью геометрии.")
        fields = ("living_area", "non_living_area", "build_floor_area")
        if all(props.get(k) is not None for k in fields):
            living, other, floor = [number(props[k], f"{label}, {k}") for k in fields]
            if not isclose(living + other, floor, abs_tol=1e-6):
                raise ValueError(f"{label}: сумма площадей не совпадает с build_floor_area.")
