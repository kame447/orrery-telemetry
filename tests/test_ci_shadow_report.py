from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import ci_shadow_report, ci_test_scope


@pytest.mark.parametrize("signal", [
    "FSEvents", "launchctl", "libproc", "ACLs", "Bash 3.2", "NFD",
    "sys.platform", "Darwin", "platform.system()", "os.uname()",
])
def test_macos_shadow_keeps_platform_markers(signal):
    assert ci_shadow_report.OS_MARKER.search(signal)


def test_macos_shadow_reports_only_executed_outside_failures(tmp_path):
    (tmp_path / "test_platform.py").write_text("import sys\nif sys.platform == 'darwin': pass")
    (tmp_path / "test_launchd.py").write_text("")
    (tmp_path / "test_text.py").write_text("assert 1")
    full = tmp_path / "full.xml"
    full.write_text(
        '<testsuite time="3">'
        '<testcase file="test_platform.py" classname="p" name="native"><failure/></testcase>'
        '<testcase file="test_launchd.py" classname="p" name="service"/>'
        '<testcase file="test_text.py" classname="t" name="off"><skipped/></testcase>'
        '<testcase file="test_text.py" classname="t" name="passed"/>'
        '<testcase file="test_text.py" classname="t" name="broken[&lt;x&gt;]"/>'
        '<testcase file="test_text.py" classname="t" name="broken[&lt;x&gt;]"><error/></testcase>'
        '<testcase classname="m" name="missing"><failure/></testcase>'
        '<testcase file="gone.py" classname="m" name="gone"/>'
        '</testsuite>'
    )
    result = ci_shadow_report.macos_shadow(full, tmp_path)
    assert "| OS marker | 2 | 1 |" in result
    assert "| No marker | 2 | 1 |" in result
    assert "| Unknown file | 2 | 1 |" in result
    assert "outside the proposed macOS selection: 1" in result
    assert "test_text.py::t::broken[&lt;x&gt;]" in result
    assert "::native" not in result and "::missing" not in result


def test_expanded_shadow_uses_one_hop_across_shards_and_keeps_unknowns_separate(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_platform.py").write_text("import sys; sys.platform")
    files = {
        "consumer": "from tests.test_platform import helper",
        "mention": "# test_platform.py",
        "indirect": "import test_consumer",
        "fresh_start": "",
        "spawn_child_retry": "",
        "codex_hook_setup": "",
        "mail_p2_health_watchdog": "",
        "codex_reservation_guard": "",
    }
    suite = ElementTree.Element("testsuite", time="1")
    for name, text in files.items():
        (tests / f"test_{name}.py").write_text(text)
    for name in [*files, "missing"]:
        case = ElementTree.SubElement(suite, "testcase", file=f"tests/test_{name}.py",
                                      classname="suite", name="<broken>")
        ElementTree.SubElement(case, "failure")
    full = tmp_path / "full.xml"
    ElementTree.ElementTree(suite).write(full)
    result = ci_shadow_report.macos_shadow(full, tmp_path)
    assert "outside the proposed macOS selection: 8" in result
    assert "| Unknown file | 1 | 1 |" in result
    assert "Executed cases outside the expanded macOS selection: 1" in result
    _, tail = result.split("Full-run failures outside the expanded macOS selection: 1")
    assert "test_indirect.py::suite::&lt;broken&gt;" in tail
    assert tail.count("::suite::") == 1


def test_macos_shadow_is_advisory_on_pass_and_failure(tmp_path, capsys):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    block = workflow.split("- name: Report proposed macOS file selection", 1)[1].split("\n\n", 1)[0]
    assert "(github.event_name == 'pull_request' || github.event_name == 'push') && matrix.shard" in block
    assert "steps.full.outcome == 'success' || steps.full.outcome == 'failure'" in block
    assert 'continue-on-error: true' in block
    assert '--macos-files "$RUNNER_TEMP/ci-full.xml"' in block
    assert ci_shadow_report.main("--macos-files", str(tmp_path / "missing.xml")) == 1
    assert "unavailable" in capsys.readouterr().out


def test_shadow_reports_omitted_failure_separately_from_a_changed_result(tmp_path):
    selected, full = (tmp_path / name for name in ("selected.xml", "full.xml"))
    selected.write_text(
        '<testsuites><testsuite time="1.2">'
        '<testcase classname="tests.example" name="matched"/>'
        '</testsuite></testsuites>',
    )
    full.write_text(
        '<testsuites><testsuite time="5.6">'
        '<testcase classname="tests.example" name="matched"><error/></testcase>'
        '<testcase classname="tests.example" name="omitted"><failure/></testcase>'
        '</testsuite></testsuites>',
    )
    summary = ci_shadow_report.summarize(selected, full)
    assert "| Selected | 1 | 0 | 1.20 |" in summary
    assert "| Full | 2 | 2 | 5.60 |" in summary
    assert "Full-run failures outside the selection: 1" in summary
    assert "Full-run failures with a different selected result: 1" in summary


def test_shadow_excludes_skips_and_preserves_teardown_errors(tmp_path):
    selected, full = (tmp_path / name for name in ("selected.xml", "full.xml"))
    selected.write_text(
        '<testsuite time="1.2">'
        '<testcase classname="tests.example" name="matched"/>'
        '<testcase classname="tests.example" name="teardown"><skipped/></testcase>'
        '</testsuite>',
    )
    full.write_text(
        '<testsuite time="5.6">'
        '<testcase classname="tests.example" name="matched"/>'
        '<testcase classname="tests.example" name="teardown"><skipped/><error/></testcase>'
        '<testcase classname="tests.example" name="not_run"><skipped/></testcase>'
        '</testsuite>',
    )
    summary = ci_shadow_report.summarize(selected, full)
    assert "| Selected | 1 | 0 | 1.20 |" in summary
    assert "| Full | 2 | 1 | 5.60 |" in summary
    assert "Full-run failures outside the selection: 1" in summary
    assert "Full-run failures with a different selected result: 0" in summary


@pytest.mark.parametrize(("selected_outcome", "full_outcome"), [
    ("<skipped/>", ""),
    ("", "<skipped/>"),
    ("<skipped/>", "<skipped/>"),
])
def test_shadow_all_skipped_report_is_unavailable(tmp_path, capsys, selected_outcome, full_outcome):
    selected, full = (tmp_path / name for name in ("selected.xml", "full.xml"))
    for path, outcome in ((selected, selected_outcome), (full, full_outcome)):
        path.write_text(
            f'<testsuite time="1"><testcase classname="test_example" name="test_case">'
            f'{outcome}</testcase></testsuite>',
        )
    assert ci_shadow_report.main(str(selected), str(full)) == 1
    result = capsys.readouterr().out
    assert "comparison unavailable" in result
    assert "failures outside the selection" not in result


def test_shadow_missing_report_is_reported_as_unavailable(tmp_path, capsys):
    missing = str(tmp_path / "missing.xml")
    assert ci_shadow_report.main(missing, missing) == 1
    result = capsys.readouterr().out
    assert "comparison unavailable" in result
    assert "failures outside the selection" not in result


def test_new_area_report_excludes_unrun_cases_and_keeps_omitted_failures(tmp_path):
    root = Path(__file__).resolve().parents[1]
    scope = ci_test_scope.SCOPE_FOR_PATH[b"dashboard/chrome_readiness.py"]
    consumer = "tests/test_chrome_readiness.py"
    outside = "tests/test_human_wait.py"
    paths = ci_test_scope.selected_paths(scope, root)
    assert consumer in paths and outside not in paths

    def write_report(filename, cases):
        suite = ElementTree.Element("testsuite", time="1.0")
        for file, name, outcome in cases:
            case = ElementTree.SubElement(suite, "testcase", file=file, classname=Path(file).stem, name=name)
            if outcome:
                ElementTree.SubElement(case, outcome)
        report = tmp_path / filename
        ElementTree.ElementTree(suite).write(report)
        return report

    selected = write_report("selected.xml", [
        (consumer, "readiness", None), (consumer, "platform_only", "skipped"),
    ])
    full = write_report("full.xml", [
        (consumer, "readiness", "error"), (consumer, "platform_only", "skipped"),
        (outside, "wait", "failure"),
    ])
    summary = ci_shadow_report.summarize(selected, full)
    assert "| Selected | 1 | 0 | 1.00 |" in summary
    assert "Full-run failures outside the selection: 1" in summary
    assert "Full-run failures with a different selected result: 1" in summary
