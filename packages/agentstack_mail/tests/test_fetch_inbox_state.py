"""Receipt filters use the requesting recipient's state before limiting rows."""
from datetime import datetime, timedelta, timezone

from fastmcp import Client

from agentstack_mail import app
from test_mail_p1_optimization import call, run_with_mail, seed_agents, seed_message  # noqa: F401


def test_fetch_inbox_reports_only_the_readers_own_receipts(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)

        async def seed(step, read, asked):
            return await seed_message(
                project, sender, [(reader, "bcc", read, False), (other, "to", True, asked)],
                created=start + timedelta(seconds=step), ack_required=asked,
            )

        plain = await seed(0, False, False)
        unread = await seed(1, False, True)
        pending = await seed(2, True, True)
        done = await seed(3, True, True)
        private = await seed_message(
            project, sender, [(other, "to", False, False)], created=start + timedelta(seconds=4), ack_required=True,
        )

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}
            ack = await call(client, "acknowledge_message", **scope, message_id=done)

            async def fetch(recipient=reader, **options):
                return await call(client, "fetch_inbox", project_key=project.human_key, agent_name=recipient.name, **options)

            other_rows = await fetch(other)
            rows = await fetch()
            assert all("body_md" not in row for row in rows)
            assert [row["id"] for row in rows] == [done, pending, unread, plain]
            assert [(row["read_ts"], row["ack_ts"]) for row in rows] == [
                (ack["read_at"], ack["acknowledged_at"]), (rows[1]["created_ts"], None),
                (None, None), (None, None),
            ]
            assert await fetch(unread_only=True, limit=1) == [rows[2]]
            assert await fetch(unread_only=True) == rows[2:]
            assert await fetch(unacked_only=True) == rows[1:3]
            assert await fetch(unread_only=True, unacked_only=True) == [rows[2]]
            assert await fetch(unacked_only=True, before_id=pending, since_id=plain) == [rows[2]]
            assert await fetch(unread_only=False, unacked_only=False) == rows
            assert [row["id"] for row in await fetch(other, unacked_only=True)] == [private]
            assert [row["id"] for row in await fetch(other, unread_only=True)] == [private]
            assert await fetch(other) == other_rows
            assert await fetch() == rows

            # macro_start_session uses this same query without requesting receipt times.
            legacy = await app._list_inbox(project, reader, 20, False, False, None)
            assert legacy == [
                {key: value for key, value in row.items() if key not in {"read_ts", "ack_ts"}} for row in rows
            ]
            for flag in ("unread_only", "unacked_only"):
                for invalid in (1, "false", None):
                    result = await client.call_tool("fetch_inbox", {**scope, flag: invalid}, raise_on_error=False)
                    assert result.is_error and flag in str(result.content)

    run_with_mail(run)


def test_fetch_inbox_grace_preserves_fresh_and_unreturned_signals(run_with_mail, monkeypatch, tmp_path):
    import os
    from agentstack_mail import config, storage

    signals = tmp_path / "signals"
    monkeypatch.setenv("AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED", "true")
    monkeypatch.setenv("AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR", str(signals))
    monkeypatch.setenv("AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS", "10")
    config.clear_settings_cache()
    assert config.get_settings().notifications.clear_grace_seconds == 10

    now = 1_800_000_000
    real_clock = storage.time

    class Clock:
        def time(self):
            return now

        def __getattr__(self, name):
            return getattr(real_clock, name)

    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        async def seed(step):
            return await seed_message(project, sender, [(reader, "to", False, False)],
                                      created=start + timedelta(seconds=step), ack_required=True)

        unreturned, boundary, fresh = [await seed(step) for step in range(3)]
        directory = signals / "projects" / project.slug / "agents" / reader.name
        directory.mkdir(parents=True)
        legacy = directory.with_suffix(".signal")
        paths = {mid: directory / f"{mid}.signal" for mid in (unreturned, boundary, fresh)}
        for path, age in [(paths[unreturned], 30), (paths[boundary], 10), (paths[fresh], 9), (legacy, 9)]:
            path.write_text("{}")
            os.utime(path, (now - age, now - age))

        async def receipts():
            return await app._list_inbox(project, reader, 20, False, True, None, include_state=True)

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}
            before = await receipts()
            assert [row["id"] for row in before] == [fresh, boundary, unreturned]
            assert all(row["read_ts"] is None and row["ack_ts"] is None for row in before)
            with monkeypatch.context() as patch:
                patch.setattr(storage, "time", Clock())
                assert await call(client, "fetch_inbox", **scope, limit=2, include_bodies=True) == before[:2]
                assert [paths[mid].exists() for mid in (fresh, boundary, unreturned)] == [True, False, True]
                assert legacy.exists() and await receipts() == before

                ack = await call(client, "acknowledge_message", **scope, message_id=fresh)
                assert ack["acknowledged"] and not paths[fresh].exists()
                assert paths[unreturned].exists() and legacy.exists()
                after = await receipts()
                assert after[1:] == before[1:]
                assert after[0] == {**before[0], "read_ts": ack["read_at"], "ack_ts": ack["acknowledged_at"]}

    run_with_mail(run)
