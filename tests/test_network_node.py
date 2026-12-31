"""Shared glyph DOM matches the legacy renderer for all observable states."""
import json
import os
import shutil
import subprocess
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
HARNESS="\nclass El {\n constructor(tag){this.tag=tag;this.attrs={};this.children=[];this.textContent='';this.classList={add:x=>this.attrs.class+=' '+x};}\n setAttribute(k,v){this.attrs[k]=String(v);}\n appendChild(x){this.children.push(x);return x;}\n insertBefore(x,before){this.children.splice(this.children.indexOf(before),0,x);}\n querySelectorAll(){return [];}\n addEventListener(){}\n}\nglobal.document={createElementNS:(ns,tag)=>new El(tag)};\nglobal.window={};Date.now=()=>0;\nconst cases=[\n {state:'run',running:true,role:'parent',actState:'work',ctxUsed:40,model:'codex'},\n {state:'run',running:true,role:'child',actState:'wait',ctxUsed:90,model:'claude'},\n {state:'run',running:true,role:'both',actState:'ask',provider:'google'},\n {state:'run',running:true,role:'none',actState:'question'},\n {state:'finished',role:'none'}, {state:'gone',role:'child'},\n {retired:true,role:'parent'}, {state:'unknown',role:'none'}, {state:'run',running:true,role:'none',requested_name:'Requested'}];\nfunction snapshot(e){return {tag:e.tag,attrs:e.attrs,text:e.textContent,children:e.children.map(snapshot)};}\n"
LOCAL_MAKERS_JS = (ROOT / 'dashboard/local_model_makers.js').read_text()


def test_shared_network_medallion_keeps_legacy_shape():
    node=shutil.which('node')
    if not node:pytest.skip('node is unavailable')
    script=HARNESS+LOCAL_MAKERS_JS+(ROOT/'dashboard/network_node.js').read_text()+"process.stdout.write(JSON.stringify(cases.map(g=>snapshot(window.OrreryNetworkNode.render('Alpha',g,{avatar:()=>null})))));"
    result=subprocess.run([node,'-e',script],capture_output=True,text=True,check=True,timeout=10)
    assert json.loads(result.stdout)==json.loads((ROOT/'tests/fixtures/network_node_legacy.json').read_text())
    html=(ROOT/'dashboard/index.html').read_text()
    assert 'window.OrreryNetworkNode.render(name,g,' in html


def test_network_badges_keep_chatgpt_mcp_distinct_from_generic_mcp_and_dot():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    js = (HARNESS + LOCAL_MAKERS_JS + (ROOT / "dashboard/network_node.js").read_text()
          + "\nglobal.ResizeObserver = class { observe() {} };\n"
          + (ROOT / "dashboard/mobile/network_view.js").read_text()) + """
const api=window.OrreryNetworkNode;
const rows=[
 {node_kind:'external_mcp',provider:'openai',program:'orrery-daemon',model:'deterministic'},
 {node_kind:'external_mcp',program:'orrery-daemon',model:'gpt-fixture'},
 {nodeKind:'external_mcp',program:'codex-cli',model:'deterministic'},
 {node_kind:'external_mcp',provider:'unknown'},
 {provider:'openai',program:'codex-cli'},
 {provider:'dot',program:'orrery-dot'},
];
const badges=rows.map(row=>{
 const key=api.providerKeyFor(row);
 const badge=key&&api.providerBadge(key,0,0);
 return badge?badge.children.find(child=>child.tag==='image').attrs.href:null;
});

// Use the actual Phone adapter, without a browser, network or graph physics.
const append=El.prototype.appendChild;
El.prototype.appendChild=function(el){el.parentNode=this;return append.call(this,el);};
El.prototype.prepend=function(el){this.children.unshift(el);};
El.prototype.remove=function(){const p=this.parentNode;p?.children.splice(p.children.indexOf(this),1);};
El.prototype.addEventListener=function(type,cb){(this.listeners||={})[type]=cb;};
El.prototype.querySelector=function(sel){return this.children.find(el=>el.attrs.class===sel.slice(1))||null;};
El.prototype.getAttribute=function(key){return this.attrs[key]??null;};
El.prototype.removeAttribute=function(key){delete this.attrs[key];};
Object.defineProperty(El.prototype,'dataset',{get(){return this._dataset||={};}});
// The shared stand-in can only add a class. The adapter also asks whether a node has one.
Object.defineProperty(El.prototype,'classList',{get(){return this._classList;},set(list){
 this._classList={...list,contains:name=>(this.attrs.class||'').split(' ').includes(name)};
}});
Object.defineProperty(El.prototype,'style',{get(){
 return this._style||={setProperty(){},removeProperty(key){delete this[key];}};
}});
global.location={href:'http://fixture.invalid/'};
const view=Object.create(window.OrreryMobileNetwork.prototype);
Object.assign(view,{mode:'all',selected:'',mailGroups:new Map(),paintDecodeRing(){}});
const identity={name:'ChatGPTExample',state:'gone',running:false,
 mail_instance_id:'12345678000000000000000000000000',mail_agent_id:17};
const phoneRows=[...rows,{provider:'muse'},{node_kind:'external_mcp'},
 {node_kind:'external_mcp',provider:'OpenAI'},
 {...rows[0],isRemote:true,machineSlug:'fixture-peer'}];
const phone=phoneRows.map((row,i)=>{
 const g=view.metadata({...identity,...row,node_kind:row.node_kind??row.nodeKind});
 const el=view.renderNode(identity.name,g),img=el.querySelector('.pimg'),attrs=img.attrs;
 const reader=el.__orreryMailNode,hadPlaceholder=img.style.visibility==='hidden';
 img.listeners.load();
 const result={center:attrs.href,geometry:[attrs.x,attrs.y,attrs.width,attrs.height,attrs.preserveAspectRatio],
  gone:el.attrs.class.split(' ').includes('gone'),loaded:hadPlaceholder&&img.style.visibility===undefined,
  branded:el.attrs.class.split(' ').includes('is-chatgpt-mcp'),hasBadge:!!el.children.find(child=>(child.attrs.class||'').split(' ').includes('provider-badge')),
  mail:reader?[reader.node_kind,reader.mail_instance_id,reader.mail_agent_id,reader.isRemote]:null};
 if(i===0){
  img.listeners.error();
  result.fallback=!el.querySelector('.pimg')&&el.querySelector('.portrait-initials')?.textContent==='Ch';
 }
 return result;
});
const direct=row=>api.render(identity.name,{...identity,...row},{avatar:()=>null}).querySelector('.pimg')?.attrs.href||null;
process.stdout.write(JSON.stringify({badges,phone,
 direct:[direct(rows[0]),direct({node_kind:'terminal',nodeKind:'external_mcp',provider:'openai'})]}));
"""
    result = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=10)
    observed = json.loads(result.stdout)
    assert observed["badges"] == [
        "/assets/openai.svg?v=0", None, None, None, "/assets/openai.svg?v=0", "/assets/dot.svg?v=0",
    ]
    openai, portrait = "/assets/openai.svg?v=0", "/view/portrait?name=ChatGPTExample"
    phone = observed["phone"]
    assert [row["center"] for row in phone] == [openai, *([portrait] * 8), openai]
    assert all(row["gone"] and row["loaded"] for row in phone)
    assert [row["branded"] for row in phone] == [True, *([False] * 8), True]
    assert not phone[0]["hasBadge"] and not phone[-1]["hasBadge"]
    assert all(row["geometry"] == ["-9", "-9", "18", "18", "xMidYMid meet"] for row in (phone[0], phone[-1]))
    assert all(row["geometry"] == ["-13", "-13", "26", "26", "xMidYMid slice"] for row in phone[1:-1])
    ref = ["external_mcp", "12345678000000000000000000000000", 17]
    assert [row["mail"] for row in phone] == [
        ref + [False], ref + [False], ref + [False], ref + [False], None, None, None,
        ref + [False], ref + [False], ref + [True],
    ]
    assert phone[0]["fallback"] is True
    assert observed["direct"] == [openai, None]


def test_open_code_badge_uses_the_provider_for_both_native_harnesses():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / 'dashboard/network_node.js').read_text() + """
const api=window.OrreryNetworkNode;
const rows=[
  {name:'ProbeCurie',provider:'opencode-go',harness:'dsh',model:'deepseek-v4.1-flash'},
  {name:'ProbeNewton',provider:'opencode-go',harness:'hermes',model:'gpt-6-luna'},
];
process.stdout.write(JSON.stringify(rows.map(row=>{
  const provider = api.providerKeyFor(row);
  const logo = api.providerBadge(provider, 0, 0).children.find(el => el.tag === 'image');
  return [provider, logo.attrs.href, logo.attrs['data-provider']];
})));
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [
        ['opencode-go', '/assets/opencode-go-dark.svg?v=0', 'opencode-go'],
        ['opencode-go', '/assets/opencode-go-dark.svg?v=0', 'opencode-go'],
    ]


def test_only_a_real_rename_keeps_the_amber_substitution_mark():
    """A hyphen/space/case difference is the same identity; amber means a rename."""
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / 'dashboard/network_node.js').read_text() + """
const labelClass=requested=>{
  const grp=window.OrreryNetworkNode.render('AaaBbb',{state:'run',running:true,requested_name:requested},{avatar:()=>null});
  return grp.children.find(child=>child.tag==='text').attrs.class||null;
};
process.stdout.write(JSON.stringify({
  hyphen:labelClass('Aaa-Bbb'),
  space:labelClass('aaa bbb'),
  same:labelClass('AaaBbb'),
  real:labelClass('OtherName'),
}));
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == {
        'hyphen': None,
        'space': None,
        'same': None,
        'real': 'nlab-subst',
    }


def test_a_declared_wait_is_written_below_the_name():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / 'dashboard/network_node.js').read_text() + """
const label=(until,overdue,extra)=>{
  const g={state:'run',running:true,actState:'wait',declared_wait:{reason:'Fixture CI run',until,overdue},...extra};
  const texts=window.OrreryNetworkNode.render('Alpha',g,{avatar:()=>null}).children.filter(el=>el.tag==='text');
  return texts.slice(1).map(el=>[el.textContent,+el.attrs.y,el.attrs.style.split('fill:')[1]]);
};
process.stdout.write(JSON.stringify([
  label(52200,false),label(300,true),label(300,true,{mail_status:'unavailable'})]));
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=10,
                            env={**os.environ, 'TZ': 'UTC'})
    assert json.loads(result.stdout) == [
        [['WAIT UNTIL 14:30', 43, 'var(--ink-dim)']],
        [['WAIT OVERDUE 00:05', 43, 'var(--alert)']],
        [['MAIL UNAVAILABLE', 43, 'var(--ink-dim)']],
    ]
