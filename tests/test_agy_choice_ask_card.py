"""A choice waiting on the Antigravity pane outranks the sidecar's activity."""
import pytest

from dashboard import server

SESSION = {"created": 100, "session_id": "$3", "tmux_pid": 7, "pane_pid": 8, "server_pid": 5}


def _card(monkeypatch, runtime):
    identity = "FixtureAgy|$3|100|7"
    monkeypatch.setattr(server, "_card_child_state",
                        lambda *args: {"gemini_launch": {"standalone": True}})
    monkeypatch.setattr(server, "_card_private_mapping",
                        lambda path: {"tmux": identity, "activity": "work"})
    row = {"name": "FixtureAgy", "program": "antigravity", "running": True}
    registration = {"project_key": "/fixture"}
    return server._agent_card_fields(row, SESSION, runtime, registration, {})


@pytest.mark.parametrize("waiting", [True, False])
def test_card_reports_ask_only_while_a_choice_is_on_the_pane(monkeypatch, waiting):
    monkeypatch.setattr(server, "_agent_runtime", lambda *args, **kwargs: {"act_state": "work"})
    monkeypatch.setattr(server.human_wait, "choice_wait", lambda evidence: evidence == "choice")
    generation = server._runtime_generation(*server._runtime_cache_args(SESSION))
    monkeypatch.setitem(server._human_wait_captures, "FixtureAgy",
                        (generation, 0, {"agy": "choice" if waiting else None}))

    runtime = server._roster_runtime("FixtureAgy", SESSION, "antigravity", {})

    assert _card(monkeypatch, runtime)["act_state"] == ("ask" if waiting else "work")


def test_a_choice_seen_on_an_earlier_session_is_ignored(monkeypatch):
    stale = {"_pane_choice_wait_generation": "1:1/$1/1"}

    assert _card(monkeypatch, stale)["act_state"] == "work"
