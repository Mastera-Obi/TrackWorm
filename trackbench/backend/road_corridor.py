"""Road width transitions, cross-sections and constrained shoulder breaklines."""

from collections import defaultdict
from dataclasses import replace
from math import atan2, ceil, copysign, cos, hypot, radians, sin, tan

from shapely import polygonize, get_parts
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from .progress import checkpoint
from .road_profile import ease, key


def _bend(a, b, c, width, extent):
    """Circular fillet tangent to both approaches; constrain its offset to the lane."""
    ux, uz = b[0]-a[0], b[1]-a[1]
    vx, vz = c[0]-b[0], c[1]-b[1]
    first, second = hypot(ux, uz), hypot(vx, vz)
    if min(first, second) < .1:
        return (b,)
    ux, uz, vx, vz = ux/first, uz/first, vx/second, vz/second
    angle = atan2(ux*vz-uz*vx, ux*vx+uz*vz)
    if abs(angle) < radians(3) or abs(angle) > radians(176):
        return (b,)
    half = abs(angle)/2
    # Inferred boulevard widths must not pull the chosen route several lanes away from its OSM axis.
    lateral_limit = min(3.1, max(.8, .44*width))
    trim = min(.44*first, .44*second, 24., max(5., 1.8*width)*tan(half), lateral_limit/tan(half/2))
    # An even number lets two neighbouring OSM ways share the exact middle station.
    steps = 2*max(1, ceil(abs(angle)/radians(12)))
    sign = copysign(1, angle)
    for _ in range(7):
        radius = trim/tan(half)
        x, z = b[0]-trim*ux, b[1]-trim*uz
        cx, cz = x-sign*uz*radius, z+sign*ux*radius
        rx, rz = x-cx, z-cz
        arc = [(cx+rx*cos(angle*j/steps)-rz*sin(angle*j/steps),
                cz+rx*sin(angle*j/steps)+rz*cos(angle*j/steps)) for j in range(steps+1)]
        arc[0], arc[-1] = (x, z), (b[0]+trim*vx, b[1]+trim*vz)
        if extent is None or extent.covers(LineString(arc)):
            return tuple(arc)
        trim *= .5
    return (b,)


def rounded_alignments(roads, *, extent=None, protected=()):
    """Round bends across OSM way boundaries while preserving branches, ends and direction."""
    fixed = {key(p) for p in protected}
    neighbours = defaultdict(set)
    sizes = {}
    for road in roads:
        points = [key(p) for p in road.line.coords]
        for a, b in zip(points, points[1:]):
            if a != b:
                neighbours[a].add(b)
                neighbours[b].add(a)
        for p in points:
            sizes[p] = min(sizes.get(p, road.width), road.width)
    curves = {}
    for p, adj in neighbours.items():
        if len(adj) == 2 and p not in fixed:
            a, c = sorted(adj)
            curves[p] = (a, c, _bend(a, p, c, sizes[p], extent))
    result = []
    for road in roads:
        points = [key(p) for p in road.line.coords]
        ring = road.line.is_ring
        line = []
        for i, p in enumerate(points):
            record = curves.get(p)
            if not record:
                line.append(p)
                continue
            a, c, arc = record
            before = points[i-1] if i else None
            after = points[i+1] if i+1 < len(points) else None
            if before is not None and after is not None and {before, after} != {a, c}:
                line.append(p)
                continue
            if before == c or after == a:
                arc = arc[::-1]
            mid = len(arc)//2
            line.extend(arc[mid:] if i == 0 else arc[:mid+1] if i+1 == len(points) else arc)
        if ring:
            line[-1] = line[0]
        result.append(replace(road, line=LineString(line)))
    return result


def footprints(roads, progress=None):
    neighbors = defaultdict(dict)
    for road in roads:
        for p in (road.line.coords[0], road.line.coords[-1]):
            neighbors[key(p)][road.line.normalize().wkb] = road.width
    result = []
    for road in roads:
        checkpoint(progress)
        line, width = road.line, road.width
        ends = [sum(neighbors[key(p)].values()) / len(neighbors[key(p)])
                for p in (line.coords[0], line.coords[-1])]
        if all(abs(w-width) < .01 for w in ends):
            result.append(line.buffer(width/2, quad_segs=8))
            continue
        # Adjacent OSM ways meet at a common width and taper back to their
        # measured/estimated widths over a metric approach on either side.
        taper = min(line.length/2, max(12., max(abs(w-width) for w in ends)*4))
        stations = {line.length, *(j*taper/4 for j in range(5)),
                    *(line.length-j*taper/4 for j in range(5))}
        station = 0.
        for a,b in zip(line.coords, list(line.coords)[1:]):
            station += hypot(b[0]-a[0], b[1]-a[1])
            stations.add(min(line.length, station))
        last = None
        strips = []
        for s in sorted(stations):
            local = width + (ends[0]-width)*(1-ease(s/taper)) + (ends[1]-width)*(1-ease((line.length-s)/taper))
            disc = line.interpolate(s).buffer(local/2, quad_segs=8)
            if last is not None:
                strips.append(last.union(disc).convex_hull)
            last = disc
        result.append(unary_union(strips))
    return result


def layered_footprints(layers, extent, road_step, progress=None):
    masks = {}
    junctions = defaultdict(dict)
    for level, roads in layers.items():
        masks[level] = unary_union(footprints(roads, progress)).intersection(extent)
        for road in roads:
            for point in (road.line.coords[0], road.line.coords[-1]):
                group = junctions[key(point)]
                group[level] = max(group.get(level,0.),road.width)
    # Rounded endpoint caps of two connected levels occupy the same space
    # while the ramp is still at its joining height. Give those triangles to
    # one deck. Projected crossings without a shared endpoint stay intact.
    for point, widths in junctions.items():
        if len(widths) < 2:
            continue
        levels = sorted(widths, key=lambda n:(abs(n),n))
        for i, level in enumerate(levels[1:],1):
            for prior in levels[:i]:
                cap = Point(point).buffer(max(widths[prior],widths[level])*.6+.1, quad_segs=8)
                masks[level] = masks[level].difference(masks[prior].intersection(cap))
    return {level:shape.segmentize(road_step) for level,shape in masks.items()}


def cross_sections(mask, roads, broad_width, step, progress=None):
    """Imprint left/right station pairs before road and ground are triangulated."""
    cuts = [mask.boundary]
    used = set()
    for road in roads:
        line = road.line.normalize()
        if line.wkb in used:
            continue
        used.add(line.wkb)
        length = line.length
        count = max(1, ceil(length / max(2., step)))
        cuts.append(line.segmentize(step))
        stations = {length*i/count for i in range(1,count)}
        d = 0.
        points = list(line.coords)
        for a, b in zip(points, points[1:-1]):
            d += hypot(b[0]-a[0],b[1]-a[1])
            stations.add(d)
        for i, d in enumerate(sorted(stations)):
            if i % 256 == 0:
                checkpoint(progress)
            p = line.interpolate(d)
            a = line.interpolate(max(0., d-.15))
            b = line.interpolate(min(length, d+.15))
            dx, dz = b.x-a.x, b.y-a.y
            norm = hypot(dx, dz)
            if norm < 1e-6:
                continue
            nx, nz = -dz*broad_width/norm, dx*broad_width/norm
            cuts.append(LineString([(p.x-nx,p.y-nz),(p.x+nx,p.y+nz)]))
    if len(cuts) == 1:
        return [mask], mask
    polygons = polygonize(get_parts(unary_union(cuts)))
    panels = [p for p in polygons.geoms if mask.contains(p.representative_point())]
    # Both meshes use every stamped boundary vertex, including the stations
    # where a sloped deck meets its shoulder.
    return panels, unary_union(panels)


def ground_cells(grid, hole, corridor, shoulder, blend, progress):
    from shapely.prepared import prep
    from .progress import update

    # Put vertices on both sides of the shoulder and across the cut/fill.
    # Simplifying only the outer contours leaves the pavement seam exact.
    distances = [shoulder]
    if blend:
        distances.extend(shoulder + f*blend for f in (.24, .6, 1.))
    outline = corridor.simplify(.12, preserve_topology=True)
    # The first ring is the edge of the level shoulder. Approximation here lets
    # cut/fill interpolate back into the level strip on the inside of a bend.
    bands = [corridor.buffer(shoulder, quad_segs=4)]
    bands.extend(outline.buffer(d, quad_segs=4).simplify(.16, preserve_topology=True)
                 for d in distances[1:])
    boundaries = [prep(band.boundary) for band in bands]
    hole_test = prep(hole)
    count = grid.cell_count()
    for i, cell in enumerate(grid.cells()):
        if i % 48 == 0:
            update(progress, 100*i/count, f"正在生成路肩和地形 {i:,}/{count:,}")
        inside = cell.difference(hole) if hole_test.intersects(cell) else cell
        for band, boundary in zip(bands, boundaries):
            if boundary.intersects(inside):
                yield inside.intersection(band)
                inside = inside.difference(band)
        yield inside
