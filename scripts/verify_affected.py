"""Независимая сверка полной выгрузки версий 12–14 с известными эффектами."""
import json
from math import fsum, isclose
from pathlib import Path
import sys


def verify(result):
    method = result["passport"]["building_evaluation"]
    assert method["spatial_version"] in ("spatial-effects-12", "spatial-effects-13", "spatial-effects-14")
    modules = {m["id"]: m for m in method["modules"]}
    assessment = result["scopes"]["assessment"]
    values, selection = assessment["row"], assessment["selection"]
    table = result["assessment"]
    columns = {name: i for i, name in enumerate(table["columns"])}
    blocks = {r[columns["block_id"]]: r for r in table["rows"]}
    assert len(blocks) == len(table["rows"])
    union = set()

    def get(key, name):
        return blocks[key][columns[name]]

    def ids(item):
        assert len(set(item["ids"])) == len(item["ids"]) == item["count"]
        union.update(item.get("block_ids", item["ids"]))
        return item["ids"]

    def check(field, expected):
        assert isclose(values[field], expected, rel_tol=1e-12, abs_tol=1e-12), (field, values[field], expected)
        return expected

    social = 0.
    for area, weight in modules["social_damage"]["area_weights"].items():
        item = selection["social_damage"][area]
        keys = ids(item)
        assert item["status"] != "missing"
        if not keys:
            continue
        scores = []
        for group in result["passport"]["passport"]["social_groups"]:
            pairs = [(get(k, "risk:" + group), get(k, "baseline_population")) for k in keys]
            pairs = [(x, n) for x, n in pairs if x is not None and n]
            if pairs:
                scores.append(fsum(x*n for x, n in pairs) / fsum(n for _, n in pairs))
        social += weight * fsum(scores) / len(scores)
    check("social_damage", social)

    def land_score(keys):
        if not keys:
            return 0.
        before, after = [fsum(get(k, state + ".land_value") for k in keys) for state in ("baseline", "scenario")]
        if modules["investment"]["version"] == "capitalization-effect-4":
            assert before > 0
            return (after - before) / max(before, after)
        return max(-1, min(1, (after-before)/before))

    land = set(ids(selection["investment"]))
    if method["spatial_version"] in ("spatial-effects-13", "spatial-effects-14"):
        project = set(result["scopes"]["project"]["ids"])
        weights = modules["investment"]["area_weights"]
        check("investment", weights["project"] * land_score(land & project)
              + weights["neighbors"] * land_score(land - project))
    else:
        check("investment", land_score(land))

    ecology = 0.
    for kind, weight in modules["environment"]["component_weights"].items():
        item = selection[kind]
        keys = ids(item)
        effect = 0.
        if keys and kind == "recreation":
            if method["spatial_version"] == "spatial-effects-14":
                zone = set(result["capitalization"]["zone_ids"])
                assert all(any(item[state].get(k, {}).get("block_id") in zone
                               for state in ("baseline", "scenario")) for k in keys)
            def load(state):
                rows = item[state]
                assert set(rows).issubset(keys)
                capacity = fsum(site["capacity"] for site in rows.values())
                return fsum(site["used"] for site in rows.values()) / capacity if capacity else 0.
            effect = load("baseline") - load("scenario")
        elif keys:
            def surface(part):
                if not part:
                    return 0.
                def total(column):
                    return fsum(get(k, "surface.area") * get(k, "surface." + column) for k in part)
                if kind == "noise":
                    return (total("i0") - total("i1")) / (total("i0") + total("i1"))
                return (total("h1") - total("h0")) / total("day")
            if method["spatial_version"] == "spatial-effects-14":
                for area, w in modules["environment"]["area_weights"].items():
                    part = set(keys) & project if area == "project" else set(keys) - project
                    value = surface(part)
                    assert isclose(item["areas"][area]["value"], value, abs_tol=1e-12)
                    assert item["areas"][area]["count"] == len(part)
                    effect += w * value
            else:
                effect = surface(keys)
        ecology += weight * check("environment:" + kind, effect)
    check("environment", ecology)
    assert union == set(assessment["ids"])
    for criterion in result["criteria"]:
        check(criterion["id"], criterion["value"])
    return check("efficiency", fsum(values[k]*m["weight"] for k, m in modules.items()))


if __name__ == "__main__":
    with Path(sys.argv[1]).open() as stream:
        print(verify(json.load(stream)))
