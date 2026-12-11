"""Fail-closed cases for the advisory CI impact plan on committed Git trees."""

import json
from pathlib import Path
import subprocess

import pytest

from _git_fixture import isolate_git_environment
from scripts import ci_test_impact, ci_test_scope


PANE_CASE = "tests/fixtures/pane-frames/dsh-running-80/case.json"
PANE_FRAME = "tests/fixtures/pane-frames/dsh-running-80/frame.ansi"
TEST_BODY = "def test_fixture():\n    assert True\n"
PANE_COMPANIONS = (*ci_test_scope.PANE_REPLAY_TESTS, *ci_test_scope.SMOKE_TESTS)
REVIEW_RECORD = "scripts/ci_test_impact_reviewed.json"
TERMINAL_TEST = "tests/test_terminal_state.py"
TERMINAL_FUNCTION = "test_codex_accepts_wrapped_task_name_with_percentage_left"
TERMINAL_CONSUMERS = (
    TERMINAL_TEST,
    "tests/test_harness_activity.py",
    "tests/test_service_label_isolation.py",
    "tests/test_standalone_entrypoints.py",
    *ci_test_scope.SMOKE_TESTS,
)
TERMINAL_BEFORE = f"def {TERMINAL_FUNCTION}():\n    assert 'before' == 'before'\n"
TERMINAL_AFTER = TERMINAL_BEFORE.replace("'before'", "'after'")


@pytest.fixture
def comparison_repo(tmp_path, monkeypatch):
    isolate_git_environment(monkeypatch, tmp_path / "git-home")
    repo = tmp_path / "repo"
    repo.mkdir()
    record_source = Path(__file__).resolve().parents[1] / REVIEW_RECORD
    review_record = json.loads(record_source.read_text(encoding="utf-8"))
    reviewed_revision = None

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
             "-c", "commit.gpgsign=false", *args],
            text=True, stderr=subprocess.PIPE,
        ).strip()

    def commit(changes):
        nonlocal reviewed_revision
        for name, content in changes.items():
            path = repo / name
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
        git("add", "-A")
        git("commit", "--allow-empty", "-m", "fixture")
        revision = git("rev-parse", "HEAD")
        if reviewed_revision is None:
            reviewed_revision = revision
            review_record["revision"] = reviewed_revision
            return commit({REVIEW_RECORD: json.dumps(review_record)})
        return revision

    git("init", "-q", "-b", "base")
    return repo, git, commit


def assert_full(result, reason=None):
    assert result["schema_version"] == 1
    assert result["mode"] == "all"
    assert result["test_files"] is None
    if reason is not None:
        assert reason in result["reason_codes"]


@pytest.mark.parametrize("case,reason", [
    ("short-sha", "invalid_revision"),
    ("wrong-checkout", "unverified_checkout"),
    ("unsafe-path", "invalid_diff"),
    ("missing-repo", "git_error"),
    ("empty", "empty_diff"),
    ("unknown-path", "unclassified_change"),
])
def test_invalid_or_unproven_comparison_cannot_select_tests(comparison_repo, case, reason):
    repo, git, commit = comparison_repo
    base = commit({PANE_CASE: '{"width": 80}\n', "resources/unclassified.json": "{}\n"})
    changes = {
        "empty": {},
        "unsafe-path": {"tests/test_split\nname.py": TEST_BODY},
        "unknown-path": {"resources/unclassified.json": '{"updated": true}\n'},
    }.get(case, {PANE_CASE: '{"width": 81}\n'})
    head = commit(changes)
    checkout = head
    if case == "short-sha":
        head = head[:8]
    elif case == "wrong-checkout":
        # The head is genuine, but the proposed checkout belongs to another
        # history. A valid-looking SHA alone cannot authorize selection.
        git("switch", "-q", "-c", "unrelated", base)
        checkout = commit({"unrelated.txt": "another branch\n"})
    elif case == "missing-repo":
        repo = repo / "missing"
    result = ci_test_impact.plan(base, head, checkout, repo)
    assert_full(result, reason)


@pytest.mark.parametrize("path,reason", [
    (".github/workflows/tests.yml", "protected_path"),
    (REVIEW_RECORD, "protected_path"),
    ("scripts/ci_shadow_report.py", "protected_path"),
    ("tests/windows/test_spawn_catalog.py", "os_contract"),
    ("tests/conftest.py", "shared_fixture"),
])
def test_deny_list_takes_precedence_over_reviewed_pane_data(comparison_repo, path, reason):
    repo, _, commit = comparison_repo
    files = {name: TEST_BODY for name in PANE_COMPANIONS}
    base = commit({**files, PANE_CASE: '{"width": 80}\n', path: "# before\n"})
    head = commit({PANE_CASE: '{"width": 81}\n', path: "# after\n"})
    result = ci_test_impact.plan(base, head, head, repo)
    assert_full(result, reason)
    assert set(result["changed_files"]) == {PANE_CASE, path}


def test_browser_helper_loaded_by_path_requires_full_coverage(comparison_repo):
    # The legacy dashboard scope omitted tests/test_chrome_readiness.py for
    # this production file, which child_tools also loads by filesystem path.
    repo, _, commit = comparison_repo
    target = "dashboard/chrome_readiness.py"
    base = commit({
        target: "READY = False\n",
        "hooks/child_tools.py": 'import runpy\nrunpy.run_path("dashboard/chrome_readiness.py")\n',
        "tests/test_chrome_readiness.py": "from dashboard import chrome_readiness\n",
    })
    head = commit({target: "READY = True\n"})
    assert_full(ci_test_impact.plan(base, head, head, repo), "dynamic_dependency")


def test_crossing_review_domains_requires_full_coverage(comparison_repo):
    repo, _, commit = comparison_repo
    files = dict.fromkeys((*PANE_COMPANIONS, *TERMINAL_CONSUMERS), TEST_BODY)
    base = commit({**files, PANE_CASE: '{"width": 80}\n', PANE_FRAME: "Frame\n",
                   TERMINAL_TEST: TERMINAL_BEFORE})
    head = commit({PANE_CASE: '{"width": 81}\n', TERMINAL_TEST: TERMINAL_AFTER})
    assert_full(ci_test_impact.plan(base, head, head, repo), "multiple_domains")


def test_deleting_reviewed_pane_data_cannot_reuse_its_review(comparison_repo):
    repo, _, commit = comparison_repo
    base = commit({PANE_CASE: '{"width": 80}\n'})
    head = commit({PANE_CASE: None})
    assert_full(ci_test_impact.plan(base, head, head, repo), "unsupported_change")


def test_known_legacy_scope_does_not_prove_selected_dependencies(comparison_repo):
    repo, _, commit = comparison_repo
    target = "dashboard/turn_outcome.py"
    base = commit({
        target: "OUTCOME = 'before'\n",
        "tests/test_turn_outcome.py": f"from dashboard import turn_outcome\n\n{TEST_BODY}",
    })
    head = commit({target: "OUTCOME = 'after'\n"})
    assert_full(ci_test_impact.plan(base, head, head, repo), "unverified_dependency")


@pytest.mark.parametrize("missing", [ci_test_scope.PANE_REPLAY_TESTS[0], ci_test_scope.SMOKE_TESTS[0]])
def test_missing_required_consumer_or_smoke_cannot_be_hidden_by_a_narrow_plan(comparison_repo, missing):
    repo, _, commit = comparison_repo
    files = {name: TEST_BODY for name in PANE_COMPANIONS if name != missing}
    base = commit({**files, PANE_CASE: '{"width": 80}\n', PANE_FRAME: "Frame\n"})
    head = commit({PANE_CASE: '{"width": 81}\n'})
    assert_full(ci_test_impact.plan(base, head, head, repo), "missing_test")


def test_reviewed_pane_data_plan_contains_reverse_consumers_and_smoke(comparison_repo):
    repo, _, commit = comparison_repo
    files = dict.fromkeys(PANE_COMPANIONS, TEST_BODY)
    base = commit({**files, PANE_CASE: '{"width": 80}\n', PANE_FRAME: "Frame\n"})
    head = commit({PANE_CASE: '{"width": 81}\n'})
    result = ci_test_impact.plan(base, head, head, repo)
    assert result["mode"] == "selected"
    assert "reviewed_fixture" in result["reason_codes"]
    assert set(PANE_COMPANIONS) <= set(result["test_files"])
    assert sorted(set(result["test_files"])) == result["test_files"]


def test_reviewed_test_plan_includes_the_modified_file_reverse_consumers_and_smoke(comparison_repo):
    repo, _, commit = comparison_repo
    files = dict.fromkeys(TERMINAL_CONSUMERS, TEST_BODY)
    base = commit({**files, TERMINAL_TEST: TERMINAL_BEFORE})
    head = commit({TERMINAL_TEST: TERMINAL_AFTER})
    result = ci_test_impact.plan(base, head, head, repo)
    assert result["mode"] == "selected"
    assert "reviewed_test_leaf" in result["reason_codes"]
    assert result["changed_files"] == [TERMINAL_TEST]
    assert set(TERMINAL_CONSUMERS) <= set(result["test_files"])


@pytest.mark.parametrize("base_change", [
    "dashboard/terminal_state.py",
    "tests/conftest.py",
    "tests/test_harness_activity.py",
    "dashboard/harness_activity.py",
    "tests/test_ci_shadow_report.py",
])
def test_base_changes_in_the_reviewed_dependency_closure_require_full_coverage(comparison_repo, base_change):
    repo, git, commit = comparison_repo
    files = dict.fromkeys(TERMINAL_CONSUMERS, TEST_BODY)
    before = (
        "from dashboard.terminal_state import display_value\n\n"
        f"def {TERMINAL_FUNCTION}():\n"
        "    assert display_value() == 'before'\n"
    )
    commit({
        **files,
        TERMINAL_TEST: before,
        "dashboard/terminal_state.py": "def display_value(): return 'before'\n",
        "tests/test_harness_activity.py": "from dashboard.harness_activity import active\n" + TEST_BODY,
        "dashboard/harness_activity.py": "active = True\n",
        "tests/conftest.py": "# reviewed fixtures\n",
    })
    path_updates = {
        "dashboard/terminal_state.py": "def display_value(): return 'after'\n",
        "tests/conftest.py": "import pytest\n\n@pytest.fixture(autouse=True)\ndef shared_setup(): pass\n",
        "tests/test_harness_activity.py": "from dashboard.harness_activity import active\n"
                                          "def test_fixture():\n    assert active\n",
        "dashboard/harness_activity.py": "active = False\n",
        "tests/test_ci_shadow_report.py": "def test_fixture():\n    assert 1 + 1 == 2\n",
    }
    git("switch", "-q", "-c", "proposal")
    head = commit({TERMINAL_TEST: before.replace("'before'", "'after'")})
    git("switch", "-q", "base")
    base = commit({base_change: path_updates[base_change]})
    git("merge", "--no-ff", "--no-edit", head)
    checkout = git("rev-parse", "HEAD")
    result = ci_test_impact.plan(base, head, checkout, repo)
    assert result["changed_files"] == [TERMINAL_TEST]
    assert_full(result, "unverified_dependency")


def test_readme_change_on_base_keeps_the_same_selected_files(comparison_repo):
    repo, git, commit = comparison_repo
    files = dict.fromkeys(TERMINAL_CONSUMERS, TEST_BODY)
    recorded = commit({**files, TERMINAL_TEST: TERMINAL_BEFORE, "README.md": "# Before\n"})
    head = commit({TERMINAL_TEST: TERMINAL_AFTER})
    original = ci_test_impact.plan(recorded, head, head, repo)
    assert original["mode"] == "selected"
    git("switch", "-q", "-c", "docs-base", recorded)
    base = commit({"README.md": "# After\n"})
    git("merge", "--no-ff", "--no-edit", head)
    checkout = git("rev-parse", "HEAD")
    result = ci_test_impact.plan(base, head, checkout, repo)
    for field in ("mode", "reason_codes", "changed_files", "test_files"):
        assert result[field] == original[field]


@pytest.mark.parametrize("state", ["missing", "invalid-json", "group-not-approved"])
def test_terminal_review_requires_a_valid_approval_record_in_base(comparison_repo, state):
    repo, _, commit = comparison_repo
    files = dict.fromkeys(TERMINAL_CONSUMERS, TEST_BODY)
    commit({**files, TERMINAL_TEST: TERMINAL_BEFORE})
    record = repo / REVIEW_RECORD
    valid_review = record.read_text(encoding="utf-8")
    without_terminal = json.loads(valid_review)
    del without_terminal["groups"]["terminal"]
    content = {
        "missing": None,
        "invalid-json": "{",
        "group-not-approved": json.dumps(without_terminal),
    }[state]
    base = commit({REVIEW_RECORD: content})
    head = commit({TERMINAL_TEST: TERMINAL_AFTER})
    record.write_text(valid_review, encoding="utf-8")
    result = ci_test_impact.plan(base, head, head, repo)
    reason = "unverified_dependency" if state == "group-not-approved" else "unavailable_review_record"
    assert_full(result, reason)


def test_base_change_to_pane_companion_invalidates_fixture_review(comparison_repo):
    repo, _, commit = comparison_repo
    files = dict.fromkeys(PANE_COMPANIONS, TEST_BODY)
    commit({**files, PANE_CASE: '{"width": 80}\n', PANE_FRAME: "Frame\n"})
    base = commit({PANE_FRAME: "Other frame\n"})
    head = commit({PANE_CASE: '{"width": 81}\n'})
    result = ci_test_impact.plan(base, head, head, repo)
    assert result["changed_files"] == [PANE_CASE]
    assert_full(result, "unverified_dependency")


@pytest.mark.parametrize("change", ["parameter-id", "module-initialization", "new-reverse-import"])
def test_terminal_allowlist_requires_proof_that_the_change_is_still_a_test_leaf(comparison_repo, change):
    repo, _, commit = comparison_repo
    files = dict.fromkeys(TERMINAL_CONSUMERS, TEST_BODY)
    if change == "parameter-id":
        definition = (
            'import pytest\n\n@pytest.mark.parametrize("shown", ["value"], ids=["before"])\n'
            f"def {TERMINAL_FUNCTION}(shown):\n    assert shown == 'value'\n"
        )
        before, after = definition, definition.replace('ids=["before"]', 'ids=["after"]')
    elif change == "module-initialization":
        before = "CASE_NAME = 'before'\n\n" + TERMINAL_BEFORE
        after = before.replace("CASE_NAME = 'before'", "CASE_NAME = 'after'")
    else:
        before, after = TERMINAL_BEFORE, TERMINAL_AFTER
    base = commit({**files, TERMINAL_TEST: before})
    if change == "new-reverse-import":
        base = commit({
            "tests/test_other_consumer.py": f"from test_terminal_state import {TERMINAL_FUNCTION}\n",
        })
    head = commit({TERMINAL_TEST: after})
    assert_full(ci_test_impact.plan(base, head, head, repo), "unverified_dependency")


def test_an_exact_merge_cannot_omit_a_test_changed_by_the_pr_head(comparison_repo):
    repo, git, commit = comparison_repo
    files = dict.fromkeys((*PANE_COMPANIONS, *TERMINAL_CONSUMERS), TEST_BODY)
    base = commit({**files, PANE_CASE: '{"width": 80}\n', PANE_FRAME: "Frame\n",
                   TERMINAL_TEST: TERMINAL_BEFORE})
    git("switch", "-q", "-c", "proposal")
    head = commit({TERMINAL_TEST: TERMINAL_AFTER})
    git("switch", "-q", "base")
    git("merge", "--no-ff", "--no-commit", "-s", "ours", head)
    checkout = commit({PANE_CASE: '{"width": 81}\n'})
    # Parent IDs are valid, but this merge result discarded the changed test.
    assert git("rev-list", "--parents", "-1", checkout).split() == [checkout, base, head]
    assert_full(ci_test_impact.plan(base, head, checkout, repo), "unverified_checkout")


@pytest.mark.parametrize("filename,consumer,initial,changed", [
    pytest.param(
        "dashboard/server.py", "tests/test_mcp_readonly_contract.py",
        "capabilities = {}\n", 'capabilities = {"mail_node_history": 1}\n',
        id="pr337-dashboard-capabilities-and-mcp-admission",
    ),
    pytest.param(
        "tests/test_mobile_multiple_images.py", "tests/test_mobile_steer_browser.py",
        "def open_fixture(): pass\n",
        "from PIL import Image\ndef open_fixture(): return Image.open('fixture.png')\n",
        id="pr348-chrome-test-and-transitive-pillow",
    ),
])
def test_observed_ci_failure_dependencies_cannot_be_narrowed(
    comparison_repo, filename, consumer, initial, changed,
):
    # Minimal committed reproductions of the dependency paths from the CI
    # failures, rather than a copy of the original failing PR's entire tree.
    repo, _, commit = comparison_repo
    module = filename.removesuffix(".py").replace("/", ".")
    base = commit({filename: initial, consumer: f"import {module}\n"})
    head = commit({filename: changed})
    assert_full(ci_test_impact.plan(base, head, head, repo))
