"""Single-notification Mail retrieval stays scoped and receipt-neutral."""
import asyncio

from fastmcp import Client

from agentstack_mail import app
from test_compact_send_result import _configure, _signal_files
from test_identity_contract import _payload


def test_exact_notification_fetch_keeps_other_receipts_and_signals(monkeypatch, tmp_path):
    """The existing exclusive cursor pair can retrieve one complete Mail only."""
    _configure(monkeypatch, tmp_path,
               AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
               AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_BODY="true",
               AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="0")
    project = str(tmp_path / "project")
    scope = {"project_key": project, "agent_name": "GreenCastle"}

    async def scenario():
        async with Client(app.build_mcp_server()) as client:
            await client.call_tool("ensure_project", {"human_key": project})
            for name in ("BlueLake", "GreenCastle", "RedStone"):
                await client.call_tool("register_agent", {
                    "project_key": project, "program": "claude-code",
                    "model": "test-model", "name": name,
                    "task_description": "exact notification fetch fixture",
                })

            async def send(label, recipient):
                body = label + ":" + "文" * 2500 + "末"
                result = _payload(await client.call_tool("send_message", {
                    "project_key": project, "sender_name": "BlueLake", "to": [recipient],
                    "subject": label, "body_md": body, "ack_required": True,
                }))
                return result["deliveries"][0]["payload"]["id"], body

            older, _ = await send("older", "GreenCastle")
            target, body = await send("target", "GreenCastle")
            newer, _ = await send("newer", "GreenCastle")
            private, _ = await send("private", "RedStone")

            def signals():
                return {p: p.read_bytes() for p in _signal_files(tmp_path)}

            before = signals()
            assert {p.stem for p in before} == {str(i) for i in (older, target, newer, private)}

            # Compare a regular inbox read without consuming the pending notices.
            with monkeypatch.context() as baseline:
                baseline.setattr(app, "get_http_headers",
                                 lambda: {"x-orrery-keep-notifications": "1"})
                all_bodies = _payload(await client.call_tool("fetch_inbox", {
                    **scope, "include_bodies": True,
                }))
            assert {row["id"] for row in all_bodies} == {older, target, newer}
            assert signals() == before

            async def exact(message_id):
                return _payload(await client.call_tool("fetch_inbox", {
                    **scope, "since_id": message_id - 1, "before_id": message_id + 1,
                    "limit": 1, "include_bodies": True,
                }))

            row, = await exact(target)
            assert row["id"] == target and row["body_md"] == body
            assert sum(len(r["body_md"]) for r in all_bodies) > 2 * len(row["body_md"])
            assert row["ack_required"] is True
            assert row["read_ts"] is None and row["ack_ts"] is None
            remaining = {p: value for p, value in before.items() if p.stem != str(target)}
            assert signals() == remaining
            assert await exact(private) == []  # Not this recipient's Mail.
            assert await exact(private + 1) == []
            assert signals() == remaining

            # Inspect receipts without consuming the other pending notifications.
            monkeypatch.setattr(app, "get_http_headers",
                                lambda: {"x-orrery-keep-notifications": "1"})
            rows = _payload(await client.call_tool("fetch_inbox", {
                **scope, "unread_only": True, "unacked_only": True,
            }))
            assert {row["id"] for row in rows} == {older, target, newer}
            assert all("body_md" not in row and row["read_ts"] is None and
                       row["ack_ts"] is None for row in rows)
            assert signals() == remaining

    asyncio.run(scenario())
