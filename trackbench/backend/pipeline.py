"""Map selection, model generation and local conversion with data provenance."""

from dataclasses import asdict, dataclass, replace
from functools import cached_property
from hashlib import sha256
from itertools import chain
import json
from math import isfinite
from pathlib import Path
from shapely.geometry import LineString

from .. import VERSION
from ..paths import configured, default_cache
from ..route import GeoPoint, distance
from . import build_view
from .elevation import fetch_elevation, load_local_elevation
from .geography import Bounds
from .map_backdrop import context_roads, normalized_snapshot
from .online_route import DEFAULT_OSRM, plan_online
from .osm import (OSM_ATTRIBUTION, Place, ProviderFailure, RouteLegError, fetch_network, find_guided_route,
                  find_route, load_network, search_places)
from .products import FORMATS, export_products, load_project
from .progress import checkpoint, section, update
from .scene import SceneSettings, build_scene
from .selection import SelectionArea, build_coverage, clip_network, corridor_radius
from .route_width_tags import enrich_route


MODES = ("route", "roundtrip", "area", "terrain")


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
    ac_root: Path | None = None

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

    def elevation(self, bounds, *, progress=None, footprint=None):
        update(progress, 0, "正在读取 DEM 高程")
        if self.local_elevation is not None:
            update(progress, 100, "本地 DEM 高程就绪")
            return self.local_elevation
        kwargs = {"progress": progress} if progress is not None else {}
        if footprint is not None:
            kwargs["footprint"] = footprint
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

    def cartography_network(self):
        """Local data already available when a terrain build makes no OSM request."""
        return self.__dict__.get("local_network")

    def route_endpoint(self):
        if self.overpass or self.local_network is not None:
            return None
        endpoint = configured("OSRM", "TRACKBENCH_OSRM", "").strip()
        return None if endpoint.casefold() == "off" else endpoint or DEFAULT_OSRM

    def plan(self, start, end, *, roundtrip=False, bounds=None, network_padding=700, scene_padding=100,
             start_match=None, end_match=None, progress=None, route_mode="navigation", polygon=None, waypoints=(),
             route_choice=0, alternatives=None, _capture_network=None):
        if not all(type(value) in (float, int) and isfinite(value) and value >= 10
                   for value in (network_padding, scene_padding)):
            raise ValueError("路网留边和地形留边须至少为 10 米。")
        update(progress, 0, "正在核对地图起点与终点")
        if route_mode not in ("navigation", "manual"):
            raise ValueError("路线方式须为 navigation 或 manual。")
        if not isinstance(waypoints, (list, tuple)) or len(waypoints) > 64:
            raise ValueError("途经点须为有序列表，最多支持 64 个。")
        if type(route_choice) is not int or not 0 <= route_choice < 6 or (route_choice and route_mode != "navigation"):
            raise ValueError("候选路线编号无效。")
        selection = SelectionArea.from_polygon(polygon) if polygon is not None else (
            SelectionArea(area_bounds(bounds)) if bounds is not None else None)
        selected = selection.bounds if selection else None
        a = self.select(start, bounds=selected, match=start_match)
        checkpoint(progress)
        b = self.select(end, bounds=selected, match=end_match)
        via = [self.select(value, bounds=selected) for value in waypoints]
        anchors = [p.point for p in (a, *via, b)]
        if selection and not all(selection.includes(point) for point in anchors):
            raise ValueError("起点、途经点和终点均须在所选区域内。")
        directions = [(a, b, "manual" if route_mode == "manual" else "outbound")]
        if roundtrip and route_mode == "navigation":
            directions.append((b, a, "return"))
        ordered = [anchors, list(reversed(anchors))] if len(directions) == 2 else [anchors]

        endpoint = self.route_endpoint() if route_mode == "navigation" and polygon is None else None
        network_start, network_end = 10, 45
        network = None
        if endpoint is not None:
            try:
                network, routes = plan_online(
                    ordered, self.cache_dir, endpoint, progress=section(progress, 10, 70),
                    route_choice=route_choice, alternatives=alternatives,
                )
            except ProviderFailure as error:
                if error.status == 400:
                    raise ValueError("OSRM 未找到可通行的驾驶路线，请检查所选地点和途经点。") from error
                if not error.transient or route_choice:
                    raise
                network_start, network_end = 70, 83
                update(progress, 70, "在线驾驶服务暂不可用，正在复用或查询 OSM 路网")
        if network is None:
            if route_choice:
                raise ValueError("当前路网只提供一条导航路线，请重新选择。")
            if alternatives is not None:
                alternatives.clear()
            region = selected or Bounds.around(anchors, network_padding)
            update(progress, network_start, "读取 OSM 道路资料")
            network = (self.network(region) if progress is None else
                       self.network(region, progress=section(progress, network_start, network_end)))
            if _capture_network is not None:
                _capture_network(network)
            if route_mode == "manual" or polygon is not None:
                network = clip_network(network, selection or SelectionArea(region), progress)
            try:
                routes = []
                for index, (left, right, label) in enumerate(directions):
                    percent = network_end + index * (90 - network_end) / len(directions)
                    title = {"manual": "自定义", "outbound": "去程", "return": "返程"}[label]
                    update(progress, percent, f"正在规划{title}路线")
                    if route_mode == "manual" or via:
                        routes.append(find_guided_route(network, ordered[index], progress=progress,
                                                       navigation=route_mode == "navigation"))
                    else:
                        routes.append(find_route(network, left.point, right.point, progress=progress))
            except RouteLegError as error:
                if label != "return":
                    raise
                last = len(anchors) - 1
                legs = [{**leg, "from": last - leg["from"], "to": last - leg["to"]}
                        for leg in error.details["legs"]]
                raise RouteLegError(f"返程{error}", legs, error.details["failed_leg"] - 1,
                                    direction="return") from error
            except ValueError as error:
                message = f"当前路网无法完成选定方向。可扩大查询范围或换用连通的本地路网。{error}"
                if len(anchors) == 2:
                    first, second = (1, 0) if label == "return" else (0, 1)
                    leg = {"from": first, "to": second, "connected": False, "geometry": []}
                    raise RouteLegError(message, [leg], 0, direction=label) from error
                raise ValueError(message) from error
            if alternatives is not None:
                alternatives.append({"choice": 0, "label": "所选路线", "length_m": round(routes[0].length_m, 2),
                                     "geometry": [[p.lat, p.lon] for p in routes[0].points]})
        points = [point for route in routes for point in route.points]
        if selected and not all(selected.south-1e-10 <= p.lat <= selected.north+1e-10 and
                                selected.west-1e-10 <= p.lon <= selected.east+1e-10 for p in points):
            raise ValueError("线路经过查询矩形外，只能生成完整线路。请扩大查询范围。")
        scene_bounds = Bounds.around(points, scene_padding)
        preview = {
            "type": "FeatureCollection",
            "features": [route_record(route, *direction) for route, direction in zip(routes, directions)],
        }
        if via or route_mode == "manual":
            for index, feature in enumerate(preview["features"]):
                feature["properties"]["waypoints"] = [place_record(p) for p in (reversed(via) if index else via)]
        preview["route_mode"] = route_mode
        if network.provenance:
            preview["route_source"] = network.provenance
        update(progress, 100, "线路规划完成")
        return network, routes, scene_bounds, preview

    def build(self, mode, output_dir, *, name="OSM Road Scene", track_id=None, bounds=None,
              start=None, end=None, start_match=None, end_match=None, scene_padding=100, network_padding=700,
              terrain=True, road_scope="motor", settings=None, formats=FORMATS, progress=None,
              polygon=None, waypoints=(), route_mode="navigation", route_choice=0, map_snapshot=None):
        _, report = self.build_with_model(
            mode, output_dir, name=name, track_id=track_id, bounds=bounds, start=start, end=end,
            start_match=start_match, end_match=end_match, scene_padding=scene_padding,
            network_padding=network_padding, terrain=terrain, road_scope=road_scope,
            settings=settings, formats=formats, progress=progress, polygon=polygon, waypoints=waypoints, route_mode=route_mode,
            map_snapshot=map_snapshot, route_choice=route_choice,
        )
        return report

    def build_with_model(self, mode, output_dir, *, name="OSM Road Scene", track_id=None, bounds=None,
                         start=None, end=None, start_match=None, end_match=None, scene_padding=100,
                         network_padding=700, terrain=True, road_scope="motor", settings=None, formats=FORMATS,
                         progress=None, polygon=None, waypoints=(), route_mode="navigation", route_choice=0, map_snapshot=None):
        """Return the exported model and the usual build report for live previews."""
        if mode not in MODES:
            raise ValueError("建模模式须为 route、roundtrip、area 或 terrain。")
        if not isinstance(name, str) or not name.strip() or len(name) > 160:
            raise ValueError("工程名称须为 1–160 个字符。")
        if type(terrain) is not bool:
            raise ValueError("地形选项须为布尔值。")
        if settings is None:
            settings = SceneSettings()
        snapshot = normalized_snapshot(map_snapshot) if map_snapshot is not None else None
        roads = mode != "terrain"
        if not roads and not terrain:
            raise ValueError("纯地形模式需要启用地形。")
        update(progress, 0, "正在准备建模范围")
        routes, map_preview = (), None
        raw_network = None
        radius = None

        def capture_network(value):
            nonlocal raw_network
            raw_network = value

        selection = SelectionArea.from_polygon(polygon) if polygon is not None else (
            SelectionArea(area_bounds(bounds)) if bounds is not None else None)
        bounds = selection.bounds if selection else None
        if not isinstance(waypoints,(tuple,list)) or len(waypoints) > 64:
            raise ValueError("途经点须为有序列表，最多支持 64 个。")
        guided_area = mode == "area" and (start is not None or end is not None or bool(waypoints))
        if guided_area and (start is None or end is None):
            raise ValueError("区域指定走线需要同时指定起点和终点。")
        if mode in ("area", "terrain") and not selection:
            raise ValueError("请选择多边形或矩形范围。")
        if mode == "terrain" and (start is not None or end is not None or waypoints):
            raise ValueError("纯地形模式仅接受所选区域。")
        if guided_area:
            route_mode = "manual"
        if route_mode not in ("navigation", "manual"):
            raise ValueError("路线方式须为 navigation 或 manual。")
        if mode == "roundtrip" and route_mode == "manual":
            mode = "route"
        route_progress = {"progress": section(progress, 0, 20)} if progress is not None else {}
        if mode in ("route", "roundtrip") or guided_area:
            network, routes, route_bounds, map_preview = self.plan(
                start, end, roundtrip=mode == "roundtrip", bounds=bounds, scene_padding=scene_padding,
                network_padding=network_padding, start_match=start_match, end_match=end_match,
                route_mode=route_mode, waypoints=waypoints, route_choice=route_choice, polygon=polygon,
                _capture_network=capture_network, **route_progress,
            )
            if (network.provenance or {}).get("kind")=="osrm-driving":
                update(progress, 20, "正在用 OSM 节点核对沿路的等级、方向与车道数")
                network,routes=enrich_route(network,routes,self.cache_dir,progress)
                raw_network=network
                map_preview["route_source"]=network.provenance
                for feature,route in zip(map_preview["features"],routes):
                    feature["properties"]["way_count"]=len(set(route.way_ids))
            if bounds is None:
                bounds = route_bounds
                longest = max((route.length_m for route in routes), default=0.)
                if settings.terrain_coverage == "corridor" or (settings.terrain_coverage == "auto" and
                                                               longest >= settings.corridor_threshold_km*1000):
                    radius = corridor_radius(settings,network,routes)
                    bounds = Bounds.around([p for r in routes for p in r.points], radius+1)
                    limit = getattr(self, "coverage", None)
                    if limit:
                        bounds = Bounds(max(bounds.south,limit.south),max(bounds.west,limit.west),
                                        min(bounds.north,limit.north),min(bounds.east,limit.east))
        else:
            network = self.network(bounds, **route_progress) if roads else None
            if network is not None:
                raw_network = network
                network = clip_network(network, selection, progress)

        if not roads and self.osm_path is not None and Path(self.osm_path).is_file() and (settings.water or settings.district=="auto"):
            raw_network = self.local_network
        extent, footprint, coverage = build_coverage(bounds, selection, routes, mode, settings,radius)
        visual=getattr(progress, "geometry", None)
        if visual:
            visual({**build_view.road_layer(bounds,network,map_preview,road_scope, show_network=mode=="area"),
                    "coverage": coverage})
        update(progress, 20, "正在取得 DEM 高程数据")
        height_progress = {"progress": section(progress, 20, 34)} if progress is not None else {}
        if polygon is not None or coverage["mode"] == "corridor":
            height_progress["footprint"] = footprint
        elevation = self.elevation(bounds, **height_progress)
        if visual and terrain:
            visual(build_view.dem_layer(bounds,elevation,footprint))
        model, scene = build_scene(bounds, elevation, network=network, routes=routes, mode=mode,
                                   roads=roads, terrain=terrain, road_scope=road_scope, settings=settings,
                                   name=name.strip(), progress=section(progress, 34, 71), extent=extent, coverage=coverage,
                                   width_network=raw_network)
        if settings.scenery_assets == "auto" and self.ac_root is not None:
            from ..ac_forest import apply_local_scenery
            update(progress, 71, "正在读取本机赛道的路面与树木素材")
            model, record = apply_local_scenery(model, scene, self.ac_root, settings, progress=section(progress, 71, 73))
            scene["asset_sources"] = record
        else:
            scene["asset_sources"] = {"mode":"bundled","reason":"使用内置素材" if settings.scenery_assets == "bundled" else "未连接 AC 目录"}
        if visual and (settings.vegetation or settings.guardrails):
            visual(build_view.furniture_layer(bounds,model))
        update(progress, 73, "正在记录地图与高程来源")
        layouts = scene.pop("layouts")
        road_network = scene.pop("road_network")
        if map_preview and routes:
            frame = bounds.frame()
            east, north = frame.east_scale, frame.north_scale
            actual_lengths = []
            for feature in map_preview["features"]:
                props = feature["properties"]
                layout = layouts.get(props["direction"])
                center = layout["centerline"] if layout else model.centerline
                measured = layout["distances"][-1] if layout else model.length
                props["source_length_m"] = props["length_m"]
                props["length_m"] = round(measured,2)
                actual_lengths.append(round(measured,2))
                # The overview and mini-map follow the same horizontal centreline as the AC markers.
                # Keep vertices on curves and turns, discard only intermediate collinear mesh stations.
                raw_axis = LineString([(x,z) for x,_,z in center])
                axis = raw_axis.simplify(.015, preserve_topology=True)
                if not extent.covers(axis):
                    axis = raw_axis.simplify(0, preserve_topology=True)
                feature["geometry"]["coordinates"] = [
                    [frame.lon+x/east, frame.lat-z/north] for x,z in axis.coords]
            scene["source_route_lengths_m"] = scene["route_lengths_m"]
            scene["route_lengths_m"] = actual_lengths
        scene["drive_mode"] = ("area_with_route" if guided_area else "free_roam" if mode=="area" else
                              route_mode if roads else None)
        scene["polygon"] = selection.vertices() if selection else None
        if layouts:
            scene["layouts"] = list(layouts)
        osm = None
        attribution = []
        if network is None and raw_network and raw_network.scenery:
            attribution.append(OSM_ATTRIBUTION)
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
        context = context_roads(raw_network or self.cartography_network() or network, bounds, progress)
        backdrop = {"context": context}
        if context["features"] and OSM_ATTRIBUTION not in attribution:
            attribution.append(OSM_ATTRIBUTION)
        if snapshot is not None:
            south,west,north,east = snapshot["bounds"]
            if min(north,bounds.north)<=max(south,bounds.south) or min(east,bounds.east)<=max(west,bounds.west):
                snapshot = None
        if snapshot is not None:
            backdrop["snapshot"] = snapshot
            credit = snapshot["attribution"]
            if credit not in attribution:
                attribution.append(credit)
            if ("openstreetmap" in credit.casefold() or "© osm" in credit.casefold()) and OSM_ATTRIBUTION not in attribution:
                attribution.append(OSM_ATTRIBUTION)
        metadata = {"generator": {"name": "TrackWorm", "version": VERSION},
                    "scene": scene, "map": map_preview, "road_network": road_network, "osm": osm,
                    "cartography": backdrop,
                    "selection": {"bounds": list(bounds.as_tuple()), "polygon": scene["polygon"],
                                  "drive_mode": scene["drive_mode"]},
                    "elevation": elevation.provenance,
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
