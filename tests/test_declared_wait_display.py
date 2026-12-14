"""Local Deck-only wait projection, not a new network endpoint or DB read."""
from email.message import Message
import json
import logging
from types import SimpleNamespace

import pytest

from dashboard import declared_waits as dw, idle_watch as iw, server
from test_dashboard_work_activity import render_card

I = "12345678-1234-1234-1234-1234567890ab"
KEY = I.replace("-", "")
P = "/fixture"
CFG = {"poll": 10, "stale": 30, "wait_policy": "declared"}


def row(agent=7, **changes):
    return dict(name="FixtureAgent", running=True, retired=False, act_state="wait",
                category="agent", mail_linked=True, project_key=P,
                mail_agent_id=agent, mail_instance_id=I,
                observation={"state":"observed"}, session_action_revision="rev1") | changes


def record(agent="7", **changes):
    return dict(agent=agent, revision="rev1", state="wait", deadline=110,
                reason="CI <fixture> & wait", ticket="private-ticket",
                notified=0, project="/private/project") | changes


def body(rows, *, instance=True, ts=100):
    return json.dumps(dict(agents=rows, ts=ts, scope_mode="instance" if instance else "project",
                           mail_instance_id=I if instance else None)).encode()


def test_default_projection_never_exposes_reason_or_ticket():
    display = dw.Display()
    display.publish(KEY, CFG, [record()], 100)
    original = body([row()])
    projected = display.overlay(original, 105)
    assert json.loads(projected)["agents"][0]["declared_wait"] == dict(deadline=110, overdue=False)
    assert b"private-ticket" not in projected and b"CI <fixture>" not in projected
    assert "declared_wait" not in json.loads(original)["agents"][0]


def test_display_reason_requires_explicit_opt_in_and_same_revision():
    display = dw.Display()
    display.publish(KEY, dict(CFG, display_reason=True), [record()], 100)
    result = json.loads(display.overlay(body([row()], ts=105), 115))["agents"][0]["declared_wait"]
    assert result == dict(deadline=110, overdue=True, reason="CI <fixture> & wait")
    display.publish(KEY, CFG, [record()], 110)
    assert "reason" not in json.loads(display.overlay(body([row()], ts=110), 111))["agents"][0]["declared_wait"]


@pytest.mark.parametrize("rows", [
    [row(act_state="work")], [row(act_state=None)], [row(running=False)],
    [row(retired=True)], [row(session_action_revision="rev2")],
    [row(mail_instance_id="b"*32)], [row(mail_agent_id=8)],
    [row(observation={"state":"unknown"})], [row(), row()],
    [row(node_kind="external_mcp")],
])
def test_ambiguous_or_changed_rows_have_no_overlay(rows):
    display = dw.Display()
    display.publish(KEY, dict(CFG, display_reason=True), [record()], 100)
    original = body(rows)
    assert display.overlay(original, 105) == original


@pytest.mark.parametrize("now,ts", [(121,120), (99,98), (105,1), (105,106)])
def test_stale_or_future_observations_have_no_overlay(now, ts):
    display = dw.Display()
    display.publish(KEY, CFG, [record()], 100)
    original = body([row()], ts=ts)
    assert display.overlay(original, now) == original


def test_project_projection_does_not_match_other_project_or_duplicate_name():
    display = dw.Display()
    display.publish(P, dict(CFG, display_reason=True), [record("FixtureAgent")], 100)
    assert "declared_wait" in json.loads(display.overlay(body([row()], instance=False),105))["agents"][0]
    for rows in ([row(project_key="/other")], [row(),row(project_key="/other")]):
        original = body(rows, instance=False)
        assert display.overlay(original, 105) == original
    original = body([row()])
    assert display.overlay(original, 105) == original


def test_monitor_clear_and_close_remove_projection_on_next_observation(tmp_path):
    reg = dw.Registry(tmp_path, instance=True)
    ticket = reg.begin(KEY, "7", "rev1", "CI", 60, 100)
    display = dw.Display()
    monitor = dw.Monitor(reg, lambda *a: None, logging, display=display)
    monitor.tick(KEY, CFG, [row()], 100)
    original = body([row()])
    assert display.overlay(original, 101) != original
    assert reg.close(KEY, "7", ticket)
    monitor.tick(KEY, CFG, [row()], 101)
    assert display.overlay(original, 102) == original
    display.publish(KEY, CFG, [record()], 100)
    display.clear(KEY)
    assert display.overlay(original, 101) == original


@pytest.mark.parametrize("address,host,header,origin,fetch_site,expected", [
    ("127.0.0.1", "127.0.0.1:8770", ["1"], "", "same-origin", True),
    ("::1", "[::1]:8770", ["1"], "", "same-origin", True),
    ("127.0.0.1", "localhost:8770", ["1"], "", "", True),
    ("127.0.0.1", "localhost:8770", [], "", "", False),
    ("127.0.0.1", "localhost:8770", ["1","1"], "", "", False),
    ("192.0.2.1", "localhost:8770", ["1"], "", "", False),
    ("127.0.0.1", "remote.example:8770", ["1"], "", "", False),
    ("127.0.0.1", "localhost:8791", ["1"], "", "", False),
    ("127.0.0.1", "localhost:8770", ["1"], "https://remote.example", "cross-site", False),
])
def test_local_view_admission(monkeypatch, address, host, header, origin, fetch_site, expected):
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    headers = Message()
    headers["Host"] = host
    if origin:
        headers["Origin"] = origin
    if fetch_site:
        headers["Sec-Fetch-Site"] = fetch_site
    for value in header:
        headers[server._DECLARED_WAIT_HEADER] = value
    handler = SimpleNamespace(server=SimpleNamespace(server_port=8770),
                              headers=headers, client_address=(address,1))
    assert server._declared_wait_local_view(handler) is expected


@pytest.mark.parametrize("overdue", [False,True])
def test_real_deck_renderer_displays_escaped_reason(overdue):
    card = render_card(row(declared_wait=dict(deadline=100, overdue=overdue,
                                             reason="<img src=x> & CI")))
    assert ("WAIT OVERDUE" if overdue else "DECLARED WAIT") in card.text
    assert "<img src=x> & CI" in card.text
    assert "src=x" not in card.classes
    assert "private-ticket" not in card.text
    card = render_card(row(act_state="work", declared_wait=dict(deadline=100, overdue=overdue, reason="CI")))
    assert "DECLARED WAIT" not in card.text and "WAIT OVERDUE" not in card.text


def test_explicit_display_policy_in_both_modes(tmp_path):
    path = tmp_path / "idle-watch.json"
    path.write_text(json.dumps({"projects": {P: dict(enabled=True,parent="Parent",
                    wait_policy="declared",display_reason=True)},
                    "instances": {I: dict(enabled=True,wait_policy="declared",display_reason=True)}}))
    assert iw.load_config(path)[P]["display_reason"] is True
    assert iw.load_instance_config(path)[KEY]["display_reason"] is True


def test_real_handler_opt_in_does_not_mutate_shared_roster(monkeypatch):
    from http.server import ThreadingHTTPServer
    import threading
    from urllib.request import Request, urlopen
    original = body([row()], ts=100)
    display = dw.Display()
    display.publish(KEY, dict(CFG, display_reason=True), [record()], 100)
    monkeypatch.setattr(server, "_DECLARED_WAIT_DISPLAY", display)
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_roster_scope", lambda: {})
    monkeypatch.setattr(server, "_roster_response_body", lambda *a, **k: original)
    monkeypatch.setattr(server.Handler, "_display_answer", lambda self,*a,project,**k: project())
    monkeypatch.setattr(server.time, "time", lambda: 105)
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{listener.server_port}/api/agents"
        def get(headers):
            with urlopen(Request(url,headers=headers),timeout=5) as response:
                return response.read()
        assert get({}) == original
        local = get({server._DECLARED_WAIT_HEADER:"1"})
        assert json.loads(local)["agents"][0]["declared_wait"]["reason"] == "CI <fixture> & wait"
        assert b"private-ticket" not in local
        from urllib.error import HTTPError
        with pytest.raises(HTTPError) as denied:
            get({server._DECLARED_WAIT_HEADER:"1","Host":"remote.invalid"})
        assert denied.value.code == 403
        assert b"CI <fixture>" not in denied.value.read()
        assert get({}) == original
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(5)
