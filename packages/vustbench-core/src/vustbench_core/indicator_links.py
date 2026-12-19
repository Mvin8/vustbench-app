"""Versioned links between the assignment, individual service ratios and risk inputs."""


def resolve_reference(reference, definitions):
    if any(d["id"] == reference for d in definitions):
        return reference
    matches = [d["id"] for d in definitions if reference and d.get("number") == reference]
    if len(matches) != 1:
        raise ValueError(f"Неизвестный или неоднозначный показатель {reference}. Подходящие ID {', '.join(matches)}")
    return matches[0]


def validate_links(passport, definitions, rules):
    for ref, row in passport.get("baseline_assessment", {}).get("indicators", {}).items():
        code = resolve_reference(ref, definitions)
        if code not in rules or rules[code]["unit"] != row.get("unit"):
            raise ValueError(f"Несовместимая единица {ref}.")
    for ref in passport.get("indicator_refs", []):
        resolve_reference(ref, definitions)


def project_catalog(catalog, support, provision_types, group_ids, method):
    """Фиксируем состав данных и зависимости независимо от готовности результатов."""
    definitions = catalog["indicators"]
    hidden = set(catalog["city_profile"]["hidden_groups"])
    available = set(provision_types)
    excluded = {}
    services = {}
    for item in definitions:
        key = item["id"]
        kinds = catalog["calculations"][key].get("services", [])
        if any(group["number"] in hidden for group in item["groups"]):
            excluded[key] = "Группа исключена из рабочего профиля."
        elif kinds and not available.intersection(kinds):
            excluded[key] = "Нет подходящих сервисов с нормативами в исходной поставке."
        for kind in kinds:
            services[kind] = key
    nodes = {n["id"]: n for n in support["nodes"]}
    used = set()

    def visit(identifier):
        node = nodes[identifier]
        if node["operation"] == "service":
            used.add(node["service"])
        for dep in node.get("dependencies", []):
            visit(dep["id"])

    for group in group_ids:
        visit(group)
    inputs = {group: list(keys) for group, keys in catalog["project_inputs"].items()}
    inputs["changes"].extend(r["id"] for r in method["changes"]["structure"]["inputs"])
    additional = {row["id"] for dim in method["social_dimensions"] for row in dim.get("inputs", [])}
    inputs["social"] = sorted({services[k] for k in used & available if k in services}
                              | ({"indicator:16"} if group_ids else set()) | (additional - excluded.keys()))
    fire = set(catalog["calculations"]["indicator:113"]["services"])
    if fire.intersection(used):
        inputs["social"].append("access:fire")
    table = catalog["building_comparison"]
    return dict(catalog=[r["id"] for r in definitions if r["id"] not in excluded], excluded=excluded,
                additional=[*table["additional"], "blocks:mxi", "access:fire"],
                measurements={**table["measurements"], **method["measurements"]}, inputs=inputs)


def dependencies(comparison, identifier):
    if identifier in ("blocks:fsi", "blocks:floor_area"):
        identifier = identifier.split(":")[1]
    return [dict(criterion=group) for group, ids in comparison["inputs"].items() if identifier in ids]


def catalog_assessment(items, comparison):
    roles = []
    for row in items:
        key = row["id"]
        visible = key in comparison["catalog"]
        refs = dependencies(comparison, key)
        row.update(visible=visible, dependencies=refs,
                   exclusion_reason=comparison["excluded"].get(key))
        roles.append({**{k: row[k] for k in ("id", "name", "number", "unit", "groups", "visible",
                                              "exclusion_reason", "dependencies")},
                      "comparison_only": visible and not refs})
    return roles


def annotate(output, models):
    methods = models["calculations"]
    links = models["risk"]["lineage"]
    definitions = {d["id"]: d for d in models["indicators"]}
    assignment = output["passport"]
    passport = assignment["passport"]
    rows = {r["id"]: r for r in output["indicators"]}
    rows.setdefault(links["demand"], rows["population"])
    forward, reverse, auxiliary = {}, {}, {}
    table = models.get("comparison")
    for key, rule in methods.items():
        row = rows.get(key, {})
        pair = {k: row.get(k) for k in ("baseline", "scenario", "delta", "reason", "source")}
        if not row:
            pair["reason"] = "Нет сопоставимых данных контура задания."
        if assignment.get("generation"):
            source = row.get("source", {})
            pair["periods"] = {state: source.get(state, {}).get("period", source.get(state, {}).get("horizon", default))
                               for state, default in (("baseline", 0), ("scenario", passport.get("horizon")))}
            pair["comparable"] = pair["delta"] is not None
            pair["reasons"] = {state: source.get(state, {}).get("reason") or pair["reason"]
                               for state in ("baseline", "scenario") if pair[state] is None}
        forward[key] = dict(pair, id=key, groups=definitions[key].get("groups", []), number=definitions[key]["number"], name=definitions[key]["name"],
                            unit=rule["unit"], role=rule["role"], method=rule["method"],
                            method_version=rule["version"], dependencies=[], is_synthetic=output["is_synthetic"])
    active = {r["id"]: r for r in output["criteria"] if r["status"] != "disabled"}

    def link(key, group, path, purpose):
        ref = dict(criterion=group, path=path, purpose=purpose)
        forward[key]["dependencies"].append(ref)
        reverse[group].append(dict(indicator=key, path=path, purpose=purpose))

    def visit(group, children, path):
        for part in children:
            node_path = [*path, part["id"]]
            service = part.get("service")
            if service:
                part["indicator_ids"] = [key for key, rule in methods.items() if service in rule.get("services", [])
                                         and (not table or key in table["inputs"]["social"])]
                part["indicator_numbers"] = [definitions[key]["number"] for key in part["indicator_ids"]]
                if not part.get("layer_id"):
                    part["layer_id"] = next((rows[k].get("layer_id") for k in part["indicator_ids"]
                                            if k in rows and len(methods[k]["services"]) == 1), None)
                if table and service in methods["indicator:113"]["services"]:
                    part["indicator_ids"] = ["access:fire"]
                for key in part["indicator_ids"]:
                    if key not in forward:
                        continue
                    link(key, group, node_path, service)
                auxiliary["service:" + service] = dict(
                    criterion=group, source=output["service_norms"].get(service, {}), unit="б.р.", is_synthetic=output["is_synthetic"],
                    baseline=output["service_totals"]["baseline"].get(service),
                    scenario=output["service_totals"]["scenario"].get(service),
                    version=output["support_version"])
            visit(group, part.get("components", []), node_path)

    for group, result in active.items():
        reverse[group] = []
        visit(group, result["components"], [])
        external = links["external"].get(group, [])
        if group == "investment" and result["aggregation"] == "capitalization_loss":
            external = ["capitalization"]
        for field in external:
            auxiliary[group + ":" + field] = dict(
                criterion=group, version=assignment["version"], source=passport.get("source"), is_synthetic=output["is_synthetic"],
                unit={"natural_areas":"м²", "capitalization":"руб.", "networks":"мин.", "control_pairs":"мин.",
                      "transfers":"мин.", "finance":passport.get("finance", {}).get("currency")}.get(field),
                inputs=[p["id"] for p in result["components"]])
        result["external_ids"] = [k for k, v in auxiliary.items() if v["criterion"] == group]
        result["indicator_links"] = reverse[group]
        if result["aggregation"] == "weighted_mean":
            weight = sum(p.get("weight", 0) for p in result["components"] if p["value"] is not None)
            for part in result["components"]:
                part["contribution"] = (part["weight"] * part["value"] / weight
                                        if weight and result["value"] is not None and part["value"] is not None else None)
    if "goals" in active:
        for goal in active["goals"]["components"]:
            ref = goal["indicator"]
            if ref in forward:
                link(ref, "goals", [goal["id"]], "Цель задания")
            elif ref.startswith("provision:"):
                for key, method in methods.items():
                    if ref.split(":", 1)[1] in method.get("services", []):
                        link(key, "goals", [goal["id"]], "Цель обеспеченности")
    if table:
        for group, ids in table["inputs"].items():
            for key in ids:
                if key in forward and not any(r["criterion"] == group for r in forward[key]["dependencies"]):
                    link(key, group, [key], forward[key]["name"])
    else:
        if passport.get("social_groups"):
            link(links["demand"], "social", [], "Спрос населения")
        if passport.get("transport") and not passport.get("transport_origins"):
            link(links["demand"], "transport", [], "Веса населения")
        link(links["contour"], "environment", ["land_take"], "Площадь контура")
    for key, row in forward.items():
        if not row["dependencies"]:
            row["context_reason"] = "В задании нет прямой зависимости от этого показателя."
    if table:
        visible = set(table["catalog"] + table["additional"])
        groups = {**active, **{r["id"]: r for r in output["management_efficiency"]["diagnostics"]}}
        for key, (section, name, unit, group) in table["measurements"].items():
            criterion = groups["land_take" if group == "environment" else group]
            values = criterion.get("measurements", {}).get(key, {})
            before, after = values.get("baseline"), values.get("scenario")
            delta = after - before if before is not None and after is not None else None
            reason = None if delta is not None else values.get("reason") or criterion.get("reason") or "Нет измерения."
            row = dict(id=key, name=name, unit=values.get("unit") or unit, baseline=before, scenario=after,
                       delta=delta, number="", groups=[dict(name=section, number="")], reason=reason,
                       source=values.get("source") or criterion.get("source"),
                       precision=0 if unit == "шт." else 3, layer_id=values.get("layer_id"))
            if values.get("is_estimated"):
                row["estimated"] = dict(baseline=True, scenario=True, delta=True)
            if values.get("is_pilot"):
                row["is_pilot"] = True
            output["indicators"].append(row)
            visible.add(key)
        for key, row in forward.items():
            row.update(visible=key in visible, exclusion_reason=table["excluded"].get(key),
                       comparison_only=key in visible and not row["dependencies"])
        for row in output["indicators"]:
            key = row["id"]
            row["visible"] = key in visible
            if key in forward:
                row["dependencies"] = forward[key]["dependencies"]
                row["exclusion_reason"] = forward[key]["exclusion_reason"]
            elif key in visible:
                row["dependencies"] = dependencies(table, key)
                related = [ref["criterion"] for ref in row["dependencies"]]
                auxiliary[key] = dict(row, criteria=related, is_synthetic=output["is_synthetic"])
                for group in related:
                    reverse[group].append(dict(indicator=key, path=[group], purpose=row["name"]))
    return dict(version=links["version"], assignment=assignment["id"], baseline_version=assignment["baseline_version"],
                scenario_version=output["scenario_version"], contour=output.get("impact_block_ids", assignment["contour_block_ids"]),
                horizon=passport.get("horizon"), indicators=forward, criteria=reverse, external=auxiliary,
                active=len(active), missing=sum(g["value"] is None for g in active.values()))


def block_catalog(support, groups, available, catalog):
    """Пути от профилей до исходных сервисов и входов деятельности."""
    nodes = {node["id"]: node for node in support["nodes"]}
    paths = {}

    def visit(key, path):
        if key in path:
            raise ValueError("Цикл в зависимостях поддержки.")
        node = nodes[key]
        if node["operation"] in ("activity", "service"):
            paths.setdefault(key, []).append(path)
        for dep in node.get("dependencies", []):
            visit(dep["id"], [*path, key])

    for group in groups:
        visit(group, [])
    from .spb_pilot import ACCESS_TYPES
    roles = {r["id"]: dict(visible=False, dependencies=[], number=r["number"], name=r["name"],
                            unit=r["unit"], groups=r["groups"]) for r in catalog["indicators"]}
    source_ids = {}
    for key, rule in catalog["calculations"].items():
        for kind in rule.get("services", []):
            source_ids.setdefault(kind, []).append(key)
    rows = []
    for key, links in paths.items():
        node = nodes[key]
        service = node.get("service")
        refs = source_ids.get(service, [])
        deps = [dict(criterion="social_damage", path=path) for path in links]
        for ref in refs:
            roles[ref]["dependencies"].extend(deps)
        section = "Обеспеченность сервисами" if service else "Деятельность"
        name = node["name"].removeprefix("Обеспеченность: ")
        if service in ACCESS_TYPES:
            section = "Доступность служб"
        rows.append(dict(id=key, name=name[:1].upper() + name[1:], groups=[dict(name=section, number="")],
                         unit="б.р.", number="", visible=True, dependencies=deps,
                         service=service, activity=node.get("activity"), catalog_ids=refs,
                         layer_id=key if not service or service in available else None))
    return dict(indicators=roles, inputs=rows, active=1, criteria={"social_damage": list(paths)})
