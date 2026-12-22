"""Exercise the Network graph representation and the actual netTick consumer."""
from __future__ import annotations

from copy import deepcopy
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
from types import SimpleNamespace

import pytest

from dashboard import global_backend, server
from dashboard.http_operator import Admission
from test_mcp_readonly_contract import instance_roster, isolated_roster  # noqa: F401


ROOT = Path(__file__).resolve().parents[1]
GRAPH = "/api/graph?days=1"
OPT_IN = ("X-Orrery-Network-View", "1")


@pytest.fixture
def http():
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def get(path, *headers, host=None):
            conn = HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            try:
                conn.putrequest("GET", path, skip_host=True)
                conn.putheader("Host", host or f"127.0.0.1:{httpd.server_port}")
                for name, value in headers:
                    conn.putheader(name, value)
                conn.endheaders()
                reply = conn.getresponse()
                return reply.status, reply.headers, reply.read()
            finally:
                conn.close()

        try:
            yield get
        finally:
            httpd.shutdown()
            thread.join(5)


@pytest.fixture
def graph(monkeypatch):
    payload = {
        "nodes": [
            {"name": "Local", "running": True, "sig": 0.8, "rel": "live",
             "work_secs": 10, "annot": {"task": "準備"}},
            {"name": "Remote@peer", "mail_instance_id": "remote", "mail_agent_id": 42},
        ],
        "edges": [{"source": "Local", "target": "Remote@peer", "count": 1, "kind": "to"}],
        "spawn": [{"source": "Local", "target": "Remote@peer"}],
        "shown": 2, "total": 2, "ts": 100,
        "degraded": False, "timestamp_diagnostics": {"invalid_count": 0, "fields": {}},
    }
    builds = []
    clock = [0]
    published = threading.Event()

    class ObservedReuse(server._DisplayReuse):
        def _refresh(self, *args, background=False, **kwargs):
            super()._refresh(*args, background=background, **kwargs)
            if background:
                published.set()

    reuse = ObservedReuse(4.0, clock=lambda: clock[0])

    def compute(days, show_all, spawn_only, topology_only):
        builds.append((days, show_all, spawn_only, topology_only))
        result = deepcopy(payload)
        if spawn_only:
            result.update(nodes=[], edges=[], spawn_only=True)
        elif topology_only:
            result.update(nodes=[], topology_only=True)
        return result

    monkeypatch.setattr(server, "_GRAPH_REUSE", reuse)
    monkeypatch.setattr(server, "_graph_response", compute)
    return SimpleNamespace(payload=payload, builds=builds, clock=clock, published=published, reuse=reuse)


def test_network_representation_is_opt_in_and_shares_the_public_graph(http, graph):
    _, public_headers, public = http(GRAPH)
    code, view_headers, view = http(GRAPH, OPT_IN)
    assert code == 200 and view_headers["ETag"]
    expected = deepcopy(graph.payload)
    del expected["ts"], expected["nodes"][0]["sig"]
    assert json.loads(view) == expected
    assert json.loads(public) == graph.payload
    assert public_headers["Vary"] == view_headers["Vary"] == OPT_IN[0]
    assert public_headers["Cache-Control"] == view_headers["Cache-Control"] == "no-store"

    tag = view_headers["ETag"]
    check = ("If-None-Match", tag)
    for headers in ((check,), (check, (OPT_IN[0], "unknown")), (check, OPT_IN, OPT_IN)):
        code, reply, body = http(GRAPH, *headers)
        assert code == 200 and body == public and reply["ETag"] is None
    assert graph.builds == [(1.0, False, False, False)]

    for validators in ((check,), (("If-None-Match", "*"),),
                       (("If-None-Match", '"different,tag"'), ("If-None-Match", "W/" + tag))):
        code, reply, body = http(GRAPH, OPT_IN, *validators)
        assert code == 304 and body == b""
        assert reply["ETag"] == tag and reply["Vary"] == OPT_IN[0]
        assert reply["Cache-Control"] == "no-store" and reply["Content-Length"] is None
    for invalid in ('"different"', f'{tag}, invalid'):
        code, reply, body = http(GRAPH, OPT_IN, ("If-None-Match", invalid))
        assert code == 200 and reply["ETag"] == tag and body == view

    for flags, expected_flags in (("spawn_only=1&topology_only=1", (True, False)),
                                  ("topology_only=1", (False, True))):
        code, reply, body = http(GRAPH + "&" + flags, OPT_IN, ("If-None-Match", "*"))
        projected = json.loads(body)
        assert code == 200 and reply["ETag"] is None and projected["ts"] == graph.payload["ts"]
        assert (projected.get("spawn_only", False), projected.get("topology_only", False)) == expected_flags


def test_network_graph_freshness_and_degraded_recovery(http, graph):
    _, headers, original = http(GRAPH, OPT_IN)
    tag = headers["ETag"]
    graph.payload["ts"] += 5
    graph.payload["nodes"][0]["sig"] = 0.3
    graph.clock[0] += 5
    assert http(GRAPH, OPT_IN, ("If-None-Match", tag))[0] == 304
    assert graph.published.wait(3)
    assert len(graph.builds) == 2
    assert http(GRAPH, OPT_IN, ("If-None-Match", tag))[0] == 304

    for row, field, value in (
        (graph.payload["nodes"][0], "running", False),
        (graph.payload["nodes"][0], "rel", "1m"),
        (graph.payload["nodes"][0], "work_secs", 12),
        (graph.payload["nodes"][0]["annot"], "task", "更新"),
        (graph.payload["edges"][0], "count", 2),
        (graph.payload["spawn"][0], "source", "NewParent"),
        (graph.payload["nodes"][1], "mail_agent_id", 43),
        (graph.payload["timestamp_diagnostics"], "invalid_count", 1),
    ):
        row[field] = value
        graph.reuse.invalidate()
        code, reply, body = http(GRAPH, OPT_IN, ("If-None-Match", tag))
        assert code == 200 and reply["ETag"] != tag and body != original
        tag, original = reply["ETag"], body
        assert http(GRAPH, OPT_IN, ("If-None-Match", tag))[0] == 304

    graph.published.clear()
    graph.payload.update(nodes=[], edges=[], spawn=[], shown=0, total=0,
                         degraded=True, error="Mail unavailable")
    graph.clock[0] += 5
    # The old visible answer is still in its normal stale-while-refresh window.
    assert http(GRAPH, OPT_IN, ("If-None-Match", tag))[0] == 304
    assert graph.published.wait(3)
    for validator in (tag, "*"):
        code, reply, body = http(GRAPH, OPT_IN, ("If-None-Match", validator))
        assert code == 200 and reply["ETag"] is None
        assert json.loads(body)["error"] == "Mail unavailable"

    del graph.payload["error"]
    graph.payload["degraded"] = False
    graph.reuse.invalidate()
    code, reply, body = http(GRAPH, OPT_IN, ("If-None-Match", tag))
    assert code == 200 and json.loads(body)["nodes"] == []
    assert http(GRAPH, OPT_IN, ("If-None-Match", reply["ETag"]))[0] == 304


def test_network_tags_are_scoped_and_do_not_hide_http_failures(http, graph, monkeypatch):
    _, reply, body = http(GRAPH, OPT_IN)
    validator = ("If-None-Match", reply["ETag"])
    for path in ("/api/graph?days=2", "/api/graph?all=1"):
        code, changed, representation = http(path, OPT_IN, validator)
        assert code == 200 and changed["ETag"] != validator[1] and representation == body

    monkeypatch.setattr(server, "PROJECT_KEY", "/other/project")
    code, changed, representation = http(GRAPH, OPT_IN, validator)
    assert code == 200 and changed["ETag"] != validator[1] and representation == body
    validator = ("If-None-Match", changed["ETag"])
    monkeypatch.setattr(server, "_NETWORK_GRAPH_GENERATION", "restarted")
    code, changed, _ = http(GRAPH, OPT_IN, validator)
    assert code == 200 and changed["ETag"] != validator[1]

    validator = ("If-None-Match", changed["ETag"])
    code, refused, _ = http(GRAPH, OPT_IN, validator, host="foreign.example")
    assert code == 403 and refused["ETag"] is None

    def busy(*_):
        raise server._DisplayBusy()

    monkeypatch.setattr(graph.reuse, "get", busy)
    code, reply, body = http(GRAPH, OPT_IN, validator)
    assert code == 503 and reply["Retry-After"] == "1" and reply["ETag"] is None
    assert json.loads(body) == {"error": "busy", "retry": True}


def test_network_revalidates_the_live_instance_before_using_a_cached_graph(http, graph, instance_roster):
    code, reply, _ = http(GRAPH, OPT_IN)
    assert code == 200 and reply["ETag"]
    validator = ("If-None-Match", reply["ETag"])
    assert http(GRAPH, OPT_IN, validator)[0] == 304
    with sqlite3.connect(instance_roster) as db:
        db.execute("UPDATE mail_instances SET instance_id = 'another-instance'")
    code, reply, body = http(GRAPH, OPT_IN, validator)
    assert code == 503 and reply["ETag"] is None
    assert json.loads(body) == {"error": "mail_instance_scope_unavailable"}
    assert len(graph.builds) == 1


@pytest.mark.parametrize("mode", ["fresh", "global"])
def test_network_header_does_not_change_other_graph_entry_points(http, graph, monkeypatch, mode):
    expected = {"nodes": [{"name": "Visible"}], "edges": [], "spawn": [], "ts": 102}
    if mode == "fresh":
        async def read(path, query):
            assert (path, query) == ("/api/graph", {"days": "1"})
            return expected

        monkeypatch.setattr(server, "FRESH_MODE", True)
        monkeypatch.setattr(server, "_fresh_backend", lambda: SimpleNamespace(read=read))
    else:
        def get(path, query):
            assert (path, query) == ("/api/graph", {"view_as_agent_id": ["1"]})
            return expected

        monkeypatch.setattr(server, "GLOBAL_MODE", True)
        monkeypatch.setattr(Admission, "http", lambda *args: None)
        monkeypatch.setattr(global_backend, "Backend", lambda _: SimpleNamespace(get=get))
    path = GRAPH if mode == "fresh" else "/api/graph?view_as_agent_id=1"
    code, headers, body = http(path, OPT_IN, ("If-None-Match", "*"))
    assert code == 200 and headers["ETag"] is None and json.loads(body) == expected
    assert graph.builds == []


NET_HARNESS = r"""
const assert=require('node:assert/strict');
const window={};
const {mergePeerSnapshot,collectMachines}=require('./dashboard/network_core.js');
window.OrreryNetworkCore={mergePeerSnapshot,collectMachines,paintMailCounts(){}};
let readerClears=0;
const legacyMailReader={clear(){readerClears++}};
const info={innerHTML:'',textContent:''},loading={hidden:false,style:{}};
const document={getElementById:id=>id==='netinfo'?info:loading};
const gmap=new Map(),gEls={node:new Map()};
let gWin='1',gWinLabel='1d',graphStateAt=0,clock=0;
Date.now=()=>++clock;
let gedges=[],gspawn=[],netSignalLost=false,netSuspended=false,netRenderKey='';
let fitPending=false,viewUserAdjusted=false,drag=false,pan=false,simHot=0;
let lastLocalGraphNodes,lastPeerSnap,crew,legend,peerControls,panelUpdates=0;
const LWMUL=1;
const netTicker={settled:false,running:false,stage:'',
 start(){this.running=true},setStage(stage){this.stage=stage},
 settle(){this.stop();this.settled=true},stop(){this.running=false}};
const netDims=()=>({w:800,h:600});
const renderCrew=nodes=>{crew=nodes.map(n=>n.name)};
const syncPeerLegend=()=>{legend=collectMachines(gmap).map(m=>m.id)};
const syncMultiMachineControls=peer=>{peerControls=peer};
const refreshPanelButtons=()=>{panelUpdates++};
const esc=String,netComputeRoles=()=>{},netRebuildNode=()=>{},netPatchNode=()=>{};
const netPairSet=()=>new Set(),netSamePairSet=()=>true,netEdgeOrderStable=()=>true;
const netNodeShapeKey=()=>'',netNodePaintKey=()=>'',fitAnnotPills=()=>{};
const runSim=()=>{},fitView=()=>{},scheduleFit=()=>{};
function buildEls(){
  gEls.node=new Map([...gmap].map(([key,g])=>[key,{machineId:g.machineId}]));
}
const tag=name=>'"'+name+'"';
const local=name=>({nodes:name?[{name}]:[],edges:[],spawn:[],total:name?1:0});
const graphResponse=(status,etag,read,extra={})=>({
  status,ok:status>=200&&status<300,headers:new Map([['ETag',etag],...Object.entries(extra)]),
  json:read||(()=>{throw Error('Unexpected response body read')})
});
const ok=(name,etag)=>graphResponse(200,etag,async()=>local(name));
const scoped=(name,project)=>graphResponse(200,tag(name),async()=>({...local(name),project_key:project}));
const unchanged=etag=>graphResponse(304,etag);
const requestLog=[];
let graphReply,peerReply=null,peerRequests=0;
async function fetch(url,options){
  if(url==='/api/peer-snapshot'){
    peerRequests++;
    if(peerReply instanceof Error)throw peerReply;
    const snapshot=peerReply;
    return {ok:true,json:async()=>snapshot};
  }
  assert.equal(options.cache,'no-store');
  assert.equal(options.headers['X-Orrery-Network-View'],'1');
  requestLog.push({url,validator:options.headers['If-None-Match']});
  return graphReply;
}
function poll(reply,peer=null){graphReply=reply;peerReply=peer;return netTick();}
function names(){return [...gmap.keys()]}
function deferred(){
  let finish,fail;
  const promise=new Promise((resolve,reject)=>{finish=resolve;fail=reject});
  return {promise,finish,fail};
}
"""


@pytest.mark.parametrize("scenario", [
    pytest.param(r"""
const etag=tag('a');
await poll(ok('Alpha',etag));
assert.deepEqual(requestLog[0],{url:'/api/graph?days=1',validator:undefined});
const peer={
  configured:true,
  machines:[{id:'local',name:'Local',slug:'local',isLocal:true},{id:'peer',name:'Peer',slug:'peer'}],
  agents:[{name:'Remote',isLocal:false,machine_id:'peer',qualified_name:'Remote@peer'}],
  messages:[{delivery_state:'delivered',sender_party:{name:'Alpha',isLocal:true},
             recipients:[{name:'Remote',isLocal:false,machine_id:'peer'}]}]
};
const before=graphStateAt;
// A cleared display must be reconstructed from the local JSON on a 304.
gmap.clear();
await poll(unchanged(etag),peer);
assert.equal(requestLog[1].validator,etag);
assert.deepEqual(names(),['Alpha','Remote@peer']);
assert.deepEqual(gedges,[{source:'Alpha',target:'Remote@peer',count:1}]);
assert.deepEqual(crew,['Alpha']);
assert.deepEqual(legend,['local','peer']);
assert.equal(peerControls,peer);
assert.ok(graphStateAt>before);
assert.equal(panelUpdates,2);
assert.ok(netTicker.settled&&loading.hidden);
const withdrawn={...peer,agents:[{...peer.agents[0],shareable:false}]};
await poll(unchanged(etag),withdrawn);
assert.deepEqual(names(),['Alpha']);
assert.deepEqual(gedges,[]);
assert.deepEqual(legend,['local']);
await poll(unchanged(etag),peer);
assert.deepEqual(names(),['Alpha','Remote@peer']);
await poll(unchanged(etag),Error('offline'));
assert.deepEqual(names(),['Alpha']);
assert.deepEqual(legend,[]);
assert.equal(peerControls,null);
assert.equal(peerRequests,5);
""", id="reapply-local-graph-and-fresh-peer-snapshot"),
    pytest.param(r"""
const etag=tag('empty');
await poll(unchanged(etag)); // No reply body was ever accepted.
assert.equal(graphStateAt,0);
await poll(graphResponse(503,null,null,{'Retry-After':'1'}));
assert.match(netTicker.stage,/retrying after 503/);
await poll(ok(null,etag));
assert.equal(requestLog.at(-1).validator,undefined);
await poll(unchanged(etag));
assert.equal(requestLog.at(-1).validator,etag);
assert.match(info.innerHTML,/<b>0<\/b> nodes/);
const before=graphStateAt;
await poll(unchanged(tag('wrong')));
assert.equal(graphStateAt,before);
await poll(ok('Legacy',null));
assert.equal(requestLog.at(-1).validator,undefined);
assert.deepEqual(names(),['Legacy']);
await poll(ok('Live',tag('live')));
assert.equal(requestLog.at(-1).validator,undefined);
await poll(graphResponse(503,null)); // Instance verification failure, no Retry-After.
assert.match(info.textContent,/SIGNAL LOST/);
assert.deepEqual(names(),['Live']);
await poll(ok('Recovered',tag('recovered')));
assert.equal(requestLog.at(-1).validator,undefined);
assert.match(info.innerHTML,/<b>1<\/b> nodes/);
await poll(graphResponse(200,tag('broken'),async()=>{throw SyntaxError('bad JSON')}));
assert.match(info.textContent,/SIGNAL LOST/);
await poll(ok('Recovered',tag('recovered')));
assert.equal(requestLog.at(-1).validator,undefined);
await poll(unchanged(tag('recovered')));
assert.equal(requestLog.at(-1).validator,tag('recovered'));
""", id="recover-after-missing-tags-and-errors"),
    pytest.param(r"""
await poll(ok('Alpha',tag('a')));
const body=deferred(),parsed=deferred(),old304=deferred(),oldError=deferred();
const slowJson=poll(graphResponse(200,tag('stale'),()=>{
  parsed.finish();
  return body.promise;
}));
await parsed.promise;
const slowNotModified=poll(old304.promise);
const slowError=poll(oldError.promise);
gWin='all';
await poll(ok('Beta',tag('b')));
assert.deepEqual(requestLog.at(-1),{url:'/api/graph?all=1',validator:undefined});
const shown=graphStateAt;
body.finish(local('Alpha'));
old304.finish(unchanged(tag('a')));
oldError.fail(Error('old connection dropped'));
await Promise.all([slowJson,slowNotModified,slowError]);
assert.equal(graphStateAt,shown);
assert.deepEqual(names(),['Beta']);
assert.doesNotMatch(info.textContent,/SIGNAL LOST/);

const newer304=deferred(),earlier200=deferred();
const early=poll(earlier200.promise);
const late=poll(newer304.promise);
assert.equal(requestLog.at(-1).validator,tag('b'));
earlier200.finish(ok('Gamma',tag('c')));
await early;
const afterNewBody=graphStateAt;
newer304.finish(unchanged(tag('b')));
await late;
assert.equal(graphStateAt,afterNewBody);
assert.deepEqual(names(),['Gamma']);
await poll(ok('Gamma',tag('c')));
assert.equal(requestLog.at(-1).validator,undefined);

for(const block of ['pause','replay']){
  const reply=deferred(),active=poll(reply.promise),current=graphStateAt;
  if(block==='pause')netSuspended=true;
  else window._replayMode=true;
  reply.finish(ok('ShouldNotRender',tag('unexpected')));
  await active;
  assert.equal(graphStateAt,current);
  assert.deepEqual(names(),['Gamma']);
  netSuspended=false;
  window._replayMode=false;
}
await poll(unchanged(tag('c')));
assert.equal(requestLog.at(-1).validator,tag('c'));
""", id="discard-late-responses-across-and-within-windows"),
    pytest.param(r"""
await poll(scoped('Alpha','/fixture/one'));
await poll(unchanged(tag('Alpha')));
assert.equal(readerClears,0);

const body=deferred(),started=deferred();
const stale=poll(graphResponse(409,null,()=>{
  started.finish();
  return body.promise;
}));
await started.promise;
await poll(scoped('Beta','/fixture/one'));
body.finish({error_code:'ACTOR_RETIRED'});
await stale;
assert.equal(readerClears,0);
assert.deepEqual(names(),['Beta']);
assert.equal(netTick.localGraph.etag,tag('Beta'));

await poll(graphResponse(409,null,async()=>({error_code:'OTHER_CONFLICT'})));
assert.equal(readerClears,0);
await poll(scoped('Gamma','/fixture/two'));
assert.equal(readerClears,1);
await poll(unchanged(tag('Gamma')));
assert.equal(readerClears,1);

await poll(graphResponse(409,null,async()=>({error_code:'ACTOR_RETIRED'})));
assert.equal(readerClears,2);
await poll(graphResponse(401,null));
await poll(graphResponse(403,null));
assert.equal(readerClears,4);
assert.equal(netTick.localGraph,null);
""", id="only-current-reader-revocations-and-scope-changes-clear-history"),
    pytest.param(r"""
await poll(scoped('Alpha','/fixture/one'));
const earlier=deferred();
const denial=poll(earlier.promise);
await poll(Promise.reject(Error('newer connection dropped')));
earlier.finish(graphResponse(403,null));
await denial;
assert.equal(readerClears,1);
assert.deepEqual(names(),['Alpha']);
assert.match(info.textContent,/SIGNAL LOST/);
""", id="same-scope-403-clears-after-newer-network-error"),
    pytest.param(r"""
await poll(scoped('Alpha','/fixture/one'));
const body=deferred(),started=deferred();
const denial=poll(graphResponse(409,null,()=>{
  started.finish();
  return body.promise;
}));
await started.promise;
await poll(Promise.reject(Error('newer connection dropped')));
body.finish({error_code:'ACTOR_RETIRED'});
await denial;
assert.equal(readerClears,1);
assert.deepEqual(names(),['Alpha']);
assert.match(info.textContent,/SIGNAL LOST/);
""", id="same-scope-409-clears-after-newer-network-error"),
    pytest.param(r"""
await poll(scoped('Alpha','/fixture/one'));
const body=deferred(),started=deferred();
const denial=poll(graphResponse(409,null,()=>{
  started.finish();
  return body.promise;
}));
await started.promise;
await poll(scoped('Beta','/fixture/two'));
assert.equal(readerClears,1); // The scope switch cleared the old Reader.
body.finish({error_code:'ACTOR_RETIRED'});
await denial;
assert.equal(readerClears,1); // The denial cannot clear the new scope's Reader.
assert.deepEqual(names(),['Beta']);
assert.equal(netTick.localGraph.etag,tag('Beta'));
""", id="stale-409-keeps-reader-after-authorized-scope-change"),
])
def test_net_tick_consumes_conditional_graph_responses(scenario):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    reader_scope = html[html.index("let legacyMailScope=null;"):html.index("function svgEl(t,attrs)")]
    tick = html[html.index("async function netTick(){"):]
    tick = tick[:tick.index("\n}\n") + 2]
    peer = html[html.index("const PEER_UNCONFIGURED_POLL_MS="):html.index("async function tick(){")]
    script = NET_HARNESS + reader_scope + peer + tick + "\n(async()=>{" + scenario + "})().catch(error=>{console.error(error);process.exit(1)});"
    result = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
