"""Map selection, model generation and local conversion with data provenance."""

from dataclasses import asdict, dataclass, replace
from functools import cached_property
from hashlib import sha256
from itertools import chain
import json
from math import isfinite
import os
from pathlib import Path

from ..route import GeoPoint, distance
from . import build_view
from .elevation import fetch_elevation, load_local_elevation
from .geography import Bounds
from .online_route import DEFAULT_OSRM, plan_online
from .osm import OSM_ATTRIBUTION, Place, ProviderFailure, fetch_network, find_route, load_network, search_places
from .products import FORMATS, export_products, load_project
from .progress import checkpoint, section, update
from .scene import SceneSettings, build_scene


MODES = ("route", "roundtrip", "area", "terrain")


def default_cache():
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / "TrackWorkbench" / "cache" if local else Path.home() / ".cache" / "trackworkbench"


def coordinates(value):
    if isinstance(value, str):
        if "," not in value:
            return None
        first, rest = value.split(",", 1)
        try:
            value = (float(first), float(rest))
        except ValueError:
            return None
    if isinstance(value, (tuple, list)) and len(value) == 2 and all(type(item) in (int, float) for item in value):
        lat, lon = value
        if -85 < lat < 85 and -180 <= lon <= 180:
            return GeoPoint(lat, lon)
    raise ValueError("地点坐标须为 WGS 84 纬度、经度。")


def area_bounds(value):
    if isinstance(value, Bounds):
        return value
    if isinstance(value, str):
        try:
            value = tuple(float(part.strip()) for part in value.split(","))
        except ValueError as error:
            raise ValueError("请输入南、西、北、东四个边界坐标。") from error
    if isinstance(value, (tuple, list)) and len(value) == 4 and all(type(item) in (int, float) for item in value):
        return Bounds(*value)
    raise ValueError("请输入南、西、北、东四个边界坐标。")


def contains(bounds, point):
    return bounds.south <= point.lat <= bounds.north and bounds.west <= point.lon <= bounds.east


def place_record(place):
    return {"name": place.name, "lat": place.point.lat, "lon": place.point.lon, "source": place.source}


def route_record(route, requested_from, requested_to, direction):
    feature = {
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[point.lon, point.lat] for point in route.points]},
        "properties": {
            "direction": direction, "length_m": round(route.length_m, 2),
            "from": place_record(requested_from), "to": place_record(requested_to),
            "snapped_from_m": round(distance(requested_from.point, route.points[0]), 2),
            "snapped_to_m": round(distance(requested_to.point, route.points[-1]), 2),
            "way_count": len(set(route.way_ids)),
        },
    }
    if route.provenance is not None:
        feature["properties"]["route_source"] = route.provenance
    return feature


def network_digest(network, progress=None):
    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")

    digest = sha256()
    total = len(network.nodes) + len(network.ways) + len(network.restrictions)
    for index, record in enumerate(chain(
        ((key, node.lat, node.lon, node.elevation) for key, node in sorted(network.nodes.items())),
        ((way.id, way.nodes, way.tags) for way in sorted(network.ways, key=lambda way: way.id)),
        (asdict(rule) for rule in network.restrictions),
    )):
        if progress is not None and index % 2048 == 0:
            update(progress, index / max(1, total) * 100, "正在核对路网来源")
        digest.update(encode(record))
        digest.update(b"\n")
    return digest.hexdigest()


@dataclass
class MapBackend:
    cache_dir: Path
    osm_path: Path | None = None
    local_dem: tuple[Path, ...] = ()
    overpass: str | None = None
    geocoder: str | None = None
    terrain_endpoint: str | None = None
    dem_tiles: int = 24
    dem_zoom: int = 15

    @cached_property
    def local_network(self):
        return load_network(self.osm_path) if self.osm_path is not None else None

    @cached_property
    def local_elevation(self):
        return load_local_elevation(self.local_dem) if self.local_dem else None

    def network(self, bounds, *, progress=None):
        update(progress, 0, "正在读取 OSM 路网")
        if self.local_network is not None:
            update(progress, 100, "本地 OSM 路网就绪")
            return self.local_network
        kwargs = {"progress": progress} if progress is not None else {}
        return fetch_network(bounds.as_tuple(), self.cache_dir, endpoint=self.overpass, **kwargs)

    def elevation(self, bounds, *, progress=None):
        update(progress, 0, "正在读取 DEM 高程")
        if self.local_elevation is not None:
            update(progress, 100, "本地 DEM 高程就绪")
            return self.local_elevation
        kwargs = {"progress": progress} if progress is not None else {}
        return fetch_elevation(bounds.as_tuple(), self.cache_dir, max_tiles=self.dem_tiles,
                               max_zoom=self.dem_zoom, endpoint=self.terrain_endpoint, **kwargs)

    def search(self, query, *, bounds=None, limit=5):
        region = area_bounds(bounds) if bounds is not None else None
        dataset = self.network(region) if region is not None else self.local_network
        if region is not None:
            dataset = replace(dataset, places=tuple(place for place in dataset.places if contains(region, place.point)))
        results = search_places(query, self.cache_dir, dataset, endpoint=self.geocoder, limit=limit)
        if region is not None:
            results = [place for place in results if contains(region, place.point)]
        return {"query": query, "places": [place_record(place) for place in results],
                "source": dataset.source if dataset is not None else None,
                "attribution": [OSM_ATTRIBUTION]}

    def select(self, value, *, bounds=None, match=None):
        point = coordinates(value)
        if point is not None:
            return Place(f"{point.lat:.7f},{point.lon:.7f}", point, "WGS 84")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("请输入地名或纬度、经度。")
        results = self.search(value, bounds=bounds)["places"]
        if not results:
            raise ValueError(f"找不到地点「{value}」。可指定坐标，或设定地点搜索服务。")
        if match is None and len(results) != 1:
            choices = " / ".join(f"{i} {row['name']} ({row['lat']}, {row['lon']})"
                                 for i, row in enumerate(results, 1))
            raise ValueError(f"「{value}」有多个地点。请使用坐标或选择结果编号。{choices}")
        i = 1 if match is None else match
        if type(i) is not int or not 1 <= i <= len(results):
            raise ValueError("地点结果编号超出范围。")
        row = results[i - 1]
        return Place(row["name"], GeoPoint(row["lat"], row["lon"]), row["source"])

    def route_endpoint(self):
        if self.overpass or self.local_network is not None:
            return None
        endpoint = os.environ.get("TRACKBENCH_OSRM", "").strip()
        return None if endpoint.casefold() == "off" else endpoint or DEFAULT_OSRM

    def plan(self, start, end, *, roundtrip=False, bounds=None, network_padding=700, scene_padding=100,
             start_match=None, end_match=None, progress=None):
        if not all(type(value) in (float, int) and isfinite(value) and value >= 10
                   for value in (network_padding, scene_padding)):
            raise ValueError("路网留边和地形留边须至少为 10 米。")
        update(progress, 0, "正在核对地图起点与终点")
        selected = area_bounds(bounds) if bounds is not None else None
        a = self.select(start, bounds=selected, match=start_match)
        checkpoint(progress)
        b = self.select(end, bounds=selected, match=end_match)
        if selected and not all(contains(selected, place.point) for place in (a, b)):
            raise ValueError("起终点须在查询矩形内。")
        directions = [(a, b, "outbound")]
        if roundtrip:
            directions.append((b, a, "return"))

        endpoint, network_start, network_end = self.route_endpoint(), 10, 45
        network = None
        if endpoint is not None:
            try:
                network, routes = plan_online(
                    [(left.point, right.point) for left, right, _ in directions],
                    self.cache_dir, endpoint, progress=section(progress, 10, 70),
                )
            except ProviderFailure as error:
                if not error.transient:
                    raise
                network_start, network_end = 70, 83
                update(progress, 70, "在线驾驶服务暂不可用，正在复用或查询 OSM 路网")
        if network is None:
            region = selected or Bounds.around((a.point, b.point), network_padding)
            update(progress, network_start, "读取 OSM 道路资料")
            network = (self.network(region) if progress is None else
                       self.network(region, progress=section(progress, network_start, network_end)))
            try:
                routes = []
                for index, (left, right, label) in enumerate(directions):
                    percent = network_end + index * (90 - network_end) / len(directions)
                    update(progress, percent, f"正在规划{'去程' if label == 'outbound' else '返程'}路线")
                    routes.append(find_route(network, left.point, right.point, progress=progress))
            except ValueError as error:
                raise ValueError(f"当前路网无法完成选定方向。可扩大查询范围或换用连通的本地路网。{error}") from error
        points = [point for route in routes for point in route.points]
        if selected and not all(contains(selected, point) for point in points):
            raise ValueError("线路经过查询矩形外，只能生成完整线路。请扩大查询范围。")
        scene_bounds = Bounds.around(points, scene_padding)
        preview = {
            "type": "FeatureCollection",
            "features": [route_record(route, *direction) for route, direction in zip(routes, directions)],
        }
        if network.provenance:
            preview["route_source"] = network.provenance
        update(progress, 100, "线路规划完成")
        return network, routes, scene_bounds, preview

    def build(self, mode, output_dir, *, name="OSM Road Scene", track_id=None, bounds=None,
              start=None, end=None, start_match=None, end_match=None, scene_padding=100, network_padding=700,
              terrain=True, road_scope="motor", settings=None, formats=FORMATS, progress=None):
        _, report = self.build_with_model(
            mode, output_dir, name=name, track_id=track_id, bounds=bounds, start=start, end=end,
            start_match=start_match, end_match=end_match, scene_padding=scene_padding,
            network_padding=network_padding, terrain=terrain, road_scope=road_scope,
            settings=settings, formats=formats, progress=progress,
        )
        return report

    def build_with_model(self, mode, output_dir, *, name="OSM Road Scene", track_id=None, bounds=None,
                         start=None, end=None, start_match=None, end_match=None, scene_padding=100,
                         network_padding=700, terrain=True, road_scope="motor", settings=None, formats=FORMATS,
                         progress=None):
        """Return the exported model and the usual build report for live previews."""
        if mode not in MODES:
            raise ValueError("建模模式须为 route、roundtrip、area 或 terrain。")
        if not isinstance(name, str) or not name.strip() or len(name) > 160:
            raise ValueError("工程名称须为 1–160 个字符。")
        if type(terrain) is not bool:
            raise ValueError("地形选项须为布尔值。")
        if settings is None:
            settings = SceneSettings()
        roads = mode != "terrain"
        if not roads and not terrain:
            raise ValueError("纯地形模式需要启用地形。")
        update(progress, 0, "正在准备建模范围")
        routes, map_preview = (), None
        route_progress = {"progress": section(progress, 0, 20)} if progress is not None else {}
        if mode in ("route", "roundtrip"):
            network, routes, bounds, map_preview = self.plan(
                start, end, roundtrip=mode == "roundtrip", bounds=bounds, scene_padding=scene_padding,
                network_padding=network_padding, start_match=start_match, end_match=end_match, **route_progress,
            )
        else:
            bounds = area_bounds(bounds)
            network = self.network(bounds, **route_progress) if roads else None

        visual=getattr(progress, "geometry", None)
        if visual:
            visual(build_view.road_layer(bounds,network,map_preview,road_scope))
        update(progress, 20, "正在取得 DEM 高程数据")
        height_progress = {"progress": section(progress, 20, 34)} if progress is not None else {}
        elevation = self.elevation(bounds, **height_progress)
        if visual and terrain:
            visual(build_view.dem_layer(bounds,elevation))
        model, scene = build_scene(bounds, elevation, network=network, routes=routes, mode=mode,
                                   roads=roads, terrain=terrain, road_scope=road_scope, settings=settings,
                                   name=name.strip(), progress=section(progress, 34, 73))
        if visual and (settings.vegetation or settings.guardrails):
            visual(build_view.furniture_layer(bounds,model))
        update(progress, 73, "正在记录地图与高程来源")
        layouts = scene.pop("layouts")
        if layouts:
            scene["layouts"] = list(layouts)
        osm = None
        attribution = []
        if network is not None:
            osm = {"source": network.source, "attribution": OSM_ATTRIBUTION,
                   "network_sha256": network_digest(network, section(progress, 73, 76)),
                   "input_nodes": len(network.nodes), "input_ways": len(network.ways)}
            if getattr(network, "provenance", None):
                osm["provenance"] = network.provenance
            attribution.append(OSM_ATTRIBUTION)
        for key in ("attribution", "attribution_url", "data_sources_url"):
            if key in elevation.provenance:
                attribution.append(elevation.provenance[key])
        metadata = {"scene": scene, "map": map_preview, "osm": osm, "elevation": elevation.provenance,
                    "attribution": attribution, "settings": asdict(settings)}
        if layouts:
            metadata["drive_layouts"] = layouts
        checkpoint(progress)
        result = export_products(model, output_dir, metadata, track_id=track_id, formats=formats,
                                 progress=section(progress, 76, 100))
        return model, {"scene": scene, "map": map_preview,
                       "inputs": {"osm": osm, "elevation": elevation.provenance}, "outputs": result}


def convert(project, output_dir, track_id=None, formats=FORMATS):
    model, metadata = load_project(project)
    return export_products(model, output_dir, metadata, track_id=track_id, formats=formats)
