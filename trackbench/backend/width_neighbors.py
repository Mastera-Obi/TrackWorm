"""Interpolate gaps only along a connected, compatible OSM carriageway with real width evidence."""
from collections import defaultdict
from dataclasses import dataclass, replace
from math import ceil

from shapely.geometry import LineString, Point
from shapely.ops import substring

from .osm import MOTOR_CLASSES
from .progress import checkpoint
from .road_design import lane_count, one_way, resolve_width

DIRECT = {"osm_width", "osm_lane_widths", "osm_moving_lanes"}


@dataclass(frozen=True)
class Anchor:
    way: str
    value: float | int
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
        self.settings=settings
        self.ways={}
        self.lines={}
        self.at=defaultdict(list)
        self.anchors={}
        self.lane_counts={}
        self.paths={}
        self.samples=defaultdict(list)
        for i,way in enumerate(network.ways):
            if i%128==0:
                checkpoint(progress)
            if way.tags.get("highway") not in MOTOR_CLASSES or len(way.nodes)<2:
                continue
            self.ways[way.id]=way
            width=resolve_width(way.tags,settings)
            if width.source in DIRECT:
                self.anchors[way.id]=width.metres
            tagged_lanes=lane_count(way.tags)
            if tagged_lanes and width.source in DIRECT and 2.6 <= width.metres/tagged_lanes <= 4.1:
                for label in _labels(way.tags):
                    self.samples[label].append((way.id,width.metres/tagged_lanes))
            if tagged_lanes and _labels(way.tags):
                self.lane_counts[way.id]=tagged_lanes
        if not (self.anchors or self.lane_counts):
            return
        for i,way in enumerate(self.ways.values()):
            if i%128==0:
                checkpoint(progress)
            if way.nodes[0]==way.nodes[-1] or any(n not in network.nodes for n in way.nodes):
                continue
            self.lines[way.id]=LineString([frame.to_xz(network.nodes[n]) for n in way.nodes])
            for end in (way.nodes[0],way.nodes[-1]):
                self.at[end].append(way)

    def _anchor(self, origin, end, observations, lanes_only):
        current=origin
        visited={origin.id}
        length=0.
        label=_labels(origin.tags)
        if lanes_only and not label:
            return None
        known_lanes=lane_count(origin.tags)
        while length<400:
            others=[w for w in self.at[end] if w.id!=current.id]
            # Unnamed arms at a fork offer no evidence of which street continues.
            if not label and len(others)!=1:
                return None
            # Approaching or leaving a ramp can add/drop a lane on the mainline.
            if lanes_only and any(w.tags.get("highway","").endswith("_link") for w in others if w.tags.get("highway")!=origin.tags.get("highway")):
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
            if current.id in observations:
                return Anchor(current.id,observations[current.id],length)
            known_lanes=known_lanes or lane_count(current.tags)
            visited.add(current.id)
            length+=self.lines[current.id].length
            end=current.nodes[-1] if end==current.nodes[0] else current.nodes[0]
        return None

    def _from_neighbors(self, road, minimum, *, lanes_only):
        decision=road.width_decision
        observations=self.lane_counts if lanes_only else self.anchors
        if (not observations or not decision or road.way_id not in self.lines
                or decision.source not in ({"road_class"} if lanes_only else {"lanes","road_class"})):
            yield road
            return
        way=self.ways[road.way_id]
        key=(way.id,lanes_only)
        if key not in self.paths:
            self.paths[key]=tuple(self._anchor(way,end,observations,lanes_only) for end in (way.nodes[0],way.nodes[-1]))
        left,right=self.paths[key]
        ref=self.lines[way.id]
        if left and right and (left.way==right.way or (lanes_only and left.value!=right.value) or
                               max(left.value,right.value)>1.8*min(left.value,right.value)):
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
            boundaries=[]
            if left:
                boundaries.append(120-left.distance)
            if right:
                boundaries.append(ref.length-120+right.distance)
            if left and right and left.distance+ref.length+right.distance>400:
                boundaries.extend((400-left.distance, ref.length-400+right.distance))
            # Unless the two-sided condition can become false, the inner cutoff
            # never changes the evidence (and should not split the mesh).
            if left and right and left.distance+ref.length+right.distance<=400:
                boundaries=[]
            for station in boundaries:
                distance=(station-start)*axes.length/(end-start)
                if .05<distance<axes.length-.05:
                    cuts.add(distance)
        if left and right and not lanes_only and abs(left.value-right.value)>.02:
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
                value=left.value if lanes_only else (left.value*dr+right.value*dl)/(dl+dr)
                anchors=(left.way,right.way)
            elif min(dl,dr)<=120:
                nearest=left if dl<dr else right
                value=nearest.value
                anchors=(nearest.way,)
            geom=axes if a==0 and b==axes.length else substring(axes,a,b)
            if not anchors:
                yield replace(road,line=geom)
                continue
            if lanes_only:
                guessed=resolve_width(way.tags,self.settings,minimum,near_houses=decision.environment=="urban",
                                      neighbor_lanes=value)
                decision_here=replace(guessed,anchors=anchors)
            else:
                value=round(value,3)
                floor_m=minimum or 0.
                decision_here=replace(decision, metres=max(floor_m,value), source="neighbor_width", base=value,
                                      factor=1., minimum_applied=value<floor_m, anchors=anchors, paved_margin=0.)
            yield replace(road, line=geom, width=decision_here.metres, width_decision=decision_here)

    def sections(self, road, minimum):
        for section in self._from_neighbors(road,minimum,lanes_only=False):
            for part in self._from_neighbors(section,minimum,lanes_only=True):
                decision=part.width_decision
                if (not decision or decision.source not in {"lanes","neighbor_lanes"} or
                        self.settings.width_compensation is not None or part.way_id not in self.lines):
                    yield part
                    continue
                # Calibrate per-lane width from independent nearby sections of the
                # same named street, even across a change in total lane count.
                way=self.ways[part.way_id]
                matches={}
                for label in sorted(_labels(way.tags)):
                    for ident,size in self.samples[label]:
                        if ident not in self.lines or ident==way.id:
                            continue
                        other=self.ways[ident]
                        if (one_way(other.tags)==one_way(way.tags) and
                            all(other.tags.get(k)==way.tags.get(k) for k in ("highway","layer","bridge","tunnel"))
                            and self.lines[ident].distance(part.line.interpolate(.5,normalized=True))<=500):
                            matches[ident]=size
                if len(matches)>=2 and max(matches.values())-min(matches.values())<=.45:
                    from statistics import median
                    base=round(median(matches.values())*decision.lanes,3)
                    width=max(minimum or 0.,base)
                    decision=replace(decision,metres=width,source="street_calibration",base=base,
                                     factor=1.,minimum_applied=width>base,anchors=tuple(sorted(matches)[:8]),paved_margin=0.)
                    part=replace(part,width=width,width_decision=decision)
                yield part
