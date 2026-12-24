"""Сохранённые квартальные оценки и выборка данных одного квартала."""
import json

import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq

from vustbench_core.block_risk import SIGNED_METHODS, block_detail


ENVIRONMENT = {
    "environment:noise": ("Шумовое воздействие", "дБ"),
    "environment:insolation": ("Инсоляция", "ч/день"),
    "environment:recreation": ("Рекреационная нагрузка", "%"),
}


def with_efficiency_layer(result):
    """Ранее сохранённые запуски версии 10 уже содержат балл в assessment.parquet."""
    method = result.get("passport", {}).get("building_evaluation", {})
    if method.get("spatial_version") in SIGNED_METHODS:
        layers = result["layers"]
        if not any(item["id"] == "efficiency" for item in layers):
            layer = dict(id="efficiency", name="Эффективность по кварталам", unit="б.р.",
                         range=method["scale"], precision=3)
            return dict(result, layers=[*layers, layer])
    return result


def describe(output, evaluation, models, blocks):
    frame = evaluation["comparison"]
    scopes = output["scopes"] = evaluation["scopes"]
    for scope in scopes.values():
        ids = scope.get("ids", frame.index)
        scope["bounds"] = list(blocks.loc[ids, "geometry"].total_bounds) if len(ids) else output["city"]["bounds"]
    missing = blocks.index.difference(frame.index)
    if len(missing):
        if blocks.loc[missing].geom_type.isin(["Polygon", "MultiPolygon"]).any():
            raise ValueError("Пропущены кварталы в расчёте.")
        frame = frame.reindex(blocks.index)
        frame.loc[missing, "known"] = 0
        frame["known"] = frame.known.astype(int)
        evaluation["comparison"] = frame
    output["excluded_geometry"] = list(missing)
    method = output["passport"]["building_evaluation"]
    links = models["comparison"]
    inputs = links["inputs"]
    groups = output["passport"]["passport"]["social_groups"]
    names = {node["id"]: node["name"] for node in models["support"]["nodes"]}
    layers = output["layers"]
    change_title = "Изменение поддержки желаемого образа жизни"
    for key, title in [("support_change", change_title),
                       *(("change:" + g, change_title + " · " + names[g]) for g in groups),
                       *((m["id"], m["name"]) for m in method["modules"]),
                       *(("risk:" + g, "Социальный эффект · " + names[g]) for g in groups)]:
        layers.append(dict(id=key, name=title, unit="б.р.", range=method["scale"], precision=3,
                           colors=["#a8071a", "#ff7875", "#f0f0f0", "#73d13d", "#237804"]))
    for item in inputs:
        kind = item["service"]
        if not item["layer_id"]:
            continue
        services = {side: [kind] for side, data in evaluation["building_provision"].items()
                    if f"{kind}.demand" in data}
        providers = {}
        for state, sources in evaluation.get("providers", {}).items():
            if kind not in sources:
                continue
            points = sources[kind].copy()
            points.geometry = points.geometry.representative_point()
            points["name"] = item["name"]
            points["id"] = points.index.astype(str)
            providers[state] = json.loads(points.to_json(drop_id=True, na="null"))
        layers.append(dict(id=item["id"], name=item["name"], unit=item["unit"], range=[0, 1], precision=3,
                           providers=providers,
                           building_services=services, building_delta=len(services) == 2))
        item["estimated"] = {side: kind in estimated or bool(item["activity"])
                             for side, estimated in zip(("baseline", "scenario"), evaluation["estimates"])}
    totals = scopes["assessment"]["row"]
    criteria = [dict(module, value=totals[module["id"]], layer_id=module["id"]) for module in method["modules"]]
    ecology = next((row for row in criteria if row["id"] == "environment"), None)
    if ecology:
        zone = frame.index[frame.environment.notna()]
        output["environment"] = dict(zone_ids=list(zone), bounds=list(blocks.loc[zone, "geometry"].total_bounds))
        ecology["components"] = []
        for key, (title, unit) in ENVIRONMENT.items():
            kind = key.split(":")[1]
            layers.append(dict(id=key, name=title, unit="б.р.", range=method["scale"], precision=3))
            ecology["components"].append(dict(id=key, layer_id=key, name=title, unit=unit,
                weight=ecology["component_weights"][kind], value=totals[key],
                baseline=totals["baseline." + key], scenario=totals["scenario." + key]))
            areas = scopes["assessment"].get("selection", {}).get(kind, {}).get("areas")
            if areas:
                ecology["components"][-1]["components"] = [
                    dict(id=key + ":" + area, name=name, layer_id=key, unit=unit, **areas[area])
                    for area, name in (("project", "Проект"), ("neighbors", "Контекст"))]
    land = evaluation.get("capitalization")
    if land:
        output["capitalization"] = {key: value for key, value in land.items()
                                    if key not in ("baseline", "scenario", "area", "components")}
        output["capitalization"]["bounds"] = list(blocks.loc[land["zone_ids"], "geometry"].total_bounds)
        group = next(row for row in criteria if row["id"] == "investment")
        total = scopes["assessment"].get("selection", {}).get("investment", land["components"][0])
        group.update(components=land["components"], reason=total["reason"], status=total["status"],
                     source=models["risk"]["spb_investment"]["source"], is_estimated=True)
        layers.append(dict(id="land_change_pct", name="Изменение капитализации", unit="%",
                           range=[-100, 100], precision=3))
    output.update(schema_version="block-assessment-1", criteria=criteria, lineage=links,
                  indicators=inputs, block_ids=list(blocks.index), activity_sources=evaluation["activities"],
                  support_model=models["support"], checks=evaluation["checks"], admission=evaluation["status"])
    output.pop("blocks", None)


def save_tables(folder, evaluation, blocks):
    frame = evaluation["comparison"]
    if not frame.index.equals(blocks.index) or not frame.index.is_unique:
        raise ValueError("Неполная сетка кварталов.")
    frame.rename_axis("block_id").to_parquet(folder / "assessment.parquet")
    blocks[["id", "geometry"]].to_parquet(folder / "blocks.parquet", index=False)


def impact_changes(path, result, group):
    if group and group not in result["passport"]["passport"]["social_groups"]:
        raise FileNotFoundError(group)
    columns = (["baseline." + group, "scenario." + group, "change:" + group] if group else
               ["baseline:support", "scenario:support", "support_change"])
    data = pd.read_parquet(path.with_name("assessment.parquet"), columns=columns)
    data = data.loc[result["scopes"]["impact"]["ids"]].copy()
    data.columns = ["baseline", "scenario", "delta"]
    data = data.sort_values("delta", key=abs, ascending=False, kind="stable")
    rows = data.rename_axis("id").reset_index()
    return rows.astype(object).where(rows.notna(), None).to_dict("records")


def _project_inventory(path, ids, indicators):
    """Only count local facilities. Provision itself also includes reachable external supply."""
    source = path.with_name("block-inputs.parquet")
    if not ids or not source.is_file():
        return
    fields = ("facilities", "capacity", "demand", "supplied")
    schema = set(pq.read_schema(source).names)
    columns = {item["id"]: [f"{item['service']}.{field}" for field in fields]
               for item in indicators if item.get("service")}
    complete = {key: names for key, names in columns.items() if schema.issuperset(names)}
    if not complete:
        return
    names = sorted({name for group in complete.values() for name in group})
    data = pd.read_parquet(source, columns=["state", *names], filters=[("block_id", "in", ids)])
    totals = data.groupby("state").sum(min_count=len(ids)).reindex(["baseline", "scenario"])
    for item in indicators:
        if item["id"] in complete:
            values = totals[complete[item["id"]]]
            if values.notna().all().all():
                item["local"] = {state: dict(zip(fields, row.tolist())) for state, row in values.iterrows()}


def details(path, result, block_id, group=None):
    if block_id.startswith("scope:"):
        scope = result.get("scopes", {}).get(block_id.removeprefix("scope:"))
        if scope is None:
            raise FileNotFoundError(block_id)
        detail = block_detail(scope["row"], result["support_model"], result["passport"]["passport"]["social_groups"],
                              result["indicators"])
        if block_id in ("scope:project", "scope:assessment"):
            _project_inventory(path, result["scopes"]["project"].get("ids"), detail["indicators"])
        if block_id == "scope:impact" and group is not None:
            detail["changes"] = impact_changes(path, result, group)
            detail["change_group"] = group
        selection = scope.get("selection")
        if selection:
            detail["selection"] = selection
            if detail["risk"] is None:
                detail["reason"] = next((p["reason"] for p in selection["social_damage"].values()
                                         if p.get("reason")), "Нет сопоставимых профилей групп.")
        elif not scope["count"]:
            detail["reason"] = "За пределами проекта нет кварталов с изменением сопоставимых показателей."
        elif not detail["known"]:
            detail["reason"] = "Нет сопоставимых профилей групп."
        return dict(detail, block_id=block_id, run_id=result["id"], bounds=scope["bounds"])
    if block_id not in result["block_ids"]:
        raise FileNotFoundError(block_id)
    frame = pd.read_parquet(path.with_name("assessment.parquet"), filters=[("block_id", "==", block_id)])
    row = frame.astype(object).where(frame.notna(), None).iloc[0].to_dict()
    detail = block_detail(row, result["support_model"], result["passport"]["passport"]["social_groups"],
                          result["indicators"])
    geometry = gpd.read_parquet(path.with_name("blocks.parquet"), filters=[("id", "==", block_id)])
    if block_id in result["excluded_geometry"]:
        detail["reason"] = "В исходном слое у квартала нет полигональной границы."
    elif not detail["known"]:
        detail["reason"] = "Нет сопоставимых профилей групп."
    return dict(detail, block_id=block_id, run_id=result["id"], bounds=list(geometry.total_bounds))


def axis_changes(path, result, metric, axis):
    """Используем тот же набор сопоставимых групп и входов, что на диаграмме."""
    table = path.with_name("assessment.parquet")
    if metric == "support_change":
        old, new = f"baseline:{axis}", f"scenario:{axis}"
        data = pd.read_parquet(table, columns=[old, new])
        return data[new] - data[old]
    group = metric.removeprefix("change:")
    if not metric.startswith("change:") or group not in result["passport"]["passport"]["social_groups"]:
        raise ValueError("Направление доступно только для изменения поддержки.")
    node = next(n for n in result["support_model"]["nodes"] if n["id"] == group)
    key = node["dependencies"][axis]["id"]
    old, new, pair = "baseline." + key, "scenario." + key, "pair:" + key
    data = pd.read_parquet(table, columns=[old, new, pair])
    return (data[new] - data[old]).where(data[pair])


def layer(path, result, metric, state, axis=None):
    if not any(item["id"] == metric for item in with_efficiency_layer(result)["layers"]):
        raise FileNotFoundError(metric)
    blocks = gpd.read_parquet(path.with_name("blocks.parquet"))
    if axis is not None:
        if state != "scenario" or axis not in range(4):
            raise ValueError("Ожидается одно из четырёх направлений сравнения.")
        values = axis_changes(path, result, metric, axis)
    elif any(item["id"] == metric for item in result["indicators"]):
        if state == "delta":
            old, new, pair = ("baseline." + metric, "scenario." + metric, "pair:" + metric)
            data = pd.read_parquet(path.with_name("assessment.parquet"), columns=[old, new, pair])
            values = (data[new] - data[old]).where(data[pair])
        else:
            column = state + "." + metric
            values = pd.read_parquet(path.with_name("assessment.parquet"), columns=[column])[column]
    else:
        if state != "scenario":
            raise ValueError("Оценка относится к сравнению состояний.")
        values = pd.read_parquet(path.with_name("assessment.parquet"), columns=[metric])[metric]
    return blocks.assign(value=blocks.id.map(values))


def export(path, result):
    """Колонки и массивы значений без повторения графа или имён полей по кварталам."""
    yield json.dumps(result, ensure_ascii=False)[:-1]
    for name in ("assessment", "block-inputs"):
        table = pq.ParquetFile(path.with_name(name + ".parquet"))
        yield ', "' + name + '":{"columns":' + json.dumps(table.schema_arrow.names) + ',"rows":['
        separator = ""
        for batch in table.iter_batches(batch_size=256):
            rows = batch.to_pandas(ignore_metadata=True).to_json(orient="values", double_precision=15)
            yield separator + rows[1:-1]
            separator = ","
        yield "]}"
    yield "}"
