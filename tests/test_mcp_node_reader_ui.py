"""Exercise the actual three dashboard shells with finite Mail Reader responses."""
import contextlib
import json
import os
import threading
import time
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from dashboard.mobile_relay import CSP, SHELL_CSP, static_assets
from test_dashboard_help_map import _WebSocket


DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"
HISTORY_CAP = {"mail_node_history": 1}
STAMP = "2026-12-11T09:31:00Z"
BODY = "Fixture-only message <img src='/unwanted-image'>"
NORMAL = {"name": "FixtureNormal", "agent_id": 1, "program": "claude", "provider": "anthropic",
          "model": "fixture", "task_description": "", "category": "run", "state": "run",
          "running": True, "terminal": True, "ctx_used": None}
MCP = {**NORMAL, "name": "FixtureMCP", "agent_id": 2, "program": "orrery-daemon",
       "running": False, "terminal": False, "category": "gone", "state": "gone",
       "node_kind": "external_mcp", "mail_instance_id": "opaque/a+b", "mail_agent_id": 42}
OTHER = {**MCP, "name": "FixtureOther", "agent_id": 3, "mail_instance_id": "opaque other"}
ROSTER = [NORMAL, MCP, OTHER]
EDGES = [{"source": NORMAL["name"], "target": agent["name"], "kind": "to", "count": 1}
         for agent in (MCP, OTHER)]


def fixture_page(target, older, *, viewer_bcc=False):
    recipient = {"mail_agent_id": 17, "name": "FixtureTo", "kind": "to",
                 "read_ts": STAMP, "ack_ts": None, "notified_ts": None}
    message = {"id": 108, "direction": "outgoing", "sender": {"name": "FixtureSender"},
               "recipients": [recipient, {**recipient, "mail_agent_id": 18, "name": "FixtureCc",
                                          "kind": "cc", "read_ts": None, "ack_ts": STAMP}],
               "created_at": STAMP, "subject": "Fixture subject", "body_md": BODY,
               "ack_required": True, "reply_to": None, "subject_truncated": False, "body_truncated": False}
    if viewer_bcc:
        message["recipients"].append({**recipient, "mail_agent_id": 19, "name": "FixtureViewer", "kind": "bcc"})
    if target == OTHER:
        return {"ok": True, "target": {"mail_instance_id": target["mail_instance_id"], "mail_agent_id": 42},
                "observed_at": STAMP, "messages": [{**message, "subject": "Other subject", "body_md": "Other body"}],
                "next_cursor": None}
    incoming = {**message, "id": 107, "direction": "incoming", "subject": "Inbound subject",
                "body_md": "Fixture reply", "reply_to": 108}
    return {"ok": True, "target": {"mail_instance_id": target["mail_instance_id"], "mail_agent_id": 42},
            "observed_at": STAMP, "messages": [incoming] if older else [message],
            "next_cursor": None if older else "older/+page"}


@contextlib.contextmanager
def serve(mode, capability=True, external_first=None):
    mobile = mode == "mobile"
    assets = static_assets(DASHBOARD)
    for name in ("mail_node_reader.js", "mail_node_reader.css"):
        assets["/" + name] = (DASHBOARD / name, "text/javascript" if name.endswith(".js") else "text/css")
    state = {"calls": [], "code": 200, "older_code": 200, "capability": capability,
             "hold": None, "scope": "fixture-a",
             "retired_viewpoint": False, "poll_errors": {}}
    roster = ROSTER
    edges = EDGES
    if external_first is not None:
        same_name = {**MCP, "name": NORMAL["name"]}
        roster = ([same_name, NORMAL, OTHER] if external_first else [NORMAL, same_name, OTHER])
        edges = EDGES[1:]

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, data, status=200, mime="application/json", page=False):
            data = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            if mobile:
                self.send_header("Content-Security-Policy", SHELL_CSP if page else CSP)
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(data)

        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            path = url.path
            if path.startswith(("/api/", "/view/")):
                state["calls"].append(("GET", path, params))
            caps = HISTORY_CAP if state["capability"] else {}
            if path == "/":
                page = ((DASHBOARD / "mobile/index.html").read_bytes() if mobile
                        else (DASHBOARD / "index.html").read_bytes())
                return self.send(page, mime="text/html", page=True)
            if path == "/api/version":
                return self.send({"runtime_mode": mode, "capabilities": {**caps, "global_dashboard_ui": 1}})
            if mode == "instance" and path in {"/api/agents", "/api/graph"}:
                fault = state["poll_errors"].get(path)
                if fault:
                    status, reason = fault
                    return self.send({"ok": False, "error_code": reason}, status)
                rows = {"agents": roster} if path == "/api/agents" else {"nodes": roster, "edges": [], "spawn": []}
                return self.send({**rows, "mail_instance_id": state["scope"]})
            if path == "/api/agents":
                if mode == "global" and state["retired_viewpoint"]:
                    items = [{**row, "retired_at": STAMP, "task_description": "Retired fixture"} if
                             row["agent_id"] in (NORMAL["agent_id"], MCP["agent_id"]) else row for row in roster]
                    return self.send({"data": {"items": items}, "binding": {"expected_server_instance_id": state["scope"]}})
                return self.send({"data": {"items": roster}, "binding": {"expected_server_instance_id": state["scope"]}}
                                 if mode == "global" else {"agents": roster, "project_key": state["scope"]})
            if path == "/api/graph":
                return self.send({"nodes": roster, "edges": [], "spawn": [], "scope_mode": "project",
                                  "project_key": state["scope"],
                                  "data": {"items": []}})
            if path == "/api/agent-history":
                return self.send({"events": []})
            if path == "/api/runtime-observations":
                return self.send({"items": []})
            if path == "/api/mail-watcher-health":
                return self.send({"data": {"server_ready": True, "signal": {"status": "ok"}}})
            if path == "/api/edge-messages":
                return self.send({"data": {"items": [], "next_cursor": None}})
            if path == "/view/snapshot":
                source = {"status": "available", "observed_at": time.time(), "age_seconds": 0}
                return self.send({"schema": 1, "window": "day", "observed_at": time.time(), "capabilities": caps,
                                  "sources": dict.fromkeys(("agents", "graph", "mail"), source),
                                  "agents": roster, "period": {"seconds": 86400},
                                  "graph": {"nodes": roster, "edges": edges, "spawn": []},
                                  "timeline": {"scope": state["scope"], "mail": [], "states": []}})
            if path == "/view/demo":
                return self.send({"version": 1, "supported": True, "on": False, "words": [], "identity": None})
            if path == "/view/terminal":
                return self.send({"contract": "orrery-mobile-pane-v1", "epoch": "fixture",
                                  "api": 31, "supported": "legacy-managed-pane",
                                  "ack": "tmux-command-accepted", "enabled": True})
            if path == "/view/history":
                return self.send({"enabled": False})
            if path in {"/api/mail/node-history", "/view/mail/node-history"}:
                if mode == "global" and self.headers.get("Authorization") != "Bearer fixture-operator":
                    return self.send({"ok": False}, 403)
                target = next((a for a in (MCP, OTHER) if params.get("mail_instance_id") == [a["mail_instance_id"]]
                               and params.get("mail_agent_id") == [str(a["mail_agent_id"])]), None)
                if target == MCP and state["hold"]:
                    state["hold"].wait(5)
                if "cursor" in params and state["older_code"] != 200:
                    return self.send({"ok": False}, state["older_code"])
                if state["code"] != 200 or target is None:
                    return self.send({"ok": False}, state["code"] if target else 404)
                return self.send(fixture_page(target, params.get("cursor") == ["older/+page"], viewer_bcc=mode == "global"))
            if mobile:
                if path in assets:
                    asset, mime = assets[path]
                    return self.send(asset.read_bytes(), mime=mime)
                return self.send({}, 404)
            return super().do_GET()

        def do_POST(self):
            path = urlsplit(self.path).path
            state["calls"].append(("POST", path, {}))
            target = {"choice": "fixture-choice", "name": NORMAL["name"], "pane_label": "Pane",
                      "revision": "fixture-revision"}
            result = {"contract": "orrery-mobile-pane-v1", "epoch": "fixture"}
            if path == "/view/terminal/targets":
                return self.send({**result, "targets": [target]})
            if path == "/view/terminal/preview":
                return self.send({**result, "target": target, "text": "Fixture terminal", "max_lines": 50,
                                  "max_bytes": 500, "observed_at": time.time()})
            return self.send({}, 404)

    class FixtureHTTPServer(ThreadingHTTPServer):
        request_queue_size = 32

    http = FixtureHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(DASHBOARD)))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{http.server_port}", state
    finally:
        http.shutdown()
        http.server_close()


@contextlib.contextmanager
def page(mode, capability=True, external_first=None):
    endpoint = os.environ.get("ORRERY_TEST_CDP_URL") or os.environ.get("ORRERY_CDP_URL")
    if not endpoint:
        pytest.skip("ORRERY_TEST_CDP_URL is required")
    with serve(mode, capability, external_first) as (origin, state):
        req = urllib.request.Request(endpoint + "/json/new?about:blank", method="PUT")
        tab = json.load(urllib.request.urlopen(req, timeout=5))
        browser = _WebSocket(tab["webSocketDebuggerUrl"])
        browser.socket.settimeout(10)

        def js(source):
            result = browser.call("Runtime.evaluate", expression=source, returnByValue=True,
                                  awaitPromise=True, userGesture=True)
            assert not result.get("exceptionDetails"), result
            return result["result"].get("value")

        def wait(source):
            limit = time.monotonic() + 8
            while time.monotonic() < limit:
                if js(source):
                    return
                time.sleep(.025)
            pytest.fail(source + ": " + js("document.body.innerText.slice(-1500)"))

        def open_node(name):
            if mode == "global":
                js(f"[...document.querySelectorAll('.global-agent')].find(e=>e.querySelector('h2').textContent==={name!r}).click()")
                return
            selector = (f"document.querySelector('#gsvg .node[data-name={name}]')" if mode == "mobile"
                        else f"gEls.node.get({name!r})?.grp")
            wait(f"Boolean({selector})" if mode == "mobile" else
                 f"Boolean(document.querySelector('#gsvg .node')&&{selector})")
            if mode == "mobile":
                js(f"{selector}.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}}))")
                if not js("Boolean(document.querySelector('#mail-node-reader[open],#terminal-sheet[open]'))"):
                    js(f"{selector}.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}}))")
            elif name == NORMAL["name"]:
                js(f"{selector}.dispatchEvent(new PointerEvent('pointerdown',{{bubbles:true}}));"
                   "window.dispatchEvent(new PointerEvent('pointerup'))")
            else:
                js(f"{selector}.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}}))")

        try:
            browser.call("Page.enable")
            browser.call("Network.enable")
            browser.call("Emulation.setFocusEmulationEnabled", enabled=True)
            width, height = (360, 760) if mode == "mobile" else (1220, 880)
            browser.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                         deviceScaleFactor=1, mobile=mode == "mobile")
            if mode == "global":
                browser.call("Page.addScriptToEvaluateOnNewDocument",
                             source="const originalInterval=setInterval;window.setInterval=(run,delay,...args)=>{"
                                    "if(delay===15000)window.fixtureRosterPoll=run;"
                                    "return originalInterval(run,delay,...args);};")
            browser.call("Page.navigate", url=origin + "/")
            if mode == "global":
                wait("Boolean(document.querySelector('[name=capability]'))")
                js("document.querySelector('[name=capability]').value='fixture-operator';"
                   "document.querySelector('.global-form').requestSubmit()")
                wait("Boolean(document.querySelector('.global-agent'))")
                js("const viewpoint=document.querySelector('[aria-label=\"Mail viewpoint\"]');"
                   "viewpoint.value='1';viewpoint.dispatchEvent(new Event('change'))")
            elif mode == "mobile":
                wait("Boolean(window.OrreryMobileTerminal?.available())")
            yield browser, js, wait, open_node, state
        finally:
            browser.close()
            with contextlib.suppress(OSError):
                urllib.request.urlopen(endpoint + "/json/close/" + tab["id"], timeout=5)


def close_reader(js):
    js("document.querySelector('#mail-node-reader .mail-node-header button').click()")


@pytest.mark.parametrize("mode", ["legacy", "mobile"])
def test_mcp_node_opens_read_only_mail_and_ordinary_nodes_keep_their_ui(mode):
    with page(mode) as (_, js, wait, open_node, state):
        open_node(NORMAL["name"])
        regular = {"legacy": "#term.on", "mobile": "#terminal-sheet[open]", "global": "#edrawer.on"}[mode]
        wait(f"Boolean(document.querySelector({regular!r}))")
        if mode == "legacy":
            js("closeTerm()")
        elif mode == "mobile":
            wait("document.querySelector('#terminal-sheet').textContent.includes('Fixture terminal')")
            js("OrreryMobileTerminal.close()")
            wait("!document.querySelector('#terminal-sheet[open]')")
        else:
            js("document.querySelector('#edrawer .ed-close').click()")
        start = len(state["calls"])

        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-body')?.textContent.includes('Fixture-only')")
        assert js("document.querySelector('.mail-node-body').textContent") == BODY
        assert not js("document.querySelector('.mail-node-body img')!==null")
        recipient_labels = ["To FixtureTo", "Cc FixtureCc"]
        recipient_records = [["No record", STAMP, "No record"], ["No record", "No record", STAMP]]
        if mode == "global":
            recipient_labels.append("Bcc FixtureViewer")
            recipient_records.append(["No record", STAMP, "No record"])
        assert js("Array.from(document.querySelectorAll('.mail-node-recipients strong'),x=>x.textContent)") == recipient_labels
        assert js("Array.from(document.querySelectorAll('.mail-node-recipients li'),row=>"
                  "Array.from(row.querySelectorAll('dd'),dd=>dd.querySelector('time')?.dateTime||dd.textContent))") == recipient_records
        assert js("document.querySelector('.mail-node-card-head time').dateTime") == STAMP
        assert js("document.querySelector('.mail-node-direction').textContent") == "Sent"
        assert js("(()=>{const d=document.querySelector('#mail-node-reader');return d.clientWidth<=innerWidth&&"
                  "d.scrollWidth<=d.clientWidth+1&&!d.querySelector('textarea,input,[role=tab]')})()")
        js("""(()=>{
            const capture=window.fixtureMailCardReuse={
                first:document.querySelector('.mail-node-card'),created:[],responseReady:false,
                createDescriptor:Object.getOwnPropertyDescriptor(document,'createElement'),
                fetchDescriptor:Object.getOwnPropertyDescriptor(window,'fetch')
            };
            const create=document.createElement,fetchOriginal=window.fetch;
            const gate=new Promise(resolve=>{capture.release=resolve;});
            document.createElement=function(...args){
                const n=Reflect.apply(create,this,args);
                if(n.tagName==='ARTICLE')capture.created.push(n);
                return n;
            };
            window.fetch=function(...args){
                const response=Reflect.apply(fetchOriginal,this,args),input=args[0];
                const older=typeof input==='string'&&
                    (input.startsWith('/api/mail/node-history?')||input.startsWith('/view/mail/node-history?'))&&
                    new URL(input,location.href).searchParams.has('cursor');
                return older?response.then(r=>{capture.responseReady=true;return gate.then(()=>r);}):response;
            };
        })()""")
        try:
            js("document.querySelector('.mail-node-older').click()")
            wait("window.fixtureMailCardReuse.responseReady===true")
            assert js("""(()=>{const c=window.fixtureMailCardReuse;return {
                same:document.querySelector('.mail-node-card')===c.first,
                added:c.created.filter(n=>n.matches('.mail-node-card')).length,
                cards:document.querySelectorAll('.mail-node-card').length,
                pending:document.querySelector('.mail-node-older').disabled&&
                    document.querySelector('.mail-node-status').textContent.includes('Loading older')
            };})()""") == dict(same=True, added=0, cards=1, pending=True)
            js("window.fixtureMailCardReuse.release()")
            wait("document.querySelectorAll('.mail-node-card').length===2")
            assert js("""(()=>{const c=window.fixtureMailCardReuse;return {
                same:document.querySelector('.mail-node-card')===c.first,
                added:c.created.filter(n=>n.matches('.mail-node-card')).length
            };})()""") == dict(same=True, added=1)
        finally:
            js("""(()=>{
                const c=window.fixtureMailCardReuse;c.release();
                if(c.createDescriptor)Object.defineProperty(document,'createElement',c.createDescriptor);
                else delete document.createElement;
                if(c.fetchDescriptor)Object.defineProperty(window,'fetch',c.fetchDescriptor);
                else delete window.fetch;
                delete window.fixtureMailCardReuse;
            })()""")
        assert js("document.querySelectorAll('.mail-node-direction')[1].textContent") == "Received"
        calls = state["calls"][start:]
        expected = "/view/mail/node-history" if mode == "mobile" else "/api/mail/node-history"
        request = {"mail_instance_id": [MCP["mail_instance_id"]], "mail_agent_id": ["42"]}
        if mode == "global":
            request["view_as_agent_id"] = ["1"]
            assert js("document.querySelector('[aria-label=\"Mail viewpoint\"]').value") == "1"
        assert [(method, params) for method, path, params in calls if path == expected] == [
            ("GET", request), ("GET", {**request, "cursor": ["older/+page"]})]
        assert not any(path.startswith(("/view/terminal", "/view/conversation", "/api/jump"))
                       for _, path, _ in calls), calls
        assert not js(f"Boolean(document.querySelector({regular!r}))")


@pytest.mark.parametrize("mode", ["legacy", "mobile"])
def test_missing_reader_capability_never_falls_back_to_the_terminal(mode):
    with page(mode, capability=False) as (_, js, wait, open_node, state):
        start = len(state["calls"])
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status').textContent==='Mail history unavailable'")
        assert not js("Boolean(document.querySelector('#term.on,#terminal-sheet[open],#edrawer.on'))")
        assert not any(path.endswith("/node-history") or method == "POST"
                       for method, path, _ in state["calls"][start:])


def test_mobile_offline_history_remains_page_local_and_denial_clears_it():
    with page("mobile") as (browser, js, wait, open_node, state):
        open_node(MCP["name"])
        wait("Boolean(document.querySelector('.mail-node-body'))")
        close_reader(js)
        assert js("document.activeElement.dataset.name") == MCP["name"]
        js("window.historyOffline=true;const originalFetch=fetch.bind(window);"
           "window.fetch=(url,...args)=>window.historyOffline&&String(url).startsWith('/view/mail/node-history?')?"
           "Promise.reject(new TypeError('Offline fixture')):originalFetch(url,...args)")
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status').textContent.includes('Offline')")
        assert js("document.querySelector('.mail-node-body').textContent") == BODY
        assert js("document.querySelector('.mail-node-older').disabled")
        assert js("!JSON.stringify([Object.entries(localStorage),Object.entries(sessionStorage)]).includes('Fixture-only')")
        assert js("(async()=>!(await caches.keys()).length&&!(await indexedDB.databases()).length)()")
        assert js("(async()=>!(await navigator.serviceWorker.getRegistrations()).length)()")

        close_reader(js)
        open_node(OTHER["name"])
        wait("document.querySelector('.mail-node-status').textContent.includes('not yet retrieved')")
        assert not js("Boolean(document.querySelector('.mail-node-body'))")

        close_reader(js)
        state["code"] = 403
        js("window.historyOffline=false")
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status').textContent==='Mail history unavailable'")
        close_reader(js)
        js("window.historyOffline=true")
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status').textContent.includes('not yet retrieved')")
        assert not js("Boolean(document.querySelector('.mail-node-body'))")

        close_reader(js)
        state["code"] = 200
        js("window.historyOffline=false")
        open_node(MCP["name"])
        wait("Boolean(document.querySelector('.mail-node-body'))")
        state["code"] = 503
        browser.call("Page.reload", ignoreCache=True)
        wait("Boolean(window.OrreryMobileTerminal?.available())")
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status').textContent==='Mail history unavailable'")
        assert not js("Boolean(document.querySelector('.mail-node-body'))")


def test_a_late_response_cannot_replace_another_mobile_node():
    with page("mobile") as (_, js, wait, open_node, state):
        # Deliberately let this old response arrive even after the reader aborts it.
        js("const f=fetch.bind(window); window.fetch=(url,opts)=>"
           "String(url).includes('mail_instance_id=opaque%2Fa%2Bb')?"
           "f(url,{...opts,signal:undefined}).then(async r=>{const response=await r.json();"
           "window.deliveredOldReader=true;return new Response(JSON.stringify(response));}):f(url,opts)")
        gate = state["hold"] = threading.Event()
        open_node(MCP["name"])
        try:
            close_reader(js)
            open_node(OTHER["name"])
            wait("document.querySelector('.mail-node-body')?.textContent==='Other body'")
        finally:
            gate.set()
        wait("window.deliveredOldReader===true")
        assert js("document.querySelector('.mail-node-body').textContent") == "Other body"


@pytest.mark.parametrize("mode", ["legacy", "mobile"])
@pytest.mark.parametrize("external_first", [True, False])
def test_graph_asks_which_same_name_node_to_open(mode, external_first):
    with page(mode, external_first=external_first) as (_, js, wait, open_node, state):
        start = len(state["calls"])
        open_node(NORMAL["name"])
        wait("document.querySelectorAll('.mail-node-choices button').length===2")
        assert js("Array.from(document.querySelectorAll('.mail-node-choices button'),b=>b.textContent)") == [
            "Agent details", "Mail history · opaque/a+b #42"]
        assert not any(method == "POST" or path.endswith("/node-history")
                       for method, path, _ in state["calls"][start:])

        js("document.querySelectorAll('.mail-node-choices button')[1].click()")
        wait("document.querySelector('.mail-node-body')?.textContent.includes('Fixture-only')")
        assert js("document.querySelector('.mail-node-body').textContent") == BODY
        close_reader(js)

        open_node(NORMAL["name"])
        js("document.querySelector('.mail-node-choices button').click()")
        regular = "#terminal-sheet[open]" if mode == "mobile" else "#term.on"
        wait(f"Boolean(document.querySelector({regular!r}))")
        assert not js("Boolean(document.querySelector('#mail-node-reader[open]'))")


def go_offline(browser, wait):
    browser.call("Network.emulateNetworkConditions", offline=True, latency=0,
                 downloadThroughput=-1, uploadThroughput=-1)
    wait("navigator.onLine===false")


@pytest.mark.parametrize("transition", ["legacy-graph", "mobile"])
def test_a_scope_change_removes_old_bodies_from_panel_and_offline_cache(transition):
    mode = ("legacy" if transition.startswith("legacy") else
            "global" if transition == "viewpoint" else transition)
    with page(mode) as (browser, js, wait, open_node, state):
        open_node(MCP["name"])
        wait("Boolean(document.querySelector('.mail-node-body'))")
        state["scope"] = "fixture-b"
        if transition == "legacy-graph":
            js("netTick()")
        elif transition == "mobile":
            js("OrreryMobileAgents.refresh()")
        elif transition == "global":
            js("fixtureRosterPoll()")
        else:
            js("const selector=document.querySelector('[aria-label=\"Mail viewpoint\"]');"
               "selector.value='3';selector.dispatchEvent(new Event('change'))")
        wait("!document.querySelector('#mail-node-reader[open]')")
        assert not js("document.body.textContent.includes('Fixture-only')")
        go_offline(browser, wait)
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status')?.textContent.includes('not yet retrieved')")
        assert not js("Boolean(document.querySelector('.mail-node-body'))")


@pytest.mark.parametrize("path,poll", [("/api/graph", "netTick()")])
@pytest.mark.parametrize("change", ["denied", "new-instance"])
def test_poll_viewer_change_discards_body_pending_page_and_offline_cache(path, poll, change):
    with page("instance") as (browser, js, wait, open_node, state):
        open_node(MCP["name"])
        wait("Boolean(document.querySelector('.mail-node-body'))")
        js(poll)
        assert js("document.querySelector('.mail-node-body')?.textContent") == BODY
        state["poll_errors"][path] = (503, "busy")
        js(poll)
        assert js("document.querySelector('.mail-node-body')?.textContent") == BODY
        state["poll_errors"].clear()

        held = threading.Event()
        state["hold"] = held
        try:
            js("document.querySelector('.mail-node-older').click()")
            wait("document.querySelector('.mail-node-status')?.textContent.includes('Loading older')")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not any("cursor" in query for _, _, query in state["calls"]):
                time.sleep(.025)
            assert any("cursor" in query for _, _, query in state["calls"])
            if change == "new-instance":
                state["scope"] = "fixture-b"
            else:
                state["poll_errors"][path] = (403, change)
            js(poll)
            assert not js("Boolean(document.querySelector('#mail-node-reader[open], .mail-node-body'))")
        finally:
            held.set()
            state["hold"] = None

        go_offline(browser, wait)
        open_node(MCP["name"])
        wait("document.querySelector('.mail-node-status')?.textContent.includes('not yet retrieved')")
        assert not js("Boolean(document.querySelector('.mail-node-body'))")


@pytest.mark.parametrize("mode", ["mobile"])
def test_cursor_expiry_leaves_already_authorized_pages_available(mode):
    with page(mode) as (browser, js, wait, open_node, state):
        open_node(OTHER["name"])
        wait("document.querySelector('.mail-node-body')?.textContent==='Other body'")
        close_reader(js)
        open_node(MCP["name"])
        wait("Boolean(document.querySelector('.mail-node-body'))")
        state["older_code"] = 410
        js("document.querySelector('.mail-node-older').click()")
        wait("document.querySelector('.mail-node-status').textContent.includes('Older page expired')")
        assert js("document.querySelector('.mail-node-body').textContent") == BODY
        assert js("document.querySelector('.mail-node-older').textContent") == "Refresh Mail history"
        close_reader(js)

        go_offline(browser, wait)
        open_node(OTHER["name"])
        wait("document.querySelector('.mail-node-status').textContent.includes('Offline')")
        assert js("document.querySelector('.mail-node-body').textContent") == "Other body"
