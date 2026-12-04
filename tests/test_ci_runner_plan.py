import pytest
from scripts import ci_runner_plan as plan


def job(name, steps=(), conclusion="success", attempt=1):
    return {"name": name, "id": 1, "run_attempt": attempt, "conclusion": conclusion,
            "steps": [{"name": step, "conclusion": "success"} for step in steps]}


def jobs_for(event):
    versions = plan.versions_for(event)
    jobs = [job(f"tests (python {v})", [plan.MACOS_TEST_STEP, plan.MACOS_BUILD_STEP] +
                ([plan.SPLIT_EVIDENCE_STEP] if v == "3.12" else [])) for v in versions]
    return jobs + [job(plan.PORTABLE_JOB,[plan.PORTABLE_TEST_STEP,plan.SPLIT_EVIDENCE_STEP]),
                   job("native credential references (Ubuntu)"),
                   job("portable startup (Windows)"),job("mail watcher (Linux)")]


@pytest.mark.parametrize("event",["pull_request","push","schedule","workflow_dispatch"])
def test_every_required_job_and_step_must_succeed(event):
    jobs = jobs_for(event)
    results = dict.fromkeys(plan.LANES,"success")
    plan.verify(event,results,jobs)
    for i in range(len(jobs)):
        with pytest.raises(ValueError):
            plan.verify(event,results,jobs[:i]+jobs[i+1:])
    for lane in plan.LANES:
        for outcome in ("cancelled","failure","skipped"):
            with pytest.raises(ValueError):
                plan.verify(event,{**results,lane:outcome},jobs)
    for j in jobs:
        for outcome in ("cancelled","failure","skipped"):
            replacement={**j,"conclusion":outcome,"run_attempt":2}
            with pytest.raises(ValueError):
                plan.verify(event,results,[*jobs,replacement])
        for step in j["steps"]:
            replacement={**j,"steps":[s for s in j["steps"] if s!=step],"run_attempt":2}
            with pytest.raises(ValueError):
                plan.verify(event,results,[*jobs,replacement])


def test_compatibility_is_not_silently_lost():
    assert plan.versions_for("push")==("3.12",)
    assert plan.versions_for("pull_request")==("3.12",)
    for event in ("schedule","workflow_dispatch"):
        assert plan.versions_for(event)==("3.11","3.12","3.14")
    with pytest.raises(ValueError):plan.versions_for("unknown")


@pytest.mark.parametrize("version",["3.11","3.12","3.14"])
def test_workflow_splits_only_312_and_keeps_existing_test_roots(version):
    import subprocess
    from pathlib import Path
    workflow=(Path(__file__).resolve().parents[1]/".github/workflows/tests.yml").read_text()
    block=workflow.split("      - name: Run full tests\n",1)[1].split("        run: |\n",1)[1].split("      - name:",1)[0]
    script="\n".join(line[10:] for line in block.splitlines())
    stub='python3() { printf "%s\\n" "$@"; }\nPYTHON_VERSION="$1" RUNNER_TEMP=/tmp/ci-plan-test\n'
    result=subprocess.check_output(["/bin/bash","-c",stub+script,"fixture",version],text=True)
    assert ("--ci-linux-lane=macos\n" in result)==(version=="3.12")
    assert all(path+"\n" in result for path in ("tests/","integrations/","packages/agentstack_mail/tests/"))
