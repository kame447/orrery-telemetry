from pathlib import Path
import subprocess

import pytest

from scripts import ci_runner_plan, ci_test_scope


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/tests.yml"
FULL = dict.fromkeys(("DOCS", "PANE", "MACOS", "WINDOWS", "SECRET", "WATCHER"), "success")
PANE = {**dict.fromkeys(FULL, "skipped"), "DOCS": "success", "PANE": "success"}


def job(name, *passed_steps, attempt=1, conclusion="success"):
    return {"id": 1, "name": name, "run_attempt": attempt, "conclusion": conclusion,
            "steps": [{"name": step, "conclusion": "success"} for step in passed_steps]}


def pane_job(version):
    return job(f"pane frame replay (Ubuntu, Python {version})", ci_runner_plan.PANE_TEST_STEP)


def mac_job(version):
    return job(f"tests (python {version})", ci_runner_plan.MACOS_TEST_STEP, ci_runner_plan.MACOS_BUILD_STEP)


@pytest.mark.parametrize(("event", "versions"), [
    ("pull_request", ("3.12",)),
    ("push", ("3.11", "3.12", "3.14")),
    ("schedule", ("3.11", "3.12", "3.14")),
    ("workflow_dispatch", ("3.11", "3.12", "3.14")),
])
def test_each_expected_python_shard_must_have_run(event, versions):
    jobs = [make_job(version) for version in versions for make_job in (pane_job, mac_job)]
    ci_runner_plan.verify("all", "false", event, False, FULL, jobs)
    for index in range(len(jobs)):
        with pytest.raises(ValueError, match="Required shard"):
            ci_runner_plan.verify("all", "false", event, False, FULL, jobs[:index] + jobs[index + 1:])


@pytest.mark.parametrize("lane", list(FULL))
def test_full_gate_fails_if_a_required_lane_was_skipped(lane):
    with pytest.raises(ValueError, match="Expected lane results"):
        ci_runner_plan.verify("all", "false", "pull_request", False, {**FULL, lane: "skipped"},
                              [pane_job("3.12"), mac_job("3.12")])


def test_shadow_still_requires_the_full_macos_step_and_build():
    jobs = [pane_job("3.12"), job("tests (python 3.12)", ci_runner_plan.MACOS_TEST_STEP)]
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("quota", "true", "pull_request", True, FULL, jobs)
    with pytest.raises(ValueError, match="requires shadow=true"):
        ci_runner_plan.verify("quota", "false", "pull_request", True, FULL, jobs)


def test_only_an_eligible_pr_can_skip_the_macos_and_windows_jobs():
    docs_job = job(ci_runner_plan.DOCS_JOB, ci_runner_plan.PUBLICATION_STEP)
    jobs = [pane_job("3.12"), docs_job]
    ci_runner_plan.verify("pane", "false", "pull_request", True, PANE, jobs)
    with pytest.raises(ValueError, match="unavailable"):
        ci_runner_plan.verify("pane", "false", "pull_request", False, PANE, jobs)
    with pytest.raises(ValueError, match="unavailable"):
        ci_runner_plan.verify("pane", "false", "workflow_dispatch", True, PANE, jobs)
    with pytest.raises(ValueError, match="Expected lane results"):
        ci_runner_plan.verify("pane", "false", "pull_request", True, {**PANE, "MACOS": "success"}, jobs)


def test_pane_gate_requires_publication_checks_even_if_the_docs_job_is_green():
    jobs = [pane_job("3.12"), job(ci_runner_plan.DOCS_JOB)]
    with pytest.raises(ValueError, match=ci_runner_plan.PUBLICATION_STEP):
        ci_runner_plan.verify("pane", "false", "pull_request", True, PANE, jobs)


def test_pane_publication_uses_full_history_and_the_release_and_identifier_checks():
    workflow = WORKFLOW.read_text()
    docs = workflow.split("  docs:\n", 1)[1].split("  secret-service-linux:\n", 1)[0]
    assert "fetch-depth: 0" in docs
    publication = docs.split(f"      - name: {ci_runner_plan.PUBLICATION_STEP}\n", 1)[1]
    assert "if: steps.scope.outputs.scope == 'docs' || steps.scope.outputs.scope == 'pane'" in publication
    assert "tests/test_no_personal_identifiers.py" in publication
    assert "tests/test_docs_consistency.py" in publication
    assert "tests/test_changelog_release.py" in publication


def test_older_success_cannot_hide_a_failed_rerun():
    failure = job("tests (python 3.12)", attempt=2, conclusion="failure")
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL,
                              [failure, pane_job("3.12"), mac_job("3.12")])


@pytest.mark.parametrize(("scope", "eligible", "expected"), [
    ("pane", "true", "pane:false"),
    ("pane", "false", "all:false"),
    ("quota", "true", "quota:true"),
    ("docs", "true", "docs:true"),
    ("unknown", "true", "all:false"),
])
def test_workflow_scope_outputs_follow_the_policy(scope, eligible, expected):
    workflow = WORKFLOW.read_text()
    body = workflow.split("          case \"$scope\" in\n", 1)[1].split('          echo "scope=', 1)[0]
    actual = subprocess.check_output(
        ["bash", "-c", 'scope="$1"\nPANE_ELIGIBLE="$2"\ncase "$scope" in\n' + body
         + 'printf "%s:%s" "$scope" "$shadow"', "classify", scope, eligible], text=True,
    )
    assert actual == expected


def test_pane_cases_are_disjoint_from_the_macos_shards():
    workflow = WORKFLOW.read_text()
    pane = workflow.split("  pane-frame-replay:\n", 1)[1].split("  portable-startup:\n", 1)[0]
    macos = workflow.split("  tests:\n", 1)[1].split("  test-plan:\n", 1)[0]
    assert "runs-on: ubuntu-latest" in pane
    assert "runs-on: macos-latest" in macos
    for platform in (pane, macos):
        assert "scripts.ci_test_scope --pane-replay-tests" in platform
        assert "'[\"3.12\"]' || '[\"3.11\", \"3.12\", \"3.14\"]'" in platform
    assert 'pytest -q "${test_paths[@]}"' in pane
    assert 'replay_args+=("--ignore=$file")' in macos
    assert '${replay_args[@]}' in macos
    pane_paths = set(ci_test_scope.PANE_REPLAY_TESTS)
    for scope in ci_test_scope.MACOS_TESTS:
        assert pane_paths.isdisjoint(ci_test_scope.selected_paths(scope, ROOT))
