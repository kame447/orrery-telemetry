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


@pytest.mark.parametrize("editor", PROGRAM)
def test_exit_still_reaches_a_waiting_agent(monkeypatch, editor):
    fake = terminal(monkeypatch, editor, wait_screen(editor))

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
