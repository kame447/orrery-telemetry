"""Durable overflow stores only validated descriptions and relative paths."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from agentstack_mail import commit_outbox


@pytest.fixture
def archive(tmp_path):
    (tmp_path / ".git").mkdir()
    return tmp_path


@pytest.mark.parametrize("path", ["/outside", "../outside", "projects/../outside", ".git/config",
                                  "C:/outside", "foo\\bar", ".", "bad\0name"])
def test_refuses_unsafe_paths(archive, path):
    with pytest.raises(ValueError):
        commit_outbox.append(archive, "request", [path])
    assert commit_outbox.peek(archive) is None


def test_concurrent_publication_and_ordered_acknowledgement(archive):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: commit_outbox.append(archive, f"request {i}", [f"file-{i}.md"]), range(32)))
    ids = []
    messages = set()
    while (record := commit_outbox.peek(archive)) is not None:
        ident, message, paths = record
        ids.append(ident)
        messages.add(message)
        assert len(paths) == 1
        commit_outbox.acknowledge(archive, ident)
    assert ids == sorted(set(ids))
    assert messages == {f"request {i}" for i in range(32)}


def test_refuses_symlink_outbox(archive):
    outside = archive / "outside"
    outside.write_text("do not change")
    try:
        (archive / ".git" / commit_outbox.OUTBOX_NAME).symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        commit_outbox.append(archive, "request", ["file.md"])
    assert outside.read_text() == "do not change"
