"""Background work that waits for a quiet moment in the web server.

Answers kept from before a change (``db.cached_aggregate``'s *background*)
are worked out again off the request: Then and now, Young faces, the review
queue's loose faces, photo stacks. Each of those is seconds of Python at
200,000 items, and Python runs one thread at a time: started straight away,
several at once, they made every page opened just after a change wait on
them (the filter list went from a third of a second to four).

So they queue here, one worker for all of them, and each waits until no page
has been asked for in the last moment (:data:`QUIET`). A household that never
pauses still gets its fresh answers: nothing waits longer than
:data:`LONGEST`.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable

log = logging.getLogger(__name__)

#: Seconds with no page asked for before queued work starts.
QUIET = 0.5
#: The longest any queued work waits for that moment.
LONGEST = 20.0

_lock = threading.Condition()
_busy = 0
_last = 0.0
_queue: deque[tuple[float, Callable[[], None]]] = deque()
_worker: threading.Thread | None = None


def started() -> None:
    """A page was asked for (``before_request``)."""
    global _busy, _last
    with _lock:
        _busy += 1
        _last = time.monotonic()


def finished() -> None:
    """A page was answered (``teardown_request``)."""
    global _busy, _last
    with _lock:
        _busy = max(0, _busy - 1)
        _last = time.monotonic()
        _lock.notify_all()


def is_quiet(now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    with _lock:
        return _busy == 0 and now - _last >= QUIET


def later(work: Callable[[], None]) -> None:
    """Run *work* on the background worker at the next quiet moment."""
    global _worker
    with _lock:
        _queue.append((time.monotonic(), work))
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, daemon=True, name="ninaivu-quiet")
            _worker.start()
        _lock.notify_all()


def _wait_turn(queued: float) -> None:
    """Return once the server is quiet, or *queued* is :data:`LONGEST` ago."""
    with _lock:
        while True:
            now = time.monotonic()
            if now - queued >= LONGEST:
                return
            if _busy == 0:
                left = QUIET - (now - _last)
                if left <= 0:
                    return
            else:
                left = QUIET
            _lock.wait(min(left, LONGEST - (now - queued)))


def _run() -> None:
    global _worker
    while True:
        with _lock:
            if not _queue:
                _worker = None
                return
            queued, work = _queue.popleft()
        _wait_turn(queued)
        try:
            work()
        except Exception:                                   # noqa: BLE001 - keep the worker
            log.warning("background work failed", exc_info=True)


def drain(timeout: float = 30.0) -> bool:
    """Wait until everything queued has run (for tests and the benchmark)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with _lock:
            if not _queue and (_worker is None or not _worker.is_alive()):
                return True
        time.sleep(0.01)
    return False
