"""Interpolate gaps only along a connected, compatible OSM carriageway with real width evidence."""
from collections import defaultdict
from dataclasses import dataclass, replace
from math import ceil

from shapely.geometry import LineString, Point
from shapely.ops import substring

from .osm import MOTOR_CLASSES
from .progress import checkpoint
from .road_design import lane_count, one_way, resolve_width

DIRECT = {"osm_width", "osm_lane_widths"}


@dataclass(frozen=True)
class Anchor:
    way: str
    width: float
    distance: float


def _labels(tags):
    return {v.strip().casefold() for key in ("name", "ref") for v in tags.get(key,"").split(";") if v.strip()}


def _compatible(left, right):
    a,b=left.tags,right.tags
    if (a.get("highway") != b.get("highway") or one_way(a) != one_way(b)
            or any(a.get(k,default) != b.get(k,default) for k,default in
                   (("layer","0"),("bridge","no"),("tunnel","no"),("junction","")))):
        return False
    n,m=lane_count(a),lane_count(b)
    return not (n and m and n != m)


class NeighborWidths:
    def __init__(self, network, frame, settings, progress=None):
        self.ways={}
        self.lines={}
        self.at=defaultdict(list)
        self.anchors={}
        self.paths={}
        for i,way in enumerate(network.ways):
            if i%128==0:
                checkpoint(progress)
            if way.tags.get("highway") not in MOTOR_CLASSES or len(way.nodes)<2:
                continue
            self.ways[way.id]=way
            width=resolve_width(way.tags,settings)
            if width.source in DIRECT:
                self.anchors[way.id]=width.metres
        if not self.anchors:
            return
        for i,way in enumerate(self.ways.values()):
            if i%128==0:
                checkpoint(progress)
            if way.nodes[0]==way.nodes[-1] or any(n not in network.nodes for n in way.nodes):
                continue
            self.lines[way.id]=LineString([frame.to_xz(network.nodes[n]) for n in way.nodes])
            for end in (way.nodes[0],way.nodes[-1]):
                self.at[end].append(way)

    def _anchor(self, origin, end):
        current=origin
        visited={origin.id}
        length=0.
        label=_labels(origin.tags)
        known_lanes=lane_count(origin.tags)
        while length<400:
            others=[w for w in self.at[end] if w.id!=current.id]
            # Unnamed arms at a fork offer no evidence of which street continues.
            if not label and len(others)!=1:
                return None
            matches=[]
            for way in others:
                other_labels=_labels(way.tags)
                if (way.id in visited or not _compatible(origin,way)
                        or bool(label)!=bool(other_labels) or (label and label.isdisjoint(other_labels))):
                    continue
                if one_way(way.tags):
                    def incoming(w):
                        reverse=w.tags.get("oneway") in {"-1","reverse"}
                        return w.nodes[0 if reverse else -1]==end
                    if incoming(current)==incoming(way):
                        continue
                n=lane_count(way.tags)
                if known_lanes and n and n!=known_lanes:
                    continue
                matches.append(way)
            if len(matches)!=1:
                return None
            current=matches[0]
            if current.id in self.anchors:
                return Anchor(current.id,self.anchors[current.id],length)
            known_lanes=known_lanes or lane_count(current.tags)
            visited.add(current.id)
            length+=self.lines[current.id].length
            end=current.nodes[-1] if end==current.nodes[0] else current.nodes[0]
        return None

    def sections(self, road, minimum):
        decision=road.width_decision
        if (not self.anchors or not decision or decision.source not in {"lanes","road_class"}
                or road.way_id not in self.lines):
            yield road
            return
        way=self.ways[road.way_id]
        if way.id not in self.paths:
            self.paths[way.id]=tuple(self._anchor(way,end) for end in (way.nodes[0],way.nodes[-1]))
        left,right=self.paths[way.id]
        ref=self.lines[way.id]
        if left and right and (left.way == right.way or max(left.width,right.width)>1.8*min(left.width,right.width)):
            yield road
            return
        if not (left or right):
            yield road
            return
        axes=road.line
        start,end=(ref.project(Point(p)) for p in (axes.coords[0],axes.coords[-1]))
        # Limit one-sided extrapolation to 120 m and each bilateral anchor to 400 m along this street.
        cuts={0., axes.length}
        if abs(end-start)>.001:
            for station in ((400 if right else 120)-left.distance if left else -1,
                            ref.length-((400 if left else 120)-right.distance) if right else -1):
                distance=(station-start)*axes.length/(end-start)
                if .05<distance<axes.length-.05:
                    cuts.add(distance)
        if left and right and abs(left.width-right.width)>.02:
            steps=max(1,ceil(axes.length/18))
            cuts.update(axes.length*i/steps for i in range(1,steps))
        stations=sorted(cuts)
        for a,b in zip(stations,stations[1:]):
            if b-a<.001:
                continue
            s=start+(end-start)*(a+b)/(2*axes.length)
            dl=left.distance+s if left else float("inf")
            dr=right.distance+ref.length-s if right else float("inf")
            anchors=()
            if left and right and max(dl,dr)<=400:
                value=(left.width*dr+right.width*dl)/(dl+dr)
                anchors=(left.way,right.way)
            elif min(dl,dr)<=120:
                nearest=left if dl<dr else right
                value=nearest.width
                anchors=(nearest.way,)
            geom=axes if a==0 and b==axes.length else substring(axes,a,b)
            if not anchors:
                yield replace(road,line=geom)
                continue
            value=round(value,3)
            floor_m=minimum or 0.
            decision_here=replace(decision, metres=max(floor_m,value), source="neighbor_width", base=value,
                                  factor=1., minimum_applied=value<floor_m, anchors=anchors)
            yield replace(road, line=geom, width=decision_here.metres, width_decision=decision_here)
