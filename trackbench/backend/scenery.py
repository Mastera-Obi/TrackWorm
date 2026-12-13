"""Deterministic optional track furniture in local metric coordinates."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import ceil, cos, floor, gcd, hypot, pi, sin, sqrt
import random

from shapely import STRtree, constrained_delaunay_triangles, coverage_union_all
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import linemerge, unary_union
from shapely.prepared import prep

from ..geometry import Mesh, _finish_mesh
from .progress import checkpoint, update


class Parts:
    def __init__(self, name, material):
        self.name, self.material = name, material
        self.points, self.faces = [], []
        self.uvs, self.normals = [], []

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
        if self.normals:
            return Mesh(self.name, self.material, tuple(self.points), tuple(self.faces), tuple(self.normals), tuple(self.uvs))
        uvs = self.uvs or [((x + z) * .22, y * .22) for x, y, z in self.points]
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


# Height, crown radius, ring heights and ring radii for the eight editable silhouettes.
SPECIES = {
    "broadleaf": ("阔叶乔木", "#487858", 8.2, 2.9, (.34, .62, .84, .58, .78)),
    "birch": ("白桦", "#91a766", 9.5, 2.0, (.35, .61, .85, .47, .61)),
    "poplar": ("塔形杨", "#769560", 10.2, 1.65, (.22, .57, .86, .46, .55)),
    "pine": ("山地松", "#3f705a", 8.5, 2.65, (.18, .32, .62, 1.0, .64)),
    "umbrella": ("伞冠树", "#66894e", 6.8, 3.5, (.59, .78, .9, .66, .87)),
    "shrub": ("林缘灌木", "#89a45d", 1.8, 1.35, (.10, .45, .77, .71, .8)),
    "round-shrub": ("球形灌木", "#789851", 2.35, 1.15, (.09, .53, .82, .57, .65)),
    "low-scrub": ("低矮灌丛", "#9fab73", .95, 1.6, (.11, .48, .78, .79, .87)),
}
AUTO_MESHES = ("TREE_CANOPIES", "TREE_TRUNKS")
# Five bowed photographic crown sheets, each with three paired columns.
PHOTO_CROWN_BLOCK = (30, 40)
LEAF_FAMILIES = {"broadleaf": 0, "birch": 1, "poplar": 1, "pine": 2, "umbrella": 0,
                 "shrub": 3, "round-shrub": 3, "low-scrub": 3}
MAX_FOREST_TREES = 9000
MAX_ROADSIDE_TREES = 18000
SCATTER_ID_BASE = 1_000_000
_MODES = ("balanced", "roadside", "uniform")
_ROADSIDE_SHARE = {"balanced": .53, "roadside": .94, "uniform": 0.}
_OVERSTORY = ("broadleaf", "broadleaf", "pine", "pine", "birch", "poplar", "umbrella")
_UNDERSTORY = ("shrub", "round-shrub", "low-scrub")
# Default setback for the largest trees. Edge planting uses a crown-specific clearance.
_ROAD_SETBACK = 8.0


def validate_scatter(density, distribution):
    if type(density) is not int or not 0 <= density <= 100:
        raise ValueError("植被密度须为 0–100 的整数。")
    if distribution not in _MODES:
        raise ValueError("植被分布请选择兼顾远近、靠近路边或均匀分布。")


def scatter_address(ident):
    # Preserve legacy ID blocks, including uniform at 1,020,000.
    if SCATTER_ID_BASE+30_000 <= ident < SCATTER_ID_BASE+30_000+MAX_ROADSIDE_TREES-10_000:
        return "roadside", ident-SCATTER_ID_BASE-20_000
    mode, index = divmod(ident - SCATTER_ID_BASE, 10_000)
    if mode == 1:
        return "roadside", index
    return (_MODES[mode], index) if 0 <= mode < len(_MODES) and index < MAX_FOREST_TREES else None


def _photo_crown(crowns, x, y, z, species, h, r, phase, rng):
    family = LEAF_FAMILIES[species]
    base = SPECIES[species][4][0] * (.58 if h > 4 else .76)
    for j in range(5):
        center_sheet = j<3
        angle = phase + j*pi/3 + (0 if center_sheet else pi/6) + rng.uniform(-.17,.17)
        sx, sz = cos(angle), sin(angle)
        nx, nz = -sz, sx
        width = r*rng.uniform(.88,1.)*(1 if center_sheet else .73)
        bottom = y+h*max(.035, base+rng.uniform(-.035,.03))
        top = y+h*(1 if j==0 else rng.uniform(.81,.98) if center_sheet else rng.uniform(.54,.81))
        first=len(crowns.points)
        for k in range(3):
            lateral=(k-1)*width
            for row in range(2):
                # Bend the sheet both in plan and vertically, so it has a visible
                # canopy even in a near-overhead view of a forest or hairpin.
                # Join the photographed branch base to the physical trunk on every sheet.
                # Upper outer clusters sit around the three central crossing crowns.
                if k==1:
                    normal_offset=row*r*(.08 if center_sheet else .38)
                else:
                    normal_offset=r*(-.10 if center_sheet else .04)+row*r*.15
                px=x+sx*lateral+nx*normal_offset
                pz=z+sz*lateral+nz*normal_offset
                py=(top - abs(k-1)*rng.uniform(.015,.14)*h) if row else bottom
                crowns.points.append((px,py,pz))
                normal=(px-x, .48*r+row*.58*r, pz-z)
                length=hypot(*normal)
                crowns.normals.append(tuple(axis/length for axis in normal))
                u=.006+.988*(k/2 if j%2 else 1-k/2)
                v=.006 if row else .994
                crowns.uvs.append(((family%2+u)/2, 1-(family//2+v)/2))
        for i in (first, first+2):
            for a,b,c in ((i,i+2,i+1),(i+1,i+2,i+3)):
                crowns.faces.extend(((a,b,c),(a,c,b)))


def add_tree(crowns, stems, x, y, z, species, scale, *, root_depth=.06):
    _, _, h, r, (base, waist, shoulder, lower_radius, upper_radius) = SPECIES[species]
    rng = random.Random(f"{species}/{x:.2f}/{z:.2f}")
    h *= scale * rng.uniform(.93, 1.07)
    r *= scale * rng.uniform(.92, 1.04)
    phase = rng.uniform(0., 2 * pi)
    bearing = [(cos(phase + i * 2 * pi / 7), sin(phase + i * 2 * pi / 7)) for i in range(7)]
    shape = [rng.uniform(.85, 1.08) for _ in bearing]

    def crown(level, radius):
        return crowns.ring([(x + a * r * radius * v, y + level * h, z + b * r * radius * v)
                            for (a, b), v in zip(bearing, shape)])

    def trunk(level, radius):
        return stems.ring([(x + a * radius, y + level, z + b * radius)
                           for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))])

    trunk_radius = max(.025, h * rng.uniform(.008,.013)) if crowns.material == "leaf_cards" else max(.04, h*.019)
    stems.connect(trunk(-root_depth, trunk_radius), trunk(h * waist, trunk_radius * .44))
    if crowns.material == "leaf_cards":
        if stems.material == "bark":
            stems.uvs.extend([(u,v) for v in (0., h*waist/1.7) for u in (0.,.33,.66,1.)])
        _photo_crown(crowns,x,y,z,species,h,r,phase,rng)
        return
    low, mid, high = crown(base, lower_radius), crown(waist, 1), crown(shoulder, upper_radius)
    crowns.connect(low, mid)
    crowns.connect(mid, high)
    (tip,) = crowns.ring([(x + r * rng.uniform(-.12, .12), y + h, z)])
    crowns.faces.extend((high[i], tip, high[(i + 1) % 7]) for i in range(7))
    crowns.faces.extend((low[0], low[i], low[i + 1]) for i in range(1, 6))


@dataclass(frozen=True, slots=True)
class ForestSite:
    id: int
    x: float
    y: float
    z: float
    species: str
    scale: float

    def instance(self):
        return {"id": self.id, "species": self.species, "scale": self.scale}


def _polygons(shape):
    if shape.geom_type == "Polygon":
        if not shape.is_empty:
            yield shape
    elif hasattr(shape, "geoms"):
        for child in shape.geoms:
            yield from _polygons(child)


def forest_capacity(area):
    return min(MAX_FOREST_TREES, max(1, round(area / 99.)))


def road_footprint(meshes):
    """Dissolve each triangulated carriageway before overlaying the road levels."""
    layers = []
    for mesh in meshes:
        points = [(p[0], p[2]) for p in mesh.positions]
        faces = [Polygon((points[a], points[b], points[c])) for a, b, c in mesh.triangles]
        if not faces:
            continue
        try:
            shape = coverage_union_all(faces)
            if not shape.is_valid:
                shape = unary_union(faces)
        except GEOSException:
            shape = unary_union(faces)
        layers.append(shape)
    return unary_union(layers)


class ForestLayout:
    """A repeatable bank of sites on the visible terrain, shared by generation and editing."""

    def __init__(self, extent, road, seed):
        self.seed = seed
        # Source/exported coordinates are rounded to seven decimal places by the mesher.
        self.bounds = tuple(round(value, 7) for value in extent.bounds)
        rectangle = box(*self.bounds)
        irregular = not extent.equals(extent.envelope)
        self.capacity = forest_capacity(extent.area if irregular else rectangle.area)
        inside = extent.buffer(-6.2) if irregular else rectangle.buffer(-6.2).intersection(extent)
        # Uniform samples of the actual selection keep long diagonal corridors
        # populated without probing the empty rectangle around them.
        self.triangles, self.weights = [], []
        if irregular and not inside.is_empty:
            total = 0.
            for triangle in constrained_delaunay_triangles(inside).geoms:
                if triangle.area > 0:
                    self.triangles.append(list(triangle.exterior.coords)[:3])
                    total += triangle.area
                    self.weights.append(total)
        self.stations, self.edges = [], []
        self.edge_land = prep(inside)
        if road is not None and not road.is_empty:
            self.edge_land = prep(inside.difference(road))
            boundaries = []
            for polygon in _polygons(road):
                for ring in (polygon.exterior, *polygon.interiors):
                    coords = list(ring.coords)
                    boundaries.extend(LineString(coords[i:i+25]) for i in range(0,len(coords)-1,24))
            self.road_index = STRtree(boundaries)
            inside = inside.difference(road.buffer(_ROAD_SETBACK, quad_segs=4))
            # Canonical ring orientation points the right-hand normal into plantable land,
            # including the inside of a hairpin or a roundabout island.
            segments = []
            for polygon in _polygons(road.simplify(.35).normalize()):
                polygon = orient(polygon)
                for ring in (polygon.exterior, *polygon.interiors):
                    coords = list(ring.coords)
                    segments.extend(zip(coords, coords[1:]))
            total = 0.
            for (x, z), (nx, nz) in sorted(segments):
                length = hypot(nx - x, nz - z)
                if length > .02:
                    self.edges.append((x, z, (nx - x) / length, (nz - z) / length))
                    total += length
                    self.stations.append(total)
        self.allowed = None if inside.is_empty else prep(inside)

    def _uniform_site(self, rng):
        if self.triangles:
            i = min(bisect_right(self.weights, rng.random()*self.weights[-1]), len(self.weights)-1)
            a,b,c = self.triangles[i]
            u,v = sqrt(rng.random()), rng.random()
            return tuple((1-u)*a[k] + u*((1-v)*b[k]+v*c[k]) for k in (0,1))
        left, top, right, bottom = self.bounds
        return rng.uniform(left, right), rng.uniform(top, bottom)

    def _groves(self):
        left, top, right, bottom = self.bounds
        dx, dz = right - left, bottom - top
        rng = random.Random(f"{self.seed}/groves")
        count = max(5, self.capacity // 28)
        area = self.weights[-1] if self.triangles else dx*dz
        radius = min(62., max(7., sqrt(area / count) * .17))
        px, pz = rng.random(), rng.random()
        groves = []
        for i in range(count):
            # Low-discrepancy anchor coverage, then elongated, differently oriented stands.
            if self.triangles:
                x,z = self._uniform_site(rng)
            else:
                x = left + dx * ((px + i * .75487766625) % 1)
                z = top + dz * ((pz + i * .56984029099) % 1)
            angle = rng.random() * pi
            groves.append((x, z, cos(angle), sin(angle), rng.uniform(.65, 1.35) * radius,
                           rng.uniform(.24, .57) * radius, rng.choice(_OVERSTORY)))
        return groves

    def _edge_point(self, station, offset):
        i = min(bisect_right(self.stations, station), len(self.edges)-1)
        along = station - (self.stations[i-1] if i else 0)
        x, z, tx, tz = self.edges[i]
        return x + tx*along + tz*offset, z + tz*along - tx*offset

    def _beside_road(self, rng, index, close):
        # Low discrepancy spacing keeps the first part of the density slider
        # spread along both edges rather than clustering in a few bends.
        station = ((index*.61803398875 + .01) % 1) * self.stations[-1]
        offset = 5.8 + 13 * rng.random() ** 1.8 if close else _ROAD_SETBACK + 1 + 45 * rng.random() ** 2.2
        return self._edge_point(station, offset)

    def sites(self, height, distribution, progress=None):
        close = distribution == "roadside" and bool(self.edges)
        if self.allowed is None and not close:
            return ()
        capacity = self.capacity
        if close:
            perimeter = self.stations[-1]
            capacity = min(MAX_ROADSIDE_TREES, max(capacity, round(perimeter*1.24)))
            # One continuous row on the pavement boundary, including inner rings.
            # A coprime stride lets low densities cover the full road as well.
            first_row = max(1, round(perimeter/3.35))
            stride = max(1, round(first_row*.61803398875))
            while gcd(stride, first_row) != 1:
                stride += 1
        rng = random.Random(f"{self.seed}/forest/{distribution}")
        groves = self._groves()
        grove_share = .46 if distribution == "uniform" else .79
        road_share = _ROADSIDE_SHARE[distribution] if self.edges else 0
        sites, occupied = [], {}
        id_start = SCATTER_ID_BASE + _MODES.index(distribution) * 10_000
        # Bounded retries on narrow DEM strips and on areas almost completely covered by asphalt.
        for attempt in range(max(90, capacity * 12)):
            if attempt % 256 == 0:
                update(progress, 60 * len(sites) / capacity, f"正在核对植被落点 {len(sites):,} 株")
            near = rng.random() < road_share
            dominant = None
            front = close and attempt < first_row
            shrub = close and near and not front and rng.random() < .26
            if front:
                near = True
                species = rng.choice(("broadleaf","pine","birch","poplar","broadleaf"))
                size = round(rng.uniform(.94,1.28),3)
                radius = SPECIES[species][3]*size*1.08
                offset = max(2.85, radius+.65) + rng.uniform(0,.55)
                station = ((attempt*stride)%first_row + rng.uniform(.4,.6))*perimeter/first_row
                x,z = self._edge_point(station,offset)
            elif shrub:
                species = rng.choice(_UNDERSTORY)
                size = round(rng.uniform(.78,1.17),3)
                x,z = self._edge_point(rng.random()*perimeter,rng.uniform(2.65,3.65))
            elif near:
                x, z = self._beside_road(rng, attempt, close)
            elif rng.random() < grove_share:
                gx, gz, ax, az, long, short, dominant = rng.choice(groves)
                u, v = rng.gauss(0, long), rng.gauss(0, short)
                x, z = gx + ax * u - az * v, gz + az * u + ax * v
            else:
                x, z = self._uniform_site(rng)
            land = self.edge_land if near and close else self.allowed
            point = Point(x, z)
            if land is None or not land.contains(point):
                continue
            cell_x, cell_z = floor(x / 4), floor(z / 4)
            spacing = (1.6 if shrub else 2.45 if front else 2.85) if close else 3.8
            if any((x - ox) ** 2 + (z - oz) ** 2 < spacing ** 2
                   for ix in range(cell_x - 1, cell_x + 2) for iz in range(cell_z - 1, cell_z + 2)
                   for ox, oz in occupied.get((ix, iz), ())):
                continue
            y = height(x, z)
            if y is None:
                continue
            if not (front or shrub):
                if rng.random() < (.08 if close else .22 if near else .055):
                    species = rng.choice(_UNDERSTORY)
                else:
                    species = dominant if dominant and rng.random() < .63 else rng.choice(_OVERSTORY)
                size = round(rng.uniform(.94 if close else .76, 1.4 if close else 1.32) if near else rng.uniform(.94, 1.55), 3)
            if close:
                # Include the bowed sheets and random crown multiplier, and
                # check the opposite arm of a hairpin as well as the source edge.
                clearance = max(2.5, .42 + SPECIES[species][3]*size*1.08)
                if self.road_index.query(point, predicate="dwithin", distance=clearance).size:
                    continue
            ident = id_start + len(sites)
            if close and len(sites) >= 10_000:
                ident += 10_000
            sites.append(ForestSite(ident, x, y, z, species, size))
            occupied.setdefault((cell_x, cell_z), []).append((x, z))
            if len(sites) == capacity:
                break
        return tuple(sites)


def at_density(sites, density):
    count = max(1, round(len(sites) * density / 100)) if density else 0
    return sites[:count]


def forest_meshes(sites, progress=None):
    crowns, stems = Parts(AUTO_MESHES[0], "leaf_cards"), Parts(AUTO_MESHES[1], "bark")
    for i, tree in enumerate(sites):
        if i % 128 == 0:
            update(progress, 60 + 30 * i / len(sites), f"正在生成林冠 {i:,}/{len(sites):,} 株")
        add_tree(crowns, stems, tree.x, tree.y, tree.z, tree.species, tree.scale, root_depth=.16)
    return [mesh for part in (crowns, stems) if (mesh := part.mesh(progress))]


def plant_trees(extent, masks, height, seed, progress=None, *, density=65,
                distribution="balanced", instances=None, footprint=None):
    validate_scatter(density, distribution)
    if not density:
        return [], 0
    road = footprint if footprint is not None else (unary_union(list(masks.values())) if masks else None)
    layout = ForestLayout(extent, road, seed)
    sites = at_density(layout.sites(height, distribution, progress), density)
    if instances is not None:
        instances.extend(tree.instance() for tree in sites)
    return forest_meshes(sites, progress), len(sites)


def _parts_of_line(geometry):
    if geometry.geom_type == "LineString" and not geometry.is_empty:
        yield geometry
    elif hasattr(geometry, "geoms"):
        for member in geometry.geoms:
            yield from _parts_of_line(member)


def _rail_run(mesh, line, surface, post_step, progress=None, *, engineered=False):
    # Keep bends as vertices. Additional subdivisions carry the road elevation.
    points = list(line.simplify(.006 if engineered else .12).segmentize(2. if engineered else 5.).coords)
    if len(points) < 2:
        return
    prior = None
    stations, heights = [0.0], []
    for i, (x, z) in enumerate(points):
        if i % 256 == 0:
            checkpoint(progress)
        before, after = points[max(0, i - 1)], points[min(len(points) - 1, i + 1)]
        dx, dz = after[0] - before[0], after[1] - before[1]
        if engineered and 0 < i < len(points)-1:
            a, b = hypot(x-before[0], z-before[1]), hypot(after[0]-x, after[1]-z)
            if a > 1e-7 and b > 1e-7:
                dx, dz = (x-before[0])/a+(after[0]-x)/b, (z-before[1])/a+(after[1]-z)/b
        norm = max(1e-10, hypot(dx, dz))
        rx, rz = -dz * .085 / norm, dx * .085 / norm
        y = surface(x, z)
        heights.append(y)
        if i:
            stations.append(stations[-1] + hypot(x - points[i-1][0], z - points[i-1][1]))
        corners = [(x + rx, y + .52, z + rz), (x + rx, y + .88, z + rz),
                   (x - rx, y + .88, z - rz), (x - rx, y + .52, z - rz)]
        if engineered:
            # Each side shares normals along the beam. Its horizontal top
            # keeps an independent normal and a clean highlight through bends.
            row = mesh.ring([point for k in range(4) for point in (corners[k],corners[(k+1)%4])])
            if prior is not None:
                for k in range(0,8,2):
                    mesh.faces.extend(((prior[k],row[k],prior[k+1]),(prior[k+1],row[k],row[k+1])))
            if i in (0,len(points)-1):
                cap = mesh.ring(corners if not i else list(reversed(corners)))
                mesh.faces.extend(((cap[0],cap[1],cap[2]),(cap[0],cap[2],cap[3])))
            prior = row
            continue
        row = mesh.ring(corners)
        if prior is None:
            mesh.faces.extend(((row[0], row[1], row[2]), (row[0], row[2], row[3])))
        else:
            for k in range(4):
                n = (k + 1) % 4
                mesh.faces.extend(((prior[k], row[k], prior[n]), (prior[n], row[k], row[n])))
        prior = row
    if not engineered:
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


def _rail_outline(sections, mask):
    from collections import Counter
    from .road_corridor import footprints
    from .road_profile import key, physical_lines

    motor = [r for r in sections if r.motor]
    if not motor:
        return LineString()
    paved = mask if len(motor) == len(sections) else unary_union(footprints(motor))
    rails = paved.simplify(.006).buffer(.85,quad_segs=16).boundary
    # Remove the semicircular end caps at genuine dead ends, while keeping
    # through routes continuous across OSM way splits and changes in width.
    axes = physical_lines(motor)
    endpoints = Counter(key(p) for line in axes for p in (line.coords[0],line.coords[-1]))
    tips = [Point(p) for p,count in endpoints.items() if count == 1]
    if tips:
        widths = {key(p): r.width for r in motor for p in (r.line.coords[0],r.line.coords[-1])}
        gates = [p.buffer(widths.get(key(p.coords[0]),6.2)/2+1.1) for p in tips]
        rails = rails.difference(unary_union(gates))
    return rails


def build_guardrails(extent, layers, masks, profiles, progress=None, *, engineered=False):
    barriers = Parts("1WALL_ROADSIDE", "rail")
    length = 0.
    inner = extent.buffer(-.22)
    levels = [(layer, sections) for layer, sections in layers.items() if layer >= 0]
    for i, (layer, sections) in enumerate(levels):
        update(progress, 95 * i / len(levels), "正在布置路侧护栏")
        # Both open offsets stop at each road's ends. Removing all drivable
        # surfaces at this level leaves intersections and branch entrances open.
        if engineered:
            center = _rail_outline(sections, masks[layer])
        else:
            candidates = []
            for road in sections:
                checkpoint(progress)
                if road.motor:
                    candidates.extend(road.line.offset_curve(side * (road.width / 2 + .85), quad_segs=2)
                                      for side in (-1, 1))
            center = unary_union(candidates)
        rails = center.intersection(inner).difference(masks[layer].buffer(.37, quad_segs=2))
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
            _rail_run(barriers, line, sampler.height, post_step, progress, engineered=engineered)
            length += line.length
    return barriers.mesh(progress), round(length, 2)
