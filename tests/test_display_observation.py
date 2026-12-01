from concurrent.futures import ThreadPoolExecutor
import threading

from dashboard import server
from dashboard.display_observation import SessionObservation


def test_concurrent_display_reads_share_and_copy():
    cache = SessionObservation()
    calls = []
    def read():
        calls.append(1)
        return {"Agent": {"pane_pid": 10}}
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: cache.read(read), range(20)))
    assert len(calls) == 1
    results[0]["Agent"]["pane_pid"] = 99
    assert results[1]["Agent"]["pane_pid"] == 10
    assert cache.read(read)["Agent"]["pane_pid"] == 10


def test_expiry_empty_and_invalidation_during_read():
    clock = [0.0]
    cache = SessionObservation(clock=lambda: clock[0])
    count = []
    def read():
        count.append(1)
        return {"Agent": {"pane_pid": len(count)}}
    assert cache.read(read)["Agent"]["pane_pid"] == 1
    clock[0] = 1.0
    assert cache.read(read)["Agent"]["pane_pid"] == 2
    calls = []
    def empty():
        calls.append(1)
        return {}
    assert cache.read(empty) == cache.read(empty) == {}
    assert len(calls) == 2
    entered, release = threading.Event(), threading.Event()
    def blocked():
        entered.set()
        assert release.wait(2)
        return {"Agent": {"pane_pid": 3}}
    cache.invalidate()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(cache.read, blocked)
        assert entered.wait(2)
        cache.invalidate()
        release.set()
        assert future.result()["Agent"]["pane_pid"] == 3
    assert cache._entry is None


def test_roster_and_graph_share_only_display_observation(monkeypatch):
    cache = SessionObservation()
    monkeypatch.setattr(server, "_DISPLAY_SESSION_OBSERVATION", cache)
    calls = []
    def read():
        calls.append(1)
        return {"Agent": {"pane_pid": len(calls)}}
    monkeypatch.setattr(server, "tmux_state", read)
    monkeypatch.setattr(server, "build_agents", lambda days: [
        {"name": "Agent", **server._display_tmux_state()["Agent"]}])
    monkeypatch.setattr(server, "graph_payload", lambda *args: server._display_tmux_state())
    assert server._AgentsAnswer(30).payload["agents"][0]["pane_pid"] == 1
    assert server._graph_response(4, False, False)["Agent"]["pane_pid"] == 1
    assert len(calls) == 1
    # Non-display paths (especially mutations) never use the display memo.
    assert server._display_tmux_state()["Agent"]["pane_pid"] == 2
    server.invalidate_display_reuse()
    assert server._AgentsAnswer(30).payload["agents"][0]["pane_pid"] == 3
