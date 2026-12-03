"""Verify the current master's complete per-event CI plan."""
import json
import os
import sys

FULL_PYTHONS = ("3.11", "3.12", "3.14")
MACOS_TEST_STEP = "Run full tests"
MACOS_BUILD_STEP = "Build and inspect agentstack-mail distribution"
PORTABLE_JOB = "portable full cases (Ubuntu, Python 3.12)"
PORTABLE_TEST_STEP = "Run the migrated full cases"
SPLIT_EVIDENCE_STEP = "Upload Linux split case evidence"
LANES = ("MACOS", "PORTABLE", "SECRET", "WINDOWS", "WATCHER")


def versions_for(event):
    if event not in {"pull_request", "push", "schedule", "workflow_dispatch"}:
        raise ValueError("unknown CI event")
    return FULL_PYTHONS if event in {"schedule", "workflow_dispatch"} else ("3.12",)


def verify(event, results, jobs):
    versions = versions_for(event)
    if results != dict.fromkeys(LANES, "success"):
        raise ValueError("required CI lane missing or unsuccessful")
    expected = {f"tests (python {version})": {MACOS_TEST_STEP, MACOS_BUILD_STEP}
                for version in versions}
    expected["tests (python 3.12)"].add(SPLIT_EVIDENCE_STEP)
    expected[PORTABLE_JOB] = {PORTABLE_TEST_STEP, SPLIT_EVIDENCE_STEP}
    expected.update(dict.fromkeys(("native credential references (Ubuntu)",
                                    "portable startup (Windows)", "mail watcher (Linux)"), set()))
    latest = {}
    for job in sorted(jobs, key=lambda job: (job["run_attempt"], job["id"])):
        latest[job["name"]] = job
    for name, steps in expected.items():
        job = latest.get(name, {})
        passed = {step["name"] for step in job.get("steps", []) if step["conclusion"] == "success"}
        if job.get("conclusion") != "success" or not steps <= passed:
            raise ValueError(f"required job or step unsuccessful: {name}")
    unexpected = [name for name, job in latest.items()
                  if name.startswith("tests (python ") and name not in expected
                  and job.get("conclusion") != "skipped"]
    if unexpected:
        raise ValueError(f"unexpected compatibility jobs: {unexpected}")


def main():
    pages = json.load(sys.stdin)
    jobs = [job for page in pages for job in page["jobs"]]
    verify(os.environ["GITHUB_EVENT_NAME"], {lane: os.environ[lane] for lane in LANES}, jobs)
    print("Verified every expected CI lane and Python version.")


if __name__ == "__main__":
    main()
