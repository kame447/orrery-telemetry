"""An agent told to fetch a notified body must also be told how to get it.

fetch_inbox omits bodies unless include_bodies=true, so a notice that only says
"fetch inbox" sends a child to a call that returns no body.

The notice wording itself is pinned by upstream (dd363e3a) tests, so the
guidance lives in the managed Reading Notifications blocks and the child task
prompt instead of the notice text.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HINT = "pass `include_bodies=true`"


def _reading_notifications(path):
    text = (ROOT / path).read_text(encoding="utf-8")
    return text.split("## Reading Notifications\n", 1)[1].split("\n## ", 1)[0]


def test_managed_blocks_name_include_bodies_in_reading_notifications():
    for path in ("claude/CLAUDE.md", "codex/AGENTS.md"):
        section = _reading_notifications(path)
        assert section.count(HINT) == 1, path
        assert "legacy Mail omits bodies by default" in section, path


def test_child_task_prompt_names_include_bodies():
    spawn = (ROOT / "hooks/spawn_child.sh").read_text(encoding="utf-8")
    assert 'call fetch_inbox with {"include_bodies": true}' in spawn
    assert "If the provided schema is confirmed raw/direct" in spawn
    assert "A proxy failure is not evidence to switch to raw or a helper" in spawn
