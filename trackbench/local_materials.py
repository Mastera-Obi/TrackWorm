"""Project-bound local AC textures. Public builds contain no imported game resources."""
import base64
from functools import lru_cache
from io import BytesIO
import math
import struct

import numpy as np
from PIL import Image

from .materials import LOCAL_TREE_MATERIALS, MATERIALS, has_surface_normal, is_road, shader_settings
from .surface_textures import surface_dds, surface_png


def normalized_png(data, *, normal=False, flip_green=False, limit=512):
    with Image.open(BytesIO(data)) as image:
        if image.width*image.height>72_000_000:
            raise ValueError("本机纹理尺寸过大。")
        image=image.convert("RGB" if normal else "RGBA")
        image.thumbnail((limit,limit),Image.Resampling.LANCZOS)
        if normal:
            rgb=np.asarray(image,dtype=np.float32)/127.5-1
            if flip_green: rgb[:,:,1]*=-1
            rgb/=np.maximum(1.e-6,np.linalg.norm(rgb,axis=2,keepdims=True))
            image=Image.fromarray(np.uint8(np.clip(128+127.5*rgb,0,255)))
        elif image.getchannel("A").getextrema()==(255,255):
            image=image.convert("RGB")
        stream=BytesIO(); image.save(stream,format="PNG",compress_level=5)
        return base64.b64encode(stream.getvalue()).decode("ascii")


def validate_local_assets(assets):
    if not isinstance(assets,dict) or set(assets)-{"materials","forest"}:
        raise ValueError("无效的本机素材记录。")
    records=assets.get("materials",{})
    if not isinstance(records,dict) or len(records)>18:
        raise ValueError("无效的本机材质表。")
    for key,record in records.items():
        if (key not in MATERIALS or not isinstance(record,dict) or "diffuse" not in record
                or type(record.get("alpha_test",False)) is not bool or not isinstance(record.get("source",""),str)):
            raise ValueError("无效的本机材质。")
        for channel in ("diffuse","normal_gl"):
            if channel not in record: continue
            value=record[channel]
            if not isinstance(value,str) or len(value)>8_000_000: raise ValueError("本机纹理过大。")
            payload=base64.b64decode(value,validate=True)
            with Image.open(BytesIO(payload)) as im:
                if im.format!="PNG" or max(im.size)>1024: raise ValueError("本机材质需要不大于 1024 像素的 PNG。")
    if "forest" in assets:
        from .ac_forest import validate_forest
        validate_forest(assets["forest"],records)
    return assets


def overrides(track):
    return getattr(track,"local_assets",{}).get("materials",{})


def shader_for(track,key):
    record=overrides(track).get(key)
    if not record:return shader_settings(key)
    if key in LOCAL_TREE_MATERIALS:
        if record.get("alpha_test"):
            shader,props=shader_settings("leaf_cards")
        elif record.get("normal_gl"):
            shader,props=shader_settings("terrain")
        else:
            shader,props=shader_settings("bark")
    else:
        shader,props=shader_settings(key)
        if not record.get("normal_gl"):
            shader="ksPerPixel"
    props=props.copy()
    for name,value in record.get("shader_properties",{}).items():
        if name in props and type(value) in (int,float) and math.isfinite(value):
            props[name]=max(0.,min(128.,value))
    if record.get("alpha_test"):
        props["ksAlphaRef"]=max(.1,min(.75,props.get("ksAlphaRef",.43) or .43))
    return shader,props


def normal_for(track,key):
    record=overrides(track).get(key)
    return bool(record.get("normal_gl")) if record else has_surface_normal(key)


def alpha_for(track,key):
    record=overrides(track).get(key)
    return bool(record.get("alpha_test")) if record else key=="leaf_cards"


@lru_cache(maxsize=12)
def _channel(image64,channel):
    payload=base64.b64decode(image64,validate=True)
    if channel in ("diffuse","normal_gl"):return payload
    with Image.open(BytesIO(payload)) as image:
        if channel in ("opacity","transparency"):
            data=image.convert("RGBA").getchannel("A")
            if channel=="transparency": data=data.point(lambda n:255-n)
        elif channel=="normal":
            r,g,b=image.convert("RGB").split()
            data=Image.merge("RGB",(r,g.point(lambda n:255-n),b))
        else:
            data=image.convert("L")
        stream=BytesIO();data.save(stream,format="PNG")
        return stream.getvalue()


def texture_png(track,key,channel="diffuse"):
    record=overrides(track).get(key)
    if not record:return surface_png(key,channel)
    source="normal_gl" if channel in ("normal","normal_gl") else "diffuse"
    return _channel(record[source],channel)


@lru_cache(maxsize=12)
def _compressed(png,alpha,normal):
    with Image.open(BytesIO(png)) as im:
        image=im.convert("RGBA" if alpha or normal else "RGB")
    size=tuple(1<<max(0,round(math.log2(n))) for n in image.size)
    if size!=image.size:image=image.resize(size,Image.Resampling.LANCZOS)
    mips=max(size).bit_length()
    chunks=[]
    coverage=float(np.mean(np.asarray(image)[:,:,3]>=110)) if alpha else 0.
    while True:
        io=BytesIO()
        # Store tangent normals losslessly so the neutral vector remains exactly neutral.
        image.save(io,format="DDS",**({} if normal else {"pixel_format":"DXT5" if alpha else "DXT1"}))
        block=io.getvalue()
        if not chunks:
            h=list(struct.unpack("<31I",block[4:128]));h[1]|=0x20000;h[6]=mips;h[26]|=0x400008
            chunks.append(b"DDS "+struct.pack("<31I",*h))
        chunks.append(block[128:])
        if image.size==(1,1): break
        image=image.resize(tuple(max(1,d//2) for d in image.size),Image.Resampling.BOX)
        if alpha and min(image.size)>=4:
            a=np.asarray(image.getchannel("A"))
            cutoff=float(np.quantile(a,1-coverage))
            if cutoff>1 and .02<coverage<.98:
                image.putalpha(Image.fromarray(np.uint8(np.clip(a*min(1.65,max(.82,110/cutoff)),0,255))))
    return b"".join(chunks)


def texture_dds(track,key,channel="diffuse"):
    if key not in overrides(track):return surface_dds(key,channel)
    return _compressed(texture_png(track,key,channel),alpha_for(track,key) and channel=="diffuse",channel=="normal")
