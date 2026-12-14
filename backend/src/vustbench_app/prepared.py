"""Read independent indicator tables, keeping incompatible sources out of calculations."""

from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path

from pyproj import CRS
from shapely.geometry import shape


@dataclass
class Delivery:
    header: dict
    tables: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             default=lambda obj: obj.wkb_hex).encode()).hexdigest()


def read_table(path, spec, header):
    if not spec.get("source") or not spec.get("revision") or not spec.get("units"):
        raise ValueError("Нет источника, редакции или единиц.")
    for key in ("territory", "boundary", "state", "synthetic"):
        if spec.get(key, header[key]) != header[key]:
            raise ValueError(f"Несовместимый атрибут {key}.")
    if spec["year"] != header["year"] - int(spec["table"].startswith("previous_")):
        raise ValueError("Несовместимый год наблюдения.")
    target = (path / spec["file"]).resolve()
    if not target.is_relative_to(path.resolve()):
        raise ValueError("Путь вне поставки.")
    raw = json.loads(target.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict) and raw.get("type") == "FeatureCollection":
        crs = CRS.from_user_input(spec["crs"])
        if crs != CRS.from_user_input(header["crs"]) or not crs.is_projected or crs.axis_info[0].unit_conversion_factor != 1:
            raise ValueError("Слои требуют общей проекции в метрах.")
        raw = [dict(f["properties"], geometry=shape(f["geometry"])) for f in raw["features"]]
    if not isinstance(raw, list):
        raise ValueError("Требуется таблица или GeoJSON.")
    rows = {}
    for row in raw:
        key = str(row["id"])
        if not key or row["id"] is None or key in rows:
            raise ValueError(f"Пропуск или повтор ID {key}.")
        if "geometry" in row:
            geom = row["geometry"]
            if not geom.is_valid or geom.is_empty:
                raise ValueError(f"Неверная геометрия {key}.")
        for column in row.keys() - {"id"}:
            if not spec["units"].get(column):
                raise ValueError(f"Нет единицы {column}.")
            if column in {"births", "deaths", "start", "end", "remaining", "employees", "workers", "poor"} and spec["table"] != "life" and spec["units"][column] != "people":
                raise ValueError(f"Ожидается численность {column}.")
            expected = {"length_m": "m", "minutes": "min", "floor_area": "m2", "living_area": "m2",
                        "population": "people", "geometry": "m"}.get(column)
            if expected and spec["units"][column] != expected:
                raise ValueError(f"Неверная единица {column}, ожидается {expected}.")
        rows[key] = row
    return list(rows.values())


def load_delivery(path: Path, *, synthetic=False):
    header = json.loads((path / "manifest.json").read_text(encoding="utf-8-sig"))
    files = header.pop("files")
    if header.get("synthetic") is not synthetic or header.get("state") not in {"B", "S"}:
        raise ValueError("Недопустимый контур поставки или состояние.")
    if not all(header.get(k) for k in ("territory", "boundary", "year", "version", "dataset")):
        raise ValueError("Неполный паспорт поставки.")
    if header["state"] == "S" and not header.get("base_version"):
        raise ValueError("Нет версии исходной территории.")
    result = Delivery(header)
    for spec in files:
        name = spec["table"]
        if name in result.sources:
            raise ValueError(f"Повтор таблицы {name}.")
        result.sources[name] = spec
        try:
            result.tables[name] = read_table(path, spec, header)
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as error:
            result.errors[name] = str(error)
    return result


def evaluate(delivery, rules, *, previous=None, base=None):
    """Compute each independent formula once per set of relevant input columns."""
    from vustbench_core.indicator_methods import calculate, dependencies

    header, tables = delivery.header, delivery.tables
    if header["state"] == "S":
        if not base or base["header"]["version"] != header["base_version"] or base["header"]["state"] != "B":
            raise ValueError("Неверная версия B.")
        if any(header[k] != base["header"][k] for k in ("territory", "boundary", "synthetic")):
            raise ValueError("Несовместимые состояния.")
    rows = {}
    columns = {}
    for code, rule in rules.items():
        fields = dependencies(rule, tables)
        fields.update(rule.get("optional", {}))
        for component in rule.get("components", {}).values():
            fields.update(component)
        if "fallback" in rule and not any(k in tables for k in rule["required"] if k != "blocks"):
            fields.update(rule["fallback"])
        if "intermodal" in fields:
            fields["intermodal"] = [*fields["intermodal"], "transfer"]
        inputs = {}
        for name, keys in fields.items():
            cache_key = name, tuple(keys)
            if cache_key not in columns:
                data = [[r["id"], *(r.get(k) for k in keys)] for r in tables[name]] if name in tables else None
                columns[cache_key] = digest([data, delivery.sources.get(name), delivery.errors.get(name)])
            inputs[name] = columns[cache_key]
        threshold = None
        if code == "indicator:74" and header["state"] == "S":
            threshold = base["rows"][code]["details"].get("threshold")
        stamp = digest([rule, inputs, threshold, header.get("crs"), header["year"], header["boundary"],
                        header["territory"], header["synthetic"]])
        old = (previous or {}).get("rows", {}).get(code)
        changed = [name for name, version in inputs.items() if not old or old["inputs"].get(name) != version]
        if (old and old["stamp"] == stamp and old["origin"] not in ("unknown", "forecast", "invariant")
                and (header["state"] == previous["header"]["state"] or rule["period"] == "snapshot")):
            result = {k: old[k] for k in ("value", "reason", "details")}
            action = "reused"
        else:
            result = calculate(code, rule, tables, header["year"], crs=header.get("crs"), threshold=threshold)
            if header["state"] == "S" and code == "indicator:74" and threshold is None:
                result.update(value=None, reason="Нет порога жилья B.")
            if result["value"] is None:
                errors = [delivery.errors[k] for k in fields if k in delivery.errors]
                if errors:
                    result["reason"] = " ".join(errors)
            action = "computed"
        result, origin = project_input(code, rule, header, base, result)
        rows[code] = dict(result, id=code, unit=rule["unit"], role=rule["role"], stamp=stamp, origin=origin,
                          state=header["state"], version=header["version"], year=header["year"],
                          territory=header["territory"], synthetic=header["synthetic"],
                          inputs=inputs, action=action, changed=changed,
                          sources={k: delivery.sources[k] for k in fields if k in delivery.sources})
    return dict(header=dict(header), rows=rows)


def save_report(directory, report):
    header = report["header"]
    root = directory / ("test" if header["synthetic"] else "city") / header["state"]
    root.mkdir(exist_ok=True, parents=True)
    file = root / (digest([header["dataset"], header["version"]]) + ".json")
    if file.exists():
        if json.loads(file.read_text()) != report:
            raise ValueError("Версия уже сохранена. Задайте новую версию поставки.")
    else:
        with file.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return file


def compare_reports(base, scenario):
    """Only compare like-for-like observations on the same assignment."""
    a, b = base["header"], scenario["header"]
    if (a["state"], b["state"]) != ("B", "S") or b["base_version"] != a["version"]:
        raise ValueError("Подмена исходной версии.")
    if any(a[k] != b[k] for k in ("territory", "boundary", "synthetic", "dataset")):
        raise ValueError("Несовместимые границы или набор.")
    pairs = {}
    for key, left in base["rows"].items():
        right = scenario["rows"][key]
        reason = left["reason"] or right["reason"]
        if a["year"] != b["year"] or left["unit"] != right["unit"]:
            reason = "Несопоставимые периоды или единицы."
        elif signature(left) != signature(right):
            reason = "Изменились метод, охват или состав показателя."
        pairs[key] = dict(baseline=left, scenario=right, reason=reason,
                          delta=None if reason else right["value"] - left["value"])
    return pairs


def signature(row):
    d = row["details"]
    return (d["method"], d["method_version"], d.get("mode"), d.get("threshold"), d.get("minutes"),
            d.get("scope"), [(p["service"], p["weight"], p["minutes"]) for p in d.get("components", [])
                             if p["value"] is not None])


def project_input(code, rule, header, base, result):
    if header["state"] == "B":
        return result, "observation" if rule["period"] != "snapshot" else "model"
    attestation = header.get("confirmed", {}).get(code)
    if attestation:
        if header["year"] != base["header"]["year"] or not isinstance(attestation, str):
            raise ValueError("Для инварианта требуется основание и сопоставимый период.")
        original = base["rows"][code]
        return dict(value=original["value"], reason=original["reason"],
                    details=dict(original["details"], confirmation=attestation)), "invariant"
    if rule["period"] != "snapshot":
        forecast = header.get("forecasts", {}).get(code)
        if not forecast:
            return dict(result, value=None, reason="Нет прогноза или подтверждённой неизменности."), "unknown"
        if not all(forecast.get(k) for k in ("source", "version", "horizon")):
            raise ValueError("Не задан источник, версия или горизонт прогноза.")
        return dict(result, details=dict(result["details"], forecast=forecast)), "forecast"
    return result, "project" if result["value"] is not None else "unknown"
