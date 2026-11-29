"""Cooperative progress for the synchronous build and export pipeline."""

from concurrent.futures import Future
from threading import BoundedSemaphore, Event, Thread


class BuildCancelled(Exception):
    """The user requested that this operation stop before publication."""


class Progress:
    def __init__(self, report, stop=None, start=0, end=100, geometry=None):
        self._report = report
        self._stop = Event() if stop is None else stop
        self._start = start
        self._end = end
        self.geometry = geometry

    def check(self):
        if self._stop.is_set():
            raise BuildCancelled()

    def update(self, percent, stage):
        """Report a milestone or a measured fraction within this range."""
        self.check()
        current = None if percent is None else self._start + (self._end - self._start) * percent / 100
        self._report(current, stage)

    def __call__(self, stage):
        self.update(None, stage)

    def section(self, start, end):
        scale = (self._end - self._start) / 100
        return Progress(self._report, self._stop, self._start + scale * start, self._start + scale * end, self.geometry)


def checkpoint(progress):
    if progress is not None:
        progress.check()


def update(progress, percent, stage):
    if progress is not None:
        progress.update(percent, stage)


def section(progress, start, end):
    return progress.section(start, end) if progress is not None else None


_NETWORK_SLOTS = BoundedSemaphore(8)


def network_wait(operation, progress):
    """Wait cancellably on a bounded transport call with no publication side effects."""
    if progress is None:
        return operation()
    progress.check()
    while not _NETWORK_SLOTS.acquire(timeout=.12):
        progress.check()
    result = Future()

    def fetch():
        try:
            result.set_result(operation())
        except BaseException as error:
            result.set_exception(error)
        finally:
            _NETWORK_SLOTS.release()

    try:
        progress.check()
        Thread(target=fetch, name="TrackWorkbench network", daemon=True).start()
    except BaseException:
        _NETWORK_SLOTS.release()
        raise
    while not result.done():
        progress.check()
        try:
            result.result(timeout=.12)
        except TimeoutError:
            continue
    progress.check()
    return result.result()
