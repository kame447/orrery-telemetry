"""Real touch input on the phone dashboard."""
import os
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401


def page(phone):
    client, js, wait, state = phone
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open && !history.state?.orreryEntry")
    data = state['snapshot']
    data['agents'][0]['act_state'] = 'ask'
    data['timeline']['mail'] = [
        dict(key=f'{i:032x}', source='SampleAgent', target='Peer', kind='to', event_at=time.time()-60*i)
        for i in range(32)]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    # The closed list is not drawn, so wait for another part of the new roster.
    wait("document.querySelector('#attention-count b').textContent === '1'")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("""window.main=document.querySelector('#mobile-main');
          window.tabs=document.querySelector('#home-tabs');
          window.panel=document.querySelector('#orbit-controls');
          window.center=selector=>{
            const r=document.querySelector(selector).getBoundingClientRect();
            return {id:1,x:r.x+r.width/2,y:r.y+r.height/2};
          };
          window.settled=view=>main.dataset.mobileView===view &&
            document.querySelector(view==='graph'?'#home-orbit':'#home-activity').ariaPressed==='true' &&
            !main.classList.contains('view-sliding')""")

    def touch(kind, y=0, *, x=180, at=None):
        if kind == 'Tap':
            wait(f"document.querySelector('{y}').offsetWidth>0")
            client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[js(f"center('{y}')")])
            kind = 'End'
        client.call('Input.dispatchTouchEvent', type='touch'+kind,
                    **({} if at is None else {'timestamp': at}),
                    touchPoints=[] if kind in ('End', 'Cancel') else [dict(id=1, x=x, y=y)])
    return touch


def test_activity_tab_and_scroll(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    height = js("document.querySelector('#net').offsetHeight")
    y = js("center('#home-tabs').y")
    touch('Tap', '#home-activity')
    wait("settled('activity')")
    assert js("document.querySelectorAll('.activity-mail').length") == 32
    assert js("document.querySelector('.attention-row').offsetHeight>0")
    touch('Start', 610)
    touch('Move', 510)
    touch('Move', 365)
    touch('End')
    wait("document.querySelector('#activity').scrollTop>0 && settled('activity')")
    js("history.back()")
    wait("settled('graph')")
    assert js("center('#home-tabs').y") == y
    # The dock stays put. An upward swipe on it opens Orbit controls.
    js("tabs.addEventListener('pointermove', e=>window.deliveredY=e.clientY)")
    touch('Start', y)
    for distance in (25, 85, 180, 310, 380):
        touch('Move', y-distance)
        wait(f"Math.abs(window.deliveredY-{y-distance})<1")
        assert js("center('#home-tabs').y") == y
        assert js("document.querySelector('#net').offsetHeight") == height
    touch('End')
    wait("!panel.hidden && settled('graph') && !panel.getAnimations().length")


def test_graph_pan_and_pinch_do_not_pull_the_bar(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    js("window.box=()=>document.querySelector('#gsvg').viewBox.baseVal")
    touch('Start', 255)
    touch('Move', 215)
    origin = js('box().y')
    touch('Move', 280)
    touch('End')
    wait(f"box().y!=={origin}")
    width = js('box().width')
    for event, x in [('touchStart', 65), ('touchMove', 105), ('touchMove', 135)]:
        client.call('Input.dispatchTouchEvent', type=event, touchPoints=[
            dict(id=1, x=195-x, y=285), dict(id=2, x=195+x, y=285)])
    touch('End')
    wait(f"box().width<{width} && settled('graph')")


def test_flick_reverse_and_tap(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    y = js("center('#home-tabs').y")
    touch('Start', y)
    touch('Move', y-21)
    touch('End')
    wait("settled('graph') && panel.hidden")
    start = time.time()
    touch('Start', y, at=start)
    touch('Move', y-40, at=start+.02)
    touch('Move', y-120, at=start+.05)
    touch('End', at=start+.2)
    wait("!panel.hidden && !panel.getAnimations().length")
    y = js("center('#orbit-controls .home-handle').y")
    touch('Start', y)
    touch('Move', y+300)
    touch('Move', y+120)
    touch('Move', y+12)
    touch('End')
    assert js("!panel.hidden")
    touch('Tap', '#orbit-controls .home-handle')
    wait("panel.hidden && settled('graph')")
    y = js("center('#home-tabs').y")
    touch('Start', y)
    touch('Move', y-550)
    touch('End')
    wait("!panel.hidden && !panel.getAnimations().length")
    y = js("center('#orbit-controls .home-handle').y")
    touch('Start', y)
    touch('Move', y+150)
    touch('Move', y+340)
    touch('End')
    wait("panel.hidden && settled('graph')")


def test_slow_pull_and_short_flick(phone):
    _, js, wait, _ = phone
    touch = page(phone)
    start = time.time()
    y = js("center('#home-tabs').y")
    touch('Start', y, at=start)
    touch('Move', y-60, at=start+.3)
    touch('Move', y-120, at=start+.6)
    touch('End', at=start+.9)
    wait("!panel.hidden && !panel.getAnimations().length")
    y = js("center('#orbit-controls .home-handle').y")
    start = time.time()
    touch('Start', y, at=start)
    touch('Move', y+55, at=start+.04)
    touch('End', at=start+.05)
    wait("panel.hidden && settled('graph')")


@pytest.mark.parametrize('interrupt', ['lost', 'blur', 'released'])
def test_interrupted_drag_resumes_updates(phone, interrupt):
    _, js, wait, state = phone
    touch = page(phone)
    js("tabs.addEventListener('gotpointercapture',e=>{window.owner=e.target;window.captured=e.pointerId})")
    y = js("center('#home-tabs').y")
    touch('Start', y)
    touch('Move', y-100)
    wait("window.captured && owner.hasPointerCapture(captured)")
    assert js("document.querySelector('#attention-count b').textContent") == '1'
    if interrupt == 'lost':
        js("owner.releasePointerCapture(captured)")
        touch('Move', y-210)
    elif interrupt == 'released':
        js("owner.dispatchEvent(new PointerEvent('pointermove',{pointerId:captured,buttons:0,bubbles:true}))")
    else:
        js("window.dispatchEvent(new Event('blur'))")
    touch('Cancel')
    state['snapshot']['agents'][0]['act_state'] = 'work'
    js("OrreryMobileAgents.refresh()")
    wait("settled('graph') && panel.hidden && !owner.hasPointerCapture(captured) && "
         "document.querySelector('#attention-count b').textContent==='0'")


def test_button_wobble_and_tablet_filters(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    point = js("center('#home-activity')")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchMove', touchPoints=[dict(point,y=point['y']+7)])
    touch('End')
    wait("settled('activity')")
    touch('Tap', '#home-orbit')
    wait("settled('graph')")
    client.call('Emulation.setDeviceMetricsOverride', width=820, height=1180, deviceScaleFactor=2, mobile=True)
    wait("!!document.querySelector('.sidebar-head .activity-head')")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    point = js("center('.sidebar-head [data-kind=mail]')")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    touch('End')
    wait("document.querySelector('[data-kind=mail]').getAttribute('aria-pressed')==='true'")


def test_activity_to_workspace_leaves_no_back_layer(phone):
    _, js, wait, state = phone
    state['workspace'] = True
    touch = page(phone)
    touch('Tap', '#home-activity')
    wait("settled('activity') && history.state?.orreryLayer===1")
    touch('Tap', '#home-more')
    wait("!document.querySelector('#home-menu').getAnimations().length")
    touch('Tap', '[data-home=split]')
    wait("!!document.querySelector('.workspace-roster [data-agent=SampleAgent]')")
    js("""document.querySelector('.workspace-roster [data-agent=SampleAgent]').click();
          document.querySelector('.workspace-picker .workspace-commit').click()""")
    assert js("main.classList.contains('workspace-active') && settled('graph')")
    wait("!history.state?.orreryLayer && !OrreryMobileMenus().length")


def test_fullscreen_after_returning_to_orbit(phone):
    _, js, wait, _ = phone
    page(phone)
    js("document.querySelector('#home-activity').click()")
    wait("settled('activity')")
    js("""const orbit=document.querySelector('#home-orbit');
          orbit.click();orbit.click();document.querySelector('#orbit-adjust').click();
          [...document.querySelectorAll('#orbit-detail button')].find(b=>b.textContent==='Full screen').click()""")
    assert js("document.documentElement.classList.contains('graph-fullscreen') && main.dataset.mobileView==='graph'")


def test_landscape_attention_leaves_room_for_activity(phone):
    client, js, wait, state = phone
    page(phone)
    agents = state['snapshot']['agents']
    agents.extend(dict(agents[0], name=f'Example{i}') for i in range(9))
    js("OrreryMobileAgents.refresh()")
    wait("document.querySelector('#attention-count b').textContent==='10'")
    for width, height in [(844, 390), (740, 360), (640, 320)]:
        client.call('Emulation.setDeviceMetricsOverride', width=width, height=height,
                    deviceScaleFactor=2, mobile=True)
        wait(f"innerHeight==={height}")
        assert js("document.querySelector('#net').offsetHeight>=75")
        controls = js("""['.graph-status','.graph-footer-start','.wt-switch','.graph-toolbar-actions'].map(
          s=>{const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.top,r.right,r.bottom]})""")
        for i, (left, top, right, bottom) in enumerate(controls):
            for x, y, end, base in controls[:i]:
                assert right <= x or end <= left or bottom <= y or base <= top, controls
        js("document.querySelector('#home-activity').click()")
        wait("settled('activity')")
        assert js("""document.querySelector('#activity').clientHeight >=
            document.querySelector('.activity-head').offsetHeight + document.querySelector('.activity-mail').offsetHeight""")
        assert js("document.querySelector('#attention').scrollHeight>document.querySelector('#attention').clientHeight")
        js("history.back()")
        wait("settled('graph')")


def test_keyboard_and_landscape_reduced_motion(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    client.call('Emulation.setDeviceMetricsOverride', width=844, height=390, deviceScaleFactor=2, mobile=True)
    wait("innerHeight===390")
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')])
    js("document.querySelector('#home-activity').focus()")
    for kind in ('keyDown', 'keyUp'):
        client.call('Input.dispatchKeyEvent', type=kind, key=' ', code='Space', windowsVirtualKeyCode=32)
    wait("settled('activity')")
    touch('Tap', '#home-orbit')
    wait("settled('graph')")
    touch('Tap', '#home-orbit')
    wait("!panel.hidden && !panel.getAnimations().length")
    y = js("center('#orbit-controls .home-handle').y")
    touch('Start', y, x=422)
    touch('Move', y+140, x=422)
    assert js("center('#orbit-controls .home-handle').y") == y
    touch('End')
    wait("panel.hidden && document.querySelector('#home-orbit').ariaExpanded==='false'")


def test_activity_back_under_reader(phone):
    _, js, wait, _ = phone
    page(phone)
    js("document.querySelector('#home-activity').click()")
    wait("settled('activity') && history.state?.orreryLayer===1")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-sheet').open && !!history.state?.orreryEntry")
    js("history.back()")
    wait("!document.querySelector('#terminal-sheet').open && settled('activity')")
    js("history.back()")
    wait("settled('graph')")


def test_activity_demo(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _, js, wait, state = phone
    touch = page(phone)
    state['demo'] = dict(version=1, supported=True, on=True, words=['SampleAgent'],
                         identity=dict(users=['SampleAgent'], hosts=['sample-host']))
    js('OrreryMobileDemo.refresh()')
    wait("window.OrreryDemo?.on && document.documentElement.dataset.demoSync==='ready'")
    touch('Tap', '#home-activity')
    wait("settled('activity')")
    assert js("!document.querySelector('.mobile-sidebar').innerText.includes('SampleAgent')")
