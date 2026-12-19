"""Prepare the optional city pilot from a Saint Petersburg OSM PBF and the existing city snapshot."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import iduedu
import numpy as np
import pandas as pd
import pyogrio
from shapely import union_all

from vustbench_app import land
from vustbench_app.scenario_routes import Baseline
from vustbench_app.settings import Settings
from vustbench_core.intermodal import _can_board
from vustbench_core.scenario import membership
from vustbench_core.scenario_network import CONNECTOR_SPEED_M_PER_MIN, _nearest_times

SOURCE = "https://download.openstreetmap.fr/extracts/russia/northwestern_federal_district/saint_petersburg.osm.pbf"


def organizations(pbf, blocks):
    rows = []
    for layer in ("points", "multipolygons"):
        fields = ["name", "osm_id", "other_tags"]
        if layer == "multipolygons":
            fields += ["osm_way_id", "amenity", "leisure"]
        d = pyogrio.read_dataframe(pbf, layer=layer, columns=fields)
        if layer == "points":
            for key in ("amenity", "leisure"):
                d[key] = d.other_tags.str.extract('"' + key + '"=>"([^"]+)"', expand=False)
            d["ref"] = "node/" + d.osm_id
        else:
            d["ref"] = ("way/" + d.osm_way_id).fillna("relation/" + d.osm_id)
        names = d.name.fillna("").str.lower()
        fire = d.amenity.eq("fire_station")
        post = names.str.contains("отдельный пост|пожарный пост|пожарно-спасательный пост")
        for kind, mask in {
            "library": d.amenity.eq("library"),
            "college": d.amenity.eq("college"),
            "stadium": d.leisure.eq("stadium"),
            "womens_clinic": names.str.contains("женская консультация"),
            "orphanage": d.amenity.eq("social_facility") & names.str.contains(
                r"детский\s+дом\b|детский.*интернат|центр содействия семейному воспитанию"),
            "fire_station": fire & ~post,
            "fire_rescue_post": fire & post,
        }.items():
            subset = d.loc[mask, ["ref", "name", "geometry"]].copy()
            subset["service_type"] = kind
            rows.append(subset)
    frame = gpd.GeoDataFrame(pd.concat(rows, ignore_index=True), crs=4326)
    frame.geometry = frame.geometry.make_valid()
    # Do not count a facility tagged both on a polygon and at an interior point twice.
    groups = []
    for _, group in frame.groupby("service_type"):
        nodes = group.geom_type.eq("Point")
        groups.append(group.loc[~nodes | ~group.intersects(union_all(group.loc[~nodes].geometry))])
    frame = pd.concat(groups).set_index("ref", drop=False)
    frame.geometry = frame.representative_point()
    frame = frame.loc[membership(frame, blocks).notna()].copy()
    print("Organizations", frame.service_type.value_counts().to_dict(), flush=True)
    return frame


def calibrated_times(graph, mode, residents, targets, types, *, dispatch=False):
    points = residents.geometry.representative_point()
    times = _nearest_times({mode: graph}, mode, {"dispatch": dispatch}, points, targets, types, [])
    weights = residents.population.to_numpy()
    stats = {}
    for kind, column in zip(types, times.T):
        good = np.isfinite(column) & (weights > 0)
        if not good.any():
            raise ValueError(f"No reachable destinations for {kind}")
        order = np.argsort(column[good])
        minutes, people = column[good][order], weights[good][order]
        stats[kind] = dict(p90=float(minutes[np.searchsorted(people.cumsum(), .90 * people.sum())]),
                           mean=float(np.average(minutes, weights=people)),
                           coverage=float(people.sum()/weights.sum()))
    return stats


def reconnect(settings, blocks, frame, network):
    """Estimate missing origins by a connector to the nearest walk node with access to transit."""
    folder = settings.artifacts_dir / "intermodal" / network["version"]
    graph = iduedu.read_urban_graph(folder / "intermodal.urbangraph")
    walk = iduedu.read_urban_graph(settings.graph_path)
    locations = iduedu.nearest_nodes(walk, blocks).to_frame()
    missing = frame.index[frame.reason.eq("Нет интермодальной доступности квартала.")]
    nodes = walk.nodes_gdf
    boardable = nodes.loc[_can_board(graph, nodes.index.to_series())].to_crs(32636)
    origins = frame.loc[missing].representative_point()
    (i, j), distance = boardable.sindex.nearest(origins, return_all=False, return_distance=True)
    matched = pd.DataFrame(dict(graph_node_id=boardable.index.take(j), distance_m=distance),
                           index=missing.take(i)).reindex(missing)
    areas = blocks.to_crs(32636).area
    destinations = locations.loc[areas.gt(0)]
    weights = areas.loc[destinations.index].values
    times = np.vstack(list(iduedu.iter_od_matrix(
        graph, gdf_origins=matched[["graph_node_id"]], gdf_destinations=destinations,
        weight="time_min", distance_format="dense", batch_size=64, max_workers=3)))
    finite = np.isfinite(times)
    minutes = (np.where(finite,times,0) @ weights)/(finite @ weights)
    estimated = minutes + matched.distance_m / CONNECTOR_SPEED_M_PER_MIN
    valid = np.isfinite(estimated) & (finite.sum(axis=1)>1)
    print("Access", len(missing), valid.sum(), matched.distance_m.describe().to_dict(), flush=True)
    return estimated[valid], matched.distance_m[valid]


def prepare(pbf, folder):
    settings = Settings.from_env()
    base = Baseline("city", settings)
    blocks = base.blocks()
    path, summary = land._prepared(settings, blocks)
    data = settings.data_dir
    drive = data / "supplemental/network/drive-2024.urbangraph"
    metadata = json.loads(drive.with_name("drive-2024-results.json").read_text())
    if land._sha(drive) != metadata["sha256"]:
        raise ValueError("Unexpected driving graph")
    city = base.city()
    layers = organizations(pbf, blocks)
    layers.to_parquet(folder / "services.parquet")
    residents = city.buildings.loc[city.buildings.population.gt(0)]
    modes = {"walk": iduedu.read_urban_graph(settings.graph_path), "car": iduedu.read_urban_graph(drive)}
    capture = {}
    for mode, kinds, dispatch in [
        ("walk", ["womens_clinic"], False),
        ("car", ["fire_station", "fire_rescue_post"], True),
    ]:
        dest = layers.loc[layers.service_type.isin(kinds)].rename(columns={"service_type":"target_type"})
        capture.update(calibrated_times(modes[mode], mode, residents, dest, kinds, dispatch=dispatch))
    for mode, kinds in [("walk", ["train_station","subway_entrance","bus_stop"]), ("car", ["hospital"])]:
        targets = pd.concat([gpd.read_file(data/"services"/(k+".geojson")).to_crs(4326)[["geometry"]]
                             .assign(target_type=k) for k in kinds], ignore_index=True)
        capture.update(calibrated_times(modes[mode], mode, residents, targets, kinds))
    del modes
    print("Calibration", capture, flush=True)
    original = land._saved_frame(path)
    recovered, distances = reconnect(settings, blocks, original, summary["network"])
    access = original.area_accessibility.copy()
    access.loc[recovered.index] = recovered
    buildings = city.buildings.assign(block_id=membership(city.buildings, blocks))
    before = land._predict(settings, city, buildings, access)
    before["connector_m"] = distances
    before.to_parquet(folder/"land.parquet")
    pilot = dict(version="spb-building-1", land_version=path.name, car_sha256=land._sha(drive),
                 source=SOURCE, attribution="© OpenStreetMap contributors, ODbL 1.0",
                 snapshot=str(iduedu.osm_pbf.snapshot_time(pbf)), osm_sha256=land._sha(pbf),
                 walk_sha256=land._sha(settings.graph_path), calibration=capture,
                 services=layers.service_type.value_counts().to_dict(),
                 targets={k:land._sha(data/"services"/(k+".geojson"))
                          for k in ("train_station","subway_entrance","bus_stop","hospital")})
    pilot["hashes"] = {name: land._sha(folder/name) for name in ("services.parquet", "land.parquet")}
    (folder/"model.json").write_text(json.dumps(pilot, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pbf", type=Path)
    args = parser.parse_args()
    root = Settings.from_env().data_dir/"supplemental"
    with TemporaryDirectory(dir=root) as tmp:
        prepare(args.pbf, Path(tmp))
        Path(tmp).rename(root/"spb-building-1")
