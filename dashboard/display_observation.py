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

    def read(self, loader, *, identity=lambda: True):
        """Reuse only when the current endpoint has a verified identity.

        Check again after loading, since the endpoint can change during its
        several commands. Missing identity permits a fresh observation but
        never reuse. An invalidation overlapping a read prevents publication.
        """
        with self._build_lock:
            for _ in range(2):
                key = identity()
                with self._state_lock:
                    epoch = self._epoch
                    entry = self._entry
                    if entry is not None:
                        source, cached_key, observed, rows = entry
                        if (key is not None and cached_key == key and source is loader
                                and 0 <= self._clock() - observed < self._ttl):
                            return self._copy(rows)
                        self._entry = None
                rows = self._copy(loader())
                if key is None:
                    return rows
                if identity() != key:
                    continue
                # An empty result can mean that tmux was unavailable.
                if rows:
                    with self._state_lock:
                        if self._epoch == epoch:
                            self._entry = (loader, key, self._clock(), rows)
                return self._copy(rows)
            # Repeated endpoint changes cannot establish a coherent roster.
            return {}
