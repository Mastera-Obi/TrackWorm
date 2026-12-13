"""Repeatable surface maps shared by KN5, editable exports and studio swatches."""

from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
import random
import struct
import zlib

import numpy as np
from PIL import Image

from .materials import GROUND_MATERIALS, MATERIALS, ROAD_MATERIALS, SURFACE_PHOTOS, has_surface_normal, is_road, shader_settings


_PHOTOS=Path(__file__).resolve().parent/"studio"/"web"/"surfaces"
_PHOTO_MAPS={"stone":"rock","leaf_cards":"foliage", "bark":"bark", **{key:source["basename"] for key,source in SURFACE_PHOTOS.items()}}


@lru_cache(maxsize=20)
def _photo(name, mode):
    with Image.open(_PHOTOS / (name+".webp")) as image:
        return np.asarray(image.convert(mode))


def _rgb8(values):
    return np.clip(np.rint(values), 0., 255.).astype(np.uint8)


@lru_cache(maxsize=8)
def _other_map(key):
    # Preserve established colors and patterns of terrain, paint and furniture.
    _, base, grain, _ = MATERIALS[key]
    rng = random.Random(key)
    field = {(x,y):rng.uniform(-1.,1.) for x in range(8) for y in range(8)}
    # Advance the legacy lattice's unused stone palette before sampling fine grain.
    for _ in range(16*16*3):
        rng.random()
    pixels = np.empty((64,64,3),dtype=np.uint8)
    for y in range(64):
        for x in range(64):
            a, b = x//8, y//8
            u, v = (x%8)/8, (y%8)/8
            u, v = u*u*(3.-2.*u), v*v*(3.-2.*v)
            left = field[a,b]*(1.-u) + field[(a+1)%8,b]*u
            right = field[a,(b+1)%8]*(1.-u) + field[(a+1)%8,(b+1)%8]*u
            m = left*(1.-v) + right*v
            shade = rng.uniform(-grain,grain)
            if key in ("paint", "paint_yellow"):
                shade -= 26*max(0., m+.3) + (rng.uniform(25,80) if rng.random()<.09 else 0)
            elif key == "rail":
                shade += 22*m
            elif key == "terrain":
                shade += 13*m + 5*math.sin(2*math.pi*(x+y*2)/8+m)
            elif key == "ground_earth":
                shade += 19*m - 5*abs(math.sin(2*math.pi*(x-y)/32+m))
            elif key == "ground_rock":
                strata = math.sin(2*math.pi*(x+2*y)/32+1.35*m)
                shade += 19*m-16*max(0.,1-abs(strata)*5)+4*strata
            pixels[y,x] = [min(255,max(0,round(c+shade))) for c in base]
    return pixels


@lru_cache(maxsize=2)
def _forest_albedo(key):
    # Shade the understorey of each atlas cell separately, preserving opacity
    # and the source pixels used to test coverage through all mip levels.
    if key == "terrain":
        grass = _photo("grass","RGB").astype(np.float32)
        return _rgb8((grass - [90,105,56])*1.24 + [74,89,58])
    rgba = _photo("foliage","RGBA").copy()
    half = rgba.shape[0]//2
    exposure = np.linspace(1.04,.55,half,dtype=np.float32)[:,None,None]
    for n, tint in enumerate(((.74,.83,.97),(.87,.84,1.01),(.71,.79,.94),(.85,.88,.96))):
        i,j = divmod(n,2)
        cell = rgba[i*half:(i+1)*half,j*half:(j+1)*half,:3]
        rgb = cell.astype(np.float32)
        luma = rgb[:,:,1:2]
        # Retain the photographic shadows and remove the yellow backlight cast.
        cell[:] = _rgb8((rgb*.84 + luma*.16)*exposure*np.asarray(tint,dtype=np.float32))
    return rgba


def _rgb_map(key, channel):
    if key in _PHOTO_MAPS:
        name = _PHOTO_MAPS[key]
        if channel == "diffuse":
            if key in ("terrain","leaf_cards"):
                return _forest_albedo(key)
            return _photo(name, "RGB")
        if key=="leaf_cards" and channel in ("opacity","transparency"):
            alpha=_photo(name,"RGBA")[:,:,3]
            return np.repeat((alpha if channel=="opacity" else 255-alpha)[:,:,None],3,axis=2)
        if has_surface_normal(key) and channel in ("normal", "normal_gl"):
            normal = _photo(name+"-normal", "RGB")
            if channel == "normal_gl":
                return normal
            normal = normal.copy()
            normal[:,:,1] = 255-normal[:,:,1]
            return normal
        if is_road(key) and channel == "height":
            return np.repeat(_photo(name+"-height","L")[:,:,None],3,axis=2)
    elif channel == "diffuse":
        return _other_map(key)
    raise KeyError((key,channel))


def _bgra(rgb):
    pixels = np.empty((*rgb.shape[:2],4),dtype=np.uint8)
    pixels[:,:,:3] = rgb[:,:,:3][:,:,::-1]
    pixels[:,:,3] = rgb[:,:,3] if rgb.shape[2]==4 else 255
    return pixels.tobytes()


def surface_pixels(material, channel="diffuse"):
    rgb = _rgb_map(material,channel)
    return rgb.shape[0], _bgra(rgb)


def _png(rgb):
    if rgb.shape[2]==4:
        output=BytesIO()
        Image.fromarray(rgb).save(output,format="PNG",compress_level=5)
        return output.getvalue()
    height,width = rgb.shape[:2]
    rows = np.zeros((height,1+width*3),dtype=np.uint8)
    # Sub filtering compresses gently varying neutral stone and normal maps well.
    rows[:,0] = 1
    rows[:,1:4] = rgb[:,0]
    rows[:,4:] = (rgb[:,1:]-rgb[:,:-1]).reshape(height,-1)
    def chunk(kind, data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
    header = struct.pack(">2I5B",width,height,8,2,0,0,0)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)+chunk(b"IDAT",zlib.compress(rows.tobytes(),5))+chunk(b"IEND",b"")


@lru_cache(maxsize=18)
def surface_png(material, channel="diffuse"):
    return _png(_rgb_map(material,channel))


@lru_cache(maxsize=10)
def surface_dds(material, channel="diffuse"):
    rgb = _rgb_map(material,channel)
    side = rgb.shape[0]
    header = [124,0x2100F,side,side,side*4,0,side.bit_length(),*([0]*11),
              32,0x41,0,32,0xFF0000,0xFF00,0xFF,0xFF000000,0x401008,0,0,0,0]
    chunks = [b"DDS "+struct.pack("<31I",*header)]
    coverage = float(np.mean(rgb[:,:,3] >= 110)) if rgb.shape[2]==4 else None
    while True:
        if coverage is not None:
            encoded=BytesIO()
            Image.fromarray(rgb).save(encoded,format="DDS",pixel_format="DXT5")
            payload=encoded.getvalue()
            if len(chunks)==1:
                compressed=list(struct.unpack("<31I",payload[4:128]))
                compressed[1]|=0x20000
                compressed[6]=side.bit_length()
                compressed[26]|=0x400008
                chunks[0]=b"DDS "+struct.pack("<31I",*compressed)
            chunks.append(payload[128:])
        else:
            chunks.append(_bgra(rgb))
        if rgb.shape[0] == 1:
            break
        half = rgb.shape[0]//2
        group=rgb.reshape(half,2,half,2,rgb.shape[2])
        avg = group.mean(axis=(1,3),dtype=np.float32)
        if coverage is not None:
            # Keep colour in partially covered texels and retain alpha-test coverage into the distance.
            a=group[:,:,:,:,3:4].astype(np.float32)/255.
            weight=a.sum(axis=(1,3))
            avg[:,:,:3]=np.where(weight>0,(group[:,:,:,:,:3]*a).sum(axis=(1,3))/np.maximum(weight,1.e-6),avg[:,:,:3])
            if half>=4:
                alpha=avg[:,:,3].copy()
                cutoff=float(np.quantile(alpha,1-coverage))
                if cutoff>1:
                    avg[:,:,3]=np.clip(alpha*min(1.8,max(.75,110/cutoff)),0,255)
        if channel == "normal":
            direction = avg - 127.5
            avg = 127.5 + 127.5*direction / np.maximum(1.e-8,np.linalg.norm(direction,axis=-1,keepdims=True))
        rgb = _rgb8(avg)
    return b"".join(chunks)


@lru_cache(maxsize=len(ROAD_MATERIALS)+len(GROUND_MATERIALS))
def material_preview(preset_id):
    """Dry reference swatch from the exported diffuse/normal pair and KN5 lighting coefficients."""
    key = (ROAD_MATERIALS | GROUND_MATERIALS)[preset_id]
    diffuse = _rgb_map(key,"diffuse")
    _, props = shader_settings(key)
    # A shallow perspective across a metre-wide material sample. This is a fixed
    # studio light; the game's weather, exposure and post-processing remain dynamic.
    y,x = np.indices((144,384),dtype=np.float32)
    scale = 1./(.84+.0036*y)
    u = .51 + (x-191.5)*.00109*scale + .00027*y
    v = .35 + y*.0024*scale - (x-191.5)*.00020*scale
    size = diffuse.shape[0]
    def sample(tile):
        # Bilinear filtering of the same stored pixels used by the AC shader.
        px,py = u*size,v*size
        ix,iy = np.floor(px).astype(int),np.floor(py).astype(int)
        fx,fy = (px-ix)[:,:,None],(py-iy)[:,:,None]
        a = tile[iy%size,ix%size]*(1.-fx) + tile[iy%size,(ix+1)%size]*fx
        b = tile[(iy+1)%size,ix%size]*(1.-fx) + tile[(iy+1)%size,(ix+1)%size]*fx
        return a*(1.-fy)+b*fy
    albedo = sample(diffuse)/255.
    norm = np.zeros_like(albedo)
    norm[:,:,2] = 1.
    if has_surface_normal(key):
        norm = sample(_rgb_map(key,"normal"))/127.5-1.
        norm /= np.linalg.norm(norm,axis=2,keepdims=True)
    light = np.array([-.64,-.39,.66])
    light /= np.linalg.norm(light)
    half = light + np.array([0.,-.35,.937])
    half /= np.linalg.norm(half)
    direct = np.clip(norm@light,0.,1.)
    specular = np.clip(norm@half,0.,1.)**props["ksSpecularEXP"]*props["ksSpecular"]
    irradiance = props["ksAmbient"] + props["ksDiffuse"]*direct
    linear = albedo**2.2 * irradiance[:,:,None] * 1.38 + specular[:,:,None] * .45
    return _png(_rgb8(255.*np.maximum(0.,linear)**(1./2.2)))
