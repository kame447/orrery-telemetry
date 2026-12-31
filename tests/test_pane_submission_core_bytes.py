"""The Cockpit vendors this file byte for byte."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Also pinned by Cockpit's scripts/sync_pane_submission_core.py (Telemetry 7f6f83d1).
SHA256 = "e3156b0288d683491f251b7853a5a10e5dfac9ddae2972f0f76c00ebe0072d91"


def test_core_is_the_vendored_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
