"""The queue key covers immutable inputs to the fork's test plan."""

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest


def test_queue_does_not_read_the_legacy_repository_switch():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/tests.yml").read_text()
    concurrency = workflow.split("\nconcurrency:\n", 1)[1].split("\nenv:\n", 1)[0]
    assert "vars.ORRERY_CI_SHADOW" not in workflow
    for key in ("github.workflow", "github.event_name", "github.ref", "github.sha",
                "github.event.pull_request.base.sha", "github.event.pull_request.head.sha",
                "github.event_name == 'schedule' && github.run_id"):
        assert key in concurrency
    # Upstream #929: a new PR push cancels that PR's older run; other events never cancel.
    assert "github.event.pull_request.number" in concurrency
    # Only a pull request or a branch push may cancel; behaviour is checked below by evaluating the expressions.
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' || (github.event_name == 'push' && startsWith(github.ref, 'refs/heads/')) }}" in concurrency


# ---- Which runs a new event cancels, evaluated from the workflow's own expressions ----

import re


def _concurrency():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    block = workflow.split("\nconcurrency:\n", 1)[1].split("\nenv:\n", 1)[0]
    group = block.split("group: >-\n", 1)[1].split("\n  cancel-in-progress:", 1)[0]
    cancel = block.split("cancel-in-progress:", 1)[1]
    return group, cancel


def _evaluate(expression, context):
    """Run a `${{ }}` expression that uses only ||, &&, ==, format() and startsWith()."""
    body = re.search(r"\$\{\{(.*)\}\}", expression, re.S).group(1)
    body = re.sub(r"\bgithub\.([A-Za-z_.]+)", lambda m: f"G({m.group(1)!r})", body)
    body = body.replace("&&", " and ").replace("||", " or ")
    return eval("(" + body + ")", {"__builtins__": {}}, {  # noqa: S307 - the expression is this repository's own workflow text
        "G": lambda path: context.get(path, ""),
        "format": lambda template, *args: template.format(*args),
        "startsWith": lambda text, prefix: str(text).startswith(prefix),
    })


def _outcome(**event):
    context = {"workflow": "tests", "sha": "sha-new", "run_id": "7", "event.before": "old", **event}
    group, cancel = _concurrency()
    return _evaluate(group, context), _evaluate(cancel, context) is True


def test_a_pull_request_replaces_only_its_own_older_run():
    a = _outcome(event_name="pull_request", ref="refs/pull/5/merge", **{"event.pull_request.number": 5})
    b = _outcome(event_name="pull_request", ref="refs/pull/5/merge", sha="other", **{"event.pull_request.number": 5})
    c = _outcome(event_name="pull_request", ref="refs/pull/6/merge", **{"event.pull_request.number": 6})
    assert a == b and a[1] is True
    assert a[0] != c[0]


def test_a_push_replaces_only_the_older_push_to_the_same_branch():
    one = _outcome(event_name="push", ref="refs/heads/master", sha="sha-1")
    two = _outcome(event_name="push", ref="refs/heads/master", sha="sha-2")
    other = _outcome(event_name="push", ref="refs/heads/release", sha="sha-2")
    assert one == two and one[1] is True
    assert one[0] != other[0]


def test_a_push_never_shares_a_group_with_a_pull_request_or_a_schedule():
    push = _outcome(event_name="push", ref="refs/heads/master")[0]
    pull = _outcome(event_name="pull_request", ref="refs/heads/master", **{"event.pull_request.number": 1})[0]
    nightly = _outcome(event_name="schedule", ref="refs/heads/master")[0]
    assert len({push, pull, nightly}) == 3


def test_schedule_dispatch_and_tag_pushes_are_never_cancelled():
    for event in (
        dict(event_name="schedule", ref="refs/heads/master"),
        dict(event_name="workflow_dispatch", ref="refs/heads/master"),
        dict(event_name="push", ref="refs/tags/v1"),
    ):
        assert _outcome(**event)[1] is False, event
    # Each scheduled run keeps its own group, so one never replaces another.
    assert _outcome(event_name="schedule", ref="refs/heads/master", run_id="1")[0] != \
        _outcome(event_name="schedule", ref="refs/heads/master", run_id="2")[0]
    # A tag push does not share the branch push group either.
    assert _outcome(event_name="push", ref="refs/tags/v1")[0] != _outcome(event_name="push", ref="refs/heads/v1")[0]


def test_closed_pull_requests_have_their_unfinished_runs_cancelled_with_a_narrow_token():
    root = Path(__file__).resolve().parents[1]
    text = (root / ".github/workflows/cancel-closed-pr-runs.yml").read_text()
    header, jobs = text.split("\njobs:\n", 1)
    assert "types: [closed]" in header
    assert "pull_request_target" not in text
    assert "\npermissions: {}\n" in header  # nothing by default
    assert "actions: write" not in header and jobs.count("actions: write") == 1
    assert "actions/checkout" not in text  # no pull-request code is fetched or run
    assert "secrets." not in text
    # Pull-request text reaches the shell only through env, never interpolated into the script.
    script = jobs.split("run: |", 1)[1]
    assert "${{" not in script
    # The tests workflow does not start on `closed` (it would run the full matrix on every close).
    tests = (root / ".github/workflows/tests.yml").read_text()
    assert "closed" not in tests.split("\nconcurrency:", 1)[0]


def _run(run_id, **changes):
    """One entry of GitHub's workflow-run list, for pull request 42 after it closed."""
    return {"id": run_id, "event": "pull_request", "status": "queued", "head_sha": "same",
            "head_branch": "fix/a", "head_repository": {"full_name": "example/fork"},
            "pull_requests": [], "created_at": "2026-12-23T05:15:30Z", **changes}


def _cancelled_on_close(tmp_path, *runs):
    """The runs the workflow's own script cancels when pull request 42 closes."""
    if shutil.which("jq") is None or shutil.which("bash") is None:
        pytest.skip("bash and jq are required")
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/cancel-closed-pr-runs.yml").read_text()
    script = textwrap.dedent(text.split("run: |\n", 1)[1])
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": runs}))
    # `gh` answers like the API: the list is already limited to the event and commit asked for.
    gh = r'''
gh() {
  case "$*" in
    "api --paginate repos/example/fork/actions/runs?event=pull_request&head_sha=same&per_page=100"*)
      jq '.workflow_runs |= map(select(.event == "pull_request" and .head_sha == "same"))' runs.json ;;
    "api -X POST repos/example/fork/actions/runs/"*"/cancel") printf '%s\n' "$4" >> cancelled ;;
    *) printf 'unexpected gh call: %s\n' "$*" >&2; return 99 ;;
  esac
}
'''
    result = subprocess.run(["bash", "-c", gh + script], cwd=tmp_path, capture_output=True, text=True, env={
        "PATH": os.environ["PATH"], "REPO": "example/fork", "PR_NUMBER": "42", "HEAD_SHA": "same",
        "HEAD_BRANCH": "fix/a", "HEAD_REPO": "example/fork", "CLOSED_AT": "2026-12-23T05:17:35Z", "THIS_RUN": "7"})
    assert result.returncode == 0, result.stderr
    log = tmp_path / "cancelled"
    return [int(line.split("/")[-2]) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_closed_pull_request_has_its_unfinished_runs_cancelled(tmp_path):
    # GitHub lists no pull request on these runs once it has closed (#486).
    assert _cancelled_on_close(
        tmp_path, _run(1), _run(2, status="in_progress"), _run(3, pull_requests=[{"number": 42}]),
    ) == [1, 2, 3]


@pytest.mark.parametrize("other", [
    {"head_branch": "fix/b"},                                   # another branch at the same commit
    {"head_branch": "fix/b", "pull_requests": [{"number": 43}]},
    {"pull_requests": [{"number": 43}]},                        # another open pull request from this branch
    {"head_repository": {"full_name": "someone/fork"}},         # a pull request from another repository
    {"head_repository": None},                                  # whose repository is gone
    {"event": "push", "head_branch": "master"},
    {"event": "push"},
    {"event": "workflow_dispatch"},
    {"head_sha": "other"},
    {"created_at": "2026-12-23T05:17:40Z", "pull_requests": [{"number": 42}]},  # reopened
    {"status": "completed"},
    {"id": 7, "status": "in_progress"},                         # the cancelling run itself
], ids=str)
def test_closing_a_pull_request_leaves_every_other_run_alone(tmp_path, other):
    assert _cancelled_on_close(tmp_path, _run(1), {**_run(2), **other}) == [1]


def test_draft_prs_defer_expensive_jobs_and_do_not_satisfy_required_gate():
    import yaml
    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text())
    jobs = workflow["jobs"]
    for job in ("secret-service-linux", "pane-frame-replay", "portable-startup",
                "watcher-linux", "mobile-reader-browser", "portable-full-linux", "tests", "impact-shadow"):
        assert "!github.event.pull_request.draft" in jobs[job]["if"]
    assert "'draft - tests deferred' || 'selected tests passed'" in jobs["test-plan"]["name"]
    assert "always() && !github.event.pull_request.draft" in jobs["test-plan"]["if"]
    assert "ready_for_review" in workflow[True]["pull_request"]["types"]
