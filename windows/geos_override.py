"""Let a frozen application use a user-built, ABI-compatible GEOS pair."""

import os
from pathlib import Path
from shutil import copyfile
import sys


if getattr(sys, "frozen", False) and (replacement := os.environ.get("TRACKWORM_GEOS_DIR", os.environ.get("TRACKWORKBENCH_GEOS_DIR"))):
    source = Path(replacement).resolve(strict=True)
    bundled = Path(sys._MEIPASS) / "shapely.libs"
    files = {}
    for name in ("geos", "geos_c"):
        candidates = list(bundled.glob(name + "-*.dll"))
        if len(candidates) != 1:
            raise RuntimeError("TrackWorm GEOS layout is incompatible with the override.")
        supplied = source / (name + ".dll")
        if not supplied.is_file():
            raise RuntimeError(f"TRACKWORM_GEOS_DIR needs {supplied.name}.")
        files[supplied] = candidates[0]
    # Shapely's Windows wheel imports mangled DLL names. A local C interface
    # build can still import the conventional geos.dll dependency.
    for supplied, part in files.items():
        copyfile(supplied, part)
        if supplied.name == "geos.dll":
            copyfile(supplied, bundled / supplied.name)
