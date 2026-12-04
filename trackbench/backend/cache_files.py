"""Atomically publish a completed network cache entry."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from .progress import checkpoint


# A build process uses a directory on its cache volume that the parent owns and
# removes after termination, including an interrupted tile or Overpass response.
worker_scratch = None


def write_cache(path, data, progress=None):
    checkpoint(progress)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=worker_scratch or path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        checkpoint(progress)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
