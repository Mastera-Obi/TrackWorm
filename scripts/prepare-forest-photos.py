"""Rebuild TrackWorm's compact offline foliage atlas from the credited CC0 originals."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import random
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps


OGA = "https://opengameart.org/sites/default/files/"
PINE = "https://dl.polyhaven.org/file/ph-assets/Models/{}/1k/pine_tree_01/"
SOURCES = {
    "vegetation_tree_branch_10.png": (OGA, "e47cb1d1c58354acdd4f89e5736cd450d3f84e1dcf56c6711de16cf62b197134"),
    "vegetation_tree_branch_17.png": (OGA, "b5362a6dda527a6e674e8532bcf1b24da76dbdbd3027bb0738bd90feb9a3a1f7"),
    "vegetation_tree_branch_30.png": (OGA, "b1ea33293aa6194c1dd81acf26f440e50a59b5844ce0cb466d26bad76dd2247d"),
    "pine_tree_01_twig_diff_1k.png": (PINE.format("png"), "d02c031de64b8ad671f3dd0da19870fa4783d912ae6674aeab0702871deeaeaa"),
    "pine_tree_01_twig_alpha_1k.png": (PINE.format("png"), "6f91aa99f2c27108d6f817f874954aa7df8bfbb4dea2673e9322555a6ae79d99"),
    "pine_tree_01_bark_diff_1k.jpg": (PINE.format("jpg"), "5c76836b01c3536fa0e24207b67bf4f3315b53ebe2b4ecc6f08dfcf3f8d74929"),
}
SIDE = 1024


def originals(cache):
    cache.mkdir(parents=True, exist_ok=True)
    for name, (url, digest) in SOURCES.items():
        path = cache / name
        if not path.exists():
            with urlopen(Request(url + name, headers={"User-Agent": "TrackWorm asset preparation"}), timeout=60) as response:
                path.write_bytes(response.read())
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected download contents for {name}")
    leaves = [Image.open(cache / f"vegetation_tree_branch_{i}.png").convert("RGBA") for i in (10, 17, 30)]
    pine = Image.open(cache / "pine_tree_01_twig_diff_1k.png").convert("RGBA")
    pine.putalpha(Image.open(cache / "pine_tree_01_twig_alpha_1k.png").convert("L"))
    # The photographic needle shoot is the first UV island of the model's twig sheet.
    w, h = pine.size
    shoot=pine.crop((round(.03*w), round(.039*h), round(.219*w), round(.443*h)))
    r,g,b,a=shoot.split()
    shoot=Image.merge("RGBA",(r.point(lambda x:round(x*.85)),g.point(lambda x:round(x*1.17)),b.point(lambda x:round(x*1.04)),a))
    leaves.append(shoot)
    sprigs = []
    for leaf in leaves:
        leaf = leaf.crop(leaf.getchannel("A").getbbox())
        leaf.thumbnail((320, 420), Image.Resampling.LANCZOS)
        sprigs.append(leaf)
    return sprigs


def crown(family, sprigs):
    rng = random.Random(7109 + family)
    margin=250
    layer = Image.new("RGBA", (SIDE+2*margin, SIDE+2*margin))
    pen = ImageDraw.Draw(layer)
    def wood(points, color, width):
        pen.line([(2*x+margin,2*y+margin) for x,y in points], fill=color, width=2*width)
    # Each photographed shoot sits on an explicit small branch. Layered boughs
    # leave gaps in the silhouette and connect the outer leaves to the trunk.
    def stamp(source, x, y, angle, height, value):
        image = sprigs[source]
        h = max(12, round(2*height))
        image = image.resize((max(3, round(h * image.width / image.height)), h), Image.Resampling.LANCZOS)
        if rng.random() < .5:
            image = ImageOps.mirror(image)
        alpha = image.getchannel("A")
        rgb = ImageEnhance.Brightness(image.convert("RGB")).enhance(value)
        rgb.putalpha(alpha)
        box = Image.new("RGBA", (2*h, 2*h))
        box.alpha_composite(rgb, (h-rgb.width//2, 0))
        box = box.rotate(-math.degrees(angle), resample=Image.Resampling.BICUBIC)
        layer.alpha_composite(box, (round(2*x-h)+margin, round(2*y-h)+margin))

    def branch(x, y, tx, ty, depth, value):
        dx, dy = tx-x, ty-y
        length = math.hypot(dx, dy)
        a = math.atan2(dx,-dy)
        bend = rng.uniform(-.12,.12)
        mx, my = x + .49*dx - bend*dy, y + .49*dy + bend*dx
        wood([(x,y),(mx,my),(tx,ty)], (round(85*value),round(74*value),round(54*value),255),
             max(1,round(length * (.024 if family == 2 else .038))))
        if depth:
            for direction in (-1,1):
                frac = rng.uniform(.54,.82)
                angle = a + direction*rng.uniform(.40,.97)
                reach = length * rng.uniform(.41,.69)
                px,py = x+dx*frac, y+dy*frac
                branch(px, py, px+reach*math.sin(angle), py-reach*math.cos(angle), depth-1, value)
        for i in range(0 if family==2 else 3, 8):
            frac = i/8
            direction = -1 if i % 2 else 1
            source = 3 if family==2 else (2 if family==1 else rng.choice((0,0,1) if family==0 else (0,1,2)))
            stamp(source, x+dx*frac, y+dy*frac, a+direction*rng.uniform(.34,.87),
                  rng.uniform(.33,.68)*length + (7 if family!=2 else 10), value*rng.uniform(.87,1.12))

    x, base = 255, 478
    if family == 2:
        wood([(x,base),(x-3,28)],(81,68,48,255),5)
        for level in range(13):
            y = 430-level*29
            width = 158*(1-level/15)**.74
            for sign in (-1,1):
                for scale in (1., .82, .47, .18):
                    end = (x+sign*width*scale*rng.uniform(.83,1.12), y-rng.uniform(1,38))
                    branch(x,y,*end,2,rng.uniform(.72,1.03))
            for _ in range(5):
                stamp(3,x+rng.uniform(-.22,.22)*width,y+rng.uniform(-10,10),rng.uniform(-.48,.48),rng.uniform(24,49),rng.uniform(.77,1.07))
        stamp(3,x-3,68,.03,48,1.02)
    else:
        count = 44 if family != 3 else 38
        rx,ry,cy = ((157,135,214),(105,160,205),(0,0,0),(180,106,254))[family]
        wood([(x,base),(x-2,325),(x+3,238)],(80,70,50,255),6)
        for j in range(count):
            angle = 2*math.pi * (j*.61803398875 % 1)
            radial = rng.uniform(.38,1)
            tx,ty = x+rx*math.cos(angle)*radial, cy+ry*math.sin(angle)*radial
            rootx = x + rng.uniform(-12,12) * (2 if family==3 else 1)
            starty = base - rng.uniform(0,125)
            joinx, joiny = rootx+(tx-rootx)*.48, starty+(ty-starty)*.60
            wood([(x+(base-starty)*.012,starty),(joinx,joiny)],(88,75,53,255),rng.randint(2,4))
            branch(joinx,joiny,tx,ty,2,rng.uniform(.68,1.08))
    alpha = layer.getchannel("A")
    box = alpha.point(lambda n: 255 if n>30 else 0).getbbox()
    cropped = layer.crop(box)
    cropped.thumbnail((SIDE-14, SIDE-14), Image.Resampling.LANCZOS)
    output=Image.new("RGBA",(SIDE,SIDE))
    # Every family fills its UV cell. Metric crown proportions are provided by the mesh.
    output.alpha_composite(cropped.resize((SIDE-14,SIDE-14),Image.Resampling.LANCZOS),(7,7))
    return output


def prepare_surfaces(cache, dest):
    manifest = Path(__file__).resolve().parents[1]/"trackbench"/"studio"/"data"/"surface-photo-sources.json"
    cache.mkdir(parents=True, exist_ok=True)
    # Only optical corrections to the captured pixels; all spatial structure and relief are from the source maps.
    grading = {
        "grass": ((.89, 1.18, .89), 1., 1.),
        "asphalt": ((.98, .98, .98), 1.55, 2.15),
        "asphalt-coarse": ((1.06, 1.08, 1.12), 1.28, 1.),
        "asphalt-patched": ((.84, .85, .88), 1.12, 1.),
        "concrete": ((.89, .98, 1.06), 1.06, 1.1),
        "gravel": ((.96, 1.07, 1.12), 1.32, .90),
    }
    suffixes = {"Diffuse":"", "nor_gl":"-normal", "Displacement":"-height"}
    for item in json.loads(manifest.read_text(encoding="utf8")):
        name = item["basename"]
        tint, contrast, normal_strength = grading[name]
        for channel,source in item["maps"].items():
            path = cache/source["file"]
            if not path.exists():
                with urlopen(Request(source["url"],headers={"User-Agent":"TrackWorm asset preparation"}),timeout=60) as response:
                    path.write_bytes(response.read())
            if hashlib.sha256(path.read_bytes()).hexdigest()!=source["sha256"]:
                raise ValueError(f"Unexpected download contents for {path.name}")
            with Image.open(path) as original:
                mode = "L" if channel=="Displacement" else "RGB"
                image = original.convert(mode).resize((512,512), Image.Resampling.LANCZOS)
            if channel=="Diffuse":
                rgb=np.asarray(image,dtype=np.float32)
                mean=rgb.mean(axis=(0,1))
                values=((rgb-mean)*contrast+mean)*tint
                image=Image.fromarray(np.uint8(np.clip(values+.5,0,255)))
            elif channel=="nor_gl":
                v=np.asarray(image,dtype=np.float32)/127.5-1.
                v[:,:,:2]*=normal_strength
                v/=np.maximum(1.e-6,np.linalg.norm(v,axis=2,keepdims=True))
                image=Image.fromarray(np.uint8(np.clip(128+127.5*v,0,255)))
            target=dest/(name+suffixes[channel]+".webp")
            if channel=="Displacement":
                image.save(target,lossless=True,method=6)
            elif channel=="nor_gl" and name=="asphalt":
                image.save(target,lossless=True,method=6)
            else:
                image.save(target,quality=94,method=6)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache",type=Path,nargs="?",help="CC0 branch and bark originals")
    parser.add_argument("--surfaces",type=Path,help="Cache for the scanned ground surface originals")
    args=parser.parse_args()
    if not(args.cache or args.surfaces): parser.error("provide a foliage cache or --surfaces")
    dest=Path(__file__).resolve().parents[1]/"trackbench"/"studio"/"web"/"surfaces"
    dest.mkdir(exist_ok=True)
    if args.surfaces:
        prepare_surfaces(args.surfaces,dest)
    if not args.cache:
        return
    sprigs=originals(args.cache)
    atlas=Image.new("RGBA",(2*SIDE,2*SIDE))
    for i in range(4):
        atlas.alpha_composite(crown(i,sprigs),(i%2*SIDE,i//2*SIDE))
    # Fill invisible texels with nearby leaf colour to avoid dark fringes on filtered edges.
    pixels=np.array(atlas)
    mask=pixels[:,:,3] > 20
    rgb=pixels[:,:,:3]
    for _ in range(8):
        expanded=np.array(Image.fromarray(mask.astype("uint8")*255).filter(ImageFilter.MaxFilter(3)))>0
        colors=np.zeros_like(rgb,dtype=np.uint16)
        weights=np.zeros(mask.shape,dtype=np.uint8)
        for dy,dx in ((1,0),(-1,0),(0,1),(0,-1)):
            neighbor=np.roll(mask,(dy,dx),(0,1))
            colors+=np.roll(rgb,(dy,dx),(0,1))*neighbor[:,:,None]
            weights+=neighbor
        fill=(~mask)&expanded&(weights>0)
        rgb[fill]=colors[fill]//weights[fill,None]
        mask|=fill
    Image.fromarray(pixels).save(dest/"foliage.webp",quality=91,method=6,exact=True)
    bark=Image.open(args.cache/"pine_tree_01_bark_diff_1k.jpg").convert("RGB").resize((256,256),Image.Resampling.LANCZOS)
    bark.save(dest/"bark.webp",quality=85,method=6)


if __name__=="__main__":
    main()
