// Source: gyroid-eth/orrery bridge/conversation_document.js @ blob ef45204268b738d38ef30e1fc82ff750927cf0e6 + mobile comment controls (Apache License 2.0 with the Commons Clause License Condition v1.0)
/* Document presentation shared by the cockpit and Phone Reader. */
(function(root){
  'use strict';
  const create=(tag,cls,text)=>{
    const node=root.document.createElement(tag);node.className=cls;
    if(text!==undefined)node.textContent=text;
    return node;
  };

  function embed(documentId,spec){
    const container=create('span','conversation-markdown-embed');
    container.dataset.documentEmbed='';container.title=spec.target;
    const label=create('span','markdown-image markdown-image-label',spec.alt);
    container.append(label);
    if(!spec.kind||!documentId){
      label.textContent+=' · '+(spec.kind?'Outside permitted folders':'Preview unavailable');
    }else container.documentMedia={...spec,document:documentId};
    return container;
  }

  function wikiLink(link){
    const node=create('a','markdown-wikilink',link.label);
    node.setAttribute('aria-disabled','true');node.title='File not found';node.documentLink=link;
    return node;
  }

  function relativeLink(link){
    let heading=link.heading;
    try{heading=decodeURIComponent(heading);}catch(_){/* Keep the literal fragment. */}
    return wikiLink({...link,heading,wiki:false});
  }

  function findHeading(doc,name,wiki){
    const normalized=text=>text.trim().normalize('NFC').toLowerCase();
    const headings=[...doc.querySelectorAll('.markdown-heading')],target=normalized(name);
    if(!wiki){
      const used=new Set(),counts=new Map();
      for(const node of headings){
        const base=normalized(node.textContent).replace(/[^\p{L}\p{N}\p{M}_\-\s]/gu,'').replace(/\s/g,'-');
        let count=counts.get(base)||1,slug=base;
        while(used.has(slug))slug=base+'-'+count++;
        if(slug===target)return node;
        counts.set(base,count);
        used.add(slug);
      }
    }
    return headings.find(node=>normalized(node.textContent)===target);
  }

  function jump(doc,heading,scroll,wiki=true){
    const target=findHeading(doc,heading,wiki);
    if(!target)return false;
    scroll.scrollTop+=target.getBoundingClientRect().top-scroll.getBoundingClientRect().top;
    return true;
  }

  async function resolveLinks(doc,documentId,read,follow,signal){
    const byTarget=new Map(),encoder=new TextEncoder();
    const enable=node=>{
      const link={...node.documentLink,label:node.documentLink.label||node.textContent};
      node.href='#';node.title='Open '+link.label;node.removeAttribute('aria-disabled');
      node.addEventListener('click',event=>{
        event.preventDefault();event.stopPropagation();follow(link);
      });
    };
    for(const node of doc.querySelectorAll('.markdown-wikilink')){
      const {target,heading,wiki}=node.documentLink;
      if(!target){if(heading&&findHeading(doc,heading,wiki!==false))enable(node);continue;}
      if(!documentId)continue;
      const request=wiki===false?{target}:target,key=JSON.stringify(request);
      if(!byTarget.has(key))byTarget.set(key,{request,nodes:[]});
      byTarget.get(key).nodes.push(node);
    }
    const batches=[];let items=[],bytes=0;
    for(const [key,item] of byTarget){
      const size=encoder.encode(key).length+1;
      if(items.length===128||bytes+size>15*1024){batches.push(items);items=[];bytes=0;}
      items.push(item);bytes+=size;
    }
    if(items.length)batches.push(items);
    try{
      for(const batch of batches){
        const result=await read(documentId,batch.map(item=>item.request),signal);
        if(signal.aborted)return;
        batch.forEach(({nodes},index)=>{
          if(result.available?.[index]===true)nodes.forEach(enable);
        });
      }
    }catch(_){/* Unresolved labels stay readable. */}
  }

  function mediaElement(kind,label){
    if(kind==='pdf'){
      const frame=create('iframe','conversation-markdown-pdf');
      frame.title=label;frame.referrerPolicy='no-referrer';
      return frame;
    }
    if(kind==='video'){
      const video=create('video','conversation-markdown-video');
      video.controls=true;video.defaultMuted=true;video.muted=true;video.playsInline=true;video.preload='metadata';
      video.setAttribute('aria-label',label);return video;
    }
    const image=create('img','conversation-markdown-image');
    image.alt=label;image.draggable=false;
    return image;
  }

  function sizeMedia(node,spec){
    if(spec.width)node.style.width=spec.width+'px';
    if(spec.height)node.style.aspectRatio=spec.width+' / '+spec.height;
  }

  function showRemoteImages(doc){
    for(const node of doc.querySelectorAll('[data-markdown-remote-src]')){
      const caption=node.textContent,src=node.dataset.markdownRemoteSrc;
      const image=mediaElement('image',node.dataset.markdownRemoteImage);
      image.classList.add('conversation-markdown-remote-image');image.referrerPolicy='no-referrer';
      image.loading='lazy';image.decoding='async';
      image.addEventListener('error',()=>node.replaceChildren(root.document.createTextNode(caption)),{once:true});
      delete node.dataset.markdownRemoteSrc;delete node.dataset.markdownRemoteImage;
      node.replaceChildren(image);image.src=src;
    }
  }

  function captureLayout(doc,scroll){
    return {
      scrollTop:scroll.scrollTop,
      heights:[...doc.querySelectorAll('[data-document-embed]')].map(node=>node.offsetHeight),
      callouts:[...doc.querySelectorAll('details.markdown-callout')].map(node=>node.open),
    };
  }

  function restoreLayout(doc,saved){
    if(saved?.callouts)doc.querySelectorAll('details.markdown-callout').forEach((node,index)=>{
      if(saved.callouts[index]!==undefined)node.open=saved.callouts[index];
    });
    if(saved?.heights)doc.querySelectorAll('[data-document-embed]').forEach((node,index)=>{
      if(saved.heights[index])node.style.minHeight=saved.heights[index]+'px';
    });
  }

  function formatQuote(quote,reply){
    return root.OrreryDocumentQuote.formatQuote(quote,reply);
  }

  function quoteSelection({doc,view,host,path,canReply,reply,onComment,signal}){
    const button=create('button','oc-btn oc-btn--primary oc-btn--s oc-btn--auto oc-btn--text document-quote-button');
    button.type='button';button.title='Reply with quote';button.setAttribute('aria-label',button.title);
    button.innerHTML=(root.OrreryIcons?.markup('reply')||'')+'<span>Quote</span>';
    host.append(button);button.hidden=true;
    let commentBtn=null;
    if(typeof onComment==='function'){
      commentBtn=create('button','doc-comment-trigger','Comment');
      commentBtn.type='button';commentBtn.title='Add comment';commentBtn.setAttribute('aria-label','Add comment on selection');
      host.append(commentBtn);commentBtn.hidden=true;
    }
    let selected=null,selectedRange=null,frame=0;
    // On narrow Markdown readers the quote and pin columns are shared.
    // Keep the text geometry fixed; move only the floating selection actions.
    function placeShared(area,range,quote,comment,speaker,marks){
      const pad=4,left=area.left+pad,right=area.right-pad,top=area.top+pad,bottom=area.bottom-pad;
      const overlaps=(a,b)=>a.left<b.right+pad&&a.right>b.left-pad&&a.top<b.bottom+pad&&a.bottom>b.top-pad;
      const obstacles=[...range.getClientRects(),...Array.from(marks.querySelectorAll('.doc-comment-tag'),pin=>pin.getBoundingClientRect())]
        .filter(r=>r.width&&r.height&&r.bottom>top&&r.top<bottom&&r.right>left&&r.left<right);
      function place(nodes,x,y,onlyGutter=false){
        const widths=nodes.map(n=>n.offsetWidth),w=widths.reduce((sum,v)=>sum+v,0)+pad*(nodes.length-1);
        const h=Math.max(...nodes.map(n=>n.offsetHeight));
        if(!w||!h||right-left<w||bottom-top<h)return false;
        const clamp=(v,a,b)=>Math.round(Math.max(a,Math.min(b,v)));
        const xs=onlyGutter?[right-w]:[x,right-w,left];
        const ys=[...new Set([y,top,bottom-h,...obstacles.flatMap(r=>[r.top-h-pad,r.bottom+pad])].map(v=>clamp(v,top,bottom-h)))];
        let best=null,score=Infinity;
        for(const rawX of xs)for(const rawY of ys){
          const px=clamp(rawX,left,right-w),py=clamp(rawY,top,bottom-h);
          const rect={left:px,right:px+w,top:py,bottom:py+h};
          if(obstacles.some(r=>overlaps(rect,r)))continue;
          const distance=Math.abs(px-x)+Math.abs(py-y);
          if(distance<score){best=rect;score=distance;}
        }
        if(!best)return false;
        let px=best.left;
        nodes.forEach((node,i)=>{node.style.left=px+'px';node.style.top=best.top+'px';px+=widths[i]+pad;});
        obstacles.push(best);return true;
      }
      const xy=node=>[parseFloat(node.style.left),parseFloat(node.style.top)];
      const [qx,qy]=xy(quote);
      if(!place([quote],qx,qy,true)&&!place([quote],qx,qy))obstacles.push(quote.getBoundingClientRect());
      if(!comment)return;
      const [cx,cy]=xy(comment),pair=speaker?.offsetWidth?[comment,speaker]:[comment];
      if(!place(pair,cx,cy)){
        if(!place([comment],cx,cy))obstacles.push(comment.getBoundingClientRect());
        if(pair.length>1){const [sx,sy]=xy(speaker);place([speaker],sx,sy);}
      }
    }
    function hide(){selected=null;selectedRange=null;button.hidden=true;if(commentBtn)commentBtn.hidden=true;view.classList.remove('has-document-quote');}
    function inspect(){
      frame=0;
      const selection=root.getSelection();
      if(!doc.isConnected||!canReply()||!selection||selection.isCollapsed||selection.rangeCount!==1)return hide();
      const range=selection.getRangeAt(0);
      if(!doc.contains(range.startContainer)||!doc.contains(range.endContainer))return hide();
      const text=selection.toString().trim(),bounds=range.getBoundingClientRect(),area=view.getBoundingClientRect();
      if(!text||bounds.bottom<=area.top||bounds.top>=area.bottom)return hide();
      let heading='';
      for(const item of doc.querySelectorAll('.markdown-heading')){
        if(!item.contains(range.startContainer)&&!(item.compareDocumentPosition(range.startContainer)&Node.DOCUMENT_POSITION_FOLLOWING))break;
        heading=item.textContent.trim();
      }
      selected={path,heading,text};selectedRange=range.cloneRange();button.hidden=false;view.classList.add('has-document-quote');
      const line=[...range.getClientRects()].find(rect=>rect.height&&rect.bottom>area.top)||bounds;
      const top=Math.max(area.top,Math.min(line.top-4,area.bottom-button.offsetHeight));
      const gutter=area.right-button.offsetWidth-5;
      const start=range.startContainer,element=start.nodeType===1?start:start.parentElement;
      const block=element?.closest('p,li,td,th,pre,.markdown-heading');
      let nextTo=line.right+8;
      if(block&&doc.contains(block)){
        const occupied=root.document.createRange(),bottom=top+button.offsetHeight;
        for(const neighbor of [block.previousElementSibling,block,block.nextElementSibling]){
          if(!neighbor)continue;
          occupied.selectNodeContents(neighbor);
          for(const rect of occupied.getClientRects()){
            if(rect.top<bottom&&rect.bottom>top)nextTo=Math.max(nextTo,rect.right+8);
          }
        }
      }else nextTo=gutter;
      // Keep the control alongside the selected line. The reserved gutter
      // keeps it clear when the line has no room after the text.
      button.style.left=Math.round(Math.min(gutter,nextTo))+'px';button.style.top=Math.round(top)+'px';
      if(commentBtn){
        commentBtn.hidden=false;
        const cTop=Math.min(bounds.bottom+22,area.bottom-48);
        const speaker=host.querySelector('.read-selection');
        const cLeft=Math.max(area.left+8,Math.min(bounds.left,area.right-commentBtn.offsetWidth-(speaker?56:8)));
        commentBtn.style.left=Math.round(cLeft)+'px';commentBtn.style.top=Math.round(Math.max(area.top,cTop))+'px';
        if(speaker){
          speaker.style.left=Math.round(cLeft+commentBtn.offsetWidth+4)+'px';
          speaker.style.top=commentBtn.style.top;
        }
      }
      const marks=doc.querySelector(':scope > .doc-comment-marks');
      if(marks&&view.classList.contains('can-quote')&&root.CSS?.supports('selector(:dir(ltr))')&&view.matches(':dir(ltr)')&&root.matchMedia('(max-width:600px)').matches){
        placeShared(area,range,button,commentBtn,host.querySelector('.read-selection'),marks);
      }
    }
    const plan=()=>{if(!frame)frame=root.requestAnimationFrame(inspect);};
    const marks=doc.querySelector(':scope > .doc-comment-marks');
    const pinsObserver=marks&&typeof MutationObserver!=='undefined'?new MutationObserver(()=>{if(selected)plan();}):null;
    pinsObserver?.observe(marks,{childList:true});
    for(const type of ['pointerdown','mousedown']){
      button.addEventListener(type,event=>event.preventDefault(),{signal});
      commentBtn?.addEventListener(type,event=>event.preventDefault(),{signal});
    }
    button.addEventListener('click',event=>{
      event.stopPropagation();
      // The press can come before the frame that reads the end of the selection.
      // A press that cleared the selection still quotes the passage read before it.
      if(root.getSelection()?.isCollapsed===false){root.cancelAnimationFrame(frame);inspect();}
      if(selected&&canReply())reply(selected,()=>{root.getSelection()?.removeAllRanges();hide();});
    },{signal});
    commentBtn?.addEventListener('click',event=>{
      event.stopPropagation();
      if(root.getSelection()?.isCollapsed===false){root.cancelAnimationFrame(frame);inspect();}
      if(selected&&selectedRange&&canReply()){
        const chosen={...selected,range:selectedRange.cloneRange()};
        onComment(chosen,()=>{root.getSelection()?.removeAllRanges();hide();});
      }
    },{signal});
    root.document.addEventListener('selectionchange',plan,{signal});
    view.addEventListener('scroll',plan,{signal,passive:true});
    root.addEventListener('resize',plan,{signal});
    root.visualViewport?.addEventListener('resize',plan,{signal});
    signal.addEventListener('abort',()=>{
      pinsObserver?.disconnect();
      root.cancelAnimationFrame(frame);button.remove();commentBtn?.remove();view.classList.remove('has-document-quote');
    },{once:true});
  }

  root.OrreryConversationDocument=Object.freeze({
    embed,wikiLink,relativeLink,jump,resolveLinks,mediaElement,sizeMedia,showRemoteImages,captureLayout,restoreLayout,
    formatQuote,quoteSelection,
  });
})(typeof window==='undefined'?globalThis:window);
