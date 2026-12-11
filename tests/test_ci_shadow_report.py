import pytest

from scripts import ci_shadow_report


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
