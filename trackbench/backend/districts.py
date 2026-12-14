"""Map annotations, shoreline partitions and a deterministic, original building kit."""
from math import atan2, sin, cos, ceil, hypot, isfinite
from random import Random
from statistics import median
import re

from shapely import STRtree, make_valid, union_all
from shapely.geometry import Point, Polygon, LineString
from shapely.prepared import prep

from .bridge_assets import beam
from .progress import checkpoint
from .scenery import Parts, GroundTriangles

TYPES = ("village", "residential", "commercial", "industrial")


def validate(s):
    def number(x,limit):
        return type(x) in (int,float) and -limit<=x<=limit
    if (s.tree_filter not in ("balanced","explore","strict") or not isinstance(s.tree_skip,(tuple,list))
            or len(s.tree_skip)>24 or any(not isinstance(v,str) or not re.fullmatch("[0-9a-f]{16}",v) for v in s.tree_skip)):
        raise ValueError("请重新选择本机树木素材。")
    if (s.district not in ("auto","off",*TYPES) or type(s.water) is not bool
            or type(s.district_density) is not int or not 0<=s.district_density<=100
            or type(s.district_seed) is not int or not 0<=s.district_seed<2**31
            or not isinstance(s.zones,(tuple,list)) or len(s.zones)>24):
        raise ValueError("请检查环境分区、疏密和布局编号。")
    for zone in s.zones:
        points=zone.get("points") if isinstance(zone,dict) else None
        if (not isinstance(points,(list,tuple)) or not 3<=len(points)<=96
                or zone.get("kind") not in (*TYPES,"water","clear")
                or any(not isinstance(p,(tuple,list)) or len(p)!=2 or not number(p[0],90)
                       or not number(p[1],180) for p in points) or not Polygon(points).is_valid):
            raise ValueError("分区需要至少三个不同的点，边线不能交叉。")


def polygons(g):
    if g.is_empty:return
    if g.geom_type=="Polygon":
        if g.area>.25:yield g
    elif hasattr(g,"geoms"):
        for child in g.geoms:yield from polygons(child)


class Districts:
    def __init__(self,settings,network,frame,extent,masks,progress):
        self.settings=settings
        self.extent=extent
        self.stats={"osm_water":0,"manual_water":0,"osm_zones":0,"water_m2":0,
                    "buildings":0,"types":{},"zones":len(settings.zones),"rejected_slope":0,
                    "limited":False,"missing_nodes":0}
        self.blocks=[]
        self.water=Polygon()
        self.clear=Polygon()
        self.obstacles=Polygon()
        self.reserved=Polygon()
        self.roads=union_all(list(masks.values()))
        self.streams=Polygon()
        self.houses=[]
        self.outlines=[]
        self.stats['mapped_buildings']=0
        areas=[];wet=[];streams=[]
        if network and (settings.water or settings.district=="auto"):
            for i,w in enumerate(network.scenery):
                if i%128==0:checkpoint(progress)
                if any(n not in network.nodes for n in w.nodes):
                    self.stats["missing_nodes"]+=1
                    continue
                pts=[frame.to_xz(network.nodes[n]) for n in w.nodes]
                k=w.tags.get("landuse")
                flow=w.tags.get("waterway")
                if flow in ("river","stream","canal") and pts[0]!=pts[-1]:
                    if not settings.water:continue
                    default={"river":14,"stream":3,"canal":8}[flow]
                    try: width=float(w.tags.get("width",default))
                    except (TypeError,ValueError):width=default
                    if not isfinite(width):width=default
                    shape=LineString(pts).buffer(max(1,min(width,180))/2,quad_segs=3).intersection(extent)
                    if shape.area>1:streams.append(shape)
                elif len(pts)>=4 and pts[0]==pts[-1]:
                    shape=make_valid(Polygon(pts)).intersection(extent)
                    if shape.area<1:continue
                    if w.tags.get("natural")=="water" or flow=="riverbank" or k in ("reservoir","basin"):
                        if settings.water:wet.extend(polygons(shape))
                    elif settings.district=="auto" and "building" in w.tags:
                        # Never cut a house in half at the selection boundary.
                        if len(pts)<=140 and extent.covers(Polygon(pts)) and shape.geom_type=="Polygon" and 16<shape.area<6000:
                            self.outlines.append((shape,w.tags))
                    elif settings.district=="auto" and k in (*TYPES,"retail"):
                        areas.append(("commercial" if k=="retail" else k,shape))
        self.stats.update(osm_water=len(wet)+len(streams),osm_zones=len(areas))
        self.streams=union_all(streams)
        manual=[];priority=Polygon()
        # Later user strokes take precedence. Explicit clear areas can mask bad OSM data.
        for z in reversed(settings.zones):
            shape=Polygon([((lon-frame.lon)*frame.east_scale,(frame.lat-lat)*frame.north_scale)
                           for lat,lon in z["points"]]).intersection(extent).difference(priority)
            if shape.area<1:continue
            kind=z["kind"]
            if kind=="water":
                manual.append(shape)
                self.stats["manual_water"]+=1
            elif kind=="clear":self.clear=self.clear.union(shape)
            else:self.blocks.append((kind,shape))
            priority=priority.union(shape)
        self.outlines=[(g,t) for g,t in self.outlines if not priority.intersects(g)]
        self.water=union_all([union_all(wet+streams).difference(self.clear),*manual])
        if not self.water.is_empty:
            # Keep water out of unmarked fords, portals and pavement. Leave room beneath real bridges.
            protected=union_all([g for layer,g in masks.items() if layer<=0]).buffer(3)
            self.water=union_all(list(polygons(self.water.difference(protected).simplify(.20))))
            self.stats["water_m2"]=round(self.water.area,1)
        if settings.district in TYPES:areas=[(settings.district,extent)]
        for kind,shape in areas:
            part=shape.difference(priority)
            if part.area>10:self.blocks.append((kind,part))
        self.reserved=self.clear.union(self.water)

    def shoreline(self,shapes,height,build_mesh,progress,meshes):
        """Split original cells along the bank. Retain continuous ground beneath a visible water surface."""
        if self.water.is_empty:return shapes,height
        lakes=[];levels=[]
        for poly in polygons(self.water):
            if poly.intersects(self.streams):continue
            edge=poly.exterior
            heights=[height(*edge.interpolate(i/20,normalized=True).coords[0]) for i in range(20)]
            if max(heights)-min(heights)>8:continue
            levels.append(median(heights))
            lakes.append(poly)
        tree=STRtree(lakes)
        index=prep(self.water)
        dry=[];wet=[]
        for i,cell in enumerate(shapes):
            if i%256==0:checkpoint(progress)
            if not index.intersects(cell):dry.append(cell);continue
            a=cell.intersection(self.water)
            if a.area<1e-7:dry.append(cell);continue
            wet.append(a)
            dry.append(cell.difference(self.water))
        def level(x,z):
            p=Point(x,z)
            for j in tree.query(p,predicate="dwithin",distance=.000002):
                return levels[j]
            return height(x,z)
        if wet:
            m=build_mesh(wet,lambda x,z:level(x,z)+.045,"TW_WATER","water",progress)
            if m:meshes.append(m)
        return dry+wet,level

    def populate(self,ground,step,roads,extra,progress):
        if not ground or not (self.blocks or self.outlines) or not self.settings.district_density:return []
        height=GroundTriangles(ground,step,progress).height
        axes=[r.line for r in roads]
        index=STRtree(axes)
        buffers=union_all([self.roads.buffer(4),self.water.buffer(3),extra.buffer(4),self.clear])
        safe=prep(self.extent.difference(buffers))
        materials={k:Parts("TW_DISTRICT_"+k.upper(),k) for k in
                   ("plaster","brick","tile","glazing","concrete_wall","rail")}
        rng=Random(self.settings.district_seed)
        occupied={};budget=18000
        footprint_index=STRtree([shape for shape,_ in self.outlines])
        chosen=set()
        for i,(g,tags) in enumerate(self.outlines):
            if i%40==0:checkpoint(progress)
            if len(self.houses)>=550 or i>=5000:
                self.stats["limited"]=True
                break
            if not safe.covers(g):continue
            levels=[height(x,z) for x,z in g.exterior.coords]
            if None in levels or max(levels)-min(levels)>3.5:
                self.stats["rejected_slope"]+=1
                continue
            if any(j in chosen for j in footprint_index.query(g,predicate="overlaps")):continue
            if any(j in chosen for j in footprint_index.query(g,predicate="within")):continue
            if any(j in chosen for j in footprint_index.query(g,predicate="contains")):continue
            chosen.add(i)
            mapped_house(materials,g,tags,min(levels)-.4,max(levels),rng)
            self.houses.append(g)
        self.stats["mapped_buildings"]=len(self.houses)
        if self.houses:
            safe=prep(self.extent.difference(buffers.union(union_all(self.houses).buffer(2))))
        for kind,g in self.blocks:
            step_m={"village":23,"residential":23,"commercial":33,"industrial":40}[kind]
            for area in polygons(g):
                allowed=prep(area)
                a,b,c,d=area.bounds
                nx=max(1,ceil((c-a)/step_m));nz=max(1,ceil((d-b)/step_m))
                # Bound work even on whole cities. Sample throughout the block instead of truncating one edge.
                for i in rng.sample(range(nx*nz),min(budget,nx*nz)):
                    budget-=1
                    if budget%64==0:checkpoint(progress)
                    if len(self.houses)>=550 or budget<=0:
                        self.stats["limited"]=True
                        break
                    if rng.randrange(100)>=self.settings.district_density:continue
                    x=a+((i%nx)+rng.uniform(.28,.72))*(c-a)/nx
                    z=b+((i//nx)+rng.uniform(.28,.72))*(d-b)/nz
                    p=Point(x,z)
                    if not allowed.covers(p) or not safe.covers(p):continue
                    size={"village":9,"residential":12,"industrial":22,"commercial":17}[kind]
                    w=size*rng.uniform(.83,1.16);depth=size*rng.uniform(.66,1.08)
                    radius=hypot(w,depth)/2+1.6
                    cell=int(x//36),int(z//36)
                    if any(hypot(x-xx,z-zz)<r+radius for u in (-1,0,1) for v in (-1,0,1)
                           for xx,zz,r in occupied.get((cell[0]+u,cell[1]+v),())):continue
                    angle=0.
                    if axes:
                        axis=axes[int(index.nearest(p))]
                        if axis.distance(p)<95:
                            s=axis.project(p)
                            before=axis.interpolate(max(0,s-4));after=axis.interpolate(s+4)
                            angle=atan2(after.y-before.y,after.x-before.x)
                    if kind=="village":angle+=rng.uniform(-.17,.17)
                    cs,sn=cos(angle),sin(angle)
                    def xy(u,v):
                        return x+cs*u-sn*v,z+sn*u+cs*v
                    corners=[xy(u*(w/2+1),v*(depth/2+1)) for u,v in [(-1,-1),(1,-1),(1,1),(-1,1)]]
                    parcel=Polygon(corners)
                    if not allowed.covers(parcel) or not safe.covers(parcel):continue
                    levels=[height(*pt) for pt in [*corners,(x,z)]]
                    if None in levels or max(levels)-min(levels)>min(2.1,.17*size):
                        self.stats["rejected_slope"]+=1
                        continue
                    floors=rng.randint(*{"village":(1,2),"residential":(2,5),"commercial":(5,12),"industrial":(1,2)}[kind])
                    house(materials,xy,kind,w,depth,min(levels)-.55,max(levels)+.22,floors,rng)
                    self.houses.append(parcel)
                    self.stats["types"][kind]=self.stats["types"].get(kind,0)+1
                    occupied.setdefault(cell,[]).append((x,z,radius))
                if self.stats["limited"]:break
            if self.stats["limited"]:break
        self.stats["buildings"]=len(self.houses)
        self.obstacles=union_all(self.houses)
        self.reserved=self.reserved.union(self.obstacles)
        return [m for part in materials.values() if (m:=part.mesh(progress))]


def house(parts,xy,kind,w,d,bottom,base,floors,rng):
    """Local X follows the street. Each mesh is batched by material across the district."""
    def solid(mat,u,v,width,depth,y,h):
        a,b=xy(u-width/2,v);c,e=xy(u+width/2,v)
        beam(parts[mat],(a,y+h,b),(c,y+h,e),depth,h)
    def panel(mat,pts):
        ring=parts[mat].ring([(x,y,z) for u,v,y in pts for x,z in (xy(u,v),)])
        for j in range(1,len(ring)-1):
            parts[mat].faces.append((ring[0],ring[j],ring[j+1]))
    floor=4.8 if kind=="industrial" else 3.18
    wall=rng.choice(("plaster","brick","plaster")) if kind in ("village","residential") else "concrete_wall"
    roof=base+floor*floors
    solid("concrete_wall",0,0,w+.28,d+.28,bottom,base-bottom)
    solid(wall,0,0,w,d,base,roof-base)
    pitch=kind=="village" or (kind=="residential" and rng.random()<.48)
    if pitch:
        rise=rng.uniform(1.4,2.6)
        solid("tile",0,0,w+.86,d+.86,roof-.12,.22)
        for side in (-1,1):
            u=(w+.86)*side/2;v=(d+.86)*side/2
            panel("tile",[(-u,v,roof+.1),(u,v,roof+.1),(u,0,roof+rise),(-u,0,roof+rise)])
            panel(wall,[(u,v,roof+.1),(u,-v,roof+.1),(u,0,roof+rise)])
        solid("brick",w*.26,0,.65,.75,roof,rise+.52)
    else:
        solid("rail",0,0,w+.4,d+.4,roof,.28)
        solid("plaster",w*.21,d*.15,w*.26,d*.26,roof+.28,1.15)
        if kind=="industrial":
            for j in (-1,0,1):solid("rail",w*j*.26,-d*.18,1.7,2.5,roof+.28,.56)
    for side in (-1,1):
        for j in range(floors):
            y=base+j*floor+floor*.29
            for axis,width,offset in [(0,w,d),(1,d,w)]:
                n=1 if kind in ("commercial","industrial") else max(2,int(width/3.3))
                for k in range(n):
                    u=(k+.5-n*.5)*width/n
                    span=width/n*(.39 if n>1 else .8)
                    lo,hi=u-span/2,u+span/2
                    v=side*(offset*.5+.045)
                    coords=[(lo,v,y),(hi,v,y),(hi,v,y+1.45),(lo,v,y+1.45)]
                    if axis:coords=[(b,-a,h) for a,b,h in coords]
                    panel("glazing",coords if side>0 else coords[::-1])
    solid("rail",-.17*w,-d*.5-.14,1.6,.26,base,2.4)
    solid("concrete_wall",-.17*w,-d*.5-.37,2.15,.95,base+2.41,.15)


def mapped_house(parts,footprint,tags,floor,base,rng):
    """Extrude the mapped footprint, including courtyard walls and roof holes."""
    import shapely as sh
    from shapely.geometry.polygon import orient
    poly=orient(footprint,sign=1.)
    try:levels=max(1,min(40,int(tags.get("building:levels",""))))
    except (ValueError,TypeError):levels=rng.choice((1,2,2,3,4))
    try:height=float(str(tags.get("height","")).strip().removesuffix("m"))
    except ValueError:height=levels*3.15
    height=height if 2.2<=height<=180 else levels*3.15
    roof=base+height
    walls=parts[rng.choice(("plaster","concrete_wall","brick"))]
    lid=parts["tile" if levels<=2 else "rail"]
    for ring in (poly.exterior,*poly.interiors):
        for (x,z),(a,b) in zip(ring.coords,list(ring.coords)[1:]):
            length=hypot(a-x,b-z)
            if length<.001:continue
            idx=walls.ring([(x,floor,z),(x,roof,z),(a,roof,b),(a,floor,b)])
            i,j,k,l=idx
            walls.faces.extend([(i,j,k),(i,k,l)])
            if length<3:continue
            for n in range(min(levels,12)):
                h=height/min(levels,12)
                beam(parts["glazing"],(x*.85+a*.15,base+(n+.73)*h,z*.85+b*.15),
                     (x*.15+a*.85,base+(n+.73)*h,z*.15+b*.85),.08,min(h*.42,2.1))
    for tri in sh.get_parts(sh.constrained_delaunay_triangles(poly)):
        points=list(orient(tri,sign=-1.).exterior.coords)[:3]
        lid.faces.append(lid.ring([(x,roof,z) for x,z in points]))
