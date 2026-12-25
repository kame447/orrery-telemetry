import pytest
import json
from mobile_reader_browser import phone

REFRESH = "document.dispatchEvent(new Event('visibilitychange'))"
DETAIL = "document.querySelector('.reader-detail')"
def row(label):
    selector = json.dumps(f'[aria-label^="{label}"] .reader-detail-value')
    return f"{DETAIL}.querySelector({selector})?.textContent"
def setup(phone):
    _, js, wait, state = phone
    a = state['snapshot']['agents'][0]
    a.update(model='fixture-a', model_display='Fixture A', harness='codex', running=True,
             computer_use='control', browser_use=True, browser_mode='personal')
    js(REFRESH)
    wait("document.querySelector('.reader-model')?.textContent==='Fixture A'")
    js("document.querySelector('.reader-summary').click()")
    wait(DETAIL+".hasAttribute('data-open')")
    assert js(row('Computer use')) == 'Control'
    assert js(row('Browser use')) == 'My Browser'
    return js, wait, state, a

@pytest.mark.parametrize('change_model',[True,False])
def test_open_detail_refreshes_permission_and_model(phone, change_model):
    js, wait, state, a = setup(phone)
    a.update(computer_use='off', browser_use=False, browser_mode='off')
    if change_model:
        a.update(model='fixture-b',model_display='Fixture B')
    js(REFRESH)
    wait("OrreryMobileProfile.agent('SampleAgent')?.computer_use==='off'")
    if change_model:
        wait("document.querySelector('.reader-model')?.textContent==='Fixture B'")
    assert js(DETAIL+".hasAttribute('data-open')")
    assert [js(row('Computer use')), js(row('Browser use')),js(row('Model'))] == ['Off','Off','Fixture B' if change_model else 'Fixture A']

def test_open_detail_closes_on_missing_roster(phone):
    js, wait, state, a = setup(phone)
    state['snapshot']['agents'] = []
    js(REFRESH)
    wait("OrreryMobileProfile.agent('SampleAgent')===null")
    assert not js(DETAIL+".hasAttribute('data-open')")

def test_unchanged_snapshot_keeps_open_detail_dom(phone):
    js, wait, state, a = setup(phone)
    js("window.fixtureRow=document.querySelector('.reader-detail-row')")
    a['fixture_marker']='fresh'
    js(REFRESH)
    wait("OrreryMobileProfile.agent('SampleAgent')?.fixture_marker==='fresh'")
    assert js("window.fixtureRow===document.querySelector('.reader-detail-row')")

@pytest.mark.parametrize('change', ['stale','duplicate','replacement'])
def test_open_detail_closes_when_observation_is_unavailable(phone, change):
    js, wait, state, a = setup(phone)
    if change == 'stale':
        state['snapshot']['sources']['agents'] = dict(status='stale', observed_at=0, age_seconds=45)
    elif change == 'duplicate':
        state['snapshot']['agents'].append(dict(a))
    else:
        a.update(mail_instance_id='a'*32, mail_agent_id=1)
    js(REFRESH)
    wait("!"+DETAIL+".hasAttribute('data-open')")
    assert js("document.querySelector('.reader-summary').getAttribute('aria-expanded')") == 'false'

def test_refresh_preserves_focus_inside_detail(phone):
    js, wait, state, a = setup(phone)
    js("document.querySelector('.reader-detail-close').focus()")
    a['computer_use']='off'
    js(REFRESH)
    wait(row('Computer use')+"==='Off'")
    assert js("document.activeElement==="+DETAIL)

def test_workspace_open_detail_receives_parent_snapshot(phone):
    _, js, wait, state = phone
    a = state['snapshot']['agents'][0]
    a.update(model='fixture-a', model_display='Fixture A', harness='codex',
             computer_use='control', browser_use=True, browser_mode='personal')
    peer = dict(a, name='Peer')
    state['snapshot']['agents'].append(peer)
    state['snapshot']['graph']['nodes'].append(peer)
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target='Peer', kind='to', count=4)]
    first = dict(name='SampleAgent', choice='fixture-choice', pane_label='Window 0 · pane 0',
                 revision='fixture-revision')
    state.update(workspace=True, targets=[first, dict(first, name='Peer', choice='peer-choice')])
    js(REFRESH)
    wait("!!document.querySelector('#gsvg [data-name=Peer]')")
    js("document.querySelector('#terminal-sheet [aria-label=\"Add SampleAgent to the workspace\"]').click()")
    wait("document.querySelector('.workspace-picker').open&&!!document.querySelector('.workspace-roster [data-agent=Peer]')")
    js("""document.querySelector('.workspace-roster [data-agent=Peer]').click();
    document.querySelector('.workspace-picker .workspace-commit').click();
    window.reader = name => document.querySelector('.workspace-card[data-name='+name+'] iframe')?.contentDocument;""")
    # The model summary is rendered even while the initial pane selection is
    # loading. Selecting a verified pane rebuilds the Reader, so wait for both
    # initial previews before testing live updates to an already-open detail.
    wait("""['SampleAgent','Peer'].every(name=>reader(name)?.querySelector('.reader-summary .reader-model')?.textContent==='Fixture A'
        && reader(name).querySelector('#terminal-stop')?.hidden===false
        && reader(name).querySelector('#terminal-stop')?.disabled===false)""")
    js("reader('SampleAgent').querySelector('.reader-summary').click()")
    detail = "reader('SampleAgent').querySelector('.reader-detail')"
    wait(detail+".hasAttribute('data-open')")
    def frame_row(label):
        return detail+".querySelector("+json.dumps(f'[aria-label^="{label}"] .reader-detail-value')+")?.textContent"
    assert js(frame_row('Computer use')) == 'Control'
    a.update(model='fixture-b',model_display='Fixture B',computer_use='off',browser_use=False,browser_mode='off')
    js(REFRESH)
    wait(frame_row('Computer use')+"==='Off'&&"+frame_row('Model')+"==='Fixture B'")
    assert js("reader('Peer').querySelector('.reader-model').textContent") == 'Fixture A'
    assert js(detail+".hasAttribute('data-open')")
    state['snapshot']['agents'].remove(a)
    js(REFRESH)
    wait("!"+detail+".hasAttribute('data-open')")


def test_decode_refresh_keeps_other_detail_rows_and_rejects_replacement(phone):
    js, wait, state, a = setup(phone)
    js("window.fixtureRow=document.querySelector('.reader-detail-row');document.querySelector('.reader-detail-close').focus()")
    a.update(decode_tps=120, decode_avg_tps=95, decode_active=True)
    js(REFRESH)
    wait(row('Decode')+"==='~120 tok/s · avg 95'")
    assert js("window.fixtureRow===document.querySelector('.reader-detail-row')")
    assert js("document.activeElement===document.querySelector('.reader-detail-close')")
    a.update(mail_instance_id='a'*32, mail_agent_id=1, decode_tps=999)
    js(REFRESH)
    wait("!"+DETAIL+".hasAttribute('data-open')")
    assert js(DETAIL+".querySelector('[aria-label=Decode]')===null")
