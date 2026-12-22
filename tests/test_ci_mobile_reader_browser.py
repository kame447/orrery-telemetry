from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

from scripts.ci_mobile_reader_browser import NODE_IDS, verify_report
from scripts.ci_runner_plan import BROWSER_JOB, BROWSER_TEST_STEP, verify as verify_plan


CASES = tuple(
    (f"tests.{Path(filename).stem}", name)
    for filename, name in (node_id.split("::", 1) for node_id in NODE_IDS)
)


def write_report(path, cases=CASES, outcome=None):
    suite = ElementTree.Element("testsuite")
    for classname, name in cases:
        ElementTree.SubElement(suite, "testcase", classname=classname, name=name)
    if outcome:
        ElementTree.SubElement(suite[-1], outcome)
    ElementTree.ElementTree(suite).write(path)


def test_browser_workflow_supplies_both_cdp_urls_and_uploads_the_report():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml"
    jobs = yaml.safe_load(path.read_text())["jobs"]
    job = jobs["mobile-reader-browser"]
    assert job["needs"] == "docs"
    assert "mobile-reader-browser" in jobs["test-plan"]["needs"]
    assert jobs["test-plan"]["env"]["BROWSER"] == "${{ needs.mobile-reader-browser.result }}"
    assert job["name"] == BROWSER_JOB
    step = next(step for step in job["steps"] if step.get("name") == BROWSER_TEST_STEP)
    command = step["run"]
    assert any(step.get("uses") == "actions/setup-node@v4" for step in job["steps"])
    assert 'export ORRERY_TEST_CDP_URL="${cdp#ORRERY_TEST_CDP_URL=}"' in command
    assert 'export ORRERY_CDP_URL="$ORRERY_TEST_CDP_URL"' in command
    assert 'python -m scripts.ci_mobile_reader_browser "$RUNNER_TEMP/required-browser.xml"' in command
    upload = next(step for step in job["steps"] if step.get("uses") == "actions/upload-artifact@v4")
    assert upload["with"]["path"] == "${{ runner.temp }}/required-browser.xml"
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["overwrite"] is True


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", ""])
def test_plan_rejects_an_unsuccessful_required_browser_job(conclusion):
    results = dict.fromkeys(("DOCS", "PANE", "MACOS", "WINDOWS", "SECRET", "WATCHER"), "success")
    results.update(BROWSER=conclusion, PORTABLE="skipped")
    with pytest.raises(ValueError, match="Expected lane results"):
        verify_plan("dashboard", "true", "pull_request", False, results, [])


def test_report_accepts_the_exact_required_cases_in_any_order(tmp_path):
    assert len(CASES) == len(set(CASES)) == 17
    assert {filename for filename, _ in CASES if not filename.startswith("tests.test_mobile_")} == {
        "tests.mobile_reader_browser",
        "tests.test_dashboard_help_map",
        "tests.test_dashboard_mail_markdown",
        "tests.test_live_effort_harnesses",
        "tests.test_mcp_node_reader_ui",
    }
    report = tmp_path / "required-browser.xml"
    write_report(report, reversed(CASES))
    verify_report(report)


@pytest.mark.parametrize("cases", [
    (),
    CASES[:-1],
    CASES[:-1] + (CASES[0],),
    CASES[:-1] + ((CASES[-1][0], CASES[-1][1] + "[unexpected]"),),
    CASES[:-1] + (("tests.other_module", CASES[-1][1]),),
])
def test_report_rejects_missing_duplicate_or_unexpected_ids(tmp_path, cases):
    report = tmp_path / "required-browser.xml"
    write_report(report, cases)
    with pytest.raises(ValueError, match="Required browser test IDs differ"):
        verify_report(report)


@pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
def test_report_requires_each_case_to_succeed(tmp_path, outcome):
    report = tmp_path / "required-browser.xml"
    write_report(report, outcome=outcome)
    with pytest.raises(ValueError, match=f"reported {outcome}"):
        verify_report(report)


def test_report_rejects_missing_or_invalid_xml(tmp_path):
    report = tmp_path / "required-browser.xml"
    with pytest.raises(FileNotFoundError):
        verify_report(report)
    report.write_text("<testsuite>")
    with pytest.raises(ElementTree.ParseError):
        verify_report(report)
