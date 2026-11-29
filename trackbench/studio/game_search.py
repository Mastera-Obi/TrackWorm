"""Cancellable discovery of AC installations on mounted drives."""

from collections import deque
import ctypes
import os
from pathlib import Path
import stat
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4


def drive_roots():
    if os.name != "nt":
        return [Path.home()]
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    drives = [Path(f"{chr(65 + i)}:\\") for i in range(26) if mask & (1 << i)]
    return [p for p in drives if ctypes.windll.kernel32.GetDriveTypeW(str(p)) in (2, 3, 4)]


class GameSearch:
    def __init__(self, known, ready, volumes=drive_roots):
        self.known, self.ready, self.volumes = known, ready, volumes
        self.lock = Lock()
        self.stop = Event()
        self.state = {}

    def begin(self):
        with self.lock:
            if self.state.get("status") == "running":
                return self._snapshot()
            self.stop = Event()
            self.state = {
                "id": uuid4().hex,
                "status": "running",
                "candidates": [],
                "scanned": 0,
                "skipped": 0,
                "message": "正在检查 Steam 游戏库与本机磁盘。",
            }
            Thread(
                target=self._walk, args=(self.stop,), name="TrackWorkbench AC search", daemon=True
            ).start()
            return self._snapshot()

    def _snapshot(self):
        return {**self.state, "candidates": self.state.get("candidates", [])[:]}

    def get(self, key, cancel=False):
        with self.lock:
            if self.state.get("id") != key:
                raise FileNotFoundError("未找到此检索。")
            if cancel:
                self.stop.set()
            return self._snapshot()

    def close(self):
        self.stop.set()

    def _walk(self, stop):
        matches = set()

        def found(p, source):
            if self.ready(p):
                path = p.resolve()
                if path not in matches:
                    matches.add(path)
                    with self.lock:
                        self.state["candidates"].append({"root": str(path), "source": source})

        scanned = skipped = 0
        last = 0
        try:
            for p in self.known():
                found(p, "Steam / 已配置目录")
            queue = deque(self.volumes())
            while queue and not stop.is_set():
                path = queue.popleft()
                scanned += 1
                try:
                    with os.scandir(path) as items:
                        for entry in items:
                            if stop.is_set():
                                break
                            if entry.name.casefold() == "acs.exe":
                                found(path, "磁盘检索")
                            if entry.name.casefold() in ("$recycle.bin", "system volume information"):
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if entry.is_symlink() or (
                                    os.name == "nt"
                                    and entry.stat(follow_symlinks=False).st_file_attributes
                                    & stat.FILE_ATTRIBUTE_REPARSE_POINT
                                ):
                                    if entry.name.casefold() == "assettocorsa":
                                        found(Path(entry.path), "磁盘挂载目录")
                                else:
                                    queue.append(Path(entry.path))
                except OSError:
                    skipped += 1
                if monotonic() - last > 0.25:
                    with self.lock:
                        self.state.update(
                            scanned=scanned,
                            skipped=skipped,
                            message=f"已检查 {scanned:,} 个目录，找到 {len(matches)} 处安装。",
                        )
                    last = monotonic()
            status = "cancelled" if stop.is_set() else "done"
            message = f"{'已停止' if stop.is_set() else '检索完成'}，找到 {len(matches)} 处安装。"
        except Exception:
            status, message = "error", "磁盘检索中断，可选择已找到的目录或手动指定。"
        with self.lock:
            self.state.update(status=status, scanned=scanned, skipped=skipped, message=message)
