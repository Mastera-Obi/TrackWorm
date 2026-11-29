"""Write editable FBX 7.4 polygon meshes using the standard library."""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
import struct
import sys
import zlib

from ..export import _staged_path
from ..geometry import Mesh, TrackModel
from ..kn5 import surface_png
from ..ac_forest import render_meshes
from ..local_materials import alpha_for, normal_for, shader_for, texture_png
from .progress import checkpoint, update


VERSION = 7400
MAGIC = b"Kaydara FBX Binary  \x00\x1a\x00"
RECORD = struct.Struct("<IIIB")
END_RECORD = bytes(RECORD.size)
FOOTER_START = bytes.fromhex("fabcab09d0c8d466b176fb831cf7267e")
FOOTER_END = bytes.fromhex("f85a8c6adef5d97eece90ce3758f290b")


@dataclass(frozen=True)
class _Node:
    name: str
    properties: tuple = ()
    children: tuple[_Node, ...] = ()


@dataclass(frozen=True)
class _Id:
    value: int


@dataclass(frozen=True)
class _Array:
    kind: str
    values: object


def _write_property(file, value):
    if isinstance(value, _Id):
        file.write(struct.pack("<cq", b"L", value.value))
    elif isinstance(value, bool):
        file.write(struct.pack("<c?", b"C", value))
    elif isinstance(value, int):
        file.write(struct.pack("<ci", b"I", value))
    elif isinstance(value, float):
        file.write(struct.pack("<cd", b"D", value))
    elif isinstance(value, str):
        data = value.encode("utf-8")
        file.write(struct.pack("<cI", b"S", len(data)))
        file.write(data)
    elif isinstance(value, bytes):
        file.write(struct.pack("<cI", b"R", len(value)))
        file.write(value)
    elif isinstance(value, _Array):
        items = array(value.kind, value.values)
        if sys.byteorder != "little":
            items.byteswap()
        data = items.tobytes()
        compressed = zlib.compress(data, 3)
        encoding = int(len(compressed) < len(data))
        payload = compressed if encoding else data
        file.write(struct.pack("<cIII", value.kind.encode("ascii"), len(items), encoding, len(payload)))
        file.write(payload)
    else:
        raise TypeError(f"Unsupported FBX property {type(value).__name__}")


def _write_node(file, node, progress=None):
    checkpoint(progress)
    name = node.name.encode("ascii")
    start = file.tell()
    file.write(END_RECORD)
    file.write(name)
    properties_start = file.tell()
    for prop in node.properties:
        _write_property(file, prop)
    properties_size = file.tell() - properties_start
    for index, child in enumerate(node.children):
        if node.name == "Objects":
            update(progress, 92 * index / len(node.children), "正在转换 FBX 网格")
        _write_node(file, child, progress)
    if node.children:
        file.write(END_RECORD)
    end = file.tell()
    if end > 0xFFFFFFFF:
        raise ValueError("FBX 7.4 node offsets exceed the 4 GiB format limit")
    file.seek(start)
    file.write(RECORD.pack(end, len(node.properties), properties_size, len(name)))
    file.seek(end)


def _leaf(name, value):
    return _Node(name, (value,))


def _property(name, datatype, subtype, flags, *values):
    return _Node("P", (name, datatype, subtype, flags, *values))


def _global_settings():
    # FBX stores the front axis as +Z for this right-handed Y-up, -Z-forward scene.
    axes = {
        "UpAxis": 1, "UpAxisSign": 1, "FrontAxis": 2, "FrontAxisSign": 1,
        "CoordAxis": 0, "CoordAxisSign": 1, "OriginalUpAxis": 1, "OriginalUpAxisSign": 1,
    }
    definitions = [_property(name, "int", "Integer", "", value) for name, value in axes.items()]
    for name in ("UnitScaleFactor", "OriginalUnitScaleFactor"):
        definitions.append(_property(name, "double", "Number", "", 100.0))
    return _Node("GlobalSettings", children=(
        _leaf("Version", 1000),
        _Node("Properties70", children=tuple(definitions)),
    ))


def _geometry(mesh: Mesh, uid: _Id):
    positions = _Array("d", chain.from_iterable(mesh.positions))
    polygon_indices = (index for a, b, c in mesh.triangles for index in (a, b, -c - 1))
    normal_values = _Array("d", chain.from_iterable(mesh.normals))
    uv_values = _Array("d", chain.from_iterable(mesh.uvs))
    uv_indices = _Array("i", chain.from_iterable(mesh.triangles))
    normal_layer = _Node("LayerElementNormal", (0,), (
        _leaf("Version", 101),
        _leaf("Name", ""),
        _leaf("MappingInformationType", "ByVertice"),
        _leaf("ReferenceInformationType", "Direct"),
        _leaf("Normals", normal_values),
    ))
    uv_layer = _Node("LayerElementUV", (0,), (
        _leaf("Version", 101),
        _leaf("Name", "UVMap"),
        _leaf("MappingInformationType", "ByPolygonVertex"),
        _leaf("ReferenceInformationType", "IndexToDirect"),
        _leaf("UV", uv_values),
        _leaf("UVIndex", uv_indices),
    ))
    material_layer = _Node("LayerElementMaterial", (0,), (
        _leaf("Version", 101),
        _leaf("Name", ""),
        _leaf("MappingInformationType", "AllSame"),
        _leaf("ReferenceInformationType", "IndexToDirect"),
        _leaf("Materials", _Array("i", (0,))),
    ))
    layer_members = tuple(
        _Node("LayerElement", children=(_leaf("Type", layer.name), _leaf("TypedIndex", 0)))
        for layer in (normal_layer, uv_layer, material_layer)
    )
    return _Node("Geometry", (uid, mesh.name + "\0\1Geometry", "Mesh"), (
        _leaf("GeometryVersion", 124),
        _leaf("Vertices", positions),
        _leaf("PolygonVertexIndex", _Array("i", polygon_indices)),
        normal_layer,
        uv_layer,
        material_layer,
        _Node("Layer", (0,), (_leaf("Version", 100), *layer_members)),
    ))


def _material(material, uid, track=None):
    _, lighting = shader_for(track,material)
    return _Node("Material", (uid, material + "\0\1Material", ""), (
        _leaf("Version", 102),
        _leaf("ShadingModel", "phong"),
        _leaf("MultiLayer", 0),
        _Node("Properties70", children=(
            _property("DiffuseColor", "Color", "", "A", 1., 1., 1.),
            _property("DiffuseFactor", "double", "Number", "", 1.0),
            _property("SpecularColor", "Color", "", "A", 1., 1., 1.),
            _property("SpecularFactor", "double", "Number", "", lighting["ksSpecular"]),
            _property("Shininess", "double", "Number", "", lighting["ksSpecularEXP"]),
            _property("NormalMap", "Vector3D", "Vector", "A", 0., 0., 1.),
            *([_property("TransparentColor","Color","","A",1.,1.,1.),
               _property("TransparencyFactor","double","Number","",1.)] if alpha_for(track,material) else []),
        )),
    ))


def _scene(meshes,track=None):
    document_id = _Id(1)
    material_ids = {key: _Id(i) for i, key in enumerate(sorted({m.material for m in meshes}), 2)}
    objects = [_material(key, uid,track) for key, uid in material_ids.items()]
    connections = []
    layers = [(key,uid,"diffuse","DiffuseColor") for key,uid in material_ids.items()]
    layers.extend((key,uid,"normal_gl","NormalMap") for key,uid in material_ids.items() if normal_for(track,key))
    layers.extend((key,uid,"transparency","TransparentColor") for key,uid in material_ids.items() if alpha_for(track,key))
    for i, (key, material_id, channel, property_name) in enumerate(layers):
        texture_id, video_id = _Id(50+i*2), _Id(51+i*2)
        image_id = key + {"diffuse":"", "normal_gl":"_nm", "transparency":"_transparency"}[channel]
        name = image_id + ".png"
        objects.extend((
            _Node("Video", (video_id, image_id + "\0\1Video", "Clip"), (
                _leaf("Type", "Clip"), _leaf("Filename", name), _leaf("RelativeFilename", name),
                _leaf("Content", texture_png(track,key,channel)),
            )),
            _Node("Texture", (texture_id, image_id + "\0\1Texture", ""), (
                _leaf("Type", "TextureVideoClip"), _leaf("Version", 202),
                _leaf("TextureName", image_id + "\0\1Texture"), _leaf("Media", image_id + "\0\1Video"),
                _leaf("FileName", name), _leaf("RelativeFilename", name),
                _Node("ModelUVTranslation", (0., 0.)), _Node("ModelUVScaling", (1., 1.)),
            )),
        ))
        connections.extend((_Node("C", ("OO", video_id, texture_id)),
                            _Node("C", ("OP", texture_id, material_id, property_name))))
    for i, mesh in enumerate(meshes, 100):
        geometry_id, model_id = _Id(2 * i), _Id(2 * i + 1)
        objects.append(_geometry(mesh, geometry_id))
        objects.append(_Node("Model", (model_id, mesh.name + "\0\1Model", "Mesh"), (
            _leaf("Version", 232), _leaf("Shading", True), _leaf("Culling", "CullingOff"),
        )))
        connections.extend((
            _Node("C", ("OO", geometry_id, model_id)),
            _Node("C", ("OO", model_id, _Id(0))),
            _Node("C", ("OO", material_ids[mesh.material], model_id)),
        ))
    return (
        _Node("FBXHeaderExtension", children=(
            _leaf("FBXHeaderVersion", 1003),
            _leaf("FBXVersion", VERSION),
            _leaf("EncryptionType", 0),
            _leaf("Creator", "TrackWorm"),
        )),
        _global_settings(),
        _Node("Documents", children=(
            _leaf("Count", 1),
            _Node("Document", (document_id, "Scene", "Scene"), (
                _Node("Properties70"),
                _leaf("RootNode", _Id(0)),
            )),
        )),
        _Node("References"),
        _Node("Definitions", children=(
            _leaf("Version", 100),
            _leaf("Count", len(objects)),
            *(_Node("ObjectType", (name,), (_leaf("Count", count),))
              for name, count in (("Geometry", len(meshes)), ("Model", len(meshes)),
                                  ("Material", len(material_ids)), ("Texture", len(layers)),
                                  ("Video", len(layers)))),
        )),
        _Node("Objects", children=tuple(objects)),
        _Node("Connections", children=tuple(connections)),
    )


def export_fbx(track: TrackModel, destination: Path, *, progress=None) -> dict:
    """Write metric Y-up FBX with one editable mesh per populated source mesh."""
    meshes = tuple(mesh for mesh in render_meshes(track,progress) if len(mesh.triangles))
    if not meshes:
        raise ValueError("FBX export requires at least one triangle")
    update(progress, 0, "正在准备 FBX 模型")
    with _staged_path(destination, ".fbx") as staged:
        with staged.open("wb") as file:
            file.write(MAGIC)
            file.write(struct.pack("<I", VERSION))
            for node in _scene(meshes,track):
                _write_node(file, node, progress)
            file.write(END_RECORD)
            file.write(FOOTER_START)
            file.write(bytes(4))
            file.write(bytes(16 - file.tell() % 16))
            file.write(struct.pack("<I", VERSION))
            file.write(bytes(120))
            file.write(FOOTER_END)
        checkpoint(progress)
    update(progress, 100, "FBX 模型已写出")
    return {
        "path": str(Path(destination).resolve()),
        "vertices": sum(len(mesh.positions) for mesh in meshes),
        "triangles": sum(len(mesh.triangles) for mesh in meshes),
        "meshes": len(meshes),
    }
