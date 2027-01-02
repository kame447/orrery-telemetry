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


# Codex's official approval form without the remember capabilities has just
# the two tool-approval options, with their fixed descriptions.
NO_PERSIST = '''Field 1/1
Allow the github MCP server to run tool "create_issue"?
repository: "test/fixture"
title: "private-marker-123"
› 1. Allow   Run the tool and continue
  2. Cancel  Cancel this tool call
enter to submit | esc to cancel'''


@pytest.mark.parametrize("text", [
    NO_PERSIST,
    _without_arguments(NO_PERSIST),
    NO_PERSIST.replace('MCP server to run', 'MCP server\n  to run'),
    NO_PERSIST.replace('Run the tool and continue', 'Run the tool\n     and continue'),
    NO_PERSIST.replace('submit | esc', 'submit |\n  esc'),
    NO_PERSIST.replace('› 1.', '  1.').replace('  2.', '› 2.'),
])
def test_native_tool_approval_without_remember_choices_is_waiting(text):
    assert terminal_state.approval_menu(text.splitlines()) == ("codex", ("Codex MCP approval",))
    assert terminal_state.current_modal_activity(text.splitlines()) == "ask"
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert state == "ask"
    assert evidence == human_wait.Screen("approval", ("Codex MCP approval",))
    for secret in ('private-marker-123', 'test/fixture', 'create_issue', 'Run the tool'):
        assert secret not in repr(evidence)


@pytest.mark.parametrize("text", [
    NO_PERSIST.replace('Allow the github MCP server to run tool "create_issue"?', 'Allow this request?'),
    NO_PERSIST.replace('Allow the github MCP server to run tool "create_issue"?', 'A story about tool approval?'),
    NO_PERSIST.replace('Run the tool and continue', '').replace('Cancel this tool call', ''),
    NO_PERSIST.replace('Run the tool and continue', 'arbitrary description'),
    NO_PERSIST.replace('  2. Cancel  Cancel this tool call\n', ''),
    NO_PERSIST.replace('  2.', '› 2.'),
    NO_PERSIST.replace('› 1.', '  1.'),
    NO_PERSIST.replace('  2. Cancel', '  4. Cancel'),
    NO_PERSIST.replace('› 1. Allow', '  1. Allow\n› 1. Allow'),
    NO_PERSIST.replace('Field 1/1', 'Field 1/2'),
    '~~~\n' + NO_PERSIST,
    chr(96)*3 + '\n' + NO_PERSIST + '\n' + chr(96)*3,
    NO_PERSIST + '\n› Draft',
    NO_PERSIST.replace('title: "private-marker-123"', 'title: "prefix 2. Cancel private-marker-123"'),
    '''Field 1/1
Boolean elicit MCP example: do you confirm?
› 1. Allow   Allow this request and continue
  2. Deny    Decline this request and continue
  3. Cancel  Cancel this request
enter to submit | esc to cancel''',
])
def test_incomplete_or_non_tool_two_choice_form_is_not_approval(text):
    assert terminal_state.approval_menu(text.splitlines()) is None
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert getattr(evidence, "kind", None) != "approval"



def _github_connector_heading(text):
    return text.replace('Allow the github MCP server to run tool "create_issue"?',
                        'Allow GitHub to run tool "github.merge_pull_request"?')


GITHUB_COMPACT = _github_connector_heading(SAMPLE)
GITHUB_DESCRIBED = _github_connector_heading(DESCRIBED)
GITHUB_NO_PERSIST = _github_connector_heading(NO_PERSIST)


@pytest.mark.parametrize("text", [
    GITHUB_DESCRIBED,
    _without_arguments(GITHUB_DESCRIBED),
    GITHUB_DESCRIBED.replace('GitHub to run tool', 'GitHub to\n  run tool').replace('submit | esc', 'submit |\n  esc'),
    GITHUB_DESCRIBED.replace('› 1.', '  1.').replace('  4.', '› 4.'),
    GITHUB_COMPACT,
    _without_arguments(GITHUB_NO_PERSIST),
    GITHUB_DESCRIBED.replace('github.merge_pull_request', 'github.create_issue'),
])
def test_known_connector_tool_approval_uses_the_fixed_notice(text):
    assert terminal_state.approval_menu(text.splitlines()) == ("codex", ("Codex MCP approval",))
    assert terminal_state.current_modal_activity(text.splitlines()) == "ask"
    state = server._runtime_activity(text)[0]
    evidence = human_wait.observe(text, "codex", state)
    assert state == "ask"
    assert evidence == human_wait.Screen("approval", ("Codex MCP approval",))
    assert human_wait.wait_seconds(evidence.kind) == 120
    for private in ('private-marker-123', 'test/fixture', 'GitHub', 'github.merge_pull_request',
                    'github.create_issue', 'Run the tool'):
        assert private not in repr(evidence)


@pytest.mark.parametrize("text", [
    GITHUB_DESCRIBED.replace('Allow GitHub', 'Allow GitHub Enterprise'),
    GITHUB_DESCRIBED.replace('github.merge_pull_request', 'mail.merge_pull_request'),
    GITHUB_DESCRIBED.replace('github.merge_pull_request', 'merge_pull_request'),
    GITHUB_DESCRIBED.replace('github.merge_pull_request', 'github.'),
    GITHUB_DESCRIBED.replace('github.merge_pull_request', 'github.merge pull_request'),
    GITHUB_DESCRIBED.replace('Allow GitHub', 'Example: Allow GitHub'),
    GITHUB_DESCRIBED.replace('  4. Cancel Cancel this tool call\n', ''),
    GITHUB_DESCRIBED.replace('  2. Allow', '› 2. Allow'),
    GITHUB_DESCRIBED.replace('› 1. Allow', '  1. Allow'),
    GITHUB_DESCRIBED.replace('Run the tool and continue', 'Allow this request and continue'),
    GITHUB_DESCRIBED.replace('title: "private-marker-123"', 'title: "prefix 2. Cancel private-marker-123"'),
    GITHUB_DESCRIBED + '\n› Draft',
    '~~~\n' + GITHUB_DESCRIBED,
    GITHUB_DESCRIBED.replace('Field 1/1', 'Field 1/2'),
    GITHUB_NO_PERSIST.replace('Run the tool and continue', '').replace('Cancel this tool call', ''),
])
def test_unproven_connector_heading_or_incomplete_menu_is_not_approval(text):
    assert terminal_state.approval_menu(text.splitlines()) is None
    state = server._runtime_activity(text)[0]
    assert getattr(human_wait.observe(text, "codex", state), "kind", None) != "approval"
