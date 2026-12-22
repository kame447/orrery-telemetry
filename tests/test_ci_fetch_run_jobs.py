import subprocess

import pytest

from scripts.ci_fetch_run_jobs import fetch_run_jobs


COMPLETE = b'[{"jobs":[{"id":1}]}]\n'


def launcher(*results):
    calls, sleeps = [], []
    pending = iter(results)

    def run(args, **options):
        calls.append((args, options))
        return next(pending)

    return calls, sleeps, lambda: fetch_run_jobs("fixture/project", "123", run=run, sleep=sleeps.append)


def result(status=0, *, code=1, stdout=b"discard", error=None):
    if not status and error is None:
        return subprocess.CompletedProcess([], 0, COMPLETE, b"")
    stderr = error if error is not None else f"gh: Server Error (HTTP {status})\n".encode()
    return subprocess.CompletedProcess([], code, stdout, stderr)


def test_same_paginated_get_and_original_bytes_on_success():
    calls, sleeps, fetch = launcher(result())
    assert fetch() == COMPLETE
    assert sleeps == []
    assert calls == [(
        ["gh", "api", "--method", "GET", "--paginate", "--slurp",
         "repos/fixture/project/actions/runs/123/jobs?filter=all&per_page=100"],
        {"capture_output": True, "check": False},
    )]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_only_final_successful_pages_are_returned(status):
    failed = result(status, stdout=b'[{"jobs":[{"id":999}]}]')
    calls, sleeps, fetch = launcher(failed, result())
    assert fetch() == COMPLETE
    assert len(calls) == 2 and calls[0] == calls[1]
    assert sleeps == [1]


def test_third_transient_failure_fails_closed_without_an_extra_attempt():
    calls, sleeps, fetch = launcher(result(502), result(503), result(504))
    with pytest.raises(RuntimeError, match="HTTP 504"):
        fetch()
    assert len(calls) == 3
    assert sleeps == [1, 2]


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 501])
def test_other_http_statuses_do_not_retry(status):
    calls, sleeps, fetch = launcher(result(status))
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        fetch()
    assert len(calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("failed", [
    result(502, code=4),
    result(error=b"local failure, mentioning HTTP 502"),
    result(error=b"gh: Server Error (HTTP 502)\nother failure"),
])
def test_local_or_ambiguous_failures_do_not_retry(failed):
    calls, sleeps, fetch = launcher(failed)
    with pytest.raises(RuntimeError):
        fetch()
    assert len(calls) == 1
    assert sleeps == []
