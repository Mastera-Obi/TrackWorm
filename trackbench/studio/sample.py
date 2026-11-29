"""Small, offline OSM and measured terrain extract for Shenzhen's Wutong Mountain."""

from array import array
from functools import lru_cache
import json
from pathlib import Path
import sys

from shapely.geometry import LineString, box, mapping

from ..backend.elevation import ElevationSource
from ..backend.osm import load_network
from ..backend.pipeline import MapBackend


SAMPLE_BOUNDS = (22.5605, 114.1708, 22.5745, 114.1932)
SAMPLE_CENTER = (22.5675, 114.1820)
DATA = Path(__file__).resolve().parent / "data"


@lru_cache(maxsize=1)
def _network():
    return load_network(DATA / "wutong.osm.json")


@lru_cache(maxsize=1)
def _elevation():
    manifest = json.loads((DATA / "wutong.dem.json").read_bytes())
    south, west, north, east = manifest["grid_bounds_wgs84"]
    rows, cols = manifest["rows"], manifest["cols"]
    grid = array("h")
    grid.frombytes((DATA / "wutong.dem.i16").read_bytes())
    if sys.byteorder != "little":
        grid.byteswap()
    if len(grid) != rows * cols:
        raise ValueError("梧桐山样区高程文件不完整。")

    def height(lat, lon):
        if not (south <= lat <= north and west <= lon <= east):
            return None
        x = (lon - west) * (cols - 1) / (east - west)
        y = (lat - south) * (rows - 1) / (north - south)
        i, j = min(int(x), cols - 2), min(int(y), rows - 2)
        dx, dy = x - i, y - j
        k = j * cols + i
        lo = grid[k] * (1 - dx) + grid[k + 1] * dx
        hi = grid[k + cols] * (1 - dx) + grid[k + cols + 1] * dx
        return (lo * (1 - dy) + hi * dy) / 10

    return ElevationSource("梧桐山离线高程 · Mapzen Terrain Tiles", manifest, height)


def sample_backend(cache_dir: Path) -> MapBackend:
    backend = MapBackend(cache_dir)
    backend.local_network = _network()
    backend.local_elevation = _elevation()
    return backend


@lru_cache(maxsize=1)
def sample_overlay():
    south, west, north, east = SAMPLE_BOUNDS
    clip = box(west, south, east, north)
    network = _network()
    features = []
    for way in network.ways:
        points = [network.nodes[key] for key in way.nodes if key in network.nodes]
        if len(points) < 2:
            continue
        line = LineString([(p.lon, p.lat) for p in points]).intersection(clip)
        if line.is_empty or line.geom_type not in {"LineString", "MultiLineString"}:
            continue
        features.append({"type": "Feature", "id": way.id, "geometry": mapping(line),
                         "properties": {k: way.tags[k] for k in ("name", "highway", "bridge", "tunnel")
                                        if k in way.tags}})
    places = [{"name": p.name, "lat": p.point.lat, "lon": p.point.lon} for p in network.places
              if south <= p.point.lat <= north and west <= p.point.lon <= east]
    return {"type": "FeatureCollection", "features": features, "places": places,
            "attribution": "© OpenStreetMap contributors · ODbL 1.0"}
