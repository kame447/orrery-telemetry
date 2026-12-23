"""The Cockpit vendors this file byte for byte; nothing in Telemetry imports it yet."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Upstream bc3a222c plus the fork's one line: Codex's "persistent" effort.
SHA256 = "cb9f791e9b6c1d4ee08d59fe51bf771fede9a516362edcf535ead04fdc81d495"


def test_core_is_the_stage_8_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
