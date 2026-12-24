"""Оценка на фиксированной сетке. Таблицы индексированы по кварталам."""
from math import isclose

import pandas as pd

from .risk import SYMMETRIC_LAND_VERSION, _number, _positive
from .social import support_index


def social_effect(before, after, groups, nodes, methods, *, local_effects=None):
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

    by_group = {}
    for group in groups:
        effect = (after[group] - before[group] if local_effects is None
                  else local_effects["risk:" + group])
        by_group[group] = effect.where(matching(group) & before[group].notna() & after[group].notna())
    scores = pd.DataFrame(by_group, index=before.index)
    result = scores.add_prefix("risk:")
    result["social_damage"] = scores.mean(axis=1)
    result["known"] = scores.count(axis=1)
    for group in groups:
        result["change:" + group] = (after[group] - before[group]).where(scores[group].notna())
    for position in range(4):
        for state, values in (("baseline", before), ("scenario", after)):
            axes = pd.DataFrame({g: values[nodes[g]["dependencies"][position]["id"]] for g in groups},
                                index=values.index)
            result[f"{state}:{position}"] = axes.where(scores.notna()).mean(axis=1)
    for state in ("baseline", "scenario"):
        result[state + ":support"] = support_index(*(result[f"{state}:{i}"] for i in range(4)))
    result["support_change"] = result["scenario:support"] - result["baseline:support"]
    for key, mask in comparable.items():
        comparable[key] = mask & before[key].notna() & after[key].notna()
    return pd.concat([result, pd.DataFrame(comparable).add_prefix("pair:")], axis=1)


def economic_effect(index, land, version=None):
    """Стоимость относится к земле квартала целиком. Вне зоны прогноз неизвестен."""
    data = pd.DataFrame(index=index)
    for side in ("baseline", "scenario"):
        prices = pd.Series(land.get(side, {}), dtype=object).map(_number).astype(float).reindex(index)
        data[side + ".land_value"] = prices.where(prices >= 0)
    old, new = data["baseline.land_value"], data["scenario.land_value"]
    change = (new - old).div(old.where(old > 0))
    data["land_change_pct"] = change * 100
    if version == SYMMETRIC_LAND_VERSION:
        denominator = old.where(old >= new, new).where(old > 0)
        data["investment"] = (new - old).div(denominator)
    else:
        data["investment"] = change.clip(-1, 1)
    return data


def environmental_effect(index, frame, module):
    weights = module["component_weights"]
    columns = ["environment:" + key for key in weights]
    if frame is None or frame.empty or not set(columns) <= set(frame):
        raise ValueError("Нужны три компонента экологического эффекта.")
    for column in columns:
        if not frame[column].between(-1, 1).all():
            raise ValueError(f"Некорректный экологический эффект {column}.")
    scores = frame[columns].mul(list(weights.values())).sum(axis=1, skipna=False)
    return frame.assign(environment=scores).reindex(index)


MODULES = {"social_damage": ("support-effect-1", social_effect),
           "investment": ("capitalization-effect-1", economic_effect),
           "environment": ("environment-effect-1", environmental_effect)}
AFFECTED_VERSIONS = {"social_damage": "support-effect-2", "investment": "capitalization-effect-2",
                     "environment": "environment-effect-2"}
WEIGHTED_LAND_METHODS = ("spatial-effects-13", "spatial-effects-14")
AFFECTED_METHODS = ("spatial-effects-12", *WEIGHTED_LAND_METHODS)
ENVIRONMENT_METHODS = ("spatial-effects-11", *AFFECTED_METHODS)
SIGNED_METHODS = ("spatial-effects-10", *ENVIRONMENT_METHODS)


def validate_modules(method):
    affected = method.get("spatial_version") in AFFECTED_METHODS
    weighted_land = method.get("spatial_version") in WEIGHTED_LAND_METHODS
    weighted_surfaces = method.get("spatial_version") == "spatial-effects-14"
    versions = AFFECTED_VERSIONS if affected else {k: v[0] for k, v in MODULES.items()}
    if weighted_land:
        versions = dict(versions, investment="capitalization-effect-3")
    if weighted_surfaces:
        versions = dict(versions, environment="environment-effect-3")
    if affected and not (0 < (_positive(method.get("effect_tolerance")) or 0) < 1):
        raise ValueError("Нужен допуск сравнения эффектов.")
    modules = method.get("modules")
    if (method.get("version") != "project-3" or method.get("direction") != "higher_is_better"
            or method.get("spatial_version") not in SIGNED_METHODS or method.get("scale") != [-1, 1]
            or not isinstance(modules, list) or not modules):
        raise ValueError("Нужна версия квартальной оценки и список критериев.")
    seen = set()
    for module in modules:
        key = module.get("id") if isinstance(module, dict) else None
        symmetric_land = (key == "investment" and method["spatial_version"] == "spatial-effects-14"
                          and module.get("version") == SYMMETRIC_LAND_VERSION)
        if (not isinstance(key, str) or key not in MODULES or key in seen
                or (not symmetric_land and module.get("version") != versions[key]) or not module.get("name")
                or module.get("direction") != "higher_is_better" or not _positive(module.get("weight"))
                or (key == "investment" and module.get("missing_policy") != "complete_zone")
                or (key == "social_damage" and (module.get("missing_policy") != "paired_groups"
                    or module.get("block_weights") != "baseline_population"))):
            raise ValueError(f"Некорректный модуль оценки квартала {key}.")
        if (key == "social_damage" or (key == "investment" and weighted_land)
                or (key == "environment" and weighted_surfaces)):
            weights = module.get("area_weights")
            external = "impact" if key == "social_damage" else "neighbors"
            if (not isinstance(weights, dict) or set(weights) != {"project", external}
                    or not all(_positive(w) for w in weights.values()) or not isclose(sum(weights.values()), 1)):
                raise ValueError("Нужны положительные веса проекта и зоны влияния с суммой 1.")
        if key == "environment":
            if not weighted_surfaces and ("park_scope" in module or "area_weights" in module):
                raise ValueError("Эта версия экологии не поддерживает веса территорий и отбор по зоне.")
            if weighted_surfaces and module.get("park_scope") != "capitalization_zone":
                raise ValueError("Для парков нужна зона капитализации.")
            weights = module.get("component_weights")
            if (method["spatial_version"] == "spatial-effects-10" or module.get("missing_policy") != "require_all"
                    or not isinstance(weights, dict) or set(weights) != {"noise", "insolation", "recreation"}
                    or not all(w == 1 / 3 for w in weights.values())):
                raise ValueError("Требуются три экологических компонента с весами по ⅓.")
            params = module.get("parameters", {})
            if not all(_positive(params.get(k)) for k in ("storey_height_m", "time_step_min", "grid_step_m",
                                                          "target_noise_db", "source_spacing_m", "min_sun_elevation")):
                raise ValueError("Не заданы параметры экологической модели.")
        seen.add(key)
    if method["spatial_version"] != "spatial-effects-10" and (
            seen != {"social_damage", "investment", "environment"} or any(m["weight"] != 1 / 3 for m in modules)):
        raise ValueError("Требуются три эффекта с весами по ⅓.")
    if not isclose(sum(m["weight"] for m in modules), 1):
        raise ValueError("Сумма весов критериев должна равняться единице.")


def evaluate_modules(method, *inputs, local_effects=None, empty_impact=False, land=None, environment=None):
    validate_modules(method)
    results = []
    efficiency = 0
    for module in method["modules"]:
        key = module["id"]
        options = {"local_effects": local_effects} if key == "social_damage" and local_effects is not None else {}
        if key == "environment":
            data = environmental_effect(inputs[0].index, environment, module)
        elif key == "investment":
            data = MODULES[key][1](inputs[0].index, land or {}, module["version"])
        else:
            data = MODULES[key][1](*inputs, **options)
        if key == "investment" and land and "scope_components" in land:
            for scope, component in land["scope_components"].items():
                data.at[scope, key] = component["value"]
                data.at[scope, "land_change_pct"] = component["change_pct"]
        if key == "social_damage" and local_effects is not None:
            weights = module["area_weights"]
            columns = [key, *local_effects.columns]
            if method["spatial_version"] in AFFECTED_METHODS:
                # Сопоставимость уже проверена для каждой группы в каждом квартале.
                for area in ("project", "impact"):
                    data.loc[area, local_effects.columns] = local_effects.loc[area]
                    data.at[area, key] = local_effects.loc[area].mean()
            direct = data.loc["project", columns]
            # Пустая зона даёт нулевой вклад. Пропуски в непустой зоне сохраняются.
            indirect = 0 if empty_impact else data.loc["impact", columns]
            data.loc["assessment", columns] = direct * weights["project"] + indirect * weights["impact"]
        if not data[key].dropna().between(*method["scale"]).all():
            raise ValueError(f"Эффект {key} вне диапазона [-1, 1].")
        efficiency = efficiency + data[key] * module["weight"]
        results.append(data)
    return pd.concat(results, axis=1, verify_integrity=True).assign(efficiency=efficiency)


def block_comparison(model, method, groups, index, provisions, activities, selected, baseline_population,
                     *, scenario_population=None, capitalization=None, environment=None, cache=None, selection=None):
    from .scenario_provision import activity_inputs
    from .social import SupportResult, evaluate_support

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
        if cache is not None and results:
            old, new = baseline_inputs.align(pd.DataFrame(inputs, index=index))
            dirty = index[~(old.eq(new) | (old.isna() & new.isna())).all(axis=1)]
            cache.count("social_blocks", len(dirty))
            result = results[0]
            if len(dirty):
                patch = evaluate_support(model["nodes"], inputs, dirty)
                def merge(original, updated):
                    return pd.concat([original.drop(dirty), updated]).reindex(index)

                result = SupportResult(merge(result.values, patch.values), merge(result.coverage, patch.coverage))
            results.append(result)
        else:
            baseline_inputs = pd.DataFrame(inputs, index=index)
            results.append(evaluate_support(model["nodes"], inputs, index))
    changed = {k for k in info[0].keys() | info[1].keys() if info[0].get(k) != info[1].get(k)}
    comparison = _compare(method, results, groups, nodes, changed, land=capitalization, environment=environment)
    scopes = spatial_comparison(model, method, groups, comparison, selected, counts, changed,
                                baseline_population, scenario_population, capitalization, environment, selection)
    return comparison, info, dict(zip(("baseline", "scenario"), counts)), scopes


def _compare(method, results, groups, nodes, changed, *, local_effects=None, empty_impact=False, land=None, environment=None):
    scores = evaluate_modules(method, results[0].values, results[1].values, groups, nodes, changed,
                             local_effects=local_effects, empty_impact=empty_impact, land=land, environment=environment)
    parts = [scores]
    for side, result in zip(("baseline", "scenario"), results):
        parts.extend([result.values.add_prefix(side + "."), result.coverage.add_prefix(side + ".coverage.")])
    return pd.concat(parts, axis=1)


def _area_effects(comparison, areas, groups, baseline_population):
    """Фиксируем вес исходных жителей. Для каждой группы берём только парные кварталы."""
    effects = comparison[["risk:" + group for group in groups]]
    population = baseline_population.reindex(comparison.index, fill_value=0)
    totals = {}
    for name, ids in areas.items():
        local = effects.loc[ids]
        weights = population.loc[ids]
        covered = local.notna().mul(weights, axis=0).sum()
        totals[name] = local.mul(weights, axis=0).sum().div(covered.where(covered > 0))
    return pd.DataFrame(totals).T


def _social_selection(comparison, selected, groups, inputs_changed, tolerance):
    effects = comparison[["risk:" + group for group in groups]]
    changed = effects.abs().gt(tolerance).any(axis=1)
    project = comparison.index.isin(selected)
    result = {}
    for part, inside in (("project", project), ("impact", ~project)):
        ids = comparison.index[inside & changed].tolist()
        unknown = (inside & inputs_changed & effects.isna().all(axis=1)).any()
        status = "ready" if ids else "missing" if unknown else "empty"
        result[part] = dict(ids=ids, count=len(ids), status=status)
    return result


def _land_assessment(method, components):
    total = components["total"]
    if method["spatial_version"] not in WEIGHTED_LAND_METHODS:
        return total
    weights = next(m["area_weights"] for m in method["modules"] if m["id"] == "investment")
    # Суммы и процент всей зоны сохраняются. Взвешиваем только баллы её частей.
    for key in weights:
        if components[key]["value"] is None:
            return dict(total, value=None, status="missing", reason=components[key]["reason"])
    return dict(total, value=sum(w * components[k]["value"] for k, w in weights.items()))


def spatial_comparison(model, method, groups, comparison, selected, counts, changed,
                       baseline_population, scenario_population, capitalization=None, environment=None, selection=None):
    """Сохраняем профиль всего участка и отдельно формируем выборки для баллов."""
    from .social import evaluate_support

    nodes = {n["id"]: n for n in model["nodes"]}
    current = method["spatial_version"] in AFFECTED_METHODS
    if capitalization:
        components = {row["id"]: row for row in capitalization["components"]}
        total = _land_assessment(method, components)
    affected = pd.Series(False, index=comparison.index)
    for key, node in nodes.items():
        if node["operation"] in ("activity", "service") and "pair:" + key in comparison:
            diff = comparison["scenario." + key] - comparison["baseline." + key]
            affected |= comparison["pair:" + key] & diff.abs().gt(1e-12)
            if current:
                affected |= comparison["baseline." + key].isna() != comparison["scenario." + key].isna()
                if node.get("activity") in changed:
                    affected |= comparison["baseline." + key].notna()
    areas = {"project": comparison.index.intersection(selected),
             "impact": comparison.index[affected].difference(selected),
             "city": comparison.index}
    areas["assessment"] = areas["project"].union(areas["impact"], sort=False)
    scored = areas.copy()
    if current:
        selection = {} if selection is None else selection
        social = _social_selection(comparison, selected, groups, affected, method["effect_tolerance"])
        selection["social_damage"] = social
        for part in ("project", "impact"):
            scored[part] = pd.Index(social[part]["ids"])
        areas["impact"] = scored["impact"]
        ids = set(scored["project"]) | set(scored["impact"])
        if capitalization:
            selection["investment"] = {k: total[k] for k in ("ids", "count", "status", "reason")}
        for component in ("investment", "noise", "insolation", "recreation"):
            item = selection.get(component, {})
            ids.update(item.get("block_ids", item.get("ids", [])))
        areas["assessment"] = scored["assessment"] = comparison.index.intersection(ids)
        comparison["baseline_population"] = baseline_population.reindex(comparison.index, fill_value=0)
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
    local_effects = _area_effects(comparison, scored, groups, baseline_population)
    if current:
        for part in ("project", "impact"):
            if not len(scored[part]) and social[part]["status"] == "empty":
                local_effects.loc[part] = 0.
            elif local_effects.loc[part].isna().all():
                social[part].update(status="missing", reason="Нет сопоставимых групп с исходным населением.")
    land = {}
    if capitalization:
        # Зона капитализации определяется радиусами модели независимо от социальных эффектов.
        if current:
            land["scope_components"] = {"assessment": total, "project": components["project"]}
        for side in ("baseline", "scenario"):
            prices = comparison[side + ".land_value"]
            land[side] = {"assessment": components["total"][side], "project": components["project"][side],
                          **{k: prices.loc[areas[k]].sum(min_count=max(1, len(areas[k])))
                             for k in ("impact", "city")}}
    scores = _compare(method, results, groups, nodes, changed, local_effects=local_effects,
                      empty_impact=not current and areas["impact"].empty, land=land, environment=environment)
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
            scopes[name]["loss_any_group"] = int(comparison.loc[ids, ["risk:" + g for g in groups]].lt(-1e-12).any(axis=1).sum())
        if name != "city":
            scopes[name]["ids"] = list(ids)
    if current:
        scopes["assessment"]["selection"] = selection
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
                groups=profiles, axes=overall, indicators=indicators,
                **{k: v for k, v in row.items() if k == "environment" or "environment:" in k})
