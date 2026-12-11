"""The candidate comparison uses committed Git data for the exact tested tree."""

import json
import subprocess

import pytest

from _git_fixture import isolate_git_environment
from scripts import ci_test_impact


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    isolate_git_environment(monkeypatch, tmp_path / "git-home")
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
             "-c", "commit.gpgsign=false", *args], text=True, stderr=subprocess.PIPE,
        ).strip()

    def commit(name, content):
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        git("add", "--", name)
        git("commit", "-m", name)
        return git("rev-parse", "HEAD")

    git("init", "-b", "base")
    return repo, git, commit


def test_compares_the_exact_ci_merge_without_reading_worktree(git_repo, monkeypatch, capsys):
    repo, git, commit = git_repo
    fork = commit("initial.txt", "initial")
    git("switch", "-c", "proposal")
    head = commit("proposal.txt", "pr")
    git("switch", "base")
    base = commit("base-only.txt", "unrelated to proposal")
    git("merge", "--no-ff", "--no-edit", head)
    merge = git("rev-parse", "HEAD")
    assert fork != base
    (repo / "proposal.txt").unlink()
    monkeypatch.chdir(repo)

    assert ci_test_impact.main([base, head, merge]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == 1 and result["checkout_sha"] == merge
    assert result["changed_files"] == ["proposal.txt"]
    assert result["mode"] == "all" and result["test_files"] is None
    assert ci_test_impact.plan(base, head, head, repo)["reason_codes"] == ["unverified_checkout"]
    assert ci_test_impact.plan(fork, head, merge, repo)["reason_codes"] == ["unverified_checkout"]
    assert ci_test_impact.plan(fork, head, head, repo)["changed_files"] == ["proposal.txt"]


def test_invalid_revisions_and_unavailable_git_use_full_coverage(tmp_path):
    sha = "a" * 40
    invalid = ci_test_impact.plan("--help", sha, sha, tmp_path)
    unavailable = ci_test_impact.plan(sha, sha, sha, tmp_path / "missing")
    for result in (invalid, unavailable):
        assert result["mode"] == "all"
        assert result["test_files"] is None
    assert invalid["reason_codes"] == ["invalid_revision"]
    assert unavailable["reason_codes"] == ["git_error"]


def test_candidate_files_must_be_nonempty_regular_pytest_files_at_checkout(git_repo):
    repo, git, commit = git_repo
    test = "tests/test_fixture.py"
    checked = commit(test, "def test_fixture(): pass\n")
    (repo / test).unlink()
    assert ci_test_impact.validated_test_files(repo, checked, {test}) == [test]

    empty = commit("tests/test_empty.py", "")
    (repo / "tests/test_link.py").symlink_to("test_fixture.py")
    git("add", "tests/test_link.py")
    git("commit", "-m", "link")
    linked = git("rev-parse", "HEAD")
    for sha, files in [
        (checked, set()),
        (checked, {test, "tests/test_missing.py"}),
        (checked, {"tests/../tests/test_fixture.py"}),
        (empty, {"tests/test_empty.py"}),
        (linked, {"tests/test_link.py"}),
    ]:
        with pytest.raises(ci_test_impact.FullCoverage, match="missing_test"):
            ci_test_impact.validated_test_files(repo, sha, files)


def test_dependency_review_rejects_an_indirect_loader_in_an_omitted_test(git_repo, monkeypatch, tmp_path):
    repo, _, commit = git_repo
    terminal = "tests/test_terminal_state.py"
    before = "def test_codex_accepts_wrapped_task_name_with_percentage_left():\n    assert 'before'\n"
    review = json.loads(ci_test_impact._REVIEW_RECORD.read_text())
    review["revision"] = commit(terminal, before)
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(review))
    monkeypatch.setattr(ci_test_impact, "_REVIEW_RECORD", review_path)
    base = commit("tests/test_unknown_reader.py", "from runpy import run_path\n"
                  "def test_reader(): run_path('tests/test_' + 'terminal_state.py')\n")
    head = commit(terminal, before.replace("'before'", "'after'"))
    plan = ci_test_impact.plan(base, head, head, repo)
    assert plan["mode"] == "all" and plan["test_files"] is None
    assert plan["reason_codes"] == ["dynamic_dependency"]


@pytest.mark.parametrize("case", ["missing", "malformed", "unknown-version", "invalid-paths"])
def test_unavailable_review_record_is_distinct_from_an_observed_full_plan(
    git_repo, monkeypatch, tmp_path, case,
):
    repo, _, commit = git_repo
    workflow = ".github/workflows/tests.yml"
    terminal = "tests/test_terminal_state.py"
    before = "def test_codex_accepts_wrapped_task_name_with_percentage_left():\n    assert 'before'\n"
    commit(workflow, "name: before\n")
    base = commit(terminal, before)
    head = commit(terminal, before.replace("'before'", "'after'"))
    review = json.loads(ci_test_impact._REVIEW_RECORD.read_text())
    review["revision"] = base
    review_path = tmp_path / "review.json"
    if case == "malformed":
        review_path.write_text("{")
    elif case == "unknown-version":
        review["schema_version"] = 999
        review_path.write_text(json.dumps(review))
    elif case == "invalid-paths":
        review["groups"]["pane"]["dependencies"] = ["../another-checkout"]
        review_path.write_text(json.dumps(review))
    monkeypatch.setattr(ci_test_impact, "_REVIEW_RECORD", review_path)

    failed = ci_test_impact.plan(base, head, head, repo)
    assert failed["mode"] == "all" and failed["test_files"] is None
    assert failed["reason_codes"] == ["unavailable_review_record"]
    assert set(failed["reason_codes"]) <= ci_test_impact.UNCOMPARABLE_REASON_CODES

    protected_head = commit(workflow, "name: after\n")
    protected = ci_test_impact.plan(base, protected_head, protected_head, repo)
    assert protected["mode"] == "all" and protected["test_files"] is None
    assert protected["reason_codes"] == ["protected_path"]
    assert set(protected["reason_codes"]) <= ci_test_impact.REASON_CODES
    assert not ci_test_impact.UNCOMPARABLE_REASON_CODES.intersection(protected["reason_codes"])
