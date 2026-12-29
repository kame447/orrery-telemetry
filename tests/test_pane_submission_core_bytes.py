"""The Cockpit vendors this file byte for byte."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# With upstream PR 1388. The Cockpit keeps f45e8914 until upstream syncs its copy.
SHA256 = "aa36c782042b8f3e02908919a937bbcf96c0a3617f21f9dc89e6b2659ca5c666"


def test_core_is_the_vendored_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
