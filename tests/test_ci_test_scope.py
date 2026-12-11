"""CI narrows only known regular-file modifications and documentation."""
from pathlib import Path
import json
import subprocess

import pytest

from _git_fixture import isolate_git_environment
from scripts import ci_test_scope


@pytest.mark.parametrize("case", [
    "archive", "quota", "product", "wrong-path", "changelog", "two-tests",
    "rename", "symlink", "mode", "stale-base", "wrong-tree", "wrong-checkout",
])
def test_macos_comparison_requires_one_allowlisted_regular_change(tmp_path, tmp_path_factory, monkeypatch, case):
    isolate_git_environment(monkeypatch, tmp_path_factory.mktemp("macos-comparison-git"))
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(message):
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "-c", "commit.gpgsign=false", "commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    archive = Path("packages/agentstack_mail/tests/test_archive_heal.py")
    quota = Path("tests/test_dashboard_claude_account_quota.py")
    other = Path("tests/test_archive_heal.py")
    product = Path("dashboard/server.py")
    for file in (archive, quota, other, product):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("before\n")
    base = commit("base")
    if case == "rename":
        archive.rename(archive.with_name("test_archive_renamed.py"))
    elif case == "symlink":
        archive.unlink()
        archive.symlink_to(quota.resolve())
    elif case == "mode":
        archive.chmod(0o755)
    elif case in {"quota", "wrong-path"}:
        (quota if case == "quota" else other).write_text("after\n")
    else:
        archive.write_text("after\n")
        if case in {"product", "two-tests"}:
            (product if case == "product" else quota).write_text("after\n")
        if case == "changelog":
            note = Path("changelog.d/000345-fixture.md")
            note.parent.mkdir()
            note.write_text("### Fixture\n")
    head = commit("head")
    tree = git("rev-parse", "HEAD^{tree}")
    if case == "stale-base":
        git("checkout", "--detach", base)
        product.write_text("advanced\n")
        base = commit("advanced base")
    if case == "wrong-tree":
        product.write_text("unexpected\n")
        git("add", "-A")
        tree = git("write-tree")
    checkout = git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                   "-c", "commit.gpgsign=false", "commit-tree", tree, "-p", base, "-p", head, "-m", "merge")
    git("checkout", "--detach", checkout)
    assert ci_test_scope.verified_macos_merge(base, head, head if case == "wrong-checkout" else checkout) == (
        case in {"archive", "quota"}
    )


@pytest.mark.parametrize("scenario", ["clear", "stale", "legacy-check", "unknown-protection", "ruleset-check", "api-error"])
def test_macos_comparison_checks_the_current_base_and_required_shards(monkeypatch, scenario):
    base = "a" * 40
    required_shard = "tests / tests (python 3.12, shard 3/4)"
    branch = {"commit": {"sha": base}, "protected": False}
    rules = [[]]
    if scenario == "stale":
        branch["commit"]["sha"] = "b" * 40
    elif scenario == "legacy-check":
        branch.update(protected=True, protection={"required_status_checks": {"checks": [{"context": required_shard}]}})
    elif scenario == "unknown-protection":
        branch.update(protected=True, protection={})
    elif scenario == "ruleset-check":
        rules.append([{"type": "required_status_checks",
                       "parameters": {"required_status_checks": [{"context": required_shard}]}}])

    def gh(args):
        if args[-1].endswith("/branches/master"):
            return json.dumps(branch).encode()
        assert args[2:4] == ["--paginate", "--slurp"]
        if scenario == "api-error":
            raise subprocess.CalledProcessError(1, args)
        return json.dumps(rules).encode()

    monkeypatch.setattr(ci_test_scope, "verified_macos_merge", lambda *_: True)
    monkeypatch.setattr(subprocess, "check_output", gh)
    assert ci_test_scope.eligible_macos_comparison(base, "b" * 40, "c" * 40) == (scenario == "clear")


ADAPTER = b"dashboard/quotas/codex.py"
PANE_FIXTURE = b"tests/fixtures/pane-frames/dsh-running-80/case.json"
PANE_FRAGMENT = b"changelog.d/000200-pane-replay.md"


def record(path, status=b"M", old=b"100644", new=b"100644"):
    return b":" + old + b" " + new + b" 0000000 abcd123 " + status + b"\0" + path + b"\0"


ADDED_FRAGMENT = record(PANE_FRAGMENT, b"A", b"000000")


@pytest.mark.parametrize(("diff", "scope"), [
    (record(b"README.md"), "docs"),
    (record(b"changelog.d/000001-note.md", b"A", b"000000"), "docs"),
    (record(ADAPTER) + record(b"README.md"), "quota"),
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
    (record(b"skills/setup/SKILL.md"), "all"),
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


def test_failed_diff_uses_full_scope(monkeypatch):
    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(128, "git diff")

    monkeypatch.setattr(ci_test_scope.subprocess, "run", failed)
    assert ci_test_scope.pull_request_scope("a" * 40, "b" * 40)[0] == "all"


@pytest.mark.parametrize(("scope", "consumer_test"), [
    ("quota", "tests/test_dashboard_quota_http.py"),
    ("mail", "tests/test_fresh_install_payload.py"),
    ("dashboard", "tests/test_resume_tools_change.py"),
    ("mcp", "tests/test_child_mcp_config.py"),
    ("mcp", "integrations/chatgpt_mcp/tests/test_chatgpt_gateway_message_e2e.py"),
    ("hooks", "tests/test_gemini_interactive.py"),
    ("provider", "tests/test_dashboard_tmux_reuse.py"),
    ("installer", "tests/test_runtime_defaults.py"),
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


@pytest.mark.parametrize("case", ["exact", "fragment", "mixed", "stale-base", "wrong-tree",
                                  "wrong-checkout", "not-merge", "missing-test", "invalid-id"])
def test_verified_pane_merge_only_accepts_current_exact_fixture_tree(
        tmp_path, tmp_path_factory, monkeypatch, case):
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
    fixture = PANE_FIXTURE.decode()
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
    assert ci_test_scope.verified_pane_merge(base, head, checkout) == (case in {"exact", "fragment"})
