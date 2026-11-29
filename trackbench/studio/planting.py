"""Local planting on the actual track surface. Geometry is generated in metres."""

from dataclasses import replace
from math import isfinite
from threading import Lock

from shapely.geometry import Point, box
from shapely.strtree import STRtree

from ..backend.products import load_project
from ..backend.selection import metric_coverage
from ..backend.scenery import (
    AUTO_MESHES, LEAF_FAMILIES, MAX_FOREST_TREES, PHOTO_CROWN_BLOCK, SCATTER_ID_BASE, SPECIES, ForestLayout, ForestSite,
    GroundTriangles, Parts, add_tree, at_density, forest_capacity, forest_meshes, road_footprint,
    scatter_address, validate_scatter,
)
from ..geometry import Mesh
from ..ac_forest import specimen_template
from ..materials import MATERIALS, is_ground, is_road


_MANUAL = ("TW_PLANT_CROWNS", "TW_PLANT_STEMS")
_PHOTO_MANUAL = ("TW_PLANT_PHOTO_CROWNS", "TW_PLANT_PHOTO_STEMS")


def _palette(model=None):
    entries=[
        dict(id=s, name=data[0], color=data[1], height=data[2], radius=data[3], profile=data[4], atlas_cell=LEAF_FAMILIES[s])
        for s, data in SPECIES.items()
    ]
    forest=getattr(model,"local_assets",{}).get("forest",{})
    if forest:
        for entry in entries:
            tree=specimen_template(entry["id"],forest["templates"])
            entry.update(preview=tree.get("thumbnail"),source=forest["track"],model_name=tree["name"],
                         name=f'{entry["name"]} · {tree["name"]}')
    return entries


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


def _plant_view(site, source):
    return {**site.instance(), "x": site.x, "y": site.y, "z": site.z, "source": source}


def _plants(auto, manual, drafts):
    return ([_plant_view(p, "auto") for p in auto] + [_plant_view(p, "manual") for p in manual]
            + [{**_plant_view(p, "draft"), "add_index": i} for i, p in enumerate(drafts)])


def _outline(footprint):
    if footprint.is_empty:
        return []
    boundary = footprint.boundary.simplify(.35)
    lines = boundary.geoms if hasattr(boundary, "geoms") else (boundary,)
    return [[list(point) for point in line.coords] for line in lines if not line.is_empty]


class PlantScene:
    def __init__(self, model, metadata):
        self.model, self.metadata = model, metadata
        ground = [m for m in model.meshes if is_ground(m.material) and m.triangles]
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
        scene = metadata.get("scene", {})
        self.extent = metric_coverage(scene) if scene.get("coverage") or scene.get("polygon") else box(*bounds)
        self.seed = repr(tuple(scene.get("bounds") or [round(v, 6) for v in bounds]))
        self.road = road_footprint(m for m in model.meshes if is_road(m.material))
        self._forest = None
        self._banks = {}
        self._bank_lock = Lock()
        width, height = max(3, round(60 * (right - left) / span)), max(3, round(60 * (bottom - top) / span))
        samples = [
            self.height(left + (right - left) * i / (width - 1), top + (bottom - top) * j / (height - 1))
            for j in range(height)
            for i in range(width)
        ]
        self.groups = {}
        self.original = {AUTO_MESHES: [], _MANUAL: [], _PHOTO_MANUAL: []}
        self.ids = set()
        self.unknown_auto = False
        spec = scene.get("plant_instances", [])
        by_name = {m.name: m for m in model.meshes}
        for names in self.original:
            canopy, stem = (by_name.get(name) for name in names)
            block = PHOTO_CROWN_BLOCK if canopy and canopy.material == "leaf_cards" else (22,40)
            if not canopy and not stem:
                continue
            if not (
                canopy
                and stem
                and canopy.material in ("vegetation","leaf_cards")
                and stem.material == "bark"
                and _blocks(canopy, *block)
                and _blocks(stem, 8, 8)
                and len(canopy.positions) // block[0] == len(stem.positions) // 8
            ):
                if names != AUTO_MESHES:
                    raise ValueError("工程的手动植被网格格式无效。")
                self.unknown_auto = True
                continue
            count = len(stem.positions) // 8
            start = len(self.ids)
            for group_index in range(count):
                roots = stem.positions[group_index * 8 : group_index * 8 + 4]
                index = start + group_index
                record = (
                    spec[index]
                    if isinstance(spec, list) and index < len(spec) and isinstance(spec[index], dict)
                    else {}
                )
                ident = record.get("id", index)
                if type(ident) is not int or ident < 0 or ident in self.ids:
                    ident = index
                    while ident in self.ids:
                        ident += 1
                species = record.get("species")
                if not isinstance(species, str) or species not in SPECIES:
                    species = "broadleaf"
                scale = record.get("scale", 1)
                if type(scale) not in (int, float) or not .5 <= scale <= 2:
                    scale = 1
                self.ids.add(ident)
                self.original[names].append(ForestSite(
                    ident, sum(p[0] for p in roots) / 4, roots[0][1] + (.16 if names == AUTO_MESHES else .06),
                    sum(p[2] for p in roots) / 4, species, scale,
                ))
            self.groups[names] = (canopy, stem)
        self.next_manual = max((i for i in self.ids if i < SCATTER_ID_BASE), default=-1) + 1
        legacy_density = round(100 * len(self.original[AUTO_MESHES]) / forest_capacity(self.extent.area))
        if self.original[AUTO_MESHES]:
            legacy_density = max(1, min(100, legacy_density))
        self.scatter = {"density": scene.get("vegetation_density", legacy_density),
                        "distribution": scene.get("vegetation_distribution", "balanced")}
        self.manual = self.original[_MANUAL] + self.original[_PHOTO_MANUAL]
        self.plants = _plants(self.original[AUTO_MESHES], self.manual, ())
        self.view = {
            "bounds": bounds,
            "terrain": {"width": width, "height": height, "samples": samples,
                        "color": MATERIALS[max(ground, key=lambda m: len(m.triangles)).material][1] if ground else None},
            "roads": _outline(self.road),
            "plants": self.plants,
            "palette": _palette(model),
            "can_plant": bool(self.ground),
            "scatter": self.scatter,
        }

    def height(self, x, z):
        for mesh in self.ground:
            y = mesh.height(x, z)
            if y is not None:
                return y
        return None

    def _bank(self, distribution):
        if not self.ground:
            return ()
        with self._bank_lock:
            if distribution not in self._banks:
                if self._forest is None:
                    self._forest = ForestLayout(self.extent, self.road, self.seed)
                self._banks[distribution] = self._forest.sites(self.height, distribution)
            return self._banks[distribution]

    def _plan(self, changes):
        adds, removes = changes.get("add", []), changes.get("remove", [])
        if (
            not isinstance(adds, list)
            or not isinstance(removes, list)
            or len(adds) > 500
            or len(removes) > max(10000, len(self.ids) + MAX_FOREST_TREES)
        ):
            raise ValueError("每次可新增 500 株植物，删除项须来自本工程。")
        controls = changes.get("scatter")
        candidates = self.original[AUTO_MESHES]
        if "scatter" in changes:
            if not isinstance(controls, dict) or set(controls) != {"density", "distribution"}:
                raise ValueError("批量种植需要密度和分布方式。")
            density, distribution = controls["density"], controls["distribution"]
            validate_scatter(density, distribution)
            if self.unknown_auto:
                raise ValueError("当前工程的自动树网格无法识别，无法重铺。")
            if density and not self.ground:
                raise ValueError("批量种植需要工程内的地形网格。")
            candidates = at_density(self._bank(distribution), density) if density else ()
        for i in removes:
            if type(i) is int and i in self.ids:
                continue
            # An undo/slider change can refer to a tree in a temporarily hidden distribution.
            address = scatter_address(i) if controls and type(i) is int else None
            if not address or address[1] >= len(self._bank(address[0])):
                raise ValueError("待删除的植被编号无效。")
        removed = set(removes)
        auto = [p for p in candidates if p.id not in removed]
        manual = [p for p in self.manual if p.id not in removed]
        drafts = []
        for i, p in enumerate(adds):
            if (
                not isinstance(p, dict)
                or set(p) - {"x", "z", "species", "scale"}
                or not isinstance(p.get("species"), str)
                or p["species"] not in SPECIES
            ):
                raise ValueError("请选择素材库里的植物。")
            x, z, scale = p.get("x"), p.get("z"), p.get("scale", 1)
            if (
                not all(type(v) in (int, float) and abs(v) <= 1e8 and isfinite(v) for v in (x, z, scale))
                or not 0.5 <= scale <= 2
            ):
                raise ValueError("种植坐标无效，大小须在 0.5–2 倍之间。")
            y = self.height(x, z)
            if y is None:
                raise ValueError("这个位置没有可种植的地形，请点选路面旁的地块。")
            clearance = SPECIES[p["species"]][3] * scale * 1.13 + 1.3
            if not self.extent.covers(Point(x,z).buffer(clearance-1.3, quad_segs=4)):
                raise ValueError("树冠越过当前地形边界，请向选区内移动。")
            if not self.road.is_empty and self.road.dwithin(Point(x, z), clearance):
                raise ValueError("树冠离路面太近，请将植物放到路肩以外。")
            drafts.append(ForestSite(self.next_manual + i, x, y, z, p["species"], scale))
        if controls and auto and (manual or drafts):
            # Keep hand-placed specimens visible when a new stand lands on the same spot.
            hand = STRtree([Point(p.x, p.z).buffer(max(2.5, .8 * SPECIES[p.species][3] * p.scale + 1.5),
                                                   quad_segs=4) for p in (*manual, *drafts)])
            auto = [p for p in auto if not len(hand.query(Point(p.x, p.z), predicate="intersects"))]
        return controls, auto, manual, drafts

    def distribute(self, changes):
        controls, auto, manual, drafts = self._plan(changes)
        return {**self.view, "scatter": controls or self.scatter, "plants": _plants(auto, manual, drafts)}

    def edit(self, changes):
        controls, auto, manual, drafts = self._plan(changes)
        replacements = {}
        for names, (canopy, stem) in self.groups.items():
            if names == AUTO_MESHES and controls:
                continue
            keep_ids = {p.id for p in (auto if names == AUTO_MESHES else manual)}
            kept = [i for i, p in enumerate(self.original[names]) if p.id in keep_ids]
            block = PHOTO_CROWN_BLOCK if canopy.material == "leaf_cards" else (22,40)
            replacements[names[0]] = _keep(canopy, kept, *block)
            replacements[names[1]] = _keep(stem, kept, 8, 8)
        if controls:
            replacements.update(dict.fromkeys(AUTO_MESHES))
            replacements.update((m.name, m) for m in forest_meshes(auto))
        if drafts:
            crowns, stems = Parts(_PHOTO_MANUAL[0], "leaf_cards"), Parts(_PHOTO_MANUAL[1], "bark")
            for p in drafts:
                add_tree(crowns, stems, p.x, p.y, p.z, p.species, p.scale)
            for part in (crowns, stems):
                replacements[part.name] = _combine(replacements.get(part.name), part.mesh())
        meshes = [replacements.pop(m.name, m) for m in self.model.meshes]
        meshes.extend(replacements.values())
        model = replace(self.model, meshes=tuple(m for m in meshes if m is not None))
        instances = [p.instance() for group in (auto, manual, drafts) for p in group]
        if "forest" in model.local_assets:
            forest={**model.local_assets["forest"],"species":[p["species"] for p in instances]}
            model=replace(model,local_assets={**model.local_assets,"forest":forest})
        scene = {
            **self.metadata.get("scene", {}),
            "vegetation_count": len(instances),
            "plant_instances": instances,
            "mesh_faces": sum(len(m.triangles) for m in model.meshes),
        }
        if controls:
            scene.update(vegetation_density=controls["density"], vegetation_distribution=controls["distribution"])
        if controls or drafts or changes.get("remove"):
            scene["plant_edit"] = {"added": len(drafts), "removed": len(set(changes.get("remove", ()))),
                                   "placement": "scatter" if controls else "manual",
                                   "automatic_count": len(auto), "manual_count": len(manual) + len(drafts)}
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
