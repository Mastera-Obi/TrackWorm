"""Serialize a metric Assetto Corsa mesh for the studio's browser renderer."""

from array import array
from bisect import bisect_left
from math import isfinite
from pathlib import Path
import json
import operator
import struct
import sys
import numpy as np

from ..backend.progress import checkpoint, update
from ..export import _staged_path
from ..geometry import TrackModel
from ..materials import LOCAL_TREE_MATERIALS, MATERIALS
from ..ac_forest import render_meshes
from ..local_materials import overrides


MAGIC = b"TWBVIEW"
UV_HEADER = MAGIC + b"\x02"
EMBEDDED_HEADER = MAGIC + b"\x03"
HEADER = struct.Struct("<8sIII6fI")
BATCH = struct.Struct("<IIBBBB")
MAX_BYTES = 128 * 1024 * 1024
PALETTE = {
    "terrain": MATERIALS["terrain"][1],
    "road": MATERIALS["road"][1],
    "paint": MATERIALS["paint"][1],
    "rail": MATERIALS["rail"][1],
    "vegetation": (61, 125, 84),
    "bark": (129, 93, 65),
    **{key: MATERIALS[key][1] for key in ("road_concrete", "road_gravel", "ground_earth", "ground_rock")},
    **{key: MATERIALS[key][1] for key in ("road_coarse", "road_patched")},
    "paint_yellow": MATERIALS.get("paint_yellow", (None, (218,183,76)))[1],
    "leaf_cards": MATERIALS["leaf_cards"][1],
    **{key:MATERIALS[key][1] for key in LOCAL_TREE_MATERIALS},
}


def elevation_profile(model, scene):
    if not model.centerline:
        return [], None
    datum = scene.get("elevation_datum_m")
    try:
        absolute = type(datum) in (int, float) and isfinite(datum)
    except OverflowError:
        absolute = False
    y_origin = datum if absolute else -model.centerline[0][1]
    stations = model.distances

    if len(stations) <= 201:
        values = [[s, point[1] + y_origin] for s, point in zip(stations, model.centerline)]
    else:
        values = [[0.0, model.centerline[0][1] + y_origin]]
        for index in range(1, 200):
            station = stations[-1] * index / 200
            right = bisect_left(stations, station)
            part = (station - stations[right - 1]) / (stations[right] - stations[right - 1])
            y = model.centerline[right - 1][1]
            y += part * (model.centerline[right][1] - y)
            values.append([station, y + y_origin])
        values.append([stations[-1], model.centerline[-1][1] + y_origin])
    return values, "absolute" if absolute else "relative"


def _write_array(file, data):
    if sys.byteorder != "little":
        data.byteswap()
    data.tofile(file)


def write_preview(model: TrackModel, output_path: Path, *, progress=None) -> dict:
    """Write interleaved positions, normals and texture coordinates in material order."""
    meshes = [mesh for mesh in render_meshes(model,progress) if len(mesh.triangles)]
    if not meshes:
        raise ValueError("3D 预览需要至少一个三角网格。")
    groups = {key: [] for key in PALETTE}
    for mesh in meshes:
        if mesh.material not in groups:
            raise ValueError(f"3D 预览无法识别网格材质 {mesh.material}。")
        groups[mesh.material].append(mesh)
    vertex_count = sum(len(mesh.positions) for mesh in meshes)
    index_count = 3 * sum(len(mesh.triangles) for mesh in meshes)
    index_size = 2 if vertex_count <= 65536 else 4
    batch_count = sum(bool(group) for group in groups.values())
    records=overrides(model)
    embedded={i:{field:value for field,value in records[key].items() if field in ("diffuse","normal_gl","alpha_test")}
              for i,key in enumerate(PALETTE) if groups[key] and key in records}
    trailer=json.dumps(embedded,separators=(",",":")).encode("ascii") if embedded else b""
    size = HEADER.size + BATCH.size * batch_count + 32 * vertex_count + index_size * index_count + (4+len(trailer) if trailer else 0)
    if size > MAX_BYTES:
        raise ValueError("3D 预览超过 128 MiB。请缩小选择范围或增加采样间距。")

    vertices = array("f")
    indices = array("H" if index_size == 2 else "I")
    rows = []
    low, high = [float("inf")] * 3, [float("-inf")] * 3
    total = vertex_count + index_count // 3
    done = 0
    for material_id, (key, group) in enumerate(groups.items()):
        if not group:
            continue
        first = len(indices)
        for mesh in group:
            count = len(mesh.positions)
            if count == 0 or len(mesh.normals) != count:
                raise ValueError(f"网格 {mesh.name} 的坐标和法线数量不符。")
            offset = len(vertices) // 8
            if isinstance(mesh.positions,np.ndarray):
                interleaved=np.column_stack((mesh.positions,mesh.normals,mesh.uvs)).astype(np.float32)
                faces=np.asarray(mesh.triangles)
                if (interleaved.shape!=(count,8) or not np.isfinite(interleaved).all() or faces.ndim!=2
                        or faces.shape[1]!=3 or faces.min()<0 or faces.max()>=count):
                    raise ValueError("本机树的三维预览网格无效。")
                vertices.frombytes(interleaved.tobytes())
                indices.frombytes((faces+offset).astype(np.uint16 if index_size==2 else np.uint32).tobytes())
                low=np.minimum(low,mesh.positions.min(axis=0)).tolist()
                high=np.maximum(high,mesh.positions.max(axis=0)).tolist()
                done+=count+len(faces)
                update(progress,92*done/total,f"准备三维网格 {done:,}/{total:,}")
                continue
            uvs = mesh.uvs if len(mesh.uvs)==count else ((p[0]/6,p[2]/6) for p in mesh.positions)
            for point, normal, uv in zip(mesh.positions, mesh.normals, uvs):
                if not done % 512:
                    update(progress, 92 * done / total, f"准备三维网格 {done:,}/{total:,}")
                if (len(point) != 3 or len(normal) != 3 or len(uv)!=2
                        or not all(isfinite(value) and abs(value) <= 1e9 for value in (*point, *normal, *uv))):
                    raise ValueError(f"网格 {mesh.name} 存在无效坐标或法线。")
                vertices.extend(point)
                vertices.extend(normal)
                vertices.extend(uv)
                for axis, value in enumerate(point):
                    low[axis] = min(low[axis], value)
                    high[axis] = max(high[axis], value)
                done += 1
            for face in mesh.triangles:
                if not done % 512:
                    update(progress, 92 * done / total, f"准备三维网格 {done:,}/{total:,}")
                try:
                    face=tuple(operator.index(index) for index in face)
                except TypeError as error:
                    raise ValueError(f"网格 {mesh.name} 存在无效三角面索引。") from error
                if (len(face) != 3 or any(not 0 <= index < count for index in face)
                        or len(set(face)) != 3):
                    raise ValueError(f"网格 {mesh.name} 存在无效三角面索引。")
                indices.extend(offset + index for index in face)
                done += 1
        rows.append(BATCH.pack(first, len(indices) - first, *PALETTE[key], material_id))

    target = Path(output_path)
    update(progress, 92, "正在写入三维预览")
    with _staged_path(target, target.suffix.lower()) as staged:
        with staged.open("wb") as file:
            file.write(HEADER.pack(EMBEDDED_HEADER if trailer else UV_HEADER, vertex_count, index_count, batch_count, *low, *high, index_size))
            file.writelines(rows)
            _write_array(file, vertices)
            _write_array(file, indices)
            if trailer:
                file.write(struct.pack("<I",len(trailer)))
                file.write(trailer)
            checkpoint(progress)
    update(progress, 100, "三维预览已生成")
    return {
        "path": str(target.resolve()), "vertices": vertex_count, "triangles": index_count // 3,
        "draw_calls": batch_count, "bounds": [low, high],
    }
