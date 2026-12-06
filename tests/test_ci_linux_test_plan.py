import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import ci_linux_test_plan as plan


REQUIRED_MACOS_CASES = {
    "tests/test_install_mail_update.py::test_update_back_to_the_previous_candidate_reuses_its_render",
    "tests/test_install_mail_update.py::test_reinstalling_the_same_build_with_mail_stopped_reuses_its_render",
}


@pytest.fixture
def evidence(tmp_path):
    def verify(macos, ubuntu):
        for lane, cases in (("macos", macos), ("ubuntu", ubuntu)):
            records = [[case, "passed"] if isinstance(case, str) else case for case in cases]
            (tmp_path / f"{lane}.json").write_text(json.dumps(records), encoding="utf-8")
        return plan.main(["verify", str(tmp_path)])

    return verify


def test_verified_split_accepts_exactly_the_measured_batch(evidence):
    ubuntu = plan.ubuntu_cases()
    assert len(ubuntu) == 2354
    assert sum(case.startswith("tests/test_install_mail_update.py::") for case in ubuntu) == 48
    assert plan.MACOS_CASES == REQUIRED_MACOS_CASES
    assert plan.MACOS_CASES.isdisjoint(ubuntu)
    assert evidence(plan.MACOS_CASES, ubuntu) == 0


@pytest.mark.parametrize("protected", sorted(REQUIRED_MACOS_CASES))
def test_gate_rejects_missing_macos_filesystem_rehearsal(evidence, protected, capsys):
    assert evidence(plan.MACOS_CASES - {protected}, plan.ubuntu_cases()) == 1
    assert f"macos: missing 1 ['{protected}']" in capsys.readouterr().err


def test_gate_rejects_cases_omitted_on_both_platforms(evidence, capsys):
    ubuntu = plan.ubuntu_cases()
    case = next(key for key in sorted(ubuntu) if key.startswith("tests/test_install_mail_update.py::"))
    assert evidence(plan.MACOS_CASES, ubuntu - {case}) == 1
    assert f"ubuntu: missing 1 ['{case}']" in capsys.readouterr().err
    assert evidence([], []) == 1
    assert "macos: missing 2" in capsys.readouterr().err


def test_gate_rejects_cross_platform_duplicate(evidence, capsys):
    ubuntu = plan.ubuntu_cases()
    repeated = min(ubuntu)
    assert evidence(plan.MACOS_CASES | {repeated}, ubuntu) == 1
    assert f"Repeated case execution (1): ['{repeated}']" in capsys.readouterr().err


def test_gate_rejects_macos_case_on_ubuntu_even_when_it_passed(evidence, capsys):
    protected = min(plan.MACOS_CASES)
    assert evidence(plan.MACOS_CASES - {protected}, plan.ubuntu_cases() | {protected}) == 1
    assert f"macos: missing 1 ['{protected}']" in capsys.readouterr().err


def test_gate_rejects_an_unreviewed_case_on_ubuntu(evidence, capsys):
    new = "tests/test_install_mail_update.py::test_new"
    assert evidence(plan.MACOS_CASES, plan.ubuntu_cases() | {new}) == 1
    assert f"unexpected 1 ['{new}']" in capsys.readouterr().err


def test_gate_rejects_selected_but_skipped_case(evidence, capsys):
    skipped = min(plan.MACOS_CASES)
    macos = plan.MACOS_CASES - {skipped}
    assert evidence([*macos, [skipped, "skipped"]], plan.ubuntu_cases()) == 1
    assert f"macos: 1 cases did not pass: ['{skipped}']" in capsys.readouterr().err


def test_gate_rejects_missing_artifact(tmp_path, capsys):
    assert plan.main(["verify", str(tmp_path)]) == 1
    assert "macos.json" in capsys.readouterr().err


def test_xdist_evidence_records_only_the_cases_assigned_to_each_os(tmp_path, monkeypatch):
    # A real pytest run checks worker collection and controller evidence.
    # The extra macOS case models a new test absent from the reviewed list.
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('arg', ['value1', 'value2'])\n"
        "def test_portable(arg): pass\n"
        "def test_protected(): pass\n"
        "def test_new(): pass\n",
        encoding="utf-8",
    )
    portable = plan.case_key("test_sample.py::test_portable[value1]")
    protected = "test_sample.py::test_protected"
    (tmp_path / "plan.txt").write_text(f"{portable}\n", encoding="utf-8")
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\n"
        "from scripts import ci_linux_test_plan as plan\n"
        "plan.PLAN = Path(__file__).with_name('plan.txt')\n"
        f"plan.MACOS_CASES = frozenset({{{protected!r}}})\n",
        encoding="utf-8",
    )
    for lane, expected, total in (("macos", protected, 3), ("ubuntu", portable, 1)):
        report = tmp_path / f"{lane}.json"
        timing = tmp_path / f"{lane}-timing.json"
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "scripts.ci_linux_test_plan",
             "-n", "2", "--dist", "loadfile", f"--ci-linux-lane={lane}", f"--ci-linux-evidence={report}", f"--ci-linux-timing={timing}"],
            cwd=tmp_path, capture_output=True, text=True, check=True,
        )
        assert f"{total} passed" in run.stdout
        assert plan.read_reports(report) == [[expected, "passed"]]

        records = json.loads(timing.read_text(encoding="utf-8"))
        expected_timings = ({protected, plan.case_key("test_sample.py::test_portable[value2]"),
                             "test_sample.py::test_new"} if lane == "macos" else {portable})
        assert len(records) == len(expected_timings)
        assert {case for case, _, _ in records} == expected_timings
        for case, worker, phases in records:
            assert worker in {"gw0", "gw1"}
            assert set(phases) == {"setup", "call", "teardown"}
            assert all(type(value) is int and value >= 0 for value in phases.values())
        assert "value1" not in timing.read_text(encoding="utf-8")
        assert "value2" not in timing.read_text(encoding="utf-8")


def test_timing_is_advisory_and_does_not_change_outcome_records(tmp_path):
    from types import SimpleNamespace

    case = "test_sample.py::test_example[private-value]"
    key = plan.case_key(case)
    profiles = []
    for opt_in in (False, True):
        path = tmp_path / f"result-{opt_in}.json"
        timing = tmp_path / f"timing-{opt_in}.json"
        recorder = plan.CaseEvidence(path, "ubuntu", timing if opt_in else None)
        for phase, outcome, duration in (("setup", "passed", 0.125),
                                         ("call", "failed", 0.250),
                                         ("teardown", "passed", 0.375)):
            recorder.pytest_runtest_logreport(SimpleNamespace(
                nodeid=case, when=phase, outcome=outcome,
                passed=outcome == "passed", duration=duration,
            ))
        recorder.pytest_sessionfinish()
        profiles.append(plan.read_reports(path))
        assert timing.exists() == opt_in
        if opt_in:
            assert json.loads(timing.read_text()) == [[key, "local", {
                "setup": 125, "call": 250, "teardown": 375,
            }]]
            assert "private-value" not in timing.read_text()
    assert profiles == [[[key, "failed"]], [[key, "failed"]]]


def test_macos_timing_does_not_add_untracked_failed_or_skipped_cases_to_gate(tmp_path):
    from types import SimpleNamespace

    path = tmp_path / "macos.json"
    timing = tmp_path / "macos-timing.json"
    recorder = plan.CaseEvidence(path, "macos", timing)
    protected = min(plan.MACOS_CASES)
    failed = "test_sample.py::test_untracked_failure[private-value]"
    skipped = "test_sample.py::test_untracked_skip"
    for case, phase, outcome in ((protected, "call", "passed"),
                                 (failed, "call", "failed"),
                                 (skipped, "setup", "skipped")):
        recorder.pytest_runtest_logreport(SimpleNamespace(
            nodeid=case, when=phase, outcome=outcome,
            passed=outcome == "passed", duration=0.125,
        ))
    recorder.pytest_runtest_logreport(SimpleNamespace(
        nodeid=failed, when="call", outcome="failed", passed=False,
        duration=99.0, context="subtest",
    ))
    recorder.pytest_sessionfinish()
    assert plan.read_reports(path) == [[protected, "passed"]]
    assert {case: phases for case, _, phases in json.loads(timing.read_text())} == {
        protected: {"call": 125}, plan.case_key(failed): {"call": 125}, skipped: {"setup": 125},
    }
    assert "private-value" not in timing.read_text()
