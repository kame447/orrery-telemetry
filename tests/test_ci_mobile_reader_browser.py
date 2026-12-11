from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

from scripts.ci_mobile_reader_browser import NODE_IDS, verify_report
from scripts.ci_runner_plan import BROWSER_JOB, BROWSER_TEST_STEP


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


def test_mobile_browser_workflow_uses_the_required_step():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml"
    job = yaml.safe_load(path.read_text())["jobs"]["mobile-reader-browser"]
    assert job["name"] == BROWSER_JOB
    step = next(step for step in job["steps"] if step.get("name") == BROWSER_TEST_STEP)
    assert 'python -m scripts.ci_mobile_reader_browser "$RUNNER_TEMP/mobile-reader.xml"' in step["run"]


def test_report_accepts_the_eight_exact_cases_in_any_order(tmp_path):
    assert len(CASES) == len(set(CASES)) == 8
    report = tmp_path / "mobile-reader.xml"
    write_report(report, reversed(CASES))
    verify_report(report)


@pytest.mark.parametrize("cases", [
    (),
    CASES[:-1],
    CASES[:-1] + (CASES[0],),
    CASES[:-1] + ((CASES[-1][0], "test_mobile_queue_unknown_leaves_no_commit_to_retry[phone1]"),),
    CASES[:-1] + (("tests.other_module", CASES[-1][1]),),
])
def test_report_rejects_missing_duplicate_or_unexpected_ids(tmp_path, cases):
    report = tmp_path / "mobile-reader.xml"
    write_report(report, cases)
    with pytest.raises(ValueError, match="Mobile browser test IDs differ"):
        verify_report(report)


@pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
def test_report_requires_each_case_to_succeed(tmp_path, outcome):
    report = tmp_path / "mobile-reader.xml"
    write_report(report, outcome=outcome)
    with pytest.raises(ValueError, match=f"reported {outcome}"):
        verify_report(report)


def test_report_rejects_missing_or_invalid_xml(tmp_path):
    report = tmp_path / "mobile-reader.xml"
    with pytest.raises(FileNotFoundError):
        verify_report(report)
    report.write_text("<testsuite>")
    with pytest.raises(ElementTree.ParseError):
        verify_report(report)
