"""Read workflow evidence for the existing test-plan verifier."""

import os
import re
import subprocess
import sys
import time


_TRANSIENT = {502, 503, 504}
_GH_HTTP = re.compile(rb"gh: [^\r\n]* \(HTTP ([1-5][0-9]{2})\)")


def fetch_run_jobs(repository, run_id, *, run=subprocess.run, sleep=time.sleep):
    """Retry only an explicitly reported transient HTTP failure on this GET."""
    # filter=all grows with every rerun, and a full page of 100 answers HTTP 502.
    # --paginate still reads every page.
    path = f"repos/{repository}/actions/runs/{run_id}/jobs?filter=all&per_page=30"
    args = ["gh", "api", "--method", "GET", "--paginate", "--slurp", path]
    for attempt in (1, 2, 3):
        result = run(args, capture_output=True, check=False)
        if result.returncode == 0:
            return result.stdout
        matched = _GH_HTTP.fullmatch(result.stderr.strip())
        status = int(matched[1]) if matched else None
        # Discard all pages from failed commands. Never run the verifier on them.
        if attempt == 3 or result.returncode != 1 or status not in _TRANSIENT:
            detail = f"HTTP {status}" if status else f"gh exit {result.returncode}"
            raise RuntimeError(f"Could not read workflow jobs: {detail}")
        print(f"Workflow jobs API returned HTTP {status}; retrying.", file=sys.stderr)
        sleep(attempt)


if __name__ == "__main__":
    try:
        pages = fetch_run_jobs(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"])
    except (OSError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
    sys.stdout.buffer.write(pages)
