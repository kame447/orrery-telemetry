import asyncio
import json
from types import SimpleNamespace

import pytest

from dashboard import declared_waits as dw, fresh_declared_waits as fw

I = "12345678-1234-1234-1234-1234567890ab"
KEY = I.replace("-", "")
REV = "a" * 64


def row(agent=7, **overrides):
    return dict(name="Kid", mail_instance_id=I, mail_agent_id=agent,
                session_action_revision=REV, native_launch_unended=True,
                running=True, retired=False,
                observation={"state": "observed", "age_ms": 10}) | overrides


@pytest.fixture
def rig(tmp_path):
    time = [100.]
    calls = []
    payload = {"mail_instance_id": I, "agents": [row(), row(8)], "observation_truncated": False}
    context = {"server_mode": "fresh", "root": str(tmp_path), "mail_instance_id": I}
    def load():
        return context, {}
    async def roster():
        calls.append("roster")
        return payload
    async def observe(query, revision, classifier, *, deadline):
        calls.append((query, revision, deadline))
        return "wait"
    (tmp_path / "idle-watch.json").write_text(json.dumps({"instances": {
        I: {"enabled": True, "wait_policy": "declared"}}}))
    backend = SimpleNamespace(client=SimpleNamespace(_load=load), roster=roster)
    service = fw.Service(backend, observe, clock=lambda: time[0], monotonic=lambda: time[0])
    return service, time, calls, payload


def run(coro):
    return asyncio.run(coro)


def test_only_expired_target_is_observed_and_notice_is_once(rig):
    service, time, calls, _ = rig
    ticket = run(service.begin("7", "CI", 60))
    run(service.begin("8", "other", 30))
    assert ticket
    assert run(service.status())[0]["state"] is None
    assert run(service.check("7")) == {"state": "pending", "notice": False}
    assert all(c == "roster" for c in calls)
    time[0] = 161
    result = run(service.check("7"))
    assert result == {"state": "overdue_wait", "notice": True, "mail_agent_id": 7,
                      "reason": "CI", "deadline": 160}
    assert [c for c in calls if c != "roster"] == [
        ({"mail_instance_id": I, "mail_agent_id": 7}, REV, 166)]
    assert run(service.check("7")) == {"state": "already_reported", "notice": False}
    assert run(service.status())[1]["notified"] == 0


@pytest.mark.parametrize("change", [
    {"running": False}, {"retired": True}, {"native_launch_unended": False},
    {"mail_instance_id": "b" * 32}, {"session_action_revision": "b" * 64},
    {"node_kind": "external_mcp"}, {"observation": {"state": "unknown"}},
    {"observation": {"state": "observed", "age_ms": 5000}},
    {"observation": {"state": "observed", "age_ms": True}},
])
def test_stale_or_unobserved_launch_does_not_read_pane(rig, change):
    service, time, calls, payload = rig
    run(service.begin("7", "CI", 60))
    time[0] = 200
    payload["agents"][0].update(change)
    assert run(service.check("7")) == {"state": "unobserved", "notice": False}
    assert all(c == "roster" for c in calls)
    assert service.registry.list(KEY)[0]["notified"] == 0


@pytest.mark.parametrize("state", [None, "work", "ask", "question"])
def test_only_wait_can_report(rig, state):
    service, time, _, _ = rig
    run(service.begin("7", "CI", 60))
    time[0] = 200
    async def observe(*args, **kwargs):
        return state
    service.observe = observe
    assert not run(service.check("7"))["notice"]
    assert service.registry.list(KEY)[0]["notified"] == 0


def test_close_or_replacement_during_capture_does_not_report(rig):
    service, time, _, _ = rig
    ticket = run(service.begin("7", "CI", 60))
    time[0] = 200
    async def observe(*args, **kwargs):
        assert service.close("7", ticket)
        service.registry.begin(KEY, "7", "b" * 64, "next", 30, 200)
        return "wait"
    service.observe = observe
    assert run(service.check("7")) == {"state": "changed", "notice": False}
    assert service.registry.list(KEY)[0]["notified"] == 0


def test_fresh_registry_is_not_instance_registry(rig):
    service, _, _, _ = rig
    legacy = dw.Registry(service.root, instance=True)
    old = legacy.begin(KEY, "7", REV, "legacy", 60, 100)
    assert service.registry.path != legacy.path
    assert not service.close("7", old)
    assert run(service.status()) == []
    assert run(service.begin("7", "fresh", 60)) != old
    assert legacy.list(KEY)[0]["ticket"] == old


@pytest.mark.parametrize("change", [
    {"observation_truncated": True}, {"mail_instance_id": "b" * 32},
    {"agents": [None]}, {"error": "unavailable"}, {"ok": False},
])
def test_incomplete_or_wrong_instance_roster_is_refused(rig, change):
    service, _, calls, payload = rig
    payload.update(change)
    with pytest.raises(ValueError):
        run(service.begin("7", "CI", 60))
    assert calls == ["roster"]
    assert not service.registry.path.exists()


def test_duplicate_agent_id_is_not_admitted(rig):
    service, _, _, payload = rig
    payload["agents"].append(row())
    with pytest.raises(ValueError):
        run(service.begin("7", "CI", 60))


def test_opt_out_during_read_cannot_claim(rig):
    service, time, _, _ = rig
    run(service.begin("7", "CI", 60))
    time[0] = 200
    async def observe(*args, **kwargs):
        (service.root / "idle-watch.json").unlink()
        return "wait"
    service.observe = observe
    with pytest.raises(ValueError, match="opted in"):
        run(service.check("7"))
    assert service.registry.list(KEY)[0]["notified"] == 0


@pytest.mark.parametrize("provider,text,expected", [
    ("claude", "❯\n\nfixture | Sonnet 5 | ctx: 30% used\n", "wait"),
    ("claude", "❯\n", None),
    ("claude", "❯ unfinished draft\nfixture | Sonnet 5 | ctx: 30% used\n", None),
    ("claude", "✳ Processing… (4s · 10 tokens)\n❯\nfixture | Sonnet 5 | ctx: 30% used\n", "work"),
    ("codex", "› Ask Codex to do anything\n\n  GPT-6.1-Sol high · ~/project\n", "wait"),
    ("codex", "• Working (17s • esc to interrupt)\n› Ask Codex to do anything\n\n  GPT-6.1-Sol high · ~/project\n", "work"),
    ("codex", "›\n", None),
    ("unknown", "❯\n", None),
])
def test_current_ui_classification_is_conservative(provider, text, expected):
    assert fw.classify(text, provider) == expected


@pytest.mark.parametrize("text,expected", [
    ("─"*80+"\n» Ask Codex to do anything\n"+"─"*80+"\n  GPT-6.1-Sol high · ~/project\n  ← for agents · ? for shortcuts\n", "wait"),
    ("›\nold output\n"+"─"*80+"\n» unsent draft\n"+"─"*80+"\n  GPT-6.1-Sol high · ~/project\n  ← for agents · ? for shortcuts\n", None),
    ("◦ Reviewing changes…\n› Ask Codex to do anything\n\n  GPT-6.1-Sol high · ~/project\n", None),
    ("• Queued follow-up inputs\n  ? 1 question\n› Ask Codex to do anything\n\n  GPT-6.1-Sol high · ~/project\n", None),
])
def test_codex_current_prompt_and_ambiguous_status(text, expected):
    assert fw.classify(text, "codex") == expected


def test_negative_observation_age_never_becomes_fresh(rig):
    service, _, _, payload = rig
    payload["agents"][0]["observation"]["age_ms"] = -1
    values = iter((100, 100.010))
    service.monotonic = lambda: next(values)
    with pytest.raises(ValueError, match="no unique"):
        run(service.begin("7", "CI", 60))
