"""Re-import edited Track Workbench meshes with an installed Blender."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from ..export import _track_id
from ..geometry import TrackModel
from ..materials import is_ground
from .products import FORMATS, _read_json, _read_mesh, export_products, load_project


_MAX_INPUT_BYTES = 512 * 1024 * 1024
_MAX_SCENE_BYTES = 256 * 1024 * 1024
_TIMEOUT_SECONDS = 180

# This script runs inside a separate, offline Blender process from a temporary directory.
_EXTRACT_SCENE = """\
import json
import sys
from pathlib import Path

import bpy


def track_axes(vector):
    return vector.x, vector.z, -vector.y


def extract_mesh(obj):
    data = obj.data
    uv_layer = data.uv_layers.get("UVMap") or data.uv_layers.active
    if uv_layer is None:
        raise ValueError(f"Missing UV map on {obj.name}")
    if len(data.materials) != 1 or data.materials[0] is None:
        raise ValueError(f"Expected one template material on {obj.name}")
    transform = obj.matrix_world
    basis = transform.to_3x3()
    if basis.determinant() <= 0:
        raise ValueError(f"Invalid or mirrored object transform on {obj.name}")
    normal_transform = basis.inverted().transposed()
    data.calc_loop_triangles()
    positions, normals, uvs, triangles = [], [], [], []
    index_by_corner = {}
    for face in data.loop_triangles:
        triangle = []
        for corner in face.loops:
            index = data.loops[corner].vertex_index
            normal = (normal_transform @ data.corner_normals[corner].vector).normalized()
            uv = tuple(uv_layer.data[corner].uv)
            key = index, tuple(normal), uv
            target = index_by_corner.get(key)
            if target is None:
                target = index_by_corner[key] = len(positions)
                positions.append(track_axes(transform @ data.vertices[index].co))
                normals.append(track_axes(normal))
                uvs.append(uv)
            triangle.append(target)
        triangles.append(triangle)
    if not triangles:
        raise ValueError(f"No triangles found on {obj.name}")
    return {"name": obj.name, "material": data.materials[0].name,
            "positions": positions, "normals": normals, "uvs": uvs, "triangles": triangles}


source, result = sys.argv[sys.argv.index("--") + 1:]
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
status = bpy.ops.import_scene.fbx(filepath=source, use_image_search=False, use_anim=False)
if status != {"FINISHED"}:
    raise ValueError("Blender could not open the supplied FBX")
meshes = [extract_mesh(obj) for obj in bpy.context.scene.objects if obj.type == "MESH"]
with Path(result).open("w", encoding="utf-8") as writer:
    json.dump({"blender_version": bpy.app.version_string, "meshes": meshes},
              writer, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
"""


def _snapshot(source, destination, label):
    """Copy and hash the bytes consumed by the converter."""
    digest = sha256()
    total = 0
    with source.open("rb") as reader, destination.open("wb") as writer:
        while block := reader.read(1024 * 1024):
            total += len(block)
            if total > _MAX_INPUT_BYTES:
                raise ValueError(f"{label} 文件超过 512 MiB。")
            digest.update(block)
            writer.write(block)
    return digest.hexdigest()


def _blender_scene(blender, source, work):
    script, result, log = (work / name for name in ("read_fbx.py", "meshes.json", "blender.log"))
    script.write_text(_EXTRACT_SCENE, encoding="utf-8")
    command = [
        str(blender), "--background", "--factory-startup", "--disable-autoexec", "--offline-mode",
        "--python-exit-code", "17", "--python", str(script), "--", str(source), str(result),
    ]
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("BLENDER_")}
    env["BLENDER_USER_RESOURCES"] = str(work / "blender-user")
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with log.open("wb") as output:
            process = subprocess.run(command, cwd=work, env=env, stdout=output, stderr=subprocess.STDOUT,
                                     timeout=_TIMEOUT_SECONDS, creationflags=hidden, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError("Blender 的 FBX 转换超时。") from error
    if process.returncode or not result.is_file():
        with log.open("rb") as output:
            output.seek(max(0, log.stat().st_size - 2048))
            details = output.read().decode("utf-8", errors="replace").strip()
        raise ValueError(f"Blender 无法回读 FBX。\n{details}")
    if result.stat().st_size > _MAX_SCENE_BYTES:
        raise ValueError("FBX 解出的网格超过 256 MiB。")
    return _read_json(result.read_bytes(), "Blender mesh scene")


def _envelope(mesh):
    axes = zip(*mesh.positions)
    return [(min(axis), max(axis)) for axis in axes]


def _check_envelope(original, edited):
    for axis, (old_min, old_max), (new_min, new_max) in zip(
        ("东西", "高程", "南北"), _envelope(original), _envelope(edited),
    ):
        span = old_max - old_min
        changed = new_max - new_min
        midpoint_delta = abs(new_max + new_min - old_max - old_min) / 2
        allowance = 4.0 if axis == "高程" and is_ground(original.material) else 1.0
        if (changed < 0.45 * span - allowance or changed > 2.2 * span + allowance
                or midpoint_delta > max(allowance, 0.12 * span)):
            raise ValueError(f"网格 {original.name} 的{axis}范围偏离模板。请保留世界原点、米制比例和坐标轴。")


def _replace_geometry(model, decoded):
    if not isinstance(decoded, dict) or not isinstance(decoded.get("meshes"), list):
        raise ValueError("Blender 未返回有效网格。")
    originals = tuple(mesh for mesh in model.meshes if mesh.triangles)
    original_names = {mesh.name for mesh in originals}
    if len(original_names) != len(originals):
        raise ValueError("FBX 回导模板中的网格名称必须唯一。")
    edited_meshes = tuple(_read_mesh(record) for record in decoded["meshes"])
    edits = {mesh.name: mesh for mesh in edited_meshes}
    if len(edits) != len(edited_meshes) or edits.keys() != original_names:
        raise ValueError("FBX 网格名称与模板不一致。请保留原工程的网格对象名称。")
    for original in originals:
        mesh = edits[original.name]
        if not mesh.triangles:
            raise ValueError(f"网格 {mesh.name} 缺少三角面。")
        if original.material != mesh.material:
            raise ValueError(f"网格 {mesh.name} 的材质与模板不一致。")
        _check_envelope(original, mesh)
    return replace(model, meshes=tuple(edits[mesh.name] if mesh.triangles else mesh for mesh in model.meshes))


def import_fbx_scene(fbx: Path, template: Path, blender: Path) -> tuple[TrackModel, dict]:
    """Read the edits and retain the template frame, centerlines and source metadata."""
    fbx, template, blender = (Path(path).resolve(strict=True) for path in (fbx, template, blender))
    if fbx.suffix.lower() != ".fbx" or not fbx.is_file():
        raise ValueError("请选择 FBX 文件。")
    if not blender.is_file():
        raise ValueError("请选择已安装的 Blender 可执行文件。")
    with TemporaryDirectory(prefix="trackbench-import-") as directory:
        work = Path(directory)
        project_file, input_file = work / "template.twproj", work / "edited.fbx"
        template_digest = _snapshot(template, project_file, "工程模板")
        model, metadata = load_project(project_file)
        fbx_digest = _snapshot(fbx, input_file, "FBX")
        decoded = _blender_scene(blender, input_file, work)
        model = _replace_geometry(model, decoded)
    imported = {
        "fbx_filename": fbx.name,
        "fbx_sha256": fbx_digest,
        "template_sha256": template_digest,
        "blender_version": decoded.get("blender_version"),
        "meshes": sum(bool(mesh.triangles) for mesh in model.meshes),
        "triangles": sum(len(mesh.triangles) for mesh in model.meshes),
    }
    return model, {**metadata, "mesh_import": imported}


def convert_fbx(fbx: Path, template: Path, blender: Path, output_dir: Path, *, track_id=None,
                formats=FORMATS) -> dict:
    """Package an edited FBX against its original Track Workbench project."""
    model, metadata = import_fbx_scene(fbx, template, blender)
    formats = (formats,) if isinstance(formats, str) else tuple(formats)
    content_id = _track_id(model.name, track_id)
    suffixes = {"project": ".twproj", "ac": ".zip", "obj": ".obj", "fbx": ".fbx"}
    targets = {Path(output_dir) / (content_id + suffix)
               for fmt, suffix in suffixes.items() if fmt in formats}
    sources = {Path(fbx).resolve(), Path(template).resolve()}
    if sources.intersection(target.resolve() for target in targets):
        raise ValueError("输出将覆盖输入工程或 FBX。请选择新的输出目录或赛道 ID。")
    return export_products(model, output_dir, metadata, track_id=content_id, formats=formats)
