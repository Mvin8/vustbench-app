import pandas as pd
from blocksnet.analysis.indicators.density import calculate_density_indicators
from blocksnet.analysis.services.count import services_count


def test_blocksnet_counts_services_by_block():
    blocks = pd.DataFrame({"count_school": [2, 0], "count_kindergarten": [1, 1]}, index=[8, 3])

    counts = services_count(blocks)

    assert counts["count"].to_dict() == {8: 3, 3: 1}


def test_blocksnet_calculates_floor_space_index():
    block = pd.DataFrame({
        "site_area": [1000.0],
        "footprint_area": [200.0],
        "build_floor_area": [600.0],
        "living_area": [400.0],
        "non_living_area": [200.0],
    })

    density = calculate_density_indicators(block)

    assert density.loc[0, "fsi"] == 0.6
