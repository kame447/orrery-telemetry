"""The phone working ring must paint around the node, not the WebKit viewport origin."""
from io import BytesIO
from math import hypot
from pathlib import Path

import pytest
from PIL import Image
from test_mobile_ios_reader import webkit  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / 'dashboard'


def settle(page):
    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')


def assert_ring_pixels(page):
    # A DOM bounding box alone cannot detect the foreignObject compositing bug.
    # Inspect the actual ring-coloured pixels over the entire screenshot.
    hit = page.locator('.mobile-node-hit').bounding_box()
    cx, cy = hit['x'] + hit['width'] / 2, hit['y'] + hit['height'] / 2
    radius = hit['width'] * 22 / 48
    image = Image.open(BytesIO(page.screenshot(scale='css'))).convert('RGB')
    pixels = [(x + .5, y + .5)
              for y in range(image.height) for x in range(image.width)
              if (lambda rgb: rgb[1] > 170 and rgb[0] < 85 and rgb[2] < 85)(image.getpixel((x, y)))]
    near = [p for p in pixels if abs(hypot(p[0] - cx, p[1] - cy) - radius) <= 3]
    assert len(near) >= 8, (cx, cy, radius, len(near), len(pixels))
    assert len(pixels) - len(near) <= 3, (cx, cy, len(pixels) - len(near))
    assert not any(x < 55 and y < 55 for x, y in pixels)


def test_webkit_phone_working_ring_tracks_face_at_402px(webkit):
    context = webkit.new_context(viewport={'width': 402, 'height': 874},
                                 is_mobile=True, has_touch=True, device_scale_factor=1)
    # No external requests; the fixture loads checked-in scripts and styles only.
    context.route('**/*', lambda route: route.abort())
    try:
        page = context.new_page()
        page.set_content('''<meta name="viewport" content="width=device-width,initial-scale=1">
          <body class="mobile"><div id="net"><svg id="gsvg" xmlns="http://www.w3.org/2000/svg"
          viewBox="0 0 402 874"><g id="world"></g></svg></div></body>''')
        for path in ('network_graph.css', 'mobile/mobile.css'):
            page.add_style_tag(path=str(DASH / path))
        page.add_style_tag(content='''
          html,body { margin:0; background:#000; height:100%; }
          .mobile #net { position:relative; display:block; width:402px; height:874px; }
          .mobile #gsvg { position:absolute; inset:0; width:100%; height:100%; }
          /* Unique colour only; don't override transforms, animation, or geometry. */
          .mobile #net .node.act-work .motion-ring { stroke:rgb(0,255,0) !important; }
        ''')
        for path in ('local_model_makers.js', 'network_core.js', 'network_node.js', 'mobile/network_view.js'):
            page.add_script_tag(path=str(DASH / path))
        page.evaluate('''() => {
          window.AGENTSTACK_DEMO = {localPortraitURL: () =>
            'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="26" height="26"%3E%3Crect width="26" height="26" fill="gray"/%3E%3C/svg%3E'};
          const view = window.fixtureView = Object.create(OrreryMobileNetwork.prototype);
          Object.assign(view,{mode:'all',selected:'',mailGroups:new Map(),svg:document.querySelector('#gsvg')});
          window.fixtureAgent = {state:'run',running:true,role:'parent',actState:'work',
            decodeTps:4,ctxUsed:40,ringAgentKey:'fixture:1'};
          const node = view.renderNode('RingFixture', fixtureAgent);
          node.setAttribute('transform','translate(208 320)');
          document.querySelector('#world').append(node);
        }''')
        settle(page)
        # First check pixels, before relying on the actual SVG element shape.
        for world_transform in ('translate(0 0)', 'translate(-54 35) scale(1.25)'):
            page.locator('#world').evaluate('(el,t) => el.setAttribute("transform",t)', world_transform)
            for phase in (0, .25, .5, .75):
                page.evaluate('''async phase => {
                  const ring = document.querySelector('.node .motion-ring');
                  const animation = ring.getAnimations().find(a=>a.animationName==='motion-spin');
                  animation.pause(); await animation.ready;
                  animation.currentTime = phase * animation.effect.getTiming().duration;
                }''', phase)
                settle(page)
                assert_ring_pixels(page)
        assert page.locator('.node > circle.motion-ring').count() == 1
        assert page.locator('.node .spin-slot').count() == 0

        # Updating speed retains the same phase without replacing the SVG arc.
        before, after, same = page.evaluate('''() => {
          const node=document.querySelector('.node'),ring=node.querySelector('.motion-ring');
          const a=ring.getAnimations().find(a=>a.animationName==='motion-spin');
          const before=a.currentTime/a.effect.getTiming().duration;
          fixtureView.paintDecodeRing(node,{...fixtureAgent,decodeTps:256});
          return [before,a.currentTime/a.effect.getTiming().duration,
            ring===node.querySelector('.motion-ring')];
        }''')
        assert same and after == pytest.approx(before, abs=.02)
        assert page.locator('.motion-ring').evaluate(
            'el => getComputedStyle(el).animationDuration') == '0.5s'
        assert_ring_pixels(page)

        # Selecting causes a replacement node; preserve the same agent's phase.
        phase = page.evaluate('''async () => {
          const old=document.querySelector('.node'),prior=fixtureView.captureWorkingRingPhases();
          fixtureView.selected='RingFixture';
          const next=fixtureView.renderNode('RingFixture',{...fixtureAgent,decodeTps:256});
          next.setAttribute('transform',old.getAttribute('transform'));
          old.replaceWith(next);
          fixtureView.syncWorkingRings(prior);
          const a=next.querySelector('.motion-ring').getAnimations().find(a=>a.animationName==='motion-spin');
          a.pause(); await a.ready;
          const duration=a.effect.getTiming().duration;
          return ((a.currentTime%duration)+duration)%duration/duration;
        }''')
        assert min(abs(phase-after), 1-abs(phase-after)) < .2
        assert page.locator('.node.selnode > circle.motion-ring').count() == 1
        settle(page)
        assert_ring_pixels(page)

        page.emulate_media(reduced_motion='reduce')
        settle(page)
        assert page.locator('.motion-ring').evaluate(
            'el => getComputedStyle(el).animationName') == 'none'
        assert_ring_pixels(page)
    finally:
        context.close()
