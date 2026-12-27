from __future__ import annotations

import io
import json
import os
from queue import Queue
import subprocess
import sys
import threading
import time

import pytest

from dashboard import claude_quota_observe
from dashboard.quotas import build_default_service
from dashboard.quotas import claude as claude_quota
from dashboard.quotas import codex as codex_quota
from dashboard.quotas.antigravity import AntigravityQuotaProvider
from dashboard.quotas.base import QuotaBucket, QuotaSnapshot
from dashboard.quotas.codex import CodexQuotaProvider, _read_response
from dashboard.quotas.service import QuotaService
from dashboard.terminal_state import _CTX_RE


def _ok(provider: str) -> QuotaSnapshot:
    return QuotaSnapshot(
        provider=provider,
        source=f"{provider}-fixture",
        observed_at=1000,
        status="ok",
        buckets=(
            QuotaBucket.from_remaining(
                id="five-hour",
                label="5h",
                scope="account",
                remaining_percent=75,
                window_seconds=18000,
                resets_at=1200,
            ),
        ),
    )


def test_a_temporary_read_failure_is_shown_with_its_reason():
    """A provider that cannot be read *right now* keeps a row with its reason."""

    class FailingProvider:
        provider_name = "codex"
        source_name = "fixture"
        ttl_seconds = 60

        def read(self):
            raise RuntimeError("sign in required")

    payload = QuotaService([FailingProvider()], clock=lambda: 1000.0).read_all()

    assert [(row["provider"], row["status"], row["reason"]) for row in payload["providers"]] == [
        ("codex", "unavailable", "provider_read_failed"),
    ]


def test_default_service_lists_only_providers_with_a_reader():
    """The general rule from #676: no reader, no row."""
    service = build_default_service()
    names = {provider.provider_name for provider in service.providers}
    assert "antigravity" in names
    assert all(callable(getattr(provider, "read", None)) for provider in service.providers)


def test_codex_adapter_accepts_injected_transport_without_spawning_process():
    calls: list[tuple[str, float]] = []

    def reader(command: str, *, timeout: float):
        calls.append((command, timeout))
        return {
            "rateLimits": {
                "limitId": "codex",
                "primary": {
                    "usedPercent": 20,
                    "windowDurationMins": 300,
                    "resetsAt": 2000,
                },
            }
        }

    provider = CodexQuotaProvider(command="codex-fixture", timeout=4.25, reader=reader)
    snapshot = provider.read()

    assert calls == [("codex-fixture", 4.25)]
    assert snapshot.status == "ok"
    assert snapshot.buckets[0].label == "5h"
    assert snapshot.buckets[0].remaining_percent == 80.0


def test_codex_transport_matches_documented_headerless_jsonl(monkeypatch):
    class RecordingStdin:
        def __init__(self) -> None:
            self.chunks: list[str] = []
            self.closed = False

        def write(self, value: str) -> int:
            self.chunks.append(value)
            return len(value)

        def flush(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class FakeProcess:
        def __init__(self) -> None:
            self.stdin = RecordingStdin()
            self.stdout = io.StringIO(
                '{"id":1,"result":{"userAgent":"test"}}\n'
                '{"id":2,"result":{"rateLimits":{"limitId":"codex","primary":'
                '{"usedPercent":20,"windowDurationMins":300,"resetsAt":2000}}}}\n'
            )
            self.returncode: int | None = None

        def poll(self):
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0

        def wait(self, timeout=None) -> int:
            self.returncode = 0
            return 0

        def kill(self) -> None:
            self.returncode = -9

    process = FakeProcess()
    monkeypatch.setattr(codex_quota.subprocess, "Popen", lambda *args, **kwargs: process)

    result = codex_quota._read_app_server_rate_limits("codex-fixture", timeout=1)
    wire = [json.loads(line) for line in "".join(process.stdin.chunks).splitlines()]

    assert result["rateLimits"]["primary"]["windowDurationMins"] == 300
    assert [message["method"] for message in wire] == [
        "initialize",
        "initialized",
        "account/rateLimits/read",
    ]
    assert all("jsonrpc" not in message for message in wire)


def test_codex_response_reader_ignores_notifications():
    responses: Queue[str | None] = Queue()
    responses.put('{"method":"account/rateLimits/updated"}\n')
    responses.put('{"id":2,"result":{"rateLimits":{}}}\n')

    assert _read_response(responses, 2, time.monotonic() + 1) == {"rateLimits": {}}


def test_claude_observer_concurrent_writes_are_atomic(tmp_path, monkeypatch):
    target = tmp_path / "claude-quota.json"
    monkeypatch.setenv("AGENTSTACK_CLAUDE_QUOTA_SNAPSHOT", str(target))
    errors: list[BaseException] = []

    def writer(used: int) -> None:
        try:
            claude_quota_observe._write_snapshot(
                {"five_hour": {"used_percentage": used, "resets_at": 2000}}
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(used,)) for used in range(10, 60, 10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["rate_limits"]["five_hour"]["used_percentage"] in {10, 20, 30, 40, 50}
    assert list(tmp_path.glob(".claude-quota.json.*.tmp")) == []
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600


def test_claude_observer_uses_the_stable_model_id_when_it_is_available():
    snapshot = claude_quota.parse_claude_statusline(
        {"rate_limits": {"model_scoped": [{
            "model_id": "claude-fable-5-1",
            "display_name": "Fable",
            "utilization": 0.67,
        }]}},
        observed_at=1000,
    )

    assert snapshot.buckets[0].id == "model-claude-fable-5-1"
    assert snapshot.buckets[0].label == "Fable"


class _BlockingProvider:
    provider_name = "codex"
    source_name = "fixture"
    ttl_seconds = 1

    def __init__(self, entered: threading.Event, release: threading.Event):
        self.entered = entered
        self.release = release
        self.calls = 0

    def read(self) -> QuotaSnapshot:
        self.calls += 1
        self.entered.set()
        if not self.release.wait(timeout=3):
            raise RuntimeError("test release timeout")
        return _ok(self.provider_name)


def test_concurrent_poll_does_not_wait_or_launch_duplicate_provider():
    entered = threading.Event()
    release = threading.Event()
    provider = _BlockingProvider(entered, release)
    service = QuotaService([provider], clock=lambda: 1000.0)
    worker = threading.Thread(target=service.read_all, daemon=True)
    worker.start()
    try:
        assert entered.wait(timeout=1)
        result = service.read_all()["providers"][0]
        assert result["status"] == "unavailable"
        assert result["reason"] == "refresh_in_progress"
        assert provider.calls == 1
        assert worker.is_alive()
    finally:
        release.set()
        worker.join(timeout=4)
    assert not worker.is_alive()


def test_codex_silent_real_subprocess_times_out_and_is_reaped(monkeypatch):
    native_popen = subprocess.Popen
    children = []

    def popen(argv, **kwargs):
        child = native_popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            **kwargs,
        )
        children.append(child)
        return child

    monkeypatch.setattr(codex_quota.subprocess, "Popen", popen)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        codex_quota._read_app_server_rate_limits("fake-codex", timeout=0.2)
    assert time.monotonic() - started < 5
    assert children[0].poll() is not None
    assert children[0].stdin.closed
    assert children[0].stdout.closed


@pytest.mark.parametrize("value", [True, False, 1.5, "300", float("inf"), -1, 0])
def test_codex_invalid_duration_does_not_manufacture_window(value):
    snapshot = codex_quota.parse_codex_rate_limits(
        {"rateLimits": {"primary": {"windowDurationMins": value, "usedPercent": 20}}},
        observed_at=1000,
    )
    assert snapshot.status == "unavailable"
    assert snapshot.buckets == ()


def _observe(argv, payload, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENTSTACK_CLAUDE_QUOTA_SNAPSHOT", str(tmp_path / "claude-quota.json"))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload.encode())))
    code = claude_quota_observe.main(argv)
    return code, capsys.readouterr()


def _status_line_script(tmp_path, record_to=None):
    """A stand-in for the operator's own status line, runnable on any platform."""
    script = tmp_path / "mine.py"
    body = "import sys\ndata = sys.stdin.read()\n"
    if record_to is not None:
        body += f"open({str(record_to)!r}, 'w', encoding='utf-8').write(data)\n"
    body += "sys.stdout.write('MY LINE')\n"
    script.write_text(body, encoding="utf-8")
    return [sys.executable, str(script)]


def test_observer_wrapping_a_status_line_passes_the_payload_through(tmp_path, monkeypatch, capsys):
    """--exec must observe only: the operator keeps their own status line."""
    seen = tmp_path / "seen.json"
    payload = json.dumps({"rate_limits": {"five_hour": {"used_percentage": 10, "resets_at": 5}}})

    code, captured = _observe(
        ["--exec", *_status_line_script(tmp_path, seen)], payload, tmp_path, monkeypatch, capsys)

    assert code == 0
    assert captured.out == "MY LINE"
    assert json.loads(seen.read_text(encoding="utf-8")) == json.loads(payload)
    snapshot = json.loads((tmp_path / "claude-quota.json").read_text(encoding="utf-8"))
    assert snapshot["rate_limits"]["five_hour"]["used_percentage"] == 10


def test_observer_keeps_the_status_line_when_the_payload_is_unreadable(tmp_path, monkeypatch, capsys):
    code, captured = _observe(
        ["--exec", *_status_line_script(tmp_path)], "not json", tmp_path, monkeypatch, capsys)

    assert code == 0
    assert captured.out == "MY LINE"
    assert not (tmp_path / "claude-quota.json").exists()


def test_observer_preserves_crlf_and_non_utf8_bytes(tmp_path):
    snapshot = tmp_path / "quota.json"
    script = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.stderr.buffer.write(b'\\xff\\r\\n')"
    payload = b'{\r\n"model":{"id":"\xff"},"rate_limits":{"five_hour":{"used_percentage":10}}\r\n}\r\n'
    observed = subprocess.run(
        [sys.executable, claude_quota_observe.__file__, "--exec", sys.executable, "-c", script],
        input=payload, capture_output=True, timeout=10,
        env={**os.environ, "AGENTSTACK_RUNTIME_DIR": str(tmp_path), "AGENTSTACK_CLAUDE_QUOTA_SNAPSHOT": str(snapshot)},
    )
    assert (observed.returncode, observed.stdout, observed.stderr) == (0, payload, b"\xff\r\n")
    assert json.loads(snapshot.read_text())["rate_limits"]["five_hour"]["used_percentage"] == 10


def test_observer_without_exec_still_prints_its_own_line(tmp_path, monkeypatch, capsys):
    payload = json.dumps({"model": {"display_name": "Opus"},
                          "rate_limits": {"five_hour": {"used_percentage": 40, "resets_at": 5}}})

    code, captured = _observe([], payload, tmp_path, monkeypatch, capsys)

    assert code == 0
    assert captured.out.strip() == "[Opus] | 5h 60% left"


def test_observer_prints_the_context_percentage_claude_reports(tmp_path, monkeypatch, capsys):
    payload = json.dumps({"model": {"display_name": "Opus"},
                          "context_window": {"used_percentage": 42.6},
                          "rate_limits": {"five_hour": {"used_percentage": 40, "resets_at": 5}}})

    code, captured = _observe([], payload, tmp_path, monkeypatch, capsys)

    assert code == 0
    assert captured.out.strip() == "[Opus] | ctx: 43% used | 5h 60% left"
    match = _CTX_RE.search(captured.out)
    assert match is not None and match.group(1) == "43"


@pytest.mark.parametrize("used", [0, 100])
def test_observer_keeps_context_readings_at_the_boundaries(tmp_path, monkeypatch, capsys, used):
    payload = json.dumps({"context_window": {"used_percentage": used}})

    _, captured = _observe([], payload, tmp_path, monkeypatch, capsys)

    assert captured.out.strip() == f"[Claude] | ctx: {used}% used"


@pytest.mark.parametrize("window", [
    None, {}, {"used_percentage": None}, {"used_percentage": "42"},
    {"used_percentage": True}, {"used_percentage": -0.1},
    {"used_percentage": 10**400}, {"used_percentage": -(10**400)},
    {"used_percentage": 100.1}, {"used_percentage": float("nan")},
])
def test_observer_omits_ctx_without_a_usable_percentage(tmp_path, monkeypatch, capsys, window):
    payload = json.dumps({"model": {"display_name": "Opus"},
                          "context_window": window,
                          "rate_limits": {"five_hour": {"used_percentage": 40, "resets_at": 5}}})

    _, captured = _observe([], payload, tmp_path, monkeypatch, capsys)

    assert "ctx" not in captured.out
    assert captured.out.strip() == "[Opus] | 5h 60% left"


def test_observer_wrapping_a_status_line_does_not_add_ctx(tmp_path, monkeypatch, capsys):
    payload = json.dumps({"context_window": {"used_percentage": 42}})

    code, captured = _observe(
        ["--exec", *_status_line_script(tmp_path)], payload, tmp_path, monkeypatch, capsys)

    assert code == 0
    assert captured.out == "MY LINE"


def test_observer_carries_a_model_window_a_later_session_did_not_report(tmp_path, monkeypatch, capsys):
    """An Opus session reports no Fable window; the last one must survive."""
    snapshot = tmp_path / "claude-quota.json"
    fable = json.dumps({"rate_limits": {"five_hour": {"used_percentage": 10, "resets_at": 5},
                                        "model_scoped": [{"display_name": "Fable", "utilization": 0.67,
                                                          "resets_at": "2099-01-01T00:00:00Z"}]}})
    opus = json.dumps({"rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": 5}}})

    _observe([], fable, tmp_path, monkeypatch, capsys)
    _observe([], opus, tmp_path, monkeypatch, capsys)

    stored = json.loads(snapshot.read_text(encoding="utf-8"))
    assert stored["rate_limits"]["five_hour"]["used_percentage"] == 20
    carried = stored["rate_limits"]["model_scoped"]
    assert [entry["display_name"] for entry in carried] == ["Fable"]
    assert carried[0]["utilization"] == 0.67
    assert carried[0]["observed_at"] <= stored["observed_at"]

    parsed = claude_quota.parse_claude_statusline(stored, observed_at=stored["observed_at"] + 60)
    window = next(b for b in parsed.buckets if b.id == "model-fable")
    assert round(window.remaining_percent) == 33
    assert window.observed_at == carried[0]["observed_at"]


def test_observer_drops_a_model_window_once_it_has_reset(tmp_path, monkeypatch, capsys):
    expired = json.dumps({"rate_limits": {"model_scoped": [{"display_name": "Fable", "utilization": 0.67,
                                                            "resets_at": "2000-01-01T00:00:00Z"}]}})
    _observe([], expired, tmp_path, monkeypatch, capsys)
    _observe([], json.dumps({"rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": 5}}}),
             tmp_path, monkeypatch, capsys)

    stored = json.loads((tmp_path / "claude-quota.json").read_text(encoding="utf-8"))
    assert "model_scoped" not in stored["rate_limits"]


def test_a_fresh_model_window_is_not_marked_as_carried(tmp_path, monkeypatch, capsys):
    payload = json.dumps({"rate_limits": {"model_scoped": [{"display_name": "Fable", "utilization": 0.1,
                                                            "resets_at": "2099-01-01T00:00:00Z"}]}})
    _observe([], payload, tmp_path, monkeypatch, capsys)
    stored = json.loads((tmp_path / "claude-quota.json").read_text(encoding="utf-8"))

    parsed = claude_quota.parse_claude_statusline(stored, observed_at=stored["observed_at"])
    assert next(b for b in parsed.buckets if b.id == "model-fable").observed_at is None


def test_antigravity_reads_usage_by_default():
    calls: list[list[str]] = []

    def runner(argv, **kwargs):
        calls.append(list(argv))
        if argv[-1] == "--version":
            return subprocess.CompletedProcess(argv, 0, "Antigravity CLI 1.1.24\n", "")
        payload = {
            "response": {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "buckets": [
                            {
                                "bucketId": "five-hour",
                                "displayName": "5h",
                                "remainingFraction": 0.5,
                            }
                        ],
                    }
                ]
            }
        }
        return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

    provider = AntigravityQuotaProvider(command="/fake/agy", runner=runner)

    snapshot = provider.read()

    assert snapshot.status == "ok"
    assert snapshot.buckets[0].remaining_percent == 50.0
    assert calls == [
        [provider.command, "--version"],
        [provider.command, "-p", "/usage", "--output-format", "json"],
    ]


def test_antigravity_accepts_current_usage_command_envelope():
    def runner(argv, **_):
        if argv[-1] == '--version':
            return subprocess.CompletedProcess(argv, 0, '1.5.15\n', '')
        assert argv[1:] == ['-p', '/usage', '--output-format', 'json']
        groups = [{'name': 'Gemini Models', 'buckets': [
            {'id': 'gemini-weekly', 'name': 'Weekly Limit Remaining', 'window': 'weekly',
             'remaining_fraction': 0.625, 'reset_time': '2030-01-01T00:00:00Z'},
            {'id': 'gemini-five-hour', 'name': 'Five Hour Limit Remaining', 'window': '5h',
             'remaining_fraction': 0.75, 'reset_time': '2030-01-01T05:00:00Z'},
        ]}]
        payload = {'status': 'SUCCESS', 'response': 'Human-readable quota report',
                   'command': {'name': 'usage', 'data': {'groups': groups}}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(payload), '')

    snapshot = AntigravityQuotaProvider(command='/fixture/agy', runner=runner).read()
    assert snapshot.status == 'ok'
    assert [(bucket.label, bucket.remaining_percent) for bucket in snapshot.buckets] == [
        ('Gemini Models · 7d', 62.5), ('Gemini Models · 5h', 75),
    ]


def test_antigravity_unstarted_window_has_no_reset_time():
    def runner(argv, **_):
        if argv[-1] == '--version':
            return subprocess.CompletedProcess(argv, 0, '1.5.20\n', '')
        groups = [{'name': 'Gemini Models', 'buckets': [
            {'id': 'gemini-weekly', 'name': 'Weekly Limit Remaining', 'window': 'weekly',
             'remaining_fraction': 1, 'reset_time': '1970-01-01T00:00:00Z'},
            {'id': 'gemini-5h', 'name': 'Five Hour Limit Remaining', 'window': '5h',
             'remaining_fraction': 1, 'reset_time': 0},
        ]}]
        payload = {'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': groups}}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(payload), '')

    snapshot = AntigravityQuotaProvider(command='/fixture/agy', runner=runner).read()
    assert snapshot.status == 'ok'
    assert [bucket.resets_at for bucket in snapshot.buckets] == [None, None]
    assert [bucket.remaining_percent for bucket in snapshot.buckets] == [100, 100]


@pytest.mark.parametrize("gemini_fraction", [0.15964733064174652, 0.0])
def test_antigravity_usage_isolates_gemini_from_third_party_windows(gemini_fraction):
    from dashboard import mobile_usage
    from dashboard.quotas.service import QuotaService
    now = int(time.time())
    groups = [
        {'name': 'Gemini Models', 'buckets': [
            {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': gemini_fraction,
             'reset_time': now + 3600},
            {'id': 'gemini-weekly', 'window': 'weekly', 'remaining_fraction': 0.4553894102573395},
        ]},
        {'name': 'Claude and GPT models', 'buckets': [
            {'id': '3p-5h', 'window': '5h', 'remaining_fraction': 0, 'reset_time': now - 1},
            {'id': '3p-weekly', 'window': 'weekly', 'remaining_fraction': 0.01},
        ]},
        {'name': 'Gemini 4 Argon', 'buckets': [
            {'id': 'gemini-argon-weekly', 'window': 'weekly', 'remaining_fraction': 0.7},
        ]},
    ]

    def runner(argv, **_):
        stdout = '1.5.20\n' if argv[-1] == '--version' else json.dumps({'groups': groups})
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    provider = AntigravityQuotaProvider(command='/fixture/agy', runner=runner)
    payload = QuotaService([provider]).read_all()
    snapshot = payload['providers'][0]
    assert snapshot['status'] == 'ok'  # The third-party reset must not mark Gemini stale.
    assert [b['id'] for b in snapshot['buckets']] == [
        'gemini-5h', 'gemini-weekly', 'gemini-argon-weekly',
    ]
    windows = mobile_usage.project(payload, now=now + 1)['providers'][0]['windows']
    assert [(w['window_seconds'], w['remaining_percent']) for w in windows] == [
        (18000, round(gemini_fraction * 100, 3)), (604800, 45.539),
    ]


@pytest.mark.parametrize("name, kept", [
    ("Gemini Models", True), ("Gemini-4 Models", True), ("Google Gemini Models", True), ("GEMINI", True),
    ("Claude and GPT models", False), ("Claude Models", False), ("GPT-6 models", False), (None, False),
])
def test_antigravity_usage_finds_gemini_anywhere_in_the_group_name(name, kept):
    group = {'buckets': [{'id': '5h', 'window': '5h', 'remaining_fraction': 0.8}], **({'name': name} if name else {})}

    def runner(argv, **_):
        stdout = '1.5.20\n' if argv[-1] == '--version' else json.dumps({'groups': [group]})
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    snapshot = AntigravityQuotaProvider(command='/fixture/agy', runner=runner).read()
    assert [bucket.id for bucket in snapshot.buckets] == (['5h'] if kept else [])


def test_antigravity_usage_does_not_substitute_third_party_for_missing_gemini():
    groups = [{'name': 'Claude and GPT models', 'buckets': [
        {'id': '3p-5h', 'window': '5h', 'remaining_fraction': 0.8},
    ]}]

    def runner(argv, **_):
        stdout = '1.5.20\n' if argv[-1] == '--version' else json.dumps({'groups': groups})
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    snapshot = AntigravityQuotaProvider(command='/fixture/agy', runner=runner).read()
    assert snapshot.status == 'unavailable'
    assert snapshot.reason == 'no_gemini_quota_buckets'
    assert snapshot.buckets == ()


@pytest.mark.parametrize("code,stdout,stderr", [
    (1, "1.2.1", "failed"),
    (0, "", "requires version 1.2.1"),
    (0, "Gemini CLI 2.0.0", ""),
    (0, "1.1.11-beta.1", ""),
    (0, "1.1.23", ""),
])
def test_antigravity_version_gate_rejects_unproven_safe_support(code, stdout, stderr):
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    result = AntigravityQuotaProvider(command="fixture", runner=runner).read()
    assert result.status == "unavailable"
    assert len(calls) == 1
    assert calls[0][0][-1] == "--version"
    assert calls[0][1]["stdin"] == subprocess.DEVNULL
    assert calls[0][1]["encoding"] == "utf-8"


def test_codex_named_accounts_keep_quota_cache_keys_separate(tmp_path):
    from dashboard.quotas.service import QuotaService

    personal, lab = tmp_path / 'personal', tmp_path / 'lab'
    personal.mkdir()
    lab.mkdir()
    for home in (personal, lab):
        (home / 'auth.json').touch()
    calls = []

    def reader(command, *, timeout, codex_home):
        calls.append(codex_home)
        return {'accountId': 'fixture-' + codex_home.name,
                'rateLimits': {'primary': {'usedPercent': 20 if codex_home == personal else 80,
                                           'windowDurationMins': 300}}}

    service = QuotaService([
        CodexQuotaProvider(account_id='personal', codex_home=personal, reader=reader),
        CodexQuotaProvider(account_id='lab', codex_home=lab, reader=reader),
    ])
    entries = {item['provider']: item for item in service.read_all()['providers']}
    assert entries['codex:personal']['buckets'][0]['remaining_percent'] == 80
    assert entries['codex:lab']['buckets'][0]['remaining_percent'] == 20
    service.read_all()
    assert sorted(calls) == sorted([personal, lab])


def test_codex_named_account_probe_uses_private_subprocess_environment(monkeypatch, tmp_path):
    import os
    home = tmp_path / 'lab'
    home.mkdir()
    monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'default'))
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-not-a-real-key')
    seen = {}

    def fail(*args, **kwargs):
        seen.update(kwargs['env'])
        raise OSError('fixture')

    monkeypatch.setattr(codex_quota.subprocess, 'Popen', fail)
    with pytest.raises(OSError):
        codex_quota._read_app_server_rate_limits('codex-fixture', timeout=1, codex_home=home)
    assert seen['CODEX_HOME'] == str(home)
    assert 'OPENAI_API_KEY' not in seen
    assert os.environ['CODEX_HOME'] == str(tmp_path / 'default')
    assert os.environ['OPENAI_API_KEY'] == 'synthetic-not-a-real-key'


def test_codex_named_account_requires_explicit_valid_id_and_home(tmp_path):
    for kwargs in ({'account_id': 'lab'}, {'codex_home': tmp_path},
                   {'account_id': '../lab', 'codex_home': tmp_path}):
        with pytest.raises(ValueError):
            CodexQuotaProvider(**kwargs)


def _named_quota_service(tmp_path, now):
    (tmp_path / 'auth.json').touch()
    outcome = [{'accountId': 'fixture-lab',
                'rateLimits': {'planType': 'pro', 'primary': {'usedPercent': 20, 'windowDurationMins': 300}}}]

    def reader(command, *, timeout, codex_home):
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        return outcome[0]

    provider = CodexQuotaProvider(account_id='lab', codex_home=tmp_path, reader=reader)
    service = QuotaService([provider], clock=lambda: now[0])

    def read():
        now[0] += provider.ttl_seconds
        return service.read_all()['providers'][0]
    return outcome, read


def test_named_account_keeps_its_previous_value_when_the_read_does_not_get_through(tmp_path):
    now = [time.time()]
    outcome, read = _named_quota_service(tmp_path, now)
    good = read()
    for failure in (TimeoutError(), ConnectionError()):
        outcome[0] = failure
        kept = read()
        assert (kept['status'], kept['reason']) == ('stale', 'provider_unreachable')
        assert [b['value_status'] for b in good['buckets']] == ['current']
        assert kept['buckets'] == [dict(b, value_status='previous') for b in good['buckets']]
        assert kept['observed_at'] == good['observed_at']
    now[0] += 600
    expired = read()
    assert (expired['status'], expired['reason'], expired['buckets']) == ('unavailable', 'observation_expired', [])


@pytest.mark.parametrize('change', ['missing_id', 'replaced', 'removed'])
def test_named_account_never_reuses_an_unverified_read(tmp_path, change):
    outcome, read = _named_quota_service(tmp_path, [time.time()])
    if change == 'missing_id':
        outcome[0].pop('accountId')
    assert read()['buckets']
    if change == 'replaced':
        (tmp_path / 'auth.json').write_bytes(b'changed')
    elif change == 'removed':
        (tmp_path / 'auth.json').unlink()
    outcome[0] = TimeoutError()
    row = read()
    assert row['status'] == 'unavailable'
    assert row['buckets'] == [] and row['last_observed_at'] is None


def test_named_account_sign_in_problem_drops_the_previous_value_for_good(tmp_path):
    outcome, read = _named_quota_service(tmp_path, [time.time()])
    assert read()['buckets']
    outcome[0] = RuntimeError('codex app-server request failed')
    dropped = read()
    assert (dropped['status'], dropped['reason'], dropped['buckets']) == ('unavailable', 'provider_read_failed', [])
    outcome[0] = TimeoutError()
    still = read()
    assert (still['status'], still['reason'], still['buckets']) == ('unavailable', 'provider_unreachable', [])


@pytest.mark.parametrize('message,expected', [
    ('failed to fetch codex rate limits: error sending request for url (https://example.invalid/usage)', ConnectionError),
    ('failed to fetch codex rate limits: GET https://example.invalid/usage failed: 503 Service Unavailable; content-type=text/html; body=', ConnectionError),
    ('failed to fetch codex rate limits: GET https://example.invalid/usage failed: 401 Unauthorized; content-type=text/plain; body=failed: 503', RuntimeError),
    ('failed to fetch codex rate limits: GET https://example.invalid/usage failed: 403 Forbidden; content-type=text/plain; body=', RuntimeError),
    ('codex account authentication required to read rate limits', RuntimeError),
    (None, RuntimeError),
])
def test_codex_usage_error_tells_an_unreachable_service_from_a_sign_in_problem(message, expected):
    responses = Queue()
    responses.put(json.dumps({'id': 2, 'error': {'code': -32603, 'message': message}}))
    with pytest.raises(expected):
        _read_response(responses, 2, time.monotonic() + 1)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX account permissions')
@pytest.mark.parametrize('usage,expected', [
    ({'error': {'message': 'failed to fetch codex rate limits: error sending request for url (https://example.invalid/usage)'}}, ConnectionError),
    ({'error': {'message': 'failed to fetch codex rate limits: GET https://example.invalid/usage failed: 403 Forbidden; body='}}, RuntimeError),
    ({'result': {'rateLimits': {'primary': {'usedPercent': 20, 'windowDurationMins': 300}}}}, RuntimeError),
])
def test_failed_account_check_is_a_lost_connection_only_when_the_usage_request_says_so(tmp_path, usage, expected):
    replies = {'initialize': {'result': {}},
               'account/read': {'error': {'message': 'workspace routing discovery failed'}},
               'account/rateLimits/read': usage}
    command = tmp_path / 'codex'
    command.write_text(f"""#!{sys.executable}
import json, sys
replies = json.loads({json.dumps(replies)!r})
for line in sys.stdin:
    request = json.loads(line)
    if 'id' in request:
        print(json.dumps(dict(replies[request['method']], id=request['id'])), flush=True)
""")
    command.chmod(0o755)
    with pytest.raises(expected):
        codex_quota._read_app_server_rate_limits(
            str(command), timeout=10, codex_home=tmp_path, expected_email='lab@example.test')


@pytest.mark.skipif(os.name != "posix", reason="POSIX account home permissions")
def test_named_codex_registry_requires_private_nonlinked_homes(tmp_path, monkeypatch):
    from dashboard.quotas.codex_accounts import named_codex_providers
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('AGENTSTACK_CODEX_ACCOUNTS_DIR', str(root))
    home = root / 'lab'
    home.mkdir(mode=0o700)
    for file, contents in [('account.json', '{"email":"lab@example.test"}'),
                           ('auth.json', '{}')]:
        path = home / file
        path.write_text(contents)
        path.chmod(0o600)
    (root / 'linked').symlink_to(home, target_is_directory=True)
    providers = named_codex_providers()
    assert [p.provider_name for p in providers] == ['codex:lab']
    assert providers[0].expected_email == 'lab@example.test'
    assert providers[0].codex_home == home
    assert 'codex:lab' in [p.provider_name for p in build_default_service().providers]
    (home / 'auth.json').unlink()
    (home / 'auth.json').symlink_to(home / 'account.json')
    assert named_codex_providers() == []


@pytest.mark.skipif(os.name != 'posix', reason='POSIX account permissions')
def test_codex_enrollment_isolated_and_never_overwrites(tmp_path, monkeypatch):
    from dashboard.quotas.codex_accounts import register_account, named_codex_providers
    default = tmp_path / 'default'
    default.mkdir()
    (default / 'auth.json').write_text('existing-fixture')
    monkeypatch.setenv('CODEX_HOME', str(default))
    monkeypatch.setenv('OPENAI_API_KEY', 'fake')
    root = tmp_path / 'accounts'
    def login(argv, *, env, check):
        assert argv == ['fixture', 'login'] and check
        assert 'OPENAI_API_KEY' not in env
        from pathlib import Path
        auth = Path(env['CODEX_HOME']) / 'auth.json'
        auth.write_text('{}')
        auth.chmod(0o600)
    def identify(command, **kwargs):
        assert kwargs['identity_only'] is True
        if 'codex_home' not in kwargs:
            return {'email': 'personal@example.test'}
        assert kwargs['codex_home'] == root / 'lab'
        return {'email': 'lab@example.test'}
    register_account(root, 'lab', command='fixture', expected_email='lab@example.test', login=login, identify=identify)
    assert [p.provider_name for p in named_codex_providers(root)] == ['codex:lab']
    assert (default / 'auth.json').read_text() == 'existing-fixture'
    with pytest.raises(FileExistsError):
        register_account(root, 'lab', command='fixture', expected_email='lab@example.test', login=login, identify=identify)


def test_account_enrollment_uses_validated_launcher_despite_stale_override(monkeypatch):
    from dashboard import codex_models
    from dashboard.quotas.codex_accounts import resolve_account_cli
    monkeypatch.setenv('AGENTSTACK_CODEX_BIN', '/missing/stale/codex')
    monkeypatch.setattr(codex_models, 'resolve_launcher', lambda: codex_models.LauncherPolicy('/installed/codex', (0, 177, 1)))
    assert resolve_account_cli() == '/installed/codex'


@pytest.mark.parametrize("plan", ["plus", "prolite", "pro", "promax", "sci_plus", None])
def test_codex_quota_carries_only_the_reported_plan(plan):
    entry = {"limitId": "codex", "planType": plan, "primary": {"usedPercent": 20, "windowDurationMins": 10080}}
    result = codex_quota.parse_codex_rate_limits({"rateLimits": entry}, observed_at=1000).to_dict()
    assert result.get("plan_type") == plan
    assert result["buckets"][0]["remaining_percent"] == 80

def test_codex_conflicting_plans_are_not_inferred():
    entry = {"planType": "plus", "primary": {"usedPercent": 20, "windowDurationMins": 10080}}
    result = codex_quota.parse_codex_rate_limits({"rateLimitsByLimitId": {"codex": entry, "other": dict(entry, planType="prolite")}}, observed_at=1000)
    assert result.plan_type is None


@pytest.mark.skipif(os.name != 'posix', reason='POSIX account permissions')
def test_named_account_history_plugin_setup_is_isolated(tmp_path, monkeypatch):
    from dashboard.quotas.codex_accounts import HISTORY_PLUGIN, history_plugin_enabled, install_history_plugin
    home = tmp_path / 'lab'
    home.mkdir(mode=0o700)
    config = home / 'config.toml'
    config.write_text('cli_auth_credentials_store = "file"\n')
    config.chmod(0o600)
    auth = home / 'auth.json'
    auth.write_text('unchanged fixture')
    default = tmp_path / 'default'
    default.mkdir()
    (default / 'config.toml').write_text('unchanged default')
    monkeypatch.setenv('CODEX_HOME', str(default))
    monkeypatch.setenv('OPENAI_API_KEY', 'fixture')
    install = tmp_path / 'install'
    marketplace = install / 'integrations/codex_app/marketplace'
    manifest = marketplace / '.agents/plugins/marketplace.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{}')
    monkeypatch.setenv('AGENTSTACK_HOME', str(install))
    calls = []
    def run(argv, **kwargs):
        assert kwargs['env']['CODEX_HOME'] == str(home)
        assert 'OPENAI_API_KEY' not in kwargs['env']
        calls.append(argv)
        if argv[:3] == ['fixture', 'plugin', 'add']:
            config.write_text(config.read_text() + f'\n[plugins."{HISTORY_PLUGIN}"]\nenabled = true\n')
    assert not history_plugin_enabled(home)
    install_history_plugin(home, command='fixture', run=run)
    assert calls == [['fixture', 'plugin', 'marketplace', 'add', str(marketplace), '--json'],
                     ['fixture', 'plugin', 'add', HISTORY_PLUGIN, '--json']]
    assert history_plugin_enabled(home)
    install_history_plugin(home, command='fixture', run=run)
    assert len(calls) == 2
    assert '[hooks' not in config.read_text()
    assert auth.read_text() == 'unchanged fixture'
    assert (default / 'config.toml').read_text() == 'unchanged default'
    config.write_text(config.read_text().replace('enabled = true', 'enabled = false'))
    assert not history_plugin_enabled(home)
    with pytest.raises(ValueError, match='existing plugin setting'):
        install_history_plugin(home, command='fixture', run=run)
    assert len(calls) == 2


@pytest.mark.skipif(os.name != 'posix', reason='POSIX account permissions')
def test_named_account_history_plugin_refuses_conflicting_marketplace(tmp_path, monkeypatch):
    from dashboard.quotas.codex_accounts import install_history_plugin
    home = tmp_path / 'lab'
    home.mkdir(mode=0o700)
    config = home / 'config.toml'
    config.write_text('[marketplaces.agentstack-local]\nsource_type = "local"\nsource = "/other"\n')
    config.chmod(0o600)
    root = tmp_path / 'install'
    manifest = root / 'integrations/codex_app/marketplace/.agents/plugins/marketplace.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{}')
    monkeypatch.setenv('AGENTSTACK_HOME', str(root))
    with pytest.raises(ValueError, match='marketplace differs'):
        install_history_plugin(home, command='fixture', run=lambda *a, **k: pytest.fail('unexpected plugin install'))
