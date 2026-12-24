"""The working rings and the waiting marks move in layers of their own: they stay on their agent and leave with it."""
from __future__ import annotations

import pytest

from test_dashboard_help_map import demo_page  # noqa: F401  (fixture: the published demo bundle)

# Five agents that hold still, with the page's own polling and physics stopped.
SCENE = """(()=>{
  netTick=async()=>{};runSim=()=>{};cancelAnimationFrame(simRAF);simRAF=0;mailPulseStop();
  const g=[...gmap.values()][0],agent=(x,y,actState)=>({...g,x,y,vx:0,vy:0,fixed:true,running:true,present:true,
    retired:false,state:'run',actState,ctxUsed:30,role:'none',annot:null});window.agentAt=agent;
  gmap.clear();gedges=[];gspawn=[];
  for(const [name,...at] of [['Alpha',300,300,'work'],['Beta',420,300,'work'],['Gamma',300,400,'ask'],
    ['Delta',420,400,'question'],['Epsilon',540,300,'wait']])gmap.set(name,agent(...at));
  const still=document.createElement('style');
  still.textContent='*,*::before,*::after{animation:none!important}'+
    'body>:not(#net):not(:has(#net)){display:none!important}';
  document.head.append(still);
  buildEls();Object.assign(gView,{vx:100,vy:150,k:1});viewUserAdjusted=true;fitPending=false;applyView();
})()"""

# Every moving copy beside the hidden original it stands for, on screen.
COPIES = """new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>{
  const box=el=>{const r=el.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2,r.width]};
  const copies=[...document.querySelectorAll('.ring-layer .work-ring circle,.state-layer:not(.ring-layer) text')]
    .filter(el=>el.checkVisibility()).map(box);
  const originals=[...document.querySelectorAll('#gsvg .state-source')].map(el=>
    ({name:[...gEls.node].find(([,o])=>o.grp.contains(el))[0],at:box(el)}));
  done({copies,originals:Object.fromEntries(originals.map(o=>[o.name,o.at])),
    shownInGraph:[...gEls.node].filter(([,o])=>{const ring=o.grp.querySelector('.motion-ring');
      return ring&&getComputedStyle(ring).visibility==='visible'&&+getComputedStyle(ring).opacity>0}).map(([name])=>name)});
})))"""


@pytest.fixture
def network(demo_page):  # noqa: F811
    client, js, _size, open_page = demo_page
    open_page("demo=1")
    js(SCENE)
    return client, js


def together(js, *names):
    """Each named agent has one copy exactly on its original, and there are no other copies."""
    seen = js(COPIES)
    assert sorted(seen["originals"]) == sorted(names), seen
    assert len(seen["copies"]) == len(names), seen
    for name, at in seen["originals"].items():
        # A mark is text: its width is rounded on its own at each zoom.
        assert any(all(abs(a - b) < most for a, b, most in zip(at, copy, (1, 1, 2)))
                   for copy in seen["copies"]), (name, seen)
    # Enlarged as a layer, a turning ring has soft edges: each one is drawn at its size on screen.
    assert js("""[...document.querySelectorAll('.work-ring')]
        .every(ring=>Math.abs(ring.getBoundingClientRect().width-ring.offsetWidth)<.01)""")
    return seen["originals"]


ALL = ("Alpha", "Beta", "Gamma", "Delta")


def mouse(client, kind, x, y, **more):
    client.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, **more)


def test_copies_follow_a_dragged_graph_and_a_dragged_agent(network):
    client, js = network
    before = together(js, *ALL)
    for (dx, dy), moved in (((60, 50), ALL), ((0, 0), ("Alpha",))):
        x, y, _ = before["Alpha"]
        start = x + dx, y + dy
        mouse(client, "mousePressed", *start, button="left", buttons=1, clickCount=1)
        for step in (15, 40):
            mouse(client, "mouseMoved", start[0] + step, start[1] + step, button="left", buttons=1)
            js("OrreryNetworkCore.paint(gmap,gEls,NSIZE,true)")  # physics, which draws a dragged agent, is stopped
            now = together(js, *ALL)
        mouse(client, "mouseReleased", start[0] + 40, start[1] + 40, button="left", clickCount=1)
        for name in ALL:
            shift = [now[name][i] - before[name][i] for i in (0, 1)]
            assert (min(shift) > 25) if name in moved else (max(map(abs, shift)) < 1), (name, shift)
        before = now


def test_copies_follow_the_wheel_and_a_pinch(network):
    client, js = network
    width = together(js, *ALL)["Alpha"][2]
    for delta, wider in ((-120, True), (-120, True), (120, False), (120, False), (120, False)):
        x, y, _ = together(js, *ALL)["Beta"]
        mouse(client, "mouseWheel", x, y, deltaX=0, deltaY=delta)
        now = together(js, *ALL)["Alpha"][2]
        assert (now > width) is wider
        width = now
    x, y, _ = together(js, *ALL)["Beta"]
    x, y = x - 40, y + 45
    fingers = lambda gap: [dict(x=x - gap, y=y, id=0), dict(x=x + gap, y=y, id=1)]  # noqa: E731
    client.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=fingers(20)[:1])
    client.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=fingers(20))
    for gap in (30, 50):
        client.call("Input.dispatchTouchEvent", type="touchMove", touchPoints=fingers(gap))
        now = together(js, *ALL)["Alpha"][2]
        assert now > width
        width = now
    client.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])


def test_a_copy_leaves_when_the_work_ends_or_the_agent_goes(network):
    _, js = network
    together(js, *ALL)
    js("gmap.get('Alpha').actState='wait';netPatchNode('Alpha')")
    together(js, "Beta", "Gamma", "Delta")
    js("gmap.get('Epsilon').actState='work';netPatchNode('Epsilon')")
    together(js, "Beta", "Gamma", "Delta", "Epsilon")
    js("gmap.get('Gamma').actState='wait';netRebuildNode('Gamma')")
    together(js, "Beta", "Delta", "Epsilon")
    js("gmap.delete('Beta');gmap.delete('Delta');buildEls()")
    together(js, "Epsilon")
    js("gmap.clear();buildEls()")
    together(js)
    js("gmap.set('Alpha',agentAt(300,300,'work'));buildEls()")
    together(js, "Alpha")


def test_a_ring_fades_in_and_out_with_the_work_as_before(network):
    """Work that begins or ends on an agent already drawn, with the page's own fade of 0.15 s."""
    _, js = network
    js("gmap.delete('Alpha');gmap.delete('Beta');buildEls()")
    for state, copies, end in (("work", [0], 0.9), ("wait", [], 0), ("work", [0], 0.9), ("ask", [], 0)):
        seen = js("""new Promise(done=>{
          const all=css=>[...document.querySelectorAll(css)],strength=el=>+getComputedStyle(el).opacity;
          const own=gEls.node.get('Epsilon').grp.querySelector('.motion-ring');
          const look=()=>[getComputedStyle(own).visibility,strength(own),all('.ring-layer circle').map(strength)];
          gmap.get('Epsilon').actState='STATE';netPatchNode('Epsilon');
          queueMicrotask(async()=>{
            const start=look(),fades=all('.motion-ring,.ring-layer circle').flatMap(el=>el.getAnimations());
            await Promise.all([new Promise(later=>setTimeout(later,200)),...fades.map(fade=>fade.finished)]);
            done([start,look()]);
          })})""".replace("STATE", state))
        shown = "hidden" if copies else "visible"
        assert seen == [[shown, 0.9, copies], [shown, end, [end] * len(copies)]], state


@pytest.mark.parametrize("time_travel", [False, True])
def test_a_replay_keeps_the_rings_in_the_graph(network, time_travel):
    _, js = network
    js(f"localStorage.setItem('agentdash.tt','{int(time_travel)}')")
    js("""(()=>{_rbPlay=()=>{};const now=Date.now()/1000;
      window.fetch=async()=>({ok:true,json:async()=>({ok:true,since_ts:now-60,now_ts:now,
        events:[{ts:now-30,kind:'mail_sent',agent:'Alpha',sender:'Alpha',recipient:'Beta'}],
        initial_state:{ts:now-60,alive_agents:['Alpha','Beta','Gamma']}})})})()""")
    js("startReplay(['Alpha','Beta'])")
    assert js("document.body.classList.contains('replay-on')")
    seen = js(COPIES)
    assert not seen["copies"], seen
    if not time_travel:
        assert seen["shownInGraph"] == ["Alpha", "Beta"], seen
    js("stopReplay()")
    together(js, *ALL)
