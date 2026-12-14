"""Rebuild the bundled CC0 surface atlas from the hash-pinned photo manifest."""
import hashlib, json, sys
from pathlib import Path
from urllib.request import urlopen
from PIL import Image
import numpy as np

studio=Path(__file__).resolve().parents[1]/"trackbench/studio"
cache=Path(sys.argv[1])
cache.mkdir(exist_ok=True,parents=True)
for asset in json.loads((studio/"data/surface-photo-sources.json").read_bytes()):
    for role,meta in asset["maps"].items():
        path=cache/meta["file"]
        if not path.exists():
            with urlopen(meta["url"],timeout=40) as f:
                path.write_bytes(f.read())
        if hashlib.sha256(path.read_bytes()).hexdigest()!=meta["sha256"]:
            raise ValueError(path)
        suffix={"Diffuse":"","nor_gl":"-normal","Displacement":"-height"}[role]
        dest=studio/"web/surfaces"/(asset["basename"]+suffix+".webp")
        image=Image.open(path).convert("L" if role=="Displacement" else "RGB")
        if image.size!=(1024,1024):
            raise ValueError(path)
        if role=="Diffuse":
            values=np.asarray(image,dtype=float)
            reference={"grass":[91,105,57],"rock":[98,99,96],"earth":[103,82,60],"asphalt":[63,65,66],
                       "asphalt-coarse":[67,65,61],"asphalt-patched":[72,72,70],
                       "concrete":[119,115,110],"gravel":[114,95,77]}[asset["basename"]]
            values=reference+(values-values.mean((0,1)))*1.07
            image=Image.fromarray(values.clip(0,255).astype("uint8"))
        image.save(dest,quality=92 if not suffix else 95,method=5)
