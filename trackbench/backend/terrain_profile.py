"""Roadbed estimates from the selected DEM, kept separate from optional survey observations."""

from bisect import bisect_left
from collections import Counter
from functools import lru_cache
from math import ceil, hypot, isfinite

import numpy as np
import shapely
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from ..route import GeoPoint
from .progress import checkpoint
from .road_profile import LAYER_HEIGHT, LineLookup, key, limited, physical_lines
from .scenery import GroundTriangles
from .vertical_fit import align_observations, fair_profile


def vertical_curve(values,interval,closed=False,radius_m=18.,pin_seam=False):
    """Even, local height kernel. Linear climbs are invariant, vertical corners are rounded."""
    trace=np.asarray(values,dtype=float)
    n=len(trace)
    radius=min(n-1,max(1,ceil(radius_m/interval)))
    if n<3:
        return trace
    kernel=np.hanning(2*radius+3)[1:-1]
    kernel/=kernel.sum()
    if closed:
        ring=trace[:-1]
        smooth=np.convolve(np.pad(ring,radius,mode="wrap"),kernel,mode="valid")
        if pin_seam:
            idx=np.arange(len(ring))
            distance=np.minimum(idx,len(ring)-idx)
            u=np.clip(distance/radius,0.,1.)
            smooth+=(trace[0]-smooth[0])*(1.-u*u*(3.-2.*u))
        return np.r_[smooth,smooth[0]]
    extra=np.arange(1,radius+1)
    padded=np.r_[trace[0]-(trace[1]-trace[0])*extra[::-1],trace,
                 trace[-1]+(trace[-1]-trace[-2])*extra]
    result=np.convolve(padded,kernel,mode="valid")
    # Pin road junctions/portals exactly; only corrections within the kernel's reach
    # are affected by the end conditions.
    u=np.clip(np.arange(n)/radius,0.,1.)
    weight=1.-u*u*(3.-2.*u)
    result+=(trace[0]-result[0])*weight+(trace[-1]-result[-1])*weight[::-1]
    result[0],result[-1]=trace[0],trace[-1]
    return result


def profile_tangents(values,closed=False):
    slopes=np.diff(values)
    tangents=np.r_[slopes[0],np.zeros(len(values)-2),slopes[-1]]
    a,b=slopes[:-1],slopes[1:]
    same=a*b>0
    tangents[1:-1][same]=2*a[same]*b[same]/(a[same]+b[same])
    if closed:
        first,last=slopes[0],slopes[-1]
        tangents[0]=tangents[-1]=2*first*last/(first+last) if first*last>0 else 0.
    return tangents


def survey_points(rows):
    if not isinstance(rows, (tuple, list)) or len(rows) > 5000:
        raise ValueError("高程对照支持最多 5000 个 WGS84 实测点。")
    result = []
    for row in rows:
        if (not isinstance(row, (tuple, list)) or len(row) != 3
                or any(type(v) not in (int, float) or not isfinite(v) for v in row)
                or not -90 <= row[0] <= 90 or not -180 <= row[1] <= 180 or not -500 <= row[2] <= 9000):
            raise ValueError("实测点须含有效的纬度、经度和海拔（米）。")
        result.append(tuple(row))
    return tuple(result)


def repair_dem(trace, interval, closed):
    """Detect short excursions against both flanks at several physical scales."""
    data = trace[:-1] if closed else trace
    result = data.copy()
    if not closed and len(data) >= 5:
        for view in (result, result[::-1]):
            for metres in (36., 18., 8.):
                k = min(round(metres/interval), (len(view)-1)//2)
                if k < 1:
                    continue
                slope = (view[2*k]-view[k])/(k*interval)
                if abs(slope) <= .26 and abs(view[0]-view[k]) > .32*k*interval+1:
                    view[:k] = view[k]-slope*interval*np.arange(k,0,-1)
    for metres in (90, 56, 28, 12):
        span = min(round(metres / interval), (len(data)-1)//2)
        if span < 2:
            continue
        middle = np.arange(len(data)) if closed else np.arange(span, len(data)-span)
        left = result[(middle-span) % len(data)]
        right = result[(middle+span) % len(data)]
        excursion = np.abs(result[middle] - (left+right)*.5)
        # A real sustained 24% climb, even at its crest, fits this envelope.
        outside = (result[middle]-left)*(result[middle]-right) > 0
        consistent = np.abs(right-left) <= .52*span*interval
        bad = middle[outside & consistent & (excursion > .265 * span * interval + .5)]
        if not len(bad) or len(bad) == len(data):
            continue
        good = np.setdiff1d(np.arange(len(data)), bad)
        result[bad] = np.interp(bad, good, result[good], period=len(data) if closed else None)
    return np.r_[result, result[0]] if closed else result


def fit_network(traces, sections, progress, grade):
    """Constrain grades along roads and across touching arms of a same-level hairpin."""
    points, values, edges, runs, stations, owners = [], [], [], [], [], []
    joints = {}
    endpoint_values = {}
    for coords, step, trace, closed in traces:
        checkpoint(progress)
        ids = []
        for i, (point, value) in enumerate(zip(coords, trace)):
            endpoint = key(point) if i in (0, len(trace)-1) else None
            idx = joints.get(endpoint)
            if idx is None:
                idx = len(values)
                points.append(point)
                stations.append(i*step)
                owners.append(len(runs))
                values.append(float(value))
                edges.append([])
                if endpoint is not None:
                    joints[endpoint] = idx
            if ids and ids[-1] != idx:
                edges[idx].append((ids[-1], step))
                edges[ids[-1]].append((idx, step))
            if endpoint is not None:
                endpoint_values.setdefault(idx, []).append(value)
            ids.append(idx)
        runs.append(np.array(ids))
    for idx, observations in endpoint_values.items():
        values[idx] = float(np.median(observations))
    xy = np.asarray(points)
    owners, stations = np.asarray(owners), np.asarray(stations)
    # Near another bend the nearest-centre projection changes sides. Couple the
    # two heights before meshing, without joining separate bridge/tunnel levels.
    locations = shapely.points(xy)
    index = shapely.STRtree(locations)
    # A wide arterial elsewhere in the selection must not weld disjoint
    # switchback arms. Use the sum of local half-widths at the two stations.
    widths = np.asarray([s.width for s in sections], dtype=float)
    reach = min(float(widths.max()), 18.)
    if np.ptp(widths) > 1e-6:
        axes = shapely.STRtree([s.line for s in sections])
        radii = np.empty(len(points))
        for start in range(0, len(points), 4096):
            checkpoint(progress)
            block = locations[start:start+4096]
            indices = axes.query_nearest(block)
            local = np.zeros(len(block))
            np.maximum.at(local, indices[0], widths[indices[1]]*.5)
            radii[start:start+len(block)] = local
    else:
        radii = None
    for start in range(0, len(points), 1024):
        checkpoint(progress)
        i, j = index.query(locations[start:start+1024], predicate="dwithin", distance=reach)
        i += start
        distant = (j > i) & (np.abs(j-i) > 1)
        i, j = i[distant], j[distant]
        distance = np.linalg.norm(xy[i]-xy[j], axis=1)
        separated = (owners[i] != owners[j]) | (np.abs(stations[i]-stations[j]) > 1.6*distance+1.)
        if radii is not None:
            separated &= distance <= radii[i]+radii[j]+1e-6
        for a,b,d in zip(i[separated],j[separated],distance[separated]):
            length = max(.05, float(d)*.32)
            edges[a].append((b,length))
            edges[b].append((a,length))
    constrained = np.asarray(limited(values, edges, grade))
    return [constrained[ids] for ids in runs]


class TerrainProfile:
    flat = False
    constant = None

    def __init__(self, sections, elevation, step, layer=0, other_roads=(), progress=None, ground=None, grade=.26, mountain=False, samples=()):
        self.lines = physical_lines(sections)
        ends = Counter(key(p) for line in self.lines for p in (line.coords[0],line.coords[-1]))
        self.lookup = LineLookup(self.lines)
        self.curves = []
        self.repairs = 0
        self.transition_radius_m = 18. if layer else (12. if mountain else 16.)
        self.portal_segments = []
        self.short_approaches = 0
        adjacent = {key(p) for road in other_roads if abs(road.layer) < abs(layer)
                    for p in (road.line.coords[0], road.line.coords[-1])}
        nearby = [r.line for r in other_roads if r.layer == 0] if layer else []
        crossings = shapely.STRtree(nearby) if nearby else None
        # Bound scalar cache to this build. It also serves the terrain seam, rail and route queries.
        self.height = lru_cache(maxsize=120000)(self._height)
        traces = []
        for line in self.lines:
            checkpoint(progress)
            count = max(1, ceil(line.length / max(1., min(step, 4.))))
            stations = np.linspace(0, line.length, count + 1)
            coords = shapely.get_coordinates(shapely.line_interpolate_point(line, stations))
            raw = np.asarray([elevation(x,z) for x,z in coords])
            if layer:
                if ground is not None:
                    for i in (0, -1):
                        if key(coords[i]) in adjacent:
                            raw[i] = ground.height(*coords[i])
                deck = np.linspace(raw[0], raw[-1], count+1)
                # Portal-to-portal grade is an estimate; terrain over a tunnel or under a viaduct
                # is not a deck measurement. Use nominal clearance only where it is needed.
                ramp = max(1., min(45., line.length / 3))
                fade = np.ones_like(stations)
                for d, end in ((stations, coords[0]), (line.length-stations, coords[-1])):
                    if key(end) in adjacent:
                        fade = np.minimum(fade, np.clip(d / ramp, 0., 1.))
                fade = fade*fade*(3-2*fade)
                clearance = LAYER_HEIGHT * abs(layer)
                if layer < 0:
                    # Retain mountain cover between portals. At a flat street underpass, make
                    # room below the crossing without dragging the upper road down.
                    deficit = np.maximum(0., clearance - (raw-deck)) * fade
                    deck -= deficit
                    exposed = raw - deck < 3.9
                    for start, end in _runs(exposed[:-1] | exposed[1:]):
                        self.portal_segments.append(LineString(coords[start:end+1]))
                elif crossings is not None:
                    for idx in crossings.query(line, predicate="intersects"):
                        hit = shapely.intersection(line, nearby[int(idx)])
                        for x,z in shapely.get_coordinates(hit):
                            d = line.project(Point(x,z))
                            if min(d, line.length-d) < 1.:
                                continue
                            lower = ground.height(x,z) if ground is not None else elevation(x,z)
                            lift = max(0., lower+clearance-np.interp(d, stations, deck))
                            hold = min(20., d*.45, (line.length-d)*.45)
                            factor = np.clip(np.minimum(stations/(d-hold),
                                                        (line.length-stations)/(line.length-d-hold)),0.,1.)
                            deck += lift*factor*factor*(3-2*factor)
                deck=vertical_curve(deck,line.length/count,line.is_ring,pin_seam=ends[key(coords[0])] > 2)
                self.curves.append((line.length/count, deck, profile_tangents(deck,line.is_ring)))
                continue
            interval = line.length/count
            deck = repair_dem(raw, interval, line.is_ring)
            self.repairs += int(np.count_nonzero(np.abs(deck-raw) > .01))
            traces.append((coords, interval, deck, line.is_ring))
        self.fit = {"method":"robust_vertical_curve", "iterations":0, "delta_m":0., "matched_stations":0}
        if traces:
            if samples:
                self.fit.update(align_observations(traces, self.lookup, samples, progress))
            fitted = fit_network(traces, sections, progress, grade)
            # Project graph constraints around the nonlinear fit so even a tight
            # switchback or shared junction cannot drift onto a different level.
            adjusted = []
            for (coords, interval, _, closed), deck in zip(traces, fitted):
                result, iterations, residual = fair_profile(coords,interval,deck,closed,mountain,progress)
                self.fit["iterations"] = max(self.fit["iterations"],iterations)
                self.fit["delta_m"] = max(self.fit["delta_m"],round(residual,6))
                adjusted.append((coords,interval,result,closed))
            self.fit["converged"] = self.fit["delta_m"] <= .001
            fitted = fit_network(adjusted, sections, progress, grade)
            for (coords, interval, raw, closed), deck in zip(traces, fitted):
                self.repairs += int(np.count_nonzero(np.abs(raw-deck) > .1))
                deck = vertical_curve(deck, interval, closed, radius_m=self.transition_radius_m, pin_seam=ends[key(coords[0])] > 2)
                self.curves.append((interval, deck, profile_tangents(deck, closed)))

    def at(self, point):
        index, station = self.lookup.project(point)
        step, heights, slopes = self.curves[index]
        t = min(len(heights)-1, max(0., station/step))
        i = min(int(t), len(heights)-2)
        u=t-i
        return float(heights[i]+(heights[i+1]-heights[i])*u*u*(3-2*u)
                     +slopes[i]*u*(1-u)**2-slopes[i+1]*u*u*(1-u))

    def _height(self, x, z):
        return self.at(Point(x,z))


def _runs(flags):
    indexes = np.flatnonzero(np.diff(np.r_[False, flags, False]))
    return zip(indexes[::2], indexes[1::2])


def portal_footprint(profile, mask, width):
    if not profile.portal_segments:
        return shapely.Polygon()
    return mask.intersection(unary_union(profile.portal_segments).buffer(width / 2 + .05))


def compare_profile(center, distances, layers, surface, frame, survey, step, progress=None):
    """Read actual drivable triangles at the selected stations, before local datum subtraction."""
    if len(center) < 2 or not layers:
        return None
    indexes = {k:GroundTriangles(m, max(6., min(step, 14.)), progress) for k,m in layers.items()}
    total = distances[-1]
    count = min(1200, max(1, ceil(total/max(2.,step))))
    samples = []
    for k in range(count+1):
        if k % 128 == 0:
            checkpoint(progress)
        d = total*k/count
        i = max(1, min(len(center)-1, bisect_left(distances,d)))
        a, b = center[i-1], center[i]
        frac = (d-distances[i-1])/max(1e-9, distances[i]-distances[i-1])
        x,y,z = (v + frac*(w-v) for v,w in zip(a,b))
        hits = [(h,layer) for layer,idx in indexes.items() if (h:=idx.height(x,z)) is not None]
        deck,layer = min(hits,key=lambda h: abs(h[0]-y)) if hits else (None,None)
        samples.append([round(d,2), round(surface(x,z),3), round(deck,3) if deck is not None else None, layer])
    grades = []
    gain = loss = 0.
    for a,b in zip(samples,samples[1:]):
        if a[2] is not None and b[2] is not None and b[0]>a[0]:
            delta = b[2]-a[2]
            gain += max(0,delta)
            loss += max(0,-delta)
            grades.append(delta/(b[0]-a[0])*100)
    deviations = [abs(s[1]-s[2]) for s in samples if s[3] == 0]
    observed = []
    if survey:
        axis = LineString([(p[0],p[2]) for p in center])
        for lat,lon,height in survey:
            point = Point(frame.to_xz(GeoPoint(lat,lon)))
            if point.distance(axis)<=20:
                observed.append([round(axis.project(point),2),height])
        observed.sort()
    return {"reference":"DEM", "samples":samples, "survey":observed,"survey_input_count":len(survey),
            "mesh_samples":sum(s[2] is not None for s in samples),"ascent_m":round(gain,2),
            "descent_m":round(loss,2),"max_ground_difference_m":round(max(deviations),3) if deviations else None,
            "grade_percent":[round(min(grades),2),round(max(grades),2)] if grades else None,
            "structures":"桥隧高度按出入口和道路层级估算。"}
