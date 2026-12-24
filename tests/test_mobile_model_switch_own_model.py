"""The phone's model window switches models. The effort alone of the agent's own model is not changed there."""
import json

import pytest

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
