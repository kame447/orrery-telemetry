"""A periodic refresh of merged Activity must not empty the list while Mail loads."""
import pytest

from mobile_reader_browser import phone
from test_mobile_idle_long_tasks import mail_events, peer_snapshot

ROWS = "document.querySelectorAll('#events .activity-mail').length"


@pytest.mark.parametrize('phone', [dict(peer_snapshot=peer_snapshot(2, True), mail_page=mail_events(40))],
                         indirect=True)
def test_merged_activity_keeps_rows_and_position_until_the_response_arrives(phone):
    _, js, wait, _state = phone
    js("OrreryMobileTerminal.close()")
    wait("!!OrreryMobileProfile.localMachine()")
    # The connected machine answers 600 ms late, so its Mail is still in flight
    # when the peer snapshot of the same poll repaints the list.
    js("""(() => {
      const original=fetch.bind(window);
      window.peerMode='events';window.peerDone=0;
      window.fetch=async(url,...args)=>{
        if(!String(url).startsWith('/view/peer-relay/node-b/view/mail?'))return original(url,...args);
        await new Promise(r=>setTimeout(r,600));
        const mode=peerMode,now=Math.floor(Date.now()/1000);
        const events=mode==='events'?[0,1,2].map(i=>({key:'f'.repeat(31)+i,source:'Agent00R',target:'Agent01R',
          kind:'to',count:1,event_at:now-86000-i})):[];
        setTimeout(()=>peerDone++,0);
        return Response.json({window:'day',events,states:[],next_cursor:null},{status:mode==='fail'?503:200});
      };
      document.querySelector('[data-view=activity]').click();
    })()""")
    wait(ROWS + "===43", 12)
    js("""document.querySelector('#activity').scrollTop=900;
      window.savedRow=document.querySelector('#events .activity-mail');window.fewestRows=43;
      new MutationObserver(()=>{fewestRows=Math.min(fewestRows,""" + ROWS + """)})
        .observe(document.querySelector('#events'),{childList:true})""")

    wait("peerDone>=3", 30)
    assert js("[fewestRows,savedRow.isConnected,document.querySelector('#activity').scrollTop]") == [43, True, 900]

    # A failed request drops that machine's old rows and says so.
    js("peerMode='fail'")
    wait(ROWS + "===40", 22)
    assert 'Other machine unavailable: node-b' in js("document.querySelector('#events').textContent")

    js("peerMode='events'")
    wait(ROWS + "===43", 22)
    # So does a machine that now really has no Mail.
    js("peerMode='empty'")
    wait(ROWS + "===40", 22)
    assert 'unavailable' not in js("document.querySelector('#events').textContent")


def _same_name_activity_peers():
    snap = peer_snapshot(2, True)
    snap['machines'][1]['name'] = 'Lab alias'
    snap['machines'].append(dict(id='m-c', name='node-c', slug='node-c',
                                 tone_token='peer-b', isLocal=False, shareable=True))
    snap['agents'][0].update(name='SampleAgent', qualified_name='SampleAgent@node-b',
                             act_state='work')
    snap['agents'][1].update(name='SampleAgent', qualified_name='SampleAgent@node-c',
                             machine_id='m-c', machine_slug='node-c', act_state='wait')
    return snap


@pytest.mark.parametrize('phone', [dict(peer_snapshot=_same_name_activity_peers())], indirect=True,
                         ids=['same-name'])
def test_activity_status_filter_keeps_same_name_machines_separate(phone):
    import json
    import time

    _, js, wait, state = phone
    now = int(time.time())

    def event(key, ago):
        return dict(key=key * 32, source='SampleAgent', target='Other',
                    kind='to', count=1, event_at=now - ago)

    def observed(status, ago):
        # Legacy unqualified names are normal on each machine's own wire.
        return dict(name='SampleAgent', to=status, observed_at=now - ago)

    local, peer_b, peer_c = event('1', 4), event('2', 5), event('3', 6)
    state['snapshot']['agents'][0]['act_state'] = 'ask'
    state['snapshot']['timeline'].update(mail=[local], states=[observed('ask', 1)])
    state['mail_page'] = [local]
    replies = {
        'node-b': dict(window='day', events=[peer_b], states=[observed('work', 2)],
                       next_cursor=None, states_truncated=False),
        'node-c': dict(window='day', events=[peer_c], states=[observed('wait', 3)],
                       next_cursor=None, states_truncated=False),
    }
    js("OrreryMobileTerminal.close()")
    js("""(() => {
      const original=window.fetch, replies=REPLIES;
      window.restoreActivityFilterFetch=()=>{window.fetch=original;};
      window.fetch=async(url,...args)=>{
        const path=String(url);
        for(const [slug,reply] of Object.entries(replies)){
          if(path.startsWith('/view/peer-relay/'+slug+'/view/mail?'))return Response.json(reply);
        }
        return original.call(window,url,...args);
      };
    })()""".replace('REPLIES', json.dumps(replies)))

    def deliveries():
        return [op for op, body in state['calls']
                if op in ('prepare', 'commit', 'keys', 'interrupt')
                or op == 'queue' and body.get('action') != 'capability']

    before, draft = deliveries(), state['draft']
    assert before == []
    titles = "[...document.querySelectorAll('#events .status-line')].map(e=>e.title).sort()"
    keys = "[...document.querySelectorAll('#events .activity-mail')].map(e=>e.dataset.event).sort()"
    local_title = 'SampleAgent · node-a · Awaiting review'
    b_title = 'SampleAgent · Lab alias · Started working'
    c_title = 'SampleAgent · node-c · Now waiting'
    all_titles = sorted([local_title, b_title, c_title])
    all_keys = sorted([local['key'], peer_b['key'], peer_c['key']])

    def check(expected_titles, expected_keys):
        assert js(titles) == sorted(expected_titles)
        assert js(keys) == sorted(expected_keys)

    try:
        js("OrreryMobileAgents.refresh()")
        wait("OrreryMobileProfile.localMachine()?.slug==='node-a'&&!OrreryPeople.masked()"
             "&&OrreryMobileProfile.target('SampleAgent@node-b')?.isRemote"
             "&&OrreryMobileProfile.target('SampleAgent@node-c')?.isRemote", 12)
        js("document.querySelector('[data-view=activity]').click()")
        wait("JSON.stringify(" + titles + ")===JSON.stringify(" + json.dumps(all_titles) + ")"
             "&&JSON.stringify(" + keys + ")===JSON.stringify(" + json.dumps(all_keys) + ")", 12)
        check(all_titles, all_keys)

        # A real attention entry selects the local agent, not another machine's namesake.
        js("document.querySelector('[data-view=graph]').click()")
        wait("!document.querySelector('#home-notice').hidden&&"
             "document.querySelector('#home-notice button')?.offsetWidth>0")
        js("document.querySelector('#home-notice button').click()")
        check([local_title], [local['key']])
        js("document.querySelector('[data-kind=state]').click()")
        check([local_title], [])
        js("document.querySelector('[data-kind=mail]').click()")
        check([], [local['key']])

        # The display name/slug aliases use the existing Mail party resolution.
        for name, title, key in (
            ('SampleAgent@node-a', local_title, local['key']),
            ('SampleAgent@node-b', b_title, peer_b['key']),
            ('SampleAgent@Lab alias', b_title, peer_b['key']),
            ('SampleAgent@node-c', c_title, peer_c['key']),
        ):
            js("OrreryMobileProfile.showAgentActivity(" + json.dumps(name) + ",'all')")
            check([title], [key])
        js("OrreryMobileProfile.showAgentActivity('SampleAgent@missing','all')")
        check([], [])
        js("document.querySelector('#agent-filter').click()")
        check(all_titles, all_keys)
        assert deliveries() == before and state['draft'] == draft
    finally:
        js("restoreActivityFilterFetch()")
