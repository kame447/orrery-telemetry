"""The Cockpit vendors this file byte for byte."""
import hashlib
from pathlib import Path
import runpy

CORE = Path(__file__).resolve().parents[1] / "bin/lib/pane_submission_core.py"
# Cockpit 7a18fa60 pins this version, including Claude's suggestions in the light theme.
SHA256 = "f45e8914d8297c6d077f8dedc1be089de8e455a2269a7b1856cd854a22e87a6b"


def test_core_is_the_vendored_version_and_loads_on_its_own():
    assert hashlib.sha256(CORE.read_bytes()).hexdigest() == SHA256
    assert runpy.run_path(str(CORE))["CODEX_EFFORT_FOOTER"].fullmatch("gpt-fixture persistent")
