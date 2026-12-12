"""Opt-in, local-only named Codex account configuration (no credential copying)."""
from __future__ import annotations

import json
import logging
import os
import re
import stat
from pathlib import Path

from .codex import CodexQuotaProvider

LOG = logging.getLogger(__name__)
ID = re.compile(r"[a-z][a-z0-9-]{0,31}")


def _private(path: Path, *, directory: bool) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    return (kind(info.st_mode) and not info.st_mode & 0o077
            and (directory or info.st_nlink == 1)
            and (not hasattr(os, 'getuid') or info.st_uid == os.getuid()))


def named_codex_providers(root: Path | None = None) -> list[CodexQuotaProvider]:
    """Read only explicitly registered homes; never read auth.json contents."""
    # POSIX ownership/mode checks are required for this first implementation.
    if os.name != "posix":
        return []
    if root is None:
        configured = os.environ.get('AGENTSTACK_CODEX_ACCOUNTS_DIR')
        if not configured:
            return []
        root = Path(configured).expanduser()
    if not _private(root, directory=True):
        return []
    default = Path(os.environ.get('CODEX_HOME') or '~/.codex').expanduser().resolve()
    providers = []
    seen = set()
    try:
        homes = sorted(root.iterdir())
    except OSError:
        return []
    for home in homes:
        if not ID.fullmatch(home.name) or not _private(home, directory=True):
            continue
        if home.resolve() == default:
            continue
        manifest = home / 'account.json'
        if not _private(manifest, directory=False):
            continue
        # A symlink into another profile would defeat the separation.
        if not _private(home / 'auth.json', directory=False):
            continue
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            email = data.get('email') if isinstance(data, dict) else None
            if not isinstance(email, str) or not email.strip() or email in seen:
                continue
            provider = CodexQuotaProvider(account_id=home.name, codex_home=home,
                                          expected_email=email)
        except (OSError, ValueError):
            LOG.warning('Invalid named Codex account configuration; skipped')
            continue
        seen.add(email)
        providers.append(provider)
    return providers
