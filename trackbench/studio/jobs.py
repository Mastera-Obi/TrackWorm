"""Single-worker construction jobs and their session results."""

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from logging import getLogger
from pathlib import Path
from threading import Condition, Thread
from typing import Callable
from uuid import uuid4


MAX_ACTIVE_JOBS = 5
MAX_JOB_HISTORY = 64
_log = getLogger(__name__)


class RequestError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class JobResult:
    scene: dict
    files: dict[str, Path]
    preview: Path | None
    preview_error: str | None = None
    profile: list = field(default_factory=list)
    profile_reference: str | None = None


@dataclass
class _Job:
    id: str
    name: str
    directory: Path
    run: Callable | None
    status: str = "queued"
    stage: str = "等待处理"
    error: str | None = None
    result: JobResult | None = None
    files: list[dict] = field(default_factory=list)

    def snapshot(self):
        record = {"id": self.id, "name": self.name, "status": self.status,
                  "stage": self.stage, "files": self.files[:]}
        if self.error is not None:
            record["error"] = self.error
        if self.result is not None:
            record["scene"] = self.result.scene
            record["profile"] = self.result.profile
            record["profile_reference"] = self.result.profile_reference
            if self.result.preview is not None:
                record["preview_url"] = f"/api/jobs/{self.id}/preview"
            if self.result.preview_error is not None:
                record["preview_error"] = self.result.preview_error
        return record


def _file_in(directory: Path, path: Path) -> Path:
    if directory.resolve() != directory:
        raise RequestError(404, "任务输出目录已移走。")
    resolved = path.resolve()
    if resolved.parent != directory or not resolved.is_file():
        raise RequestError(404, "此输出文件已移走。")
    return resolved


class Jobs:
    def __init__(self, output: Path):
        self.output = output.resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self._changed = Condition()
        self._jobs = OrderedDict()
        self._queue = deque()
        self._running = False
        self._closed = False
        self._worker = Thread(target=self._work, name="TrackWorkbench studio builder", daemon=True)
        self._worker.start()

    def submit(self, name, runner):
        with self._changed:
            if self._closed:
                raise RequestError(503, "工作台正在关闭。")
            if len(self._queue) + self._running >= MAX_ACTIVE_JOBS:
                raise RequestError(429, "生成队列已满，请等待当前任务结束。")
            if len(self._jobs) >= MAX_JOB_HISTORY:
                for key, job in self._jobs.items():
                    if job.status in {"ready", "error"}:
                        del self._jobs[key]
                        break
            identifier = uuid4().hex
            job = _Job(identifier, name, self.output / identifier, runner)
            self._jobs[identifier] = job
            self._queue.append(job)
            self._changed.notify()
            return job.snapshot()

    def _get(self, identifier):
        if identifier not in self._jobs:
            raise RequestError(404, "没有找到此任务。")
        return self._jobs[identifier]

    def get(self, identifier):
        with self._changed:
            return self._get(identifier).snapshot()

    def output_file(self, identifier, format_name):
        with self._changed:
            job = self._get(identifier)
            if job.result is None:
                raise RequestError(404, "此任务没有可下载的文件。")
            path = (job.result.preview if format_name == "preview"
                    else job.result.files.get(format_name))
            if path is None:
                raise RequestError(404, "此任务没有该格式的文件。")
            return _file_in(job.directory, path)

    def folder(self, identifier):
        with self._changed:
            job = self._get(identifier)
            if job.status != "ready":
                raise RequestError(409, "请等待任务完成。")
            directory = job.directory
            if directory.resolve() != directory or not directory.is_dir():
                raise RequestError(404, "任务输出目录已移走。")
            return directory

    def _set_stage(self, job, stage):
        with self._changed:
            job.stage = stage

    def _work(self):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closed or self._queue)
                if self._closed:
                    return
                job = self._queue.popleft()
                self._running = True
                job.status, job.stage = "running", "正在准备数据"
            try:
                job.directory.mkdir(exist_ok=False)
                if job.directory.resolve() != job.directory:
                    raise ValueError("任务输出目录无效。")
                result = job.run(job.directory, lambda stage: self._set_stage(job, stage))
                files = []
                for format_name, path in result.files.items():
                    path = _file_in(job.directory, path)
                    files.append({"format": format_name, "name": path.name, "size": path.stat().st_size,
                                  "url": f"/api/jobs/{job.id}/files/{format_name}"})
                if result.preview is not None:
                    _file_in(job.directory, result.preview)
            except (OSError, ValueError) as error:
                with self._changed:
                    job.status, job.stage, job.error = "error", "处理失败", str(error)
            except Exception:
                _log.exception("Studio job %s failed", job.id)
                with self._changed:
                    job.status, job.stage, job.error = "error", "处理失败", "生成失败。请检查输入并重试。"
            else:
                with self._changed:
                    job.status, job.stage = "ready", "处理完成"
                    job.result, job.files = result, files
            finally:
                with self._changed:
                    job.run = None
                    self._running = False

    def close(self):
        """Cancel waiting jobs and let the active job publish its output."""
        with self._changed:
            self._closed = True
            for job in self._queue:
                job.status, job.stage, job.error = "error", "已取消", "工作台已关闭。"
                job.run = None
            self._queue.clear()
            self._changed.notify_all()
        self._worker.join()
