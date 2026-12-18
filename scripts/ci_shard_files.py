"""Deterministic duration-balanced pytest test-file sharding for CI."""

import json
import os
import sys
from pathlib import Path

if __package__:
    from .ci_test_scope import PANE_REPLAY_TESTS
else:
    from ci_test_scope import PANE_REPLAY_TESTS

SEARCH_ROOTS = ("tests", "integrations", "packages/agentstack_mail/tests")
EXCLUDED_DIRS = frozenset({"__pycache__", "node_modules"})

# These files already run on Ubuntu in the fork.
EXCLUDED_FILES = frozenset(PANE_REPLAY_TESTS)
EXCLUDED_PREFIXES = ("tests/windows/",)
# Advisory per-file phase milliseconds from recorded successful full CI runs.
# The discovered file set and exact OS-lane case plan, not weights, define coverage.
WEIGHTS_FILE = Path(__file__).with_name("ci_macos_shard_weights.json")


def load_weights(path: Path = WEIGHTS_FILE) -> tuple[dict[str, int], int]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid macOS shard weights")
    weights = data.get("weights")
    fallback = data.get("default_weight")
    if (type(fallback) is not int or fallback <= 0 or not isinstance(weights, dict)
        or any(not isinstance(key, str) or type(value) is not int or value <= 0
               for key, value in weights.items())):
        raise ValueError("Invalid macOS shard weights")
    return weights, fallback


def partition_shards(files, total: int, weights: dict[str, int], default_weight: int) -> list[list[str]]:
    """Assign intact files by longest estimated duration first, with stable ties."""
    if total < 1:
        raise ValueError(f"invalid total shards {total}")
    unique = set(files)
    costs = {path: weights.get(path, default_weight) for path in unique}
    bins: list[list[str]] = [[] for _ in range(total)]
    loads = [0] * total
    for path in sorted(costs, key=lambda name: (-costs[name], name)):
        index = min(range(total), key=lambda i: (loads[i], len(bins[i]), i))
        bins[index].append(path)
        loads[index] += costs[path]
    return bins


def discover_test_files(root: Path = Path(".")) -> list[str]:
    root = Path(root)
    files: set[str] = set()
    for rel_root in SEARCH_ROOTS:
        base = root / rel_root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            current = Path(dirpath)
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".") and d not in EXCLUDED_DIRS
                and f"{(current / d).relative_to(root).as_posix()}/" not in EXCLUDED_PREFIXES
            )
            for name in filenames:
                if name.startswith(".") or not name.endswith(".py"):
                    continue
                if not (name.startswith("test_") or name.endswith("_test.py")):
                    continue
                path = current / name
                rel = path.relative_to(root).as_posix()
                if rel not in EXCLUDED_FILES and not rel.startswith(EXCLUDED_PREFIXES) and path.is_file():
                    files.add(rel)
    return sorted(files)


def select_shard(shard: int, total: int, root: Path = Path(".")) -> list[str]:
    if total < 1 or shard < 1 or shard > total:
        raise ValueError(f"invalid shard {shard}/{total}")
    weights, fallback = load_weights()
    return partition_shards(discover_test_files(root), total, weights, fallback)[shard - 1]


def main(args: list[str], root: Path = Path(".")) -> int:
    ignore = len(args) == 3 and args[0] == "--ignore"
    if ignore:
        args = args[1:]
    if len(args) != 2:
        print("usage: python -m scripts.ci_shard_files [--ignore] <shard> <total>", file=sys.stderr)
        return 2
    try:
        shard, total = int(args[0]), int(args[1])
        selected = select_shard(shard, total, root)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if not selected:
        print(f"error: shard {shard}/{total} is empty", file=sys.stderr)
        return 1
    if ignore:
        selected = sorted(set(discover_test_files(root)) - set(selected))
    if selected:
        sys.stdout.write("\n".join(selected) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
