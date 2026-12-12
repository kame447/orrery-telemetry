"""Opt-in, local-only named Codex account configuration (no credential copying)."""
from __future__ import annotations

import json
import logging
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

from .codex import CodexQuotaProvider, _read_app_server_rate_limits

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


def register_account(root: Path, account_id: str, *, command: str, expected_email: str, login=None, identify=None, device_auth: bool = False) -> None:
    """Interactive local enrollment; never overwrite an existing profile."""
    if (os.name != 'posix' or not ID.fullmatch(account_id) or not root.is_absolute()
            or not expected_email.strip()):
        raise ValueError('invalid account registration')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not _private(root, directory=True):
        raise ValueError('account root must be private')
    home = root / account_id
    default = Path(os.environ.get('CODEX_HOME') or '~/.codex').expanduser().resolve()
    if home.resolve() == default:
        raise ValueError('cannot enroll the existing default home')
    if os.path.lexists(home):
        raise FileExistsError('account home already exists')
    identify = identify or _read_app_server_rate_limits
    # Identify the existing default login without reading its credentials or
    # changing its auth store. Do not enroll a duplicate under another label.
    try:
        current = identify(command, timeout=12, identity_only=True)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        current = {}
    if current.get('email') == expected_email:
        raise ValueError('account is already the default login')
    if any(p.expected_email == expected_email for p in named_codex_providers(root)):
        raise ValueError('account already registered')
    home.mkdir(mode=0o700)  # existing profile: refuse, never re-login or overwrite
    config = home / 'config.toml'
    with os.fdopen(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        f.write('cli_auth_credentials_store = "file"\n')
    env = dict(os.environ, CODEX_HOME=str(home))
    for key in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'CODEX_ACCESS_TOKEN'):
        env.pop(key, None)
    login = login or subprocess.run
    login([command, 'login'] + (['--device-auth'] if device_auth else []), env=env, check=True)
    if not _private(home / 'auth.json', directory=False):
        raise ValueError('official login did not create a private auth file')
    identity = identify(command, timeout=12, codex_home=home, identity_only=True)
    email = identity.get('email')
    if not isinstance(email, str) or email != expected_email:
        raise ValueError('ChatGPT login does not match intended account')
    if any(p.expected_email == email for p in named_codex_providers(root)):
        raise ValueError('account already registered')
    # The authenticated email is local metadata, never returned to the browser.
    with os.fdopen(os.open(home / 'account.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        json.dump({'email': email}, f)


def resolve_account_cli() -> str:
    # Reuse the same validated launcher policy as NEW AGENT. A stale shell
    # override must not mask the installed, usable CLI.
    try:
        from dashboard.codex_models import resolve_launcher
    except ModuleNotFoundError:
        from codex_models import resolve_launcher
    return resolve_launcher().binary


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description='Enroll an isolated Codex account using official login')
    parser.add_argument('account_id')
    parser.add_argument('--device-auth', action='store_true', help='Use the official device authorization flow')
    args = parser.parse_args()
    configured = os.environ.get('AGENTSTACK_CODEX_ACCOUNTS_DIR')
    if not configured:
        parser.error('set AGENTSTACK_CODEX_ACCOUNTS_DIR')
    command = resolve_account_cli()
    if not command:
        parser.error('no usable Codex CLI found; check the Orrery launcher configuration')
    try:
        expected_email = input('Email address of the intended ChatGPT account: ').strip()
        register_account(Path(configured).expanduser(), args.account_id, command=command,
                         expected_email=expected_email, device_auth=args.device_auth)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print('Enrollment not completed; existing credentials were not changed. Inspect the new profile locally before retrying. (' + type(exc).__name__ + ')', file=sys.stderr)
        return 1
    print('Account registered; restart the Telemetry service to load it.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
