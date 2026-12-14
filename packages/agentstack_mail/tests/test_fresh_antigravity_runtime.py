"""Native-shaped fixture over real fresh hooks, proxy, stream and private socket.

No real provider account or tmux is used here; platform acceptance is separate.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shlex
import runpy
import signal
import sys
import time
from uuid import uuid4

import pytest

from agentstack_mail import fresh_antigravity as agy
from agentstack_mail.fresh_antigravity import _exchange
from agentstack_mail.fresh_antigravity_end import release_native_reservations
from agentstack_mail.fresh_child import family, handoff, prepare, status
from agentstack_mail.fresh_client import FreshBoundClient
from agentstack_mail.fresh_runtime import _read_private
from agentstack_mail.storage_origin_contract import B1Error, digest
from test_fresh_antigravity_core import SyntheticTransport
from test_fresh_guard import grant, live
from test_fresh_notifications import rows
from test_fresh_proxy import environment

ROOT = Path(__file__).resolve().parents[3]

NATIVE = r'''
import json, os, pathlib, re, signal, subprocess, sys, time, uuid

args = sys.argv[1:]
assert args[args.index('--input-format') + 1] == 'stream-json'
assert args[args.index('--output-format') + 1] == 'stream-json'
assert not {'--mode', '--dangerously-skip-permissions'} & set(args)
integration = pathlib.Path(args[args.index('--add-dir') + 1])
resuming = '--conversation' in args
session = args[args.index('--conversation') + 1] if resuming else str(uuid.uuid4())
trace = pathlib.Path(os.environ['AGY_TEST_TRACE'])
mode = os.environ.get('AGY_TEST_MODE', 'normal')
state = pathlib.Path(os.environ['AGENTSTACK_FRESH_CLIENT_CONTEXT']).parent / 'launch/runs' / os.environ['AGENTSTACK_FRESH_LAUNCH_ID']
conversations = pathlib.Path(os.environ['AGY_TEST_CONVERSATIONS'])
conversations.mkdir(mode=0o700, exist_ok=True)
conversation = conversations / (session + '.json')
workspaces = json.loads(conversation.read_text())['workspacePaths'] if resuming else [str(integration), os.getcwd()]
workspaces = list(dict.fromkeys([*workspaces, str(integration)]))
conversation.write_text(json.dumps(dict(workspacePaths=workspaces)))
conversation.chmod(0o600)
# Native resume restores paths, rereads their configurations, and omits SessionStart.
sources = workspaces if os.environ.get('AGY_TEST_HISTORY_ORDER') == 'old-first' else [
    str(integration), *[path for path in workspaces if path != str(integration)]]
groups, servers = [], {}
for source in sources:
    folder = pathlib.Path(source) / '.agents'
    hooks_path = folder / 'hooks.json'
    if hooks_path.exists() and not (source == str(integration)
            and os.environ.get('AGY_TEST_SKIP_CURRENT_HOOKS') == '1'):
        groups.extend((source, name, hooks) for name, hooks in json.loads(hooks_path.read_text()).items())
    mcp_path = folder / 'mcp_config.json'
    if mcp_path.exists():
        servers.update(json.loads(mcp_path.read_text())['mcpServers'])
assert len(servers) == 1
mcp = next(iter(servers.values()))

def record(kind, **values):
    with trace.open('a') as output:
        output.write(json.dumps(dict(kind=kind, monotonic=time.monotonic(), **values)) + '\n')

def emit(kind, **values):
    print(json.dumps(dict(event=kind, **values)), flush=True)

def hook(event, extra=None, env_changes=None, *, phase=None):
    payload = dict(conversationId=session, workspacePaths=workspaces)
    payload.update(extra or {})
    combined = {}
    matched = False
    for source, group_name, hooks in groups:
        handlers = hooks.get(event, [])
        if event in ('PreToolUse', 'PostToolUse'):
            name = payload['toolCall']['name']
            handlers = [handler for group in handlers
                        if group.get('matcher', '') in ('', '*') or re.search(group['matcher'], name)
                        for handler in group['hooks']]
        for handler in handlers:
            matched = True
            details = dict(event=event, phase=phase or event, source=source, group=group_name)
            record('hook-start', **details)
            result = subprocess.run(['/bin/bash', '-c', handler['command']], input=json.dumps(payload),
                cwd=os.getcwd(), env=dict(os.environ, **(env_changes or {})), capture_output=True,
                text=True, timeout=30)
            record('hook-exit', returncode=result.returncode, **details)
            assert result.returncode == 0, result.stderr
            answer = json.loads(result.stdout)
            record('hook-result', answer=answer, decision=answer.get('decision'),
                   termination=answer.get('terminationBehavior'),
                   hook_ready=(state / 'antigravity/hook-session.json').exists(), **details)
            if answer.get('decision') == 'deny' or answer.get('terminationBehavior') == 'terminate':
                return answer
            if answer.get('injectSteps'):
                combined.setdefault('injectSteps', []).extend(answer['injectSteps'])
            combined.update({key: value for key, value in answer.items() if key != 'injectSteps'})
    if not matched:
        record('hook-unmatched', event=event, phase=phase or event,
               tool=payload.get('toolCall', {}).get('name'))
    return combined

def continue_after(answer):
    if answer.get('terminationBehavior') != 'terminate':
        return True
    response = '\n'.join(step['errorMessage']['userMessage'] for step in answer.get('injectSteps', [])
                         if 'errorMessage' in step)
    emit('result', result=dict(status='ERROR', response=response, denied_actions=[]))
    record('result-error', response=response)
    return False

def proxy_call(name, arguments):
    requests = [dict(jsonrpc='2.0', id=1, method='initialize'),
        dict(jsonrpc='2.0', id=2, method='tools/call',
             params=dict(name=name, arguments=arguments))]
    record('proxy-start', phase=name)
    result = subprocess.run([mcp['command'], *mcp['args']],
        env=dict(os.environ, **mcp['env']), cwd=mcp['cwd'],
        input=''.join(json.dumps(row) + '\n' for row in requests),
        capture_output=True, text=True, timeout=30)
    record('proxy-exit', phase=name, returncode=result.returncode)
    assert result.returncode == 0, result.stderr
    reply = json.loads(result.stdout.splitlines()[-1])
    assert not reply['result'].get('isError'), reply
    return json.loads(reply['result']['content'][0]['text'])

record('native', pid=os.getpid(), session=session, workspaces=workspaces,
       hook_sources=[source for source, _, _ in groups])
for index, raw in enumerate(sys.stdin, 1):
    message = json.loads(raw)
    assert message['event'] == 'user'
    content = message['message']['content']
    record('input', index=index, content=content,
           native_ready=(state / 'session.json').exists(),
           hook_ready=(state / 'antigravity/hook-session.json').exists())
    if index == 1:
        if os.environ.get('AGY_TEST_BOOTSTRAP_GATE'):
            gate = pathlib.Path(os.environ['AGY_TEST_BOOTSTRAP_GATE'])
            deadline = time.monotonic() + 45
            while not gate.exists():
                assert time.monotonic() < deadline, 'bootstrap gate was not released'
                time.sleep(.01)
        # Exercise init arriving while the real SessionStart subprocess is still pending.
        if mode != 'missing-init':
            emit('init', conversation_id=session)
        if mode != 'missing-hook' and not resuming:
            observed = hook('SessionStart')
            if not continue_after(observed):
                break
            record('session-hook', result=observed)
    if resuming and index == 1 and os.environ.get('AGY_TEST_SKIP_CURRENT_HOOKS') == '1':
        blocked = hook('PreToolUse', dict(toolCall=dict(name='write_file',
            args=dict(Path=str(pathlib.Path.cwd() / 'owned.txt')))), phase='pre-ready-guard')
        record('pre-ready-guard', result=blocked)
    checked = hook('PreInvocation')
    if not continue_after(checked):
        break
    if index == 2 and os.environ.get('AGY_TEST_GUARDS') == '1':
        decisions = {}
        for tool in ('write_file', 'edit_file'):
            for name in ('owned.txt', 'unreserved.txt', 'foreign.txt'):
                phase = tool + '/' + name
                decisions[phase] = hook('PreToolUse', dict(toolCall=dict(name=tool,
                    args=dict(Path=str(pathlib.Path.cwd() / name)))), phase=phase)
        decisions['foreign-context'] = hook('PreToolUse', dict(toolCall=dict(name='write_file',
            args=dict(Path=str(pathlib.Path.cwd() / 'owned.txt')))),
            {'AGENTSTACK_FRESH_CLIENT_CONTEXT': os.environ['AGY_TEST_OTHER_CONTEXT']},
            phase='foreign-context')
        for unsupported in ('notebook_edit', 'sed_file'):
            decisions[unsupported] = hook('PreToolUse',
                dict(toolCall=dict(name=unsupported, args={})), phase=unsupported)
        record('guard-proxy', decisions=decisions, status=proxy_call('runtime_status', {}))
    if resuming and index == 2 and os.environ.get('AGY_TEST_RESUME_MAIL') == '1':
        decisions = {name: hook('PreToolUse', dict(toolCall=dict(name='write_file',
            args=dict(Path=str(pathlib.Path.cwd() / name)))), phase='resume/' + name)
            for name in ('owned.txt', 'unreserved.txt')}
        owner = proxy_call('runtime_status', {})
        inbox = proxy_call('fetch_inbox', {})
        message = next(row for row in inbox if row['subject'] == 'Native resume continuation')
        reply = proxy_call('reply_message', {'message_id': message['id'], 'body_md': message['body_md']})
        record('resume-proxy', status=owner, reply=reply, decisions=decisions)
    if mode == 'reparent-probe' and index == 2:
        pid_path = pathlib.Path.cwd() / 'orphan.pid'
        release_path = pathlib.Path.cwd() / 'release-orphan'
        helper = subprocess.Popen([sys.executable, '-c', 'import os,pathlib,sys,time\nif os.fork():\n    os._exit(0)\nos.setsid()\npathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\ndeadline=time.monotonic()+90\nwhile not pathlib.Path(sys.argv[2]).exists() and time.monotonic()<deadline:\n    time.sleep(.05)\n', str(pid_path), str(release_path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        assert helper.wait(timeout=5) == 0
        deadline = time.monotonic() + 5
        while not pid_path.exists():
            assert time.monotonic() < deadline
            time.sleep(.01)
        record('active-crash', member_pid=int(pid_path.read_text()))
        while True:
            time.sleep(.1)
    if mode in ('active-crash', 'escape-probe') and index == 2:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        member = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'], start_new_session=(mode == 'escape-probe'))
        record('active-crash', member_pid=member.pid)
        while True:
            time.sleep(.1)
    emit('result', result=dict(status='SUCCESS', response='READY' if index == 1 else content,
                               denied_actions=[]))
    record('result', index=index)
    if mode in ('provider-group-stop', 'provider-group-hangup') and index == 2:
        signum = signal.SIGHUP if mode == 'provider-group-hangup' else signal.SIGTERM
        signal.signal(signum, signal.SIG_IGN)
        assert os.getpid() == os.getpgrp() == os.getsid(0)
        os.killpg(os.getpgrp(), signum)
        break
'''


def trace_rows(path):
    if not path.exists():return []
    raw = path.read_bytes()
    complete = raw.rsplit(b'\n', 1)[0] if b'\n' in raw else b''
    return [json.loads(line) for line in complete.splitlines() if line]


async def until(check, process, log, timeout=60, *, trace=None):
    def diagnostic():
        tail = [] if trace is None else [
            {key: row[key] for key in ('kind', 'monotonic', 'event', 'phase', 'returncode', 'decision', 'termination')
             if key in row} for row in trace_rows(trace)[-12:]]
        return log.read_text() + '\nRecent native phases: ' + json.dumps(tail)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:return result
        assert process.returncode is None, diagnostic()
        await asyncio.sleep(0.05)
    pytest.fail('native fixture timed out: ' + diagnostic())


@asynccontextmanager
async def launched(parent, work, monkeypatch, *, mode='normal', guards=False):
    binary = work / 'synthetic-agy'
    binary.write_text('#!' + sys.executable + '\n' + NATIVE)
    binary.chmod(0o700)
    monkeypatch.setenv('AGENTSTACK_GEMINI_BIN', str(binary))
    prepared = await prepare(parent, 'native-agy', 'NativeAgy', 'antigravity',
        'synthetic-native-model', 'native-shaped integration fixture', effort='high')
    client = FreshBoundClient(prepared['context_path'])
    task = 'User task nonce ' + uuid4().hex
    transport = SyntheticTransport(work / 'not-used.sock')
    await handoff(parent, ROOT, slot='native-agy', cwd=work, task=task,
        resources=['owned.txt'], transport=transport)
    argv = shlex.split(transport.calls[0][-1])
    trace, log = work / 'native-trace.jsonl', work / 'launch.log'
    env = environment(client, AGENTSTACK_RUNTIME_MODE='fresh',
        PYTHONPATH=os.pathsep.join([str(ROOT / 'packages/agentstack_mail/src'), str(ROOT)]),
        AGY_TEST_TRACE=str(trace), AGY_TEST_MODE=mode, AGY_TEST_GUARDS='1' if guards else '0',
        AGY_TEST_CONVERSATIONS=str(work / 'native-conversations'),
        AGY_TEST_OTHER_CONTEXT=str(parent.path))
    env.pop('TMUX', None);env.pop('TMUX_PANE', None)
    with log.open('w') as output:
        process = await asyncio.create_subprocess_exec(*argv, cwd=work, env=env,
            stdin=asyncio.subprocess.DEVNULL, stdout=output, stderr=asyncio.subprocess.STDOUT,
            start_new_session=True)
        try:
            yield client, process, trace, log, task
        finally:
            if process.returncode is None:
                os.killpg(process.pid, signal.SIGINT)
                try:await asyncio.wait_for(process.wait(), timeout=8)
                except asyncio.TimeoutError:
                    os.killpg(process.pid, signal.SIGKILL)
                    await asyncio.wait_for(process.wait(), timeout=5)


def native_run(client):
    base = client.path.parent / 'launch'
    return base / 'runs' / _read_private(base / 'current.json')['launch_id']


async def stop_runner(client, process, log, signum=signal.SIGINT):
    folder = native_run(client)
    socket_record = _read_private(folder / 'antigravity/socket.json')
    path = Path(socket_record['path'])
    os.kill(socket_record['runner_pid'], signum)
    assert await asyncio.wait_for(process.wait(), timeout=15) == 128 + signum, log.read_text()
    assert not path.exists() and not path.parent.exists()
    assert _read_private(folder / 'ended.json')['exit_code'] == 128 + signum


@asynccontextmanager
async def native_resume(client, work, session_id, *, order='new-first', gate=None, missing_current=False, label='resume'):
    trace, log = work / (label + '-trace.jsonl'), work / (label + '.log')
    env = environment(client, AGENTSTACK_RUNTIME_MODE='fresh',
        PYTHONPATH=os.pathsep.join([str(ROOT / 'packages/agentstack_mail/src'), str(ROOT)]),
        AGENTSTACK_GEMINI_BIN=str(work / 'synthetic-agy'),
        AGY_TEST_TRACE=str(trace), AGY_TEST_MODE='normal', AGY_TEST_GUARDS='0',
        AGY_TEST_CONVERSATIONS=str(work / 'native-conversations'), AGY_TEST_HISTORY_ORDER=order,
        AGY_TEST_RESUME_MAIL='1', AGY_TEST_SKIP_CURRENT_HOOKS='1' if missing_current else '0')
    if gate is not None:env['AGY_TEST_BOOTSTRAP_GATE'] = str(gate)
    env.pop('TMUX', None);env.pop('TMUX_PANE', None)
    argv = [sys.executable, '-m', 'agentstack_mail.fresh_client', 'resume',
            '--context', str(client.path), '--wrapper-root', str(ROOT),
            'antigravity', str(work), '--session-id', session_id]
    with log.open('w') as output:
        process = await asyncio.create_subprocess_exec(*argv, cwd=work, env=env,
            stdin=asyncio.subprocess.DEVNULL, stdout=output,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        try:
            yield process, trace, log
        finally:
            if process.returncode is None:
                os.killpg(process.pid, signal.SIGINT)
                try:await asyncio.wait_for(process.wait(), timeout=8)
                except asyncio.TimeoutError:
                    os.killpg(process.pid, signal.SIGKILL)
                    await asyncio.wait_for(process.wait(), timeout=5)


async def confirm_and_release(client, parent, work):
    folder = native_run(client)
    record = _read_private(folder / 'antigravity/reservation-hold.json')
    assert record['reason'] == 'native-group-ended-descendants-unverified'
    assert record['termination_scope'] == 'recorded-native-process-group'
    assert record['manual_release']['arguments']['file_reservation_ids'] == _read_private(
        folder / 'intent.json')['child_reservation_ids']
    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
    # Synthetic provider creates no detached work in these cases. Confirmation
    # is an explicit operator action, not inferred from group emptiness.
    result = await asyncio.to_thread(release_native_reservations, client, ROOT, folder.name,
                                    confirm_descendants_stopped=True)
    assert result['request_id'] == record['manual_release']['request_id']
    assert result['ok']


@pytest.mark.parametrize('mode', ['missing-hook', 'missing-init'])
def test_native_bootstrap_requires_real_hook_and_init_before_user_task(tmp_path, monkeypatch, mode):
    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch, mode=mode) as (client, process, trace, log, task):
                assert await asyncio.wait_for(process.wait(), timeout=45) != 0
                received = [r for r in trace_rows(trace) if r['kind'] == 'input']
                assert len(received) == 1 and task not in received[0]['content']
                folder = native_run(client)
                assert not (folder / 'session.json').exists()
                socket_record = _read_private(folder / 'antigravity/socket.json')
                assert not Path(socket_record['path']).exists()
                if mode == 'missing-hook':
                    failure = next(row for row in trace_rows(trace) if row['kind'] == 'result-error')
                    assert 'FRESH_NATIVE_SESSION_MISMATCH' in failure['response']
                    assert 'FRESH_ANTIGRAVITY_TURN_INCOMPLETE' in log.read_text()
                else:
                    assert 'FRESH_ANTIGRAVITY_HOOK_UNCONFIRMED' in log.read_text()
                ended_path = folder / 'antigravity/native-ended.json'
                assert ended_path.is_file(), log.read_text()
                ended = _read_private(ended_path)
                assert (ended.get('launch_id'), ended.get('context_digest')) == (
                    folder.name, client.context_digest), log.read_text()
                # Native bootstrap already executed and could have detached work.
                with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                    await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                assert (folder / 'antigravity/reservation-hold.json').exists()
    asyncio.run(run())


# 180s callbacks + 20s Mail startup + 15s stop + 13s launcher cleanup +
# 10s Mail shutdown = 238s; leave 62s for fixture preparation, proof and RPCs.
@pytest.mark.timeout(300)
def test_native_hooks_proxy_identity_and_reservations_survive_until_sigint(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime, people, parent, _):
            work = tmp_path / 'work';work.mkdir()
            await grant(runtime, people, [work / 'foreign.txt'], actor=1)
            async with launched(parent, work, monkeypatch, guards=True) as (client, process, trace, log, task):
                # SessionStart, two PreInvocation callbacks and nine guards use subprocesses;
                # allow their cumulative startup time on a loaded Mac runner.
                await until(lambda: 'native turn 1: SUCCESS' in log.read_text(), process, log,
                            timeout=180, trace=trace)
                received = [r for r in trace_rows(trace) if r['kind'] == 'input']
                assert len(received) == 2 and task in received[1]['content']
                assert received[1]['native_ready'] and received[1]['hook_ready']
                startup = next(r['result'] for r in trace_rows(trace) if r['kind'] == 'session-hook')
                instruction = startup['injectSteps'][0]['systemMessage']['systemMessage']
                assert 'not the native send_message tool' in instruction
                assert '"target_agent_id"' in instruction and 'body_md' in instruction
                assert '"message_id"' in instruction
                evidence = next(r for r in trace_rows(trace) if r['kind'] == 'guard-proxy')
                decisions = evidence['decisions']
                for tool in ('write_file', 'edit_file'):
                    assert decisions[tool + '/owned.txt']['decision'] == 'allow'
                    assert all(decisions[tool + '/' + name]['decision'] == 'deny'
                               for name in ('unreserved.txt', 'foreign.txt'))
                assert all(decisions[name]['decision'] == 'deny' for name in
                           ('foreign-context', 'notebook_edit', 'sed_file'))
                assert 'FRESH_ANTIGRAVITY_EDITOR_UNSUPPORTED' in decisions['notebook_edit']['reason']
                assert 'FRESH_ANTIGRAVITY_EDITOR_UNSUPPORTED' in decisions['sed_file']['reason']
                assert evidence['status']['mail_agent_id'] == client.context['mail_agent_id']
                assert evidence['status']['mail_instance_id'] == parent.context['mail_instance_id']
                _, base, _ = family(client)
                assert status(client, base)['native_ready']
                with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                    await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                assert not any((work / name).exists() for name in ('owned.txt', 'unreserved.txt', 'foreign.txt'))
                await stop_runner(client, process, log)
                await confirm_and_release(client, parent, work)
                await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                    await parent.call('reserve_files', {'paths': [str(work / 'foreign.txt')]})
    asyncio.run(run())


def test_native_closure_never_releases_reacquired_same_actor_lease(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            path = str(work / 'owned.txt')
            async with launched(parent, work, monkeypatch) as (client, process, trace, log, _):
                await until(lambda: 'native turn 1: SUCCESS' in log.read_text(), process, log, trace=trace)
                old_ids = _read_private(native_run(client) / 'intent.json')['child_reservation_ids']
                assert len(old_ids) == 1
                await client.call('release_reservations', {'file_reservation_ids': old_ids})
                new = await client.call('reserve_files', {'paths': [path]})
                new_id = new['reservations'][0]['id']
                assert new_id not in old_ids
                await stop_runner(client, process, log)
                current = await client.call('check_reservations', {'paths': [path]})
                assert current['own_exact_ids'] == [new_id]
                with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                    await parent.call('reserve_files', {'paths': [path]})
    asyncio.run(run())


def test_native_mail_wakeup_runs_another_turn_without_inventing_read_or_ack(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch) as (client, process, trace, log, task):
                await until(lambda: 'native turn 1: SUCCESS' in log.read_text(), process, log, trace=trace)
                nonce = uuid4().hex
                sent = await parent.call('send_message', {
                    'recipients': [{'target_agent_id': client.context['mail_agent_id']}],
                    'subject': 'Fresh native continuation', 'body_md': 'Second task nonce ' + nonce,
                    'importance': 'high', 'ack_required': True})
                folder = native_run(client)
                intent = _read_private(folder / 'intent.json')
                socket_record = _read_private(folder / 'antigravity/socket.json')
                assert await asyncio.to_thread(_exchange, socket_record,
                    {'launch_id': folder.name, 'nonce': 'different-launch'}) is False
                before, _ = await rows(runtime)
                fact = next(row for row in before if row['message_id'] == sent['message_id'])
                assert fact['completed_ts'] is None
                assert await asyncio.to_thread(_exchange, socket_record,
                    {'launch_id': folder.name, 'nonce': intent['nonce']}) is True
                await until(lambda: 'native turn 2: SUCCESS' in log.read_text(), process, log, trace=trace)
                received = [r for r in trace_rows(trace) if r['kind'] == 'input']
                assert len(received) == 3 and nonce in received[2]['content']
                assert nonce not in received[1]['content'] and task not in received[2]['content']
                facts, recipients = await rows(runtime)
                fact = next(row for row in facts if row['message_id'] == sent['message_id'])
                assert fact['completed_ts'] is not None
                recipient = next(row for row in recipients if row[0] == sent['message_id'])
                assert recipient == (sent['message_id'], client.context['mail_agent_id'], None, None)
                assert await asyncio.to_thread(_exchange, socket_record,
                    {'launch_id': folder.name, 'nonce': intent['nonce']}) is False
                await stop_runner(client, process, log)
    asyncio.run(run())


def test_runner_sighup_stops_native_group_and_requires_explicit_reservation_release(tmp_path, monkeypatch):
    async def run():
        async with live(tmp_path) as (runtime, people, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch) as (client, process, trace, log, _):
                await until(lambda: 'native turn 1: SUCCESS' in log.read_text(), process, log, trace=trace)
                native = _read_private(native_run(client) / 'antigravity/native-process.json')
                with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                    await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                # A closed terminal or tmux pane delivers SIGHUP to the runner.
                await stop_runner(client, process, log, signal.SIGHUP)
                with pytest.raises(ProcessLookupError):
                    os.killpg(native['pgid'], 0)
                assert (native_run(client) / 'antigravity/native-ended.json').exists()
                await confirm_and_release(client, parent, work)
                await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
    asyncio.run(run())


# Phases 60+90+120s + two 15s stops + two 13s launcher cleanups + Mail
# startup/shutdown 20+10s = 356s; leave 64s for fixture preparation and RPCs.
@pytest.mark.timeout(420)
@pytest.mark.parametrize('order', ['new-first', 'old-first'])
def test_native_resume_keeps_session_index_and_does_not_repeat_original_task(tmp_path, monkeypatch, order):
    async def run():
        async with live(tmp_path) as (runtime, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch) as (client, first, trace, first_log, task):
                await until(lambda: 'native turn 1: SUCCESS' in first_log.read_text(),
                            first, first_log, trace=trace)
                original_run = native_run(client)
                original = _read_private(original_run / 'session.json')
                session_id = original['native_session_id']
                index = client.path.parent / 'launch/sessions' / (session_id + '.json')
                saved_index = index.read_bytes()
                original_hook = (original_run / 'antigravity/hook-session.json').read_bytes()
                await stop_runner(client, first, first_log)
                await client.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                async with native_resume(client, work, session_id, order=order) as (resumed, resume_trace, resume_log):
                    await until(lambda: 'resumed; waiting for Mail' in resume_log.read_text(),
                                resumed, resume_log, timeout=90, trace=resume_trace)
                    new_run = native_run(client)
                    assert new_run.name != original_run.name
                    current = _read_private(new_run / 'session.json')
                    assert current['native_session_id'] == session_id
                    assert current['transcript_path'] == original['transcript_path']
                    assert index.read_bytes() == saved_index
                    assert (original_run / 'antigravity/hook-session.json').read_bytes() == original_hook
                    plan_path = new_run / 'antigravity/plan.json'
                    plan = _read_private(plan_path)
                    assert plan['prompt'] == ''
                    origin = _read_private(new_run / 'antigravity/hook-origin.json')
                    assert origin == dict(_read_private(new_run / 'antigravity/hook-session.json'),
                        event='PreInvocation', source_plan_path=str(plan_path), source_plan_digest=digest(plan))
                    observed = trace_rows(resume_trace)
                    native = next(row for row in observed if row['kind'] == 'native')
                    previous_path = str(original_run / 'antigravity/integration')
                    current_path = str(new_run / 'antigravity/integration')
                    assert native['workspaces'] == [previous_path, str(work), current_path]
                    expected_order = [current_path, previous_path] if order == 'new-first' else [previous_path, current_path]
                    assert native['hook_sources'] == expected_order
                    assert not any(row.get('event') == 'SessionStart' for row in observed)
                    callbacks = [row for row in observed if row['kind'] == 'hook-result'
                                 and row['event'] == 'PreInvocation']
                    assert [row['source'] for row in callbacks] == expected_order
                    assert all(row['termination'] is None for row in callbacks)
                    if order == 'old-first':assert callbacks[0]['hook_ready'] is False
                    assert callbacks[-1]['hook_ready'] is True
                    inputs = [row for row in observed if row['kind'] == 'input']
                    assert len(inputs) == 1 and task not in inputs[0]['content']

                    nonce = uuid4().hex
                    sent = await parent.call('send_message', {
                        'recipients': [{'target_agent_id': client.context['mail_agent_id']}],
                        'subject': 'Native resume continuation', 'body_md': nonce,
                        'importance': 'high', 'ack_required': True})
                    intent = _read_private(new_run / 'intent.json')
                    socket_record = _read_private(new_run / 'antigravity/socket.json')
                    assert await asyncio.to_thread(_exchange, socket_record,
                        {'launch_id': new_run.name, 'nonce': intent['nonce']}) is True
                    await until(lambda: 'native turn 1: SUCCESS' in resume_log.read_text(),
                                resumed, resume_log, timeout=120, trace=resume_trace)
                    observed = trace_rows(resume_trace)
                    proof = next(row for row in observed if row['kind'] == 'resume-proxy')
                    assert proof['status']['mail_agent_id'] == client.context['mail_agent_id']
                    assert proof['status']['mail_instance_id'] == parent.context['mail_instance_id']
                    assert proof['decisions']['owned.txt']['decision'] == 'allow'
                    assert proof['decisions']['unreserved.txt']['decision'] == 'deny'
                    assert 'RESERVATION_REQUIRED' in proof['decisions']['unreserved.txt']['reason']
                    guards = [row for row in observed if row['kind'] == 'hook-result'
                              and row['phase'] == 'resume/owned.txt']
                    assert [row['source'] for row in guards] == expected_order
                    assert all(row['decision'] == 'allow' for row in guards)
                    inputs = [row for row in observed if row['kind'] == 'input']
                    assert len(inputs) == 2 and nonce in inputs[1]['content']
                    assert all(task not in row['content'] for row in inputs)
                    inbox = await parent.call('fetch_inbox', {})
                    assert any(row['body_md'] == nonce and row['sender_id'] == client.context['mail_agent_id']
                               and row['id'] == proof['reply']['message_id'] for row in inbox)
                    facts, recipients = await rows(runtime)
                    assert next(row for row in facts if row['message_id'] == sent['message_id'])['completed_ts'] is not None
                    assert next(row for row in recipients if row[0] == sent['message_id']) == (
                        sent['message_id'], client.context['mail_agent_id'], None, None)
                    assert index.read_bytes() == saved_index
                    await stop_runner(client, resumed, resume_log)
    asyncio.run(run())


@pytest.mark.parametrize('boundary', ['missing-current', 'foreign-session', 'unended-history'])
def test_native_resume_refuses_unproven_history_without_task_or_mail(tmp_path, monkeypatch, boundary):
    async def run():
        async with live(tmp_path) as (runtime, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch) as (client, first, trace, first_log, task):
                await until(lambda: 'native turn 1: SUCCESS' in first_log.read_text(),
                            first, first_log, trace=trace)
                original = native_run(client)
                session_id = _read_private(original / 'session.json')['native_session_id']
                await stop_runner(client, first, first_log)
                gate = work / 'resume-bootstrap-gate'
                async with native_resume(client, work, session_id, gate=gate, order='old-first',
                        missing_current=boundary == 'missing-current') as (resumed, resume_trace, resume_log):
                    await until(lambda: any(row['kind'] == 'input' for row in trace_rows(resume_trace)),
                                resumed, resume_log, timeout=45, trace=resume_trace)
                    # Change the old source after launch admission, before its actual callback.
                    if boundary == 'foreign-session':
                        path = original / 'antigravity/hook-session.json'
                        evidence = _read_private(path)
                        path.write_text(json.dumps(dict(evidence, native_session_id=str(uuid4()))))
                    elif boundary == 'unended-history':
                        (original / 'ended.json').unlink()
                    folder = native_run(client)
                    nonce = uuid4().hex
                    sent = await parent.call('send_message', {
                        'recipients': [{'target_agent_id': client.context['mail_agent_id']}],
                        'subject': 'Native resume continuation', 'body_md': nonce, 'importance': 'high'})
                    intent = _read_private(folder / 'intent.json')
                    socket_record = _read_private(folder / 'antigravity/socket.json')
                    assert await asyncio.to_thread(_exchange, socket_record,
                        {'launch_id': folder.name, 'nonce': intent['nonce']}) is False
                    gate.touch()
                    assert await asyncio.wait_for(resumed.wait(), timeout=90) != 0, resume_log.read_text()
                    observed = trace_rows(resume_trace)
                    inputs = [row for row in observed if row['kind'] == 'input']
                    assert len(inputs) == 1 and task not in inputs[0]['content'] and nonce not in inputs[0]['content']
                    assert not (folder / 'session.json').exists()
                    assert not (folder / 'antigravity/native-session.json').exists()
                    assert not any(row['kind'] == 'proxy-start' for row in observed)
                    assert 'resumed; waiting for Mail' not in resume_log.read_text()
                    if boundary == 'missing-current':
                        assert not (folder / 'antigravity/hook-session.json').exists()
                        assert not (folder / 'antigravity/hook-origin.json').exists()
                        blocked = next(row['result'] for row in observed if row['kind'] == 'pre-ready-guard')
                        assert blocked['decision'] == 'deny' and 'FRESH_NATIVE_SESSION_MISMATCH' in blocked['reason']
                        assert 'FRESH_ANTIGRAVITY_HOOK_UNCONFIRMED' in resume_log.read_text()
                    else:
                        error = next(row for row in observed if row['kind'] == 'result-error')
                        expected = ('FRESH_NATIVE_SESSION_MISMATCH' if boundary == 'foreign-session'
                                    else 'FRESH_LAUNCH_OUTCOME_UNKNOWN')
                        assert expected in error['response']
                        assert 'FRESH_ANTIGRAVITY_TURN_INCOMPLETE' in resume_log.read_text()
                    facts, _ = await rows(runtime)
                    assert next(row for row in facts if row['message_id'] == sent['message_id'])['completed_ts'] is None
                    assert (folder / 'ended.json').exists()
                if boundary == 'missing-current':
                    # A failed resume remains in native workspace history without ready proof.
                    async with native_resume(client, work, session_id, label='recovered') as (recovered, recovery_trace, recovery_log):
                        await until(lambda: 'resumed; waiting for Mail' in recovery_log.read_text(),
                                    recovered, recovery_log, timeout=120, trace=recovery_trace)
                        recovered_run = native_run(client)
                        native = next(row for row in trace_rows(recovery_trace) if row['kind'] == 'native')
                        assert native['workspaces'] == [str(original / 'antigravity/integration'), str(work),
                            str(folder / 'antigravity/integration'), str(recovered_run / 'antigravity/integration')]
                        assert len(native['hook_sources']) == 3
                        assert _read_private(recovered_run / 'session.json')['native_session_id'] == session_id
                        inputs = [row for row in trace_rows(recovery_trace) if row['kind'] == 'input']
                        assert len(inputs) == 1 and task not in inputs[0]['content'] and nonce not in inputs[0]['content']
                        await stop_runner(client, recovered, recovery_log)
    asyncio.run(run())


@pytest.mark.parametrize("damage", ["legacy-hook", "missing-origin"])
def test_resume_refuses_legacy_hook_policy_before_native_start(tmp_path, monkeypatch, damage):
    import hashlib

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch) as (client, first, trace, first_log, _):
                await until(lambda: 'native turn 1: SUCCESS' in first_log.read_text(),
                            first, first_log, trace=trace)
                original = native_run(client)
                session_id = _read_private(original / 'session.json')['native_session_id']
                await stop_runner(client, first, first_log)
                # Simulate an existing held reservation before the refused resume.
                await client.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                if damage == 'missing-origin':
                    (original / 'antigravity/hook-origin.json').unlink()
                else:
                    path = original / 'antigravity/integration/.agents/hooks.json'
                    config = _read_private(path)
                    group = next(iter(config.values()))
                    for handler in [*group['SessionStart'], *group['PreInvocation'],
                                    *group['PreToolUse'][0]['hooks']]:
                        handler['command'] = handler['command'].replace(' -P -m ', ' -m ')
                    path.write_text(json.dumps(config))
                    plan_path = original / 'antigravity/plan.json'
                    old = _read_private(plan_path)
                    old['config_hashes']['integration/.agents/hooks.json'] = hashlib.sha256(path.read_bytes()).hexdigest()
                    plan_path.write_text(json.dumps(old))
                    # Reflect a historically generated policy and matching origin
                    # proof, rather than only testing detection of a hash mismatch.
                    origin_path = original / 'antigravity/hook-origin.json'
                    origin = _read_private(origin_path)
                    origin['source_plan_digest'] = digest(old)
                    origin_path.write_text(json.dumps(origin))
                async with native_resume(client, work, session_id) as (resumed, resume_trace, resume_log):
                    assert await asyncio.wait_for(resumed.wait(), timeout=60) != 0
                    expected = ('FRESH_NATIVE_SESSION_MISMATCH' if damage == 'missing-origin'
                                else 'FRESH_ANTIGRAVITY_CONFIG_CHANGED')
                    assert expected in resume_log.read_text()
                    assert not resume_trace.exists(), resume_log.read_text()
                    folder = native_run(client)
                    assert (folder / 'antigravity/native-not-started.json').exists()
                    assert not (folder / 'antigravity/native-process.json').exists()
                    assert (folder / 'ended.json').exists()
                    assert 'FRESH_ANTIGRAVITY_CLEANUP_INCOMPLETE' not in resume_log.read_text()
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
    asyncio.run(run())


def test_historical_hook_policy_only_normalizes_launch_identifiers(tmp_path):
    async def run():
        async with live(tmp_path) as (_, _, client, _):
            plans = []
            settings = {'binary': str(tmp_path / 'synthetic-agy'), 'model': 'synthetic-native-model', 'effort': 'high'}
            for _ in range(2):
                folder = tmp_path / str(uuid4());folder.mkdir(mode=0o700)
                agy.plan(client, ROOT, settings, folder, tmp_path, '', None)
                plans.append(_read_private(folder / 'antigravity/plan.json'))
            source, current = plans
            assert agy.same_hook_policy(source, current)
            directory = Path(source['integration_dir']) / '.agents'
            for difference in ('matcher', 'timeout', 'mcp-env'):
                path = directory / ('mcp_config.json' if difference == 'mcp-env' else 'hooks.json')
                saved = path.read_bytes()
                config = _read_private(path)
                if difference == 'mcp-env':
                    next(iter(config['mcpServers'].values()))['env']['AGY_TEST_POLICY'] = 'changed'
                else:
                    group = next(iter(config.values()))
                    if difference == 'matcher':group['PreToolUse'][0]['matcher'] += '|another_editor'
                    else:group['PreInvocation'][0]['timeout'] += 1
                try:
                    path.write_text(json.dumps(config))
                    assert agy.same_hook_policy(source, current) is False, difference
                finally:
                    path.write_bytes(saved)
            assert agy.same_hook_policy(source, current)
    asyncio.run(run())


def _assert_containment_witness(folder, native):
    """An explicit containment refusal must have a launch-bound witness."""
    witness = _read_private(folder / 'antigravity/native-containment-lost.json')
    assert set(witness) == {'native', 'escaped'}
    assert witness['native'] == native
    escaped = witness['escaped']
    assert isinstance(escaped, list) and escaped
    seen = set()
    for row in escaped:
        assert set(row) == {'pid', 'process_start', 'pgid'}
        assert type(row['pid']) is int and row['pid'] > 0
        assert row['pid'] != native['pid'] and row['pid'] not in seen
        assert isinstance(row['process_start'], str) and row['process_start']
        assert type(row['pgid']) is int and row['pgid'] >= 0
        assert row['pgid'] != native['pgid']
        seen.add(row['pid'])
    return witness


@pytest.mark.parametrize("crash_target", ["runner", "supervisor", "guardian"])
def test_sigkill_stops_active_native_group_without_releasing_lease(tmp_path, monkeypatch, crash_target):
    from agentstack_mail.fresh_antigravity_end import verify_native_ended

    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))

    def rows():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            async with launched(parent, work, monkeypatch, mode='active-crash') as (client, process, trace, log, _):
                active = await until(lambda: next((r for r in trace_rows(trace)
                    if r['kind'] == 'active-crash'), None), process, log, trace=trace)
                folder = native_run(client)
                native = _read_private(folder / 'antigravity/native-process.json')
                runner = native['runner_pid']
                pid = native['pid']
                before = rows()
                known = {key: row for key, row in before.items() if row[3] == pid}
                assert {pid, active['member_pid']} <= set(known)
                assert all(key in (pid, active['member_pid']) or row[0] == pid
                           for key, row in known.items())
                assert all(row[1] == os.getuid() for row in known.values())
                assert known[pid][2] == native['process_start']
                assert api['snapshot_belongs_to'](before, pid, runner, os.getuid())
                try:
                    if crash_target == "guardian":
                        guards = set(known) - {pid, active['member_pid']}
                        assert len(guards) == 1
                        target = guards.pop()
                    else:
                        target = runner if crash_target == "runner" else before[pid][0]
                        assert target not in known
                    assert api["snapshot_belongs_to"](before, target, runner, os.getuid())
                    assert rows()[target] == before[target]
                    os.kill(target, signal.SIGKILL)
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if not any(row[3] == pid for row in rows().values()):
                            break
                        await asyncio.sleep(.1)
                    else:
                        pytest.fail('active native group survived ' + crash_target + ' SIGKILL')
                    await asyncio.wait_for(process.wait(), timeout=15)
                    # This fixture ignores SIGTERM, requiring escalation that
                    # kills the guard too. No owner may certify its cleanup.
                    # A crash-time observation can also persist containment
                    # loss (which takes precedence over missing owner proof).
                    # Admit neither outcome as a successful native end.
                    with pytest.raises(B1Error) as refused:
                        verify_native_ended(client, ROOT, folder, runner_pid=runner)
                    if refused.value.code == 'FRESH_ANTIGRAVITY_CONTAINMENT_LOST':
                        witness = _assert_containment_witness(folder, native)
                        print('CRASH CONTAINMENT WITNESS', witness['escaped'], flush=True)
                    else:
                        assert refused.value.code == 'FRESH_ANTIGRAVITY_CLEANUP_UNCONFIRMED'
                    assert not (folder / 'ended.json').exists()
                    assert not (folder / 'antigravity/native-ended.json').exists()
                    assert not (folder / 'antigravity/release-ready.json').exists()
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                finally:
                    # Red-test cleanup, only the two birth/UID/group-verified fixture PIDs.
                    for key, original in known.items():
                        if rows().get(key, (None, None, None, None))[1:] == original[1:]:
                            try:
                                os.kill(key, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
    asyncio.run(run())


def test_runner_sigkill_while_native_waits_for_first_turn_stops_the_group(tmp_path, monkeypatch):
    """Runner loss at the earliest native phase (published identity, no turn yet).

    The supervisor is reparented when the runner dies and must still stop the
    native group and publish the owner receipt. Every wait is a condition on
    observed process state; the deadlines only bound a failure.
    """
    from agentstack_mail.fresh_antigravity_end import verify_native_ended

    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))

    def rows():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def until_observed(check, what, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            await asyncio.sleep(.05)
        pytest.fail(what)

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work';work.mkdir()
            # The fixture holds its first turn until this file exists; it never does.
            monkeypatch.setenv('AGY_TEST_BOOTSTRAP_GATE', str(work / 'release-bootstrap'))
            async with launched(parent, work, monkeypatch) as (client, process, trace, log, _):
                await until(lambda: any(r['kind'] == 'input' for r in trace_rows(trace)),
                            process, log, trace=trace)
                folder = native_run(client)
                native = _read_private(folder / 'antigravity/native-process.json')
                runner, pid = native['runner_pid'], native['pid']
                before = rows()
                supervisor = before[pid][0]
                assert supervisor not in (runner, pid) and before[supervisor][0] == runner
                group = {key: row for key, row in before.items() if row[3] == pid}
                assert pid in group and all(row[1] == os.getuid() for row in group.values())
                known = {**group, supervisor: before[supervisor], runner: before[runner]}
                assert all(api['snapshot_belongs_to'](before, key, runner, os.getuid())
                           for key in known)
                try:
                    assert rows()[runner] == before[runner]
                    os.kill(runner, signal.SIGKILL)
                    # Observed reparent: the supervisor no longer has the runner as parent
                    # (or has already left).
                    await until_observed(lambda: rows().get(supervisor, (None,))[0] != runner,
                                         'supervisor kept the dead runner as its parent')
                    await until_observed(lambda: not any(row[3] == pid for row in rows().values()),
                                         'native group survived the runner SIGKILL')
                    await until_observed(lambda: (folder / 'antigravity/native-cleanup.json').exists(),
                                         'no owner cleanup receipt after the group stopped')
                    observation = verify_native_ended(client, ROOT, folder, runner_pid=runner)
                    assert observation['group']['state'] == 'empty'
                    # The runner never ran its own closure: nothing was released.
                    assert not (folder / 'ended.json').exists()
                    assert not (folder / 'antigravity/native-ended.json').exists()
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                finally:
                    # Red-test cleanup, only birth/UID/group-verified fixture PIDs.
                    for key, original in known.items():
                        if rows().get(key, (None, None, None, None))[1:] == original[1:]:
                            try:
                                os.kill(key, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["provider-group-stop", "provider-group-hangup"])
def test_provider_group_signal_can_finish_with_verified_cleanup(tmp_path, monkeypatch, mode):
    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'
            work.mkdir()
            async with launched(parent, work, monkeypatch, mode=mode) as (client, process, trace, log, _):
                assert await asyncio.wait_for(process.wait(), timeout=90) == 0, log.read_text()
                folder = native_run(client)
                assert (folder / 'antigravity/native-ended.json').exists()
                assert _read_private(folder / 'ended.json')['exit_code'] == 0
                await confirm_and_release(client, parent, work)
                await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
    asyncio.run(run())


def test_escape_probe_retains_lease_until_detached_child_is_gone(tmp_path, monkeypatch):
    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))
    def rows():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'; work.mkdir()
            async with launched(parent, work, monkeypatch, mode='escape-probe') as (client, process, trace, log, _):
                active = await until(lambda: next((r for r in trace_rows(trace)
                    if r['kind'] == 'active-crash'), None), process, log, trace=trace)
                folder = native_run(client)
                native = _read_private(folder / 'antigravity/native-process.json')
                pid = active['member_pid']
                before = rows()
                original = before[pid]
                assert original[0] == native['pid'] and original[1] == os.getuid()
                assert original[3] == pid and native['pgid'] != pid
                assert api['snapshot_belongs_to'](before, pid, native['runner_pid'], os.getuid())
                try:
                    assert rows()[native['pid']][2] == native['process_start']
                    assert rows()[native['runner_pid']] == before[native['runner_pid']]
                    os.kill(native['runner_pid'], signal.SIGINT)
                    code = await asyncio.wait_for(process.wait(), timeout=35)
                    after = rows()
                    alive = after.get(pid, (None,None,None,None))[1:] == original[1:]
                    released = False
                    try:
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                        released = True
                    except B1Error as error:
                        assert error.code == 'RESERVATION_CONFLICT', error.code
                    proof = dict(escaped_alive=alive, reservation_reacquired=released, launcher_exit=code,
                                 ended=(folder / 'ended.json').exists(),
                                 native_ended=(folder / 'antigravity/native-ended.json').exists(),
                                 release_ready=(folder / 'antigravity/release-ready.json').exists())
                    (work / 'escape-proof.json').write_text(json.dumps(proof))
                    print('ESCAPE PROOF', proof, flush=True)
                    assert not (alive and released), proof
                    assert not released and not proof['ended'] and not proof['native_ended']
                    assert not proof['release_ready']
                    witness = _assert_containment_witness(folder, native)
                    assert any(row['pid'] == pid and row['process_start'] == original[2]
                               for row in witness['escaped'])
                    from agentstack_mail.fresh_antigravity_end import verify_native_ended
                    with pytest.raises(B1Error, match='^FRESH_ANTIGRAVITY_CONTAINMENT_LOST$'):
                        verify_native_ended(client, ROOT, folder, runner_pid=native['runner_pid'])
                finally:
                    if rows().get(pid,(None,None,None,None))[1:] == original[1:]:
                        try: os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError: pass
                    deadline = time.monotonic()+5
                    while time.monotonic()<deadline and rows().get(pid,(None,None,None,None))[1:] == original[1:]:
                        await asyncio.sleep(.1)
                    assert rows().get(pid,(None,None,None,None))[1:] != original[1:]
    asyncio.run(run())


def test_dual_owner_failure_retains_lease_with_native_alive(tmp_path, monkeypatch):
    """Simultaneous loss of both owners must not certify a live native as ended."""
    from agentstack_mail.fresh_antigravity_end import verify_native_ended

    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))

    def rows():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'
            work.mkdir()
            async with launched(parent, work, monkeypatch, mode='active-crash') as (client, process, trace, log, _):
                active = await until(lambda: next((r for r in trace_rows(trace)
                    if r['kind'] == 'active-crash'), None), process, log, trace=trace)
                folder = native_run(client)
                native = _read_private(folder / 'antigravity/native-process.json')
                runner, pid = native['runner_pid'], native['pid']
                before = rows()
                group = {key: row for key, row in before.items() if row[3] == pid}
                assert set(group) >= {pid, active['member_pid']}
                assert len(group) == 3
                assert group[pid][2] == native['process_start']
                guardian = next(iter(set(group) - {pid, active['member_pid']}))
                supervisor = before[pid][0]
                assert guardian != supervisor and supervisor not in group
                known = {**group, supervisor: before[supervisor]}
                assert all(row[1] == os.getuid() for row in known.values())
                assert all(api['snapshot_belongs_to'](before, key, runner, os.getuid()) for key in known)

                def send_verified(key, sig):
                    assert rows().get(key, (None, None, None, None))[1:] == known[key][1:]
                    os.kill(key, sig)

                try:
                    # Stop both owners before either can observe the other's death.
                    send_verified(supervisor, signal.SIGSTOP)
                    send_verified(guardian, signal.SIGSTOP)
                    send_verified(supervisor, signal.SIGKILL)
                    send_verified(guardian, signal.SIGKILL)
                    await asyncio.sleep(2)
                    observed = rows()
                    alive = observed.get(pid, (None,None,None,None))[1:] == known[pid][1:]
                    member_alive = observed.get(active['member_pid'], (None,None,None,None))[1:] == known[active['member_pid']][1:]
                    with pytest.raises(B1Error, match='FRESH_ANTIGRAVITY_NATIVE_ALIVE'):
                        verify_native_ended(client, ROOT, folder, runner_pid=runner)
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                    proof = dict(native_alive=alive, member_alive=member_alive,
                        ended=(folder / 'ended.json').exists(),
                        native_ended=(folder / 'antigravity/native-ended.json').exists(),
                        release_ready=(folder / 'antigravity/release-ready.json').exists(),
                        reservation_conflict=True)
                    (work / 'dual-owner-proof.json').write_text(json.dumps(proof))
                    print('DUAL OWNER PROOF', proof, flush=True)
                    assert alive and member_alive
                    assert not any(proof[k] for k in ('ended', 'native_ended', 'release_ready'))
                finally:
                    for key in (supervisor, guardian, active['member_pid'], pid):
                        if rows().get(key, (None,None,None,None))[1:] == known[key][1:]:
                            try:
                                os.kill(key, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and any(
                        rows().get(key, (None,None,None,None))[1:] == original[1:]
                        for key, original in known.items()):
                        await asyncio.sleep(.1)
                    assert not any(rows().get(key, (None,None,None,None))[1:] == original[1:]
                                   for key, original in known.items())
    asyncio.run(run())



def test_combined_owner_loss_and_escape_cannot_certify_ended(tmp_path, monkeypatch):
    """An empty group after both monitors die does not prove no escaped child."""
    from agentstack_mail.fresh_antigravity_end import verify_native_ended
    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))

    def rows():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'; work.mkdir()
            async with launched(parent, work, monkeypatch, mode='escape-probe') as (client, process, trace, log, _):
                active = await until(lambda: next((r for r in trace_rows(trace)
                    if r['kind'] == 'active-crash'), None), process, log, trace=trace)
                folder = native_run(client)
                native = _read_private(folder / 'antigravity/native-process.json')
                runner, pid, escaped = native['runner_pid'], native['pid'], active['member_pid']
                before = rows()
                group = {key: row for key, row in before.items() if row[3] == pid}
                assert len(group) == 2 and pid in group and escaped not in group
                assert before[escaped][0] == pid and before[escaped][3] == escaped
                assert before[pid][2] == native['process_start']
                guardian = next(iter(set(group) - {pid}))
                supervisor = before[pid][0]
                known = {key: before[key] for key in (pid, guardian, supervisor, escaped)}
                assert all(row[1] == os.getuid() for row in known.values())
                assert all(api['snapshot_belongs_to'](before, key, runner, os.getuid()) for key in known)

                def alive(key):
                    return rows().get(key, (None, None, None, None))[1:] == known[key][1:]

                def send_verified(key, sig):
                    assert alive(key)
                    os.kill(key, sig)

                try:
                    send_verified(supervisor, signal.SIGSTOP)
                    send_verified(guardian, signal.SIGSTOP)
                    send_verified(supervisor, signal.SIGKILL)
                    send_verified(guardian, signal.SIGKILL)
                    send_verified(pid, signal.SIGKILL)
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and any(row[3] == pid for row in rows().values()):
                        await asyncio.sleep(.1)
                    assert not any(row[3] == pid for row in rows().values())
                    assert alive(escaped)
                    await asyncio.wait_for(process.wait(), timeout=15)
                    error = None
                    try:
                        verify_native_ended(client, ROOT, folder, runner_pid=runner)
                    except B1Error as exc:
                        error = exc.code
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                    proof = dict(escaped_alive=alive(escaped), native_group_empty=True,
                        verify_error=error, ended=(folder / 'ended.json').exists(),
                        release_ready=(folder / 'antigravity/release-ready.json').exists())
                    (work / 'combined-proof.json').write_text(json.dumps(proof))
                    print('COMBINED PROOF', proof, flush=True)
                    assert error == 'FRESH_ANTIGRAVITY_CLEANUP_UNCONFIRMED', proof
                    assert not proof['ended'] and not proof['release_ready']
                finally:
                    for key in (supervisor, guardian, escaped, pid):
                        if alive(key):
                            try: os.kill(key, signal.SIGKILL)
                            except ProcessLookupError: pass
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and any(alive(key) for key in known):
                        await asyncio.sleep(.1)
                    assert not any(alive(key) for key in known)
    asyncio.run(run())


def test_guardian_unacknowledged_shutdown_retains_lease(tmp_path, monkeypatch):
    """A stopped guard cannot confirm normal cleanup merely by disappearing."""
    from agentstack_mail.fresh_antigravity_end import verify_native_ended
    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))
    def rows():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'; work.mkdir()
            async with launched(parent, work, monkeypatch, mode='active-crash') as (client, process, trace, log, _):
                active = await until(lambda: next((r for r in trace_rows(trace)
                    if r['kind'] == 'active-crash'), None), process, log, trace=trace)
                folder = native_run(client)
                native = _read_private(folder / 'antigravity/native-process.json')
                runner, pid = native['runner_pid'], native['pid']
                before = rows()
                group = {key: row for key, row in before.items() if row[3] == pid}
                guards = set(group) - {pid, active['member_pid']}
                assert len(guards) == 1 and before[pid][2] == native['process_start']
                guardian = guards.pop()
                assert before[guardian][0] == pid
                assert all(api['snapshot_belongs_to'](before, key, runner, os.getuid()) for key in group)
                try:
                    assert rows()[guardian] == before[guardian]
                    os.kill(guardian, signal.SIGSTOP)
                    assert rows()[runner] == before[runner]
                    os.kill(runner, signal.SIGINT)
                    code = await asyncio.wait_for(process.wait(), timeout=40)
                    assert not any(row[3] == pid for row in rows().values())
                    try:
                        verify_native_ended(client, ROOT, folder, runner_pid=runner)
                        error = None
                    except B1Error as exc:
                        error = exc.code
                    try:
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                        reacquired = True
                    except B1Error as exc:
                        assert exc.code == 'RESERVATION_CONFLICT'
                        reacquired = False
                    proof = dict(code=code, error=error, reacquired=reacquired,
                        ended=(folder / 'ended.json').exists(),
                        receipt=(folder / 'antigravity/native-cleanup.json').exists())
                    (work / 'guardian-proof.json').write_text(json.dumps(proof))
                    print('GUARDIAN PROOF', proof, flush=True)
                    assert error == 'FRESH_ANTIGRAVITY_CLEANUP_UNCONFIRMED', proof
                    assert not reacquired and not proof['ended'] and not proof['receipt']
                finally:
                    for key, original in group.items():
                        if rows().get(key, (None, None, None, None))[1:] == original[1:]:
                            try: os.kill(key, signal.SIGKILL)
                            except ProcessLookupError: pass
    asyncio.run(run())



def test_reparented_escape_retains_leases_until_explicit_confirmed_release(tmp_path, monkeypatch):
    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))
    def observed():
        result = api['process_snapshot'](include_groups=True)
        assert isinstance(result, dict) and result
        return result

    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'; work.mkdir()
            escaped = original = None
            async with launched(parent, work, monkeypatch, mode='reparent-probe') as (client, process, trace, log, _):
                try:
                    active = await until(lambda: next((row for row in trace_rows(trace)
                        if row['kind'] == 'active-crash'), None), process, log, trace=trace)
                    escaped = active['member_pid']
                    folder = native_run(client)
                    native = _read_private(folder / 'antigravity/native-process.json')
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        before = observed()
                        original = before.get(escaped)
                        if original and not api['snapshot_belongs_to'](
                                before, escaped, native['pid'], os.getuid()):
                            break
                        await asyncio.sleep(.05)
                    assert original and original[1] == os.getuid() and original[3] != native['pgid']
                    assert not api['snapshot_belongs_to'](before, escaped, native['pid'], os.getuid())
                    assert before[native['pid']][2] == native['process_start']
                    supervisor = before[native['pid']][0]
                    guardians = [pid for pid, row in before.items()
                                 if row[3] == native['pgid'] and pid != native['pid']]
                    assert len(guardians) == 1
                    assert all(before[pid][1] == os.getuid()
                               for pid in (native['runner_pid'], supervisor, guardians[0]))
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                    os.kill(native['runner_pid'], signal.SIGINT)
                    assert await asyncio.wait_for(process.wait(), timeout=40) == 130
                    assert observed().get(escaped, (None, None, None, None))[1:] == original[1:]
                    assert (folder / 'ended.json').exists()
                    assert (folder / 'antigravity/native-cleanup.json').exists()
                    assert not (folder / 'antigravity/native-containment-lost.json').exists()
                    assert not (folder / 'antigravity/release-ready.json').exists()
                    held = _read_private(folder / 'antigravity/reservation-hold.json')
                    assert held['reason'] == 'native-group-ended-descendants-unverified'
                    assert held['termination_scope'] == 'recorded-native-process-group'
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
                    with pytest.raises(B1Error, match='DESCENDANTS_CONFIRM_REQUIRED'):
                        await asyncio.to_thread(release_native_reservations, client, ROOT, folder.name)
                finally:
                    # Ask only this fixture's orphan to exit; never signal a possibly reused PID.
                    (work / 'release-orphan').touch()
                    if escaped is not None and original is not None:
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline and observed().get(
                                escaped, (None, None, None, None))[1:] == original[1:]:
                            await asyncio.sleep(.05)
                        assert observed().get(escaped, (None, None, None, None))[1:] != original[1:]
                await confirm_and_release(client, parent, work)
                await parent.call('reserve_files', {'paths': [str(work / 'owned.txt')]})
    asyncio.run(run())


def test_manual_release_revalidates_binding_and_uses_one_pinned_request(tmp_path, monkeypatch):
    from test_fresh_end import replace
    async def run():
        async with live(tmp_path) as (_, _, parent, _):
            work = tmp_path / 'work'; work.mkdir()
            path = str(work / 'owned.txt')
            async with launched(parent, work, monkeypatch) as (client, process, trace, log, _):
                await until(lambda: 'native turn 1: SUCCESS' in log.read_text(), process, log, trace=trace)
                await stop_runner(client, process, log)
                folder = native_run(client)
                record_path = folder / 'antigravity/reservation-hold.json'
                original = _read_private(record_path)
                for damage in ('context_digest', 'task_digest', 'ids', 'manual-shape'):
                    altered = json.loads(json.dumps(original))
                    if damage in ('context_digest', 'task_digest'):
                        altered[damage] = 'different'
                    elif damage == 'ids':
                        altered['manual_release']['arguments']['file_reservation_ids'].append(987654321)
                    else:
                        altered['manual_release'] = []
                    replace(record_path, altered)
                    with pytest.raises(B1Error, match='FRESH_ANTIGRAVITY_RELEASE_BINDING_MISMATCH'):
                        await asyncio.to_thread(release_native_reservations, client, ROOT, folder.name,
                                                confirm_descendants_stopped=True)
                    with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                        await parent.call('reserve_files', {'paths': [path]})
                replace(record_path, original)
                current_path = folder.parent.parent / 'current.json'
                replace(current_path, {'launch_id': str(uuid4())})
                try:
                    with pytest.raises(B1Error, match='FRESH_RESOLVE_NOT_CURRENT'):
                        await asyncio.to_thread(release_native_reservations, client, ROOT, folder.name,
                                                confirm_descendants_stopped=True)
                finally:
                    replace(current_path, {'launch_id': folder.name})
                call = client.call
                releases = []
                async def lose_first_response(tool, arguments, *, request_id=None):
                    result = await call(tool, arguments, request_id=request_id)
                    if tool == 'release_reservations':
                        releases.append((arguments, request_id))
                        if len(releases) == 1:
                            raise OSError('fixture response lost after committed release')
                    return result
                monkeypatch.setattr(client, 'call', lose_first_response)
                with pytest.raises(OSError, match='response lost after committed release'):
                    await asyncio.to_thread(release_native_reservations, client, ROOT, folder.name,
                                            confirm_descendants_stopped=True)
                expected = (original['manual_release']['arguments'],
                            original['manual_release']['request_id'])
                assert releases == [expected]  # Never automatically retry an uncertain result.
                new_owned = await client.call('reserve_files', {'paths': [path]})
                new_ids = [row['id'] for row in new_owned['reservations']]
                assert not set(new_ids) & set(expected[0]['file_reservation_ids'])
                second = await asyncio.to_thread(release_native_reservations, client, ROOT, folder.name,
                                                confirm_descendants_stopped=True)
                assert releases == [expected, expected]
                assert second['request_id'] == expected[1]
                remaining = await client.call('check_reservations', {'paths': [path]})
                assert remaining['own_exact_ids'] == new_ids
                with pytest.raises(B1Error, match='RESERVATION_CONFLICT'):
                    await parent.call('reserve_files', {'paths': [path]})
                await call('release_reservations', {'file_reservation_ids': new_ids})
                new = await parent.call('reserve_files', {'paths': [path]})
                # The documented CLI also repeats the same saved request and cannot
                # release a row reacquired by this or another actor.
                command = await asyncio.create_subprocess_exec(
                    sys.executable, '-P', '-m', 'agentstack_mail.fresh_client',
                    'release-native-reservations', '--context', str(client.path),
                    '--wrapper-root', str(ROOT), '--launch-id', folder.name,
                    '--confirm-descendants-stopped', cwd=work,
                    env=environment(client, PYTHONPATH=os.pathsep.join([
                        str(ROOT / 'packages/agentstack_mail/src'), str(ROOT)])),
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                try:
                    output, error = await asyncio.wait_for(command.communicate(), timeout=15)
                finally:
                    if command.returncode is None:
                        command.kill()
                        await command.wait()
                assert command.returncode == 0, error.decode()
                assert json.loads(output) == second
                remaining = await parent.call('check_reservations', {'paths': [path]})
                assert remaining['own_exact_ids'] == [row['id'] for row in new['reservations']]
                assert _read_private(record_path) == original
    asyncio.run(run())
