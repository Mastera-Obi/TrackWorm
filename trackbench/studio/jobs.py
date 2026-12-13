"""Single-worker construction jobs and their session results."""

from collections import OrderedDict, deque
from copy import deepcopy
from dataclasses import dataclass, field, replace
from logging import getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Condition, Event, Thread
from time import monotonic, sleep
from typing import Callable
from uuid import uuid4

from ..backend.progress import BuildCancelled, Progress
from .build_worker import BuildWorker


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
    companions: tuple[str, ...] = ()


@dataclass
class _Job:
    id: str
    name: str
    directory: Path
    run: Callable | None
    request: dict | None = None
    cleanup: Callable | None = None
    status: str = "queued"
    stage: str = "等待处理"
    error: str | None = None
    error_details: dict | None = None
    result: JobResult | None = None
    files: list[dict] = field(default_factory=list)
    progress: float = 0
    started: float | None = None
    finished: float | None = None
    committing: bool = False
    geometry: dict = field(default_factory=dict)
    geometry_revision: int = 0
    stop: Event = field(default_factory=Event)
    project_id: str | None = None
    expected: str | None = None
    interrupt_on_close: bool = False

    def snapshot(self, *, brief=False, position=None):
        elapsed = 0 if self.started is None else (self.finished or monotonic()) - self.started
        record = {"id": self.id, "name": self.name, "status": self.status,
                  "project_id": self.project_id or self.id,
                  "stage": self.stage, "progress": self.progress,
                  "geometry_revision": self.geometry_revision,
                  "elapsed_s": round(elapsed, 3),
                  "cancellable": self.status in {"queued", "running"} and not self.committing}
        if self.error is not None:
            record["error"] = self.error
        if position is not None:
            record["queue_position"] = position
        if brief:
            return record
        if self.error_details is not None:
            record["details"] = self.error_details
        record["files"] = self.files[:]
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


def _rename_output(source: Path, destination: Path) -> None:
    """Publish or roll back a complete directory after any brief Windows sharing lock."""
    delays = iter((.05, .1, .2, .4, .8, 1.2, 1.5))
    while True:
        try:
            source.rename(destination)
            return
        except PermissionError as error:
            delay = next(delays, None)
            if getattr(error, "winerror", None) not in (5, 32, 33) or delay is None or destination.exists():
                raise
            sleep(delay)


class Jobs:
    def __init__(self, output: Path, *, cache=None):
        from .library import ProjectLibrary

        self.output = output.resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.builder = BuildWorker(cache or self.output)
        self.library = ProjectLibrary(self.output)
        self._changed = Condition()
        self._jobs = OrderedDict()
        self._queue = deque()
        self._active = None
        self._closed = False
        self._worker = Thread(target=self._work, name="TrackWorm studio builder", daemon=True)
        self._worker.start()

    def submit(self, name, runner, *, request=None, cleanup=None, target=None, expected=None, interrupt_on_close=False):
        with self._changed:
            if self._closed:
                raise RequestError(503, "工作台正在关闭。")
            if len(self._queue) + (self._active is not None) >= MAX_ACTIVE_JOBS:
                raise RequestError(429, "生成队列已满，请等待当前任务结束。")
            if len(self._jobs) >= MAX_JOB_HISTORY:
                for key, job in self._jobs.items():
                    if job.status in {"ready", "error", "cancelled"}:
                        del self._jobs[key]
                        break
            identifier = uuid4().hex
            job = _Job(identifier, name, self.output / identifier, runner, deepcopy(request), cleanup)
            job.project_id, job.expected = target, expected
            job.interrupt_on_close = interrupt_on_close
            self._jobs[identifier] = job
            self._queue.append(job)
            self._changed.notify()
            return job.snapshot(position=len(self._queue))

    def _get(self, identifier):
        if identifier not in self._jobs:
            raise RequestError(404, "没有找到此任务。")
        return self._jobs[identifier]

    def get(self, identifier):
        with self._changed:
            job = self._get(identifier)
            position = self._queue.index(job) + 1 if job.status == "queued" else None
            return job.snapshot(position=position)

    def list(self):
        with self._changed:
            positions = {job.id: index for index, job in enumerate(self._queue, 1)}
            return [job.snapshot(brief=True, position=positions.get(job.id)) for job in self._jobs.values()]

    def geometry(self, identifier):
        with self._changed:
            return self._get(identifier).geometry

    def _show_geometry(self, job, layers):
        with self._changed:
            if job.stop.is_set():
                raise BuildCancelled()
            job.geometry = {**job.geometry, **layers}
            job.geometry_revision += 1
            older = [other for other in self._jobs.values() if other is not job and other.geometry]
            for other in older[:-2]:
                other.geometry = {}

    def dismiss(self, identifier):
        """Drop a session record. Never touch the project index or its files."""
        with self._changed:
            job = self._get(identifier)
            if job.status not in {"ready", "error", "cancelled"}:
                raise RequestError(409, "请先停止任务，等它结束后再移除记录。")
            del self._jobs[identifier]
            return {"removed": identifier}

    def cancel(self, identifier):
        with self._changed:
            job = self._get(identifier)
            if job.status in {"cancelled", "cancelling"}:
                return job.snapshot()
            if job.committing or job.status not in {"queued", "running"}:
                raise RequestError(409, "此任务已进入提交或已经结束。")
            job.stop.set()
            if job.status == "queued":
                self._queue.remove(job)
                self._cleanup(job)
                job.status, job.stage = "cancelled", "已取消"
                job.finished = monotonic()
            else:
                job.status, job.stage = "cancelling", "正在取消"
                self.builder.interrupt()
            return job.snapshot()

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

    def _set_stage(self, job, value, stage):
        with self._changed:
            if job.stop.is_set():
                raise BuildCancelled()
            job.stage = stage
            if value is not None:
                job.progress = max(job.progress, min(98.9, round(value, 1)))

    @staticmethod
    def _cleanup(job):
        cleanup, job.cleanup = job.cleanup, None
        job.run = None
        if cleanup is not None:
            try:
                cleanup()
            except Exception:
                _log.warning("Job %s cleanup failed", job.id, exc_info=True)

    def _build_job(self, job, progress):
        with TemporaryDirectory(prefix=".trackbench-build-", dir=self.output) as workspace:
            directory = Path(workspace).resolve() / job.id
            directory.mkdir()
            progress.check()
            result = job.run(directory, progress)
            progress.check()
            files, published = [], {}
            for format_name, path in result.files.items():
                path = _file_in(directory, path)
                published[format_name] = job.directory / path.name
                files.append({"format": format_name, "name": path.name, "size": path.stat().st_size,
                              "url": f"/api/jobs/{job.id}/files/{format_name}"})
            preview = job.directory / _file_in(directory, result.preview).name if result.preview is not None else None
            result = replace(result, files=published, preview=preview)
            while not self.library.scan_lock.acquire(timeout=.05):
                progress.check()
            try:
                with self._changed:
                    progress.check()
                    job.committing, job.progress, job.stage = True, 99, "正在保存项目，保存完成前请勿退出"
                _rename_output(directory, job.directory)
                try:
                    if job.project_id:
                        self.library.save(job.id,job.name,job.directory,result,job.request,
                                          target=job.project_id,expected=job.expected)
                    else:
                        self.library.save(job.id, job.name, job.directory, result, job.request)
                except BaseException:
                    _rename_output(job.directory, directory)
                    raise
            finally:
                self.library.scan_lock.release()
        return result, files

    def _work(self):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closed or self._queue)
                if self._closed:
                    return
                job = self._queue.popleft()
                self._active = job
                job.status, job.stage = "running", "正在准备数据"
                job.started = monotonic()
            progress = Progress(lambda value, stage: self._set_stage(job, value, stage), job.stop,
                                geometry=lambda layers: self._show_geometry(job, layers))
            result, files, error, details = None, [], None, None
            try:
                result, files = self._build_job(job, progress)
            except BuildCancelled:
                pass
            except (OSError, ValueError) as exc:
                error = str(exc)
                details = getattr(exc, "details", None)
            except Exception:
                _log.exception("Studio job %s failed", job.id)
                error = "生成失败。请检查输入并重试。"
            finally:
                self._cleanup(job)
                with self._changed:
                    if job.stop.is_set() and not job.committing:
                        job.status, job.stage = "cancelled", "已取消"
                        if job.geometry:
                            job.geometry = {}
                            job.geometry_revision += 1
                    elif result is not None:
                        job.status, job.stage, job.progress = "ready", "处理完成", 100
                        job.result, job.files = result, files
                    else:
                        job.status, job.stage, job.error, job.error_details = "error", "处理失败", error, details
                    job.finished = monotonic()
                    self._active = None
                    self._changed.notify_all()

    def close(self):
        """Stop pending construction and allow an atomic publication already in progress to finish."""
        with self._changed:
            self._closed = True
            if self._active and self._active.interrupt_on_close and not self._active.committing:
                self._active.stop.set()
                self.builder.interrupt()
                self._active.status, self._active.stage = "cancelling", "正在取消"
            for job in self._queue:
                job.stop.set()
                job.status, job.stage, job.finished = "cancelled", "工作台已关闭", monotonic()
                self._cleanup(job)
            self._queue.clear()
            self._changed.notify_all()
        self._worker.join()
        with self._changed:
            self.builder.close()
