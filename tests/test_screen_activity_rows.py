"""Rows around the input box that decide whether the work above it is current.

The screens here are the ones the other activity tests do not reach: warning
blocks with blank or foreign rows, spacing around the update notice, and clipped
Codex hints.
"""
import pytest

from dashboard import server

RULE = "─" * 58
SPINNER = "✽ Flummoxing… (4m 44s · ↓ 18.6k tokens)"
STATUS = "  workspace | Opus 5.5 | ctx: 34% used"
NOTICE = "                      ✔ Update installed · /restart to apply"
WARNING = "  ⚠ The selected profile uses a deprecated option."


def claude(above, below=()):
    return "\n".join([*above, RULE, "❯", RULE, *below, STATUS])


@pytest.mark.parametrize("below", [
    [WARNING, "", "  ⚠ A second warning.", "  Its second row."],
    ["", WARNING],
    [WARNING, "", ""],
])
def test_blank_rows_between_claude_warnings_keep_the_work_above(below):
    assert server._runtime_activity(claude([SPINNER], below)) == ("work", SPINNER)
    assert server._runtime_activity(claude([], below)) == ("wait", "")


@pytest.mark.parametrize("below", [
    [WARNING, "", "  A row that no longer belongs to the warning."],
    ["  ⚠ ✻ Worked for 5s · done 7:15 PM"],
    ["⚠ A warning that is not indented."],
    [WARNING, "  → A menu row."],
    [WARNING, "  " + RULE],
])
def test_other_rows_below_the_claude_box_do_not_keep_old_work(below):
    assert server._runtime_activity(claude([SPINNER], below)) == ("wait", "")


@pytest.mark.parametrize("gap", [[], [""], ["", ""]])
def test_blank_rows_above_the_update_notice_keep_the_work_above(gap):
    assert server._runtime_activity(claude([SPINNER, *gap, NOTICE])) == ("work", SPINNER)
    assert server._runtime_activity(claude([SPINNER, "⏺ Done.", *gap, NOTICE])) == ("wait", "")


@pytest.mark.parametrize("row,state", [
    ("• Working (10s • esc to int…", "work"),
    ("• Working (1m 3 • esc to int…", "wait"),
    ("• Working ( • esc to int…", "wait"),
])
def test_a_clipped_codex_hint_needs_a_complete_time(row, state):
    screen = f"{row}\n\n› Ask Codex to do anything\n\n  gpt-6.2-sol xhigh · Context 66% left\n"
    assert server._runtime_activity(screen)[0] == state
