"""Instance-declared waits use observed Mail identity, not project or name."""
import json
import logging
from types import SimpleNamespace

import pytest

from dashboard import declared_waits as dw, idle_watch as iw, server

I = "123456781234123412341234567890ab"
HYPHENATED = "12345678-1234-1234-1234-1234567890ab"
OTHER = "a" * 32
POLICY = {"enabled": True, "wait_policy": "declared", "poll": 10, "stale": 30}
CFG = {I: {"wait_policy": "declared", "poll": 10, "stale": 30}}


def row(agent=7, instance=HYPHENATED, revision="rev1", **overrides):
    return dict(name="Twin", mail_instance_id=instance, mail_agent_id=agent,
                observation={"state": "observed"}, session_action_revision=revision,
                running=True, act_state="wait", retired=False) | overrides


def begin(reg, agent="7", revision="rev1"):
    return reg.begin(I, agent, revision, "CI fixture", 60, 100)


def test_instance_registry_is_separate_and_names_are_not_identity(tmp_path):
    reg = dw.Registry(tmp_path, instance=True)
    legacy = dw.Registry(tmp_path)
    old = legacy.begin(I, "7", "rev1", "legacy", 60, 100)
    first = begin(reg)
    second = begin(reg, "8")
    assert reg.path != legacy.path
    assert not reg.close(I, "7", old)
    current = reg.current(I, [row(), row(8)], 160)
    assert [(r["mail_agent_id"], r["ticket"]) for r in current] == [(7, first), (8, second)]
    assert all(r["mail_instance_id"] == I and r["name"] == "Twin" for r in current)
    assert reg.current(I, [row(name="Renamed")], 160)[0]["ticket"] == first
    assert legacy.list(I)[0]["ticket"] == old
    assert reg.current(OTHER, [row(instance=OTHER)], 160) == []


@pytest.mark.parametrize("rows", [
    [], [row(), row()], [row(), row(instance=OTHER)], [row(instance=OTHER)],
    [row(agent="7")], [row(agent=True)], [row(agent=None)],
    [row(observation={"state": "unknown"})], [row(observation=None)],
    [row(running=False)], [row(retired=True)], [row(retired_but_alive=True)],
    [row(node_kind="external_mcp")], [row(act_state=None)],
    [row(revision="")], [row(revision="rev2")],
])
def test_ambiguous_or_stale_instance_row_cannot_notify(tmp_path, rows):
    reg = dw.Registry(tmp_path, instance=True)
    begin(reg)
    notices = []
    monitor = dw.Monitor(reg, lambda *a: notices.append(a), logging)
    monitor.tick(I, CFG[I], rows, 200)
    assert not notices
    assert reg.list(I)[0]["notified"] == 0


@pytest.mark.parametrize("agent", ["0", "07", "-1", "9223372036854775808", "Twin", True])
def test_instance_agent_ids_must_be_canonical(tmp_path, agent):
    reg = dw.Registry(tmp_path, instance=True)
    with pytest.raises(ValueError):
        begin(reg, agent)
    assert not reg.path.exists()


def test_instance_expiration_once_after_session_change(tmp_path):
    reg = dw.Registry(tmp_path, instance=True)
    old = begin(reg)
    new = begin(reg, revision="rev2")
    assert old != new and not reg.close(I, "7", old)
    notices = []
    for _ in range(2):
        monitor = dw.Monitor(reg, lambda *a: notices.append(a), logging)
        monitor.tick(I, CFG[I], [row(revision="rev1")], 200)
        monitor.tick(I, CFG[I], [row(revision="rev2", act_state="ask")], 200)
        monitor.tick(I, CFG[I], [row(revision="rev2")], 200)
    assert [n[1]["ticket"] for n in notices] == [new]


def test_instance_opt_in_and_duplicate_aliases(tmp_path):
    path = tmp_path / "idle-watch.json"
    path.write_text(json.dumps({"instances": {HYPHENATED: POLICY}}))
    assert iw.load_config(path) == {}
    assert iw.load_instance_config(path) == CFG
    path.write_text(json.dumps({"instances": {HYPHENATED: POLICY, I: POLICY}}))
    assert iw.load_instance_config(path) == {}
    path.write_text(json.dumps({"instances": {I: dict(POLICY, poll=True), OTHER: {"enabled": True}}}))
    assert iw.load_instance_config(path) == {}


@pytest.mark.parametrize("actual,enabled,expected", [
    (HYPHENATED, I, I), (HYPHENATED, OTHER, None), (None, I, None),
])
def test_only_current_instance_policy_selected(monkeypatch, tmp_path, actual, enabled, expected):
    path = tmp_path / "idle-watch.json"
    path.write_text(json.dumps({"projects": {"/legacy": {"enabled": True, "parent": "Parent"}},
                                "instances": {enabled: POLICY}}))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", SimpleNamespace(mail_instance_id=actual) if actual else None)
    started = []
    def thread(**kwargs):
        started.append(kwargs)
        return SimpleNamespace(start=lambda: None)
    monkeypatch.setattr(server.threading, "Thread", thread)
    server._start_idle_watch()
    assert len(started) == 1
    config, instance = started[0]["args"]
    assert instance == expected
    assert config == (CFG if expected else iw.load_config(path))


def test_one_roster_read_per_tick_and_no_mail(monkeypatch, tmp_path):
    reg = dw.Registry(tmp_path, instance=True)
    begin(reg)
    samples = [([row()], 100), ([row()], 200), ([row()], 200)]
    requested, notices, delays = [], [], []
    class Stop:
        def is_set(self):
            return not samples
        def wait(self, poll):
            delays.append(poll)
    def fetch(port, **kwargs):
        requested.append(kwargs)
        return samples.pop(0)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_provider_stop", Stop())
    monkeypatch.setattr(server.time, "time", lambda: 200)
    monkeypatch.setattr(iw, "fetch_rows", fetch)
    monkeypatch.setattr(server, "_declared_wait_notify", lambda *a: notices.append(a))
    monkeypatch.setattr(server, "_idle_watch_wake", lambda *a: pytest.fail("Mail sent"))
    monkeypatch.setattr(server, "_idle_watch_notify", lambda *a: pytest.fail("legacy notice"))
    server._idle_watch_run(CFG, I)
    assert requested == [{"require_instance": I}] * 3
    assert delays == [10, 10, 10]
    assert len(notices) == 1
    assert notices[0][1]["mail_agent_id"] == 7
