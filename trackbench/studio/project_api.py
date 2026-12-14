"""HTTP endpoints for saved local work and game integration."""

from dataclasses import replace
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs

from ..backend.products import SUPPORTED_FORMATS, export_products
from .catalog import pin_file
from .jobs import RequestError
from .library import project_name
from .planting import PlantEditorStore
from .preview import write_preview


_PROJECT = re.compile(
    r"/api/projects/([a-f0-9]{32})(?:/(preview|files/[a-z_]+|rename|archive|trash|restore|purge|revisions|ac-status|open-folder|install-ac|open-ac|plants(?:/preview|/distribute|/save)?))?"
)
_DISCOVER = re.compile(r"/api/ac/discover/([a-f0-9]{32})(/cancel)?")


def _build_plants(path, changes, name, mode, parent, copy, formats, directory, progress):
    from .server import _job_result

    progress.update(3, "正在根据本地工程更新植被")
    model, metadata = PlantEditorStore().open(path).edit(changes)
    model = replace(model, name=name)
    scene = metadata["scene"]
    scene.setdefault("mode", mode)
    if copy:
        scene.update(parent_project_id=parent, independent_copy=True)
    exports = export_products(model, directory, metadata, track_id=None if copy else path.stem,
                              formats=formats, progress=progress.section(18, 91))
    return _job_result(model, scene, exports, directory, progress)


def submit_plants(studio, ident, changes):
    if not (changes.get("remove") or changes.get("add") or changes.get("scatter")):
        raise ValueError("请先调整分布、添加或删除植被。")
    copy = changes.get("save_as", False)
    if type(copy) is not bool:
        raise ValueError("另存选项无效。")
    library = studio.jobs.library
    project = library.writable(ident)
    ident = project["id"]
    token = project["revision_token"]
    if changes.get("revision_token", token) != token:
        raise ValueError("工程已更新，请重新打开。")
    name = project_name(changes.get("name", project["name"] + (" · 副本" if copy else "")))
    formats = [f["format"] for f in project["files"] if f["format"] in SUPPORTED_FORMATS]
    request = project["request"]
    if request:
        request["name"] = name
        if scatter := changes.get("scatter"):
            if not isinstance(scatter,dict) or set(scatter)!={"density","distribution"}:
                raise ValueError("批量种植需要密度与分布方式。")
            from ..backend.scenery import validate_scatter
            validate_scatter(scatter["density"],scatter["distribution"])
            request.setdefault("settings", {}).update(vegetation=True, vegetation_density=scatter["density"],
                                                       vegetation_distribution=scatter["distribution"])

    lease = TemporaryDirectory(prefix=".trackworm-edit-", dir=library.output)
    try:
        # Pin the displayed revision while another queued save may retire its original folder.
        with library.scan_lock:
            if library.writable(ident)["revision_token"] != token:
                raise ValueError("工程已更新，请重新打开。")
            original = library.file(ident, "project")
            snapshot = Path(lease.name) / original.name
            pin_file(original, snapshot)
        args = snapshot, changes, name, project["mode"], ident, copy, formats

        def run(directory, progress):
            return studio.jobs.builder.run(_build_plants, args, directory, progress)

        return studio.jobs.submit(name, run, request=request, target=None if copy else ident, expected=token,
                                  cleanup=lease.cleanup, interrupt_on_close=True)
    except BaseException:
        lease.cleanup()
        raise


def _pick_root():
    if sys.platform == "darwin":
        # The HTTP handler runs off the main thread. Tk cannot start Cocoa here.
        script = """
        try
            return POSIX path of (choose folder with prompt "选择 Assetto Corsa 安装目录")
        on error number -128
            return ""
        end try
        """
        result = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, encoding="utf-8")
        if result.returncode:
            raise ValueError("无法打开目录选择器，请直接输入游戏目录。")
        return result.stdout.removesuffix("\n")

    import tkinter
    from tkinter.filedialog import askdirectory

    root = tkinter.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        return askdirectory(title="选择 Assetto Corsa 安装目录", parent=root, mustexist=True) or ""
    finally:
        root.destroy()


def read(handler, path, query):
    from .server import _DOWNLOAD_TYPES

    studio = handler.server.studio
    library = studio.jobs.library
    if path == "/api/ac":
        handler._json(200, studio.ac.status())
    elif path == "/api/ac/tree-catalog":
        from ..ac_forest import tree_catalog
        from ..backend.scene import SceneSettings
        fields=parse_qs(query,max_num_fields=2)
        params=SceneSettings(asset_track=fields.get("track",[""])[0],tree_filter=fields.get("level",["balanced"])[0])
        root=studio.ac.root()
        if not root or not params.asset_track or params.asset_track in ("auto","bundled"):
            raise ValueError("请先连接 AC 并指定素材赛道。")
        handler._json(200,tree_catalog(root,params.asset_track,params.tree_filter))
    elif path == "/api/ac/asset-tracks":
        root = studio.ac.root()
        tracks = root / "content/tracks" if root else None
        names = sorted((p.name for p in tracks.iterdir() if p.is_dir() and p.resolve().parent == tracks.resolve()
                        and not p.name.startswith("tw_") and any(p.glob("*.kn5"))), key=str.casefold) if tracks else []
        handler._json(200, {"tracks":names})
    elif (discovery := _DISCOVER.fullmatch(path)) and discovery[2] is None:
        handler._json(200, studio.ac.search.get(discovery[1]))
    elif path == "/api/projects":
        fields = parse_qs(query, keep_blank_values=True, max_num_fields=1)
        if set(fields) - {"archived", "state"} or fields.get("archived", ["0"]) not in (["0"], ["1"]):
            raise ValueError("工程列表筛选无效。")
        handler._json(200, {"projects": library.list(fields.get("archived") == ["1"], state=fields.get("state", [None])[0])})
    elif match := _PROJECT.fullmatch(path):
        ident, action = match.groups()
        if not action:
            handler._json(200, library.open(ident))
        elif action == "revisions":
            handler._json(200, {"projects": library.revisions(ident)})
        elif action == "ac-status":
            project = library.get(ident)
            value = (studio.ac.installed(project["id"], library.file(ident,"ac")) if project["has_ac"] else
                     {**studio.ac.status(), "installed":False, "current":False, "state":"unavailable"})
            handler._json(200, value)
        elif action == "plants":
            project = library.get(ident)
            handler._json(200, {**studio.plants.open(library.file(ident, "project")).view,
                                 "project_id":project["id"], "revision_token":project["revision_token"]})
        elif action == "preview" or action.startswith("files/"):
            fmt = action.removeprefix("files/")
            handler._file(
                studio.project_artwork(ident, fmt) if fmt in ("poster","minimap") else library.file(ident, fmt),
                _DOWNLOAD_TYPES.get(fmt, "application/octet-stream"),
                attachment=action != "preview" and fmt not in ("poster","minimap"),
            )
        else:
            raise RequestError(405, "这个工程操作需要提交请求。")
    else:
        return False
    return True


def write(handler, path):
    from .server import _fields, _open_folder

    studio = handler.server.studio
    library = studio.jobs.library
    if path == "/api/ac/discover":
        _fields(handler._json_body(), ())
        handler._json(200, studio.ac.search.begin())
    elif (discovery := _DISCOVER.fullmatch(path)) and discovery[2]:
        _fields(handler._json_body(), ())
        handler._json(200, studio.ac.search.get(discovery[1], cancel=True))
    elif path == "/api/ac/pick":
        _fields(handler._json_body(), ())
        handler._json(200, {"root":_pick_root()})
    elif path == "/api/ac/config":
        body = _fields(handler._json_body(), ("root",), ("root",))
        handler._json(200, studio.ac.config(body["root"]))
    elif path == "/api/projects/drafts":
        body = _fields(handler._json_body(1024*1024), ("id", "name", "request"), ("name", "request"))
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
        elif action in ("trash", "restore", "purge"):
            _fields(handler._json_body(), ())
            handler._json(200, library.purge(ident) if action == "purge" else library.recycle(ident, action == "trash"))
        elif action in ("install-ac", "open-ac"):
            body = _fields(handler._json_body(), ("layout", "install_if_needed") if action == "open-ac" else ())
            ident = library.writable(ident)["id"]
            if body.get("install_if_needed") is True:
                studio.ac.install(ident, library.file(ident, "ac"))
            handler._json(
                200,
                studio.ac.install(
                    ident, library.file(ident, "ac"), open_only=action == "open-ac", layout=body.get("layout")
                ),
            )
        elif action in ("plants/preview", "plants/distribute", "plants/save"):
            changes = _fields(handler._json_body(256 * 1024), ("remove", "add", "name","scatter","save_as","revision_token"))
            file = library.file(ident, "project")
            if action == "plants/distribute":
                handler._json(200, studio.plants.open(file).distribute(changes))
            elif action == "plants/preview":
                with studio.plant_preview_lock:
                    model, _ = studio.plants.open(file).edit(changes)
                    with TemporaryDirectory(prefix="trackbench-plant-preview-") as temp:
                        preview = Path(temp) / "model.twview"
                        write_preview(model, preview)
                        handler._file(preview, "application/octet-stream")
            else:
                handler._json(202, submit_plants(studio, ident, changes))
        else:
            raise RequestError(405, "不支持这项工程操作。")
    else:
        return False
    return True
