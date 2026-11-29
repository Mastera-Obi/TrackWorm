"""Portable scene export and installable Assetto Corsa practice packages."""

import bisect
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import struct
import tempfile
import unicodedata
import zipfile
import zlib
from pathlib import Path

from .backend.progress import checkpoint, section, update
from .kn5 import surface_png, write_kn5
from .materials import MATERIALS, PHYSICS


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


def _markers(track):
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
    return markers


def _surfaces(meshes):
    records = []
    used = {mesh.material for mesh in meshes if mesh.triangles}
    for material, (key, friction, dirt, valid) in PHYSICS.items():
        if material not in used:
            continue
        values = {
            "KEY": key, "FRICTION": friction, "DAMPING": 0, "WAV": "", "WAV_PITCH": 0,
            "FF_EFFECT": "NULL", "DIRT_ADDITIVE": dirt,
            "BLACK_FLAG_TIME": 0, "IS_VALID_TRACK": valid, "SIN_HEIGHT": 0, "SIN_LENGTH": 0,
            "IS_PITLANE": 0, "VIBRATION_GAIN": 0, "VIBRATION_LENGTH": 0,
        }
        records.append(f"[SURFACE_{len(records)}]\n" + "\n".join(f"{k}={v}" for k,v in values.items()))
    return "\n\n".join(records) + "\n"


def _map_image(track, preview, progress=None):
    """Render the route for the launcher without an image library or downloaded assets."""
    width, height = (640, 360) if preview else (256, 256)
    bg = bytes((29, 41, 45, 255) if preview else (0, 0, 0, 0))
    pixels = bytearray(bg * (width * height))
    xmin = min(p[0] for p in track.centerline)
    xmax = max(p[0] for p in track.centerline)
    zmin = min(p[2] for p in track.centerline)
    zmax = max(p[2] for p in track.centerline)
    scale = min(width * 0.84 / max(xmax-xmin, 0.001), height * 0.81 / max(zmax-zmin, 0.001))
    def screen(p):
        return (round(width/2 + (p[0] - (xmin+xmax)/2)*scale),
                round(height/2 + (p[2] - (zmin+zmax)/2)*scale))
    def dot(x, y, radius, color):
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                if dx*dx + dy*dy <= radius*radius and 0 <= x+dx < width and 0 <= y+dy < height:
                    at = ((y+dy)*width + x+dx)*4
                    pixels[at:at+4] = color
    route = bytes((210, 232, 225, 255) if preview else (255, 255, 255, 255))
    last = screen(track.centerline[0])
    dot(*last, 2, route)
    for index, point in enumerate(track.centerline[1:]):
        if index % 256 == 0:
            checkpoint(progress)
        new = screen(point)
        dx, dy = new[0]-last[0], new[1]-last[1]
        steps = max(abs(dx), abs(dy))
        for k in range(1, steps+1):
            dot(last[0]+round(dx*k/steps), last[1]+round(dy*k/steps), 2, route)
        last = new
    if preview:
        dot(*screen(track.centerline[0]), 5, bytes((244, 177, 71, 255)))
    def block(key, data):
        return struct.pack(">I", len(data)) + key + data + struct.pack(">I", zlib.crc32(key + data))
    stride = width*4
    image = b"".join(b"\0" + pixels[y:y+stride] for y in range(0, len(pixels), stride))
    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">2I5B", width,height,8,6,0,0,0)) +
            block(b"IDAT", zlib.compress(image, 7)) + block(b"IEND", b""))


def _ui_information(track, progress=None):
    ui = {"name": track.name, "description": "Procedurally generated practice route.",
          "tags": ["circuit" if track.closed else "point-to-point", "practice"],
          "length": str(round(track.length)), "width": f"{track.width:g}", "pitboxes": "1"}
    if not track.closed:
        ui["run"] = "point-to-point"
    return {
        "ui_track.json": json.dumps(ui, ensure_ascii=False, indent=2) + "\n",
        "outline.png": _map_image(track, False, progress), "preview.png": _map_image(track, True, progress),
    }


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


def export_ac(track, destination, track_id=None, *, layouts=None, progress=None):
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
            layout_markers[marker_file] = _markers(layout)
            entries[f"models_{key}.ini"] = _models_ini(scene_name, marker_file)
            entries[f"{key}/data/surfaces.ini"] = _surfaces(track.meshes)
            info = _ui_information(layout, progress)
            entries[f"{key}/map.png"] = info["outline.png"]
            entries.update({f"ui/{key}/{name}": data for name, data in info.items()})
    else:
        markers = _markers(track)
        entries = {"models.ini": _models_ini(scene_name), "data/surfaces.ini": _surfaces(track.meshes),
                   **{f"ui/{name}": data for name, data in _ui_information(track, progress).items()}}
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
    """Write standard diffuse materials and keep per-vertex RGB in the standalone OBJ."""
    destination = Path(destination)
    materials = list(dict.fromkeys(m.material for m in track.meshes if m.triangles))
    if material_library is None:
        material_library = any(key.startswith(("road_","ground_")) for key in materials)
    library = destination.with_suffix(".mtl")
    textures = {key: destination.with_suffix(f".{key}.png") for key in materials} if material_library else {}
    offset, triangles = 1, 0
    with _staged_path(destination, ".obj") as stage:
        with stage.open("w", encoding="utf-8", newline="\n") as f:
            f.write("# Track Workbench | metres | X east, Y up, Z south\n")
            if material_library:
                f.write(f"mtllib {library.name}\n")
            for i, mesh in enumerate(track.meshes):
                update(progress, 100 * i / len(track.meshes), f"正在写出 OBJ 网格 {i + 1}/{len(track.meshes)}")
                if not len(mesh.triangles):
                    continue
                name = re.sub(r"[^a-zA-Z0-9_-]", "_", mesh.name) or "mesh"
                f.write(f"o {i:03}_{name}\n")
                if material_library:
                    f.write(f"usemtl {mesh.material}\n")
                colors = " ".join(f"{byte/255:.4f}" for byte in MATERIALS[mesh.material][1])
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
            color = " ".join(f"{channel/255:.5f}" for channel in MATERIALS[key][1])
            blocks.append(f"newmtl {key}\nKd {color}\nmap_Kd {target.name}\n")
            with _staged_path(target, ".png") as texture:
                texture.write_bytes(surface_png(key))
        if material_library:
            with _staged_path(library, ".mtl") as staged_library:
                staged_library.write_text("\n".join(blocks), encoding="utf-8", newline="\n")
    update(progress, 100, "OBJ 模型已写出")
    return {"path": str(destination.resolve()), "triangles": triangles, "vertices": offset-1,
            "companions": [library.name, *(path.name for path in textures.values())] if material_library else []}
