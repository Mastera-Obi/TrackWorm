"""Install generated tracks beside existing AC content and open a prepared driving session."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock
from urllib.parse import urlencode
import zipfile

from .jobs import RequestError


_ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,95}")
_ALLOWED = {".kn5", ".ini", ".json", ".png", ".jpg", ".dds", ".txt", ".ai"}
_MARKER = ".trackworkbench-install.json"


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _ready(path):
    return (path / "acs.exe").is_file() and (path / "content" / "tracks").is_dir()


def _registry(key, name, machine=False):
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER, key
            ) as handle:
                return winreg.QueryValueEx(handle, name)[0]
        except OSError:
            pass
    return ""


def _scheme(name):
    if os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, name + r"\shell\open\command") as key:
                return bool(winreg.QueryValueEx(key, "")[0])
        except OSError:
            pass
    return False


def _steam_roots():
    values = [
        _registry(r"Software\Valve\Steam", "SteamPath"),
        _registry(r"Software\WOW6432Node\Valve\Steam", "InstallPath", True),
    ]
    if os.environ.get("ProgramFiles(x86)"):
        values.append(os.path.join(os.environ["ProgramFiles(x86)"], "Steam"))
    for value in dict.fromkeys(v for v in values if v):
        base = Path(value)
        libraries = [base]
        try:
            contents = (base / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8-sig")
            libraries.extend(
                Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', contents)
            )
        except OSError:
            pass
        for library in libraries:
            folder = library / "steamapps"
            try:
                manifest = (folder / "appmanifest_244210.acf").read_text(encoding="utf-8-sig")
                match = re.search(r'"installdir"\s+"([^"/\\]+)"', manifest)
            except OSError:
                match = None
            yield folder / "common" / (match[1] if match else "assettocorsa")


def _members(package):
    items = package.infolist()
    if len(items) > 4096 or sum(i.file_size for i in items) > 1536 * 1024**2:
        raise ValueError("赛道安装包超过容量限制。")
    track_id, files, seen = None, [], set()
    for item in items:
        raw = item.filename
        parts = raw.rstrip("/").split("/")
        if (
            any(
                not part
                or part in (".", "..")
                or part[-1] in " ."
                or any(ord(ch) < 32 or ch in '<>:"\\|?*' for ch in part)
                or re.fullmatch(r"(?i:con|aux|prn|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
                for part in parts
            )
            or stat.S_ISLNK(item.external_attr >> 16)
            or item.flag_bits & 1
        ):
            raise ValueError("安装包包含无效的路径。")
        if item.is_dir() and parts == ["content", "tracks"][: len(parts)]:
            continue
        if len(parts) < 3 or parts[:2] != ["content", "tracks"] or not _ID.fullmatch(parts[2]):
            raise ValueError("安装包的目录结构无效。")
        track_id = track_id or parts[2]
        if parts[2] != track_id:
            raise ValueError("每个安装包仅支持一条赛道。")
        if item.is_dir():
            continue
        sub = PurePosixPath(*parts[3:])
        if sub.suffix.lower() not in _ALLOWED or str(sub).casefold() in seen:
            raise ValueError("安装包存在不支持或重复的文件。")
        seen.add(str(sub).casefold())
        files.append((item, str(sub)))
    if not any(name.endswith(".kn5") for name in seen) or not any(
        name.startswith("ui/") and name.endswith("ui_track.json") for name in seen
    ):
        raise ValueError("安装包缺少 KN5 模型或游戏赛道信息。")
    return track_id, files


class ACLink:
    def __init__(self, settings):
        self.settings = Path(settings)
        self.lock = Lock()

    def root(self):
        candidates = []
        try:
            saved = json.loads(self.settings.read_text(encoding="utf-8")).get("root")
            if isinstance(saved, str):
                candidates.append(saved)
        except (OSError, ValueError, AttributeError):
            pass
        override = os.environ.get("TRACKWORKBENCH_AC_ROOT")
        if override:
            candidates.insert(0, override)
        for p in (*map(Path, candidates), *_steam_roots()):
            if _ready(p):
                return p.resolve()
        return None

    def config(self, value):
        if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
            raise ValueError("请选择 Assetto Corsa 的完整安装目录。")
        root = Path(value).resolve()
        if not _ready(root):
            raise ValueError("此目录需要包含 acs.exe 和 content/tracks。")
        with NamedTemporaryFile("w", encoding="utf-8", dir=self.settings.parent, delete=False) as tmp:
            json.dump({"root": str(root)}, tmp, ensure_ascii=False)
        Path(tmp.name).replace(self.settings)
        return self.status()

    def status(self):
        root = self.root()
        launch = "content-manager" if _scheme("acmanager") else "steam" if _scheme("steam") else None
        return {
            "available": bool(root),
            "root": str(root) if root else None,
            "tracks_dir": str(root / "content/tracks") if root else None,
            "can_launch": bool(root and launch),
            "launch_method": launch,
            "message": "已找到本机 Assetto Corsa。" if root else "请选择 Assetto Corsa 安装目录。",
        }

    def _target(self, tracks, track_id, ident, digest, files):
        for candidate in (track_id, f"{track_id}_tw_{ident[:8]}"):
            folder = tracks / candidate
            if folder.resolve() != folder:
                continue
            if not folder.exists():
                return folder, False
            try:
                marker = folder / _MARKER
                if marker.resolve() != marker or marker.stat().st_size > 2 * 1024 * 1024:
                    continue
                record = json.loads(marker.read_text(encoding="utf-8"))
                sums = record["files"]
                if (
                    record["project"] == ident
                    and record["package"] == digest
                    and sums.keys() == {name for _, name in files}
                    and all(
                        (path := folder / name).resolve() == path and _digest(path) == value
                        for name, value in sums.items()
                    )
                ):
                    return folder, True
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        raise RequestError(409, "赛道目录和备用目录都已被占用，请在游戏中检查同名赛道。")

    def install(self, ident, package_path, *, open_only=False, layout=None):
        root = self.root()
        if not root:
            raise RequestError(409, "请先选择游戏安装目录。")
        tracks = (root / "content/tracks").resolve()
        digest = _digest(package_path)
        try:
            with self.lock, zipfile.ZipFile(package_path) as package:
                track_id, files = _members(package)
                folder, current = self._target(tracks, track_id, ident, digest, files)
                if open_only:
                    if not current:
                        raise RequestError(409, "请先将这个版本安装到游戏。")
                    return self._open(root, folder, layout)
                if not current:
                    with TemporaryDirectory(dir=tracks, prefix=".tw-install-") as tmp:
                        stage = Path(tmp) / "track"
                        stage.mkdir()
                        sums = {}
                        for item, name in files:
                            path = stage / name
                            path.parent.mkdir(parents=True, exist_ok=True)
                            with package.open(item) as source, path.open("xb") as dest:
                                shutil.copyfileobj(source, dest, 1024 * 1024)
                            sums[name] = _digest(path)
                        (stage / _MARKER).write_text(
                            json.dumps(
                                {"project": ident, "package": digest, "files": sums}, separators=(",", ":")
                            ),
                            encoding="utf-8",
                        )
                        stage.rename(folder)
        except zipfile.BadZipFile as error:
            raise ValueError("赛道安装包损坏。") from error
        return {
            "track_id": folder.name,
            "path": str(folder),
            "status": "current" if current else "installed",
            "message": "已核对游戏中的同一版本。" if current else f"赛道已安装到 {folder.name}。",
        }

    def _open(self, root, folder, layout):
        layouts = sorted(p.parent.name for p in (folder / "ui").glob("*/ui_track.json"))
        if layout is not None and (not isinstance(layout, str) or layout not in layouts):
            raise ValueError("这个赛道没有选定的布局。")
        layout = layout or ("outbound" if "outbound" in layouts else layouts[0] if layouts else None)
        selected = folder.name + ("/" + layout if layout else "")
        if _scheme("acmanager"):
            preset = {
                "Mode": "/Pages/Drive/QuickDrive_Practice.xaml",
                "TrackId": selected,
                "Temperature": 22,
                "Time": 43200,
                "WeatherId": "3_clear",
                "TimeMultipler": 1,
            }
            cars = root / "content/cars"
            car = next(
                (p for p in ("abarth500", "ks_toyota_gt86", "bmw_m3_e30") if (cars / p).is_dir()), None
            )
            if car:
                preset["CarId"] = car
            uri = "acmanager://race/quick?" + urlencode({"loadPreset": "1", "preset": json.dumps(preset)})
            message = f"已向 Content Manager 打开练习预设，所选赛道为 {selected}。"
        elif _scheme("steam"):
            uri = "steam://rungameid/244210"
            message = f"已通过 Steam 打开游戏，请在练习中选择 {selected}。"
        else:
            raise RequestError(409, "本机尚未注册 Content Manager 或 Steam 启动入口。")
        os.startfile(uri)
        return {"track_id": folder.name, "layout": layout, "message": message}
