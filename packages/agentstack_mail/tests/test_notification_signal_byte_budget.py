"""Oversized optional signal bodies fall back to the existing preview contract."""
import asyncio
from datetime import datetime, timezone
import json
import os
from types import SimpleNamespace

import pytest
from fastmcp import Client

from agentstack_mail import app, storage
from agentstack_mail.peer_mail import MAIL_ONLY_NOTE
from test_compact_send_result import _configure, _send, _signal_files
from test_identity_contract import _payload


@pytest.mark.parametrize("length,character,truncated", [
    (2000, "\u6587", False),
    (1000, "\U0001f9ea", False),
    (2000, "\U0001f9ea", True),
], ids=["bmp-fits", "astral-fits", "astral-too-large"])
def test_complete_signal_body_budget_preserves_canonical_mail(
    monkeypatch, tmp_path, length, character, truncated
):
    _configure(monkeypatch, tmp_path,
               AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
               AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_BODY="true",
               AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="0")
    body = character * (length - 1) + "\U0001f9ea"
    payload = asyncio.run(_send(tmp_path, body))["deliveries"][0]["payload"]
    signal, = _signal_files(tmp_path)
    raw = signal.read_bytes()
    envelope = json.loads(raw.decode("ascii"))
    assert envelope["message"] == {
        "id": payload["id"], "from": "BlueLake", "subject": "probe",
        "importance": "normal", "body_snippet": body[:256] if truncated else body,
        "body_truncated": truncated,
    }
    original = {**envelope, "message": {
        **envelope["message"], "body_snippet": body, "body_truncated": False,
    }}
    original_bytes = json.dumps(original, indent=2).replace("\n", os.linesep).encode("ascii")
    assert (len(original_bytes) > 16 * 1024) is truncated
    assert len(raw) <= 16 * 1024
    if not truncated:
        assert raw == original_bytes

    async def fetch():
        async with Client(app.build_mcp_server()) as client:
            return _payload(await client.call_tool("fetch_inbox", {
                "project_key": str(tmp_path / "project"), "agent_name": "GreenCastle",
                "include_bodies": True,
            }))

    row, = asyncio.run(fetch())
    assert row["id"] == payload["id"] and row["body_md"] == body
    assert row["read_ts"] is None and row["ack_ts"] is None
    assert not _signal_files(tmp_path)


def test_signal_byte_budget_uses_entire_envelope_and_preserves_other_signals(monkeypatch, tmp_path):
    stamp = datetime(2027, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(storage, "datetime", SimpleNamespace(now=lambda _: stamp))
    monkeypatch.setattr(storage, "_SIGNAL_DEBOUNCE", {})
    root = tmp_path / "signals"
    settings = SimpleNamespace(notifications=SimpleNamespace(
        enabled=True, signals_dir=str(root), include_metadata=True, debounce_ms=60_000,
    ))
    project, agent = "fixture", "BlueLake"
    folder = root / "projects" / project / "agents" / agent
    folder.mkdir(parents=True, mode=0o700)
    sample = {
        "id": 101, "from": "GreenCastle", "subject": "fixture",
        "importance": "normal", "body_snippet": "\U0001f9ea" * 1300,
        "body_truncated": False, "peer_note": MAIL_ONLY_NOTE,
    }

    def wire(message):
        envelope = dict(timestamp=stamp.isoformat(), project=project, agent=agent, message=message)
        return json.dumps(envelope, indent=2).replace("\n", os.linesep).encode("ascii")

    limit = 16 * 1024
    extra = limit - len(wire(sample))
    assert 1 <= extra < 700
    fit = {**sample, "body_snippet": sample["body_snippet"] + "x" * extra}
    over = {**fit, "id": 102, "body_snippet": fit["body_snippet"] + "x"}
    already_preview = {**over, "id": 103, "body_truncated": True}
    large_metadata = {**sample, "id": 104, "subject": "x" * limit}
    short_body = {**large_metadata, "id": 105, "body_snippet": "\U0001f9ea" * 256}
    # Direct callers can supply UTF-16 surrogate pairs rather than scalar text.
    # Cutting a pair at the preview boundary would create a lone surrogate.
    paired = {**sample, "id": 106, "body_snippet": "x" + "\ud83e\uddea" * 1400}
    assert len(wire(paired)) > limit
    # The existing emitter coerces these to False. Only a caller's explicit
    # boolean False proves this is a complete-body signal, not a legacy flag.
    no_flag = {**over, "id": 107}
    del no_flag["body_truncated"]
    implicit_flags = [no_flag, *(
        {**over, "id": ident, "body_truncated": value}
        for ident, value in zip((108, 109, 110), (None, 0, ""))
    )]
    assert len(wire(fit)) == limit
    assert len(wire(over)) == limit + 1
    assert len(wire({**large_metadata, "body_snippet": large_metadata["body_snippet"][:256],
                     "body_truncated": True})) > limit
    legacy = {**over, "id": 100}
    legacy_path = folder / "100.signal"
    legacy_path.write_bytes(wire(legacy))
    legacy_path.chmod(0o600)
    original_legacy = legacy_path.read_bytes()

    async def emit_all():
        for item in (fit, over, already_preview, large_metadata, short_body, paired, *implicit_flags):
            assert await storage.emit_notification_signal(settings, project, agent, item)
        assert not await storage.emit_notification_signal(
            settings, project, agent, {**over, "body_snippet": "duplicate"}
        )

    asyncio.run(emit_all())
    shortened = {**over, "body_snippet": over["body_snippet"][:256], "body_truncated": True}
    for item in (fit, shortened, already_preview, large_metadata, short_body):
        raw = (folder / f'{item["id"]}.signal').read_bytes()
        assert raw == wire(item)
        assert json.loads(raw)["message"] == item
    assert len(wire(shortened)) <= limit
    paired_raw = (folder / "106.signal").read_bytes()
    assert paired_raw == wire(paired)
    assert json.loads(paired_raw)["message"]["body_snippet"] == "x" + "\U0001f9ea" * 1400
    for item in implicit_flags:
        raw = (folder / f'{item["id"]}.signal').read_bytes()
        # Compare to the exact legacy normalized representation, not the
        # caller's nonboolean/missing input flag.
        assert raw == wire({**over, "id": item["id"]})
    assert legacy_path.read_bytes() == original_legacy
    assert {p.name for p in folder.glob("*.signal")} == {
        f"{i}.signal" for i in range(100, 111)
    }


@pytest.mark.parametrize("name,fd_relative", [
    ("posix", True), ("posix", False), ("nt", False),
], ids=["posix-binary", "posix-portable", "windows-portable"])
def test_signal_budget_accounts_for_selected_writer_newlines(monkeypatch, tmp_path, name, fd_relative):
    stamp = datetime(2027, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(storage, "datetime", SimpleNamespace(now=lambda _: stamp))
    monkeypatch.setattr(storage, "_SIGNAL_DEBOUNCE", {})
    open_token, mkdir_token = object(), object()
    monkeypatch.setattr(storage, "os", SimpleNamespace(
        name=name, open=open_token, mkdir=mkdir_token, O_DIRECTORY=1,
        supports_dir_fd={open_token, mkdir_token} if fd_relative else set(),
    ))
    settings = SimpleNamespace(notifications=SimpleNamespace(
        enabled=True, signals_dir=str(tmp_path / "signals"), include_metadata=True,
        debounce_ms=60_000,
    ))
    project, agent = "fixture", "BlueLake"
    sample = {
        "id": 101, "from": "GreenCastle", "subject": "fixture",
        "importance": "normal", "body_snippet": "\U0001f9ea" * 1300,
        "body_truncated": False, "peer_note": MAIL_ONLY_NOTE,
    }

    def wire(payload):
        # This is the existing writer's newline contract; no real file,
        # device, or operating-system configuration is touched.
        return payload.replace("\n", "\r\n" if name == "nt" else "\n").encode("ascii")

    def envelope(message):
        return json.dumps(dict(timestamp=stamp.isoformat(), project=project, agent=agent, message=message), indent=2)

    writes = []
    monkeypatch.setattr(storage, "_write_notification_signal_fd_relative",
                        lambda *args: writes.append(("binary", args[-2], wire(args[-1]))))
    monkeypatch.setattr(storage, "_write_notification_signal_portable",
                        lambda *args: writes.append(("text", args[-2], wire(args[-1]))))

    limit = 16 * 1024
    extra = limit - len(wire(envelope(sample)))
    assert extra > 0
    fit = {**sample, "body_snippet": sample["body_snippet"] + "x" * extra}
    over = {**fit, "id": 102, "body_snippet": fit["body_snippet"] + "x"}
    assert len(wire(envelope(fit))) == limit
    assert len(wire(envelope(over))) == limit + 1
    if name == "nt":
        assert len(envelope(over)) <= limit

    async def emit():
        assert await storage.emit_notification_signal(settings, project, agent, fit)
        assert await storage.emit_notification_signal(settings, project, agent, over)
        # The original message exceeds the cap, but the proposed preview
        # itself would still be one byte over after the writer's expansion.
        short = {**sample, "id": 103, "body_snippet": sample["body_snippet"][:256],
                 "body_truncated": True}
        padding = limit + 1 - len(wire(envelope(short)))
        short["subject"] += "x" * padding
        still_over = {**short, "body_snippet": sample["body_snippet"], "body_truncated": False}
        assert len(wire(envelope(short))) == limit + 1
        assert await storage.emit_notification_signal(settings, project, agent, still_over)
        return still_over

    still_over = asyncio.run(emit())
    branch = "binary" if fd_relative else "text"
    shortened = {**over, "body_snippet": over["body_snippet"][:256], "body_truncated": True}
    assert writes == [(branch, 101, wire(envelope(fit))),
                      (branch, 102, wire(envelope(shortened))),
                      (branch, 103, wire(envelope(still_over)))]
    assert len(writes[1][2]) <= limit
