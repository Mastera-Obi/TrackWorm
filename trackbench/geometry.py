"""Build road corridors and terrain in Assetto Corsa's metre coordinate system."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
import math
from statistics import median
from typing import Iterable

from .backend.progress import checkpoint, section, update
from .materials import surface_sources
from .route import DEMO_SOURCE, GeoPoint, HeightTile, METRES_PER_DEGREE, Route, longitude_delta


Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class Settings:
    width: float = 8.0
    closed: bool = True
    spacing: float = 3.0
    terrain: bool = True
    guardrails: bool = False


@dataclass(frozen=True)
class Mesh:
    name: str
    material: str
    positions: tuple[Vec3, ...]
    triangles: tuple[tuple[int, int, int], ...]
    normals: tuple[Vec3, ...]
    uvs: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class TrackModel:
    name: str
    source: str
    closed: bool
    width: float
    centerline: tuple[Vec3, ...]
    distances: tuple[float, ...]
    meshes: tuple[Mesh, ...]
    elevation_source: str
    local_assets: dict = field(default_factory=dict, repr=False)

    @property
    def length(self) -> float:
        return self.distances[-1]


@dataclass(frozen=True)
class _Projection:
    origin: GeoPoint
    longitude_scale: float

    @staticmethod
    def for_origin(origin: GeoPoint) -> _Projection:
        longitude_scale = METRES_PER_DEGREE * max(
            0.000001, math.cos(math.radians(origin.lat))
        )
        return _Projection(origin, longitude_scale)

    def planar(self, point: GeoPoint) -> tuple[float, float]:
        east = longitude_delta(self.origin.lon, point.lon) * self.longitude_scale
        south = (self.origin.lat - point.lat) * METRES_PER_DEGREE
        return east, south

    def geographic(self, east: float, south: float) -> tuple[float, float]:
        latitude = self.origin.lat - south / METRES_PER_DEGREE
        longitude = (self.origin.lon + east / self.longitude_scale + 180) % 360 - 180
        return latitude, longitude


def _tile_height(tiles: tuple[HeightTile, ...], lat: float, lon: float) -> float | None:
    for tile in tiles:
        height = tile.sample(lat, lon)
        if height is not None:
            return height
    return None


def _horizontal(first: Vec3, second: Vec3) -> float:
    return math.hypot(second[0] - first[0], second[2] - first[2])


def _chain(points: Iterable[Vec3], measure) -> tuple[float, ...]:
    cursor = iter(points)
    previous = next(cursor)
    distances = [0.0]
    for point in cursor:
        distances.append(distances[-1] + measure(previous, point))
        previous = point
    return tuple(distances)


def _lerp(first: Vec3, second: Vec3, part: float) -> Vec3:
    return (
        first[0] + (second[0] - first[0]) * part,
        first[1] + (second[1] - first[1]) * part,
        first[2] + (second[2] - first[2]) * part,
    )


def _interpolate_missing(heights, stations, cycle=None):
    knots = [(station, height) for station, height in zip(stations, heights) if height is not None]
    if not knots:
        return [0.0] * len(stations), 0.0
    datum = min(height for _, height in knots)
    if cycle is not None:
        knots = [(knots[-1][0] - cycle, knots[-1][1]), *knots,
                 (knots[0][0] + cycle, knots[0][1])]
    keys = [knot[0] for knot in knots]
    filled = []
    for station, height in zip(stations, heights):
        if height is None:
            right = bisect_right(keys, station)
            left_point = knots[max(0, right - 1)]
            right_point = knots[min(right, len(knots) - 1)]
            delta = right_point[0] - left_point[0]
            part = (station - left_point[0]) / delta if delta else 0.0
            height = left_point[1] + (right_point[1] - left_point[1]) * part
        filled.append(height)
    return filled, datum


def _resolved_controls(route: Route, projection: _Projection, closed: bool,
                       tiles: tuple[HeightTile, ...], progress=None):
    positions = []
    heights = []
    has_route_height = False
    has_tile_height = False
    for i, point in enumerate(route.points):
        if i % 512 == 0:
            checkpoint(progress)
        x, z = projection.planar(point)
        here = (x, 0.0, z)
        if positions and _horizontal(positions[-1], here) < 0.02:
            continue
        height = point.elevation
        has_route_height = has_route_height or height is not None
        if height is None:
            height = _tile_height(tiles, point.lat, point.lon)
            has_tile_height = has_tile_height or height is not None
        positions.append(here)
        heights.append(height)
    if closed and len(positions) >= 3 and _horizontal(positions[0], positions[-1]) <= 0.25:
        if heights[0] is None:
            heights[0] = heights[-1]
        positions.pop()
        heights.pop()
    if len(positions) < (3 if closed else 2):
        raise ValueError("闭合环线需要至少 3 个不同点，开放线路需要至少 2 个。")

    stations = _chain(positions, _horizontal)
    cycle = stations[-1] + _horizontal(positions[-1], positions[0]) if closed else None
    heights, datum = _interpolate_missing(heights, stations, cycle)
    resolved = [(x, height - datum, z) for (x, _, z), height in zip(positions, heights)]
    if route.source == DEMO_SOURCE:
        label = "内置样例高程"
    elif has_route_height and has_tile_height:
        label = "路线高程与 HGT"
    elif has_route_height:
        label = "路线高程"
    elif has_tile_height:
        label = "本地 HGT"
    else:
        label = "无高程输入，按平面生成"
    return resolved, datum, label, has_route_height


def _rounded_vertices(points: list[Vec3], settings: Settings, progress=None) -> list[Vec3]:
    from .backend.road_corridor import _bend

    output = []
    for index, control in enumerate(points):
        if index % 512 == 0:
            checkpoint(progress)
        if not settings.closed and index in (0, len(points) - 1):
            output.append(control)
            continue
        before, after = points[index - 1], points[(index + 1) % len(points)]
        inbound, outbound = _horizontal(before, control), _horizontal(control, after)
        incoming_x, incoming_z = (control[0] - before[0]) / inbound, (control[2] - before[2]) / inbound
        outgoing_x, outgoing_z = (after[0] - control[0]) / outbound, (after[2] - control[2]) / outbound
        similarity = incoming_x * outgoing_x + incoming_z * outgoing_z
        if similarity < -0.9995:
            raise ValueError("线路含几乎原路返回的尖角。请先把折返点改成有半径的回转弯。")
        xz = [(p[0], p[2]) for p in (before, control, after)]
        arc = _bend(*xz, settings.width, None)
        if len(arc) == 1:
            output.append(control)
            continue
        cross=incoming_x*outgoing_z-incoming_z*outgoing_x
        for x, z in arc:
            dx,dz=x-control[0],z-control[2]
            inbound_metres=(dx*outgoing_z-dz*outgoing_x)/cross
            outbound_metres=(incoming_x*dz-incoming_z*dx)/cross
            y = (control[1] + inbound_metres*(control[1]-before[1])/inbound
                 + outbound_metres*(after[1]-control[1])/outbound)
            output.append((x, y, z))
    if settings.closed:
        output.append(output[0])
    return output


def _sample(points: list[Vec3], settings: Settings) -> tuple[Vec3, ...]:
    source_distances = _chain(points, _horizontal)
    length = source_distances[-1]
    if length < 1.0:
        raise ValueError("线路水平长度不足 1 米。")
    count = max(4 if settings.closed else 2, math.ceil(length / max(0.20, settings.spacing)))
    count = min(count, 16_000)
    anchors = [0.]
    # Respect the requested spacing on straights. Keep curved geometry even at
    # the quick preset so a long straight cannot decimate its neighbouring bend.
    for i in range(1, len(points)-1):
        a,b,c = points[i-1:i+2]
        left = (b[0]-a[0], b[2]-a[2])
        right = (c[0]-b[0], c[2]-b[2])
        angle = math.atan2(left[0]*right[1]-left[1]*right[0], left[0]*right[0]+left[1]*right[1])
        if (abs(angle) > math.radians(.20) and source_distances[i]-anchors[-1] >= .10
                and length-source_distances[i] >= .10):
            anchors.append(source_distances[i])
    anchors.append(length)
    stations = []
    interval = length/count
    for start, end in zip(anchors, anchors[1:]):
        divisions = max(1, math.ceil((end-start)/interval))
        stations.extend(start+(end-start)*i/divisions for i in range(divisions))
    sampled = []
    source_index = 1
    last_station = -1.
    for station in stations:
        if station - last_station < .05 or length-station < .05:
            continue
        last_station = station
        while source_distances[source_index] <= station:
            source_index += 1
        low, high = source_distances[source_index - 1:source_index + 1]
        sampled.append(_lerp(points[source_index - 1], points[source_index], (station - low) / (high - low)))
    sampled.append(sampled[0] if settings.closed else points[-1])
    return tuple(sampled)


def _right_at(points: tuple[Vec3, ...], index: int, closed: bool) -> tuple[float, float]:
    last = len(points) - 1
    if closed and index == last:
        index = 0
    here = points[index]
    before = points[index - 1] if index else (points[last - 1] if closed else here)
    after = points[index + 1] if index < last else here
    right_x = right_z = 0.0
    for first, second in ((before, here), (here, after)):
        horizontal = _horizontal(first, second)
        if horizontal > 1e-6:
            right_x += (second[2] - first[2]) / horizontal
            right_z -= (second[0] - first[0]) / horizontal
    size = math.hypot(right_x, right_z)
    if size < 1e-6:
        raise ValueError("路线采样后存在重合或反向截面。请调整路线点或减小采样间距。")
    return right_x / size, right_z / size


def _at_grade_intersection(first: Vec3, second: Vec3, other_first: Vec3, other_second: Vec3) -> bool:
    dx, dz = second[0] - first[0], second[2] - first[2]
    ux, uz = other_second[0] - other_first[0], other_second[2] - other_first[2]
    qx, qz = other_first[0] - first[0], other_first[2] - first[2]
    determinant = dx * uz - dz * ux
    side = qx * dz - qz * dx
    if abs(determinant) < 1e-8:
        if abs(side) > 1e-8:
            return False
        magnitude = dx * dx + dz * dz
        start = (qx * dx + qz * dz) / magnitude
        end = start + (ux * dx + uz * dz) / magnitude
        if abs(end - start) < 1e-12:
            return False
        low, high = max(0, min(start, end)), min(1, max(start, end))
        if high + 1e-8 < low:
            return False
        t = (low + high) / 2
        u = (t - start) / (end - start)
    else:
        t = (qx * uz - qz * ux) / determinant
        u = side / determinant
        if not (-1e-8 <= t <= 1 + 1e-8 and -1e-8 <= u <= 1 + 1e-8):
            return False
    height = first[1] + t * (second[1] - first[1])
    other_height = other_first[1] + u * (other_second[1] - other_first[1])
    return abs(height - other_height) < 3.0


def _check_at_grade_crossings(line: tuple[Vec3, ...], settings: Settings, progress=None) -> None:
    cells = defaultdict(list)
    segments = tuple(zip(line, line[1:]))
    cell_size = max(6.0, settings.width, max(_horizontal(a, b) for a, b in segments))
    for index, (first, second) in enumerate(segments):
        if index % 256 == 0:
            checkpoint(progress)
        if _horizontal(first, second) <= 1e-8:
            raise ValueError("线路采样后出现重合点。请检查折返或降低采样间距。")
        rect = tuple(
            (col, row)
            for col in range(math.floor(min(first[0], second[0]) / cell_size),
                             math.floor(max(first[0], second[0]) / cell_size) + 1)
            for row in range(math.floor(min(first[2], second[2]) / cell_size),
                             math.floor(max(first[2], second[2]) / cell_size) + 1)
        )
        neighbors = {other for key in rect for other in cells.get(key, ())}
        for other in neighbors:
            if other == index - 1 or (settings.closed and index == len(segments) - 1 and other == 0):
                continue
            if _at_grade_intersection(first, second, *segments[other]):
                raise ValueError("线路在近似同一高程处自交。请拆成独立线路或修正该处的线路与高程。")
        for key in rect:
            cells[key].append(index)


def _triangle_normal(first: Vec3, second: Vec3, third: Vec3) -> Vec3:
    ab_x, ab_y, ab_z = (second[index] - first[index] for index in range(3))
    ac_x, ac_y, ac_z = (third[index] - first[index] for index in range(3))
    return (
        ab_y * ac_z - ab_z * ac_y,
        ab_z * ac_x - ab_x * ac_z,
        ab_x * ac_y - ab_y * ac_x,
    )


def _finish_mesh(name, material, positions, triangles, uvs, seams=(), *, progress=None) -> Mesh:
    summed = [[0.0, 0.0, 0.0] for _ in positions]
    for i, face in enumerate(triangles):
        if i % 512 == 0:
            checkpoint(progress)
        direction = _triangle_normal(*(positions[index] for index in face))
        if material == "road" and direction[1] <= 1e-7:
            raise ValueError("当前道路宽度在急弯处造成路面重叠。可缩小道路宽度或增大弯道半径。")
        for vertex in face:
            for axis, component in enumerate(direction):
                summed[vertex][axis] += component
    for first, last in seams:
        direction = [summed[first][axis] + summed[last][axis] for axis in range(3)]
        summed[first] = summed[last] = direction
    normals = []
    for vector in summed:
        magnitude = math.hypot(*vector)
        normals.append(tuple(component / magnitude for component in vector) if magnitude else (0.0, 1.0, 0.0))
    return Mesh(name, material, tuple(positions), tuple(triangles), tuple(normals), tuple(uvs))


def _band(name, material, line, right, stations, offsets, lift, closed, progress=None) -> Mesh:
    positions, uvs, triangles = [], [], []
    for (x, y, z), (east, south), distance in zip(line, right, stations):
        for offset in offsets:
            positions.append((x + offset * east, y + lift, z + offset * south))
            uvs.append((offset / 3.0, distance / 3.0))
    for base in range(0, len(positions) - 2, 2):
        triangles.extend(((base, base + 2, base + 1), (base + 1, base + 2, base + 3)))
    seams = ((0, len(positions) - 2), (1, len(positions) - 1)) if closed else ()
    return _finish_mesh(name, material, positions, triangles, uvs, seams, progress=progress)


def _rail(name, line, right, stations, offset, closed, progress=None) -> Mesh:
    positions, uvs, triangles = [], [], []
    corners = ((-0.09, 0.11), (0.09, 0.11), (0.09, 0.89), (-0.09, 0.89))
    for (x, y, z), (east, south), distance in zip(line, right, stations):
        for number, (lateral, vertical) in enumerate(corners):
            positions.append((x + (offset + lateral) * east, y + vertical, z + (offset + lateral) * south))
            uvs.append((number / 4.0, distance / 3.0))
    for base in range(0, len(positions) - 4, 4):
        for side in range(4):
            a = base + side
            b = base + (side + 1) % 4
            triangles.extend(((a, b, a + 4), (b, b + 4, a + 4)))
    tail = len(positions) - 4
    seams = tuple((index, tail + index) for index in range(4)) if closed else ()
    if not closed:
        triangles.extend(((0, 3, 2), (0, 2, 1), (tail, tail + 2, tail + 3), (tail, tail + 1, tail + 2)))
    return _finish_mesh(name, "rail", positions, triangles, uvs, seams, progress=progress)


def _closest_segment(x: float, z: float, first: Vec3, second: Vec3) -> tuple[float, float]:
    dx, dz = second[0] - first[0], second[2] - first[2]
    part = ((x - first[0]) * dx + (z - first[2]) * dz) / (dx * dx + dz * dz)
    part = max(0.0, min(1.0, part))
    dist2 = (x - first[0] - dx * part) ** 2 + (z - first[2] - dz * part) ** 2
    height = first[1] + (second[1] - first[1]) * part
    return dist2, height


def _ground(line, width, projection, datum, tiles, demo, progress=None) -> tuple[Mesh, bool]:
    margin = max(30.0, width * 3)
    x_low, x_high = min(point[0] for point in line) - margin, max(point[0] for point in line) + margin
    z_low, z_high = min(point[2] for point in line) - margin, max(point[2] for point in line) + margin
    span_x, span_z = x_high - x_low, z_high - z_low
    step = max(2.4, width * 0.32, max(span_x, span_z) / 94)
    cols, rows = math.ceil(span_x / step) + 1, math.ceil(span_z / step) + 1
    dx, dz = span_x / (cols - 1), span_z / (rows - 1)
    clearance = width / 2 + math.hypot(dx, dz) + 0.30
    radius = max(clearance, width / 2 + 30.0)
    cell = radius
    nearby = defaultdict(list)
    for first, second in zip(line, line[1:]):
        for sx in range(math.floor((min(first[0], second[0]) - radius) / cell),
                        math.floor((max(first[0], second[0]) + radius) / cell) + 1):
            for sz in range(math.floor((min(first[2], second[2]) - radius) / cell),
                            math.floor((max(first[2], second[2]) + radius) / cell) + 1):
                nearby[sx, sz].append((first, second))

    sparse = line[::max(1, len(line) // 64)]
    positions, uvs, triangles = [], [], []
    used_hgt = False
    for row in range(rows):
        if row % 4 == 0:
            update(progress, 95 * row / rows, f"正在生成地形网格 {row}/{rows} 行")
        z = z_low + row * dz
        for col in range(cols):
            x = x_low + col * dx
            nearest_distance, nearby_height = radius * radius, None
            maximum = math.inf
            for first, second in nearby.get((math.floor(x / cell), math.floor(z / cell)), ()):
                dist2, local_height = _closest_segment(x, z, first, second)
                if dist2 < nearest_distance:
                    nearest_distance, nearby_height = dist2, local_height
                if dist2 <= clearance ** 2:
                    maximum = min(maximum, first[1] - 0.15, second[1] - 0.15)
            surveyed = _tile_height(tiles, *projection.geographic(x, z))
            if surveyed is not None:
                height = surveyed - datum
                used_hgt = True
            else:
                weighted = weights = 0.0
                for px, py, pz in sparse:
                    weight = 1.0 / (40 + (x - px) ** 2 + (z - pz) ** 2)
                    weighted += py * weight
                    weights += weight
                height = weighted / weights - 0.3
                if nearby_height is not None:
                    blend = 1.0 - math.sqrt(nearest_distance) / radius
                    height += (nearby_height - 0.22 - height) * blend
                if demo:
                    influence = min(1.0, max(0.0, (math.sqrt(nearest_distance) - width / 2) / 20))
                    hill = 2.4 * math.sin((x + 58) / 38) * math.cos((z - 12) / 32)
                    height += influence * hill
            positions.append((x, min(height, maximum), z))
            uvs.append((x / 6.0, z / 6.0))
            if row and col:
                a = (row - 1) * cols + col - 1
                b, c = a + 1, a + cols
                triangles.extend(((a, c, b), (b, c, c + 1)))
    return _finish_mesh("1GRASS_TERRAIN", "terrain", positions, triangles, uvs, progress=progress), used_hgt


def _flat_ground(reference, road, width, level, projection, datum, tiles, progress):
    from shapely.geometry import Point, box
    from shapely.strtree import STRtree
    from shapely.geometry import LineString
    from .backend.road_corridor import ground_cells
    from .backend.road_profile import SHOULDER, components, ease
    from .backend.scene import SceneGrid, material_mesh
    from .backend.scenery import road_footprint

    paved = road_footprint((road,))
    west, north, east, south = paved.bounds
    margin = max(48., width*4)
    extent = box(west-margin, north-margin, east+margin, south+margin)
    grid = SceneGrid(extent, max(2.4, width*.32, (east-west+2*margin)/94, (south-north+2*margin)/94))
    edges = []
    for boundary in components(paved.boundary):
        points = list(boundary.coords)
        edges.extend(LineString(points[i:i+25]) for i in range(0,len(points)-1,24))
    index = STRtree(edges)
    # Route elevations provide an explicitly estimated background where the
    # user has no HGT coverage. The surveyed HGT takes precedence off-road.
    sparse = reference[::max(1, len(reference)//96)]
    used_hgt = False

    def height(x,z):
        nonlocal used_hgt
        p = Point(x,z)
        distance = edges[int(index.nearest(p))].distance(p)
        if distance <= SHOULDER + 1e-6:
            return level
        sample = _tile_height(tiles,*projection.geographic(x,z))
        if sample is None:
            total = weights = 0.
            for px,py,pz in sparse:
                weight = 1/(40 + (x-px)**2 + (z-pz)**2)
                total += weight*py
                weights += weight
            base = total/weights
        else:
            used_hgt = True
            base = sample-datum
        return level + (base-level)*ease((distance-SHOULDER)/32.)

    polygons = ground_cells(grid,paved,paved,SHOULDER,32.,progress)
    mesh = material_mesh(polygons,height,"1GRASS_TERRAIN","terrain",progress)
    return mesh, used_hgt


def build_track(route: Route, settings: Settings, height_tiles=(), *, progress=None, flat=False,
                elevation_info=None) -> TrackModel:
    """Build a sampled centerline, road, edge paint, and optional terrain or rails."""
    if not math.isfinite(settings.width) or settings.width <= 0:
        raise ValueError("路宽需要大于 0 米。")
    if not math.isfinite(settings.spacing) or settings.spacing <= 0:
        raise ValueError("采样间距需要大于 0 米。")
    if not route.points:
        raise ValueError("请先导入一条路线。")

    update(progress, 0, "正在校准导入路线")
    tiles = tuple(height_tiles)
    projection = _Projection.for_origin(route.points[0])
    controls, datum, elevation_source, has_route_height = _resolved_controls(
        route, projection, settings.closed, tiles, progress
    )
    line = _sample(_rounded_vertices(controls, settings, progress), settings)
    if tiles and not has_route_height:
        heights = [_tile_height(tiles, *projection.geographic(x, z)) for x, _, z in line]
        if any(height is not None for height in heights):
            if settings.closed:
                heights[0] = heights[-1] = heights[0] if heights[0] is not None else heights[-1]
            horizontal = _chain(line, _horizontal)
            if settings.closed:
                filled, datum = _interpolate_missing(heights[:-1], horizontal[:-1], horizontal[-1])
                filled.append(filled[0])
            else:
                filled, datum = _interpolate_missing(heights, horizontal)
            line = tuple((x, height - datum, z) for (x, _, z), height in zip(line, filled))
            elevation_source = "本地 HGT"
            if any(height is None for height in heights):
                elevation_source += " · 缺口按线路插值"
    update(progress, 22, "正在核对道路相交")
    if not flat and elevation_info is not None:
        surveyed = has_route_height or bool(tiles) and "HGT" in elevation_source
        elevation_info.update(elevation_datum_m=datum if surveyed else None, road_material="asphalt")
        if surveyed:
            raw = [[s,p.elevation] for s,p in zip(_chain([projection.planar(p) for p in route.points],math.dist),
                                                  route.points) if p.elevation is not None]
            if not raw:
                raw = [[s,p[1]+datum] for s,p in zip(_chain(line,_horizontal),line)]
            raw_heights = [p[1] for p in raw]
            elevation_info.update(source_elevation_range_m=[min(raw_heights),max(raw_heights)],
                                  source_elevation_point_count=len(raw),source_elevation_profile_m=raw)
    if not flat:
        import numpy as np
        from .backend.terrain_profile import vertical_curve

        lengths = _chain(line, _horizontal)
        count = min(60000, max(2, math.ceil(lengths[-1]/2.)))
        grid = np.linspace(0., lengths[-1], count+1)
        heights = np.interp(grid, lengths, [p[1] for p in line])
        profile = vertical_curve(heights, lengths[-1]/count, settings.closed)
        ys = np.interp(lengths, grid, profile)
        line = tuple((x, float(y), z) for (x,_,z),y in zip(line,ys))
    _check_at_grade_crossings(line, settings, progress)
    reference = line
    if flat:
        level = float(median(p[1] for p in reference))
        line = tuple((x,level,z) for x,_,z in reference)
        try:
            _check_at_grade_crossings(line, settings, progress)
        except ValueError as error:
            raise ValueError("原轨迹在不同高程处交叉，水平化会使上下层重叠。"
                             "请用含桥隧层级的地图生成该段，或导入保留原高程的工程。") from error
        if elevation_info is not None:
            surveyed = has_route_height or bool(tiles) and "HGT" in elevation_source
            elevation_info.update(road_profile="flat",road_material="asphalt",
                                  ground_material="grass" if settings.terrain else None,
                                  road_level_m=level+datum if surveyed else None,
                                  elevation_datum_m=datum if surveyed else None,
                                  surface_materials=surface_sources("road","terrain" if settings.terrain else None))
            if surveyed:
                if has_route_height:
                    source_points = [projection.planar(p) for p in route.points]
                    chain = _chain(source_points,math.dist)
                    raw = [[s,p.elevation] for s,p in zip(chain,route.points) if p.elevation is not None]
                else:
                    raw = [[s,p[1]+datum] for s,p in zip(_chain(reference,_horizontal),reference)]
                low = min(range(len(raw)),key=lambda i:raw[i][1])
                high = max(range(len(raw)),key=lambda i:raw[i][1])
                stride = max(1,math.ceil(len(raw)/16000))
                indices = sorted({*range(0,len(raw),stride),len(raw)-1,low,high})
                elevation_info.update(source_elevation_range_m=[raw[low][1],raw[high][1]],
                                      source_elevation_point_count=len(raw),
                                      source_elevation_profile_m=[raw[i] for i in indices])
    update(progress, 38, "正在生成道路网格")
    stations = _chain(line, math.dist)
    right = tuple(_right_at(line, index, settings.closed) for index in range(len(line)))
    half = settings.width / 2
    meshes = [_band("1ROAD_MAIN", "road", line, right, stations, (-half, half), 0, settings.closed, progress)]
    paint_width = min(0.12, half * 0.10)
    paint_center = half - min(0.30, half * 0.25)
    for side, sign in (("L", -1), ("R", 1)):
        offset = sign * paint_center
        meshes.append(_band(f"edge_paint_{side}", "paint", line, right, stations,
                            (offset - paint_width / 2, offset + paint_width / 2), 0.015,
                            settings.closed, progress))
    if settings.terrain:
        terrain_progress = section(progress, 48, 92)
        if flat:
            terrain, used_hgt = _flat_ground(reference,meshes[0],settings.width,level,projection,datum,tiles,terrain_progress)
        else:
            terrain, used_hgt = _ground(line,settings.width,projection,datum,tiles,route.source == DEMO_SOURCE,terrain_progress)
        meshes.append(terrain)
        elevation_source += " · HGT 地形" if used_hgt else " · 合成周边地形"
    if settings.guardrails:
        meshes.extend(_rail(f"1WALL_BARRIER_{side}", line, right, stations, (half + 0.48) * sign,
                            settings.closed, progress) for side, sign in (("L", -1), ("R", 1)))
    update(progress, 100, "导入路线建模完成")
    return TrackModel(route.name, route.source, settings.closed, settings.width, line, stations,
                      tuple(meshes), elevation_source)
