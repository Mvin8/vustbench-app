"""Estimated social inputs for the versioned Petersburg building assessment."""

import numpy as np
import pandas as pd

from .land_value import RADII
from .scenario_network import _nearest_times

ACCESS = {"walk": ("womens_clinic",), "car": ("fire_station", "fire_rescue_post")}
ACCESS_TYPES = frozenset().union(*ACCESS.values())
ACCESS_SOURCE = "OpenStreetMap и IduEdu. Доля жителей в пределах 90-го процентиля времени по городу, без учёта вместимости."


def access_counts(buildings, layers, graphs, calibration, *, project_ids=(), providers=None):
    """Count residents, including unreachable addresses in the denominator."""
    if buildings.population.isna().any():
        return
    homes = buildings.loc[buildings.population.gt(0)]
    for mode, kinds in ACCESS.items():
        enabled = [k for k in kinds if layers.get(k) is not None and not layers[k].empty]
        if not enabled or graphs.get(mode) is None:
            continue
        targets = pd.concat([layers[k][["geometry"]].assign(target_type=k) for k in enabled], ignore_index=True)
        nearest = {} if providers is not None else None
        times = _nearest_times(graphs, mode, {"dispatch": mode == "car"},
                               homes.geometry.representative_point(), targets, enabled, [], nearest=nearest)
        for kind, minutes in zip(enabled, times.T):
            supplied = homes.population.where(minutes <= calibration[kind]["p90"], 0)
            if providers is not None:
                served = supplied.where(homes.block_id.isin(project_ids), 0).reset_index(drop=True)
                owners = nearest.get(kind, pd.Series(dtype=float))
                contributions = served.groupby(owners).sum()
                positive = contributions[contributions > 0]
                sites = targets.iloc[positive.index.astype(int)][["geometry"]].copy()
                sites["supplied"] = positive.to_numpy()
                providers[kind] = sites
            yield kind, pd.DataFrame(dict(demand=homes.population, supplied=supplied)).groupby(homes.block_id).sum()


def activities(city, measures, version):
    """Compare local floorspace per resident with a fixed city reference in both states."""
    origins = city.loc[measures.index].geometry.centroid
    centers = city.geometry.centroid
    i, j = centers.sindex.query(origins, predicate="dwithin", distance=max(RADII))
    current = city[["population", "non_living_area"]].copy()
    current.loc[measures.index] = measures[current.columns]
    people = current.population.to_numpy()
    if city.population.sum() <= 0 or current.iloc[j].isna().any().any():
        return {}
    local_people = np.bincount(i, weights=people[j], minlength=len(origins))
    result = {}
    for key, fraction, label in (("jobs", 1, "Нежилая площадь"),
                                 ("business", city.business.fillna(0), "Нежилая площадь с учётом доли деловых зон")):
        ref = (city.non_living_area * fraction).sum() / city.population.sum()
        if not ref > 0:
            continue
        area = (current.non_living_area * fraction).to_numpy()
        local_area = np.bincount(i, weights=area[j], minlength=len(origins))
        index = np.divide(local_area, local_people * ref, where=local_people > 0, out=np.zeros_like(local_area))
        residents = measures.population
        counts = pd.DataFrame(dict(demand=residents, supplied=residents * np.minimum(1, index)))
        result[key] = dict(version=version, source="Здания, население и функциональные зоны Петербурга",
                           method=f"{label} на жителя в радиусе {max(RADII)} м относительно города ({ref:.2f} м²/чел.), максимум 1",
                           blocks=counts.to_dict("index"))
    return result
