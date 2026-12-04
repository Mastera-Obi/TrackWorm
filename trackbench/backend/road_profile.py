"""A shared longitudinal grade for both directions and every surface at a junction."""

from collections import Counter, defaultdict
from heapq import heapify, heappop, heappush
from math import ceil, hypot
from statistics import median

import numpy as np
from shapely import line_merge
from shapely.geometry import LineString, Point
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .progress import checkpoint


LAYER_HEIGHT = 4.5
SHOULDER = 2.5


def components(shape):
    if shape.geom_type == "LineString":
        if shape.length > 1e-6:
            yield shape
    elif hasattr(shape, "geoms"):
        for member in shape.geoms:
            yield from components(member)


def physical_lines(sections):
    network = unary_union([road.line for road in sections])
    result = []
    for line in components(line_merge(network)):
        # A loop joined to a side road starts and ends at the physical junction.
        # GEOS normalization can rotate a ring's start to an unrelated vertex.
        coords = tuple(line.coords)
        result.append(LineString(min(coords, coords[::-1])))
    return sorted(result, key=lambda line: line.wkb)


def key(xz):
    return tuple(round(n, 6) for n in xz)


def ease(t):
    t = min(1., max(0., t))
    return t*t*(3-2*t)


class LineLookup:
    """Project onto short local portions, preserving the station of each complete road."""

    def __init__(self, lines):
        pieces, self.source = [], []
        for index, line in enumerate(lines):
            pts = list(line.coords)
            start, travelled, cut = 0, 0., 0.
            for i in range(1, len(pts)):
                travelled += hypot(pts[i][0]-pts[i-1][0], pts[i][1]-pts[i-1][1])
                if travelled - cut >= 48 or i == len(pts)-1:
                    pieces.append(LineString(pts[start:i+1]))
                    self.source.append((index, cut))
                    start, cut = i, travelled
        self.pieces = pieces
        self.index = STRtree(pieces)

    def project(self, point):
        i = int(self.index.nearest(point))
        idx, start = self.source[i]
        return idx, start + self.pieces[i].project(point)


def limited(values, edges, grade):
    """Two metric envelopes enforce a grade limit on all branches simultaneously."""
    if not grade:
        return values
    def envelope(sign):
        out = [sign * v for v in values]
        queue = [(v, i) for i, v in enumerate(out)]
        heapify(queue)
        while queue:
            value, i = heappop(queue)
            if value != out[i]:
                continue
            for j, distance in edges[i]:
                candidate = value + grade * distance
                if candidate < out[j]:
                    out[j] = candidate
                    heappush(queue, (candidate, j))
        return out
    return [(a-b)*.5 for a, b in zip(envelope(1), envelope(-1))]


class BaseProfile:
    def __init__(self, sections, elevation, settings, progress=None):
        lines = physical_lines(sections)
        self.flat = settings.road_profile == "flat"
        if self.flat:
            heights = []
            for line in lines:
                checkpoint(progress)
                count = max(1, ceil(line.length / 20))
                for i in range(count):
                    heights.append(elevation(*line.interpolate((i+.5)/count, normalized=True).coords[0]))
            self.level = float(median(heights))
            return
        self.lookup = LineLookup(lines)
        ends = Counter(key(xz) for line in lines for xz in (line.coords[0], line.coords[-1]))
        joints, edges, samples, weights, self.curves = {}, [], [], [], []
        step = min(4., settings.road_step)
        # All drivable triangles within a junction share a single level before
        # the adjoining arms resume their own continuously filtered profile.
        plateau = max(8., max(section.width for section in sections) + 2.)
        for line in lines:
            checkpoint(progress)
            count = max(1, ceil(line.length / step))
            interval = line.length/count
            coords = [line.interpolate(i/count, normalized=True).coords[0] for i in range(count+1)]
            heights = np.array([elevation(*point) for point in coords])
            radius = min(count, 512, ceil(settings.smoothing/(2*interval)))
            if radius:
                kernel = np.hanning(radius*2+3)[1:-1]
                kernel /= kernel.sum()
                mode = "wrap" if line.is_ring else "edge"
                heights = np.convolve(np.pad(heights, radius, mode=mode), kernel, mode="valid")
            vertices = []
            first, last = key(coords[0]), key(coords[-1])
            for i, value in enumerate(heights):
                endpoint = None
                d, remaining = i*interval, (count-i)*interval
                if i == 0 or (ends[first] >= 3 and d <= min(plateau, remaining)):
                    endpoint = first
                elif i == count or (ends[last] >= 3 and remaining <= plateau):
                    endpoint = last
                idx = joints.get(endpoint) if endpoint is not None else None
                if idx is None:
                    idx = len(samples)
                    edges.append([])
                    samples.append(0.)
                    weights.append(0.)
                    if endpoint is not None:
                        joints[endpoint] = idx
                samples[idx] += float(value) * interval
                weights[idx] += interval
                if vertices and vertices[-1] != idx:
                    other = vertices[-1]
                    edges[other].append((idx, interval))
                    edges[idx].append((other, interval))
                vertices.append(idx)
            self.curves.append((interval, vertices))
        heights = limited([v/w for v,w in zip(samples, weights)], edges, settings.max_grade)
        # Round the corners of the grade envelope. Shared junction nodes are
        # filtered once, including all incident roads.
        for _ in range(12):
            heights = [
                .5*v + .5*sum(heights[j]/d for j,d in adjacent)/sum(1/d for _,d in adjacent)
                if adjacent else v for v, adjacent in zip(heights, edges)
            ]
        self.heights = limited(heights, edges, settings.max_grade)

    def at(self, point):
        if self.flat:
            return self.level
        idx, station = self.lookup.project(point)
        step, vertices = self.curves[idx]
        t = min(len(vertices)-1, max(0., station/step))
        a = min(len(vertices)-2, int(t))
        low, high = self.heights[vertices[a]], self.heights[vertices[a+1]]
        return low + (high-low) * (t-a)


def intersection_stations(line, shape):
    if shape.is_empty:
        return []
    if shape.geom_type == "Point":
        return [line.project(shape)]
    if shape.geom_type == "LineString":
        return [line.project(Point(p)) for p in (shape.coords[0], shape.coords[-1])]
    return [s for part in shape.geoms for s in intersection_stations(line, part)]


class LayerProfile:
    def __init__(self, base, layer, sections, all_roads, settings, progress=None):
        self.base, self.layer = base, layer
        self.constant = base.level if base.flat and layer == 0 else None
        if not layer:
            return
        lines = physical_lines(sections)
        self.lookup = LineLookup(lines)
        other = [r for r in all_roads if r.layer != layer]
        other_index = STRtree([r.line for r in other])
        endpoints = defaultdict(set)
        for road in other:
            for p in (road.line.coords[0], road.line.coords[-1]):
                endpoints[key(p)].add(road.layer)
        width = max(road.width for road in sections)
        self.ramps = []
        self.short_approaches = 0
        for line in lines:
            checkpoint(progress)
            limits = [line.length, line.length]
            for i in other_index.query(line, predicate="intersects"):
                road = other[int(i)]
                stations = intersection_stations(line, line.intersection(road.line))
                if not any(1e-4 < d < line.length-1e-4 for d in stations):
                    continue
                # Full nominal separation anywhere the two road surfaces cross.
                overlap = line.intersection(road.line.buffer((road.width+width)/2+.5))
                points = intersection_stations(line, overlap)
                if points:
                    limits = [min(limits[0], min(points)), min(limits[1], line.length-max(points))]
            ends = []
            for p, limit in zip((line.coords[0], line.coords[-1]), limits):
                neighbors = endpoints[key(p)]
                shallower = [l for l in neighbors if abs(l) < abs(layer) or l*layer < 0]
                endpoint_layer = min(shallower, key=abs) if shallower else layer
                if endpoint_layer*layer < 0:
                    endpoint_layer = 0
                change = layer-endpoint_layer
                hold = min(width*.8, limit*.25)
                desired = 1.5*LAYER_HEIGHT*abs(change)/(settings.max_grade or .08)
                run = min(desired, max(1e-6, limit-hold), max(1e-6, line.length*.5-hold))
                if change and run + .1 < desired:
                    self.short_approaches += 1
                ends.append((change, hold, run))
            self.ramps.append((line.length, ends))

    def height(self, x, z):
        if self.constant is not None:
            return self.constant
        point = Point(x, z)
        y = self.base.at(point)
        if not self.layer:
            return y
        idx, d = self.lookup.project(point)
        length, ends = self.ramps[idx]
        offset = float(self.layer)
        for distance, (change, hold, run) in zip((d, length-d), ends):
            if change and distance < hold+run:
                offset -= change*(1-ease((distance-hold)/run))
        return y + LAYER_HEIGHT*offset
