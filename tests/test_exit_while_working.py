"""Exit types nothing into an agent whose screen shows a running turn."""
from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from dashboard import server
from _exit_terminal import ExitTerminal
from test_runtime_activity_harness_matrix import (
    AGY_1528_SPINNERS, AGY_NOTICE, AGY_STATUS, RULE, wait_screen, work_screen,
)

NAME = "ProbeAgent"
BUSY = "The agent is working. Wait for its input prompt and try Exit again."
UNCONFIRMED = "Cannot confirm /exit in the agent input. Check the terminal before trying Exit again."
LEFT = ("The agent started working and /exit is still in its input. "
        "Delete it in the terminal before trying Exit again.")
PROGRAM = {"claude": "claude-code", "agy": "antigravity", "codex": "codex-cli"}
GLYPH = {"claude": "❯", "agy": ">", "codex": "›"}

WORKING = {f"{editor}-{layout}": (editor, work_screen(editor, layout))
           for editor in ("claude", "agy", "codex")
           for layout in ("ordinary", "notice", "below")}
WORKING.update({
    f"agy-spinner-{index}": ("agy", "\n".join([spinner, RULE, "> ", RULE, AGY_NOTICE, RULE, AGY_STATUS]))
    for index, spinner in enumerate(AGY_1528_SPINNERS)})
WORKING["claude-auto-mode"] = ("claude", (
    Path(__file__).parent / "fixtures" / "claude-auto-mode-work.txt").read_text().rstrip("\n"))


def waiting_screen(editor):
    """A waiting screen; Exit does not read Antigravity's input while a notice hangs below it."""
    return "\n".join([RULE, "> ", RULE, AGY_STATUS]) if editor == "agy" else wait_screen(editor)


class ScreenTerminal(ExitTerminal):
    """Draw a fixed screen, with the composer row following what was typed."""

    shape = ""
    after_typing = None

    def render(self):
        shape = self.after_typing if self.after_typing and self.input else self.shape
        rows = shape.splitlines()
        glyph = GLYPH[self.editor]
        line = max(i for i, row in enumerate(rows) if row.startswith(glyph))
        if self.input:
            rows[line] = f"{glyph} {self.input}"
        elif self.editor == "codex":  # The native placeholder is dim.
            rows[line] = f"{glyph} \x1b[2mAsk Codex to do anything\x1b[0m"
        return "\n".join(rows) + "\n", line, 2 + len(self.input)


def terminal(monkeypatch, editor, shape, *, kind=None, **options):
    program = PROGRAM[editor]
    fake = (kind or ScreenTerminal)(monkeypatch, server, NAME, editor=editor, **options)
    fake.shape = shape
    monkeypatch.setattr(server, "lookup_agent", lambda *a, **k: {
        "name": NAME, "category": "agent", "program": program, "running": True})
    monkeypatch.setattr(server, "_agent_program", lambda name: program)
    monkeypatch.setattr(server, "_tmux_session_env", lambda *a: None)
    monkeypatch.setattr(server, "_write_exit_refusal_frame", lambda *a, **k: None)
    return fake


@pytest.mark.parametrize("blank_rows", [0, 33], ids=["", "top-of-pane"])
@pytest.mark.parametrize("case", WORKING)
def test_exit_types_nothing_while_the_agent_is_working(monkeypatch, case, blank_rows):
    editor, shape = WORKING[case]
    fake = terminal(monkeypatch, editor, shape + "\n" * blank_rows)

    result = server.do_exit(NAME)

    assert result == {"ok": False, "error": BUSY}
    assert fake.mutations == []


@pytest.mark.parametrize("blank_rows", [0, 33], ids=["", "top-of-pane"])
@pytest.mark.parametrize("case", WORKING)
def test_an_exit_that_waits_for_the_turn_waits_on_the_same_screens(monkeypatch, case, blank_rows):
    editor, shape = WORKING[case]
    fake = terminal(monkeypatch, editor, shape + "\n" * blank_rows)
    monkeypatch.setattr(server, "_tmux", lambda args: fake.pane + "\n")

    assert server._pending_exit_state(NAME) in ("working", "unknown")
    fake.shape = waiting_screen(editor)
    assert server._pending_exit_state(NAME) == "ready"


@pytest.mark.parametrize("editor", PROGRAM)
def test_exit_still_reaches_a_waiting_agent(monkeypatch, editor):
    fake = terminal(monkeypatch, editor, waiting_screen(editor))

    result = server.do_exit(NAME)

    assert result["ok"] is True, result
    assert ("send-keys", "-t", "%41", "C-m") in fake.mutations


@pytest.mark.parametrize("generation", [True, False], ids=["tmux-3.8", "tmux-3.4"])
@pytest.mark.parametrize("editor", ["claude", "agy"])
def test_a_turn_that_starts_after_typing_gets_no_more_keys(monkeypatch, editor, generation):
    options = {} if generation else {"empty_generation_after": 0, "version": "3.4"}
    fake = terminal(monkeypatch, editor, wait_screen(editor), **options)
    fake.after_typing = work_screen(editor)

    result = server.do_exit(NAME)

    assert result["ok"] is False, result
    assert ("send-keys", "-t", "%41", "C-m") not in fake.mutations
    assert not any("BSpace" in call for call in fake.mutations)
    if editor == "claude" and not generation:  # Refused before typing.
        assert fake.mutations == []
    else:
        assert result["error"] == LEFT and fake.input == "/exit"


@pytest.mark.parametrize("editor", PROGRAM)
def test_an_exit_after_the_turn_is_refused_too_when_the_text_is_left(monkeypatch, editor):
    """The pane is visible, but the process list cannot identify its launch for a reservation."""
    fake = terminal(monkeypatch, editor, wait_screen(editor))
    fake.after_typing = work_screen(editor)
    reads = []

    def unreadable(*, fresh):
        reads.append(fresh)
        return None

    monkeypatch.setattr(server, "_tmux", lambda args: fake.pane if args[-1] == "#{pane_id}" else fake.command(args).stdout)
    monkeypatch.setattr(server, "tmux_state", lambda: {NAME: dict(
        session_id="$3", server_pid=str(fake.pid), created=fake.created, pane_pid=fake.pane_pid)})
    monkeypatch.setattr(server, "_process_tree_snapshot", unreadable)
    monkeypatch.setattr(server._PENDING_EXITS, "request", lambda name: pytest.fail("accepted"))

    result = server.do_exit_after_turn(NAME)

    assert result == {"ok": False, "error": LEFT} and fake.input == "/exit"
    assert reads == [True, True]
    assert fake.mutations == [("paste", "/exit")]


class TurnAtEnter(ScreenTerminal):
    """A turn starts after the last check, just as Enter is dispatched."""

    def command(self, args, **kwargs):
        if args[0] == "if-shell" and args[5].endswith(" C-m"):
            self.shape = self.turn
            self.generation += 1
            self.started = True
            return subprocess.CompletedProcess(args, 0, self.key_refused + "\n", "")
        return super().command(args, **kwargs)


@pytest.mark.parametrize("editor", ["claude", "agy"])
def test_an_enter_refused_by_tmux_reports_the_text_left(monkeypatch, editor):
    fake = terminal(monkeypatch, editor, wait_screen(editor), kind=TurnAtEnter)
    fake.turn = work_screen(editor)

    result = server.do_exit(NAME)

    assert result["ok"] is False and fake.started, result
    assert result["error"] == LEFT and fake.input == "/exit"
    assert fake.mutations == [("paste", "/exit")]


class CopyModeAtEnter(TurnAtEnter):
    """The person is scrolling back as well, so tmux cannot show the input."""

    started = False

    def expand(self, template, row, col):
        if self.started:
            template = template.replace("#{pane_in_mode}", "1")
        return super().expand(template, row, col)


@pytest.mark.parametrize("editor", ["claude", "agy"])
def test_an_input_that_cannot_be_read_again_is_reported_as_unconfirmed(monkeypatch, editor):
    fake = terminal(monkeypatch, editor, wait_screen(editor), kind=CopyModeAtEnter)
    fake.turn = work_screen(editor)

    result = server.do_exit(NAME)

    assert result == {"ok": False, "error": UNCONFIRMED}
    assert fake.started and fake.mutations == [("paste", "/exit")]


# As agy 1.6.3 draws it after its turn, while the command goes on in the background.
AGY_TOOL_ROW = "  ● [15:09:01] sleep 50 running"


def test_exit_reaches_an_agy_that_only_lists_a_timer(monkeypatch):
    screen = wait_screen("agy")
    assert server._runtime_activity(screen)[0] == "wait"
    fake = terminal(monkeypatch, "agy", screen)

    result = server.do_exit(NAME)

    assert result["ok"] is True, result
    assert fake.mutations == [("paste", "/exit"), ("send-keys", "-t", "%41", "C-m")]


def test_exit_requires_idle_proof_for_an_agy_command(monkeypatch):
    # A tool row alone cannot prove the command is in the background.
    # test_agy_background_task covers the matching, live idle record.
    screen = wait_screen("agy").replace(AGY_NOTICE, AGY_TOOL_ROW)
    assert server._runtime_activity(screen)[0] == "wait"
    fake = terminal(monkeypatch, "agy", screen)
    assert server.do_exit(NAME) == {"ok": False, "error": BUSY}
    assert fake.mutations == []


def test_exit_refuses_an_agy_whose_turn_goes_on_above_background_work(monkeypatch):
    screen = "\n".join(["⣽ Generating...", wait_screen("agy").replace(AGY_NOTICE, AGY_TOOL_ROW)])
    fake = terminal(monkeypatch, "agy", screen)

    result = server.do_exit(NAME)

    assert result == {"ok": False, "error": BUSY}
    assert fake.mutations == []


@pytest.mark.parametrize("row,expected", [(AGY_NOTICE, "accepted"), (AGY_TOOL_ROW, "accepted")],
                         ids=["timer", "tool"])
def test_a_mail_notice_to_an_agy_with_a_row_below_the_editor(monkeypatch, row, expected):
    fake = terminal(monkeypatch, "agy", wait_screen("agy").replace(AGY_NOTICE, row))
    submission = server._runtime_tmux_api()["module_api"]("pane_submission")
    reasons = []

    status = submission["submit"](lambda *args, **kwargs: fake.command(list(args), **kwargs), lambda: True,
                                  "%41", "You have new mail.", on_wait=reasons.append)

    assert (status, reasons) == (expected, [])
    assert ("paste", "You have new mail.") in fake.mutations
    assert ("send-keys", "-t", "%41", "C-m") in fake.mutations


@pytest.mark.parametrize("reply_line", [
    "  ✻ Cooking… (12s · ↓ 3k tokens)",
    "  · Checking the build…",
    "  esc to interrupt",
], ids=["indented-spinner", "indented-bullet", "quoted-esc"])
def test_indented_status_lines_in_a_claude_reply_do_not_block_exit(monkeypatch, reply_line):
    screen = "\n".join([
        "⏺ Summary:",
        reply_line,
        "",
        "────────────────────────────────────────",
        "❯",
        "────────────────────────────────────────",
        "  ⏵⏵ auto mode on (shift+tab to cycle)",
    ])
    fake = terminal(monkeypatch, "claude", screen)
    assert server._runtime_activity(screen)[0] == "work"
    with monkeypatch.context() as m:
        m.setattr(server, "_tmux", lambda args: fake.pane + "\n")
        assert server._pending_exit_state(NAME) == "ready"
    result = server.do_exit(NAME)
    assert result["ok"] is True, result
    assert ("send-keys", "-t", "%41", "C-m") in fake.mutations
