"""Road width transitions, cross-sections and constrained shoulder breaklines."""

from collections import Counter, defaultdict
from dataclasses import replace
from math import acos, ceil, hypot, radians, sin

from shapely import polygonize, get_parts
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from .progress import checkpoint
from .road_profile import ease, key


def rounded_alignments(roads):
    """Round digitized bends within 45 cm while preserving network junctions."""
    unique = {r.line.normalize().wkb:r.line.normalize() for r in roads}
    uses = Counter(p for line in unique.values() for p in set(map(key,line.coords)))
    for wkb,line in unique.items():
        points = list(line.coords)
        if len(points) <= 2 or line.is_ring:
            continue
        curve = [points[0]]
        for a,b,c in zip(points,points[1:],points[2:]):
            va, vc = (a[0]-b[0],a[1]-b[1]), (c[0]-b[0],c[1]-b[1])
            la, lc = hypot(*va), hypot(*vc)
            if min(la,lc)<.1 or uses[key(b)]>1:
                curve.append(b)
                continue
            angle = acos(max(-1.,min(1.,-(va[0]*vc[0]+va[1]*vc[1])/(la*lc))))
            if angle < radians(2):
                curve.append(b)
                continue
            cut = min(.42*la,.42*lc,8.,.9/sin(angle/2))
            before = (b[0]+cut*va[0]/la,b[1]+cut*va[1]/la)
            after = (b[0]+cut*vc[0]/lc,b[1]+cut*vc[1]/lc)
            n = max(2,ceil(angle/radians(4)))
            for j in range(n+1):
                t = j/n
                curve.append(tuple((1-t)**2*before[k]+2*(1-t)*t*b[k]+t*t*after[k] for k in (0,1)))
        unique[wkb] = LineString([*curve,points[-1]])
    result = []
    for road in roads:
        canonical = road.line.normalize()
        line = unique[canonical.wkb]
        if road.line.is_ring:
            line = road.line
        elif road.line.coords[0] != canonical.coords[0]:
            line = line.reverse()
        result.append(replace(road,line=line))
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
    bands = [outline.buffer(d, quad_segs=4).simplify(.16, preserve_topology=True) for d in distances]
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
