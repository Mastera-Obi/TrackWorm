"""Build driveable centerlines from independent OSRM driving routes."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
import sqlite3
from threading import Lock
from urllib.parse import urlencode, urlsplit, urlunsplit

from ..route import GeoPoint, distance
from .osm import (
    MAX_SNAP_METRES, OSM_ATTRIBUTION, ProviderFailure, RoadNetwork, RoadWay, RoutePath,
    _cache_file, _endpoint, _load_cache, _put_cache, provider_download,
)
from .progress import checkpoint, update


DEFAULT_OSRM = "https://routing.openstreetmap.de/routed-car"
OSRM_ABOUT = "https://routing.openstreetmap.de/about.html"
OSM_FIX_MAP = "https://www.openstreetmap.org/fixthemap"
MAX_ROUTE_BYTES = 4 * 1024 * 1024
_REQUEST_LOCKS = tuple(Lock() for _ in range(16))
GEOMETRY_NOTICE = (
    "路线沿 OSRM 返回的真实驾驶中心线生成。路宽使用用户设定或估算。"
    "桥隧层级参考服务返回的标签，其余区段按地面道路处理。"
)


@dataclass(frozen=True)
class _Drive:
    points: tuple[GeoPoint, ...]
    tags: tuple[tuple[str, str, str], ...]
    length: float
    details: dict
    annotation: tuple[int, ...]


def _coordinates(rows):
    if not isinstance(rows, list) or not 2 <= len(rows) <= 50_000:
        raise ValueError("OSRM 路线缺少有效中心线。")
    points = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 2 or any(type(n) not in (float, int) for n in row):
            raise ValueError("OSRM 路线含有无效的经纬度。")
        point = GeoPoint(row[1], row[0])
        if not points or point != points[-1]:
            points.append(point)
    return tuple(points)


def _number(value, label):
    try:
        if type(value) in (int, float) and isfinite(value) and value > 0:
            return float(value)
    except OverflowError:
        pass
    raise ValueError(f"OSRM 路线的{label}无效。")


def _read_drive(route, host, anchors, digest, version, progress):
    try:
        geometry = route["geometry"]
        if geometry["type"] != "LineString":
            raise ValueError("OSRM 未提供完整线状几何。")
        points = _coordinates(geometry["coordinates"])
        if len(points) < 2:
            raise ValueError("两个地点吸附到同一道路位置。请拉开起终点。")
        length = _number(route["distance"], "距离")
        duration = _number(route["duration"], "耗时")
        legs = route["legs"]
        if len(legs) != len(anchors) - 1:
            raise ValueError("OSRM 未按所选途经点返回完整路线。")
        steps = [step for leg in legs for step in leg["steps"]]
        snaps = [points[0]]
        for leg in legs[:-1]:
            lon, lat = leg["steps"][-1]["geometry"]["coordinates"][-1]
            snaps.append(GeoPoint(lat, lon))
        snaps.append(points[-1])
    except (TypeError, KeyError, IndexError, AttributeError, OverflowError) as error:
        raise ValueError("OSRM 回包未包含可用于建模的驾驶路线。") from error
    offsets = [round(distance(requested, snapped), 2) for requested, snapped in zip(anchors, snaps)]
    if max(offsets) > MAX_SNAP_METRES + 1:
        raise ValueError("所选地点距 OSRM 匹配的道路超过 750 米，请调整标记。")

    tag_by_edge = {}
    names = []
    for step in steps:
        checkpoint(progress)
        rows = step["geometry"]["coordinates"]
        if len(rows) < 2:
            continue
        step_points = _coordinates(rows)
        if len(step_points) < 2:
            continue
        if step.get("mode") != "driving":
            raise ValueError("所规划线路含轮渡等非驾驶区段，这段线路不能生成连续赛道。")
        name = step.get("name") or step.get("ref") or ""
        intersections = [set(item.get("classes", [])) for item in step.get("intersections", [])]
        flags = set.intersection(*intersections) if intersections else set()
        highway = "motorway" if "motorway" in flags else "road"
        layer = "tunnel" if "tunnel" in flags else ("bridge" if "bridge" in flags else "")
        for edge in zip(step_points, step_points[1:]):
            tag_by_edge.setdefault(edge, (highway, name, layer))
        if name and name not in names:
            names.append(name)

    annotation = []
    for leg in legs:
        part = leg.get("annotation", {}).get("nodes", [])
        if isinstance(part, list):
            annotation.extend(part[1:] if annotation and part and annotation[-1] == part[0] else part)
    details = {"provider": "OSRM", "host": host, "duration_s": duration, "road_names": names,
               "osm_annotation_nodes": len(annotation), "response_sha256": digest,
               "waypoint_snap_distances_m": offsets, "ordered_snaps_wgs84": [[p.lat, p.lon] for p in snaps]}
    if version:
        details["data_version"] = version
    tags = tuple(tag_by_edge.get(edge, ("road", "", "")) for edge in zip(points, points[1:]))
    aligned=()
    if isinstance(annotation,list) and len(annotation)==len(points):
        # OSRM can serialize large identifiers in decimal/exponent form and include phantom endpoints.
        def node_id(value):
            if type(value) is int and 0 < value < 2**63:
                return value
            if type(value) is float and value.is_integer() and 0 < value < 2**53:
                return int(value)
            return 0
        aligned=tuple(node_id(n) for n in annotation)
    return _Drive(points, tags, length, details, aligned)


def _url(endpoint, anchors, alternatives):
    base = urlsplit(_endpoint(endpoint.rstrip("/")))
    points = ";".join(f"{point.lon:.7f},{point.lat:.7f}" for point in anchors)
    query = urlencode({
        "alternatives": "true" if alternatives else "false", "steps": "true", "geometries": "geojson", "overview": "full",
        "annotations": "nodes", "radiuses": ";".join("750" for _ in anchors),
    })
    if base.query:
        query += "&" + base.query
    return urlunsplit((base.scheme, base.netloc, base.path + "/route/v1/driving/" + points, query, ""))


@contextmanager
def _request_lock(cache, progress):
    # A preview thread and the isolated builder share the same immutable provider response.
    # The OS releases SQLite's writer lock even if a blocked build process is terminated.
    stripe = int(cache.stem[:8], 16) % len(_REQUEST_LOCKS)
    lock = _REQUEST_LOCKS[stripe]
    while not lock.acquire(timeout=.06):
        checkpoint(progress)
    connection = None
    try:
        locks = cache.parent / ".requests"
        locks.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(locks / f"{stripe}.sqlite", timeout=.08)
        while True:
            checkpoint(progress)
            try:
                connection.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as error:
                if getattr(error, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
        yield
    finally:
        if connection is not None:
            connection.close()
        lock.release()


def _load_drives(anchors, endpoint, cache_dir, progress, alternatives, *, cached_only=False):
    url = _url(endpoint, anchors, alternatives)
    host = urlsplit(url).hostname
    cache = _cache_file(cache_dir, "driving", url)

    def parse(data):
        try:
            response = json.loads(data)
            if response.get("code") != "Ok" or not response.get("routes"):
                raise ValueError("OSRM 未返回可通行的驾驶路线。")
            digest, version = sha256(data).hexdigest(), response.get("data_version")
            return [_read_drive(route, host, anchors, digest, version, progress) for route in response["routes"][:6]]
        except (KeyError, TypeError, AttributeError, IndexError) as error:
            raise ValueError("OSRM 驾驶几何缺少所需道路数据。") from error

    cached = _load_cache(cache, MAX_ROUTE_BYTES, parse, progress)
    if cached is not None or cached_only:
        return cached
    with _request_lock(cache, progress):
        checkpoint(progress)
        cached = _load_cache(cache, MAX_ROUTE_BYTES, parse, progress)
        if cached is not None:
            return cached
        data = provider_download(url, "OSRM 驾驶路由", MAX_ROUTE_BYTES, 10, cache_dir, progress=progress)
        checkpoint(progress)
        try:
            drive = parse(data)
        except (json.JSONDecodeError, UnicodeError) as error:
            raise ProviderFailure("OSRM 服务暂时没有返回可读的路线。") from error
        _put_cache(cache, data)
        return drive


def plan_online(directions, cache_dir, endpoint=DEFAULT_OSRM, *, progress=None, route_choice=0, alternatives=None):
    """Each direction is one ordered, turn-aware OSRM request, including all its waypoints."""
    nodes, ways, routes = {}, [], []
    for index, anchors in enumerate(directions):
        label = "去程" if index == 0 else "返程"
        update(progress, 100 * index / len(directions), f"读取或规划 OSRM {label}路线")
        # OSRM offers alternative paths for direct A/B only. Some installations disable them.
        ask_choices = index == 0 and len(anchors) == 2
        try:
            drives = _load_drives(anchors, endpoint, cache_dir, progress, ask_choices)
        except ProviderFailure as error:
            if not ask_choices:
                raise
            drives = _load_drives(anchors, endpoint, cache_dir, progress, False, cached_only=error.status != 400)
            if drives is None:
                raise
        choice = 0 if index else route_choice
        if not 0 <= choice < len(drives):
            raise ValueError("选定的候选路线已不可用，请重新选择路线。")
        drive = drives[choice]
        drive.details["route_choice"] = choice
        if index == 0 and alternatives is not None:
            for number, option in enumerate(drives):
                alternatives.append({"choice": number, "label": "推荐路线" if number == 0 else f"备选路线 {number}",
                                     "length_m": round(option.length, 2),
                                     "geometry": [[p.lat, p.lon] for p in option.points]})
        identifiers = tuple(f"osrm-{index}-{number}" for number in range(len(drive.points)))
        nodes.update(zip(identifiers, drive.points))
        way_ids = []
        edge = 0
        while edge < len(drive.tags):
            checkpoint(progress)
            high, name, layer = drive.tags[edge]
            end_edge = edge + 1
            while end_edge < len(drive.tags) and drive.tags[end_edge] == drive.tags[edge]:
                end_edge += 1
            # A step follows this trip's travel direction. It cannot establish that the street is one-way.
            tags = {"highway": high}
            if name:
                tags["name"] = name
            if layer:
                tags[layer] = "yes"
            way = f"osrm-road-{index}-{edge}"
            ways.append(RoadWay(way, identifiers[edge:end_edge + 1], tags))
            way_ids.extend([way] * (end_edge - edge))
            edge = end_edge
        routes.append(RoutePath(identifiers, drive.points, tuple(way_ids), drive.length, drive.details, drive.annotation))
    host = routes[0].provenance["host"]
    notes = {"kind": "osrm-driving", "provider": host, "directions": [route.provenance for route in routes],
             "attribution": OSM_ATTRIBUTION, "attribution_url": "https://www.openstreetmap.org/copyright",
             "provider_url": OSRM_ABOUT if host == "routing.openstreetmap.de" else "https://project-osrm.org/",
             "fix_map_url": OSM_FIX_MAP, "geometry_notice": GEOMETRY_NOTICE}
    source = f"OSRM ({host}) · {OSM_ATTRIBUTION} · {GEOMETRY_NOTICE}"
    update(progress, 100, "真实驾驶路线已就绪")
    return RoadNetwork(nodes, tuple(ways), source, provenance=notes), routes
