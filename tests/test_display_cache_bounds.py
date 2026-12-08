"""Bound display work across distinct keys while preserving shared answers."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from dashboard.display_cache import _DisplayBusy, _DisplayReuse, _TimedReuse


def test_overload_keeps_stale_answers_and_rejects_new_cold_builds(monkeypatch):
    clock = [0.0]
    cache = _DisplayReuse(4.0, lambda: clock[0])
    monkeypatch.setattr(cache, "MAX_PENDING", 2)
    assert cache.get(("cached",), lambda: "old") == "old"
    clock[0] = 5.0
    release = threading.Event()
    started = [threading.Event(), threading.Event()]

    def build(i):
        started[i].set()
        assert release.wait(5)
        return i

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(cache.get, ("work", i), lambda i=i: build(i)) for i in range(2)]
        try:
            assert all(event.wait(2) for event in started)
            assert cache.get(("cached",), pytest.fail) == "old"
            with pytest.raises(_DisplayBusy):
                cache.get(("cold",), pytest.fail)
            assert len(cache._pending) == 2
        finally:
            release.set()
        assert [future.result(timeout=3) for future in futures] == [0, 1]
    assert not cache._pending
    assert cache.get(("cold",), lambda: "fresh") == "fresh"


def test_timed_cache_is_lru_bounded_and_rejects_expired_or_older_results(monkeypatch):
    clock = [0.0]
    cache = _TimedReuse(10.0, lambda: clock[0])
    monkeypatch.setattr(cache, "MAX_ENTRIES", 2)
    old = cache.begin()
    cache.put("a", "old", old)
    clock[0] = 1.0
    new = cache.begin()
    cache.put("a", "new", new)
    cache.put("a", "late-old", old)
    assert cache.get("a") == "new"
    cache.put("b", "b", new)
    assert cache.get("a") == "new"
    cache.put("c", "c", new)
    assert cache.get("b") is None
    assert cache.get("a") == "new"
    assert len(cache._entries) == 2
    clock[0] = 11.0
    assert cache.get("a") is None
    cache.put("expired", "old", old)
    assert cache.get("expired") is None
    mark = cache.begin()
    cache.invalidate()
    cache.put("invalidated", "old", mark)
    assert not cache._entries
