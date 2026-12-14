"""Geographic selections and topology-preserving clipping of OSM ways."""

from dataclasses import dataclass, replace
from functools import cached_property
import json
from math import isfinite

from shapely.affinity import affine_transform
from shapely import to_geojson
from shapely.geometry import LineString, Point, Polygon, box, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from ..route import GeoPoint
from .geography import Bounds
from .progress import checkpoint


def _array(value):
    return isinstance(value, (list, tuple))


def _pair(value):
    return _array(value) and len(value) == 2 and all(type(n) in (int, float) and isfinite(n) for n in value)


@dataclass(frozen=True)
class SelectionArea:
    bounds: Bounds
    rings: tuple = ()

    @classmethod
    def from_polygon(cls, value):
        """Accept a WGS84 lat/lon ring, exterior + holes, or a GeoJSON Polygon."""
        geojson = isinstance(value, dict)
        if geojson:
            if value.get("type") != "Polygon":
                raise ValueError("选区 GeoJSON 须为 Polygon。")
            value = value.get("coordinates")
        if not _array(value) or not value:
            raise ValueError("请在地图上标出至少三个边界顶点。")
        rings = [value] if _pair(value[0]) and not geojson else value
        parsed = []
        count = 0
        for ring in rings:
            if not _array(ring) or not all(_pair(point) for point in ring):
                raise ValueError("选区顶点须为 WGS 84 纬度、经度。")
            coords = []
            for a, b in ring:
                lat, lon = (b, a) if geojson else (a, b)
                if not (-85 < lat < 85 and -180 <= lon <= 180):
                    raise ValueError("选区顶点超出 WGS 84 坐标范围。")
                if not coords or (lat, lon) != coords[-1]:
                    coords.append((lat, lon))
            if len(coords) > 1 and coords[0] == coords[-1]:
                coords.pop()
            if len(set(coords)) < 3:
                raise ValueError("每个边界须有三个不同的顶点。")
            count += len(coords)
            if count > 1024:
                raise ValueError("选区最多支持 1024 个顶点。")
            parsed.append(tuple(coords))
        lat, lon = zip(*parsed[0])
        if max(lon) - min(lon) > 180:
            raise ValueError("目前选区须位于日期变更线的一侧。")
        selection = cls(Bounds(min(lat), min(lon), max(lat), max(lon)), tuple(parsed))
        if not selection.shape.is_valid or selection.metric().area < .25:
            raise ValueError("选区边界相交、重叠或过小，请调整顶点。")
        return selection

    @cached_property
    def shape(self):
        if not self.rings:
            b = self.bounds
            return box(b.west, b.south, b.east, b.north)
        rings = [[(lon, lat) for lat, lon in ring] for ring in self.rings]
        return Polygon(rings[0], rings[1:])

    def metric(self, frame=None):
        frame = frame or self.bounds.frame()
        if not self.rings:
            s, w, n, e = self.bounds.as_tuple()
            return box(*frame.to_xz(GeoPoint(n, w)), *frame.to_xz(GeoPoint(s, e)))
        east, north = frame.east_scale, frame.north_scale
        rings = [[((lon-frame.lon)*east, (frame.lat-lat)*north) for lat, lon in ring] for ring in self.rings]
        return Polygon(rings[0], rings[1:])

    def vertices(self):
        if not self.rings:
            return None
        rings = [[list(point) for point in ring] for ring in self.rings]
        return rings[0] if len(rings) == 1 else rings

    def includes(self, point):
        return self.shape.covers(Point(point.lon, point.lat))


def project_shape(geometry, frame):
    e, n = frame.east_scale, frame.north_scale
    return affine_transform(geometry, [e, 0, 0, -n, -frame.lon*e, frame.lat*n])


def geographic_shape(geometry, frame):
    return affine_transform(geometry, [1/frame.east_scale, 0, 0, -1/frame.north_scale, frame.lon, frame.lat])


def metric_coverage(scene):
    """Recover the meshed footprint in the project's local x/z frame, including holes."""
    region = Bounds(*scene["bounds"])
    coverage = scene.get("coverage")
    if isinstance(coverage, dict) and coverage.get("geometry"):
        return project_shape(shape(coverage["geometry"]), region.frame())
    if scene.get("polygon"):
        return SelectionArea.from_polygon(scene["polygon"]).metric(region.frame())
    return SelectionArea(region).metric()


def corridor_radius(settings, network, routes):
    from .road_design import resolve_width
    ways = {way for route in routes for way in route.way_ids}
    widest = max((resolve_width(w.tags,settings,settings.drive_width_min,near_houses=True,way_id=w.id).metres
                  for w in network.ways if w.id in ways),default=settings.road_width or 7.) if network else 0.
    return max(settings.corridor_radius_m, widest/2 + 3. + (settings.drain_width if settings.drain_depth else 0.))


def build_coverage(bounds, selection, routes, mode, settings, radius=None):
    longest = max((r.length_m for r in routes), default=0.)
    corridor = mode in ("route", "roundtrip") and (
        settings.terrain_coverage == "corridor" or
        (settings.terrain_coverage == "auto" and longest >= settings.corridor_threshold_km*1000))
    frame = bounds.frame()
    if corridor:
        # Buffer in metres, once per actual route. Holes at wide hairpins and the
        # open land between distinct outbound/return roads remain outside.
        axes = [LineString([frame.to_xz(p) for p in r.points]) for r in routes]
        extent = unary_union([axis.buffer(radius or settings.corridor_radius_m, quad_segs=8) for axis in axes])
        extent = extent.intersection((selection or SelectionArea(bounds)).metric(frame))
    else:
        extent = (selection or SelectionArea(bounds)).metric(frame)
    if extent.is_empty or extent.area <= 0:
        raise ValueError("所选范围与路线走廊没有交集。")
    footprint = geographic_shape(extent, frame) if corridor else (selection or SelectionArea(bounds)).shape
    # The editor recovers its local footprint from these same doubles after reopening.
    # Reprojecting here also keeps the deterministic vegetation bank identical to the editor's.
    if corridor or (selection and selection.rings):
        extent = project_shape(footprint, frame)
    feature = json.loads(to_geojson(footprint))
    coverage = {"mode": "corridor" if corridor else "full", "requested": settings.terrain_coverage,
                "radius_m": radius or settings.corridor_radius_m, "requested_radius_m":settings.corridor_radius_m,
                "threshold_km": settings.corridor_threshold_km,
                "longest_route_m": round(longest, 2), "area_m2": round(extent.area, 2),
                "bounding_area_m2": round(extent.envelope.area, 2), "geometry": feature}
    return extent, footprint, coverage


def _line_parts(shape):
    if shape.geom_type == "LineString" and not shape.is_empty:
        yield shape
    elif shape.geom_type in ("MultiLineString", "GeometryCollection"):
        for part in shape.geoms:
            yield from _line_parts(part)


def clip_network(network, selection, progress=None):
    """Cut at every boundary crossing. Coincident, unconnected OSM ways stay unconnected."""
    inside = prep(selection.shape)
    kept_nodes, kept_ways = {}, []
    coords = {}

    def coord(key):
        if key not in coords:
            point = network.nodes[key]
            coords[key] = point.lon, point.lat
        return coords[key]

    def keep(key):
        kept_nodes[key] = network.nodes[key]
        return key

    def cut_node(a, b, position, fraction):
        if fraction <= 1e-12:
            return keep(a)
        if fraction >= 1-1e-12:
            return keep(b)
        left, right = sorted((a, b))
        t = fraction if left == a else 1-fraction
        # The original edge is part of the ID, so a bridge never connects to the road underneath.
        key = f"@clip:{len(left)}:{left}:{len(right)}:{right}:{t:.12f}"
        if key not in kept_nodes:
            start, end = network.nodes[a], network.nodes[b]
            h = None if start.elevation is None or end.elevation is None else (
                start.elevation + fraction * (end.elevation-start.elevation))
            kept_nodes[key] = GeoPoint(position[1], position[0], h)
        return key

    def fragments(keys):
        if len(keys) < 2:
            return
        line = LineString([coord(k) for k in keys])
        if inside.disjoint(line):
            return
        if inside.covers(line):
            yield tuple(keep(k) for k in keys)
            return
        run = []
        for i, (a, b) in enumerate(zip(keys, keys[1:])):
            if i % 512 == 0:
                checkpoint(progress)
            p, q = coord(a), coord(b)
            if p == q:
                continue
            segment = LineString((p, q))
            if inside.covers(segment):
                spans = [(keep(a), keep(b))]
            else:
                intervals = []
                for piece in _line_parts(selection.shape.intersection(segment)):
                    left, right = piece.coords[0], piece.coords[-1]
                    t0 = segment.project(Point(left), normalized=True)
                    t1 = segment.project(Point(right), normalized=True)
                    if t1 < t0:
                        t0, t1, left, right = t1, t0, right, left
                    if t1 > t0:
                        intervals.append((t0, t1, left, right))
                spans = [(cut_node(a, b, p0, t0), cut_node(a, b, p1, t1))
                         for t0, t1, p0, p1 in sorted(intervals)]
            for start, end in spans:
                if run and run[-1] != start:
                    yield tuple(run)
                    run = []
                if not run:
                    run.append(start)
                run.append(end)
        if run:
            yield tuple(run)

    for i, way in enumerate(network.ways):
        if i % 128 == 0:
            checkpoint(progress)
        group = []
        for node in way.nodes:
            if node in network.nodes:
                group.append(node)
            else:
                kept_ways.extend(replace(way, nodes=run) for run in fragments(group))
                group = []
        kept_ways.extend(replace(way, nodes=run) for run in fragments(group))
    return replace(network, nodes=kept_nodes, ways=tuple(kept_ways),
                   places=tuple(p for p in network.places if selection.includes(p.point)),
                   restrictions=tuple(rule for rule in network.restrictions if rule.via in kept_nodes))
