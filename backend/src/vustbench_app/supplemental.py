"""Publish a verified local extraction. No network access or synthetic fallback."""

from datetime import date
import json
from math import isfinite


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def observations(doc, manifest, rules):
    if (doc["year"] != manifest["year"] or doc["territory"] != manifest["territory"]
            or doc.get("synthetic", False) or doc.get("state", "B") != "B"):
        raise ValueError("Источник не соответствует паспорту.")
    date.fromisoformat(doc["retrieved"])
    result = {}
    for row in doc["rows"]:
        key = row["id"]
        if key in result or key not in manifest["series"] or key not in rules:
            raise ValueError(f"Повтор или неизвестный ID {key}.")
        urls = [doc["sources"][name] for name in row["source_ids"]]
        if (row["unit"] != rules[key]["unit"] or not urls or not all(url.startswith("https://") for url in urls)
                or not row["basis"] or not isfinite(row["value"]) or row["origin"] not in
                {"published", "derived", "approximation"} or row["estimated"] != (row["origin"] == "approximation")):
            raise ValueError(f"Непроверенные единицы или происхождение {key}.")
        if row["year"] != doc["year"]:
            result[key] = dict(value=None, reason="Нет источника за общий год.")
            continue
        result[key] = dict(value=row["value"], source=urls[0], details=dict(
            method=row["origin"], method_version=doc["revision"], origin=row["origin"], period=str(row["year"]),
            basis=row["basis"], is_estimated=row["estimated"], links=urls, source_ids=row["source_ids"],
            territory=doc["territory"], retrieved=doc["retrieved"], coverage=doc["territory"]))
    return result


def supplement(store, items):
    settings = store.settings
    data = settings.data_dir
    root = data / "supplemental"
    if not (root / "snapshot.json").is_file():
        return {}
    meta = read(root / "snapshot.json")
    if (meta["state"] != "B" or meta["synthetic"] is not False
            or meta["boundary"] != store._file_version(data / "blocks.geojson")):
        return {}
    rules = read(settings.configuration("indicators.json"))["calculations"]
    rows = {r["id"]: r for r in items}
    extra = {}

    def valid(file):
        return file in meta["files"] and store._file_version(root / file) == meta["files"][file]

    official = f"official/{int(meta['year'])}/extract-v1.json"
    if valid(official):
        extra.update(observations(read(root / official), meta, rules))

    def model(key, value, basis, source, period, **kwargs):
        extra[key] = dict(value=value, source=source, details=dict(
            method="model", origin="model", method_version=meta["version"], period=period,
            is_estimated=True, territory=meta["territory"], retrieved=meta["retrieved"],
            data_version=meta["data_version"], basis=basis, **kwargs))

    current = meta["data_version"] == store.datasets.city_metadata()["data_version"]
    stops = meta["stops"] == store._file_version(data / "services/bus_stop.geojson")
    if valid("analysis/metrics.json"):
        obs = read(root / "analysis/metrics.json")
        if stops:
            s = obs["equipment"]
            model("indicator:9", s["all_three"]/s["known"],
                  f"Навес, скамья и урна на {s['all_three']} из {s['known']} обследованных остановок. "
                  f"Всего {s['total']}. Соответствие нормам не проверено.",
                  "services/bus_stop.geojson", "Дата остановок неизвестна", coverage=s)
        network = (rows.get("indicator:50", {}).get("details") or {}).get("network")
        if network and network == obs["intermodal"]:
            period = f"Сеть {meta['transit_year']}"
            for key, tag, factor, label in [
                ("indicator:60", "smoothness", 100, "Ровное покрытие от good до excellent. Нормы не проверены."),
                ("indicator:68", "lit", 1, "Освещение yes или 24/7. Исправность неизвестна."),
            ]:
                part = obs[tag]
                model(key, factor * part["yes_km"]/part["known_km"],
                      f"{label} Маршруты общественного транспорта, данные по {part['share']:.1%} длины.",
                      "analysis/metrics.json", period, coverage=part, network=network)
            airport = obs["airport"]
            norm = store.city_catalog.get("aeroway_terminal", {})
            if current and stops and airport["minutes"] == norm.get("accessibility"):
                model("indicator:58", airport["within"]/obs["population"],
                      f"Пешком и общественным транспортом до остановок Пулково за {airport['minutes']} мин. "
                      "Дата населения неизвестна.", "analysis/metrics.json", period, coverage=airport,
                      network=network, mode="intermodal", links=[meta["airport_source"]])
    drive_path = f"network/drive-{meta['year']}-results.json"
    if current and stops and valid(drive_path) and valid(f"network/drive-{meta['year']}.urbangraph"):
        drive = read(root / drive_path)
        for key, field, label in [
            ("indicator:49", "settlements", "Направленные пары остановок с названиями посёлков"),
            ("indicator:51", "center", "До остановок у Дворцовой площади"),
            ("indicator:53", "highway", "До общих узлов с федеральными трассами, въезды требуют проверки"),
        ]:
            part = drive[field]
            coverage = (f"{part['reachable_pairs']} из {part['all_pairs']} пар" if field == "settlements"
                        else f"{part['reached']} из {drive['population']} жителей")
            model(key, part["mean"], f"{label}. На автомобиле, без пробок и подхода к сети. Охват {coverage}.",
                  drive_path, f"Граф {meta['graph_date']}, дата объектов неизвестна", coverage=part,
                  network=drive["sha256"], iduedu=drive["iduedu"], mode="car")
    for key, entry in extra.items():
        row = rows.get(key)
        if not row or row["value"] is not None or rules[key]["source"] != "Входы":
            continue
        if entry["value"] is None:
            row["reason"] = entry["reason"]
            continue
        details = entry["details"]
        row.update(entry, status="ready", reason=None, map=None, is_estimated=details["is_estimated"],
                   is_test_method=details["origin"] == "model")
    return dict(year=meta["year"], territory=meta["territory"], version=meta["version"],
                statistics=[k for k in extra if extra[k].get("details", {}).get("origin") in
                            ("published", "derived", "approximation")],
                models=[k for k in extra if extra[k].get("details", {}).get("origin") == "model"])
