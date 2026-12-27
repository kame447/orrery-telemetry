"""The desktop NETWORK view keeps a verified ChatGPT MCP node recognisable."""
from test_pc_network_clouds_and_portraits import _chromium_page, _serve_pc_dashboard


def _node(name, **extra):
    node = dict(name=name, running=False, retired=False, present=False, state="gone",
                program="orrery-daemon", model="deterministic", node_kind="external_mcp",
                mail_instance_id="12345678000000000000000000000000", mail_agent_id=80, provider="openai")
    node.update(extra)
    return node


_READ = """(()=>{const g=gEls.node.get('Verified').grp,img=g.querySelector('.pimg'),
  other=gEls.node.get('Unverified').grp;
  return [img.getAttribute('href').includes('openai.svg'), g.classList.contains('is-chatgpt-mcp'),
          g.querySelectorAll('.provider-badge').length, getComputedStyle(g).opacity,
          other.querySelectorAll('.provider-badge').length]})()"""


def test_first_paint_and_state_change_keep_the_central_logo():
    nodes = [_node("Verified"), _node("Unverified", provider="", model="gpt-fixture", mail_agent_id=81)]
    state = {"agents": [dict(category="agent", **n) for n in nodes],
             "graph": dict(nodes=nodes, edges=[], spawn=[], total=len(nodes)),
             "local_portraits": {n["name"] for n in nodes}}
    with _serve_pc_dashboard(state) as origin, _chromium_page(origin + "/?view=net") as (js, wait, _):
        wait("typeof gEls !== 'undefined' && gEls.node?.has('Verified')")
        expected = [True, True, 0, "1", 0]
        assert js(_READ) == expected

        nodes[0].update(retired=True, state="retired")
        js("netTick()")
        wait("gEls.node.get('Verified').grp.classList.contains('retired')")
        assert js(_READ) == expected
