"""Split the measured Python 3.12 cases and verify evidence of their execution."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys


# These exercise the macOS /tmp symlink regression fixed by d7baef0a.
MACOS_CASES = frozenset({
    "tests/test_install_mail_update.py::test_update_back_to_the_previous_candidate_reuses_its_render",
    "tests/test_install_mail_update.py::test_reinstalling_the_same_build_with_mail_stopped_reuses_its_render",
})
PLAN = Path(__file__).with_suffix(".txt")
UBUNTU_SHARDS = 2
# Mean phase milliseconds per case by file, measured on the first successful
# four-macOS-shard master push (47743992207, 2026-12-07). Scheduling hints
# only: the exact reviewed case plan remains the source of coverage truth.
UBUNTU_WEIGHTS = Path(__file__).with_name("ci_ubuntu_shard_weights.json")
DEFAULT_UBUNTU_CASE_MS = 1851


def ubuntu_cases():
    cases = [line for line in PLAN.read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    keys = frozenset(cases)
    if not keys or len(keys) != len(cases) or keys & MACOS_CASES:
        raise ValueError("The Ubuntu test plan is empty, repeats a case, or includes a protected macOS case")
    return keys


def ubuntu_shard_files(shard):
    """Balance intact file groups; never move a case between OS lanes."""
    if type(shard) is not int or not 1 <= shard <= UBUNTU_SHARDS:
        raise ValueError(f"Invalid Ubuntu shard {shard!r}/{UBUNTU_SHARDS}")
    counts = Counter(case.split("::", 1)[0] for case in ubuntu_cases())
    weights = json.loads(UBUNTU_WEIGHTS.read_text(encoding="utf-8"))
    if not isinstance(weights, dict) or any(
        not isinstance(path, str) or type(value) is not int or value <= 0
        for path, value in weights.items()
    ):
        raise ValueError("Invalid Ubuntu shard scheduling weights")
    costs = {path: count * weights.get(path, DEFAULT_UBUNTU_CASE_MS)
             for path, count in counts.items()}
    bins = [[] for _ in range(UBUNTU_SHARDS)]
    loads = [0] * UBUNTU_SHARDS
    for path in sorted(costs, key=lambda name: (-costs[name], name)):
        index = min(range(UBUNTU_SHARDS), key=lambda i: (loads[i], i))
        bins[index].append(path)
        loads[index] += costs[path]
    if any(not files for files in bins):
        raise ValueError("Ubuntu shard is empty")
    return sorted(bins[shard - 1])


def case_key(nodeid):
    # Some parameter IDs encode fixture data. Keep the test name readable in
    # artifacts and hash the complete parameter ID for exact comparison.
    name, bracket, parameter = nodeid.partition("[")
    if bracket:
        return f"{name}@{sha256(parameter.encode()).hexdigest()}"
    return name


def collect_nodeids(files):
    """Real node IDs of `files`, as the Ubuntu lane will see them.

    Parameter IDs of long or non-ASCII values depend on the pytest version, so
    run this with the pytest the CI installs; a different version reports cases
    as missing that CI collects. Read the IDs from the collected items, the same
    objects the lane's own case_key sees, not from the printed listing.
    """
    import pytest

    class Collector:
        nodeids = []

        def pytest_collection_finish(self, session):
            self.nodeids = [item.nodeid for item in session.items]

    collector = Collector()
    code = pytest.main(["--collect-only", "-qq", "-p", "no:cacheprovider", *files],
                       plugins=[collector])
    if code not in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
        raise ValueError(f"collection failed (pytest exit code {int(code)})")
    return collector.nodeids


def check_collected(shard, collect=collect_nodeids):
    """Fail before the full run when a planned case of this shard is not collected.

    The lane runs only collected cases that are in the plan, so a plan ID that no
    longer collects (a test renamed or reparametrized) would otherwise surface
    only in the final evidence gate. This adds an early check; it does not
    replace verify_evidence.
    """
    files = ubuntu_shard_files(shard)
    wanted = set(files)
    planned = {case for case in ubuntu_cases() if case.split("::", 1)[0] in wanted}
    collected = {case_key(nodeid) for nodeid in collect(files)}
    missing = sorted(planned - collected)
    if missing:
        import pytest
        raise ValueError(
            f"shard {shard}: {len(missing)} of {len(planned)} planned cases are not collected "
            f"(pytest {pytest.__version__}): {missing[:4]}")
    return len(planned)


def read_reports(path, *, outcomes=frozenset({"passed", "failed", "skipped"})):
    reports = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(reports, list) or any(
        not isinstance(record, list) or len(record) != 2
        or not isinstance(record[0], str) or not isinstance(record[1], str)
        or record[1] not in outcomes
        for record in reports
    ):
        raise ValueError(f"Malformed test evidence in {path.name}")
    return reports


def verify_evidence(directory, *, sharded=False):
    expected = {"macos": MACOS_CASES, "ubuntu": ubuntu_cases()}
    if sharded:
        for lane in expected:
            if (directory / f"{lane}.json").exists():
                raise ValueError(f"Unexpected unsharded {lane} evidence")
        from scripts.ci_shard_files import select_shard
        reports = {"macos": [], "ubuntu": []}
        paths = {path.name for path in directory.glob("macos-*.json")}
        required = {f"macos-{index}.json" for index in range(1, 5)}
        if paths != required:
            raise ValueError(f"Missing or unexpected macOS shard evidence: {sorted(required ^ paths)}")
        for index in range(1, 5):
            records = read_reports(directory / f"macos-{index}.json")
            files = set(select_shard(index, 4))
            if any(case.split("::", 1)[0] not in files for case, _ in records):
                raise ValueError(f"macOS shard {index}: evidence outside assigned files")
            reports["macos"].extend(records)
        paths = {path.name for path in directory.glob("ubuntu-*.json")}
        required = {f"ubuntu-{index}.json" for index in range(1, UBUNTU_SHARDS + 1)}
        if paths != required:
            raise ValueError(f"Missing or unexpected Ubuntu shard evidence: {sorted(required ^ paths)}")
        for index in range(1, UBUNTU_SHARDS + 1):
            records = read_reports(directory / f"ubuntu-{index}.json")
            files = set(ubuntu_shard_files(index))
            if any(case.split("::", 1)[0] not in files for case, _ in records):
                raise ValueError(f"Ubuntu shard {index}: evidence outside assigned files")
            reports["ubuntu"].extend(records)
    else:
        reports = {lane: read_reports(directory / f"{lane}.json") for lane in expected}
    counts = Counter(case for records in reports.values() for case, _ in records)
    repeated = sorted(case for case, count in counts.items() if count > 1)
    if repeated:
        raise ValueError(f"Repeated case execution ({len(repeated)}): {repeated[:4]}")
    for lane, cases in expected.items():
        recorded = {case for case, _ in reports[lane]}
        if recorded != cases:
            missing = sorted(cases - recorded)
            unexpected = sorted(recorded - cases)
            raise ValueError(f"{lane}: missing {len(missing)} {missing[:4]}; "
                             f"unexpected {len(unexpected)} {unexpected[:4]}")
        incomplete = sorted(case for case, outcome in reports[lane] if outcome != "passed")
        if incomplete:
            raise ValueError(f"{lane}: {len(incomplete)} cases did not pass: {incomplete[:4]}")
    print(f"Verified {len(expected['macos'])} macOS and {len(expected['ubuntu'])} Ubuntu cases")


def pytest_addoption(parser):
    parser.addoption("--ci-linux-lane", choices=("macos", "ubuntu"))
    parser.addoption("--ci-linux-evidence", type=Path)
    parser.addoption("--ci-linux-timing", type=Path)
    parser.addoption("--ci-macos-outcomes", type=Path)
    parser.addoption("--ci-macos-shard", type=int, choices=range(1, 5))
    parser.addoption("--ci-ubuntu-shard", type=int, choices=range(1, UBUNTU_SHARDS + 1))


def pytest_collection_modifyitems(config, items):
    shard = config.getoption("--ci-macos-shard")
    if shard is not None:
        from scripts.ci_shard_files import select_shard
        import pytest
        files = set(select_shard(shard, 4, config.rootpath))
        unexpected = sorted({item.nodeid.split("::", 1)[0] for item in items} - files)
        if unexpected:
            raise pytest.UsageError(f"macOS shard {shard}: collected files outside plan: {unexpected[:5]}")
    ubuntu_shard = config.getoption("--ci-ubuntu-shard")
    if ubuntu_shard is not None:
        import pytest
        files = set(ubuntu_shard_files(ubuntu_shard))
        unexpected = sorted({item.nodeid.split("::", 1)[0] for item in items} - files)
        if unexpected:
            raise pytest.UsageError(f"Ubuntu shard {ubuntu_shard}: collected files outside plan: {unexpected[:5]}")
    ubuntu = ubuntu_cases()
    keep_ubuntu = config.getoption("--ci-linux-lane") == "ubuntu"
    # New cases stay in the macOS full suite until measured and added to the plan.
    selected = []
    deselected = []
    for item in items:
        belongs_on_ubuntu = case_key(item.nodeid) in ubuntu
        (selected if belongs_on_ubuntu == keep_ubuntu else deselected).append(item)
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected


class CaseEvidence:
    def __init__(self, path, lane, timing_path=None, outcomes_path=None):
        self.path = path
        self.timing_path = timing_path
        self.timings = {}
        self.outcomes_path = outcomes_path
        self.outcomes = []
        # On macOS, only the cases in this split are relevant to the gate.
        # Timing, when requested, describes every executed case on either lane.
        self.tracked = MACOS_CASES | ubuntu_cases() if lane == "macos" else None
        self.reports = []

    def pytest_runtest_logreport(self, report):
        # The controller gets the worker reports. Record the primary call or
        # a setup failure/skip that prevented it, excluding subtest reports.
        if hasattr(report, "context"):
            return
        records_outcome = report.when == "call" or (report.when == "setup" and not report.passed)
        if not records_outcome and self.timing_path is None:
            return
        case = case_key(report.nodeid)
        if self.timing_path is not None:
            # Only hashed case keys, worker IDs and phase durations: no raw
            # parameter values, captured output or fixture contents.
            worker = getattr(report, "worker_id", None) or "local"
            phases = self.timings.setdefault((case, worker), {})
            phases[report.when] = phases.get(report.when, 0.0) + report.duration
        if records_outcome and (self.tracked is None or case in self.tracked):
            self.reports.append((case, report.outcome))
        if records_outcome and self.outcomes_path is not None:
            outcome = report.outcome
            if hasattr(report, "wasxfail"):
                if report.skipped:
                    outcome = "xfailed"
                elif report.passed:
                    outcome = "xpassed"
            self.outcomes.append((case, outcome))

    def pytest_sessionfinish(self):
        self.path.write_text(json.dumps(sorted(self.reports)) + "\n", encoding="utf-8")
        if self.outcomes_path is not None:
            self.outcomes_path.write_text(json.dumps(sorted(self.outcomes)) + "\n", encoding="utf-8")
        if self.timing_path is not None:
            records = [
                [case, worker, {phase: round(seconds * 1000) for phase, seconds in sorted(phases.items())}]
                for (case, worker), phases in sorted(self.timings.items())
            ]
            self.timing_path.write_text(json.dumps(records) + "\n", encoding="utf-8")


def pytest_configure(config):
    lane = config.getoption("--ci-linux-lane")
    path = config.getoption("--ci-linux-evidence")
    if lane is None or path is None:
        import pytest
        raise pytest.UsageError("--ci-linux-lane and --ci-linux-evidence are both required")
    if config.getoption("--ci-macos-shard") is not None and lane != "macos":
        import pytest
        raise pytest.UsageError("--ci-macos-shard requires the macos lane")
    if config.getoption("--ci-ubuntu-shard") is not None and lane != "ubuntu":
        import pytest
        raise pytest.UsageError("--ci-ubuntu-shard requires the ubuntu lane")
    timing_path = config.getoption("--ci-linux-timing")
    outcomes_path = config.getoption("--ci-macos-outcomes")
    if timing_path is not None and timing_path.resolve() == path.resolve():
        import pytest
        raise pytest.UsageError("Linux timing and case evidence must use different files")
    if outcomes_path is not None and (lane != "macos" or outcomes_path.resolve() in {
        value.resolve() for value in (path, timing_path) if value is not None
    }):
        import pytest
        raise pytest.UsageError("macOS outcomes require a separate path in the macOS lane")
    if not hasattr(config, "workerinput"):
        config.pluginmanager.register(CaseEvidence(path, lane, timing_path, outcomes_path))


def main(args):
    try:
        if args == ["files"]:
            print("\n".join(sorted({case.split("::", 1)[0] for case in ubuntu_cases()})))
        elif len(args) == 2 and args[0] == "files":
            print("\n".join(ubuntu_shard_files(int(args[1]))))
        elif len(args) == 2 and args[0] in {"verify", "verify-sharded"}:
            verify_evidence(Path(args[1]), sharded=args[0] == "verify-sharded")
        elif len(args) == 2 and args[0] == "check-collected":
            print(f"All {check_collected(int(args[1]))} planned cases of shard {args[1]} are collected")
        else:
            raise ValueError("Usage: ci_linux_test_plan files [SHARD] | check-collected SHARD | verify EVIDENCE_DIR | verify-sharded EVIDENCE_DIR")
    except (OSError, ValueError) as error:
        print(f"Linux test plan failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
