"""A Claude agent waiting with background shells is not idle (#470)."""
import pytest

from dashboard import idle_watch
from test_dashboard_runtime_cache import server

RULE = "─" * 40


def screen(footer, body="✻ Sautéed for 32s · done 2:00 PM"):
    return f"{body}\n\n{RULE}\n❯ \n{RULE}\n{footer}\n"


@pytest.mark.parametrize("footer,count", [
    ("  ⏵⏵ auto mode on · 1 shell · ↓ to manage", 1),
    ("  ⏵⏵ accept edits on (shift+tab to cycle) · 2 shells · ⧉ 3 · ↓ to manage", 2),
    ("  [Opus 5.6] ctx: 12% used\n  ⏵⏵ auto mode on · 1 shell · ↓ to manage", 1),
    ("  3 shells · ↓ to manage", 3),
    ("  ⏵⏵ auto mode on (shift+tab to cycle)", 0),
    ("  ⏸ manual mode on · ? for shortcuts · ← for agents", 0),
])
def test_count_comes_from_the_current_footer(footer, count):
    parsed = server._parse_runtime(screen(footer))
    assert (parsed["act_state"], parsed["background_shells"]) == ("wait", count)


@pytest.mark.parametrize("text", [
    "plain shell output\n$ ",
    "⏵⏵ auto mode on · 1 shell · ↓ to manage",                    # no input box
    screen("  ⏵⏵ auto mode on · 1 sh…"),                          # clipped
    screen("  ⏵⏵ auto mode on · 1 shell, 1 monitor · ↓ to manage"),  # unknown form
    screen("  gpt-5-codex high · 80% context left"),
])
def test_unreadable_footer_is_unknown_not_zero(text):
    assert server._parse_runtime(text)["background_shells"] is None


@pytest.mark.parametrize("body", [
    "✻ Sautéed for 32s · done 2:00 PM · 1 shell still running",
    "⏺ The footer said:\n  ⏵⏵ auto mode on · 4 shells · ↓ to manage",
    f"⏺ Quoted:\n{RULE}\n❯ \n{RULE}\n  ⏵⏵ auto mode on · 4 shells · ↓ to manage\n⏺ done",
])
def test_earlier_text_is_not_counted(body):
    parsed = server._parse_runtime(screen("  ⏵⏵ auto mode on (shift+tab to cycle)", body))
    assert parsed["background_shells"] == 0


def rows(**kid):
    base = dict(project_key="P", running=True, act_state="wait")
    return [dict(base, name="Lead"), dict(base, name="Kid", **kid)]


@pytest.mark.parametrize("shells,cls", [(1, "background"), (0, "idle"), (None, "idle")])
def test_idle_watch_does_not_call_a_running_shell_idle(shells, cls):
    assert idle_watch.classify(rows(background_shells=shells), "P", "Lead")[0] == cls


def test_work_and_ask_keep_their_classes_with_shells():
    working = rows(background_shells=1)
    working[0]["act_state"] = "work"
    assert idle_watch.classify(working, "P", "Lead")[0] == "busy"
    asking = rows(background_shells=1)
    asking[0]["act_state"] = "ask"
    assert idle_watch.classify(asking, "P", "Lead")[0] == "blocked"


def test_a_shell_that_never_ends_holds_the_notice_until_it_goes():
    sent = []
    cfg = {**idle_watch.DEFAULTS, "parent": "Lead"}
    watch = idle_watch.IdleWatch({"P": cfg}, lambda *a: sent.append(a) or "sent", lambda *a: None)
    now = 0.0
    for _ in range(500):
        now += 10
        watch.tick(rows(background_shells=1), now, now)
    assert not sent
    for _ in range(10):
        now += 10
        watch.tick(rows(background_shells=0), now, now)
    assert len(sent) == 1


@pytest.mark.parametrize("program,count", [("claude-code", 2), ("codex-cli", None)])
def test_agent_row_reports_the_count_for_claude_only(monkeypatch, program, count):
    sessions = {"Kid": {"title": "", "activity": 123, "cmd": "x", "attached": False, "created": 1}}
    for name, value in (("tmux_state", sessions), ("agentmail_state", ({}, {})),
                        ("_codex_app_runtimes", {}), ("_deliverables_index", {}),
                        ("_persistent_profiles", {}), ("_name_substitutions", {})):
        monkeypatch.setattr(server, name, lambda value=value, **_: value)
    monkeypatch.setattr(server, "_tmux_row_state", lambda *a: (program, "agent", True, None))
    monkeypatch.setattr(server, "_agent_runtime", lambda *a, **k: {"background_shells": 2})
    monkeypatch.setattr(server, "_provider_stall_view", lambda *a: None)
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *a, **k: "not_required")
    rows = server.build_agents(history_days=None)
    assert [row["background_shells"] for row in rows if row["name"] == "Kid"] == [count]
