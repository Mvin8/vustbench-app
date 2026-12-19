"""Таблица показателей исходного города по ID квартала."""

from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gp
import pandas as pd

from vustbench_app.datasets import DatasetStore
from vustbench_app.indicators import IndicatorStore
from vustbench_app.runs import RunStore
from vustbench_app.settings import Settings
from vustbench_core.aggregation import combined_provision


def export(settings):
    runs = RunStore(settings.artifacts_dir)
    datasets = DatasetStore(settings, runs)
    store = IndicatorStore(settings, datasets, runs)
    rows = store.publication()["items"]
    definitions = {d["id"]: d for d in store.definitions()}
    base = gp.read_parquet(datasets.block_statistics_path()).set_index("id", verify_integrity=True)
    base = base[base.area_km2.gt(0) & base.geom_type.isin(["MultiPolygon", "Polygon"])]
    output = pd.DataFrame(index=base.index)
    legend = []
    for row in rows:
        view = row.get("map") or {}
        if not view.get("available") or "blocks" not in (view["layer"], view.get("overview_layer")) or row["is_synthetic"]:
            continue
        key = row["id"]
        column = "i_" + row["number"].replace(".", "_")
        if column in output:
            column += "_" + key.replace(":", "_")
        if store.block_provision and row["run_id"] == store.block_provision.version:
            values = store.block_provision.block_values(row)
            values.index = store.block_provision.blocks.id
            values = values.to_frame(view["field"])
        elif row["run_id"]:
            frames = [pd.read_parquet(runs.directory(run) / "blocks.parquet",
                                      columns=["id", "demand", "supplied_demands_within", "demand_left", "provision_value"])
                      for run in row["run_id"].split("+")]
            values = (frames[0].set_index("id", verify_integrity=True) if len(frames) == 1
                      else combined_provision(frames, definitions[key].get("group_method")))
        else:
            values = base
        if not output.index.isin(values.index).all():
            raise ValueError(f"Кварталы слоя {key} не совпадают с текущей территорией.")
        output[column] = values[view["field"]].reindex(output.index) * row["scale"]
        legend.append(dict(field=column, id=key, number=row["number"], name=row["name"], unit=row["unit"],
                           estimated=row["is_estimated"], known=output[column].count(), source=row["source"],
                           basis=row.get("details", {}).get("basis"), city_value=row["value"]))
    output = output.reset_index()
    with TemporaryDirectory(dir=settings.artifacts_dir) as tmp:
        folder = Path(tmp)
        output.to_csv(folder / "block_indicators.csv", sep=";", encoding="utf-8-sig", index=False)
        pd.DataFrame(legend).to_csv(folder / "block_fields.csv", sep=";", encoding="utf-8-sig", index=False)
        for file in folder.iterdir():
            file.replace(settings.artifacts_dir / file.name)
    print(f"Кварталов {len(output)}, показателей {len(legend)}")


if __name__ == "__main__":
    export(Settings.from_env())
