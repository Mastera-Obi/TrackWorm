"""Build one coherent metric scene from a route, an OSM area, or a DEM area."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import islice
from math import ceil, floor, hypot, isfinite, nextafter, sqrt
import re

from shapely import constrained_delaunay_triangles, dwithin, get_coordinates, get_parts
from shapely.geometry import LineString, Point, box
from shapely.ops import substring, unary_union
from shapely.prepared import prep
from shapely.strtree import STRtree

from ..geometry import Mesh, TrackModel
from ..materials import GROUND_MATERIALS, MATERIALS, ROAD_MATERIALS, is_road, surface_sources
from ..route import GeoPoint
from .geography import Bounds
from .osm import MOTOR_CLASSES, ROAD_CLASSES
from .progress import checkpoint, section as progress_section, update
from .road_corridor import cross_sections, ground_cells, layered_footprints, rounded_alignments
from .road_design import ENVIRONMENTS, RoadWidth, resolve_width, urban_ways
from .width_neighbors import NeighborWidths
from .road_markings import MarkingPlan
from .road_profile import BaseProfile, LayerProfile, SHOULDER, ease
from .scenery import GroundTriangles, build_guardrails, plant_trees, road_footprint, validate_scatter
from .selection import SelectionArea
from .terrain_profile import TerrainProfile, compare_profile, portal_footprint, survey_points
from .section_controls import RoadSectionHeight, locate_markers, validate_points
from .bridge_assets import bridge_kit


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
    bridge_assets: bool = True
    terrain_grade: float = .26
    road_profile: str = "terrain"
    survey: tuple = ()
    width_overrides: dict = field(default_factory=dict)
    fit_survey: bool = False
    roadside_kit: bool = False
    road_crown_pct: float = 0.
    road_offset: float = 0.
    drain_depth: float = 0.
    drain_width: float = 1.
    side_transition: str = "smooth"
    transverse_markings: bool = False
    session_type: str = "auto"
    layout_points: dict = field(default_factory=dict)
    road_material: str = "asphalt"
    ground_material: str = "grass"
    vegetation_density: int = 65
    vegetation_distribution: str = "balanced"
    drive_width_min: float | None = None
    terrain_coverage: str = "auto"
    corridor_threshold_km: float = 10.
    corridor_radius_m: float = 150.
    road_environment: str = "auto"
    width_compensation: float | None = None
    road_markings: str = "auto"
    scenery_assets: str = "auto"
    asset_track: str = ""
    mountain_bias: int = 0
    tree_filter: str = "balanced"
    tree_skip: tuple = ()
    district: str = "auto"
    zones: tuple = ()
    district_density: int = 55
    district_seed: int = 1
    water: bool = True
    corner_fit: str = "auto"

    def __post_init__(self):
        from .districts import validate
        validate(self)
        if self.corner_fit not in ("gentle","auto","strong"):
            raise ValueError("请选择弯道修整力度。")
        if type(self.mountain_bias) is not int or self.mountain_bias not in (-1,0,1):
            raise ValueError("山路估宽偏移应为 -1、0 或 1 米。")
        if type(self.terrain_grade) not in (float,int) or not .06 <= self.terrain_grade <= .26:
            raise ValueError("贴地道路的目标纵坡上限应为 6% 至 26%。")
        if type(self.bridge_assets) is not bool:
            raise ValueError("桥梁构件开关须为布尔值。")
        if type(self.vegetation) is not bool or type(self.guardrails) is not bool:
            raise ValueError("植被和护栏选项须为布尔值。")
        if self.road_profile not in ("terrain", "flat", "smooth", "legacy"):
            raise ValueError("请选择按真实地形建路、水平道路或平顺山路。")
        object.__setattr__(self, "survey", survey_points(self.survey))
        if type(self.fit_survey) is not bool or type(self.roadside_kit) is not bool:
            raise ValueError("实测修正和路侧资产须为开关值。")
        if self.fit_survey and (len(self.survey)<4 or self.road_profile!="terrain"):
            raise ValueError("实测修正需要贴地道路和至少 4 个实测点。")
        if (not isinstance(self.width_overrides,dict) or len(self.width_overrides)>256 or
            any(not isinstance(k,str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}",k) or
                type(v) not in (int,float) or not 1.4<=v<=60 for k,v in self.width_overrides.items())):
            raise ValueError("按路段校准支持 256 个道路 ID，宽度 1.4 至 60 米。")
        validate_points(self.layout_points)
        if self.session_type not in ("auto","practice","timed") or self.side_transition not in ("smooth","linear","steep"):
            raise ValueError("请选择可用的练习类型和边坡过渡方式。")
        if type(self.transverse_markings) is not bool:
            raise ValueError("横向减速标线需要开关值。")
        for attr,low,high in (("road_crown_pct",0,8),("road_offset",-3,3),("drain_depth",0,1.5),("drain_width",.3,4)):
            value=getattr(self,attr)
            if type(value) not in (int,float) or not low<=value<=high:
                raise ValueError(f"{attr} 超出支持范围 {low}–{high}。")
        if self.road_environment not in ENVIRONMENTS or self.road_markings not in ("auto", "off"):
            raise ValueError("请选择支持的道路预设和标线模式。")
        if self.scenery_assets not in ("auto", "bundled"):
            raise ValueError("请选择本机 AC 赛道素材或内置素材。")
        if (not isinstance(self.asset_track, str) or len(self.asset_track) > 128
                or self.asset_track in (".", "..") or re.search(r'[\\/:*?"<>|\x00-\x1f]', self.asset_track)):
            raise ValueError("请选择本机 AC 赛道目录名。")
        if self.width_compensation is not None and (type(self.width_compensation) not in (int, float)
                                                    or not 1 <= self.width_compensation <= 1.6):
            raise ValueError("估算路宽补偿系数须为 1.00–1.60。")
        if not isinstance(self.road_material, str) or self.road_material not in ROAD_MATERIALS:
            raise ValueError("路面材质请选择 " + "、".join(ROAD_MATERIALS) + "。")
        if not isinstance(self.ground_material, str) or self.ground_material not in GROUND_MATERIALS:
            raise ValueError("地表材质须为 grass、earth 或 rock。")
        validate_scatter(self.vegetation_density, self.vegetation_distribution)
        if self.drive_width_min is not None and (type(self.drive_width_min) not in (int, float)
                                                 or not 0 <= self.drive_width_min <= 60):
            raise ValueError("机动车道最小通行宽度须为 0–60 米。")
        if self.terrain_coverage not in ("auto", "full", "corridor"):
            raise ValueError("地形覆盖须为 auto、full 或 corridor。")
        if type(self.corridor_threshold_km) not in (int,float) or not isfinite(self.corridor_threshold_km) or self.corridor_threshold_km <= 0:
            raise ValueError("长线路阈值须大于 0 公里。")
        if type(self.corridor_radius_m) not in (int,float) or not 1 <= self.corridor_radius_m <= 200:
            raise ValueError("道路每侧的地形覆盖距离须为 1–200 米。")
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
    width_decision: RoadWidth | None = None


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


def network_sections(network, frame, extent, options, road_scope, progress=None, *, urban=None, nearby=None):
    classes = ROAD_CLASSES if road_scope == "all" else MOTOR_CLASSES
    if urban is None:
        urban = urban_ways(network, frame, progress) if options.road_environment == "auto" else set()
    for index, way in enumerate(network.ways):
        if progress is not None and index % 64 == 0:
            update(progress, index / len(network.ways) * 100, f"正在裁剪道路 {index:,}/{len(network.ways):,}")
        kind = way.tags.get("highway")
        if kind not in classes:
            continue
        run = []
        groups = []
        for i, node_id in enumerate(way.nodes):
            if i and i % 1024 == 0:
                checkpoint(progress)
            point = network.nodes.get(node_id)
            if point is None:
                if len(run) >= 2:
                    groups.append(run)
                run = []
            else:
                run.append(frame.to_xz(point))
        if len(run) >= 2:
            groups.append(run)
        width = resolve_width(way.tags, options, options.drive_width_min, near_houses=way.id in urban,way_id=way.id)
        for group in groups:
            for line in lines(as_line(group).intersection(extent)):
                section=RoadSection(way.id, line, width.metres, layer_of(way.tags), kind in MOTOR_CLASSES, width)
                yield from nearby.sections(section,options.drive_width_min) if nearby else (section,)


def route_sections(network, routes, frame, extent, options, progress=None, *, minimum=None, urban=(), nearby=None):
    way_tags = {way.id: way.tags for way in network.ways}
    for route in routes:
        checkpoint(progress)
        sections = []
        points = [frame.to_xz(point) for point in route.points]
        if len(route.way_ids) != len(points) - 1:
            raise ValueError("路线的道路编号与点位数不匹配。")
        start = 0
        for end in range(1, len(points)):
            if end % 512 == 0:
                checkpoint(progress)
            current = route.way_ids[start]
            if end < len(route.way_ids) and route.way_ids[end] == current:
                continue
            tags = way_tags.get(current, {})
            width = resolve_width(tags, options, minimum, near_houses=current in urban,way_id=current)
            original = as_line(points[start:end+1])
            clip = original if extent.buffer(1e-7).covers(original) else original.intersection(extent)
            for line in lines(clip):
                section=RoadSection(current, line, width.metres, layer_of(tags), width_decision=width)
                sections.extend(nearby.sections(section,minimum) if nearby else (section,))
            start = end
        yield sections


def align_guided_path(path, original, rounded):
    """Use the actual built axis under each ordered OSM edge, including repeated visits."""
    by_way = defaultdict(list)
    for source, target in zip(original, rounded):
        by_way[source.way_id].append((source.line, target.line))
    result = []
    for road in path:
        track = []
        points = list(road.line.coords)
        for a,b in zip(points,points[1:]):
            if a == b:
                continue
            middle = Point((a[0]+b[0])/2,(a[1]+b[1])/2)
            pairs = by_way[road.way_id]
            if not pairs:
                raise ValueError("指定走线的 OSM 道路未包含在所选范围中。")
            source, target = min(pairs, key=lambda pair:pair[0].distance(middle))
            start, end = Point(a), Point(b)
            s,t = target.project(start), target.project(end)
            if not source.is_ring:
                first,last = Point(source.coords[0]),Point(source.coords[-1])
                s = 0 if first.distance(start)<.001 else target.length if last.distance(start)<.001 else s
                t = 0 if first.distance(end)<.001 else target.length if last.distance(end)<.001 else t
            direct = substring(target,s,t)
            segment = list(direct.coords)
            if source.is_ring:
                # One real OSM edge can cross the ring's arbitrary station zero.
                wrap = [*substring(target,s,0 if s<t else target.length).coords,
                        *list(substring(target,target.length if s<t else 0,t).coords)[1:]]
                if len(wrap) > 1 and LineString(wrap).distance(middle) < direct.distance(middle)-.01:
                    segment = wrap
            for p in segment:
                if not track or hypot(track[-1][0]-p[0],track[-1][1]-p[1]) > 1e-6:
                    track.append(p)
        if len(track) > 1:
            result.append(replace(road,line=LineString(track)))
    return result


def fixed_stations(roads, stops):
    """Insert interior snapped markers before rounding the full-area road graph."""
    if not stops:
        return roads
    points = [Point(p) for p in stops]
    tree = STRtree(points)
    result = []
    for road in roads:
        near = tree.query(road.line,predicate="dwithin",distance=.00001)
        if len(near):
            coords = list(road.line.coords)
            stations = chainage(coords)
            visits = list(zip(stations,coords))
            for i in near:
                station = road.line.project(points[int(i)])
                index = bisect_right(stations,station)
                if not any(abs(s-station)<.00001 for s in stations[max(0,index-1):index+1]):
                    visits.append((station,road.line.interpolate(station).coords[0]))
            if len(visits) > len(coords):
                road = replace(road,line=LineString([p for _,p in sorted(visits)]))
        result.append(road)
    return result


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


def route_profiles(routes, elevation, settings, progress=None):
    """Smooth an entire path before slicing the slope back onto the OSM ways."""
    profiles = {}
    for sections in routes:
        items = []
        stations, heights = [], []
        for section in sections:
            checkpoint(progress)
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
    def __init__(self, sections, elevation, settings, fitted, progress=None):
        self.sections = tuple(sections)
        self.tree = STRtree([r.line for r in self.sections])
        self.curves = []
        for section in self.sections:
            checkpoint(progress)
            if id(section) in fitted:
                self.curves.append(fitted[id(section)])
                continue
            points, distances = section_stations(section, settings.road_step)
            values = [elevation(x, z) for x, z in points]
            if section.layer:
                values = [height + LAYER_HEIGHT * section.layer * min(1.0, d / 30, (distances[-1] - d) / 30)
                          for height, d in zip(values, distances)]
            self.curves.append((distances, values))

    def nearest(self, point, *, distance=True):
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
        return section, height, section.line.distance(point) if distance else None

    def height(self, x, z):
        return self.nearest(Point(x, z), distance=False)[1]


def material_mesh(shapes, height, name, material, progress=None):
    positions = []
    faces = []
    vertices = {}
    normals = []

    def at(x, z):
        point = (round(x, 7), round(z, 7))
        index = vertices.get(point)
        if index is None:
            index = vertices[point] = len(positions)
            positions.append((point[0], height(*point), point[1]))
            normals.append([0.0, 0.0, 0.0])
        return index

    polygons = (part for shape in shapes for part in polygon_parts(shape))
    while batch := list(islice(polygons,96)):
        checkpoint(progress)
        triangles = get_parts(constrained_delaunay_triangles(batch))
        for a,b,c,_ in get_coordinates(triangles).reshape(-1,4,2).tolist():
            signed = (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
            if abs(signed)<1e-8:
                continue
            ia = at(*a)
            if signed>0:
                b,c=c,b
            ib,ic=at(*b),at(*c)
            if ia==ib or ia==ic or ib==ic:
                continue
            face=(ia,ib,ic)
            faces.append(face)
            x,y,z=positions[ia]
            q,r=positions[ib],positions[ic]
            ux,uy,uz=q[0]-x,q[1]-y,q[2]-z
            vx,vy,vz=r[0]-x,r[1]-y,r[2]-z
            nx,ny,nz=uy*vz-uz*vy,uz*vx-ux*vz,ux*vy-uy*vx
            for index in face:
                normal=normals[index]
                normal[0]+=nx
                normal[1]+=ny
                normal[2]+=nz
    if not faces:
        return None
    unit = []
    for index, vector in enumerate(normals):
        if index % 1024 == 0:
            checkpoint(progress)
        size = max(1e-9, sqrt(sum(value * value for value in vector)))
        unit.append(tuple(axis / size for axis in vector))
    # The repaired pavement spans a larger area than the fine aggregate swatch.
    scale = 1/6.6 if material == "road_patched" else .25
    return Mesh(name, material, tuple(positions), tuple(faces), tuple(unit),
                tuple((x * scale, z * scale) for x, _, z in positions))


class SceneGrid:
    def __init__(self, extent, target_step):
        self.west, self.north, east, south = extent.bounds
        width, height = east - self.west, south - self.north
        self.extent = extent
        self.irregular = not extent.equals(extent.envelope)
        # Keep useful detail along a thin road even when its diagonal envelope spans many kilometres.
        step = max(target_step, sqrt(extent.area / MAX_CELLS),
                   extent.length / MAX_CELLS, max(width, height) / (8192 if self.irregular else 480))
        self.nx, self.nz = max(1, ceil(width / step)), max(1, ceil(height / step))
        self.dx, self.dz = width / self.nx, height / self.nz
        self._cells = {}
        self._rows = {}
        self._inside = prep(extent)

    def _columns(self, row):
        if not self.irregular:
            return ((0, self.nx),)
        if row not in self._rows:
            z = self.north + row*self.dz
            strip = box(self.west-1, z, self.west+self.nx*self.dx+1, z+self.dz)
            intervals = []
            for part in polygon_parts(self.extent.intersection(strip)):
                left, _, right, _ = self._window(part.bounds)
                intervals.append((left,right))
            merged = []
            for left, right in sorted(intervals):
                if merged and left <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
                else:
                    merged.append((left,right))
            self._rows[row] = merged
        return self._rows[row]

    def _window(self, bounds):
        left, top, right, bottom = 0, 0, self.nx, self.nz
        if bounds:
            x0, z0, x1, z1 = bounds
            left, right = max(0, floor((x0 - self.west) / self.dx)), min(self.nx, ceil((x1 - self.west) / self.dx))
            top, bottom = max(0, floor((z0 - self.north) / self.dz)), min(self.nz, ceil((z1 - self.north) / self.dz))
        return left, top, right, bottom

    def cell_count(self, bounds=None):
        left, top, right, bottom = self._window(bounds)
        if not self.irregular:
            return max(0, right - left) * max(0, bottom - top)
        return sum(max(0, min(end,right)-max(start,left)) for row in range(top,bottom)
                   for start,end in self._columns(row))

    def cells(self, bounds=None):
        left, top, right, bottom = self._window(bounds)
        for j in range(top, bottom):
            z0, z1 = self.north + self.dz * j, self.north + self.dz * (j + 1)
            for start,end in self._columns(j):
                for i in range(max(left,start), min(right,end)):
                    key = i, j
                    if key not in self._cells:
                        x0, x1 = self.west + self.dx * i, self.west + self.dx * (i + 1)
                        cell = box(x0, z0, x1, z1)
                        if self.irregular and not self._inside.covers(cell):
                            cell = cell.intersection(self.extent)
                        self._cells[key] = cell
                    cell = self._cells[key]
                    if not cell.is_empty:
                        yield cell


def road_cells(grid, shape, progress=None):
    prepared = prep(shape)
    bounds = shape.bounds
    total = grid.cell_count(bounds)
    for index, cell in enumerate(grid.cells(bounds)):
        if progress is not None and index % 32 == 0:
            update(progress, index / total * 100, f"正在生成道路网格 {index:,}/{total:,}")
        if prepared.intersects(cell):
            yield cell.intersection(shape)


def terrain_cells(grid, hole, progress=None):
    prepared = prep(hole)
    total = grid.cell_count()
    for index, cell in enumerate(grid.cells()):
        if progress is not None and index % 32 == 0:
            update(progress, index / total * 100, f"正在生成地形网格 {index:,}/{total:,}")
        yield cell.difference(hole) if prepared.intersects(cell) else cell


def build_scene(bounds: Bounds, elevation, *, network=None, routes=(), mode="area",
                roads=True, terrain=True, road_scope="motor", settings=None, name="OSM Road Scene", progress=None,
                extent=None, coverage=None, width_network=None):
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
    east_scale, north_scale = frame.east_scale, frame.north_scale
    if extent is None:
        extent = SelectionArea(bounds).metric()

    @lru_cache(maxsize=300000)
    def surface(x, z):
        lat, lon = frame.lat - z / north_scale, frame.lon + x / east_scale
        altitude = elevation.height(min(bounds.north, max(bounds.south, lat)),
                                    min(bounds.east, max(bounds.west, lon)))
        if altitude is None or not isfinite(altitude):
            raise ValueError(f"选择范围存在高程缺口（{lat:.5f}, {lon:.5f}）。请补齐 DEM 后继续。")
        return altitude

    layers = defaultdict(list)
    fitted = {}
    if roads:
        update(progress, 0, "正在整理道路与高程剖面")
        context = width_network or network
        urban = urban_ways(context, frame, progress) if settings.road_environment == "auto" else set()
        nearby = NeighborWidths(context,frame,settings,progress) if settings.road_width is None else None
        paths = tuple(route_sections(network, routes, frame, extent, settings, progress,
                                     minimum=settings.drive_width_min, urban=urban, nearby=nearby))
        if mode == "area":
            sections = network_sections(network, frame, extent, settings, road_scope, progress_section(progress, 0, 16), urban=urban, nearby=nearby)
        else:
            sections = (section for path in paths for section in path)
        if settings.road_profile != "legacy":
            sections = list(sections)
            stops = set()
            for route in routes:
                stops.update((frame.to_xz(route.points[0]),frame.to_xz(route.points[-1])))
                for lat,lon in (route.provenance or {}).get("ordered_snaps_wgs84", ()):
                    stops.add(frame.to_xz(GeoPoint(lat,lon)))
            if mode == "area":
                sections = fixed_stations(sections, stops)
            rounded = rounded_alignments(sections, extent=extent, protected=stops)
            if routes and mode == "area":
                paths = tuple(align_guided_path(path, sections, rounded) for path in paths)
            elif routes:
                by_id = {id(original): new for original,new in zip(sections,rounded)}
                paths = tuple([by_id[id(road)] for road in path] for path in paths)
            sections = rounded
        if settings.road_profile == "legacy" and routes and mode != "area":
            fitted = route_profiles(paths, surface, settings, progress)
        for road in sections:
            layers[road.layer].append(road)
        if not layers:
            raise ValueError("所选范围没有符合当前筛选条件的 OSM 道路。")

    meshes, masks, profiles = [], {}, {}
    trimmed = conflicts = 0
    if settings.road_environment == "mountain" and settings.road_profile != "legacy" and 0 in layers:
        from .road_corridor import fit_mountain_clearance
        layers[0],trimmed,conflicts = fit_mountain_clearance(layers[0],settings.drive_width_min,progress)
    all_roads = [r for group in layers.values() for r in group]
    engineered = settings.road_profile != "legacy" and bool(all_roads)
    natural = settings.road_profile == "terrain" and bool(all_roads)
    if settings.fit_survey and (not natural or 0 not in layers):
        raise ValueError("实测修正需要选中地面道路。")
    if natural:
        samples = [(*frame.to_xz(GeoPoint(lat,lon)),h) for lat,lon,h in settings.survey] if settings.fit_survey else []
        base_profile = (TerrainProfile(layers[0],surface,settings.road_step,progress=progress,grade=settings.terrain_grade,
                                       mountain=settings.road_environment=='mountain',samples=samples)
                        if 0 in layers else None)
    else:
        base_profile = BaseProfile(all_roads, surface, settings, progress) if engineered else None
    from .deck_fit import Blend,regular_panels,inspect_mesh
    decks = {}
    diagnostics = []
    if engineered:
        masks = layered_footprints(layers, extent, settings.road_step, progress)
    road_key, ground_key = ROAD_MATERIALS[settings.road_material], GROUND_MATERIALS[settings.ground_material]
    road_prefix, ground_prefix = MATERIALS[road_key][0], MATERIALS[ground_key][0]
    grid = SceneGrid(extent, settings.terrain_step)
    markings = MarkingPlan(settings.road_markings, settings.transverse_markings)
    draw_paint = roads and (settings.road_markings == "auto" or settings.transverse_markings) and road_key != "road_gravel"
    if draw_paint:
        markings.read_network(network, all_roads, frame, layer_of, progress)
    road_end = 59 if terrain else 84
    for i, (layer, sections) in enumerate(sorted(layers.items(),key=lambda pair:(abs(pair[0]),pair[0]))):
        start, end = (16 + n / len(layers) * (road_end - 16) for n in (i, i + 1))
        step = progress_section(progress, start, end)
        update(step, 0, "正在生成道路轮廓")
        if engineered:
            mask = masks[layer]
        else:
            polygons = [r.line.buffer(r.width / 2, quad_segs=4) for r in sections]
            mask = unary_union(polygons).intersection(extent).segmentize(settings.road_step)
        if natural:
            curves = (TerrainProfile(sections,surface,settings.road_step,layer,all_roads,step,ground=base_profile)
                      if layer else base_profile)
        else:
            curves = (LayerProfile(base_profile, layer, sections, all_roads, settings, step) if engineered
                      else RoadHeights(sections, surface, settings, fitted, step))
        if natural and curves.constant is None and not mask.is_empty:
            curves=Blend(curves,sections,mask,settings.corner_fit)
        if engineered and (settings.road_crown_pct or settings.road_offset):
            curves = RoadSectionHeight(curves, sections, settings.road_crown_pct, settings.road_offset)
        portals,portal=0,None
        if layer and natural and 0 in decks:
            from .deck_fit import join_portals
            portals,portal=join_portals(curves,sections,layers[0],profiles[0],decks[0])
        profiles[layer] = curves
        if mask.is_empty:
            continue
        if engineered and curves.constant is None:
            spacing=max(.85,min(3.,settings.road_step*.66),sqrt(mask.area/180000))
            shapes=regular_panels(road_cells(grid,mask,step),spacing,step)
        else:
            shapes = road_cells(grid, mask, step)
        masks[layer] = mask
        mesh = material_mesh(shapes, curves.height, f"{road_prefix}_L{layer}", road_key, step)
        if mesh is not None:
            from .deck_fit import fair_edges,bind_deck
            shift=0.
            if engineered and curves.constant is None:
                mesh,shift=fair_edges(mesh,settings.corner_fit,step,settings.road_crown_pct,portal)
                if natural and shift:bind_deck(curves,mesh)
            diagnostics.append({**inspect_mesh(mesh,layer,frame),"adjustment_m":shift,"matched_portals":portals})
            decks[layer] = mesh
            meshes.append(mesh)
            if draw_paint:
                update(step, 100, "正在绘制道路标线")
                meshes.extend(markings.for_layer(sections, mesh, mask, layer, step))

    from .districts import Districts
    districts=Districts(settings,width_network or network,frame,extent,masks,progress)
    roadside_counts = {}
    ground = None
    blend = settings.side_blend
    if terrain:
        terrain_progress = progress_section(progress, road_end if roads else 0, 84)
        hole = masks.get(0, box(0, 0, 0, 0).buffer(0))
        ground_curves = profiles.get(0)
        seam_distance = nextafter(1e-6, 0)

        def terrain_y(x, z):
            base = surface(x, z)
            if ground_curves is None:
                return base
            point = Point(x, z)
            if dwithin(hole, point, seam_distance):
                return ground_curves.nearest(point, distance=False)[1]
            if settings.side_blend <= 0:
                return base
            nearest = ground_curves.nearest(point)
            road, height, distance = nearest
            offset = max(0, distance - road.width / 2)
            mix = min(1., offset / settings.side_blend)
            mix = mix * mix * (3 - 2 * mix)
            return height + (base - height) * mix

        if engineered:
            # Cut a visible, driveable open trench for a negative layer. A
            # crossing surface on another level stays independent of that cut.
            hole = unary_union([shape for level, shape in masks.items() if level <= 0])
            corridor = unary_union(list(masks.values()))
            portal_masks = {}
            if natural:
                portal_masks = {k:portal_footprint(getattr(profiles[k],"profile",profiles[k]), masks[k], max(r.width for r in layers[k]))
                                for k in masks if k < 0}
                openings = list(portal_masks.values())
                if 0 in masks:
                    openings.append(masks[0])
                hole = unary_union(openings)
                corridor = hole
            if base_profile is not None and base_profile.flat and blend:
                maximum_cut = max(abs(surface(*r.line.interpolate(.5, normalized=True).coords[0])-base_profile.level)
                                  for r in all_roads)
                blend = max(blend, min(3*blend, 2*maximum_cut))
            # Distance to the actual pavement polygon includes varying widths
            # and junctions. An index of its short boundary pieces avoids a
            # whole-route projection for every remote DEM vertex.
            from .road_profile import components
            borders = []
            for boundary in components(corridor.boundary) if not corridor.is_empty else ():
                pts = list(boundary.coords)
                borders.extend(LineString(pts[j:j+25]) for j in range(0,len(pts)-1,24))
            boundary_index = STRtree(borders)
            region = prep(corridor)
            negative = [(portal_masks.get(k,masks[k]),profiles[k]) for k in masks if k < 0
                        and not portal_masks.get(k,masks[k]).is_empty]
            def engineered_ground(x, z):
                p = Point(x, z)
                if region.intersects(p):
                    distance = 0.
                else:
                    edge = int(boundary_index.nearest(p))
                    distance = borders[edge].distance(p)
                drainage = settings.drain_width if settings.drain_depth else 0.
                if distance > SHOULDER+drainage+blend+1e-6:
                    return surface(x,z)
                deck = profiles[0].height(x,z) if 0 in profiles else base_profile.at(p) if base_profile else surface(x,z)
                if negative:
                    candidates = [(mask.distance(p), sampler) for mask, sampler in negative]
                    closest, sampler = min(candidates, key=lambda pair: pair[0])
                    # Ground-level decks own their crossing and meet their
                    # shoulders. Outside that deck the lower portal stays open.
                    if closest <= distance + 1e-6 and (0 not in masks or masks[0].distance(p) > closest+1e-6):
                        deck = sampler.height(x,z)
                if distance <= SHOULDER+1e-6:
                    return deck
                if drainage and distance < SHOULDER+drainage:
                    fraction = (distance-SHOULDER)/drainage
                    return deck-settings.drain_depth*(1-abs(2*fraction-1))
                t = min(1.,max(0.,(distance-SHOULDER-drainage)/blend)) if blend else 1.
                mix = t if settings.side_transition == "linear" else t*t if settings.side_transition == "steep" else ease(t)
                return deck+(surface(x,z)-deck)*mix
            if corridor.is_empty:
                ground_shapes, ground_y = grid.cells(), surface
            else:
                ground_shapes = ground_cells(grid,hole,corridor,SHOULDER,blend,terrain_progress,
                                             drain=settings.drain_width if settings.drain_depth else 0.)
                ground_y = engineered_ground
        else:
            ground_shapes, ground_y = terrain_cells(grid,hole,terrain_progress), terrain_y
        ground_shapes, ground_y=districts.shoreline(ground_shapes,ground_y,material_mesh,terrain_progress,meshes)
        ground = material_mesh(ground_shapes, ground_y, f"{ground_prefix}_TERRAIN", ground_key, terrain_progress)
        if ground is not None:
            if settings.roadside_kit and 0 in masks:
                from .landscape import split_slopes, furnish
                meshes.extend(split_slopes(ground,progress))
                items,roadside_counts = furnish(ground,masks,max(grid.dx,grid.dz),progress,districts.reserved.union(unary_union([g for _,g in districts.blocks]+[g for g,_ in districts.outlines])))
                meshes.extend(items)
            else:
                meshes.append(ground)
    if not meshes:
        raise ValueError("当前范围未生成可导出的网格。")

    center = ()
    distances = (0.0,)
    width = settings.road_width or 6.2
    datum = min(point[1] for mesh in meshes for point in mesh.positions)
    bridge_counts = {}
    extra_spans = []
    if engineered and settings.bridge_assets:
        update(progress, 84, "正在装配桥梁与跨路天桥")
        included = {road.way_id for road in all_roads}
        extra_spans = []
        # Only resolve annotated crossings already present in the source data.
        # A pedestrian bridge may be present even in a motor-only selection.
        for way in context.ways:
            if way.id in included or layer_of(way.tags) <= 0:
                continue
            kind = way.tags.get("highway")
            if kind not in ROAD_CLASSES or any(p not in context.nodes for p in way.nodes):
                continue
            axis = as_line([frame.to_xz(context.nodes[p]) for p in way.nodes])
            motor = kind in MOTOR_CLASSES
            width = resolve_width(way.tags, settings, None).metres if motor else 2.7
            for line in lines(axis.intersection(extent)):
                if any(k < layer_of(way.tags) and line.intersects(mask) for k,mask in masks.items()):
                    extra_spans.append(RoadSection(way.id,line,width,layer_of(way.tags),motor))
        if extra_spans or any(k>0 for k in layers):
            structures,bridge_counts = bridge_kit(layers,masks,profiles,ground,surface,extra_spans,
                                                  settings.guardrails,progress)
            meshes.extend(structures)
    spans=unary_union([r.line.buffer(r.width/2) for r in extra_spans])
    if ground and (districts.blocks or districts.outlines):
        update(progress,84,"正在按分区布置建筑")
        meshes.extend(districts.populate(ground,max(grid.dx,grid.dz),all_roads,spans,progress))
    reserved=districts.reserved.union(spans)
    forest_area=extent.difference(reserved.buffer(.6)) if not reserved.is_empty else extent
    tree_count, rail_length = 0, 0.0
    tree_instances = []
    if settings.vegetation and forest_area.area>1:
        step = progress_section(progress, 84, 90)
        update(step, 0, "正在准备植被落点")
        tree_surface = GroundTriangles(ground, max(grid.dx, grid.dz), step).height if ground else surface
        vegetation_footprint = (road_footprint(m for m in meshes if is_road(m.material))
                                if roads and settings.vegetation_density else None)
        extras, tree_count = plant_trees(forest_area, masks, tree_surface, repr(bounds.as_tuple()), step,
                                        density=settings.vegetation_density, distribution=settings.vegetation_distribution,
                                        instances=tree_instances, footprint=vegetation_footprint)
        meshes.extend(extras)
    if settings.guardrails and roads:
        step = progress_section(progress, 90 if settings.vegetation else 84, 96)
        barriers, rail_length = build_guardrails(extent, layers, masks, profiles, step, engineered=engineered)
        if barriers is not None:
            meshes.append(barriers)
    update(progress, 96, "正在整理网格与赛道布局")
    layouts = {}
    driving = [section for group in layers.values() for section in group if section.motor]
    if driving:
        section = max(driving, key=lambda s: (s.layer == 0, s.line.length))
        chosen_layer = section.layer
        width = section.width
        if routes:
            if any(not path for path in paths):
                raise ValueError("道路段过短，无法生成出生点。")
            if engineered or mode == "area":
                for path in paths:
                    for road in path:
                        points, metres = section_stations(road, settings.road_step)
                        sampler = profiles[road.layer]
                        fitted[id(road)] = metres, [sampler.height(x,z) for x,z in points]
            center, distances = drive_path(paths[0], fitted, settings.road_step)
            width = paths[0][0].width
            if len(paths) == 2:
                back, back_distances = drive_path(paths[1], fitted, settings.road_step)
                for key, positions, metres, path in (("outbound", center, distances, paths[0]),
                                                     ("return", back, back_distances, paths[1])):
                    layouts[key] = {"centerline": [(x, y - datum, z) for x, y, z in positions],
                                    "distances": metres, "width": path[0].width}
        else:
            # Start inside the playable pavement instead of at a cut edge. Keep
            # a full car's lateral clearance when the selection slices along a road.
            safe = masks[chosen_layer].buffer(-min(2., width*.3))
            safe_test = prep(safe)
            axis = None
            for road in sorted((r for r in driving if r.layer==chosen_layer),key=lambda r:r.line.length,reverse=True):
                if axis is not None and axis.length >= road.line.length:
                    break
                candidate = road.line if safe_test.covers(road.line) else road.line.intersection(safe)
                for part in lines(candidate):
                    if axis is None or part.length > axis.length:
                        section, axis = road, part
            if axis is None:
                raise ValueError("选区中缺少可安全放置车辆的路面，请扩大选区或增加机动车道路宽度。")
            width = section.width
            inset = min(5., axis.length * .12)
            axis = substring(axis, inset, axis.length-inset)
            positions = [(x, profiles[chosen_layer].height(x,z), z)
                         for x, z in axis.segmentize(settings.road_step).coords]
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
        "drive_width_min_m": settings.drive_width_min if roads else None,
        "driving_width_range_m": [min(s.width for s in driving),max(s.width for s in driving)] if driving else None,
        "road_scope": road_scope if roads else None,
        "osm_ways": len({section.way_id for group in layers.values() for section in group}),
        "road_layers": sorted(layers), "road_footprint_m2": sum(mask.area for mask in masks.values()),
        "terrain_requested_step_m": settings.terrain_step if terrain else None,
        "terrain_cell_m": [grid.dx, grid.dz] if terrain else None,
        "mesh_faces": sum(len(mesh.triangles) for mesh in shifted),
        "route_lengths_m": [route.length_m for route in routes],
        "vegetation_count": tree_count, "guardrail_length_m": rail_length,
        "deck_audit":diagnostics,"districts":districts.stats,
        "no_plant":reserved.__geo_interface__ if not reserved.is_empty else None,
        "bridge_assets": bridge_counts, "roadside_assets":roadside_counts,
        "vegetation_density": settings.vegetation_density if settings.vegetation else 0,
        "vegetation_distribution": settings.vegetation_distribution, "plant_instances": tree_instances,
        "road_profile": settings.road_profile if roads else None,
        "road_markings": markings.stats,
        "bend_rounding": "lane-constrained-curvature-transition" if engineered else None,
        "vertical_transition_radius_m":base_profile.transition_radius_m if natural and base_profile is not None else (18. if natural else None),
        "terrain_grade_target":settings.terrain_grade if natural else None,
        "road_level_m": base_profile.level if base_profile is not None and base_profile.flat else None,
        "elevation_comparison": compare_profile(center,distances,decks,surface,frame,settings.survey,
                                               settings.road_step,progress),
        "vertical_fit":getattr(base_profile,"fit",None),
        "dem_impulse_repairs": getattr(base_profile, "repairs", 0),
        "session_type":settings.session_type,
        "layout_points":locate_markers(settings.layout_points,all_roads,decks,frame,datum,progress),
        "cross_section":{"crown_percent":settings.road_crown_pct,"road_offset_m":settings.road_offset,
                         "drain_depth_m":settings.drain_depth,"drain_width_m":settings.drain_width,
                         "side_transition":settings.side_transition},
        "shoulder_width_m": SHOULDER if engineered and terrain else None,
        "terrain_blend_m": blend if roads and terrain else None,
        "layer_height_m": LAYER_HEIGHT if any(layers) else None,
        "short_layer_approaches": sum(getattr(p, "short_approaches", 0) for p in profiles.values()),
        "road_material": settings.road_material if roads else None,
        "ground_material": settings.ground_material if terrain else None,
        "surface_materials": surface_sources(road_key if roads else None, ground_key if terrain else None),
        "scenery_source": "规则生成的装饰树木与路侧护栏，位置未经实地测绘。" if tree_count or rail_length else None,
        "layouts": layouts,
        "coverage": coverage,
        "coverage_note": ("地面道路高程沿选中道路的中心线从 DEM 估算。桥面和洞内按出入口和分层估算。"
                          if natural else "OSM centreline geometry. Ground-level roads share one elevation in flat mode. "
                     "Tagged layers use a nominal 4.5 m separation and eased connecting ramps; "
                     "negative layers are open cuts. Widths, gradients and materials may be design choices."
                     if engineered else "Terrain follows the DEM; legacy road grades use the original fitting algorithm."),
    }
    names = {way.id:way.tags for way in network.ways} if network else {}
    features = []
    seen = set()
    measured_roads = defaultdict(list)
    width_sources = defaultdict(int)
    compensated = floored = 0
    width_factors = set()
    for road in all_roads:
        if not road.motor:
            continue
        key = (road.way_id, road.line.normalize().wkb)
        if key in seen:
            continue
        seen.add(key)
        tags = names.get(road.way_id, {})
        decision = road.width_decision
        evidence = {}
        if decision is not None:
            evidence = {"width_source": decision.source, "base_width_m": decision.base,
                        "width_factor": decision.factor, "minimum_applied": decision.minimum_applied,
                        "design_lanes": decision.lanes, "width_environment": decision.environment}
            if decision.paved_margin:
                evidence["paved_margin_m"] = decision.paved_margin
                evidence["width_reference"] = "mountain_standard"
            if decision.clearance_trim:
                evidence["clearance_trim_m"] = decision.clearance_trim
            if decision.anchors:
                evidence["width_anchor_osm_way_ids"]=list(decision.anchors)
            width_sources[decision.source] += 1
            if decision.factor > 1:
                compensated += 1
                width_factors.add(decision.factor)
            floored += int(decision.minimum_applied)
        points = [[frame.lon+x/east_scale, frame.lat-z/north_scale] for x,z in road.line.coords]
        features.append({"type": "Feature",
                         "geometry": {"type": "LineString", "coordinates": points},
                         "properties": {"osm_way_id": road.way_id, "name": tags.get("name",""),
                                        "highway": tags.get("highway","road"), "width_m": road.width,
                                        "layer": road.layer, "length_m": round(road.line.length,2), **evidence}})
        measured_roads[road.layer].append(road.line)
    details["network_length_m"] = round(sum(unary_union(axes).length for axes in measured_roads.values()),2)
    if features:
        details["road_widths"] = {"sources": dict(width_sources), "trimmed": trimmed, "tight_zones": conflicts, "compensated_sections": compensated,
                                  "factors": sorted(width_factors), "minimum_applied_sections": floored,
                                  "environment": settings.road_environment}
    details["width_sections"] = [
        {k:f["properties"][k] for k in ("osm_way_id","name","highway","width_m","width_source","paved_margin_m","clearance_trim_m") if k in f["properties"]}
        for f in features
    ]
    details["road_network"] = {"type":"FeatureCollection", "features":features}
    update(progress, 100, "场景建模完成")
    return model, details
