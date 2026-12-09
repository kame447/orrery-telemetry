"""A truncated notice must tell the reader how to get the body.

fetch_inbox omits bodies unless include_bodies=true, so "Fetch inbox to read the
rest" alone sends a child to a call that returns no body.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HINT = "pass include_bodies=true"


def _delivery():
    spec = importlib.util.spec_from_file_location("runtime_delivery", ROOT / "bin/lib/runtime_delivery.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_global_notice_names_include_bodies_for_preview_and_bodyless():
    fmt = _delivery().format_notification
    base = {"sender": {"name": "S"}, "subject": "T", "importance": "normal"}
    assert HINT in fmt({**base, "body_md": "x" * 2001})
    assert HINT in fmt(base)
    assert HINT not in fmt({**base, "body_md": "short"})  # complete body needs no fetch


def test_legacy_watcher_and_child_task_prompt_name_include_bodies():
    watcher = (ROOT / "hooks/watch_agent_mail_signals.sh").read_text(encoding="utf-8")
    assert watcher.count(HINT) == 2
    spawn = (ROOT / "hooks/spawn_child.sh").read_text(encoding="utf-8")
    assert 'call fetch_inbox with {"include_bodies": true}' in spawn
    assert "If the provided schema is confirmed raw/direct" in spawn
    assert "A proxy failure is not evidence to switch to raw or a helper" in spawn


def test_hinted_trailers_stay_recognised_by_the_pane_and_mobile_parsers():
    """The hint rides inside the existing trailers, so readers still strip them."""
    import runpy
    sys_path = str(ROOT)
    submission = runpy.run_path(str(ROOT / "bin/lib/pane_submission.py"))
    for hint in (submission["NOTICE_PREVIEW_HINT"], submission["NOTICE_FETCH_HINT"]):
        assert HINT in hint and submission["NOTICE_TRAILER"].search(" ... " + hint)
    # Notices sent before the hint existed are still parsed.
    assert submission["NOTICE_TRAILER"].search(" ... " + submission["PLAIN_NOTICE_PREVIEW_HINT"])
    import sys
    sys.path.insert(0, sys_path)
    try:
        from dashboard import mobile_history
    finally:
        sys.path.remove(sys_path)
    for hint in (submission["NOTICE_PREVIEW_HINT"], submission["PLAIN_NOTICE_PREVIEW_HINT"]):
        assert mobile_history._MAIL_PREVIEW_TRAILER.sub("", "text ... " + hint) == "text"
    for hint in (submission["NOTICE_FETCH_HINT"], submission["PLAIN_NOTICE_FETCH_HINT"]):
        assert mobile_history._MAIL_FETCH_ONLY.match(hint)


def test_mobile_conversation_strips_the_hinted_trailers():
    import json
    import shutil
    import subprocess
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    source = (ROOT / "dashboard/mobile/conversation.js").read_text(encoding="utf-8")
    lines = [line for line in source.splitlines()
             if line.startswith(("const MAIL_PREVIEW_TRAILER=", "const MAIL_FETCH_ONLY="))]
    assert len(lines) == 2
    delivery = _delivery()
    preview = delivery.format_notification({"subject": "T", "body_md": "x" * 2001})
    fetch = delivery.format_notification({"subject": "T"})
    script = "\n".join(lines) + (
        f"\nconst p={json.dumps(preview.split(' Body preview: ', 1)[1])},"
        f"f={json.dumps(fetch.split('. ', 1)[1])};"
        "\nconsole.log(JSON.stringify([MAIL_PREVIEW_TRAILER.test(p),MAIL_FETCH_ONLY.test(f)]));"
    )
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == [True, True]
