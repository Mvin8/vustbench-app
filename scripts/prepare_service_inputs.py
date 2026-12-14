"""Stage the city files and additive synthetic service inputs in a new directory."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil


BASELINE_FILES = ("buildings.geojson", "blocks.geojson", "walk.urbangraph", "bn_service_types.json")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def prepare(base: Path, supplement: Path, output: Path, viewer: bool = False) -> None:
    metadata = read_json(supplement / "dataset.json")
    for filename, expected in metadata["source_sha256"].items():
        if filename == "indicators.json":
            continue
        with (base / filename).open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != expected:
            raise ValueError(f"Версия исходного слоя отличается: {filename}")

    if output.resolve().is_relative_to(base.resolve()) or output.resolve().is_relative_to(supplement.resolve()):
        raise ValueError("Папка запуска должна находиться за пределами каталогов входных данных.")

    base_norms = read_json(base / "bn_service_types.json")
    test_norms = read_json(supplement / "service_test_norms.json")
    base_names = {norm["name"] for norm in base_norms}
    overlap = base_names & {norm["name"] for norm in test_norms}
    if overlap and not viewer:
        raise ValueError(f"Синтетические нормативы совпали с исходными: {sorted(overlap)}")
    test_norms = [norm for norm in test_norms if norm["name"] not in base_names]

    service_inputs = sorted((supplement / "services").glob("*.geojson"))
    duplicates = [path.name for path in service_inputs if (base / "services" / path.name).exists()]
    if duplicates and not viewer:
        raise ValueError(f"Синтетические сервисы совпали с исходными: {duplicates}")

    output.mkdir()
    if viewer:
        (output / "services").mkdir()
        for filename in BASELINE_FILES[:-1]:
            (output / filename).symlink_to((base / filename).resolve())
        for path in service_inputs:
            if path.name not in duplicates:
                (output / "services" / path.name).symlink_to(path.resolve())
        for path in supplement.iterdir():
            if path.suffix in {".json", ".parquet", ".geojson"}:
                (output / path.name).symlink_to(path.resolve())
    else:
        for filename in BASELINE_FILES[:-1]:
            shutil.copyfile(base / filename, output / filename)
        shutil.copytree(base / "services", output / "services")
        for path in service_inputs:
            shutil.copyfile(path, output / "services" / path.name)
    (output / "bn_service_types.json").write_text(
        json.dumps([*base_norms, *test_norms], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    shutil.copyfile(supplement / "dataset.json", output / "synthetic_supplement.json")


def main() -> None:
    supplement = Path(__file__).resolve().parents[1] / "synthetic-data"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Новая папка для входов тестового расчёта.")
    parser.add_argument("--base", type=Path, default=supplement.parent / "data")
    parser.add_argument("--viewer", action="store_true", help="Подготовить дополнительные входы приложения.")
    args = parser.parse_args()
    try:
        prepare(args.base, supplement, args.output, args.viewer)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
