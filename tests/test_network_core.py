"""Shared geometry/force behavior, independent of either page's adapters."""
import json
import math
from pathlib import Path
import subprocess

import pytest

ROOT=Path(__file__).resolve().parents[1]

SVG_DOM="""
class El{
 constructor(t,a={}){this.tag=t;this.attrs=a;this.children=[];this.dataset={};}
 setAttribute(k,v){this.attrs[k]=String(v);}
 appendChild(e){if(e.parent)e.parent.children=e.parent.children.filter(x=>x!==e);this.children.push(e);e.parent=this;return e;}
 querySelectorAll(){return [];}
 addEventListener(){}
}
global.document={createElementNS:(_,t)=>new El(t)};
"""


def node(code):
    result=subprocess.run(['node','-e',"const c=require('./dashboard/network_core.js');\n"+code],cwd=ROOT,capture_output=True,text=True,check=True,timeout=10)
    return json.loads(result.stdout)


CLOUD_RASTER_FIXTURE = """
const assert = require('node:assert/strict');
class El {
    constructor(name) {
        this.localName = this.tagName = name;
        this.attrs = {};
        this.children = [];
        this.style = {setProperty() {}};
        this.events = {};
    }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    getAttribute(name) { return this.attrs[name] ?? null; }
    removeAttribute(name) { delete this.attrs[name]; }
    get firstChild() { return this.children[0] ?? null; }
    get nextSibling() {
        const siblings = this.parentNode?.children;
        return siblings?.[siblings.indexOf(this) + 1] ?? null;
    }
    get isConnected() { return this.localName === 'svg' || Boolean(this.parentNode?.isConnected); }
    querySelector() { return null; }
    querySelectorAll() { return []; }
    insertBefore(child, next) {
        if (child.parentNode) child.remove();
        this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, child);
        child.parentNode = this;
    }
    appendChild(child) { this.insertBefore(child, null); }
    append(...children) { children.forEach(child => this.appendChild(child)); }
    remove() {
        this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
        this.parentNode = null;
    }
    cloneNode() { return new El(this.localName); }
    addEventListener(name, fn) { this.events[name] = fn; }
}
const decodes = [];
const rasterSizes = [];
const rasterFrames = [];
const blobResults = [];
let rasterCanvasesCreated = 0;
global.devicePixelRatio = 2;
global.requestAnimationFrame = callback => rasterFrames.push(callback);
global.document = {
    createElementNS: (_, tag) => new El(tag),
    createElement: () => {
        rasterCanvasesCreated++;
        return {
            getContext: () => ({drawImage() {}}),
            toBlob(callback) {
                rasterSizes.push([this.width, this.height]);
                queueMicrotask(() => callback(blobResults.length ? blobResults.shift() : {}));
            },
        };
    },
};
global.XMLSerializer = class {serializeToString() { return '<svg/>'; }};
global.Image = class {decode() { return new Promise(resolve => decodes.push(resolve)); }};
global.FileReader = class {readAsDataURL() {
    this.result = 'data:image/png;base64,';
    queueMicrotask(() => this.onloadend());
}};
const svg = new El('svg');
const agents = new Map([
    ['A', {machineId: 'fixture', x: 0, y: 0}],
    ['B', {machineId: 'fixture', x: 260, y: 190}],
]);
const elements = c.buildElements(svg, agents, [], [], {widthMultiplier: 1, render: () => new El('g')});
const {veil, core, grp} = elements.clouds[0];
const shapes = [veil, core];
const images = () => grp.children.filter(el => el.localName === 'image');
const flush = () => new Promise(resolve => setImmediate(resolve));
const flushRasterFrames = async () => {
    await flush();
    while (rasterFrames.length) {
        assert.equal(rasterFrames.length, 1);
        rasterFrames.shift()();
        await flush();
    }
};
const finishDecodes = async () => {
    decodes.splice(0).forEach(resolve => resolve());
    await flushRasterFrames();
};
c.paint(agents, elements, 13);
"""


def test_peer_cloud_stretches_loaded_images_until_the_graph_settles():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1);
    await finishDecodes();
    const old = images();
    old.forEach(image => image.events.load());
    const rebuilt = c.buildElements(new El('svg'), agents, [], [],
        {widthMultiplier: 1, render: () => new El('g')});
    c.carryCloudRasters(elements, rebuilt);
    const {veil: nextVeil, core: nextCore} = rebuilt.clouds[0];
    const startWidth = old[0].getAttribute('width');
    agents.get('B').x += 40;
    c.paint(agents, rebuilt, 13, true);
    assert.deepEqual([nextVeil.cloudRaster.image, nextCore.cloudRaster.image], old);
    assert.notEqual(old[0].getAttribute('width'), startWidth);
    assert.equal(rasterCanvasesCreated, 2);
    assert.equal(decodes.length, 0);

    c.rasterizeClouds(rebuilt, 1);
    assert.equal(nextVeil.getAttribute('display'), null);
    await finishDecodes();
    assert.equal(rasterCanvasesCreated, 4);
    assert.notEqual(nextVeil.cloudRaster.image, old[0]);
    nextVeil.cloudRaster.image.events.load();
    assert.equal(nextVeil.getAttribute('display'), 'none');
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_drops_coarse_images_when_bounds_grow_at_fixed_zoom():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, .50);
    await finishDecodes();
    const loaded = images();
    loaded.forEach(image => image.events.load());
    c.invalidateCloudRastersForZoom(elements, .55);
    assert.deepEqual(images(), loaded);

    agents.get('B').x = 320;
    c.paint(agents, elements, 13, true);
    assert.equal(veil.cloudRaster.image, loaded[0]);
    assert.equal(core.getAttribute('display'), null);
    assert.equal(loaded[1].isConnected, false);

    agents.get('B').x = 900;
    c.paint(agents, elements, 13, true);
    assert.deepEqual(images(), []);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    assert.equal(rasterCanvasesCreated, 2);
    c.rasterizeClouds(elements, .55);
    await finishDecodes();
    images().forEach(image => image.events.load());
    assert.equal(rasterCanvasesCreated, 4);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === 'none'));
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_drops_old_images_when_machine_membership_changes():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1);
    await finishDecodes();
    const loaded = images();
    loaded.forEach(image => image.events.load());
    const options = {widthMultiplier: 1, render: () => new El('g')};
    const renamed = new Map([['A', agents.get('A')], ['C', agents.get('B')]]);
    const rebuilt = c.buildElements(new El('svg'), renamed, [], [], options);
    c.carryCloudRasters(elements, rebuilt);
    assert.ok(!rebuilt.clouds[0].veil.cloudRaster);

    agents.set('C', {machineId: 'other', x: 520, y: 0});
    const added = c.buildElements(new El('svg'), agents, [], [], options);
    c.carryCloudRasters(elements, added);
    assert.ok(added.clouds.every(cloud => !cloud.veil.cloudRaster));
    agents.get('B').machineId = 'other';
    c.paint(agents, elements, 13, true);
    assert.ok(loaded.every(image => !image.isConnected));
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_retries_a_canceled_raster_key():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1);
    const key = veil.cloudRaster.key;
    decodes.splice(0).forEach(resolve => resolve());
    await flush();
    assert.equal(rasterFrames.length, 1);
    c.invalidateCloudRastersForZoom(elements, 4);
    await flushRasterFrames();
    assert.equal(rasterCanvasesCreated, 0);

    c.rasterizeClouds(elements, 1);
    assert.equal(veil.cloudRaster.key, key);
    assert.equal(decodes.length, 2);
    await finishDecodes();
    assert.equal(rasterCanvasesCreated, 2);
    assert.equal(images().length, 2);
    images().forEach(image => image.events.load());
    assert.ok(shapes.every(shape => shape.getAttribute('display') === 'none'));
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_keeps_a_failed_raster_key():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    blobResults.push(null);
    c.rasterizeClouds(elements, 1);
    await finishDecodes();
    assert.equal(images().length, 1);
    assert.equal(veil.getAttribute('display'), null);

    c.rasterizeClouds(elements, 1);
    assert.equal(decodes.length, 0);
    c.invalidateCloudRastersForZoom(elements, 4);
    c.rasterizeClouds(elements, 1);
    assert.equal(decodes.length, 0);
    await finishDecodes();
    assert.equal(rasterCanvasesCreated, 2);
    assert.equal(images().length, 1);
    assert.equal(veil.getAttribute('display'), null);
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_resumes_without_drawing_stale_rasters():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1);
    decodes.splice(0).forEach(resolve => resolve());
    await flush();
    assert.equal(rasterFrames.length, 1);

    document.hidden = true;
    agents.get('B').x += 40;
    c.paint(agents, elements, 13);
    c.rasterizeClouds(elements, 1.1);
    assert.equal(decodes.length, 0);
    assert.equal(rasterCanvasesCreated, 0);

    document.hidden = false;
    c.rasterizeClouds(elements, 1.1);
    await finishDecodes();
    assert.equal(rasterCanvasesCreated, 2);
    assert.equal(images().length, 2);
    images().forEach(image => image.events.load());
    assert.ok(shapes.every(shape => shape.getAttribute('display') === 'none'));
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_raster_limit_downscales_and_reuses_images():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1.5);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    await finishDecodes();
    const ready = images();
    assert.equal(ready.length, 2);
    for (const [w, h] of rasterSizes) {
        assert.ok(w <= 4096 && h <= 4096 && w * h <= 2e6);
        assert.ok(w * h > 1.99e6);
    }
    assert.equal(rasterSizes.length, 2);
    ready.forEach(image => image.events.load());
    assert.ok(shapes.every(shape => shape.getAttribute('display') === 'none'));
    c.rasterizeClouds(elements, 2);
    assert.equal(decodes.length, 0);
    assert.deepEqual(images(), ready);
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_below_minimum_raster_density_restores_vectors():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1);
    await finishDecodes();
    const old = images();
    assert.equal(old.length, 2);
    old.forEach(image => image.events.load());
    assert.ok(shapes.every(shape => shape.getAttribute('display') === 'none'));
    c.rasterizeClouds(elements, 4);
    assert.deepEqual(images(), []);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    assert.ok(old.every(image => !image.isConnected));
    assert.equal(decodes.length, 0);

    c.rasterizeClouds(elements, 1);
    await flush();
    const pending = images();
    assert.equal(pending.length, 2);
    c.rasterizeClouds(elements, 4);
    pending.forEach(image => image.events.load());
    assert.deepEqual(images(), []);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_zoom_during_sim_discards_coarse_images():
    dashboard=(ROOT/'dashboard/index.html').read_text()
    start=dashboard.index('function applyView(){')
    apply_view=dashboard[start:dashboard.index('function screenToWorld(',start)]
    assert node(CLOUD_RASTER_FIXTURE + apply_view + """
(async () => {
    global.window = {OrreryNetworkCore: c};
    global.gsvg = svg;
    global.gEls = elements;
    global.netDims = () => ({w: 800, h: 600});
    global.gView = {vx: 0, vy: 0, k: 1.5};
    global.appliedViewZoom = 1;
    global.netSuspended = false;
    global.simRAF = 0;
    applyView();
    await finishDecodes();
    const old = images();
    assert.equal(old.length, 2);
    old[0].events.load();
    assert.equal(shapes[0].getAttribute('display'), 'none');
    assert.equal(old[1].getAttribute('display'), 'none');

    global.simRAF = 1;
    gView.k = 4;
    applyView();
    assert.equal(svg.getAttribute('viewBox'), '0.00 0.00 200.00 150.00');
    assert.deepEqual(images(), []);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    old[1].events.load();
    await flush();
    assert.ok(old.every(image => !image.isConnected));
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    assert.equal(decodes.length, 0);
    assert.equal(rasterSizes.length, 2);
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_peer_cloud_size_change_rejects_pending_raster_results():
    assert node(CLOUD_RASTER_FIXTURE + """
(async () => {
    c.rasterizeClouds(elements, 1);
    assert.equal(decodes.length, 2);
    decodes.shift()();
    await flushRasterFrames();
    const [pending] = images();
    assert.equal(pending.getAttribute('display'), 'none');
    agents.get('B').x += 40;
    c.paint(agents, elements, 13);
    pending.events.load();
    await finishDecodes();
    assert.deepEqual(images(), []);
    assert.ok(shapes.every(shape => shape.getAttribute('display') === null));
    c.rasterizeClouds(elements, 1);
    await finishDecodes();
    const fresh = images();
    assert.equal(fresh.length, 2);
    assert.notEqual(fresh[0].getAttribute('width'), pending.getAttribute('width'));
    fresh.forEach(image => image.events.load());
    assert.ok(shapes.every(shape => shape.getAttribute('display') === 'none'));
    console.log(JSON.stringify(true));
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_mobile_focus_automatic_fit_tracks_painted_frames_without_overriding_manual_view():
    """A fake scheduler checks camera cadence, not browser performance or pixels."""
    got = node(r"""
let current;
global.ResizeObserver=class {};
global.document={
    hidden:false,
    body:{classList:{contains:name=>current.phone&&name==='phone-layout'}},
    getElementById(id){return {hidden:false,getBoundingClientRect(){
        return id==='phone-home'?{top:0,bottom:844}:id==='orbit-entry'?{top:712}:{top:0};
    }};},
    querySelectorAll(){return [];}
};
Object.defineProperty(globalThis,'performance',{configurable:true,value:{now:()=>current.now}});
global.requestAnimationFrame=callback=>{current.queue.push(callback);return ++current.id;};
global.window={OrreryNetworkCore:{...c,paint(){},step(...args){
    current.steps++;
    if(current.geometry)return c.step(...args);
    current.now+=6; // Synthetic workload, not a wall-clock performance assertion.
    return current.steps<7?1:0;
}}};
require('./dashboard/mobile/network_view.js');
const proto=window.OrreryMobileNetwork.prototype;
function run({geometry=false,phone=true,mode='focus',userView=false,dragging=false}={}){
    current={geometry,phone,now:0,queue:[],id:0,steps:0,fitLog:[],frames:[],
        overlays:{captions:[],names:[]},insideFit:false};
    const params={...c.defaults,FRAME:.35,LWMUL:.6,repulsionGridMinNodes:512};
    const map=new Map(),world={w:365,h:789};
    if(geometry) [['Focus','local',false],['A','local',false],['B','remote',true],['C','remote',true]]
        .forEach(([name,machineId,isRemote],i)=>{
            const theta=i*2.3999632297,rad=35+Math.sqrt(i)*17;
            map.set(name,{x:world.w*(isRemote?.70:.30)+Math.cos(theta)*rad,
                y:world.h/2+Math.sin(theta)*rad,vx:0,vy:0,fixed:false,
                machineId,machineName:machineId,isRemote,roleLabel:''});
        });
    const graph=Object.assign(Object.create(proto),{
        map,mode,params,measure:()=>({w:390,h:844}),dimensions:()=>({w:390,h:844}),
        world:()=>world,view:{vx:5,vy:10,k:1.25},elements:{clouds:[]},spawn:[],
        edges:[{source:'Focus',target:'A'},{source:'Focus',target:'B'},{source:'B',target:'C'}],
        panelTop:null,draggedNodes:new Map(dragging?[[1,{}]]:[]),dragged:'',
        hot:150,raf:0,userView,reduced:false,
        comets:{placeCaptions(){current.overlays.captions.push([current.steps,current.insideFit?'fit':'paint']);}},
        placeFocusNames(){current.overlays.names.push([current.steps,current.insideFit?'fit':'paint']);},
        applyView(){
            current.fitLog.push(geometry?{step:current.steps,...this.view,gx:map.get('Focus').x}:{step:current.steps});
            // The real applyView positions captions and, through syncFocusNames, the focus labels.
            current.insideFit=true;
            try{this.comets.placeCaptions();this.placeFocusNames();}
            finally{current.insideFit=false;}
        }
    });
    if(!geometry){
        graph.separateFocusNodes=()=>0;
        graph.fit=()=>{graph.applyView();current.now+=8;};
    }else graph.fit(); // Isolate the settling camera, starting from a valid fit.
    const initial={...graph.view};
    graph.run();
    let rafFrames=0;
    while(current.queue.length&&rafFrames<(dragging?32:160)){
        const stamp=++rafFrames*1000/60;
        current.now=Math.max(current.now,stamp);
        current.queue.shift()(stamp);
        if(geometry){
            const g=map.get('Focus'),v=graph.view;
            current.frames.push({x:(g.x-v.vx)*v.k,gx:g.x,
                fitted:current.fitLog.at(-1)?.step===current.steps,
                view:[v.vx,v.vy,v.k],world:[...map].map(([name,n])=>[name,n.x,n.y,n.vx,n.vy])});
        }
    }
    const result={steps:current.steps,rafFrames,fitSteps:current.fitLog.map(f=>f.step),
        hot:graph.hot,raf:graph.raf,viewUnchanged:JSON.stringify(initial)===JSON.stringify(graph.view),
        overlays:{captions:current.overlays.captions.slice(),names:current.overlays.names.slice()}};
    if(geometry){
        const steps=current.frames.slice(1).map((f,i)=>({dx:f.x-current.frames[i].x,
            worldDx:f.gx-current.frames[i].gx,fitted:f.fitted}));
        const camera=current.fitLog.slice(1).map((f,i)=>{
            const prev=current.fitLog[i];
            return Math.abs((f.gx-f.vx)*f.k-(f.gx-prev.vx)*prev.k);
        });
        result.screenMax=Math.max(...steps.map(s=>Math.abs(s.dx)));
        result.cameraMax=Math.max(...camera);
        result.reverse=steps.filter(s=>s.worldDx<-.1&&s.dx>.1&&s.fitted).length;
        // A bounded coordinate/fit digest for the same fake-clock differential fixture.
        result.trajectory=require('node:crypto').createHash('sha256')
            .update(JSON.stringify([current.frames,current.fitLog])).digest('hex');
        const before=JSON.stringify(graph.view);
        graph.fit();
        result.finalExact=JSON.stringify(graph.view)===before;
    }
    return result;
}
console.log(JSON.stringify({
    phone:run(),all:run({mode:'all'}),tablet:run({phone:false}),
    manual:run({userView:true}),drag:run({dragging:true}),geometry:run({geometry:true})
}));
""")
    phone = got['phone']
    assert phone['fitSteps'] == [1, 2, 3, 4, 5, 6, 11]
    assert phone['steps'] == 11 and phone['steps'] < phone['rafFrames'] <= 2 * phone['steps']
    assert phone['hot'] == phone['raf'] == 0
    phone_overlays = [[step, 'fit'] for step in phone['fitSteps']]
    assert phone['overlays'] == dict(captions=phone_overlays, names=phone_overlays)
    ordinary_overlays = [[step, 'paint'] for step in range(1, 7)] + [[6, 'fit'], [11, 'fit'], [11, 'fit']]
    for key in ('all', 'tablet'):
        assert got[key]['fitSteps'] == [6, 11, 11]  # The other modes keep their existing cadence.
        assert got[key]['steps'] == got[key]['rafFrames'] == 11
        assert got[key]['overlays'] == dict(captions=ordinary_overlays, names=ordinary_overlays)
    for key in ('manual', 'drag'):
        assert got[key]['fitSteps'] == [] and got[key]['viewUnchanged']
    manual_overlays = [[step, 'paint'] for step in range(1, 7)]
    drag_overlays = [[step, 'paint'] for step in range(1, 33)]
    assert got['manual']['overlays'] == dict(captions=manual_overlays, names=manual_overlays)
    assert got['drag']['steps'] == got['drag']['rafFrames'] == 32
    assert got['drag']['overlays'] == dict(captions=drag_overlays, names=drag_overlays)
    assert got['manual']['hot'] == got['manual']['raf'] == 0
    assert got['drag']['raf']  # An active drag keeps settling, but never auto-fits.

    geometry = got['geometry']
    # Fixed four-node synthetic world: a six-tick camera jump reverses the screen
    # motion even while the selected node moves left. These are fixture-specific
    # screen coordinates, not a device-wide pixel or frame-rate promise.
    assert geometry['reverse'] == 0
    assert geometry['cameraMax'] <= 1.5 and geometry['screenMax'] <= 4.5
    assert len(geometry['fitSteps']) <= geometry['steps'] + 1  # No extra terminal fit.
    geometry_overlays = [[step, 'fit'] for step in geometry['fitSteps']]
    assert geometry['overlays'] == dict(captions=geometry_overlays, names=geometry_overlays)
    assert geometry['finalExact'] and geometry['hot'] == geometry['raf'] == 0


def test_fixed_nodes_spring_damping_and_view_fit():
    got=node("""
const map=new Map([['A',{x:100,y:100,vx:0,vy:0,fixed:true}],['B',{x:320,y:100,vx:0,vy:0,fixed:false}]]);
const move=c.step(map,[{source:'A',target:'B',count:7}],[],{w:600,h:400},{L:100,KR:0,GR:0,KS:.1});
const fit=c.fit(new Map([['A',{x:100,y:100}],['B',{x:200,y:100}]]),{w:600,h:400});
console.log(JSON.stringify({a:map.get('A'),b:map.get('B'),move,fit,empty:c.fit(new Map(),{w:600,h:400})??null}));
""")
    assert got['a']=={'x':100,'y':100,'vx':0,'vy':0,'fixed':True}
    assert abs(got['b']['x']-309.68)<1e-10
    assert abs(got['move']-10.32)<1e-10
    assert got['fit']=={'k':2,'vx':0,'vy':0} and got['empty'] is None


def test_pair_repel_is_symmetric_and_cooling_reduces_motion():
    got=node("""
function run(cool){const m=new Map([['A',{x:100,y:100,vx:0,vy:0}],['B',{x:110,y:100,vx:0,vy:0}]]);c.step(m,[],[],{w:600,h:400},{L:100,KR:1000,GR:0,KS:0},cool);return [...m.values()];}
console.log(JSON.stringify({normal:run(1),cooled:run(.7)}));
""")
    assert abs(got['normal'][0]['x']-91.4)<1e-10
    assert abs(got['normal'][1]['x']-118.6)<1e-10
    assert got['cooled'][0]['x']>got['normal'][0]['x']


def test_portrait_collisions_separate_coincident_nodes_and_keep_dragged_node_fixed():
    got=node("""
const anchor={x:100,y:100,fixed:true};
const map=new Map([['A',anchor],['B',{x:100,y:100}],['C',{x:107,y:100}]]);
for(let i=0;i<4;i++)c.separateNodes(map,54);
const points=[...map.values()],distances=[];
points.forEach((a,i)=>points.slice(i+1).forEach(b=>distances.push(Math.hypot(a.x-b.x,a.y-b.y))));
console.log(JSON.stringify({anchor,closest:Math.min(...distances)}));
""")
    assert got['anchor']=={'x':100,'y':100,'fixed':True}
    assert got['closest']>53.99


def test_fit_uses_the_portrait_bounds_and_pixel_insets():
    got=node("""
const map=new Map([['A',{x:100,y:100}],['B',{x:450,y:280}]]);
const view=c.fit(map,{w:366,h:520},{pad:20,insetX:14,insetY:64});
console.log(JSON.stringify({left:(80-view.vx)*view.k,right:(470-view.vx)*view.k}));
""")
    assert abs(got['left']-14)<1e-10
    assert abs(got['right']-352)<1e-10


def test_dense_springs_keep_room_for_portraits_after_collision_resolution():
    minimum=node("""
const size=48,world={w:600*Math.sqrt(size/18),h:480*Math.sqrt(size/18)};
const nodes=new Map(Array.from({length:size},(_,index)=>{
  const theta=index*2.3999632297, radius=35+Math.sqrt(index)*17;
  return [index,{x:world.w/2+Math.cos(theta)*radius,y:world.h/2+Math.sin(theta)*radius,vx:0,vy:0}];
}));
const edges=[];
for(let source=0;source<size;source++)for(let target=source+1;target<size;target++)edges.push({source,target});
const diameter=2*1.55*c.defaults.NSIZE;
for(let remaining=150;remaining>0;remaining--){
  c.step(nodes,edges,[],world,c.defaults,remaining<30?.7:remaining<60?.9:1);
  c.separateNodes(nodes,diameter+15);
}
const points=[...nodes.values()];
console.log(JSON.stringify(Math.min(...points.flatMap((a,i)=>points.slice(i+1).map(b=>Math.hypot(a.x-b.x,a.y-b.y))))-diameter));
""")
    assert minimum>0


def test_directed_mail_counts_and_attention_foreground_are_shared():
    got=node("""
class El{
 constructor(t,a={}){this.tag=t;this.attrs=a;this.children=[];this.dataset={};}
 setAttribute(k,v){this.attrs[k]=String(v);}
 appendChild(e){if(e.parent)e.parent.children=e.parent.children.filter(x=>x!==e);this.children.push(e);e.parent=this;return e;}
 querySelectorAll(){return [];}
 addEventListener(){}
}
global.document={createElementNS:(_,t)=>new El(t)};
const svg=new El('svg'),map=new Map([['A',{state:'finished'}],['B',{state:'run',actState:'ask'}],['C',{state:'run',actState:'work'}],['D',{retired:true}]]);
const els=c.buildElements(svg,map,[{source:'A',target:'B',count:1},{source:'B',target:'A',count:7},{source:'A',target:'C',count:3}],[{source:'A',target:'B'},{source:'B',target:'C'}],{widthMultiplier:1,render:(n,g)=>new El('g',{name:n,role:g.role})});
console.log(JSON.stringify({widths:els.edge.slice(0,3).map(e=>e.ln.attrs['stroke-width']),arrows:els.edge.map(e=>e.ln.attrs['marker-end']||null),counts:els.badge.map(x=>x.tx.textContent),nodes:svg.children.filter(e=>e.tag==='g').map(e=>e.attrs)}));
""")
    assert got['widths']==['2.00','4.00','3.00']
    assert got['arrows']==['url(#mk-c)']*3+[None,None]
    assert got['counts']==[8,3]
    assert got['nodes']==[{'name':'A','role':'parent'},{'name':'D','role':'none'},
                          {'name':'C','role':'child'},{'name':'B','role':'both'}]


def test_grid_repulsion_matches_ordered_all_pairs():
    """Compare the full simulation step, not just the selected pair set."""
    result = node("""
const assert=require('node:assert/strict');
const params={L:100,KR:35000,GR:.1,KS:.04},dims={w:40000,h:40000};
function reference(m,edges,spawn,cool){
  const arr=[...m.values()],{L,KR,GR,KS}=params,{w,h}=dims;
  for(let i=0;i<arr.length;i++)for(let j=i+1;j<arr.length;j++){
    const a=arr[i],b=arr[j];
    const dx=a.x-b.x,dy=a.y-b.y,d2=dx*dx+dy*dy||1;
    if(d2<90000){
      const f=KR/d2,d=Math.sqrt(d2),ux=dx/d*f,uy=dy/d*f;
      if(!a.fixed){a.vx+=ux;a.vy+=uy;}
      if(!b.fixed){b.vx-=ux;b.vy-=uy;}
    }
  }
  for(const [list,k] of [[edges,KS],[spawn,.026]])for(const e of list){
    const a=m.get(e.source),b=m.get(e.target);if(!a||!b)continue;
    const dx=b.x-a.x,dy=b.y-a.y,d=Math.hypot(dx,dy)||1;
    const f=(d-L)*k,ux=dx/d*f,uy=dy/d*f;
    if(!a.fixed){a.vx+=ux;a.vy+=uy;}
    if(!b.fixed){b.vx-=ux;b.vy-=uy;}
  }
  let move=0;
  for(const g of arr){
    if(g.fixed)continue;
    const ox=g.x,oy=g.y;
    g.vx+=(w/2-g.x)*GR*0.04;
    g.vy+=(h/2-g.y)*GR*0.04;
    g.vx*=.86*cool;g.vy*=.86*cool;
    g.x+=Math.max(-18,Math.min(18,g.vx));
    g.y+=Math.max(-18,Math.min(18,g.vy));
    g.x=Math.max(76,Math.min(w-76,g.x));
    g.y=Math.max(36,Math.min(h-66,g.y));
    move=Math.max(move,Math.hypot(g.x-ox,g.y-oy));
  }
  return move;
}
let seed=42;
const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
const edges=[{source:'0',target:'2'},{source:'3',target:'0'},{source:'missing',target:'0'}];
const spawn=[{source:'7',target:'12'}];
let steps=0;
for(const [size,kind] of [[0,'small'],[8,'small'],[1023,'threshold'],
    [1024,'normal'],[1500,'normal'],[1024,'dense'],[1024,'unsafe'],[1024,'nonfinite']]){
  const points=new Map();
  for(let i=0;i<size;i++){
    const spread=kind==='dense'?100:25000;
    points.set(String(i),{x:rand()*spread-200,y:rand()*spread-200,
      vx:rand()-.5,vy:rand()-.5,fixed:i%11===0});
  }
  // Exact cutoff, just inside/outside, negative and positive cell boundaries,
  // diagonal neighbors, coincident nodes, and fixed/unfixed pairs.
  const boundary=[[-512,0],[-512,0],[-212,0],[-212.00001,0],
    [-211.99999,0],[511.9999,511.9999],[512,512],[812,512],
    [811.99999,512],[812.00001,512],[-.000001,512],[0,512]];
  if(kind!=='dense')boundary.slice(0,size).forEach(([x,y],i)=>{
    Object.assign(points.get(String(i)),{x,y});
  });
  if(kind==='unsafe')points.get('0').x=2**45;
  if(kind==='nonfinite')points.get('1').x=NaN;
  const expected=new Map([...points].map(([k,v])=>[k,{...v}]));
  const actual=new Map([...points].map(([k,v])=>[k,{...v}]));
  for(const cool of [1,.9,.7]){
    const want=reference(expected,edges,spawn,cool);
    const got=c.step(actual,edges,spawn,dims,params,cool);
    assert.deepStrictEqual(got,want,kind+' maxMove');
    assert.deepStrictEqual(actual,expected,kind+' node state');
    steps++;
  }
}
console.log(JSON.stringify(steps));
""")
    assert result == 24


def test_collision_resolution_uses_the_name_width_when_labels_are_known():
    """A wide name needs more room than the portrait radius alone provides."""
    got=node("""
const map=new Map([
 ['A',{x:100,y:100,_labelWidth:160}],
 ['B',{x:120,y:100,_labelWidth:160}],
]);
c.separateNodes(map,40);
const [a,b]=[...map.values()];
console.log(JSON.stringify({dx:Math.abs(a.x-b.x),dy:Math.abs(a.y-b.y)}));
""")
    # Either axis may resolve the overlap, but the boxes must no longer overlap:
    # names are 160 wide and the label band is ~54 tall.
    assert got['dx'] >= 159.9 or got['dy'] >= 53.9


def test_names_are_lifted_above_medallions_and_follow_the_node():
    """The label layer must be after every medallion but below attention glyphs."""
    got=node("""
class El{
 constructor(tag,attrs={}){this.tag=tag;this.attrs={...attrs};this.children=[];this.parent=null;}
 setAttribute(k,v){this.attrs[k]=String(v);}
 getAttribute(k){return Object.hasOwn(this.attrs,k)?this.attrs[k]:null;}
 appendChild(e){if(e.parent)e.parent.children=e.parent.children.filter(x=>x!==e);this.children.push(e);e.parent=this;return e;}
 insertBefore(e,before){if(e.parent)e.parent.children=e.parent.children.filter(x=>x!==e);const i=this.children.indexOf(before);this.children.splice(i<0?this.children.length:i,0,e);e.parent=this;return e;}
 removeChild(e){this.children=this.children.filter(x=>x!==e);if(e.parent===this)e.parent=null;return e;}
 remove(){if(this.parent)this.parent.removeChild(this);}
 get firstChild(){return this.children[0]||null;}
 get lastElementChild(){return this.children[this.children.length-1]||null;}
 get nextSibling(){if(!this.parent)return null;const i=this.parent.children.indexOf(this);return this.parent.children[i+1]||null;}
 addEventListener(){}
 querySelectorAll(){return [];}
 querySelector(){return null;}
}
global.document={createElementNS:(_,t)=>new El(t)};
function render(name,g){
 const grp=new El('g',{class:'node '+(g.state||'run')});
 const text=new El('text',{x:'0',y:'29','text-anchor':'middle'});
 text.__orreryName=true;text.textContent=name;grp.appendChild(text);
 return grp;
}
const svg=new El('svg');
const map=new Map([
 ['A',{x:100,y:100,state:'finished'}],
 ['B',{x:240,y:100,state:'run',running:true,actState:'question'}],
]);
const els=c.buildElements(svg,map,[],[],{widthMultiplier:1,render,events:{}});
c.paint(map,els,13);
const order=svg.children.map(el=>el.attrs.class||el.tag);
const layer=els.labelLayer;
console.log(JSON.stringify({
 order,
 labels:layer.children.length,
 boxes:layer.children.map(box=>[box.attrs['data-label-for'],box.getAttribute('transform'),box.children[0].textContent]),
 attention:svg.children.findIndex(el=>el.__orreryAttention),
 layerAt:svg.children.indexOf(layer),
}));
""")
    assert got['labels']==2
    assert got['order'][0]=='node finished'
    assert got['layerAt']<got['attention']
    assert [box[0] for box in got['boxes']]==['A','B']
    assert got['boxes'][0][1]=='translate(100.0 100.0)'
    assert [box[2] for box in got['boxes']]==['A','B']


def test_arrow_dimensions_do_not_follow_message_count_or_link_width():
    got=node(SVG_DOM+"""
const results=[];
for(const [count,widthMultiplier] of [[1,.5],[7,1],[31,1],[4095,3]]){
 const svg=new El('svg');c.createDefs(svg);
 const map=new Map([['A',{x:100,y:100,state:'run'}],['B',{x:300,y:100,state:'run'}]]);
 const els=c.buildElements(svg,map,[{source:'A',target:'B',count}],[],{widthMultiplier,render:()=>new El('g')});
 c.paint(map,els,28);
 const edge=els.edge[0],coords=el=>['x1','y1','x2','y2'].map(k=>Number(el.attrs[k]));
 results.push({width:edge.ln.attrs['stroke-width'],linecap:edge.ln.attrs['stroke-linecap'],line:coords(edge.ln),hit:coords(edge.hit),badge:[Number(els.badge[0].tx.attrs.x),Number(els.badge[0].tx.attrs.y)],markers:svg.children[0].children.filter(e=>e.tag==='marker').map(e=>e.attrs)});
}
console.log(JSON.stringify(results));
""")
    assert [r['width'] for r in got]==['1.00','4.00','6.00','18.00']
    for result in got:
        assert result['linecap']=='butt'
        assert result['line'][:2]==result['hit'][:2]
        assert result['hit'][2]-result['line'][2]==pytest.approx(6.5)
        assert result['badge']==pytest.approx([(result['hit'][0]+result['hit'][2])/2,100])
        assert len(result['markers'])==2
        for marker in result['markers']:
            assert marker['markerUnits']=='userSpaceOnUse'
            assert marker['markerWidth']==marker['markerHeight']=='6.5'
            assert marker['viewBox']=='0 0 10 10'
            assert marker['refX']=='0' and marker['refY']=='5'


@pytest.mark.parametrize('size',[6,13,28])
def test_arrow_clearance_preserves_portrait_boundaries_hits_and_badges(size):
    got=node(SVG_DOM+"""
const svg=new El('svg'),map=new Map([['A',{x:100,y:100,state:'run'}],['B',{x:300,y:250,state:'finished'}]]);
const els=c.buildElements(svg,map,[{source:'A',target:'B',count:4095},{source:'B',target:'A',count:7}],[{source:'A',target:'B'}],{widthMultiplier:3,render:()=>new El('g')});
c.paint(map,els,"""+str(size)+""");
const coords=el=>['x1','y1','x2','y2'].map(k=>Number(el.attrs[k]));
console.log(JSON.stringify({edges:els.edge.map(e=>coords(e.ln)),hits:els.edge.map(e=>coords(e.hit)),badge:els.badge.map(e=>[Number(e.tx.attrs.x),Number(e.tx.attrs.y)])}));
""")
    forward,reverse,spawn=got['edges']
    x1,y1,x2,y2=got['hits'][0]
    assert math.hypot(x1-100,y1-100)==pytest.approx((13*1.2+2)*size/13)
    assert math.hypot(x2-300,y2-250)==pytest.approx((13*.78+2)*size/13)
    assert (x1-100)*150==pytest.approx((y1-100)*200)
    assert (300-x2)*150==pytest.approx((250-y2)*200)
    assert forward==pytest.approx([x1+6.5*.8,y1+6.5*.6,x2-6.5*.8,y2-6.5*.6])
    assert reverse==pytest.approx([forward[2],forward[3],forward[0],forward[1]])
    assert spawn==got['hits'][0]==got['hits'][2]
    assert got['hits'][1]==pytest.approx([x2,y2,x1,y1])
    assert len(got['badge'])==1
    assert got['badge'][0]==pytest.approx([(x1+x2)/2,(y1+y2)/2])


def test_coincident_and_overlapping_nodes_have_finite_nonreversed_edges():
    got=node(SVG_DOM+"""
const results=[];
for(const [dx,dy] of [[0,0],[1e-10,-1e-10],[3,4]]){
 const svg=new El('svg'),map=new Map([['A',{x:100,y:100,state:'run'}],['B',{x:100+dx,y:100+dy,state:'run'}]]);
 const els=c.buildElements(svg,map,[{source:'A',target:'B',count:1}],[],{widthMultiplier:1,render:()=>new El('g')});
 c.paint(map,els,28);
 const coords=el=>['x1','y1','x2','y2'].map(k=>Number(el.attrs[k]));
 results.push({edge:coords(els.edge[0].ln),hit:coords(els.edge[0].hit),marker:els.edge[0].ln.attrs['marker-end'],badge:[Number(els.badge[0].tx.attrs.x),Number(els.badge[0].tx.attrs.y)]});
}
console.log(JSON.stringify(results));
""")
    for result in got:
        assert all(isinstance(v,(int,float)) and math.isfinite(v) for v in result['edge']+result['badge'])
        x1,y1,x2,y2=result['edge']
        assert [x1,y1]==pytest.approx([x2,y2])
        assert result['hit']==result['edge']
        assert result['marker']=='none'
        assert result['badge']==pytest.approx([(x1+x2)/2,(y1+y2)/2])


@pytest.mark.parametrize('reciprocal',[False,True])
def test_short_edges_hide_and_restore_heads_without_reversing_shafts(reciprocal):
    got=node(SVG_DOM+"""
const reciprocal="""+json.dumps(reciprocal)+""";
const svg=new El('svg'),map=new Map([['A',{x:100,y:100,retired:true}],['B',{x:150,y:100,retired:true}]]);
const edges=['to','cc','bcc'].map(kind=>({source:'A',target:'B',count:4095,kind}));
if(reciprocal)edges.push({source:'B',target:'A',count:31,kind:'to'});
const els=c.buildElements(svg,map,edges,[],{widthMultiplier:3,render:()=>new El('g')});
const coords=el=>['x1','y1','x2','y2'].map(k=>Number(el.attrs[k])),results=[];
for(const free of [20,0,6,6.5,7,12,13,14,20]){
 map.get('B').x=130+free;
 c.paint(map,els,13);
 results.push({free,edges:els.edge.map(e=>({line:coords(e.ln),hit:coords(e.hit),marker:e.ln.attrs['marker-end']}))});
}
console.log(JSON.stringify(results));
""")
    for frame in got:
        arrow=frame['free']>6.5*(2 if reciprocal else 1)
        for edge in frame['edges']:
            x1,y1,x2,y2=edge['line']
            hx1,hy1,hx2,hy2=edge['hit']
            sign=1 if hx2>=hx1 else -1
            assert (x2-x1)*sign>=0
            assert y1==y2==hy1==hy2==100
            assert abs(hx2-hx1)==pytest.approx(frame['free'])
            assert edge['marker']==('url(#mk-c)' if arrow else 'none')
            assert (hx2-x2)*sign==pytest.approx(6.5 if arrow else 0)
            assert (x1-hx1)*sign==pytest.approx(6.5 if arrow and reciprocal else 0)


def test_role_bounds_follow_content_and_scale_without_remeasuring():
    assert node("""
const g={x:0,y:0,annot:{role:'abcdefghij'}},map=new Map([['A',g]]);
const els={node:new Map([['A',{grp:{setAttribute(){}}}]]),edge:[]};
c.paint(map,els,13);
const latin=g._labelWidth;
g.annot.role='日本語の役割を確認中';
c.paint(map,els,13);
const wide=g._labelWidth,cache=g._labelMetrics;
c.paint(map,els,26);
const scaled=g._labelWidth===2*wide&&g._labelHeight===140&&cache===g._labelMetrics;
g.displayName='A new display name';
c.paint(map,els,13);
console.log(JSON.stringify([wide>latin,scaled,cache!==g._labelMetrics]));
""")==[True,True,True]
