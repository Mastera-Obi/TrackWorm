"""Build one coherent metric scene from a route, an OSM area, or a DEM area."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from math import ceil, floor, hypot, isfinite, sqrt
import re

from shapely import constrained_delaunay_triangles
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union
from shapely.prepared import prep
from shapely.strtree import STRtree

from ..geometry import Mesh, TrackModel
from .geography import Bounds
from .osm import MOTOR_CLASSES, ROAD_CLASSES
from .scenery import GroundTriangles, build_guardrails, plant_trees


SINGLE_LANE = {"service", "living_street", "track"}
WIDE = {"motorway", "trunk", "primary", "secondary"}
LAYER_HEIGHT = 4.5
MAX_CELLS = 36000


@dataclass(frozen=True)
class SceneSettings:
    terrain_step: float = 24
    road_step: float = 3
    road_width: float | None = None
    max_grade: float = .08
    smoothing: float = 42
    side_blend: float = 32
    vegetation: bool = False
    guardrails: bool = False

    def __post_init__(self):
        if type(self.vegetation) is not bool or type(self.guardrails) is not bool:
            raise ValueError("植被和护栏选项须为布尔值。")
        for name in ("terrain_step", "road_step"):
            if not isfinite(getattr(self, name)) or getattr(self, name) < 1:
                raise ValueError("道路和地形采样间距须至少为 1 米。")
        if self.road_width is not None and (not isfinite(self.road_width) or self.road_width <= 0):
            raise ValueError("指定路宽必须大于零。")
        for name in ("max_grade", "smoothing", "side_blend"):
            if not isfinite(getattr(self, name)) or getattr(self, name) < 0:
                raise ValueError("限坡、平滑和衔接距离必须为非负数。")


@dataclass(frozen=True)
class RoadSection:
    way_id: str
    line: LineString
    width: float
    layer: int
    motor: bool = True


def width_of(tags, override=None):
    if override is not None:
        return override
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:m)?\s*", tags.get("width", ""))
    if match and 1.4 <= float(match.group(1)) <= 60:
        return float(match.group(1))
    lanes = tags.get("lanes", "").partition(";")[0]
    if lanes.isdecimal() and 1 <= int(lanes) <= 14:
        return max(3, int(lanes) * 3.25)
    kind = tags.get("highway")
    if kind in ROAD_CLASSES - MOTOR_CLASSES:
        return 2.5 if kind in {"cycleway", "pedestrian", "busway"} else 1.5
    return 3.8 if kind in SINGLE_LANE else (8.5 if kind in WIDE else 6.2)


def layer_of(tags):
    explicit = tags.get("layer", "")
    if re.fullmatch(r"-?[0-9]+", explicit) and int(explicit) != 0:
        return max(-5, min(5, int(explicit)))
    if tags.get("tunnel", "no") != "no":
        return -1
    if tags.get("bridge", "no") != "no":
        return 1
    return 0


def lines(geometry):
    if geometry.geom_type == "LineString":
        if not geometry.is_empty and geometry.length > 0.05:
            yield geometry
    elif geometry.geom_type in ("MultiLineString", "GeometryCollection"):
        for part in geometry.geoms:
            yield from lines(part)


def polygon_parts(geometry):
    if geometry.geom_type == "Polygon":
        if not geometry.is_empty and geometry.area > 1e-8:
            yield geometry
    elif geometry.geom_type in ("MultiPolygon", "GeometryCollection"):
        for part in geometry.geoms:
            yield from polygon_parts(part)


def as_line(coords):
    return LineString(coords) if len(coords) >= 2 else LineString()


def network_sections(network, frame, extent, options, road_scope):
    classes = ROAD_CLASSES if road_scope == "all" else MOTOR_CLASSES
    for way in network.ways:
        kind = way.tags.get("highway")
        if kind not in classes:
            continue
        run = []
        groups = []
        for node_id in way.nodes:
            point = network.nodes.get(node_id)
            if point is None:
                if len(run) >= 2:
                    groups.append(run)
                run = []
            else:
                run.append(frame.to_xz(point))
        if len(run) >= 2:
            groups.append(run)
        for group in groups:
            for line in lines(as_line(group).intersection(extent)):
                yield RoadSection(way.id, line, width_of(way.tags, options.road_width),
                                  layer_of(way.tags), kind in MOTOR_CLASSES)


def route_sections(network, routes, frame, extent, options):
    way_tags = {way.id: way.tags for way in network.ways}
    for route in routes:
        sections = []
        points = [frame.to_xz(point) for point in route.points]
        if len(route.way_ids) != len(points) - 1:
            raise ValueError("路线的道路编号与点位数不匹配。")
        start = 0
        for end in range(1, len(points)):
            current = route.way_ids[start]
            if end < len(route.way_ids) and route.way_ids[end] == current:
                continue
            tags = way_tags.get(current, {})
            for line in lines(as_line(points[start:end + 1]).intersection(extent)):
                sections.append(RoadSection(current, line, width_of(tags, options.road_width), layer_of(tags)))
            start = end
        yield sections


def chainage(points):
    distances = [0.0]
    for (x, z), (nx, nz) in zip(points, points[1:]):
        distances.append(distances[-1] + hypot(nx - x, nz - z))
    return distances


def smooth_grade(values, distances, smoothing, max_grade):
    if smoothing > 0:
        left = 0
        right = 0
        totals = [0.0]
        for value in values:
            totals.append(totals[-1] + value)
        averaged = []
        radius = smoothing / 2
        for distance in distances:
            while left < len(values) - 1 and distances[left] < distance - radius:
                left += 1
            while right < len(values) - 1 and distances[right + 1] <= distance + radius:
                right += 1
            averaged.append((totals[right + 1] - totals[left]) / (right - left + 1))
        values = averaged
    if max_grade <= 0:
        return values
    low, high = list(values), list(values)
    for order, previous in ((range(1, len(values)), -1), (range(len(values) - 2, -1, -1), 1)):
        for index in order:
            neighbor = index + previous
            delta = max_grade * abs(distances[index] - distances[neighbor])
            low[index] = min(low[index], low[neighbor] + delta)
            high[index] = max(high[index], high[neighbor] - delta)
    return [(a + b) / 2 for a, b in zip(low, high)]


def section_stations(section, step):
    points = tuple(section.line.segmentize(step).coords)
    return points, chainage(points)


def route_profiles(routes, elevation, settings):
    """Smooth an entire path before slicing the slope back onto the OSM ways."""
    profiles = {}
    for sections in routes:
        items = []
        stations, heights = [], []
        for section in sections:
            points, distances = section_stations(section, settings.road_step)
            shift = stations[-1] if stations else 0
            if not stations:
                stations.append(0.)
                heights.append(elevation(*points[0]))
            start = len(stations) - 1
            stations.extend(shift + distance for distance in distances[1:])
            heights.extend(elevation(x, z) for x, z in points[1:])
            items.append((section, distances, start, len(stations) - 1))

        # Adjacent pieces with the same bridge/tunnel tag share a single ramp.
        begin = 0
        while begin < len(items):
            layer = items[begin][0].layer
            end = begin + 1
            while end < len(items) and items[end][0].layer == layer:
                end += 1
            if layer:
                a, b = items[begin][2], items[end - 1][3]
                for i in range(a, b + 1):
                    heights[i] += LAYER_HEIGHT * layer * min(1., (stations[i] - stations[a]) / 30,
                                                               (stations[b] - stations[i]) / 30)
            begin = end
        grade = smooth_grade(heights, stations, settings.smoothing, settings.max_grade)
        for section, distances, start, end in items:
            profiles[id(section)] = (distances, grade[start:end + 1])
    return profiles


def drive_path(sections, fitted, step):
    positions = []
    for section in sections:
        points, _ = section_stations(section, step)
        for (x, z), y in zip(points, fitted[id(section)][1]):
            if not positions or (x, z) != (positions[-1][0], positions[-1][2]):
                positions.append((x, y, z))
    return tuple(positions), tuple(chainage([(x, z) for x, _, z in positions]))


class RoadHeights:
    def __init__(self, sections, elevation, settings, fitted):
        self.sections = tuple(sections)
        self.tree = STRtree([r.line for r in self.sections])
        self.curves = []
        for section in self.sections:
            if id(section) in fitted:
                self.curves.append(fitted[id(section)])
                continue
            points, distances = section_stations(section, settings.road_step)
            values = [elevation(x, z) for x, z in points]
            if section.layer:
                values = [height + LAYER_HEIGHT * section.layer * min(1.0, d / 30, (distances[-1] - d) / 30)
                          for height, d in zip(values, distances)]
            self.curves.append((distances, values))

    def nearest(self, point):
        index = self.tree.nearest(point)
        if index is None:
            return None
        index = int(index)
        section = self.sections[index]
        station = section.line.project(point)
        distances, values = self.curves[index]
        right = min(len(distances) - 1, max(1, bisect_right(distances, station)))
        left = right - 1
        ratio = (station - distances[left]) / max(1e-9, distances[right] - distances[left])
        height = values[left] + max(0, min(1, ratio)) * (values[right] - values[left])
        return section, height, section.line.distance(point)


def material_mesh(shapes, height, name, material):
    positions = []
    faces = []
    vertices = {}
    normals = []

    def at(x, z):
        point = (round(x, 7), round(z, 7))
        if point not in vertices:
            vertices[point] = len(positions)
            positions.append((point[0], height(*point), point[1]))
            normals.append([0.0, 0.0, 0.0])
        return vertices[point]

    for shape in shapes:
        for polygon in polygon_parts(shape):
            for triangle in constrained_delaunay_triangles(polygon).geoms:
                a, b, c = tuple(triangle.exterior.coords)[:3]
                signed = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
                if abs(signed) < 1e-8:
                    continue
                order = (a, c, b) if signed > 0 else (a, b, c)
                face = tuple(at(x, z) for x, z in order)
                if len(set(face)) < 3:
                    continue
                faces.append(face)
                p, q, r = (positions[i] for i in face)
                u = tuple(y - x for x, y in zip(p, q))
                v = tuple(y - x for x, y in zip(p, r))
                normal = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
                for index in face:
                    for axis, value in enumerate(normal):
                        normals[index][axis] += value
    if not faces:
        return None
    unit = [tuple(axis / max(1e-9, sqrt(sum(value * value for value in vector))) for axis in vector)
            for vector in normals]
    return Mesh(name, material, tuple(positions), tuple(faces), tuple(unit),
                tuple((x * .25, z * .25) for x, _, z in positions))


class SceneGrid:
    def __init__(self, extent, target_step):
        self.west, self.north, east, south = extent.bounds
        width, height = east - self.west, south - self.north
        step = max(target_step, sqrt(width * height / MAX_CELLS), max(width, height) / 480)
        self.nx, self.nz = max(1, ceil(width / step)), max(1, ceil(height / step))
        self.dx, self.dz = width / self.nx, height / self.nz

    def cells(self, bounds=None):
        left, top, right, bottom = 0, 0, self.nx, self.nz
        if bounds:
            x0, z0, x1, z1 = bounds
            left, right = max(0, floor((x0 - self.west) / self.dx)), min(self.nx, ceil((x1 - self.west) / self.dx))
            top, bottom = max(0, floor((z0 - self.north) / self.dz)), min(self.nz, ceil((z1 - self.north) / self.dz))
        for j in range(top, bottom):
            z0, z1 = self.north + self.dz * j, self.north + self.dz * (j + 1)
            for i in range(left, right):
                x0, x1 = self.west + self.dx * i, self.west + self.dx * (i + 1)
                yield box(x0, z0, x1, z1)


def road_cells(grid, shape):
    prepared = prep(shape)
    for cell in grid.cells(shape.bounds):
        if prepared.intersects(cell):
            yield cell.intersection(shape)


def terrain_cells(grid, hole):
    prepared = prep(hole)
    for cell in grid.cells():
        yield cell.difference(hole) if prepared.intersects(cell) else cell


def build_scene(bounds: Bounds, elevation, *, network=None, routes=(), mode="area",
                roads=True, terrain=True, road_scope="motor", settings=None, name="OSM Road Scene"):
    if mode not in ("route", "roundtrip", "area", "terrain"):
        raise ValueError("未知建模模式。")
    if roads and network is None:
        raise ValueError("道路建模需要 OSM 数据。")
    if roads and mode in ("route", "roundtrip") and not routes:
        raise ValueError("路线建模需要已查找的道路路径。")
    if not roads and not terrain:
        raise ValueError("请选择道路或地形。")
    if road_scope not in ("motor", "all"):
        raise ValueError("路网类型须为 motor 或 all。")
    settings = settings or SceneSettings()
    frame = bounds.frame()
    extent = box(
        (bounds.west - frame.lon) * frame.east_scale,
        (frame.lat - bounds.north) * frame.north_scale,
        (bounds.east - frame.lon) * frame.east_scale,
        (frame.lat - bounds.south) * frame.north_scale,
    )

    @lru_cache(maxsize=300000)
    def surface(x, z):
        p = frame.to_wgs84(x, z)
        altitude = elevation.height(min(bounds.north, max(bounds.south, p.lat)),
                                    min(bounds.east, max(bounds.west, p.lon)))
        if altitude is None or not isfinite(altitude):
            raise ValueError(f"选择范围存在高程缺口（{p.lat:.5f}, {p.lon:.5f}）。请补齐 DEM 后继续。")
        return altitude

    layers = defaultdict(list)
    fitted = {}
    if roads:
        if routes:
            paths = tuple(route_sections(network, routes, frame, extent, settings))
            fitted = route_profiles(paths, surface, settings)
            sections = (section for path in paths for section in path)
        else:
            sections = network_sections(network, frame, extent, settings, road_scope)
        for road in sections:
            layers[road.layer].append(road)
        if not layers:
            raise ValueError("所选范围没有符合当前筛选条件的 OSM 道路。")

    meshes, masks, profiles = [], {}, {}
    grid = SceneGrid(extent, settings.terrain_step)
    for layer, sections in sorted(layers.items()):
        polygons = [section.line.buffer(section.width / 2, quad_segs=4) for section in sections]
        mask = masks[layer] = unary_union(polygons).intersection(extent).segmentize(settings.road_step)
        curves = profiles[layer] = RoadHeights(sections, surface, settings, fitted)

        def road_y(x, z, sampler=curves):
            return sampler.nearest(Point(x, z))[1]

        mesh = material_mesh(road_cells(grid, mask), road_y, f"1ROAD_L{layer}", "road")
        if mesh is not None:
            meshes.append(mesh)

    ground = None
    if terrain:
        hole = masks.get(0, box(0, 0, 0, 0).buffer(0))
        ground_curves = profiles.get(0)

        def terrain_y(x, z):
            base = surface(x, z)
            if ground_curves is None:
                return base
            point = Point(x, z)
            nearest = ground_curves.nearest(point)
            road, height, distance = nearest
            if hole.distance(point) < 1e-6:
                return height
            if settings.side_blend <= 0:
                return base
            offset = max(0, distance - road.width / 2)
            mix = min(1., offset / settings.side_blend)
            mix = mix * mix * (3 - 2 * mix)
            return height + (base - height) * mix

        ground = material_mesh(terrain_cells(grid, hole),
                               terrain_y, "1GRASS_TERRAIN", "terrain")
        if ground is not None:
            meshes.append(ground)
    if not meshes:
        raise ValueError("当前范围未生成可导出的网格。")

    center = ()
    distances = (0.0,)
    width = settings.road_width or 6.2
    datum = min(point[1] for mesh in meshes for point in mesh.positions)
    tree_count, rail_length = 0, 0.0
    if settings.vegetation:
        tree_surface = GroundTriangles(ground, max(grid.dx, grid.dz)).height if ground else surface
        extras, tree_count = plant_trees(extent, masks, tree_surface, repr(bounds.as_tuple()))
        meshes.extend(extras)
    if settings.guardrails and roads:
        barriers, rail_length = build_guardrails(extent, layers, masks, profiles)
        if barriers is not None:
            meshes.append(barriers)
    layouts = {}
    driving = [section for group in layers.values() for section in group if section.motor]
    if driving:
        section = max(driving, key=lambda s: (s.layer == 0, s.line.length))
        chosen_layer = section.layer
        width = section.width
        if routes:
            if any(not path for path in paths):
                raise ValueError("道路段过短，无法生成出生点。")
            center, distances = drive_path(paths[0], fitted, settings.road_step)
            width = paths[0][0].width
            if len(paths) == 2:
                back, back_distances = drive_path(paths[1], fitted, settings.road_step)
                for key, positions, metres, path in (("outbound", center, distances, paths[0]),
                                                     ("return", back, back_distances, paths[1])):
                    layouts[key] = {"centerline": [(x, y - datum, z) for x, y, z in positions],
                                    "distances": metres, "width": path[0].width}
        else:
            positions = [(x, profiles[chosen_layer].nearest(Point(x, z))[1], z)
                         for x, z in section.line.segmentize(settings.road_step).coords]
            center = tuple(positions)
            distances = tuple(chainage([(x, z) for x, _, z in center]))

    shifted = tuple(replace(mesh, positions=tuple((x, y - datum, z) for x, y, z in mesh.positions))
                    for mesh in meshes)
    model = TrackModel(name, network.source if network is not None else "DEM", False, width,
                       tuple((x, y - datum, z) for x, y, z in center), distances, shifted, elevation.source)
    details = {
        "mode": mode, "bounds": list(bounds.as_tuple()),
        "origin_wgs84": {"lat": frame.lat, "lon": frame.lon}, "elevation_datum_m": datum,
        "road_sections": sum(len(group) for group in layers.values()),
        "road_scope": road_scope if roads else None,
        "osm_ways": len({section.way_id for group in layers.values() for section in group}),
        "road_layers": sorted(layers), "road_footprint_m2": sum(mask.area for mask in masks.values()),
        "terrain_requested_step_m": settings.terrain_step if terrain else None,
        "terrain_cell_m": [grid.dx, grid.dz] if terrain else None,
        "mesh_faces": sum(len(mesh.triangles) for mesh in shifted),
        "route_lengths_m": [route.length_m for route in routes],
        "vegetation_count": tree_count, "guardrail_length_m": rail_length,
        "scenery_source": "规则生成的装饰树木与路侧护栏，位置未经实地测绘。" if tree_count or rail_length else None,
        "layouts": layouts,
        "coverage": ("Visible road surfaces follow OSM geometry. Bridge and tunnel height offsets use "
                     "OSM layer tags and an approximate vertical transition."),
    }
    return model, details
