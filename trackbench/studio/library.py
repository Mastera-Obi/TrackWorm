"""Durable index of projects and editable drafts. Artifacts stay in their own directories."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
from time import monotonic
from uuid import uuid4
import zipfile


ID = re.compile(r"[a-f0-9]{32}")
FORMATS = {
    "project": ".twproj",
    "ac": ".zip",
    "obj": ".obj",
    "fbx": ".fbx",
    "metadata": ".sources.json",
    "attribution": ".attribution.txt",
}


def timestamp(seconds=None):
    value = (
        datetime.fromtimestamp(seconds, timezone.utc) if seconds is not None else datetime.now(timezone.utc)
    )
    return value.isoformat(timespec="milliseconds")


def project_name(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 160
        or any(ord(ch) < 32 for ch in value)
    ):
        raise ValueError("请输入 1–160 个字符的工程名。")
    return value.strip()


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _safe_file(folder, name):
    if not isinstance(name, str) or Path(name).name != name or any(c in name for c in "/\\:\0"):
        raise FileNotFoundError("工程文件名无效。")
    path = folder / name
    if folder.resolve() != folder or path.resolve() != path or not path.is_file():
        raise FileNotFoundError("工程文件已经移动。")
    return path


class ProjectLibrary:
    def __init__(self, output):
        self.output = Path(output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.db = self.output / ".trackworkbench-projects.sqlite3"
        self.scan_lock = Lock()
        self.preview_lock = Lock()
        self.next_scan = 0
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                updated TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, request TEXT, details TEXT NOT NULL)""")

    @contextmanager
    def _db(self):
        conn = sqlite3.connect(self.db, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _legacy(self, folder):
        projects = sorted(p for p in folder.glob("*.twproj") if p.resolve() == p and p.is_file())
        if len(projects) != 1:
            return None
        project = projects[0]
        stem = project.stem
        files = {
            fmt: stem + suffix
            for fmt, suffix in FORMATS.items()
            if (folder / (stem + suffix)).is_file()
            and (folder / (stem + suffix)).resolve() == folder / (stem + suffix)
        }
        metadata = {}
        side = folder / (stem + ".sources.json")
        if "metadata" in files and side.stat().st_size <= 16 * 1024 * 1024:
            metadata = json.loads(side.read_bytes())
        scene = metadata.get("scene", {}) if isinstance(metadata, dict) else {}
        if not isinstance(scene, dict):
            scene = {}
        name = stem
        if "ac" in files:
            try:
                with zipfile.ZipFile(folder / files["ac"]) as ac:
                    ui = next(
                        (
                            z
                            for z in ac.infolist()
                            if z.filename.endswith("/ui_track.json") and z.file_size < 256_000
                        ),
                        None,
                    )
                    if ui:
                        name = json.loads(ac.read(ui)).get("name") or name
            except (OSError, ValueError, zipfile.BadZipFile):
                pass
        mode = scene.get("mode", "import")
        req = None
        if mode in ("area", "terrain") and scene.get("bounds"):
            req = {
                "mode": mode,
                "name": name,
                "bounds": scene["bounds"],
                "road_scope": scene.get("road_scope") or "all",
            }
        elif mode in ("route", "roundtrip") and isinstance(metadata.get("map"), dict):
            features = metadata["map"].get("features", [])
            props = features[0].get("properties", {}) if features else {}
            a, b = props.get("from", {}), props.get("to", {})
            if all(k in point for point in (a, b) for k in ("lat", "lon")):
                req = {"mode": mode, "name": name, "start": [a["lat"], a["lon"]], "end": [b["lat"], b["lon"]]}
        if req is not None:
            sets = metadata.get("settings", {})
            req["settings"] = {
                dst: sets[k]
                for k, dst in (
                    ("road_step", "road_spacing"),
                    ("road_width", "road_width"),
                    ("terrain_step", "terrain_spacing"),
                    ("guardrails", "guardrails"),
                    ("vegetation", "vegetation"),
                )
                if k in sets
            }
            req["terrain"] = scene.get("terrain_cell_m") is not None
        data = {
            "scene": scene,
            "files": files,
            "preview": "model.twview" if (folder / "model.twview").is_file() else None,
            "profile": [],
            "profile_reference": None,
            "legacy_profile": True,
        }
        return (
            folder.name,
            name,
            str(mode),
            "ready",
            timestamp(project.stat().st_mtime),
            _dump(req),
            _dump(data),
        )

    def _discover(self):
        if monotonic() < self.next_scan or not self.scan_lock.acquire(blocking=False):
            return
        try:
            with self._db() as db:
                known = {r[0] for r in db.execute("SELECT id FROM projects")}
            rows = []
            for folder in self.output.iterdir():
                if (
                    folder.name in known
                    or not ID.fullmatch(folder.name)
                    or folder.resolve() != folder
                    or not folder.is_dir()
                ):
                    continue
                try:
                    row = self._legacy(folder)
                    if row:
                        rows.append(row)
                except (OSError, ValueError, TypeError, AttributeError, zipfile.BadZipFile):
                    continue
            if rows:
                with self._db() as db:
                    db.executemany(
                        "INSERT OR IGNORE INTO projects(id,name,mode,status,updated,request,details) VALUES(?,?,?,?,?,?,?)",
                        rows,
                    )
            self.next_scan = monotonic() + 5
        finally:
            self.scan_lock.release()

    def save(self, identifier, name, directory, result, request=None):
        if not ID.fullmatch(identifier) or Path(directory).resolve() != self.output / identifier:
            raise ValueError("工程目录无效。")
        files = {
            key: _safe_file(Path(directory), Path(path).name).name
            for key, path in result.files.items()
            if key in FORMATS
        }
        preview = _safe_file(Path(directory), Path(result.preview).name).name if result.preview else None
        data = {
            "scene": result.scene,
            "files": files,
            "preview": preview,
            "profile": result.profile,
            "profile_reference": result.profile_reference,
            "preview_error": result.preview_error,
        }
        with self._db() as db:
            db.execute(
                """INSERT INTO projects(id,name,mode,status,updated,request,details) VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET mode=excluded.mode,status=excluded.status,
                    updated=excluded.updated,request=excluded.request,details=excluded.details""",
                (
                    identifier,
                    project_name(name),
                    result.scene.get("mode", "import"),
                    "ready",
                    timestamp(),
                    _dump(request),
                    _dump(data),
                ),
            )

    def draft(self, name, request, identifier=None):
        name = project_name(name)
        if not isinstance(request, dict) or request.get("mode") not in (
            "route",
            "roundtrip",
            "area",
            "terrain",
        ):
            raise ValueError("草稿缺少有效的建模模式。")
        req = _dump(request)
        if len(req) > 32000:
            raise ValueError("草稿参数过大。")
        with self._db() as db:
            if identifier is None:
                identifier = uuid4().hex
                db.execute(
                    "INSERT INTO projects(id,name,mode,status,updated,request,details) VALUES(?,?,?,?,?,?,?)",
                    (identifier, name, request["mode"], "draft", timestamp(), req, "{}"),
                )
            else:
                if not isinstance(identifier, str) or not ID.fullmatch(identifier):
                    raise ValueError("草稿编号无效。")
                if not db.execute(
                    "UPDATE projects SET name=?,mode=?,updated=?,request=? WHERE id=? AND status='draft'",
                    (name, request["mode"], timestamp(), req, identifier),
                ).rowcount:
                    raise ValueError("原草稿不存在或已完成。")
        return self.get(identifier)

    def _row(self, identifier):
        if not ID.fullmatch(identifier):
            raise FileNotFoundError("工程编号无效。")
        with self._db() as db:
            row = db.execute("SELECT * FROM projects WHERE id=?", (identifier,)).fetchone()
        if row is None:
            self._discover()
            with self._db() as db:
                row = db.execute("SELECT * FROM projects WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise FileNotFoundError("工程不存在。")
        return row

    def _record(self, row, detail=False):
        data = json.loads(row["details"])
        files = data.get("files", {})
        ident = row["id"]
        record = {
            "id": ident,
            "name": row["name"],
            "mode": row["mode"],
            "status": row["status"],
            "updated_at": row["updated"],
            "archived": bool(row["archived"]),
            "has_ac": "ac" in files,
            "has_preview": bool(data.get("preview")),
            "has_project": "project" in files,
            "request": json.loads(row["request"] or "null"),
        }
        if detail:
            folder = self.output / ident
            record.update(
                scene=data.get("scene", {}),
                profile=data.get("profile", []),
                profile_reference=data.get("profile_reference"),
                stage="已保存草稿" if row["status"] == "draft" else "已完成",
                progress=100,
                cancellable=False,
                files=[],
            )
            for key, name in files.items():
                try:
                    p = _safe_file(folder, name)
                    record["files"].append(
                        {
                            "format": key,
                            "name": name,
                            "size": p.stat().st_size,
                            "url": f"/api/projects/{ident}/files/{key}",
                        }
                    )
                except OSError:
                    continue
            if data.get("preview"):
                record["preview_url"] = f"/api/projects/{ident}/preview"
            if data.get("preview_error"):
                record["preview_error"] = data["preview_error"]
        return record

    def list(self, archived=False):
        self._discover()
        with self._db() as db:
            return [
                self._record(row)
                for row in db.execute(
                    "SELECT * FROM projects WHERE archived=? ORDER BY updated DESC,id", (int(archived),)
                )
            ]

    def get(self, identifier):
        return self._record(self._row(identifier), True)

    def open(self, identifier):
        """Restore missing preview data from an existing local project on first open."""
        from ..backend.products import load_project
        from .preview import elevation_profile, write_preview

        with self.preview_lock:
            row = self._row(identifier)
            details = json.loads(row["details"])
            if "project" not in details.get("files", {}) or row["status"] != "ready":
                return self._record(row, True)
            folder = self.output / identifier
            try:
                _safe_file(folder, details.get("preview"))
                needs_preview = False
            except FileNotFoundError:
                needs_preview = not details.get("preview_error")
            if needs_preview or details.pop("legacy_profile", False):
                try:
                    source = _safe_file(folder, details["files"]["project"])
                    model, metadata = load_project(source)
                    if needs_preview:
                        write_preview(model, folder / "model.twview")
                        details["preview"] = "model.twview"
                    details["profile"], details["profile_reference"] = elevation_profile(model, metadata.get("scene", {}))
                    details.pop("legacy_profile", None)
                except (ValueError, OSError) as error:
                    details["preview_error"] = str(error)
                    details.pop("legacy_profile", None)
                with self._db() as db:
                    db.execute("UPDATE projects SET details=? WHERE id=?", (_dump(details), identifier))
                return self.get(identifier)
            return self._record(row, True)

    def change(self, identifier, *, name=None, archived=None):
        self._row(identifier)
        with self._db() as db:
            if name is not None:
                db.execute(
                    "UPDATE projects SET name=?,updated=? WHERE id=?",
                    (project_name(name), timestamp(), identifier),
                )
            if archived is not None:
                if type(archived) is not bool:
                    raise ValueError("归档选项须为布尔值。")
                db.execute(
                    "UPDATE projects SET archived=?,updated=? WHERE id=?",
                    (int(archived), timestamp(), identifier),
                )
        return self.get(identifier)

    def file(self, identifier, fmt):
        data = json.loads(self._row(identifier)["details"])
        name = data.get("preview") if fmt == "preview" else data.get("files", {}).get(fmt)
        if name is None:
            raise FileNotFoundError("该工程尚未导出此格式。")
        return _safe_file(self.output / identifier, name)

    def folder(self, identifier):
        self._row(identifier)
        folder = self.output / identifier
        if folder.resolve() != folder or not folder.is_dir():
            raise FileNotFoundError("该工程尚无输出目录。")
        return folder
