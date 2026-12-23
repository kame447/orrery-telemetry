"""The Cockpit vendors this file byte for byte; its copy has to follow this hash."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Upstream bc3a222c plus the fork's lines: Codex's "persistent" effort and the agy timer row.
SHA256 = "1bd4598329add4a7e775ed57fd8afd2ce19c97b25d1a501b570ebefce4b71da2"


def test_core_is_the_stage_8_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
