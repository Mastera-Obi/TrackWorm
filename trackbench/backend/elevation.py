"""Local HGT and remote Terrarium digital elevation sources."""

from __future__ import annotations

from array import array
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from http.client import HTTPException
import math
from pathlib import Path
import struct
from string import Formatter
import tempfile
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zlib

from .. import VERSION
from ..route import load_height_tiles
from .progress import checkpoint, network_wait, update


DEFAULT_ENDPOINT = "https://elevation-tiles-prod.s3.amazonaws.com/terrarium/{z}/{x}/{y}.png"
DATASET_URL = "https://registry.opendata.aws/terrain-tiles/"
ATTRIBUTION_URL = "https://github.com/tilezen/joerd/blob/master/docs/attribution.md"
DATA_SOURCES_URL = "https://github.com/tilezen/joerd/blob/master/docs/data-sources.md"
SIDE = 256
MAX_LATITUDE = math.degrees(math.atan(math.sinh(math.pi)))
MAX_PNG_BYTES = 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

TileKey = tuple[int, int, int]
Bounds = tuple[float, float, float, float]


class ElevationError(ValueError):
    """The elevation request or source data could not be used."""


@dataclass(frozen=True)
class ElevationSource:
    source: str
    provenance: dict
    _sample: Callable[[float, float], float | None] = field(repr=False)

    def height(self, lat: float, lon: float) -> float | None:
        """Return the elevation in meters, or None when no sample is available."""
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None
        return self._sample(lat, lon)


def load_local_elevation(paths: Iterable[str | Path]) -> ElevationSource:
    """Load user-provided 1° HGT tiles using the existing route elevation reader."""
    paths = tuple(Path(path) for path in paths)
    if not paths:
        raise ElevationError("请至少提供一个 HGT 高程文件")
    try:
        tiles = load_height_tiles(paths)
    except (OSError, ValueError) as error:
        raise ElevationError(f"无法读取本地 HGT 高程文件：{error}") from error

    def sample(lat: float, lon: float) -> float | None:
        for tile in tiles:
            value = tile.sample(lat, lon)
            if value is not None:
                return value
        return None

    return ElevationSource(
        "本地 HGT",
        {
            "format": "hgt",
            "elevation_units": "m",
            "attribution": "HGT files supplied by the user. See the original data provider for attribution.",
            "tiles": [
                {"name": path.name, "south": tile.south, "west": tile.west,
                 "samples_per_side": tile.side, "sha256": sha256(tile.data).hexdigest()}
                for path, tile in zip(paths, tiles)
            ],
        },
        sample,
    )


def _pixel_position(lat: float, lon: float, world: int) -> tuple[float, float]:
    # Raster values are located at pixel centers, a half pixel from tile edges.
    x = (lon + 180) / 360 * world - 0.5
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) * world / 2 - 0.5
    return x, max(0.0, min(world - 1, y))


def _plan_tiles(bounds: Bounds, max_tiles: int, max_zoom: int, footprint=None) -> tuple[int, list[TileKey]]:
    try:
        south, west, north, east = bounds
        valid = (-MAX_LATITUDE <= south <= north <= MAX_LATITUDE
                 and -180 <= west <= 180 and -180 <= east <= 180)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ElevationError("高程范围应为 WGS84 (南, 西, 北, 东)，纬度须在 ±85.05112878° 内")
    if east < west:
        east += 360
    if footprint is not None:
        from shapely.geometry import box
        from shapely.prepared import prep
        inside = prep(footprint)
        parents = [(0, 0, 0)]
        for zoom in range(1, max_zoom + 1):
            columns = 2**zoom
            def latitude(tile_y):
                return math.degrees(math.atan(math.sinh(math.pi * (1-2*tile_y/columns))))
            next_keys = []
            for _, px, py in parents:
                for x in (2*px, 2*px+1):
                    for y in (2*py, 2*py+1):
                        # Half-pixel interpolation can cross a tile boundary.
                        margin = 1/SIDE
                        west_tile = (x-margin)/columns*360-180
                        east_tile = (x+1+margin)/columns*360-180
                        s, n = latitude(y+1+margin), latitude(y-margin)
                        offsets = [0]
                        if x == 0 and east > 179:
                            offsets.append(360)
                        if x == columns-1 and west < -179:
                            offsets.append(-360)
                        if any(inside.intersects(box(west_tile+d, s, east_tile+d, n)) for d in offsets):
                            next_keys.append((zoom,x,y))
            if not next_keys or len(next_keys) > max_tiles:
                break
            parents = next_keys
        return parents[0][0], sorted(parents)

    for zoom in range(max_zoom, -1, -1):
        columns = 2 ** zoom
        left, top = _pixel_position(north, west, columns * SIDE)
        right, bottom = _pixel_position(south, east, columns * SIDE)
        first_x, last_x = math.floor(left) // SIDE, math.ceil(right) // SIDE
        first_y, last_y = math.floor(top) // SIDE, math.ceil(bottom) // SIDE
        x_count = min(columns, last_x - first_x + 1)
        if x_count * (last_y - first_y + 1) <= max_tiles:
            return zoom, [
                (zoom, x % columns, y)
                for y in range(first_y, last_y + 1)
                for x in range(first_x, first_x + x_count)
            ]

    raise ElevationError("高程范围超出瓦片预算")


def _paeth(left: int, up: int, diagonal: int) -> int:
    estimate = left + up - diagonal
    left_distance, up_distance, diagonal_distance = (
        abs(estimate - left), abs(estimate - up), abs(estimate - diagonal)
    )
    if left_distance <= up_distance and left_distance <= diagonal_distance:
        return left
    return up if up_distance <= diagonal_distance else diagonal


def _decode_tile(png: bytes) -> array:
    if len(png) > MAX_PNG_BYTES or not png.startswith(PNG_SIGNATURE):
        raise ElevationError("瓦片不是有效的 Terrarium PNG")

    cursor = len(PNG_SIGNATURE)
    channels = 0
    transparent_rgb = None
    compressed = bytearray()
    ended = False
    while cursor + 12 <= len(png):
        length, tag = struct.unpack_from(">I4s", png, cursor)
        expected_crc_at = cursor + 8 + length
        if expected_crc_at + 4 > len(png):
            raise ElevationError("PNG 数据块被截断")
        payload = png[cursor + 8:expected_crc_at]
        expected_crc, = struct.unpack_from(">I", png, expected_crc_at)
        if zlib.crc32(tag + payload) != expected_crc:
            raise ElevationError("PNG 数据块 CRC 校验失败")
        if not channels and tag != b"IHDR":
            raise ElevationError("PNG 缺少首部")
        if tag == b"IHDR":
            if cursor != len(PNG_SIGNATURE) or length != 13:
                raise ElevationError("PNG 首部不完整或重复")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            if ((width, height, depth) != (SIDE, SIDE, 8) or color not in (2, 6)
                    or (compression, filtering, interlace) != (0, 0, 0)):
                raise ElevationError("Terrarium 瓦片需要 256×256 的非交错 RGB/RGBA PNG")
            channels = 3 if color == 2 else 4
        elif tag == b"tRNS":
            if channels != 3 or length != 6 or transparent_rgb is not None or compressed:
                raise ElevationError("PNG 透明度数据块无效")
            transparent_rgb = struct.unpack(">3H", payload)
            if max(transparent_rgb) > 255:
                raise ElevationError("PNG 透明度通道超出字节范围")
        elif tag == b"IDAT":
            compressed.extend(payload)
        elif tag == b"IEND":
            ended = length == 0 and expected_crc_at + 4 == len(png)
            break
        elif tag != b"PLTE" and not tag[0] & 0x20:
            raise ElevationError("PNG 包含不支持的关键数据块")
        cursor = expected_crc_at + 4

    if not ended or not compressed:
        raise ElevationError("PNG 像素数据未完整结束")

    stride = SIDE * channels
    expected_size = SIDE * (stride + 1)
    decompressor = zlib.decompressobj()
    try:
        data = decompressor.decompress(compressed, expected_size + 1)
    except zlib.error as error:
        raise ElevationError("PNG 像素压缩流无效") from error
    if len(data) != expected_size or not decompressor.eof or decompressor.unused_data:
        raise ElevationError("PNG 像素数据长度不正确")

    result = array("f")
    previous = bytes(stride)
    for start in range(0, len(data), stride + 1):
        method = data[start]
        row = bytearray(data[start + 1:start + stride + 1])
        if not 0 <= method <= 4:
            raise ElevationError("PNG 像素行使用了不支持的过滤器")
        if method:
            for index, value in enumerate(row):
                left = row[index - channels] if index >= channels else 0
                up = previous[index]
                if method == 1:
                    predictor = left
                elif method == 2:
                    predictor = up
                elif method == 3:
                    predictor = (left + up) // 2
                else:
                    diagonal = previous[index - channels] if index >= channels else 0
                    predictor = _paeth(left, up, diagonal)
                row[index] = (value + predictor) & 255
        for index in range(0, stride, channels):
            red, green, blue = row[index:index + 3]
            if ((channels == 4 and row[index + 3] == 0)
                    or (red, green, blue) == transparent_rgb):
                result.append(math.nan)
            else:
                result.append(red * 256 + green + blue / 256 - 32768)
        previous = row
    return result


def _endpoint_host(endpoint: str) -> str:
    try:
        placeholders = [
            (name, specifier, conversion)
            for _, name, specifier, conversion in Formatter().parse(endpoint)
            if name is not None
        ]
        if set(placeholders) != {(name, "", None) for name in ("z", "x", "y")}:
            raise ValueError
        parsed = urlsplit(endpoint.format(z=0, x=0, y=0))
        if parsed.scheme in {"https", "http"} and parsed.hostname and parsed.username is None:
            return parsed.hostname
    except (TypeError, ValueError):
        pass
    raise ElevationError("高程瓦片地址须为带有 {z}、{x}、{y} 的 HTTP/HTTPS 模板")


def _cached_tile(path):
    with path.open("rb") as file:
        png = file.read(MAX_PNG_BYTES + 1)
    return _decode_tile(png), sha256(png).hexdigest()


def _load_cached_tile(cache_dir: Path, endpoint: str, key: TileKey, progress=None) -> tuple[array, str]:
    checkpoint(progress)
    zoom, x, y = key
    path = cache_dir / str(zoom) / str(x) / f"{y}.png"
    try:
        return _cached_tile(path)
    except (ElevationError, OSError):
        pass

    try:
        request = Request(
            endpoint.format(z=zoom, x=x, y=y),
            headers={"User-Agent": f"TrackWorm/{VERSION} (Terrarium DEM)", "Accept": "image/png"},
        )

        def download():
            for attempt in range(2):
                try:
                    with urlopen(request, timeout=12) as response:
                        return response.read(MAX_PNG_BYTES + 1)
                except (OSError, HTTPException) as exc:
                    if attempt or (isinstance(exc,HTTPError) and exc.code not in (408,500,502,503,504)):
                        raise
                    checkpoint(progress)
                    sleep(.35)
                    checkpoint(progress)

        png = network_wait(download, progress)
        tile = _decode_tile(png)
    except (OSError, HTTPException, ValueError) as error:
        detail = f"HTTP {error.code}" if isinstance(error,HTTPError) else (
            str(error) if isinstance(error, ElevationError) else type(error).__name__)
        raise ElevationError(f"无法读取高程瓦片 {zoom}/{x}/{y}（{detail}）") from error

    temporary_path = None
    try:
        checkpoint(progress)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary_path = Path(file.name)
            file.write(png)
        checkpoint(progress)
        temporary_path.replace(path)
    except OSError as error:
        raise ElevationError(f"无法缓存高程瓦片 {zoom}/{x}/{y}") from error
    finally:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)
    return tile, sha256(png).hexdigest()


def _mapzen_repairs(tiles, zoom, progress=None):
    """Fill narrow DEM spikes only with nearby, opposing evidence on two axes."""
    if zoom < 13:
        return {}, 0
    world = (2 ** zoom) * SIDE

    def pixel(col, row):
        col %= world
        values = tiles.get((zoom, col // SIDE, row // SIDE))
        return None if values is None else values[(row % SIDE) * SIDE + col % SIDE]

    def support(col, row, dx, dy, threshold):
        for offset in range(1, 7):
            height = pixel(col + offset * dx, row + offset * dy)
            if height is not None and math.isfinite(height) and height >= threshold:
                return offset, height
        return None

    def estimate(col, row, height, jump):
        threshold = max(-450, height + jump)
        choices = []
        for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
            left = support(col, row, -dx, -dy, threshold)
            right = support(col, row, dx, dy, threshold)
            if left is None or right is None or abs(left[1] - right[1]) > 85:
                continue
            span = left[0] + right[0]
            choices.append((span, (right[0] * left[1] + left[0] * right[1]) / span))
        for _, value in sorted(choices):
            if sum(abs(value - other) <= 70 for _, other in choices) >= 2:
                return value
        return None

    repaired = {}
    for (_, x, y), values in tiles.items():
        checkpoint(progress)
        if not any(height > 0 for height in values):
            continue
        for index, height in enumerate(values):
            if index % 4096 == 0:
                checkpoint(progress)
            if not height < -80:
                continue
            col, row = x * SIDE + index % SIDE, y * SIDE + index // SIDE
            estimated = estimate(col, row, height, 180)
            if estimated is not None:
                repaired[col, row] = estimated
    count = len(repaired)
    fringe = {((col + dx) % world, row + dy)
              for col, row in repaired for dx in range(-2, 3) for dy in range(-2, 3)}
    for index, (col, row) in enumerate(fringe - repaired.keys()):
        if index % 256 == 0:
            checkpoint(progress)
        height = pixel(col, row)
        if height is None or not math.isfinite(height):
            continue
        estimated = estimate(col, row, height, 95)
        if estimated is not None:
            repaired[col, row] = estimated
    return repaired, count


def fetch_elevation(
    bounds: Bounds,
    cache_dir: str | Path,
    *,
    max_tiles: int = 24,
    max_zoom: int = 15,
    endpoint: str | None = None,
    progress=None,
    footprint=None,
) -> ElevationSource:
    """Fetch a bounded DEM for (south, west, north, east) in WGS84.

    Select the highest zoom whose tile count includes every bilinear neighbor.
    A west bound greater than the east bound wraps across the antimeridian.
    """
    if type(max_tiles) is not int or not 1 <= max_tiles <= 128:
        raise ElevationError("高程瓦片预算须为 1 到 128 的整数")
    if type(max_zoom) is not int or not 0 <= max_zoom <= 15:
        raise ElevationError("高程瓦片缩放上限须为 0 到 15 的整数")
    endpoint = DEFAULT_ENDPOINT if endpoint is None else endpoint
    host = _endpoint_host(endpoint)
    zoom, keys = _plan_tiles(bounds, max_tiles, max_zoom, footprint)
    namespace = sha256(endpoint.encode("utf-8")).hexdigest()[:16]
    tile_dir = Path(cache_dir) / "terrarium" / namespace

    def load(key: TileKey) -> tuple[array, str]:
        return _load_cached_tile(tile_dir, endpoint, key, progress)

    update(progress, 0, f"正在读取 DEM 高程瓦片 0/{len(keys)}")
    requested_zoom = zoom
    try:
        with ThreadPoolExecutor(max_workers=min(4, len(keys))) as pool:
            futures = {pool.submit(load, key): index for index, key in enumerate(keys)}
            loaded = [None] * len(keys)
            for done, future in enumerate(as_completed(futures), 1):
                loaded[futures[future]] = future.result()
                update(progress, 100 * done / len(keys), f"已读取 DEM 高程瓦片 {done}/{len(keys)}")
    except ElevationError:
        # Only reuse a complete, verified set at one resolution. Missing cells never become zero elevation.
        for level in range(zoom-1,-1,-1):
            checkpoint(progress)
            lower, columns = _plan_tiles(bounds,max_tiles,level,footprint)
            paths = [tile_dir / str(z) / str(x) / f"{y}.png" for z,x,y in columns]
            if not all(path.is_file() for path in paths):
                continue
            try:
                loaded = [_cached_tile(path) for path in paths]
            except (ElevationError, OSError):
                continue
            zoom, keys = lower, columns
            update(progress,100,f"高程服务暂不可用，已读取完整本地缓存 z{zoom}")
            break
        else:
            raise

    tiles = {key: tile for key, (tile, _) in zip(keys, loaded)}
    columns = 2 ** zoom
    is_mapzen = endpoint == DEFAULT_ENDPOINT
    repaired, spikes = _mapzen_repairs(tiles, zoom, progress) if is_mapzen else ({}, 0)

    def sample(lat: float, lon: float) -> float | None:
        if abs(lat) > MAX_LATITUDE:
            return None
        world = columns * SIDE
        x, y = _pixel_position(lat, lon, world)
        left, top = math.floor(x), math.floor(y)
        dx, dy = x - left, y - top
        height = 0.0
        for col, row, weight in (
            (left, top, (1 - dx) * (1 - dy)),
            (left + 1, top, dx * (1 - dy)),
            (left, top + 1, (1 - dx) * dy),
            (left + 1, top + 1, dx * dy),
        ):
            if not weight:
                continue
            tile = tiles.get((zoom, (col % world) // SIDE, row // SIDE))
            if tile is None:
                return None
            value = repaired.get((col % world, row), tile[(row % SIDE) * SIDE + col % SIDE])
            if math.isnan(value):
                return None
            height += weight * value
        return height

    source = "Mapzen Terrain Tiles (AWS Open Data)" if is_mapzen else f"Terrarium DEM ({host})"
    provenance = {
        "format": "terrarium",
        "elevation_units": "m",
        "projection": "EPSG:3857",
        "endpoint_host": host,
        "zoom": zoom,
        "bounds_wgs84": list(bounds),
        "tiles": [
            {"z": z, "x": x, "y": y, "sha256": digest}
            for (z, x, y), (_, digest) in zip(keys, loaded)
        ],
    }
    if footprint is not None:
        provenance["tile_coverage"] = "selection"
    if zoom != requested_zoom:
        provenance.update(requested_zoom=requested_zoom, resolution_source="complete_cached_fallback")
        source += f" · 本地缓存 z{zoom}"
    if is_mapzen:
        provenance.update(
            dataset_url=DATASET_URL,
            data_sources_url=DATA_SOURCES_URL,
            attribution_url=ATTRIBUTION_URL,
            attribution=(
                "Mapzen Terrain Tiles. Global SRTM and GMTED2010 data courtesy of the U.S. Geological "
                "Survey and ETOPO1 data from NOAA. See the attribution link for regional credits."
            ),
        )
    if repaired:
        source += " · 局部异常高程已插补"
        provenance["elevation_repair"] = {
            "method": "Interpolation between nearby opposing samples on two agreeing transects",
            "spike_pixels": spikes,
            "fringe_pixels": len(repaired) - spikes,
            "raw_tiles_preserved": True,
        }
    return ElevationSource(source, provenance, sample)
