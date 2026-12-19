"""Оценка на фиксированной сетке. Таблицы индексированы по кварталам."""
from math import isclose

import pandas as pd

from .risk import _number, _positive
from .social import support_index


def social_damage(before, after, groups, nodes, methods, *, local_losses=None):
    """Сравниваем только пары с одинаковыми доступными листьями графа."""
    comparable = {}

    def matching(key):
        if key not in comparable:
            node = nodes[key]
            mask = before[key].notna() == after[key].notna()
            if node.get("activity") in methods:
                mask &= before[key].isna()
            for dep in node.get("dependencies", []):
                mask &= matching(dep["id"])
            comparable[key] = mask
        return comparable[key]

    losses = {}
    for group in groups:
        loss = ((before[group] - after[group]).clip(lower=0) if local_losses is None
                else local_losses["risk:" + group])
        losses[group] = loss.where(matching(group) & before[group].notna() & after[group].notna())
    risks = pd.DataFrame(losses, index=before.index)
    result = risks.add_prefix("risk:")
    result["social_damage"] = risks.mean(axis=1)
    result["known"] = risks.count(axis=1)
    for group in groups:
        result["change:" + group] = (after[group] - before[group]).where(risks[group].notna())
    for position in range(4):
        for state, values in (("baseline", before), ("scenario", after)):
            axes = pd.DataFrame({g: values[nodes[g]["dependencies"][position]["id"]] for g in groups},
                                index=values.index)
            result[f"{state}:{position}"] = axes.where(risks.notna()).mean(axis=1)
    for state in ("baseline", "scenario"):
        result[state + ":support"] = support_index(*(result[f"{state}:{i}"] for i in range(4)))
    result["support_change"] = result["scenario:support"] - result["baseline:support"]
    for key, mask in comparable.items():
        comparable[key] = mask & before[key].notna() & after[key].notna()
    return pd.concat([result, pd.DataFrame(comparable).add_prefix("pair:")], axis=1)


def economic_risk(index, land):
    """Стоимость относится к земле квартала целиком. Вне зоны прогноз неизвестен."""
    data = pd.DataFrame(index=index)
    for side in ("baseline", "scenario"):
        prices = pd.Series(land.get(side, {}), dtype=object).map(_number).astype(float).reindex(index)
        data[side + ".land_value"] = prices.where(prices >= 0)
    old, new = data["baseline.land_value"], data["scenario.land_value"]
    change = (new - old).div(old.where(old > 0))
    data["land_change_pct"] = change * 100
    data["investment"] = (-change).clip(lower=0)
    return data


MODULES = {"social_damage": ("support-loss-3", social_damage),
           "investment": ("capitalization-loss-1", economic_risk)}


def validate_modules(method):
    modules = method.get("modules")
    if (method.get("version") != "project-3" or method.get("direction") != "higher_is_better"
            or not isinstance(modules, list) or not modules):
        raise ValueError("Нужна версия квартальной оценки и список критериев.")
    seen = set()
    for module in modules:
        key = module.get("id") if isinstance(module, dict) else None
        if (not isinstance(key, str) or key not in MODULES or key in seen
                or module.get("version") != MODULES[key][0] or not module.get("name")
                or module.get("direction") != "higher_is_worse" or not _positive(module.get("weight"))
                or (key == "investment" and module.get("missing_policy") != "complete_zone")
                or (key == "social_damage" and (module.get("missing_policy") != "paired_groups"
                    or module.get("block_weights") != "baseline_population"))):
            raise ValueError(f"Некорректный модуль оценки квартала {key}.")
        if key == "social_damage":
            weights = module.get("area_weights")
            if (not isinstance(weights, dict) or set(weights) != {"project", "impact"}
                    or not all(_positive(w) for w in weights.values()) or not isclose(sum(weights.values()), 1)):
                raise ValueError("Нужны положительные веса проекта и зоны влияния с суммой 1.")
        seen.add(key)
    if not isclose(sum(m["weight"] for m in modules), 1):
        raise ValueError("Сумма весов критериев должна равняться единице.")


def evaluate_modules(method, *inputs, local_losses=None, empty_impact=False, land=None):
    validate_modules(method)
    results = []
    loss = 0
    for module in method["modules"]:
        key = module["id"]
        options = {"local_losses": local_losses} if key == "social_damage" and local_losses is not None else {}
        if key == "investment":
            data = MODULES[key][1](inputs[0].index, land or {})
        else:
            data = MODULES[key][1](*inputs, **options)
        if key == "social_damage" and local_losses is not None:
            weights = module["area_weights"]
            columns = [key, *local_losses.columns]
            direct = data.loc["project", columns]
            # Пустая зона не даёт ущерба. Пропуски в непустой зоне сохраняются.
            indirect = 0 if empty_impact else data.loc["impact", columns]
            data.loc["assessment", columns] = direct * weights["project"] + indirect * weights["impact"]
        if not data[key].dropna().between(0, 1).all():
            raise ValueError(f"Риск {key} вне диапазона [0, 1].")
        loss = loss + data[key] * module["weight"]
        results.append(data)
    return pd.concat(results, axis=1, verify_integrity=True).assign(efficiency=(1 - loss).clip(0, 1))


def block_comparison(model, method, groups, index, provisions, activities, selected, baseline_population,
                     *, scenario_population=None, capitalization=None):
    from .scenario_provision import activity_inputs
    from .social import evaluate_support

    nodes = {n["id"]: n for n in model["nodes"]}
    results, info, counts = [], [], []
    for (_, _, _, raw), activity in zip(provisions, activities):
        inputs = {k: v.supplied.div(v.demand.where(v.demand > 0)) for k, v in raw.items()}
        activity_inputs(model, activity, index, {}, inputs)
        facts = dict(raw)
        for key, data in activity.items():
            facts[key] = pd.DataFrame.from_dict(data["blocks"], orient="index").reindex(index)
        counts.append(pd.concat(facts, axis=1) if facts else pd.DataFrame(index=index))
        info.append({k: {field: v[field] for field in ("version", "method", "source")} for k, v in activity.items()})
        results.append(evaluate_support(model["nodes"], inputs, index))
    changed = {k for k in info[0].keys() | info[1].keys() if info[0].get(k) != info[1].get(k)}
    comparison = _compare(method, results, groups, nodes, changed, land=capitalization)
    scopes = spatial_comparison(model, method, groups, comparison, selected, counts, changed,
                                baseline_population, scenario_population, capitalization)
    return comparison, info, dict(zip(("baseline", "scenario"), counts)), scopes


def _compare(method, results, groups, nodes, changed, *, local_losses=None, empty_impact=False, land=None):
    risks = evaluate_modules(method, results[0].values, results[1].values, groups, nodes, changed,
                             local_losses=local_losses, empty_impact=empty_impact, land=land)
    parts = [risks]
    for side, result in zip(("baseline", "scenario"), results):
        parts.extend([result.values.add_prefix(side + "."), result.coverage.add_prefix(side + ".coverage.")])
    return pd.concat(parts, axis=1)


def _area_losses(comparison, areas, groups, baseline_population):
    """Фиксируем вес исходных жителей. Для каждой группы берём только парные кварталы."""
    losses = comparison[["risk:" + group for group in groups]]
    population = baseline_population.reindex(comparison.index, fill_value=0)
    totals = {}
    for name, ids in areas.items():
        local = losses.loc[ids]
        weights = population.loc[ids]
        covered = local.notna().mul(weights, axis=0).sum()
        totals[name] = local.mul(weights, axis=0).sum().div(covered.where(covered > 0))
    return pd.DataFrame(totals).T


def spatial_comparison(model, method, groups, comparison, selected, counts, changed,
                       baseline_population, scenario_population, capitalization=None):
    """Одна граница для обеих сторон. Внешние изменения определяем по входам активных групп."""
    from .social import evaluate_support

    nodes = {n["id"]: n for n in model["nodes"]}
    affected = pd.Series(False, index=comparison.index)
    for key, node in nodes.items():
        if node["operation"] in ("activity", "service") and "pair:" + key in comparison:
            diff = comparison["scenario." + key] - comparison["baseline." + key]
            affected |= comparison["pair:" + key] & diff.abs().gt(1e-12)
    areas = {"project": comparison.index.intersection(selected),
             "impact": comparison.index[affected].difference(selected),
             "city": comparison.index}
    areas["assessment"] = areas["project"].union(areas["impact"], sort=False)
    results = []
    for frame in counts:
        # Отсутствие спроса во всей выборке оставляет вход неизвестным.
        sums = pd.DataFrame({name: frame.reindex(ids).sum(min_count=max(1, len(ids)))
                             for name, ids in areas.items()}).T
        inputs = {}
        if not sums.empty:
            for kind in sums.columns.get_level_values(0).unique():
                data = sums[kind]
                inputs[kind] = data.supplied.div(data.demand.where(data.demand > 0))
        results.append(evaluate_support(model["nodes"], inputs, pd.Index(areas)))
    local_losses = _area_losses(comparison, areas, groups, baseline_population)
    land = {}
    if capitalization:
        # Зона капитализации определяется радиусами модели независимо от социальных эффектов.
        components = {row["id"]: row for row in capitalization["components"]}
        for side in ("baseline", "scenario"):
            prices = comparison[side + ".land_value"]
            land[side] = {"assessment": components["total"][side], "project": components["project"][side],
                          **{k: prices.loc[areas[k]].sum(min_count=max(1, len(areas[k])))
                             for k in ("impact", "city")}}
    scores = _compare(method, results, groups, nodes, changed, local_losses=local_losses,
                      empty_impact=areas["impact"].empty, land=land)
    population = baseline_population if scenario_population is None else scenario_population
    rows = scores.astype(object).where(scores.notna(), None).to_dict("index")

    def distribution(changes):
        result = {}
        for label, mask in (("gain", changes > 1e-12), ("loss", changes < -1e-12),
                            ("stable", changes.abs() <= 1e-12), ("unknown", changes.isna())):
            result[label] = dict(blocks=int(mask.sum()),
                                 residents=int(population.reindex(changes.index[mask]).sum()))
        return result

    scopes = {}
    for name, ids in areas.items():
        scopes[name] = dict(row=rows[name], count=len(ids), distribution=distribution(comparison.loc[ids, "support_change"]))
        if name in ("city", "assessment"):
            scopes[name]["group_distributions"] = {g: distribution(comparison.loc[ids, "change:" + g]) for g in groups}
            scopes[name]["loss_any_group"] = int(comparison.loc[ids, ["risk:" + g for g in groups]].gt(1e-12).any(axis=1).sum())
        if name != "city":
            scopes[name]["ids"] = list(ids)
    return scopes


def block_detail(row, model, groups, inputs):
    """Раскрыть только выбранный квартал из сохранённых чисел."""
    nodes = {node["id"]: node for node in model["nodes"]}

    def pair(old, new, valid):
        return dict(baseline=old, scenario=new, delta=new - old if valid else None)

    def visit(key):
        node = nodes[key]
        item = pair(row["baseline." + key], row["scenario." + key], row.get("pair:" + key))
        item.update(id=key, name=node["name"])
        deps = node.get("dependencies", [])
        if deps:
            children = item["children"] = [visit(d["id"]) for d in deps]
            if node["operation"] == "weighted_mean":
                for side in ("baseline", "scenario"):
                    known = [(child, dep.get("weight", 1)) for child, dep in zip(children, deps) if child[side] is not None]
                    total = sum(weight for _, weight in known)
                    for child, weight in known:
                        child[side + "_weight"] = weight / total
        if item["delta"] is None:
            item["reason"] = ("Нет данных" if None in (item["baseline"], item["scenario"])
                              else "Различаются входные данные или метод")
        return item

    profiles = []
    for group in groups:
        profile = visit(group)
        profile.update(risk=row["risk:" + group])
        profiles.append(profile)
    overall = [pair(row[f"baseline:{i}"], row[f"scenario:{i}"], row["known"] > 0) for i in range(4)]
    indicators = [{**visit(item["id"]), **item} for item in inputs]
    support = pair(row.get("baseline:support"), row.get("scenario:support"), row.get("support_change") is not None)
    return dict(efficiency=row["efficiency"], risk=row["social_damage"], investment=row.get("investment"),
                land_change_pct=row.get("land_change_pct"), known=row["known"], support=support,
                groups=profiles, axes=overall, indicators=indicators)
