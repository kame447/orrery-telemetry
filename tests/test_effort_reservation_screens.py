"""The effort reservation against each harness's screen shapes, end to end.

Screens come from the repository's own fixtures and activity tests; only the
composer row is redrawn by a synthetic TUI on a private tmux server. A person
typing is modelled with real keys sent to the same pane at chosen instants.
"""
import json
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
from test_runtime_activity_harness_matrix import (
    _CLAUDE_MANAGE, AGY_1528_SPINNERS, AGY_NOTICE, AGY_STATUS, RULE, wait_screen, work_screen,
)

NAME = "EffortScreen"
LAUNCH = "a" * 64
SESSION = "fixture-session"
FIXTURES = pathlib.Path(__file__).parent / "fixtures"
GLYPH = {"claude": "❯", "agy": ">", "codex": "›"}


def fixture(name):
    return (FIXTURES / name).read_text().rstrip("\n")


WORKING = {
    "claude-auto-mode-fixture": ("claude", fixture("claude-auto-mode-work.txt")),
    "claude-spinner": ("claude", work_screen("claude")),
    "claude-spinner-notice": ("claude", work_screen("claude", "notice")),
    "claude-spinner-warning": ("claude", work_screen("claude", "below")),
    "claude-interrupt-footer": ("claude", _CLAUDE_MANAGE),
    "agy-working": ("agy", work_screen("agy")),
    **{f"agy-1.5.28-{index}": ("agy", "\n".join([spinner, RULE, "> ", RULE, AGY_NOTICE, RULE, AGY_STATUS]))
       for index, spinner in enumerate(AGY_1528_SPINNERS)},
    # The dim hint of a queued message leaves Claude's box empty.
    "claude-queued-hint": ("claude", "\n".join([
        "\u273b Working\u2026", RULE, "\u276f \x1b[2mPress up to edit queued messages\x1b[0m", RULE,
        "  esc to interrupt"])),
    # Messages queued behind a running turn push its spinner far above the box.
    "codex-queued-120": ("codex", fixture("codex-0.172-queue-120.txt")),
    "codex-queued-200": ("codex", fixture("codex-0.172-queue-200.txt")),
}
IDLE = {"claude": wait_screen("claude"), "agy": wait_screen("agy"), "codex": wait_screen("codex")}
# A level the idle footer does not already show (agy's shows high).
LEVEL = {"claude": "high", "agy": "low", "codex": "high"}
COMMAND = {"claude": "/effort high", "agy": "/effort low", "codex": "/model --reasoning=high"}
PROGRAM = {"claude": "claude", "agy": "antigravity", "codex": "codex"}

FAKE = r"""
import json, os, pathlib, select, sys, tty
base, glyph = pathlib.Path(sys.argv[1]), sys.argv[2]
tty.setraw(0)
draft, shown = "", None
os.write(1, b"\x1b[?2004h")

def paint():
    rows = (base / "screen").read_text().split("\n")
    line = max(i for i, row in enumerate(rows) if row.startswith(glyph))
    # Codex keeps a dim placeholder in its empty box.
    placeholder = "\x1b[2mAsk Codex to do anything\x1b[0m" if glyph == "\u203a" else ""
    if draft or "\x1b[2m" not in rows[line]:
        rows[line] = glyph + " " + (draft or placeholder)
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + "\x1b[%d;%dH" % (line + 1, 3 + len(draft))).encode())

while True:
    screen = (base / "screen").read_text()
    if (screen, draft) != shown:
        shown = (screen, draft)
        paint()
    if not select.select([0], [], [], 0.02)[0]:
        continue
    data = os.read(0, 4096)
    body = data.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b"")
    for index, part in enumerate(body.split(b"\r")):
        if index:
            with (base / "submitted").open("a") as output:
                output.write(draft + "\n")
            draft = ""
        for character in part.decode():
            draft = draft[:-1] if character == "\x7f" else draft + character
"""


@pytest.fixture
def start(monkeypatch, tmp_path):
    tmux_bin = shutil.which("tmux")
    if not tmux_bin or sys.platform not in ("linux", "darwin"):
        pytest.skip("Native tmux required")
    monkeypatch.setattr(server, "_EFFORT_RESERVATIONS", {})
    monkeypatch.setattr(server, "_EFFORT_POLL", 0.1)
    directory = tempfile.TemporaryDirectory(prefix="effort-", dir=pathlib.Path("/tmp").resolve())
    command = [tmux_bin, "-S", str(pathlib.Path(directory.name) / "s"), "-f", "/dev/null"]
    env = {k: v for k, v in os.environ.items() if k not in {"TMUX", "TMUX_PANE", "LC_ALL"}}
    env["LC_CTYPE"] = "C.UTF-8"

    def tmux(args, **kwargs):
        return subprocess.run([*command, *args], env=env, **kwargs)

    def launch(editor, screen, width=130):
        class Agent:
            before = None  # hook run before a matching tmux command

            def show(self, text, marker=None):
                (tmp_path / "next").write_text(text)
                (tmp_path / "next").replace(tmp_path / "screen")
                rows = [row for row in text.split("\n")
                        if row.strip() and not row.startswith(GLYPH[editor])]
                assert until(lambda: all(row.strip()[:30] in self.screen() for row in rows[-3:])
                             and (marker is None or marker not in self.screen())), self.screen()

            def screen(self):
                return tmux(["capture-pane", "-p", "-t", NAME], capture_output=True, text=True).stdout

            def person_types(self, text):
                tmux(["send-keys", "-l", "-t", NAME, text], check=True)
                assert until(lambda: text in self.screen()), self.screen()

            def submitted(self):
                path = tmp_path / "submitted"
                return path.read_text().splitlines() if path.exists() else []

            def request(self):
                return server.apply_effort_change(NAME, LEVEL[editor], LAUNCH)

            def state(self):
                return (server._effort_reservation_view(NAME, LAUNCH) or {}).get("state")

        fake = Agent()

        def run(args, **kwargs):
            if fake.before and fake.before[0](list(args)):
                hook, fake.before = fake.before[1], None
                hook()
            return tmux(args, **kwargs)

        monkeypatch.setattr(server, "_tmux_run", run)
        monkeypatch.setattr(server, "FRESH_MODE", False)
        monkeypatch.setattr(server, "GLOBAL_MODE", False)
        monkeypatch.setattr(server, "lookup_agent", lambda *_a, **_k: {
            "program": PROGRAM[editor], "running": True, "efforts": ["low", "high"]})
        monkeypatch.setattr(server, "_expected_action_launch", lambda *_a, **_k: True)
        monkeypatch.setattr(server, "history_binding_row", lambda _: None)
        (tmp_path / "screen").write_text(screen)
        tmux(["new-session", "-d", "-s", NAME, "-x", str(width), "-y", "40",
              shlex.join([sys.executable, "-I", "-c", FAKE, str(tmp_path), GLYPH[editor]])],
             check=True, capture_output=True, text=True, timeout=5)
        fake.show(screen)
        check = server._MODE_API["runtime_tmux_api"]()["tmux_version_at_least_38"]
        version = tmux(["display-message", "-p", "#{version}"], capture_output=True, text=True).stdout
        fake.old_tmux = check(version) is False
        if fake.old_tmux:
            # Reservations are refused here (tested in test_effort_input_admission).
            # Stand in for the counter so the screen handling still runs.
            real = server._tmux
            monkeypatch.setattr(server, "_tmux", lambda args, *rest, **kw: "1"
                                if args[-1] == "#{pane_output_generation}" else real(args, *rest, **kw))
        return fake

    yield launch
    server._EFFORT_RESERVATIONS.clear()
    if server._effort_thread is not None:
        server._effort_thread.join(timeout=10)
    tmux(["kill-server"], capture_output=True, timeout=5)
    directory.cleanup()


def until(check, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("shape", WORKING)
def test_a_working_screen_with_an_empty_box_is_left_alone_then_typed_once(start, shape):
    editor, screen = WORKING[shape]
    agent = start(editor, screen, width=200 if shape.endswith("200") else 130)
    result = agent.request()
    time.sleep(0.5)
    assert result.get("reserved") and agent.submitted() == [], (result, agent.screen())
    assert COMMAND[editor] not in agent.screen()
    agent.show(IDLE[editor])
    assert until(lambda: agent.submitted() == [COMMAND[editor]]), (agent.state(), agent.screen())
    time.sleep(0.5)
    assert agent.submitted() == [COMMAND[editor]]


def test_claude_confirms_from_its_own_transcript(start, monkeypatch, tmp_path):
    agent = start("claude", WORKING["claude-auto-mode-fixture"][1])
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("")
    monkeypatch.setattr(server, "history_binding_row", lambda _: {
        "history_binding": "bound", "transcript_path": str(transcript), "history_session_id": SESSION})
    assert agent.request()["reserved"]
    agent.show(IDLE["claude"])
    assert until(lambda: agent.submitted() == ["/effort high"])
    assert until(lambda: agent.state() == "sent"), agent.state()
    with transcript.open("a") as output:
        output.write(json.dumps({
            "type": "user", "rowSource": "local", "isSidechain": False, "sessionId": SESSION,
            "message": {"content": "<local-command-stdout>Set effort level to high (this session only): "
                                   "Comprehensive</local-command-stdout>"}}) + "\n")
    assert until(lambda: agent.state() is None), agent.state()


def is_paste(args):
    return args[0] == "paste-buffer"


def is_submit_key(args):
    return any(arg.endswith(" C-m") or arg == "C-m" for arg in args)


@pytest.mark.parametrize("editor", ["claude", "agy", "codex"])
def test_text_a_person_started_before_the_send_is_left_as_it_is(start, editor):
    agent = start(editor, IDLE[editor])
    agent.person_types("my note")
    result = agent.request()
    assert not result["ok"] and agent.submitted() == []
    assert "my note" in agent.screen() and COMMAND[editor] not in agent.screen()


@pytest.mark.parametrize("editor", ["claude", "agy", "codex"])
def test_typing_between_the_empty_check_and_the_paste_is_never_submitted(start, editor):
    """The one remaining overlap: the command lands behind the person's text."""
    agent = start(editor, IDLE[editor])
    agent.before = (is_paste, lambda: agent.person_types("my note"))
    result = agent.request()
    assert not result["ok"], result
    assert agent.submitted() == []
    assert "my note" + COMMAND[editor] in agent.screen()
    assert agent.state() is None


@pytest.mark.parametrize("editor", ["claude", "agy", "codex"])
def test_typing_drawn_before_the_submit_key_stops_the_submission(start, editor):
    agent = start(editor, IDLE[editor])
    if agent.old_tmux:
        pytest.skip("tmux before 3.8 cannot guard the submit key")
    agent.before = (is_submit_key, lambda: agent.person_types(" and more"))
    result = agent.request()
    assert not result["ok"], result
    assert agent.submitted() == []
    assert COMMAND[editor] + " and more" in agent.screen()
