"""The phone's model window switches models. The effort alone of the agent's own model is not changed there."""
import json

import pytest

from dashboard import server
from dashboard.mobile_projection import project_agent
from dashboard.mobile_spawn import MobileSpawn
from mobile_reader_browser import phone  # noqa: F401
from test_mobile_model_switch import HOOK, _multi_provider_catalog, session

SHOWN = """[document.querySelector('#spawn-switch-use').disabled,
  document.querySelector('#spawn-effort-field').getClientRects().length>0]"""
CHOOSE = "[...document.querySelectorAll('.spawn-model-choice')].find(row=>row.textContent.includes('%s')).querySelector('input').click()"


@session
@pytest.mark.parametrize('named', ['claude-sonnet-4-5', 'Sonnet 4.5'], ids=['formal-name', 'status-line-name'])
def test_only_another_model_offers_an_effort_and_use(phone, named):  # noqa: F811
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(_multi_provider_catalog, None, None).catalog('fixture', configurable=True)
    row = project_agent(dict(name='SampleAgent', running=True, act_state='wait', provider='anthropic', program='claude-code',
                             model='Sonnet 4.5', model_raw=named, effort='low'))
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    js(f"window.roster={json.dumps({key: row[key] for key in ('provider', 'harness', 'model', 'model_display', 'effort', 'act_state')})}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-model-choice input:checked')")
    assert js(SHOWN) == [True, False]
    js(CHOOSE % 'claude-opus-5-5')
    assert js(SHOWN) == [False, True]
    js(CHOOSE % 'claude-sonnet-4-5')
    assert js(SHOWN) == [True, False]
    js("document.querySelector('#spawn-switch-use').click()")
    assert js("S.length===0&&document.querySelector('#spawn-settings').open")


MACHINE = dict(id='peer-1', name='Peer Fixture', slug='peer-fixture', glyph='P', glyph_id='p', pattern_id='dots', peer_id='peer-1',
               mail_instance_id='b' * 32)


@session
@pytest.mark.parametrize('far', [False, True], ids=['this-machine', 'another-machine'])
def test_the_harness_that_runs_the_agent_is_its_own(phone, far):  # noqa: F811
    """A row from another machine names the harness in its own way. The list's default must not stand in for it."""
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(_multi_provider_catalog, None, None).catalog('fixture', configurable=True)
    raw = dict(name='SampleAgent', running=True, act_state='wait', provider='deepseek', program='hermes', harness_kind='hermes',
               model='deepseek-v4.1-flash')
    row = server._format_peer_snapshot_agent(raw, MACHINE, is_local=False, directory_stale=False) if far else project_agent(raw)
    assert (row.get('harness'), row.get('harness_kind')) == ((None, 'hermes') if far else ('hermes', None))
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    shown = {key: row[key] for key in ('provider', 'harness', 'harness_kind', 'model', 'act_state') if key in row}
    js(f"window.roster={{harness:undefined,...{json.dumps(shown)}}}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-model-choice input:checked')")
    harness = "document.querySelector('#spawn-harness').value"
    assert js(f"[{harness},document.querySelector('#spawn-switch-use').disabled]") == ['hermes', True]
    pick = "{const box=document.querySelector('#spawn-harness');box.value='%s';box.onchange()}"
    js(pick % 'dsh')
    assert js("document.querySelector('#spawn-switch-use').disabled") is False
    js(pick % 'hermes')
    assert js("document.querySelector('#spawn-switch-use').disabled") is True
