"""Shared display snapshots and invalidation-aware cache primitives."""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, wait


class _DisplayBusy(Exception):
    """A cold display request waited too long for a shared answer."""


class _DisplayReuse:
    """Keep the last successful display result while one refresh runs per query."""

    WAIT_LIMIT = 30.0
    STALE_LIMIT = 30.0
    MAX_ENTRIES = 64
    # Different query keys must not create an unbounded number of concurrent
    # database scans or refresh threads. The HTTP layer already handles Busy.
    MAX_PENDING = 4

    def __init__(self, seconds: float, clock=time.monotonic) -> None:
        self._seconds, self._clock = seconds, clock
        self._lock = threading.Lock()
        self._generation = 0
        self._entries = OrderedDict()
        self._pending = {}

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._entries.clear()

    def get(self, key, compute, *, deadline: float | None = None):
        if deadline is None:
            deadline = time.monotonic() + self.WAIT_LIMIT
        while True:
            with self._lock:
                now = self._clock()
                entry = self._entries.get(key)
                if entry is not None:
                    self._entries.move_to_end(key)
                    finished, answer = entry
                    age = now - finished
                    if 0 <= age < self._seconds:
                        return answer
                    if not 0 <= age < self.STALE_LIMIT:
                        entry = None
                pending = self._pending.get(key)
                leader = pending is None
                if leader:
                    if len(self._pending) >= self.MAX_PENDING:
                        # Preserve a usable answer during overload. Cold
                        # requests get a retryable 503 instead of starting
                        # another expensive build.
                        if entry is not None:
                            return answer
                        raise _DisplayBusy()
                    pending = self._pending[key] = (self._generation, Future())
                generation, future = pending

            if entry is not None:
                if leader:
                    worker = threading.Thread(target=self._refresh, name="dashboard-display",
                                              args=(key, compute, generation, future),
                                              kwargs={"background": True}, daemon=True)
                    try:
                        worker.start()
                    except RuntimeError as error:
                        with self._lock:
                            del self._pending[key]
                            future.set_exception(error)
                        logging.exception("Unable to start dashboard %s refresh", key[0])
                return answer

            if leader:
                self._refresh(key, compute, generation, future)
            if not wait((future,), timeout=max(0, deadline - time.monotonic())).done:
                raise _DisplayBusy()
            with self._lock:
                if generation != self._generation:
                    # A POST invalidated this result while it was being built.
                    if time.monotonic() >= deadline:
                        raise _DisplayBusy()
                    continue
            return future.result()

    def _refresh(self, key, compute, generation, future, *, background=False):
        try:
            result = compute()
        except BaseException as error:
            with self._lock:
                del self._pending[key]
                future.set_exception(error)
            if background:
                logging.exception("Dashboard %s refresh failed", key[0])
        else:
            with self._lock:
                if generation == self._generation:
                    self._entries[key] = (self._clock(), result)
                    self._entries.move_to_end(key)
                    if len(self._entries) > self.MAX_ENTRIES:
                        self._entries.popitem(last=False)
                del self._pending[key]
                future.set_result(result)


class _TimedReuse:
    """Short-lived answers shared across requests, dropped by `invalidate()`.

    An entry is stored only if no invalidation happened since its computation
    started, so a computation that overlapped a state change never outlives it.
    """

    MAX_ENTRIES = 4096

    def __init__(self, seconds: float, clock=time.monotonic) -> None:
        self._seconds, self._clock = seconds, clock
        self._lock = threading.Lock()
        self._generation = 0
        self._entries = OrderedDict()

    def get(self, key):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            started, value = entry
            if not 0 <= self._clock() - started < self._seconds:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def begin(self) -> tuple[float, int]:
        with self._lock:
            return self._clock(), self._generation

    def put(self, key, value, mark: tuple[float, int]) -> None:
        with self._lock:
            if mark[1] != self._generation or not 0 <= self._clock() - mark[0] < self._seconds:
                return
            previous = self._entries.get(key)
            if previous is not None and previous[0] > mark[0]:
                return
            self._entries[key] = (mark[0], value)
            self._entries.move_to_end(key)
            if len(self._entries) > self.MAX_ENTRIES:
                self._entries.popitem(last=False)

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()
