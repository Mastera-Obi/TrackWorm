"""Optional user-triggered place search through the Photon OSM API."""

import json
from pathlib import Path
from threading import Lock
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..backend.osm import (
    MAX_SEARCH_BYTES, OSM_ATTRIBUTION, Place,
    _cache_file, _download, _endpoint, _load_cache, _put_cache, _reserve_search,
)
from ..route import GeoPoint
from .jobs import RequestError


PHOTON_URL = "https://photon.komoot.io/api/"


def _places(payload, limit):
    document = json.loads(payload)
    if not isinstance(document, dict) or not isinstance(document.get("features"), list):
        raise ValueError("Photon 回包缺少地点结果。")
    places = []
    for feature in document["features"][:limit]:
        if not isinstance(feature, dict):
            continue
        geometry, properties = feature.get("geometry"), feature.get("properties")
        if not isinstance(geometry, dict) or geometry.get("type") != "Point" or not isinstance(properties, dict):
            continue
        coordinates = geometry.get("coordinates")
        if not isinstance(coordinates, list) or len(coordinates) < 2:
            continue
        try:
            point = GeoPoint(float(coordinates[1]), float(coordinates[0]))
        except (TypeError, ValueError, OverflowError):
            continue
        if not -85 < point.lat < 85:
            continue
        labels = (properties.get(key) for key in ("name", "street", "district", "city", "state", "country"))
        name = " · ".join(dict.fromkeys(item.strip() for item in labels if isinstance(item, str) and item.strip()))
        if name:
            places.append(Place(name[:250], point, f"Photon · {OSM_ATTRIBUTION}"))
    return places


class Photon:
    def __init__(self, cache: Path, setting: str = ""):
        self.cache = cache
        setting = setting.strip()
        self.enabled = setting.casefold() != "off"
        self.endpoint = urlsplit(_endpoint(setting or PHOTON_URL)) if self.enabled else None
        self._active = Lock()

    def search(self, query: str, limit: int) -> list[Place]:
        if not self.enabled:
            return []
        base = self.endpoint
        query = unicodedata.normalize("NFKC", query).strip()
        params = dict(parse_qsl(base.query))
        params.update({"q": query, "limit": str(limit)})
        endpoint = urlunsplit((base.scheme, base.netloc, base.path.rstrip("/") + "/" if base.path.rstrip("/")
                               else "/api/", urlencode(params), ""))
        cache = _cache_file(self.cache, "photon", endpoint)

        def parse(data):
            return _places(data, limit)

        cached = _load_cache(cache, MAX_SEARCH_BYTES, parse)
        if cached is not None:
            return cached
        if not self._active.acquire(blocking=False):
            raise RequestError(429, "另一项地点搜索正在运行，请稍后查询。")
        try:
            _reserve_search(cache, base.hostname)
            cached = _load_cache(cache, MAX_SEARCH_BYTES, parse)
            if cached is not None:
                return cached
            data = _download(endpoint, "Photon 地点服务", MAX_SEARCH_BYTES, timeout=8)
            result = parse(data)
            _put_cache(cache, data)
            return result
        except (ValueError, OSError) as error:
            raise RequestError(503, "联网地点搜索暂时不可用。仍可使用本地地名或坐标。") from error
        finally:
            self._active.release()
