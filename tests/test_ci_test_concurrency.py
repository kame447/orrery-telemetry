"""PRs replace obsolete runs; non-PR runs retain immutable input keys."""

from pathlib import Path
import re


def _concurrency():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/tests.yml").read_text()
    assert "vars.ORRERY_CI_SHADOW" not in workflow
    return workflow.split("\nconcurrency:\n", 1)[1].split("\nenv:\n", 1)[0]


def test_pr_runs_replace_only_the_same_pr():
    block = _concurrency()
    assert re.search(
        r"^  cancel-in-progress: \$\{\{ github\.event_name == 'pull_request' \}\}$",
        block, re.MULTILINE,
    )
    pr, _ = block.split("|| format(", 1)
    expression = pr.split("group: >-\n", 1)[1]
    assert re.fullmatch(
        r"\s*\$\{\{ github\.event_name == 'pull_request'\s+"
        r"&& format\('\{0\}-\{1\}-\{2\}-pull-request',\s*"
        r"github\.workflow,\s*github\.event_name,\s*github\.event\.pull_request\.number\)\s*",
        expression,
    )


def test_non_pr_runs_keep_original_immutable_key():
    block = _concurrency()
    _, other = block.split("|| format(", 1)
    expression = other.split("  cancel-in-progress:", 1)[0]
    assert re.fullmatch(
        r"'\{0\}-ubuntu-latest-windows-latest-macos-latest-\{1\}-\{2\}-\{3\}-\{4\}-\{5\}-\{6\}',\s*"
        r"github\.workflow, github\.event_name, github\.ref, github\.sha,\s*"
        r"github\.event\.pull_request\.base\.sha \|\| github\.event\.before \|\| 'full-history',\s*"
        r"github\.event\.pull_request\.head\.sha \|\| 'checkout',\s*"
        r"github\.event_name == 'schedule' && github\.run_id \|\| 'same-request'\) \}\}\s*",
        expression,
    )
