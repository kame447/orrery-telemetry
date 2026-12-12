"""Report a conservative, advisory test plan for an exact Git comparison."""

import ast
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys

from scripts.ci_test_scope import PANE_CHANGELOG_FRAGMENT, PANE_REPLAY_FIXTURE, PANE_REPLAY_TESTS, SMOKE_TESTS


UNCOMPARABLE_REASON_CODES = frozenset({
    "invalid_revision", "unverified_checkout", "invalid_diff", "git_error",
    "missing_test", "unavailable_review_record",
})
REASON_CODES = UNCOMPARABLE_REASON_CODES | frozenset({
    "empty_diff", "unclassified_change", "protected_path", "os_contract",
    "shared_fixture", "dynamic_dependency", "multiple_domains", "unsupported_change",
    "unverified_dependency", "reviewed_test_leaf", "reviewed_fixture",
})


_SHA = re.compile(r"[0-9a-f]{40}")
_RAW_CHANGE = re.compile(rb":([0-7]{6}) ([0-7]{6}) [0-9a-f]{40} ([0-9a-f]{40}) ([A-Z])")
_REPO_PATH = re.compile(rb"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
_PYTEST_FILE = re.compile(r"(?:tests|integrations|packages/agentstack_mail/tests)/"
                          r"(?:[A-Za-z0-9_.-]+/)*(?:test_[A-Za-z0-9_]+|[A-Za-z0-9_]+_test)\.py")
_REGULAR_BLOB = re.compile(rb"100644 blob [0-9a-f]{40} +[1-9][0-9]*\t(.+)")

_REVIEW_RECORD = "scripts/ci_test_impact_reviewed.json"
_SELECTOR = "scripts/ci_test_impact.py"
_SELECTOR_TESTS = {"tests/test_ci_test_impact.py", "tests/test_ci_test_impact_regressions.py"}
_TERMINAL_TEST = "tests/test_terminal_state.py"
_TERMINAL_CASE = "test_codex_accepts_wrapped_task_name_with_percentage_left"
_REVIEWED_IMPORTS = {"__future__", "dashboard.terminal_state", "pytest"}
_DYNAMIC_LOADER_NAMES = {
    "__import__", "compile", "eval", "exec", "exec_module", "import_module",
    "getattr", "importlib", "run_path", "run_module", "runpy", "spec_from_file_location",
}
_OS_PATHS = {
    "dashboard/wsl_anchor.py", "scripts/lib/wslconfig.py",
    "tests/test_wsl_anchor.py", "tests/test_mobile_wsl.py",
}
_DYNAMIC_PATHS = {"dashboard/chrome_readiness.py", "dashboard/index.html"}
_TEST_READER_PATHS = ("tests/", "integrations/", "packages/agentstack_mail/tests/")
_DYNAMIC_IMPORT = r"(^|[^[:alnum:]_])(__import__|importlib|runpy|eval|exec)([^[:alnum:]_]|$)"


class FullCoverage(ValueError):
    """A plan could not establish the prerequisites for narrow coverage."""


@dataclass(frozen=True)
class Change:
    path: str
    old_mode: str
    new_mode: str
    new_blob: str
    status: str


def parse_changes(raw: bytes) -> tuple[Change, ...]:
    if not raw:
        return ()
    records = raw.split(b"\0")
    if records.pop() != b"" or len(records) % 2:
        raise FullCoverage("invalid_diff")
    changes = []
    paths = set()
    for record, path in zip(records[::2], records[1::2]):
        match = _RAW_CHANGE.fullmatch(record)
        if (not match or not _REPO_PATH.fullmatch(path)
                or any(part in {b".", b".."} for part in path.split(b"/"))
                or path.startswith(b"-") or path in paths):
            raise FullCoverage("invalid_diff")
        paths.add(path)
        old_mode, new_mode, new_blob, status = (field.decode("ascii") for field in match.groups())
        changes.append(Change(path.decode("ascii"), old_mode, new_mode, new_blob, status))
    return tuple(sorted(changes, key=lambda change: change.path))


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", root, *args],
        stderr=subprocess.PIPE, timeout=20,
    )


def read_changes(base: str, head: str, checkout: str, root: Path) -> tuple[Change, ...]:
    if not all(_SHA.fullmatch(sha) for sha in (base, head, checkout)):
        raise FullCoverage("invalid_revision")

    if checkout == head:
        # An explicit head checkout is usable for historical analysis when it
        # contains the base. Otherwise use the two-parent CI merge commit.
        if _git(root, "merge-base", base, head).strip() != base.encode("ascii"):
            raise FullCoverage("unverified_checkout")
    elif _git(root, "rev-list", "--parents", "-n", "1", checkout).split() != [
        value.encode("ascii") for value in (checkout, base, head)
    ]:
        raise FullCoverage("unverified_checkout")

    tested_changes = _diff(root, base, checkout)
    if checkout != head:
        # A conflicted or otherwise altered merge may silently drop a changed
        # test. Compare the PR's test changes with the actual tested delta.
        proposal = _diff(root, f"{base}...{head}")
        changed_tests = {(item.path, item.new_blob) for item in proposal if _PYTEST_FILE.fullmatch(item.path)}
        if not changed_tests <= {(item.path, item.new_blob) for item in tested_changes}:
            raise FullCoverage("unverified_checkout")
    return tested_changes


def _diff(root: Path, *revisions: str) -> tuple[Change, ...]:
    raw = _git(root, "diff", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "--no-textconv",
               "-z", *revisions, "--")
    return parse_changes(raw)


def _verified_blobs(root: Path, checkout: str, paths: set[str], reason: str) -> list[str]:
    expected = sorted(paths)
    raw = _git(root, "ls-tree", "--full-tree", "-r", "-z", "-l", checkout, "--",
               *(f":(literal){file}" for file in expected))
    entries = raw.split(b"\0")
    if entries.pop() != b"":
        raise FullCoverage(reason)
    actual = []
    for entry in entries:
        match = _REGULAR_BLOB.fullmatch(entry)
        if not match:
            raise FullCoverage(reason)
        actual.append(match[1].decode("ascii"))
    if sorted(actual) != expected:
        raise FullCoverage(reason)
    return expected


def validated_test_files(root: Path, checkout: str, candidates: set[str]) -> list[str]:
    """Accept only existing, nonempty regular pytest files in the tested tree."""
    if not candidates or any(not _PYTEST_FILE.fullmatch(path)
                             or any(part in {".", ".."} for part in path.split("/"))
                             for path in candidates):
        raise FullCoverage("missing_test")
    return _verified_blobs(root, checkout, candidates, "missing_test")


def _block_reason(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if path in _OS_PATHS or path.startswith(("tests/windows/", "scripts/windows/")):
        return "os_contract"
    if (path.startswith((".github/", "bin/", "docs/", "hooks/", "scripts/"))
            or name in {"pytest.ini", "pyproject.toml", "setup.py", "setup.cfg", "uv.lock", "__init__.py"}
            or re.search(r"(?:^|[_-])(auth|credential|permission|reservation|secret)[_.-]", name)):
        return "protected_path"
    if name == "conftest.py" or ("/fixtures/" in path and not _fixture_domain(path)):
        return "shared_fixture"
    if path in _DYNAMIC_PATHS or path.endswith((".html", ".js", ".mjs", ".cjs")):
        return "dynamic_dependency"
    return None


def _fixture_domain(path: str) -> str | None:
    if PANE_REPLAY_FIXTURE.fullmatch(path.encode()):
        return "pane"
    return None


def _literal_test_shape(root: Path, revision: str) -> str:
    """Review the terminal test's imports and compare code apart from literal values."""
    try:
        tree = ast.parse(_git(root, "show", f"{revision}:{_TERMINAL_TEST}"))
    except (SyntaxError, ValueError, RecursionError):
        raise FullCoverage("unverified_dependency") from None

    cases = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == _TERMINAL_CASE]
    if len(cases) != 1:
        raise FullCoverage("unverified_dependency")

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _DYNAMIC_LOADER_NAMES:
            raise FullCoverage("dynamic_dependency")
        if isinstance(node, ast.Attribute) and node.attr in _DYNAMIC_LOADER_NAMES:
            raise FullCoverage("dynamic_dependency")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = {name.name for name in node.names} if isinstance(node, ast.Import) else {node.module}
            if modules & _DYNAMIC_LOADER_NAMES:
                raise FullCoverage("dynamic_dependency")
            if not modules <= _REVIEWED_IMPORTS or getattr(node, "level", 0):
                raise FullCoverage("unverified_dependency")
    # Only literals inside the reviewed test body may vary. Imports,
    # parametrization, IDs, markers, other cases, and the body structure
    # remain part of the comparison.
    for statement in cases[0].body:
        for node in ast.walk(statement):
            if isinstance(node, ast.Constant):
                node.value = type(node.value).__name__
    try:
        return ast.dump(tree)
    except RecursionError:
        raise FullCoverage("unverified_dependency") from None


def _verify_named_readers(root: Path, revision: str, token: str, readers: set[str]) -> None:
    """Reject an additional literal reader, including one already in the base."""
    try:
        raw = _git(root, "grep", "-l", "-z", "-F", "-e", token, revision, "--", "*.py")
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return
        raise
    prefix = revision.encode() + b":"
    entries = raw.split(b"\0")
    if entries.pop() != b"":
        raise FullCoverage("unverified_dependency")
    allowed = {prefix + path.encode() for path in readers | {_SELECTOR} | _SELECTOR_TESTS}
    if not set(entries) <= allowed:
        raise FullCoverage("unverified_dependency")


def _paths(value: object) -> set[str]:
    if not isinstance(value, list) or any(
        not isinstance(path, str)
        or not path.isascii()
        or not _REPO_PATH.fullmatch(path.encode())
        or any(part in {".", ".."} for part in path.split("/"))
        for path in value
    ):
        raise ValueError("invalid review paths")
    paths = set(value)
    if len(paths) != len(value):
        raise ValueError("invalid review paths")
    return paths


def _reject_unresolved_test_readers(root: Path, reviewed: str, base: str, retained: set[str]) -> None:
    # A new or changed test can consume a registered input via an indirect
    # loader. Search only changed test sources that the candidate would omit.
    if reviewed == base:
        return
    changed = _git(root, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff",
                   "--no-textconv", "--diff-filter=AMT", reviewed, base, "--", *_TEST_READER_PATHS)
    possible_readers = [
        f":(literal){path}" for path in changed.decode("utf-8", errors="surrogateescape").split("\0")
        if path.endswith(".py") and path not in retained
    ]
    if not possible_readers:
        return
    try:
        _git(root, "grep", "-l", "-E", "-e", _DYNAMIC_IMPORT, base, "--", *possible_readers)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return
        raise
    raise FullCoverage("dynamic_dependency")


def _reviewed_tests(
    root: Path, base: str, domain: str, related_files: set[str],
) -> tuple[set[str], set[str]]:
    """Verify the base review record and the dependencies of every selected file."""
    expected_tests = {"terminal": {_TERMINAL_TEST}, "pane": set(PANE_REPLAY_TESTS)}
    try:
        _verified_blobs(root, base, {_REVIEW_RECORD}, "unavailable_review_record")
        policy = json.loads(_git(root, "show", f"{base}:{_REVIEW_RECORD}"))
        version, revision = policy["schema_version"], policy["revision"]
        if (type(version) is not int or version != 1 or not _SHA.fullmatch(revision)
                or _git(root, "cat-file", "-t", revision).strip() != b"commit"):
            raise ValueError("invalid review revision or version")
        always = _paths(policy["always_test_files"])
        shared = _paths(policy["shared_dependencies"])
        if not set(SMOKE_TESTS) <= always or not shared:
            raise ValueError("incomplete shared review coverage")
        if not isinstance(policy["groups"], dict) or not set(policy["groups"]) <= set(expected_tests):
            raise ValueError("invalid review groups")
        groups = {}
        for name, group in policy["groups"].items():
            tests = _paths(group["test_files"])
            if tests != expected_tests[name]:
                raise ValueError("invalid reviewed tests")
            groups[name] = (tests, _paths(group["additional_tests"]), _paths(group["dependencies"]))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise FullCoverage("unavailable_review_record") from None

    if domain not in groups:
        raise FullCoverage("unverified_dependency")
    tests, extra_tests, dependencies = groups[domain]
    additional = always | extra_tests
    closure = tests | additional | shared | dependencies | related_files
    raw = _git(root, "diff", "--raw", "--no-renames", "--no-ext-diff", "--no-textconv",
               revision, base, "--", *(f":(literal){path}" for path in sorted(closure)))
    if raw:
        raise FullCoverage("unverified_dependency")
    _reject_unresolved_test_readers(root, revision, base, tests | additional | _SELECTOR_TESTS)
    return tests, additional


def _select(changes: tuple[Change, ...], base: str, checkout: str, root: Path) -> tuple[str, list[str]]:
    if not changes:
        raise FullCoverage("empty_diff")
    for change in changes:
        if reason := _block_reason(change.path):
            raise FullCoverage(reason)

    domains = set()
    fixture_blobs = set()
    fragments = 0
    for change in changes:
        path = change.path
        if (change.status, change.old_mode, change.new_mode) == ("A", "000000", "100644") and (
            PANE_CHANGELOG_FRAGMENT.fullmatch(path.encode())
        ):
            # A single new release note is covered by the existing smoke tests.
            fragments += 1
            continue
        if (change.status, change.old_mode, change.new_mode) != ("M", "100644", "100644"):
            raise FullCoverage("unsupported_change")
        if domain := _fixture_domain(path):
            domains.add(domain)
            fixture_blobs.add(path)
            if domain == "pane":
                case_dir = path.rsplit("/", 1)[0]
                fixture_blobs.update(f"{case_dir}/{name}" for name in ("case.json", "frame.ansi"))
        elif path == _TERMINAL_TEST:
            domains.add("terminal")
        elif path.endswith(".py"):
            raise FullCoverage("unverified_dependency")
        else:
            raise FullCoverage("unclassified_change")

    if len(domains) > 1:
        raise FullCoverage("multiple_domains")
    if not domains:
        raise FullCoverage("unclassified_change")
    if fragments > 1:
        raise FullCoverage("unsupported_change")
    domain, = domains
    if domain == "terminal":
        if _literal_test_shape(root, base) != _literal_test_shape(root, checkout):
            raise FullCoverage("unverified_dependency")
        token, reason = "test_terminal_state", "reviewed_test_leaf"
        named_readers = {_TERMINAL_TEST}
    else:
        _verified_blobs(root, checkout, fixture_blobs, "unverified_dependency")
        token, reason = "pane-frames", "reviewed_fixture"
        named_readers = {"tests/test_pane_frame_replay.py", "scripts/ci_test_scope.py",
                         "tests/test_ci_test_scope.py"}
    tests, additional = _reviewed_tests(root, base, domain, fixture_blobs)
    for revision in (base, checkout):
        _verify_named_readers(root, revision, token, named_readers | tests | additional)
    changed_tests = {change.path for change in changes if _PYTEST_FILE.fullmatch(change.path)}
    candidates = tests | additional
    if not changed_tests <= candidates:
        raise FullCoverage("missing_test")
    return reason, validated_test_files(root, checkout, candidates)


def plan(base: str, head: str, checkout: str, root: Path = Path(".")) -> dict:
    result = {
        "schema_version": 1,
        "base_sha": base,
        "head_sha": head,
        "checkout_sha": checkout,
        "mode": "all",
        "reason_codes": [],
        "changed_files": [],
        "test_files": None,
    }
    try:
        changes = read_changes(base, head, checkout, root)
        result["changed_files"] = [change.path for change in changes]
        reason, files = _select(changes, base, checkout, root)
    except (OSError, subprocess.SubprocessError):
        result["reason_codes"] = ["git_error"]
    except FullCoverage as error:
        result["reason_codes"] = [str(error)]
    else:
        result.update(mode="selected", reason_codes=[reason], test_files=files)
    return result


def main(args: list[str]) -> int:
    if len(args) != 3:
        print("Usage: python -m scripts.ci_test_impact BASE_SHA HEAD_SHA CHECKOUT_SHA", file=sys.stderr)
        return 2
    print(json.dumps(plan(*args), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
