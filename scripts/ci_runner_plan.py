"""Verify the required CI lanes and each Python shard's completed test steps."""

import json
import os
import sys

from scripts.ci_test_scope import MACOS_TESTS
from scripts.ci_linux_test_plan import UBUNTU_SHARDS


FULL_PYTHONS = ("3.11", "3.12", "3.14")
MACOS_TEST_STEP = "Run full tests"
MACOS_BUILD_STEP = "Build and inspect agentstack-mail distribution"
MACOS_CONSOLIDATED_JOB = "tests (python 3.12, consolidated)"
MACOS_FSEVENTS_STEP = "Test atomic Mail signal renames with FSEvents"
MACOS_COMPARISON_BASELINE_STEP = "Upload split macOS comparison outcomes"
MACOS_COMPARISON_CONSOLIDATED_STEP = "Upload consolidated macOS comparison evidence"
PORTABLE_JOB_PREFIX = "portable full cases (Ubuntu, Python "
PORTABLE_TEST_STEP = "Run the migrated full cases"
SPLIT_EVIDENCE_STEP = "Upload Linux split case evidence"
PANE_TEST_STEP = "Replay real frames and the mutation matrix"
DOCS_JOB = "documentation scope and consistency"
PUBLICATION_STEP = "Check documentation and publication hygiene"
FULL_LANES = ("MACOS", "WINDOWS", "SECRET", "WATCHER", "BROWSER")
BROWSER_JOB = "mobile reader browser (Ubuntu)"
BROWSER_TEST_STEP = "Run the five mobile reader cases"
AUXILIARY_JOBS = ("native credential references (Ubuntu)",
                  "portable startup (Windows)", "mail watcher (Linux)")


def portable_job_name(shard):
    return f"{PORTABLE_JOB_PREFIX}3.12, shard {shard}/{UBUNTU_SHARDS})"


def verify(scope, shadow, event, pane_eligible, results, jobs, *, macos_comparison=False):
    if event not in {"pull_request", "push", "schedule", "workflow_dispatch"}:
        raise ValueError(f"Unknown CI event: {event!r}")
    is_pr = event == "pull_request"
    if macos_comparison and (scope != "all" or not is_pr):
        raise ValueError("The macOS comparison requires a full pull request run")
    if scope not in {"all", "docs", "pane", *MACOS_TESTS}:
        raise ValueError(f"Unknown test scope: {scope!r}")
    if (scope != "all" and not is_pr) or (scope == "pane" and not pane_eligible):
        raise ValueError(f"Scope {scope!r} is unavailable for this event or branch")
    expected_shadow = "false" if scope in {"all", "pane"} else "true"
    if shadow != expected_shadow:
        raise ValueError(f"Scope {scope!r} requires shadow={expected_shadow}, got {shadow!r}")

    expected_results = {"DOCS": "success", "PANE": "success"}
    expected_results.update(dict.fromkeys(FULL_LANES, "skipped" if scope == "pane" else "success"))
    expected_results["PORTABLE"] = "success" if scope == "all" else "skipped"
    if results != expected_results:
        raise ValueError(f"Expected lane results {expected_results}, got {results}")

    versions = FULL_PYTHONS if event in {"schedule", "workflow_dispatch"} else ("3.12",)
    expected_jobs = {f"pane frame replay (Ubuntu, Python {version})": (PANE_TEST_STEP,)
                     for version in versions}
    if scope in {"docs", "pane"}:
        expected_jobs[DOCS_JOB] = (PUBLICATION_STEP,)
    if scope != "pane":
        expected_jobs.update(dict.fromkeys(AUXILIARY_JOBS, ()))
        expected_jobs[BROWSER_JOB] = (BROWSER_TEST_STEP,)
        expected_jobs.update({f"tests (python {version})": (MACOS_TEST_STEP, MACOS_BUILD_STEP)
                              for version in versions})
    if scope == "all":
        del expected_jobs["tests (python 3.12)"]
        for shard in range(1, 5):
            steps = (MACOS_TEST_STEP, SPLIT_EVIDENCE_STEP)
            if shard == 1:
                steps += (MACOS_BUILD_STEP,)
            if macos_comparison:
                steps += (MACOS_COMPARISON_BASELINE_STEP,)
                if shard == 1:
                    steps += (MACOS_FSEVENTS_STEP,)
            expected_jobs[f"tests (python 3.12, shard {shard}/4)"] = steps
        if macos_comparison:
            expected_jobs[MACOS_CONSOLIDATED_JOB] = (
                MACOS_TEST_STEP, MACOS_BUILD_STEP, MACOS_FSEVENTS_STEP, MACOS_COMPARISON_CONSOLIDATED_STEP,
            )
        for version in versions:
            if version == "3.12":
                continue
            del expected_jobs[f"tests (python {version})"]
            for shard in (1, 2):
                steps = (MACOS_TEST_STEP,)
                if shard == 1:
                    steps += (MACOS_BUILD_STEP,)
                expected_jobs[f"tests (python {version}, shard {shard}/2)"] = steps
        for shard in range(1, UBUNTU_SHARDS + 1):
            expected_jobs[portable_job_name(shard)] = (PORTABLE_TEST_STEP, SPLIT_EVIDENCE_STEP)

    # Partial reruns can leave successful shards in a prior attempt. Keep the
    # newest record of each job, even when a previous attempt had succeeded.
    latest = {}
    for job in sorted(jobs, key=lambda job: (job["run_attempt"], job["id"])):
        latest[job["name"]] = job
    for name, steps in expected_jobs.items():
        job = latest.get(name, {})
        passed = {step["name"] for step in job.get("steps", []) if step["conclusion"] == "success"}
        if job.get("conclusion") != "success" or not set(steps) <= passed:
            raise ValueError(f"Required shard {name!r} did not pass all steps: {', '.join(steps)}")
    unexpected = [
        name for name, job in latest.items()
        if name.startswith(("tests (python ", "pane frame replay (Ubuntu, Python ", PORTABLE_JOB_PREFIX))
        and name not in expected_jobs and job.get("conclusion") != "skipped"
    ]
    if unexpected:
        raise ValueError(f"Unexpected compatibility jobs: {unexpected}")


def main():
    scope, shadow = os.environ["SCOPE"], os.environ["SHADOW"]
    results = {lane: os.environ[lane] for lane in ("DOCS", "PANE", "PORTABLE", *FULL_LANES)}
    print(f"Scope: {scope} (shadow: {shadow}). Results: {results}")
    try:
        pages = json.load(sys.stdin)
        jobs = [job for page in pages for job in page["jobs"]]
        verify(scope, shadow, os.environ["GITHUB_EVENT_NAME"],
               os.environ["PANE_ELIGIBLE"] == "true", results, jobs,
               macos_comparison=os.environ.get("MACOS_COMPARISON") == "true")
    except (ValueError, KeyError, TypeError) as error:
        print(f"Test plan failed: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
