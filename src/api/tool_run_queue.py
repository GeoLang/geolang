from __future__ import annotations

import threading
import time
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager

# tool tokens expire 300 seconds after signing, and they are signed before the wait
MAXIMUM_WAIT_SECONDS = 120.0
CALLER_DISCONNECT_POLL_SECONDS = 0.05


class WaitedTooLong(Exception):
    pass


class CallerLeftQueue(Exception):
    pass


class ToolRunQueue:
    def __init__(self, limit: Callable[[], int]) -> None:
        self._limit = limit
        self._changed = threading.Condition()
        # callers in the order of their next turn, each with its runs in arrival order
        self._waiting: OrderedDict[str, deque[object]] = OrderedDict()
        self._running: Counter[str] = Counter()

    @contextmanager
    def turn(self, caller: str, caller_disconnected: threading.Event) -> Iterator[None]:
        self._wait_for_turn(caller, caller_disconnected)
        try:
            yield
        finally:
            with self._changed:
                self._running[caller] -= 1
                if not self._running[caller]:
                    del self._running[caller]
                self._changed.notify_all()

    def _wait_for_turn(
        self, caller: str, caller_disconnected: threading.Event
    ) -> None:
        run = object()
        deadline = time.monotonic() + MAXIMUM_WAIT_SECONDS
        with self._changed:
            self._waiting.setdefault(caller, deque()).append(run)
            try:
                while not self._is_next(caller, run):
                    if caller_disconnected.is_set():
                        raise CallerLeftQueue
                    if time.monotonic() >= deadline:
                        raise WaitedTooLong
                    self._changed.wait(CALLER_DISCONNECT_POLL_SECONDS)
                self._running[caller] += 1
                self._waiting.move_to_end(caller)
            finally:
                self._waiting[caller].remove(run)
                if not self._waiting[caller]:
                    del self._waiting[caller]
                self._changed.notify_all()

    def _is_next(self, caller: str, run: object) -> bool:
        if self._running.total() >= self._limit():
            return False
        # min returns the first of equals, so callers with as many runs going take turns
        next_caller = min(self._waiting, key=lambda waiting: self._running[waiting])
        return caller == next_caller and self._waiting[caller][0] is run
