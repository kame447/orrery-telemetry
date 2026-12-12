"""Evidence and reporting for the advisory change-impact plan."""

import json

import pytest

from scripts import ci_shadow_report
from scripts.ci_linux_test_plan import case_key
from scripts.ci_test_impact import UNCOMPARABLE_REASON_CODES

REVISION = {
    "base_sha": "a" * 40, "head_sha": "b" * 40, "checkout_sha": "c" * 40,
    "run_id": "876", "run_attempt": "2", "repository": "kame447/orrery-telemetry", "workflow": "tests",
}


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def impact_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    parents = [REVISION[key] for key in ("checkout_sha", "base_sha", "head_sha")]
    monkeypatch.setattr(ci_shadow_report.subprocess, "check_output", lambda *a, **kw: " ".join(parents))
    selected = "tests/test_fixture.py"
    candidate = {
        "schema_version": 1, **{key: REVISION[key] for key in ("base_sha", "head_sha", "checkout_sha")},
        "mode": "selected", "test_files": [selected], "changed_files": [selected],
        "reason_codes": ["reviewed_test_leaf"],
    }
    path = tmp_path / "candidate.json"
    (tmp_path / "tests").mkdir()
    (tmp_path / selected).write_text("def test_case(): pass\n")

    def lane(name, cases, revision=REVISION, python="3.12"):
        write_json(tmp_path / f"impact-{name}.json", {
            "revision": revision, "lane": name, "cases": cases, "python": python,
            "job": "tests" if name.startswith("macos-") else "portable-full-linux",
        })

    for os, count in (("macos", 4), ("ubuntu", 2)):
        for shard in range(1, count + 1):
            lane(f"{os}-{shard}", {f"tests/test_shard_{shard}.py::test_base": False})

    def report(scope="all", macos="success", ubuntu="success"):
        return ci_shadow_report.summarize_impact(
            write_json(path, candidate), tmp_path, REVISION, scope, macos, ubuntu,
        )

    return candidate, parents, lane, report


def test_impact_preserves_all_cases_of_selected_files_and_existing_os_lanes(impact_run):
    _, _, lane, report = impact_run
    other = "tests/test_omitted.py::test_ran"
    lane("macos-1", {
        "tests/test_fixture.py::test_first": True,
        case_key("tests/test_fixture.py::test_second[private value]"): True,
        "tests/test_install_mail_update.py::test_another_case_in_an_os_protected_file": True,
        other: True,
    })
    lane("ubuntu-1", {
        "tests/test_fixture.py::test_first": True,
        "tests/test_fixture.py::test_second": True,
        "tests/test_omitted.py::test_retained_on_ubuntu": True,
    })
    result = report()
    assert result["status"] == "observed"
    assert result["known_misses"] == [other]
    assert result["observed_macos_selected_cases"] == 3
    assert result["observed_failures"] == {"macos": 4, "ubuntu": 3}
    assert result["plan"]["ubuntu"] == result["plan"]["windows"] == "current_plan"


@pytest.mark.parametrize("broken", ["base_sha", "head_sha", "checkout_sha"])
def test_impact_rejects_candidate_for_a_different_revision(impact_run, broken):
    candidate, _, _, report = impact_run
    candidate[broken] = "d" * 40
    result = report()
    assert result["status"] == "unavailable"
    assert result["plan"]["mode"] == "all"
    assert result["missing"] == ["candidate_unavailable"]
    assert result["plan"]["test_files"] is None


def test_impact_rejects_head_checkout_without_verified_merge_parents(impact_run):
    _, parents, _, report = impact_run
    parents[:] = [REVISION["head_sha"]]
    assert report()["status"] == "unavailable"


def test_impact_rejects_run_when_pr_event_base_disagrees_with_actual_merge_parent(impact_run):
    _, parents, _, report = impact_run
    parents[1] = "d" * 40
    result = report()
    assert result["status"] == "unavailable"
    assert result["plan"]["mode"] == "all"
    assert result["missing"] == ["checkout_unverified"]


@pytest.mark.parametrize("bad", [
    {"schema_version": 2},
    {"mode": "all"},
    {"test_files": []},
    {"test_files": ["tests/test_not_present.py"]},
    {"test_files": ["tests/test_fixture.py::test_case"]},
    {"test_files": ["tests/../tests/test_fixture.py"]},
    {"reason_codes": ["unknown_reason"]},
])
def test_impact_rejects_malformed_candidates(impact_run, bad):
    candidate, _, _, report = impact_run
    candidate.update(bad)
    result = report()
    assert result["status"] == "unavailable"
    assert result["plan"]["mode"] == "all"
    assert result["plan"]["test_files"] is None


def test_impact_rejects_a_candidate_that_omits_a_changed_test_file(impact_run):
    candidate, _, _, report = impact_run
    other = "tests/test_omitted.py"
    with open(other, "w", encoding="utf-8") as test:
        test.write("def test_changed(): pass\n")
    candidate["changed_files"].append(other)
    assert report()["status"] == "unavailable"


@pytest.mark.parametrize("reason", ["protected_path", "unverified_dependency"])
def test_impact_compares_a_deliberate_all_plan(impact_run, reason, capsys):
    candidate, _, _, report = impact_run
    candidate.update(mode="all", test_files=None, reason_codes=[reason])
    result = report()
    assert result["status"] == "observed"
    assert result["known_misses"] == []
    ci_shadow_report.print_impact_summary(result)
    assert "Observed macOS failures outside the candidate: 0" in capsys.readouterr().out


@pytest.mark.parametrize("reason", sorted(UNCOMPARABLE_REASON_CODES))
def test_impact_all_plan_from_a_selector_error_is_unavailable(impact_run, reason, capsys):
    candidate, _, _, report = impact_run
    candidate.update(mode="all", test_files=None, reason_codes=[reason])
    result = report()
    assert result["status"] == "unavailable"
    assert result["plan"]["mode"] == "all"
    assert result["missing"] == [reason]
    ci_shadow_report.print_impact_summary(result)
    summary = capsys.readouterr().out
    assert "Comparison unavailable" in summary
    assert "failures outside the candidate: 0" not in summary


def test_impact_incomplete_matrix_preserves_known_misses_without_a_zero_claim(impact_run, capsys):
    _, _, lane, report = impact_run
    case = "tests/test_omitted.py::test_ran"
    lane("macos-1", {case: True})
    lane("macos-2", {})
    lane("macos-3", {"tests/test_other.py::test_case": True}, python="3.11")
    lane("ubuntu-1", {"tests/test_other.py::test_case": True}, revision={**REVISION, "run_attempt": "1"})
    result = report(macos="cancelled")
    assert result["status"] == "missing"
    assert result["missing"] == ["macos_matrix_not_successful", "macos-2", "macos-3", "ubuntu-1"]
    assert result["known_misses"] == [case]
    ci_shadow_report.print_impact_summary(result)
    summary = capsys.readouterr().out
    assert "Evidence missing" in summary
    assert "Known macOS failures outside the candidate: 1" in summary


def test_impact_report_missing_when_current_scope_did_not_run_the_full_split(impact_run, capsys):
    _, _, lane, report = impact_run
    lane("macos-0", {"tests/test_fixture.py::test_case": False})
    result = report(scope="dashboard", ubuntu="skipped")
    assert result["status"] == "missing"
    assert result["observed_cases"] == {"macos": 1, "ubuntu": 0}
    ci_shadow_report.print_impact_summary(result)
    summary = capsys.readouterr().out
    assert "full_split_not_scheduled" in summary
    assert "failures outside the candidate: 0" not in summary


def test_impact_case_evidence_hashes_parameters_and_excludes_skip_only_cases(tmp_path):
    report = tmp_path / "junit.xml"
    report.write_text(
        '<testsuite time="1">'
        '<testcase file="tests/test_example.py" classname="tests.test_example.TestFoo" name="test_run[hidden]">'
        '<skipped/><error>private traceback</error></testcase>'
        '<testcase file="tests/test_example.py" classname="tests.test_example" name="test_skip"><skipped/></testcase>'
        '</testsuite>',
    )
    cases = ci_shadow_report.junit_cases(report)
    assert cases == {case_key("tests/test_example.py::TestFoo::test_run[hidden]"): True}
    assert "private" not in str(cases)
    assert "hidden" not in str(cases)
