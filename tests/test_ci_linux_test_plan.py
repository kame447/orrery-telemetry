import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import ci_linux_test_plan as plan


# Existing 2389 cases plus 174 locally verified setting-precedence cases.
EXPECTED_UBUNTU_CASES = 2563
REQUIRED_MACOS_CASES = {
    "tests/test_install_mail_update.py::test_update_back_to_the_previous_candidate_reuses_its_render",
    "tests/test_install_mail_update.py::test_reinstalling_the_same_build_with_mail_stopped_reuses_its_render",
    "tests/test_setting_precedence.py::test_p2_3_the_launchd_plist_escapes_every_value",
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
    assert len(ubuntu) == EXPECTED_UBUNTU_CASES
    assert sum(case.startswith("tests/test_setting_precedence.py::") for case in ubuntu) == 174
    assert sum(case.startswith("tests/test_install_mail_update.py::") for case in ubuntu) == 48
    assert plan.MACOS_CASES == REQUIRED_MACOS_CASES
    assert plan.MACOS_CASES.isdisjoint(ubuntu)
    assert evidence(plan.MACOS_CASES, ubuntu) == 0


@pytest.mark.parametrize("protected", sorted(REQUIRED_MACOS_CASES))
def test_gate_rejects_missing_protected_macos_case(evidence, protected, capsys):
    assert evidence(plan.MACOS_CASES - {protected}, plan.ubuntu_cases()) == 1
    assert f"macos: missing 1 ['{protected}']" in capsys.readouterr().err


def test_gate_rejects_cases_omitted_on_both_platforms(evidence, capsys):
    ubuntu = plan.ubuntu_cases()
    case = next(key for key in sorted(ubuntu) if key.startswith("tests/test_install_mail_update.py::"))
    assert evidence(plan.MACOS_CASES, ubuntu - {case}) == 1
    assert f"ubuntu: missing 1 ['{case}']" in capsys.readouterr().err
    assert evidence([], []) == 1
    assert "macos: missing 3" in capsys.readouterr().err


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

@pytest.fixture
def sharded_evidence(tmp_path):
    from scripts.ci_shard_files import select_shard
    for index in range(1, 5):
        files = set(select_shard(index, 4))
        records = [[case, "passed"] for case in sorted(plan.MACOS_CASES)
                   if case.split("::", 1)[0] in files]
        (tmp_path / f"macos-{index}.json").write_text(json.dumps(records))
    for index in range(1, plan.UBUNTU_SHARDS + 1):
        files = set(plan.ubuntu_shard_files(index))
        records = [[case, "passed"] for case in sorted(plan.ubuntu_cases())
                   if case.split("::", 1)[0] in files]
        (tmp_path / f"ubuntu-{index}.json").write_text(json.dumps(records))
    return tmp_path


def test_sharded_evidence_preserves_exact_os_assignment(sharded_evidence):
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 0


@pytest.mark.parametrize("index", range(1, 5))
def test_sharded_evidence_rejects_every_missing_shard(sharded_evidence, index):
    (sharded_evidence / f"macos-{index}.json").unlink()
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


def test_sharded_evidence_rejects_misassigned_protected_case(sharded_evidence):
    paths = sorted(sharded_evidence.glob("macos-*.json"))
    source = next(path for path in paths if json.loads(path.read_text()))
    destination = next(path for path in paths if path != source)
    destination.write_text(source.read_text())
    source.write_text("[]")
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


@pytest.mark.parametrize("name", ["macos.json", "macos-5.json", "ubuntu.json", "ubuntu-3.json"])
def test_sharded_evidence_rejects_unexpected_ledger(sharded_evidence, name):
    (sharded_evidence / name).write_text("[]")
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


def test_sharded_evidence_rejects_duplicate_and_failed_records(sharded_evidence):
    source = next(path for path in sharded_evidence.glob("macos-*.json") if json.loads(path.read_text()))
    records = json.loads(source.read_text())
    source.write_text(json.dumps(records + records[:1]))
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1
    records[0][1] = "failed"
    source.write_text(json.dumps(records))
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


def test_collection_guard_rejects_item_outside_its_shard(monkeypatch):
    from types import SimpleNamespace
    from scripts import ci_shard_files
    monkeypatch.setattr(ci_shard_files, "select_shard", lambda *args: ["tests/test_assigned.py"])
    config = SimpleNamespace(getoption=lambda option: 1 if option == "--ci-macos-shard" else None, rootpath=Path("."))
    with pytest.raises(pytest.UsageError, match="outside plan"):
        plan.pytest_collection_modifyitems(config, [SimpleNamespace(nodeid="tests/test_other.py::test_case")])


def test_ubuntu_file_partition_keeps_every_reviewed_case_and_protected_macos_case():
    files = [set(plan.ubuntu_shard_files(i)) for i in range(1, plan.UBUNTU_SHARDS + 1)]
    assert all(files)
    assert files[0].isdisjoint(files[1])
    expected = {case.split("::", 1)[0] for case in plan.ubuntu_cases()}
    assert set.union(*files) == expected
    assert sum(sum(case.split("::", 1)[0] in shard for case in plan.ubuntu_cases())
               for shard in files) == EXPECTED_UBUNTU_CASES
    assert plan.ubuntu_cases().isdisjoint(plan.MACOS_CASES)
    assert [set(plan.ubuntu_shard_files(i)) for i in (1, 2)] == files


@pytest.mark.parametrize("index", (1, 2))
def test_sharded_evidence_rejects_missing_ubuntu_shard(sharded_evidence, index):
    (sharded_evidence / f"ubuntu-{index}.json").unlink()
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


def test_sharded_evidence_rejects_ubuntu_cross_shard_assignment(sharded_evidence):
    first = sharded_evidence / "ubuntu-1.json"
    second = sharded_evidence / "ubuntu-2.json"
    a, b = json.loads(first.read_text()), json.loads(second.read_text())
    second.write_text(json.dumps(b + a[:1]))
    first.write_text(json.dumps(a[1:]))
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


@pytest.mark.parametrize("outcome", ("failed", "skipped"))
def test_sharded_evidence_rejects_nonpassing_ubuntu_case(sharded_evidence, outcome):
    path = sharded_evidence / "ubuntu-1.json"
    records = json.loads(path.read_text())
    records[0][1] = outcome
    path.write_text(json.dumps(records))
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


def test_sharded_evidence_rejects_missing_or_duplicate_ubuntu_case(sharded_evidence):
    path = sharded_evidence / "ubuntu-1.json"
    records = json.loads(path.read_text())
    path.write_text(json.dumps(records[1:]))
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1
    path.write_text(json.dumps(records + records[:1]))
    assert plan.main(["verify-sharded", str(sharded_evidence)]) == 1


def test_ubuntu_collection_guard_rejects_unassigned_file():
    from types import SimpleNamespace
    unassigned = plan.ubuntu_shard_files(2)[0]
    config = SimpleNamespace(getoption=lambda option: 1 if option == "--ci-ubuntu-shard" else None)
    with pytest.raises(pytest.UsageError, match="outside plan"):
        plan.pytest_collection_modifyitems(config, [SimpleNamespace(nodeid=f"{unassigned}::test_case")])


@pytest.mark.parametrize("invalid", (0, 3, True, "1"))
def test_ubuntu_shard_index_is_validated(invalid):
    with pytest.raises(ValueError, match="Invalid Ubuntu shard"):
        plan.ubuntu_shard_files(invalid)


def test_ubuntu_shards_use_weights_and_fallback_deterministically(tmp_path, monkeypatch):
    weights = tmp_path / "weights.json"
    weights.write_text(json.dumps({"test_a.py": 10000, "test_b.py": 100}))
    monkeypatch.setattr(plan, "UBUNTU_WEIGHTS", weights)
    monkeypatch.setattr(plan, "ubuntu_cases", lambda: frozenset({
        "test_a.py::test_a", "test_b.py::test_b", "test_c.py::test_c",
    }))
    assert plan.ubuntu_shard_files(1) == ["test_a.py"]
    assert plan.ubuntu_shard_files(2) == ["test_b.py", "test_c.py"]
    weights.write_text(json.dumps({"test_a.py": True}))
    with pytest.raises(ValueError, match="Invalid Ubuntu shard scheduling weights"):
        plan.ubuntu_shard_files(1)


def test_real_xdist_ubuntu_shards_keep_reviewed_cases_exactly(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))
    keys = set()
    for name in ("test_alpha.py", "test_beta.py"):
        (tmp_path / name).write_text(
            "import pytest\n"
            "@pytest.mark.parametrize('value', ['a', 'b'])\n"
            "def test_case(value): pass\n"
            "def test_unreviewed(): pass\n",
            encoding="utf-8",
        )
        keys.add(plan.case_key(f"{name}::test_case[a]"))
    (tmp_path / "plan.txt").write_text("\n".join(sorted(keys)) + "\n")
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\n"
        "from scripts import ci_linux_test_plan as plan\n"
        "plan.PLAN = Path(__file__).with_name('plan.txt')\n",
        encoding="utf-8",
    )
    # Both synthetic files have the same fallback weight. The file-name tie
    # break puts alpha in shard 1 and beta in shard 2.
    results = []
    for shard, name in enumerate(("test_alpha.py", "test_beta.py"), 1):
        evidence = tmp_path / f"ubuntu-{shard}.json"
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-n", "2", "--dist", "loadfile",
             "-p", "scripts.ci_linux_test_plan", "--ci-linux-lane=ubuntu",
             f"--ci-ubuntu-shard={shard}", f"--ci-linux-evidence={evidence}", name],
            cwd=tmp_path, capture_output=True, text=True,
        )
        assert run.returncode == 0, run.stdout + run.stderr
        records = plan.read_reports(evidence)
        assert records == [[plan.case_key(f"{name}::test_case[a]"), "passed"]]
        results.extend(case for case, _ in records)
    assert set(results) == keys
    assert len(results) == len(keys)


def _planned(monkeypatch, tmp_path, nodeids):
    weights = tmp_path / "weights.json"
    weights.write_text(json.dumps({"test_a.py": 10000, "test_b.py": 100}))
    monkeypatch.setattr(plan, "UBUNTU_WEIGHTS", weights)
    monkeypatch.setattr(plan, "ubuntu_cases", lambda: frozenset(plan.case_key(n) for n in nodeids))


NODEIDS = [
    "test_a.py::test_plain",
    "test_a.py::test_param[a b]",
    "test_a.py::test_param[› ask\n⚠]",
    "test_b.py::test_other",
]


def test_early_check_accepts_a_plan_whose_cases_all_collect(monkeypatch, tmp_path):
    _planned(monkeypatch, tmp_path, NODEIDS)
    seen = []

    def collect(files):
        seen.append(list(files))
        return [n for n in NODEIDS if n.split("::", 1)[0] in files] + ["test_a.py::unplanned_new_case"]

    assert plan.check_collected(1, collect) == 3  # shard 1 holds test_a.py, extras are allowed
    assert seen == [["test_a.py"]]
    assert plan.check_collected(2, collect) == 1


@pytest.mark.parametrize("missing", [
    "test_a.py::test_plain",
    "test_a.py::test_param[a b]",
    "test_a.py::test_param[› ask\n⚠]",
])
def test_early_check_fails_when_a_planned_case_no_longer_collects(monkeypatch, tmp_path, missing):
    _planned(monkeypatch, tmp_path, NODEIDS)
    collected = [n for n in NODEIDS if n != missing]
    with pytest.raises(ValueError, match=r"shard 1: 1 of 3 planned cases are not collected"):
        plan.check_collected(1, lambda files: [n for n in collected if n.split("::", 1)[0] in files])
    # The renamed test still collects under another ID: the stale plan ID is reported.
    with pytest.raises(ValueError, match="not collected"):
        plan.check_collected(1, lambda files: ["test_a.py::test_renamed", *collected])


def test_early_check_command_exits_nonzero_with_the_missing_cases(monkeypatch, tmp_path, capsys):
    _planned(monkeypatch, tmp_path, NODEIDS)
    original = plan.check_collected
    monkeypatch.setattr(plan, "check_collected", lambda shard: original(shard, lambda files: []))
    assert plan.main(["check-collected", "1"]) == 1
    assert "Linux test plan failed: shard 1: 3 of 3 planned cases are not collected" in capsys.readouterr().err


def test_early_check_collects_real_node_ids_of_the_given_files(tmp_path, monkeypatch):
    (tmp_path / "test_real.py").write_text(
        "import pytest\n@pytest.mark.parametrize('v', ['› x', 'y'])\ndef test_case(v):\n    pass\n",
        encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert sorted(plan.collect_nodeids(["test_real.py"])) == [
        # pytest escapes non-ASCII in node IDs; the lane's case_key hashes that escaped form.
        "test_real.py::test_case[\\u203a x]", "test_real.py::test_case[y]"]
