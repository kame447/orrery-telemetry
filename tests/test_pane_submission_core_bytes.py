"""The Cockpit vendors this file byte for byte."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Cockpit d0c042fd pins this version, including the Antigravity mode line beside the queue hint.
SHA256 = "9da81af0e2bc5fe1e6c272b93e7407a1d1018e152d63d1d444d0798b02ac5610"


def test_core_is_the_vendored_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
