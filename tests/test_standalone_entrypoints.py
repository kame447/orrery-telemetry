"""Direct test scripts must collect the same fixture-backed tests as pytest."""
import ast
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("filename", "test_name"), [
    ("test_await_reply.py", "test_resolved_project_key_prefers_installed_env"),
    ("test_codex_launch.py", "test_delegate_example_omits_effort_and_launcher_resolves_configured_default"),
    ("test_mail_watcher_service.py", "test_lock_owner_uid_ignores_gnu_dash_f_filesystem_noise"),
    ("test_transcript_ownership.py", "test_a_legacy_index_record_is_not_exact_authority"),
    ("test_bash32_local_selfref.py", "test_no_selfreferencing_local"),
    ("test_stat_portability.py", "test_the_lint_would_catch_the_bug_it_was_written_for"),
])
def test_standalone_collects_fixture_and_late_definitions(tmp_path, filename, test_name):
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        [sys.executable, str(ROOT / "tests" / filename), "--collect-only", "-q", "-n", "0"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"tests/{filename}::{test_name}" in result.stdout.splitlines()


def test_explicit_standalone_runners_do_not_bypass_pytest_collection():
    # The canonical entrypoint forwards arguments before any test bodies run.
    # Pure unittest modules retain their supported native entrypoint; mixed
    # modules must use pytest or the free test functions are silently omitted.
    expected = ast.parse((ROOT / "tests/test_await_reply.py").read_text(encoding="utf-8"))
    expected = next(node for node in expected.body if isinstance(node, ast.If) and
                    "__main__" in ast.unparse(node.test))
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        has_free_tests = any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                             and node.name.startswith("test_") for node in tree.body)
        for node in tree.body:
            if not isinstance(node, ast.If) or "__main__" not in ast.unparse(node.test):
                continue
            body = ast.unparse(node)
            if ("globals()" in body or "_main()" in body or
                    ("unittest.main" in body and has_free_tests) or "-m', 'pytest'" in body):
                assert ast.dump(node) == ast.dump(expected), path.name
