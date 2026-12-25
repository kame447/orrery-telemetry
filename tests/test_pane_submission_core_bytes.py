"""The Cockpit vendors this file byte for byte."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Upstream ffc32fbd3 plus the fork's one line: Codex's "persistent" effort.
SHA256 = "c081197d2cc3db07f9381ec06311e79f1e3e048690d52d3f3c89f3b2b66ff7b0"


def test_core_is_the_vendored_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
