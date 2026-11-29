"""Import OSM streets, look up places, and route over OSM node topology."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import heapq
from io import BytesIO
from itertools import count
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from .. import VERSION
from ..route import GeoPoint, METRES_PER_DEGREE, distance, longitude_delta


OSM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL) https://www.openstreetmap.org/copyright"
DEFAULT_OVERPASS = "https://overpass-api.de/api/interpreter"
USER_AGENT = f"TrackWorkbench/{VERSION} (local OpenStreetMap tools)"
MAX_OFFLINE_BYTES = 192 * 1024 * 1024
MAX_OVERPASS_BYTES = 48 * 1024 * 1024
MAX_SEARCH_BYTES = 1024 * 1024
MAX_SNAP_METRES = 750.0
_SNAP_EXTRA_METRES = 45.0
_SNAP_MOVE_METRES = 75.0
_SNAP_ALTERNATIVES = 3

ROAD_CLASSES = frozenset({
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "unclassified",
    "residential", "living_street", "service", "track", "road", "raceway", "busway",
    "pedestrian", "footway", "cycleway", "path", "steps", "bridleway",
})
MOTOR_CLASSES = ROAD_CLASSES - {"busway", "pedestrian", "footway", "cycleway", "path",
                               "steps", "bridleway"}
_DRIVING_KEYS = ("motorcar", "motor_vehicle", "vehicle", "access")
_NO_ACCESS = {"no", "private", "delivery", "customers", "use_sidepath", "agricultural", "forestry"}
_YES_ACCESS = {"yes", "permissive", "designated", "destination", "official"}


@dataclass(frozen=True)
class Place:
    name: str
    point: GeoPoint
    source: str


@dataclass(frozen=True)
class RoadWay:
    id: str
    nodes: tuple[str, ...]
    tags: dict[str, str]


@dataclass(frozen=True)
class _Restriction:
    before: str
    via: str
    after: str
    kind: str


@dataclass(frozen=True)
class RoadNetwork:
    nodes: dict[str, GeoPoint]
    ways: tuple[RoadWay, ...]
    source: str
    places: tuple[Place, ...] = ()
    restrictions: tuple[_Restriction, ...] = ()


@dataclass(frozen=True)
class RoutePath:
    node_ids: tuple[str, ...]
    points: tuple[GeoPoint, ...]
    way_ids: tuple[str, ...]
    length_m: float


def _identifier(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, str)) or value == "":
        raise ValueError("OSM 条目缺少有效的编号。")
    return str(value)


def _elevation(tags: dict[str, str]) -> float | None:
    match = re.fullmatch(r"\s*([-+]?\d+(?:\.\d+)?)\s*(?:m)?\s*", tags.get("ele", ""), re.I)
    if not match:
        return None
    value = float(match[1])
    return value if math.isfinite(value) else None


def _point(lat, lon, tags=None) -> GeoPoint:
    try:
        return GeoPoint(float(lat), float(lon), _elevation(tags or {}))
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("OSM 条目中有无效经纬度。") from error


def _tags(value) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("OSM 标签格式不正确。")
    return {str(key): str(item) for key, item in value.items()
            if isinstance(item, (str, int, float)) and not isinstance(item, bool)}


def _labels(tags: dict[str, str]) -> tuple[str, ...]:
    names = [tags.get(key, "").strip()
             for key in ("name", "name:zh", "name:zh-Hans", "name:zh-Hant",
                         "name:en", "official_name", "alt_name")]
    street = tags.get("addr:street", tags.get("addr:place", "")).strip()
    number = tags.get("addr:housenumber", "").strip()
    if street and number:
        names.append(f"{street} {number}")
        if number.isdecimal() and re.search("[\u3400-\u9fff]", street):
            names.append(f"{street}{number}号")
    return tuple(dict.fromkeys(name for name in names if name))


def _restriction(tags: dict[str, str], members) -> _Restriction | None:
    if tags.get("type") not in {"restriction", "restriction:motorcar", "restriction:motor_vehicle"}:
        return None
    kind = next((tags[key] for key in ("restriction:motorcar", "restriction:motor_vehicle", "restriction")
                 if tags.get(key)), "")
    exceptions = {part.strip() for part in tags.get("except", "").split(";")}
    if exceptions & {"motorcar", "motor_vehicle", "vehicle"} or not kind.startswith(("no_", "only_")):
        return None
    picked: dict[str, list[str]] = defaultdict(list)
    kinds = {"via": "node", "from": "way", "to": "way"}
    for role, element_type, ref in members:
        if role in kinds:
            if kinds[role] != element_type:
                return None
            picked[role].append(_identifier(ref))
    if all(len(picked[key]) == 1 for key in kinds):
        return _Restriction(picked["from"][0], picked["via"][0], picked["to"][0], kind)
    return None


def _finish_network(nodes, ways, node_tags, relations, source) -> RoadNetwork:
    places = [
        Place(label, nodes[identifier], source)
        for identifier, attrs in node_tags.items() if identifier in nodes
        for label in _labels(attrs)
    ]
    for way in ways:
        labels = _labels(way.tags)
        if not labels:
            continue
        known = [nodes[identifier] for identifier in way.nodes if identifier in nodes]
        if known:
            places.extend(Place(label, known[len(known) // 2], source) for label in labels)
    if not ways:
        raise ValueError("该 OSM 数据没有可建模的道路，请扩大所选区域或导入包含道路的文件。")
    return RoadNetwork(nodes, tuple(ways), source, tuple(places), tuple(relations))


def _parse_overpass(raw: bytes, source: str) -> RoadNetwork:
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise ValueError("需要带 elements 清单的 Overpass JSON。")
    if data.get("remark"):
        raise ValueError("Overpass 返回了不完整的结果，请缩小区域或使用离线数据。")
    nodes, nodes_from_geometry, node_tags = {}, {}, {}
    ways, relations = [], []
    for item in data["elements"]:
        if not isinstance(item, dict):
            raise ValueError("OSM 元素必须是对象。")
        kind, tags = item.get("type"), _tags(item.get("tags"))
        if kind == "node":
            identifier = _identifier(item.get("id"))
            nodes[identifier] = _point(item.get("lat"), item.get("lon"), tags)
            if tags:
                node_tags[identifier] = tags
        elif kind == "way" and tags.get("highway") in ROAD_CLASSES:
            identifiers = item.get("nodes")
            if not isinstance(identifiers, list):
                raise ValueError("OSM 道路缺少节点引用。请导出包含节点编号的 Overpass 数据。")
            identifiers = tuple(_identifier(identifier) for identifier in identifiers)
            if len(identifiers) >= 2:
                ways.append(RoadWay(_identifier(item.get("id")), identifiers, tags))
                geometry = item.get("geometry")
                if isinstance(geometry, list) and len(geometry) == len(identifiers):
                    for identifier, vertex in zip(identifiers, geometry):
                        if isinstance(vertex, dict):
                            nodes_from_geometry.setdefault(identifier, _point(vertex.get("lat"), vertex.get("lon")))
        elif kind == "relation":
            members = item.get("members", [])
            if isinstance(members, list):
                restriction = _restriction(tags, (
                    (member.get("role"), member.get("type"), member.get("ref"))
                    for member in members if isinstance(member, dict)
                ))
                if restriction:
                    relations.append(restriction)
    for identifier, point in nodes_from_geometry.items():
        nodes.setdefault(identifier, point)
    return _finish_network(nodes, ways, node_tags, relations, source)


def _xml_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _parse_osm(raw: bytes, source: str) -> RoadNetwork:
    if re.search(rb"<!\s*(?:doctype|entity)\b", raw.replace(b"\0", b""), re.I):
        raise ValueError("OSM 文件不得包含 DTD 或实体声明。")
    nodes, nodes_from_geometry, node_tags = {}, {}, {}
    ways, relations = [], []
    depth = 0
    for event, item in ET.iterparse(BytesIO(raw), events=("start", "end")):
        if event == "start":
            depth += 1
            if depth == 1:
                root = item
                if _xml_name(root) != "osm":
                    raise ValueError("文件的根节点必须是 osm。")
            continue
        depth -= 1
        if depth != 1:
            continue
        kind = _xml_name(item)
        tags = {tag.attrib["k"]: tag.attrib["v"] for tag in item if _xml_name(tag) == "tag"
                and "k" in tag.attrib and "v" in tag.attrib}
        if kind == "node":
            identifier = _identifier(item.get("id"))
            nodes[identifier] = _point(item.get("lat"), item.get("lon"), tags)
            if tags:
                node_tags[identifier] = tags
        elif kind == "way" and tags.get("highway") in ROAD_CLASSES:
            references = [(node, _identifier(node.get("ref"))) for node in item if _xml_name(node) == "nd"]
            identifiers = tuple(identifier for _, identifier in references)
            if len(identifiers) >= 2:
                ways.append(RoadWay(_identifier(item.get("id")), identifiers, tags))
                for vertex, identifier in references:
                    if "lat" in vertex.attrib and "lon" in vertex.attrib:
                        nodes_from_geometry.setdefault(identifier, _point(vertex.get("lat"), vertex.get("lon")))
        elif kind == "relation":
            restriction = _restriction(tags, (
                (member.get("role"), member.get("type"), member.get("ref"))
                for member in item if _xml_name(member) == "member"
            ))
            if restriction:
                relations.append(restriction)
        item.clear()
        root.clear()
    for identifier, point in nodes_from_geometry.items():
        nodes.setdefault(identifier, point)
    return _finish_network(nodes, ways, node_tags, relations, source)


def _read_limited(stream, limit: int, message: str) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(message)
    return data


def load_network(path: str | Path) -> RoadNetwork:
    """Read an OSM XML extract or Overpass JSON with road node references."""
    path = Path(path)
    try:
        with path.open("rb") as stream:
            data = _read_limited(stream, MAX_OFFLINE_BYTES, "OSM 文件超过 192 MiB。请先按建模范围裁切。")
    except FileNotFoundError as error:
        raise ValueError(f"找不到路网文件 {path.name}。") from error
    source = f"本地 OSM 路网 · {OSM_ATTRIBUTION}"
    try:
        if path.suffix.casefold() == ".json" or data.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"{"):
            return _parse_overpass(data, source)
        return _parse_osm(data, source)
    except (ET.ParseError, json.JSONDecodeError, UnicodeError) as error:
        raise ValueError("无法读入路网。请选择 OSM XML 或带有节点的 Overpass JSON。") from error


def _endpoint(value: str) -> str:
    try:
        if not isinstance(value, str) or any(character.isspace() for character in value):
            raise ValueError
        url = urlsplit(value)
        loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not url.hostname or url.username is not None or url.password is not None
                or url.fragment or url.port == 0
                or (url.scheme != "https" and not (url.scheme == "http" and loopback))):
            raise ValueError
    except ValueError as error:
        raise ValueError("地图服务地址须使用 HTTPS，本机服务可用 HTTP。") from error
    return value


def _cache_file(cache_dir: str | Path, purpose: str, identity: str) -> Path:
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return Path(cache_dir) / "osm" / purpose / f"{digest}.json"


def _load_cache(path: Path, limit: int, parser):
    try:
        with path.open("rb") as stream:
            data = _read_limited(stream, limit, "缓存数据超过大小限制。")
        return parser(data)
    except (ValueError, FileNotFoundError):
        return None


def _put_cache(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _download(url, label, limit, timeout, data=None) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=data, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as reply:
            return _read_limited(reply, limit, f"{label}返回的数据量超过限制，请缩小查询范围。")
    except HTTPError as error:
        raise ValueError(f"{label}暂无法返回结果（HTTP {error.code}）。可使用本地 OSM 路网。") from error
    except (URLError, TimeoutError, OSError) as error:
        raise ValueError(f"连接{label}失败。请检查服务设置或使用本地 OSM 路网。") from error


def _bbox(values) -> tuple[float, float, float, float]:
    try:
        south, west, north, east = (float(value) for value in values)
        GeoPoint(south, west)
        GeoPoint(north, east)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError("地图范围须按南界纬度、西界经度、北界纬度、东界经度输入四个有效值。") from error
    if north <= south or east <= west:
        raise ValueError("矩形范围的南界须小于北界，西界须小于东界。")
    return south, west, north, east


def _public_size_limit(bounds) -> None:
    south, west, north, east = bounds
    latitude = math.radians((south + north) / 2)
    width = (east - west) * METRES_PER_DEGREE * math.cos(latitude)
    height = (north - south) * METRES_PER_DEGREE
    if max(width, height) > 35_000 or width * height > 160_000_000:
        raise ValueError("公共 Overpass 单次查询仅用于小范围。请缩小选框，或导入本地 OSM 路网。")


def fetch_network(bounds, cache_dir: str | Path, endpoint: str | None = None) -> RoadNetwork:
    """Fetch the selected OSM box once and reuse its cache for later queries."""
    bounds = _bbox(bounds)
    url = _endpoint(endpoint or DEFAULT_OVERPASS)
    if urlsplit(url).hostname == urlsplit(DEFAULT_OVERPASS).hostname:
        _public_size_limit(bounds)
    box = ",".join(f"{value:.7f}" for value in bounds)
    highway = "|".join(sorted(ROAD_CLASSES))
    query = (
        f'[out:json][timeout:32][maxsize:67108864];way["highway"~"^({highway})$"]({box})->.roads;'
        f'(.roads;rel(bw.roads)["type"~"^restriction(:motorcar|:motor_vehicle)?$"];'
        f'node["name"]["place"]({box});node["name"]["amenity"]({box});'
        f'node["name"]["tourism"]({box}););out body geom;'
    )
    cache = _cache_file(cache_dir, "roads", url + "\n" + query)
    source = f"OpenStreetMap via Overpass · {OSM_ATTRIBUTION}"

    def parse(data):
        return _parse_overpass(data, source)

    cached = _load_cache(cache, MAX_OVERPASS_BYTES, parse)
    if cached is not None:
        return cached
    data = _download(url, "Overpass", MAX_OVERPASS_BYTES, timeout=43,
                     data=urlencode({"data": query}).encode("ascii"))
    try:
        result = parse(data)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError("Overpass 回包不是可读的路网 JSON。") from error
    _put_cache(cache, data)
    return result


def _normalize(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def _search_local(query: str, network: RoadNetwork | None, limit: int) -> list[Place]:
    if network is None:
        return []
    sought = _normalize(query)
    matches = {}
    for place in network.places:
        label = _normalize(place.name)
        if sought not in label:
            continue
        key = label, round(place.point.lat, 6), round(place.point.lon, 6)
        matches.setdefault(key, place)
    ranked = sorted(matches.items(), key=lambda row: (
        row[0][0] != sought, not row[0][0].startswith(sought),
        len(row[0][0]), row[0],
    ))
    return [place for _, place in ranked[:limit]]


def _reserve_search(cache: Path, host: str) -> None:
    """Enforce the provider interval across clients sharing the application cache."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    try:
        database = sqlite3.connect(cache.parent / "request-clock.sqlite3", timeout=5)
        try:
            database.execute("CREATE TABLE IF NOT EXISTS request_clock (host TEXT PRIMARY KEY, last_call REAL)")
            database.execute("BEGIN IMMEDIATE")
            previous = database.execute("SELECT last_call FROM request_clock WHERE host = ?", (host,)).fetchone()
            now = time.monotonic()
            if previous is not None and 0 <= now - previous[0] < 1:
                time.sleep(1 - (now - previous[0]))
            database.execute("INSERT OR REPLACE INTO request_clock VALUES (?, ?)", (host, time.monotonic()))
            database.commit()
        finally:
            database.close()
    except sqlite3.Error as error:
        raise ValueError("地点服务缓存暂时不可用。请确认缓存目录可写，再重试。") from error


def _search_remote(query: str, endpoint: str, cache_dir: str | Path, limit: int) -> list[Place]:
    base = urlsplit(_endpoint(endpoint))
    params = dict(parse_qsl(base.query))
    params.update({"q": query, "format": "jsonv2", "limit": str(limit), "accept-language": "zh,en"})
    path = base.path if base.path.rstrip("/") else "/search"
    url = urlunsplit((base.scheme, base.netloc, path, urlencode(params), ""))
    cache = _cache_file(cache_dir, "places", url)

    def parse(data):
        results = json.loads(data)
        if not isinstance(results, list):
            raise ValueError("地点服务应返回 Nominatim JSON 结果。")
        return [Place(row["display_name"], _point(row.get("lat"), row.get("lon")), OSM_ATTRIBUTION)
                for row in results[:limit] if isinstance(row, dict) and isinstance(row.get("display_name"), str)]

    cached = _load_cache(cache, MAX_SEARCH_BYTES, parse)
    if cached is not None:
        return cached
    _reserve_search(cache, base.hostname)
    cached = _load_cache(cache, MAX_SEARCH_BYTES, parse)
    if cached is not None:
        return cached
    data = _download(url, "地点服务", MAX_SEARCH_BYTES, timeout=12)
    try:
        result = parse(data)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise ValueError("地点服务回包不是有效的 JSON。") from error
    _put_cache(cache, data)
    return result


def search_places(query: str, cache_dir: str | Path, network: RoadNetwork | None = None,
                  endpoint: str | None = None, limit: int = 5) -> list[Place]:
    """Resolve lat,lon text, local names, or a user-configured Nominatim endpoint."""
    if not isinstance(query, str) or not query.strip() or len(query) > 250:
        raise ValueError("请输入可搜索的地点名称，或按纬度、经度输入坐标。")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("地点搜索的结果数须在 1 到 20 之间。")
    query = unicodedata.normalize("NFKC", query).strip()
    coordinate = re.fullmatch(
        r"\s*([-+]?\d+(?:\.\d*)?)\s*[,，\s]\s*([-+]?\d+(?:\.\d*)?)\s*", query
    )
    if coordinate:
        point = GeoPoint(float(coordinate[1]), float(coordinate[2]))
        return [Place(f"{point.lat:.6f}, {point.lon:.6f}", point, "输入坐标")]
    local = _search_local(query, network, limit)
    if local or endpoint is None:
        return local
    return _search_remote(query, endpoint, cache_dir, limit)


def _directions(tags: dict[str, str]) -> tuple[bool, bool]:
    direction = next((tags[key].casefold() for key in ("oneway:motorcar", "oneway:motor_vehicle", "oneway")
                      if tags.get(key)), "")
    default_oneway = tags.get("junction") == "roundabout" or tags.get("highway") == "motorway"

    def allowed(suffix):
        for key in _DRIVING_KEYS:
            access = tags.get(f"{key}:{suffix}", tags.get(key, "")).strip().casefold()
            if access in _YES_ACCESS:
                return True
            if access in _NO_ACCESS:
                return False
        return tags.get("highway") in MOTOR_CLASSES

    if direction in {"alternating", "reversible"}:
        return False, False
    if direction in {"-1", "reverse"}:
        return False, allowed("backward")
    if direction in {"yes", "true", "1"} or (not direction and default_oneway):
        return allowed("forward"), False
    return allowed("forward"), allowed("backward")


@dataclass(frozen=True)
class _Segment:
    way: str
    start: str
    finish: str
    length: float
    forward: bool
    backward: bool


def _segments(network: RoadNetwork) -> list[_Segment]:
    segments = []
    for way in network.ways:
        forward, backward = _directions(way.tags)
        if not (forward or backward):
            continue
        for start, finish in zip(way.nodes, way.nodes[1:]):
            if start == finish or start not in network.nodes or finish not in network.nodes:
                continue
            length = distance(network.nodes[start], network.nodes[finish])
            segments.append(_Segment(way.id, start, finish, length, forward, backward))
    return segments


@dataclass(frozen=True)
class _Snap:
    index: int
    fraction: float
    point: GeoPoint
    metres: float


def _projections(query: GeoPoint, nodes: dict[str, GeoPoint], segments: list[_Segment]):
    east_scale = METRES_PER_DEGREE * max(1e-9, math.cos(math.radians(query.lat)))
    for index, segment in enumerate(segments):
        if segment.length <= 0.005:
            continue
        a, b = nodes[segment.start], nodes[segment.finish]
        x0 = longitude_delta(query.lon, a.lon) * east_scale
        y0 = (a.lat - query.lat) * METRES_PER_DEGREE
        dx = longitude_delta(a.lon, b.lon) * east_scale
        dy = (b.lat - a.lat) * METRES_PER_DEGREE
        denominator = dx * dx + dy * dy
        fraction = max(0.0, min(1.0, -(x0 * dx + y0 * dy) / denominator)) if denominator else 0.0
        gap_squared = (x0 + dx * fraction) ** 2 + (y0 + dy * fraction) ** 2
        yield gap_squared, index, fraction


def _snap_at(projection, nodes: dict[str, GeoPoint], segments: list[_Segment]) -> _Snap:
    gap_squared, index, fraction = projection
    chosen = segments[index]
    a, b = nodes[chosen.start], nodes[chosen.finish]
    elevation = None
    if a.elevation is not None and b.elevation is not None:
        elevation = a.elevation + fraction * (b.elevation - a.elevation)
    lon = (a.lon + longitude_delta(a.lon, b.lon) * fraction + 180) % 360 - 180
    point = GeoPoint(a.lat + (b.lat - a.lat) * fraction, lon, elevation)
    return _Snap(index, fraction, point, math.sqrt(gap_squared))


def _snap(query: GeoPoint, nodes: dict[str, GeoPoint], segments: list[_Segment]) -> _Snap:
    best = min(_projections(query, nodes, segments), default=None)
    if best is None:
        raise ValueError("这个范围没有可供车辆规划的道路段。")
    return _snap_at(best, nodes, segments)


def _weak_components(segments: list[_Segment]) -> list[str]:
    neighbors = defaultdict(list)
    for segment in segments:
        neighbors[segment.start].append(segment.finish)
        neighbors[segment.finish].append(segment.start)
    labels = {}
    for node in neighbors:
        if node in labels:
            continue
        stack = [node]
        labels[node] = node
        while stack:
            for neighbor in neighbors[stack.pop()]:
                if neighbor not in labels:
                    labels[neighbor] = node
                    stack.append(neighbor)
    return [labels[segment.start] for segment in segments]


def _nearby_components(query, nearest, nodes, segments, groups) -> list[_Snap]:
    radius = min(MAX_SNAP_METRES, nearest.metres + _SNAP_EXTRA_METRES)
    original_group = groups[nearest.index]
    best = {}
    for projection in _projections(query, nodes, segments):
        gap_squared, index, _ = projection
        group = groups[index]
        if group == original_group or gap_squared > radius ** 2:
            continue
        if group in best and best[group][0] <= projection:
            continue
        candidate = _snap_at(projection, nodes, segments)
        if distance(nearest.point, candidate.point) <= _SNAP_MOVE_METRES:
            best[group] = projection, candidate
    ordered = sorted(best.values(), key=lambda entry: entry[0])
    return [nearest, *(candidate for _, candidate in ordered[:_SNAP_ALTERNATIVES])]


def _snap_name(snap: _Snap, segments: list[_Segment], nodes: dict[str, GeoPoint],
               splits: dict[int, list], name: str) -> str:
    segment = segments[snap.index]
    epsilon = min(0.01 / segment.length, 0.25)
    if snap.fraction <= epsilon:
        return segment.start
    if snap.fraction >= 1 - epsilon:
        return segment.finish
    for fraction, identifier in splits[snap.index]:
        if abs(fraction - snap.fraction) <= epsilon:
            return identifier
    while name in nodes:
        name += "_"
    nodes[name] = snap.point
    splits[snap.index].append((snap.fraction, name))
    return name


@dataclass(frozen=True)
class _Edge:
    finish: str
    way: str
    length: float


def _graph(segments: list[_Segment], splits: dict[int, list]) -> dict[str, list[_Edge]]:
    graph = defaultdict(list)
    for index, segment in enumerate(segments):
        points = [(0.0, segment.start), *sorted(splits.get(index, ())), (1.0, segment.finish)]
        for (previous, a), (current, b) in zip(points, points[1:]):
            length = segment.length * (current - previous)
            if segment.forward:
                graph[a].append(_Edge(b, segment.way, length))
            if segment.backward:
                graph[b].append(_Edge(a, segment.way, length))
    return graph


def _can_turn(restrictions: list[_Restriction], edge: _Edge, previous: str | None, before: str | None) -> bool:
    for rule in restrictions:
        if rule.before != before:
            continue
        if rule.kind.startswith("only_"):
            if edge.way != rule.after or (rule.kind == "only_u_turn" and edge.finish != previous):
                return False
        elif edge.way == rule.after:
            if rule.kind != "no_u_turn" or edge.finish == previous:
                return False
    return True


class _NoRoute(ValueError):
    pass


def _shortest_path(graph, start: str, finish: str, nodes, restrictions) -> RoutePath:
    by_node = defaultdict(list)
    for rule in restrictions:
        by_node[rule.via].append(rule)
    source = (start, None, None)
    serial = count()
    queue = [(0.0, next(serial), source)]
    best = {source: 0.0}
    traces = {}
    while queue:
        travel, _, state = heapq.heappop(queue)
        if travel != best[state]:
            continue
        node, prev, before = state
        if node == finish:
            path, ways = [node], []
            while state in traces:
                state, way = traces[state]
                path.append(state[0])
                ways.append(way)
            path.reverse()
            return RoutePath(tuple(path), tuple(nodes[identifier] for identifier in path),
                             tuple(reversed(ways)), travel)
        for edge in graph.get(node, ()):
            if not _can_turn(by_node.get(node, ()), edge, prev, before):
                continue
            neighbor = (edge.finish, node, edge.way) if edge.finish in by_node else (edge.finish, None, None)
            candidate = travel + edge.length
            if candidate < best.get(neighbor, math.inf):
                best[neighbor] = candidate
                traces[neighbor] = state, edge.way
                heapq.heappush(queue, (candidate, next(serial), neighbor))
    raise _NoRoute("起点至终点未找到可通行的道路。请检查单行、进出权限和所选区域。")


def _route_at_snaps(network, segments, start_snap, end_snap) -> RoutePath:
    nodes = dict(network.nodes)
    splits = defaultdict(list)
    a = _snap_name(start_snap, segments, nodes, splits, "@trackworkbench-start")
    b = _snap_name(end_snap, segments, nodes, splits, "@trackworkbench-end")
    if a == b:
        raise _NoRoute("起点与终点吸附到同一道路位置。请拉开两点。")
    return _shortest_path(_graph(segments, splits), a, b, nodes, network.restrictions)


def find_route(network: RoadNetwork, start: GeoPoint, end: GeoPoint) -> RoutePath:
    """Find a shortest driving path. Route endpoints are the actual snapped positions."""
    segments = _segments(network)
    if not segments:
        raise ValueError("这个范围没有可供车辆规划的连通道路。")
    start_snap, end_snap = (_snap(point, network.nodes, segments) for point in (start, end))
    for name, snap in (("起点", start_snap), ("终点", end_snap)):
        if snap.metres > MAX_SNAP_METRES:
            raise ValueError(f"{name}距最近可行道路 {snap.metres:.0f} 米。请把点设在道路附近。")
    try:
        return _route_at_snaps(network, segments, start_snap, end_snap)
    except _NoRoute:
        groups = _weak_components(segments)
        if groups[start_snap.index] == groups[end_snap.index]:
            raise
        starts = _nearby_components(start, start_snap, network.nodes, segments, groups)
        finishes = _nearby_components(end, end_snap, network.nodes, segments, groups)
        by_group = {groups[snap.index]: snap for snap in finishes}
        pairs = [(left, by_group[groups[left.index]]) for left in starts if groups[left.index] in by_group]
        for left, right in sorted(pairs, key=lambda pair: pair[0].metres + pair[1].metres):
            try:
                return _route_at_snaps(network, segments, left, right)
            except _NoRoute:
                continue
        raise
