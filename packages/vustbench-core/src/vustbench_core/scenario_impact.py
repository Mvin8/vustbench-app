"""Find impacts of a building replacement from paired city results, without a boundary buffer."""

import numpy as np

from . import spb_pilot
from .land_value import land_influence_ids


def service_impacts(selected, left, right):
    """После распределения по всей сети учитываем всех затронутых соседей."""
    impacts = {}
    for kind in sorted(left.keys() & right.keys()):
        b, s = left[kind], right[kind]
        comparable = b.demand.gt(0) & s.demand.gt(0)
        different = b.supplied * s.demand != s.supplied * b.demand
        changed = b.index[comparable & different].difference(selected)
        if len(changed):
            impacts[kind] = set(changed)
    return impacts


def activity_impacts(city, selected, project, version):
    """Use the employment model's own spatial support, then compare actual index values."""
    ids = land_influence_ids(city, selected)
    original = city.loc[ids, ["population", "non_living_area"]]
    revised = original.copy()
    revised.loc[selected] = project.loc[selected, original.columns]
    left, right = (spb_pilot.activities(city, frame, version) for frame in (original, revised))
    affected = set()
    for key in left.keys() & right.keys():
        for bid in ids.difference(selected):
            old, new = (v[key]["blocks"][bid] for v in (left, right))
            if old["demand"] and not np.isclose(old["supplied"], new["supplied"], rtol=1e-12, atol=1e-12):
                affected.add(bid)
    return affected


def aggregate_services(counts, index, reasons):
    totals, ratios = {}, {}
    for kind, frame in counts.items():
        local = frame.loc[index, ["demand", "supplied"]]
        totals[kind] = local.sum().to_dict()
        ratios[kind] = local.supplied.div(local.demand.where(local.demand > 0))
        if totals[kind]["demand"]:
            reasons.pop(kind, None)
        else:
            reasons[kind] = "В контуре нет спроса на сервис."
    return totals, ratios
