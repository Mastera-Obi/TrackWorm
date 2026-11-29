"""Fit an embedded copy of a suitable road material from the user's installed AC tracks."""

from dataclasses import replace
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import base64
import hashlib
import re

import numpy as np
from PIL import Image

from .ac_assets import ac_kn5_files, read_kn5
from .backend.progress import checkpoint
from .materials import is_road


_ROAD = re.compile(r"asph|asfal|ashpalt|tarmac|pavement|strada|(?:^|[^a-z])road(?:[^a-z]|$)",re.I)
_AVOID = re.compile(r"grass|graveltrap|kerb|curb|guard|barrier|sign|pitlane|pit_lane|gridline|"
                    r"marking|decal|stripe|sidewalk|wall|rock_road|white_line|billboard|puddle|rubber",re.I)
_SHADER = ("ksAmbient","ksDiffuse","ksSpecular","ksSpecularEXP","fresnelC","fresnelEXP","fresnelMaxLevel")


def _candidate_materials(doc, kind):
    groups = {}
    for node in doc.meshes:
        if not (node.active and node.visible and node.renderable):
            continue
        mat = doc.materials[node.material_id]
        diffuse = mat.textures.get("txDiffuse","")
        token = mat.name+" "+diffuse
        if mat.blend or mat.alpha_test or not diffuse or _AVOID.search(token):
            continue
        physical = re.match(r"^\d+(?:road|asph|concrete|gravel)",node.name,re.I)
        if kind == "road_gravel":
            matches = re.search(r"gravel|dirtroad|unpaved",token,re.I)
        elif kind == "road_concrete":
            matches = re.search(r"concrete|cement|beton",token,re.I)
        else:
            matches = (_ROAD.search(token) or physical) and not re.search(r"gravel|cement|concrete|dirt",token,re.I)
        if not matches:
            continue
        direct = mat.textures.get("txNormal","")
        slots = None
        if direct and "flat" not in direct.casefold() and mat.properties.get("nmObjectSpace",0)<.5:
            slots = ("txNormal", None)
        elif mat.textures.get("txNormalDetail") and mat.textures.get("txDetail"):
            slots = ("txNormalDetail","txDetail")
        elif mat.textures.get("txDetailNM"):
            clean = next((key for key in ("txDetailR","txDetailG","txDetailB","txDetailA") if mat.textures.get(key)
                        and not re.search(r"line|paint|mark|kerb|concrete",mat.textures[key],re.I)),None)
            if clean:
                slots = ("txDetailNM",clean)
        if slots is None or "flat" in mat.textures[slots[0]].casefold():
            continue
        if node.material_id not in groups:
            groups[node.material_id] = (slots,[])
        groups[node.material_id][1].append(node)
    def rank(item):
        mid,(slots,nodes) = item
        material = doc.materials[mid]
        # Verified unpainted dual-channel mapping on the Wutong/Pingshan road; other machines
        # use the same sampler/UV/image checks on any available circuit.
        return (material.name.casefold()=="v23_surface_pingshan", slots[0]=="txNormal",
                sum(m.index_count for m in nodes))
    yield from sorted(groups.items(),key=rank,reverse=True)


def _uv_period(doc, nodes):
    for mesh in sorted(nodes,key=lambda m:m.index_count,reverse=True)[:4]:
        verts,ids = doc.geometry(mesh)
        sample = verts[ids[::max(1,len(ids)//1500)]].astype(float)
        p = sample[:,:,0:3]
        edge = p[:,1:]-p[:,:1]
        normal = np.cross(edge[:,0],edge[:,1])
        uv = sample[:,:,6:8]
        change = uv[:,1:]-uv[:,:1]
        good = ((np.abs(normal[:,1]) > np.maximum(1e-6,.55*np.linalg.norm(normal,axis=1))) &
                (np.abs(np.linalg.det(change))>1e-8))
        if not good.any():
            continue
        deriv = np.linalg.solve(change[good],edge[good])
        scales = np.linalg.norm(deriv,axis=2)
        scales = scales[(scales.min(axis=1)>.1) & (scales.max(axis=1)<850)]
        if len(scales):
            digest = hashlib.sha256(verts.tobytes()+ids.tobytes()).hexdigest()
            return mesh.name, np.median(scales,axis=0), len(scales), digest
    raise ValueError("源车行面缺少可测量的 UV。")


def _image(raw):
    with Image.open(BytesIO(raw)) as image:
        if max(image.size)>16384 or image.width*image.height>40_000_000 or min(image.size)<8:
            raise ValueError("源贴图尺寸不适合平铺。")
        image.thumbnail((2048,2048), Image.Resampling.LANCZOS)
        return image.convert("RGB")


def _patch(image, atlas=False):
    """Exclude graphics, baked paint, seams and unusual atlas panels before repeating a crop."""
    small = np.asarray(image.resize((192,192),Image.Resampling.BOX)).astype(float)
    level = small.mean(axis=2)
    target = float(np.quantile(level,.38))
    yellow = (small[:,:,0] > small[:,:,2]+32) & (small[:,:,1]>small[:,:,2]+17)
    bright = level > max(153.,target+43.)
    flags = yellow | bright | (np.ptp(small,axis=2)>45)
    def acceptable(mask):
        return (mask.mean()<.003 and mask.mean(axis=0).max()<.09 and mask.mean(axis=1).max()<.09)
    spread = max(np.ptp(np.quantile(level,.5,axis=n)) for n in (0,1))
    if not atlas and acceptable(flags) and spread < 38 and 22<target<190:
        return (0.,0.,1.,1.)
    best = None
    for side in (64,46,32):
        for y in range(1,192-side,8):
            for x in range(1,192-side,8):
                window = level[y:y+side,x:x+side]
                if not acceptable(flags[y:y+side,x:x+side]) or window.std()<.65:
                    continue
                edge = np.mean(abs(window[0]-window[-1]))+np.mean(abs(window[:,0]-window[:,-1]))
                row = np.mean(window,axis=0); col = np.mean(window,axis=1)
                contrast = max(np.ptp(row),np.ptp(col))
                if contrast>34 or not 22<window.mean()<190:
                    continue
                score = edge*.3 + abs(window.mean()-target)*.5 + contrast*.22 - side*.11
                if best is None or score < best[0]:
                    best = score,(x/192,y/192,(x+side)/192,(y+side)/192)
        if best:
            return best[1]
    raise ValueError("路面包含不可安全重复的车道线或图集图案。")


def _crop(image, uv):
    left,top,right,bottom = uv
    w,h = image.size
    return image.crop((round(left*w),round(top*h),round(right*w),round(bottom*h)))


def _png(image):
    stream = BytesIO()
    image.save(stream,format="PNG",compress_level=4)
    return base64.b64encode(stream.getvalue()).decode("ascii")


def _filters(doc, mid, nodes, slots):
    mat = doc.materials[mid]
    node, period, sample_count, mesh_hash = _uv_period(doc,nodes)
    normal_slot, detail_slot = slots
    names = {key:mat.textures[key] for key in ("txDiffuse",normal_slot) + ((detail_slot,) if detail_slot else ())}
    blobs = {key:doc.texture_bytes(name) for key,name in names.items()}
    diffuse = _image(blobs["txDiffuse"])
    tile = _patch(diffuse, bool(detail_slot))
    diffuse = _crop(diffuse,tile)
    diffuse.thumbnail((1024,1024),Image.Resampling.LANCZOS)
    normal = _image(blobs[normal_slot])
    if detail_slot:
        # Multilayer circuits supply a broad diffuse atlas plus a neutral asphalt detail plate.
        # Use the unpainted plate's own aggregate contrast, keeping the cropped base colour.
        detail = _image(blobs[detail_slot])
        grain = np.asarray(detail.resize(diffuse.size,Image.Resampling.LANCZOS)).astype(np.float32)
        ratio = np.clip(grain/np.maximum(12.,np.median(grain,axis=(0,1))),.55,1.5)
        diffuse = Image.fromarray(np.uint8(np.clip(np.asarray(diffuse)*ratio,0,255)))
    else:
        normal = _crop(normal,tile)
    normal.thumbnail((1024,1024),Image.Resampling.LANCZOS)
    vector = np.asarray(normal).astype(np.float32)/127.5-1.
    if np.mean(vector[:,:,2]) < .35 or np.std(vector[:,:,0:2],axis=(0,1)).max()<.003:
        raise ValueError("源法线未包含可用的切线空间细节。")
    vector[:,:,1] *= -1
    vector /= np.maximum(np.linalg.norm(vector,axis=2,keepdims=True),1e-7)
    normal_gl = Image.fromarray(np.uint8(np.clip(np.rint(127.5+127.5*vector),0,255)))
    width,height = tile[2]-tile[0],tile[3]-tile[1]
    physical = np.asarray(period)*[width,height]
    props = {k:float(mat.properties[k]) for k in _SHADER if k in mat.properties and np.isfinite(mat.properties[k])}
    # When reducing a multilayer shader to two samplers, keep dry asphalt's highlights conservative.
    if detail_slot:
        props["ksSpecular"] = min(props.get("ksSpecular",.012),.03)
        props["fresnelMaxLevel"] = min(props.get("fresnelMaxLevel",.015),.025)
    record = {"diffuse":_png(diffuse),"normal_gl":_png(normal_gl),"shader_properties":props,"alpha_test":False}
    summary = {"mode":"local_ac","material":mat.name,"node":node,"mesh_geometry_sha256":mesh_hash,
               "shader":mat.shader,"diffuse":names["txDiffuse"],
               "normal":names[normal_slot],"texture_slots":names,"texture_sha256":{
                   key:hashlib.sha256(value).hexdigest() for key,value in blobs.items()},
               "uv_period_m":[round(float(v),5) for v in physical],
               "original_uv_period_m":[round(float(v),5) for v in period],"uv_triangle_samples":sample_count,
               "uv_crop":[round(v,6) for v in tile],"image_size":list(diffuse.size),
               "normal_size":list(normal_gl.size),"filter":"neutral asphalt sample" if width<.999 else "unpainted tile"}
    return record,summary


@lru_cache(maxsize=6)
def _from_file(path,size,mtime,kind):
    doc = read_kn5(path)
    for mid,(slots,nodes) in _candidate_materials(doc,kind):
        try:
            return _filters(doc,mid,nodes,slots)
        except (ValueError,OSError,NotImplementedError,Image.DecompressionBombError,np.linalg.LinAlgError):
            continue
    return None


def _files(root, selected):
    if selected:
        yield from ac_kn5_files(root,selected)
        return
    seen = set()
    for name in ("sanzhoutian_v25",None):
        for path in ac_kn5_files(root,name):
            if path not in seen:
                seen.add(path)
                yield path


def road_material_choices(ac_root):
    if not ac_root:
        return []
    tracks = Path(ac_root)/"content"/"tracks"
    if not tracks.is_dir():
        return []
    return [{"id":p.name,"label":p.name} for p in sorted(tracks.iterdir(), key=lambda d:d.name.casefold())
            if p.is_dir() and not p.name.startswith("tw_") and next(p.glob("*.kn5"),None) is not None]


def apply_local_road(model, scene, ac_root, settings, progress=None):
    road_keys = {m.material for m in model.meshes if is_road(m.material)}
    if not road_keys or not ac_root or settings.scenery_assets=="bundled":
        return model,{"mode":"bundled","reason":"未启用本机 AC 路面或工程中无机动车道。"}
    # A scene's original road physics material is common to its separate road levels.
    kind = next(iter(sorted(road_keys)))
    source = None
    for path in _files(ac_root, settings.asset_track):
        checkpoint(progress)
        try:
            stat = path.stat()
            source = _from_file(path,stat.st_size,stat.st_mtime_ns,kind)
        except (OSError,ValueError):
            continue
        if source:
            break
    if not source:
        return model,{"mode":"bundled","reason":"所选本机赛道没有可平铺的同类行驶面及有效法线。"}
    entry,proof = source
    record = dict(entry)
    summary = {**proof,"track":path.parent.name,"kn5":path.name,"kn5_size_bytes":stat.st_size,
               "resource_use":"从本机已安装赛道提取，使用或分享导出的素材须遵循原作者许可。"}
    record["source"] = f"{summary['track']}/{path.name} · {summary['material']} · {summary['diffuse']}"
    assets = dict(model.local_assets)
    local = dict(assets.get("materials",{}))
    for key in road_keys:
        local[key] = record
    assets["materials"] = local
    du,dv = summary["uv_period_m"]
    parts = []
    for mesh in model.meshes:
        checkpoint(progress)
        if mesh.material in road_keys:
            # Orient the sampled tile consistently across intersections and grade-separated decks.
            uv = tuple((x/du,z/dv) for x,_,z in mesh.positions)
            mesh = replace(mesh,uvs=uv)
        parts.append(mesh)
    scene["local_road_material"] = summary
    surface = scene.get("surface_materials",{}).get("road")
    if isinstance(surface,dict):
        surface.update(source=record["source"],texture_size_px=max(proof["image_size"]),
                       texture_dimensions_px=proof["image_size"],uv_period_m=summary["uv_period_m"],
                       shader_properties={**surface.get("shader_properties",{}),**record["shader_properties"]})
    return replace(model,meshes=tuple(parts),local_assets=assets),summary
