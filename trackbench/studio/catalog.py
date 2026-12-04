"""Select bundled, imported, and online sources for desktop map requests."""

from dataclasses import dataclass
from functools import lru_cache
from math import ceil, floor, log2
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Lock

from .. import VERSION
from ..paths import configured
from ..backend.elevation import ElevationSource, load_local_elevation
from ..backend.geography import Bounds
from ..backend.osm import OSM_ATTRIBUTION, RoadNetwork, load_network, search_places
from ..backend.pipeline import MapBackend, area_bounds, contains, place_record
from ..route import GeoPoint
from .jobs import RequestError
from .photon import Photon


OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
MAX_HGT_TILES = 12
OVERLAY_COORDINATES = 140_000


def _inside(outer, inner):
    return (outer.south <= inner.south < inner.north <= outer.north
            and outer.west <= inner.west < inner.east <= outer.east)


def _network_bounds(network):
    south, west, north, east = 85, 180, -85, -180
    for way in network.ways:
        for identifier in way.nodes:
            point = network.nodes.get(identifier)
            if point is None or not -85 < point.lat < 85:
                continue
            south, west = min(south, point.lat), min(west, point.lon)
            north, east = max(north, point.lat), max(east, point.lon)
    if north < south or east < west or east - west > 180:
        raise ValueError("选中的路网没有可用于本机地图的范围。")
    if north == south:
        south, north = max(-84.999999, south - 0.0001), min(84.999999, north + 0.0001)
    if east == west:
        west, east = max(-180, west - 0.0001), min(180, east + 0.0001)
    return Bounds(south, west, north, east)


def _road_overlay(network: RoadNetwork):
    features, used = [], 0

    def write(coords, way):
        if len(coords) < 2:
            return
        features.append({
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": coords},
            "properties": {"name": way.tags.get("name:zh") or way.tags.get("name", ""),
                           "highway": way.tags["highway"]},
        })

    for way in network.ways:
        coords = []
        for identifier in way.nodes:
            point = network.nodes.get(identifier)
            if point is None:
                write(coords, way)
                coords = []
                continue
            if used >= OVERLAY_COORDINATES:
                write(coords, way)
                return {"type": "FeatureCollection", "features": features, "truncated": True}
            coords.append([point.lon, point.lat])
            used += 1
        write(coords, way)
    return {"type": "FeatureCollection", "features": features}


@dataclass(frozen=True)
class _RoadSource:
    name: str
    network: RoadNetwork
    bounds: Bounds
    overlay: dict
    path: Path
    lease: TemporaryDirectory | None = None


@dataclass(frozen=True)
class _Tile:
    path: Path
    loaded: ElevationSource | None = None

    @property
    def provider(self):
        return self.loaded or _worker_tile(self.path)


def pin_file(source, target):
    """Keep immutable, app-owned inputs alive even after their original name is retired."""
    try:
        target.hardlink_to(source)
    except OSError:
        copyfile(source, target)


@lru_cache(maxsize=1)
def _worker_network(path):
    return load_network(path)


@lru_cache(maxsize=4)
def _worker_tile(path):
    return load_local_elevation((path,))


def worker_backend(online, sample_bounds, roads, tile_paths, use_bundled):
    from .sample import sample_backend

    source = _RoadSource(roads[0], _worker_network(roads[2]), roads[1], {}, roads[2]) if roads else None
    tiles = {key: _Tile(path) for key, path in tile_paths.items()}
    return _SelectedBackend(online, sample_backend(online.cache_dir), sample_bounds, source, tiles, use_bundled)


def _tiles_in(bounds, tiles):
    if not tiles:
        return ()
    south, west = floor(bounds.south), floor(bounds.west)
    north, east = ceil(bounds.north), ceil(bounds.east)
    if (north - south) * (east - west) > len(tiles):
        return ()
    keys = [(lat, lon) for lat in range(south, north) for lon in range(west, east)]
    return tuple(tiles[key] for key in keys) if all(key in tiles for key in keys) else ()


def height_paths(points, tiles):
    if not tiles:
        return ()
    try:
        bounds = Bounds.around(points, 1)
    except ValueError:
        return ()
    return tuple(tile if isinstance(tile, Path) else tile.path for tile in _tiles_in(bounds, tiles))


class _SelectedBackend(MapBackend):
    def __init__(self, online, bundled, sample_bounds, road_source, tiles, use_bundled):
        super().__init__(cache_dir=online.cache_dir)
        self.online, self.bundled, self.sample_bounds = online, bundled, sample_bounds
        self.road_source, self.tiles, self.use_bundled = road_source, tiles, use_bundled
        self.coverage = road_source.bounds if road_source else sample_bounds if use_bundled else None

    def worker_inputs(self):
        source = self.road_source
        roads = (source.name, source.bounds, source.path) if source else None
        return self.online, self.sample_bounds, roads, {key: t.path for key, t in self.tiles.items()}, self.use_bundled

    def route_endpoint(self):
        return None if self.road_source is not None or self.use_bundled else self.online.route_endpoint()

    def cartography_network(self):
        if self.road_source is not None:
            return self.road_source.network
        return self.bundled.local_network if self.use_bundled else super().cartography_network()

    def network(self, bounds, *, progress=None):
        if self.road_source is not None:
            return self.road_source.network
        return (self.bundled if self.use_bundled else self.online).network(bounds, progress=progress)

    def elevation(self, bounds, *, progress=None, footprint=None):
        selected = _tiles_in(bounds, self.tiles)
        if not selected:
            return (self.bundled if _inside(self.sample_bounds, bounds) else self.online).elevation(
                bounds, progress=progress, **({"footprint":footprint} if footprint is not None else {}),
            )
        providers = [tile.provider for tile in selected]
        if len(providers) == 1:
            return providers[0]

        def sample(lat, lon):
            for provider in providers:
                value = provider.height(lat, lon)
                if value is not None:
                    return value
            return None

        provenance = providers[0].provenance.copy()
        provenance["tiles"] = [record for provider in providers for record in provider.provenance["tiles"]]
        return ElevationSource("本地 HGT", provenance, sample)

    def plan(self, *args, **kwargs):
        if self.coverage is not None and kwargs.get("bounds") is None:
            kwargs["bounds"] = self.coverage
        network, routes, scene, preview = super().plan(*args, **kwargs)
        # The map extent can have unused geometry outside the coverage of the local height data.
        if self.coverage is not None:
            bound = self.coverage
            scene = Bounds(max(scene.south, bound.south), max(scene.west, bound.west),
                           min(scene.north, bound.north), min(scene.east, bound.east))
        return network, routes, scene, preview


class Sources:
    def __init__(self, cache: Path):
        from .sample import SAMPLE_BOUNDS, SAMPLE_CENTER, sample_backend, sample_overlay

        self.cache = cache
        self.sample_bounds = area_bounds(SAMPLE_BOUNDS)
        if isinstance(SAMPLE_CENTER, GeoPoint):
            self.sample_center = [SAMPLE_CENTER.lat, SAMPLE_CENTER.lon]
        else:
            self.sample_center = list(SAMPLE_CENTER)
        self.bundled = sample_backend(cache)
        self.sample_overlay = sample_overlay
        self.online = MapBackend(cache, overpass=configured("OVERPASS", "TRACKBENCH_OVERPASS") or None)
        self.photon = Photon(cache, configured("PHOTON", "TRACKBENCH_PHOTON", ""))
        self._lock = Lock()
        self._imported = None
        self._tiles = {}
        self._bundled_overlay = None

    def config(self):
        with self._lock:
            imported, tiles = self._imported, self._tiles.copy()
        bounds = imported.bounds if imported else self.sample_bounds
        if imported:
            center = [(bounds.south + bounds.north) / 2, (bounds.west + bounds.east) / 2]
            span = max(bounds.north - bounds.south, bounds.east - bounds.west)
            zoom = max(6, min(18, floor(log2(600 / span))))
        else:
            center, zoom = self.sample_center, 15
        label = f"本地 OSM · {imported.name}" if imported else "离线样例 · OpenStreetMap"
        if tiles:
            label += f" · 本地高程 {len(tiles)} 张"
        tile_url = configured("TILE_URL", "TRACKBENCH_TILE_URL", OSM_TILES)
        if tile_url.casefold() == "off":
            tile_url = ""
        value = {"product": "TrackWorm", "version": VERSION, "center": center, "zoom": zoom,
                 "sample_bounds": list(self.sample_bounds.as_tuple()), "tile_url": tile_url,
                 "source_label": label, "attribution": OSM_ATTRIBUTION, "photon": self.photon.enabled}
        if imported:
            value["source_bounds"] = list(bounds.as_tuple())
        return value

    def overlay(self):
        with self._lock:
            if self._imported is not None:
                return self._imported.overlay
            if self._bundled_overlay is None:
                self._bundled_overlay = self.sample_overlay()
            return self._bundled_overlay

    def search(self, query, limit=5):
        with self._lock:
            imported = self._imported
        places = search_places(query, self.cache, imported.network if imported else None, limit=limit)
        if not places:
            places = self.bundled.search(query, bounds=self.sample_bounds, limit=limit)["places"]
            if places:
                return places
        if places:
            return [place_record(place) for place in places]
        return [place_record(place) for place in self.photon.search(query, limit)]

    def import_roads(self, path, name):
        path = Path(path)
        network = load_network(path)
        bounds, overlay = _network_bounds(network), _road_overlay(network)
        lease = TemporaryDirectory(prefix="trackworm-osm-")
        try:
            retained = Path(lease.name) / path.name
            pin_file(path, retained)
            imported = _RoadSource(name, network, bounds, overlay, retained, lease)
        except BaseException:
            lease.cleanup()
            raise
        with self._lock:
            self._imported = imported
        return self.config()

    def close(self):
        with self._lock:
            if self._imported:
                self._imported.lease.cleanup()
                self._imported = None

    def import_height_tile(self, path):
        source = load_local_elevation((path,))
        tile = source.provenance["tiles"][0]
        key = tile["south"], tile["west"]
        with self._lock:
            if key not in self._tiles and len(self._tiles) >= MAX_HGT_TILES:
                raise RequestError(409, "此会话已加载 12 张 HGT。请按本次范围选择需要的瓦片。")
            self._tiles[key] = _Tile(path, source)
        return self.config()

    def height_uploads(self):
        with self._lock:
            return self._tiles.copy()

    def select(self, *, points=(), bounds=None):
        def within(coverage):
            return _inside(coverage, bounds) if bounds is not None else all(contains(coverage, p) for p in points)

        with self._lock:
            source, tiles = self._imported, self._tiles.copy()
        current = source if source is not None and within(source.bounds) else None
        return _SelectedBackend(self.online, self.bundled, self.sample_bounds, current, tiles,
                                use_bundled=current is None and within(self.sample_bounds))
