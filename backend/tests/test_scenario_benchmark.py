from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

import pandas as pd
import pytest


spec = spec_from_file_location("compare_scenarios", Path(__file__).parents[2] / "scripts/compare_scenarios.py")
benchmark = module_from_spec(spec)
spec.loader.exec_module(benchmark)


@pytest.mark.parametrize("change", ["provider", "missing", "sign", "home", "none"])
def test_comparison_checks_details_with_equal_score(tmp_path, change):
    for folder, action in [(tmp_path / "full", "none"), (tmp_path / "local", change)]:
        folder.mkdir()
        record = dict.fromkeys(("input_hashes", "scopes", "block_ids", "checks", "admission", "environment",
                                "capitalization", "lineage", "building_layers", "service_reasons"))
        provider = dict(properties=dict(id="p2" if action == "provider" else "p1", supplied=1))
        record.update(criteria=[dict(value=.5)], layers=[dict(providers=dict(baseline=dict(features=[provider])))])
        (folder / "result.json").write_text(json.dumps(record))
        frame = pd.DataFrame(dict(id=["b"], block_id=["b"], state=["baseline"],
                                  effect=[-1e-14 if action == "sign" else 1e-14],
                                  value=[0. if action == "missing" else float("nan")]))
        for name in ("assessment", "blocks", "block-inputs", "baseline-buildings", "scenario-buildings"):
            if name == "scenario-buildings" and action == "home":
                frame["id"] = "other"
            frame.to_parquet(folder / (name + ".parquet"))
    paths = (tmp_path / "full", tmp_path / "local")
    if change == "none":
        benchmark.compare(*paths)
    else:
        with pytest.raises(AssertionError):
            benchmark.compare(*paths)
