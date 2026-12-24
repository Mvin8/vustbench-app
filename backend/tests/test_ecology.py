import json
from importlib.metadata import version

import pytest

from vustbench_app import ecology


def test_manifest_detects_changes(tmp_path):
    folder = tmp_path / "supplemental" / ecology.DATASET
    folder.mkdir(parents=True)
    inputs, files = {}, {}
    for name in ecology.INPUTS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"input")
        inputs[name] = ecology._sha(path)
    for name in (*ecology.LAYERS, "osm_lanes.parquet", "excluded_buildings.csv"):
        path = folder / name
        path.write_bytes(b"test")
        files[name] = dict(sha256=ecology._sha(path))
    meta = dict(id=ecology.DATASET, objectnat=version("objectnat"), crs="EPSG:32636", files=files, inputs_sha256=inputs)
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps(meta))
    from types import SimpleNamespace
    from vustbench_app.scenario_routes import _city_project_inputs, _hash

    settings = SimpleNamespace(data_dir=tmp_path, configuration=lambda name: tmp_path / name)
    base = SimpleNamespace(settings=settings, inputs=dict)
    def key():
        return _hash(_city_project_inputs(base, None, dict(spatial_version="spatial-effects-11")))
    original = key()
    signature = ecology.snapshot(tmp_path)["sha256"]
    manifest.write_text(json.dumps(dict(meta, revision=2)))
    assert original != key()
    assert signature != ecology.snapshot(tmp_path)["sha256"]
    (folder / "road_sources.parquet").write_bytes(b"bad")
    with pytest.raises(ValueError, match="road_sources"):
        ecology.snapshot(tmp_path)
    (tmp_path / "walk.urbangraph").write_bytes(b"new")
    with pytest.raises(ValueError, match="walk.urbangraph"):
        ecology.snapshot(tmp_path)


def test_map_uses_saved_scene_and_rejects_changed_source(monkeypatch, tmp_path):
    source = {"id": ecology.DATASET, "sha256": "test", "manifest": {"crs": "EPSG:32636"}}
    result = {
        "passport": {"environment_source": source, "building_evaluation": {
            "modules": [{"id": "environment", "parameters": {"storey_height_m": 3}}]}},
        "environment": {"bounds": [30, 59, 31, 61]},
        "building_layers": {side: {"features": [{"properties": {"id": side}}]}
                            for side in ("baseline", "scenario")}}
    monkeypatch.setattr(ecology, "snapshot", lambda _: source)
    monkeypatch.setattr(ecology, "_detail", lambda folder, sig, params, added, removed, metric, center:
                        (json.loads(added), removed, center))
    def scene(side):
        return ecology.map_detail(tmp_path, result, "insolation", side, 30.27, 59.94)
    old, new = scene("baseline"), scene("scenario")
    assert old[:2] == ([], ())
    assert new[:2] == (result["building_layers"]["scenario"]["features"], ("baseline",))
    assert old[2] == new[2]
    monkeypatch.setattr(ecology, "snapshot", lambda _: dict(source, sha256="changed"))
    with pytest.raises(ValueError, match="изменились"):
        scene("scenario")
