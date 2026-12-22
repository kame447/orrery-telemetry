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
