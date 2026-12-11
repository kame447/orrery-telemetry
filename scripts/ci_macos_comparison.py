"""Compare the required split macOS run with the one-runner experiment."""

from pathlib import Path
import shutil
import sys
import tempfile

from scripts import ci_linux_test_plan, ci_shard_files


SHARDS = range(1, 5)
SUCCESSFUL_OUTCOMES = frozenset({"passed", "skipped", "xfailed", "xpassed"})


def require_files(directory, pattern, names):
    actual = {path.name for path in directory.glob(pattern) if path.is_file()}
    if actual != names:
        raise ValueError(f"{directory.name}: missing or unexpected evidence {sorted(names ^ actual)}")


def shard_outcomes(path, shard, files, ubuntu):
    records = ci_linux_test_plan.read_reports(path, outcomes=SUCCESSFUL_OUTCOMES)
    results = dict(records)
    if not results or len(results) != len(records):
        raise ValueError(f"{path.parent.name}: shard {shard} has empty or repeated case outcomes")
    if any(case in ubuntu or case.split("::", 1)[0] not in files for case in results):
        raise ValueError(f"{path.parent.name}: shard {shard} has cases outside its assignment")
    return results


def verify_comparison(split, consolidated, linux_split):
    outcomes = {f"outcomes-{shard}.json" for shard in SHARDS}
    require_files(split, "outcomes-*.json", outcomes)
    require_files(consolidated, "outcomes-*.json", outcomes)
    require_files(consolidated, "status-*.txt", {f"status-{shard}.txt" for shard in SHARDS})
    require_files(consolidated / "ledger", "macos-*.json", {f"macos-{shard}.json" for shard in SHARDS})
    require_files(consolidated / "timing", "macos-timing-*.json", {f"macos-timing-{shard}.json" for shard in SHARDS})

    ubuntu = ci_linux_test_plan.ubuntu_cases()
    total = 0
    for shard in SHARDS:
        if (consolidated / f"status-{shard}.txt").read_text(encoding="ascii").strip() != "0":
            raise ValueError(f"Consolidated macOS shard {shard} failed")
        files = set(ci_shard_files.select_shard(shard, 4))
        name = f"outcomes-{shard}.json"
        baseline = shard_outcomes(split / name, shard, files, ubuntu)
        candidate = shard_outcomes(consolidated / name, shard, files, ubuntu)
        missing = baseline.keys() - candidate.keys()
        extra = candidate.keys() - baseline.keys()
        changed = {case for case in baseline.keys() & candidate.keys() if baseline[case] != candidate[case]}
        if missing or extra or changed:
            raise ValueError(f"macOS shard {shard}: missing {len(missing)} {sorted(missing)[:3]}, "
                             f"extra {len(extra)} {sorted(extra)[:3]}, "
                             f"changed outcomes {len(changed)} {sorted(changed)[:3]}")
        total += len(baseline)

    # The standard verifier checks the candidate Mac ledgers with a fresh
    # copy of the shared Ubuntu ledgers, independent of the baseline Mac files.
    with tempfile.TemporaryDirectory() as folder:
        evidence = Path(folder)
        for shard in SHARDS:
            name = f"macos-{shard}.json"
            shutil.copyfile(consolidated / "ledger" / name, evidence / name)
        for shard in range(1, ci_linux_test_plan.UBUNTU_SHARDS + 1):
            name = f"ubuntu-{shard}.json"
            shutil.copyfile(linux_split / name, evidence / name)
        ci_linux_test_plan.verify_evidence(evidence, sharded=True)
    return total


def main(args):
    try:
        if len(args) != 3:
            raise ValueError("expected SPLIT_OUTCOMES CONSOLIDATED_ARTIFACT LINUX_SPLIT_EVIDENCE")
        cases = verify_comparison(*(Path(arg) for arg in args))
    except (OSError, ValueError) as error:
        print(f"macOS comparison failed: {error}", file=sys.stderr)
        return 1
    print(f"Both macOS layouts ran {cases} cases with identical shard assignments and outcomes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
