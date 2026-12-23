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


TASKS = ("\n  ⏺ main\n  ◯ general-purpose  Checking files     5m 1s · ↓ 289.4k tokens"
         "\n  ◯ review  Checking tests  19s · ↓ 512 tokens")


@pytest.mark.parametrize("control,count", [
    ("1 shell · ↓ to manage", 1), ("2 shells · ↓ to manage", 2), ("? for shortcuts · ↓ to manage", 0),
    ("1 sh · ↓ to manage", None),
])
def test_a_task_list_under_the_control_row_is_part_of_the_footer(control, count):
    text = screen("  ⏵⏵ auto mode on · " + control + TASKS)
    assert server._parse_runtime(text)["background_shells"] == count
    later = text + "  Finished checking files.\n"
    assert server._parse_runtime(later)["background_shells"] is None


@pytest.mark.parametrize("text", [
    "plain shell output\n$ ",
    "⏵⏵ auto mode on · 1 shell · ↓ to manage",                    # no input box
    screen("  ⏵⏵ auto mode on · 1 sh…"),                          # clipped
    screen("  ⏵⏵ auto mode on · 1 shell, 1 monitor · ↓ to manage"),  # unknown form
    screen("  gpt-5-codex high · 80% context left"),
    screen("  ⏵⏵ auto mode on · 1 sh"),                           # clipped, no mark
    # A quoted screen with no input box of its own below it.
    "⏺ Example:\n```text\n" + screen("  ⏵⏵ auto mode on · 2 shells · ↓ to manage")
    + "```\nThat was the previous run.\n",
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


def watch(policy="legacy", status="sent", human=None, **settings):
    log = {"mail": [], "human": [], "ask": []}
    cfg = {**idle_watch.DEFAULTS, "parent": "Lead", "wait_policy": policy, **settings}
    machine = idle_watch.IdleWatch(
        {"P": cfg}, lambda *a: log["mail"].append(a) or status,
        lambda *a: log["ask"].append(a), notify_background=human or (lambda *a: log["human"].append(a)))

    def run(start, end, shells=1, state="wait"):
        for now in range(start, end + 1, 10):
            sample = rows(background_shells=shells)
            sample[1]["act_state"] = state
            machine.tick(sample, now, now)
        return len(log["mail"]), len(log["human"])

    return run, log


def test_an_hour_with_only_a_background_shell_is_told_once():
    run, log = watch()
    assert run(0, 3590) == (0, 0)
    assert run(3600, 3600) == (1, 1)
    assert run(3610, 20000) == (1, 1)
    _, cfg, evidence, _ = log["mail"][0]
    assert cfg["_background_minutes"] == 60
    assert evidence["Kid"]["shells"] == 1 and evidence["Lead"]["shells"] == 0


def test_work_restarts_the_hour_but_a_changing_count_or_a_bad_sample_does_not():
    run, _ = watch()
    run(0, 1800)
    run(1810, 1810, state="work")
    assert run(1820, 5400) == (0, 0)
    assert run(5420, 5420) == (1, 1)
    run, log = watch()
    run(0, 1000, shells=1)
    run(1010, 2000, shells=3)
    run(2010, 2010, shells=None, state=None)   # one unreadable screen
    assert run(2020, 3600, shells=2) == (1, 1)


def test_a_longer_idle_window_is_used_instead_of_the_hour():
    run, log = watch(seconds=7200)
    assert run(0, 7190) == (0, 0)
    assert run(7200, 20000) == (1, 1)
    assert log["mail"][0][1]["_background_minutes"] == log["human"][0][2] == 120


def test_a_failed_screen_notification_does_not_lose_the_parent_mail():
    def human(*_):
        raise OSError("no screen")

    run, _ = watch(human=human)
    assert run(0, 3600) == (1, 0)


def test_declared_ci_tells_only_the_local_user():
    run, _ = watch(policy="declared_ci")
    assert run(0, 8000) == (0, 1)


def test_without_shells_the_idle_notice_is_as_before():
    run, log = watch()
    assert run(0, 60, shells=0) == (1, 0)
    assert "_background_minutes" not in log["mail"][0][1]
    run, _ = watch()
    run(0, 600)
    assert run(610, 670, shells=0) == (1, 0)


@pytest.mark.parametrize("minutes", [None, 60])
def test_delivery_rechecks_the_class_it_was_asked_for(monkeypatch, minutes):
    sent = []
    now = __import__("time").time()
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda name: set())
    monkeypatch.setattr(server.idle_watch, "fetch_rows",
                        lambda port: (rows(background_shells=1), now))
    monkeypatch.setattr(server, "_idle_watch_sender", lambda *a, **k: ("Kid", "t"))
    monkeypatch.setattr(server, "_mcp_call", lambda name, args, **k: sent.append(args) or {"ok": True})
    cfg = {**idle_watch.DEFAULTS, "parent": "Lead"}
    if minutes:
        cfg["_background_minutes"] = minutes
    evidence = {"Lead": {"state": "wait", "seconds": 3600, "shells": 0},
                "Kid": {"state": "wait", "seconds": 3600, "shells": 1}}
    status = server._idle_watch_wake("P", cfg, evidence, 1)
    if not minutes:
        assert status == "state_changed" and not sent
        return
    assert status == "sent"
    body = sent[0]["body_md"]
    assert "no work has been observed for 60 minutes" in body and "Kid (1)" in body
    assert "No agent of this project is working" not in body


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
