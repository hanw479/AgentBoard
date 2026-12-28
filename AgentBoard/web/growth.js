"use strict";
function avatarContent(){
 return avatar(agent)+`<i><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h4l2-3h6l2 3h4q1 0 1 2v11H2V8q0-2 1-2Z"/><circle cx="12" cy="12" r="4"/></svg></i>`;
}
function editAvatar(){
 const dlg=$('#avatarDialog'),file=$('#avatarFile'),pick=$('#pickAvatar'),apply=$('#applyAvatar');
 const owner=agent,reset=$('#resetAvatar'),preview=$('#portraitPreview'),error=dlg.querySelector('[role=alert]');
 let image,loading=0;
 error.textContent='';
 preview.innerHTML=avatar(owner);
 dlg.querySelector('.icon').onclick=()=>dlg.close();
 file.value='';apply.disabled=true;pick.disabled=false;
 reset.disabled=!state.agents[owner].avatar;
 pick.onclick=()=>file.click();
 file.onchange=async()=>{
    const f=file.files[0];if(!f)return;
    const token=++loading;
    apply.disabled=true;error.textContent='';
    try{
      if(f.size>12*1024*1024||!['image/jpeg','image/webp','image/png','image/gif'].includes(f.type))
        throw Error('请选择 12 MB 以内的 JPG、PNG、GIF 或 WebP 图片');
      const img=await createImageBitmap(f);
      if(token!==loading||!dlg.open){img.close();return}
      const cv=document.createElement('canvas');cv.width=cv.height=256;
      const ctx=cv.getContext('2d'),side=Math.min(img.width,img.height);
      ctx.imageSmoothingQuality='high';
      ctx.drawImage(img,(img.width-side)/2,(img.height-side)/2,side,side,0,0,256,256);
      img.close();
      image=cv.toDataURL('image/png').split(',')[1];
      preview.replaceChildren(cv);apply.disabled=false;
    }catch(err){if(token===loading)error.textContent=err.name==='Error'?err.message:'图片读取失败，请换一张图片'}
 };
 dlg.onclose=()=>{loading++;file.value='';preview.replaceChildren()};
 async function save(value){
    pick.disabled=apply.disabled=reset.disabled=true;
    try{
      await api('avatar',{agent:owner,image:value});
      dlg.close();notify(roleName(owner)+(value?' 的头像已更新':' 已恢复默认头像'));
      await refresh(true);
    }catch(err){error.textContent=err.message;pick.disabled=false;apply.disabled=!image;reset.disabled=!state.agents[owner].avatar}
 }
 reset.onclick=()=>save(null);
 apply.onclick=()=>save(image);
 dlg.showModal();
}
function traits(){
 const notes=state.items.filter(n=>n.scope==='trait');
 return `<div class="traitHead">${icon('spark',16)}自主设定<button type="button" data-section="events">变更记录 ${icon('next',14)}</button></div>
 ${notes.length?notes.map(n=>`<div class="trait"><b>${esc(n.key.replace('自主设定 · ',''))}</b>${esc(n.body)}</div>`).join(''):'<small>角色会在交流中逐步补充自己的性格、表达习惯和偏好。你可以在记忆设定里编辑。</small>'}`;
}

function sourceControl(id,line,owner){
 if(![id,line].every(n=>Number.isSafeInteger(n)&&n>0))return '来源不可用';
 const text='群聊 #'+id+' · 发言 #'+line;
 return `<button type="button" data-source-topic="${id}" data-source-line="${line}" data-owner="${esc(owner)}" aria-label="查看原发言，${text}">${text}${icon('next',14)}</button>`;
}
function noteSource(note,owner=agent){
 const match=note.writer==='agent'&&['group_self','trait'].includes(note.scope)
   &&/^群聊 #(\d+) · 发言 #(\d+)$/.exec(note.source);
 return match?sourceControl(+match[1],+match[2],owner):esc(note.source);
}
function matchesSource(page,source){
 return page.room?.id===source.topic&&page.anchor===source.line&&
   page.items?.every(m=>m.topic===source.topic)&&
   page.items.some(m=>m.id===source.line&&m.author===source.owner);
}
let sourceRequest=0;
async function openSource(button){
 if(!isRendered()||pending||controlPending||button.disabled)return;
 const source={topic:+button.dataset.sourceTopic,line:+button.dataset.sourceLine,owner:button.dataset.owner};
 const request=++sourceRequest,member=agent,origin=view,originTopic=topic;
 const current=()=>request===sourceRequest&&button.isConnected&&agent===member&&view===origin&&
   topic===originTopic&&isRendered();
 button.disabled=true;
 try{
   // Resolve the source before leaving the card. A missing line should never
   // silently fall back to the most recent topic.
   const page=await api('state?'+new URLSearchParams({agent,view:'room',chat:source.topic,take:80,before:source.line}));
   if(!current()||pending||controlPending)return;
   if(!matchesSource(page,source))throw Error('原话题或发言已变化，请刷新后重试');
   if(!wideEvents.matches&&!feed.hidden)activityButton.click();
   await select(agent,chat,'room',source,page);
   if(roomSource!==source||!isRendered())return;
   const target=$(`[data-line="${source.line}"]`);
   target?.focus({preventScroll:true});
   target?.scrollIntoView({block:'center'});
 }catch(err){if(current())notify(err.message)}
 finally{button.disabled=false}
}
const restoring=new Set();
async function undoMerge(button){
 const owner=button.dataset.owner,event=+button.dataset.undoMerge;
 if(!isRendered()||restoring.has(event)||button.disabled||
    (isRoom()?+button.dataset.mergeTopic!==roomNow()?.id:view!=='card'||agent!==owner))return;
 restoring.add(event);button.disabled=true;
 try{
   const result=await api('events',{agent:owner,event,action:'undo'});
   notify(roleName(owner)+' 已恢复 '+result.restored.length+' 条群聊自记');
 }catch(err){notify(err.message)}
 finally{
   if(button.isConnected&&isRendered()){
     activityKey='';
     await refresh(true);
     if(view==='card'&&agent===owner)
       $(`#agentEvents [data-event="${event}"]`)?.focus({preventScroll:true});
   }
   restoring.delete(event);button.disabled=false;
 }
}

function eventSource(ev){
 if(ev.topic)return sourceControl(ev.topic,ev.line,ev.agent);
 if(!ev.review_origin)return '私聊自记';
 const replay=typeof bondsUI==='undefined'?'':bondsUI.replay(ev.review_origin);
 return `已采纳的复盘建议 ${replay}`;
}
function eventRows(items){
 return items.map(ev=>`<article class="change" data-event="${ev.id}" tabindex="-1">
 <div class="changeLine">${avatar(ev.agent)}<strong>${esc(roleName(ev.agent))}</strong><span>${esc(ev.action)}</span>
 <b>${esc(ev.key.replace('自主设定 · ',''))}</b><time>${when(ev.ts)}</time></div>
 ${ev.previous.map(n=>`<div class="previous"><small>${ev.previous.length>1?esc(n.key):'修改前'}${n.rev?' · v'+esc(n.rev):''}</small>${esc(n.body)}${n.source?`<div class="priorSource">${noteSource(n,ev.agent)}</div>`:''}</div>`).join('')}
 <div class="updated"><small>${ev.action==='合并'?'合并后':ev.action==='修改'?'修改后':ev.action==='撤销合并'?'已撤销':'新增'}</small>${esc(ev.body)}</div>
 <div class="changeRef">${eventSource(ev)} · v${ev.rev}
 ${ev.action==='合并'&&ev.undoable?`<button type="button" data-undo-merge="${ev.id}" data-merge-topic="${ev.topic}" data-owner="${esc(ev.agent)}" aria-label="撤销合并，恢复 ${ev.previous.length} 条群聊自记">${icon('reset',15)}撤销合并</button>`:''}</div>
 </article>`).join('');
}
function eventList(data){
 return eventRows(data.items)+(data.more?`<button class="olderChanges" data-before="${data.items.at(-1).id}">查看更早的变更</button>`:'');
}
function eventTab(){
 return `<p class="cardHint">这里实时显示 ${esc(roleName(agent))} 自己写入的设定和记忆，用户编辑的内容不会列入。</p>
 <div id="agentEvents">${eventList(state.events)||'<div class="cardEmpty">还没有自主更新。角色会在交流中定期反思，遇到值得记录的变化才会写入。</div>'}</div>`;
}
let activityKey='',activityRoom=0;
const activityButton=$('#showActivity'),feed=$('#roomEvents');
const wideEvents=matchMedia('(min-width:1101px)');
function placeEvents(){
 const dock=wideEvents.matches&&!$('#activity').hidden&&!feed.hidden;
 const host=dock?$('#eventPanel'):$('#activity');
 $('#eventPanel').hidden=!dock;
 if(feed.parentNode!==host)host.appendChild(feed);
}
wideEvents.addEventListener('change',placeEvents);
$('#closeEvents').onclick=()=>activityButton.click();
activityButton.onclick=()=>{
 feed.hidden=!feed.hidden;
 activityButton.setAttribute('aria-expanded',String(!feed.hidden));
 placeEvents();
};
async function syncActivity(){
 const room=isRoom()&&roomNow();
 $('#activity').hidden=!room;
 const label=activityButton.querySelector('span');
 if(!room){
   activityKey='';activityRoom=0;
   feed.innerHTML='';label.textContent='';
   placeEvents();return;
 }
 const key=room.id+':'+(state.event_id||0) +':'+state.event_count+':'+JSON.stringify(Object.keys(state.agents).map(roleName));
 if(activityKey===key)return;
 activityKey=key;
 if(activityRoom!==room.id){
   feed.hidden=true;activityButton.setAttribute('aria-expanded','false');
   activityRoom=room.id;
 }
 feed.innerHTML='';label.textContent='正在加载…';
 placeEvents();
 if(!state.event_id){
    label.textContent='尚无更新';
    feed.innerHTML='<p class="cardHint">每位成员跨话题累计发言 3 次会集中回顾一次。只有角色卡发生变化时才产生记录。</p>';
    return;
 }
 try{
    const result=await api('events?topic='+room.id);
    if(activityKey!==key)return;
    const last=result.items[0];
    label.textContent=last?roleName(last.agent)+' '+last.action+' · '+last.key.replace('自主设定 · ','')+' · '+last.body:'尚无更新';
    feed.innerHTML=eventList(result);
    feed.scrollTop=0;
 }catch(e){if(key===activityKey){label.textContent='动态加载失败';activityKey=''}}
}
document.addEventListener('click',async e=>{
 const source=e.target.closest('[data-source-line]');
 if(source)return openSource(source);
 const undo=e.target.closest('[data-undo-merge]');
 if(undo)return undoMerge(undo);
 const button=e.target.closest('.olderChanges');
 if(!button)return;
 const q=button.closest('#agentEvents')?'agent='+encodeURIComponent(agent):'topic='+activityRoom;
 button.disabled=true;
 try{
    const data=await api('events?'+q+'&before='+button.dataset.before);
    if(button.isConnected)button.outerHTML=eventList(data);
 }catch(err){button.disabled=false;notify(err.message)}
});
