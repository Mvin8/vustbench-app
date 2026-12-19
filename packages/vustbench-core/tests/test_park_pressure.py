import geopandas as gpd
import pytest
from shapely.geometry import Point, box

from vustbench_core.park_pressure import park_pressure


def layer(*shapes, **columns):
    return gpd.GeoDataFrame(columns, geometry=list(shapes), crs=32636)


@pytest.fixture
def case():
    blocks = layer(box(0, 0, 100, 100), box(100, 0, 200, 100))
    blocks.index = ["project", "neighbor"]
    before = layer(box(75, 45, 85, 55), box(145, 45, 155, 55),
                   build_floor_area=[100., 200.], block_id=blocks.index)
    project = before.iloc[:1].assign(build_floor_area=200.)
    # У первого здания в буфере оба парка по 100 м², у второго только соседний.
    parks = layer(box(90, 45, 100, 55), box(110, 45, 120, 55))
    method = dict(radius_m=40, source="test", method="Буфер {radius_m} м.")
    return dict(blocks=blocks, selected=blocks.iloc[:1], before=before, project=project,
                parks=parks, crs=blocks.crs, method=method)


@pytest.fixture
def sources():
    zones = layer(box(0, 0, 40, 100), box(100, 0, 200, 100), land_use=["INDUSTRIAL", "INDUSTRIAL"])
    landfill = layer(box(30, 0, 50, 100))
    return dict(zones=zones, landfill=landfill)


def test_pressure_weights_both_states_by_whole_receiving_block(case, sources):
    sources["landfill"] = sources["landfill"].to_crs(4326)
    result, changes = park_pressure(**case, **sources)
    # Промзона и полигон отходов перекрываются на 10% площади квартала проекта.
    assert result["damage_estimate"]["pressure_2_4"] == {"project": 0.5, "neighbor": 1.0}
    unit_load = 100 * 100 / case["project"].geometry.iloc[0].buffer(40).area
    assert changes.to_dict() == pytest.approx({"project": 1.5 * unit_load, "neighbor": 2 * unit_load})
    assert result["damage_parts"] == pytest.approx({"project": 1.5 * unit_load, "neighbors": 2 * unit_load})
    assert result["expected_damage"] == pytest.approx((1.5 + 2) * unit_load)
    assert result["reference_damage"] == pytest.approx((1.5 + 3 * 2) * unit_load)


@pytest.mark.parametrize("area", [100., 50.])
def test_no_added_pressure_when_unchanged_or_reduced(case, sources, area):
    case["project"]["build_floor_area"] = area
    result, changes = park_pressure(**case, **sources)
    assert result["reference_damage"] > 0
    assert result["expected_damage"] == 0
    assert changes.to_dict() == {"project": 0, "neighbor": 0}


def test_only_neighbor_has_a_park_and_known_zero_pressure(case, sources):
    case["parks"] = case["parks"].iloc[1:]
    sources["zones"].loc[1, "land_use"] = "RESIDENTIAL"
    result, changes = park_pressure(**case, **sources)
    assert result["damage_estimate"]["pressure_2_4"] == {"neighbor": 0}
    assert result["damage_parts"]["project"] == 0
    assert result["damage_parts"]["neighbors"] == changes["neighbor"] > 0


@pytest.mark.parametrize("missing", ["zones", "landfill", "invalid_landfill"])
def test_missing_pressure_preserves_original_estimate(case, sources, missing):
    if missing == "invalid_landfill":
        sources["landfill"] = layer(Point(40, 50))
    else:
        sources[missing] = None
    result, changes = park_pressure(**case, **sources)
    assert result["damage_estimate"]["pressure_2_4"] is None
    assert "не применялась" in result["damage_estimate"]["method"]
    assert result["expected_damage"] == pytest.approx(2 * changes["project"])
    assert result["reference_damage"] == pytest.approx(4 * changes["project"])
    assert result == park_pressure(**case)[0]


def test_missing_park_boundaries_or_floor_area_does_not_mean_no_damage(case, sources):
    assert park_pressure(**{**case, "parks": layer()}, **sources) is None
    case["project"]["build_floor_area"] = float("nan")
    assert park_pressure(**case, **sources) is None
