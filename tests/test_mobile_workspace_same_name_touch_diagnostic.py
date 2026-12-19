"""Isolated same-name Workspace touch diagnostic; never open a Workspace card."""
from urllib.parse import urlsplit

from mobile_reader_browser import phone  # noqa: F401


EXPECT_BLOCKED = False


def test_workspace_same_name_mcp_touch_does_not_choose_a_terminal(phone):
    client, js, wait, state = phone
    ordinary = dict(state['snapshot']['agents'][0], name='Peer', act_state='ask')
    external = dict(ordinary, node_kind='external_mcp', running=False, terminal=False,
                    state='gone', act_state=None, mail_instance_id='b' * 32, mail_agent_id=42)
    agents, nodes = state['snapshot']['agents'], state['snapshot']['graph']['nodes']
    edges = state['snapshot']['graph']['edges']
    peer_link = dict(source='SampleAgent', target='Peer', kind='to', count=4)
    edges.append(peer_link)
    agents.extend((ordinary, external))
    nodes.extend((ordinary, external))
    try:
        js("document.dispatchEvent(new Event('visibilitychange'))")
        wait("document.querySelector('#gsvg .node[data-name=Peer]')?.__orreryMailNode?.choices?.length === 2")
        js("document.querySelector('.workspace-home-divider').dispatchEvent(new KeyboardEvent('keydown',{key:'End'}))")
        js("document.querySelector('#terminal-sheet [aria-label=\"Add SampleAgent to the workspace\"]').click()")
        wait("document.querySelector('.workspace-picker').open")
        assert js("document.querySelector('.workspace-roster [data-agent=SampleAgent]').checked")
        js("document.querySelector('[aria-label=\"Select from the graph\"]').click()")
        wait("document.querySelector('#mobile-main').classList.contains('workspace-picking')")
        commit = "document.querySelector('.workspace-toolbar .workspace-commit').textContent"
        assert js(commit) == 'Open 1'
        assert js("document.querySelector('#graph-reader-status').hidden")
        client.call('Emulation.setTouchEmulationEnabled', enabled=True, maxTouchPoints=1)
        point = js("""(() => {
          const selector = '#gsvg .node[data-name=Peer]';
          const node = document.querySelector(selector);
          const choices = node?.__orreryMailNode?.choices;
          const hit = node?.querySelector('.mobile-node-hit');
          if (!hit || choices?.length !== 2 ||
              !choices.some(row => row.node_kind === 'external_mcp' && row.mail_agent_id === 42) ||
              !choices.some(row => row.node_kind !== 'external_mcp')) return null;
          const rect = hit.getBoundingClientRect();
          const x = (rect.left + rect.right) / 2, y = (rect.top + rect.bottom) / 2;
          if (document.elementFromPoint(x, y)?.closest(selector) !== node) return null;
          const trace = window.workspaceMcpTouch = {down:null, up:null};
          const events = window.workspaceMcpTouchEvents = new AbortController();
          const options = {capture:true, once:true, signal:events.signal};
          const svg = node.closest('svg');
          svg.addEventListener('pointerdown', event => {
            if (event.isTrusted && event.pointerType === 'touch' && event.target.closest(selector) === node)
              trace.down = event.pointerId;
          }, options);
          svg.addEventListener('pointerup', event => {
            if (event.isTrusted && event.pointerType === 'touch' && event.pointerId === trace.down)
              trace.up = event.pointerId;
          }, options);
          return {x, y};
        })()""")
        assert point is not None, 'The correct two-choice Peer graph node was not hit-testable'
        gets, posts = len(state['get_calls']), len(state['calls'])
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
        wait("Number.isInteger(window.workspaceMcpTouch?.up)")
        assert js("window.workspaceMcpTouch.down !== null && window.workspaceMcpTouch.down === window.workspaceMcpTouch.up")
        assert js(commit) == ('Open 1' if EXPECT_BLOCKED else 'Open 2')
        notice = js("""(() => {
          const status = document.querySelector('#graph-reader-status');
          return [status.hidden, status.textContent.includes('multiple nodes share a name')];
        })()""")
        assert notice == ([False, True] if EXPECT_BLOCKED else [True, False])
        assert js("document.querySelectorAll('.workspace-reader-frame').length") == 0
        assert not any(urlsplit(url).path == '/reader-pane' for url in state['get_calls'][gets:])
        assert not {call[0] for call in state['calls'][posts:]} & {'preview', 'prepare', 'commit', 'send', 'image', 'file'}
    finally:
        edges.remove(peer_link)
        for row in (external, ordinary):
            agents.remove(row)
            nodes.remove(row)
        try:
            js("window.workspaceMcpTouchEvents?.abort(); delete window.workspaceMcpTouchEvents; delete window.workspaceMcpTouch")
        finally:
            client.call('Emulation.setTouchEmulationEnabled', enabled=False)
