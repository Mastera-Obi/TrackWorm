"""Original parametric bridge kit. X/Z in metres, Y measured at the generated deck."""
from math import ceil, hypot
from shapely.geometry import Point
from shapely.prepared import prep
from shapely.ops import unary_union

from .progress import checkpoint
from .scenery import Parts, GroundTriangles


def beam(parts, a, b, width, depth):
    """Closed rectangular girder with vertical ends and a sloping top."""
    dx, dz = b[0]-a[0], b[2]-a[2]
    length = hypot(dx,dz)
    if length < .001:
        return
    nx, nz = -dz*.5*width/length, dx*.5*width/length
    def section(p):
        x,y,z = p
        return parts.ring([(x+nx,y,z+nz), (x-nx,y,z-nz),
                           (x-nx,y-depth,z-nz), (x+nx,y-depth,z+nz)])
    first,last = section(a),section(b)
    parts.connect(first,last)
    for ring in (first,last[::-1]):
        i,j,k,l = ring
        parts.faces.extend([(i,j,k),(i,k,l)])


def post(parts, x, z, bottom, top, size):
    if top > bottom:
        beam(parts,(x-size/2,top,z),(x+size/2,top,z),size,top-bottom)


def bridge_kit(layers, masks, profiles, ground, surface, extras, guardrails, progress):
    """Respect existing driving decks. Context crossings are scenery, never start grids."""
    floor = GroundTriangles(ground,16,progress) if ground else None
    def base(x,z):
        y = floor.height(x,z) if floor else None
        return surface(x,z) if y is None else y

    structure = Parts("TW_BRIDGE_GIRDERS","rail")
    supports = Parts("TW_BRIDGE_PIERS","rail")
    parapets = Parts("TW_BRIDGE_PARAPETS","rail")
    counts = dict(spans=0, footbridges=0, piers=0, fork_caps=0)
    visited = set()
    occupied = {}
    def span(road, context):
        checkpoint(progress)
        axis = road.line
        address = (road.layer,axis.normalize().wkb)
        if address in visited or axis.length < .5:
            return
        visited.add(address)
        level = road.layer
        foot = not road.motor
        width = road.width
        if level not in occupied:
            other = [mask for k,mask in masks.items() if k!=level]
            occupied[level] = prep(unary_union(other).buffer(2.1))
        avoid = occupied[level]
        length = axis.length
        count = max(1,ceil(length/2))
        def position(d):
            p = axis.interpolate(d)
            return p.x,p.y
        def edge(d,side):
            x,z = position(d)
            a,b = position(max(0,d-.25)),position(min(length,d+.25))
            dx,dz = b[0]-a[0],b[1]-a[1]
            scale = side*(width*.5-.09)/max(.001,hypot(dx,dz))
            return x-dz*scale,z+dx*scale
        # Unrouted OSM overpasses use a level slab above the underpassing roadway.
        if context:
            heights = []
            for i in range(count+1):
                x,z = position(length*i/count)
                heights.append(base(x,z))
                for k,mask in masks.items():
                    if k<level and mask.covers(Point(x,z)):
                        heights.append(profiles[k].height(x,z))
            elevation = max(heights)+5.4
        def height(x,z):
            return elevation if context else profiles[level].height(x,z)
        def at(d,side=0,offset=0):
            x,z = edge(d,side) if side else position(d)
            return x,height(x,z)+offset,z
        counts['spans'] += 1
        counts['footbridges'] += int(foot)
        for i in range(count):
            if i%128 == 0:
                checkpoint(progress)
            a,b = length*i/count,length*(i+1)/count
            top = 0 if context else -.12
            beam(structure,at(a,offset=top),at(b,offset=top),width*.97,.48 if foot else .72)
            if context or foot or not guardrails:
                for side in (-1,1):
                    beam(parapets,at(a,side,1.12),at(b,side,1.12),.12,.11)
                    beam(parapets,at(a,side,.57),at(b,side,.57),.09,.09)
                    x,y,z = at(a,side)
                    post(parapets,x,z,y-.15,y+1.12,.12)
        # Support stations are independent from the road tessellation.
        bays = max(1,ceil(length/(18 if foot else 27)))
        for i in range(bays+1):
            d = min(length*.95,max(length*.05,i*length/bays))
            x,y,z = at(d)
            if avoid.intersects(Point(x,z)):
                continue
            bottom = base(x,z)-.4
            if y-bottom < 1.3:
                continue
            post(supports,x,z,bottom,y-.4,.72 if foot else 1.35)
            beam(supports,at(d,-.74,-.41),at(d,.74,-.41),1.25,.55)
            if not foot and y-bottom>3.8:
                for side in (-1,1):
                    tip=at(d,side*.57,-.68)
                    beam(supports,(x,y-2.55,z),tip,.68,.43)
                    beam(structure,at(d,.48*side,-.69),at(d,.66*side,-.69),1.45,.2)
                counts["fork_caps"]+=1
            counts['piers'] += 1

    for level, roads in layers.items():
        if level>0:
            for road in roads:
                span(road,False)
    for road in extras:
        span(road,True)
    meshes = [part.mesh(progress) for part in (structure,supports,parapets) if part.faces]
    return meshes, counts

