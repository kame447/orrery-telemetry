"""Two isolated synthetic credentials, real child-home builder, no live logins."""
import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from dashboard import codex_models
from dashboard.quotas.codex_accounts import named_codex_providers
from test_spawn_child_codex_bin import _script
from test_gemini_new_agent import server, gemini_env, _gemini_payload  # noqa: F401
from test_gemini_new_agent import _no_live_gemini_catalog, _isolated_claude_catalog, isolate_codex_discovery_cache  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.name != 'posix', reason='POSIX home isolation')
def test_two_named_homes_build_in_parallel_and_refuse_account_switch(tmp_path):
    runtime = tmp_path / 'runtime'
    states = runtime / 'child-agents'
    states.mkdir(mode=0o700, parents=True)
    runner = tmp_path / 'run-mcp.sh'
    runner.write_text('#!/bin/bash\nexit 0\n')
    runner.chmod(0o700)
    profiles = {}
    for index, (name, account) in enumerate([('Red-Euler', 'personal'), ('Blue-Curie', 'lab')], 1):
        source = tmp_path / account
        source.mkdir(mode=0o700)
        (source / 'config.toml').write_text('cli_auth_credentials_store = "file"\n')
        (source / 'auth.json').write_text(json.dumps({'fixture': account}))
        (source / 'auth.json').chmod(0o600)
        token = runtime / ('agent_token_' + name)
        token.write_text('synthetic-owner-token')
        token.chmod(0o600)
        state = states / (name + '.json')
        state.write_text(json.dumps(dict(agent_name=name, agent_id=index, project_key='/fixture',
                                         program='codex', provider='codex', registration_token='synthetic-owner-token')))
        state.chmod(0o600)
        home = states / (name + '.codex-home')
        args = [sys.executable, str(ROOT / 'hooks/child_resume.py'), 'build-home', '--runtime-dir', str(runtime),
                '--home', str(home), '--source', str(source), '--runner', str(runner), '--child', name,
                '--project-key', '/fixture', '--token-file', str(token), '--mcp-url', 'http://127.0.0.1:18765/mcp',
                '--mail-env', str(tmp_path / 'mail.env'), '--bearer-mode', 'auto', '--python-bin', sys.executable,
                '--mcp-profile', 'inherit']
        env = dict(os.environ, AGENTSTACK_NAMED_CODEX_HOME=str(source), AGENTSTACK_NAMED_CODEX_ID=account)
        profiles[account] = (args, env, home, state, source)
    def build(profile):
        args, env, *_ = profile
        return subprocess.run(args, env=env, capture_output=True, text=True, timeout=20)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(build, profiles.values()))
    for result in results:
        assert result.returncode == 0, result.stderr
    for account, (args, env, home, state, source) in profiles.items():
        assert (home / 'auth.json').resolve() == source / 'auth.json'
        assert (home / 'sessions').resolve() == source / 'sessions'
        assert json.loads(state.read_text())['named_codex_id'] == account
        assert json.loads(state.read_text())['named_codex_home'] == str(source)
    # Two independent subprocesses actually consume the separate homes.
    def run_fake(profile):
        _, env, home, _, _ = profile
        return subprocess.check_output([sys.executable, '-c', 'import os,json,pathlib; print(json.loads((pathlib.Path(os.environ["CODEX_HOME"])/"auth.json").read_text())["fixture"])'], env=dict(env, CODEX_HOME=str(home)), text=True).strip()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run_fake, profiles.values())) == ['personal', 'lab']
    args, env, home, state, source = profiles['lab']
    changed = dict(env, AGENTSTACK_NAMED_CODEX_HOME=str(profiles['personal'][-1]))
    assert build((args, changed)).returncode != 0
    assert json.loads(state.read_text())['named_codex_home'] == str(source)


@pytest.mark.parametrize('standalone', [True, False])
@pytest.mark.parametrize('dry_run', [True, False])
def test_gemini_refuses_a_codex_account(gemini_env, standalone, dry_run):
    payload = _gemini_payload(gemini_env, standalone=standalone)
    if standalone:
        del payload['parent'], payload['resources']
    result = server.do_spawn(dict(payload, dry_run=dry_run, codex_account='lab'))
    assert not result['ok'] and 'codex_account' in result['error']
    assert not gemini_env.launches.launched and not gemini_env.launches.mcp_calls


FAKE_CODEX = '''#!%s
import json, os, sys
if '--version' in sys.argv:
    print('codex-cli 0.160.1')
    raise SystemExit()
for line in sys.stdin:
    message = json.loads(line)
    if 'id' in message:
        result = {'account/read': {'account': {'type': 'chatgpt', 'email': 'lab@example.test'}},
                  'account/rateLimits/read': {'rateLimits': {'primary': {
                      'windowDurationMins': 300, 'usedPercent': 8}}}}.get(message['method'], {})
        print(json.dumps({'id': message['id'], 'result': result}), flush=True)
'''


@pytest.mark.skipif(os.name != 'posix', reason='POSIX home isolation')
@pytest.mark.parametrize('variable, saved, on_path', [
    ('retired', 'usable', False),   # the variable is stale, env.sh is current
    (None, 'usable', False),        # only env.sh names the CLI
    ('retired', 'retired', True),   # both are stale, PATH has the CLI
])
def test_a_named_account_uses_the_verified_cli(tmp_path, monkeypatch, variable, saved, on_path):
    home = tmp_path / 'home'
    command = _script(home / '.local/bin/codex', FAKE_CODEX % sys.executable)
    paths = {'usable': str(command), 'retired': str(tmp_path / 'retired/codex'), None: None}
    (home / '.agentstack').mkdir(parents=True)
    (home / '.agentstack/env.sh').write_text(f'export AGENTSTACK_CODEX_BIN={paths[saved]}\n')
    for key, value in {'HOME': home, 'AGENTSTACK_HOME': home / '.agentstack', 'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.named-codex',
                       'AGENTSTACK_HOOKS_DIR': ROOT / 'hooks',
                       'AGENTSTACK_CHILD_SHELL': '/bin/bash', 'CODEX_HOME': home / '.codex',
                       'PATH': (f'{command.parent}:' if on_path else '') + '/usr/bin:/bin'}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv('AGENTSTACK_CODEX_BIN', raising=False)
    if variable:
        monkeypatch.setenv('AGENTSTACK_CODEX_BIN', paths[variable])
    profile = home / 'profiles/lab'
    profile.mkdir(mode=0o700, parents=True)
    profile.parent.chmod(0o700)
    for name, content in (('account.json', '{"email": "lab@example.test"}'), ('auth.json', '{}')):
        (profile / name).write_text(content)
        (profile / name).chmod(0o600)
    codex_models._VERSION_CACHE.clear()

    [account] = named_codex_providers(profile.parent)

    assert account.command == str(command)
    assert account.read().provider == 'codex:lab'


@pytest.mark.skipif(os.name != 'posix', reason='POSIX home isolation')
def test_a_cli_the_resolver_rejected_is_not_run_for_a_named_account(tmp_path, monkeypatch):
    home, calls = tmp_path / 'home', tmp_path / 'calls'
    command = _script(tmp_path / 'old/codex', f'echo "$1" >> {calls}\nexit 1\n')
    for key, value in {'HOME': home, 'AGENTSTACK_HOME': home / '.agentstack', 'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.named-codex',
                       'AGENTSTACK_HOOKS_DIR': ROOT / 'hooks',
                       'AGENTSTACK_CHILD_SHELL': '/bin/bash', 'CODEX_HOME': home / '.codex',
                       'PATH': f'{command.parent}:/usr/bin:/bin', 'AGENTSTACK_CODEX_BIN': command}.items():
        monkeypatch.setenv(key, str(value))
    profile = home / 'profiles/lab'
    profile.mkdir(mode=0o700, parents=True)
    profile.parent.chmod(0o700)
    for name, content in (('account.json', '{"email": "lab@example.test"}'), ('auth.json', '{}')):
        (profile / name).write_text(content)
        (profile / name).chmod(0o600)
    codex_models._VERSION_CACHE.clear()

    (profile / 'config.toml').write_text('[plugins."agentstack-codex-app@agentstack-local"]\nenabled=true\n')
    (profile / 'config.toml').chmod(0o600)
    monkeypatch.setenv('AGENTSTACK_CODEX_ACCOUNTS_DIR', str(profile.parent))
    monkeypatch.setattr(server, 'FRESH_MODE', False)
    monkeypatch.setattr(server, 'GLOBAL_MODE', False)
    monkeypatch.setattr(server, 'spawn_with_launch_spec', lambda *a: pytest.fail('nothing may start'))

    [account] = named_codex_providers()
    with pytest.raises(OSError, match='no usable Codex CLI'):
        account.read()
    result = server.do_spawn(dict(provider='codex', codex_account='lab', standalone=True,
                                  model='gpt-6.1-sol', task='fixture', dir=str(home)))

    assert not result['ok'] and 'No usable Codex CLI' in result['error']
    assert 'app-server' not in calls.read_text()
