"""Synthetic route and broker checks; never contact a real credential store."""
import json
from pathlib import Path
import runpy
import stat
import struct
import sys
from types import SimpleNamespace

import pytest

HOOKS = Path(__file__).resolve().parents[1] / 'hooks'
LOCAL = runpy.run_path(str(HOOKS / 'local_inference_credentials.py'))
READER = runpy.run_path(str(HOOKS / 'llm_secret_reader.py'))
ID = 'local-example'
URL = 'http://127.0.0.1:12345/v1'
REF = {'store': 'local-inference', 'connection': ID}
SPEC = {'credential_ref': REF, 'model_source': 'server', 'kind': 'strata', 'urls': [URL]}


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'linux')


@pytest.mark.parametrize('bad', ['https://remote.invalid', 'http://localhost:1',
    'http://127.0.0.1:1@external.invalid', 'http://127.0.0.1:01', 'http://127.0.0.1:0',
    'http://127.0.0.1:65536', URL + '?', URL + '#', URL + '/..', URL + '\n', None])
def test_reject_noncanonical_routes(bad):
    with pytest.raises(ValueError, match='^invalid_credential_ref$'):
        LOCAL['local_route'](ID, {**SPEC, 'urls': [bad]})


@pytest.mark.parametrize('change', [{'urls': [URL, URL]}, {'kind': 'deepseek'},
    {'credential_ref': {**REF, 'connection': 'other'}}, {'credential_ref': {**REF, 'path': 'file'}},
    {'keychain': {}}, {'auth_command': []}, {'model_source': 'opencode-go'}])
def test_reject_cross_provider(change):
    with pytest.raises(ValueError, match='^invalid_credential_ref$'):
        LOCAL['local_route'](ID, {**SPEC, **change})


def test_platform_and_generic_reader_exclusion(monkeypatch):
    assert LOCAL['local_route'](ID, {}) is None
    with pytest.raises(ValueError, match='^invalid_credential_ref$'):
        READER['read_ref'](REF)
    monkeypatch.setattr(sys, 'platform', 'darwin')
    with pytest.raises(ValueError, match='^unsupported_credential_store$'):
        LOCAL['local_route'](ID, SPEC)


@pytest.mark.parametrize('reply', [b'', b'bad reply', b'X' * 64 + b'\n', b'a' * 64 + b'\n!'])
def test_fixed_error(monkeypatch, reply):
    read = LOCAL['read_local']
    monkeypatch.setitem(read.__globals__, '_exchange', lambda *_: reply)
    with pytest.raises(ValueError, match='^credential_unavailable$'):
        read(ID, SPEC)


@pytest.mark.parametrize('peer', [1000, 1001])
def test_reader_manifest_unix_protocol(monkeypatch, tmp_path, peer):
    manifest = tmp_path / 'fixture.json'
    manifest.write_text(json.dumps({'backends': {ID: SPEC}}))
    sent = []
    class Client:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, timeout): assert 0 < timeout <= 2
        def connect(self, path): assert path == '/run/user/1000/orrery-local-inference/local-example.sock'
        def getsockopt(self, *args): return struct.pack('iII', 9, peer, 1000)
        def sendall(self, value): sent.append(value)
        def shutdown(self, how): pass
        def recv(self, size): return next(self.rows)
        rows = iter([b'a' * 10, b'a' * 54 + b'\n', b''])
    def meta(path):
        mode = (stat.S_IFSOCK | 0o600) if path.suffix == '.sock' else (stat.S_IFDIR | 0o700)
        return SimpleNamespace(st_uid=1000, st_mode=mode)
    monkeypatch.setattr(LOCAL['os'], 'geteuid', lambda: 1000)
    monkeypatch.setattr(Path, 'lstat', meta)
    monkeypatch.setattr(LOCAL['socket'], 'SO_PEERCRED', 17, raising=False)
    monkeypatch.setattr(LOCAL['socket'], 'socket', lambda *_: Client())
    if peer == 1000:
        assert READER['read_selected'](manifest, ID, URL) == 'a' * 64
        assert sent == [f'ISSUE {ID} {URL}\n'.encode()]
    else:
        with pytest.raises(ValueError, match='^credential_unavailable$'):
            READER['read_selected'](manifest, ID, URL)
        assert not sent


def test_manifest_switch_cannot_cross_credential_boundary(tmp_path, monkeypatch):
    manifest = tmp_path / 'fixture.json'
    manifest.write_text(json.dumps({'backends': {ID: SPEC}}))
    with pytest.raises(ValueError, match='^invalid_credential_ref$'):
        READER['read_selected'](manifest, ID)
    with pytest.raises(ValueError, match='^invalid_credential_ref$'):
        READER['read_selected'](manifest, ID, URL.replace('12345', '12346'))
    cloud = {'store': 'secret-service', 'attributes': {'service': 'fixture'}}
    manifest.write_text(json.dumps({'backends': {ID: {**SPEC, 'credential_ref': cloud}}}))
    monkeypatch.setitem(READER['read_selected'].__globals__, 'read_ref',
                        lambda *args: pytest.fail('must never read a cloud credential'))
    with pytest.raises(ValueError, match='^invalid_credential_ref$'):
        READER['read_selected'](manifest, ID, URL)
