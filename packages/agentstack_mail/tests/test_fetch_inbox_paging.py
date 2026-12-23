"""Older mail stays reachable, and reading it changes nothing (#474)."""
from datetime import datetime, timedelta, timezone

from fastmcp import Client

from agentstack_mail import app
from test_mail_p1_optimization import call, run_with_mail, seed_agents, seed_message  # noqa: F401


def test_before_id_walks_the_whole_inbox_without_changing_it(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        now = datetime.now(timezone.utc)
        mine = [(reader, "to", False, False)]
        # Creation times run against the IDs, so only ID order pages without gaps.
        ids = [await seed_message(project, sender, mine, created=now - timedelta(minutes=step))
               for step in range(6)]
        theirs = await seed_message(project, sender, [(other, "to", False, False)], created=now)

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}
            default = await call(client, "fetch_inbox", **scope)
            assert [row["id"] for row in default] == ids  # still newest creation time first

            pages, cursor = [], 2**63 - 1
            while True:
                page = await call(client, "fetch_inbox", **scope, before_id=cursor, limit=3)
                pages.append([row["id"] for row in page])
                if len(page) < 3:
                    break
                cursor = min(row["id"] for row in page)
            assert pages == [ids[5:2:-1], ids[2::-1], []]
            assert theirs not in sum(pages, [])
            window = await call(client, "fetch_inbox", **scope, since_id=ids[1], before_id=ids[4])
            assert [row["id"] for row in window] == [ids[3], ids[2]]

            after = await call(client, "fetch_inbox", **scope)
            assert after == default
            assert all(row["read_ts"] is None and row["ack_ts"] is None for row in after)

            for invalid in (-1, True, 1.0, "1", 2**63):
                result = await client.call_tool("fetch_inbox", {**scope, "before_id": invalid}, raise_on_error=False)
                assert result.is_error
                assert "before_id" in str(result.content)

    run_with_mail(run)


def test_unread_and_unacked_filters_use_the_readers_own_state(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        now = datetime.now(timezone.utc)

        async def seed(read, acked, ack_required):
            # The other recipient has done both; that must not count for the reader.
            return await seed_message(
                project, sender, [(reader, "to", read, acked), (other, "cc", True, True)],
                created=now, ack_required=ack_required,
            )

        unread_plain = await seed(False, False, False)
        unread_asked = await seed(False, False, True)
        read_asked = await seed(True, False, True)
        done = await seed(True, True, True)

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}

            async def ids(**params):
                return {row["id"] for row in await call(client, "fetch_inbox", **scope, **params)}

            assert await ids(unread_only=True) == {unread_plain, unread_asked}
            assert await ids(unacked_only=True) == {unread_asked, read_asked}
            assert await ids(unread_only=True, unacked_only=True) == {unread_asked}
            states = {row["id"]: (row["read_ts"] is not None, row["ack_ts"] is not None)
                      for row in await call(client, "fetch_inbox", **scope)}
            assert states == {unread_plain: (False, False), unread_asked: (False, False),
                              read_asked: (True, False), done: (True, True)}

    run_with_mail(run)
