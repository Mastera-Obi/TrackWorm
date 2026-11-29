"""Deterministic optional track furniture in local metric coordinates."""

from bisect import bisect_left
from math import ceil, cos, floor, hypot, pi, sin, sqrt
import random

from shapely.geometry import LineString, Point
from shapely.ops import linemerge, unary_union
from shapely.prepared import prep

from ..geometry import _finish_mesh
from .progress import checkpoint, update


class Parts:
    def __init__(self, name, material):
        self.name, self.material = name, material
        self.points, self.faces = [], []

    def ring(self, vertices):
        start = len(self.points)
        self.points.extend(vertices)
        return tuple(range(start, len(self.points)))

    def connect(self, lower, upper):
        for i, a in enumerate(lower):
            j = (i + 1) % len(lower)
            self.faces.extend(((a, upper[i], lower[j]), (lower[j], upper[i], upper[j])))

    def mesh(self, progress=None):
        if not self.faces:
            return None
        uvs = [((x + z) * .22, y * .22) for x, y, z in self.points]
        return _finish_mesh(self.name, self.material, self.points, self.faces, uvs, progress=progress)


class GroundTriangles:
    """Sample the actual visible triangles so trees sit on coarse as well as fine DEM meshes."""

    def __init__(self, mesh, step, progress=None):
        self.step = max(2., step)
        self.points = mesh.positions
        self.bins = {}
        for i, face in enumerate(mesh.triangles):
            if i % 512 == 0:
                checkpoint(progress)
            a, b, c = (self.points[k] for k in face)
            xs, zs = (a[0], b[0], c[0]), (a[2], b[2], c[2])
            for i in range(floor(min(xs) / self.step), floor(max(xs) / self.step) + 1):
                for j in range(floor(min(zs) / self.step), floor(max(zs) / self.step) + 1):
                    self.bins.setdefault((i, j), []).append(face)

    def height(self, x, z):
        for indices in self.bins.get((floor(x / self.step), floor(z / self.step)), ()):
            a, b, c = (self.points[k] for k in indices)
            ux, uz = b[0] - a[0], b[2] - a[2]
            vx, vz = c[0] - a[0], c[2] - a[2]
            d = ux * vz - uz * vx
            if abs(d) < 1e-9:
                continue
            dx, dz = x - a[0], z - a[2]
            u, v = (dx * vz - dz * vx) / d, (ux * dz - uz * dx) / d
            if u >= -1e-7 and v >= -1e-7 and u + v <= 1.0000001:
                return a[1] + u * (b[1] - a[1]) + v * (c[1] - a[1])
        return None


def _tree(crowns, trunks, x, y, z, rng):
    height, radius = rng.uniform(5.2, 10.1), rng.uniform(1.55, 3.1)
    phase = rng.uniform(0., 2 * pi)
    angles = [phase + i * 2 * pi / 7 for i in range(7)]
    shape = [rng.uniform(.82, 1.03) for _ in angles]
    def ring(part, h, r, sides):
        return part.ring([(x + r * shape[i] * cos(angles[i]), y + h,
                           z + r * shape[i] * sin(angles[i])) for i in sides])
    trunk_sides = (0, 2, 4, 6)
    trunks.connect(ring(trunks, -.16, .20, trunk_sides), ring(trunks, height * .59, .13, trunk_sides))
    low = ring(crowns, height * .36, radius * .55, range(7))
    mid = ring(crowns, height * .63, radius, range(7))
    upper = ring(crowns, height * .83, radius * .73, range(7))
    crowns.connect(low, mid)
    crowns.connect(mid, upper)
    tip = crowns.ring([(x + radius * .15, y + height, z)])[0]
    for i in range(7):
        crowns.faces.append((upper[i], tip, upper[(i + 1) % 7]))
    for i in range(1, 6):
        crowns.faces.append((low[0], low[i], low[i + 1]))


def plant_trees(extent, masks, height, seed, progress=None):
    crowns, trunks = Parts("TREE_CANOPIES", "vegetation"), Parts("TREE_TRUNKS", "bark")
    region = extent.buffer(-3.5)
    if masks:
        region = region.difference(unary_union(list(masks.values())).buffer(5.0, quad_segs=2))
    if region.is_empty:
        return [], 0
    allowed = prep(region)
    left, top, right, bottom = extent.bounds
    spacing = max(24., sqrt(extent.area / 430))
    nx, nz = max(1, int((right - left) / spacing)), max(1, int((bottom - top) / spacing))
    dx, dz = (right - left) / nx, (bottom - top) / nz
    rng, count = random.Random(seed), 0
    for j in range(nz):
        update(progress, 95 * j / nz, f"正在布置植被 {j:,}/{nz:,} 行")
        for i in range(nx):
            x, z = left + (i + rng.uniform(.16, .84)) * dx, top + (j + rng.uniform(.16, .84)) * dz
            if not allowed.contains(Point(x, z)):
                continue
            ground = height(x, z)
            if ground is not None:
                _tree(crowns, trunks, x, ground, z, rng)
                count += 1
    return [mesh for part in (crowns, trunks) if (mesh := part.mesh(progress))], count


def _parts_of_line(geometry):
    if geometry.geom_type == "LineString" and not geometry.is_empty:
        yield geometry
    elif hasattr(geometry, "geoms"):
        for member in geometry.geoms:
            yield from _parts_of_line(member)


def _rail_run(mesh, line, surface, post_step, progress=None):
    # Keep bends as vertices. Additional subdivisions carry the road elevation.
    points = list(line.simplify(.12).segmentize(5.0).coords)
    if len(points) < 2:
        return
    prior = None
    stations, heights = [0.0], []
    for i, (x, z) in enumerate(points):
        if i % 256 == 0:
            checkpoint(progress)
        before, after = points[max(0, i - 1)], points[min(len(points) - 1, i + 1)]
        dx, dz = after[0] - before[0], after[1] - before[1]
        norm = max(1e-10, hypot(dx, dz))
        rx, rz = -dz * .085 / norm, dx * .085 / norm
        y = surface(x, z)
        heights.append(y)
        if i:
            stations.append(stations[-1] + hypot(x - points[i-1][0], z - points[i-1][1]))
        row = mesh.ring([(x + rx, y + .52, z + rz), (x + rx, y + .88, z + rz),
                         (x - rx, y + .88, z - rz), (x - rx, y + .52, z - rz)])
        if prior is None:
            mesh.faces.extend(((row[0], row[1], row[2]), (row[0], row[2], row[3])))
        else:
            for k in range(4):
                n = (k + 1) % 4
                mesh.faces.extend(((prior[k], row[k], prior[n]), (prior[n], row[k], row[n])))
        prior = row
    mesh.faces.extend(((prior[2], prior[1], prior[0]), (prior[3], prior[2], prior[0])))

    count = max(1, ceil(stations[-1] / post_step))
    for i in range(count):
        if i % 256 == 0:
            checkpoint(progress)
        d = (i + .5) * stations[-1] / count
        b = max(1, min(len(points) - 1, bisect_left(stations, d)))
        a = b - 1
        t = (d - stations[a]) / max(1e-10, stations[b] - stations[a])
        x, z = [points[a][j] + t * (points[b][j] - points[a][j]) for j in (0, 1)]
        y = heights[a] + t * (heights[b] - heights[a])
        offsets = [(-.09,-.09),(.09,-.09),(.09,.09),(-.09,.09)]
        lower = mesh.ring([(x + ox, y - .16, z + oz) for ox, oz in offsets])
        top = mesh.ring([(x + ox, y + .78, z + oz) for ox, oz in offsets])
        mesh.connect(lower, top)


def build_guardrails(extent, layers, masks, profiles, progress=None):
    barriers = Parts("1WALL_ROADSIDE", "rail")
    length = 0.
    inner = extent.buffer(-.22)
    levels = [(layer, sections) for layer, sections in layers.items() if layer >= 0]
    for i, (layer, sections) in enumerate(levels):
        update(progress, 95 * i / len(levels), "正在布置路侧护栏")
        # Both open offsets stop at each road's ends. Removing all drivable
        # surfaces at this level leaves intersections and branch entrances open.
        candidates = []
        for road in sections:
            checkpoint(progress)
            if road.motor:
                candidates.extend(road.line.offset_curve(side * (road.width / 2 + .85), quad_segs=2)
                                  for side in (-1, 1))
        if not candidates:
            continue
        rails = unary_union(candidates).intersection(inner).difference(masks[layer].buffer(.37, quad_segs=2))
        segments = list(_parts_of_line(rails))
        if not segments:
            continue
        joined = linemerge(segments)
        sampler = profiles[layer]
        post_step = max(8., joined.length / 5000)
        visible = list(_parts_of_line(joined))
        for j, line in enumerate(visible):
            if j % 16 == 0:
                update(progress, (i + j / len(visible)) * 95 / len(levels),
                       f"正在生成护栏 {j:,}/{len(visible):,} 段")
            if line.length < 4:
                continue
            _rail_run(barriers, line, lambda x, z: sampler.nearest(Point(x, z), distance=False)[1],
                      post_step, progress)
            length += line.length
    return barriers.mesh(progress), round(length, 2)
