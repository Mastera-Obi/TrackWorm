"""Native Assetto Corsa KN5 v5 static mesh export."""

import math
import operator
import struct

import numpy as np

from .backend.guardrail_collision import PavementIndex, guardrail_wall
from .backend.progress import checkpoint, section, update
from .ac_forest import render_meshes
from .local_materials import alpha_for, normal_for, shader_for, texture_dds
from .materials import MATERIALS, has_surface_normal, is_road, shader_settings
from .surface_textures import surface_dds, surface_pixels, surface_png
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
VERTEX = struct.Struct("<11f")
TRIANGLE = struct.Struct("<3H")
_MAX_VERTICES = 65535


def _string(value):
    data = value.encode("utf-8")
    return struct.pack("<I", len(data)) + data


def _texture_slots(material,track=None):
    yield "txDiffuse", 0, material + ".dds", "diffuse"
    if normal_for(track,material):
        yield "txNormal", 1, material + "_nm.dds", "normal"


def _material_record(material,track=None):
    shader, props = shader_for(track,material)
    out = bytearray(_string("TrackWorm_" + material) + _string(shader))
    out.extend(struct.pack("<BBiI", 0, alpha_for(track,material), 0, len(props)))
    for key, value in props.items():
        out.extend(_string(key))
        out.extend(struct.pack("<f36x", value))
    slots = list(_texture_slots(material,track))
    out.extend(struct.pack("<I", len(slots)))
    for name, index, file_name, _ in slots:
        out.extend(_string(name) + struct.pack("<I", index) + _string(file_name))
    return out


def _node_header(kind, name, child_count=0):
    return struct.pack("<I", kind) + _string(name) + struct.pack("<IB", child_count, 1)


def _chunks(mesh, progress=None):
    """Partition on triangle boundaries, preserving shared vertices within each draw call."""
    count = len(mesh.positions)
    if len(mesh.uvs) != count or len(mesh.normals) != count:
        raise ValueError(f"{mesh.name}: each vertex needs a normal and a UV")
    remap = {}
    indices = bytearray()
    total = len(mesh.triangles)
    for index, triangle in enumerate(mesh.triangles):
        if progress is not None and index % 4096 == 0:
            update(progress, 100 * index / total, f"正在写入 KN5 三角面 {index:,}/{total:,}")
        if len(triangle) != 3:
            raise ValueError(f"{mesh.name}: expected triangles")
        triangle = tuple(operator.index(i) for i in triangle)
        if any(i < 0 or i >= count for i in triangle):
            raise ValueError(f"{mesh.name}: vertex index out of bounds")
        if len(remap) > _MAX_VERTICES - 3 and len(remap) + sum(i not in remap for i in triangle) > _MAX_VERTICES:
            yield remap.keys(), indices
            remap, indices = {}, bytearray()
        local = [remap.setdefault(i, len(remap)) for i in triangle]
        indices.extend(TRIANGLE.pack(*local))
    if indices:
        yield remap.keys(), indices


def _road_tangents(mesh, vertex_ids, indices):
    """Area-weighted UV derivative, orthogonalised against the actual vertex normal."""
    positions = np.asarray([mesh.positions[i] for i in vertex_ids], dtype=np.float64)
    uvs = np.asarray([mesh.uvs[i] for i in vertex_ids], dtype=np.float64)
    normals = np.asarray([mesh.normals[i] for i in vertex_ids], dtype=np.float64)
    faces = np.frombuffer(indices, dtype="<u2").reshape(-1,3)
    dp1, dp2 = positions[faces[:,1]]-positions[faces[:,0]], positions[faces[:,2]]-positions[faces[:,0]]
    uv1, uv2 = uvs[faces[:,1]]-uvs[faces[:,0]], uvs[faces[:,2]]-uvs[faces[:,0]]
    determinant = uv1[:,0]*uv2[:,1]-uv2[:,0]*uv1[:,1]
    usable = np.abs(determinant) > 1.e-12
    face_t = (dp1*uv2[:,1,None] - dp2*uv1[:,1,None]) / np.where(usable, determinant, 1.)[:,None]
    area = np.linalg.norm(np.cross(dp1,dp2), axis=1)
    length = np.linalg.norm(face_t,axis=1)
    weighted = face_t * (np.where(usable,area,0.) / np.maximum(1.e-12,length))[:,None]
    tangent = np.zeros_like(positions)
    for corner in range(3):
        np.add.at(tangent, faces[:,corner], weighted)
    tangent -= normals * ((tangent*normals).sum(axis=1) / np.maximum(1.e-12,(normals*normals).sum(axis=1)))[:,None]
    length = np.linalg.norm(tangent,axis=1)
    tangent /= np.maximum(1.e-12,length)[:,None]
    return tangent, length


def _mesh_record(name, mesh, vertex_ids, indices, material_id, progress=None, *, visible=True, track=None):
    vertices = bytearray()
    low = [math.inf] * 3
    high = [-math.inf] * 3
    uv_basis = _road_tangents(mesh,vertex_ids,indices) if normal_for(track,mesh.material) else None
    for index, original in enumerate(vertex_ids):
        if index % 4096 == 0:
            checkpoint(progress)
        p, n, uv = mesh.positions[original], mesh.normals[original], mesh.uvs[original]
        if not all(math.isfinite(value) for value in (*p, *n, *uv)):
            raise ValueError(f"{mesh.name}: non-finite vertex")
        for k in range(3):
            low[k] = min(low[k], p[k])
            high[k] = max(high[k], p[k])
        nx, ny, nz = n
        if math.hypot(nx,ny,nz) < 1e-8:
            raise ValueError(f"{mesh.name}: invalid vertex normal")
        if uv_basis is not None and uv_basis[1][index] > 1.e-10:
            tangent = uv_basis[0][index]
        else:
            direction = (ny,-nx,0.) if abs(ny) >= abs(nz) else (nz,0.,-nx)
            length = math.hypot(*direction)
            tangent = tuple(v/length for v in direction)
        vertices.extend(VERTEX.pack(*p, *n, uv[0], -uv[1], *tangent))
    center = tuple((a + b) / 2 for a, b in zip(low, high))
    radius = math.dist(center, high)
    # Zero LOD distances select the engine's ordinary, unbounded track mesh.
    return b"".join((
        # Stock collision-only walls keep the active and visible flags set and
        # clear the independent renderable flag at the end of the mesh record.
        _node_header(2, name), struct.pack("<BBBI", (mesh.material in ("rail","leaf_cards","bark") or mesh.material.startswith("ac_tree_")) and visible, 1, 0, len(vertex_ids)),
        vertices, struct.pack("<I", len(indices) // 2), indices,
        struct.pack("<II6fB", material_id, 0, 0.0, 0.0, *center, radius, visible),
    ))


def write_kn5(track, markers, stream, *, geometry=True, progress=None):
    """Write a self-contained scene and return counts from the written draw calls."""
    scene_meshes = render_meshes(track,progress) if geometry else ()
    update(progress, 0, "正在生成原生 KN5")
    used = list(dict.fromkeys(m.material for m in scene_meshes if len(m.triangles)))
    if geometry and not any(is_road(material) for material in used):
        raise ValueError("The track needs a drivable road mesh")
    for key in used:
        if key not in MATERIALS:
            raise ValueError(f"Unknown material: {key}")
    textures = [(key, slot) for key in used for slot in _texture_slots(key,track)]
    stream.write(b"sc6969" + struct.pack("<II", 5, len(textures)))
    for key, (_, _, file_name, channel) in textures:
        checkpoint(progress)
        texture = texture_dds(track,key,channel)
        stream.write(struct.pack("<I", 1) + _string(file_name) + struct.pack("<I", len(texture)))
        stream.write(texture)
    stream.write(struct.pack("<I", len(used)))
    for key in used:
        stream.write(_material_record(key,track))
    stream.write(struct.pack("<I", 1) + _string("TRACK"))
    # The seekable staging stream allows filling in the root's child count after splitting.
    count_offset = stream.tell()
    stream.write(struct.pack("<IB16f", 0, 1, *IDENTITY))
    for name, matrix in markers.items():
        stream.write(_node_header(1, name) + struct.pack("<16f", *matrix))
    meshes = vertices = triangles = 0
    total = sum(len(mesh.triangles) for mesh in scene_meshes)
    done = 0
    pavement = None
    for mesh_index, mesh in enumerate(scene_meshes):
        count = len(mesh.triangles)
        if not count:
            continue
        step = section(progress, 100 * done / total, 100 * (done + count) / total)
        key = mesh.material
        wall = None
        if key == "rail":
            if pavement is None:
                pavement = PavementIndex(m for m in scene_meshes if is_road(m.material))
            wall = guardrail_wall(mesh, step, pavement=pavement)
        draws = [(mesh, MATERIALS[key][0], True)] if wall is None else [
            (mesh, "GUARDRAIL", True), (wall, "1WALL", False)]
        for draw, prefix, visible in draws:
            for part, (ids, indices) in enumerate(_chunks(draw, step)):
                name = f"{prefix}_{mesh_index:03}_{part:03}"
                stream.write(_mesh_record(name, draw, ids, indices, used.index(key), step, visible=visible,track=track))
                meshes += 1
                vertices += len(ids)
                triangles += len(indices) // 6
        done += count
    end = stream.tell()
    stream.seek(count_offset)
    stream.write(struct.pack("<I", meshes + len(markers)))
    stream.seek(end)
    return {"meshes": meshes, "vertices": vertices, "triangles": triangles,
            "materials": len(used), "markers": len(markers)}
