"""The queue key covers immutable inputs to the fork's test plan."""

from pathlib import Path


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
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in concurrency
