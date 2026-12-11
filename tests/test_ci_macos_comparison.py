from pathlib import Path
from types import SimpleNamespace
import json
import subprocess

import pytest
import yaml

from scripts import ci_linux_test_plan, ci_macos_comparison, ci_shard_files


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml"


@pytest.fixture
def artifacts(tmp_path, monkeypatch):
    split, candidate, shared = (tmp_path / name for name in ("split", "candidate", "shared"))
    for path in (split, candidate / "ledger", candidate / "timing", shared):
        path.mkdir(parents=True)
    macos = {"tests/test_1.py::test_protected"}
    portable = [f"tests/test_portable_{number}.py::test_case" for number in (1, 2)]
    monkeypatch.setattr(ci_linux_test_plan, "MACOS_CASES", macos)
    monkeypatch.setattr(ci_linux_test_plan, "ubuntu_cases", lambda: set(portable))
    monkeypatch.setattr(ci_linux_test_plan, "ubuntu_shard_files", lambda i: [portable[i - 1].split("::")[0]])
    monkeypatch.setattr(ci_shard_files, "select_shard", lambda i, total: [f"tests/test_{i}.py"])
    for shard in range(1, 5):
        outcomes = [[f"tests/test_{shard}.py::test_{outcome}", outcome]
                    for outcome in ("passed", "skipped", "xfailed", "xpassed")]
        assigned = [[case, "passed"] for case in macos if case.startswith(f"tests/test_{shard}.py::")]
        for directory in (split, candidate):
            (directory / f"outcomes-{shard}.json").write_text(json.dumps(outcomes))
        (candidate / f"status-{shard}.txt").write_text("0\n")
        (candidate / "ledger" / f"macos-{shard}.json").write_text(json.dumps(assigned))
        (candidate / "timing" / f"macos-timing-{shard}.json").write_text("[]")
    for shard, case in enumerate(portable, start=1):
        (shared / f"ubuntu-{shard}.json").write_text(json.dumps([[case, "passed"]]))
    return split, candidate, shared


def test_both_layouts_must_prove_identical_results(artifacts):
    assert ci_macos_comparison.verify_comparison(*artifacts) == 16


@pytest.mark.parametrize("problem,error", [
    ("split-missing", "missing or unexpected evidence"),
    ("candidate-missing", "missing or unexpected evidence"),
    ("status-missing", "missing or unexpected evidence"),
    ("failed-shard", "shard 3 failed"),
    ("case-missing", "missing 1"),
    ("case-repeated", "repeated case outcomes"),
    ("case-new-skip", "changed outcomes 1"),
    ("case-failed", "Malformed test evidence"),
    ("wrong-shard", "outside its assignment"),
    ("ubuntu-case", "outside its assignment"),
    ("missing-ledger", "missing or unexpected evidence"),
    ("macos-protected-skip", "did not pass"),
    ("ubuntu-ledger", "ubuntu-1.json"),
])
def test_comparison_rejects_incomplete_or_different_evidence(artifacts, problem, error):
    split, candidate, shared = artifacts
    outcomes = candidate / "outcomes-3.json"
    ledger = candidate / "ledger" / "macos-1.json"
    records = json.loads(outcomes.read_text())
    if problem == "split-missing":
        (split / outcomes.name).unlink()
    elif problem == "candidate-missing":
        outcomes.unlink()
    elif problem == "status-missing":
        (candidate / "status-3.txt").unlink()
    elif problem == "failed-shard":
        (candidate / "status-3.txt").write_text("1\n")
    elif problem == "case-missing":
        outcomes.write_text(json.dumps(records[1:]))
    elif problem == "case-repeated":
        outcomes.write_text(json.dumps(records + records[:1]))
    elif problem == "case-new-skip":
        records[0][1] = "skipped"
        outcomes.write_text(json.dumps(records))
    elif problem == "case-failed":
        records[0][1] = "failed"
        outcomes.write_text(json.dumps(records))
    elif problem == "wrong-shard":
        records[0][0] = "tests/test_2.py::test_wrong_shard"
        outcomes.write_text(json.dumps(records))
    elif problem == "ubuntu-case":
        records[0][0] = "tests/test_portable_1.py::test_case"
        outcomes.write_text(json.dumps(records))
    elif problem == "missing-ledger":
        ledger.unlink()
    elif problem == "macos-protected-skip":
        ledger.write_text(json.dumps([["tests/test_1.py::test_protected", "skipped"]]))
    else:
        (shared / "ubuntu-1.json").unlink()
    with pytest.raises((OSError, ValueError), match=error):
        ci_macos_comparison.verify_comparison(*artifacts)


def test_comparison_records_pytest_outcomes_without_raw_parameters(tmp_path):
    ledger = tmp_path / "ledger.json"
    outcomes = tmp_path / "outcomes.json"
    recorder = ci_linux_test_plan.CaseEvidence(ledger, "macos", outcomes_path=outcomes)
    for case, status, phase, xfail in (
        ("pass", "passed", "call", False),
        ("skip", "skipped", "setup", False),
        ("xfail", "skipped", "call", True),
        ("xpass", "passed", "call", True),
        ("skip", "passed", "teardown", False),
    ):
        nodeid = f"tests/test_fixture.py::test_{case}[private parameter]"
        report = SimpleNamespace(nodeid=nodeid, outcome=status, when=phase,
                                 passed=status == "passed", skipped=status == "skipped")
        if xfail:
            report.wasxfail = "fixture expected failure"
        recorder.pytest_runtest_logreport(report)
    recorder.pytest_sessionfinish()
    rows = json.loads(outcomes.read_text())
    assert "private parameter" not in outcomes.read_text()
    assert [result for _, result in rows] == ["passed", "skipped", "xfailed", "xpassed"]
    assert json.loads(ledger.read_text()) == []


def workflow_step(job, name):
    return next(step for step in job["steps"] if step.get("name") == name)


@pytest.mark.parametrize("sha_matches, eligible, scope, verification, expected", [
    (True, "true", "all", 0, True),
    (False, "true", "all", 0, False),
    (True, "false", "all", 0, False),
    (True, "true", "quota", 0, False),
    (True, "true", "all", 1, False),
])
def test_workflow_opts_in_only_for_the_verified_requested_merge(
        tmp_path, sha_matches, eligible, scope, verification, expected):
    workflow = yaml.safe_load(WORKFLOW.read_text())
    eligibility = workflow["env"]["MACOS_COMPARISON_ELIGIBLE"]
    assert "github.event_name == 'pull_request'" in eligibility
    assert "github.event.pull_request.head.repo.full_name == github.repository" in eligibility
    assert "github.event.pull_request.base.ref == 'master'" in eligibility
    step = workflow_step(workflow["jobs"]["docs"], "Plan the macOS shard comparison")
    output = tmp_path / "output"
    log = tmp_path / "verification"
    script = 'python3() { printf "%s\\n" "$*" > "$VERIFY_LOG"; return "$VERIFY_EXIT"; }\n' + step["run"]
    subprocess.run(["/bin/bash", "-c", script], check=True, env={
        "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GITHUB_SHA": "a" * 40, "MACOS_COMPARISON_SHA": "a" * 40 if sha_matches else "",
        "MACOS_COMPARISON_ELIGIBLE": eligible, "TEST_SCOPE": scope, "PR_BASE": "b" * 40, "PR_HEAD": "c" * 40,
        "VERIFY_LOG": str(log), "VERIFY_EXIT": str(verification),
    })
    assert output.read_text() == f"comparison={str(expected).lower()}\n"
    assert log.exists() == (sha_matches and eligible == "true" and scope == "all")


@pytest.mark.parametrize("failed_shard", [0, 2])
def test_workflow_runs_all_four_shards_even_if_one_fails(tmp_path, failed_shard):
    workflow = yaml.safe_load(WORKFLOW.read_text())
    step = workflow_step(workflow["jobs"]["tests"], "Run full tests")
    stub = r"""
python() { printf '%s\n' tests/test_pane.py; }
python3() {
  if [[ "$*" == "-m scripts.ci_shard_files --ignore $MACOS_SHARD 4" ]]; then
    printf '%s\n' "tests/ignore-$MACOS_SHARD.py"
  elif [[ "$1 $2" == '-m pytest' ]]; then
    printf '%s\n' "$*" >> "$RUNNER_TEMP/calls"
    [[ "$MACOS_SHARD" != "$FAILED_SHARD" ]]
  else
    return 91
  fi
}
"""
    run = subprocess.run(["/bin/bash", "-c", stub + step["run"]], capture_output=True, text=True,
                         env={"RUNNER_TEMP": str(tmp_path), "MACOS_SHARD": "-1", "MACOS_COMPARISON": "true",
                              "MACOS_CONSOLIDATED": "true", "TEST_SCOPE": "all", "PYTHON_VERSION": "3.12",
                              "FAILED_SHARD": str(failed_shard), "PATH": "/usr/bin:/bin"})
    assert run.returncode == bool(failed_shard), run.stderr
    calls = (tmp_path / "calls").read_text().splitlines()
    assert len(calls) == 4
    for shard, command in enumerate(calls, start=1):
        assert f"--ci-macos-shard={shard}" in command
        assert f"--ignore=tests/ignore-{shard}.py" in command
        assert "--ignore=tests/test_pane.py" in command and "--ignore=tests/windows" in command
        assert "-n auto --dist loadfile" in command
        assert all(root in command for root in ("tests/", "integrations/", "packages/agentstack_mail/tests/"))
        assert f"ledger/macos-{shard}.json" in command and f"timing/macos-timing-{shard}.json" in command
        assert f"ci-full-{shard}.xml" in command and f"pytest-{shard}" in command
        assert f"outcomes-{shard}.json" in command
        status = tmp_path / "macos-comparison" / "consolidated" / f"status-{shard}.txt"
        assert status.read_text() == ("1\n" if failed_shard == shard else "0\n")
