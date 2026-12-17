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


def annotate(output, models):
    methods = models["calculations"]
    links = models["risk"]["lineage"]
    definitions = {d["id"]: d for d in models["indicators"]}
    assignment = output["passport"]
    passport = assignment["passport"]
    rows = {r["id"]: r for r in output["indicators"]}
    rows[links["demand"]] = rows["population"]
    forward, reverse, auxiliary = {}, {}, {}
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
        forward[key] = dict(pair, number=definitions[key]["number"], name=definitions[key]["name"],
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
                part["indicator_ids"] = [key for key, rule in methods.items() if service in rule.get("services", [])]
                part["indicator_numbers"] = [definitions[key]["number"] for key in part["indicator_ids"]]
                if not part.get("layer_id"):
                    part["layer_id"] = next((rows[k].get("layer_id") for k in part["indicator_ids"]
                                            if k in rows and len(methods[k]["services"]) == 1), None)
                for key in part["indicator_ids"]:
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
    if passport.get("social_groups"):
        link(links["demand"], "social", [], "Спрос населения")
    if passport.get("transport") and not passport.get("transport_origins"):
        link(links["demand"], "transport", [], "Веса населения")
    link(links["contour"], "environment", ["land_take"], "Площадь контура")
    for key, row in forward.items():
        if not row["dependencies"]:
            row["context_reason"] = "В задании нет прямой зависимости от этого показателя."
    return dict(version=links["version"], assignment=assignment["id"], baseline_version=assignment["baseline_version"],
                scenario_version=output["scenario_version"], contour=assignment["contour_block_ids"],
                horizon=passport.get("horizon"), indicators=forward, criteria=reverse, external=auxiliary,
                active=len(active), missing=sum(g["value"] is None for g in active.values()))
