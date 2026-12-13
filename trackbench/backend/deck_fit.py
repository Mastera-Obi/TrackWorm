"""Layer-local deck fairing and mesh diagnostics in metres."""
import math
from functools import lru_cache
from collections import Counter
import numpy as np
import shapely as sh
from .progress import checkpoint


def regular_panels(cells,spacing,progress):
    """Clip a regular station grid. No intersecting fans at the apex of a turn."""
    for i,cell in enumerate(cells):
        if i%16==0:
            checkpoint(progress)
        if cell.is_empty:continue
        a,b,c,d=cell.bounds
        ix,iz=math.floor(a/spacing),math.floor(b/spacing)
        nx,nz=math.ceil(c/spacing)-ix,math.ceil(d/spacing)-iz
        for j in range(0,nx*nz,512):
            checkpoint(progress)
            ids=np.arange(j,min(nx*nz,j+512))
            u=ids%nx+ix;v=ids//nx+iz
            tiles=sh.box(u*spacing,v*spacing,(u+1)*spacing,(v+1)*spacing)
            sh.prepare(cell)
            full=sh.covers(cell,tiles)
            yield from tiles[full]
            edge=tiles[~full]
            if len(edge):
                pieces=sh.intersection(edge[sh.intersects(cell,edge)],cell)
                yield from pieces[sh.area(pieces)>1.e-7]


class Blend:
    """Cubic B-spline partition of unity around bends and at-grade intersections.

    Construct a single height field per level. On long tangents leave the old
    metric fit intact. Never interpolate across a separate bridge deck.
    """
    def __init__(self,profile,sections,mask,setting):
        self.profile=profile
        self.original=profile.height
        self.constant=profile.constant
        self.scale={"gentle":1.25,"auto":1.85,"strong":2.45}[setting]
        self.lookup={}
        self.touched=0
        self.mask=mask
        sh.prepare(mask)
        def mark(x,z,radius):
            for i in range(math.floor((x-radius)/6),math.floor((x+radius)/6)+1):
                for j in range(math.floor((z-radius)/6),math.floor((z+radius)/6)+1):
                    self.lookup.setdefault((i,j),[]).append((x,z,radius))
        endpoints=Counter()
        for road in sections:
            coords=sh.get_coordinates(road.line)
            r=max(9.,min(20.,road.width*1.5))
            for x,z in coords[[0,-1]]:endpoints[round(x,4),round(z,4)]+=1
            if len(coords)<3:continue
            a=np.diff(coords,axis=0)
            u=a/np.maximum(1.e-8,np.linalg.norm(a,axis=1))[:,None]
            last=None
            for x,z in coords[1:-1][np.linalg.norm(np.diff(u,axis=0),axis=1)>.007]:
                if last and math.hypot(x-last[0],z-last[1])<2:continue
                mark(x,z,r)
                last=x,z
        lines=getattr(profile,"lines",getattr(getattr(profile,"base",None),"lines",()))
        for line in lines:
            for x,z in (line.coords[0],line.coords[-1]):
                endpoints[round(x,4),round(z,4)]+=1
        for (x,z),n in endpoints.items():
            if n>2:mark(x,z,15.)
        self.height=lru_cache(maxsize=160000)(self.sample)
        self.node=lru_cache(maxsize=160000)(self._node)

    def __getattr__(self,key):
        return getattr(self.profile,key)

    def _node(self,i,j):
        x,z=i*self.scale,j*self.scale
        if not sh.intersects_xy(self.mask,x,z):return None
        return self.original(x,z)

    @staticmethod
    def weights(t):
        return ((1-t)**3,4-6*t*t+3*t**3,1+3*t+3*t*t-3*t**3,t**3)

    def sample(self,x,z):
        y=self.original(x,z)
        zones=self.lookup.get((math.floor(x/6),math.floor(z/6)))
        if not zones:return y
        fade=0.
        for a,b,r in zones:
            u=(r-math.hypot(a-x,b-z))/(r*.5)
            if u>fade:fade=min(1.,u)
            if fade==1:break
        if not fade:return y
        u,v=x/self.scale,z/self.scale
        i,j=math.floor(u),math.floor(v)
        wx,wz=self.weights(u-i),self.weights(v-j)
        total=weight=0.
        for a,fx in enumerate(wx):
            for b,fz in enumerate(wz):
                value=self.node(i+a-1,j+b-1)
                if value is None:continue
                # Far-apart shelves of an unconnected switchback must not
                # bias one another when their horizontal projections are close.
                w=fx*fz/(1+((value-y)/1.3)**6)
                total+=(value-y)*w
                weight+=w
        if weight<.001:return y
        self.touched+=1
        return y+fade*fade*(3-2*fade)*total/max(weight,12.)


def inspect_mesh(mesh,layer,frame):
    """Compare normals only across welded edges. Ignore sub-centimetre edge noise in the summary."""
    p=np.asarray(mesh.positions,float)
    f=np.asarray(mesh.triangles,int)
    if not len(f):return {}
    face=p[f]
    n=np.cross(face[:,1]-face[:,0],face[:,2]-face[:,0])
    area=np.linalg.norm(n,axis=1)
    n/=np.maximum(1.e-12,area)[:,None]
    edges=np.vstack([f[:,[0,1]],f[:,[1,2]],f[:,[2,0]]])
    ids=edges.min(axis=1)*len(p)+edges.max(axis=1)
    order=ids.argsort()
    a=np.flatnonzero(np.diff(ids[order])==0)
    first,second=order[a],order[a+1]
    i,j=first%len(f),second%len(f)
    valid=(area[i]>.005)&(area[j]>.005)
    i,j,first=i[valid],j[valid],first[valid]
    angles=np.degrees(np.arccos(np.clip(np.sum(n[i]*n[j],axis=1),-1.,1.)))
    rows=[]
    for idx in np.argsort(-angles)[:60]:
        x,y,z=p[edges[first[idx]]].mean(axis=0)
        if any(math.hypot(x-row['x'],z-row['z'])<5 for row in rows):continue
        loc=frame.to_wgs84(x,z)
        rows.append(dict(x=round(float(x),2),z=round(float(z),2),lat=round(float(loc.lat),7),
                         lon=round(float(loc.lon),7),angle=round(float(angles[idx]),2)))
        if len(rows)==4:break
    return dict(layer=layer,edges=len(angles),over_8=int((angles>8).sum()),
                p99_deg=round(float(np.percentile(angles,99)),3) if len(angles) else 0.,
                max_deg=round(float(angles.max()),3) if len(angles) else 0.,spots=rows)


def fair_edges(mesh,setting,progress,crown=0.,portal=None):
    """Project jumps in cross-edge slope onto a bounded interval.

    The tangential slope already agrees along a welded edge. Project only
    its perpendicular derivative, leaving any tilted plane exactly intact.
    """
    from dataclasses import replace
    p=np.asarray(mesh.positions,float)
    f=np.asarray(mesh.triangles,int)
    edges=np.vstack([f[:,[0,1,2]],f[:,[1,2,0]],f[:,[2,0,1]]])
    ids=edges[:,:2].min(axis=1)*len(p)+edges[:,:2].max(axis=1)
    order=ids.argsort()
    k=np.flatnonzero(np.diff(ids[order])==0)
    if not len(k):return mesh,0.
    l,r,a=edges[order[k]].T
    b=edges[order[k+1],2]
    coords=p[:,[0,2]]
    vec=coords[r]-coords[l]
    length=np.maximum(.000001,np.linalg.norm(vec,axis=1))
    def terms(t):
        v=coords[t]-coords[l]
        u=np.sum(v*vec,axis=1)/length**2
        dist=np.abs(v[:,0]*vec[:,1]-v[:,1]*vec[:,0])/length
        return u,1/np.maximum(.00001,dist)
    u,s=terms(a)
    v,t=terms(b)
    coeff=np.stack([(u-1)*s+(v-1)*t,-u*s-v*t,s,t],axis=1)
    indices=np.stack([l,r,a,b],axis=1)
    y=p[:,1].copy()
    # Allow the intentional break of camber at a crowned centre line.
    limit=max(2.02*crown/100,{"auto":.036,"strong":.023,"gentle":.065}[setting])
    # Shared portal vertices have already sampled the final lower deck.
    # Permit millimetre corrections on sliver triangles at the cropped rim.
    fixed=np.zeros(len(y),dtype=bool)
    if portal is not None:
        for i in np.unique(edges[order[np.r_[True,np.diff(ids[order])!=0]&np.r_[np.diff(ids[order])!=0,True]],:2]):
            fixed[i]=portal(*coords[i])
    movable=coeff*np.where(fixed[indices],.045,1.) if portal is not None else coeff
    inv=1/np.maximum(1.e-12,np.sum(movable*coeff,axis=1))
    # Acute boundary slivers converge slowly under single-edge projection.
    # Replace a small neighbourhood by a tapered least-squares tangent patch
    # first. The fit uses metre distances, not triangle counts.
    source=y.copy()
    neighbours=None
    def vicinity(j,radius,tree,origin):
        nonlocal neighbours
        if neighbours is None:
            neighbours=[set() for _ in p]
            for va,vb,vc in f.tolist():
                neighbours[va].update((vb,vc))
                neighbours[vb].update((va,vc))
                neighbours[vc].update((va,vb))
        candidates=set(tree.query(sh.Point(origin),predicate="dwithin",distance=radius).tolist())
        search=list(candidates.intersection(indices[j].tolist()))
        visited=set(search)
        while search:
            for vertex in neighbours[search.pop()]:
                if vertex in candidates and vertex not in visited:
                    visited.add(vertex)
                    search.append(vertex)
        return np.asarray(sorted(visited),dtype=int)

    for radius in (3.8,2.6):
        jump=np.einsum("ij,ij->i",y[indices],coeff)
        hot=np.flatnonzero((np.abs(jump)>.105)&(length>.015))
        if not len(hot):break
        tree=sh.STRtree(sh.points(coords))
        for j in hot[np.argsort(-np.abs(jump[hot]))[:512]]:
            origin=(coords[l[j]]+coords[r[j]])*.5
            near=vicinity(j,radius,tree,origin)
            xy=coords[near]-origin
            weight=np.maximum(0.,1-np.sum(xy**2,axis=1)/(radius*radius))**2
            keep=np.abs(y[near]-y[l[j]])<1.4
            weight*=keep
            if np.count_nonzero(weight)<5:continue
            mat=np.column_stack((xy,np.ones(len(xy))))
            plane=np.linalg.lstsq(mat*weight[:,None],y[near]*weight,rcond=1.e-6)[0]
            y[near]+=(mat@plane-y[near])*weight
        if portal is not None:y[fixed]=np.clip(y[fixed],source[fixed]-.004,source[fixed]+.004)
        np.clip(y,source-.42,source+.42,out=y)
    bound=np.where(fixed,.004,.30) if portal is not None else .30
    for it in range(64):
        if it%4==0:checkpoint(progress)
        jump=np.einsum("ij,ij->i",y[indices],coeff)
        active=np.flatnonzero(np.abs(jump)>limit+.0002)
        if not len(active):break
        # Re-evaluate the residual after each neighbour to avoid oscillation.
        for j in active:
            ix=indices[j]
            c=coeff[j]
            value=c@y[ix]
            if abs(value)>limit:
                y[ix]-=movable[j]*((value-math.copysign(limit,value))*inv[j])
        np.clip(y,source-bound,source+bound,out=y)
    # Thin wedges can leave almost parallel projection constraints. Blend
    # their connected star onto a plane, retaining a smooth annulus.
    for radius in (4.,6.,8.):
        jump=np.abs(np.einsum("ij,ij->i",y[indices],coeff))
        hot=np.flatnonzero((jump>max(.105,limit*1.5))&(length>.025)&(s<500)&(t<500))
        if not len(hot):break
        tree=sh.STRtree(sh.points(coords))
        clusters=[]
        for j in hot[np.argsort(-jump[hot])[:256]]:
            origin=(coords[l[j]]+coords[r[j]])*.5
            if any(np.linalg.norm(origin-pt)<radius*.45 for pt in clusters):continue
            clusters.append(origin)
            near=vicinity(j,radius,tree,origin)
            xy=coords[near]-origin
            dist=np.linalg.norm(xy,axis=1)
            ok=np.abs(y[near]-y[l[j]])<.6+.32*dist
            if ok.sum()<5:continue
            mat=np.column_stack((xy,np.ones(len(xy))))
            plane=np.linalg.lstsq(mat[ok],y[near][ok],rcond=1.e-6)[0]
            weight=np.clip((1.-dist/radius)*1.9,0,1)*ok
            y[near]+=(mat@plane-y[near])*weight**2*(3-2*weight)
        if portal is not None:y[fixed]=np.clip(y[fixed],source[fixed]-.004,source[fixed]+.004)
        np.clip(y,source-.42,source+.42,out=y)
    for _ in range(12):
        jump=np.einsum("ij,ij->i",y[indices],coeff)
        hot=np.flatnonzero(np.abs(jump)>limit+.008)
        if not len(hot):break
        for j in hot:
            ix=indices[j];c=coeff[j]
            value=c@y[ix]
            if abs(value)>limit:y[ix]-=movable[j]*((value-math.copysign(limit,value))*inv[j])
        if portal is not None:y[fixed]=np.clip(y[fixed],source[fixed]-.004,source[fixed]+.004)
        np.clip(y,source-.42,source+.42,out=y)
    delta=float(np.max(np.abs(y-p[:,1])))
    if delta<1.e-8:return mesh,0.
    p[:,1]=y
    faces=p[f]
    normals=np.zeros_like(p)
    n=np.cross(faces[:,1]-faces[:,0],faces[:,2]-faces[:,0])
    for i in range(3):np.add.at(normals,f[:,i],n)
    normals/=np.maximum(1.e-15,np.linalg.norm(normals,axis=1)[:,None])
    normals[~normals.any(axis=1)]=[0,1,0]
    return replace(mesh,positions=tuple(map(tuple,p.tolist())),normals=tuple(map(tuple,normals.tolist()))),round(delta,5)


def bind_deck(profile,mesh):
    # Ground seam, paint, guide markers and rails now see the corrected deck.
    from .scenery import GroundTriangles
    view=GroundTriangles(mesh,4.)
    raw=profile.height
    @lru_cache(maxsize=100000)
    def height(x,z):
        y=view.height(x,z)
        return raw(x,z) if y is None else y
    profile.height=height


def join_portals(profile,sections,ground_sections,ground,deck):
    """Pin the full rounded overlap, not just the node at the bridge centre."""
    from .scenery import GroundTriangles
    endpoints={}
    for road in ground_sections:
        for pt in (road.line.coords[0],road.line.coords[-1]):
            key=tuple(round(v,5) for v in pt)
            endpoints[key]=max(road.width,endpoints.get(key,0.))
    anchors={}
    for road in sections:
        for pt in (road.line.coords[0],road.line.coords[-1]):
            key=tuple(round(v,5) for v in pt)
            if key in endpoints:
                anchors[key]=max(endpoints[key],road.width,anchors.get(key,0.))
    if not anchors:return 0,None
    sampler=GroundTriangles(deck,4.)
    raw=profile.height
    sites=list(anchors)
    points=sh.STRtree(sh.points(sites))
    @lru_cache(maxsize=80000)
    def height(x,z):
        p=sites[int(points.nearest(sh.Point(x,z)))]
        r=anchors[p]*.62+.35
        dist=math.hypot(p[0]-x,p[1]-z)
        u=(dist-r)/max(7.,min(16.,r*2.))
        if u>=1:return raw(x,z)
        h=sampler.height(x,z)
        if h is None:h=ground.height(x,z)
        if u<=0:return h
        return h+(raw(x,z)-h)*u*u*(3-2*u)
    profile.height=height
    def portal(x,z):
        p=sites[int(points.nearest(sh.Point(x,z)))]
        return math.hypot(p[0]-x,p[1]-z)<=anchors[p]*.62+.35 and sampler.height(x,z) is not None
    return len(sites),portal
