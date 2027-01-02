"""Mobile usage strip and sheet on the real Reader page."""
import time

from mobile_reader_browser import phone


def test_primary_codex_updates_then_recovers(phone):
    from dashboard.mobile_usage import project
    _, js, wait, fixture = phone
    now = int(time.time())
    fixture['usage'] = project({'providers': [dict(provider='codex', status='unavailable',
                                reason='refresh_in_progress')]}, now=now)
    js('location.reload()')
    wait("document.querySelector('.usage-compact')!==null")
    assert js("document.querySelector('.usage-compact b').textContent") == 'Updating'
    # The reader builds the details only while the sheet is visible.
    js("document.getElementById('usage-strip').click()")
    assert js("document.getElementById('usage-sheet').open")
    assert js("document.getElementById('usage-details').textContent.includes('Updating')")
    fixture['usage']['providers'] = [dict(provider='codex', status='available', windows=[
        dict(window_seconds=18000, remaining_percent=79, status='available', observed_at=now)])]
    wait("document.querySelector('.usage-compact b').textContent==='79%'")
    assert js("document.querySelector('#usage-details .is-binding .usage-window-pct').textContent==='79%'")


def test_usage_opens_from_header_and_labels_stale_unavailable_and_reset(phone):
    client, js, wait, fixture = phone
    js('OrreryMobileTerminal.close()')
    wait("!document.getElementById('terminal-sheet').open")
    now = int(time.time())
    fixture['usage'] = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider='claude', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=64, status='available',
                 observed_at=now - 20, resets_at=now + 7200),
            dict(window_seconds=604800, remaining_percent=86, status='available',
                 observed_at=now - 20, resets_at=now + 500_000),
        ]),
        dict(provider='codex', status='available', windows=[
            dict(window_seconds=604800, remaining_percent=18, status='available',
                 observed_at=now - 420, resets_at=now - 15),
        ]),
        dict(provider='opencode-go', status='unavailable', windows=[]),
        dict(provider='dsh', status='available', windows=[], balance_usd='8.40',
             balance_available=True, observed_at=now - 35),
    ])
    js('location.reload()')
    wait("document.querySelectorAll('.usage-compact').length===4&&!document.getElementById('terminal-sheet').open")
    assert js('innerWidth') == 390
    assert js("document.getElementById('usage-strip').getAttribute('aria-label').includes('Stale')")
    assert js("document.getElementById('usage-strip').getAttribute('aria-label').includes('OpenCode Go Unavailable')")
    assert js("Array.from(document.querySelectorAll('.usage-compact')).every(el=>el.offsetTop===document.querySelector('.usage-compact').offsetTop)")
    js("document.getElementById('home-orbit').click();document.getElementById('orbit-usage').click()")
    assert js("document.getElementById('usage-sheet').matches(':modal')")
    sheet = js("document.getElementById('usage-details').innerText")
    for value in ('5h window', '7d window', '64%', '18%', '$8.40', 'Unavailable', 'Resets in', 'Reset passed'):
        assert value in sheet
    js("document.getElementById('usage-close').click()")
    wait("document.activeElement.id==='orbit-usage'")

    js("document.getElementById('usage-strip').click()")
    for event in ('mousePressed', 'mouseReleased'):
        client.call('Input.dispatchMouseEvent', type=event, x=30, y=45, button='left', clickCount=1)
    wait("!document.getElementById('usage-sheet').open&&document.getElementById('usage-strip').getAttribute('aria-expanded')==='false'")

    fixture['usage'] = None
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.getElementById('usage-strip').innerText.includes('Usage unavailable')")
    assert '64%' not in js("document.getElementById('usage-strip').innerText")


def test_phone_provider_cards_and_low_transition(phone):
    _, js, wait, state = phone
    now = int(time.time())
    state['usage'] = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider=p, status='available', windows=[
            dict(window_seconds=18000, remaining_percent=value, status='available',
                 observed_at=now-10, resets_at=now+3600)])
        for p, value in zip(('claude','codex','antigravity','opencode-go'),(60,3,55,80))
    ] + [dict(provider='dsh', status='available', windows=[], balance_usd='8.40',
              balance_available=True, observed_at=now-10)])
    js("""window.q=s=>document.querySelector(s);window.tap=s=>q(s).click();
        window.refresh=()=>document.dispatchEvent(new Event('visibilitychange'));refresh()""")
    wait("q('#orbit-usage .provider-grid').childElementCount===5")
    js("tap('.reader-more')")
    wait("q('.reader-tools .provider-grid')?.childElementCount===5")
    js("q('.reader-tools').hidePopover();OrreryMobileTerminal.close();tap('#home-more')")
    assert js("""(()=>{
        const info=q('#home-menu button[data-home]:nth-of-type(3)');
        return info.dataset.home==='info' && !info.hasAttribute('data-low') &&
          info.querySelector('.provider-grid').childElementCount===5 &&
          info.querySelector('span').textContent==='Usage' &&
          info.querySelector('.provider-grid').textContent===q('#orbit-usage .provider-grid').textContent
    })()""")
    js("tap('#home-shade')")
    state['usage']['providers'][0]['windows'][0]['remaining_percent'] = 15
    js("refresh()")
    wait("!!q('[data-home=info][data-low]')")
    js("tap('#entry-work')")
    wait("!q('#orbit-detail').hidden && !!q('[data-home=info][data-low]')")
    js("tap('#orbit-back');tap('#home-more')")
    wait("q('[data-home=info]').offsetWidth>0 && !q('[data-home=info][data-low]')")
    js("tap('[data-home=info]')")
    wait("q('#usage-sheet').open&&!q('[data-home=info][data-low]')")
    js("tap('#usage-close')")
    wait("document.activeElement===q('#home-more')")
    js("tap('#home-more');refresh()")
    wait("!q('#home-menu').hidden&&!q('[data-home=info][data-low]')")


def test_usage_card_keeps_unavailable_readings_inside_phone_width(phone):
    _, js, wait, fixture = phone
    now = int(time.time())
    fixture['usage'] = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider=provider, status='unavailable', windows=[])
        for provider in ('claude', 'codex', 'opencode-go', 'dsh')
    ])
    js('location.reload()')
    wait("document.querySelectorAll('.usage-compact').length===4")
    assert js("""(() => {
        OrreryMobileTerminal.close();
        document.querySelector('#home-more').click();
        const strip = document.querySelector('[data-home=info]').getBoundingClientRect();
        const entries = Array.from(document.querySelectorAll('[data-home=info] .provider-reading'), el => el.getBoundingClientRect());
        return innerWidth === 390 && document.body.scrollWidth === 390
          && entries.length===4 && entries[0].height>0
          && entries.every(entry => entry.right <= strip.right && entry.bottom <= strip.bottom);
    })()""")
    result = js("""(() => {
        const grid = document.querySelector('[data-home=info] .provider-grid');
        window.OrreryUsage.summary(grid); // Establish the same visible layout before measuring again.
        const readings = () => [...grid.querySelectorAll('b')].map(node => node.textContent);
        const initial = {width:grid.clientWidth, texts:readings(), columns:grid.dataset.columns,
            twoRows:grid.classList.contains('two-rows'), style:grid.style.getPropertyValue('--columns')};
        const prototype = CanvasRenderingContext2D.prototype;
        const descriptor = Object.getOwnPropertyDescriptor(prototype, 'measureText');
        const calls = [];
        try {
            Object.defineProperty(prototype, 'measureText', {...descriptor, value:function(text) {
                calls.push(text);
                return descriptor.value.call(this, text);
            }});
            window.OrreryUsage.summary(grid);
        } finally {
            Object.defineProperty(prototype, 'measureText', descriptor);
        }
        return {calls, visible:initial.width>0, before:initial.texts, after:readings(),
            columnsSame:grid.dataset.columns===initial.columns,
            twoRowsSame:grid.classList.contains('two-rows')===initial.twoRows,
            styleSame:grid.style.getPropertyValue('--columns')===initial.style};
    })()""")
    assert result == dict(calls=['—'], visible=True, before=['—']*4, after=['—']*4,
                          columnsSame=True, twoRowsSame=True, styleSame=True)


def test_usage_shows_no_row_for_a_provider_outside_the_telemetry_set(phone):
    _, js, wait, fixture = phone
    now = int(time.time())
    fixture['usage'] = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider='claude', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=64, status='available',
                 observed_at=now - 20, resets_at=now + 7200),
        ]),
        dict(provider='codex', status='available', windows=[
            dict(window_seconds=604800, remaining_percent=18, status='available',
                 observed_at=now - 20, resets_at=now + 500_000),
        ]),
        dict(provider='opencode-go', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=70, status='available',
                 observed_at=now - 20, resets_at=now + 7200),
        ]),
    ])
    js('location.reload()')
    wait("document.querySelectorAll('.usage-compact').length===3")
    assert js("document.querySelectorAll('.usage-compact').length") == 3
    assert 'Gemini' not in js("document.getElementById('usage-strip').getAttribute('aria-label')")
    js("document.getElementById('usage-strip').click()")
    wait("document.getElementById('usage-sheet').matches(':modal')")
    assert 'Gemini' not in js("document.getElementById('usage-details').innerText")


def test_usage_names_antigravity_when_telemetry_reports_it(phone):
    _, js, wait, fixture = phone
    now = int(time.time())
    fixture['usage'] = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider='antigravity', status='available', windows=[
            dict(window_seconds=18000, remaining_percent=64, status='available',
                 observed_at=now - 20, resets_at=now + 7200),
        ]),
    ])
    js('location.reload()')
    wait("document.querySelectorAll('.usage-compact').length===1")
    label = js("document.getElementById('usage-strip').getAttribute('aria-label')")
    assert 'Antigravity' in label and '64%' in label


def test_usage_identifies_default_and_lab_in_strip_and_sheet(phone):
    _, js, wait, fixture = phone
    now = int(time.time())
    fixture['usage'] = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider=provider, status='available', windows=[
            dict(window_seconds=604800, remaining_percent=percent, status='available',
                 observed_at=now - 20, resets_at=now + 500_000),
        ]) for provider, percent in (('claude', 73), ('codex', 88), ('codex:lab', 27), ('antigravity', 44))
    ] + [dict(provider='dsh', status='available', windows=[], balance_usd='1.98',
              balance_available=True, observed_at=now - 35)])
    js('location.reload()')
    wait("document.querySelector('#usage-readings')?.innerText.includes('88%')")
    assert js("""Array.from(document.querySelectorAll('.usage-compact'), row => [
        row.querySelector('small')?.innerText, row.querySelector('b').innerText
    ])""") == [[None, '73%'], ['Default', '88%'], ['lab', '27%'], [None, '44%'], [None, '$1.98']]
    assert js("""(() => {
        const strip = document.querySelector('#usage-strip').getBoundingClientRect();
        return document.body.scrollWidth === innerWidth && [...document.querySelectorAll('.usage-compact')]
          .every(row => row.getBoundingClientRect().right <= strip.right && row.getBoundingClientRect().bottom <= strip.bottom);
    })()""")
    js("document.getElementById('usage-strip').click()")
    assert js("""Array.from(document.querySelectorAll('.usage-provider'), section => [
        section.querySelector('h3').innerText, section.querySelector('.is-binding .usage-window-pct')?.innerText
    ]).slice(1, 3)""") == [['Codex · Default', '88%'], ['Codex · lab', '27%']]
