"""Classify the current MCP approval without quoting tool arguments."""
import pytest
from dashboard import human_wait, server, terminal_state

SAMPLE = '''Field 1/1
Allow the github MCP server to run tool "create_issue"?
repository: "test/fixture"
title: "private-marker-123"
› 1. Allow
  2. Allow for this session
  3. Always allow
  4. Cancel
enter to submit | esc to cancel'''

@pytest.mark.parametrize("text", [
    SAMPLE,
    SAMPLE.replace('create_issue', 'create_tree').replace('MCP server to run', 'MCP server\n  to run'),
    SAMPLE.replace('for this session', 'for this\n     session'),
    SAMPLE.replace('submit | esc', 'submit |\n  esc'),
    SAMPLE.replace('› 1.', '  1.').replace('  4.', '› 4.'),
    SAMPLE.replace('"private-marker-123"', '{"args":["private-marker-123"]}'),
])
def test_codex_wait_is_reported_without_arguments(text):
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert state == 'ask'
    assert evidence.kind == 'approval'
    for secret in ('private-marker-123', 'test/fixture', 'create_issue'):
        assert secret not in repr(evidence)
    assert terminal_state.current_modal_activity(text.splitlines()) == 'ask'

@pytest.mark.parametrize("text", [
    SAMPLE + "\n› This is now a draft\n\n  gpt-5.4 medium · /fixture",
    SAMPLE + "\n• Working (2s • esc to interrupt)",
    "```\n" + SAMPLE + "\n```",
    "```\n" + SAMPLE,
    SAMPLE.replace('Allow the github MCP server to run tool', 'A story about'),
    SAMPLE.replace('  4. Cancel\n', ''),
    '~~~\n' + SAMPLE,
    SAMPLE.replace('› 1. Allow', '1. Allow'),
    SAMPLE.replace('  2. Allow', '› 2. Allow'),
    SAMPLE.replace('Field 1/1', 'Field 1/2'),
    SAMPLE.replace('  2. Allow', '  1. Allow'),
    SAMPLE.replace('  4. Cancel', '  4. Cancel\n  5. Confirm'),
])
def test_no_stale_menu_alert(text):
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert getattr(evidence, "kind", None) != 'approval'
    assert terminal_state.approval_menu(text.splitlines()) is None
