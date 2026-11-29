"""Portable projects and independent Assetto Corsa and editor outputs."""

from __future__ import annotations

from dataclasses import fields, replace
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import tempfile
from threading import Lock
import zipfile

from ..export import _staged_path, _track_id, export_ac, export_obj
from ..geometry import Mesh, TrackModel
from ..materials import MATERIALS, PHOTO_CREDITS, is_road
from .fbx import export_fbx
from .progress import checkpoint, section, update


FORMATS = ("project", "ac", "obj", "fbx")
PROJECT_FORMAT = "trackbench-project"
PROJECT_VERSION = 1
_MODEL_ENTRY = "model.json"
_METADATA_ENTRY = "metadata.json"
_MANIFEST_ENTRY = "manifest.json"
_ENTRY_LIMITS = {
    _MODEL_ENTRY: 256 * 1024 * 1024,
    _METADATA_ENTRY: 32 * 1024 * 1024,
    _MANIFEST_ENTRY: 64 * 1024,
}
_PUBLISH_LOCK = Lock()


def _json_bytes(value, *, pretty=False):
    try:
        text = json.dumps(
            value, ensure_ascii=False, sort_keys=True, allow_nan=False,
            indent=2 if pretty else None, separators=None if pretty else (",", ":"),
        )
        return (text + "\n").encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Project data must be valid UTF-8 JSON") from exc


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _finite(value):
    if type(value) not in (int, float):
        raise ValueError("Expected a numeric coordinate, distance or width")
    try:
        if math.isfinite(value):
            return value
    except OverflowError:
        pass
    raise ValueError("Expected a finite project number")


def _nonstandard_constant(value):
    raise ValueError(f"Unsupported JSON number {value}")


def _read_json(data, entry):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields,
                          parse_float=lambda value: _finite(float(value)),
                          parse_constant=_nonstandard_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid project JSON in {entry}: {exc}") from exc


def _record(value, names):
    expected = set(names)
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"Expected project fields {', '.join(sorted(expected))}")
    return value


def _text(value, label):
    if not isinstance(value, str) or "\0" in value or not value.strip():
        raise ValueError(f"{label} must be a non-empty string without a null character")
    return value


def _sequence(value, label):
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be an array")
    return value


def _vectors(values, size, label, progress=None):
    result = []
    for index, values_at_vertex in enumerate(_sequence(values, label)):
        if index % 2048 == 0:
            checkpoint(progress)
        values_at_vertex = _sequence(values_at_vertex, label)
        if len(values_at_vertex) != size:
            raise ValueError(f"Each {label} entry must contain {size} values")
        for value in values_at_vertex:
            _finite(value)
        result.append(tuple(values_at_vertex))
    return tuple(result)


def _triangles(values, vertex_count, progress=None):
    result = []
    for face, triangle in enumerate(_sequence(values, "triangle")):
        if face % 4096 == 0:
            checkpoint(progress)
        triangle = _sequence(triangle, "triangle")
        if (len(triangle) != 3
                or any(type(index) is not int or not 0 <= index < vertex_count for index in triangle)
                or len(set(triangle)) != 3):
            raise ValueError("Invalid triangle vertex references")
        result.append(tuple(triangle))
    return tuple(result)


def _mesh_record(mesh):
    return {field.name: getattr(mesh, field.name) for field in fields(Mesh)}


def _model_record(model):
    result = {field.name: getattr(model, field.name) for field in fields(TrackModel)}
    result["meshes"] = [_mesh_record(mesh) for mesh in model.meshes]
    return result


def _read_mesh(record, progress=None):
    mesh = _record(record, (field.name for field in fields(Mesh)))
    name = _text(mesh["name"], "Mesh name")
    material = _text(mesh["material"], "Mesh material")
    if material not in MATERIALS:
        raise ValueError(f"Unknown mesh material {material!r}")
    positions = _vectors(mesh["positions"], 3, "position", progress)
    normals = _vectors(mesh["normals"], 3, "normal", progress)
    uvs = _vectors(mesh["uvs"], 2, "UV", progress)
    if len(positions) != len(normals) or len(positions) != len(uvs):
        raise ValueError("Mesh normals and UVs must match the vertex count")
    return Mesh(name, material, positions, _triangles(mesh["triangles"], len(positions), progress), normals, uvs)


def _read_route(record):
    width = _finite(record["width"])
    centerline = _vectors(record["centerline"], 3, "centerline")
    distances = tuple(_finite(entry) for entry in _sequence(record["distances"], "distance"))
    if width < 0 or not distances or distances[0] != 0:
        raise ValueError("Project width cannot be negative, and distances must start at zero")
    if centerline:
        if len(centerline) < 2 or len(centerline) != len(distances) or width <= 0:
            raise ValueError("A route requires a positive width and at least two points with distances")
        if any(end <= start for start, end in zip(distances, distances[1:])):
            raise ValueError("Route distances must strictly increase")
        if any((start[0], start[2]) == (end[0], end[2]) for start, end in zip(centerline, centerline[1:])):
            raise ValueError("Each route segment must cover a horizontal distance")
    elif distances != (0,):
        raise ValueError("A terrain-only project requires one zero station")
    return width, centerline, distances


def _read_model(record, progress=None):
    if isinstance(record,dict) and "local_assets" not in record:
        record={**record,"local_assets":{}}
    model = _record(record, (field.name for field in fields(TrackModel)))
    name = _text(model["name"], "Project name")
    # A source label may be empty for a mesh built from a user's own data.
    source, elevation_source = model["source"], model["elevation_source"]
    if any(not isinstance(label, str) or "\0" in label for label in (source, elevation_source)):
        raise ValueError("Source and elevation source must be strings without null characters")
    closed = model["closed"]
    if type(closed) is not bool:
        raise ValueError("Project closed flag must be a boolean")
    width, centerline, distances = _read_route(model)
    if not centerline and closed:
        raise ValueError("A terrain-only project requires open geometry")
    records = _sequence(model["meshes"], "mesh")
    meshes = []
    for index, mesh in enumerate(records):
        update(progress, 100 * index / len(records), f"正在核对网格 {index + 1}/{len(records)}")
        meshes.append(_read_mesh(mesh, progress))
    if not any(mesh.triangles for mesh in meshes):
        raise ValueError("A project requires at least one triangular mesh")
    from ..local_materials import validate_local_assets
    assets=validate_local_assets(model["local_assets"])
    return TrackModel(name, source, closed, width, centerline, distances, tuple(meshes), elevation_source, assets)


def _drive_layouts(model, metadata):
    if "drive_layouts" not in metadata:
        return None
    records = _record(metadata["drive_layouts"], ("outbound", "return"))
    layouts = {}
    for key, suffix in (("outbound", "A → B"), ("return", "B → A")):
        width, center, metres = _read_route(_record(records[key], ("width", "centerline", "distances")))
        if not center:
            raise ValueError("A driving layout requires a centerline")
        layouts[key] = replace(model, name=f"{model.name} · {suffix}", width=width, closed=False,
                               centerline=center, distances=metres)
    return layouts


def _metadata_object(value):
    if not isinstance(value, dict):
        raise ValueError("Source metadata must be a JSON object")
    return value


def _check_size(entry, size):
    if size > _ENTRY_LIMITS[entry]:
        raise ValueError(f"Project entry {entry} exceeds its size limit")


def _zip_write(package, name, payload):
    info = zipfile.ZipInfo(name)
    info.external_attr = 0o644 << 16
    package.writestr(info, payload, compress_type=zipfile.ZIP_DEFLATED, compresslevel=5)


def _save_project(model_record, metadata_data, destination, progress=None):
    update(progress, 0, "正在写出工程网格")
    entries = {_MODEL_ENTRY: _json_bytes(model_record), _METADATA_ENTRY: metadata_data}
    for name, data in entries.items():
        _check_size(name, len(data))
    manifest = {
        "format": PROJECT_FORMAT,
        "version": PROJECT_VERSION,
        "entries": {
            name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in entries.items()
        },
    }
    destination = Path(destination)
    if destination.suffix.lower() not in (".twproj", ".zip"):
        raise ValueError("Expected a .twproj or .zip project destination")
    with _staged_path(destination, destination.suffix.lower()) as staged:
        with zipfile.ZipFile(staged, "w") as package:
            _zip_write(package, _MANIFEST_ENTRY, _json_bytes(manifest, pretty=True))
            for name, data in entries.items():
                if progress is None or name != _MODEL_ENTRY:
                    _zip_write(package, name, data)
                    continue
                size = len(data)
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                info._compresslevel = 5
                with package.open(info, "w") as output:
                    for index in range(0, size, 1024 * 1024):
                        update(progress, 35 + 60 * index / size, "正在压缩工程网格")
                        output.write(memoryview(data)[index:index + 1024 * 1024])
        checkpoint(progress)
    update(progress, 100, "独立工程已写出")
    return {"path": str(destination.resolve()), "version": PROJECT_VERSION}


def write_project(model: TrackModel, metadata: dict, destination: Path) -> dict:
    """Write a complete geometry snapshot with a versioned, checksum-verified manifest."""
    model_record = _model_record(model)
    _read_model(model_record)
    return _save_project(model_record, _json_bytes(_metadata_object(metadata), pretty=True), destination)


def load_project(path: Path, *, progress=None) -> tuple[TrackModel, dict]:
    """Validate and read a project ZIP entirely in memory without extracting files."""
    try:
        with zipfile.ZipFile(path) as package:
            info = package.infolist()
            expected = set(_ENTRY_LIMITS)
            if len(info) != len(expected) or {entry.filename for entry in info} != expected:
                raise ValueError("Unexpected, duplicate or missing project ZIP entries")
            for entry in info:
                if entry.orig_filename != entry.filename or stat.S_ISLNK(entry.external_attr >> 16):
                    raise ValueError(f"Unsupported file reference in project entry {entry.filename}")
                if entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError(f"Unsupported encoding for project entry {entry.filename}")
                _check_size(entry.filename, entry.file_size)
            manifest = _record(
                _read_json(package.read(_MANIFEST_ENTRY), _MANIFEST_ENTRY), ("format", "version", "entries")
            )
            if (manifest["format"] != PROJECT_FORMAT or type(manifest["version"]) is not int
                    or manifest["version"] != PROJECT_VERSION):
                raise ValueError("Unsupported project format or version")
            entries = _record(manifest["entries"], (_MODEL_ENTRY, _METADATA_ENTRY))

            def read_entry(name):
                digest = _record(entries[name], ("size", "sha256"))
                if progress is not None and name == _MODEL_ENTRY:
                    data = bytearray()
                    total = package.getinfo(name).file_size
                    with package.open(name) as source:
                        for block in iter(lambda: source.read(1024 * 1024), b""):
                            data.extend(block)
                            update(progress, 56 * len(data) / max(1, total), "正在解压工程网格")
                    update(progress, 59, "正在解析工程网格")
                else:
                    data = package.read(name)
                if (type(digest["size"]) is not int or digest["size"] != len(data)
                        or digest["sha256"] != hashlib.sha256(data).hexdigest()):
                    raise ValueError(f"Project checksum mismatch in {name}")
                return _read_json(data, name)

            model = _read_model(read_entry(_MODEL_ENTRY), section(progress, 60, 92))
            metadata = _metadata_object(read_entry(_METADATA_ENTRY))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid project ZIP: {exc}") from exc
    update(progress, 100, "已读取独立工程")
    return model, metadata


def _provider_credits(record):
    if isinstance(record, dict):
        for key in sorted(record):
            value = record[key]
            if key in {"attribution", "attribution_url", "data_sources_url", "license_url"}:
                items = (value,) if isinstance(value, str) else value
                if isinstance(items, (tuple, list)):
                    yield from (item for item in items if isinstance(item, str) and item.strip())
            yield from _provider_credits(value)
    elif isinstance(record, (tuple, list)):
        for value in record:
            yield from _provider_credits(value)


def _attribution(model, metadata):
    lines = [model.name]
    lines.extend(label for label in (model.source, model.elevation_source) if label)
    lines.extend(_provider_credits(metadata))
    assets=getattr(model,"local_assets",{})
    overrides=assets.get("materials",{})
    for material in dict.fromkeys(mesh.material for mesh in model.meshes):
        if assets.get("forest") and material in ("leaf_cards","vegetation","bark"):continue
        if material not in overrides:
            lines.extend(PHOTO_CREDITS.get(material, ()))
    lines.extend(rec["source"] for rec in overrides.values() if rec.get("source"))
    return "\n".join(dict.fromkeys(lines)) + "\n\nSee DATA_SOURCES.json or the .sources.json sidecar.\n"


def _publish(staged_files, directory):
    """Publish an export batch only after every requested file has been written."""
    with _PUBLISH_LOCK:
        targets = {directory / file.name: file for file in staged_files}
        for target in targets:
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise ValueError(f"Cannot replace output path {target}")
        recovery = None
        backups = {}
        published = []
        restore_failed = False
        try:
            existing = [target for target in targets if target.exists()]
            if existing:
                recovery = Path(tempfile.mkdtemp(prefix=".trackbench-previous-", dir=directory))
                for target in existing:
                    backup = recovery / target.name
                    try:
                        os.link(target, backup)
                    except OSError:
                        shutil.copy2(target, backup)
                    backups[target] = backup
            for target, file in targets.items():
                os.replace(file, target)
                published.append(target)
        except OSError as exc:
            for target in reversed(published):
                try:
                    if target in backups:
                        os.replace(backups[target], target)
                    else:
                        target.unlink(missing_ok=True)
                except OSError:
                    restore_failed = True
            if restore_failed and recovery is not None:
                raise OSError(f"Export rollback incomplete. Previous files are in {recovery}") from exc
            raise
        finally:
            if recovery is not None and not restore_failed:
                for file in recovery.iterdir():
                    file.unlink()
                recovery.rmdir()


def export_products(model: TrackModel, output_dir: Path, metadata: dict, *, track_id=None,
                    formats=FORMATS, progress=None) -> dict:
    """Build any combination of project, AC ZIP, mesh OBJ and editable FBX."""
    if isinstance(formats, str):
        formats = (formats,)
    requested = tuple(dict.fromkeys(formats))
    if not requested or any(fmt not in FORMATS for fmt in requested):
        raise ValueError("Choose one or more of these output formats: " + ", ".join(FORMATS))
    model_record = _model_record(model)
    _read_model(model_record, section(progress, 0, 18))
    metadata_data = _json_bytes(_metadata_object(metadata), pretty=True)
    _check_size(_METADATA_ENTRY, len(metadata_data))
    attribution_text = _attribution(model, metadata)
    content_id = _track_id(model.name, track_id)
    directory = Path(output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    result = {"track_id": content_id, "skipped": {}}
    from ..cartography import render_maps
    layouts = _drive_layouts(model, metadata)
    artwork = render_maps(layouts["outbound"] if layouts else model, metadata, progress=progress)
    files = []
    with tempfile.TemporaryDirectory(prefix=".trackbench-", dir=directory) as temp:
        stage = Path(temp)
        for key, suffix in (("minimap","map"), ("poster","cover")):
            image = stage / f"{content_id}.{suffix}.png"
            image.write_bytes(artwork[key])
            result[key] = {"path": str(directory / image.name)}
            files.append(image)
        for index, fmt in enumerate(requested):
            portion = 78 / len(requested)
            step = section(progress, 18 + portion * index, 18 + portion * (index + 1))
            if fmt == "project":
                file = stage / f"{content_id}.twproj"
                details = _save_project(model_record, metadata_data, file, step)
            elif fmt == "ac":
                if not model.centerline or not any(is_road(m.material) and m.triangles for m in model.meshes):
                    result["skipped"][fmt] = "Assetto Corsa needs a driving route with road geometry"
                    continue
                file = stage / f"{content_id}.zip"
                details = export_ac(model, file, content_id, layouts=layouts, progress=step, metadata=metadata, artwork=artwork)
                prefix = f"content/tracks/{content_id}/"
                with zipfile.ZipFile(file, "a") as package:
                    _zip_write(package, prefix + "DATA_SOURCES.json", metadata_data)
                    _zip_write(package, prefix + "ATTRIBUTION.txt", attribution_text.encode("utf-8"))
            elif fmt == "obj":
                file = stage / f"{content_id}.obj"
                materials = metadata.get("scene", {}).get("surface_materials") if isinstance(metadata.get("scene"),dict) else None
                details = export_obj(model, file, progress=step, material_library=True if materials else None)
                files.extend(stage / name for name in details["companions"])
                if details["companions"]:
                    bundle = stage / f"{content_id}.obj.zip"
                    members = [file.name, *details["companions"]]
                    with zipfile.ZipFile(bundle, "w") as package:
                        for member in members:
                            info = zipfile.ZipInfo(member)
                            info.external_attr = 0o644 << 16
                            info.compress_type = zipfile.ZIP_DEFLATED
                            info._compresslevel = 5
                            with (stage/member).open("rb") as source, package.open(info,"w") as destination:
                                for block in iter(lambda: source.read(1024*1024),b""):
                                    checkpoint(progress)
                                    destination.write(block)
                    files.append(bundle)
                    result["obj_bundle"] = {"path": str(directory / bundle.name),
                                            "format": "obj_bundle", "files": members}
            else:
                file = stage / f"{content_id}.fbx"
                details = export_fbx(model, file, progress=step)
            result[fmt] = {**details, "path": str(directory / file.name)}
            files.append(file)
        metadata_file = stage / f"{content_id}.sources.json"
        attribution_file = stage / f"{content_id}.attribution.txt"
        metadata_file.write_bytes(metadata_data)
        attribution_file.write_text(attribution_text, encoding="utf-8", newline="\n")
        result["metadata"] = {
            "path": str(directory / metadata_file.name),
            "attribution_path": str(directory / attribution_file.name),
        }
        files.extend((metadata_file, attribution_file))
        update(progress, 96, "正在核对导出文件")
        _publish(files, directory)
    update(progress, 100, "导出文件就绪")
    return result
