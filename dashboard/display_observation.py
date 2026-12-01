"""Share short-lived display observations, never mutation admission."""
from __future__ import annotations

import threading
import time


class SessionObservation:
    def __init__(self, ttl: float = 0.75, clock=time.monotonic):
        self._ttl = ttl
        self._clock = clock
        self._build_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._epoch = 0
        self._entry = None

    def invalidate(self):
        with self._state_lock:
            self._epoch += 1
            self._entry = None

    @staticmethod
    def _copy(rows):
        return {name: dict(row) for name, row in rows.items()}

    def read(self, loader):
        with self._build_lock:
            with self._state_lock:
                epoch = self._epoch
                entry = self._entry
                if entry is not None:
                    source, observed, rows = entry
                    if source is loader and 0 <= self._clock() - observed < self._ttl:
                        return self._copy(rows)
            rows = self._copy(loader())
            # An empty result can mean that tmux was unavailable. Do not
            # remember that as evidence that every session has disappeared.
            if rows:
                with self._state_lock:
                    if self._epoch == epoch:
                        self._entry = (loader, self._clock(), rows)
            return self._copy(rows)
