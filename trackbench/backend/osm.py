"""Import OSM streets, look up places, and route over OSM node topology."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from email.utils import parsedate_to_datetime
import hashlib
import heapq
from io import BytesIO
from itertools import count
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from .. import VERSION
from ..route import GeoPoint, METRES_PER_DEGREE, distance, longitude_delta
from .cache_files import write_cache as _put_cache
from .progress import checkpoint, network_wait, update


OSM_ATTRIBUTION = "© OpenStreetMap contributors (ODbL) https://www.openstreetmap.org/copyright"
DEFAULT_OVERPASS = "https://overpass-api.de/api/interpreter"
MIRROR_OVERPASS = "https://maps.mail.ru/osm/tools/overpass/api/interpreter"
ASIA_OVERPASS = "https://ovp.dresel.systems/api-as/interpreter"
_PUBLIC_OVERPASS = {DEFAULT_OVERPASS, ASIA_OVERPASS, MIRROR_OVERPASS}
USER_AGENT = f"TrackWorm/{VERSION} (local OpenStreetMap tools)"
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
    provenance: dict | None = None
    scenery: tuple[RoadWay, ...] = ()


@dataclass(frozen=True)
class RoutePath:
    node_ids: tuple[str, ...]
    points: tuple[GeoPoint, ...]
    way_ids: tuple[str, ...]
    length_m: float
    provenance: dict | None = None
    scenery: tuple[RoadWay, ...] = ()
    osm_node_ids: tuple[int, ...] = ()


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


def _land(tags):
    return (tags.get("building","no") not in ("no","roof","bridge") or tags.get("natural")=="water" or tags.get("waterway") in ("river","stream","canal","riverbank")
            or tags.get("landuse") in ("reservoir","basin","residential","industrial","commercial","retail"))


def _finish_network(nodes, ways, node_tags, relations, source, allow_empty=False) -> RoadNetwork:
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
    scenery = tuple(w for w in ways if w.tags.get("highway") not in ROAD_CLASSES)
    ways = [w for w in ways if w.tags.get("highway") in ROAD_CLASSES]
    if not ways and not scenery and not allow_empty:
        raise ValueError("该 OSM 数据没有可建模的道路，请扩大所选区域或导入包含道路的文件。")
    return RoadNetwork(nodes, tuple(ways), source, tuple(places), tuple(relations), scenery=scenery)


def _parse_overpass(raw: bytes, source: str, *, allow_empty=False, progress=None) -> RoadNetwork:
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise ValueError("需要带 elements 清单的 Overpass JSON。")
    if data.get("remark"):
        raise ValueError("Overpass 返回了不完整的结果，请缩小区域或使用离线数据。")
    nodes, nodes_from_geometry, node_tags = {}, {}, {}
    ways, relations = [], []
    for index, item in enumerate(data["elements"]):
        if index % 1024 == 0:
            checkpoint(progress)
        if not isinstance(item, dict):
            raise ValueError("OSM 元素必须是对象。")
        kind, tags = item.get("type"), _tags(item.get("tags"))
        if kind == "node":
            identifier = _identifier(item.get("id"))
            nodes[identifier] = _point(item.get("lat"), item.get("lon"), tags)
            if tags:
                node_tags[identifier] = tags
        elif kind == "way" and (tags.get("highway") in ROAD_CLASSES or _land(tags)):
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
    return _finish_network(nodes, ways, node_tags, relations, source, allow_empty)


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
        elif kind == "way" and (tags.get("highway") in ROAD_CLASSES or _land(tags)):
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


def _read_limited(stream, limit: int, message: str, progress=None) -> bytes:
    if progress is None:
        data = stream.read(limit + 1)
    else:
        data = bytearray()
        read = getattr(stream, "read1", stream.read)
        while len(data) <= limit:
            checkpoint(progress)
            chunk = read(min(1024 * 1024, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        data = bytes(data)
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


def _load_cache(path: Path, limit: int, parser, progress=None):
    try:
        with path.open("rb") as stream:
            data = _read_limited(stream, limit, "缓存数据超过大小限制。", progress)
        return parser(data)
    except (ValueError, FileNotFoundError):
        return None


class ProviderFailure(ValueError):
    def __init__(self, message, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after

    @property
    def transient(self):
        return self.status is None or self.status in {408, 500, 502, 503, 504}


def _retry_after(value):
    if not value:
        return None
    try:
        if value.isascii() and value.isdigit():
            return min(float(value), 86400)
        return min(86400, max(0, parsedate_to_datetime(value).timestamp() - time.time()))
    except (ValueError, OverflowError, TypeError):
        return None


def _download(url, label, limit, timeout, data=None, progress=None) -> bytes:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=data, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as reply:
            return _read_limited(reply, limit, f"{label}返回的数据量超过限制，请缩小查询范围。", progress)
    except HTTPError as error:
        retry = _retry_after(error.headers.get("Retry-After")) if error.headers is not None else None
        raise ProviderFailure(f"{label}暂无法返回结果（HTTP {error.code}）。",
                              status=error.code, retry_after=retry) from error
    except (URLError, TimeoutError, OSError) as error:
        raise ProviderFailure(f"连接{label}失败。") from error


def provider_download(url, label, limit, timeout, cache_dir, *, data=None, progress=None):
    """Use a bounded request, sharing the provider's Retry-After cooldown with other jobs."""
    host = urlsplit(url).hostname
    cooldown = _cache_file(cache_dir, "cooldowns", host)
    blocked = _load_cache(cooldown, 128, lambda raw: float(raw))
    if blocked is not None and blocked > time.time():
        seconds = math.ceil(blocked - time.time())
        raise ProviderFailure(f"{label}正在限流。请在 {seconds} 秒后重试。", 429, seconds)
    if host in {*(urlsplit(url).hostname for url in _PUBLIC_OVERPASS),
                "routing.openstreetmap.de", "router.project-osrm.org"}:
        _reserve_search(cooldown, host, progress)

    def transport():
        return _download(url, label, limit, timeout, data, progress)

    try:
        return network_wait(transport, progress)
    except ProviderFailure as error:
        if error.status == 429:
            delay = error.retry_after if error.retry_after is not None else 30
            _put_cache(cooldown, str(time.time() + delay).encode("ascii"))
            raise ProviderFailure(f"{label}正在限流（HTTP 429）。请在 {math.ceil(delay)} 秒后重试。",
                                  429, delay) from error
        raise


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


def _bounds_size(bounds):
    south, west, north, east = bounds
    latitude = math.radians((south + north) / 2)
    width = (east - west) * METRES_PER_DEGREE * math.cos(latitude)
    height = (north - south) * METRES_PER_DEGREE
    return width, height


def _public_boxes(bounds):
    width, height = _bounds_size(bounds)
    if max(width, height) > 35_000 or width * height > 160_000_000:
        raise ValueError("公共 Overpass 单次查询仅用于小范围。请缩小选框，或导入本地 OSM 路网。")
    if max(width, height) <= 12_000 and width * height <= 35_000_000:
        return (bounds,)
    south, west, north, east = bounds
    subdivisions = min(4, max(2, math.ceil(width * height / 40_000_000),
                              math.ceil(max(width, height) / 12_000)))
    rows, cols = ((1, subdivisions) if width > 2 * height else
                  (subdivisions, 1) if height > 2 * width else (2, 2))
    lats = [south + (north - south) * index / rows for index in range(rows)] + [north]
    lons = [west + (east - west) * index / cols for index in range(cols)] + [east]
    return tuple((a, b, c, d) for a, c in zip(lats, lats[1:]) for b, d in zip(lons, lons[1:]))


def _overpass_query(bounds, timeout, include_scenery=True):
    box = ",".join(f"{value:.7f}" for value in bounds)
    small=(bounds[2]-bounds[0])*(bounds[3]-bounds[1])<=.00028
    highway = "|".join(sorted(ROAD_CLASSES))
    extra=(f'way["natural"="water"]({box});way["waterway"~"^(river|stream|riverbank|canal)$"]({box});'
           f'way["landuse"~"^(reservoir|basin|residential|industrial|commercial|retail)$"]({box});') if include_scenery else ""
    if include_scenery and small:extra+=f'way["building"]({box});'
    return (
        f'[out:json][timeout:{timeout}][maxsize:67108864];way["highway"~"^({highway})$"]({box})->.roads;'
        f'(.roads;rel(bw.roads)["type"~"^restriction(:motorcar|:motor_vehicle)?$"];'
        f'{extra}'
        f'node["name"]["place"]({box});node["name"]["amenity"]({box});'
        f'node["name"]["tourism"]({box}););out body geom;'
    )


def _provider_key(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _parse_road_piece(data, host, box, progress):
    network = _parse_overpass(data, f"OpenStreetMap · Overpass ({host}) · {OSM_ATTRIBUTION}",
                              allow_empty=True, progress=progress)
    for index, way in enumerate(network.ways):
        if index % 1024 == 0:
            checkpoint(progress)
        if any(identifier not in network.nodes for identifier in way.nodes):
            raise ProviderFailure("Overpass 响应缺少道路节点，无法确认区域完整性。", status=502)
    return replace(network, provenance={"provider": host, "bounds": list(box),
                                       "sha256": hashlib.sha256(data).hexdigest()})


def _cached_piece(url, box, cache_dir, progress):
    host = urlsplit(url).hostname
    for request_timeout in (12, 32):
        query = _overpass_query(box, request_timeout)
        path = _cache_file(cache_dir, "roads", url + "\n" + query)
        cached = _load_cache(path, MAX_OVERPASS_BYTES,
                             lambda data: _parse_road_piece(data, host, box, progress), progress)
        if cached is not None:
            return cached, {"endpoint": _provider_key(url), "file": path.name, "bounds": box}
    return None


def _covering_network(bounds, providers, cache_dir, progress):
    allowed = {_provider_key(url): url for url in providers}
    index = Path(cache_dir) / "osm" / "coverage"
    exact = _cache_file(cache_dir, "coverage", repr((bounds, providers)))
    south, west, north, east = bounds
    candidates = [exact, *(file for file in sorted(index.glob("*.json"))[:255] if file != exact)]
    for file in candidates:
        checkpoint(progress)
        record = _load_cache(file, 8192, json.loads)
        if not isinstance(record, dict):
            continue
        try:
            a, b, c, d = _bbox(record["bounds"])
            pieces = record["pieces"]
            if not (a <= south < north <= c and b <= west < east <= d and 1 <= len(pieces) <= 4):
                continue
            saved_bounds = (a, b, c, d)
            checks = _public_boxes(saved_bounds) if all(url in _PUBLIC_OVERPASS for url in providers) else (saved_bounds,)
            recorded = sorted(_bbox(piece["bounds"]) for piece in pieces)
            if recorded not in ([saved_bounds], sorted(checks)):
                continue
            cached = []
            for piece in pieces:
                url = allowed[piece["endpoint"]]
                host = urlsplit(url).hostname
                box = _bbox(piece["bounds"])
                name = piece["file"]
                expected = {_cache_file(cache_dir, "roads", url + "\n" + _overpass_query(box, seconds, land)).name
                            for seconds in (12, 32) for land in (True,False)}
                if name not in expected:
                    break
                network = _load_cache(index.parent / "roads" / name, MAX_OVERPASS_BYTES,
                                      lambda data: _parse_road_piece(data, host, box, progress), progress)
                if network is None:
                    break
                cached.append(network)
            if len(cached) == len(pieces):
                return _merge_networks(cached, bounds)
        except (KeyError, ValueError, TypeError):
            continue
    return None


def _merge_networks(networks, bounds):
    hosts = list(dict.fromkeys(net.provenance["provider"] for net in networks))
    source = f"OpenStreetMap · Overpass ({', '.join(hosts)}) · {OSM_ATTRIBUTION}"
    nodes, ways, places, restrictions = {}, {}, {}, {}
    scenery = {}
    for network in networks:
        nodes.update(network.nodes)
        scenery.update((w.id,w) for w in network.scenery)
        ways.update((way.id, way) for way in network.ways)
        places.update((place, None) for place in network.places)
        restrictions.update((rule, None) for rule in network.restrictions)
    if not ways:
        raise ValueError("该 OSM 数据没有可建模的道路，请扩大所选区域或导入包含道路的文件。")
    provenance = {"kind": "overpass", "providers": hosts, "bounds_wgs84": list(bounds),
                  "tiles": [net.provenance for net in networks], "attribution": OSM_ATTRIBUTION}
    return RoadNetwork(nodes, tuple(ways.values()), source, tuple(places),
                       tuple(restrictions), provenance, tuple(scenery.values()))


def fetch_network(bounds, cache_dir: str | Path, endpoint: str | None = None, *, progress=None) -> RoadNetwork:
    """Reuse complete OSM coverage or fetch bounded tiles with a public mirror for transient failures."""
    bounds = _bbox(bounds)
    east_asia = 10 <= bounds[0] < bounds[2] <= 54 and 70 <= bounds[1] < bounds[3] <= 150
    providers = ((_endpoint(endpoint),) if endpoint else
                 (DEFAULT_OVERPASS, ASIA_OVERPASS, MIRROR_OVERPASS) if east_asia else
                 (DEFAULT_OVERPASS, MIRROR_OVERPASS))
    public = not endpoint or endpoint in _PUBLIC_OVERPASS
    boxes = _public_boxes(bounds) if public else (bounds,)
    update(progress, 0, "检查 OSM 路网缓存")
    cached = _covering_network(bounds, providers, cache_dir, progress)
    if cached is not None:
        update(progress, 100, "已复用涵盖所选范围的 OSM 路网")
        return cached

    networks, pieces = [], []
    if len(boxes) > 1:
        original = next((found for url in providers
                         if (found := _cached_piece(url, bounds, cache_dir, progress)) is not None), None)
        if original is not None:
            network, piece = original
            networks.append(network)
            pieces.append(piece)
            boxes = ()
    preferred = providers
    deadline = time.monotonic() + (44 if public else 25)
    for index, box in enumerate(boxes):
        checkpoint(progress)
        cached = next((seen for url in preferred
                       if (seen := _cached_piece(url, box, cache_dir, progress)) is not None), None)
        if cached is not None:
            network, piece = cached
        else:
            for attempt, url in enumerate(preferred):
                checkpoint(progress)
                host = urlsplit(url).hostname
                update(progress, index * 100 / len(boxes), f"获取 OSM 路网 {index + 1}/{len(boxes)} · {host}")
                query = _overpass_query(box, 12)
                path = _cache_file(cache_dir, "roads", url + "\n" + query)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("选区路网查询已达本次时限。已完成的分块会缓存，可稍后继续。")
                try:
                    data = provider_download(url, "Overpass", MAX_OVERPASS_BYTES, min(14, remaining), cache_dir,
                                             data=urlencode({"data": query}).encode("ascii"), progress=progress)
                    checkpoint(progress)
                    network = _parse_road_piece(data, host, box, progress)
                except ProviderFailure as error:
                    if not error.transient or attempt == len(preferred) - 1:
                        raise
                    continue
                except (json.JSONDecodeError, UnicodeError) as error:
                    if attempt != len(preferred) - 1:
                        continue
                    raise ValueError("Overpass 回包不是可读的路网 JSON。") from error
                _put_cache(path, data)
                piece = {"endpoint": _provider_key(url), "file": path.name, "bounds": box}
                preferred = (url, *(item for item in providers if item != url))
                break
        networks.append(network)
        pieces.append(piece)

    checkpoint(progress)
    network = _merge_networks(networks, bounds)
    key = _cache_file(cache_dir, "coverage", repr((bounds, providers)))
    _put_cache(key, json.dumps({"bounds": bounds, "pieces": pieces}, separators=(",", ":")).encode())
    update(progress, 100, "OSM 路网已就绪")
    return network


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


def _reserve_search(cache: Path, host: str, progress=None) -> None:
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
            checkpoint(progress)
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


def _segments(network: RoadNetwork, progress=None) -> list[_Segment]:
    segments = []
    for index, way in enumerate(network.ways):
        if index % 256 == 0:
            checkpoint(progress)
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


def _projections(query: GeoPoint, nodes: dict[str, GeoPoint], segments: list[_Segment], progress=None):
    east_scale = METRES_PER_DEGREE * max(1e-9, math.cos(math.radians(query.lat)))
    for index, segment in enumerate(segments):
        if index % 512 == 0:
            checkpoint(progress)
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


def _snap(query: GeoPoint, nodes: dict[str, GeoPoint], segments: list[_Segment], progress=None) -> _Snap:
    best = min(_projections(query, nodes, segments, progress), default=None)
    if best is None:
        raise ValueError("这个范围没有可供车辆规划的道路段。")
    return _snap_at(best, nodes, segments)


def _weak_components(segments: list[_Segment], progress=None) -> list[str]:
    neighbors = defaultdict(list)
    for index, segment in enumerate(segments):
        if index % 1024 == 0:
            checkpoint(progress)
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


def _nearby_components(query, nearest, nodes, segments, groups, progress=None) -> list[_Snap]:
    radius = min(MAX_SNAP_METRES, nearest.metres + _SNAP_EXTRA_METRES)
    original_group = groups[nearest.index]
    best = {}
    for projection in _projections(query, nodes, segments, progress):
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


def _graph(segments: list[_Segment], splits: dict[int, list], progress=None) -> dict[str, list[_Edge]]:
    graph = defaultdict(list)
    for index, segment in enumerate(segments):
        if index % 1024 == 0:
            checkpoint(progress)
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
    reached = 0
    prefix = None


def _shortest_path(graph, start: str, finish: str, nodes, restrictions, progress=None, *, waypoints=()) -> RoutePath:
    by_node = defaultdict(list)
    for rule in restrictions:
        by_node[rule.via].append(rule)
    targets = (*waypoints, finish)
    source = (start, None, None, 0)
    serial = count()
    queue = [(0.0, next(serial), source)]
    best = {source: 0.0}
    traces = {}
    furthest = source

    def trace(state):
        path, ways, length = [state[0]], [], best[state]
        while state in traces:
            state, way = traces[state]
            path.append(state[0])
            ways.append(way)
        path.reverse()
        return RoutePath(tuple(path), tuple(nodes[key] for key in path), tuple(reversed(ways)), length)

    processed = 0
    while queue:
        if processed % 256 == 0:
            checkpoint(progress)
        processed += 1
        travel, _, state = heapq.heappop(queue)
        if travel != best[state]:
            continue
        node, prev, before, reached = state
        if reached == len(targets):
            return trace(state)
        if reached > furthest[3]:
            furthest = state
        for edge in graph.get(node, ()):
            if not _can_turn(by_node.get(node, ()), edge, prev, before):
                continue
            stage = reached + (edge.finish == targets[reached])
            neighbor = ((edge.finish, node, edge.way, stage) if edge.finish in by_node else
                        (edge.finish, None, None, stage))
            candidate = travel + edge.length
            if candidate < best.get(neighbor, math.inf):
                best[neighbor] = candidate
                traces[neighbor] = state, edge.way
                heapq.heappush(queue, (candidate, next(serial), neighbor))
    error = _NoRoute("起点至终点未找到可通行的道路。请检查单行、进出权限和所选区域。")
    error.reached, error.prefix = furthest[3], trace(furthest)
    raise error


def _route_at_snaps(network, segments, start_snap, end_snap, progress=None) -> RoutePath:
    nodes = dict(network.nodes)
    splits = defaultdict(list)
    a = _snap_name(start_snap, segments, nodes, splits, "@trackworm-start")
    b = _snap_name(end_snap, segments, nodes, splits, "@trackworm-end")
    if a == b:
        raise _NoRoute("起点与终点吸附到同一道路位置。请拉开两点。")
    return _shortest_path(_graph(segments, splits, progress), a, b, nodes, network.restrictions, progress)


def find_route(network: RoadNetwork, start: GeoPoint, end: GeoPoint, *, progress=None) -> RoutePath:
    """Find a shortest driving path. Route endpoints are the actual snapped positions."""
    segments = _segments(network, progress)
    if not segments:
        raise ValueError("这个范围没有可供车辆规划的连通道路。")
    start_snap, end_snap = (_snap(point, network.nodes, segments, progress) for point in (start, end))
    for name, snap in (("起点", start_snap), ("终点", end_snap)):
        if snap.metres > MAX_SNAP_METRES:
            raise ValueError(f"{name}距最近可行道路 {snap.metres:.0f} 米。请把点设在道路附近。")
    try:
        return _route_at_snaps(network, segments, start_snap, end_snap, progress)
    except _NoRoute:
        groups = _weak_components(segments, progress)
        if groups[start_snap.index] == groups[end_snap.index]:
            raise
        starts = _nearby_components(start, start_snap, network.nodes, segments, groups, progress)
        finishes = _nearby_components(end, end_snap, network.nodes, segments, groups, progress)
        by_group = {groups[snap.index]: snap for snap in finishes}
        pairs = [(left, by_group[groups[left.index]]) for left in starts if groups[left.index] in by_group]
        for left, right in sorted(pairs, key=lambda pair: pair[0].metres + pair[1].metres):
            try:
                return _route_at_snaps(network, segments, left, right, progress)
            except _NoRoute:
                continue
        raise


class RouteLegError(ValueError):
    def __init__(self, message, legs, failed, *, direction=None):
        super().__init__(message)
        self.details = {"legs": legs, "failed_leg": failed + 1}
        if direction:
            self.details["direction"] = direction


def find_guided_route(network: RoadNetwork, anchors, *, progress=None, navigation=False) -> RoutePath:
    """Project ordered markers onto actual edges and retain turn state across restricted junctions."""
    if len(anchors) < 2:
        raise ValueError("请同时选择起点和终点。")
    segments = _segments(network, progress)
    nodes, splits, stops, offsets = dict(network.nodes), defaultdict(list), [], []
    snap_errors = {}
    radius = MAX_SNAP_METRES if navigation else 100
    for i, anchor in enumerate(anchors):
        snap = _snap(anchor, network.nodes, segments, progress) if segments else None
        if snap and snap.metres <= radius:
            stops.append(_snap_name(snap, segments, nodes, splits, f"@guide-{i}"))
            offsets.append(round(snap.metres, 2))
        else:
            label = "起点" if i == 0 else "终点" if i == len(anchors)-1 else f"途经点 {i}"
            snap_errors[i] = (f"{label}距离最近可行道路 {snap.metres:.0f} 米，请移至道路 {radius:g} 米以内。"
                              if snap else "选区内没有可吸附的机动车道路。")
            stops.append(None)
            offsets.append(None)

    graph = _graph(segments, splits, progress)
    restricted = {rule.via for rule in network.restrictions}
    legs = [{"from": i, "to": i + 1, "connected": False, "geometry": []} for i in range(len(stops) - 1)]
    failures = {}
    route_nodes, route_ways, length = [], [], 0.
    i = 0
    while i < len(legs):
        a, b = stops[i:i + 2]
        if a is None or b is None or a == b:
            failures[i] = snap_errors.get(i) or snap_errors.get(i + 1) or "相邻标记吸附到同一位置，请拉开两点。"
            i += 1
            continue
        # At unrestricted stops the incoming edge cannot affect the next leg.
        # Keep all arrival directions in the search when a stop is a restricted junction.
        end = i + 1
        while end < len(legs) and stops[end] in restricted and stops[end+1] not in (None, stops[end]):
            end += 1
        try:
            path = _shortest_path(graph, a, stops[end], nodes, network.restrictions, progress,
                                  waypoints=stops[i+1:end])
            reached = end
        except _NoRoute as error:
            path = error.prefix
            reached = i + error.reached
            failures[reached] = "沿已选机动车路网不连通，请检查单行、转向限制或选区边界。"
        if reached > i:
            route_nodes.extend(path.node_ids[1:] if route_nodes else path.node_ids)
            route_ways.extend(path.way_ids)
            length += path.length_m
            lo = 0
            for leg_index in range(i, reached):
                hi = path.node_ids.index(stops[leg_index+1], lo+1)
                legs[leg_index].update(connected=True, geometry=[[p.lat, p.lon] for p in path.points[lo:hi+1]])
                lo = hi
        i = reached + (reached in failures)
    if failures:
        first = min(failures)
        raise RouteLegError(f"第 {first+1} 段：{failures[first]}", legs, first)
    return RoutePath(tuple(route_nodes), tuple(nodes[k] for k in route_nodes), tuple(route_ways), length,
                     {"provider": "local-osm-navigation" if navigation else "local-osm-guided",
                      "waypoint_snap_distances_m": offsets,
                      "ordered_snaps_wgs84": [[nodes[k].lat, nodes[k].lon] for k in stops]})
