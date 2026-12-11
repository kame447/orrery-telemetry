"""Focused coverage for doctor reporting of persistent worktree leftovers."""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import sqlite3
import stat
import subprocess
import sys

import pytest

from _git_fixture import isolate_git_environment


ROOT = pathlib.Path(__file__).resolve().parents[1]
DOCTOR = ROOT / "scripts" / "doctor.sh"


def _extract_function(name: str) -> str:
    text = DOCTOR.read_text(encoding="utf-8")
    marker = f"\n{name}() {{"
    start = text.index(marker) + 1
    end = text.index("\n}\n", start) + len("\n}\n")
    return text[start:end]


def test_doctor_reports_only_unregistered_nonlive_worktrees_without_deleting(tmp_path):
    project_key = str(tmp_path / "project")
    database = tmp_path / "mail.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                name TEXT,
                retired_at TEXT
            );
            """
        )
        connection.execute("INSERT INTO projects VALUES (1, ?)", (project_key,))
        connection.executemany(
            "INSERT INTO agents VALUES (?, 1, ?, ?)",
            (
                (1, "RegisteredChild", None),
                (2, "RetiredChild", "2026-09-18T00:00:00Z"),
            ),
        )

    worktree_root = tmp_path / "worktrees"
    for name in ("LiveChild", "RegisteredChild", "RetiredChild", "OrphanChild"):
        (worktree_root / name).mkdir(parents=True)
        (worktree_root / name / "uncommitted.txt").write_text(
            "keep me\n", encoding="utf-8"
        )

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    tmux = fake_bin / "tmux"
    tmux.write_text(
        "#!/bin/bash\n"
        '[[ "$1" == "has-session" && "$2" == "-t" && "$3" == "=LiveChild" ]]\n',
        encoding="utf-8",
    )
    tmux.chmod(tmux.stat().st_mode | stat.S_IEXEC)

    script = "\n".join(
        (
            "set -euo pipefail",
            f"PYTHON_BIN={str(pathlib.Path(sys.executable))!r}",
            f"MAIL_DB_PATH={str(database)!r}",
            f"PROJECT_KEY={project_key!r}",
            f"WORKTREE_ROOT={str(worktree_root)!r}",
            f"HOME={str(tmp_path / 'home')!r}",
            _extract_function("report_orphan_worktrees"),
            "report_orphan_worktrees",
        )
    )
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:/usr/bin:/bin"
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "LiveChild" not in result.stderr
    assert "RegisteredChild" not in result.stderr
    assert str(worktree_root / "RetiredChild") in result.stderr
    assert str(worktree_root / "OrphanChild") in result.stderr
    assert "remove it manually" in result.stderr
    for name in ("LiveChild", "RegisteredChild", "RetiredChild", "OrphanChild"):
        assert (worktree_root / name / "uncommitted.txt").read_text(
            encoding="utf-8"
        ) == "keep me\n"


def test_doctor_reports_expired_resume_material_without_purging(tmp_path):
    state_dir = tmp_path / "runtime" / "child-agents"
    state_dir.mkdir(parents=True)
    expired = state_dir / "ExpiredCodex.json"
    expired.write_text(
        '{"schema_version":1,"launch_origin":"child",'
        '"agent_name":"ExpiredCodex",'
        '"resume_expires_at":"2020-01-01T00:00:00Z"}\n',
        encoding="utf-8",
    )
    future = state_dir / "FutureCodex.json"
    future.write_text(
        '{"schema_version":1,"launch_origin":"child",'
        '"agent_name":"FutureCodex",'
        '"resume_expires_at":"2999-01-01T00:00:00Z"}\n',
        encoding="utf-8",
    )
    script = "\n".join(
        (
            "set -euo pipefail",
            f"PYTHON_BIN={str(pathlib.Path(sys.executable))!r}",
            f"CHILD_STATE_DIR={str(state_dir)!r}",
            _extract_function("report_child_resume_retention"),
            "report_child_resume_retention",
        )
    )

    result = subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
    )

    assert "ExpiredCodex" in result.stderr
    assert "FutureCodex" not in result.stderr
    assert "reports only" in result.stderr
    assert expired.is_file()
    assert future.is_file()


def test_doctor_scope_note_distinguishes_global_and_configured_project(tmp_path):
    project = tmp_path / "configured project"
    invocation = tmp_path / "invocation repo"
    project.mkdir()
    invocation.mkdir()
    for scope, key, expected in (
        ("global", str(project), "worktree registration checks use the configured project key (AGENTSTACK_PROJECT_KEY)"),
        ("global", "", "no configured project key"),
        ("project", str(project), "legacy project scope requires migration"),
        ("both", str(project), "legacy project scope requires migration"),
        ("invalid", str(project), "unsupported Claude CLAUDE.md scope"),
    ):
        script = "\n".join((
            "set -euo pipefail",
            _extract_function("report_diagnostic_scope"),
            "report_diagnostic_scope",
        ))
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=invocation,
            env={"PATH": "/usr/bin:/bin", "CLAUDE_SCOPE": scope, "PROJECT_KEY": key},
            text=True, capture_output=True, check=True,
        )
        assert expected in result.stdout
        if scope == "global":
            assert "Claude managed block is checked in the user configuration" in result.stdout
            assert "$CLAUDE_CONFIG_DIR/CLAUDE.md, default ~/.claude/CLAUDE.md" in result.stdout
        assert str(project) not in result.stdout
        assert str(invocation) not in result.stdout
        assert not result.stderr


def test_doctor_scope_note_precedes_managed_block_check():
    source = DOCTOR.read_text(encoding="utf-8")
    assert source.index("\nreport_diagnostic_scope\n") < source.index(
        '\ncheck_managed_block "Claude CLAUDE.md" agentstack-claude-setup'
    )
    assert source.index("\nreport_diagnostic_scope\n") < source.index(
        "\nreport_orphan_worktrees\n"
    )


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(repo), *args],
        stderr=subprocess.PIPE,
    )


@pytest.fixture
def worktree_repositories(tmp_path, monkeypatch):
    isolate_git_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)
    install = tmp_path / "agentstack"
    managed = tmp_path / "managed worktrees"
    install.mkdir()
    managed.mkdir()
    (install / "install-state.json").write_text(
        json.dumps({"env": {"AGENTSTACK_WORKTREE_ROOT": str(managed)}}), encoding="utf-8",
    )
    (install / "env.sh").write_text(
        'echo "worktree list must bypass normal doctor" >&2\nexit 99\n',
        encoding="utf-8",
    )
    repo = tmp_path / "source repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    (repo / "modified.txt").write_text("original\n", encoding="utf-8")
    (repo / "same.txt").write_text("stable\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "initial")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    socket = tmp_path / "tmux,fixture.sock"
    monkeypatch.setenv("TMUX", f"{socket},4242,0")
    monkeypatch.setenv("FIXTURE_TMUX_SOCKET", str(socket))
    tmux = fake_bin / "tmux"
    tmux.write_text(
        '#!/bin/sh\n'
        '[ "$1" = "-S" ] && [ "$2" = "$FIXTURE_TMUX_SOCKET" ] || exit 2\n'
        '[ "$3 $4 $5" = "list-panes -a -F" ] || exit 2\n'
        '[ "${FIXTURE_TMUX_FAIL:-}" = "" ] || exit 1\n'
        'printf "%s" "${FIXTURE_TMUX_OUTPUT:-}"\n',
        encoding="utf-8",
    )
    tmux.chmod(0o700)
    monkeypatch.setenv("PATH", str(fake_bin) + os.pathsep + os.environ["PATH"])
    return repo, managed, install


def doctor_worktree_list(install, repo):
    return subprocess.run(
        ["bash", str(DOCTOR), "--install-dir", str(install), "--list-worktrees", str(repo)],
        check=True, text=True, capture_output=True,
    )


def file_snapshot(*directories):
    return {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for directory in directories
        for path in directory.rglob("*") if path.is_file() and not path.is_symlink()
    }


def test_list_worktrees_reports_only_the_source_and_preserves_indexes(
    tmp_path, monkeypatch, worktree_repositories,
):
    repo, managed, install = worktree_repositories
    active = managed / "different-worktree-name"
    idle = managed / "idle"
    outside = tmp_path / "unmanaged"
    git(repo, "worktree", "add", "-b", "active-branch", str(active))
    git(repo, "worktree", "add", "--detach", str(idle))
    git(repo, "worktree", "add", "--detach", str(outside))
    git(repo, "worktree", "lock", "--reason", "keep fixture", str(active))
    (active / "modified.txt").write_text("changed\n", encoding="utf-8")
    (idle / "untracked.txt").write_text("untracked\n", encoding="utf-8")
    # Ordinary git status would refresh the cached metadata of this clean file.
    unchanged = active / "same.txt"
    info = unchanged.stat()
    os.utime(unchanged, ns=(info.st_atime_ns, info.st_mtime_ns - 5_000_000_000))
    monkeypatch.setenv(
        "FIXTURE_TMUX_OUTPUT",
        f"AgentFixture\t0\t{active}\t{tmp_path}\n"
        f"dead-pane\t1\t{idle}\t{idle}\n",
    )

    worktrees = (repo, active, idle, outside)
    status_before = {path: git(path, "status", "--porcelain", "-z") for path in worktrees}
    files_before = file_snapshot(repo, managed, outside, install)
    indexes = {
        pathlib.Path(os.fsdecode(git(path, "rev-parse", "--path-format=absolute",
                                     "--git-path", "index").rstrip(b"\n")))
        for path in worktrees
    }
    assert len(indexes) == 4
    assert indexes <= files_before.keys()

    result = doctor_worktree_list(install, repo)
    assert not result.stderr
    assert f"Repository {str(repo.resolve())!r}" in result.stdout
    assert str(outside) not in result.stdout
    active_row = result.stdout.split(repr(str(active.resolve())) + "\n")[1].splitlines()[0]
    assert "repository=verified  branch='active-branch'" in active_row
    assert int(active_row.split("allocated_bytes=", 1)[1].split()[0]) > 0
    assert "uncommitted=yes  untracked=no  locked=yes  tmux=active" in active_row
    assert "tmux sessions: 'AgentFixture'" in result.stdout
    idle_row = result.stdout.split(repr(str(idle.resolve())) + "\n")[1].splitlines()[0]
    assert "repository=verified  branch='(detached)'" in idle_row
    assert "uncommitted=no  untracked=yes  locked=no  tmux=not-observed" in idle_row

    assert {path: git(path, "status", "--porcelain", "-z") for path in worktrees} == status_before
    assert file_snapshot(repo, managed, outside, install) == files_before


def test_list_worktrees_reports_unavailable_checks_without_side_effects(
    tmp_path, monkeypatch, worktree_repositories,
):
    repo, managed, install = worktree_repositories
    filtered = managed / "filtered"
    missing = managed / "missing"
    split = managed / "split-index"
    git(repo, "worktree", "add", "--detach", str(filtered))
    git(repo, "worktree", "add", "--detach", str(missing))
    git(repo, "worktree", "add", "--detach", str(split))
    git(split, "update-index", "--split-index")
    missing.rename(tmp_path / "moved")
    (filtered / ".gitattributes").write_text("same.txt filter=fixture\n", encoding="utf-8")
    unchanged = filtered / "same.txt"
    info = unchanged.stat()
    os.utime(unchanged, ns=(info.st_atime_ns, info.st_mtime_ns - 5_000_000_000))
    marker = tmp_path / "filter-ran"
    git(repo, "config", "filter.fixture.clean", f"touch {shlex.quote(str(marker))}; cat")
    monkeypatch.setenv("FIXTURE_TMUX_FAIL", "1")

    shared_index, = (repo / ".git").glob("worktrees/*/sharedindex.*")
    info = shared_index.stat()
    os.utime(shared_index, ns=(info.st_atime_ns, info.st_mtime_ns - 5_000_000_000))
    shared_index_before = shared_index.stat().st_mtime_ns, shared_index.read_bytes()

    result = doctor_worktree_list(install, repo)
    filtered_row = result.stdout.split(repr(str(filtered.resolve())) + "\n")[1].splitlines()[0]
    assert "repository=verified" in filtered_row
    assert "uncommitted=unknown  untracked=unknown  locked=no  tmux=unknown" in filtered_row
    missing_row = result.stdout.split(repr(str(missing.resolve())) + "\n")[1].splitlines()[0]
    assert "repository=unknown" in missing_row
    assert "allocated_bytes=unknown" in missing_row
    split_row = result.stdout.split(repr(str(split.resolve())) + "\n")[1].splitlines()[0]
    assert "repository=verified" in split_row
    assert "uncommitted=unknown  untracked=unknown" in split_row
    assert (shared_index.stat().st_mtime_ns, shared_index.read_bytes()) == shared_index_before
    assert not marker.exists()


def test_list_worktrees_marks_uninspected_submodule_changes_unknown(worktree_repositories):
    repo, managed, install = worktree_repositories
    tree = managed / "with-submodule"
    git(repo, "worktree", "add", "-b", "with-submodule", str(tree))
    git(tree, "-c", "protocol.file.allow=always", "submodule", "add", str(repo), "nested")
    git(tree, "commit", "-m", "add fixture submodule")
    (tree / "nested" / "modified.txt").write_text("changed\n", encoding="utf-8")
    (tree / "nested" / "untracked.txt").write_text("new\n", encoding="utf-8")
    assert git(tree / "nested", "status", "--porcelain", "-z") == b" M modified.txt\0?? untracked.txt\0"

    result = doctor_worktree_list(install, repo)
    assert "uncommitted=unknown  untracked=unknown" in result.stdout

    (tree / "modified.txt").write_text("known change\n", encoding="utf-8")
    (tree / "untracked.txt").write_text("known untracked file\n", encoding="utf-8")
    result = doctor_worktree_list(install, repo)
    assert "uncommitted=yes  untracked=yes" in result.stdout


def test_list_worktrees_does_not_verify_a_moved_worktree(tmp_path, worktree_repositories):
    repo, managed, install = worktree_repositories
    left = managed / "left"
    right = managed / "right"
    git(repo, "worktree", "add", "-b", "left-branch", str(left))
    git(repo, "worktree", "add", "-b", "right-branch", str(right))
    git(repo, "worktree", "lock", str(right))
    left.rename(tmp_path / "moved-left")
    right.rename(left)
    assert git(left, "symbolic-ref", "--short", "HEAD") == b"right-branch\n"

    result = doctor_worktree_list(install, repo)
    left_row = result.stdout.split(repr(str(left.resolve())) + "\n")[1].splitlines()[0]
    assert "repository=unknown  branch='unknown'" in left_row
    assert "allocated_bytes=unknown  uncommitted=unknown  untracked=unknown  locked=unknown" in left_row


def test_list_worktrees_does_not_write_user_trace2_logs(tmp_path, worktree_repositories):
    repo, managed, install = worktree_repositories
    git(repo, "worktree", "add", "--detach", str(managed / "trace-fixture"))
    config = tmp_path / ".gitconfig"
    logs = {key: tmp_path / f"{key}.log" for key in ("normalTarget", "perfTarget", "eventTarget")}
    for key, path in logs.items():
        git(repo, "config", "--file", str(config), f"trace2.{key}", str(path))
    config_before = config.stat().st_mtime_ns, config.read_bytes()

    result = doctor_worktree_list(install, repo)

    assert "repository=verified" in result.stdout
    assert not any(path.exists() for path in logs.values())
    assert (config.stat().st_mtime_ns, config.read_bytes()) == config_before
