"""Native Assetto Corsa KN5 v5 static mesh export, using Python's standard library."""

import math
import operator
import random
import struct
from functools import lru_cache
import zlib

from .backend.progress import checkpoint, section, update
from .materials import MATERIALS, is_road
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
VERTEX = struct.Struct("<11f")
TRIANGLE = struct.Struct("<3H")
_MAX_VERTICES = 65535


def _string(value):
    data = value.encode("utf-8")
    return struct.pack("<I", len(data)) + data


@lru_cache(maxsize=len(MATERIALS))
def surface_pixels(material):
    """Generate an original tile on a periodic lattice, in opaque BGRA."""
    _, (red, green, blue), grain, _ = MATERIALS[material]
    rng = random.Random(material)
    side = 64
    pixels = bytearray()
    fields = {(x, z): rng.uniform(-1., 1.) for x in range(8) for z in range(8)}
    stones = {(x, z): (rng.uniform(.15, .85), rng.uniform(.15, .85), rng.uniform(-15, 22))
              for x in range(16) for z in range(16)}
    for z in range(side):
        for x in range(side):
            ix, iz = x // 8, z // 8
            u, v = (x % 8) / 8, (z % 8) / 8
            u, v = u*u*(3 - 2*u), v*v*(3 - 2*v)
            a = fields[ix, iz] * (1-u) + fields[(ix+1) % 8, iz] * u
            b = fields[ix, (iz+1) % 8] * (1-u) + fields[(ix+1) % 8, (iz+1) % 8] * u
            mottling = a * (1-v) + b * v
            shade = rng.uniform(-grain, grain)
            if material == "road":
                shade += 4 * mottling + (rng.uniform(7, 21) if rng.random() < .12 else 0)
            elif material == "road_concrete":
                shade += 6*mottling + 2.5*math.cos(2*math.pi*z/4) - (10 if x == 0 else 0)
            elif material == "road_gravel":
                sx, sz = x / 4, z / 4
                cx, cz = x // 4, z // 4
                nearest = []
                for dz in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        jx, jz, tint = stones[(cx+dx) % 16, (cz+dz) % 16]
                        nearest.append((math.hypot(sx-cx-dx-jx, sz-cz-dz-jz), tint))
                (d, tint), (next_d, _) = sorted(nearest)[:2]
                shade = .26*shade + tint + 10*(.6-d) - 19*max(0., 1-(next_d-d)*8)
            elif material == "terrain":
                shade += 13*mottling + 5*math.sin(2*math.pi*(x+z*2)/8 + mottling)
            elif material == "ground_earth":
                shade += 19*mottling - 5*abs(math.sin(2*math.pi*(x-z)/32 + mottling))
            elif material == "ground_rock":
                strata = math.sin(2*math.pi*(x+2*z)/32 + 1.35*mottling)
                shade += 19*mottling - 16*max(0., 1-abs(strata)*5) + 4*strata
            pixels.extend((*(min(255, max(0, round(c + shade))) for c in (blue, green, red)), 255))
    return side, bytes(pixels)


@lru_cache(maxsize=len(MATERIALS))
def surface_png(material):
    side, bgra = surface_pixels(material)
    rows = bytearray()
    for z in range(side):
        rows.append(0)
        for x in range(side):
            pos = (z*side + x)*4
            rows.extend((bgra[pos+2], bgra[pos+1], bgra[pos]))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind+data))

    info = struct.pack(">2I5B", side, side, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", info) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


@lru_cache(maxsize=len(MATERIALS))
def surface_dds(material):
    """Create the KN5 diffuse map and its averaged mip pyramid."""
    side, pixels = surface_pixels(material)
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
    if geometry and not any(is_road(material) for material in used):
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
