import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from dashboard import declared_waits as dw, idle_watch as iw

P = "/fixture"
CFG = {P: {**iw.DEFAULTS, "parent": "Parent", "wait_policy": "declared"}}


def row(name="Kid", state="wait", revision="rev1", **overrides):
    return dict(name=name, project_key=P, running=True, mail_linked=True,
                session_action_revision=revision, act_state=state) | overrides


def begin(reg, reason="CI fixture", ttl=60, now=100):
    return reg.begin(P, "Kid", "rev1", reason, ttl, now)


def test_retry_never_extends_deadline_and_close_is_exact(tmp_path):
    reg = dw.Registry(tmp_path)
    ticket = begin(reg)
    assert begin(reg, ttl=600, now=150) == ticket
    assert reg.list(P)[0]["deadline"] == 160
    with pytest.raises(ValueError):
        begin(reg, "different")
    assert not reg.close(P, "Kid", "0" * 32)
    assert not reg.close("/different", "Kid", ticket)
    assert reg.close(P, "Kid", ticket)
    assert reg.list(P) == []
    assert begin(reg) != ticket


def test_new_session_cannot_inherit_old_wait(tmp_path):
    reg = dw.Registry(tmp_path)
    old = begin(reg)
    assert reg.current(P, [row(revision="rev2")], 110) == []
    new = reg.begin(P, "Kid", "rev2", "new work", 60, 110)
    assert new != old
    assert not reg.close(P, "Kid", old)
    assert reg.current(P, [row(revision="rev2")], 120)[0]["ticket"] == new


@pytest.mark.parametrize("rows", [[], [row(), row()], [row(retired_but_alive=True)],
                                   [row(running=False)], [row(mail_linked=False)],
                                   [row(project_key="/other")], [row(revision="")]])
def test_no_unique_current_identity(rows):
    assert dw.live_revision(rows, P, "Kid") is None


@pytest.mark.parametrize("reason,ttl", [("", 30), ("a\nb", 30), ("a" * 241, 30),
                                        ("ok", 0), ("ok", True), ("ok", 86401)])
def test_invalid_declaration_not_written(tmp_path, reason, ttl):
    reg = dw.Registry(tmp_path)
    with pytest.raises(ValueError):
        begin(reg, reason, ttl)
    assert not reg.path.exists()


def test_expiration_once_across_monitor_restart_and_other_busy_agent(tmp_path):
    reg = dw.Registry(tmp_path)
    ticket = begin(reg)
    notices, mail = [], []
    rows = [row(), row("Parent", "work", "parent1")]
    for t in (110, 159, 160, 170, 180):
        monitor = dw.Monitor(reg, lambda *a: notices.append(a), logging)
        watch = iw.IdleWatch(CFG, lambda *a: mail.append(a), lambda *a: mail.append(a),
                             declared=monitor.tick)
        watch.tick(rows, t, t)
    assert [n[1]["ticket"] for n in notices] == [ticket]
    assert not mail
    assert reg.list(P)[0]["notified"] == 1


@pytest.mark.parametrize("state", ["work", "ask", None])
def test_only_current_wait_may_notify(tmp_path, state):
    reg = dw.Registry(tmp_path)
    begin(reg)
    notices = []
    monitor = dw.Monitor(reg, lambda *a: notices.append(a), logging)
    monitor.tick(P, CFG[P], [row(state=state)], 170)
    assert not notices
    monitor.tick(P, CFG[P], [row()], 171)
    assert len(notices) == 1


def test_stale_sample_and_empty_registry_never_send(tmp_path):
    reg = dw.Registry(tmp_path)
    notices, mail = [], []
    monitor = dw.Monitor(reg, lambda *a: notices.append(a), logging)
    watch = iw.IdleWatch(CFG, lambda *a: mail.append(a), lambda *a: mail.append(a),
                         declared=monitor.tick)
    for t in range(100, 500, 10):
        watch.tick([row(), row("Parent")], t, t)
    assert not reg.path.exists()
    begin(reg)
    watch.tick([row()], 100, 300)
    watch.tick([row()], 310, 300)
    assert not notices and not mail


def test_two_monitors_claim_same_expiration_only_once(tmp_path):
    reg = dw.Registry(tmp_path)
    begin(reg)
    wait = reg.list(P)[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda _: reg.claim_overdue(wait, 200), range(4)))
    assert claims.count(True) == 1


def test_wait_closed_before_claim_cannot_notify(tmp_path):
    reg = dw.Registry(tmp_path)
    ticket = begin(reg)
    wait = reg.list(P)[0]
    assert reg.close(P, "Kid", ticket)
    assert not reg.claim_overdue(wait, 200)


def test_registry_refuses_symlink(tmp_path):
    reg = dw.Registry(tmp_path)
    other = tmp_path / "unrelated"
    other.write_text("keep")
    reg.path.symlink_to(other)
    with pytest.raises(ValueError):
        begin(reg)
    assert other.read_text() == "keep"


def test_declared_policy_opt_in_and_legacy_unchanged(tmp_path):
    f = tmp_path / "config.json"
    f.write_text(json.dumps({"projects": {
        "a": {"enabled": True, "parent": "A", "wait_policy": "declared"},
        "b": {"enabled": True, "parent": "B"},
        "c": {"enabled": True, "parent": "C", "wait_policy": "typo"}}}))
    cfg = iw.load_config(f)
    assert cfg["a"]["wait_policy"] == "declared"
    assert "wait_policy" not in cfg["b"]
    assert "c" not in cfg


def test_instance_mode_does_not_start_declared_project_watch(monkeypatch, tmp_path):
    from dashboard import server
    (tmp_path / "idle-watch.json").write_text(json.dumps({"projects": {
        P: {"enabled": True, "parent": "Parent", "wait_policy": "declared"}}}))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", object())
    monkeypatch.setattr(server.threading, "Thread", lambda *a, **k: pytest.fail("thread started"))
    server._start_idle_watch()
