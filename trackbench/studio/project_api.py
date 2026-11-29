"""HTTP endpoints for saved local work and game integration."""

from dataclasses import replace
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs

from ..backend.products import FORMATS, export_products
from .jobs import RequestError
from .library import project_name
from .preview import write_preview


_PROJECT = re.compile(
    r"/api/projects/([a-f0-9]{32})(?:/(preview|files/[a-z]+|rename|archive|open-folder|install-ac|open-ac|plants(?:/preview|/save)?))?"
)


def read(handler, path, query):
    from .server import _DOWNLOAD_TYPES

    studio = handler.server.studio
    library = studio.jobs.library
    if path == "/api/ac":
        handler._json(200, studio.ac.status())
    elif path == "/api/projects":
        fields = parse_qs(query, keep_blank_values=True, max_num_fields=1)
        if set(fields) - {"archived"} or fields.get("archived", ["0"]) not in (["0"], ["1"]):
            raise ValueError("工程列表筛选无效。")
        handler._json(200, {"projects": library.list(fields.get("archived") == ["1"])})
    elif match := _PROJECT.fullmatch(path):
        ident, action = match.groups()
        if not action:
            handler._json(200, library.open(ident))
        elif action == "plants":
            handler._json(200, studio.plants.open(library.file(ident, "project")).view)
        elif action == "preview" or action.startswith("files/"):
            fmt = action.removeprefix("files/")
            handler._file(
                library.file(ident, fmt),
                _DOWNLOAD_TYPES.get(fmt, "application/octet-stream"),
                attachment=action != "preview",
            )
        else:
            raise RequestError(405, "这个工程操作需要提交请求。")
    else:
        return False
    return True


def write(handler, path):
    from .server import _fields, _job_result, _open_folder

    studio = handler.server.studio
    library = studio.jobs.library
    if path == "/api/ac/config":
        body = _fields(handler._json_body(), ("root",), ("root",))
        handler._json(200, studio.ac.config(body["root"]))
    elif path == "/api/projects/drafts":
        body = _fields(handler._json_body(), ("id", "name", "request"), ("name", "request"))
        handler._json(200, library.draft(body["name"], body["request"], body.get("id")))
    elif match := _PROJECT.fullmatch(path):
        ident, action = match.groups()
        if action == "rename":
            body = _fields(handler._json_body(), ("name",), ("name",))
            handler._json(200, library.change(ident, name=project_name(body["name"])))
        elif action == "archive":
            body = _fields(handler._json_body(), ("archived",), ("archived",))
            if type(body["archived"]) is not bool:
                raise ValueError("归档选项无效。")
            handler._json(200, library.change(ident, archived=body["archived"]))
        elif action == "open-folder":
            _fields(handler._json_body(), ())
            _open_folder(library.folder(ident))
            handler._json(200, {"opened": True})
        elif action in ("install-ac", "open-ac"):
            body = _fields(handler._json_body(), ("layout",) if action == "open-ac" else ())
            handler._json(
                200,
                studio.ac.install(
                    ident, library.file(ident, "ac"), open_only=action == "open-ac", layout=body.get("layout")
                ),
            )
        elif action in ("plants/preview", "plants/save"):
            changes = _fields(handler._json_body(256 * 1024), ("remove", "add", "name"))
            project = library.get(ident)
            file = library.file(ident, "project")
            if action == "plants/preview":
                with studio.plant_preview_lock:
                    model, _ = studio.plants.open(file).edit(changes)
                    with TemporaryDirectory(prefix="trackbench-plant-preview-") as temp:
                        preview = Path(temp) / "model.twview"
                        write_preview(model, preview)
                        handler._file(preview, "application/octet-stream")
            else:
                if not changes.get("remove") and not changes.get("add"):
                    raise ValueError("请先添加或删除植被。")
                name = project_name(changes.get("name", project["name"][:152] + " · 植被修订"))
                formats = [f["format"] for f in project["files"] if f["format"] in FORMATS]

                def run(directory, progress):
                    progress.update(0, "读取本地工程和种植位置")
                    source = studio.plants.open(file)
                    progress.update(8, "正在生成植被网格")
                    model, metadata = source.edit(changes)
                    model = replace(model, name=name)
                    mode = project["mode"]
                    metadata["scene"].setdefault("mode", mode)
                    metadata["scene"]["parent_project_id"] = ident
                    # A revision always carries its parent geometries, data sources and drive layouts.
                    exports = export_products(
                        model, directory, metadata, formats=formats, progress=progress.section(18, 91)
                    )
                    return _job_result(model, metadata["scene"], exports, directory, progress)

                handler._json(202, studio.jobs.submit(name, run, request=project["request"]))
        else:
            raise RequestError(405, "不支持这项工程操作。")
    else:
        return False
    return True
