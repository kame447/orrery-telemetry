"""An idle phone page must not rebuild or measure what has not changed."""
import time
from pathlib import Path

from dashboard.mobile_projection import SnapshotStore
from mobile_reader_browser import phone

PORTRAIT = (Path(__file__).resolve().parents[1] / 'dashboard/portraits_64/Curie.png').read_bytes()
SMALL = 20  # elements: a peer reading redraws two small menu buttons
FLUSH = "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))"


def agents(count=20, remote=False):
    rows = []
    for i in range(count):
        name = f'Agent{i:02d}' + ('R' if remote else '')
        rows.append(dict(
            name=name, displayName=name, provider='openai', model='gpt-fixture',
            program='codex', running=True, state='run',
            act_state='work' if i % 3 else 'wait', ctx_used=(i * 7) % 100,
            role='Reviewer', machineId='m-b' if remote else 'm-a',
            machineName='node-b' if remote else 'node-a',
            machineSlug='node-b' if remote else 'node-a',
            isRemote=remote, last_active=time.time() - i * 60,
        ))
    return rows


def mail_events(count=48, start=None):
    start = int(time.time()) if start is None else start
    return [dict(key=f'{i:032x}', source=f'Agent{i % 20:02d}', target=f'Agent{(i + 3) % 20:02d}',
                 kind='to' if i % 2 else 'cc', count=1, event_at=start - i * 37) for i in range(count)]


def state_events(count=12):
    now = int(time.time())
    return [dict(name=f'Agent{i % 20:02d}', to='work' if i % 2 else 'wait',
                 observed_at=now - i * 53) for i in range(count)]


def peer_snapshot(count=8, machines=False):
    return dict(
        configured=True, version=1,
        machines=([dict(id='m-a', name='node-a', slug='node-a', tone_token='local', isLocal=True, shareable=True),
                   dict(id='m-b', name='node-b', slug='node-b', tone_token='peer-a', isLocal=False, shareable=True)]
                  if machines else []),
        agents=[dict(name=a['name'], qualified_name=a['name'] + '@node-b', machine_id='m-b',
                     machine_slug='node-b', isLocal=False, shareable=True, running=True, state='run',
                     act_state=a['act_state'], provider='anthropic', program='claude-code',
                     ctx_used=a['ctx_used']) for a in agents(count, remote=True)],
        messages=[],
    )


def load(js, state, *, mail=48, states=12, peer_count=0, machines=False, count=20):
    rows = agents(count)
    state['snapshot']['agents'] = rows
    state['snapshot']['graph'].update(
        nodes=rows,
        edges=[dict(source=rows[i]['name'], target=rows[(i + 1) % len(rows)]['name'], kind='to', count=1)
               for i in range(len(rows))],
        spawn=[])
    state['snapshot']['timeline'].update(
        scope='a' * 32, mail=mail_events(mail), states=state_events(states),
        events_truncated=False, edges_truncated=False, states_truncated=False)
    state['peer_snapshot'] = peer_snapshot(peer_count, machines)
    js("window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;"
       "OrreryMobileNetwork.prototype.update=function(...args){testNetwork=this;return original.apply(this,args)};")
    js("OrreryMobileAgents.refresh()")


def install(js):
    """Count what the page builds. Unlike time, that is the same on a busy machine."""
    js("""window.work={};
      for(const name of ['createElement','createElementNS']){
        const make=Document.prototype[name];
        Document.prototype[name]=function(...args){work.made++;return make.apply(this,args);};}
      for(const [owner,name] of [[SVGGraphicsElement,'getBBox'],[Element,'getBoundingClientRect']]){
        const read=owner.prototype[name];
        owner.prototype[name]=function(){work.measured++;return read.call(this);};}
      new MutationObserver(list=>{for(const change of list)
        work.rows+=change.addedNodes.length+change.removedNodes.length;})
        .observe(document.querySelector('#events'),{childList:true});
      const update=OrreryMobileNetwork.prototype.update;
      OrreryMobileNetwork.prototype.update=function(...args){
        const result=update.apply(this,args);work.updates++;return result;};""")


def work(js, wait, action, done='work.updates>0'):
    js("Object.assign(work,{made:0,measured:0,rows:0,updates:0})")
    js(action)
    wait(done, 20)
    js(FLUSH)
    return js("work")


def test_repeated_snapshot_and_one_new_mail_build_only_what_changed(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state)
    wait("testNetwork?.agents.length===20", 12)
    assert js("document.querySelectorAll('#events article').length===0")
    js("document.querySelector('[data-view=activity]').click()")
    wait("document.querySelectorAll('#events article').length===60", 12)
    js("testNetwork.pause();new Promise(r=>setTimeout(r,1200))")
    install(js)
    js("window.savedRow=document.querySelector('#events article')")
    for _ in range(3):
        same = work(js, wait, "OrreryMobileAgents.refresh()")
        assert same['rows'] == same['measured'] == 0 and same['made'] <= SMALL, same
    assert js("document.querySelector('#events article')===savedRow")
    assert js("document.querySelectorAll('#events article').length") == 60

    # One new Mail event rebuilds only that row.
    js("window.savedRows=[...document.querySelectorAll('#events article')]")
    state['snapshot']['timeline']['mail'].insert(0, dict(
        key='f' * 32, source='Agent01', target='Agent04', kind='to', count=1,
        event_at=state['snapshot']['timeline']['mail'][0]['event_at'] + 120))
    one = work(js, wait, "OrreryMobileAgents.refresh()", "work.rows>0")
    assert one['rows'] == 1 and one['measured'] == 0 and one['made'] <= SMALL + 30, one
    assert js("document.querySelectorAll('#events article').length") == 61
    assert js("document.querySelectorAll('#events article')[1]===savedRows[0]")
    assert js("savedRows.filter(row=>row.isConnected).length") == 60
    assert 'Agent01' in js("document.querySelector('#events article').textContent")

    # Context readings move every poll; they must repaint rings, not rows.
    for agent in state['snapshot']['agents']:
        agent['ctx_used'] = (agent['ctx_used'] + 5) % 100
    moved = work(js, wait, "OrreryMobileAgents.refresh()")
    assert moved['rows'] == moved['measured'] == 0 and moved['made'] <= SMALL, moved
    assert js("document.querySelectorAll('#events article').length") == 61


def test_activity_raw_model_refresh_is_scoped_to_qualified_rows(phone):
    _, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    name = 'TwinFixture'
    local = dict(agents(1)[0], name=name, displayName=name, provider='local',
                 locality='local', model='gpt-5', mail_instance_id='a'*32, mail_agent_id=1)
    now = int(time.time())
    def event(key, stamp):
        return dict(key=key*32, source=name, target='OtherFixture',
                    kind='to', count=1, event_at=stamp)
    local_mail = event('d', now-2)
    state['snapshot']['agents'] = [local]
    state['snapshot']['graph'].update(nodes=[local], edges=[], spawn=[])
    state['snapshot']['timeline'].update(scope='e'*32, mail=[local_mail], states=[
        dict(name=name, to='wait', observed_at=now-3, mail_instance_id='a'*32, mail_agent_id=1)],
        events_truncated=False, edges_truncated=False, states_truncated=False)
    peers = peer_snapshot(0, True)
    peers['machines'].append(dict(id='m-c', name='node-c', slug='node-c', tone_token='peer-b',
                                  isLocal=False, shareable=True))
    peers['agents'] = [
        dict(name=name, qualified_name=name+'@node-'+suffix, machine_id='m-'+suffix,
             machine_slug='node-'+suffix, isLocal=False, shareable=True, running=True,
             provider='local', locality='local', model='gpt-5', act_state='wait',
             mail_instance_id=suffix*32, mail_agent_id=i+2)
        for i, suffix in enumerate(('b', 'c'))
    ]
    peers['agents'][1]['model_raw'] = 'qwen/gpt-5'
    state['peer_snapshot'] = peers
    state['mail_page'] = [local_mail]
    state['portrait'] = PORTRAIT  # The loopback image and the normal remote fallback are both synthetic.
    state['peer_relay'] = {'node-b': {'mail': [event('b', now-1)]},
                           'node-c': {'mail': [event('c', now)]}}
    js("window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;"
       "OrreryMobileNetwork.prototype.update=function(...args){testNetwork=this;return original.apply(this,args)};"
       "OrreryMobileAgents.refresh()")
    wait("testNetwork!==null&&!testNetwork.peerPending", 12)
    js("testNetwork.pollPeerSnapshot(true)")
    wait("!testNetwork.peerPending&&testNetwork.agents.length===3", 12)
    js("testNetwork.pause();document.querySelector('[data-view=activity]').click()")
    wait("document.querySelectorAll('#events .activity-mail').length===3&&"
         "document.querySelectorAll('#events .status-line').length===1&&!OrreryPeople.masked()", 12)
    portraits = "(()=>{const imgs=[...document.querySelectorAll('#events .face img')];return imgs.length===7&&imgs.every(img=>img.complete&&img.naturalWidth>0)})()"
    wait(portraits, 12)
    js("""window.labelRows=()=>['b','c','d'].map(id=>document.querySelector(
      '#events .activity-mail[data-event="'+id.repeat(32)+'"]').closest('article'))
      .concat(document.querySelector('#events .status-line').closest('article'));
    window.labelView=()=>labelRows().map(row=>({
      text:row.textContent, title:row.querySelector('.activity-mail,.status-line').title,
      aria:row.querySelector('.activity-mail,.status-line').getAttribute('aria-label'),
      identity:[row.querySelector('.activity-mail,.status-line').dataset.event||'',
        row.querySelector('.activity-mail,.status-line').dataset.mailInstanceId||'',
        row.querySelector('.activity-mail,.status-line').dataset.mailAgentId||''],
      portraits:[...row.querySelectorAll('img')].map(img=>img.getAttribute('src'))}));
    window.labelMarks=()=>labelRows().map(row=>[...row.querySelectorAll('.face')].map(face=>
      face.querySelector('.provider-logo')?.dataset.provider??null));
    window.labelPrevious=labelRows();window.labelOriginal=labelView();
    window.labelCheck=()=>{const rows=labelRows(),changed=rows.map((row,i)=>row===labelPrevious[i]?-1:i).filter(i=>i>=0);
      labelPrevious=rows;return {marks:labelMarks(),changed,
        sameView:JSON.stringify(labelView())===JSON.stringify(labelOriginal),
        connected:rows.every(row=>row.isConnected)&&document.querySelectorAll('#events article').length===4,
        inOrder:[...document.querySelectorAll('#events article')].every((row,i)=>row===rows[[1,0,2,3][i]])};};
    """)
    initial = [[None, None], ['qwen', None], [None, None], [None]]
    assert js("labelMarks()") == initial
    first = js("labelView()")
    assert 'node-b' in first[0]['title'] and 'node-c' in first[1]['title']
    assert first[3]['identity'] == ['', 'a'*32, '1']
    assert js("labelCheck()") == dict(marks=initial, changed=[], sameView=True, connected=True, inOrder=True)
    before = len(state['calls'])
    before_get = len(state['get_calls'])
    for location, raw, maker, changed in (
        ('peer', 'qwen/gpt-5', 'qwen', [0]), ('peer', 'qwen/gpt-5', 'qwen', []),
        ('peer', 'mistralai/gpt-5', 'mistral', [0]), ('peer', '', None, [0]), ('peer', None, None, []),
        ('local', 'qwen/gpt-5', 'qwen', [2, 3]), ('local', 'qwen/gpt-5', 'qwen', []),
        ('local', '', None, [2, 3]), ('local', None, None, []),
    ):
        target = peers['agents'][0] if location == 'peer' else local
        if raw is None:
            target.pop('model_raw', None)
        else:
            target['model_raw'] = raw
        field = 'peerSnap' if location == 'peer' else 'snapshot'
        wait("!testNetwork.peerPending", 12)
        js(f"window.labelBeforePoll=testNetwork.{field}")
        js("testNetwork.pollPeerSnapshot(true)" if location == 'peer' else "OrreryMobileAgents.refresh()")
        row = f"testNetwork.{field}.agents[0]"
        observed = f"!Object.hasOwn({row},'model_raw')" if raw is None else f"{row}.model_raw==={raw!r}"
        wait(f"testNetwork.{field}!==labelBeforePoll&&!testNetwork.peerPending&&({observed})", 12)
        wait(portraits, 12)
        actual = initial.copy()
        if location == 'peer':
            actual[0] = [maker, None]
        else:
            actual[2], actual[3] = [maker, None], [maker]
        assert js("labelCheck()") == dict(marks=actual, changed=changed, sameView=True, connected=True, inOrder=True)
    assert not [op for op, _ in state['calls'][before:] if op in ('prepare', 'commit', 'keys', 'interrupt')]
    assert not [url for url in state['get_calls'][before_get:] if '/view/message?' in url]


def test_peer_refresh_updates_meters_without_rebuilding_the_menu(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state, mail=0, states=0, peer_count=8, machines=True)
    wait("testNetwork!==null", 12)
    js("testNetwork.pollPeerSnapshot(true)")
    wait("testNetwork?.agents.length===28&&document.querySelectorAll('.graph-status-agents .graph-status-agent').length>0", 12)
    js("testNetwork.pause();new Promise(r=>setTimeout(r,1200))")
    install(js)
    js("window.metersBefore=[...document.querySelectorAll('.graph-status-agents .agent-context-meter')]"
       ".map(m=>m.getAttribute('aria-valuenow')).join(',')")
    js("window.savedButton=document.querySelector('.graph-status-agents .graph-status-agent')")
    for agent in state['peer_snapshot']['agents']:
        agent['ctx_used'] = (agent['ctx_used'] + 9) % 100
    moved = work(js, wait, "testNetwork.pollPeerSnapshot(true)")
    assert moved['measured'] == 0 and moved['made'] <= SMALL, moved
    wait("[...document.querySelectorAll('.graph-status-agents .agent-context-meter')]"
         ".map(m=>m.getAttribute('aria-valuenow')).join(',')!==metersBefore", 5)
    assert js("document.querySelector('.graph-status-agents .graph-status-agent')===savedButton")


def test_animated_graph_does_not_measure_layout_on_every_frame(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    state['portrait'] = PORTRAIT
    load(js, state, mail=0, states=0, count=8)  # few enough that the role labels stay shown
    wait("testNetwork?.agents.length===8", 12)
    js("""window.bboxCalls=0;window.rectCalls=0;window.views=0;
      const bbox=SVGGraphicsElement.prototype.getBBox;
      SVGGraphicsElement.prototype.getBBox=function(){bboxCalls++;return bbox.call(this);};
      const rect=Element.prototype.getBoundingClientRect;
      Element.prototype.getBoundingClientRect=function(){
        if(this.id==='gsvg')rectCalls++;return rect.call(this);};
      const apply=OrreryMobileNetwork.prototype.applyView;
      OrreryMobileNetwork.prototype.applyView=function(){views++;return apply.call(this);};""")
    # Count work, not time: a shared machine changes how long a frame takes,
    # but not how often the opening animation may measure.
    # Start one node away from the central cluster so the layout keeps
    # moving long enough to exercise repeated fits of the same labels.
    js("testNetwork.pause();testNetwork.mode='all';testNetwork.userView=false;testNetwork.map.clear();"
       "testNetwork.layoutKey='';testNetwork.renderKey='';bboxCalls=rectCalls=views=0;"
       "testNetwork.update(testNetwork.snapshot);"
       "testNetwork.map.values().next().value.y=testNetwork.world().h*.1")
    wait("testNetwork.raf===0", 20)  # at most 150 frames
    js(FLUSH)
    assert js("!testNetwork.net.classList.contains('overview')&&document.querySelectorAll('text.annot-lab').length===8")
    assert js("views") > 10
    assert js("bboxCalls") <= 2 * 8 + 3, js("bboxCalls")  # each label when drawn and when shown, and the clouds
    assert js("rectCalls") <= 4

    js("bboxCalls=0;testNetwork.userView=true;new Promise(done=>{let i=0;(function pinch(){"
       "testNetwork.view.k=1+i*.02;testNetwork.applyView();"
       "requestAnimationFrame(++i<60?pinch:()=>requestAnimationFrame(done));})()})")
    assert js("bboxCalls") <= 8, js("bboxCalls")


def test_resize_drops_the_cached_box_before_reflow(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state, mail=0, states=0)
    wait("testNetwork?.agents.length===20", 12)
    js("testNetwork.pause();testNetwork.hot=0;testNetwork.rect=null;testNetwork.dimensions();")
    before = js("testNetwork.viewport.w")
    client.call('Emulation.setDeviceMetricsOverride', width=844, height=390, deviceScaleFactor=2, mobile=True)
    wait("window.innerWidth===844", 5)
    js("new Promise(r=>setTimeout(r,120))")
    assert js("testNetwork.raf") > 0
    assert js("testNetwork.viewport.w") > before


def test_activity_keeps_the_roster_but_defers_drawing_until_graph_opens(phone):
    client, js, wait, state = phone
    rows = agents(1)
    data = {'agents': dict(agents=rows), 'graph': dict(nodes=rows, spawn=[]),
            'mail:day': dict(status='available', window='day', scope='a' * 32, edges=[], events=[],
                             events_truncated=False, edges_truncated=False, degraded=False)}
    store = SnapshotStore(data.__getitem__, refresh_seconds=0)
    state['snapshot'].update(store.snapshot())
    js("OrreryMobileTerminal.close();window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;"
       "OrreryMobileNetwork.prototype.update=function(...args){testNetwork=this;return original.apply(this,args)};"
       "OrreryMobileAgents.refresh()")
    wait("testNetwork?.elements.node.has('Agent00')", 12)
    js("document.querySelector('[data-mode=all]').click();document.querySelector('[data-view=activity]').click()")
    wait("document.getElementById('graph-panel').hidden", 5)

    rows.append(agents(2)[1])
    state['snapshot'].update(store.snapshot())
    js("OrreryMobileAgents.refresh()")
    wait("testNetwork.agents.some(a=>a.name==='Agent01')", 12)
    assert js("!testNetwork.map.has('Agent01')&&!testNetwork.elements.node.has('Agent01')")
    assert js("document.querySelector('[data-view=graph]').click();"
              "testNetwork.map.has('Agent01')&&testNetwork.elements.node.get('Agent01').grp.isConnected")


def test_graph_shown_after_hidden_measures_the_real_box(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state, mail=0, states=0)
    wait("testNetwork?.agents.length===20", 12)
    client.call('Emulation.setDeviceMetricsOverride', width=844, height=390, deviceScaleFactor=2, mobile=True)
    wait("window.innerWidth===844", 5)
    js("testNetwork.pause()")
    # Hide, take the 0×0 reading, and show again in one task: the observer
    # cannot clear the cached box between those steps.
    dims = js("(()=>{const panel=document.getElementById('graph-panel');panel.hidden=true;"
              "testNetwork.rect=null;testNetwork.dimensions();panel.hidden=false;"
              "const d=testNetwork.dimensions();return [d.w,d.h];})()")
    measured = js("[document.getElementById('gsvg').getBoundingClientRect().width,"
                  "document.getElementById('gsvg').getBoundingClientRect().height]")
    assert measured[0] > 0 and measured[1] > 0
    assert abs(dims[0] - measured[0]) <= 1 and abs(dims[1] - measured[1]) <= 1


def test_mail_page_response_reuses_rows(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state, mail=0, states=0, peer_count=1, machines=True)
    state['mail_page'] = mail_events(40)
    wait("testNetwork!==null", 12)
    js("testNetwork.pollPeerSnapshot(true)")
    wait("testNetwork?.agents.length===21", 12)
    js("testNetwork.pause();document.querySelector('[data-view=activity]').click()")
    wait("document.querySelector('#activity').hidden===false&&document.querySelectorAll('#events article').length===40", 12)
    js("new Promise(r=>setTimeout(r,1200))")
    install(js)
    js("window.savedMailRows=[...document.querySelectorAll('#events article')]")
    # A second /view/mail response carries the same events and a new one; the
    # re-opened view bypasses the page's 9s refresh guard so the fetch really runs again.
    state['mail_page'] = [dict(state['mail_page'][0], key='f' * 32,
                               event_at=state['mail_page'][0]['event_at'] + 120), *state['mail_page']]
    action = ("(()=>{const now=Date.now;Date.now=()=>now()+10000;"
              "document.querySelector('[data-view=activity]').click();Date.now=now;})()")
    one = work(js, wait, action, "work.rows>0")
    assert one['rows'] == 1 and one['measured'] == 0 and one['made'] <= SMALL + 30, one
    assert js("[...document.querySelectorAll('#events article')].slice(1).every((row,i)=>row===savedMailRows[i])")
    assert js("document.querySelectorAll('#events article').length") == 41
