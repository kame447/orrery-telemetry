"""CI narrows only known regular-file modifications and documentation."""
import os
import runpy
import shutil
import subprocess
import textwrap
from pathlib import Path
import subprocess

import pytest

from _git_fixture import isolate_git_environment
from scripts import ci_test_scope


ADAPTER = b"dashboard/quotas/codex.py"
PANE_FIXTURE = b"tests/fixtures/pane-frames/dsh-running-80/case.json"
PANE_FRAGMENT = b"changelog.d/000200-pane-replay.md"


def test_release_note_pattern_matches_standalone_release_script():
    script = Path(ci_test_scope.__file__).with_name("changelog-release.py")
    fragment = runpy.run_path(str(script))["FRAGMENT_NAME"]
    assert ci_test_scope.RELEASE_NOTE.pattern == rb"changelog\.d/" + fragment.pattern.encode("ascii")


def record(path, status=b"M", old=b"100644", new=b"100644"):
    return b":" + old + b" " + new + b" 0000000 abcd123 " + status + b"\0" + path + b"\0"


ADDED_FRAGMENT = record(PANE_FRAGMENT, b"A", b"000000")


@pytest.mark.parametrize(("diff", "scope"), [
    (record(b"README.md"), "docs"),
    (record(b"docs/guide.md"), "docs"),
    (record(b"docs/images/guide.png", b"A", b"000000"), "docs"),
    (record(b"docs/guide.md", b"D", new=b"000000"), "docs"),
    (record(b"docs/guide.md", b"T", new=b"120000"), "all"),
    (record(b"changelog.d/000001-note.md", b"A", b"000000"), "docs"),
    (record(ADAPTER) + ADDED_FRAGMENT, "quota"),
    (record(ADAPTER) + record(b"README.md"), "all"),
    (record(b"docs/guide.md") + record(ADAPTER), "all"),
    (record(b"changelog.d/000001-note.md"), "docs"),
    (record(b"changelog.d/000001-note.md", b"D", new=b"000000"), "docs"),
    (record(b"changelog.d/draft/000001-note.md"), "docs"),
    (record(b"README.md", b"A", b"000000"), "docs"),
    (record(b"README.md", b"D", new=b"000000"), "docs"),
    (record(b"docs/images/global-mail-dark.png", b"D", new=b"000000"), "docs"),
    (record(ADAPTER) + record(b"changelog.d/000001-note.md"), "quota"),
    (record(ADAPTER) + record(b"changelog.d/branch-fix.md"), "quota"),
    (record(ADAPTER) + record(b"changelog.d/branch-.md"), "all"),
    (record(ADAPTER) + record(b"README.en.md"), "all"),
    pytest.param(record(ADAPTER) + record(b"docs/api.md"), "all", id="quota-and-api-contract"),
    pytest.param(record(b"docs/agentstack-mail.en.md") + record(ADAPTER), "all",
                 id="quota-and-mail-contract"),
    pytest.param(record(ADAPTER) + record(b"docs/global-delivery-client.en.md"), "all",
                 id="quota-and-global-delivery-contract"),
    (record(b"docs/api.en.md"), "all"),
    (record(b"dashboard/chrome_readiness.py"), "dashboard"),
    (record(b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py"), "mail"),
    (record(b"integrations/codex_app/src/agentstack_codex_app/mcp_server.py"), "mcp"),
    (record(b"hooks/macos_consent_guard.py"), "hooks"),
    (record(b"dashboard/turn_outcome.py") + record(b"tests/test_turn_outcome.py"), "provider"),
    (record(b"scripts/lib/merge_settings.py"), "installer"),
    (record(b"scripts/windows/owned_job.py"), "os"),
    (record(b"dashboard/chrome_readiness.py") + record(b"dashboard/wsl_anchor.py"), "all"),
    (record(ADAPTER) + record(b"dashboard/server.py"), "all"),
    (record(b"packages/agentstack_mail/src/agentstack_mail/storage.py"), "all"),
    (record(b"tests/conftest.py"), "all"),
    (record(b".github/workflows/tests.yml"), "all"),
    (record(b"packages/agentstack_mail/pyproject.toml"), "all"),
    (record(b"AGENTS.md"), "all"),
    (record(b"templates/fresh/codex/AGENTS.md"), "all"),
    (record(b"skills/setup/SKILL.md"), "all"),
    (record(b"integrations/codex_app/plugin/skills/coordinate/SKILL.md"), "all"),
    (record(b"integrations/codex_app/README.md", b"D", new=b"000000"), "all"),
    (record(b"packages/agentstack_mail/NOTICE.md"), "all"),
    (record(b"docs/fresh-global-update.md"), "all"),
    (record(PANE_FIXTURE), "pane"),
    (record(PANE_FIXTURE) + ADDED_FRAGMENT, "pane"),
    (record(PANE_FIXTURE) + record(PANE_FRAGMENT), "all"),
    (record(PANE_FIXTURE) + ADDED_FRAGMENT + record(b"changelog.d/000201-second.md", b"A", b"000000"), "all"),
    (record(PANE_FIXTURE) + record(b"changelog.d/200-short.md", b"A", b"000000"), "all"),
    (record(PANE_FIXTURE) + ADDED_FRAGMENT + record(b"README.md"), "all"),
    (record(PANE_FIXTURE) + record(b"tests/test_pane_frame_replay.py"), "all"),
    (ADDED_FRAGMENT + record(b"tests/test_terminal_exit_guard.py"), "all"),
    (record(PANE_FIXTURE) + record(b"README.md"), "all"),
    (record(PANE_FIXTURE) + record(ADAPTER), "all"),
    (record(PANE_FIXTURE) + record(b"bin/lib/pane_submission.py"), "all"),
    (record(b"tests/fixtures/pane-frames/README.md"), "all"),
    (record(b"scripts/pane_frame_redact.py"), "all"),
    (record(PANE_FIXTURE, b"A", b"000000"), "all"),
    (record(PANE_FIXTURE, b"D", new=b"000000"), "all"),
    (record(PANE_FIXTURE, b"T", new=b"120000"), "all"),
    (record(ADAPTER, b"D", new=b"000000") + record(b"dashboard/other.py", b"A", b"000000"), "all"),
    (record(ADAPTER, b"T", new=b"120000"), "all"),
    (record(ADAPTER + b"\nother.py"), "all"),
    (record(ADAPTER)[:-1], "all"),
    (b"", "all"),
])
def test_classify(diff, scope):
    assert ci_test_scope.classify(diff)[0] == scope


def test_mail_contract_document_always_runs_full_suite():
    document = record(b"docs/agentstack-mail.en.md")
    mail = record(b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py")
    assert [ci_test_scope.classify(diff)[0] for diff in (document, mail + document)] == ["all", "all"]


@pytest.mark.parametrize("document", [
    b"examples/native-harnesses/README.md",
    b"examples/native-harnesses/README.en.md",
])
def test_required_install_example_readmes_run_the_full_suite(document):
    diffs = (record(document), record(document, b"A", b"000000"), record(document, b"D", new=b"000000"))
    assert [ci_test_scope.classify(diff)[0] for diff in diffs] == ["all", "all", "all"]


def test_failed_diff_uses_full_scope(monkeypatch):
    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git diff")

    monkeypatch.setattr(ci_test_scope.subprocess, "check_output", lambda *a, **kw: "a" * 40)
    monkeypatch.setattr(ci_test_scope.subprocess, "run", failed)
    assert ci_test_scope.pull_request_scope("a" * 40, "b" * 40)[0] == "all"


def test_ambiguous_merge_base_uses_full_scope(monkeypatch):
    monkeypatch.setattr(ci_test_scope.subprocess, "check_output", lambda *a, **kw: "a" * 40 + "\n" + "b" * 40)
    assert ci_test_scope.pull_request_scope("c" * 40, "d" * 40) == (
        "all", "Git did not find a unique PR merge base",
    )


@pytest.mark.parametrize(("scope", "consumer_test"), [
    ("quota", "tests/test_dashboard_quota_http.py"),
    ("mail", "tests/test_agentstack_mail_contract.py"),
    ("dashboard", "tests/test_resume_tools_change.py"),
    ("dashboard", "tests/test_chrome_readiness.py"),
    ("dashboard", "tests/test_personal_browser_722.py"),
    ("mcp", "tests/test_child_mcp_config.py"),
    ("mcp", "integrations/chatgpt_mcp/tests/test_chatgpt_gateway_message_e2e.py"),
    ("mcp", "tests/test_peer_mail.py"),
    ("mcp", "tests/test_proxy_parentless_surface.py"),
    ("hooks", "tests/test_gemini_interactive.py"),
    ("provider", "tests/test_dashboard_tmux_reuse.py"),
    ("provider", "tests/test_claude_folded_approval.py"),
    ("installer", "tests/test_runtime_defaults.py"),
    ("installer", "tests/test_context_observation.py"),
    ("os", "tests/test_mobile_wsl.py"),
])
def test_area_includes_reverse_consumers_and_common_smoke(scope, consumer_test):
    root = Path(__file__).resolve().parents[1]
    tests = ci_test_scope.selected_paths(scope, root)
    assert consumer_test in tests
    assert set(ci_test_scope.SMOKE_TESTS) <= set(tests)
    assert len(tests) == len(set(tests))


def test_missing_test_paths_make_the_plan_full(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_test_scope, "pull_request_scope", lambda *_: ("provider", "known area"))
    scope, reason = ci_test_scope.planned_scope("a" * 40, "b" * 40, tmp_path)
    assert scope == "all"
    assert "unavailable" in reason


def test_missing_pane_replay_tests_make_the_plan_full(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_test_scope, "pull_request_scope", lambda *_: ("pane", "known area"))
    assert ci_test_scope.planned_scope("a" * 40, "b" * 40, tmp_path)[0] == "all"


@pytest.mark.parametrize("operation", ["modify", "rename", "delete"])
def test_real_git_change_records_preserve_full_fallback(tmp_path, tmp_path_factory, monkeypatch, operation):
    isolate_git_environment(monkeypatch, tmp_path_factory.mktemp("git-home"))
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(message):
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "-c", "commit.gpgsign=false", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    path = tmp_path / "dashboard/turn_outcome.py"
    path.parent.mkdir()
    path.write_text("before\n")
    base = commit("base")
    if operation == "modify":
        path.write_text("after\n")
    elif operation == "rename":
        path.rename(path.with_name("turn_stalls.py"))
    else:
        path.unlink()
    head = commit(operation)
    assert ci_test_scope.pull_request_scope(base, head)[0] == ("provider" if operation == "modify" else "all")


@pytest.mark.parametrize(("scope", "case"), [
    *(("pane", case) for case in ("exact", "fragment", "mixed", "stale-base", "wrong-tree",
                                 "wrong-checkout", "not-merge", "missing-test", "invalid-id")),
    *(("docs", case) for case in ("exact", "mixed", "stale-base", "wrong-tree",
                                 "wrong-checkout", "not-merge", "invalid-id",
                                 "native-readme", "native-readme-en")),
])
def test_verified_merge_checks_the_actual_tree(tmp_path, tmp_path_factory, monkeypatch, scope, case):
    isolate_git_environment(monkeypatch, tmp_path_factory.mktemp("git-home"))
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(message):
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "-c", "commit.gpgsign=false", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    def write(name, content):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    git("init", "-q")
    docs_fixture = {
        "native-readme": "examples/native-harnesses/README.md",
        "native-readme-en": "examples/native-harnesses/README.en.md",
    }.get(case, "docs/guide.md")
    fixture = PANE_FIXTURE.decode() if scope == "pane" else docs_fixture
    write(fixture, "before")
    for path in ci_test_scope.PANE_REPLAY_TESTS:
        write(path, "# test\n")
    write("dashboard/server.py", "original\n")
    base = commit("base")
    write(fixture, "after")
    if case == "fragment":
        write(PANE_FRAGMENT.decode(), "fixture update\n")
    if case == "mixed":
        write("dashboard/server.py", "changed\n")
    if case == "missing-test":
        (tmp_path / ci_test_scope.PANE_REPLAY_TESTS[0]).unlink()
    head = commit("head")
    tree = git("rev-parse", "HEAD^{tree}")
    if case == "stale-base":
        git("checkout", "-q", "--detach", base)
        write("dashboard/server.py", "base changed\n")
        base = commit("advanced base")
    if case == "wrong-tree":
        write("dashboard/server.py", "unexpected merge content\n")
        git("add", "-A")
        tree = git("write-tree")
    if case == "not-merge":
        checkout = head
    else:
        checkout = git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                       "-c", "commit.gpgsign=false", "commit-tree", tree,
                       "-p", base, "-p", head, "-m", "merge")
    git("checkout", "-q", "--detach", checkout)
    if case == "wrong-checkout":
        checkout = head
    if case == "invalid-id":
        base = "HEAD"
    verify = ci_test_scope.verified_pane_merge if scope == "pane" else ci_test_scope.verified_docs_merge
    assert verify(base, head, checkout) == (case in {"exact", "fragment"})
