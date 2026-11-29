"""Read selected static meshes and embedded textures from locally installed AC tracks."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import struct

import numpy as np


@dataclass(frozen=True)
class TextureRecord:
    name: str
    offset: int
    size: int


@dataclass(frozen=True)
class MaterialRecord:
    name: str
    shader: str
    properties: dict
    textures: dict
    blend: int
    alpha_test: bool


@dataclass(frozen=True)
class MeshRecord:
    name: str
    material_id: int
    vertex_count: int
    index_count: int
    visible: bool
    renderable: bool
    active: bool
    transform: np.ndarray
    vertex_offset: int
    index_offset: int
    parent: str


@dataclass
class KN5:
    path: Path
    textures: dict
    materials: tuple
    meshes: tuple

    def texture_bytes(self, name):
        tex = self.textures.get(name)
        if tex is None:
            tex = next((record for key,record in self.textures.items() if key.casefold()==name.casefold()),None)
        if tex is None or not 0 < tex.size <= 96*1024**2:
            raise ValueError("未找到可读取的内嵌贴图。")
        with self.path.open("rb") as stream:
            stream.seek(tex.offset)
            value = stream.read(tex.size)
        if len(value) != tex.size:
            raise ValueError("本机材质文件已更改。")
        return value

    def geometry(self, mesh):
        with self.path.open("rb") as stream:
            stream.seek(mesh.vertex_offset)
            raw = stream.read(mesh.vertex_count*44)
            stream.seek(mesh.index_offset)
            ids = stream.read(mesh.index_count*2)
        vertices = np.frombuffer(raw,"<f4").reshape(mesh.vertex_count,11).copy()
        if mesh.index_count%3 or len(ids)!=mesh.index_count*2:
            raise ValueError("本机网格三角面不完整。")
        faces = np.frombuffer(ids,"<u2").reshape(-1,3)
        if (faces.size and int(faces.max())>=len(vertices)) or not np.isfinite(vertices).all():
            raise ValueError("本机网格的坐标或顶点索引无效。")
        basis = mesh.transform[:3,:3]
        vertices[:,:3] = vertices[:,:3] @ basis + mesh.transform[3,:3]
        try:
            normal_basis = np.linalg.inv(basis).T
        except np.linalg.LinAlgError as error:
            raise ValueError("本机网格没有可用的空间变换。") from error
        for start,matrix in ((3,normal_basis),(8,basis)):
            direction = vertices[:,start:start+3] @ matrix
            vertices[:,start:start+3] = direction/np.maximum(np.linalg.norm(direction,axis=1)[:,None],1e-12)
        if np.linalg.det(basis)<0:
            faces = faces[:,[0,2,1]]
        return vertices,faces


class _Reader:
    def __init__(self, stream, size):
        self.stream = stream
        self.size = size

    def read(self, count):
        value = self.stream.read(count)
        if len(value)!=count:
            raise ValueError("KN5 记录不完整。")
        return value

    def unpack(self, fmt):
        return struct.unpack("<"+fmt,self.read(struct.calcsize("<"+fmt)))

    def count(self, maximum):
        value, = self.unpack("I")
        if value>maximum:
            raise ValueError("KN5 记录数量超出支持范围。")
        return value

    def skip(self, size):
        start = self.stream.tell()
        if size<0 or start+size>self.size:
            raise ValueError("KN5 数据长度无效。")
        self.stream.seek(size,1)
        return start

    def string(self):
        return self.read(self.count(16384)).decode("utf-8",errors="replace")


@lru_cache(maxsize=12)
def _read_index(path, size, timestamp):
    with path.open("rb") as stream:
        r = _Reader(stream,size)
        if r.read(6)!=b"sc6969":
            raise ValueError("本机文件不是可读取的 KN5 模型。")
        version, = r.unpack("I")
        if version not in (5,6):
            raise ValueError("目前支持标准 KN5 v5/v6。")
        if version==6:
            r.skip(4)
        textures = {}
        for _ in range(r.count(65536)):
            r.skip(4)
            name = r.string()
            length, = r.unpack("I")
            offset = r.skip(length)
            if length:
                textures[name] = TextureRecord(name,offset,length)
        materials = []
        for _ in range(r.count(65536)):
            name,shader = r.string(),r.string()
            blend,alpha,_ = r.unpack("BBi")
            properties = {}
            for _ in range(r.count(4096)):
                key = r.string()
                properties[key], = r.unpack("f")
                r.skip(36)
            slots = {}
            for _ in range(r.count(256)):
                slot = r.string()
                r.skip(4)
                slots[slot] = r.string()
            materials.append(MaterialRecord(name,shader,properties,slots,blend,bool(alpha)))
        meshes = []
        identity = np.eye(4,dtype=float)
        branch = [(1,identity,True,"")]
        total = 0
        while branch:
            remaining,matrix,active,parent = branch.pop()
            if remaining>1:
                branch.append((remaining-1,matrix,active,parent))
            total += 1
            if total>500000 or len(branch)>512:
                raise ValueError("KN5 节点树过大。")
            kind, = r.unpack("I")
            name = r.string()
            children = r.count(500000)
            enabled, = r.unpack("B")
            active = active and bool(enabled)
            if kind==1:
                local = np.array(r.unpack("16f")).reshape(4,4)
                matrix = local @ matrix
            elif kind in (2,3):
                _,visible,_ = r.unpack("3B")
                if kind == 3:
                    for _ in range(r.count(8192)):
                        r.string()
                        r.skip(64)
                nv = r.count(4_000_000)
                vo = r.skip(nv*(44 if kind==2 else 76))
                ni = r.count(24_000_000)
                io = r.skip(ni*2)
                mat_id, = r.unpack("I")
                if kind==2:
                    r.skip(28)
                    renderable, = r.unpack("B")
                    if mat_id < len(materials) and nv and ni:
                        meshes.append(MeshRecord(name,mat_id,nv,ni,bool(visible),bool(renderable),active,
                                                 matrix,vo,io,parent))
                else:
                    r.skip(12)
            else:
                raise ValueError("KN5 包含未支持的节点类型。")
            if children:
                branch.append((children,matrix,active,name))
    return KN5(path,textures,tuple(materials),tuple(meshes))


def read_kn5(path):
    path = Path(path).resolve()
    stat = path.stat()
    return _read_index(path,stat.st_size,stat.st_mtime_ns)


_DEFAULT_TRACKS = ("magione", "drift", "imola", "ks_vallelunga", "ks_highlands", "mugello",
                   "spa", "ks_brands_hatch", "ks_silverstone", "trento-bondone")


def ac_kn5_files(ac_root, track=None):
    """Yield major local circuit KN5s first, skipping this tool's generated tracks."""
    if not ac_root:
        return
    tracks = Path(ac_root).resolve()/"content"/"tracks"
    if not tracks.is_dir():
        return
    try:
        folders = {p.name:p for p in tracks.iterdir() if p.is_dir() and p.resolve().is_relative_to(tracks)}
    except OSError:
        return
    if track and track not in ("auto","bundled"):
        if track not in folders:
            return
        order = [track]
    else:
        order = dict.fromkeys((*_DEFAULT_TRACKS,*sorted(folders)))
    for name in order:
        folder = folders.get(name)
        if folder is None or name.startswith("tw_") or any((folder/marker).exists() for marker in
                                                (".trackworm-install.json",".trackworkbench-install.json")):
            continue
        try:
            files = [p for p in folder.glob("*.kn5") if p.is_file() and p.resolve().is_relative_to(folder)]
            def rank(p):
                return (p.stem.casefold()!=name.casefold(), bool(re.fullmatch(r"\d+",p.stem)),
                        -p.stat().st_size, p.name.casefold())
            yield from sorted(files,key=rank)
        except OSError:
            continue
