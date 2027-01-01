"""Which CI runs the fork cancels: older pushes to a branch, and runs of closed pull requests."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import textwrap

import pytest


def _concurrency():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text()
    block = workflow.split("\nconcurrency:\n", 1)[1].split("\nenv:\n", 1)[0]
    group = block.split("group: >-\n", 1)[1].split("\n  cancel-in-progress:", 1)[0]
    cancel = block.split("cancel-in-progress:", 1)[1]
    return group, cancel


def _evaluate(expression, context):
    """Run a `${{ }}` expression that uses only ||, &&, ==, format() and startsWith()."""
    body = re.search(r"\$\{\{(.*)\}\}", expression, re.S).group(1)
    body = re.sub(r"\b(?:github\.|(?=vars\.))([A-Za-z_.]+)", lambda m: f"G({m.group(1)!r})", body)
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


@pytest.mark.parametrize("head_changes,event_changes,rerun,pr_changes,original_kind", [
    ({"ref": "fix/other"}, {}, False, {}, "exact"),
    ({"repo": {"full_name": "another/fork"}}, {}, False, {}, "exact"),
    ({"repo": None}, {}, False, {}, "exact"),
    ({}, {}, True, {}, "exact"),
    ({"ref": None}, {}, False, {}, "exact"),
    ({"ref": ...}, {}, False, {}, "exact"),
    ({"repo": ...}, {}, False, {}, "exact"),
    ({"repo": {}}, {}, False, {}, "exact"),
    ({}, {"HEAD_REPO": ""}, False, {}, "exact"),
    ({}, {"HEAD_REPO": None}, False, {}, "exact"),
    ({"repo": {"full_name": ""}}, {"HEAD_REPO": ""}, False, {}, "exact"),
    ({"ref": ""}, {"BRANCH": ""}, False, {}, "exact"),
    ({"sha": ""}, {"HEAD_SHA": ""}, False, {}, "exact"),
    ({}, {"HEAD_SHA": None}, False, {}, "exact"),
    ({}, {}, False, {"number": 43, "base": {"ref": "release"}}, "exact"),
    ({}, {}, False, {"base": {"ref": "release"}}, "exact"),
    ({}, {}, False, {"base": {"sha": "c" * 40}}, "exact"),
    ({"repo": {"id": 12, "full_name": "example/fork"}}, {}, False, {}, "exact"),
    ({}, {}, False, {}, "empty"),
    ({}, {}, False, {}, "missing"),
    ({}, {}, False, {}, "no-base"),
    ({}, {}, False, {}, "ambiguous"),
], ids=["other-branch", "other-fork", "removed-repo", "same-head",
        "null-ref", "missing-ref", "missing-repo", "missing-full-name",
        "empty-event-repo", "missing-event-repo", "empty-matching-repo",
        "empty-matching-ref", "empty-matching-sha", "missing-event-sha",
        "closed-other-pr", "retargeted-base", "advanced-base", "different-repo-id",
        "empty-original", "missing-original", "incomplete-original", "ambiguous-original"])
def test_unacquired_rerun_requires_the_same_source_head(head_changes, event_changes, rerun,
                                                        pr_changes, original_kind):
    if shutil.which("jq") is None or shutil.which("bash") is None:
        pytest.skip("bash and jq are required")
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/rerun-unacquired.yml").read_text()
    script = textwrap.dedent(workflow.split("run: |\n", 1)[1])
    gh = r'''
gh() {
  case "$*" in
    "api --paginate repos/example/telemetry/actions/runs/77/jobs?per_page=100&filter=latest "*)
      printf '%s\n' '{"jobs":[{"id":11,"name":"runner","conclusion":"cancelled","steps":[]}]}' | jq -r "$5" ;;
    "api repos/example/telemetry/check-runs/11/annotations "*)
      printf '%s\n' '[{"message":"The job was not acquired by Runner within multiple attempts"}]' | jq -r "$4" ;;
    "api --paginate repos/example/telemetry/pulls?state=open&per_page=100")
      printf '%s\n' SYNTHETIC_QUERY >&2
      printf '%s\n' "$SYNTHETIC_PRS" ;;
    "api --paginate repos/example/telemetry/pulls?state=open&per_page=100 --jq "*)
      printf '%s\n' "$SYNTHETIC_PRS" | jq -r "$5" ;;
    "run rerun 77 --repo example/telemetry --failed")
      printf '%s\n' SYNTHETIC_RERUN ;;
    *) printf 'unexpected fake gh route\n' >&2; return 99 ;;
  esac
}
# Only the old script's integer page count needs bc. This fixture keeps the
# regression red even on a host where bc is not installed.
bc() {
  local expression
  IFS= read -r expression
  [[ "$expression" =~ ^[0-9]+(\+[0-9]+)*$ ]] || return 98
  printf '%s\n' "$((expression))"
}
'''
    sha = "a" * 40
    head = {"sha": sha, "ref": "fix/a", "repo": {"id": 11, "full_name": "example/fork"}}
    base = {"sha": "b" * 40, "ref": "master", "repo": {"id": 22}}
    original = {"number": 42, "head": {"sha": sha, "ref": "fix/a", "repo": {"id": 11}},
                "base": base}
    for key, value in head_changes.items():
        if value is ...:
            head.pop(key, None)
        else:
            head[key] = value
    pr = {"number": 42, "head": head, "base": {**base}}
    for key, value in pr_changes.items():
        pr[key] = {**pr[key], **value} if key == "base" else value
    env = {"PATH": os.environ["PATH"], "REPO": "example/telemetry",
           "RUN_ID": "77", "HEAD_SHA": sha, "EVENT": "pull_request",
           "BRANCH": "fix/a", "HEAD_REPO": "example/fork",
           "SYNTHETIC_PRS": json.dumps([pr])}
    original_cases = {"exact": [original], "empty": [], "no-base": [{**original, "base": None}],
                      "ambiguous": [original, {**original, "number": 43}]}
    if original_kind != "missing":
        env["RUN_PULL_REQUESTS"] = json.dumps(original_cases[original_kind])
    for key, value in event_changes.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    result = subprocess.run(["bash", "--noprofile", "--norc", "-c", gh + script],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert ("SYNTHETIC_RERUN" in result.stdout.splitlines()) is rerun
    assert ("SYNTHETIC_QUERY" in result.stderr.splitlines()) == (
        original_kind == "exact" and all(env.get(key) for key in ("HEAD_SHA", "BRANCH", "HEAD_REPO")))
