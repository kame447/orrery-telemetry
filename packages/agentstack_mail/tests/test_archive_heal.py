"""Startup repair for the Git audit archive."""

from __future__ import annotations

import asyncio
import logging
import multiprocessing
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from git import Git, Repo

from agentstack_mail import app, config, storage


def _settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> config.Settings:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(tmp_path / "archive"))
    monkeypatch.setenv("AGENTSTACK_MAIL_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'mail.sqlite3'}")
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_LOG_ENABLED", "false")
    config.clear_settings_cache()
    return config.get_settings()


@pytest.mark.parametrize(
    ("raw", "expected", "invalid"),
    [
        (None, None, False),
        ("", None, False),
        (" \t ", None, False),
        ("0", 0, False),
        ("-1", -1, False),
        (" 8192 ", 8192, False),
        ("1 GiB", None, True),
        ("/fixture/private-setting.txt", None, True),
    ],
)
def test_archive_warn_setting_only_reports_noninteger_values_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    raw: str | None, expected: int | None, invalid: bool,
) -> None:
    key = "AGENTSTACK_MAIL_ARCHIVE_WARN_BYTES"
    if raw is None:
        monkeypatch.delenv(key, raising=False)
    else:
        monkeypatch.setenv(key, raw)

    with caplog.at_level(logging.WARNING, logger=config.__name__):
        try:
            settings = _settings(monkeypatch, tmp_path)
            assert settings.storage.archive_warn_bytes == expected
            assert config.get_settings() is settings
        finally:
            config.clear_settings_cache()

    messages = [
        (entry.levelno, entry.getMessage()) for entry in caplog.records
        if entry.name == config.__name__
    ]
    expected_messages = [(
        logging.WARNING,
        "archive.capacity_threshold_invalid AGENTSTACK_MAIL_ARCHIVE_WARN_BYTES must be an integer byte count",
    )] if invalid else []
    assert messages == expected_messages


def _archive_with_dirty_files(tmp_path: Path) -> tuple[Repo, Path]:
    root = tmp_path / "archive"
    root.mkdir(parents=True)
    repo = Repo.init(str(root))
    attributes = root / ".gitattributes"
    tracked = root / "tracked.md"
    attributes.write_text("* text=auto\n", encoding="utf-8")
    tracked.write_text("before\n", encoding="utf-8")
    repo.index.add([".gitattributes", "tracked.md"])
    repo.index.commit("init")
    tracked.write_text("after\n", encoding="utf-8")
    (root / "untracked.md").write_text("left by a hard shutdown\n", encoding="utf-8")
    return repo, root


def test_heal_visits_each_directory_once_and_preserves_live_owners(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    nested = root / ".hidden" / "messages"
    nested.mkdir(parents=True)
    stale = nested / "stale.lock"
    stale.touch()
    owner = nested / "orphan.lock.owner.json"
    owner.touch()
    live = root / ".archive.lock"
    live.touch()
    metadata = root / ".archive.lock.owner.json"
    metadata.write_text(f'{{"pid": {os.getpid()}}}')
    scanned = []
    scandir = os.scandir

    def record(path):
        scanned.append(Path(path))
        return scandir(path)

    summary = {"locks_scanned": 0, "locks_removed": [], "metadata_removed": []}
    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", record)
        storage._heal_archive_lock_files(root, summary, include_git=True)
    assert summary == {"locks_scanned": 2, "locks_removed": [str(stale)], "metadata_removed": [str(owner)]}
    assert live.exists() and metadata.exists()
    assert not stale.exists() and not owner.exists()
    assert scanned == [root, nested.parent, nested]


def test_startup_heal_commits_untracked_and_modified_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    repo, root = _archive_with_dirty_files(tmp_path)
    before = sum(1 for _ in repo.iter_commits())

    # Recovery precedes the first ensure_archive() call on service startup.
    original_commit = storage._commit_direct

    async def checked_commit(root, settings, message, paths):
        assert repo.git.config("--local", "--get", "maintenance.auto") == "false"
        await original_commit(root, settings, message, paths)

    monkeypatch.setattr(storage, "_commit_direct", checked_commit)
    summary = asyncio.run(storage.heal_archive_locks(settings))

    assert summary["recovery_error"] is None
    assert summary["recovered_paths"] == ["tracked.md", "untracked.md"]
    assert "gc_checked" not in summary
    assert sum(1 for _ in repo.iter_commits()) == before + 1
    assert repo.head.commit.message == "chore: recover uncommitted archive files"
    assert not repo.is_dirty(untracked_files=True)
    # GC is background maintenance now; the startup heal must not run it.
    assert not (root / ".git" / storage._ARCHIVE_GC_MARKER_NAME).exists()
    repo.close()


def test_archive_gc_check_is_rate_limited_for_one_day(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, root = _archive_with_dirty_files(tmp_path)
    assert storage._check_archive_gc(root)["gc_checked"] is True
    index_before = (root / ".git" / "index").read_bytes()

    called = False

    def unexpected_gc(_root: Path) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(storage, "_run_archive_gc_auto", unexpected_gc)
    second = storage._check_archive_gc(root)

    assert second == {"gc_due": False, "gc_checked": False, "gc_error": None}
    assert called is False
    assert (root / ".git" / "index").read_bytes() == index_before
    repo.close()


def test_lifespan_does_not_wait_for_archive_gc_and_cancels_its_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    (Path(settings.storage.root) / ".git").mkdir(parents=True)
    entered = threading.Event()
    release = threading.Event()
    tasks: list[asyncio.Task[Any]] = []
    real_maintenance = storage.run_archive_gc_maintenance

    async def tracked_maintenance(settings: config.Settings) -> None:
        task = asyncio.current_task()
        assert task is not None
        tasks.append(task)
        await real_maintenance(settings)

    def slow_gc(_root: Path) -> dict[str, Any]:
        entered.set()
        release.wait(10)
        return {"gc_due": True, "gc_checked": False, "gc_error": None}

    monkeypatch.setattr(app, "run_archive_gc_maintenance", tracked_maintenance)
    monkeypatch.setattr(storage, "_check_archive_gc", slow_gc)
    monkeypatch.setattr(storage, "_ARCHIVE_GC_INTERVAL_SECONDS", 3600)

    async def run() -> None:
        started = time.monotonic()
        shutdown_started = 0.0
        try:
            async with app._lifespan_factory(settings)(None):
                # The slow fake GC has started in its worker thread, but the
                # lifespan already yielded: startup never waited for it.
                assert await asyncio.to_thread(entered.wait, 2)
                assert time.monotonic() - started < 5
                shutdown_started = time.monotonic()
            # The worker thread is still blocked in the fake GC here, so this
            # measures cancellation rather than the thread finishing.
            assert time.monotonic() - shutdown_started < 3
        finally:
            release.set()

    asyncio.run(run())
    assert len(tasks) == 1
    assert tasks[0].cancelled()


_GC_EXIT_PROBE = """
import asyncio
import threading
import time

from agentstack_mail import app, config, storage

started = threading.Event()


def slow_gc(_root):
    started.set()
    time.sleep(30)
    return {"gc_due": True, "gc_checked": False, "gc_error": None}


storage._check_archive_gc = slow_gc
config.clear_settings_cache()
settings = config.get_settings()


async def main():
    async with app._lifespan_factory(settings)(None):
        assert await asyncio.to_thread(started.wait, 5)
        await asyncio.sleep(1)


asyncio.run(main())
"""


def test_process_exit_does_not_wait_for_archive_gc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    (Path(settings.storage.root) / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["AGENTSTACK_MAIL_MANAGEMENT_SOCKET"] = ""
    # The subprocess does not inherit the checkout's sys.path from conftest.
    package_src = str(Path(__file__).resolve().parents[1] / "src")
    pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{package_src}{os.pathsep}{pythonpath}" if pythonpath else package_src
    started = time.monotonic()
    # The probe's fake GC sleeps for 30 s. A joined worker thread would keep
    # the interpreter alive until then; the timeout turns that into a clear
    # failure instead of a 30 s stall.
    subprocess.run(
        [sys.executable, "-c", _GC_EXIT_PROBE],
        env=env,
        check=True,
        timeout=20,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 10, f"process exit waited {elapsed:.1f}s for the archive GC"


def test_archive_gc_background_repeats_at_the_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    root = Path(settings.storage.root)
    (root / ".git").mkdir(parents=True)
    calls: list[Path] = []
    repeated = threading.Event()
    guard = threading.Lock()

    def fake_gc(path: Path) -> dict[str, Any]:
        with guard:
            calls.append(path)
            count = len(calls)
            if count >= 2:
                repeated.set()
        if count == 1:
            raise RuntimeError("simulated gc failure")
        return {"gc_due": True, "gc_checked": True, "gc_error": None}

    monkeypatch.setattr(storage, "_check_archive_gc", fake_gc)

    async def run() -> None:
        task = asyncio.create_task(
            storage.run_archive_gc_maintenance(settings, interval_seconds=0.05)
        )
        try:
            assert await asyncio.to_thread(repeated.wait, 5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert task.cancelled()

    asyncio.run(run())
    assert len(calls) >= 2
    assert calls[0] == root.resolve()


@pytest.mark.parametrize(
    ("threshold", "expected_level", "expected_event"),
    [
        (None, logging.INFO, "archive.capacity"),
        (0, logging.INFO, "archive.capacity"),
        (-1, logging.INFO, "archive.capacity"),
        (101, logging.INFO, "archive.capacity"),
        (100, logging.INFO, "archive.capacity"),
        (99, logging.WARNING, "archive.capacity_threshold_exceeded"),
    ],
)
def test_archive_capacity_log_level(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    threshold: int | None, expected_level: int, expected_event: str,
) -> None:
    if threshold is None:
        monkeypatch.delenv("AGENTSTACK_MAIL_ARCHIVE_WARN_BYTES", raising=False)
    else:
        monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_WARN_BYTES", str(threshold))
    settings = _settings(monkeypatch, tmp_path)
    assert settings.storage.archive_warn_bytes == threshold
    root = storage._windows_extended_path(Path(settings.storage.root).expanduser().resolve())
    original_scan = storage._archive_allocated_bytes
    owner: threading.Thread | None = None
    loop_thread = threading.current_thread()
    observed: list[tuple[int, str]] = []
    sampled = threading.Event()

    def sample(path: Path) -> tuple[int, int]:
        nonlocal owner
        if path != root:
            return original_scan(path)
        owner = threading.current_thread()
        return 100, 40

    class OwnCapacity(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            # A cancelled maintenance task may leave another capacity daemon
            # finishing. Use thread object identity, not its reusable ID.
            current = threading.current_thread()
            if record.name == storage.__name__ and (current is owner or current is loop_thread):
                message = record.getMessage()
                if message.startswith("archive.capacity"):
                    observed.append((record.levelno, message))
                    sampled.set()

    monkeypatch.setattr(storage, "_archive_allocated_bytes", sample)
    caplog.set_level(logging.INFO, logger=storage.__name__)
    logger = logging.getLogger(storage.__name__)
    capture = OwnCapacity()

    async def run() -> None:
        async def wait_for_sample() -> None:
            while not sampled.is_set():
                await asyncio.sleep(0.01)

        task = asyncio.create_task(storage.run_archive_gc_maintenance(settings))
        try:
            await asyncio.wait_for(wait_for_sample(), timeout=5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    logger.addHandler(capture)
    try:
        asyncio.run(run())
    finally:
        logger.removeHandler(capture)
        capture.close()
    assert observed == [(
        expected_level,
        f"{expected_event} allocated_bytes=100 git_allocated_bytes=40"
        f" delta_bytes=None git_delta_bytes=None warn_bytes={threshold}",
    )]


@pytest.mark.parametrize("saved, deltas", [
    (None, "delta_bytes=None git_delta_bytes=None"),
    ("damaged", "delta_bytes=None git_delta_bytes=None"),
])
def test_archive_capacity_delta_survives_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
    saved: str | None, deltas: str,
) -> None:
    monkeypatch.delenv("AGENTSTACK_MAIL_ARCHIVE_WARN_BYTES", raising=False)
    settings = _settings(monkeypatch, tmp_path)
    git_dir = Path(settings.storage.root).expanduser().resolve() / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    if saved is not None:
        (git_dir / storage._ARCHIVE_SIZE_MARKER_NAME).write_text(saved)
    monkeypatch.setattr(storage, "_check_archive_gc", lambda _root: {})
    sizes = iter([(100, 40), (130, 50)])
    monkeypatch.setattr(storage, "_archive_allocated_bytes", lambda _root: next(sizes))
    caplog.set_level(logging.INFO, logger=storage.__name__)

    async def first_sample_of_a_process() -> str:
        caplog.clear()
        task = asyncio.create_task(storage.run_archive_gc_maintenance(settings))
        try:
            async with asyncio.timeout(5):
                while not any(m.startswith("archive.capacity") for m in caplog.messages):
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        return next(m for m in caplog.messages if m.startswith("archive.capacity"))

    assert deltas in asyncio.run(first_sample_of_a_process())
    os.utime(git_dir / storage._ARCHIVE_SIZE_MARKER_NAME, (0, 0))
    assert "delta_bytes=30 git_delta_bytes=10" in asyncio.run(first_sample_of_a_process())


def test_archive_capacity_restart_waits_for_the_remaining_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    marker = Path(settings.storage.root) / ".git" / storage._ARCHIVE_SIZE_MARKER_NAME
    marker.parent.mkdir(parents=True)
    marker.write_text("100 40\n")
    now = int(time.time())
    os.utime(marker, (now, now - 3600))
    monkeypatch.setattr(storage.time, "time", lambda: now)
    events = []
    sampled = threading.Event()

    def sample(_root):
        events.append("scan")
        sampled.set()
        return 130, 50

    async def advance(seconds):
        if seconds == 23 * 3600:
            events.append("23h")
            return
        assert await asyncio.to_thread(sampled.wait, 5)
        events.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(storage, "_check_archive_gc", lambda _root: events.append("gc") or {})
    monkeypatch.setattr(storage, "_archive_allocated_bytes", sample)
    monkeypatch.setattr(storage.asyncio, "sleep", advance)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(storage.run_archive_gc_maintenance(settings))
    assert events == ["gc", "23h", "scan", 3600]


@pytest.mark.skipif(os.scandir not in os.supports_fd or not hasattr(os.stat_result, "st_blocks"),
                    reason="allocated size needs POSIX directory metadata")
def test_daily_archive_capacity_logs_allocation_deltas_and_missing_samples(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "archive"
    git_objects = root / ".git" / "objects"
    git_objects.mkdir(parents=True)
    git_file = git_objects / "object"
    git_file.write_bytes(b"x" * 8192)
    os.link(git_file, root / "hardlink")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "payload").write_bytes(b"x" * 65536)
    (root / "symlink").symlink_to(outside, target_is_directory=True)
    initial_git = sum(path.stat().st_blocks * 512 for path in (root / ".git", git_objects, git_file))
    initial_total = initial_git + root.stat().st_blocks * 512
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_WARN_BYTES", str(initial_total))
    settings = _settings(monkeypatch, tmp_path)
    assert settings.storage.archive_warn_bytes == initial_total
    scan = storage._archive_allocated_bytes
    assert scan(root) == (initial_total, initial_git)
    scans = 0
    next_size = None
    gc_calls = 0

    def fake_gc(path):
        nonlocal gc_calls
        assert path == root.resolve()
        gc_calls += 1
        if gc_calls == 1:
            return {"gc_error": "simulated independent GC failure"}
        return {"gc_checked": True}

    def sample(path):
        nonlocal scans, next_size
        scans += 1
        if scans == 2:
            raise PermissionError("path must not be included in the log")
        if scans == 3:
            # Simulate normal growth between observations outside the scan.
            (path / ".git" / "pack").write_bytes(b"p" * 65536)
            (path / "message").write_bytes(b"m" * 32768)
        result = scan(path)
        if scans == 3:
            next_size = result
        return result

    monkeypatch.setattr(storage, "_check_archive_gc", fake_gc)
    monkeypatch.setattr(storage, "_archive_allocated_bytes", sample)
    caplog.set_level(logging.INFO, logger=storage.__name__)

    def sample_messages():
        return [
            message for message in caplog.messages
            if message.startswith("archive.capacity")
            and message != "archive.capacity_missing reason=previous_scan_in_progress"
        ]

    async def run() -> None:
        async def observed_three_samples() -> None:
            while len(sample_messages()) < 3:
                await asyncio.sleep(0.01)

        task = asyncio.create_task(storage.run_archive_gc_maintenance(settings, interval_seconds=0.04))
        try:
            await asyncio.wait_for(observed_three_samples(), timeout=5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())

    messages = caplog.messages
    capacity = sample_messages()
    assert capacity[0] == (
        f"archive.capacity allocated_bytes={initial_total} git_allocated_bytes={initial_git}"
        f" delta_bytes=None git_delta_bytes=None warn_bytes={initial_total}"
    )
    assert capacity[1] == "archive.capacity_missing reason=PermissionError"
    assert all(
        r.levelno == logging.WARNING for r in caplog.records
        if r.getMessage().startswith("archive.capacity_missing")
    )
    total, git_bytes = next_size
    assert total > initial_total and git_bytes > initial_git
    assert capacity[2] == (
        f"archive.capacity_threshold_exceeded allocated_bytes={total} git_allocated_bytes={git_bytes}"
        f" delta_bytes={total - initial_total} git_delta_bytes={git_bytes - initial_git}"
        f" warn_bytes={initial_total}"
    )
    assert [m for m in messages if m.startswith("archive.gc_failed")] == [
        "archive.gc_failed simulated independent GC failure"
    ]
    assert all("path must not be included in the log" not in m for m in messages)
    assert messages.count("archive.gc_checked") >= 2


def test_slow_capacity_observation_does_not_delay_gc_or_task_cancellation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    (Path(settings.storage.root) / ".git").mkdir(parents=True)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    started_scans = []

    def blocked_scan(path):
        started_scans.append(path)
        entered.set()
        release.wait(5)
        finished.set()
        return 12, 8

    monkeypatch.setattr(storage, "_archive_allocated_bytes", blocked_scan)
    monkeypatch.setattr(storage, "_check_archive_gc", lambda _root: {"gc_checked": True})
    caplog.set_level(logging.INFO, logger=storage.__name__)

    async def run() -> None:
        async def observed_overlap() -> None:
            while "archive.capacity_missing reason=previous_scan_in_progress" not in caplog.messages:
                await asyncio.sleep(0.01)

        task = asyncio.create_task(storage.run_archive_gc_maintenance(settings, interval_seconds=0.03))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            await asyncio.wait_for(observed_overlap(), timeout=2)
            assert caplog.messages.count("archive.gc_checked") >= 2
            assert len(started_scans) == 1
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1)
            assert not finished.is_set()
        finally:
            task.cancel()
            release.set()
            assert await asyncio.to_thread(finished.wait, 2)

    asyncio.run(run())


@pytest.mark.parametrize("existing", [False, True])
def test_archive_open_disables_only_local_automatic_maintenance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, existing: bool
) -> None:
    _settings(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "false")
    config.clear_settings_cache()
    settings = config.get_settings()
    # Use an isolated global config and a separate development repository.
    global_config = tmp_path / "global.gitconfig"
    global_config.write_text("[maintenance]\n\tauto = true\n[gc]\n\tauto = 731\n")
    global_before = global_config.read_bytes()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    with Repo.init(tmp_path / "development") as unrelated:
        unrelated.git.config("--local", "maintenance.auto", "true")
        unrelated_before = (Path(unrelated.git_dir) / "config").read_bytes()
        root = Path(settings.storage.root)
        if existing:
            with Repo.init(root, mkdir=True) as seeded:
                seeded.git.config("--local", "maintenance.auto", "true")
                seeded.git.config("--local", "gc.auto", "123")
                seeded.git.config("--local", "gc.autoDetach", "true")

        async def exercise() -> None:
            try:
                _, repo = await storage.ensure_archive_root(settings)
                assert repo.git.config("--local", "--get", "maintenance.auto") == "false"
                assert repo.git.config("--get", "gc.auto") == ("123" if existing else "731")
                if existing:
                    assert repo.git.config("--local", "--get", "gc.autoDetach") == "true"
                # Reopening must not rewrite an already-correct config.
                archive_config = root / ".git" / "config"
                before = (archive_config.read_bytes(), archive_config.stat().st_mtime_ns)
                storage.clear_repo_cache()
                await storage.ensure_archive_root(settings)
                assert (archive_config.read_bytes(), archive_config.stat().st_mtime_ns) == before
            finally:
                await storage.shutdown_commit_queue()
                storage.clear_repo_cache()

        asyncio.run(exercise())
        assert global_config.read_bytes() == global_before
        assert (Path(unrelated.git_dir) / "config").read_bytes() == unrelated_before


def test_archive_gc_failure_does_not_advance_success_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo, root = _archive_with_dirty_files(tmp_path)
    marker = root / ".git" / storage._ARCHIVE_GC_MARKER_NAME

    def fail(_root):
        raise RuntimeError("gc failed")

    monkeypatch.setattr(storage, "_run_archive_gc_auto", fail)
    result = storage._check_archive_gc(root)
    assert result["gc_due"] and not result["gc_checked"]
    assert "type=RuntimeError" in result["gc_error"]
    assert not marker.exists()

    monkeypatch.setattr(storage, "_run_archive_gc_auto", lambda _root: None)
    assert storage._check_archive_gc(root)["gc_checked"] is True
    assert marker.is_file()
    repo.close()


def test_gc_retries_lock_once_under_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with Repo.init(tmp_path) as repo:
        lock = Path(repo.git_dir) / "gc.pid.lock"
        lock.touch()
        attempts = []

        def run(root: Path) -> None:
            attempts.append(root)
            assert lock.exists()
            with pytest.raises(storage.Timeout):
                with storage._archive_gc_lock(root).acquire(timeout=0):
                    pytest.fail("GC guard released during retry")
            if len(attempts) == 1:
                raise storage.GitCommandError("git", 128, stderr="another git process")

        monkeypatch.setattr(storage.time, "sleep", lambda _: None)
        monkeypatch.setattr(storage, "_run_archive_gc_auto", run)
        assert storage._check_archive_gc(tmp_path)["gc_checked"]
        assert attempts == [tmp_path, tmp_path]
        assert lock.exists()


@pytest.mark.parametrize("reason, count", [("disk_full", 1), ("lock_conflict", 2)])
def test_gc_failure_visible_without_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    reason: str, count: int,
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    root = Path(settings.storage.root)
    with Repo.init(root, mkdir=True) as repo:
        git_dir = Path(repo.git_dir)
        (git_dir / "gc.log").touch()
        (git_dir / "index.lock").touch()
        attempts = []

        def fail(path: Path) -> None:
            attempts.append(path)
            error = (f"Unable to create '{path}/corrupt/index.lock': File exists"
                     if reason == "lock_conflict" else "No space left on device")
            raise storage.GitCommandError("git", 128, stderr=error + "\nprivate-data" * 500)

        async def exercise() -> None:
            task = asyncio.create_task(storage.run_archive_gc_maintenance(settings))
            try:
                async with asyncio.timeout(5):
                    while caplog.text.count("archive.gc_failed") < count:
                        await asyncio.sleep(0.01)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task

        waits = []
        monkeypatch.setattr(storage.time, "sleep", waits.append)
        monkeypatch.setattr(storage, "_run_archive_gc_auto", fail)
        asyncio.run(exercise())
        assert len(attempts) == count and waits == [1] * (count - 1)
        messages = [m for m in caplog.messages if "archive.gc_failed" in m]
        assert len(messages) == count
        for message in messages:
            assert f"type=GitCommandError reason={reason} returncode=128" in message
            assert "gc.log=True" in message and "index.lock=True" in message
            assert "private-data" not in message and str(root) not in message and len(message) < 300
        assert not (git_dir / storage._ARCHIVE_GC_MARKER_NAME).exists()


def _run_held_gc(root, entered, release, outcome):
    # Spawned child uses the actual process lock and marker code, with a
    # controllable GC body rather than a timing-dependent large repack.
    def gc(_root):
        entered.set()
        if not release.wait(20):
            raise RuntimeError("test GC release timed out")

    storage._run_archive_gc_auto = gc
    outcome.put(storage._check_archive_gc(root))


def test_archive_gc_serializes_across_processes_and_preserves_git_locks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    repo, root = _archive_with_dirty_files(tmp_path)
    repo.index.add(["tracked.md", "untracked.md"])
    repo.index.commit("clean")
    repo.git.config("--local", "maintenance.auto", "true")
    marker = root / ".git" / storage._ARCHIVE_GC_MARKER_NAME
    ctx = multiprocessing.get_context("spawn")
    entered, release, outcome = ctx.Event(), ctx.Event(), ctx.Queue()
    process = ctx.Process(target=_run_held_gc, args=(root, entered, release, outcome))
    process.start()
    # Git owns this lock; it has no Mail owner metadata and must not be removed
    # by a competing startup heal while the first process is doing GC.
    git_lock = root / ".git" / "packed-refs.lock"
    try:
        assert entered.wait(20)
        git_lock.write_text("held by Git")
        monkeypatch.setattr(storage, "_run_archive_gc_auto",
                            lambda _root: pytest.fail("overlapping GC"))
        summary = asyncio.run(storage.heal_archive_locks(settings))
        assert summary["recovery_error"] is None
        assert "gc_checked" not in summary
        assert repo.git.config("--local", "--get", "maintenance.auto") == "false"
        storage._seed_archive_gc_marker(root)
        assert not marker.exists()
        assert git_lock.read_text() == "held by Git"
        release.set()
        assert outcome.get(timeout=20)["gc_checked"] is True
        process.join(timeout=20)
        assert process.exitcode == 0
        assert marker.is_file()
        assert storage._check_archive_gc(root)["gc_due"] is False
    finally:
        release.set()
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        outcome.close()
        outcome.join_thread()
        git_lock.unlink(missing_ok=True)
        repo.close()


@pytest.mark.parametrize("lock_name", ["HEAD.lock", "refs/heads/{branch}.lock", "config.lock", "index.lock"])
def test_startup_heal_recovers_crash_left_git_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lock_name: str
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    repo, root = _archive_with_dirty_files(tmp_path)
    with repo:
        before = repo.head.commit.hexsha
        lock = root / ".git" / lock_name.format(branch=repo.active_branch.name)
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("left by a hard shutdown")
        summary = asyncio.run(storage.heal_archive_locks(settings))
        assert not lock.exists()
        assert str(lock) in summary["locks_removed"]
        assert summary["recovery_error"] is None
        assert summary["recovered_paths"] == ["tracked.md", "untracked.md"]
        assert repo.head.commit.hexsha != before
        assert not repo.is_dirty(untracked_files=True)


def test_archive_config_write_failure_is_nonfatal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    repo, root = _archive_with_dirty_files(tmp_path)
    with repo:
        repo.git.config("--local", "maintenance.auto", "true")
        # Fail the actual Git config write, not the helper. Reopening an
        # existing archive does not heal the lock first.
        lock = root / ".git" / "config.lock"
        lock.write_text("held config lock")
        async def exercise():
            try:
                _, opened = await storage.ensure_archive_root(settings)
                assert opened.git.config("--local", "--get", "maintenance.auto") == "true"
                await storage._commit_direct(root, settings, "recover", ["tracked.md", "untracked.md"])
            finally:
                await storage.shutdown_commit_queue()
                storage.clear_repo_cache()
        asyncio.run(exercise())
        assert "archive.maintenance_config_failed" in caplog.text
        assert repo.head.commit.message == "recover"
        assert lock.exists()
        assert not repo.is_dirty(untracked_files=True)


def test_startup_config_write_failure_still_recovers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(monkeypatch, tmp_path)
    repo, root = _archive_with_dirty_files(tmp_path)
    with repo:
        repo.git.config("--local", "maintenance.auto", "true")
        config_lock = root / ".git" / "config.lock"
        config_lock.write_text("held config lock")
        try:
            with storage._archive_gc_lock(root).acquire(timeout=0):
                summary = asyncio.run(storage.heal_archive_locks(settings))
                assert config_lock.exists()
                assert summary["recovery_error"] is None
                assert summary["recovered_paths"] == ["tracked.md", "untracked.md"]
                assert "gc_checked" not in summary
            assert "archive.maintenance_config_failed" in caplog.text
            assert not repo.is_dirty(untracked_files=True)
        finally:
            storage.clear_repo_cache()


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="requires native archive commits")
def test_native_archive_commit_burst_does_not_spawn_implicit_maintenance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if sys.platform == "linux" and Git().version_info < (2, 30):
        pytest.skip("Linux uses GitPython on older Git")
    _settings(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "false")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    config.clear_settings_cache()
    settings = config.get_settings()

    def automatic_gc(trace):
        return any("run_command:" in line and
                   ("maintenance run --auto" in line or "gc --auto" in line)
                   for line in trace.read_text().splitlines())

    # Positive control: the same Git executable runs automatic maintenance
    # after an ordinary native commit when it is enabled.
    control_trace = tmp_path / "control.trace"
    with Repo.init(tmp_path / "control") as repo:
        repo.git.config("--local", "user.name", "Control")
        repo.git.config("--local", "user.email", "control@example.invalid")
        repo.git.config("--local", "maintenance.auto", "true")
        with repo.git.custom_environment(GIT_TRACE=str(control_trace)):
            repo.git.commit("--allow-empty", "--no-gpg-sign", "-m", "control")
    assert automatic_gc(control_trace)

    trace = tmp_path / "archive.trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    async def run():
        try:
            root, repo = await storage.ensure_archive_root(settings)
            # Simulate an archive whose local setting could not be written.
            repo.git.config("--local", "maintenance.auto", "true")
            for number in range(16):
                relative = f"event-{number}.md"
                (root / relative).write_text(f"mail record {number}")
                await storage._commit_direct(root, settings, f"event {number}", [relative])
            assert sum(1 for _ in repo.iter_commits()) == 17
            assert all(repo.head.commit.tree[f"event-{n}.md"].data_stream.read() ==
                       f"mail record {n}".encode() for n in range(16))
            assert not repo.is_dirty(untracked_files=True)
        finally:
            await storage.shutdown_commit_queue()
            storage.clear_repo_cache()

    asyncio.run(run())
    assert not automatic_gc(trace)

def test_stale_lock_removal_failure_keeps_owner_and_does_not_claim_success(monkeypatch, tmp_path):
    lock_path = tmp_path / "sample.lock"
    lock_path.write_text("stale")
    lock = storage.AsyncFileLock(lock_path, timeout_seconds=0, stale_timeout_seconds=0)
    lock._metadata_path.write_text('{"pid": 99999999, "created_ts": 0}')
    monkeypatch.setattr(lock, "_pid_alive", lambda _pid: False)
    original = Path.unlink

    def unlink(path, *args, **kwargs):
        if path == lock_path:
            raise PermissionError("simulated Windows sharing violation")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        assert lock._cleanup_if_stale() is False
        assert lock_path.exists()
        assert lock._metadata_path.exists()
    assert lock._cleanup_if_stale() is True
    assert not lock_path.exists()
    assert not lock._metadata_path.exists()
