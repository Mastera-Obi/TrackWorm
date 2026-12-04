"""Durable index of projects and editable drafts. Artifacts stay in their own directories."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock, RLock
from time import monotonic
from uuid import uuid4
import zipfile

from ..paths import DATABASE, LEGACY_DATABASE


ID = re.compile(r"[a-f0-9]{32}")
FORMATS = {
    "project": ".twproj",
    "minimap": ".map.png",
    "poster": ".cover.png",
    "ac": ".zip",
    "obj": ".obj",
    "obj_bundle": ".obj.zip",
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


def _hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


class ProjectLibrary:
    def __init__(self, output):
        self.output = Path(output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.db = self.output / DATABASE
        previous_db = self.output / LEGACY_DATABASE
        if not self.db.exists() and previous_db.is_file():
            self.db = previous_db
        # Applying an approved plan may pin its vegetation source in the same transaction.
        self.scan_lock = RLock()
        self.preview_lock = Lock()
        self.next_scan = 0
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                updated TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, request TEXT, details TEXT NOT NULL)""")
            db.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in db.execute("PRAGMA table_info(projects)")}
            for name, kind in (("family","TEXT"),("deleted","INTEGER NOT NULL DEFAULT 0")):
                if name not in columns:
                    db.execute(f"ALTER TABLE projects ADD COLUMN {name} {kind}")
            # A build ID can point to an updated project even after its previous artifact set was retired.
            db.execute("CREATE TABLE IF NOT EXISTS storage (id TEXT PRIMARY KEY, owner TEXT NOT NULL, files TEXT NOT NULL)")
            self._families(db)

    def _families(self, db):
        pending = db.execute("SELECT id,details FROM projects WHERE family IS NULL").fetchall()
        if not pending:
            return
        known = dict(db.execute("SELECT id,family FROM projects"))
        scenes = {r["id"]: json.loads(r["details"]).get("scene", {}) for r in pending}
        parents = {ident: None if scene.get("independent_copy") else scene.get("parent_project_id")
                   for ident, scene in scenes.items()}
        for ident in parents:
            cursor, seen = ident, set()
            while cursor not in seen and parents.get(cursor) in known and not known.get(cursor):
                seen.add(cursor)
                cursor = parents[cursor]
            family = known.get(cursor) or (ident if cursor in seen else cursor)
            db.execute("UPDATE projects SET family=? WHERE id=?", (family,ident))
            known[ident] = family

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
        if req and scene.get("polygon"):
            req["polygon"] = scene["polygon"]
        if (mode in ("route", "roundtrip") or scene.get("drive_mode")=="area_with_route") and isinstance(metadata.get("map"), dict):
            features = metadata["map"].get("features", [])
            props = features[0].get("properties", {}) if features else {}
            a, b = props.get("from", {}), props.get("to", {})
            if all(k in point for point in (a, b) for k in ("lat", "lon")):
                req = {**(req or {}), "mode": mode, "name": name, "start": [a["lat"], a["lon"]], "end": [b["lat"], b["lon"]]}
                if scene.get("drive_mode") in ("manual","area_with_route"):
                    req.update(route_mode="manual", waypoints=[[p["lat"],p["lon"]] for p in props.get("waypoints",[])])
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
                    *((key, key) for key in ("vegetation_density", "vegetation_distribution", "road_profile",
                                             "road_material", "ground_material", "max_grade", "smoothing", "side_blend", "drive_width_min",
                                             "road_environment","road_markings","width_compensation","scenery_assets","asset_track",
                                             "terrain_coverage","corridor_threshold_km","corridor_radius_m","survey",
                                             "road_crown_pct","road_offset","drain_depth","drain_width","side_transition",
                                             "transverse_markings","session_type","layout_points")),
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
                known = {r[0] for r in db.execute("SELECT id FROM projects UNION SELECT id FROM storage")}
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
                    self._families(db)
            self.next_scan = monotonic() + 5
        finally:
            self.scan_lock.release()

    def save(self, identifier, name, directory, result, request=None, *, target=None, expected=None):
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
            "storage": identifier,
        }
        owned = {*files.values(), *result.companions}
        if preview:
            owned.add(preview)
        hashes = {n:_hash(_safe_file(Path(directory),n)) for n in owned}
        owner = identifier if target is None else target
        prior = None
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if target:
                row = db.execute("SELECT * FROM projects WHERE id=?", (target,)).fetchone()
                if row is None or row["deleted"]:
                    raise ValueError("原工程已移入回收站或被删除。")
                old = json.loads(row["details"])
                prior = old.get("storage", target)
                if expected != prior:
                    raise ValueError("工程已有更新，请重新打开后保存。")
                if not db.execute("SELECT 1 FROM storage WHERE id=?", (prior,)).fetchone():
                    # An older release did not fingerprint its files. Keep that snapshot intact.
                    legacy_files = list(old.get("files",{}).values()) + ([old["preview"]] if old.get("preview") else [])
                    db.execute("INSERT OR IGNORE INTO storage VALUES(?,?,?)",(prior,target,_dump(dict.fromkeys(legacy_files))))
                data["save_number"] = old.get("save_number",1)+1
            db.execute(
                """INSERT INTO projects(id,name,mode,status,updated,request,details,family) VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET name=excluded.name,mode=excluded.mode,status=excluded.status,
                    updated=excluded.updated,request=excluded.request,details=excluded.details""",
                (
                    owner,
                    project_name(name),
                    result.scene.get("mode", "import"),
                    "ready",
                    timestamp(),
                    _dump(request),
                    _dump(data),
                    owner,
                ),
            )
            db.execute("INSERT OR REPLACE INTO storage VALUES(?,?,?)",(identifier,owner,_dump(hashes)))
        if prior and prior != identifier:
            try:
                self._retire(prior)
            except (OSError, sqlite3.Error):
                pass  # The new artifact set has already committed.
        return owner

    def _retire(self, storage):
        """Reclaim only untouched generated files. Preserve edits or unrelated items beside them."""
        with self._db() as db:
            row = db.execute("SELECT files FROM storage WHERE id=?", (storage,)).fetchone()
        folder = self.output/storage
        if not row or folder.resolve()!=folder:
            return
        for name,digest in json.loads(row[0]).items():
            if not digest:
                continue
            try:
                p=_safe_file(folder,name)
                if _hash(p)==digest:
                    p.unlink()
            except OSError:
                continue
        try:
            folder.rmdir()
        except OSError:
            pass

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
                    "INSERT INTO projects(id,name,mode,status,updated,request,details,family) VALUES(?,?,?,?,?,?,?,?)",
                    (identifier, name, request["mode"], "draft", timestamp(), req, "{}",identifier),
                )
            else:
                if not isinstance(identifier, str) or not ID.fullmatch(identifier):
                    raise ValueError("草稿编号无效。")
                if not db.execute(
                    "UPDATE projects SET name=?,mode=?,updated=?,request=? WHERE id=? AND status='draft' AND deleted=0",
                    (name, request["mode"], timestamp(), req, identifier),
                ).rowcount:
                    raise ValueError("原草稿不存在或已完成。")
        return self.get(identifier)

    def _row(self, identifier):
        if not isinstance(identifier,str) or not ID.fullmatch(identifier):
            raise FileNotFoundError("工程编号无效。")
        with self._db() as db:
            row = db.execute("SELECT * FROM projects WHERE id=COALESCE((SELECT owner FROM storage WHERE id=?),?)",
                             (identifier,identifier)).fetchone()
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
            "project_id": ident,
            "revision_token": data.get("storage",ident),
            "save_number": data.get("save_number",1),
            "deleted":bool(row["deleted"]),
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
            folder = self.output / data.get("storage",ident)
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
            if record["has_project"]:
                for key, title in (("poster","CM 封面"),("minimap","游戏小地图")):
                    if key not in files:
                        record["files"].append({"format":key, "name":title+".png", "size":None,
                                                "url":f"/api/projects/{ident}/files/{key}"})
            if data.get("preview"):
                record["preview_url"] = f"/api/projects/{ident}/preview"
            if data.get("preview_error"):
                record["preview_error"] = data["preview_error"]
        return record

    def list(self, archived=False, *, state=None):
        self._discover()
        if state is None:
            # Previous API clients can still open individual historic revisions.
            with self._db() as db:
                return [self._record(r) for r in db.execute(
                    "SELECT * FROM projects WHERE archived=? AND deleted=0 ORDER BY updated DESC,id",(int(archived),))]
        if state not in ("active","archived","trash"):
            raise ValueError("请选择我的工程、归档或回收站。")
        clause={"active":"deleted=0 AND archived=0","archived":"deleted=0 AND archived=1","trash":"deleted=1"}[state]
        with self._db() as db:
            groups={}
            for row in db.execute(f"SELECT * FROM projects WHERE {clause} ORDER BY updated DESC,rowid DESC"):
                group=groups.setdefault(row["family"] or row["id"],[])
                group.append(row)
            return [dict(self._record(group[0]),revision_count=len(group)) for group in groups.values()]

    def revisions(self, ident):
        row=self._row(ident)
        with self._db() as db:
            return [self._record(r) for r in db.execute(
                "SELECT * FROM projects WHERE family=? AND deleted=? ORDER BY updated DESC,rowid DESC",
                (row["family"],row["deleted"]))]

    def writable(self, ident):
        row=self._row(ident)
        if row["deleted"]:
            raise ValueError("请先从回收站恢复工程。")
        return self._record(row, True)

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
            folder = self.output / details.get("storage",row["id"])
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
                    db.execute("UPDATE projects SET details=? WHERE id=? AND details=?", (_dump(details), row["id"],row["details"]))
                return self.get(identifier)
            return self._record(row, True)

    def change(self, identifier, *, name=None, archived=None):
        row=self._row(identifier)
        if row["deleted"]:
            raise ValueError("请先恢复这个工程。")
        identifier=row["id"]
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
                    "UPDATE projects SET archived=? WHERE family=? AND deleted=0",
                    (int(archived), row["family"]),
                )
        return self.get(identifier)

    def recycle(self, identifier, remove):
        row=self._row(identifier)
        with self._db() as db:
            db.execute("UPDATE projects SET deleted=? WHERE family=?",(int(remove),row["family"]))
        return self.get(identifier)

    def purge(self, identifier):
        row=self._row(identifier)
        with self.scan_lock, TemporaryDirectory(prefix=".discard-", dir=self.output) as staging, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            members=db.execute("SELECT * FROM projects WHERE family=?", (row["family"],)).fetchall()
            if not members or not all(r["deleted"] for r in members):
                raise ValueError("只有回收站内的工程可以永久删除。")
            moved=[]
            folders=set()
            try:
                for member in members:
                    owner=member["id"]
                    workspace = self.output / owner / "workspace"
                    if workspace.is_dir() and workspace.resolve() == workspace:
                        backup = Path(staging) / str(len(moved))
                        os.replace(workspace, backup)
                        moved.append((workspace, backup))
                        folders.add(workspace.parent)
                    details=json.loads(member["details"])
                    stores={r[0]:json.loads(r[1]) for r in db.execute("SELECT id,files FROM storage WHERE owner=?",(owner,))}
                    names=set(details.get("files",{}).values())
                    if details.get("preview"):
                        names.add(details["preview"])
                    current_storage = details.get("storage", owner)
                    current = stores.setdefault(current_storage, {})
                    for name in names:
                        current.setdefault(name, None)
                    for key, entries in stores.items():
                        folder=self.output/key
                        if not ID.fullmatch(key) or folder.resolve()!=folder:
                            raise ValueError("工程目录已移动，请检查后重试。")
                        folders.add(folder)
                        for name, digest in entries.items():
                            try:
                                file=_safe_file(folder,name)
                            except FileNotFoundError:
                                continue
                            if key != current_storage and digest and _hash(file) != digest:
                                continue
                            backup=Path(staging)/str(len(moved))
                            os.replace(file,backup)
                            moved.append((file,backup))
                        db.execute("INSERT OR REPLACE INTO storage VALUES(?,?,?)",(key,"","{}"))
                    db.execute("DELETE FROM projects WHERE id=?", (owner,))
                db.commit()
            except BaseException:
                for file,backup in reversed(moved):
                    os.replace(backup,file)
                raise
            for folder in folders:
                try:
                    folder.rmdir()
                except OSError:
                    pass
        return {"deleted":True,"id":row["id"]}

    def file(self, identifier, fmt):
        row=self._row(identifier)
        data = json.loads(row["details"])
        name = data.get("preview") if fmt == "preview" else data.get("files", {}).get(fmt)
        if name is None:
            raise FileNotFoundError("该工程尚未导出此格式。")
        return _safe_file(self.output / data.get("storage",row["id"]), name)

    def folder(self, identifier):
        row=self._row(identifier)
        folder = self.output / json.loads(row["details"]).get("storage",row["id"])
        if folder.resolve() != folder or not folder.is_dir():
            raise FileNotFoundError("该工程尚无输出目录。")
        return folder
