"""Conservative test scopes for the pull request workflow."""

import json
import re
import subprocess
import sys
from pathlib import Path


DOCUMENTS = {b"README.md", b"README.en.md", b"CONTRIBUTING.md", b"CHANGELOG.md"}
DOC_SUFFIXES = (b".md", b".png", b".jpg", b".jpeg", b".gif", b".webp", b".svg")
QUOTA_ADAPTERS = {
    b"dashboard/quotas/antigravity.py",
    b"dashboard/quotas/claude.py",
    b"dashboard/quotas/claude_account.py",
    b"dashboard/quotas/claude_route.py",
    b"dashboard/quotas/codex.py",
}
PANE_REPLAY_TESTS = (
    "tests/test_pane_frame_replay.py",
    "tests/test_pane_frame_mutations.py",
    "tests/test_pane_frame_redact.py",
    "tests/test_terminal_exit_guard.py",
)
PANE_REPLAY_FIXTURE = re.compile(rb"tests/fixtures/pane-frames/[a-z0-9-]+/(case\.json|frame\.ansi)")
PANE_CHANGELOG_FRAGMENT = re.compile(rb"changelog\.d/[0-9]{6}-[a-z0-9][a-z0-9-]*\.md")
MACOS_COMPARISON_PATHS = {
    b"packages/agentstack_mail/tests/test_archive_heal.py",
    b"tests/test_dashboard_claude_account_quota.py",
}
MACOS_SPLIT_CHECK = re.compile(r"tests \(python 3\.12, shard [1-4]/4\)")
# Scope only reviewed leaf code and its dedicated tests. Shared entry points,
# fixtures, contracts and dependencies keep the default full suite.
CHANGED_PATHS = {
    "quota": QUOTA_ADAPTERS,
    "mail": {
        b"packages/agentstack_mail/src/agentstack_mail/archive_cli.py",
        b"packages/agentstack_mail/tests/test_archive_cli.py",
    },
    "dashboard": {b"dashboard/chrome_readiness.py"},
    "mcp": {
        b"integrations/codex_app/src/agentstack_codex_app/mcp_server.py",
        b"integrations/codex_app/tests/test_mcp_server.py",
    },
    "hooks": {b"hooks/macos_consent_guard.py", b"tests/test_macos_consent_guard.py"},
    "provider": {
        b"dashboard/human_wait.py", b"dashboard/provider_stalls.py", b"dashboard/turn_outcome.py",
        b"dashboard/turn_stalls.py", b"tests/test_human_wait.py", b"tests/test_provider_stalls.py",
        b"tests/test_provider_stall_rearm.py", b"tests/test_turn_outcome.py", b"tests/test_turn_stalls.py",
    },
    "installer": {
        b"scripts/lib/merge_settings.py", b"scripts/lib/merge_claude_mcp.py",
        b"tests/test_claude_mcp_registration.py", b"tests/test_settings_permissions.py",
        b"tests/test_settings_removal_is_respected.py",
    },
    "os": {
        b"dashboard/wsl_anchor.py", b"scripts/lib/wslconfig.py", b"scripts/windows/owned_job.py",
        b"scripts/windows/spawn_catalog.py", b"tests/test_wsl_anchor.py", b"tests/windows/test_spawn_catalog.py",
    },
}
SCOPE_FOR_PATH = {path: scope for scope, paths in CHANGED_PATHS.items() for path in paths}

SMOKE_TESTS = (
    "tests/test_dashboard_startup.py", "tests/test_ci_test_scope.py", "tests/test_ci_shadow_report.py",
    "tests/test_docs_consistency.py", "tests/test_changelog_release.py", "tests/test_no_personal_identifiers.py",
)
MACOS_TESTS = {
    "quota": (
        "tests/test_dashboard_quota*.py", "tests/test_dashboard_claude_account_quota.py",
        "tests/test_deepseek_balance.py", "tests/test_opencode_go.py", "tests/test_credential_reasons.py",
    ),
    "mail": (
        "packages/agentstack_mail/tests/test_archive*.py",
        "packages/agentstack_mail/tests/test_native_archive_commit.py",
        "packages/agentstack_mail/tests/test_runtime_contract.py", "tests/test_fresh_install_payload.py",
    ),
    "dashboard": (
        "tests/test_spawn_v2.py", "tests/test_resume_tools_change.py", "tests/test_gemini_new_agent.py",
        "tests/test_gemini_interactive.py", "tests/test_mobile_spawn*.py",
    ),
    "mcp": (
        "integrations/codex_app/tests", "tests/test_codex_app*.py", "tests/test_child_mcp_config.py",
        "integrations/chatgpt_mcp/tests/test_chatgpt_gateway_message_e2e.py",
        "tests/test_native_child_resume.py", "tests/test_daemon_service.py", "tests/test_fresh_install_payload.py",
        "tests/test_mail_notice_measure.py", "tests/test_reservation_conflict_http.py",
        "tests/test_runtime_defaults.py", "tests/test_spawn_child_parent_lineage.py",
        "packages/agentstack_mail/tests/test_show_files.py", "packages/agentstack_mail/tests/test_fresh_*mcp.py",
    ),
    "hooks": (
        "tests/test_macos_consent_guard.py", "tests/test_llm_key_read_guard.py",
        "tests/test_gemini_interactive.py", "tests/test_runtime_defaults.py",
        "packages/agentstack_mail/tests/test_fresh_guard.py",
    ),
    "provider": (
        "tests/test_human_wait.py", "tests/test_provider_stall*.py", "tests/test_turn_*.py",
        "tests/test_harness_activity.py", "tests/test_dashboard_tmux_reuse.py",
        "tests/test_runtime_target_http.py", "tests/test_runtime_tmux_target.py",
        "tests/r2_tb_v3/test_operator_confirmation.py",
    ),
    "installer": (
        "tests/test_install*.py", "tests/test_fresh_install_payload.py", "tests/test_runtime_defaults.py",
        "tests/test_claude_mcp_registration.py", "tests/test_gemini_core_install_boundary.py",
        "tests/test_llm_key_read_guard.py", "tests/test_settings_*.py", "tests/test_*uninstall*.py",
    ),
    "os": (
        "tests/test_wsl_*.py", "tests/test_mobile_wsl.py", "tests/test_screen_http.py",
        "tests/test_gemini_new_agent.py", "tests/test_runtime_tmux_consumer.py",
        "tests/test_spawn_failure_reason.py", "tests/test_install_service_path.py",
        "packages/agentstack_mail/tests/test_service.py",
    ),
}
REGULAR_CHANGE = re.compile(rb":100644 100644 [0-9a-f]+ [0-9a-f]+ M")
DOCUMENT_ADD = re.compile(rb":000000 100644 [0-9a-f]+ [0-9a-f]+ A")


def classify(raw_diff: bytes) -> tuple[str, str]:
    """Read raw Git records with rename detection disabled."""
    records = raw_diff.split(b"\0")
    if records.pop() != b"" or not records or len(records) % 2:
        return "all", "empty or incomplete Git diff"

    focused = set()
    has_documentation = False
    added_fragments = 0
    for change, path in zip(records[::2], records[1::2]):
        # Contract and anchor tests read docs directly, including dynamic paths.
        if path.startswith(b"docs/"):
            return "all", f"contract and anchor tests use documentation: {path!r}"
        regular = REGULAR_CHANGE.fullmatch(change)
        if DOCUMENT_ADD.fullmatch(change) and PANE_CHANGELOG_FRAGMENT.fullmatch(path):
            added_fragments += 1
            continue
        doc = (path in DOCUMENTS or path == b"changelog.d/README.txt"
               or path.startswith(b"changelog.d/") and path.endswith(DOC_SUFFIXES))
        if doc and (regular or DOCUMENT_ADD.fullmatch(change)):
            has_documentation = True
            continue
        if regular and PANE_REPLAY_FIXTURE.fullmatch(path):
            focused.add("pane")
            continue
        if regular and path in SCOPE_FOR_PATH:
            focused.add(SCOPE_FOR_PATH[path])
            continue
        return "all", f"change requires full coverage: {path!r}"

    if len(focused) > 1:
        return "all", "changes span more than one test scope"
    if focused:
        scope, = focused
        if scope == "pane" and (has_documentation or added_fragments > 1):
            return "all", "pane replay allows at most one newly added release fragment"
        return scope, f"mapped {scope} inputs and reverse dependencies"
    return "docs", "documentation only"


def pull_request_scope(base: str, head: str) -> tuple[str, str]:
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        return "all", "missing or invalid PR commit IDs"
    try:
        diff = subprocess.run(
            ["git", "diff", "--raw", "--no-renames", "--no-ext-diff", "-z", f"{base}...{head}", "--"],
            check=True, stdout=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError):
        return "all", "Git could not compare the PR commits"
    return classify(diff.stdout)


def verified_pane_merge(base: str, head: str, checkout: str) -> bool:
    """Permit pane-only selection only for the exact, up-to-date merge tree."""
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head, checkout)):
        return False

    try:
        changes = exact_merge_diff(base, head, checkout)
        return changes is not None and classify(changes)[0] == "pane" and planned_scope(base, head)[0] == "pane"
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return False


def exact_merge_diff(base: str, head: str, checkout: str) -> bytes | None:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args])

    if git("rev-list", "--parents", "-n", "1", "HEAD").split() != [sha.encode("ascii") for sha in (checkout, base, head)]:
        return None
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, head]).returncode != 0:
        return None
    if git("rev-parse", "HEAD^{tree}") != git("rev-parse", f"{head}^{{tree}}"):
        return None
    return git("diff", "--raw", "--no-renames", "--no-ext-diff", "--ignore-submodules=none",
               "-z", base, checkout, "--")


def verified_macos_merge(base: str, head: str, checkout: str) -> bool:
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head, checkout)):
        return False
    try:
        changes = exact_merge_diff(base, head, checkout)
        if changes is None:
            return False
        records = changes.split(b"\0")
        if (len(records) != 3 or records[-1] != b"" or not REGULAR_CHANGE.fullmatch(records[0])
                or records[1] not in MACOS_COMPARISON_PATHS):
            return False
        pr_changes = subprocess.check_output(
            ["git", "diff", "--raw", "--no-renames", "--no-ext-diff", "--ignore-submodules=none",
             "-z", f"{base}...{head}", "--"],
        )
        return changes == pr_changes and classify(pr_changes)[0] == "all"
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return False


def eligible_macos_comparison(base: str, head: str, checkout: str) -> bool:
    """Confirm both the local merge tree and the current fork branch checks."""
    if not verified_macos_merge(base, head, checkout):
        return False
    try:
        branch = json.loads(subprocess.check_output(
            ["gh", "api", "repos/kame447/orrery-telemetry/branches/master"],
        ))
        if branch["commit"]["sha"] != base or type(branch["protected"]) is not bool:
            return False
        protection = branch["protection"] if branch["protected"] else branch.get("protection", {})
        if branch["protected"] and "required_status_checks" not in protection:
            return False
        legacy = protection.get("required_status_checks")
        if legacy is None:
            legacy = {}
        names, checks = legacy.get("contexts", []), legacy.get("checks", [])
        if not isinstance(names, list) or not isinstance(checks, list):
            return False
        contexts = [*names, *(check["context"] for check in checks)]
        pages = json.loads(subprocess.check_output(
            ["gh", "api", "--paginate", "--slurp",
             "repos/kame447/orrery-telemetry/rules/branches/master?per_page=100"],
        ))
        if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
            return False
        for page in pages:
            for rule in page:
                if rule["type"] == "required_status_checks":
                    contexts.extend(check["context"] for check in rule["parameters"]["required_status_checks"])
        return not any(MACOS_SPLIT_CHECK.search(context) for context in contexts)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError, AttributeError):
        return False


def selected_paths(scope: str, root: Path = Path(".")) -> list[str]:
    paths = set()
    for pattern in (*SMOKE_TESTS, *MACOS_TESTS[scope]):
        matches = [path for path in root.glob(pattern) if path.exists() and not path.is_symlink()]
        if not matches:
            raise ValueError(f"no selected tests matched {pattern}")
        paths.update(path.relative_to(root).as_posix() for path in matches)
    return sorted(paths)


def planned_scope(base: str, head: str, root: Path = Path(".")) -> tuple[str, str]:
    scope, reason = pull_request_scope(base, head)
    if scope == "pane" and not all((root / path).is_file() and not (root / path).is_symlink()
                                   for path in PANE_REPLAY_TESTS):
        return "all", "pane replay tests unavailable"
    if scope in MACOS_TESTS:
        try:
            selected_paths(scope, root)
        except (OSError, ValueError) as error:
            return "all", f"selected test paths unavailable: {error}"
    return scope, reason


def main(args: list[str]) -> int:
    if len(args) == 4 and args[0] == "--verify-pane-merge":
        return 0 if verified_pane_merge(*args[1:]) else 1
    if len(args) == 4 and args[0] == "--verify-macos-comparison":
        return 0 if eligible_macos_comparison(*args[1:]) else 1
    if args == ["--pane-replay-tests"]:
        print("\n".join(PANE_REPLAY_TESTS))
        return 0
    if len(args) == 3 and args[0] == "--run-selected":
        _, scope, report = args
        try:
            paths = selected_paths(scope)
        except (OSError, ValueError, KeyError) as error:
            print(f"Selected tests unavailable: {error}", file=sys.stderr)
            return 1
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-n", "auto", "--dist", "loadfile",
             f"--junitxml={report}", "-o", "junit_family=xunit1", *paths],
        ).returncode
    scope, reason = planned_scope(*args)
    print(f"Test scope {scope}: {reason}", file=sys.stderr)
    print(scope)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
