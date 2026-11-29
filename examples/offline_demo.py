"""Generate a two-way route from a small original OSM/HGT fixture."""

from pathlib import Path
from struct import pack
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from trackbench.backend.cli import main

HERE = Path(__file__).resolve().parent
OUTPUT = ROOT / "demo-build"


def build_sample():
    working = OUTPUT / "inputs"
    working.mkdir(parents=True, exist_ok=True)
    dem = working / "N40E010.hgt"
    # A synthetic hillside on a three-arc-second HGT grid.
    row = b"".join(pack(">h", min(600, col * 4)) for col in range(1201))
    dem.write_bytes(row * 1201)
    result = main(["route", "--start", "Quarry Gate", "--end", "Hill View", "--return", "--osm",
                   str(HERE / "offline-road.osm"), "--dem", str(dem), "--id", "tw_sample_hills",
                   "--name", "Sample Hills", "--scene-padding", "60", "--output", str(OUTPUT)])
    if result == 0:
        print("Sample outputs:", OUTPUT, file=sys.stderr)
    return result


if __name__ == "__main__":
    raise SystemExit(build_sample())
