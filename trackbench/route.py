"""Read independent route files and local SRTM height tiles."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import json
import math
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET


METRES_PER_DEGREE = math.pi * 6_371_008.8 / 180.0
DEMO_SOURCE = "原创内置环线"


@dataclass(frozen=True)
class GeoPoint:
    lat: float
    lon: float
    elevation: float | None = None

    def __post_init__(self):
        if not math.isfinite(self.lat) or not -90 <= self.lat <= 90:
            raise ValueError("纬度必须介于 -90 和 90°。")
        if not math.isfinite(self.lon) or not -180 <= self.lon <= 180:
            raise ValueError("经度必须介于 -180 和 180°。")
        if self.elevation is not None and not math.isfinite(self.elevation):
            raise ValueError("高程必须是有限数值。")


@dataclass(frozen=True)
class Route:
    name: str
    points: tuple[GeoPoint, ...]
    source: str


def longitude_delta(first: float, second: float) -> float:
    """Return the shortest signed longitude step, in degrees."""
    return (second - first + 180.0) % 360.0 - 180.0


def distance(first: GeoPoint, second: GeoPoint) -> float:
    middle_latitude = math.radians((first.lat + second.lat) / 2)
    east = longitude_delta(first.lon, second.lon) * math.cos(middle_latitude)
    return METRES_PER_DEGREE * math.hypot(east, second.lat - first.lat)


def looks_closed(route: Route) -> bool:
    return len(route.points) >= 4 and distance(route.points[0], route.points[-1]) <= 5.0


def _value(value) -> float | None:
    return None if value is None or value == "" else float(value)


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _text(element: ET.Element, name: str) -> str | None:
    return next(
        (child.text.strip() for child in element
         if _tag(child) == name and child.text and child.text.strip()),
        None,
    )


def _xml(content: bytes) -> ET.Element:
    if re.search(rb"<!\s*(?:doctype|entity)\b", content.replace(b"\0", b""), re.IGNORECASE):
        raise ValueError("路线文件不得包含 DTD 或实体声明。")
    return ET.fromstring(content)


def _gpx(content: bytes):
    root = _xml(content)
    if _tag(root) != "gpx":
        raise ValueError("文件的根节点不是 GPX。")
    for item in root:
        kind = _tag(item)
        if kind == "trk":
            groups = (child for child in item if _tag(child) == "trkseg")
            point_tag = "trkpt"
        elif kind == "rte":
            groups = (item,)
            point_tag = "rtept"
        else:
            continue
        for group in groups:
            yield _text(item, "name"), tuple(
                GeoPoint(float(point.attrib["lat"]), float(point.attrib["lon"]),
                         _value(_text(point, "ele")))
                for point in group if _tag(point) == point_tag
            )


def _kml(content: bytes):
    root = _xml(content)
    if _tag(root) != "kml":
        raise ValueError("文件的根节点不是 KML。")
    for placemark in (element for element in root.iter() if _tag(element) == "Placemark"):
        for line in placemark.iter():
            kind = _tag(line)
            if kind not in {"LineString", "Track"}:
                continue
            if kind == "LineString":
                tuples = (token.split(",") for token in (_text(line, "coordinates") or "").split())
            else:
                tuples = (child.text.split() for child in line
                          if _tag(child) == "coord" and child.text)
            absolute = _text(line, "altitudeMode") == "absolute"
            yield _text(placemark, "name"), tuple(
                GeoPoint(float(parts[1]), float(parts[0]),
                         _value(parts[2]) if absolute and len(parts) > 2 else None)
                for parts in tuples
            )


def _geojson(content: bytes):
    def walk(item: dict, name: str | None = None):
        if not isinstance(item, dict):
            raise ValueError("GeoJSON 几何对象无效。")
        kind = item.get("type")
        if kind == "FeatureCollection":
            for feature in item.get("features", ()):
                yield from walk(feature, name)
        elif kind == "Feature" and item.get("geometry") is not None:
            feature_name = (item.get("properties") or {}).get("name")
            yield from walk(item["geometry"], feature_name if isinstance(feature_name, str) else name)
        elif kind == "GeometryCollection":
            for geometry in item.get("geometries", ()):
                yield from walk(geometry, name)
        elif kind in {"LineString", "MultiLineString"}:
            coordinates = item["coordinates"]
            groups = [coordinates] if kind == "LineString" else coordinates
            for group in groups:
                yield name, tuple(
                    GeoPoint(float(point[1]), float(point[0]),
                             _value(point[2]) if len(point) > 2 else None)
                    for point in group
                )

    yield from walk(json.loads(content.decode("utf-8-sig")))


def _csv(content: bytes):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
    columns = {column.strip().lower(): column for column in reader.fieldnames or ()}
    lat = next((columns[key] for key in ("lat", "latitude", "纬度") if key in columns), None)
    lon = next((columns[key] for key in ("lon", "lng", "longitude", "经度") if key in columns), None)
    elevation = next((columns[key] for key in ("elevation", "alt", "ele", "height", "海拔", "高程")
                      if key in columns), None)
    if lat is None or lon is None:
        raise ValueError("CSV 需要 lat 和 lon 列。")
    yield None, tuple(
        GeoPoint(float(row[lat]), float(row[lon]), _value(row.get(elevation)))
        for row in reader
    )


def _compact(points: tuple[GeoPoint, ...]) -> tuple[GeoPoint, ...]:
    result = []
    for point in points:
        if not result or distance(result[-1], point) >= 0.02:
            result.append(point)
        elif result[-1].elevation is None and point.elevation is not None:
            result[-1] = point
    return tuple(result)


def load_route(path: str | Path) -> Route:
    """Read the longest contiguous route without joining independent segments."""
    path = Path(path)
    readers = {
        ".gpx": ("GPX", _gpx),
        ".kml": ("KML", _kml),
        ".geojson": ("GeoJSON", _geojson),
        ".json": ("GeoJSON", _geojson),
        ".csv": ("CSV", _csv),
    }
    kind = readers.get(path.suffix.lower())
    if kind is None:
        raise ValueError("请选择 GPX、KML、GeoJSON 或 CSV 路线。")
    label, read = kind
    candidates = []
    try:
        for name, points in read(path.read_bytes()):
            points = _compact(points)
            length = sum(distance(a, b) for a, b in zip(points, points[1:]))
            if length >= 1.0:
                candidates.append((length, name, points))
    except (ET.ParseError, csv.Error, ValueError, TypeError, AttributeError, KeyError, IndexError) as error:
        raise ValueError(f"{label} 路线读取失败：{error}") from error
    if not candidates:
        raise ValueError(f"{label} 文件中没有至少 1 米的连续线路。")
    _, name, points = max(candidates, key=lambda item: item[0])
    source = f"{label} · {path.name}"
    if len(candidates) > 1:
        source += f" · 已选 {len(candidates)} 段中最长的一段"
    return Route(name or path.stem, points, source)


def demo_route() -> Route:
    """An invented rolling loop, expressed as latitude/longitude for the normal pipeline."""
    latitude, longitude = 34.0, 109.0
    longitude_scale = METRES_PER_DEGREE * math.cos(math.radians(latitude))
    points = []
    for index in range(132):
        angle = math.tau * index / 132 - math.pi / 2
        east = 165 * math.cos(angle) + 15 * math.cos(2 * angle) - 4 * math.sin(3 * angle)
        south = 94 * math.sin(angle) + 11 * math.cos(2 * angle) + 9 * math.sin(3 * angle)
        elevation = 48 + 4 * math.sin(angle) + 3 * math.cos(2 * angle) + 0.9 * math.sin(3 * angle)
        points.append(GeoPoint(latitude - south / METRES_PER_DEGREE,
                               longitude + east / longitude_scale, elevation))
    points.append(points[0])
    return Route("青岬环道", tuple(points), DEMO_SOURCE)


@dataclass(frozen=True)
class HeightTile:
    south: int
    west: int
    side: int
    data: bytes

    def sample(self, latitude: float, longitude: float) -> float | None:
        step = longitude_delta(self.west, longitude)
        latitude_step = latitude - self.south
        if not -1e-9 <= latitude_step <= 1 + 1e-9 or not -1e-9 <= step <= 1 + 1e-9:
            return None
        last = self.side - 1
        x = last * max(0.0, min(1.0, step))
        y = last * max(0.0, min(1.0, 1 - latitude_step))
        col, row = min(int(x), last - 1), min(int(y), last - 1)
        east, south = x - col, y - row
        weighted_height = total_weight = 0.0
        for dx, dy, weight in (
            (0, 0, (1 - east) * (1 - south)), (1, 0, east * (1 - south)),
            (0, 1, (1 - east) * south), (1, 1, east * south),
        ):
            position = 2 * ((row + dy) * self.side + col + dx)
            sample, = struct.unpack_from(">h", self.data, position)
            if sample != -32768:
                weighted_height += weight * sample
                total_weight += weight
        return weighted_height / total_weight if total_weight else None


def load_height_tiles(paths) -> tuple[HeightTile, ...]:
    tiles = []
    for value in paths:
        path = Path(value)
        match = re.fullmatch(r"([NS])(\d{2})([EW])(\d{3})\.hgt", path.name, re.IGNORECASE)
        if match is None:
            raise ValueError(f"HGT 文件名缺少经纬度，例如 N34E109.hgt：{path.name}")
        north, latitude, east, longitude = match.groups()
        south = int(latitude) * (-1 if north.upper() == "S" else 1)
        west = int(longitude) * (-1 if east.upper() == "W" else 1)
        if not -90 <= south < 90 or not -180 <= west < 180:
            raise ValueError(f"HGT 瓦片坐标超出范围：{path.name}")
        side = {2 * 1201 ** 2: 1201, 2 * 3601 ** 2: 3601}.get(path.stat().st_size)
        if side is None:
            raise ValueError(f"HGT 大小不正确，需要 1201×1201 或 3601×3601 采样：{path.name}")
        tiles.append(HeightTile(south, west, side, path.read_bytes()))
    return tuple(tiles)
