"""A single reusable process for construction that can stop inside native or blocking calls."""

import logging
import multiprocessing
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

from ..backend.progress import BuildCancelled, Progress


def _serve(channel, scratch):
    from ..backend import cache_files
    from ..backend.osm import RouteLegError

    cache_files.worker_scratch = scratch
    try:
        while True:
            operation = channel.recv()
            if operation is None:
                return
            function, arguments, directory = operation
            sent_at, last_stage = 0., None
            send_lock = Lock()

            def report(percent, stage):
                nonlocal sent_at, last_stage
                now = monotonic()
                # Never flood IPC with individual mesh counters. A new phase is shown immediately.
                phase = stage.split(" ", 1)[0]
                with send_lock:
                    if phase != last_stage or now - sent_at >= .075:
                        channel.send(("progress", (percent, stage)))
                        sent_at, last_stage = now, phase

            def geometry(layers):
                with send_lock:
                    channel.send(("geometry", layers))

            try:
                result = function(*arguments, directory, Progress(report, geometry=geometry))
            except RouteLegError as error:
                channel.send(("route_error", (str(error), error.details)))
            except (OSError, ValueError) as error:
                channel.send(("error", str(error)))
            except Exception:
                logging.getLogger(__name__).exception("Construction worker failed")
                channel.send(("error", "生成失败。请检查输入并重试。"))
            else:
                channel.send(("result", result))
                # Avoid keeping the previous scene alive during construction of the next job.
                del result
    except (BrokenPipeError, EOFError, ConnectionResetError):
        pass
    finally:
        channel.close()


class BuildWorker:
    """Only the queue's scheduler thread calls run. It reaps the process before releasing a job."""
    def __init__(self, cache):
        self.cache = cache
        self._access = Lock()
        self._owner = None
        self.process = self.channel = self.scratch = None

    def _start(self):
        context = multiprocessing.get_context("spawn")
        self.scratch = TemporaryDirectory(prefix=".trackworm-worker-", dir=self.cache)
        self.channel, child = context.Pipe()
        self.process = context.Process(target=_serve, args=(child, self.scratch.name),
                                       name="TrackWorm construction", daemon=True)
        try:
            self.process.start()
        except BaseException:
            self.close()
            raise
        finally:
            child.close()

    def interrupt(self):
        # recv() can be waiting for the rest of a large IPC frame. Only the
        # scheduler calls run(), and only the current job may interrupt it.
        with self._access:
            if self._owner is not None:
                try:
                    self._owner.terminate()
                except (OSError, ValueError):
                    pass

    def run(self, function, arguments, directory, progress):
        progress.check()
        if self.process is None:
            self._start()
        try:
            with self._access:
                self._owner = self.process
            progress.check()
            self.channel.send((function, arguments, directory))
            while True:
                progress.check()
                if self.channel.poll(.04):
                    kind, payload = self.channel.recv()
                    progress.check()
                    if kind == "progress":
                        progress.update(*payload)
                    elif kind == "geometry":
                        if progress.geometry is not None:
                            progress.geometry(payload)
                    elif kind == "result":
                        return payload
                    elif kind == "error":
                        raise ValueError(payload)
                    elif kind == "route_error":
                        from ..backend.osm import RouteLegError
                        message, detail = payload
                        raise RouteLegError(message, detail["legs"], detail["failed_leg"] - 1,
                                            direction=detail.get("direction"))
                    else:
                        raise RuntimeError("无效的构建进程响应。")
                elif not self.process.is_alive():
                    raise EOFError
        except (EOFError, BrokenPipeError, ConnectionResetError, OSError) as error:
            self.close()
            progress.check()
            raise ValueError("生成进程已退出。下一项任务会自动重新启动。") from error
        finally:
            with self._access:
                self._owner = None
            # Cancellation can also race with receipt of a complete result.
            try:
                progress.check()
            except BuildCancelled:
                self.close()
                raise

    def close(self):
        with self._access:
            self._owner = None
            process, self.process = self.process, None
        if process is not None:
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=1.5)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=1.5)
            if not process.is_alive():
                process.close()
            else:
                logging.getLogger(__name__).error("Worker did not exit after kill")
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        if self.scratch is not None:
            self.scratch.cleanup()
            self.scratch = None
