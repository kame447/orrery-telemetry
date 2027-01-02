"""Isolated, bounded Reader widget validator and DOM projection (no actual browser)."""
import json
from pathlib import Path
import subprocess


MODULE = Path(__file__).resolve().parents[1] / 'dashboard' / 'mobile' / 'conversation_intelligent_ui.js'


def test_intelligent_ui_json_is_bounded_and_widgets_stay_local():
    script = r"""
const assert=require('node:assert/strict');
require(process.argv[1]);
const api=globalThis.OrreryConversationIntelligentUI;
globalThis.fetch=()=>{throw new Error('external I/O forbidden')};
const chart={version:1,type:'chart',title:'比較',unit:'ms',labels:['A','B'],
    series:[{name:'first',values:[-5,10]},{name:'second',values:[2,8]}]};
const table={version:1,type:'table',title:'表',columns:[{label:'name',kind:'text'},{label:'値',kind:'number'}],
    rows:[['<img src=x>',2],['B',1],['C',2]]};
const slider={version:1,type:'slider',title:'調整',label:'強度',unit:'%',min:-10,max:10,step:2,value:0};
const good=[chart,table,slider].map(x=>api.parse(JSON.stringify(x)));
assert.ok(good.every(x=>x&&Object.isFrozen(x)));
assert.ok(Object.isFrozen(good[0].series[0].values));
const invalid=[
    ['bad JSON','{'],
    ['unknown',JSON.stringify({...chart,html:'<script>'})],
    ['duplicate',JSON.stringify(chart).replace('"version":1','"version":1,"version":1')],
    ['escaped duplicate',JSON.stringify(chart).replace('"version":1','"version":1,"\\u0076ersion":1')],
    ['proto',JSON.stringify(chart).replace('"version":1','"version":1,"__proto__":{}')],
    ['version',JSON.stringify({...chart,version:2})],
    ['type',JSON.stringify({...chart,type:'script'})],
    ['bytes',' '.repeat(16385)],
    ['UTF8 bytes',JSON.stringify({...chart,title:'あ'.repeat(6000)})],
    ['depth','['.repeat(9)+'0'+']'.repeat(9)],
    ['Infinity',JSON.stringify(chart).replace('-5','1e309')],
    ['range',JSON.stringify({...chart,series:[{name:'x',values:[1e10,0]}]})],
    ['mismatch',JSON.stringify({...chart,series:[{name:'x',values:[1]}]})],
    ['labels',JSON.stringify({...chart,labels:Array(25).fill('x'),series:[{name:'x',values:Array(25).fill(1)}]})],
    ['duplicate labels',JSON.stringify({...chart,labels:['A','A']})],
    ['duplicate series',JSON.stringify({...chart,series:[chart.series[0],chart.series[0]]})],
    ['noninteger slider',JSON.stringify({...slider,step:2.5})],
    ['unaligned slider',JSON.stringify({...slider,value:1})],
    ['slider steps',JSON.stringify({...slider,max:3000,step:1})],
    ['table type',JSON.stringify({...table,rows:[['A','1']]})],
    ['table rows',JSON.stringify({...table,rows:Array(41).fill(['a',1])})],
    ['control',JSON.stringify({...chart,title:'a\u0001b'})],
    ['surrogate',JSON.stringify({...chart,title:'\uD800'})]
];
for(const [name,source] of invalid)assert.equal(api.parse(source),null,name);
class Node{
    constructor(tag){this.tagName=tag;this.children=[];this.attrs={};this.dataset={};this.listeners={};this.val='';}
    set textContent(v){this.val=String(v);this.children=[];}
    get textContent(){return this.val+this.children.map(x=>x.textContent).join('');}
    appendChild(n){this.children.push(n);return n;}
    append(...ns){ns.forEach(n=>this.appendChild(n));}
    replaceChildren(...ns){this.children=ns;this.val='';}
    setAttribute(k,v){
        assert.ok(!['href','src','onload','onclick','style'].includes(k),'unsafe attribute');
        this.attrs[k]=String(v);
    }
    set innerHTML(_){throw new Error('HTML sinks forbidden');}
    addEventListener(k,fn){(this.listeners[k]??=[]).push(fn);}
    fire(k){let stopped=0;for(const f of this.listeners[k]||[])f({stopPropagation(){stopped++;}});return stopped;}
}
const tags=new Set(['section','h4','div','label','select','option','output','span','svg','line','rect','table','thead','tr','tbody','th','button','td','input','progress']);
const doc={
    createElement(tag){assert.ok(tags.has(tag),tag);return new Node(tag);},
    createElementNS(ns,tag){assert.equal(ns,'http://www.w3.org/2000/svg');assert.ok(tags.has(tag),tag);return new Node(tag);}
};
function all(n,tag){return [ ...(n.tagName===tag?[n]:[]),...n.children.flatMap(child=>all(child,tag)) ]; }
const [ch,tb,sl]=good.map(spec=>api.render(spec,doc));
assert.ok([ch,tb,sl].every(n=>n&&Object.hasOwn(n.attrs,'data-orrery-intelligent-ui')));
assert.equal(api.render(chart,doc),null); // A forged, unvalidated object is refused.
assert.equal(all(ch,'output')[0].textContent,'first / A: -5 ms');
const selects=all(ch,'select');
selects[0].value='1';selects[0].fire('change');
selects[1].value='1';selects[1].fire('change');
assert.equal(all(ch,'output')[0].textContent,'second / B: 8 ms');
assert.ok(all(ch,'rect').every(r=>Number.isFinite(Number(r.attrs.x))&&Number(r.attrs.width)>=0));
const header=all(tb,'button')[1],tbody=all(tb,'tbody')[0];
header.fire('click');
assert.deepEqual(tbody.children.map(r=>r.children[0].textContent),['B','<img src=x>','C']);
header.fire('click');
assert.deepEqual(tbody.children.map(r=>r.children[0].textContent),['<img src=x>','C','B']);
assert.equal(all(tb,'th')[1].attrs['aria-sort'],'descending');
assert.ok(tb.textContent.includes('<img src=x>'));
const input=all(sl,'input')[0],progress=all(sl,'progress')[0];
input.value='6';input.fire('input');
assert.equal(all(sl,'output')[0].textContent,'6 %');
assert.equal(progress.value,16);
assert.equal(progress.max,20);
assert.equal(sl.fire('click'),1);
console.log(JSON.stringify({valid:good.length,rejected:invalid.length,widgets:3}));
"""
    result = subprocess.run(
        ['node', '-e', script, str(MODULE)],
        capture_output=True, text=True, check=True, timeout=10,
    )
    assert json.loads(result.stdout) == {'valid': 3, 'rejected': 23, 'widgets': 3}


def test_slider_integer_and_exact_key_boundaries():
    cases = json.loads("[{\"name\":\"step_zero_invalid\",\"source\":\"{\\\"version\\\":1,\\\"type\\\":\\\"slider\\\",\\\"title\\\":\\\"Brightness\\\",\\\"label\\\":\\\"Brightness\\\",\\\"unit\\\":\\\"%\\\",\\\"min\\\":0,\\\"max\\\":10,\\\"step\\\":0,\\\"value\\\":0}\",\"expected\":false},{\"name\":\"value_above_max_invalid\",\"source\":\"{\\\"version\\\":1,\\\"type\\\":\\\"slider\\\",\\\"title\\\":\\\"Volume\\\",\\\"label\\\":\\\"Volume\\\",\\\"unit\\\":\\\"\\\",\\\"min\\\":10,\\\"max\\\":20,\\\"step\\\":2,\\\"value\\\":22}\",\"expected\":false},{\"name\":\"unknown_extra_key_invalid\",\"source\":\"{\\\"version\\\":1,\\\"type\\\":\\\"slider\\\",\\\"title\\\":\\\"Speed\\\",\\\"label\\\":\\\"Speed\\\",\\\"unit\\\":\\\"km/h\\\",\\\"min\\\":0,\\\"max\\\":100,\\\"step\\\":5,\\\"value\\\":50,\\\"id\\\":\\\"speed-1\\\"}\",\"expected\":false},{\"name\":\"valid_minimum_range\",\"source\":\"{\\\"version\\\":1,\\\"type\\\":\\\"slider\\\",\\\"title\\\":\\\"A\\\",\\\"label\\\":\\\"B\\\",\\\"unit\\\":\\\"\\\",\\\"min\\\":0,\\\"max\\\":1,\\\"step\\\":1,\\\"value\\\":0}\",\"expected\":true},{\"name\":\"valid_max_1000_steps\",\"source\":\"{\\\"version\\\":1,\\\"type\\\":\\\"slider\\\",\\\"title\\\":\\\"Range\\\",\\\"label\\\":\\\"Range\\\",\\\"unit\\\":\\\"\\\",\\\"min\\\":-500,\\\"max\\\":500,\\\"step\\\":1,\\\"value\\\":500}\",\"expected\":true}]")
    script = r"""
const assert=require('node:assert/strict');
require(process.argv[1]);
const api=globalThis.OrreryConversationIntelligentUI;
for(const c of JSON.parse(process.argv[2])){
    assert.equal(api.parse(c.source)!==null,c.expected,c.name);
}
console.log(JSON.stringify({checked:JSON.parse(process.argv[2]).length}));
"""
    result = subprocess.run(
        ['node', '-e', script, str(MODULE), json.dumps(cases)],
        capture_output=True, text=True, check=True, timeout=10,
    )
    assert json.loads(result.stdout) == {'checked': 5}
