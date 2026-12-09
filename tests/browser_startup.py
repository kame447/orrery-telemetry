"""Argv for every Chrome/Chromium a test starts: keychain-free, temporary profile.

Without --use-mock-keychain and --password-store=basic, Chrome asks macOS for
the "Chrome Safe Storage" keychain password and the dialog blocks the operator
(the same problem as kame447/orrery#69). Every test browser is built here;
tests/test_browser_launch_keychain.py fails any launch that is not.
"""
from __future__ import annotations

from pathlib import Path
import os
import tempfile

KEYCHAIN_FREE_FLAGS = ("--use-mock-keychain", "--password-store=basic")
_OWNED_FLAGS = ("--use-mock-keychain", "--password-store", "--user-data-dir")


def _temporary_roots() -> set[Path]:
    home = Path.home().resolve()
    roots = {Path(tempfile.gettempdir()), Path("/tmp")}
    for name in ("TMPDIR", "RUNNER_TEMP"):
        if os.environ.get(name):
            roots.add(Path(os.environ[name]))
    resolved = {root.resolve() for root in roots}
    # "/" or $HOME (or an ancestor of it) is never a temporary root.
    return {root for root in resolved if root != Path(root.anchor) and root not in (home, *home.parents)}


def throwaway_chrome_argv(chrome, profile, *args) -> list[str]:
    """argv for a throwaway browser: both keychain-free flags plus a
    --user-data-dir that must be strictly inside a temporary directory.

    The caller may not pass the keychain or profile flags itself."""
    profile = Path(profile)
    if not profile.is_absolute():
        raise ValueError("browser profile must be an absolute temporary directory")
    resolved = profile.resolve()
    if not any(root in resolved.parents for root in _temporary_roots()):
        raise ValueError(f"browser profile {resolved} is not under a temporary directory")
    for arg in map(str, args):
        if arg.startswith(_OWNED_FLAGS):
            raise ValueError(f"throwaway_chrome_argv sets {arg.split('=')[0]} itself")
    return [str(chrome), *KEYCHAIN_FREE_FLAGS, f"--user-data-dir={profile}", *map(str, args)]
