"""The Cockpit vendors this file byte for byte."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Upstream 93b757152 plus the fork's one line: Codex's "persistent" effort.
SHA256 = "f160fd9af8102826ec5e78f33d46d75ca9b3b78b450925dd6d17c22d36f77235"


def test_core_is_the_vendored_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
