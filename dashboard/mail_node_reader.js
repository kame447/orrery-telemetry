/* Read-only Mail history. Responses belong to this page and its current viewer. */
(function(){
'use strict';
const element=(tag,cls,text)=>{
 const node=document.createElement(tag);
 if(cls)node.className=cls;
 if(text!=null)node.textContent=text;
 return node;
};
const dateFormat=new Intl.DateTimeFormat(undefined,{dateStyle:'medium',timeStyle:'short'});
const directions={outgoing:'Sent',incoming:'Received',both:'Sent and received'};
const recipientKinds={to:'To',cc:'Cc',bcc:'Bcc'};
function timestamp(value){
 const date=new Date(value);
 if(!value||!Number.isFinite(+date))return element('span','','No record');
 const time=element('time','',dateFormat.format(date));
 time.dateTime=value;
 return time;
}
function targetFor(row){
 if(typeof row?.mail_instance_id!=='string'||!row.mail_instance_id||
    !Number.isSafeInteger(row.mail_agent_id)||row.mail_agent_id<1)return null;
 return {mail_instance_id:row.mail_instance_id,mail_agent_id:row.mail_agent_id};
}
function choiceLabel(row){
 if(row.node_kind!=='external_mcp')return 'Agent details';
 const target=targetFor(row);
 return target?'Mail history · '+target.mail_instance_id+' #'+target.mail_agent_id:'Mail history unavailable';
}
function nodeGroups(rows){
 const groups=new Map();
 for(const row of rows){
  if(!groups.has(row.name))groups.set(row.name,[]);
  groups.get(row.name).push(row);
 }
 for(const [name,group] of groups){
  if(group.length<2||!group.some(row=>row.node_kind==='external_mcp'))groups.delete(name);
  else group.sort((a,b)=>choiceLabel(a).localeCompare(choiceLabel(b)));
 }
 return groups;
}
function query(target,cursor=null){
 const params=new URLSearchParams(target);
 if(cursor!==null)params.set('cursor',cursor);
 return params;
}
async function fetchJSON(path,signal){
 const response=await fetch(path,{signal,cache:'no-store',credentials:'same-origin',
  referrerPolicy:'no-referrer',redirect:'error'});
 if(!response.ok){
  const error=Error('Mail history unavailable');
  error.status=response.status;
  throw error;
 }
 return response.json();
}
function messageCard(message){
 const card=element('article','mail-node-card');
 const head=element('div','mail-node-card-head');
 head.append(element('span','mail-node-direction',directions[message.direction]),
  timestamp(message.created_at));
 const title=element('h3','',message.subject||'(No subject)');
 card.append(head,title,element('p','mail-node-sender','From '+message.sender.name));
 if(message.subject_truncated)card.append(element('p','mail-node-note','Subject shortened'));
 if(message.reply_to!=null)card.append(element('p','mail-node-note','Reply to message #'+message.reply_to));
 if(message.ack_required)card.append(element('p','mail-node-note','Acknowledgment requested'));
 const recipients=element('ul','mail-node-recipients');
 recipients.setAttribute('aria-label','Recipient records');
 for(const recipient of message.recipients){
  const row=element('li');
  row.append(element('strong','',recipientKinds[recipient.kind]+' '+recipient.name));
  const records=element('dl');
  for(const [label,value] of [['Notification delivered',recipient.notified_ts],
   ['Read',recipient.read_ts],['Acknowledged',recipient.ack_ts]]){
   records.append(element('dt','',label));
   const entry=element('dd');
   entry.append(timestamp(value));
   records.append(entry);
  }
  row.append(records);
  recipients.append(row);
 }
 card.append(recipients,element('p','mail-node-body',message.body_md||''));
 if(message.body_truncated)card.append(element('p','mail-node-note','Body shortened'));
 return card;
}

function create({request}){
 const cache=new Map();
 let dialog,title,status,content,older,closeButton,active=null,pending=null,painted=null;
 function setup(){
  dialog=element('dialog','mail-node-reader');
  dialog.id='mail-node-reader';
  dialog.setAttribute('aria-labelledby','mail-node-reader-title');
  const header=element('div','mail-node-header');
  title=element('h2');
  title.id='mail-node-reader-title';
  closeButton=element('button','','Close');
  closeButton.type='button';
  closeButton.autofocus=true;
  closeButton.onclick=close;
  header.append(title,closeButton);
  status=element('p','mail-node-status');
  status.setAttribute('role','status');
  content=element('div','mail-node-content');
  older=element('button','mail-node-older','Load older messages');
  older.type='button';
  older.onclick=()=>load(cache.get(active?.key)?.nextCursor);
  dialog.append(header,status,content,older);
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  dialog.addEventListener('close',()=>{if(!dialog.open&&active)close();});
  document.body.append(dialog);
 }
 function stop(){
  pending?.abort();
  pending=null;
 }
 function close(){
  const previous=active;
  active=null;
  painted=null;
  stop();
  if(dialog?.open)dialog.close();
  content?.replaceChildren();
  if(previous&&!document.hidden){
   const focus=typeof previous.trigger==='function'?previous.trigger():previous.trigger;
   if(focus?.isConnected)focus.focus({preventScroll:true});
  }
 }
 function clear(){
  cache.clear();
  close();
 }
 function paint(page,notice='',offline=false,appendFrom=null){
  status.textContent=notice;
  if(page){
   status.append(notice?' · Last checked ':'Last checked ',timestamp(page.observedAt));
   // Only a pending or successful older load can preserve its already authorized cards.
   const keep=appendFrom?.messages.length&&painted?.page===appendFrom&&painted.active===active&&
    content.childElementCount===appendFrom.messages.length;
   if(keep){
    if(page!==appendFrom)content.append(...page.messages.slice(appendFrom.messages.length).map(messageCard));
   }else{
    content.replaceChildren(...page.messages.map(messageCard));
    if(!page.messages.length)content.append(element('p','mail-node-note','No visible messages'));
   }
  }else{
   content.replaceChildren();
  }
  painted=page?{page,active}:null;
  older.hidden=!page?.nextCursor&&!page?.refresh;
  older.textContent=page?.refresh?'Refresh Mail history':'Load older messages';
  older.disabled=offline||!!pending;
 }
 function showOffline(){
  const page=cache.get(active.key);
  const notice=page?'Offline · records shown as last observed':'Offline · messages not yet retrieved';
  paint(page,notice+(page?.nextCursor?' · Older messages not yet retrieved':''),true);
 }
 function unavailable(opened,error,cursor){
  if(error.status===410&&cursor!==null&&cache.has(opened.key)){
   const page={...cache.get(opened.key),nextCursor:null,refresh:true};
   cache.set(opened.key,page);
   paint(page,'Older page expired. Refresh to continue.');
   return;
  }
  if([401,403].includes(error.status)||error.status==null)cache.clear();
  else if(error.status!==503)cache.delete(opened.key);
  paint(null,error.status===410?'Mail history expired. Reopen to try again.':'Mail history unavailable');
 }
 async function load(cursor=null){
  const opened=active;
  if(!opened?.target||!opened.available||pending)return;
  if(navigator.onLine===false){showOffline();return;}
  const controller=new AbortController();
  pending=controller;
  const previous=cursor!==null?cache.get(opened.key):null;
  paint(previous,cursor!==null?'Loading older messages…':'Loading Mail history…',false,previous);
  let data;
  try{
   data=await request(opened.target,cursor,controller.signal);
  }catch(error){
   if(active!==opened||controller.signal.aborted)return;
   pending=null;
   if(error instanceof TypeError&&error.status==null)showOffline();
   else unavailable(opened,error,cursor);
   return;
  }
  if(active!==opened||controller.signal.aborted)return;
  pending=null;
  try{
   if(data?.ok!==true||data.target?.mail_instance_id!==opened.target.mail_instance_id||
      data.target.mail_agent_id!==opened.target.mail_agent_id||!Array.isArray(data.messages)||
      (data.next_cursor!==null&&typeof data.next_cursor!=='string'))throw Error('Mail history unavailable');
   const page={messages:[...(previous?.messages||[]),...data.messages],
    nextCursor:data.next_cursor,observedAt:data.observed_at};
   paint(page,'',false,previous);
   cache.set(opened.key,page);
  }catch(error){
   unavailable(opened,error,cursor);
  }
 }
 function open(row,{trigger=document.activeElement,available=true}={}){
  if(!dialog)setup();
  stop();
  const target=targetFor(row);
  active={target,available,trigger,key:target&&JSON.stringify([location.origin,target.mail_instance_id,target.mail_agent_id])};
  title.textContent=(row.displayName||row.name||'External MCP')+' · Mail history';
  if(!dialog.open)dialog.showModal();
  closeButton.focus({preventScroll:true});
  if(!target||!available){paint(null,'Mail history unavailable');return;}
  load();
 }
 function choose(name,choices,trigger,onSelect){
  if(!dialog)setup();
  stop();
  active={trigger};
  title.textContent='Choose a node named '+name;
  paint(null);
  const list=element('div','mail-node-choices');
  for(const row of choices){
   const button=element('button','',choiceLabel(row));
   button.type='button';
   button.onclick=()=>{close();onSelect(row);};
   list.append(button);
  }
  content.append(list);
  if(!dialog.open)dialog.showModal();
  list.firstChild?.focus({preventScroll:true});
 }
 addEventListener('offline',()=>{
  if(active?.target&&active.available){stop();showOffline();}
 });
 addEventListener('online',()=>load());
 addEventListener('pagehide',clear);
 return {open,choose,clear,get opened(){return !!dialog?.open;}};
}
window.OrreryMailNodeReader=Object.freeze({create,query,fetchJSON,nodeGroups,choiceLabel});
})();
