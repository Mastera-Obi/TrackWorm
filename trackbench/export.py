"""Portable scene export and installable Assetto Corsa practice packages."""

import bisect
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import unicodedata
import zipfile
from pathlib import Path

from .backend.progress import checkpoint, section, update
from .cartography import drive_mode, render_maps
from .kn5 import surface_png, write_kn5
from .materials import MATERIALS, PHYSICS, has_surface_normal, is_road, shader_settings


def _track_id(name, explicit):
    if explicit is None:
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        slug = re.sub("[^a-z0-9]+", "_", ascii_name.lower()).strip("_")
        suffix = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
        return "tw_" + (slug[:42].strip("_") or "track") + "_" + suffix
    if not isinstance(explicit, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", explicit):
        raise ValueError("Track ID must be 1–64 lowercase ASCII letters, digits, hyphens or underscores")
    if explicit in {"con", "prn", "aux", "nul"} or re.fullmatch(r"(com|lpt)[0-9]", explicit):
        raise ValueError("Reserved Windows track ID")
    return explicit


@contextlib.contextmanager
def _staged_path(destination, suffix):
    target = Path(destination)
    if target.suffix.lower() != suffix:
        raise ValueError(f"Expected a {suffix} destination")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".tw-", suffix=".tmp", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        yield staged
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)


def _station(track, distance, across=0.0, lift=0.0):
    """World transform, +Z in the travel direction, +Y normal to the grade."""
    s = min(max(distance, 0.0), track.length)
    i = min(len(track.centerline) - 2, max(0, bisect.bisect_right(track.distances, s) - 1))
    a, b = track.centerline[i:i+2]
    dx, dy, dz = (b[k] - a[k] for k in range(3))
    flat, length = math.hypot(dx, dz), math.dist(a, b)
    interval = track.distances[i + 1] - track.distances[i]
    if min(flat, length, interval) < 1e-7:
        raise ValueError("Spawn or timing marker falls on a zero-length or vertical segment")
    u = (s - track.distances[i]) / interval
    fx, fy, fz = dx / length, dy / length, dz / length
    # In AC's +Z-forward transform the local X basis points to the driver's left.
    lx, lz = dz / flat, -dx / flat
    up = (fy * lz, fz * lx - fx * lz, -fy * lx)
    pos = (a[0] + u*dx - lx*across, a[1] + u*dy + lift, a[2] + u*dz - lz*across)
    return (lx, 0, lz, 0, *up, 0, fx, fy, fz, 0, *pos, 1)


def _markers(track, scene=None):
    if (len(track.centerline) < 2 or len(track.distances) != len(track.centerline)
            or not math.isfinite(track.length) or track.length <= 0
            or not math.isfinite(track.width) or track.width <= 0):
        raise ValueError("Export needs a positive track length and width and a sampled route")
    lead = min(18.0, track.length * 0.12)
    spacing = min(6.0, lead * 0.4)
    markers = {
        "AC_PIT_0": _station(track, lead - 2 * spacing, min(1.4, track.width * 0.15), 0.45),
        "AC_START_0": _station(track, lead - spacing, 0.0, 0.45),
        "AC_HOTLAP_START_0": _station(track, lead - 1.5 * spacing, 0.0, 0.45),
    }
    end = track.length - min(5.0, track.length * 0.04)
    if track.closed:
        stations = [(f"AC_TIME_{i}", (lead + i * track.length / 3) % track.length) for i in range(3)]
    else:
        stations = [("AC_AB_START", lead), ("AC_AB_FINISH", end)]
    for name, s in stations:
        half = track.width / 2 + 1.0
        markers[name + "_L"] = _station(track, s, -half, 0.25)
        markers[name + "_R"] = _station(track, s, half, 0.25)
    for kind,record in (scene or {}).get("layout_points",{}).items():
        target={"pit":"AC_PIT_0","start":"AC_START_0","hotspot":"TRACKWORM_HOTSPOT_0"}.get(kind)
        if not target:
            continue
        mat=record.get("matrix") if isinstance(record,dict) else None
        if not isinstance(mat,(list,tuple)) or len(mat)!=16 or not all(type(v) in (int,float) and math.isfinite(v) for v in mat):
            raise ValueError("工程点位缺少有效的三维坐标。")
        matrix=list(mat)
        # The direction of a selected map road may differ from the driven layout.
        if kind != "hotspot":
            x,z=matrix[12],matrix[14]
            near=min(range(len(track.centerline)-1),key=lambda i:(track.centerline[i][0]-x)**2+(track.centerline[i][2]-z)**2)
            a,b=track.centerline[near:near+2]
            if matrix[8]*(b[0]-a[0])+matrix[10]*(b[2]-a[2])<0:
                for j in (0,1,2,8,9,10):
                    matrix[j] = -matrix[j]
        markers[target]=matrix
    if (scene or {}).get("session_type")=="practice":
        markers={k:v for k,v in markers.items() if not k.startswith(("AC_AB_","AC_TIME_"))}
    return markers


def _surfaces(meshes):
    records = []
    used = {mesh.material for mesh in meshes if mesh.triangles}
    keys = set()
    for material, (key, friction, dirt, valid) in PHYSICS.items():
        if material not in used or key in keys:
            continue
        keys.add(key)
        values = {
            "KEY": key, "FRICTION": friction, "DAMPING": 0, "WAV": "", "WAV_PITCH": 0,
            "FF_EFFECT": "NULL", "DIRT_ADDITIVE": dirt,
            "BLACK_FLAG_TIME": 0, "IS_VALID_TRACK": valid, "SIN_HEIGHT": 0, "SIN_LENGTH": 0,
            "IS_PITLANE": 0, "VIBRATION_GAIN": 0, "VIBRATION_LENGTH": 0,
        }
        records.append(f"[SURFACE_{len(records)}]\n" + "\n".join(f"{k}={v}" for k,v in values.items()))
    return "\n\n".join(records) + "\n"


def _ui_information(track, metadata, artwork):
    scene = (metadata or {}).get("scene", {})
    mode = drive_mode(scene)
    area = mode in ("free_roam", "area_with_route")
    name = ("全路网 · " if area else "") + track.name
    description = {"free_roam":"自由漫游，可驾驶整个所选区域的路网。",
                   "area_with_route":"从 A 点沿选定路线前往 B 点，沿途可进入支路。",
                   "manual":"按指定途经点生成的 A/B 路线。"}.get(mode,"A/B 赛道练习。")
    metres = scene.get("network_length_m", track.length) if mode == "free_roam" else track.length
    ui = {"name": name, "description": description, "author": "TrackWorm",
          "tags": ["freeroam" if area else "circuit" if track.closed else "point-to-point", "practice"],
          "length": str(round(metres)), "width": f"{track.width:g}", "pitboxes": "1"}
    if not track.closed and mode != "free_roam":
        ui["run"] = "point-to-point"
    session=scene.get("session_type","auto")
    if session=="practice":
        ui.pop("run",None)
        ui["description"] += " 自由练习。"
    elif session=="timed":
        ui["tags"].append("timed")
        ui["description"] += " 启用计时门。"
    hotspot=scene.get("layout_points",{}).get("hotspot")
    if hotspot:
        lat,lon=hotspot["wgs84"]
        ui["description"] += f" 地图热点 {lat:.6f}, {lon:.6f}。"
    return {"ui_track.json": json.dumps(ui, ensure_ascii=False, indent=2) + "\n",
            "outline.png": artwork["outline"], "preview.png": artwork["poster"]}


def _models_ini(*files):
    return "\n".join(f"[MODEL_{i}]\nFILE={file}\nPOSITION=0,0,0\nROTATION=0,0,0\n"
                     for i, file in enumerate(files))


def _copy_into_archive(source, destination, progress):
    if progress is None:
        shutil.copyfileobj(source, destination)
        return
    total = source.seek(0, os.SEEK_END)
    source.seek(0)
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        destination.write(chunk)
        update(progress, 100 * source.tell() / total, "正在压缩 AC 赛道包")


def export_ac(track, destination, track_id=None, *, layouts=None, progress=None, metadata=None, artwork=None):
    """Build an installable practice ZIP. Layouts may share one scene with separate markers."""
    content_id = _track_id(track.name, track_id)
    root = f"content/tracks/{content_id}/"
    scene_name = f"{content_id}.kn5"
    entries = {}
    layout_markers = {}
    update(progress, 0, "正在准备 AC 场景布局")
    if layouts:
        if set(layouts) != {"outbound", "return"}:
            raise ValueError("Round-trip export needs outbound and return layouts")
        markers = {}
        for key, layout in layouts.items():
            marker_file = f"markers_{key}.kn5"
            layout_markers[marker_file] = _markers(layout,(metadata or {}).get("scene"))
            entries[f"models_{key}.ini"] = _models_ini(scene_name, marker_file)
            entries[f"{key}/data/surfaces.ini"] = _surfaces(track.meshes)
            atlas = artwork if key == "outbound" and artwork else render_maps(layout, metadata, progress=progress)
            info = _ui_information(layout, metadata, atlas)
            entries[f"{key}/map.png"] = atlas["minimap"]
            entries[f"{key}/data/map.ini"] = atlas["map_ini"]
            entries.update({f"ui/{key}/{name}": data for name, data in info.items()})
    else:
        markers = _markers(track,(metadata or {}).get("scene"))
        atlas = artwork or render_maps(track, metadata, progress=progress)
        entries = {"models.ini": _models_ini(scene_name), "data/surfaces.ini": _surfaces(track.meshes),
                   "map.png": atlas["minimap"], "data/map.ini": atlas["map_ini"],
                   **{f"ui/{name}": data for name, data in _ui_information(track, metadata, atlas).items()}}
    with _staged_path(destination, ".zip") as stage:
        with tempfile.SpooledTemporaryFile(max_size=8*1024*1024) as model:
            stats = write_kn5(track, markers, model, progress=section(progress, 7, 88))
            model.seek(0)
            with zipfile.ZipFile(stage, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5) as package:
                with package.open(root + scene_name, "w", force_zip64=True) as entry:
                    _copy_into_archive(model, entry, section(progress, 88, 97))
                for name, transforms in layout_markers.items():
                    checkpoint(progress)
                    model.seek(0)
                    model.truncate()
                    write_kn5(track, transforms, model, geometry=False)
                    model.seek(0)
                    with package.open(root + name, "w", force_zip64=True) as entry:
                        shutil.copyfileobj(model, entry)
                for name, data in entries.items():
                    info = zipfile.ZipInfo(root + name)
                    package.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=5)
        checkpoint(progress)
    if layout_markers:
        stats["markers"] = sum(map(len, layout_markers.values()))
        stats["layouts"] = list(layouts)
    update(progress, 100, "AC 赛道包已写出")
    return {"path": str(Path(destination).resolve()), "track_id": content_id, **stats}


def export_obj(track, destination, *, progress=None, material_library=None):
    """Write diffuse, relief and editable normals; keep RGB in standalone geometry."""
    destination = Path(destination)
    from .ac_forest import render_meshes
    from .local_materials import alpha_for, normal_for, overrides, shader_for, texture_png
    meshes=render_meshes(track,progress)
    materials = list(dict.fromkeys(m.material for m in meshes if len(m.triangles)))
    if material_library is None:
        material_library = any(is_road(key) or key.startswith("ground_") for key in materials)
    library = destination.with_suffix(".mtl")
    textures = {key: destination.with_suffix(f".{key}.png") for key in materials} if material_library else {}
    companions = [library.name] if material_library else []
    offset, triangles = 1, 0
    with _staged_path(destination, ".obj") as stage:
        with stage.open("w", encoding="utf-8", newline="\n") as f:
            f.write("# TrackWorm | metres | X east, Y up, Z south\n")
            if material_library:
                f.write(f"mtllib {library.name}\n")
            for i, mesh in enumerate(meshes):
                update(progress, 100 * i / len(meshes), f"正在写出 OBJ 网格 {i + 1}/{len(meshes)}")
                if not len(mesh.triangles):
                    continue
                name = re.sub(r"[^a-zA-Z0-9_-]", "_", mesh.name) or "mesh"
                f.write(f"o {i:03}_{name}\n")
                if material_library:
                    f.write(f"usemtl {mesh.material}\n")
                colors = "1 1 1" if material_library and mesh.material in overrides(track) else " ".join(f"{byte/255:.4f}" for byte in MATERIALS[mesh.material][1])
                for row, (x, y, z) in enumerate(mesh.positions):
                    if row % 2048 == 0:
                        checkpoint(progress)
                    f.write(f"v {x:.6f} {y:.6f} {z:.6f} {colors}\n")
                for row, (u, v) in enumerate(mesh.uvs):
                    if row % 2048 == 0:
                        checkpoint(progress)
                    f.write(f"vt {u:.6f} {v:.6f}\n")
                for row, (x, y, z) in enumerate(mesh.normals):
                    if row % 2048 == 0:
                        checkpoint(progress)
                    f.write(f"vn {x:.6f} {y:.6f} {z:.6f}\n")
                for row, triangle in enumerate(mesh.triangles):
                    if row % 4096 == 0:
                        checkpoint(progress)
                    corners = [j + offset for j in triangle]
                    f.write("f " + " ".join(f"{j}/{j}/{j}" for j in corners) + "\n")
                triangles += len(mesh.triangles)
                offset += len(mesh.positions)
            checkpoint(progress)
        blocks = []
        for key, target in textures.items():
            _, lighting = shader_for(track,key)
            spec = lighting["ksSpecular"]
            block = (f"newmtl {key}\nKd 1 1 1\nKs {spec:.4f} {spec:.4f} {spec:.4f}\n"
                     f"Ns {lighting['ksSpecularEXP']:.1f}\nillum 2\nmap_Kd {target.name}\n")
            with _staged_path(target, ".png") as texture:
                texture.write_bytes(texture_png(track,key))
            companions.append(target.name)
            if alpha_for(track,key):
                opacity = destination.with_suffix(f".{key}_opacity.png")
                with _staged_path(opacity, ".png") as staged_texture:
                    staged_texture.write_bytes(texture_png(track,key, "opacity"))
                companions.append(opacity.name)
                block += f"map_d {opacity.name}\n"
            if normal_for(track,key):
                normal = destination.with_suffix(f".{key}_nm.png")
                with _staged_path(normal,".png") as staged_texture:
                    staged_texture.write_bytes(texture_png(track,key,"normal_gl"))
                companions.append(normal.name)
                block += f"norm {normal.name}\n"
            if is_road(key):
                relief = destination.with_suffix(f".{key}_bump.png")
                with _staged_path(relief, ".png") as staged_texture:
                    staged_texture.write_bytes(texture_png(track,key,"height"))
                companions.append(relief.name)
                block += f"map_Bump -bm 0.004 {relief.name}\n"
            blocks.append(block)
        if material_library:
            with _staged_path(library, ".mtl") as staged_library:
                staged_library.write_text("\n".join(blocks), encoding="utf-8", newline="\n")
    update(progress, 100, "OBJ 模型已写出")
    return {"path": str(destination.resolve()), "triangles": triangles, "vertices": offset-1,
            "companions": companions}
