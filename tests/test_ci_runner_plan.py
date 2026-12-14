from pathlib import Path
import subprocess
import sys

import pytest

from scripts import ci_runner_plan, ci_shard_files, ci_test_scope


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/tests.yml"
FULL = dict.fromkeys(("DOCS", "PANE", "MACOS", "WINDOWS", "SECRET", "WATCHER", "PORTABLE", "BROWSER"), "success")
SHADOW = {**FULL, "PORTABLE": "skipped"}
PANE = {**dict.fromkeys(FULL, "skipped"), "DOCS": "success", "PANE": "success"}
DOCS = {**PANE, "PANE": "skipped"}


def job(name, *passed_steps, attempt=1, conclusion="success"):
    return {"id": 1, "name": name, "run_attempt": attempt, "conclusion": conclusion,
            "steps": [{"name": step, "conclusion": "success"} for step in passed_steps]}


def pane_job(version):
    return job(f"pane frame replay (Ubuntu, Python {version})", ci_runner_plan.PANE_TEST_STEP)


def mac_job(version, *, split=True):
    steps = [ci_runner_plan.MACOS_TEST_STEP, ci_runner_plan.MACOS_BUILD_STEP]
    if split and version == "3.12":
        steps.append(ci_runner_plan.SPLIT_EVIDENCE_STEP)
    return job(f"tests (python {version})", *steps)


def mac_shards(*, split=True):
    return [job(f"tests (python 3.12, shard {i}/4)",
                ci_runner_plan.MACOS_TEST_STEP,
                *([ci_runner_plan.MACOS_BUILD_STEP] if i == 1 else []),
                *([ci_runner_plan.SPLIT_EVIDENCE_STEP] if split else []))
            for i in range(1, 5)]


def full_jobs(versions):
    return [*auxiliary_jobs(), *portable_jobs(),
            *(pane_job(version) for version in versions),
            *mac_shards(), *(job(f"tests (python {version}, shard {shard}/2)",
                                ci_runner_plan.MACOS_TEST_STEP,
                                *([ci_runner_plan.MACOS_BUILD_STEP] if shard == 1 else []))
                             for version in versions if version != "3.12" for shard in (1, 2))]


def portable_jobs(*, split=True):
    return [job(ci_runner_plan.portable_job_name(shard), ci_runner_plan.PORTABLE_TEST_STEP,
                *([ci_runner_plan.SPLIT_EVIDENCE_STEP] if split else []))
            for shard in range(1, ci_runner_plan.UBUNTU_SHARDS + 1)]


def auxiliary_jobs():
    return [*(job(name) for name in ci_runner_plan.AUXILIARY_JOBS),
            job(ci_runner_plan.BROWSER_JOB, ci_runner_plan.BROWSER_TEST_STEP)]


@pytest.mark.parametrize(("event", "versions"), [
    ("pull_request", ("3.12",)),
    ("push", ("3.12",)),
    ("schedule", ("3.11", "3.12", "3.14")),
    ("workflow_dispatch", ("3.11", "3.12", "3.14")),
])
def test_each_expected_python_shard_must_have_run(event, versions):
    jobs = full_jobs(versions)
    ci_runner_plan.verify("all", "false", event, False, FULL, jobs)
    for index in range(len(jobs)):
        with pytest.raises(ValueError, match="Required shard"):
            ci_runner_plan.verify("all", "false", event, False, FULL, jobs[:index] + jobs[index + 1:])


@pytest.mark.parametrize("lane", list(FULL))
def test_full_gate_fails_if_a_required_lane_was_skipped(lane):
    with pytest.raises(ValueError, match="Expected lane results"):
        ci_runner_plan.verify("all", "false", "pull_request", False, {**FULL, lane: "skipped"},
                              [*auxiliary_jobs(), pane_job("3.12"), *mac_shards(), *portable_jobs()])


def test_browser_job_must_pass_the_reader_test_step():
    jobs = full_jobs(("3.12",))
    target = next(entry for entry in jobs if entry["name"] == ci_runner_plan.BROWSER_JOB)
    target["steps"] = []
    with pytest.raises(ValueError, match=ci_runner_plan.BROWSER_TEST_STEP):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL, jobs)


def test_successful_python312_jobs_must_upload_case_evidence():
    with pytest.raises(ValueError, match=ci_runner_plan.SPLIT_EVIDENCE_STEP):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL,
                              [*auxiliary_jobs(), pane_job("3.12"), *mac_shards(split=False), *portable_jobs()])
    with pytest.raises(ValueError, match=ci_runner_plan.SPLIT_EVIDENCE_STEP):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL,
                              [*auxiliary_jobs(), pane_job("3.12"), *mac_shards(),
                               *portable_jobs(split=False)])


def test_shadow_still_requires_the_full_macos_step_and_build():
    jobs = [*auxiliary_jobs(), pane_job("3.12"), job("tests (python 3.12)", ci_runner_plan.MACOS_TEST_STEP)]
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("quota", "true", "pull_request", True, SHADOW, jobs)
    with pytest.raises(ValueError, match="requires shadow=true"):
        ci_runner_plan.verify("quota", "false", "pull_request", True, SHADOW, jobs)


def test_installer_shadow_gate_does_not_require_the_split():
    ci_runner_plan.verify("installer", "true", "pull_request", True, SHADOW,
                          [*auxiliary_jobs(), pane_job("3.12"), mac_job("3.12", split=False)])


def test_only_an_eligible_pane_pr_can_use_the_pane_plan():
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


def test_docs_pr_requires_publication_and_skips_test_lanes():
    docs_job = job(ci_runner_plan.DOCS_JOB, ci_runner_plan.PUBLICATION_STEP)
    skipped_jobs = [job(entry["name"], conclusion="skipped") for entry in full_jobs(("3.12",))]
    ci_runner_plan.verify("docs", "false", "pull_request", False, DOCS, [docs_job, *skipped_jobs])
    with pytest.raises(ValueError, match="unavailable"):
        ci_runner_plan.verify("docs", "false", "push", False, DOCS, [docs_job])
    with pytest.raises(ValueError, match="requires shadow=false"):
        ci_runner_plan.verify("docs", "true", "pull_request", False, DOCS, [docs_job])
    with pytest.raises(ValueError, match=ci_runner_plan.PUBLICATION_STEP):
        ci_runner_plan.verify("docs", "false", "pull_request", False, DOCS, [job(ci_runner_plan.DOCS_JOB)])
    with pytest.raises(ValueError, match="Expected lane results"):
        ci_runner_plan.verify("docs", "false", "pull_request", False, {**DOCS, "BROWSER": "success"}, [docs_job])
    with pytest.raises(ValueError, match="Unexpected compatibility jobs") as error:
        ci_runner_plan.verify("docs", "false", "pull_request", False, DOCS,
                              [docs_job, job(ci_runner_plan.BROWSER_JOB)])
    assert ci_runner_plan.BROWSER_JOB in str(error.value)


def test_pane_publication_uses_full_history_and_the_release_and_identifier_checks():
    workflow = WORKFLOW.read_text()
    docs = workflow.split("  docs:\n", 1)[1].split("  secret-service-linux:\n", 1)[0]
    assert "fetch-depth: 0" in docs
    publication = docs.split(f"      - name: {ci_runner_plan.PUBLICATION_STEP}\n", 1)[1]
    assert "if: steps.scope.outputs.scope == 'docs' || steps.scope.outputs.scope == 'pane'" in publication
    assert "tests/test_no_personal_identifiers.py" in publication
    assert "tests/test_docs_consistency.py" in publication
    assert "tests/test_doc_anchor_links.py" in publication
    assert "tests/test_changelog_release.py" in publication
    assert "tests/test_install_examples.py" in publication
    assert "tests/test_delegate_harness.py" in publication


def test_older_success_cannot_hide_a_failed_rerun():
    failure = job("tests (python 3.12, shard 3/4)", attempt=2, conclusion="failure")
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL,
                              [*auxiliary_jobs(), failure, pane_job("3.12"), *mac_shards(), *portable_jobs()])


@pytest.mark.parametrize(("scope", "version", "split"), [
    ("all", "3.12", True),
    ("all", "3.11", False),
    ("all", "3.14", False),
    ("installer", "3.12", False),
])
def test_only_python312_full_scope_uses_linux_split_ledger(scope, version, split):
    workflow = WORKFLOW.read_text()
    macos = workflow.split("  tests:\n", 1)[1].split("  test-plan:\n", 1)[0]
    full = macos.split("      - name: Run full tests\n", 1)[1].split("        run: |\n", 1)[1]
    script = "\n".join(line[10:] for line in full.split("      - name:", 1)[0].splitlines())
    stub = (
        'python() { printf "%s\\n" tests/test_pane.py; }\n'
        'python3() { if [[ "$1 $2 $3" == "-m scripts.ci_shard_files --ignore" ]]; then [[ "$4" == 2 && "$5" == "$EXPECTED_TOTAL" ]] || return 91; printf "%s\\n" tests/test_other.py; return; fi; printf "%s\\n" "$@"; }\n'
        'TEST_SCOPE="$1" PYTHON_VERSION="$2" MACOS_SHARD="$([[ "$1" == all ]] && echo 2 || echo 0)" EXPECTED_TOTAL="$([[ "$2" == 3.12 ]] && echo 4 || echo 2)" RUNNER_TEMP=/tmp/ci-plan-test\n'
    )
    arguments = subprocess.check_output(["bash", "-c", stub + script, "full", scope, version], text=True)
    assert ("--ci-linux-lane=macos\n" in arguments) == split
    assert ("--ignore=tests/test_other.py\n" in arguments) == (scope == "all")
    assert "--ignore=tests/test_pane.py\n" in arguments
    assert all(path + "\n" in arguments for path in ("tests/", "integrations/", "packages/agentstack_mail/tests/"))


@pytest.mark.parametrize(("scope", "eligible", "verified_docs", "expected"), [
    ("pane", "true", 0, "pane:false"),
    ("pane", "false", 0, "all:false"),
    ("quota", "true", 0, "quota:true"),
    ("docs", "false", 0, "docs:false"),
    ("docs", "false", 1, "all:false"),
    ("unknown", "true", 0, "all:false"),
])
def test_workflow_scope_outputs_follow_the_policy(scope, eligible, verified_docs, expected):
    workflow = WORKFLOW.read_text()
    body = workflow.split("          case \"$scope\" in\n", 1)[1].split('          echo "scope=', 1)[0]
    actual = subprocess.check_output(
        ["bash", "-c", 'scope="$1"\nPANE_ELIGIBLE="$2"\nDOCS_STATUS="$3"\n'
         'python3() { [[ "$2" == "--verify-docs-merge" ]] || return 2; return "$DOCS_STATUS"; }\n'
         'case "$scope" in\n' + body + 'printf "%s:%s" "$scope" "$shadow"',
         "classify", scope, eligible, str(verified_docs)], text=True,
    )
    assert actual == expected


def test_docs_workflow_skips_macos_and_reader_and_keeps_the_required_check():
    workflow = WORKFLOW.read_text()
    for name in ("secret-service-linux", "pane-frame-replay", "portable-startup",
                 "watcher-linux", "mobile-reader-browser", "tests"):
        definition = workflow.split(f"\n  {name}:\n", 1)[1].split("\n    steps:", 1)[0]
        assert "needs.docs.outputs.scope != 'docs'" in definition
    gate = workflow.split("\n  test-plan:\n", 1)[1]
    assert "github.event.pull_request.draft && 'draft - tests deferred' || 'selected tests passed'" in gate
    assert "always() && !github.event.pull_request.draft" in gate
    assert "if: env.SCOPE == 'docs'" in gate
    assert gate.index("--verify-docs-merge") < gate.index("scripts.ci_runner_plan")


def test_pane_cases_are_disjoint_from_the_macos_shards():
    workflow = WORKFLOW.read_text()
    pane = workflow.split("  pane-frame-replay:\n", 1)[1].split("  portable-startup:\n", 1)[0]
    macos = workflow.split("  tests:\n", 1)[1].split("  test-plan:\n", 1)[0]
    assert "runs-on: ubuntu-latest" in pane
    assert "runs-on: macos-26\n" in macos
    for platform in (pane, macos):
        assert "scripts.ci_test_scope --pane-replay-tests" in platform
        assert "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'" in platform
        if platform == pane:
            assert '\'["3.11", "3.12", "3.14"]\' || \'["3.12"]\'' in platform
    assert 'pytest -q "${test_paths[@]}"' in pane
    assert 'replay_args+=("--ignore=$file")' in macos
    assert '${replay_args[@]}' in macos
    pane_paths = set(ci_test_scope.PANE_REPLAY_TESTS)
    for scope in ci_test_scope.MACOS_TESTS:
        assert pane_paths.isdisjoint(ci_test_scope.selected_paths(scope, ROOT))


def test_master_pane_selection_requires_opt_in_and_exact_merge_evidence():
    workflow = WORKFLOW.read_text()
    eligibility = workflow.split("  PANE_ELIGIBLE:", 1)[1].split("\njobs:", 1)[0]
    assert "github.event_name == 'pull_request'" in eligibility
    assert "github.event.pull_request.head.repo.full_name == github.repository" in eligibility
    assert "github.event.pull_request.base.ref == 'master' && vars.ORRERY_CI_PANE_SELECTED == 'on'" in eligibility
    guard = '--verify-pane-merge "$PR_BASE" "$PR_HEAD" "$GITHUB_SHA"'
    assert workflow.count(guard) == 2
    classify = workflow.split("      - name: Classify pull request changes", 1)[1].split("      - uses:", 1)[0]
    assert guard + " || scope=all" in classify
    gate = workflow.split("  test-plan:", 1)[1]
    assert "fetch-depth: 0" in gate
    assert "if: env.SCOPE == 'pane'" in gate
    assert gate.index(guard) < gate.index("Verify the selected jobs ran and passed")


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize("version", ["3.11", "3.12", "3.14"])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped"])
def test_daily_manual_compatibility_cannot_pass_if_one_version_fails(event, version, conclusion):
    jobs = full_jobs(ci_runner_plan.FULL_PYTHONS)
    failed = next(j for j in jobs if j["name"] == (f"tests (python {version}, shard 2/2)" if version != "3.12" else "tests (python 3.12, shard 4/4)"))
    failed["conclusion"] = conclusion
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("all", "false", event, False, FULL, jobs)


def test_unknown_event_does_not_get_reduced_coverage():
    with pytest.raises(ValueError, match="Unknown CI event"):
        ci_runner_plan.verify("all", "false", "unexpected", False, FULL, [])


def test_daily_and_manual_full_compatibility_remain_scheduled():
    workflow = WORKFLOW.read_text()
    assert "cron: '17 18 * * *'" in workflow
    assert "workflow_dispatch:" in workflow
    assert workflow.count("(github.event_name == 'schedule' || github.event_name == 'workflow_dispatch')") == 2


@pytest.mark.parametrize("name", ci_runner_plan.AUXILIARY_JOBS)
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped"])
def test_auxiliary_lane_requires_actual_successful_job_record(name, conclusion):
    jobs = [*auxiliary_jobs(), pane_job("3.12"), *mac_shards(), *portable_jobs(),
            job(name, attempt=2, conclusion=conclusion)]
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL, jobs)


@pytest.mark.parametrize("extra", [
    "tests (python 3.11)", "tests (python 3.14)",
    "pane frame replay (Ubuntu, Python 3.11)", "pane frame replay (Ubuntu, Python 3.14)",
])
@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_pr_rejects_unexpected_compatibility_jobs_but_accepts_skipped(extra, conclusion):
    jobs = [*auxiliary_jobs(), pane_job("3.12"), *mac_shards(), *portable_jobs()]
    ci_runner_plan.verify("all", "false", "pull_request", False, FULL,
                          [*jobs, job(extra, conclusion="skipped")])
    with pytest.raises(ValueError, match="Unexpected compatibility jobs"):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL,
                              [*jobs, job(extra, conclusion=conclusion)])


def test_macos_matrix_keeps_shadow_and_compatibility_and_shards_full_scope():
    import json
    import re
    workflow = WORKFLOW.read_text()
    macos = workflow.split("  tests:\n", 1)[1].split("  test-plan:\n", 1)[0]
    matrix = next(line for line in macos.splitlines() if "include:" in line)
    daily, full, shadow = [json.loads(value) for value in re.findall(r"'(\[.*?\])'", matrix)]
    assert [(v["python-version"], v["shard"]) for v in full] == [("3.12", i) for i in range(1, 5)]
    assert daily == [{"python-version": v, "shard": i} for v in ("3.11", "3.14") for i in (1, 2)] + full
    assert "max-parallel: 5" in macos
    assert shadow == [{"python-version": "3.12", "shard": 0}]
    assert 'scripts.ci_shard_files --ignore "$MACOS_SHARD" "$shard_total"' in macos
    assert 'scripts.ci_linux_test_plan verify-sharded' in workflow
    assert "matrix.shard == 0 || matrix.shard == 1" in macos


def test_first_shard_requires_build_but_other_shards_do_not():
    jobs = full_jobs(("3.12",))
    first = next(j for j in jobs if j["name"] == "tests (python 3.12, shard 1/4)")
    first["steps"] = [s for s in first["steps"] if s["name"] != ci_runner_plan.MACOS_BUILD_STEP]
    with pytest.raises(ValueError, match=ci_runner_plan.MACOS_BUILD_STEP):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL, jobs)


@pytest.mark.parametrize("shard", (1, 2))
@pytest.mark.parametrize("conclusion", ("failure", "cancelled", "skipped"))
def test_ubuntu_shard_latest_attempt_must_pass(shard, conclusion):
    jobs = full_jobs(("3.12",))
    jobs.append(job(ci_runner_plan.portable_job_name(shard), attempt=2, conclusion=conclusion))
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL, jobs)


@pytest.mark.parametrize("extra", ("portable full cases (Ubuntu, Python 3.12)",
                                    "portable full cases (Ubuntu, Python 3.12, shard 3/2)"))
def test_full_gate_rejects_unplanned_ubuntu_jobs(extra):
    jobs = full_jobs(("3.12",))
    with pytest.raises(ValueError, match="Unexpected compatibility jobs"):
        ci_runner_plan.verify("all", "false", "pull_request", False, FULL, [*jobs, job(extra)])


def test_ubuntu_matrix_keeps_full_scope_and_distinct_evidence():
    import yaml
    workflow = yaml.safe_load(WORKFLOW.read_text())
    lane = workflow["jobs"]["portable-full-linux"]
    assert lane["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}
    assert lane["if"] == "${{ !cancelled() && !github.event.pull_request.draft && needs.docs.outputs.scope == 'all' }}"
    steps = {s["name"]: s for s in lane["steps"] if "name" in s}
    run = steps[ci_runner_plan.PORTABLE_TEST_STEP]["run"]
    assert '--dist loadfile' in run and '-n 3' in run
    assert 'ci_linux_test_plan files "$UBUNTU_SHARD"' in run
    assert '--ci-ubuntu-shard="$UBUNTU_SHARD"' in run
    assert 'ubuntu-$UBUNTU_SHARD.json' in run
    evidence = steps[ci_runner_plan.SPLIT_EVIDENCE_STEP]["with"]
    assert evidence["name"] == "linux-split-evidence-ubuntu-${{ matrix.shard }}"
    assert evidence["path"] == "${{ runner.temp }}/ubuntu-${{ matrix.shard }}.json"
    assert evidence["if-no-files-found"] == "error"
    assert steps["Upload advisory Ubuntu phase timings"]["with"]["name"] == "ubuntu-full-timing-${{ matrix.shard }}"


@pytest.mark.parametrize("version", ("3.11", "3.14"))
def test_compatibility_first_shard_must_build_and_second_must_run(version):
    jobs = full_jobs(ci_runner_plan.FULL_PYTHONS)
    first = next(j for j in jobs if j["name"] == f"tests (python {version}, shard 1/2)")
    first["steps"] = [s for s in first["steps"] if s["name"] != ci_runner_plan.MACOS_BUILD_STEP]
    with pytest.raises(ValueError, match=ci_runner_plan.MACOS_BUILD_STEP):
        ci_runner_plan.verify("all", "false", "schedule", False, FULL, jobs)


@pytest.mark.parametrize("version", ("3.11", "3.14"))
def test_compatibility_old_unsplit_success_cannot_substitute_for_missing_shard(version):
    jobs = full_jobs(ci_runner_plan.FULL_PYTHONS)
    jobs = [j for j in jobs if j["name"] != f"tests (python {version}, shard 2/2)"]
    jobs.append(mac_job(version))
    with pytest.raises(ValueError, match="Required shard"):
        ci_runner_plan.verify("all", "false", "workflow_dispatch", False, FULL, jobs)


@pytest.mark.parametrize("scope,version,shard", [
    ("all", "3.11", "0"), ("all", "3.14", "3"),
    ("all", "3.12", "5"), ("all", "3.13", "1"),
    ("docs", "3.12", "1"), ("installer", "3.14", "0"),
])
def test_full_step_rejects_invalid_version_or_shard_before_pytest(scope, version, shard):
    workflow = WORKFLOW.read_text()
    macos = workflow.split("  tests:\n", 1)[1].split("  test-plan:\n", 1)[0]
    full = macos.split("      - name: Run full tests\n", 1)[1].split("        run: |\n", 1)[1]
    script = "\n".join(line[10:] for line in full.split("      - name:", 1)[0].splitlines())
    stub = (
        'python() { printf "%s\\n" tests/test_pane.py; }\n'
        'python3() { echo UNEXPECTED_PYTHON3; }\n'
        'TEST_SCOPE="$1" PYTHON_VERSION="$2" MACOS_SHARD="$3" RUNNER_TEMP=/tmp/ci-plan-test\n'
    )
    result = subprocess.run(["bash", "-c", stub + script, "full", scope, version, shard],
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert "Invalid macOS" in result.stderr
    assert "UNEXPECTED_PYTHON3" not in result.stdout


def test_compatibility_two_shards_are_disjoint_and_complete():
    full = set(ci_shard_files.discover_test_files(ROOT))
    first, second = (set(ci_shard_files.select_shard(i, 2, ROOT)) for i in (1, 2))
    assert first and second
    assert first.isdisjoint(second)
    assert first | second == full
    for i, selected in ((1, first), (2, second)):
        ignored = subprocess.check_output(
            [sys.executable, "-m", "scripts.ci_shard_files", "--ignore", str(i), "2"],
            cwd=ROOT, text=True,
        )
        assert set(ignored.splitlines()) == full - selected
