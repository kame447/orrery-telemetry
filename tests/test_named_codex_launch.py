"""Two isolated synthetic credentials, real child-home builder, no live logins."""
import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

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
