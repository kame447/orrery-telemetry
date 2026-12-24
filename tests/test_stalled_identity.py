import json
import os
import time
from pathlib import Path

import pytest
from dashboard import mail_signals as ms
from hooks.notification_key import read_signal, notification_key


def make_case(tmp_path, *, metadata=True, legacy=False):
    agents = tmp_path / 'agents'
    path = agents / ('Probe.signal' if legacy else 'Probe/7.signal')
    path.parent.mkdir(parents=True)
    body = {'project':'fixture','agent':'Probe','timestamp':'fixture'}
    if metadata:
        body['message'] = {'id':7}
    path.write_text(json.dumps(body))
    key = notification_key(*read_signal(path))
    now = int(time.time())
    entry = dict(agent='Probe', msg_key=key, last_result='submit_failed',
                 last_attempt_epoch=now-1, editor_blocked_since_epoch=now-90,
                 wait_count=3, wait_reason='editor_not_empty')
    compound = f'Probe:{key}'
    state_path = tmp_path/'notify-state.json'
    state = {compound: entry}
    state_path.write_text(json.dumps(state))
    return agents, path, state_path, state, compound, now


@pytest.mark.parametrize('metadata,legacy', [(True,False),(False,False),(True,True),(False,True)])
def test_canonical_watcher_key(tmp_path, metadata, legacy):
    agents, _, state_path, state, compound, now = make_case(tmp_path, metadata=metadata, legacy=legacy)
    rows = list(ms.stalled_attempts(ms.inventory([str(agents)]), state, now))
    assert len(rows) == 1
    key, signal, entry = rows[0]
    assert key == compound
    assert ms.update_stalled_alert(state_path, signal.agent, entry['editor_blocked_since_epoch'], now,
                                       key=key, signal=signal, signals=[signal],
                                       selected_since=entry['editor_blocked_since_epoch'])
    assert not ms.update_stalled_alert(state_path, signal.agent, entry['editor_blocked_since_epoch'], now,
                                       key=key, signal=signal, signals=[signal],
                                       selected_since=entry['editor_blocked_since_epoch'])


@pytest.mark.parametrize('change', ['remove','replace','symlink','fifo','mtime','below_threshold','expired','unchanged'])
def test_claim_rechecks_current_snapshot(tmp_path, change):
    agents, path, state_path, state, compound, now = make_case(tmp_path)
    key, signal, entry = next(ms.stalled_attempts(ms.inventory([str(agents)]), state, now))
    since = entry['editor_blocked_since_epoch']
    if change == 'remove':
        path.unlink()
    elif change == 'replace':
        replacement = path.with_suffix('.new')
        replacement.write_text(json.dumps({'project':'fixture','agent':'Probe','message':{'id':7},'changed':True}))
        replacement.replace(path)
    elif change == 'symlink':
        target = path.with_suffix('.real')
        path.rename(target)
        path.symlink_to(target)
    elif change == 'fifo':
        if not hasattr(os, 'mkfifo'):
            pytest.skip('FIFO unavailable')
        path.unlink()
        os.mkfifo(path)
    elif change == 'mtime':
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns+1000000))
    elif change == 'below_threshold':
        entry['wait_count'] = 2
        state_path.write_text(json.dumps(state))
    elif change == 'expired':
        now += ms.STALLED_OBSERVATION_TTL + 1
        state_path.write_text(json.dumps(state))
    assert ms.update_stalled_alert(state_path, signal.agent, since, now, key=key, signal=signal, signals=[signal],
                                   selected_since=since) == (change == 'unchanged')


def test_duplicate_signal_identity_key_is_ambiguous(tmp_path):
    agents, path, _, state, _, now = make_case(tmp_path)
    duplicate = tmp_path/'another-project/agents/Probe/7.signal'
    duplicate.parent.mkdir(parents=True)
    duplicate.write_text(path.read_text())
    assert list(ms.stalled_attempts(ms.inventory([str(agents),str(duplicate.parent.parent)]),state,now)) == []


def test_missing_helper_reports_unavailable(tmp_path, monkeypatch, caplog):
    agents, _, _, state, _, now = make_case(tmp_path)
    def missing():
        raise FileNotFoundError('fixture helper missing')
    monkeypatch.setattr(ms, '_notification_key_api', missing)
    assert list(ms.stalled_attempts(ms.inventory([str(agents)]),state,now)) == []
    assert 'Mail stalled notification key helper unavailable' in caplog.text


def test_unreadable_signal_is_not_a_match(tmp_path):
    agents, path, _, state, _, now = make_case(tmp_path)
    path.write_text('{')
    assert list(ms.stalled_attempts(ms.inventory([str(agents)]),state,now)) == []


def test_same_key_different_agent_remains_distinct(tmp_path):
    agents, path, _, state, _, now = make_case(tmp_path)
    other = agents/'Other'/'7.signal'
    other.parent.mkdir()
    other.write_text(path.read_text())
    matches = list(ms.stalled_attempts(ms.inventory([str(agents)]),state,now))
    assert len(matches) == 1 and matches[0][1].path == path


def test_incompatible_helper_reports_unavailable_without_claim(tmp_path, monkeypatch, caplog):
    agents, _, state_path, state, compound, now = make_case(tmp_path)
    signal = next(iter(ms.inventory([str(agents)])))

    def old_read_signal(path):
        pytest.fail('an old helper must not be used without snapshot protection')

    monkeypatch.setattr(ms.runpy, 'run_path', lambda *_: {
        'read_signal': old_read_signal, 'notification_key': notification_key})
    ms._notification_key_api.cache_clear()
    try:
        assert list(ms.stalled_attempts([signal], state, now)) == []
        assert not ms.update_stalled_alert(
            state_path, signal.agent, state[compound]['editor_blocked_since_epoch'], now,
            key=compound, signal=signal, signals=[signal],
            selected_since=state[compound]['editor_blocked_since_epoch'])
        assert 'Mail stalled notification key helper unavailable' in caplog.text
        assert ms._notification_key_api.cache_info().currsize == 0
        assert json.loads(state_path.read_text()) == state
    finally:
        ms._notification_key_api.cache_clear()
