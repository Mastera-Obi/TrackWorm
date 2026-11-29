"""Native Assetto Corsa KN5 v5 static mesh export, using Python's standard library."""

import math
import operator
import random
import struct
from functools import lru_cache

from .backend.progress import checkpoint, section, update


# Generated surface treatments use the game's stock ksPerPixel shader.
MATERIALS = {
    "road": ("1ROAD", (105, 107, 106), 17, 0.025),
    "terrain": ("1GRASS", (92, 115, 66), 25, 0.01),
    "paint": ("MARKING", (220, 220, 205), 8, 0.045),
    "rail": ("1WALL", (158, 169, 170), 7, 0.24),
    "vegetation": ("TREE_CANOPY", (76, 118, 66), 13, 0.015),
    "bark": ("TREE_TRUNK", (98, 77, 52), 11, 0.014),
}
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
VERTEX = struct.Struct("<11f")
TRIANGLE = struct.Struct("<3H")
_MAX_VERTICES = 65535


def _string(value):
    data = value.encode("utf-8")
    return struct.pack("<I", len(data)) + data


@lru_cache(maxsize=len(MATERIALS))
def surface_dds(material):
    """Create a seamless opaque BGRA tile with an averaged mip pyramid."""
    _, (red, green, blue), grain, _ = MATERIALS[material]
    rng = random.Random(material)
    side = 64
    pixels = bytearray()
    for _ in range(side * side):
        shade = rng.randint(-grain, grain)
        pixels.extend((blue + shade, green + shade, red + shade, 255))
    levels = bytearray(pixels)
    size = side
    while size > 1:
        half = size // 2
        small = bytearray()
        for y in range(half):
            for x in range(half):
                top = (2 * y * size + 2 * x) * 4
                bottom = top + size * 4
                for k in range(4):
                    small.append((pixels[top+k] + pixels[top+4+k] +
                                  pixels[bottom+k] + pixels[bottom+4+k] + 2) // 4)
        levels.extend(small)
        size, pixels = half, small
    header = [
        124, 0x2100F, side, side, side * 4, 0, side.bit_length(), *([0] * 11),
        32, 0x41, 0, 32, 0xFF0000, 0xFF00, 0xFF, 0xFF000000,
        0x401008, 0, 0, 0, 0,
    ]
    return b"DDS " + struct.pack("<31I", *header) + levels


def _material_record(material):
    props = {"ksAmbient": 0.42, "ksDiffuse": 0.62,
             "ksSpecular": MATERIALS[material][3], "ksSpecularEXP": 28.0,
             "ksEmissive": 0.0, "ksAlphaRef": 0.0}
    out = bytearray(_string("Workbench_" + material) + _string("ksPerPixel"))
    out.extend(struct.pack("<BBiI", 0, 0, 0, len(props)))
    for key, value in props.items():
        out.extend(_string(key))
        out.extend(struct.pack("<f36x", value))
    out.extend(struct.pack("<I", 1) + _string("txDiffuse") + struct.pack("<I", 0))
    out.extend(_string(material + ".dds"))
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


def _mesh_record(name, mesh, vertex_ids, indices, material_id, progress=None):
    vertices = bytearray()
    low = [math.inf] * 3
    high = [-math.inf] * 3
    for index, original in enumerate(vertex_ids):
        if index % 4096 == 0:
            checkpoint(progress)
        p, n, uv = mesh.positions[original], mesh.normals[original], mesh.uvs[original]
        if not all(math.isfinite(value) for value in (*p, *n, *uv)):
            raise ValueError(f"{mesh.name}: non-finite vertex")
        for k in range(3):
            low[k] = min(low[k], p[k])
            high[k] = max(high[k], p[k])
        # Orthogonal unit tangent. ksPerPixel uses only the diffuse map.
        nx, ny, nz = n
        tangent = (ny, -nx, 0.0) if abs(ny) >= abs(nz) else (nz, 0.0, -nx)
        length = math.hypot(*tangent)
        if length < 1e-8:
            raise ValueError(f"{mesh.name}: invalid vertex normal")
        vertices.extend(VERTEX.pack(*p, *n, uv[0], -uv[1], *(v / length for v in tangent)))
    center = tuple((a + b) / 2 for a, b in zip(low, high))
    radius = math.dist(center, high)
    # Zero LOD distances select the engine's ordinary, unbounded track mesh.
    return b"".join((
        _node_header(2, name), struct.pack("<BBBI", mesh.material == "rail", 1, 0, len(vertex_ids)),
        vertices, struct.pack("<I", len(indices) // 2), indices,
        struct.pack("<II6fB", material_id, 0, 0.0, 0.0, *center, radius, 1),
    ))


def write_kn5(track, markers, stream, *, geometry=True, progress=None):
    """Write a self-contained scene and return counts from the written draw calls."""
    scene_meshes = track.meshes if geometry else ()
    update(progress, 0, "正在生成原生 KN5")
    used = list(dict.fromkeys(m.material for m in scene_meshes if len(m.triangles)))
    if geometry and "road" not in used:
        raise ValueError("The track needs a drivable road mesh")
    for key in used:
        if key not in MATERIALS:
            raise ValueError(f"Unknown material: {key}")
    stream.write(b"sc6969" + struct.pack("<II", 5, len(used)))
    for key in used:
        texture = surface_dds(key)
        stream.write(struct.pack("<I", 1) + _string(key + ".dds") + struct.pack("<I", len(texture)))
        stream.write(texture)
    stream.write(struct.pack("<I", len(used)))
    for key in used:
        stream.write(_material_record(key))
    stream.write(struct.pack("<I", 1) + _string("TRACK"))
    # The seekable staging stream allows filling in the root's child count after splitting.
    count_offset = stream.tell()
    stream.write(struct.pack("<IB16f", 0, 1, *IDENTITY))
    for name, matrix in markers.items():
        stream.write(_node_header(1, name) + struct.pack("<16f", *matrix))
    meshes = vertices = triangles = 0
    total = sum(len(mesh.triangles) for mesh in scene_meshes)
    done = 0
    for mesh_index, mesh in enumerate(scene_meshes):
        count = len(mesh.triangles)
        if not count:
            continue
        step = section(progress, 100 * done / total, 100 * (done + count) / total)
        for part, (ids, indices) in enumerate(_chunks(mesh, step)):
            key = mesh.material
            name = f"{MATERIALS[key][0]}_{mesh_index:03}_{part:03}"
            stream.write(_mesh_record(name, mesh, ids, indices, used.index(key), step))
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
