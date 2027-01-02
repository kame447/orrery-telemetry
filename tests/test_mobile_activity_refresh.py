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


def test_activity_formats_only_names_used_by_visible_rows():
    # The fixture counts completed signature formatting separately from getter calls.
    # Neither count is an elapsed-time or a real-browser DOM measurement.
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    source = (Path(__file__).resolve().parents[1] / 'dashboard/mobile/mobile.js').read_text(encoding='utf-8')

    def grab(start, end):
        i = source.index(start)
        return source[i:source.index(end, i)]

    render = grab('function renderActivity(', 'function showNotices(')
    signature = r"[a.displayName||'',a.provider||'',a.model||'',a.isRemote?1:0,a.machineSlug||'',a.machineName||'',a.machineColor||'',a.qualified_name||''].join('\u0000')"
    assert signature in render
    render = render.replace(signature, 'countFormat(' + signature + ')')
    script = r'''
      'use strict';
      let formats=0;const countFormat=value=>{formats++;return value;};
      let reads=0,builds=0,added=0,removed=0,serial=0,masked=false,agentFilter='',kind='all',deferredActivity=false,tabletLayout=true,readingView='activity',snapshot,network,mailPage=null,mailPosition=0,mailController=null;
      let activityRows=new Map();
      const activitySlide={dragging:()=>false},OrreryPeople={masked:()=>masked};
      const own={isLocal:true,name:'Fixture A',slug:'fixture-a',color:'#123456'},peerB={isLocal:false,name:'Fixture B',slug:'fixture-b',color:'#234567'},peerC={isLocal:false,name:'Fixture C',slug:'fixture-c',color:'#345678'};
      const index={ownMachine:own,machineByEventSuffix:new Map([['fixture-b',peerB],['fixture-c',peerC]])},rosterLookup=()=>index;
      const remoteMail={active:true,events:[],states:[],statesTruncated:false,cursors:{},history:[],sources:[],errors:{},controller:null},elements=new Map();
      const el=(tag,text='')=>({tag,textContent:text,hidden:false,disabled:false,id:++serial,classList:{toggle(){}},querySelector(){return null;}});
      const container={children:[],insertBefore(item,current){const at=this.children.indexOf(item);if(at>=0){this.children.splice(at,1);removed++;}const idx=current?this.children.indexOf(current):-1;if(idx<0)this.children.push(item);else this.children.splice(idx,0,item);added++;item.remove=()=>{const k=this.children.indexOf(item);if(k>=0){this.children.splice(k,1);removed++;}};},get lastElementChild(){return this.children.at(-1);}};
      const $=id=>{if(id==='#events')return container;if(!elements.has(id)){const n=el(id);n.classList.contains=()=>false;elements.set(id,n);}return elements.get(id);};
      function node(tag,cls,text){const n=el(tag,text);n.cls=cls;return n;}
      function activityRow(e,merged,repeat,messages){builds++;const n=el('article');n.event={...e};n.merged=merged;n.repeat=repeat;n.status=messages[e.to]||'';n.stamp=el('time');n.querySelector=tag=>tag==='time'?n.stamp:null;return n;}
      const plain=(name,over={})=>({name,displayName:name,provider:'openai',model:'fixture',isRemote:name.includes('@'),machineSlug:name.includes('@')?name.split('@')[1]:'',machineName:'Fixture',machineColor:'#123456',qualified_name:name,...over});
      const watch=a=>{const value=a.displayName;const b={...a};Object.defineProperty(b,'displayName',{enumerable:true,get(){reads++;return value;}});return Object.freeze(b);};
      const locNames=Array.from({length:200},(_,i)=>'FixtureA'+i),peerNames=Array.from({length:400},(_,i)=>'Fixture'+(i<200?'B':'C')+i%200+'@fixture-'+(i<200?'b':'c'));
      const names=[...locNames.slice(0,10),...peerNames.slice(0,10),'Unresolved@fixture-c','Missing'];
      const mail=Array.from({length:600},(_,i)=>({key:(i===3?'ev2':'ev'+i),source:names[i%names.length],target:names[(i+7)%names.length],kind:i%2?'to':'cc',event_at:1798800000-Math.floor(i/2)*17,...(i%3?{_parties:[names[i%names.length],names[(i+7)%names.length]],_from:names[i%names.length].split('@')[0],_to:names[(i+7)%names.length].split('@')[0]}:{})}));
      const states=Array.from({length:180},(_,i)=>({name:locNames[i%10],to:i%2?'work':'wait',observed_at:1798800000-i*13}));
      const remoteStates=Array.from({length:120},(_,i)=>({name:peerNames[i%10].split('@')[0],_source:'m:fixture-b',_targetName:peerNames[i%10],to:i%2?'ask':'question',observed_at:1798800000-i*11}));
      function prepare(stage){
       const local=locNames.map(n=>plain(n,{machineColor:'#123456'})),net=[...locNames.map(n=>plain(n,{machineColor:''})),...peerNames.map(n=>plain(n,{machineColor:'#234567'}))];
       local.push(plain('FixtureA0',{displayName:'Local authoritative'}));net.push(plain(peerNames[0],{displayName:'Remote latest'}));
       if(stage>=2){local[200]={...local[200],displayName:'Local changed'};net[1]={...net[1],displayName:'MUST NOT WIN'};}
       if(stage>=3){net[600]={...net[600],displayName:'Remote changed'};net.push(plain('Unresolved@fixture-c',{displayName:'Now present'}));}
       snapshot={window:'day',agents:local.map(watch),timeline:{mail:mail.slice(0,200),states,events_truncated:false,states_truncated:false,edges_truncated:false},sources:{mail:{status:'available'}}};
       network=stage===7?null:{agents:net.map(watch)};
       remoteMail.active=stage<7;remoteMail.events=mail;remoteMail.states=remoteStates;
       remoteMail.history=stage===6?[{}]:[];remoteMail.cursors={local:'cursor'};remoteMail.sources=[{key:'m:fixture-b',machine:peerB}];remoteMail.errors=stage===3?{'m:fixture-b':'unavailable'}:{};
       kind=stage===4?'state':'all';agentFilter=stage===4?'FixtureA0':stage===8?'AbsentFixture':'';masked=stage===5;
      }
      function readout(){return {rows:container.children.map(e=>({id:e.id,sig:e._sig,repeat:e._repeat,event:e.event||null,text:e.textContent,merged:e.merged})),keyList:[...activityRows.keys()],note:[...elements.entries()].map(([k,e])=>[k,e.textContent,e.hidden,e.disabled]),reads,formats,builds,added,removed};}

    ''' + grab('function remoteMailKey(', 'function remoteMailConnected(') + render + r'''
      const assert=require('node:assert/strict'),results=[];
      for(let stage=0;stage<9;stage++){
       prepare(stage);reads=formats=builds=added=removed=0;renderActivity();results.push(readout());
      }
      assert.deepEqual(results.map(x=>[x.reads,x.formats,x.rows.length,x.builds]),[
       [20,20,900,900],[20,20,900,0],[20,20,900,73],[21,21,901,900],
       [1,1,18,18],[21,21,900,900],[21,21,600,600],[10,10,380,380],[0,0,1,0],
      ]);
      assert.deepEqual(results[1].rows,results[0].rows);
      assert.deepEqual(results[1].keyList,results[0].keyList);
      assert.equal(results[1].added,0);assert.equal(results[1].removed,0);
      assert.equal(new Set(results[0].keyList).size,900);
      assert.ok(results[0].keyList.includes('m:ev2#2'));
      const row=(stage,key)=>results[stage].rows.find(x=>x.event?.key===key);
      assert.ok(row(0,'ev0').sig.includes('Local authoritative'));
      assert.ok(row(0,'ev10').sig.includes('Remote latest'));
      assert.ok(row(2,'ev0').sig.includes('Local changed'));
      assert.ok(!row(2,'ev1').sig.includes('MUST NOT WIN'));
      assert.notEqual(row(2,'ev0').id,row(0,'ev0').id);
      assert.equal(row(2,'ev1').id,row(0,'ev1').id);
      assert.ok(row(3,'ev10').sig.includes('Remote changed'));
      assert.ok(results[3].rows.some(e=>e.text.includes('Other machine unavailable')));
      assert.ok(results[4].rows.every(e=>e.event.type==='state'&&e.event.name==='FixtureA0'));
      assert.ok(results[6].rows.every(e=>e.event.type==='mail'));
      assert.equal(results[8].rows[0].text,'No matching events observed');
      console.log('ok');
    '''
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.strip() == 'ok'
