"""Territory statistics for the documented VUStBench test inputs."""

from collections import defaultdict
from itertools import combinations
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.sparse.csgraph import shortest_path
from shapely import union_all

from .aggregation import building_blocks
from .datasets import CityDataset


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _properties(path: Path) -> list[dict]:
    return [feature["properties"] for feature in _read(path)["features"]]


def _total(rows, field):
    return sum(row[field] for row in rows)


def _ratio(numerator, denominator, scale=1):
    return float(numerator / denominator * scale) if denominator else None


def _join(frame, path: Path, key: str):
    extra = pd.read_parquet(path).set_index(key, verify_integrity=True)
    if set(frame.index) != set(extra.index):
        raise ValueError(f"Supplement IDs do not match {path.name}")
    return frame.join(extra)


def _geography(city, supplement: Path, artifacts: Path):
    blocks = _join(city.blocks, supplement / "block_attributes.parquet", "block_id")
    try:
        area_crs = blocks.estimate_utm_crs()
    except RuntimeError:
        area_crs = 6933
    geometry = blocks.to_crs(area_crs).geometry.make_valid()

    def extent(mask):
        return union_all(geometry[mask].array, grid_size=0.01)

    territory = union_all(geometry.array, grid_size=0.01)
    urban = extent(blocks.urbanized)
    area = territory.area
    population = city.buildings.population_balanced
    in_blocks = building_blocks(city, artifacts).notna()
    return {
        "1.1": area / 1e6,
        "1.2": _ratio(urban.area, area, 100),
        "1.3": extent(~blocks.urbanized & blocks.transformable).difference(urban).area / 1e6,
        "1.4": extent(blocks.urbanized & blocks.transformable).area / 1e6,
        "1.5": territory.difference(urban).area / 1e6,
        "1.6": urban.area / 1e6,
        "2.1": _ratio(extent(blocks.protected).area, area, 100),
        "2.2": extent(blocks.urban_green).area / 1e6,
        "2.3": extent(blocks.legacy_harm).area / 1e6,
        "2.4": _ratio(extent(blocks.anthropogenic_impact).area, area, 100),
        "3.2": _ratio(population[in_blocks].sum(), area / 1e6),
    }


def _life_expectancy(records: list[dict], sex: str | None = None) -> float:
    ages = defaultdict(list)
    for record in records:
        if sex is None or record["sex"] == sex:
            ages[record["age_from"]].append(record)
    survival = 1.0
    years = 0.0
    for age, rows in sorted(ages.items()):
        rate = _total(rows, "deaths") / _total(rows, "person_years")
        width = rows[0]["interval_years"]
        if width is None:
            return years + survival / rate
        lived = rows[0]["mean_years_lived_by_decedents"]
        probability = width * rate / (1 + (width - lived) * rate)
        if not 0 <= probability <= 1:
            raise ValueError(f"Invalid death probability for age {age}")
        deaths = survival * probability
        survival -= deaths
        years += width * survival + lived * deaths
    raise ValueError("Life table requires an open final age interval")


def _population(year, data, sector_population, population, commuting):
    current = [row for row in data["demography"] if row["year"] == year]
    mean_population = (_total(current, "population_open") + _total(current, "population_close")) / 2
    ages = data["age_exposures_multi_year"]
    expectancy = _life_expectancy(ages)
    gap = abs(_life_expectancy(ages, "female") - _life_expectancy(ages, "male"))
    groups = data["settlements"]
    observations = [row for row in data["population_observations"] if row["year"] == year]

    def inhabitants(field, value):
        return sum(sector_population[row["settlement_id"]] for row in groups if row[field] == value)

    in_agglomerations = sum(row["agglomeration_id"] is not None for row in groups)
    return {
        "1.7": _ratio(_total(observations, "urban_quality_satisfied"), _total(observations, "urban_quality_respondents")),
        "3.3": _ratio(_total(current, "births"), mean_population),
        "3.4": _ratio(_total(current, "deaths"), mean_population),
        "3.5": _ratio(_total(current, "arrivals") - _total(current, "departures"), mean_population),
        "3.6": expectancy,
        "3.7": _ratio(gap, expectancy),
        "3.8": _ratio(_total(current, "youth_cohort_remaining_end"), _total(current, "youth_cohort_at_start")),
        "4.1": inhabitants("settlement_type", "urban"),
        "4.2": inhabitants("settlement_type", "rural"),
        "4.3": inhabitants("is_anchor", True),
        "4.4": inhabitants("agglomeration_role", "center"),
        "4.5": inhabitants("agglomeration_role", "satellite"),
        "4.6": inhabitants("is_suburban", True),
        "4.7": in_agglomerations,
        "4.8": len(groups) - in_agglomerations,
        "4.9": sum(row["people_per_workday"] for row in commuting
                   if row["origin_settlement_id"] != row["destination_settlement_id"]),
        "7.1": sum(not row["has_gas"] for row in groups),
        "9.1.6": _ratio(_total(observations, "people_25_plus_with_vocational_or_higher"), _total(observations, "people_25_plus"), 100),
        "9.5.5": _ratio(_total(observations, "sports_satisfied"), _total(observations, "sports_respondents")),
        "9.6.4": _ratio(_total(observations, "volunteering_residents"), population, 100),
    }


def _environment(data):
    inspections = data["public_space_inspections"]
    readings = data["monitoring_checks"]
    species = defaultdict(int)
    for record in data["species_observations"]:
        species[record["taxon_code"]] += record["individuals"]
    total = sum(species.values())
    return {
        "1.9": _ratio(_total(inspections, "meets_test_standard"), len(inspections)),
        "1.10": _ratio(sum(row["observed"] <= row["test_max"] for row in readings), len(readings)),
        "2.5": 1 - sum((count / total) ** 2 for count in species.values()) if total else None,
    }


def _economy(year, previous, data, demography, population):
    accounts = {period: [row for row in data["annual_accounts"] if row["year"] == period]
                for period in (year, previous)}
    current = accounts[year]
    organizations = [row for row in data["organization_groups"] if row["active"]]
    registered = [row for row in organizations if row["year"] == year]
    sme = {"micro", "small", "medium", "sole_proprietor"}

    def income_per_person(period):
        population_at_close = sum(row["population_close"] for row in demography if row["year"] == period)
        return _total(accounts[period], "total_household_income_rub") / population_at_close

    def income_per_sme_employee(period):
        rows = [row for row in organizations if row["year"] == period and row["sme_class"] in sme]
        return _total(rows, "turnover_rub") / _total(rows, "employees")

    def real_investment(period):
        return sum(row["investment_rub"] / row["investment_price_index_vs_2024"] for row in accounts[period])

    def company_count(kind, small=False):
        return sum(row["organization_count"] for row in registered
                   if row["registration_type"] == kind and (not small or row["sme_class"] in sme))

    def inflation(prefix):
        basket = data["consumer_basket"]
        return sum(row["quantity"] * row[f"{prefix}_current_rub"] for row in basket) / sum(
            row["quantity"] * row[f"{prefix}_previous_rub"] for row in basket
        )

    anchors = defaultdict(list)
    for row in registered:
        if row["town_forming"]:
            anchors[row["settlement_id"]].append(row)
    contributions = []
    for account in current:
        companies = anchors.get(account["settlement_id"])
        if companies:
            contributions.append({
                "sector_id": account["settlement_id"],
                "employment_share": _ratio(_total(companies, "employees"), account["wage_earners"], 100),
                "budget_share": _ratio(_total(companies, "municipal_tax_rub"), account["budget_revenue_rub"], 100),
            })
    shares = [row[field] for row in contributions for field in ("employment_share", "budget_share")]
    value_added = sum(sum(row["value_added_rub"].values()) for row in current)
    return {
        "5.1": _ratio(_total(current, "investment_rub"), population * 1e6),
        "5.2": _ratio(value_added, population * 1e6),
        "5.3": _total(current, "budget_revenue_rub") / 1e6,
        "5.4": _ratio(_total(current, "annual_payroll_rub"), _total(current, "wage_earners") * 12_000),
        "5.5": _ratio(_total(current, "people_below_poverty_threshold"), population, 100),
        "5.6": _ratio(income_per_person(year), income_per_person(previous), 100),
        "5.7": (_total(current, "fixed_assets_gross_rub") - _total(current, "fixed_assets_net_rub")) / 1000,
        "5.8": company_count("legal_entity"),
        "5.9": company_count("legal_entity", small=True),
        "5.10": company_count("individual"),
        "5.11": _ratio(income_per_sme_employee(year), income_per_sme_employee(previous), 100),
        "5.13": _ratio(real_investment(year), real_investment(previous), 100),
        "5.14": _ratio(sum(row["value_added_rub"]["creative"] for row in current), value_added, 100),
        "5.15": _ratio(sum(shares), len(shares)) if all(value is not None for value in shares) else None,
        "5.16": _ratio(inflation("local"), inflation("synthetic_reference")),
        "9.7.4": _ratio(sum(row["value_added_rub"]["tourism"] for row in current), value_added, 100),
    }, {"5.15": contributions}


def _transport(data_dir, supplement, data, groups, sector_population, workers):
    nodes = _properties(supplement / "transport_nodes.geojson")
    roads = _properties(supplement / "roads.geojson")
    sites = _properties(supplement / "transport_sites.geojson")
    node_indices = {row["fixture_id"]: index for index, row in enumerate(nodes)}
    costs = np.full((len(nodes), len(nodes)), np.inf)
    for row in roads:
        start, end = node_indices[row["from_node_id"]], node_indices[row["to_node_id"]]
        costs[start, end] = costs[end, start] = min(costs[start, end], row["motor_minutes"])
    distances = shortest_path(costs, directed=False)
    settlement_nodes = {row["settlement_id"]: node_indices[row["node_id"]] for row in groups["settlements"]}
    populations = np.array([sector_population[row["settlement_id"]] for row in nodes])
    federal = {node_indices[row[key]] for row in roads if row["federal_test"] for key in ("from_node_id", "to_node_id")}
    center = next(index for index, row in enumerate(nodes) if row["is_regional_center"])
    centers = {row["municipality_id"]: node_indices[row["center_node_id"]] for row in groups["municipalities"]}
    nearest_center = {row["settlement_id"]: centers[row["municipality_id"]] for row in groups["settlements"]}
    existing = {"fuel_station": "fuel", "rail_stop": "train_station", "road_transit_stop": "bus_stop"}
    counts = {kind: len(_read(data_dir / "services" / f"{service}.geojson")["features"])
              for kind, service in existing.items()}
    for point in data["connections_to_existing_sites"]:
        kind = point["site_type"]
        prefix, name, row = point["base_feature_id"].split(":")
        if prefix != "s" or name != existing[kind] or not 0 <= int(row) < counts[kind]:
            raise ValueError(f"Unknown transport site: {point['base_feature_id']}")
        sites.append(point)

    def accessibility(kind, weights):
        mins = np.min([
            distances[:, node_indices[row["node_id"]]] + row["approach_minutes"]
            for row in sites if row["site_type"] == kind
        ], axis=0)
        return _ratio(weights[mins <= data["accessibility_test_minutes"][kind]].sum(), weights.sum())

    pairs = list(combinations(settlement_nodes.values(), 2))
    weights = [populations[left] * populations[right] for left, right in pairs]
    return {
        "5.12": accessibility("raw_material_source", np.array([workers[row["settlement_id"]] for row in nodes])),
        "6.1": _ratio(sum(distances[left, right] for left, right in pairs), len(pairs)),
        "6.2": _ratio(sum(distances[left, right] * weight for (left, right), weight in zip(pairs, weights)), sum(weights)),
        "6.3": _ratio((distances[:, center] * populations).sum(), populations.sum()),
        "6.4": _ratio(sum(distances[index, nearest_center[settlement]] * populations[index]
                         for settlement, index in settlement_nodes.items()), populations.sum()),
        "6.5": _ratio((distances[:, sorted(federal)].min(axis=1) * populations).sum(), populations.sum()),
        "6.7": accessibility("fuel_station", populations),
        "6.8": accessibility("rail_stop", populations),
        "6.9": accessibility("road_transit_stop", populations),
        "6.10": accessibility("international_airport", populations),
        "6.11": accessibility("local_airport", populations),
        "6.12": _ratio(sum(row["length_m"] for row in roads if row["meets_test_standard"]), _total(roads, "length_m"), 100),
    }


def _utilities(year, rows):
    systems = {
        "7.2": "water_supply", "7.3": "sewerage", "7.4": "heating", "7.5": "stormwater",
        "7.6.electricity": "electricity", "7.6.gas": "gas", "7.7": "street_lighting",
    }
    values = {}
    for key, name in systems.items():
        field = "item_count" if name == "street_lighting" else "length_m"
        assets = [row for row in rows if row["system"] == name and row["inspected_year"] == year]
        values[key] = _ratio(sum(row[field] for row in assets if row["meets_test_standard"]), _total(assets, field))
    return values


def _housing(year, buildings, samples, thresholds):
    samples = [row for row in samples if row["year"] == year]
    floors = buildings.storeys_count.where(buildings.storeys_count > 0).fillna(buildings.storeys_count_fill.astype(float))
    area = buildings.living_area.fillna(buildings.living_area_fill_m2)
    residents = buildings.population_balanced
    repairs = buildings.housing_condition == "needs_major_repair"
    emergency = buildings.housing_condition == "emergency"
    known_wear = buildings.housing_wear_ratio.notna()
    price = _total(samples, "housing_offer_price_rub") / _total(samples, "housing_offer_area_m2")
    income = sum(row["surveyed_household_annual_income_rub"] * row["surveyed_households"] for row in samples)
    household_income = income / _total(samples, "surveyed_households")
    return {
        "1.8": (buildings.building_area * floors)[buildings.commissioned_year == year].sum(),
        "8.1": _ratio((area * buildings.housing_wear_ratio).sum(), area[known_wear].sum()),
        "8.2": residents[emergency].sum(),
        "8.3": residents[repairs].sum(),
        "8.4": _ratio(area[repairs].sum(), area.sum(), 100),
        "8.5": _ratio(area[emergency].sum(), area.sum(), 100),
        "8.6": _ratio(residents[area >= thresholds["housing_area_m2_per_person"] * residents].sum(), residents.sum(), 100),
        "8.7": _ratio(price * thresholds["reference_apartment_m2"], household_income),
    }


def calculate_statistics(city: CityDataset, data_dir: Path, supplement: Path, artifacts: Path) -> dict:
    """Evaluate the disclosed test formulas against city and supplementary inputs."""
    metadata = _read(supplement / "dataset.json")
    year, previous = metadata["reporting_year"], metadata["comparison_year"]
    data = _read(supplement / "population.json")
    economy = _read(supplement / "economy.json")
    transport = _read(supplement / "transport.json")
    buildings = _join(city.buildings, supplement / "building_attributes.parquet", "building_id")
    sector_population = buildings.population_balanced.groupby(buildings.sector_id).sum().to_dict()
    population = buildings.population_balanced.sum()
    employees = {row["settlement_id"]: row["wage_earners"] for row in economy["annual_accounts"] if row["year"] == year}
    values, details = _economy(year, previous, economy, data["demography"], population)
    values.update(_geography(city, supplement, artifacts))
    values.update(_population(year, data, sector_population, population, transport["commuting"]))
    values.update(_environment(_read(supplement / "environment.json")))
    values.update(_transport(data_dir, supplement, transport, data, sector_population, employees))
    values.update(_utilities(year, _read(supplement / "utilities.json")["assets"]))
    values.update(_housing(year, buildings, data["population_observations"], metadata["test_thresholds"]))
    return {
        "year": year,
        "values": {key: float(value) if value is not None and np.isfinite(value) else None for key, value in values.items()},
        "details": details,
    }
