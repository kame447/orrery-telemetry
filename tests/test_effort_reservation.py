"""Effort requests for a busy CLI agent are held, then typed at a safe prompt.

The agent is a synthetic TUI on a private tmux server; nothing here touches the
user's tmux, a real harness or a running dashboard.
"""
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

from dashboard import server

NAME = "EffortProbe"
LAUNCH = "a" * 64

FAKE = r"""
import os, pathlib, select, sys, tty
base = pathlib.Path(sys.argv[1])
tty.setraw(0)
effort, draft, shown = "low", "", None
os.write(1, b"\x1b[?2004h")

def paint(mode):
    rows = []
    if mode == "work":
        rows.append("\u2022 Working (12s \u2022 esc to interrupt)")
        rows.append("")
    if mode == "approval":
        rows += ["Would you like to run the following command?", "",
                 "\u203a 1. Yes", "  2. No", "", "Press enter to confirm or esc to cancel"]
        os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows)).encode())
        return
    text = "user text" if mode == "draft" else draft
    line = len(rows) + 1
    rows += ["\u203a " + text, "", "  gpt-5.6-sol " + effort + " \u00b7 /tmp/fixture"]
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + "\x1b[%d;%dH" % (line, 3 + len(text))).encode())

while True:
    mode = (base / "mode").read_text()
    external = base / "external"
    if external.exists():
        effort = external.read_text()
        external.unlink()
        shown = None
    if (mode, effort, draft) != shown:
        shown = (mode, effort, draft)
        paint(mode)
    if not select.select([0], [], [], 0.05)[0]:
        continue
    data = os.read(0, 4096)
    with (base / "input").open("ab") as output:
        output.write(data)
    body = data.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b"")
    draft += body.replace(b"\r", b"").replace(b"\x7f", b"").decode()
    if b"\x7f" in body:
        draft = draft[:-body.count(b"\x7f")]
    if b"\r" in body:
        if draft.startswith("/model --reasoning=") and not (base / "ignore").exists():
            effort = draft.rsplit("=", 1)[1]
        draft = ""
"""


@pytest.fixture(autouse=True)
def reservations(monkeypatch):
    monkeypatch.setattr(server, "_EFFORT_RESERVATIONS", {})
    monkeypatch.setattr(server, "_EFFORT_POLL", 0.1)
    yield
    server._EFFORT_RESERVATIONS.clear()
    thread = server._effort_thread
    if thread is not None:
        thread.join(timeout=10)


def until(check, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def agent(monkeypatch, tmp_path):
    tmux_bin = shutil.which("tmux")
    if not tmux_bin or sys.platform not in ("linux", "darwin"):
        pytest.skip("Native tmux required")
    with tempfile.TemporaryDirectory(prefix="effort-", dir=pathlib.Path("/tmp").resolve()) as directory:
        command = [tmux_bin, "-S", str(pathlib.Path(directory) / "s"), "-f", "/dev/null"]
        env = {k: v for k, v in os.environ.items() if k not in {"TMUX", "TMUX_PANE", "LC_ALL"}}
        env["LC_CTYPE"] = "C.UTF-8"

        def tmux(args, **kwargs):
            return subprocess.run([*command, *args], env=env, **kwargs)

        class Agent:
            launched = LAUNCH

            def mode(self, value):
                (tmp_path / "next").write_text(value)
                (tmp_path / "next").replace(tmp_path / "mode")
                marker = {"work": "Working", "draft": "user text", "approval": "Would you like",
                          "idle": "gpt-5.6-sol"}[value]
                assert until(lambda: marker in self.screen()
                             and (value != "idle" or "Working" not in self.screen())), self.screen()

            def screen(self):
                return tmux(["capture-pane", "-p", "-t", NAME], capture_output=True, text=True).stdout

            def typed(self):
                path = tmp_path / "input"
                return path.read_bytes() if path.exists() else b""

            def request(self, value):
                return server.apply_effort_change(NAME, value, LAUNCH)

            def view(self):
                return server._effort_reservation_view(NAME, LAUNCH)

            def external(self, value):
                (tmp_path / "external").write_text(value)
                assert until(lambda: f"gpt-5.6-sol {value}" in self.screen())

        monkeypatch.setattr(server, "_tmux_run", tmux)
        monkeypatch.setattr(server, "FRESH_MODE", False)
        monkeypatch.setattr(server, "GLOBAL_MODE", False)
        monkeypatch.setattr(server, "lookup_agent", lambda *_a, **_k: {
            "program": "codex", "model": "gpt-5.6-sol", "running": True})
        fake = Agent()
        monkeypatch.setattr(server, "_expected_action_launch",
                            lambda _session, expected, *_a, **_k: expected == fake.launched)
        (tmp_path / "mode").write_text("idle")
        tmux(["new-session", "-d", "-s", NAME, "-x", "80", "-y", "27",
              shlex.join([sys.executable, "-I", "-c", FAKE, str(tmp_path)])],
             check=True, capture_output=True, text=True, timeout=5)
        fake.tmp = tmp_path
        real = server._tmux
        if not tmux(["display-message", "-t", NAME, "-p", "#{pane_output_generation}"],
                    capture_output=True, text=True, timeout=5).stdout.strip():
            # As in the screen tests: stand in for the counter old tmux lacks.
            monkeypatch.setattr(server, "_tmux", lambda args, *rest, **kw: "1"
                                if args[-1] == "#{pane_output_generation}" else real(args, *rest, **kw))
        try:
            assert until(lambda: "gpt-5.6-sol low" in fake.screen())
            yield fake
        finally:
            server._EFFORT_RESERVATIONS.clear()
            tmux(["kill-server"], capture_output=True, timeout=5)


def command(value):
    return b"\x1b[200~/model --reasoning=" + value.encode() + b"\x1b[201~\r"


def test_busy_request_is_typed_once_at_the_next_prompt_with_the_latest_value(agent):
    agent.mode("work")
    first = agent.request("high")
    assert first["ok"] and first["reserved"] and first["pending"], first
    assert agent.request("ultra")["reserved"]
    time.sleep(0.5)
    assert agent.typed() == b""
    assert agent.view() == {"value": "ultra", "state": "reserved", "error": ""}
    agent.mode("idle")
    assert until(lambda: agent.view() is None), (agent.view(), agent.screen())
    assert agent.typed() == command("ultra")
    assert "gpt-5.6-sol ultra" in agent.screen()


@pytest.mark.parametrize("blocker", ["draft", "approval"])
def test_a_draft_or_approval_at_the_boundary_receives_nothing(agent, blocker):
    agent.mode("work")
    assert agent.request("high")["reserved"]
    agent.mode(blocker)
    time.sleep(0.6)
    assert agent.typed() == b""
    assert agent.view()["state"] == "reserved"
    agent.mode("idle")
    assert until(lambda: agent.view() is None), (agent.view(), agent.screen())
    assert agent.typed() == command("high")


def test_a_newer_level_replaces_the_held_one_even_behind_a_draft(agent):
    agent.mode("work")
    assert agent.request("high")["reserved"]
    agent.mode("draft")
    assert agent.request("ultra")["reserved"]
    agent.mode("idle")
    assert until(lambda: agent.view() is None), (agent.view(), agent.screen())
    assert agent.typed() == command("ultra")


@pytest.mark.parametrize("withdraw", [None, "low"])
def test_a_reservation_can_be_withdrawn(agent, withdraw):
    agent.mode("work")
    assert agent.request("high")["reserved"]
    result = agent.request(withdraw)
    assert result["ok"] and result["cancelled"], result
    agent.mode("idle")
    time.sleep(0.5)
    assert agent.view() is None and agent.typed() == b""


def test_a_restarted_agent_never_receives_the_old_reservation(agent):
    agent.mode("work")
    assert agent.request("high")["reserved"]
    agent.launched = "b" * 64
    assert until(lambda: server._EFFORT_RESERVATIONS[NAME]["state"] == "cancelled")
    agent.mode("idle")
    time.sleep(0.4)
    assert agent.typed() == b""


def test_a_change_made_on_the_agent_cancels_the_reservation(agent):
    agent.mode("work")
    assert agent.request("high")["reserved"]
    agent.external("medium")
    assert until(lambda: agent.view()["state"] == "cancelled"), agent.view()
    agent.mode("idle")
    time.sleep(0.4)
    assert agent.typed() == b""


def test_an_unshown_change_is_reported_unconfirmed_and_not_resent(agent, monkeypatch):
    (agent.tmp / "ignore").touch()
    assert agent.request("high")["pending"]
    assert agent.view()["state"] == "sent"
    monkeypatch.setattr(server, "_EFFORT_CONFIRM_TTL", 0.3)
    assert until(lambda: agent.view()["state"] == "unconfirmed"), agent.view()
    assert agent.typed() == command("high")


def test_a_reservation_expires_without_typing(agent, monkeypatch):
    agent.mode("work")
    monkeypatch.setattr(server, "_EFFORT_RESERVATION_TTL", 0.3)
    assert agent.request("high")["reserved"]
    assert until(lambda: agent.view()["state"] == "failed"), agent.view()
    assert agent.typed() == b""


def test_an_unknown_submission_outcome_is_never_retried(monkeypatch):
    calls = []

    def send(*_args, on_refusal, held):
        calls.append(1)
        on_refusal("unknown", "editor_changed")
        return {"ok": False, "error": "not confirmed"}

    monkeypatch.setattr(server, "_apply_live_effort_text", send)
    monkeypatch.setattr(server, "_expected_action_launch", lambda *_a, **_k: True)
    monkeypatch.setattr(server, "_observed_effort", lambda *_a: None)
    server._hold_effort(NAME, server._effort_entry("codex", "codex", "high", LAUNCH, "reserved"))
    assert until(lambda: server._EFFORT_RESERVATIONS[NAME]["state"] == "failed")
    time.sleep(0.4)
    assert len(calls) == 1
    assert server._effort_reservation_view(NAME, "b" * 64) is None
