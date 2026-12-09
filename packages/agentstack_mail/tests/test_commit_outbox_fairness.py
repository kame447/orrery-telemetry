import asyncio
from agentstack_mail import storage, commit_outbox


def test_replay_round_robin_preserves_per_archive_fifo(monkeypatch, tmp_path):
    a, b = tmp_path/'a', tmp_path/'b'
    for root in (a, b):
        (root/'.git').mkdir(parents=True)
    for root, prefix, count in ((a, 'a', 5), (b, 'b', 2)):
        for i in range(count):
            commit_outbox.append(root, f'{prefix}{i}', [f'{prefix}{i}.md'])
    calls = []

    async def replay(root, settings):
        record = commit_outbox.peek(root)
        if record is None:
            return False
        calls.append(record[1])
        commit_outbox.acknowledge(root, record[0])
        return True

    async def run():
        monkeypatch.setattr(storage, '_replay_one_outbox_commit', replay)
        queue = storage._CommitQueue()
        queue._outbox_roots = {a: None, b: None}
        while queue._outbox_roots:
            await queue._process_outbox_one()
        assert calls == ['a0', 'b0', 'a1', 'b1', 'a2', 'a3', 'a4']
        assert commit_outbox.peek(a) is None
        assert commit_outbox.peek(b) is None

    asyncio.run(run())
