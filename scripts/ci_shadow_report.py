"""Compare selected and full pytest reports, including the impact shadow plan.
Report on pytest selections without changing the required test plan."""

import hashlib
import json
import os
import re
import subprocess
import sys
from html import escape
from pathlib import Path
from xml.etree import ElementTree

if __package__:
    from .ci_shard_files import discover_test_files
else:
    from ci_shard_files import discover_test_files


# A file-level hypothesis for observation only. Comments, fixtures and paths
# count as signals, but a platform branch in an imported helper can be missed.
OS_MARKER = re.compile(
    r"darwin|mac[ -]?os|macintosh|launchd|launchctl|fs[ _-]?events?|libproc|"
    r"sandbox-exec|osascript|apple[ _-]?(?:script|event)|/usr/bin/(?:security|sw_vers)|"
    r"xattr|\bACLs?\b|bash[ _-]?3[_.]?2|apfs|NFD|(?:sys|platform)\.platform|"
    r"platform\.(?:system|machine)\(|os\.uname|\buname\b|os\.name|systemd|"
    r"\blinux\b|/proc/|inotify|\bwsl2?\b|win32|\bwindows\b|/Applications/",
    re.IGNORECASE,
)


# Freeze the extra files before observing new runs. These were outside
# the reference heuristic but had previous failures or Linux skips.
EXTRA_MACOS_FILES = {
    "packages/agentstack_mail/tests/test_mail_p1_optimization.py",
    "packages/agentstack_mail/tests/test_mail_wake_param.py",
    "tests/test_codex_reservation_guard.py",
    "tests/test_dashboard_graph_poll_cost.py",
    "tests/test_dashboard_theme_bridge.py",
    "tests/test_dsh_logos.py",
    "tests/test_graph_mail_cache.py",
    "tests/test_mail_p2_health_watchdog.py",
    "tests/test_preregister_child_naming.py",
    "tests/test_reservation_conflict_http.py",
    "tests/test_resume_capability.py",
}


def macos_candidates(root: Path, files: set[str]) -> tuple[set[str], set[str], set[str]]:
    # A dependency may run on another shard. Inspect the same source set
    # everywhere, without importing test modules or following outside links.
    root = root.resolve()
    sources = {}
    for file in files | set(discover_test_files(root)):
        path = root / file
        if path.suffix == ".py" and path.is_file() and path.resolve().is_relative_to(root):
            sources[file] = path.read_text(encoding="utf-8", errors="replace")
    marked = {f for f, text in sources.items() if OS_MARKER.search(f + "\n" + text)}
    names = {Path(f).stem for f in marked}
    expanded = marked | (EXTRA_MACOS_FILES & sources.keys())
    for file in sources.keys() - expanded:
        imports = re.findall(r"(?:from|import)\s+([\w.]+)", sources[file])
        refs = {module.split(".")[-1] for module in imports}
        refs.update(re.findall(r"\btest_\w+(?=\.py)", sources[file]))
        if refs & names or Path(file).name.startswith(("test_fresh_", "test_spawn_child_", "test_codex_hook_")):
            expanded.add(file)
    return set(sources), marked, expanded


def read_report(path: Path) -> tuple[dict[tuple[str, str, str], bool], float]:
    root = ElementTree.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    results = {}
    recorded_case = False
    seconds = 0.0
    for suite in suites:
        seconds += float(suite.attrib["time"])
        for case in suite.findall("testcase"):
            recorded_case = True
            failed = case.find("failure") is not None or case.find("error") is not None
            if not failed and case.find("skipped") is not None:
                continue
            key = (case.get("file", ""), case.attrib["classname"], case.attrib["name"])
            results[key] = results.get(key, False) or failed
    if not recorded_case:
        raise ValueError("empty pytest report")
    return results, seconds


def summarize(selected: Path, full: Path) -> str:
    focused_cases, focused_time = read_report(selected)
    full_cases, full_time = read_report(full)
    if not focused_cases or not full_cases:
        raise ValueError("no executed pytest cases")
    missed = sum(failed and key not in focused_cases for key, failed in full_cases.items())
    differed = sum(failed and focused_cases.get(key) is False for key, failed in full_cases.items())
    selected_only = len(focused_cases.keys() - full_cases.keys())
    return "\n".join((
        "### macOS shadow comparison",
        "",
        "| Run | Cases | Errors or failures | Seconds |",
        "| --- | ---: | ---: | ---: |",
        f"| Selected | {len(focused_cases)} | {sum(focused_cases.values())} | {focused_time:.2f} |",
        f"| Full | {len(full_cases)} | {sum(full_cases.values())} | {full_time:.2f} |",
        "",
        f"- Full-run failures outside the selection: {missed}",
        f"- Full-run failures with a different selected result: {differed}",
        f"- Cases present only in the selected report: {selected_only}",
    ))


def macos_shadow(full: Path, root: Path = Path(".")) -> str:
    cases, _ = read_report(full)
    groups = {"OS marker": [], "No marker": [], "Unknown file": []}
    known, marked, expanded = macos_candidates(root, {key[0] for key in cases})
    outside = []
    for (file, classname, name), failed in cases.items():
        record = (failed, f"{file}::{classname}::{name}")
        if file not in known:
            groups["Unknown file"].append(record)
        elif file in marked:
            groups["OS marker"].append(record)
        else:
            groups["No marker"].append(record)
            if file not in expanded:
                outside.append(record)

    lines = ["### macOS file selection (observation only)", "",
             "| File category | Executed cases | Failures or errors |", "| --- | ---: | ---: |"]
    for group, results in groups.items():
        lines.append(f"| {group} | {len(results)} | {sum(failed for failed, _ in results)} |")
    for label, records in (("proposed", groups["No marker"]), ("expanded", outside)):
        missed = [key for failed, key in records if failed]
        lines.append(f"\nFull-run failures outside the {label} macOS selection: {len(missed)}")
        if missed:
            lines.extend(["", "<pre>", *map(escape, missed), "</pre>"])
    lines.append(f"\nExecuted cases outside the expanded macOS selection: {len(outside)}")
    return "\n".join(lines)


def public_results(full: Path) -> list[dict]:
    """Export only comparable identities, outcomes and elapsed seconds."""
    rows = []
    for case in ElementTree.parse(full).iter("testcase"):
        # Even a pytest parameter ID can contain local paths or fixture values.
        name = case.get("name", "")
        base = name.partition("[")[0]
        cls = case.get("classname", "")
        key = "\0".join((case.get("file", ""), cls, name))
        digest = hashlib.sha256(key.encode()).hexdigest()[:20]
        label = "case"
        if (re.fullmatch(r"(?:tests|integrations|packages)(?:\.[a-zA-Z_]\w*)*", cls)
                and re.fullmatch(r"test_\w+", base)):
            label = f"{cls}.{base}"
        duration = case.get("time", "0")
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", duration):
            raise ValueError("Invalid testcase duration")
        status = "passed"
        if case.find("failure") is not None or case.find("error") is not None:
            status = "failed"
        elif case.find("skipped") is not None:
            status = "skipped"
        rows.append({"name": f"{label}[{digest}]", "status": status, "seconds": float(duration)})
    if not rows:
        raise ValueError("Empty report")
    return rows


def main(selected: str, full: str) -> int:
    try:
        if selected == "--public-results":
            print(json.dumps(public_results(Path(full)), allow_nan=False))
        elif selected == "--macos-files":
            print(macos_shadow(Path(full)))
        else:
            print(summarize(Path(selected), Path(full)))
    except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        print(f"macOS shadow comparison unavailable ({type(error).__name__}).")
        return 1
    return 0


SHA = re.compile(r"[0-9a-f]{40}")
TEST_FILE = re.compile(r"(?:[A-Za-z0-9_.-]+/)*(?:test_[A-Za-z0-9_.-]+|[A-Za-z0-9_.-]+_test)\.py")
CASE_NAME = re.compile(r"[\w.:-]+(?:@[0-9a-f]{64})?")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
READ_ERRORS = (OSError, ValueError, KeyError, TypeError, ElementTree.ParseError)


def impact_revision(env):
    revision = {key: env[name] for key, name in (
        ("base_sha", "PR_BASE"), ("head_sha", "PR_HEAD"), ("checkout_sha", "GITHUB_SHA"),
        ("run_id", "GITHUB_RUN_ID"), ("run_attempt", "GITHUB_RUN_ATTEMPT"),
        ("repository", "GITHUB_REPOSITORY"), ("workflow", "GITHUB_WORKFLOW"),
    )}
    if not (all(SHA.fullmatch(revision[key]) for key in ("base_sha", "head_sha", "checkout_sha"))
            and all(re.fullmatch(r"[1-9][0-9]*", revision[key]) for key in ("run_id", "run_attempt"))
            and REPOSITORY.fullmatch(revision["repository"]) and revision["workflow"] == "tests"):
        raise ValueError("invalid impact revision")
    return revision


def verify_impact_checkout(revision):
    actual = subprocess.check_output(
        ["git", "--no-replace-objects", "rev-list", "--parents", "-n", "1", "HEAD"],
        text=True, stderr=subprocess.PIPE, timeout=20,
    ).split()
    if actual != [revision["checkout_sha"], revision["base_sha"], revision["head_sha"]]:
        raise ValueError("checkout does not match the PR merge")


def is_test_file(path):
    return (isinstance(path, str) and TEST_FILE.fullmatch(path)
            and not {".", ".."}.intersection(path.split("/")))


def is_case_key(case):
    if not isinstance(case, str):
        return False
    file, separator, name = case.partition("::")
    return bool(separator and is_test_file(file) and CASE_NAME.fullmatch(name))


def impact_candidate(path, revision, reason_codes, root=Path(".")):
    candidate = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(candidate, dict) or type(candidate.get("schema_version")) is not int
            or candidate["schema_version"] != 1):
        raise ValueError("unknown impact candidate version")
    if any(candidate.get(key) != revision[key] for key in ("base_sha", "head_sha", "checkout_sha")):
        raise ValueError("candidate revision mismatch")
    changes = candidate["changed_files"]
    if not isinstance(changes, list) or any(not isinstance(file, str) for file in changes):
        raise ValueError("invalid impact changed files")
    mode, files = candidate["mode"], candidate["test_files"]
    if mode == "selected":
        if not isinstance(files, list) or not files or any(
            not is_test_file(file) or (root / file).resolve() != root.resolve() / file
            or not (root / file).is_file() or (root / file).stat().st_size == 0
            for file in files
        ) or len(files) != len(set(files)):
            raise ValueError("invalid selected test files")
        if any(is_test_file(file) and (root / file).is_file() and file not in files for file in changes):
            raise ValueError("changed test file is missing from the candidate")
    elif mode != "all" or files is not None:
        raise ValueError("invalid impact candidate mode")
    reasons = candidate["reason_codes"]
    if (not isinstance(reasons, list) or not reasons
            or any(not isinstance(reason, str) or reason not in reason_codes for reason in reasons)):
        raise ValueError("invalid impact reason codes")
    return {"mode": mode, "test_files": files, "reason_codes": reasons}


def junit_cases(path):
    from scripts.ci_linux_test_plan import case_key

    cases, _ = read_report(path)
    records = {}
    for (file, classname, name), failed in cases.items():
        if not is_test_file(file):
            raise ValueError("JUnit case has no pytest file")
        module = file.removesuffix(".py").replace("/", ".")
        if classname == module:
            nodeid = f"{file}::{name}"
        elif classname.startswith(module + "."):
            classes = classname[len(module) + 1:].replace(".", "::")
            nodeid = f"{file}::{classes}::{name}"
        else:
            raise ValueError("JUnit testcase does not match its pytest file")
        normalized = case_key(nodeid)
        if not is_case_key(normalized) or normalized in records:
            raise ValueError("unexpected pytest case identity")
        records[normalized] = failed
    return records


def ubuntu_cases(path):
    from scripts.ci_linux_test_plan import read_reports

    records = {}
    for case, outcome in read_reports(path):
        if not is_case_key(case) or case in records:
            raise ValueError("unexpected Ubuntu pytest case identity")
        if outcome != "skipped":
            records[case] = outcome == "failed"
    return records


def collect_impact_evidence(lane, path, destination, revision, job):
    verify_impact_checkout(revision)
    cases = (junit_cases if lane.startswith("macos-") else ubuntu_cases)(path)
    evidence = {
        "revision": revision, "lane": lane, "job": job,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "cases": cases,
    }
    destination.write_text(json.dumps(evidence, sort_keys=True) + "\n", encoding="utf-8")


def unavailable_impact(revision, reasons):
    return {
        "status": "unavailable", "missing": reasons,
        "plan": {"mode": "all", "test_files": None, "reason_codes": reasons},
        "revision": revision, "known_misses": [],
    }


def summarize_impact(candidate_path, directory, revision, scope, macos_result, ubuntu_result):
    from scripts.ci_linux_test_plan import MACOS_CASES, UBUNTU_SHARDS

    try:
        verify_impact_checkout(revision)
    except (*READ_ERRORS, subprocess.SubprocessError):
        return unavailable_impact(revision, ["checkout_unverified"])
    try:
        from scripts.ci_test_impact import REASON_CODES, UNCOMPARABLE_REASON_CODES

        candidate = impact_candidate(candidate_path, revision, REASON_CODES)
    except (*READ_ERRORS, ImportError):
        return unavailable_impact(revision, ["candidate_unavailable"])
    unavailable = UNCOMPARABLE_REASON_CODES.intersection(candidate["reason_codes"])
    if unavailable:
        return unavailable_impact(revision, sorted(unavailable))

    macos = [f"macos-{shard}" for shard in range(1, 5)] if scope == "all" else ["macos-0"]
    ubuntu = [f"ubuntu-{shard}" for shard in range(1, UBUNTU_SHARDS + 1)] if scope == "all" else []
    missing = []
    if scope != "all":
        missing.append("full_split_not_scheduled")
    if macos_result != "success":
        missing.append("macos_matrix_not_successful")
    if ubuntu_result != "success":
        missing.append("ubuntu_matrix_not_successful")
    cases_by_os = {"macos": {}, "ubuntu": {}}
    for lane in macos + ubuntu:
        try:
            evidence = json.loads((directory / f"impact-{lane}.json").read_text(encoding="utf-8"))
            job = "tests" if lane.startswith("macos-") else "portable-full-linux"
            if (evidence["revision"] != revision or evidence["lane"] != lane
                    or evidence["python"] != "3.12" or evidence["job"] != job):
                raise ValueError("evidence revision or lane mismatch")
            cases = evidence["cases"]
            if not isinstance(cases, dict) or not cases or any(
                not is_case_key(case) or type(failed) is not bool for case, failed in cases.items()
            ):
                raise ValueError("empty or malformed impact evidence")
        except READ_ERRORS:
            missing.append(lane)
            continue
        lane_cases = cases_by_os[lane.split("-", 1)[0]]
        if cases.keys() & lane_cases.keys():
            missing.append(f"{lane}_duplicate_cases")
        for case, failed in cases.items():
            lane_cases[case] = lane_cases.get(case, False) or failed

    protected_files = {case.partition("::")[0] for case in MACOS_CASES}
    files = set(candidate["test_files"] or []) | protected_files

    def keep_macos_case(case):
        return candidate["mode"] == "all" or case.partition("::")[0] in files

    mac_cases = cases_by_os["macos"]
    return {
        "status": "missing" if missing else "observed",
        "missing": missing,
        "revision": revision,
        "plan": {
            **candidate, "macos_protected_files": sorted(protected_files),
            "ubuntu": "current_plan", "windows": "current_plan", "other_lanes": "current_plan",
        },
        "observed_cases": {lane: len(cases) for lane, cases in cases_by_os.items()},
        "observed_failures": {lane: sum(cases.values()) for lane, cases in cases_by_os.items()},
        "observed_macos_selected_cases": sum(map(keep_macos_case, mac_cases)),
        "known_misses": sorted(case for case, failed in mac_cases.items() if failed and not keep_macos_case(case)),
    }


def print_impact_summary(result):
    plan = result["plan"]
    print("### Test impact shadow (advisory)")
    print(f"- Candidate mode: `{plan['mode']}`. Reasons: {', '.join(plan['reason_codes'])}.")
    if plan["test_files"] is not None:
        print(f"- Candidate macOS files: {len(plan['test_files'])}. Files with protected cases are retained in full.")
    print("- Ubuntu, Windows, and dedicated test lanes retain their current plans.")
    if result["status"] != "observed":
        label = "Comparison unavailable / 比較不能" if result["status"] == "unavailable" else "Evidence missing / 欠測"
        print(f"- {label} ({', '.join(result['missing'])}). A zero-miss result cannot be determined.")
        if result["known_misses"]:
            print(f"- Known macOS failures outside the candidate: {len(result['known_misses'])}.")
        return
    print(f"- Observed cases: macOS {result['observed_cases']['macos']}, Ubuntu {result['observed_cases']['ubuntu']}.")
    print(f"- Observed macOS cases retained by the candidate: {result['observed_macos_selected_cases']}.")
    print(f"- Observed macOS failures outside the candidate: {len(result['known_misses'])}.")
    print("- Results describe only this observed evidence and do not guarantee detection of unknown regressions.")


def impact_main(args):
    try:
        revision = impact_revision(os.environ)
        if len(args) == 4 and args[0] == "impact-evidence":
            _, lane, path, output = args
            collect_impact_evidence(lane, Path(path), Path(output), revision, os.environ["GITHUB_JOB"])
        elif len(args) == 4 and args[0] == "impact-compare":
            _, path, directory, output = args
            result = summarize_impact(Path(path), Path(directory), revision,
                                      os.environ["CI_SCOPE"], os.environ["MACOS_RESULT"],
                                      os.environ["UBUNTU_RESULT"])
            Path(output).write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            print_impact_summary(result)
        else:
            raise ValueError("invalid impact shadow command")
    except (*READ_ERRORS, subprocess.SubprocessError):
        print("Test impact shadow evidence unavailable.")
        return 1
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    raise SystemExit(impact_main(args) if args and args[0].startswith("impact-") else main(*args))
