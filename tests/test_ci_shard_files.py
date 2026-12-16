"""Tests for deterministic CI pytest file sharding."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import ci_shard_files

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_real_repo_four_shards_are_disjoint_complete_and_non_empty():
    all_files = ci_shard_files.discover_test_files(REPO_ROOT)
    assert all_files == sorted(all_files)
    assert any(path.startswith("tests/") for path in all_files)
    assert any(path.startswith("integrations/") for path in all_files)
    assert any(path.startswith("packages/agentstack_mail/tests/") for path in all_files)
    assert set(ci_shard_files.EXCLUDED_FILES).isdisjoint(all_files)
    assert not any(path.startswith("tests/windows/") for path in all_files)

    shards = [ci_shard_files.select_shard(shard, 4, REPO_ROOT) for shard in range(1, 5)]
    assert all(shards)
    for i in range(4):
        for j in range(i + 1, 4):
            assert set(shards[i]).isdisjoint(shards[j])
    assert sorted(path for shard in shards for path in shard) == all_files

    weights, fallback = ci_shard_files.load_weights()
    assert shards == ci_shard_files.partition_shards(all_files, 4, weights, fallback)
    loads = [sum(weights.get(path, fallback) for path in shard) for shard in shards]
    # Assigning each intact file to a lightest shard bounds the gap by one file.
    assert max(loads) - min(loads) <= max(weights.get(path, fallback) for path in all_files)


def test_discovery_inclusions_and_exclusions(tmp_path):
    included = [
        "tests/test_alpha.py",
        "tests/nested/beta_test.py",
        "integrations/sample/tests/test_gamma.py",
        "packages/agentstack_mail/tests/delta_test.py",
    ]
    excluded = [
        "tests/windows/test_win.py",
        "tests/windows/sub/win_test.py",
        *sorted(ci_shard_files.EXCLUDED_FILES),
        "tests/__pycache__/test_cached.py",
        "tests/node_modules/test_vendor.py",
        "tests/.hidden/test_secret.py",
        "tests/._test.py",
        "tests/helper.py",
        "tests/test_notes.txt",
        "other/test_outside.py",
    ]
    for rel in (*included, *excluded):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# fixture\n")

    assert ci_shard_files.discover_test_files(tmp_path) == sorted(included)


def test_cli_outputs_shard_lines_and_rejects_invalid_args(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "scripts.ci_shard_files", "1", "4"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    lines = result.stdout.splitlines()
    assert lines == ci_shard_files.select_shard(1, 4, REPO_ROOT)

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_only.py").write_text("# fixture\n")
    empty = subprocess.run(
        [sys.executable, "-m", "scripts.ci_shard_files", "2", "2"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
    )
    assert empty.returncode != 0
    assert empty.stdout == ""


@pytest.mark.parametrize("args", [
    [],
    ["1"],
    ["1", "4", "extra"],
    ["0", "4"],
    ["5", "4"],
    ["-1", "4"],
    ["1", "0"],
    ["one", "4"],
    ["1", "four"],
])
def test_cli_fails_on_invalid_arguments(args):
    result = subprocess.run(
        [sys.executable, "-m", "scripts.ci_shard_files", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""

def test_ignore_lists_are_exact_complements_and_pane_files_are_excluded():
    full = set(ci_shard_files.discover_test_files(REPO_ROOT))
    for index in range(1, 5):
        selected = set(ci_shard_files.select_shard(index, 4, REPO_ROOT))
        result = subprocess.check_output(
            [sys.executable, "-m", "scripts.ci_shard_files", "--ignore", str(index), "4"],
            cwd=REPO_ROOT, text=True,
        )
        assert set(result.splitlines()) == full - selected
    assert ci_shard_files.EXCLUDED_FILES.isdisjoint(full)


def test_weighted_partition_preserves_files_and_balances_load():
    weights = {"a": 100, "b": 90, "c": 10, "d": 1}
    files = ["a", "b", "c", "d", "e", "a"]
    shards = ci_shard_files.partition_shards(files, 2, weights, 9)
    assert shards == ci_shard_files.partition_shards(reversed(files), 2, weights, 9)
    assert sorted(path for shard in shards for path in shard) == sorted(set(files))
    assert shards == [["a", "e"], ["b", "c", "d"]]
    loads = [sum(weights.get(path, 9) for path in shard) for shard in shards]
    assert loads == [109, 101]


@pytest.mark.parametrize("data", [
    [], {"weights": {}, "default_weight": 0},
    {"weights": {"a": True}, "default_weight": 1},
    {"weights": {"a": -1}, "default_weight": 1},
    {"weights": {"a": 0.5}, "default_weight": 1},
    {"weights": {"a": "1"}, "default_weight": 1},
    {"weights": [], "default_weight": 1},
])
def test_invalid_weight_manifest_fails_closed(tmp_path, data):
    import json
    path = tmp_path / "weights.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        ci_shard_files.load_weights(path)


def test_missing_weight_file_fails_closed(tmp_path):
    with pytest.raises(FileNotFoundError):
        ci_shard_files.load_weights(tmp_path / "absent.json")


def test_weight_file_covers_real_repo_without_changing_discovery():
    weights, fallback = ci_shard_files.load_weights()
    files = set(ci_shard_files.discover_test_files(REPO_ROOT))
    # A new or renamed file must still be assigned even without a measurement.
    partitions = ci_shard_files.partition_shards(files | {"tests/test_new.py"}, 4, weights, fallback)
    assert sum(map(len, partitions)) == len(files) + 1
    assert set().union(*(set(partition) for partition in partitions)) == files | {"tests/test_new.py"}
