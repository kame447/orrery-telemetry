import pytest

from dashboard.terminal_state import current_modal_activity


@pytest.mark.parametrize("footer", [
    "Esc to cancel",
    "Esc to cancel · Tab to amend",
    "Esc to cancel · ctrl+x r to report unwanted prompt",
    "Esc to cancel · Tab to amend · ctrl+x r to report unwanted prompt",
])
def test_claude_approval_footer(footer):
    assert current_modal_activity(["Do you want to proceed?", "❯ 1. Yes", "  2. No", footer]) == "ask"


@pytest.mark.parametrize("footer", [
    "Esc to cancel · Tab to amend · unknown clause",
    "Esc to cancel · Tab to amend · Tab to amend",
    "Esc to cancel · ctrl+x r to report unwanted prompt · ctrl+x r to report unwanted prompt",
])
def test_claude_approval_footer_rejects_unknown_or_duplicate(footer):
    assert current_modal_activity(["Do you want to proceed?", "❯ 1. Yes", "  2. No", footer]) is None


def test_claude_approval_footer_still_requires_current_menu():
    assert current_modal_activity(["Esc to cancel · ctrl+x r to report unwanted prompt"]) is None
    assert current_modal_activity(["Do you want to proceed?", "❯ 1. Yes", "  2. No", "Esc to cancel · ctrl+x r to report unwanted prompt", "new output"]) is None
