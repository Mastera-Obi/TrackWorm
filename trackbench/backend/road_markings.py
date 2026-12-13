"""Metric practice-road paint clipped to the actual pavement on each AC level."""

from collections import defaultdict
from itertools import islice
from math import hypot

import numpy as np
import shapely
from shapely.geometry import LineString, MultiLineString, Point
from shapely.strtree import STRtree

from ..geometry import Mesh
from .osm import MOTOR_CLASSES
from .progress import checkpoint
from .road_design import count, one_way
from .road_corridor import endpoint_widths, width_stations
from .road_profile import key as point_key


PAINT_LIFT = .009
DASH_METRES = 3.
GAP_METRES = 6.
WHITE = "paint"
YELLOW = "paint_yellow"
_PAVED = {"paved", "asphalt", "concrete", "concrete:lanes", "concrete:plates", "chipseal"}
_NO = {"no", "none", "false", "0"}
_SOURCE = ("车道数量、单行和禁划线优先采用道路标签。边线、分隔线颜色、虚线间距及缺失信息"
           "按练习道路规则生成，未经实地测绘。")


def _stripe_plan(tags, width, estimated_lanes=None, margin=.30):
    """Return lateral offset (positive is geographic right in AC x/z), material and dash flag."""
    kind = tags.get("highway", "road")
    if (width < 3 or kind not in MOTOR_CLASSES or kind == "track"
            or tags.get("lane_markings", "").lower() in _NO or tags.get("markings", "").lower() in _NO
            or (tags.get("surface") and tags["surface"].lower() not in _PAVED)):
        return ()
    lanes = count(tags, "lanes") or None
    forward = count(tags, "lanes:forward")
    backward = count(tags, "lanes:backward")
    shared = count(tags, "lanes:both_ways") or 0
    explicit = tags.get("lane_markings") == "yes"
    if kind in {"service", "living_street"} and not (explicit or (lanes or 0) > 1 or forward or backward):
        return ()
    single = one_way(tags) or (kind == "raceway" and tags.get("oneway", "").lower() not in _NO)
    if lanes is None:
        if forward is not None or backward is not None:
            lanes = (forward if forward is not None else int(not single)) + (
                backward if backward is not None else int(not single)) + shared
        elif estimated_lanes is not None:
            lanes = estimated_lanes
        else:
            lanes = max(1, min(3, int(width / 3.3))) if single else (2 if width >= 5.2 else 1)
    # Physically implausible or contradictory counts do not create dozens of overlapping stripes.
    lanes = max(1, min(24, lanes))
    border = width / 2 - margin
    stripes = [(-border, WHITE, False), (border, WHITE, False)]
    if lanes < 2:
        return tuple(stripes)
    shared = min(shared, lanes-2)
    if backward is None:
        backward = max(0, lanes - shared - forward) if forward is not None else (lanes-shared)//2
    backward = min(backward, lanes-shared)
    forward = lanes - shared - backward
    dividers = set()
    if not single and backward and forward:
        left = forward if tags.get("driving_side") == "left" else backward
        dividers = {left, left + shared}
    for i in range(1, lanes):
        separated = i in dividers
        span = width-2*margin if margin != .30 else width
        stripes.append((span * (i/lanes - .5), YELLOW if separated else WHITE, not separated))
    return tuple(stripes)


def _line_parts(geometry):
    if geometry.geom_type == "LineString":
        if not geometry.is_empty and geometry.length > .02:
            yield geometry
    elif geometry.geom_type in ("MultiLineString", "GeometryCollection"):
        for part in geometry.geoms:
            yield from _line_parts(part)


def _point_parts(geometry):
    if geometry.geom_type == "Point" and not geometry.is_empty:
        yield geometry
    elif geometry.geom_type in ("MultiPoint", "GeometryCollection"):
        for part in geometry.geoms:
            yield from _point_parts(part)


def _runs(line, dashed, progress):
    """Advance once along the offset curve, maintaining true metre-based dash and gap distances."""
    coords = iter(line.coords)
    a = next(coords)
    run = [a]
    painting = True
    span = DASH_METRES if dashed else 60.
    remaining = span
    steps = 0
    for b in coords:
        dx, dz = b[0] - a[0], b[1] - a[1]
        length = hypot(dx, dz)
        if length < 1e-9:
            continue
        used = 0.
        while used + remaining <= length + 1e-9:
            used = min(length, used + remaining)
            end = (a[0] + dx * used/length, a[1] + dz * used/length)
            if painting:
                run.append(end)
                yield LineString(run)
            painting = not painting if dashed else True
            remaining = span if painting else GAP_METRES
            run = [end] if painting else []
            steps += 1
            if steps % 128 == 0:
                checkpoint(progress)
        remaining -= length-used
        if painting and length-used > 1e-9:
            run.append(b)
        a = b
    if painting and len(run) >= 2:
        yield LineString(run)


def _coord(point):
    return round(point[0], 5), round(point[1], 5)


def _junctions(roads, known, progress):
    """Find same-deck X/T openings, including coincident endpoints with different OSM IDs."""
    centres = dict(known)
    axes = [road.line for road in roads]
    tree = STRtree(axes)
    ends = defaultdict(list)
    endpoints = [{_coord(line.coords[0]), _coord(line.coords[-1])} for line in axes]
    for road, pair in zip(roads, endpoints):
        for point in pair:
            ends[point].append(road.width)
    for point, widths in ends.items():
        if len(widths) >= 3:
            centres[point] = max(centres.get(point, 0), max(widths))
    pavements = {}
    openings = []
    for i, road in enumerate(roads):
        checkpoint(progress)
        line = road.line
        for n in tree.query(line, predicate="intersects"):
            if n <= i:
                continue
            other = roads[n]
            junction = False
            for p in _point_parts(line.intersection(other.line)):
                coord = _coord(p.coords[0])
                if coord not in centres and coord in endpoints[i] and coord in endpoints[n]:
                    continue
                junction = True
                centres[coord] = max(centres.get(coord, 0), road.width, other.width)
            if junction:
                # An acute on-ramp's mouth can reach far beyond a circular intersection cut.
                for k in (i,n):
                    if k not in pavements:
                        pavements[k] = axes[k].buffer(roads[k].width/2+.3, cap_style="flat", quad_segs=4)
                mouth = pavements[i].intersection(pavements[n])
                if not mouth.is_empty:
                    openings.append(mouth.buffer(.22, quad_segs=3))
    openings.extend(Point(p).buffer(.78 * width + 1.2, quad_segs=8) for p, width in centres.items())
    return STRtree(openings) if openings else None


class MarkingPlan:
    """Keep OSM-way direction and junction evidence across the entire selected route or area."""

    def __init__(self, mode, transverse=False):
        self.transverse = transverse
        self.stats = {"mode": mode, "white_triangles": 0, "yellow_triangles": 0, "tagged_sections": 0,
                      "inferred_sections": 0, "source": _SOURCE}
        self.ways = {}
        self.references = {}
        self.junctions = defaultdict(dict)

    def read_network(self, network, roads, frame, level_of, progress=None):
        self.ways = {w.id: w for w in network.ways}
        widths = defaultdict(float)
        lane_estimates = {}
        for road in roads:
            widths[road.way_id] = max(widths[road.way_id], road.width)
            lane_estimates[road.way_id] = getattr(road.width_decision, "lanes", None)
        watch = set()
        for wid in widths:
            way = self.ways.get(wid)
            if way is None:
                continue
            level = level_of(way.tags)
            watch.update((level, node) for node in way.nodes)
            lanes = count(way.tags, "lanes") or lane_estimates[wid] or 0
            if ("lanes:forward" in way.tags or "lanes:backward" in way.tags
                    or "lanes:both_ways" in way.tags or (lanes > 1 and lanes % 2)):
                coords = [frame.to_xz(network.nodes[n]) for n in way.nodes if n in network.nodes]
                if len(coords) >= 2:
                    self.references[wid] = LineString(coords)
            checkpoint(progress)
        neighbours = defaultdict(set)
        joint_width = defaultdict(float)
        for way in network.ways:
            if way.tags.get("highway", "road") not in MOTOR_CLASSES:
                continue
            level = level_of(way.tags)
            for i, node in enumerate(way.nodes):
                if i % 512 == 0:
                    checkpoint(progress)
                key = (level, node)
                if key not in watch:
                    continue
                if i:
                    neighbours[key].add(way.nodes[i-1])
                if i+1 < len(way.nodes):
                    neighbours[key].add(way.nodes[i+1])
                joint_width[key] = max(joint_width[key], widths.get(way.id, 4.))
        for (level, n), adjacent in neighbours.items():
            if len(adjacent) >= 3 and n in network.nodes:
                self.junctions[level][_coord(frame.to_xz(network.nodes[n]))] = joint_width[level,n]

    def for_layer(self, sections, mesh, mask, level, progress=None):
        unique = {}
        for road in sections:
            checkpoint(progress)
            key = road.line.normalize().wkb
            if key not in unique:
                unique[key] = road
        roads = tuple(unique.values())
        widths = endpoint_widths(roads)
        verges = defaultdict(list)
        for r in roads:
            for p in (r.line.coords[0],r.line.coords[-1]):
                verges[point_key(p)].append(getattr(r.width_decision,"paved_margin",0.) or .30)
        margins = {p:sum(v)/len(v) for p,v in verges.items()}
        stripes = defaultdict(list)
        bars = []
        for road in roads:
            if not road.motor:
                continue
            if self.transverse and road.line.length >= 58 and road.width >= 3.:
                # A set of painted approach bars stays inside the two kerbs.
                axis = road.line.normalize()
                for d in (18.,21.,24.,27.):
                    p,a,b = axis.interpolate(d),axis.interpolate(d-.2),axis.interpolate(d+.2)
                    dx,dz=b.x-a.x,b.y-a.y
                    norm=hypot(dx,dz)
                    if norm>1.e-6:
                        reach=road.width/2-.45
                        nx,nz=-dz*reach/norm,dx*reach/norm
                        bars.append(LineString([(p.x-nx,p.y-nz),(p.x+nx,p.y+nz)]).buffer(.12,cap_style="flat"))
            if self.stats["mode"] == "off":
                continue
            way = self.ways.get(road.way_id)
            tags = way.tags if way is not None else {}
            margin = getattr(road.width_decision, "paved_margin", 0.) or .30
            recipe = _stripe_plan(tags, road.width, getattr(road.width_decision, "lanes", None),margin)
            if not recipe:
                continue
            tagged = any(k in tags for k in ("lanes", "lanes:forward", "lanes:backward", "lanes:both_ways",
                                              "oneway", "lane_markings", "junction"))
            self.stats["tagged_sections" if tagged else "inferred_sections"] += 1
            axis = road.line
            mirrored = {(-round(offset, 7), color, dashed) for offset,color,dashed in recipe}
            symmetric = mirrored == {(round(offset, 7), color, dashed) for offset,color,dashed in recipe}
            reference = self.references.get(road.way_id) if not symmetric else None
            if reference is not None:
                middle = axis.length * .5
                half = min(axis.length / 4., 2.)
                delta = (reference.project(axis.interpolate(middle + half))
                         - reference.project(axis.interpolate(middle - half)))
                if reference.is_ring and abs(delta) > reference.length / 2:
                    delta = -delta
                if delta < 0:
                    axis = axis.reverse()
            ends=[widths[point_key(p)] for p in (axis.coords[0],axis.coords[-1])]
            edge_ends=[margins[point_key(p)] for p in (axis.coords[0],axis.coords[-1])]
            if max(abs(w-road.width) for w in ends)<.01 and max(abs(m-margin) for m in edge_ends)<.001:
                stripes[recipe, symmetric].append(axis)
            else:
                center,normals,local,edge=width_stations(axis,road.width,ends,margin=margin,end_margins=edge_ends)
                for offset,color,dashed in recipe:
                    if abs(abs(offset)-(road.width/2-margin)) < 1e-6:
                        displacement=np.sign(offset)*(local/2-edge)
                    elif margin != .30:
                        displacement=(local-2*edge)*(offset/(road.width-2*margin))
                    else:
                        displacement=local*(offset/road.width)
                    stripe=LineString(center+normals*displacement[:,None])
                    stripes[((0.,color,dashed),),True].append(stripe)
        if not stripes and not bars:
            return []
        holes = _junctions(roads, self.junctions[level], progress)
        projector = _Pavement(mesh, mask)
        colors = defaultdict(list)
        for i in range(0,len(bars),96):
            checkpoint(progress)
            pieces=projector.project(np.asarray(bars[i:i+96],dtype=object))
            if len(pieces):
                colors[WHITE].append(pieces)
                self.stats["transverse_triangles"]=self.stats.get("transverse_triangles",0)+len(pieces)
        for (recipe, symmetric), axes in stripes.items():
            checkpoint(progress)
            if len(axes) == 1:
                merged = axes[0]
            else:
                # Union only overlapping runs (outbound and return can cover parts of the same way).
                # Merge plain neighbouring ways without destroying their orientation or dash phase.
                tree = STRtree(axes)
                overlap = any(len(tree.query(line, predicate="overlaps")) or
                              any(j != i for j in tree.query(line, predicate="covered_by"))
                              for i, line in enumerate(axes))
                group = shapely.union_all(axes) if overlap else MultiLineString(axes)
                merged = shapely.line_merge(group, directed=not symmetric)
            for axis in _line_parts(merged):
                for offset, color, dashed in recipe:
                    checkpoint(progress)
                    centre = axis.offset_curve(offset, quad_segs=4) if offset else axis
                    for piece in _line_parts(centre):
                        paint_width = .15 if color == YELLOW else (.12 if dashed else .14)
                        runs = _runs(piece, dashed, progress)
                        while batch := list(islice(runs, 96)):
                            checkpoint(progress)
                            footprints = shapely.buffer(batch, paint_width/2, cap_style="flat", quad_segs=2)
                            if holes is not None:
                                near = holes.query(footprints, predicate="intersects")
                                openings = defaultdict(list)
                                for index, disk in near.T:
                                    openings[index].append(holes.geometries[disk])
                                for index, disks in openings.items():
                                    footprints[index] = footprints[index].difference(shapely.union_all(disks))
                            triangles = projector.project(footprints)
                            if len(triangles):
                                colors[color].append(triangles)
        meshes = []
        for color, pieces in colors.items():
            checkpoint(progress)
            paint = _paint_mesh(np.concatenate(pieces), color, level)
            self.stats["yellow_triangles" if color == YELLOW else "white_triangles"] += len(paint.triangles)
            meshes.append(paint)
        return meshes


class _Pavement:
    def __init__(self, mesh, mask):
        positions = np.asarray(mesh.positions)
        self.flat = positions[0,1] if np.ptp(positions[:,1]) < 1e-8 else None
        self.mask = mask
        if self.flat is not None:
            shapely.prepare(mask)
            return
        self.faces = positions[np.asarray(mesh.triangles)]
        self.normals = np.cross(self.faces[:,1]-self.faces[:,0], self.faces[:,2]-self.faces[:,0])
        self.polygons = shapely.polygons(self.faces[:,:,[0,2]])
        self.tree = STRtree(self.polygons)

    def project(self, footprints):
        if self.flat is not None:
            fringe = ~shapely.covers(self.mask, footprints)
            if fringe.any():
                footprints[fringe] = shapely.intersection(footprints[fringe], self.mask)
            polygons = footprints
        else:
            stripes, faces = self.tree.query(footprints, predicate="intersects")
            polygons = shapely.intersection(footprints[stripes], self.polygons[faces])
        # GEOS may return mixed polygon/line collections on a shared pavement edge.
        parts, idx = shapely.get_parts(polygons, return_index=True)
        parts, idx2 = shapely.get_parts(parts, return_index=True)
        keep = shapely.get_type_id(parts) == 3
        triangles, parents = shapely.get_parts(shapely.constrained_delaunay_triangles(parts[keep]),
                                               return_index=True)
        if not len(triangles):
            return ()
        xz = shapely.get_coordinates(triangles).reshape(-1,4,2)[:,:3]
        result = np.empty((*xz.shape[:2], 3))
        result[:,:,0], result[:,:,2] = xz[:,:,0], xz[:,:,1]
        if self.flat is not None:
            result[:,:,1] = self.flat + PAINT_LIFT
        else:
            ids = faces[idx[idx2[keep][parents]]]
            base = self.faces[ids,0]
            normal = self.normals[ids]
            result[:,:,1] = base[:,1,None] + PAINT_LIFT - (
                normal[:,0,None]*(xz[:,:,0]-base[:,0,None]) +
                normal[:,2,None]*(xz[:,:,1]-base[:,2,None])) / normal[:,1,None]
        return result


def _paint_mesh(triangles, color, level):
    n = np.cross(triangles[:,1]-triangles[:,0], triangles[:,2]-triangles[:,0])
    # KN5 stores float32. Discard tiny clipping slivers whose vertices coincide at that precision.
    xz = triangles[:,:,[0,2]].astype(np.float32).astype(float)
    u,v = xz[:,1]-xz[:,0], xz[:,2]-xz[:,0]
    valid = (np.abs(n[:,1]) > 1e-9) & (np.abs(u[:,0]*v[:,1]-u[:,1]*v[:,0]) > 1e-9)
    triangles, n = triangles[valid], n[valid]
    down = n[:,1] < 0
    triangles[down] = triangles[down][:,[0,2,1]]
    n[down] *= -1
    n /= np.linalg.norm(n, axis=1)[:,None]
    # Shared triangle-edge vertices on the same surface plane compress well in editable exports and KN5.
    xyz = triangles.reshape(-1,3)
    xyz_normals = np.column_stack((xyz, n.repeat(3, axis=0)))
    packed, indices = np.unique(xyz_normals.round(8), axis=0, return_inverse=True)
    vertices = tuple(map(tuple, packed[:,:3].tolist()))
    normals = tuple(map(tuple, packed[:,3:].tolist()))
    uvs = tuple(map(tuple, (packed[:,[0,2]]*.25).tolist()))
    face_ids = indices.reshape(-1,3)
    # At a facet boundary, two intersections can still round to the same exported vertex.
    # Keep the project's strict triangle-index contract even on a nearly tangent edge.
    a,b,c = face_ids.T
    face_ids = face_ids[(a != b) & (a != c) & (b != c)]
    faces = tuple(map(tuple, face_ids.tolist()))
    return Mesh(("MARKING_YELLOW" if color == YELLOW else "MARKING_WHITE") + f"_L{level}",
                color, vertices, faces, normals, uvs)
