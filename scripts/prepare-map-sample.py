"""Rebuild the shipping offline DEM grid and shaded map from original terrain tiles.

The OSM input in trackbench/studio/data is distributed as its original Overpass
response. Pillow and NumPy are only needed when regenerating the shaded image.
"""

import argparse
from array import array
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from trackbench.backend.elevation import fetch_elevation
from trackbench.backend.geography import Bounds
from trackbench.studio.sample import DATA, SAMPLE_BOUNDS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path)
    args = parser.parse_args()
    bounds = Bounds(*SAMPLE_BOUNDS).padded(680)
    src = fetch_elevation(bounds.as_tuple(), args.cache)
    rows, cols = 173, 221
    south, west, north, east = bounds.as_tuple()
    grid = array("h")
    for lat in np.linspace(south, north, rows):
        for lon in np.linspace(west, east, cols):
            value = src.height(float(lat), float(lon))
            if value is None:
                raise ValueError(f"Missing elevation at {lat}, {lon}")
            grid.append(round(value * 10))
    if sys.byteorder != "little":
        grid.byteswap()
    raw = grid.tobytes()
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "wutong.dem.i16").write_bytes(raw)
    manifest = {**src.provenance, "format": "interpolated Terrarium grid, little-endian int16 decimetres",
                "rows": rows, "cols": cols, "grid_bounds_wgs84": list(bounds.as_tuple()),
                "grid_sha256": sha256(raw).hexdigest()}
    (DATA / "wutong.dem.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")

    # Render the selected extent from the same continuous DEM used to build scenes.
    s, w, n, e = SAMPLE_BOUNDS
    dx = int(round((e - w) * bounds.frame().east_scale / 3))
    dy = int(round((n - s) * bounds.frame().north_scale / 3))
    heights = np.array([[src.height(float(lat), float(lon)) for lon in np.linspace(w, e, dx)]
                        for lat in np.linspace(n, s, dy)], dtype=np.float32)
    gy, gx = np.gradient(heights, 3)
    light = (-gx * .56 + gy * .48 + .68) / np.sqrt(1 + gx * gx + gy * gy)
    shade = (light - .68) * 40
    # Thin contours every 30 m. The width follows the local gradient in metres per pixel.
    contour = np.clip(1 - np.abs((heights + 15) % 30 - 15) /
                      np.maximum(.35, 1.6 * np.hypot(gx, gy)), 0, 1)
    tint = np.clip((heights - 140) / 550, 0, 1)
    color = np.array([234., 237., 224.]) + shade[..., None] - contour[..., None] * 15
    color -= tint[..., None] * [27, 16, 25]
    Image.fromarray(np.uint8(np.clip(color, 0, 255))).save(
        ROOT / "trackbench/studio/web/wutong-relief.webp", quality=90, method=6)
    print(f"{cols} × {rows} elevation samples, {len(src.provenance['tiles'])} tiles")


if __name__ == "__main__":
    main()
