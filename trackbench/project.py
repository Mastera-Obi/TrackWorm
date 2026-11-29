"""Native project files store route inputs and modeling settings."""

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile

from .geometry import Settings, build_track
from .route import GeoPoint, Route, load_height_tiles

CLASSIC_FORMATS = ("trackworm", "track-workbench")


@dataclass(frozen=True)
class Project:
    route: Route
    settings: Settings
    heights: tuple[Path, ...] = ()

    def build(self):
        return build_track(self.route, self.settings, load_height_tiles(self.heights))


def save_project(project, destination):
    path = Path(destination)
    content = {
        "format": CLASSIC_FORMATS[0],
        "version": 1,
        "route": {
            "name": project.route.name,
            "source": project.route.source,
            "points": [asdict(point) for point in project.route.points],
        },
        "settings": asdict(project.settings),
        "height_tiles": [str(tile) for tile in project.heights],
    }
    text = json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp"
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def load_project(source):
    path = Path(source)
    with path.open(encoding="utf-8-sig") as stream:
        document = json.load(stream)
    if not isinstance(document, dict) or document.get("format") not in CLASSIC_FORMATS or document.get("version") != 1:
        raise ValueError("无法识别此项目文件。")
    try:
        record = document["route"]
        if not isinstance(record["name"], str) or not isinstance(record["source"], str):
            raise TypeError("路线名称和来源需要是文本")
        points = tuple(GeoPoint(**point) for point in record["points"])
        route = Route(name=record["name"], points=points, source=record["source"])
        settings = Settings(**document["settings"])
        heights = tuple(path.parent / item for item in document.get("height_tiles", ()))
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"项目内容无效。{error}") from error
    return Project(route, settings, heights)
