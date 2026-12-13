"""Original roadside modules placed against the final triangulated landscape."""
from collections import defaultdict
from math import cos, sin, pi
from random import Random
from shapely.ops import unary_union
from shapely.prepared import prep
from ..geometry import Mesh
from .scenery import Parts, GroundTriangles
from .progress import checkpoint
from .road_profile import components


def split_slopes(ground, progress):
    """Partition faces, never duplicate collision triangles. Project cliffs along the dominant axis."""
    groups = defaultdict(list)
    for i, face in enumerate(ground.triangles):
        if i%2048==0:
            checkpoint(progress)
        nx,ny,nz = (sum(ground.normals[k][a] for k in face)/3 for a in range(3))
        cliff = ny < .81 or ground.material == "ground_rock"
        groups[("x" if abs(nx)>abs(nz) else "z") if cliff else "base"].append(face)
    for plane,faces in groups.items():
        remap = {}
        triangles = tuple(tuple(remap.setdefault(k,len(remap)) for k in face) for face in faces)
        vertices = tuple(ground.positions[i] for i in remap)
        normals = tuple(ground.normals[i] for i in remap)
        if plane == 'base':
            yield Mesh(ground.name,ground.material,vertices,triangles,normals,tuple(ground.uvs[i] for i in remap))
        else:
            uv = tuple(((z if plane=="x" else x)/5,-y/5) for x,y,z in vertices)
            yield Mesh('1ROCK_BANK_'+plane,'ground_rock',vertices,triangles,normals,uv)


def _column(part,x,y,z,h,r,segments=6):
    def ring(d):
        return part.ring([(x+r*cos(i*2*pi/segments),y+d,z+r*sin(i*2*pi/segments)) for i in range(segments)])
    bottom,top=ring(0),ring(h)
    part.connect(bottom,top)
    part.faces.extend((top[0],top[j+1],top[j]) for j in range(1,segments-1))


def _outcrop(parts,rng,x,y,z,r):
    n=7
    phase=rng.random()*pi
    last=None
    for dy,scale in ((-.70,.95),(.14,1.),(.65,.70),(.88,.30)):
        vertices=[]
        for i in range(n):
            a = phase+i*2*pi/n
            radius = r*scale*rng.uniform(.76,1.12)
            vertices.append((x+radius*cos(a),y+r*(dy+rng.uniform(-.085,.085)),z+radius*.77*sin(a)))
        ring=parts.ring(vertices)
        if last is not None:
            parts.connect(last,ring)
        last=ring
    parts.faces.extend((ring[0],ring[j+1],ring[j]) for j in range(1,n-1))


def furnish(ground, masks, step, progress, reserve=None):
    posts = Parts("TW_DELINEATOR","paint")
    strips = Parts("TW_AMBER_REFLECTOR","paint_yellow")
    rocks = Parts("TW_BOULDER","stone")
    sample = GroundTriangles(ground,step,progress).height
    rng = Random(613)
    occupied = prep(unary_union(list(masks.values())).buffer(1.4))
    excluded=prep(reserve.buffer(1.6)) if reserve is not None and not reserve.is_empty else None
    road = masks[0].simplify(.15)
    used=set()
    counts = dict(reflectors=0,rocks=0)
    for kind,offset,spacing in (('reflectors',2.05,23.),('rocks',8.,12.),('rocks',24.,24.)):
        for line in components(road.buffer(offset,quad_segs=4).boundary):
            if line.length<spacing:
                continue
            for i in range(int(line.length/spacing)):
                if i%100==0:
                    checkpoint(progress)
                if counts[kind]>=6000:
                    break
                p=line.interpolate((i+.5)*spacing)
                x,z=p.x,p.y
                cell = round(x/3),round(z/3)
                if cell in used or occupied.covers(p) or (excluded and excluded.covers(p)):
                    continue
                y=sample(x,z)
                if y is None:
                    continue
                if kind=='reflectors':
                    _column(posts,x,y-.16,z,1.01,.068)
                    _column(strips,x,y+.67,z,.13,.074)
                else:
                    r=rng.uniform(.36,1.32)
                    if any(sample(x+dx,z+dz) is None for dx,dz in ((r,0),(-r,0),(0,r),(0,-r))):
                        continue
                    _outcrop(rocks,rng,x,y,z,r)
                used.add(cell)
                counts[kind]+=1
    return [m for part in (posts,strips,rocks) if (m:=part.mesh(progress))],counts
