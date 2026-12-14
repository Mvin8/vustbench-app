"""Isolated workspaces for evaluating an uploaded territory."""

from dataclasses import replace
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from threading import RLock
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from .assessment import Assessment
from .runs import RunBusyError, RunStore
from .settings import Settings


ID = re.compile(r"^[a-f0-9]{32}$")
SERVICE = re.compile(r"^services/[a-z][a-z0-9_]*\.geojson$")
BASE_INPUTS = {
    "buildings.geojson", "blocks.geojson", "walk.urbangraph", "car.urbangraph", "bn_service_types.json",
    "scenario_passport.json",
    "social_support.json", "functional_zones.geojson", "land_use_rules.json", "assessment.json",
}
SUPPLEMENT_INPUTS = {
    "dataset.json", "population.json", "economy.json", "environment.json", "utilities.json", "transport.json",
    "transport_nodes.geojson", "transport_sites.geojson", "roads.geojson",
    "building_attributes.parquet", "block_attributes.parquet", "service_test_norms.json", "assessment.json",
}
REQUIRED = {"buildings.geojson", "blocks.geojson"}
STAT_INPUTS = SUPPLEMENT_INPUTS - {"service_test_norms.json", "assessment.json"}
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_EXTRACTED_BYTES = 1024 * 1024 * 1024


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _save(path: Path, payload: dict | list, *, indent: int | None = None) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=indent) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def input_path(filename: str) -> Path:
    section, _, name = filename.partition("/")
    if section == "data" and (name in BASE_INPUTS or SERVICE.fullmatch(name)):
        return Path(section, name)
    if section == "supplement" and (name in SUPPLEMENT_INPUTS or SERVICE.fullmatch(name)):
        return Path(section, name)
    raise ValueError(f"Недопустимый входной файл: {filename}")


def _check_file(path: Path, name: str) -> None:
    suffix = Path(name).suffix
    if suffix in {".json", ".geojson"}:
        try:
            content = _json(path)
        except (ValueError, UnicodeError) as error:
            raise ValueError(f"Некорректный JSON: {name}") from error
        if suffix == ".geojson" and (
            not isinstance(content, dict) or content.get("type") != "FeatureCollection"
            or not isinstance(content.get("features"), list)
        ):
            raise ValueError(f"Нужна коллекция GeoJSON FeatureCollection: {name}")
        if Path(name).name == "assessment.json":
            Assessment.model_validate(content)
    elif suffix == ".urbangraph":
        try:
            with ZipFile(path) as archive:
                if (sum(entry.file_size for entry in archive.infolist()) > MAX_EXTRACTED_BYTES
                        or any(not _safe_member(entry.filename, entry.external_attr) for entry in archive.infolist())):
                    raise ValueError("Архив графа содержит недопустимые пути или слишком большой.")
        except BadZipFile as error:
            raise ValueError("Не удалось прочитать архив пешеходного графа.") from error


def _safe_member(name: str, mode: int) -> bool:
    return bool(name and not name.startswith("/") and "\\" not in name and ".." not in name.split("/")
                and not stat.S_ISLNK(mode >> 16))


def unpack_territory(archive_path: Path, root: Path) -> None:
    try:
        with ZipFile(archive_path) as archive:
            entries = [
                entry for entry in archive.infolist()
                if not entry.is_dir() and not entry.filename.startswith("__MACOSX/") and Path(entry.filename).name != ".DS_Store"
            ]
            if not entries or sum(entry.file_size for entry in entries) > MAX_EXTRACTED_BYTES:
                raise ValueError("Архив пуст или слишком велик после распаковки.")
            paths = set()
            folders = {entry.filename.partition("/")[0] for entry in entries}
            strip_folder = len(folders) == 1 and not folders & {"data", "supplement"}
            for entry in entries:
                if not _safe_member(entry.filename, entry.external_attr):
                    raise ValueError("В архиве есть недопустимый путь.")
                name = entry.filename.partition("/")[2] if strip_folder else entry.filename
                if not name.startswith(("data/", "supplement/")):
                    name = f"data/{name}"
                path = input_path(name)
                if path in paths:
                    raise ValueError(f"Повтор файла в архиве: {name}")
                paths.add(path)
                destination = root / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                staged = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
                try:
                    with archive.open(entry) as source, staged.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    _check_file(staged, name)
                    staged.replace(destination)
                finally:
                    staged.unlink(missing_ok=True)
    except (BadZipFile, RuntimeError) as error:
        raise ValueError("Не удалось распаковать ZIP территории.") from error


class Workspaces:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base = settings.artifacts_dir / "workspaces"
        self.lock = RLock()
        self.process: subprocess.Popen | None = None
        self.active: str | None = None

    def directory(self, identifier: str) -> Path:
        if not ID.fullmatch(identifier):
            raise ValueError("Некорректный идентификатор рабочего набора.")
        return self.base / identifier

    def read(self, identifier: str) -> dict:
        return _json(self.directory(identifier) / "workspace.json")

    def sources(self, identifier: str) -> Settings:
        state = self.read(identifier)
        if state["status"] != "completed":
            raise ValueError("Расчёт рабочего набора ещё не готов.")
        return workspace_settings(self.directory(identifier))

    def create(self, name: str) -> dict:
        source = self.settings
        identifier = uuid4().hex
        root = self.directory(identifier)
        root.mkdir(parents=True)
        data, supplement = root / "data", root / "supplement"
        data.mkdir()
        supplement.mkdir()
        _link(source.configuration("indicators.json"), data / "indicators.json")
        _link(source.data_dir / "bn_service_types.json", data / "bn_service_types.json")
        criteria = source.configuration("social_support.json")
        if criteria.is_file():
            _link(criteria, data / "social_support.json")
        _seed_runs(source.artifacts_dir, root / "artifacts")
        if source.synthetic_data_dir:
            _seed_runs(source.artifacts_dir / "synthetic", root / "artifacts" / "synthetic")
        state = {"id": identifier, "kind": "territory", "name": name, "status": "draft"}
        _save(root / "workspace.json", state)
        return state

    def reap(self) -> None:
        with self.lock:
            if self.process is None or self.process.poll() is None:
                return
            root = self.directory(self.active)
            state = self.read(self.active)
            if state["status"] == "running":
                _save(root / "workspace.json", {**state, "status": "failed", "message": "Процесс расчёта прервался."})
            self.process = self.active = None

    def recover(self) -> None:
        if self.base.is_dir():
            for path in self.base.glob("*/workspace.json"):
                state = _json(path)
                if state["status"] == "running":
                    _save(path, {**state, "status": "failed", "message": "Расчёт прерван перезапуском."})

    def start(self, identifier: str) -> dict:
        with self.lock:
            self.reap()
            if self.process is not None:
                raise RunBusyError("Дождитесь завершения другого расчёта территории.")
            root = self.directory(identifier)
            state = self.read(identifier)
            if state["status"] != "draft":
                raise ValueError("Для повторного расчёта создайте новый рабочий набор.")
            missing = sorted(name for name in REQUIRED if not (root / "data" / name).is_file())
            if missing:
                raise ValueError(f"В наборе отсутствуют файлы: {', '.join(missing)}")
            if any((root / "supplement").iterdir()) and not (root / "supplement" / "dataset.json").is_file():
                raise ValueError("Для дополнения приложите supplement/dataset.json.")
            if not (root / "data" / "walk.urbangraph").is_file():
                if any((root / "data" / "services").glob("*.geojson")) or any((root / "supplement" / "services").glob("*.geojson")):
                    raise ValueError("Для расчётов по слоям сервисов приложите walk.urbangraph.")
            state["status"] = "running"
            _save(root / "workspace.json", state)
            try:
                with (root / "worker.log").open("ab") as log:
                    self.process = subprocess.Popen(
                        [sys.executable, "-m", "vustbench_app.workspaces", str(root)],
                        stdout=log, stderr=subprocess.STDOUT,
                    )
                self.active = identifier
            except OSError:
                _save(root / "workspace.json", {**state, "status": "failed", "message": "Не удалось запустить расчёт."})
                raise
            return state

    def shutdown(self) -> None:
        with self.lock:
            if self.process is not None:
                from .runs import RunManager
                RunManager._stop_process(self.process)
                self.reap()


def _link(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.symlink_to(source.resolve())


def _seed_runs(source: Path, destination: Path) -> None:
    runs = RunStore(source)
    for run in runs.list():
        if not run.get("scenario") and run["status"] == "completed":
            _link(runs.directory(run["id"]), destination / "runs" / run["id"])


def workspace_settings(root: Path) -> Settings:
    data = root / "data"
    reference = Settings.from_env()
    return replace(
        reference,
        data_dir=data,
        config_dir=data,
        graph_path=data / "walk.urbangraph" if (data / "walk.urbangraph").is_file() else None,
        artifacts_dir=root / "artifacts",
        synthetic_data_dir=root / "supplement" if (root / "supplement" / "dataset.json").is_file() else None,
    )


def workspace_result(root: Path, model) -> dict:
    from .criteria import root_summary

    state = _json(root / "workspace.json")
    criteria = root_summary(model.criteria.rows())
    indicators = model.indicators.rows()
    return {
        "schema_version": 1,
        "workspace": {key: state[key] for key in ("id", "kind", "name")},
        "territory": model.datasets.city_metadata(),
        "mode": "baseline",
        "criteria": criteria,
        "indicators": indicators,
        "coverage": {
            "criteria_calculated": sum(row["value"] is not None for row in criteria),
            "criteria_applicable": sum(row["status"] != "not_applicable" for row in criteria),
            "indicators_calculated": sum(row["value"] is not None for row in indicators),
            "indicators_total": len(indicators),
        },
        "warnings": state.get("warnings", []),
    }


def calculate_workspace(root: Path) -> int:
    from .api import create_app
    from .datasets import DatasetStore
    from .prepare import prepare

    state = _json(root / "workspace.json")
    settings = workspace_settings(root)
    try:
        _save(settings.data_dir / "territory.json", {"name": state["name"]})
        supplement = settings.synthetic_data_dir
        if supplement is not None:
            missing = sorted(name for name in STAT_INPUTS if not (supplement / name).is_file())
            if missing:
                raise ValueError(f"В статистическом дополнении отсутствуют: {', '.join(missing)}.")
            for filename in ("buildings.geojson", "blocks.geojson", "walk.urbangraph"):
                if (settings.data_dir / filename).is_file():
                    _link(settings.data_dir / filename, supplement / filename)
            catalog = _json(settings.data_dir / "bn_service_types.json")
            extra = supplement / "service_test_norms.json"
            names = {entry["name"] for entry in catalog}
            if extra.is_file():
                catalog += [entry for entry in _json(extra) if entry["name"] not in names]
            _save(supplement / "bn_service_types.json", catalog, indent=2)
        DatasetStore(settings, RunStore(settings.artifacts_dir)).city_metadata()
        failures = prepare(settings)
        if failures:
            state["warnings"] = ["Часть сервисов не рассчиталась. Проверьте входные данные."]
            _save(root / "workspace.json", state)
        _save(root / "result.json", workspace_result(root, create_app(settings, embedded=True).state))
        _save(root / "workspace.json", {**state, "status": "completed"})
        return 0
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as error:
        _save(root / "workspace.json", {**state, "status": "failed", "message": str(error)})
        raise


if __name__ == "__main__":
    raise SystemExit(calculate_workspace(Path(sys.argv[1])))
