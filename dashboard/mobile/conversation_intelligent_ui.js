/* Declarative, local-only Reader widgets. The caller owns the opt-in and fence limits. */
(function(root){
  'use strict';
  const MAX_BYTES=16*1024,MAX_DEPTH=8,MAX_NUMBER=1e9;
  const issued=new WeakSet(),SVG='http://www.w3.org/2000/svg';
  const own=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);
  function keys(o,names){
    return o!==null&&typeof o==='object'&&!Array.isArray(o)&&
      Object.keys(o).length===names.length&&names.every(k=>own(o,k));
  }
  const text=(s,max,empty=false)=>typeof s==='string'&&s.length<=max&&
    (empty||Boolean(s.trim()))&&!/[\u0000-\u001f\u007f]/.test(s)&&
    [...s].every(ch=>ch.length!==1||ch.charCodeAt(0)<0xd800||ch.charCodeAt(0)>0xdfff);
  const unique=values=>new Set(values).size===values.length;
  const number=v=>typeof v==='number'&&Number.isFinite(v)&&Math.abs(v)<=MAX_NUMBER;
  const integer=v=>number(v)&&Number.isSafeInteger(v);
  const array=(v,min,max)=>Array.isArray(v)&&v.length>=min&&v.length<=max;
  // The JSON parser checks grammar; this bounded scan detects duplicate keys
  // (including escaped spellings) and excessive nesting before decoding.
  function uniqueObjects(source){
    const stack=[];
    for(let i=0;i<source.length;i++){
      const ch=source[i];
      if(ch==='"'){
        const start=i;
        for(++i;i<source.length;i++){
          if(source[i]==='\\')i++;
          else if(source[i]==='"')break;
        }
        if(i>=source.length)return false;
        let next=i+1;
        while(next<source.length&&/\s/.test(source[next]))next++;
        const seen=stack[stack.length-1];
        if(source[next]===':'&&seen instanceof Set){
          const key=JSON.parse(source.slice(start,i+1));
          if(seen.has(key))return false;
          seen.add(key);
        }
      }else if(ch==='{'||ch==='['){
        stack.push(ch==='{'?new Set():null);
        if(stack.length>MAX_DEPTH)return false;
      }else if(ch==='}'||ch===']'){
        if(!stack.length)return false;
        stack.pop();
      }
    }
    return stack.length===0;
  }
  function valid(o){
    if(!o||o.version!==1||!text(o.title,120))return false;
    if(o.type==='chart'){
      return keys(o,['version','type','title','unit','labels','series'])&&text(o.unit,16,true)&&
        array(o.labels,1,24)&&o.labels.every(v=>text(v,80))&&unique(o.labels)&&array(o.series,1,4)&&
        o.series.every(s=>keys(s,['name','values'])&&text(s.name,80)&&
          array(s.values,o.labels.length,o.labels.length)&&s.values.every(number))&&unique(o.series.map(s=>s.name));
    }
    if(o.type==='table'){
      return keys(o,['version','type','title','columns','rows'])&&array(o.columns,1,6)&&
        o.columns.every(c=>keys(c,['label','kind'])&&text(c.label,80)&&['text','number'].includes(c.kind))&&unique(o.columns.map(c=>c.label))&&
        array(o.rows,1,40)&&o.rows.every(row=>array(row,o.columns.length,o.columns.length)&&
          row.every((v,i)=>o.columns[i].kind==='number'?number(v):text(v,120,true)));
    }
    if(o.type==='slider'){
      return keys(o,['version','type','title','label','unit','min','max','step','value'])&&
        text(o.label,80)&&text(o.unit,16,true)&&[o.min,o.max,o.step,o.value].every(integer)&&
        o.max>o.min&&o.step>0&&o.value>=o.min&&o.value<=o.max&&
        (o.max-o.min)%o.step===0&&(o.max-o.min)/o.step<=1000&&(o.value-o.min)%o.step===0;
    }
    return false;
  }
  function freeze(o){
    if(o&&typeof o==='object'){
      for(const value of Object.values(o))freeze(value);
      Object.freeze(o);
    }
    return o;
  }
  function parse(source){
    if(typeof source!=='string'||source.length>MAX_BYTES||typeof TextEncoder!=='function')return null;
    try{
      if(new TextEncoder().encode(source).length>MAX_BYTES||!uniqueObjects(source))return null;
      const spec=JSON.parse(source);
      if(!valid(spec))return null;
      freeze(spec);issued.add(spec);return spec;
    }catch(_){return null;}
  }
  function render(spec,doc=root.document){
    if(!issued.has(spec)||!doc||typeof doc.createElement!=='function')return null;
    const el=(tag,cls,value)=>{
      const node=doc.createElement(tag);
      if(cls)node.className=cls;
      if(value!==undefined)node.textContent=String(value);
      return node;
    };
    const valueText=(n,unit)=>String(n)+(unit?' '+unit:'');
    const select=(label,items)=>{
      const row=el('label','orrery-ui-control',label+' '),input=el('select');
      items.forEach((name,i)=>{const option=el('option','',name);option.value=String(i);input.appendChild(option);});
      input.value='0';row.appendChild(input);
      return {row,input};
    };
    const output=()=>{
      const out=el('output','orrery-ui-value');
      out.setAttribute('aria-live','polite');return out;
    };
    const selected=(input,length)=>{
      const index=Number(input.value);
      return Number.isInteger(index)&&index>=0&&index<length?index:0;
    };
    function bar(){
      const svg=doc.createElementNS(SVG,'svg'),axis=doc.createElementNS(SVG,'line'),body=doc.createElementNS(SVG,'rect');
      for(const [k,v] of Object.entries({viewBox:'0 0 100 12',width:'100%',height:'12','aria-hidden':'true'}))svg.setAttribute(k,v);
      for(const [k,v] of Object.entries({y:'2',height:'8',fill:'currentColor'}))body.setAttribute(k,v);
      for(const [k,v] of Object.entries({y1:'0',y2:'12',stroke:'currentColor','stroke-opacity':'.5'}))axis.setAttribute(k,v);
      svg.append(body,axis);
      const draw=(value,low,high)=>{
        const span=high-low||1,zero=(0-low)*100/span,end=(value-low)*100/span;
        body.setAttribute('x',String(Math.min(zero,end)));body.setAttribute('width',String(Math.abs(end-zero)));
        axis.setAttribute('x1',String(zero));axis.setAttribute('x2',String(zero));
      };
      return {svg,draw};
    }
    try{
      const box=el('section','orrery-intelligent-ui');
      box.setAttribute('aria-label',spec.title);
      box.setAttribute('data-orrery-intelligent-ui','');
      box.dataset.widgetType=spec.type;
      box.appendChild(el('h4','orrery-ui-title',spec.title));
      if(spec.type==='chart'){
        const series=select('Series',spec.series.map(s=>s.name)),item=select('Item',spec.labels),out=output();
        const controls=el('div','orrery-ui-controls');controls.append(series.row,item.row,out);box.appendChild(controls);
        const list=el('div','orrery-ui-chart');
        const low=Math.min(0,...spec.series.flatMap(s=>s.values)),high=Math.max(0,...spec.series.flatMap(s=>s.values));
        const rows=spec.labels.map(label=>{
          const row=el('div','orrery-ui-chart-row'),name=el('span','orrery-ui-label',label),value=el('span','orrery-ui-number'),graph=bar();
          row.append(name,graph.svg,value);list.appendChild(row);return {value,graph};
        });
        box.appendChild(list);
        const update=()=>{
          const s=spec.series[selected(series.input,spec.series.length)],j=selected(item.input,spec.labels.length);
          rows.forEach((row,i)=>{row.graph.draw(s.values[i],low,high);row.value.textContent=valueText(s.values[i],spec.unit);});
          out.textContent=s.name+' / '+spec.labels[j]+': '+valueText(s.values[j],spec.unit);
        };
        series.input.addEventListener('change',update);item.input.addEventListener('change',update);update();
      }else if(spec.type==='table'){
        const scroll=el('div','orrery-ui-scroll'),table=el('table','orrery-ui-table'),head=el('thead'),row=el('tr'),body=el('tbody');
        const entries=spec.rows.map((values,index)=>({values,index}));
        let column=-1,ascending=true;
        const headers=spec.columns.map((c,i)=>{
          const th=el('th'),button=el('button','orrery-ui-sort',c.label);button.type='button';th.scope='col';
          th.setAttribute('aria-sort','none');button.addEventListener('click',()=>{
            ascending=column===i?!ascending:true;column=i;update();
          });
          th.appendChild(button);row.appendChild(th);return {th,button};
        });
        head.appendChild(row);table.append(head,body);scroll.appendChild(table);box.appendChild(scroll);
        const update=()=>{
          const ranked=entries.slice();
          if(column>=0)ranked.sort((a,b)=>{
            const x=a.values[column],y=b.values[column];
            const diff=spec.columns[column].kind==='number'?x-y:x.localeCompare(y);
            return (ascending?diff:-diff)||a.index-b.index;
          });
          headers.forEach(({th,button},i)=>{
            th.setAttribute('aria-sort',i===column?(ascending?'ascending':'descending'):'none');
            button.textContent=spec.columns[i].label+(i===column?(ascending?' ↑':' ↓'):'');
          });
          body.replaceChildren(...ranked.map(entry=>{
            const tr=el('tr');entry.values.forEach(value=>tr.appendChild(el('td','',value)));return tr;
          }));
        };
        update();
      }else{
        const label=el('label','orrery-ui-control',spec.label+' '),input=el('input'),out=output(),progress=el('progress','orrery-ui-progress');
        input.type='range';input.min=String(spec.min);input.max=String(spec.max);input.step=String(spec.step);input.value=String(spec.value);
        progress.max=spec.max-spec.min;progress.setAttribute('aria-label',spec.label);
        label.appendChild(input);box.append(label,out,progress);
        const update=()=>{
          const n=Number(input.value);
          const value=integer(n)&&n>=spec.min&&n<=spec.max&&(n-spec.min)%spec.step===0?n:spec.value;
          progress.value=value-spec.min;out.textContent=valueText(value,spec.unit);
        };
        input.addEventListener('input',update);input.addEventListener('change',update);update();
      }
      // Native controls remain accessible; their gestures never trigger Reader actions.
      for(const event of ['pointerdown','pointerup','click','keydown','keyup','input','change']){
        box.addEventListener(event,e=>e.stopPropagation());
      }
      return box;
    }catch(_){return null;}
  }
  root.OrreryConversationIntelligentUI=Object.freeze({parse,render});
})(typeof window==='undefined'?globalThis:window);
