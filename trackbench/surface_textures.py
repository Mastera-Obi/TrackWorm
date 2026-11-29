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

from .materials import GROUND_MATERIALS, MATERIALS, ROAD_MATERIALS, has_surface_normal, is_road, shader_settings


_PHOTOS=Path(__file__).resolve().parent/"studio"/"web"/"surfaces"
_PHOTO_MAPS={"leaf_cards":"foliage","terrain":"grass","road":"asphalt","road_coarse":"asphalt-coarse","bark":"bark"}


@lru_cache(maxsize=8)
def _photo(name, mode):
    with Image.open(_PHOTOS / (name+".webp")) as image:
        return np.asarray(image.convert(mode))


_SIZE = 512
_SEEDS = {"road": 37061, "road_coarse": 71291, "road_patched": 22123,
          "road_concrete": 95317, "road_gravel": 59377}


def _field(rng, x, y, cells):
    """Smooth, exactly periodic value noise in texture-space coordinates."""
    grid = rng.uniform(-1., 1., (cells, cells)).astype(np.float32)
    px, py = x * cells, y * cells
    ix, iy = np.floor(px).astype(int), np.floor(py).astype(int)
    fx, fy = px - ix, py - iy
    fx, fy = fx*fx*(3.-2.*fx), fy*fy*(3.-2.*fy)
    a = grid[iy % cells, ix % cells] * (1.-fx) + grid[iy % cells, (ix+1) % cells] * fx
    b = grid[(iy+1) % cells, ix % cells] * (1.-fx) + grid[(iy+1) % cells, (ix+1) % cells] * fx
    return a * (1.-fy) + b * fy


def _aggregate(rng, x, y, cells):
    """Chipped mineral inclusions with varied orientation, facets, size and pigment."""
    offset_x, offset_y = rng.uniform(.12, .88, (2, cells, cells)).astype(np.float32)
    radius = rng.uniform(.20, .57, (cells, cells)).astype(np.float32)
    aspect = rng.uniform(.72, 1.35, (cells, cells)).astype(np.float32)
    rotation = rng.uniform(0.,np.pi,(cells,cells)).astype(np.float32)
    cosine,sine = np.cos(rotation),np.sin(rotation)
    chamfer = rng.uniform(.35,.83,(cells,cells)).astype(np.float32)
    stone_color = rng.uniform(-.70, 1.18, (cells, cells)).astype(np.float32)
    stone_warmth = rng.uniform(-1., 1., (cells, cells)).astype(np.float32)
    px, py = x*cells, y*cells
    ix, iy = px.astype(int), py.astype(int)
    cover = np.zeros_like(x)
    color, warmth = cover.copy(), cover.copy()
    for dy in (-1,0,1):
        for dx in (-1,0,1):
            address = ((iy+dy) % cells, (ix+dx) % cells)
            u,v = px-ix-dx-offset_x[address], py-iy-dy-offset_y[address]
            sx = (cosine[address]*u+sine[address]*v) * aspect[address]
            sy = (-sine[address]*u+cosine[address]*v) / aspect[address]
            sides = np.maximum(np.abs(sx)+.22*np.abs(sy), np.abs(sy)+.18*np.abs(sx))
            cut = np.abs(.73*sx+chamfer[address]*sy)
            dist = np.maximum(sides,cut) / radius[address]
            # The narrow outer skirt represents the transition to the binder.
            mask = np.clip((1.03-dist)*3.3, 0., 1.) * (1.-.22*np.minimum(dist,1.))
            choose = mask > cover
            color = np.where(choose, mask * (stone_color[address]+.22*sx-.19*sy), color)
            warmth = np.where(choose, mask * stone_warmth[address], warmth)
            cover = np.maximum(cover, mask)
    return cover, color, warmth


def _rgb8(values):
    return np.clip(np.rint(values), 0., 255.).astype(np.uint8)


@lru_cache(maxsize=len(_SEEDS))
def _road_maps(key):
    rng = np.random.default_rng(_SEEDS[key])
    axis = (np.arange(_SIZE, dtype=np.float32) + .5) / _SIZE
    x, y = np.meshgrid(axis, axis)
    macro = _field(rng,x,y,4) * .76 + _field(rng,x,y,11) * .24
    binder = _field(rng,x,y,38)
    # About 8 mm per pixel on the map generator's 4 m planar UVs.
    cells = {"road":145, "road_coarse":95, "road_patched":124, "road_concrete":138, "road_gravel":56}[key]
    cover, pigment, warmth = _aggregate(rng,x,y,cells)
    fine = rng.normal(0., 1., x.shape)
    if key == "road_patched":
        field = _field(rng, x + .016*binder, y + .014*macro, 3)
        patch = np.clip((field-.05)*20., 0., 1.)
        seam = np.exp(-np.square((field-.07)/.018))
        grain = (19.-8.*patch)*pigment + (3.4-1.4*patch)*fine
        tone = 7.*macro + 5.*binder + grain - 16.*patch - 11.*seam
        relief = (1.-.34*patch)*(.33*cover + .07*fine) - .16*seam
    elif key == "road_concrete":
        brush = np.sin(2.*np.pi*y*93. + .6*binder + 2.*macro)
        seam = np.exp(-np.square(np.sin(np.pi * (x + .003*macro)) / .012))
        tone = 8.*macro + 3.*binder + 12.*pigment + 2.*fine + 2.*brush - 26.*seam
        relief = .21*cover + .04*fine + .13*brush - .47*seam
    elif key == "road_gravel":
        tone = 10.*macro + 6.*binder + 49.*pigment + 16.*(cover-.30) + 3.*fine
        relief = .92*cover + .12*binder + .065*fine
    else:
        coarse = key == "road_coarse"
        tone = (11. if coarse else 7.)*macro + 5.*binder + (43. if coarse else 26.)*pigment
        tone += (7. if coarse else 3.5)*(cover-.30) + (3.4 if coarse else 2.6)*fine
        relief = (.52 if coarse else .30)*cover + .08*binder + (.070 if coarse else .043)*fine
    warmth = warmth * (6. if key == "road_gravel" else 2.5)
    base = MATERIALS[key][1]
    diffuse = _rgb8(np.stack((base[0]+tone+warmth, base[1]+tone+.12*warmth, base[2]+tone-warmth), axis=-1))
    # RGB tangent-space normal. Periodic derivatives keep the UV seam continuous.
    dx = (np.roll(relief,1,axis=1) - np.roll(relief,-1,axis=1)) * .72
    dy = (np.roll(relief,1,axis=0) - np.roll(relief,-1,axis=0)) * .72
    normal = np.stack((dx,dy,np.ones_like(dx)),axis=-1)
    normal /= np.linalg.norm(normal,axis=-1,keepdims=True)
    return diffuse, _rgb8(127.5 + 127.5*normal), _rgb8(70.+135.*relief)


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
            if key == "terrain":
                shade += 13*m + 5*math.sin(2*math.pi*(x+y*2)/8+m)
            elif key == "ground_earth":
                shade += 19*m - 5*abs(math.sin(2*math.pi*(x-y)/32+m))
            elif key == "ground_rock":
                strata = math.sin(2*math.pi*(x+2*y)/32+1.35*m)
                shade += 19*m-16*max(0.,1-abs(strata)*5)+4*strata
            pixels[y,x] = [min(255,max(0,round(c+shade))) for c in base]
    return pixels


def _rgb_map(key, channel):
    if key in _PHOTO_MAPS:
        name = _PHOTO_MAPS[key]
        if channel == "diffuse":
            return _photo(name, "RGBA" if key=="leaf_cards" else "RGB")
        if key=="leaf_cards" and channel in ("opacity","transparency"):
            alpha=_photo(name,"RGBA")[:,:,3]
            return np.repeat((alpha if channel=="opacity" else 255-alpha)[:,:,None],3,axis=2)
        if key in ("terrain","road","road_coarse") and channel in ("normal","normal_gl"):
            normal = _photo(name+"-normal","RGB")
            if channel=="normal_gl":
                return normal
            normal=normal.copy()
            normal[:,:,1]=255-normal[:,:,1]
            return normal
        if key=="road" and channel=="height":
            gray=np.asarray(Image.fromarray(_photo(name,"RGB")).convert("L"))
            return np.repeat(gray[:,:,None],3,axis=2)
    if channel == "diffuse":
        return _road_maps(key)[0] if is_road(key) else _other_map(key)
    if is_road(key):
        if channel == "normal":
            return _road_maps(key)[1]
        if channel == "normal_gl":
            # Editable FBX/OBJ UVs use upward V; KN5 serializes a downward V.
            rgb = _road_maps(key)[1].copy()
            rgb[:,:,1] = 255-rgb[:,:,1]
            return rgb
        if channel == "height":
            return np.repeat(_road_maps(key)[2][:,:,None],3,axis=2)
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
