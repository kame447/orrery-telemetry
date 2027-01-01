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



# Exact description strings in the old official Codex tool-approval UI.
DESCRIBED = (SAMPLE.replace('› 1. Allow', '› 1. Allow Run the tool and continue')
             .replace('2. Allow for this session',
                      '2. Allow for this session Run the tool and remember this choice for this session')
             .replace('3. Always allow',
                      '3. Always allow Run the tool and remember this choice for future tool calls')
             .replace('4. Cancel', '4. Cancel Cancel this tool call'))


def _without_arguments(text):
    return '\n'.join(row for row in text.splitlines()
                     if not row.startswith(('repository:', 'title:')))


@pytest.mark.parametrize("text", [
    _without_arguments(SAMPLE),
    DESCRIBED,
    _without_arguments(DESCRIBED),
    DESCRIBED.replace('Run the tool and remember this choice for this session',
                      'Run the tool and remember\n     this choice for this session'),
    DESCRIBED.replace('Always allow Run the tool', 'Always\n    allow Run the tool'),
    DESCRIBED.replace('› 1.', '  1.').replace('  4.', '› 4.'),
])
def test_official_descriptions_and_zero_arguments_are_waiting(text):
    assert terminal_state.approval_menu(text.splitlines()) == (
        "codex", ("Codex MCP approval",))
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert state == 'ask'
    assert evidence.kind == 'approval'
    for secret in ('private-marker-123', 'test/fixture', 'create_issue', 'Run the tool'):
        assert secret not in repr(evidence)


@pytest.mark.parametrize("text", [
    DESCRIBED.replace('Run the tool and continue', 'arbitrary description'),
    DESCRIBED.replace('Run the tool and continue', 'Run the tool and…'),
    DESCRIBED.replace('Run the tool and continue', ''),
    DESCRIBED.replace('Run the tool and continue',
                      'Run the tool and remember this choice for future tool calls'),
    DESCRIBED.replace('  2. Allow', '› 2. Allow'),
    DESCRIBED.replace('› 1. Allow', '  1. Allow'),
    DESCRIBED.replace('  3. Always allow', '  2. Always allow'),
    DESCRIBED.replace('› 1. Allow', '  1. Allow\n› 1. Allow'),
    '~~~\n' + DESCRIBED,
    chr(96)*3 + '\n' + _without_arguments(DESCRIBED) + '\n' + chr(96)*3,
    DESCRIBED + '\n› Draft',
])
def test_malformed_fixed_description_does_not_alert(text):
    assert terminal_state.approval_menu(text.splitlines()) is None
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert getattr(evidence, "kind", None) != 'approval'
