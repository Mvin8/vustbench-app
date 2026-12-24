"""Строгая сверка двух сохранённых расчётов одного проекта до округления."""
import json
from pathlib import Path
import sys

import pandas as pd


def compare(left, right):
    def output(folder):
        record = json.loads((folder / "result.json").read_text())
        record.get("baseline_input_hashes", {}).pop("project:runtime", None)
        for layer in record["layers"]:
            for collection in layer.get("providers", {}).values():
                rows = collection["features"]
                collection["features"] = {r["properties"]["id"]: r for r in rows}
                assert len(rows) == len(collection["features"])
        return record

    a, b = output(left), output(right)
    assert a.get("baseline_input_hashes") == b.get("baseline_input_hashes")
    for field in ("input_hashes", "criteria", "scopes", "layers", "block_ids", "checks", "admission",
                  "environment", "capitalization", "lineage", "building_layers", "service_reasons"):
        assert a[field] == b[field], field
    for table, keys in (("assessment", []), ("blocks", ["id"]), ("block-inputs", ["state", "block_id"]),
                        ("baseline-buildings", ["id"]), ("scenario-buildings", ["id"])):
        def load(path):
            rows = pd.read_parquet(path / (table + ".parquet"))
            if keys:
                rows = rows.set_index(keys)
            assert rows.index.is_unique
            return rows.sort_index()
        pd.testing.assert_frame_equal(load(left), load(right), check_exact=True, obj=table)


if __name__ == "__main__":
    compare(*map(Path, sys.argv[1:]))
