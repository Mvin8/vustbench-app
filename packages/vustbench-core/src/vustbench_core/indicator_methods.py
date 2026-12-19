"""Independent territory formulas. All lengths are in metres, all amounts in rubles."""

from collections import defaultdict
from math import isfinite

import numpy as np
import pandas as pd
from shapely import union_all

from . import city_estimates


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def ratio(num, den):
    require(den > 0, "Нет положительного знаменателя.")
    return num / den


def single(rows):
    require(len(rows) == 1, "Нужна одна запись территории за период.")
    return rows[0]


def validate(tables, dependencies):
    for name, fields in dependencies.items():
        rows = tables.get(name)
        require(rows is not None, f"Нет таблицы {name}.")
        ids = set()
        for row in rows:
            require(row.get("id") is not None and str(row["id"]) not in ids, f"Неверный ID в {name}.")
            ids.add(str(row["id"]))
            for key in fields:
                val = row.get(key)
                require(val is not None and (not isinstance(val, float) or isfinite(val)),
                        f"Нет поля {name}.{key} у {row['id']}.")


def calculate(code, rule, tables, year, *, crs=None, threshold=None):
    """Return a single result even if the remaining catalog has no inputs."""
    details = dict(method=rule["method"], method_version=rule["version"], basis=rule["basis"])
    try:
        deps = dependencies(rule, tables)
        if rule.get("fallback") and not any(k in tables for k in deps if k != "blocks"):
            deps = {"blocks": deps["blocks"], **rule["fallback"]}
            details.update(is_estimated=True, method=next(iter(rule["fallback"])))
        validate(tables, deps)
        details["coverage"] = {name: len(tables[name]) for name in deps}
        value = _value(code, rule, tables, year, deps, details, crs, threshold)
        require(isfinite(value), "Результат не является конечным числом.")
        return dict(value=float(value), details=details, reason=None)
    except (ValueError, KeyError, TypeError, ArithmeticError) as error:
        return dict(value=None, details=details, reason=str(error) or "Не хватает входных данных.")


def polygon(rows):
    geoms = [r["geometry"] for r in rows]
    require(all(g.geom_type in {"Polygon", "MultiPolygon"} and g.is_valid and not g.is_empty for g in geoms),
            "Нужны валидные полигоны.")
    return union_all(geoms, grid_size=0.01)


def zone_geometry(tables, classes):
    rules = {r["id"]: r["land_use"] for r in tables["classes"]}
    require(all(r["code"] in rules for r in tables["zones"]), "Неизвестный код зоны.")
    return polygon([r for r in tables["zones"] if rules[r["code"]] in classes])


def spatial(code, tables, deps, details):
    blocks = tables["blocks"]
    contour = polygon(blocks)
    require(contour.area > 0, "Нет границ территории.")
    area = contour.area / 1e6
    if code == "indicator:1":
        return area
    if code in {"indicator:11", "indicator:12", "indicator:13", "indicator:14"}:
        if "landfills" in deps:
            shape = polygon(tables["landfills"]).union(zone_geometry(tables, {"INDUSTRIAL"}))
            details["basis"] = "По промзонам и полигонам отходов."
        else:
            shape = polygon(tables[next(k for k in deps if k != "blocks")])
            if "parks" in deps:
                details["basis"] = "По границам парков."
        covered = contour.intersection(shape).area
        return 100 * covered / contour.area if code in {"indicator:11", "indicator:14"} else covered / 1e6
    ids = {b["id"] for b in blocks}
    if code == "indicator:17":
        return sum(b["population"] for b in tables["buildings"] if b["block_id"] in ids) / area
    details["is_estimated"] = True
    if code == "indicator:2":
        occupied = {b["block_id"] for b in tables["buildings"]}
        return 100 * polygon([b for b in blocks if b["id"] in occupied]).area / contour.area
    built = contour.intersection(polygon(tables["buildings"]))
    if code in {"indicator:3", "indicator:4"}:
        allowed = contour.intersection(zone_geometry(tables, {"RESIDENTIAL", "BUSINESS"}))
        if "restrictions" in deps:
            allowed = allowed.difference(polygon(tables["restrictions"]))
        details["scope"] = "known_restrictions" if "restrictions" in deps else "zones_only"
        contour = allowed
        built = allowed.intersection(built)
    occupied_area = min(built.area, contour.area)
    return (contour.area - occupied_area if code in {"indicator:3", "indicator:5"} else occupied_area) / 1e6


def _value(code, rule, t, year, deps, details, crs, threshold):
    method = rule["method"]
    name = next(iter(deps))
    rows = t[name]
    if method in {"area", "occupation", "potential", "polygon_area", "polygon_share", "density"}:
        return spatial(code, t, deps, details)
    if method == "survey":
        a, b = deps[name]
        require(all(0 <= r[a] <= r[b] for r in rows), "Некорректный состав выборки.")
        return ratio(sum(r[a] for r in rows), sum(r[b] for r in rows)) * (100 if rule["unit"] == "%" else 1)
    if method == "commissioned":
        return sum(r["floor_area"] for r in rows if r["year"] == year)
    if method == "monitor":
        limits = {(r["pollutant"], r["period"]): r["maximum"] for r in t["limits"]}
        require(len(limits) == len(t["limits"]), "Неоднозначный порог.")
        return ratio(sum(r["value"] <= limits[r["pollutant"], r["period"]] for r in rows), len(rows))
    if method == "diversity":
        counts = [r["count"] for r in rows]
        require(sum(counts) > 0 and min(counts) >= 0, "Нет наблюдений видов.")
        return 1 - sum((n / sum(counts)) ** 2 for n in counts)
    if method == "population":
        return sum(r["population"] for r in rows)
    if method == "balance":
        r = single(rows)
        num = r[deps[name][2]]
        if code == "indicator:20":
            num -= r["departures"]
        return ratio(num, (r["start"] + r["end"]) / 2)
    if method == "life":
        total = life(rows, "all")
        return total if code == "indicator:21" else ratio(abs(life(rows, "m") - life(rows, "f")), total)
    if method == "cohort":
        r = single(rows)
        return ratio(r["remaining"], r["start"])
    if method in {"settlements", "ungassed"}:
        field = deps[name][0]
        require(bool(rows) and all(type(r[field]) is bool for r in rows), "Неизвестен статус поселения.")
        return sum(r.get("population", 1) if "population" in deps[name] else 1
                   for r in rows if r[field] is rule.get("match", False))
    if method == "commuters":
        return len({r["person"] for r in rows if r["origin"] != r["destination"]})
    if method == "economy":
        return economy(code, t, rows)
    if method == "volunteers":
        return 100 * ratio(len({r["person"] for r in rows}), single(t["accounts"])["population"])
    if method == "count":
        return len(rows)
    if method == "length":
        require(all(r["length_m"] >= 0 and type(r["compliant"]) is bool for r in rows), "Неверное обследование.")
        return (100 if rule["unit"] == "%" else 1) * ratio(
            sum(r["length_m"] for r in rows if r["compliant"]), sum(r["length_m"] for r in rows))
    if method == "housing":
        if code == "indicator:74":
            if threshold is None and "housing_norm" in t:
                threshold = single(t["housing_norm"])["threshold"]
            frame = pd.DataFrame(rows).assign(estimated_living_area_count=0)
            require(not frame.empty and (threshold is None or threshold > 0), "Нет домов или неверный норматив.")
            result = city_estimates.housing(frame, threshold)
            details.update(result["details"])
            if threshold is not None:
                details.update(basis=f"По фиксированному порогу {threshold:g} м²/чел.", is_estimated=False)
            return result["value"]
        weight, flag = deps[name]
        require(all((0 <= r[flag] <= 1 if flag == "wear" else type(r[flag]) is bool) for r in rows),
                "Неизвестно состояние дома.")
        total = sum(r[weight] * r[flag] for r in rows)
        if weight == "population":
            return total
        return (100 if rule["unit"] == "%" else 1) * ratio(total, sum(r[weight] for r in rows))
    if method == "affordability":
        r = single(rows)
        return ratio(r["price"] * r["area"], r["annual_income"] * r["household_size"])
    if method == "routes":
        return routes(rule, t, details)
    if method == "connectivity":
        return connectivity(t, details)
    if method == "provision":
        return provision(rule, t, crs, details)
    raise ValueError("Неизвестный метод.")


def life(rows, sex):
    intervals = sorted((r for r in rows if r["sex"] == sex), key=lambda r: r["age"])
    require(intervals and intervals[0]["age"] == 0 and intervals[-1]["end"] == "open" and
            all(a["age"] < b["age"] and a["end"] == b["age"] for a, b in zip(intervals, intervals[1:])),
            f"Неполная возрастная таблица {sex}.")
    return ratio(sum(r["person_years"] for r in intervals), intervals[0]["cohort"])


def economy(code, tables, rows):
    if code in {"indicator:40", "indicator:41", "indicator:42"}:
        kind = "individual" if code == "indicator:42" else "company"
        return sum(r["active"] and r["kind"] == kind and
                   (code != "indicator:41" or r["size"] in {"micro", "small", "medium"}) for r in rows)
    if code == "indicator:47":
        return ratio(sum(50 * (ratio(r["jobs"], r["employees"]) + ratio(r["taxes"], r["budget"]))
                         for r in rows), len(rows))
    if code == "indicator:43":
        def revenue(period):
            sizes = {r["size"] for r in period}
            require(sizes == {"micro", "small", "medium"}, "Неполный состав МСП.")
            return ratio(sum(r["revenue"] for r in period), sum(r["employees"] for r in period))
        return 100 * ratio(revenue(rows), revenue(tables["previous_sme"]))
    row = single(rows)
    if code in {"indicator:38", "indicator:45"}:
        a, b = ("income", "population") if code == "indicator:38" else ("investment", "deflator")
        old = single(tables["previous_accounts"])
        return 100 * ratio(ratio(row[a], row[b]), ratio(old[a], old[b]))
    if code == "indicator:48":
        require(row["basket"] == row["national_basket"], "Несопоставимые корзины.")
        return ratio(row["regional_cpi"], row["national_cpi"])
    return {
        "indicator:33": lambda: ratio(row["investment"], row["population"]) / 1e6,
        "indicator:34": lambda: ratio(row["grp"], row["population"]) / 1e6,
        "indicator:35": lambda: row["budget"] / 1e6,
        "indicator:36": lambda: ratio(row["payroll"], row["employees"]) / 12000,
        "indicator:37": lambda: 100 * ratio(row["poor"], row["population"]),
        "indicator:39": lambda: (row["full"] - row["residual"]) / 1000,
        "indicator:46": lambda: 100 * ratio(row["creative"], row["total"]),
        "indicator:112": lambda: 100 * ratio(row["tourism"], row["total"]),
    }[code]()


def dependencies(rule, tables):
    deps = dict(rule["required"])
    if "restrictions" in rule.get("optional", {}) and "restrictions" in tables:
        deps["restrictions"] = rule["optional"]["restrictions"]
    if "passport" in deps:
        norm = tables.get("norm_" + rule["target"])
        if norm and norm[0].get("mode") in ("walk", "car", "intermodal"):
            deps[norm[0]["mode"]] = deps.pop("passport")
    return deps


def routes(rule, t, details):
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra

    target = rule["target"]
    norm = single(t["norm_" + target]) if "norm_" + target in rule["required"] else None
    mode = rule["mode"] if rule["mode"] != "passport" else norm["mode"]
    require(mode in ("walk", "car", "intermodal") and t.get(mode), "Нет графа нужного режима.")
    if mode == "intermodal":
        require(any(e.get("transfer") for e in t[mode]), "Нет переходов.")
    # Reverse the arcs to obtain time from all origins to their nearest destination.
    index, edges = {}, {}
    for edge in t[mode]:
        u, v = (index.setdefault(edge[k], len(index)) for k in ("u", "v"))
        require(edge["minutes"] >= 0, "Отрицательное время пути.")
        edges[v, u] = min(edge["minutes"], edges.get((v, u), np.inf))
    graph = csr_matrix((list(edges.values()), tuple(zip(*edges))), shape=(len(index), len(index)))
    details["mode"] = mode
    targets = t[target]
    if target == "exits":
        targets = [r for r in targets if r["allowed"]]
    require(targets and all(r["node"] in index for r in targets), "Нет привязанных целей.")
    if target == "centers":
        nodes = [index[r["node"]] for r in targets]
        pairs = dijkstra(graph, indices=nodes)[:, nodes]
        np.fill_diagonal(pairs, np.inf)
        valid = np.isfinite(pairs)
        details.update(reached=int(valid.sum()), total=len(nodes) * (len(nodes) - 1))
        require(valid.any(), "Нет достижимых пар.")
        return pairs[valid].mean()
    origins = defaultdict(list)
    for r in t["buildings"]:
        origins[r["municipality"] if target == "municipal" else None].append(r)
    reached = total = weighted = 0
    for area, people in origins.items():
        dest = [index[r["node"]] for r in targets if area is None or r["municipality"] == area]
        require(dest, "Неизвестен муниципальный центр.")
        times = dijkstra(graph, indices=dest, min_only=True)
        for b in people:
            weight = b["workers" if target == "raw" else "population"]
            require(weight >= 0 and b["node"] in index, "Не задан вес или привязка.")
            total += weight
            minutes = times[index[b["node"]]]
            if isfinite(minutes):
                reached += weight
                weighted += weight * (minutes <= norm["minutes"] if norm else minutes)
    details.update(reached=reached, total=total)
    if norm:
        require(norm["minutes"] > 0, "Нет норматива времени.")
        details["minutes"] = norm["minutes"]
    return ratio(weighted, total if norm else reached)


def connectivity(t, details):
    block_ids = {b["id"]: i for i, b in enumerate(t["blocks"])}
    matrix = np.full((len(block_ids), len(block_ids)), np.inf)
    for r in t["transit"]:
        i, j = block_ids[r["origin"]], block_ids[r["destination"]]
        require(not isfinite(matrix[i, j]), "Повтор пары кварталов.")
        matrix[i, j] = r["minutes"]
    areas = pd.Series([b["geometry"].area for b in t["blocks"]])
    boarding = pd.Series([b["boarding"] for b in t["blocks"]])
    population = pd.Series(0., index=areas.index)
    for r in t["buildings"]:
        if r["block_id"] in block_ids:
            population[block_ids[r["block_id"]]] += r["population"]
    result = city_estimates.connectivity(matrix, areas, population, boarding,
                                        sum(r["population"] for r in t["buildings"]))
    details.update(result["details"])
    return result["value"]


def provision(rule, t, crs, details):
    import geopandas as gp
    from shapely import LineString
    from .scenario_network import _urban_graph
    from .scenario_provision import provision_totals

    points = {r["id"]: r["geometry"] for r in t["nodes"]}
    ids = {key: i for i, key in enumerate(points)}
    edges = []
    for r in t["walk"]:
        a, b = r["u"], r["v"]
        line = LineString([points[a], points[b]])
        require(line.length > 0 and r["minutes"] > 0, "Некорректное ребро сети.")
        edges.append(dict(u=ids[a], v=ids[b], time_min=r["minutes"], length_meter=line.length,
                          geometry=line, oneway=True))
    require(crs and edges and t["buildings"], "Нет сети, её проекции или зданий.")
    graph = _urban_graph(list(points.values()), edges, crs, "walk")

    def frame(rows):
        return gp.GeoDataFrame(rows, geometry=[points[r["node"]] for r in rows], crs=crs).set_index("id")

    buildings = frame(t["buildings"])
    parts = details["components"] = []
    for kind in rule["services"]:
        part = dict(service=kind, value=None, weight=None, reason=None)
        parts.append(part)
        try:
            validate(t, rule["components"][kind])
            norm = dict(single(t["norm_" + kind]), name=kind)
            services = t["service_" + kind]
            require(services and all(r["capacity"] >= 0 for r in services), "Нет данных о вместимости.")
            totals, reason = provision_totals(buildings, frame(services), norm, graph)
            require(totals is not None, reason)
            demand, within = int(totals.demand.sum()), int(totals.supplied.sum())
            part.update(value=ratio(within, demand), demand=demand, within=within, minutes=norm["accessibility"])
        except (ValueError, KeyError) as error:
            part["reason"] = str(error)
    known = [p for p in parts if p["value"] is not None]
    if not known:
        raise ValueError(" ".join(p["reason"] for p in parts))
    for p in known:
        p["weight"] = 1 / len(known)
    details["is_estimated"] = len(known) < len(parts)
    return sum(p["value"] for p in known) / len(known)
