"""Bounded geometry snapshots for the build canvas, derived only from this selection."""

from math import ceil, isfinite
from shapely.geometry import Point
from shapely.prepared import prep

from .osm import MOTOR_CLASSES


def road_layer(bounds, network, route, scope, *, show_network=False):
    result = {"bounds": list(bounds.as_tuple())}
    if route:
        result["route"] = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": {
                        "type": "LineString",
                        "coordinates": _sample(f["geometry"]["coordinates"], 1100),
                    },
                }
                for f in route["features"]
                if f["geometry"]["type"] == "LineString"
            ],
        }
    if network is None:
        return result
    result["source"] = network.source
    if route and not show_network:
        return result
    features, used = [], 0
    for way in network.ways:
        kind = way.tags.get("highway")
        if scope == "motor" and kind not in MOTOR_CLASSES:
            continue
        pts = [network.nodes[k] for k in way.nodes if k in network.nodes]
        if (
            len(pts) < 2
            or min(p.lat for p in pts) > bounds.north
            or max(p.lat for p in pts) < bounds.south
            or min(p.lon for p in pts) > bounds.east
            or max(p.lon for p in pts) < bounds.west
        ):
            continue
        coords = [[round(p.lon, 6), round(p.lat, 6)] for p in _sample(pts, min(180, 6000 - used))]
        features.append(
            {
                "type": "Feature",
                "properties": {"highway": kind},
                "geometry": {"type": "LineString", "coordinates": coords},
            }
        )
        used += len(coords)
        if used >= 5998 or len(features) >= 1100:
            break
    result["roads"] = {"type": "FeatureCollection", "features": features}
    return result


def _sample(items, maximum):
    if len(items) <= maximum:
        return items
    return [items[round(i * (len(items) - 1) / (maximum - 1))] for i in range(maximum)]


def dem_layer(bounds, elevation, footprint=None):
    width = height = 33
    samples = []
    region = prep(footprint) if footprint is not None else None
    for j in range(height):
        lat = bounds.north - (bounds.north - bounds.south) * j / (height - 1)
        for i in range(width):
            lon = bounds.west + (bounds.east - bounds.west) * i / (width - 1)
            h = elevation.height(lat, lon) if region is None or region.covers(Point(lon,lat)) else None
            samples.append(round(h, 1) if h is not None and isfinite(h) else None)
    return {
        "surface": {"bounds": list(bounds.as_tuple()), "width": width, "height": height, "samples": samples}
    }


def furniture_layer(bounds, model):
    frame = bounds.frame()
    east, north = frame.east_scale, frame.north_scale

    def geo(p):
        return [round(frame.lon + p[0] / east, 6), round(frame.lat - p[2] / north, 6)]

    plants, rails = [], []
    for m in model.meshes:
        if m.name == "TREE_TRUNKS":
            plants = [geo(p) for p in _sample(m.positions[::8], 650)]
        if m.material == "rail":
            stride = max(1, ceil(len(m.triangles) / 1200))
            for face in m.triangles[::stride]:
                a, b, c = (m.positions[i] for i in face)
                seg = max(
                    ((a, b), (b, c), (c, a)),
                    key=lambda pair: (pair[0][0] - pair[1][0]) ** 2 + (pair[0][2] - pair[1][2]) ** 2,
                )
                if (seg[0][0] - seg[1][0]) ** 2 + (seg[0][2] - seg[1][2]) ** 2 > 2:
                    rails.append([geo(seg[0]), geo(seg[1])])
    return {"plants": plants, "rails": rails}
