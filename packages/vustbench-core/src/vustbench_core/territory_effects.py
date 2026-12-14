"""City-level land take and environmental damage criteria."""

from math import isfinite

from shapely import union_all


def territory_area_m2(blocks) -> float:
    geometry = blocks.to_crs(6933).geometry.make_valid()
    return float(union_all(geometry.array, grid_size=0.01).area)


def territory_effects(land_take: float | None, area: float | None,
                      damage: float | None, reference: float | None) -> dict[str, float | None]:
    def ratio(numerator, denominator):
        if numerator is None or denominator is None or denominator <= 0:
            return None
        value = numerator / denominator
        return value if isfinite(value) else None

    return {"ktw": ratio(land_take, area), "ked": ratio(damage, reference)}
