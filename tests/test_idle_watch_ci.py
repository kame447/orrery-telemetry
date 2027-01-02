"""Declared CI waiting: fail closed, exact attempt binding, durable one-shot."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import idle_watch as iw, idle_watch_ci as ci, server

P = "/project"
PARENT = "Parent"
SHA = "a" * 40
R1 = ci.Run("Owner/Repo", 123, SHA, 1)
R2 = ci.Run("owner/repo", 456, "b" * 40, 2)
CFG = {**iw.DEFAULTS, "parent": PARENT, "wait_policy": "declared_ci",
       "samples": 2, "seconds": 10, "unknown_seconds": 60, "max_resends": 0}
EVIDENCE = {"Parent": {"state": "wait", "seconds": 180, "last_work": None},
            "Kid": {"state": "wait", "seconds": 180, "last_work": 100}}


def rows(parent="wait", kid="wait", revision="session-a"):
    return [dict(name=PARENT, project_key=P, running=True, mail_linked=True,
                 parent_agent=None, act_state=parent, session_action_revision=revision),
            dict(name="Kid", project_key=P, running=True, mail_linked=True,
                 parent_agent=PARENT, act_state=kid)]


@pytest.fixture
def reg(tmp_path):
    return ci.Registry(tmp_path)


def declare(reg, runs=(R1,), kind="ci", now=1000, ttl=600, revision="session-a"):
    return reg.register(P, PARENT, revision, kind, runs, ttl, now)


@pytest.mark.parametrize("value", [
    "https://github.com/owner/repo:1:" + SHA + ":1",
    "owner/../repo:1:" + SHA + ":1",
    "owner/..:1:" + SHA + ":1",
    "owner/repo:-1:" + SHA + ":1",
    "owner/repo:1:short:1",
    "owner/repo:1:" + SHA + ":0",
    "owner/repo:1:" + SHA + ":1;echo",
])
def test_reject_invalid_reference(value):
    with pytest.raises(ValueError):
        ci.Run.parse(value)


def test_no_declaration_does_not_create_db(reg):
    assert ci.Monitor(reg).evaluate(P, CFG, rows(), 1000).state == "unknown"
    assert not reg.path.exists()


def test_repeat_declaration_is_idempotent_and_not_extended(reg):
    ticket = declare(reg)
    assert declare(reg, now=1050, ttl=800) == ticket
    assert reg.get(P)["expires"] == 1600
    assert reg.path.stat().st_mode & 0o777 == 0o600


def test_claim_persists_and_same_declaration_does_not_rearm(reg):
    ticket = declare(reg)
    assert reg.claim(P, PARENT, "session-a", ticket, 1100)
    reopened = ci.Registry(reg.path.parent)
    assert not reopened.claim(P, PARENT, "session-a", ticket, 1101)
    assert declare(reopened, now=1102) == ticket
    assert ci.Monitor(reopened, lambda _: pytest.fail("must not query claimed ticket")).evaluate(
        P, CFG, rows(), 1103).state == "done"


def test_superseding_declaration_cannot_be_claimed_or_cleared_by_stale_ticket(reg):
    ticket = declare(reg)
    next_ticket = declare(reg, runs=(R2,))
    assert next_ticket != ticket
    assert not reg.claim(P, PARENT, "session-a", ticket, 1100)
    assert not reg.clear(P, PARENT, "session-a", ticket)
    assert reg.get(P)["ticket"] == next_ticket
    assert reg.clear(P, PARENT, "session-a", next_ticket)
    assert reg.get(P) is None


def test_expired_and_wrong_generation_never_query_or_claim(reg):
    ticket = declare(reg)
    monitor = ci.Monitor(reg, lambda _: pytest.fail("unexpected external lookup"))
    assert monitor.evaluate(P, CFG, rows(), 1600).state == "unknown"
    assert monitor.evaluate(P, CFG, rows(revision="session-b"), 1100).state == "unknown"
    assert not monitor.claim(P, CFG, rows(revision="session-b"), 1100, ticket)
    assert not monitor.claim(P, CFG, rows(), 1600, ticket)


@pytest.mark.parametrize("change", [
    {"mail_linked": False}, {"parent_agent": "Other"}, {"project_key": "/other"},
    {"running": False}, {"session_action_revision": None}, {"retired_but_alive": True},
])
def test_unknown_parent_identity_is_not_a_condition(reg, change):
    declare(reg)
    rr = rows()
    rr[0].update(change)
    assert ci.Monitor(reg, lambda _: pytest.fail("unexpected query")).evaluate(P, CFG, rr, 1100).state == "unknown"


def test_duplicate_parent_rejected(reg):
    declare(reg)
    rr = rows()
    assert ci.Monitor(reg, lambda _: pytest.fail("unexpected query")).evaluate(P, CFG, rr + [rr[0]], 1100).state == "unknown"


def test_done_declaration_never_polls(reg):
    declare(reg, runs=(), kind="done")
    m = ci.Monitor(reg, lambda _: pytest.fail("unexpected query"))
    assert m.evaluate(P, CFG, rows(), 1100).state == "done"


def test_all_exact_runs_must_be_terminal_and_cache_is_bounded(reg):
    ticket = declare(reg, runs=(R1, R2))
    calls = []
    status = {R1: ("pending", "queued"), R2: ("completed", "failure")}
    def query(run):
        calls.append(run)
        return status[run]
    m = ci.Monitor(reg, query)
    assert m.evaluate(P, CFG, rows(), 1000).state == "pending"
    assert calls == [R1]
    status[R1] = ("completed", "success")
    assert m.evaluate(P, CFG, rows(), 1059).state == "pending"
    assert calls == [R1]
    decision = m.evaluate(P, CFG, rows(), 1060)
    assert decision.state == "ready" and decision.ticket == ticket
    assert [outcome for _, outcome in decision.results] == ["success", "failure"]
    assert calls == [R1, R1, R2]
    assert m.claim(P, CFG, rows(), 1061, ticket)
    assert m.evaluate(P, CFG, rows(), 1062).state == "done"


def test_new_ticket_does_not_reuse_an_earlier_partial_ci_observation(reg):
    old_ticket = declare(reg, runs=(R1, R2))
    status = {R1: ("completed", "success"), R2: ("pending", "in_progress")}
    calls = []

    def query(run):
        calls.append(run)
        return status[run]

    m = ci.Monitor(reg, query)
    assert m.evaluate(P, CFG, rows(), 1000) == ci.Decision("pending", old_ticket)
    assert calls == [R1, R2]
    next_ticket = declare(reg, runs=(R1,), now=1010)
    assert next_ticket != old_ticket

    status[R1] = None
    assert m.evaluate(P, CFG, rows(), 1010) == ci.Decision("unknown", next_ticket)
    assert calls == [R1, R2, R1]
    assert not m.claim(P, CFG, rows(), 1011, old_ticket)
    assert reg.get(P)["claimed"] == 0

    status[R1] = ("completed", "success")
    assert m.evaluate(P, CFG, rows(), 1069) == ci.Decision("unknown", next_ticket)
    assert calls == [R1, R2, R1]
    assert m.evaluate(P, CFG, rows(), 1070) == ci.Decision(
        "ready", next_ticket, ((R1.label(), "success"),))
    assert calls == [R1, R2, R1, R1]
    assert m.claim(P, CFG, rows(), 1071, next_ticket)
    assert m.evaluate(P, CFG, rows(), 1072) == ci.Decision("done", next_ticket)
    assert calls == [R1, R2, R1, R1]


@pytest.mark.parametrize("outcome", [None, ("completed", "unexpected"), ("pending", "unexpected")])
def test_lookup_failure_and_unknown_status_do_not_make_ready(reg, outcome):
    declare(reg)
    assert ci.Monitor(reg, lambda _: outcome).evaluate(P, CFG, rows(), 1001).state == "unknown"


@pytest.mark.parametrize("change,expected", [
    ({}, ("completed", "failure")),
    ({"status": "in_progress", "conclusion": None}, ("pending", "in_progress")),
    ({"id": 999}, None), ({"run_attempt": 2}, None), ({"head_sha": "c" * 40}, None),
    ({"status": "queued", "conclusion": "success"}, None),
    ({"status": "completed", "conclusion": None}, None),
])
def test_query_uses_read_only_exact_attempt_and_validates_response(monkeypatch, change, expected):
    data = dict(id=123, run_attempt=1, head_sha=SHA, status="completed", conclusion="failure")
    data.update(change)
    monkeypatch.setattr(ci.shutil, "which", lambda _: "/usr/bin/gh")
    def fake(args, **kwargs):
        assert args == ["/usr/bin/gh", "api", "--hostname", "github.com", "--method", "GET",
                        "repos/owner/repo/actions/runs/123/attempts/1", "--jq",
                        "{id,run_attempt,head_sha,status,conclusion}"]
        assert kwargs["timeout"] == 8 and kwargs["env"]["GH_PROMPT_DISABLED"] == "1"
        return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode())
    monkeypatch.setattr(ci.subprocess, "run", fake)
    assert ci.read_run(R1) == expected


def test_query_error_is_unknown(monkeypatch):
    monkeypatch.setattr(ci.shutil, "which", lambda _: "/usr/bin/gh")
    def timeout(*a, **k):
        raise ci.subprocess.TimeoutExpired(a[0], 8)
    monkeypatch.setattr(ci.subprocess, "run", timeout)
    assert ci.read_run(R1) is None


def test_config_legacy_default_and_declared_ci_has_no_resends(tmp_path):
    p = tmp_path / "idle-watch.json"
    p.write_text(json.dumps({"projects": {P: {"enabled": True, "parent": PARENT,
                        "wait_policy": "declared_ci"}, "/legacy": {"enabled": True, "parent": "X"},
                        "/bad": {"enabled": True, "parent": "X", "wait_policy": "declared_ci", "max_resends": 1},
                        "/typo": {"enabled": True, "parent": "X", "wait_policy": "CI"}}}))
    config = iw.load_config(p)
    assert config[P]["max_resends"] == 0 and config[P]["wait_policy"] == "declared_ci"
    assert config["/legacy"]["wait_policy"] == "legacy"
    assert set(config) == {P, "/legacy"}


class Rig:
    def __init__(self, reg, query):
        self.wakes, self.human, self.approval = [], [], []
        self.monitor = ci.Monitor(reg, query)
        self.watch = iw.IdleWatch({P: CFG}, lambda *a: self.wakes.append(a),
                                  lambda *a: self.approval.append(a),
                                  condition=self.monitor.evaluate,
                                  notify_unknown=lambda *a: self.human.append(a))
        self.t = 1000
    def advance(self, count, rr=None):
        for _ in range(count):
            self.t += 10
            self.watch.tick(rows() if rr is None else rr, self.t, self.t)


def test_pending_ci_never_wakes_even_after_long_wait(reg):
    declare(reg, ttl=7200)
    rig = Rig(reg, lambda _: ("pending", "in_progress"))
    rig.advance(100)
    assert not rig.wakes and not rig.human


def test_ci_completion_wakes_once_without_resends(reg):
    ticket = declare(reg, ttl=7200)
    state = [("pending", "in_progress")]
    rig = Rig(reg, lambda _: state[0])
    rig.advance(12)
    assert not rig.wakes
    state[0] = ("completed", "cancelled")
    rig.advance(30)
    assert len(rig.wakes) == 1
    assert rig.wakes[0][1]["_ci_ticket"] == ticket and rig.wakes[0][3] == 1


def test_unknown_wait_only_notifies_human_once(reg):
    rig = Rig(reg, lambda _: pytest.fail("no lookup without declaration"))
    rig.advance(100)
    assert not rig.wakes and len(rig.human) == 1
    rig.advance(1, rows(kid="work"))
    rig.advance(20)
    assert len(rig.human) == 2


def test_done_and_ask_do_not_wake_parent(reg):
    declare(reg, runs=(), kind="done")
    rig = Rig(reg, lambda _: pytest.fail("no lookup"))
    rig.advance(20)
    assert not rig.wakes and not rig.human
    rig.advance(20, rows(kid="ask"))
    assert not rig.wakes and len(rig.approval) == 1


def _server_rig(monkeypatch, reg, decision_rows, result):
    (reg.path.parent / "idle-watch.json").write_text(json.dumps({"projects": {
        P: {"enabled": True, "parent": PARENT, "wait_policy": "declared_ci"}}}))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(reg.path.parent))
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda _: {"to"})
    monkeypatch.setattr(server, "_idle_watch_sender", lambda *a, **kw: ("Kid", "mock-token"))
    monkeypatch.setattr(server.idle_watch, "fetch_rows", decision_rows)
    monkeypatch.setattr(server.time, "time", lambda: 1100.)
    sent = []
    monkeypatch.setattr(server, "_mcp_call", lambda m, a, timeout: sent.append(a) or result)
    return sent


def test_delivery_claims_once_before_mail_even_when_delivery_unknown(monkeypatch, reg):
    ticket = declare(reg)
    sent = _server_rig(monkeypatch, reg, lambda _: (rows(), 1100.), {"ok": False})
    m = ci.Monitor(reg, lambda _: ("completed", "failure"))
    cfg = {**CFG, "_ci_ticket": ticket}
    assert server._idle_watch_wake(P, cfg, EVIDENCE, 1, ci_monitor=m) == "delivery_unknown"
    assert len(sent) == 1 and "declared CI finished" in sent[0]["subject"]
    assert "failure" in sent[0]["body_md"] and "not permission to spawn" in sent[0]["body_md"]
    assert reg.get(P)["claimed"] == 1
    assert server._idle_watch_wake(P, cfg, EVIDENCE, 1,
                                 ci_monitor=ci.Monitor(ci.Registry(reg.path.parent))) == "condition_changed"
    assert len(sent) == 1


def test_delivery_rechecks_roster_after_ci_lookup(monkeypatch, reg):
    ticket = declare(reg)
    snapshots = iter([(rows(), 1100.), (rows(kid="work"), 1100.)])
    sent = _server_rig(monkeypatch, reg, lambda _: next(snapshots), {"ok": True})
    m = ci.Monitor(reg, lambda _: ("completed", "success"))
    assert server._idle_watch_wake(P, {**CFG, "_ci_ticket": ticket}, EVIDENCE, 1,
                                 ci_monitor=m) == "state_changed"
    assert not sent and reg.get(P)["claimed"] == 0


def test_delivery_obeys_live_disabled_policy(monkeypatch, reg):
    ticket = declare(reg)
    sent = _server_rig(monkeypatch, reg, lambda _: (rows(), 1100.), {"ok": True})
    (reg.path.parent / "idle-watch.json").write_text(json.dumps({"projects": {
        P: {"enabled": False, "parent": PARENT, "wait_policy": "declared_ci"}}}))
    m = ci.Monitor(reg, lambda _: ("completed", "success"))
    assert server._idle_watch_wake(P, {**CFG, "_ci_ticket": ticket}, EVIDENCE, 1,
                                 ci_monitor=m) == "policy_changed"
    assert not sent and reg.get(P)["claimed"] == 0


def _watch_rig(monkeypatch, reg, recheck, send):
    clock = [1010.]
    _server_rig(monkeypatch, reg, lambda _: (recheck(), clock[0]), None)
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    monkeypatch.setattr(server, "_mcp_call", send)
    monitor = ci.Monitor(reg, lambda _: ("completed", "success"))
    statuses = []

    def wake(*args):
        statuses.append(server._idle_watch_wake(*args, ci_monitor=monitor))
        return statuses[-1]

    watch = iw.IdleWatch({P: CFG}, wake, lambda *a: None, condition=monitor.evaluate)

    def tick(snapshot):
        clock[0] += 10
        watch.tick(snapshot, clock[0], clock[0])

    return tick, statuses


@pytest.mark.parametrize("observed_work", [True, False])
def test_abort_before_sending_still_notifies_once_later(monkeypatch, reg, observed_work):
    """A child that starts working at the final check must not silence the wait."""
    declare(reg, ttl=3600)
    checks, sent = [], []

    def recheck():
        checks.append(1)
        return rows(kid="work") if len(checks) == 2 else rows()

    tick, statuses = _watch_rig(
        monkeypatch, reg, recheck, lambda m, a, timeout: sent.append(a) or {"ok": True})
    while not statuses:
        tick(rows())
    assert statuses == ["state_changed"] and not sent and not reg.get(P)["claimed"]
    if observed_work:
        tick(rows(kid="work"))
    for _ in range(20):
        tick(rows())
    assert statuses == ["state_changed", "sent"]
    assert len(sent) == 1 and reg.get(P)["claimed"] == 1


@pytest.mark.parametrize("failure", ["raises", "unknown"])
def test_uncertain_send_is_never_repeated(monkeypatch, reg, failure):
    declare(reg, ttl=3600)
    sent = []

    def send(method, args, timeout):
        sent.append(args)
        if failure == "raises":
            raise OSError("connection lost")
        return {"ok": False}

    tick, _ = _watch_rig(monkeypatch, reg, rows, send)
    for index in range(30):
        try:
            tick(rows(kid="work") if index == 15 else rows())
        except OSError:
            pass
    assert len(sent) == 1 and reg.get(P)["claimed"] == 1


@pytest.mark.parametrize("samples,poll", [(3, 10), (1, 60)])
def test_retry_waits_a_full_window_from_the_next_idle_sample(monkeypatch, reg, samples, poll):
    declare(reg, ttl=3600)
    clock, checks, calls = [1010.], [], []
    _server_rig(monkeypatch, reg, lambda _: (recheck(), clock[0]), {"ok": True})
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    monitor = ci.Monitor(reg, lambda _: ("completed", "success"))

    def recheck():
        checks.append(1)
        return rows(kid="work") if len(checks) == 2 else rows()

    def wake(*args):
        calls.append((clock[0], server._idle_watch_wake(*args, ci_monitor=monitor)))
        return calls[-1][1]

    cfg = {**CFG, "samples": samples, "seconds": 60, "poll": poll}
    watch = iw.IdleWatch({P: cfg}, wake, lambda *a: None, condition=monitor.evaluate)
    for _ in range(30):
        clock[0] += poll
        watch.tick(rows(), clock[0], clock[0])
    assert [status for _, status in calls] == ["state_changed", "sent"]
    # The first sample after the abort starts the new streak.
    assert calls[1][0] - calls[0][0] >= poll + 60
