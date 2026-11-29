"""Local planting on the actual track surface. Geometry is generated in metres."""

from collections import Counter
from dataclasses import replace
from math import cos, isfinite, pi, sin
from random import Random
from threading import Lock

from shapely.geometry import MultiLineString, Point, Polygon
from shapely.ops import linemerge
from shapely.strtree import STRtree

from ..backend.products import load_project
from ..backend.scenery import GroundTriangles, Parts
from ..geometry import Mesh


# Height, crown radius and five proportions define each original silhouette.
_SPECIES = {
    "broadleaf": ("阔叶乔木", "#487858", 8.2, 2.9, (0.34, 0.62, 0.84, 0.58, 0.78)),
    "birch": ("白桦", "#91a766", 9.5, 2.0, (0.35, 0.61, 0.85, 0.47, 0.61)),
    "poplar": ("塔形杨", "#769560", 10.2, 1.65, (0.22, 0.57, 0.86, 0.46, 0.55)),
    "pine": ("山地松", "#3f705a", 8.5, 2.65, (0.18, 0.32, 0.62, 1.0, 0.64)),
    "umbrella": ("伞冠树", "#66894e", 6.8, 3.5, (0.59, 0.78, 0.9, 0.66, 0.87)),
    "shrub": ("林缘灌木", "#89a45d", 1.8, 1.35, (0.10, 0.45, 0.77, 0.71, 0.8)),
    "round-shrub": ("球形灌木", "#789851", 2.35, 1.15, (0.09, 0.53, 0.82, 0.57, 0.65)),
    "low-scrub": ("低矮灌丛", "#9fab73", 0.95, 1.6, (0.11, 0.48, 0.78, 0.79, 0.87)),
}
_MANUAL = ("TW_PLANT_CROWNS", "TW_PLANT_STEMS")
_AUTO = ("TREE_CANOPIES", "TREE_TRUNKS")


def _palette():
    return [
        dict(id=s, name=data[0], color=data[1], height=data[2], radius=data[3], profile=data[4])
        for s, data in _SPECIES.items()
    ]


def _add(crowns, stems, x, y, z, species, scale):
    _, _, h, r, (base, waist, shoulder, lower_radius, upper_radius) = _SPECIES[species]
    rng = Random(f"{species}/{x:.2f}/{z:.2f}")
    h *= scale * rng.uniform(0.93, 1.07)
    r *= scale * rng.uniform(0.92, 1.04)
    rotation = rng.uniform(0, 2 * pi)
    bearing = [(cos(rotation + 2 * pi * i / 7), sin(rotation + 2 * pi * i / 7)) for i in range(7)]
    variation = [rng.uniform(0.85, 1.08) for _ in bearing]

    def crown(level, radius):
        return crowns.ring(
            [
                (x + a * r * radius * v, y + level * h, z + b * r * radius * v)
                for (a, b), v in zip(bearing, variation)
            ]
        )

    trunk_r = max(0.04, h * 0.019)

    def trunk(level, radius):
        return stems.ring(
            [(x + a * radius, y + level, z + b * radius) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        )

    stems.connect(trunk(-0.06, trunk_r), trunk(h * waist, trunk_r * 0.6))
    low, mid, high = crown(base, lower_radius), crown(waist, 1), crown(shoulder, upper_radius)
    crowns.connect(low, mid)
    crowns.connect(mid, high)
    (tip,) = crowns.ring([(x + r * rng.uniform(-0.12, 0.12), y + h, z)])
    crowns.faces.extend((high[i], tip, high[(i + 1) % 7]) for i in range(7))
    crowns.faces.extend((low[0], low[i], low[i + 1]) for i in range(1, 6))


def _blocks(mesh, vertices, faces):
    count, remainder = divmod(len(mesh.positions), vertices)
    if remainder or len(mesh.triangles) != count * faces:
        return False
    return all(index // vertices == n // faces for n, face in enumerate(mesh.triangles) for index in face)


def _keep(mesh, keep, vertices, faces):
    if not keep:
        return None
    if len(keep) * vertices == len(mesh.positions):
        return mesh
    use = [i * vertices + j for i in keep for j in range(vertices)]
    return Mesh(
        mesh.name,
        mesh.material,
        tuple(mesh.positions[i] for i in use),
        tuple(
            tuple(k + (new - old) * vertices for k in face)
            for new, old in enumerate(keep)
            for face in mesh.triangles[old * faces : (old + 1) * faces]
        ),
        tuple(mesh.normals[i] for i in use),
        tuple(mesh.uvs[i] for i in use),
    )


def _combine(first, second):
    if first is None or second is None:
        return first or second
    offset = len(first.positions)
    return Mesh(
        first.name,
        first.material,
        first.positions + second.positions,
        first.triangles + tuple(tuple(i + offset for i in tri) for tri in second.triangles),
        first.normals + second.normals,
        first.uvs + second.uvs,
    )


def _road_map(meshes):
    polygons, lines = [], []
    for mesh in meshes:
        edges = Counter()
        pos = [(p[0], p[2]) for p in mesh.positions]
        for a, b, c in mesh.triangles:
            polygons.append(Polygon((pos[a], pos[b], pos[c])))
            for i, j in ((a, b), (b, c), (c, a)):
                edges[(min(i, j), max(i, j))] += 1
        outline = [(pos[i], pos[j]) for (i, j), count in edges.items() if count == 1 and pos[i] != pos[j]]
        if outline:
            geometry = linemerge(MultiLineString(outline)).simplify(0.35)
            pieces = geometry.geoms if hasattr(geometry, "geoms") else [geometry]
            lines.extend([list(p) for p in line.coords] for line in pieces if not line.is_empty)
    return STRtree(polygons), lines


class PlantScene:
    def __init__(self, model, metadata):
        self.model, self.metadata = model, metadata
        ground = [m for m in model.meshes if m.material == "terrain" and m.positions]
        maps = ground or [m for m in model.meshes if m.positions]
        xs = [v[0] for m in maps for v in m.positions]
        zs = [v[2] for m in maps for v in m.positions]
        bounds = [min(xs), min(zs), max(xs), max(zs)]
        left, top, right, bottom = bounds
        span = max(1.0, right - left, bottom - top)
        cell = metadata.get("scene", {}).get("terrain_cell_m")
        grid_step = (
            max(cell)
            if isinstance(cell, list)
            and len(cell) == 2
            and all(type(k) in (int, float) and isfinite(k) and k > 0 for k in cell)
            else 2
        )
        self.ground = [GroundTriangles(m, max(grid_step, span / 160)) for m in ground]
        self.road, roads = _road_map(m for m in model.meshes if m.material == "road")
        width, height = max(3, round(60 * (right - left) / span)), max(3, round(60 * (bottom - top) / span))
        samples = [
            self.height(left + (right - left) * i / (width - 1), top + (bottom - top) * j / (height - 1))
            for j in range(height)
            for i in range(width)
        ]
        self.groups = {}
        self.plants = []
        spec = metadata.get("scene", {}).get("plant_instances", [])
        by_name = {m.name: m for m in model.meshes}
        for names in (_AUTO, _MANUAL):
            canopy, stem = (by_name.get(name) for name in names)
            if not canopy and not stem:
                continue
            if not (
                canopy
                and stem
                and canopy.material == "vegetation"
                and stem.material == "bark"
                and _blocks(canopy, 22, 40)
                and _blocks(stem, 8, 8)
                and len(canopy.positions) // 22 == len(stem.positions) // 8
            ):
                if names == _MANUAL:
                    raise ValueError("工程的手动植被网格格式无效。")
                continue
            count = len(stem.positions) // 8
            start = len(self.plants)
            for group_index in range(count):
                roots = stem.positions[group_index * 8 : group_index * 8 + 4]
                index = start + group_index
                record = (
                    spec[index]
                    if isinstance(spec, list) and index < len(spec) and isinstance(spec[index], dict)
                    else {}
                )
                self.plants.append(
                    {
                        "id": index,
                        "species": record.get("species", "broadleaf"),
                        "scale": record.get("scale", 1),
                        "x": sum(p[0] for p in roots) / 4,
                        "z": sum(p[2] for p in roots) / 4,
                    }
                )
            self.groups[names] = (canopy, stem, start, count)
        self.view = {
            "bounds": bounds,
            "terrain": {"width": width, "height": height, "samples": samples},
            "roads": roads,
            "plants": self.plants,
            "palette": _palette(),
            "can_plant": bool(self.ground),
        }

    def height(self, x, z):
        for mesh in self.ground:
            y = mesh.height(x, z)
            if y is not None:
                return y
        return None

    def edit(self, changes):
        adds, removes = changes.get("add", []), changes.get("remove", [])
        if (
            not isinstance(adds, list)
            or not isinstance(removes, list)
            or len(adds) > 500
            or len(removes) > 10000
        ):
            raise ValueError("每次可新增 500 株植物，删除项须来自本工程。")
        if any(type(i) is not int or not 0 <= i < len(self.plants) for i in removes):
            raise ValueError("待删除的植被编号无效。")
        removed = set(removes)
        instances = [{k: p[k] for k in ("species", "scale")} for p in self.plants if p["id"] not in removed]
        crowns, stems = Parts(_MANUAL[0], "vegetation"), Parts(_MANUAL[1], "bark")
        for p in adds:
            if (
                not isinstance(p, dict)
                or set(p) - {"x", "z", "species", "scale"}
                or not isinstance(p.get("species"), str)
                or p["species"] not in _SPECIES
            ):
                raise ValueError("请选择素材库里的植物。")
            x, z, scale = p.get("x"), p.get("z"), p.get("scale", 1)
            if (
                not all(type(v) in (int, float) and isfinite(v) and abs(v) <= 1e8 for v in (x, z, scale))
                or not 0.5 <= scale <= 2
            ):
                raise ValueError("种植坐标无效，大小须在 0.5–2 倍之间。")
            y = self.height(x, z)
            if y is None:
                raise ValueError("这个位置没有可种植的地形，请点选路面旁的地块。")
            clearance = max(0.35, _SPECIES[p["species"]][3] * scale * 0.6)
            if len(self.road.query(Point(x, z), predicate="dwithin", distance=clearance)):
                raise ValueError("树冠离路面太近，请将植物放到路肩以外。")
            _add(crowns, stems, x, y, z, p["species"], scale)
            instances.append({"species": p["species"], "scale": scale})
        replacements = {}
        for names, (canopy, stem, start, count) in self.groups.items():
            kept = [i for i in range(count) if i + start not in removed]
            replacements[names[0]] = _keep(canopy, kept, 22, 40)
            replacements[names[1]] = _keep(stem, kept, 8, 8)
        if adds:
            for part in (crowns, stems):
                replacements[part.name] = _combine(replacements.get(part.name), part.mesh())
        meshes = tuple(m for m in self.model.meshes if m.name not in replacements)
        model = replace(self.model, meshes=meshes + tuple(m for m in replacements.values() if m is not None))
        scene = {
            **self.metadata.get("scene", {}),
            "vegetation_count": len(instances),
            "plant_instances": instances,
            "mesh_faces": sum(len(m.triangles) for m in model.meshes),
        }
        if adds or removed:
            scene["plant_edit"] = {"added": len(adds), "removed": len(removed), "placement": "manual"}
        return model, {**self.metadata, "scene": scene}


class PlantEditorStore:
    def __init__(self):
        self.lock = Lock()
        self.key = self.cached = None

    def open(self, path):
        info = path.stat()
        key = (path, info.st_mtime_ns, info.st_size)
        with self.lock:
            if key != self.key:
                self.cached = PlantScene(*load_project(path))
                self.key = key
            return self.cached
