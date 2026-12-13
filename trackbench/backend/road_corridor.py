"""Road width transitions, cross-sections and constrained shoulder breaklines."""

from collections import defaultdict
from dataclasses import replace
from itertools import groupby
from math import atan2, ceil, cos, hypot, radians

import numpy as np
from shapely import polygonize, get_parts, get_coordinates, line_interpolate_point
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .progress import checkpoint
from .road_profile import key


def _bend(a, b, c, width, extent, pinned=False):
    """Ease curvature in and out over both approaches, bounded by actual road clearance."""
    ux, uz = b[0]-a[0], b[1]-a[1]
    vx, vz = c[0]-b[0], c[1]-b[1]
    first, second = hypot(ux, uz), hypot(vx, vz)
    if min(first, second) < .1:
        return (b,)
    ux, uz, vx, vz = ux/first, uz/first, vx/second, vz/second
    angle = atan2(ux*vz-uz*vx, ux*vx+uz*vz)
    if abs(angle) < radians(.25) or abs(angle) > radians(179.5):
        return (b,)
    # Curvature ramps linearly into a constant-radius arc, then back to zero.
    # Distributing the turn in metres avoids concentrating most of the heading
    # change at the apex of a spline between sparse OSM nodes.
    approach = min(.48*first, .48*second, 65.)
    transition = .16
    count = 2*max(2, ceil(abs(angle)/(2*radians(1.35)*(1-transition))), ceil(approach/2.5))
    def unit_curve(count):
        t = (np.arange(count)+.5)/count
        heading = np.where(t<transition, t*t/(2*transition),
                           np.where(t>1-transition, 1-transition-(1-t)**2/(2*transition),
                                    t-transition/2)) * (angle/(1-transition))
        travel = np.cumsum(np.column_stack((np.cos(heading),np.sin(heading))),axis=0)
        travel *= 2*cos(angle/2)/hypot(*travel[-1])
        shape = np.vstack(([0.,0.],travel))
        shape[:,0] -= 1.
        mid = shape[count//2].copy()
        if pinned:
            u = np.linspace(0.,1.,count+1)
            shape -= ((4*u*(1-u))**3)[:,None]*mid
        return shape, hypot(*mid)
    shape, deviation = unit_curve(count)
    if pinned:
        vectors=np.diff(shape,axis=0)
        bearings=np.unwrap(np.arctan2(vectors[:,1],vectors[:,0]))
        largest=np.max(np.abs(np.diff(bearings)))
        if largest>radians(3.5):
            count=min(960,2*ceil(.5*count*largest/radians(3.3)))
            shape,deviation=unit_curve(count)
    # Keep the normal displacement at an unmeasured bend within one lane.
    tolerance = min(3.1, max(1.0, .60*width))
    trim = min(approach, tolerance/max(deviation,1.e-9))
    offsets=shape @ np.array(((ux,uz),(-uz,ux)))
    for _ in range(7):
        arc=offsets*trim+b
        arc[0]=(b[0]-trim*ux,b[1]-trim*uz)
        arc[-1]=(b[0]+trim*vx,b[1]+trim*vz)
        if pinned:
            arc[count//2]=b
        if extent is None or extent.covers(LineString(arc)):
            return tuple(map(tuple,arc.tolist()))
        trim *= .5
    return (b,)


def rounded_alignments(roads, *, extent=None, protected=()):
    """Round bends across OSM way boundaries while preserving branches, ends and direction."""
    fixed = {key(p) for p in protected}
    neighbours = defaultdict(set)
    sizes = {}
    # Splitting an OSM way at an existing vertex can leave two coordinates
    # a few nanometres apart. They represent one bend, in either direction.
    chains = [[p for p,_ in groupby(map(key, road.line.coords))] for road in roads]
    for road, points in zip(roads, chains):
        for a, b in zip(points, points[1:]):
            if a != b:
                neighbours[a].add(b)
                neighbours[b].add(a)
        for p in points:
            sizes[p] = min(sizes.get(p, road.width), road.width)
    # Remove survey jitter on dense traces once per physical node, in both
    # directions. Intersections, stops, way ends and meaningful turns stay fixed.
    boundaries = {p for points in chains for p in (points[0], points[-1])}
    adjusted = {}
    for p, adj in neighbours.items():
        if len(adj) != 2 or p in fixed or p in boundaries:
            continue
        a, c = sorted(adj)
        chord = LineString([a,c])
        if chord.length > 24 or chord.distance(Point(p)) > .32:
            continue
        q = chord.interpolate(chord.project(Point(p)))
        candidate = (p[0]*.3 + q.x*.7, p[1]*.3 + q.y*.7)
        if extent is None or extent.covers(LineString([a,candidate,c])):
            adjusted[p] = candidate
    curves = {}
    for p, adj in neighbours.items():
        if len(adj) == 2:
            a, c = sorted(adj)
            curves[p] = (a, c, _bend(adjusted.get(a,a), adjusted.get(p,p), adjusted.get(c,c),
                                     sizes[p], extent, p in fixed))
    result = []
    for road, points in zip(roads, chains):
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


def fit_mountain_clearance(roads, minimum, progress=None):
    """Trim estimated pavement beside a separate parallel arm, never at a crossing."""
    import shapely
    from shapely.ops import substring
    from itertools import chain

    def budget(road):
        d = road.width_decision
        if not d or not d.paved_margin or d.source not in ("road_class","lanes","neighbor_lanes"):
            return 0.
        # Keep two 3.2 m lanes where there are two. Do not take more than
        # the added verges plus 30 cm per lane, or violate a user minimum.
        floor = max(minimum or 0., 5.6 if d.lanes==1 else 3.2*(d.lanes or 2)+.4)
        return max(0., min(road.width-floor,2*d.paved_margin+.30*(d.lanes or 2)))

    sample, ids, stations, steps = [], [], [], []
    for k,road in enumerate(roads):
        if not road.motor:
            continue
        count = max(1,ceil(road.line.length/2.5))
        step = road.line.length/count
        if step < .1:
            continue
        s = (np.arange(count)+.5)*step
        sample.append(get_coordinates(line_interpolate_point(road.line,s)))
        ids.extend([k]*count)
        stations.extend(s)
        steps.extend([step]*count)
    if not sample:
        return roads,0,0
    xy = np.vstack(sample)
    owner,station,step = map(np.asarray,(ids,stations,steps))
    axes = np.asarray([r.line for r in roads],dtype=object)[owner]
    half = np.asarray([r.width/2 for r in roads])[owner]
    spare = np.asarray([budget(r) for r in roads])[owner]
    def offset(sign):
        return get_coordinates(line_interpolate_point(axes,station+sign*step*.49))
    tangent = offset(1)-offset(-1)
    tangent /= np.maximum(1.e-8,np.linalg.norm(tangent,axis=1))[:,None]
    pts = shapely.points(xy)
    tree = shapely.STRtree(pts)
    cuts = np.zeros(len(xy))
    conflict = np.zeros(len(xy),dtype=bool)
    for start in range(0,len(xy),1024):
        checkpoint(progress)
        a,b = tree.query(pts[start:start+1024],predicate="dwithin",distance=min(18.,2*half.max()+1.))
        a += start
        far = (owner[a]!=owner[b]) | (np.abs(station[a]-station[b])>26.)
        parallel = np.abs(np.sum(tangent[a]*tangent[b],axis=1))>.965
        a,b = a[far & parallel],b[far & parallel]
        d = xy[b]-xy[a]
        along = np.abs(np.sum(d*tangent[a],axis=1))
        gap = np.abs(d[:,0]*tangent[a,1]-d[:,1]*tangent[a,0])
        loss = half[a]+half[b]+.45-gap
        # Ignore shared alignments (e.g. A to B and back), tangent joins and junctions.
        take = (gap>3.5)&(along<1.6)&(loss>0)
        a,b,loss = a[take],b[take],loss[take]
        reserve = spare[a]+spare[b]
        np.maximum.at(cuts,a,spare[a]*np.minimum(1.,2*loss/np.maximum(reserve,1.e-6)))
        conflict[a[loss>reserve/2+.45]]=True
    parts = defaultdict(list)
    unresolved=0
    # Require a sustained conflict. Expand its zone to leave room for the
    # same smooth end transitions used by asphalt and painted stripes.
    cursor = 0
    for k,group in groupby(ids):
        n = sum(1 for _ in group)
        sl = slice(cursor,cursor+n)
        cursor+=n
        keep = (cuts[sl]>.04)|conflict[sl]
        boundaries = np.flatnonzero(np.diff(np.r_[False,keep,False]))
        zones=[]
        for i,j in boundaries.reshape(-1,2):
            ds = step[sl][i]
            if (j-i)*ds < 9:
                continue
            if conflict[sl][i:j].any():
                unresolved+=1
            trim = float(cuts[sl][i:j].max())
            if trim<=.04:
                continue
            road=roads[k]
            left,right = max(0.,i*ds-14.),min(road.line.length,j*ds+14.)
            if left < 8:left=0.
            if road.line.length-right < 8:right=road.line.length
            if zones and left<=zones[-1][1]+12.:
                left,_,previous=zones.pop()
                trim=max(trim,previous)
            zones.append((left,right,trim))
        if not zones:
            continue
        d=road.width_decision
        last=0.
        for a,b,trim in zones:
            if a>last:
                parts[k].append(replace(road,line=substring(road.line,last,a)))
            width=round(road.width-trim,4)
            decision=replace(d,metres=width,factor=round(width/d.base,5),
                             paved_margin=max(.20,round(d.paved_margin-trim/2,4)),clearance_trim=round(trim,3))
            parts[k].append(replace(road,line=substring(road.line,a,b),width=width,width_decision=decision))
            last=b
        if last<road.line.length:
            parts[k].append(replace(road,line=substring(road.line,last,road.line.length)))
    return list(chain.from_iterable(parts.get(i,[r]) for i,r in enumerate(roads))),len(parts),unresolved


def endpoint_widths(roads):
    neighbors = defaultdict(dict)
    for road in roads:
        for p in (road.line.coords[0], road.line.coords[-1]):
            neighbors[key(p)][road.line.normalize().wkb] = road.width
    return {p:sum(ends.values())/len(ends) for p,ends in neighbors.items()}


def width_stations(line,width,ends,*,margin=None,end_margins=None):
    """Paired edges and paint share exactly the same width through a way boundary."""
    length=line.length
    taper=min(length/2,max(12.,max(abs(w-width) for w in ends)*4))
    coords=np.asarray(line.coords)
    stations=np.unique(np.r_[np.clip(np.r_[0.,np.cumsum(np.linalg.norm(np.diff(coords,axis=0),axis=1))],0.,length),
                             np.linspace(0,taper,max(3,ceil(taper/1.5)+1)),
                             length-np.linspace(0,taper,max(3,ceil(taper/1.5)+1))])
    center=get_coordinates(line_interpolate_point(line,stations))
    before=get_coordinates(line_interpolate_point(line,np.maximum(0.,stations-.12)))
    after=get_coordinates(line_interpolate_point(line,np.minimum(length,stations+.12)))
    vectors=after-before
    normals=np.column_stack((-vectors[:,1],vectors[:,0]))/np.maximum(1.e-9,np.linalg.norm(vectors,axis=1))[:,None]
    weights=np.clip(np.stack((stations,length-stations))/taper,0.,1.)
    weights=1-weights*weights*(3-2*weights)
    widths=width+(ends[0]-width)*weights[0]+(ends[1]-width)*weights[1]
    if margin is not None:
        edges=margin+(end_margins[0]-margin)*weights[0]+(end_margins[1]-margin)*weights[1]
        return center,normals,widths,edges
    return center,normals,widths


def footprints(roads, progress=None):
    neighbors=endpoint_widths(roads)
    result = []
    for road in roads:
        checkpoint(progress)
        line, width = road.line, road.width
        ends = [neighbors[key(p)] for p in (line.coords[0],line.coords[-1])]
        if all(abs(w-width) < .01 for w in ends):
            result.append(line.buffer(width/2, quad_segs=20))
            continue
        center,normals,widths=width_stations(line,width,ends)
        left,right=center+normals*widths[:,None]/2,center-normals*widths[:,None]/2
        outline=Polygon(np.concatenate((left,right[::-1])))
        if not outline.is_valid:
            # Extremely tight hairpins can fold the inner edge. Union local quads
            # so only the overlapping inner shoulder is clipped.
            outline=unary_union([Polygon([a,b,d,c]).buffer(0) for a,b,c,d in zip(left,left[1:],right,right[1:])])
        result.append(unary_union([outline,Point(center[0]).buffer(ends[0]/2,quad_segs=12),
                                   Point(center[-1]).buffer(ends[1]/2,quad_segs=12)]))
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


def ground_cells(grid, hole, corridor, shoulder, blend, progress, *, drain=0.):
    from shapely.prepared import prep
    from .progress import update

    # Put vertices on both sides of the shoulder and across the cut/fill.
    # Simplifying only the outer contours leaves the pavement seam exact.
    distances = [shoulder]
    if drain:
        distances.extend((shoulder+drain/2, shoulder+drain))
    if blend:
        distances.extend(shoulder + drain + f*blend for f in (.24, .6, 1.))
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
