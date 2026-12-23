"""An effort command is typed only into a box positively seen empty and idle.

Every working, modal and picker screen in the repository must receive nothing
and keep the request. Adapted from the audit's reproductions for #314.
"""
import json
import time
from pathlib import Path

import pytest

from _exit_terminal import ExitTerminal
import test_effort_reservation_screens as screens
from dashboard import server
from test_effort_reservation_screens import NAME, start  # noqa: F401 - fixture
from test_runtime_activity_harness_matrix import (
    _CLAUDE_MANAGE, AGY_1528_SPINNERS, AGY_NOTICE, AGY_STATUS, RULE, wait_screen, work_screen,
)

FIXTURES = Path(__file__).parent / "fixtures"
REVISION = "a" * 64
PROGRAM = {"agy": "antigravity", "codex": "codex", "claude": "claude", "hermes": "hermes"}
LEVEL = {"agy": "low", "codex": "high", "claude": "high", "hermes": "high"}
COMMAND = {"agy": "/effort low", "codex": "/model --reasoning=high",
           "claude": "/effort high", "hermes": "/reasoning high"}


def working_screens():
    values = {f"{editor}-work-{layout}": (editor, work_screen(editor, layout))
              for editor in PROGRAM for layout in ("ordinary", "notice", "below")
              if (editor, layout) != ("hermes", "below")}
    values["claude-manage"] = ("claude", _CLAUDE_MANAGE)
    values.update({f"agy-spinner-{index}": ("agy", "\n".join(
        [spinner, RULE, "> ", RULE, AGY_NOTICE, RULE, AGY_STATUS]))
        for index, spinner in enumerate(AGY_1528_SPINNERS)})
    for name in ("claude-auto-mode-work", "codex-0.172-queue-120", "codex-0.172-queue-200",
                 "codex-0.175-working-frame", "codex-working-weekly-warning",
                 "native_activity/hermes-work"):
        stem = Path(name).name
        values[stem] = (stem.split("-")[0], (FIXTURES / (name + ".txt")).read_text().rstrip("\n"))
    return values


def human_screens():
    values = {}
    for name in ("approval-captures", "human-wait-captures"):
        for case in json.loads((FIXTURES / "native_activity" / (name + ".json")).read_text())["cases"]:
            if case["program"] in PROGRAM:
                values[case["id"]] = (case["program"], case["active"])
    for path in (FIXTURES / "native_activity").glob("hermes-*.txt"):
        if not any(word in path.name for word in ("idle", "work")):
            values[path.stem] = ("hermes", path.read_text())
    return values


BLOCKED = working_screens() | human_screens()


class Terminal(ExitTerminal):
    """The protocol fixture, showing a captured screen or an idle composer."""

    captured = None
    person = None  # when a person's text arrives: "paste" or "drawn"

    def command(self, args, **kwargs):
        submit_key = (args[0] == "send-keys" and args[-1] == "C-m"
                      or args[0] == "if-shell" and args[5].endswith(" C-m"))
        if args[0] == "paste-buffer" and self.person == "paste":
            self.person = None
            self.input = "my draft"
            self.generation += 1
            self.loaded = self.input + self.loaded
        elif submit_key and self.person == "drawn":
            self.person = None
            self.input += "my draft"
            self.generation += 1
        if args[0] == "send-keys" and args[-1] in ("C-m", "Tab"):
            self.sent.append(self.input)
        return super().command(args, **kwargs)

    def render(self):
        if self.captured is None:
            text, line, column = super().render()
            if self.editor == "claude":  # an idle Claude box always has its footer
                text += "  ? for shortcuts\n"
            return text, line, column
        rows = self.captured.split("\n")
        glyph = {"claude": "❯", "codex": "›", "agy": ">", "hermes": "❯"}[self.editor]
        boxes = [i for i, row in enumerate(rows)
                 if row.startswith(glyph) or self.editor == "hermes" and " ❯" in row]
        line = boxes[-1] if boxes else max(len(rows) - 1, 0)
        column = rows[line].index(glyph) + 2 if boxes else 0
        if boxes and self.input:
            rows[line] = rows[line][:column] + self.input
            column += len(self.input)
        return "\n".join(rows) + "\n", line, column


def native_hermes(monkeypatch, tmp_path, name):
    state = tmp_path / "child-agents" / (name + ".harness")
    state.mkdir(mode=0o700, parents=True)
    for path, data in ((state.with_suffix(".json"),
                        {"launch_origin": "child", "harness_state_dir": str(state)}),
                       (state / "input.json", {"backend_id": "deepseek", "model": "deepseek-flash"})):
        path.write_text(json.dumps({"program": "hermes", "agent_name": name, **data}))
        path.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))


@pytest.fixture
def terminal(monkeypatch, tmp_path):
    def build(editor, captured=None):
        native_hermes(monkeypatch, tmp_path, "ProbeAgent")
        screen = Terminal(monkeypatch, server, "ProbeAgent", editor=editor)
        screen.sent, screen.captured = [], captured
        live = {"session_id": "$4", "created": 17, "server_pid": 19, "pane_pid": 400}
        monkeypatch.setattr(server, "_expected_action_launch", lambda *_a, **_k: True)
        monkeypatch.setattr(server, "tmux_state", lambda: {"ProbeAgent": live})
        monkeypatch.setattr(server, "lookup_agent", lambda *_a, **_k: {
            "program": PROGRAM[editor], "running": True, "efforts": ["low", "high"]})
        monkeypatch.setattr(server, "history_binding_row", lambda _: None)
        monkeypatch.setattr(server, "_EFFORT_RESERVATIONS", {})
        monkeypatch.setattr(server, "_effort_thread", object())  # no background attempts
        return screen

    return build


def request(editor):
    return server.apply_effort_change("ProbeAgent", LEVEL[editor], REVISION)


@pytest.mark.parametrize("case", BLOCKED)
def test_a_working_or_human_blocking_screen_keeps_the_request(terminal, case):
    editor, screen = BLOCKED[case]
    pane = terminal(editor, screen)
    result = request(editor)
    assert pane.mutations == [] and pane.sent == []
    assert result["reserved"], result


@pytest.mark.parametrize("editor", PROGRAM)
def test_an_idle_box_receives_the_command_once(terminal, editor):
    pane = terminal(editor)
    result = request(editor)
    assert result["ok"] and not result.get("reserved"), result
    assert pane.sent == [COMMAND[editor]]


@pytest.mark.parametrize("editor", PROGRAM)
@pytest.mark.parametrize("when", ["before", "paste", "drawn"])
def test_a_persons_text_is_never_submitted_with_the_command(terminal, editor, when):
    pane = terminal(editor)
    if when == "before":
        pane.input = "my draft"
    else:
        pane.person = when
    result = request(editor)
    assert pane.sent == []
    # A draft at an idle prompt is refused as before; it is not a turn or a question.
    assert not result.get("reserved"), result


def claude_box(footer, above="\u23fa Done", draft=""):
    return "\n".join([above, RULE, "\u276f " + draft, RULE, *footer])


STATUSLINE = ["  proj | main | my own status line"]
MODE_ONLY = ["  \u23f5\u23f5 auto mode on (shift+tab to cycle)"]


def advance():
    server._advance_effort("ProbeAgent", server._EFFORT_RESERVATIONS["ProbeAgent"])


@pytest.mark.parametrize("footer", [STATUSLINE, [], MODE_ONLY])
def test_an_immediate_change_reaches_an_idle_claude_whatever_its_footer(terminal, footer):
    pane = terminal("claude", claude_box(footer))
    result = request("claude")
    assert result["ok"] and not result.get("reserved"), result
    assert pane.sent == ["/effort high"]


@pytest.mark.parametrize("footer", [STATUSLINE, [], MODE_ONLY])
@pytest.mark.parametrize("above", ["\u2736 Flummoxing\u2026 (12s \u00b7 \u2193 1.2k tokens)",
                                   "\u273b Working\u2026 (3s \u00b7 esc to interrupt)",
                                   "\u00b7 Compacting conversation\u2026"])
def test_a_working_claude_with_any_footer_gets_nothing(terminal, footer, above):
    pane = terminal("claude", claude_box(footer, above))
    assert request("claude")["reserved"]
    advance()
    assert pane.mutations == []


@pytest.mark.parametrize("footer,typed", [(STATUSLINE, False), ([], False), (MODE_ONLY, True)])
def test_a_held_change_needs_a_box_surely_empty(terminal, footer, typed):
    pane = terminal("claude", claude_box(footer, "\u273b Working\u2026 (3s \u00b7 esc to interrupt)"))
    assert request("claude")["reserved"]
    pane.captured = claude_box(footer)
    pane.generation += 1
    advance()
    assert pane.sent == (["/effort high"] if typed else [])
    assert server._EFFORT_RESERVATIONS["ProbeAgent"]["state"] == ("sent" if typed else "reserved")


HERMES_CHOICES = ["hermes-provider-picker", "hermes-command", "hermes-question-real-footer"]


def test_an_unrecognized_screen_is_refused_and_not_held(terminal):
    pane = terminal("claude", "something this dashboard has never seen")
    result = request("claude")
    assert not result["ok"] and pane.mutations == []
    assert server._EFFORT_RESERVATIONS == {}


@pytest.mark.parametrize("editor", PROGRAM)
def test_without_the_enter_guard_nothing_is_held_for_later(terminal, editor):
    pane = terminal(editor, BLOCKED[f"{editor}-work-ordinary"][1])
    pane.current_generation = lambda: ""  # tmux before 3.8
    result = request(editor)
    assert not result["ok"] and "tmux 3.8" in result["error"], result
    assert pane.mutations == [] and server._EFFORT_RESERVATIONS == {}


@pytest.mark.parametrize("editor", PROGRAM)
def test_without_the_enter_guard_an_immediate_change_still_works(terminal, editor):
    pane = terminal(editor)
    pane.current_generation = lambda: ""
    assert request(editor)["ok"]
    assert pane.sent == [COMMAND[editor]]


@pytest.mark.parametrize("case", HERMES_CHOICES)
@pytest.mark.parametrize("held", [False, True])
def test_hermes_choice_screens_over_tmux(start, monkeypatch, tmp_path, case, held):  # noqa: F811
    native_hermes(monkeypatch, tmp_path, NAME)
    for table, value in ((screens.GLYPH, "\u276f"), (screens.PROGRAM, "hermes"), (screens.LEVEL, "high")):
        monkeypatch.setitem(table, "hermes", value)
    # Hermes prefixes its prompt glyph, so find and keep whatever the screen draws.
    fake = screens.FAKE
    for old, new in (
            ("if row.startswith(glyph))", 'if glyph in row and not row.startswith("\\u2502"))'),
            ('rows[line] = glyph + " "', 'rows[line] = rows[line][:rows[line].index(glyph) + 1] + " "'),
            ('if draft or "\\x1b[2m" not in rows[line]:', "if draft:"),
            ("3 + len(draft)", "rows[line].index(glyph) + 3 + len(draft)")):
        assert old in fake
        fake = fake.replace(old, new)
    monkeypatch.setattr(screens, "FAKE", fake)
    menu = BLOCKED[case][1].rstrip("\n")
    busy = BLOCKED["hermes-work"][1]
    agent = start("hermes", busy if held else menu)
    if held:
        assert agent.request()["reserved"]
        agent.show(menu)
    else:
        assert agent.request()["reserved"]
    time.sleep(0.8)
    assert agent.submitted() == [] and "/reasoning" not in agent.screen()
    assert agent.state() == "reserved"
    agent.show((FIXTURES / "native_activity/hermes-idle.txt").read_text().rstrip("\n"))
    deadline = time.monotonic() + 10
    while agent.submitted() != ["/reasoning high"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert agent.submitted() == ["/reasoning high"], (agent.state(), agent.screen())


@pytest.mark.parametrize("when", ["before_paste", "before_key"])
def test_a_turn_that_begins_after_admission_gets_no_command(terminal,monkeypatch,when):
    busy=claude_box(MODE_ONLY,"✻ Working… (3s · esc to interrupt)")
    pane=terminal("claude",busy)
    assert request("claude")["reserved"]
    pane.captured=claude_box(MODE_ONLY)
    pane.generation+=1
    changes=[]
    def command(args,**kwargs):
        if (not changes and pane.loaded and args[0]=="display-message" and args[4]==pane.metadata
                and (when=="before_paste" or args.count(";")==2)):
            pane.captured=busy
            pane.generation+=1
            changes.append(True)
        return pane.command(args,**kwargs)
    monkeypatch.setattr(server,"_tmux_run",command)
    advance()
    assert changes
    assert not pane.sent and (when=="before_key" or not pane.mutations), (pane.sent,pane.mutations)
    entry = server._EFFORT_RESERVATIONS["ProbeAgent"]
    if when == "before_paste":
        assert entry["state"] == "reserved"
        return
    # The text stays: erasing it could also erase keys that are not drawn yet.
    assert pane.input == "/effort high" and [name for name, *_ in pane.mutations] == ["paste"]
    assert entry["state"] == "failed" and "unsent draft" in entry["error"]


@pytest.mark.parametrize("delay", [0, 0.12])
def test_keys_a_person_types_as_a_turn_begins_are_kept(start, monkeypatch, delay):  # noqa: F811
    monkeypatch.setattr(screens, "FAKE", screens.FAKE.replace(
        "    body = data.replace",
        f"    if b'mynote' in data: __import__('time').sleep({delay})\n    body = data.replace"))
    agent = start("claude", claude_box(MODE_ONLY))
    run, pasted, typed = server._tmux_run, [], []

    def command(args, **kwargs):
        # Typed right after a frame showed our text in the working screen.
        result = run(args, **kwargs)
        if pasted and not typed and "/effort high" in (result.stdout or ""):
            typed.append(True)
            run(["send-keys", "-l", "-t", NAME, "mynote"], check=True)
        return result

    monkeypatch.setattr(server, "_tmux_run", command)
    agent.before = (screens.is_paste, lambda: (pasted.append(True), agent.show(
        claude_box(MODE_ONLY, "\u273b Working\u2026 (3s \u00b7 esc to interrupt)"))))
    result = agent.request()
    assert not result["ok"] and "unsent draft" in result["error"], result
    assert screens.until(lambda: "/effort highmynote" in agent.screen()), agent.screen()
    assert typed and agent.submitted() == []
