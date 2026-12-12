"""Unprivileged filesystem admission fixtures for the native root broker."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='Darwin payload/ACL validation')


@pytest.fixture(scope='module')
def payload_checker(tmp_path_factory):
    compiler = shutil.which('swiftc')
    if not compiler:
        pytest.skip('Swift compiler unavailable')
    directory = tmp_path_factory.mktemp('closed-payload-build')
    binary = directory / 'payload-check'
    source = Path(__file__).resolve().parents[1] / 'dashboard/travel_closed_ipc.swift'
    compiled = subprocess.run([compiler, '-D', 'CLOSED_DISPLAY_PAYLOAD_TEST', str(source), '-o', str(binary)],
                              capture_output=True, text=True, timeout=90)
    assert compiled.returncode == 0, compiled.stderr

    def check(path, *, root_owner=False):
        result = subprocess.run([str(binary), 'root' if root_owner else 'owned', str(path)],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode in (0, 1), result.stderr
        return result.returncode == 0

    return check


@pytest.fixture
def payload(tmp_path):
    directory = tmp_path / 'payload'
    for file in ('runtime/bin/python3', 'runtime/lib/python3.13/encodings/__init__.py',
                 'dashboard/travel_closed_worker.py', 'dashboard/travel_closed_provider.py',
                 'dashboard/travel_mode.py', 'dashboard/travel_closed_paths.py', 'dashboard/__init__.py'):
        target = directory / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('fixture only\n')
    (directory / 'runtime/bin/python3').chmod(0o700)
    return directory


def test_private_payload_tree_is_admitted_but_user_owned_production_is_not(payload_checker, payload):
    assert payload_checker(payload)
    assert not payload_checker(payload, root_owner=True)


@pytest.mark.parametrize('file,kind', [
    ('runtime/bin/python3', 'symlink'),
    ('dashboard/travel_closed_provider.py', 'symlink'),
    ('runtime/lib/.hidden.py', 'writable'),
    ('dashboard/__init__.py', 'writable'),
    ('runtime/lib/python3.13/encodings', 'writable'),
    ('dashboard/pipe', 'fifo'),
    ('runtime/pyvenv.cfg', 'venv'),
    ('runtime/bin/pyvenv.cfg', 'venv'),
])
def test_mutable_indirect_or_external_payload_is_refused(payload_checker, payload, file, kind):
    target = payload / file
    if kind == 'symlink':
        target.unlink()
        outside = payload.parent / 'outside'
        outside.write_text('outside fixture\n')
        target.symlink_to(outside)
    elif kind == 'writable':
        if not target.exists():
            target.write_text('hidden fixture\n')
        target.chmod(0o777 if target.is_dir() else 0o666)
    elif kind == 'fifo':
        os.mkfifo(target)
    else:
        target.write_text('home = /untrusted/python\n')
    assert not payload_checker(payload)


def test_payload_root_symlink_is_refused(payload_checker, payload):
    indirect = payload.parent / 'linked'
    indirect.symlink_to(payload, target_is_directory=True)
    assert not payload_checker(indirect)


def test_acl_write_grant_is_refused_even_with_private_mode_bits(payload_checker, payload):
    target = payload / 'dashboard/travel_closed_worker.py'
    import pwd
    owner = pwd.getpwuid(os.getuid()).pw_name
    subprocess.run(['chmod', '+a', f'user:{owner} allow write', str(target)],
                   check=True, capture_output=True, text=True)
    assert target.stat().st_mode & 0o022 == 0
    assert not payload_checker(payload)
