"""Optional physical crossfall, drainage and map-picked session markers."""
from functools import lru_cache
from math import hypot, isfinite

from shapely import STRtree
from shapely.geometry import Point

from ..route import GeoPoint
from .scenery import GroundTriangles


class RoadSectionHeight:
    def __init__(self, profile, roads, crown, offset):
        self.profile = profile
        self.widths = [r.width for r in roads]
        self.tree = STRtree([r.line for r in roads])
        self.crown = crown / 100
        self.offset = offset
        self.constant = None if crown or profile.constant is None else profile.constant+offset
        self.height = lru_cache(maxsize=60000)(self._height)

    def _height(self, x, z):
        y = self.profile.height(x,z)+self.offset
        if not self.crown:
            return y
        point = Point(x,z)
        i = self.tree.nearest(point)
        offset = min(self.widths[i]/2,self.tree.geometries[i].distance(point))
        return y-offset*self.crown


def validate_points(values):
    if not isinstance(values,dict) or set(values)-{"start","pit","hotspot"}:
        raise ValueError("请选择 Start、P 或 Hotspot 点。")
    for pair in values.values():
        if (not isinstance(pair,(tuple,list)) or len(pair)!=2 or
            any(type(n) not in (float,int) or not isfinite(n) for n in pair) or
            abs(pair[0])>90 or abs(pair[1])>180):
            raise ValueError("点位需要有效的纬度、经度。")


def locate_markers(selected,roads,decks,frame,datum,progress):
    if not selected:
        return {}
    ways=[r for r in roads if r.motor and r.layer in decks]
    if not ways:
        raise ValueError("设置发车点或热点需要一条可驾驶道路。")
    tree=STRtree([r.line for r in ways])
    samplers={}
    resolved={}
    for kind,coords in selected.items():
        p=Point(frame.to_xz(GeoPoint(*coords)))
        index=tree.nearest(p)
        road=ways[index]
        line=road.line
        if p.distance(line)>max(40.,road.width):
            raise ValueError(f"{kind} 点距离已生成道路超过可吸附范围，请重新选择路面。")
        margin=min(3.,line.length*.1)
        d=max(margin,min(line.length-margin,line.project(p)))
        pos=line.interpolate(d)
        s,t=line.interpolate(max(0.,d-.5)),line.interpolate(min(line.length,d+.5))
        if road.layer not in samplers:
            samplers[road.layer]=GroundTriangles(decks[road.layer],10.,progress)
        sampler=samplers[road.layer]
        heights=[sampler.height(v.x,v.y) for v in (pos,s,t)]
        if any(h is None for h in heights):
            raise ValueError("所选点位落在选区边缘，请移到完整路面上。")
        h,ha,hb=heights
        dx,dz=t.x-s.x,t.y-s.y
        horizontal=hypot(dx,dz)
        if horizontal<1e-5:
            raise ValueError("点位所在道路过短。")
        dy=hb-ha
        dist=hypot(horizontal,dy)
        fx,fy,fz=dx/dist,dy/dist,dz/dist
        lx,lz=dz/horizontal,-dx/horizontal
        mat=[lx,0.,lz,0.,fy*lz,fz*lx-fx*lz,-fy*lx,0.,fx,fy,fz,0.,pos.x,h-datum+.45,pos.y,1.]
        gp=frame.to_wgs84(pos.x,pos.y)
        resolved[kind]={"wgs84":[gp.lat,gp.lon],"matrix":mat,"snap_m":round(pos.distance(p),2),"layer":road.layer}
    return resolved
