import geopandas as gpd
import iduedu
import numpy as np
import pytest
from shapely import LineString, Point, box

from vustbench_core.intermodal import prepare_accessibility, public_transport_path


def _graph(kind, coords, edges, types=None):
    points = [Point(*pair) for pair in coords]
    nodes = gpd.GeoDataFrame({"type": types} if types else {}, geometry=points, crs=32636)
    rows = []
    for u, v, time, travel in edges:
        segment = LineString([points[u], points[v]])
        rows.append({"u": u, "v": v, "length_meter": segment.length, "time_min": time,
                     "geometry": segment, "type": travel, "oneway": kind == "public_transport"})
    return iduedu.UrbanGraph(
        nodes, gpd.GeoDataFrame(rows, crs=32636), graph_type=kind, is_multigraph=False,
        is_directed=True, edge_direction_column="oneway",
    )


def _inputs(folder, *, offset=0):
    walk = _graph("walk", [(0, 0), (1000, 0), (3000, 0), (4000, 0)], [
        (0, 1, 15, "walk"), (2, 3, 10, "walk"),
    ])
    pt = _graph("public_transport", [(0, offset), (1, offset), (999, offset), (1000, offset)], [
        (0, 1, 1, "boarding"), (1, 2, 3, "bus"), (2, 3, 0, "alighting"),
    ], ["platform", "bus", "bus", "platform"])
    iduedu.write_urban_graph(walk, folder / "walk.urbangraph")
    iduedu.write_urban_graph(pt, folder / "public_transport.urbangraph")
    return gpd.GeoDataFrame(geometry=[box(-1, -1, 1, 1), box(997, -1, 1003, 1), box(2999, -1, 3001, 1)],
                            index=["block:1", "block:2", "block:3"], crs=32636)


def test_weighted_accessibility_boarding_and_one_way_service(tmp_path, monkeypatch):
    blocks = _inputs(tmp_path)
    values, meta = prepare_accessibility(blocks, tmp_path, tmp_path)
    assert meta["mode"] == "intermodal"
    assert values.index.equals(blocks.index)
    assert values.iloc[0] == pytest.approx((1 + 3) * 3 / 4)
    assert values.iloc[1] == pytest.approx(15 / 4)
    assert np.isnan(values.iloc[2])
    matrix = np.load(tmp_path / "intermodal" / meta["version"] / "time_min.npy")
    assert np.isinf(matrix[2, 0])
    walk = iduedu.read_urban_graph(tmp_path / "walk.urbangraph")
    walk.edges_gdf.loc[0, "time_min"] = 2
    new, updated = prepare_accessibility(blocks, tmp_path, tmp_path, scenario_walk=walk, scenario_version="roads-2")
    assert updated["version"] != meta["version"]
    assert new.iloc[0] == pytest.approx(2 * 3 / 4)
    monkeypatch.setattr(iduedu, "read_urban_graph", lambda _: pytest.fail("valid cached graph"))
    assert prepare_accessibility(blocks, tmp_path, tmp_path)[0].equals(values)


def test_missing_transfers_and_offline_mode(tmp_path):
    blocks = _inputs(tmp_path, offset=60)
    with pytest.raises(ValueError, match="Нет переходов"):
        prepare_accessibility(blocks, tmp_path, tmp_path)
    with pytest.raises(ValueError, match="Нет графа общественного транспорта"):
        prepare_accessibility(blocks, tmp_path / "other", tmp_path, walk_path=tmp_path / "walk.urbangraph")
    with pytest.raises(ValueError, match="версия дорожного слоя"):
        prepare_accessibility(blocks, tmp_path, tmp_path, scenario_version="unspecified")


def test_pt_fetch_is_explicit_and_never_redownloads_walk(tmp_path, monkeypatch):
    monkeypatch.setattr(iduedu.config, "osm_source", "overpass")
    blocks = _inputs(tmp_path)
    supplied = tmp_path / "public_transport.urbangraph"
    pt = iduedu.read_urban_graph(supplied)
    no_files = tmp_path / "empty"
    calls = []

    def fetch(**kwargs):
        calls.append(kwargs)
        return pt

    monkeypatch.setattr(iduedu, "get_public_transport_graph", fetch)
    monkeypatch.setattr(iduedu, "get_walk_graph", lambda **kw: pytest.fail("walk already supplied"))
    assert public_transport_path(blocks, tmp_path, tmp_path) == supplied
    assert public_transport_path(blocks, no_files, tmp_path) is None
    assert not calls
    _, meta = prepare_accessibility(blocks, no_files, tmp_path, walk_path=tmp_path / "walk.urbangraph",
                                    allow_download=True)
    assert len(calls) == 1 and calls[0]["crs"] == 32636
    cached = public_transport_path(blocks, no_files, tmp_path)
    assert cached.is_file()
    new, reused = prepare_accessibility(blocks, no_files, tmp_path, walk_path=tmp_path / "walk.urbangraph")
    assert len(calls) == 1 and reused["version"] == meta["version"]
    assert new.notna().sum() == 2


def test_disconnected_walk_only_component_and_zero_area(tmp_path):
    blocks = _inputs(tmp_path)
    blocks.loc["block:4", "geometry"] = box(3999, -1, 4001, 1)
    blocks.loc["block:5", "geometry"] = Point(0, 0)
    result, _ = prepare_accessibility(blocks, tmp_path, tmp_path)
    assert result.index.equals(blocks.index)
    assert result.loc[["block:3", "block:4", "block:5"]].isna().all()


def test_missing_pbf_keeps_other_inputs_available(tmp_path, monkeypatch):
    blocks = _inputs(tmp_path)
    monkeypatch.setattr(iduedu.config, "osm_source", "pbf")
    monkeypatch.setattr(iduedu.config, "pbf_path", None)
    assert public_transport_path(blocks, tmp_path, tmp_path) == tmp_path / "public_transport.urbangraph"
    assert public_transport_path(blocks, tmp_path / "empty", tmp_path) is None
    with pytest.raises(ValueError, match="файла OSM"):
        public_transport_path(blocks, tmp_path / "empty", tmp_path, allow_download=True)


def test_rejoin_after_road_replacement(tmp_path):
    from vustbench_core.scenario_network import replace_roads

    blocks = _inputs(tmp_path)
    walk = iduedu.read_urban_graph(tmp_path / "walk.urbangraph")
    roads = {"type": "FeatureCollection", "replacement": "full", "features": []}
    # A local demolition on an isolated component must preserve the main route.
    updated = replace_roads({"walk": walk}, roads, blocks.geometry.iloc[[2]])
    result, metadata = prepare_accessibility(
        blocks, tmp_path, tmp_path, scenario_walk=updated["walk"], scenario_version="local-demolition",
    )
    assert result.iloc[0] == pytest.approx(3)
    assert metadata["scenario"] == "local-demolition"
